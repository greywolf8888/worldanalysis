"""Verify the local official handoff and focus its signed download client."""

import json
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess
import time

from dsh_baidu_client_download import _SIGNERS


SCHEME = 'baiduyunguanjia'
HANDLER = 'YunDetectService.exe'
SHA256 = re.compile(r'[a-f0-9]{64}')
COMMAND = re.compile(r'"([^"\x00-\x1f]+)"[ \t]+"%1"')


def _protocol_executable(command):
    actual = COMMAND.fullmatch(command) if isinstance(command, str) else None
    if actual is not None:
        executable = PureWindowsPath(actual[1])
        if (executable.is_absolute() and re.fullmatch(r'[A-Za-z]:', executable.drive)
                and executable.name.casefold() == HANDLER.casefold() and '..' not in executable.parts):
            return executable
    raise ValueError('网盘网页的 Windows URL 协议命令与官方安装格式不符')


def _effective_handler():
    import winreg

    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    classes = winreg.HKEY_CLASSES_ROOT
    shell = SCHEME + r'\shell'
    open_verb = shell + r'\open'
    with winreg.OpenKey(classes, SCHEME, access=access) as key:
        marker, marker_type = winreg.QueryValueEx(key, 'URL Protocol')
    with winreg.OpenKey(classes, shell, access=access) as key:
        try:
            verb, _ = winreg.QueryValueEx(key, None)
        except FileNotFoundError:
            verb = ''
    if (marker_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(marker, str)
            or not isinstance(verb, str) or verb.casefold() not in ('', 'open')):
        raise ValueError('网盘网页的 Windows URL 协议未绑定正常打开操作')

    for key_name in (open_verb, open_verb + r'\command'):
        with winreg.OpenKey(classes, key_name, access=access) as key:
            for name in ('DelegateExecute', 'ExplorerCommandHandler', 'IsolatedCommand'):
                try:
                    winreg.QueryValueEx(key, name)
                except FileNotFoundError:
                    continue
                raise ValueError('网盘网页的 Windows URL 协议存在另外的委托入口')
            if key_name.endswith(r'\command'):
                command, command_type = winreg.QueryValueEx(key, None)
    try:
        with winreg.OpenKey(classes, open_verb + r'\ddeexec', access=access):
            raise ValueError('网盘网页的 Windows URL 协议存在另外的进程入口')
    except FileNotFoundError:
        pass
    user_choice = rf'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{SCHEME}\UserChoice'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, user_choice, access=access) as key:
            override, _ = winreg.QueryValueEx(key, 'ProgId')
    except FileNotFoundError:
        override = SCHEME
    if not isinstance(override, str) or override.casefold() != SCHEME:
        raise ValueError('当前 Windows 用户的网盘 URL 协议另有默认处理程序')
    if command_type not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        raise ValueError('网盘网页的 Windows URL 协议命令类型无效')
    path = Path(_protocol_executable(command))
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError('网盘网页的 Windows URL 协议程序不是同一实际安装文件')
    return path


def _signed_install(handler):
    script = r'''$ErrorActionPreference='Stop'
function Read-SignedFile($Path) {
    $before=Get-Item -LiteralPath $Path
    if (-not ($before -is [System.IO.FileInfo]) -or ($before.Attributes -band [IO.FileAttributes]::ReparsePoint)) {exit 4}
    $signature=Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {exit 4}
    $digest=(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    $after=Get-Item -LiteralPath $Path
    if ($before.Length -ne $after.Length -or $before.LastWriteTimeUtc -ne $after.LastWriteTimeUtc) {exit 4}
    @{publisher=$signature.SignerCertificate.GetNameInfo('SimpleName',$false);binary_sha256=$digest}
}
$handler=$env:WORLDANALYSIS_BAIDU_HANDOFF_HANDLER
$client=Join-Path (Split-Path -LiteralPath $handler) 'BaiduNetdisk.exe'
$desktop=(Get-Process -Id $PID).SessionId
$active=@(Get-Process -Name BaiduNetdisk -ErrorAction SilentlyContinue | Where-Object {$_.SessionId -eq $desktop})
if ($active.Count -gt 1 -or ($active.Count -eq 1 -and $active[0].Path -ne $client)) {exit 5}
@{handler=(Read-SignedFile $handler);client=(Read-SignedFile $client);running_client_pinned=($active.Count -eq 1)} |
    ConvertTo-Json -Compress
'''
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    environment = {key: value for key, value in os.environ.items() if key.lower() != 'psmodulepath'}
    environment['WORLDANALYSIS_BAIDU_HANDOFF_HANDLER'] = str(handler)
    output = subprocess.run([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                             '[Console]::OutputEncoding=[Text.Encoding]::UTF8\n' + script],
                            env=environment, capture_output=True, text=True, encoding='utf-8', timeout=20,
                            check=False, creationflags=subprocess.CREATE_NO_WINDOW)
    if output.returncode != 0:
        raise ValueError('网盘协议处理程序与官方客户端签名或运行安装不一致')
    return json.loads(output.stdout)


def registered_baidu_browser_handoff():
    """Return the effective local handler's verified identity. No protocol is invoked."""
    if os.name != 'nt':
        raise ValueError('当前宿主未提供百度网盘 Windows 网页接续入口')
    try:
        handler = _effective_handler()
        install = _signed_install(handler)
        if _effective_handler() != handler:
            raise ValueError('核对期间网盘 URL 协议注册发生变化')
    except (OSError, KeyError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        raise ValueError('无法核对网盘的 Windows URL 协议注册及官方签名') from error
    if not isinstance(install, dict) or type(install.get('running_client_pinned')) is not bool:
        raise ValueError('网盘协议处理程序缺少当前安装核对结果')
    for item in (install.get('handler'), install.get('client')):
        if (not isinstance(item, dict) or not isinstance(item.get('publisher'), str)
                or re.sub(r'[^\w\u4e00-\u9fff]', '', item['publisher'].lower()) not in _SIGNERS
                or not isinstance(item.get('binary_sha256'), str) or not SHA256.fullmatch(item['binary_sha256'])):
            raise ValueError('网盘协议处理程序与同目录客户端的官方身份未得到核实')
    return {'scheme': SCHEME, 'binary_sha256': install['handler']['binary_sha256'],
            'publisher': install['handler']['publisher'], 'client_binary_sha256': install['client']['binary_sha256'],
            'running_client_pinned': install['running_client_pinned']}


def focus_official_download_client(*, owned_window=None, settings_window=None):
    """Expose the signed client on the interactive desktop without opening a transfer."""
    import ctypes
    from ctypes import wintypes
    from hashlib import file_digest
    import win32api
    import win32con
    import win32gui
    import win32process
    from pywintypes import error as WindowError
    from dsh_baidu_client_download import windows_client

    user32 = ctypes.WinDLL('user32')
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    client = windows_client()
    root = int(client['window'])
    if owned_window is not None and settings_window is not None:
        raise ValueError('请选择一个官方客户端窗口')
    specified = settings_window if settings_window is not None else owned_window
    window = root if specified is None else specified
    verified_pids = {client['pid']}

    def signed_renderer(pid):
        if pid in verified_pids:
            return True
        query = ctypes.WinDLL('kernel32').QueryFullProcessImageNameW
        query.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
        query.restype = wintypes.BOOL
        name = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(name))
        try:
            process = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            try:
                if not query(int(process), 0, name, ctypes.byref(length)):
                    return False
            finally:
                process.Close()
            image = Path(name.value)
            if image.name.casefold() != 'baidunetdiskunite.exe':
                return False
            with image.open('rb') as executable:
                digest = file_digest(executable, 'sha256').hexdigest()
        except (OSError, WindowError):
            return False
        if digest != client.get('ui_binary_sha256'):
            return False
        verified_pids.add(pid)
        return True

    def belongs_to_client(handle):
        if not handle or not win32gui.IsWindow(handle):
            return False
        pid = win32process.GetWindowThreadProcessId(handle)[1]
        if settings_window is not None:
            return (handle == settings_window and handle != root and pid == client['pid']
                    and win32gui.IsWindowVisible(handle) and win32gui.GetWindowText(handle).strip() == '设置')
        if owned_window == handle and pid == client['pid'] and win32gui.IsWindowVisible(handle):
            window_class = win32gui.GetClassName(handle)
            title = win32gui.GetWindowText(handle).strip()
            if ((window_class == 'Chrome_WidgetWin_1' and title in ('下载', '设置下载路径', '设置下载存储路径'))
                    or (window_class == '#32770' and title == '选择下载目录')):
                return True
        for _ in range(8):
            if handle == root:
                return signed_renderer(pid)
            handle = win32gui.GetWindow(handle, win32con.GW_OWNER)
            if not handle:
                return False
        return False

    if not belongs_to_client(window):
        raise ValueError('官方客户端窗口或所选对话框的签名归属已变化')

    def active_window():
        active = win32gui.GetForegroundWindow()
        if belongs_to_client(active) and (specified is None or active == window):
            return str(active)
        return None

    if win32gui.IsIconic(window):
        win32gui.ShowWindow(window, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(window)
    except WindowError:
        pass
    if (active := active_window()) is not None:
        return {'foreground': True, 'active_window': active, 'method': 'normal_activation', 'client_identity': client}

    flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
    topmost = win32gui.GetWindowLong(window, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST
    win32gui.SetWindowPos(window, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
    try:
        time.sleep(0.2)
        left, top, right, bottom = win32gui.GetWindowRect(window)
        for y in (top + 10, top + 18, top + 27, top + 36):
            for x in (left + (right - left) // 3, (left + right) // 2, right - (right - left) // 3):
                if y >= bottom or win32gui.GetAncestor(win32gui.WindowFromPoint((x, y)), 2) != window:
                    continue
                result = win32gui.SendMessageTimeout(window, win32con.WM_NCHITTEST, 0,
                    (x & 0xffff) | ((y & 0xffff) << 16), win32con.SMTO_ABORTIFHUNG, 200)
                hit = result[-1] if isinstance(result, tuple) else result
                if hit != win32con.HTCAPTION:
                    continue
                win32api.SetCursorPos((x, y))
                if win32gui.GetAncestor(win32gui.WindowFromPoint(win32api.GetCursorPos()), 2) != window:
                    continue
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                time.sleep(0.15)
                active = active_window()
                return {'foreground': active is not None, 'active_window': active,
                        'method': 'verified_window_caption', 'client_identity': client}
    finally:
        if not topmost and win32gui.IsWindow(window):
            win32gui.SetWindowPos(window, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
    return {'foreground': False, 'method': 'no_visible_signed_caption', 'client_identity': client}
