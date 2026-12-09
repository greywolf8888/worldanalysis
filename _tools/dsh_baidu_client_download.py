"""One bounded, locally verified transfer from the official Windows client."""

from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import ctypes
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
from tempfile import NamedTemporaryFile


PROVIDER = 'baidu_windows_client'
UNIFIED_INTAKE_LAYOUT = 'unified_version_container'
ATTEMPTS = '_exchange/control/download-folder-attempts/'
OBSERVATIONS = '_exchange/control/download-folder-observations/'
STAGING = '下载暂存/网盘整目录/'
CLIENT_RECEIPT_TYPE = 'dedicated_baidu_client_readback'
TRANSFER_STATES = ('queued', 'running', 'paused', 'failed', 'complete', 'unknown')
STABILITY_WINDOW_SECONDS = 2
STALL_SECONDS = 300
_SIGNERS = frozenset({'beijingbaidunetcomsciencetechnologycoltd',
                      'beijingduyouscienceandtechnologycoltd',
                      'baiduonlinenetworktechnologybeijingcoltd', '北京百度网讯科技有限公司',
                      '百度在线网络技术北京有限公司'})
_UI_STATES = {'等待下载': 'queued', '正在下载': 'running', '下载中': 'running', '暂停': 'paused',
              '已暂停': 'paused', '下载失败': 'failed', '失败': 'failed', '已完成': 'complete',
              '下载完成': 'complete', '磁盘空间不足': 'failed', '本地空间不足': 'failed'}
_VISIBLE_STATES = {label: value for label, value in _UI_STATES.items() if label not in ('暂停', '失败')}
_VISIBLE_TABS = re.compile(r'(下载中|已完成)\s*(?:[（(]?\s*[0-9]+\s*[)）]?)?\Z')
_LOCAL_PATH_LABEL = re.compile(r'^(?:下载位置|保存位置|本地路径|保存路径|存储位置)\s*[:：]\s*')
_DISPLAYED_SIZE = re.compile(r'([0-9]{1,12})(?:\.([0-9]{1,3}))?\s*([KMGT]?B)\Z')
_DISPLAYED_TIME = re.compile(r'[0-2][0-9]:[0-5][0-9]:[0-5][0-9]\Z')
_UNFINISHED_SUFFIXES = ('.part', '.tmp', '.crdownload', '.baiduyun.p.downloading', '.bdtmp', '.baiduyun.downloading')


def folder_source_budget(scope, *, unified):
    from dsh_download_receipt import HASH, checked_time, require

    size = scope.get('bytes')
    if type(size) is int and size > 0:
        return size
    evidence = scope.get('size_evidence') or {}
    policy = scope.get('capacity_policy_ref') or {}
    require(unified and 'bytes' in scope and size is None and isinstance(evidence, dict)
            and set(evidence) == {'kind', 'evidence_class', 'observed_at'}
            and evidence['kind'] == 'unknown'
            and evidence['evidence_class'] == 'normal_ui_official_folder_size_unavailable'
            and isinstance(policy, dict) and isinstance(policy.get('path'), str)
            and re.fullmatch(r'_exchange/control/decisions/transfer-[a-f0-9]{40}-elastic-capacity\.json', policy['path'])
            and isinstance(policy.get('sha256'), str) and HASH.fullmatch(policy['sha256']),
            '缺少母文件夹正式范围及下载容量依据')
    checked_time(evidence['observed_at'])
    return None


def local_folder_space(directory, source_budget, *, unified):
    if not ((source_budget is None and unified) or (type(source_budget) is int and source_budget > 0)):
        raise ValueError('缺少母文件夹正式下载容量依据')
    usage = shutil.disk_usage(directory)
    from workspace_storage import peak_budget
    components = [{'allocation_id': 'received_project', 'peak_bytes': source_budget}]
    if not unified:
        components.append({'allocation_id': 'legacy_staging_copy', 'peak_bytes': source_budget})
    budget = peak_budget(usage.free, components)
    required = None if budget['unknown_allocations'] else budget['required_free_bytes']
    if usage.free == 0:
        state = 'disk_full'
    elif required is not None and usage.free < required:
        state = 'insufficient'
    else:
        state = 'space_available'
    return {'state': state, 'free_bytes': usage.free, 'total_bytes': usage.total, 'required_bytes': required,
            'peak_budget': budget, 'cloud_capacity_included': False,
            'existing_runtime_included_in_volume_usage': True}


def windows_client():
    """Read the live interactive process and Authenticode record without starting anything."""
    if os.name != 'nt':
        raise ValueError('当前宿主不是已支持的 Windows 客户端环境')
    script = '''$ErrorActionPreference='Stop'
$desktop=(Get-Process -Id $PID).SessionId
$active=@(Get-Process -Name BaiduNetdisk -ErrorAction SilentlyContinue | Where-Object {$_.SessionId -eq $desktop})
if ($active.Count -ne 1) {exit 3}
$app=$active[0]
if ([System.IO.Path]::GetFileName($app.Path) -ne 'BaiduNetdisk.exe') {exit 4}
$signature=Get-AuthenticodeSignature -LiteralPath $app.Path
if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {exit 4}
$publisher=$signature.SignerCertificate.GetNameInfo('SimpleName',$false)
$engine=Join-Path (Split-Path -LiteralPath $app.Path) 'module/BrowserEngine/BaiduNetdiskUnite.exe'
$windows=@(Get-Process -Name BaiduNetdiskUnite -ErrorAction SilentlyContinue | Where-Object {
    $_.SessionId -eq $desktop -and $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -and $_.Path -eq $engine -and
    (Get-CimInstance -ClassName Win32_Process -Filter ('ProcessId='+$_.Id)).ParentProcessId -eq $app.Id
})
if ($windows.Count -gt 1) {
    $windows=@($windows | Where-Object {$_.MainWindowTitle -eq '百度网盘'})
    if ($windows.Count -ne 1) {exit 3}
}
$window=$app
if ($windows.Count -eq 1) {
    $window=$windows[0]
    $uiSignature=Get-AuthenticodeSignature -LiteralPath $window.Path
    if ($uiSignature.Status -ne 'Valid' -or $null -eq $uiSignature.SignerCertificate -or
        $uiSignature.SignerCertificate.GetNameInfo('SimpleName',$false) -ne $publisher) {exit 4}
}
if ($window.MainWindowHandle -eq 0 -or -not $window.MainWindowTitle) {exit 3}
$digest=(Get-FileHash -LiteralPath $app.Path -Algorithm SHA256).Hash.ToLowerInvariant()
$uiDigest=(Get-FileHash -LiteralPath $window.Path -Algorithm SHA256).Hash.ToLowerInvariant()
@{publisher=$publisher;binary_sha256=$digest;ui_binary_sha256=$uiDigest;
  version=$app.FileVersion;window=[string]$window.MainWindowHandle;pid=$window.Id} | ConvertTo-Json -Compress
'''
    windows = Path(os.environ['SystemRoot'])
    executable = windows / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    output = subprocess.run([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                             '[Console]::OutputEncoding=[Text.Encoding]::UTF8\n' + script],
                            env={key: value for key, value in os.environ.items() if key.lower() != 'psmodulepath'},
                            capture_output=True, text=True, encoding='utf-8', timeout=20, check=False,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    if output.returncode != 0:
        raise ValueError('未找到可核实的百度网盘官方客户端窗口')
    identity = json.loads(output.stdout)
    if (re.sub(r'[^\w\u4e00-\u9fff]', '', identity.get('publisher', '').lower()) not in _SIGNERS
            or not valid_client(identity)):
        raise ValueError('官方客户端的签名、版本或运行实例未得到核实')
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return identity
    main_windows = []

    def find_main_window(handle, _):
        if (win32process.GetWindowThreadProcessId(handle)[1] == identity['pid']
                and win32gui.IsWindowVisible(handle) and not win32gui.GetWindow(handle, win32con.GW_OWNER)
                and win32gui.GetClassName(handle) == 'Chrome_WidgetWin_1'
                and win32gui.GetWindowText(handle).strip() == '百度网盘'):
            main_windows.append(handle)

    win32gui.EnumWindows(find_main_window, None)
    if len(main_windows) == 1:
        identity['window'] = str(main_windows[0])
    return identity


def valid_client(value):
    return (isinstance(value, dict) and isinstance(value.get('binary_sha256'), str)
            and re.fullmatch(r'[a-f0-9]{64}', value['binary_sha256']) is not None
            and ('ui_binary_sha256' not in value or isinstance(value['ui_binary_sha256'], str)
                 and re.fullmatch(r'[a-f0-9]{64}', value['ui_binary_sha256']) is not None)
            and isinstance(value.get('version'), str) and 0 < len(value['version']) <= 80
            and isinstance(value.get('publisher'), str) and 0 < len(value['publisher']) <= 128
            and type(value.get('pid')) is int and value['pid'] > 0
            and isinstance(value.get('window'), str) and value['window'].isdigit() and int(value['window']) > 0)


def same_binary(first, second):
    return (valid_client(first) and valid_client(second)
            and all(first.get(key) == second.get(key) for key in ('binary_sha256', 'ui_binary_sha256', 'version', 'publisher')))


def client_transfer_observation(client, pane_id, row_id, state_id, path_id, progress_id=None):
    """Read the identified local transfer row only, through Windows UI Automation."""
    from dsh_download_receipt import require

    require(valid_client(client) and all(isinstance(value, str) and 0 < len(value) <= 180 and '\0' not in value
            for value in (pane_id, row_id, state_id, path_id)), '本机传输面板缺少唯一的客户端界面标识')
    require(len({pane_id, row_id, state_id, path_id}) == 4, '本机传输面板的界面标识冲突')
    require(progress_id is None or (isinstance(progress_id, str) and 0 < len(progress_id) <= 180
            and '\0' not in progress_id), '本机传输进度的界面标识无效')
    script = '''$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$UI=[Windows.Automation.AutomationElement]
function ByIdentity($From,[string]$Id,$Scope) {
    $Policy=[Windows.Automation.PropertyCondition]::new($UI::AutomationIdProperty,$Id)
    $Found=$From.FindAll($Scope,$Policy)
    if ($Found.Count -ne 1) {throw 'No unique accessible signed-client transfer element'}
    if ($Found[0].Current.ProcessId -ne [int]$env:WA_CLIENT_PID) {throw 'Unexpected transfer UI process'}
    return $Found[0]
}
function Value($Control) {
    $Pattern=$null
    if ($Control.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$Pattern)) {return $Pattern.Current.Value}
    return $Control.Current.Name
}
$Window=$UI::FromHandle([IntPtr]::new([long]$env:WA_CLIENT_WINDOW))
if ($Window.Current.ProcessId -ne [int]$env:WA_CLIENT_PID) {exit 3}
$Pane=ByIdentity $Window $env:WA_TRANSFER_PANE ([Windows.Automation.TreeScope]::Descendants)
$Row=ByIdentity $Pane $env:WA_TRANSFER_ROW ([Windows.Automation.TreeScope]::Children)
$State=ByIdentity $Row $env:WA_TRANSFER_STATE ([Windows.Automation.TreeScope]::Children)
$Path=ByIdentity $Row $env:WA_TRANSFER_PATH ([Windows.Automation.TreeScope]::Children)
$Progress=$null
if ($env:WA_TRANSFER_PROGRESS) {
    $Element=ByIdentity $Row $env:WA_TRANSFER_PROGRESS ([Windows.Automation.TreeScope]::Children)
    $Progress=Value $Element
}
@{state=(Value $State);path=(Value $Path);progress=$Progress} | ConvertTo-Json -Compress
'''
    environment = {**{key: value for key, value in os.environ.items() if key.lower() != 'psmodulepath'},
                   'WA_CLIENT_PID': str(client['pid']), 'WA_CLIENT_WINDOW': client['window'],
                   'WA_TRANSFER_PANE': pane_id, 'WA_TRANSFER_ROW': row_id, 'WA_TRANSFER_STATE': state_id,
                   'WA_TRANSFER_PATH': path_id, 'WA_TRANSFER_PROGRESS': progress_id or ''}
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                             '[Console]::OutputEncoding=[Text.Encoding]::UTF8\n' + script], env=environment,
                            capture_output=True, encoding='utf-8', timeout=15, check=False,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    require(result.returncode == 0, '签名客户端尚不能按唯一传输行读回状态和实际保存位置')
    values = json.loads(result.stdout)
    return {'state': _UI_STATES.get(values.get('state'), 'unknown'), 'path': values.get('path'),
            'progress_percent': _progress_percent(values.get('progress') or '')}


def _progress_percent(value):
    number = re.fullmatch(r'(\d{1,3})(?:\.\d{1,2})?\s*%', value)
    return int(number[1]) if number and int(number[1]) <= 100 else None


def _matches_local_path(text, expected):
    value = _LOCAL_PATH_LABEL.sub('', text.strip()).replace('/', '\\')
    exact = str(expected)
    return bool(re.match(r'^[A-Za-z]:\\', value) and value[0].lower() == exact[0].lower() and value[1:] == exact[1:])


def _accessible_transfer_row(client, expected):
    script = r'''$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$UI=[Windows.Automation.AutomationElement]
$Scope=[Windows.Automation.TreeScope]::Descendants
$Window=$UI::FromHandle([IntPtr]::new([long]$env:WA_CLIENT_WINDOW))
$ProcessId=[int]$env:WA_CLIENT_PID
if ($Window.Current.ProcessId -ne $ProcessId) {exit 3}
function Visible($Element) {
    return $Element.Current.ProcessId -eq $ProcessId -and -not $Element.Current.IsOffscreen
}
function Text($Element) {
    $Pattern=$null
    if ($Element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$Pattern)) {
        $Pattern.Current.Value
    }
    $Element.Current.Name
    $Element.Current.HelpText
}
$Types=[Windows.Automation.ControlType]
$Options=[Windows.Automation.OrCondition]::new(
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::ListItem),
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::DataItem))
$TabOptions=[Windows.Automation.OrCondition]::new(
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::TabItem),
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::Button))
$Tabs=@(foreach ($Tab in $Window.FindAll($Scope,$TabOptions)) {
    if ((Visible $Tab) -and $Tab.Current.Name -match '^(下载中|已完成)\s*(?:[（(]?\s*[0-9]+\s*[)）]?)?$') {
        $Matches[1]
    }
})
if ('下载中' -notin $Tabs -or '已完成' -notin $Tabs) {exit 3}
$Rows=@(foreach ($Row in $Window.FindAll($Scope,$Options)) {
    if (-not (Visible $Row)) {continue}
    $Texts=@(Text $Row; foreach ($Child in $Row.FindAll($Scope,[Windows.Automation.Condition]::TrueCondition)) {
        if (Visible $Child) {Text $Child}
    }) | Where-Object {$_} | Select-Object -Unique
    $Paths=@($Texts | Where-Object {
        $Path=($_ -replace '^(下载位置|保存位置|本地路径|保存路径|存储位置)\s*[:：]\s*','').Trim().Replace('/','\')
        $Path -ceq $env:WA_EXPECTED_TRANSFER_PATH
    })
    if ($Paths.Count -ne 1) {continue}
    @{values=@($Texts | Where-Object {$_ -in ($env:WA_TRANSFER_STATES -split ',') -or $_ -match '^\d{1,3}(\.\d{1,2})?\s*%$'});path=$Paths[0]}
})
if ($Rows.Count -ne 1) {exit 3}
$Rows[0] | ConvertTo-Json -Compress
'''
    environment = {**{key: value for key, value in os.environ.items() if key.lower() != 'psmodulepath'},
                   'WA_CLIENT_PID': str(client['pid']), 'WA_CLIENT_WINDOW': client['window'],
                   'WA_EXPECTED_TRANSFER_PATH': str(expected), 'WA_TRANSFER_STATES': ','.join(_VISIBLE_STATES)}
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result = subprocess.run([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                                 '[Console]::OutputEncoding=[Text.Encoding]::UTF8\n' + script], env=environment,
                                capture_output=True, text=True, encoding='utf-8', timeout=12, check=False,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None
    if result.returncode != 0:
        return None
    raw = json.loads(result.stdout)
    if not _matches_local_path(raw['path'], expected):
        return None
    return _exact_transfer_fields(raw['values'])


def _read_accessible_completed_rows(client, target):
    """Read the signed client's completed tab and only its exact candidate rows."""
    script = r'''$ErrorActionPreference='Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$UI=[Windows.Automation.AutomationElement]
$Scope=[Windows.Automation.TreeScope]::Descendants
$Window=$UI::FromHandle([IntPtr]::new([long]$env:WA_CLIENT_WINDOW))
$ProcessId=[int]$env:WA_CLIENT_PID
if ($Window.Current.ProcessId -ne $ProcessId) {exit 3}
function Text($Element) {
    $Value=$null
    if ($Element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$Value)) {
        $Value.Current.Value
    }
    $Element.Current.Name
    $Element.Current.HelpText
}
function Selected($Element) {
    $Selection=$null
    if ($Element.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern,[ref]$Selection)) {
        return $Selection.Current.IsSelected
    }
    $Toggle=$null
    if ($Element.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern,[ref]$Toggle)) {
        return $Toggle.Current.ToggleState -eq [Windows.Automation.ToggleState]::On
    }
    return $null
}
$Types=[Windows.Automation.ControlType]
$TabTypes=[Windows.Automation.OrCondition]::new(
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::TabItem),
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::Button))
$Tabs=@(foreach ($Tab in $Window.FindAll($Scope,$TabTypes)) {
    if ($Tab.Current.ProcessId -eq $ProcessId -and $Tab.Current.Name -match '^(下载中|已完成)\s*(?:[（(]?\s*[0-9]+\s*[)）]?)?$') {
        @{label=$Matches[1];selected=(Selected $Tab)}
    }
})
$Done=@($Tabs | Where-Object {$_.label -eq '已完成'})
$Active=@($Tabs | Where-Object {$_.label -eq '下载中'})
if ($Done.Count -ne 1 -or $Active.Count -ne 1) {exit 3}
$RowTypes=[Windows.Automation.OrCondition]::new(
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::ListItem),
    [Windows.Automation.PropertyCondition]::new($UI::ControlTypeProperty,$Types::DataItem))
$Elements=$Window.FindAll($Scope,$RowTypes)
if ($Elements.Count -gt 5000) {exit 3}
$Rows=@(foreach ($Row in $Elements) {
    if ($Row.Current.ProcessId -ne $ProcessId) {continue}
    $Cells=$Row.FindAll($Scope,[Windows.Automation.Condition]::TrueCondition)
    if ($Cells.Count -gt 64) {continue}
    $Texts=@(Text $Row; foreach ($Cell in $Cells) {
        if ($Cell.Current.ProcessId -eq $ProcessId) {Text $Cell}
    }) | Where-Object {$_ -and $_.Length -le 1024} | Select-Object -Unique
    $Paths=@($Texts | ForEach-Object {
        ($_ -replace '^(下载位置|保存位置|本地路径|保存路径|存储位置)\s*[:：]\s*','').Trim().Replace('/','\')
    })
    if ($env:WA_COMPLETED_MOTHER -cin $Texts -or $env:WA_COMPLETED_PARENT -cin $Texts -or
            $env:WA_COMPLETED_ABSOLUTE_PARENT -cin $Paths -or $env:WA_COMPLETED_ABSOLUTE_MOTHER -cin $Paths) {
        @{values=@($Texts)}
    }
})
if ($Rows.Count -gt 16) {exit 3}
@{complete_selected=($Done[0].selected -eq $true -and $Active[0].selected -ne $true);rows=$Rows} |
    ConvertTo-Json -Compress -Depth 5
'''
    environment = {key: value for key, value in os.environ.items() if key.lower() != 'psmodulepath'}
    environment.update(WA_CLIENT_PID=str(client['pid']), WA_CLIENT_WINDOW=client['window'],
                       WA_COMPLETED_MOTHER=target.name, WA_COMPLETED_PARENT=target.parent.name,
                       WA_COMPLETED_ABSOLUTE_PARENT=str(PureWindowsPath(target.parent)),
                       WA_COMPLETED_ABSOLUTE_MOTHER=str(PureWindowsPath(target)))
    executable = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        result = subprocess.run([str(executable), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                                 '[Console]::OutputEncoding=[Text.Encoding]::UTF8\n' + script], env=environment,
                                capture_output=True, timeout=5, check=False,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode == 0 and 0 < len(result.stdout) <= 65_536:
            return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def _exact_transfer_fields(texts):
    states = {_VISIBLE_STATES[text] for text in texts if text in _VISIBLE_STATES}
    progress = {number for text in texts if (number := _progress_percent(text)) is not None}
    if len(states) != 1 or len(progress) > 1:
        return None
    state = next(iter(states))
    number = next(iter(progress), None)
    if state == 'complete' and number not in (None, 100):
        return None
    return {'state': state, 'progress_percent': number}


def _ocr_boxes(ocr_rows, minimum):
    rows = []
    for box, value, confidence in ocr_rows:
        try:
            score = float(confidence)
            x, y = zip(*(tuple(map(float, point)) for point in box))
        except (TypeError, ValueError):
            continue
        left, top, right, bottom = min(x), min(y), max(x), max(y)
        if isinstance(value, str) and minimum <= score <= 1.0 and left < right and top < bottom:
            rows.append((left, top, right, bottom, value.strip()))
    return rows


def _visible_transfer_row(ocr_rows, expected):
    """Require one full path and one explicit status on the same visible transfer row."""
    rows = _ocr_boxes(ocr_rows, .90)
    paths = [row for row in rows if _matches_local_path(row[-1], expected)]
    if len(paths) != 1:
        return None
    path = paths[0]
    tabs = {label[1] for row in rows if row[3] < path[1] and (label := _VISIBLE_TABS.fullmatch(row[-1]))}
    if tabs != {'下载中', '已完成'}:
        return None
    top, bottom = path[1], path[3]
    same_row = [row[-1] for row in rows if row != path and (row[2] <= path[0] or row[0] >= path[2])
                and min(row[3], bottom) - max(row[1], top) >= .70 * max(row[3] - row[1], bottom - top)]
    if any(re.match(r'^[A-Za-z]:[\\/]', _LOCAL_PATH_LABEL.sub('', value)) for value in same_row):
        return None
    return _exact_transfer_fields(same_row)


def _capture_transfer_window(client):
    from ctypes import wintypes
    from PIL import Image
    import win32gui
    import win32process
    import win32ui

    from dsh_download_receipt import require

    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.OpenInputDesktop.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.GetUserObjectInformationW.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                ctypes.POINTER(wintypes.DWORD))
    user32.GetUserObjectInformationW.restype = wintypes.BOOL
    user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    user32.CloseDesktop.restype = wintypes.BOOL
    user32.SetThreadDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.PrintWindow.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
    user32.PrintWindow.restype = wintypes.BOOL
    user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
    user32.GetDpiForWindow.restype = wintypes.UINT
    hwnd = int(client['window'])
    with ExitStack() as cleanup:
        desktop = user32.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
        require(desktop, '未取得已解锁的官方客户端交互桌面')
        cleanup.callback(user32.CloseDesktop, desktop)
        name = ctypes.create_unicode_buffer(256)
        required = wintypes.DWORD()
        require(user32.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(required))
                and name.value.casefold() == 'default', '官方客户端像素核对须等待正常桌面解锁')
        dpi_context = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        require(dpi_context is not None, '无法读取实际 DPI 的官方客户端窗口')
        cleanup.callback(user32.SetThreadDpiAwarenessContext, dpi_context)

        def geometry():
            require(win32gui.IsWindowVisible(hwnd) and win32gui.GetForegroundWindow() == hwnd
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == client['pid'],
                    '官方客户端传输窗口必须仍在前景，且属于已验签的原进程')
            return win32gui.GetWindowRect(hwnd), user32.GetDpiForWindow(hwnd)

        rectangle, dpi = geometry()
        left, top, right, bottom = rectangle
        width, height = right - left, bottom - top
        require(dpi > 0 and 0 < width <= 7680 and 0 < height <= 4320, '官方客户端窗口范围无效')
        raw = win32gui.GetWindowDC(hwnd)
        require(bool(raw), '无法读取官方客户端窗口画面')
        cleanup.callback(win32gui.ReleaseDC, hwnd, raw)
        source = win32ui.CreateDCFromHandle(raw)
        cleanup.callback(source.DeleteDC)
        memory = source.CreateCompatibleDC()
        cleanup.callback(memory.DeleteDC)
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source, width, height)
        cleanup.callback(win32gui.DeleteObject, bitmap.GetHandle())
        selected = memory.SelectObject(bitmap)
        cleanup.callback(memory.SelectObject, selected)
        require(user32.PrintWindow(hwnd, memory.GetSafeHdc(), 2) and geometry() == (rectangle, dpi),
                '未得到同一验签窗口的实时传输画面')
        image = Image.frombytes('RGB', (width, height), bitmap.GetBitmapBits(True), 'raw', 'BGRX')
    return image, dpi


class NativeObservationUnavailable(ValueError):
    """The original task still lacks the client or local evidence needed for readback."""


def signed_visible_transfer_observation(client, expected_path, *, allow_visible_fallback=True):
    """Use the signed client's actual row instead of caller-provided status or path."""
    from dsh_download_receipt import require

    expected = PureWindowsPath(expected_path)
    require(valid_client(client) and re.fullmatch(r'[A-Za-z]:', expected.drive) and expected.is_absolute()
            and len(expected.parts) > 1 and '..' not in expected.parts, '缺少原下载尝试的实际本地位置')
    require(windows_client() == client, '官方客户端窗口已改变，先核对原下载尝试')
    observation = _accessible_transfer_row(client, expected)
    if observation is not None:
        evidence = {'method': 'signed_client_accessible_row'}
    else:
        if not allow_visible_fallback:
            raise NativeObservationUnavailable('后台控件未读到原传输行，保持原任务等待核对')
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR

        image, dpi = _capture_transfer_window(client)
        read = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        rows, _ = read(np.asarray(image), text_score=0.90)
        observation = _visible_transfer_row(rows or [], expected)
        evidence = {'method': 'signed_client_visible_row', 'dpi': dpi, 'frame_sha256': sha256(image.tobytes()).hexdigest()}
    require(windows_client() == client, '官方客户端在读回期间已变化')
    require(observation is not None, '官方传输行未显示同一原下载的完整落盘位置和明确状态')
    return {**observation, 'path': str(expected), 'evidence': evidence}


def _displayed_prefix(text, expected, minimum):
    if text == expected:
        return text
    clipped = re.fullmatch(r'(.+?)(?:\.{2,3}|…+)\Z', text)
    if clipped and len(clipped[1]) >= minimum and expected.startswith(clipped[1]):
        return clipped[1]
    return None


def _displayed_staging_parent_prefix(text, parent_name, *, allow_ocr_letter_l=False):
    if parent_name.startswith('rv_'):
        # The signed client uses a narrow column where OCR can read `_` as space and zero as O/o.
        match = re.fullmatch(r'rv[_ ]([0-9a-fOo]{7,64})(\.{2,3}|…+)?', text)
        if match:
            tail, ellipsis = match.groups()
            text = 'rv_' + tail.replace('O', '0').replace('o', '0') + (ellipsis or '')
        elif allow_ocr_letter_l and text.count('l') == 1:
            # A single impossible lowercase l is an observed OCR reading of the client's digit 1.
            match = re.fullmatch(r'rv[_ ]([0-9a-fl]{7,64})(\.\.{1,2}|…+)\Z', text)
            if match:
                text = 'rv_' + match[1].replace('l', '1') + match[2]
    prefix = _displayed_prefix(text, parent_name, 10)
    if prefix and re.fullmatch(r'(?:download-[a-f0-9]{1,40}|rv_[a-f0-9]{1,64})', prefix):
        return prefix
    return None


def _displayed_size_matches(label, actual_bytes):
    displayed = _DISPLAYED_SIZE.fullmatch(label)
    if not displayed:
        return False
    whole, fraction, unit = displayed.groups()
    fraction = fraction or ''
    resolution = Decimal(1).scaleb(-len(fraction))
    unit_size = 1024 ** ('B', 'KB', 'MB', 'GB', 'TB').index(unit)
    value = Decimal(f'{whole}.{fraction}' if fraction else whole)
    return (Decimal(actual_bytes) / unit_size).quantize(resolution, rounding=ROUND_HALF_UP) == value


def _row_time(label, reserved_at, now):
    if not _DISPLAYED_TIME.fullmatch(label):
        return None
    try:
        hours, minutes, seconds = map(int, label.split(':'))
        yesterday = (now - timedelta(days=1)).date()
        candidates = [now.replace(year=day.year, month=day.month, day=day.day, hour=hours, minute=minutes,
                                  second=seconds, microsecond=0) for day in (now.date(), yesterday)]
    except ValueError:
        return None
    matching = [t for t in candidates if reserved_at <= t <= now]
    return matching[0] if len(matching) == 1 else None


def _aligned(first, second):
    return min(first[3], second[3]) - max(first[1], second[1]) >= .60 * max(first[3] - first[1], second[3] - second[1])


def _client_colour(image, bounds, *, folder=False):
    left, top, right, bottom = (int(value) for value in bounds)
    left, top, right, bottom = max(0, left), max(0, top), min(image.width, right), min(image.height, bottom)
    if left >= right or top >= bottom:
        return False
    pixels = image.crop((left, top, right, bottom))
    if folder:
        return sum(red >= 180 and green >= 130 and red - green >= 15 and green - blue >= 40
                   for red, green, blue in pixels.getdata()) >= max(40, pixels.width * pixels.height // 6)
    # The inactive tab still renders its count in blue. Active text colours the label as well.
    return sum(blue >= 150 and blue - red >= 50 and blue - green >= 25
               for red, green, blue in pixels.getdata()) >= max(12, pixels.width * pixels.height // 8)


def _completed_row_evidence(image, ocr_rows, name, parent_name, sibling_names, local_bytes, created, reserved_at, now,
                            *, minimum=.76, diagnostics=None, allow_unmarked_title_prefix=False):
    checks = {} if diagnostics is None else diagnostics
    rows = _ocr_boxes(ocr_rows, minimum)
    tabs = {label: [row for row in rows if (match := _VISIBLE_TABS.fullmatch(row[-1])) and match[1] == label]
            for label in ('下载中', '已完成')}
    checks['tabs'] = {key: len(value) for key, value in tabs.items()}
    if any(len(tab) != 1 for tab in tabs.values()):
        return None
    downloading, completed = tabs['下载中'][0], tabs['已完成'][0]
    checks['tab_alignment'] = _aligned(downloading, completed) and downloading[2] < completed[0]
    checks['completed_tab_selected'] = _client_colour(image, completed[:4]) and not _client_colour(image, downloading[:4])
    if not checks['tab_alignment'] or not checks['completed_tab_selected']:
        return None
    candidates = []
    for row in rows:
        if row[1] < completed[3]:
            continue
        text = row[-1]
        prefix = _displayed_prefix(text, name, 16)
        if prefix:
            candidates.append((row, prefix, None))
        elif (parent_name.startswith('rv_') and text.endswith('.') and not text.endswith('..')
              and 24 <= len(text) - 1 < len(name) and name.startswith(text[:-1])):
            candidates.append((row, text[:-1], 'exact_clip_single_ocr_dot'))
        elif allow_unmarked_title_prefix and 32 <= len(text) < len(name) and name.startswith(text):
            candidates.append((row, text, 'exact_clip_without_ocr_ellipsis'))
    checks.update(title_matches=len(candidates), candidates=[])
    matched = []
    for title, title_prefix, title_reading in candidates:
        candidate = {}
        if len(checks['candidates']) < 3:
            checks['candidates'].append(candidate)
        height = title[3] - title[1]
        icon = (title[0] - 5 * height, title[1] - .65 * height, title[0] - .35 * height, title[3] + .55 * height)
        candidate['folder_icon'] = _client_colour(image, icon, folder=True)
        if not candidate['folder_icon']:
            continue
        right = [row for row in rows if row[0] >= title[2] and _aligned(row, title)]
        candidate['conflicting_status'] = any(_VISIBLE_STATES.get(row[-1]) not in (None, 'complete')
                                              or row[-1] in ('已取消', '失败', '重试') for row in right)
        if candidate['conflicting_status']:
            continue
        locations = [(row, fragment) for row in right if (fragment := _displayed_staging_parent_prefix(
            row[-1], parent_name, allow_ocr_letter_l=True))]
        sizes = [row for row in right if _DISPLAYED_SIZE.fullmatch(row[-1])]
        times = [row for row in right if _DISPLAYED_TIME.fullmatch(row[-1])]
        candidate.update(locations=len(locations), sizes=len(sizes), times=len(times))
        if len(locations) != 1 or len(sizes) != 1 or len(times) != 1:
            continue
        location, fragment = locations[0]
        size, stamp = sizes[0], times[0]
        row_at = _row_time(stamp[-1], reserved_at, now)
        if title_reading:
            # Weak OCR truncation markers need one matching version token in the whole signed frame.
            version_rows = sum(_displayed_staging_parent_prefix(row[-1], parent_name, allow_ocr_letter_l=True) is not None
                               for row in _ocr_boxes(ocr_rows, .70))
            minimum_version_digits = 12 if title_reading == 'exact_clip_without_ocr_ellipsis' else 8
            candidate['unique_unmarked_title_version'] = bool(
                fragment.startswith('rv_') and len(fragment[3:]) >= minimum_version_digits and version_rows == 1)
            if not candidate['unique_unmarked_title_version']:
                continue
        candidate.update(column_order=location[2] <= size[0] < size[2] <= stamp[0],
                         unique_parent=[entry for entry in sibling_names if entry.startswith(fragment)] == [parent_name],
                         bytes_match=_displayed_size_matches(size[-1], local_bytes), time_matches=row_at is not None,
                         birth_matches=row_at is not None and reserved_at <= created < row_at + timedelta(seconds=1))
        if not all(candidate[key] for key in ('column_order', 'unique_parent', 'bytes_match', 'time_matches', 'birth_matches')):
            continue
        matched.append({'title_prefix': title_prefix, 'staging_parent_prefix': fragment,
                        **({'title_reading': title_reading} if title_reading else {}),
                        'displayed_size': size[-1], 'client_row_time': row_at.isoformat()})
    checks['matching_rows'] = len(matched)
    return matched[0] if len(matched) == 1 else None


def _staged_folder_metadata(workspace, target):
    from dsh_download_receipt import no_links, require

    try:
        info = no_links(workspace, target)
    except FileNotFoundError as error:
        if not error.filename or Path(error.filename) != target:
            raise
        raise NativeObservationUnavailable('原母文件夹尚未落盘，保持原任务等待核对') from error
    born = getattr(info, 'st_birthtime', None)
    require(isinstance(born, (int, float)), '本机暂存母文件夹缺少可核对的创建时间')
    candidates = [entry.name for entry in target.parent.parent.iterdir()]
    stack = [target]
    total = files = 0
    unfinished = False
    while stack:
        for entry in stack.pop().iterdir():
            temporary = entry.name.casefold().endswith(_UNFINISHED_SUFFIXES)
            if stat.S_ISDIR(entry.lstat().st_mode):
                no_links(workspace, entry)
                require(not temporary, '本机仍有未完成的暂存文件')
                stack.append(entry)
            else:
                size = no_links(workspace, entry, file=True).st_size
                if temporary:
                    unfinished = True
                else:
                    total += size
                    files += 1
    if unfinished:
        raise NativeObservationUnavailable('本机仍有未完成的暂存文件，保持原任务等待核对')
    if not files or not total:
        raise NativeObservationUnavailable('本机尚无可核对的母文件夹实际来件，保持原任务等待核对')
    return candidates, total, files, datetime.fromtimestamp(born, tz=timezone.utc)


def _accessible_completed_row_evidence(snapshot, target, sibling_names, local_bytes, created, reserved, now):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('rows'), list):
        return None
    parent = target.parent.name
    if sibling_names.count(parent) != 1:
        return None
    expected_parent, expected_target = map(PureWindowsPath, (target.parent, target))
    matches = []
    for row in snapshot['rows']:
        values = row.get('values') if isinstance(row, dict) else None
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            return None
        fields = tuple(dict.fromkeys(value.strip() for value in values))
        locations = [value for value in fields if value == parent or _matches_local_path(value, expected_parent)
                     or _matches_local_path(value, expected_target)]
        if locations:
            matches.append((fields, locations))
    if len(matches) != 1:
        return None
    fields, locations = matches[0]
    states = {_UI_STATES[value] for value in fields if value in _UI_STATES}
    progress = {number for value in fields if (number := _progress_percent(value)) is not None}
    if (target.name not in fields or len(locations) != 1
            or states - {'complete'} or progress - {100} or any(value in ('已取消', '重试') for value in fields)
            or (snapshot.get('complete_selected') is not True and states != {'complete'})):
        return None
    sizes = [value for value in fields if _DISPLAYED_SIZE.fullmatch(value)]
    times = [value for value in fields if _DISPLAYED_TIME.fullmatch(value)]
    if len(sizes) != 1 or len(times) != 1 or not _displayed_size_matches(sizes[0], local_bytes):
        return None
    row_at = _row_time(times[0], reserved, now)
    if row_at is None or not reserved <= created < row_at + timedelta(seconds=1):
        return None
    return {'method': 'signed_client_accessible_completed_row', 'title_prefix': target.name,
            'staging_parent_prefix': parent, 'displayed_size': sizes[0], 'client_row_time': row_at.isoformat()}


def signed_completed_transfer_observation(client, expected_path, reserved_at, *, intake_binding=None,
                                          allow_visible_fallback=True):
    """Bind one signed Completed row to the fresh original staging tree without opening it."""
    from dsh_download_receipt import checked_time, require

    workspace = Path(__file__).resolve().parents[1]
    target = Path(expected_path)
    parent_name = target.parent.name
    if intake_binding is None:
        require(re.fullmatch(r'download-[a-f0-9]{40}', parent_name)
                and target == workspace / staging_path(parent_name, target.name), '只核对本次预留的原整项暂存路径')
    else:
        require(target == unified_folder_path(workspace, intake_binding, parent_name, target.name),
                '只核对本次预留的正式版本收件路径')
    reserved = checked_time(reserved_at) if isinstance(reserved_at, str) else reserved_at
    require(isinstance(reserved, datetime) and reserved.utcoffset() is not None, '原下载尝试时间不可核对')
    require(valid_client(client) and windows_client() == client, '官方客户端窗口已改变，先核对原下载尝试')
    snapshot = _read_accessible_completed_rows(client, target)
    observed = datetime.now(timezone.utc).astimezone()
    sibling_names, amount, files, created = _staged_folder_metadata(workspace, target)
    local = {'staging_files': files, 'staging_bytes': amount, 'staging_created_at': created.isoformat()}
    evidence = _accessible_completed_row_evidence(snapshot, target, sibling_names, amount, created, reserved, observed)
    if evidence is not None:
        require(windows_client() == client, '官方客户端在读回期间已变化')
        return {'state': 'complete', 'path': str(target), 'progress_percent': 100, 'evidence': {**evidence, **local}}

    if not allow_visible_fallback:
        raise NativeObservationUnavailable('后台控件未读到原任务的完成行，保持原任务等待核对')
    image, dpi = _capture_transfer_window(client)
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR

    observed = datetime.now(timezone.utc).astimezone()
    read = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
    rows, _ = read(np.asarray(image), text_score=.70)
    rows = rows or []
    facts = (image, rows, target.name, parent_name, sibling_names, amount, created, reserved, observed)
    formal = {}
    evidence = _completed_row_evidence(*facts, diagnostics=formal,
                                       allow_unmarked_title_prefix=intake_binding is not None)
    confidence, reading = .76, 'primary'
    relaxed = {}
    if evidence is None:
        lower_confidence = _completed_row_evidence(*facts, minimum=.70, diagnostics=relaxed)
        if intake_binding is not None and lower_confidence is not None:
            evidence, confidence, reading = lower_confidence, .70, 'unified_same_frame'
    require(windows_client() == client, '官方客户端在读回期间已变化')
    if evidence is None:
        diagnostic = json.dumps({'formal_76': formal, 'diagnostic_70': relaxed}, ensure_ascii=False, separators=(',', ':'))
        raise ValueError('签名客户端未读回同一原下载的唯一已完成母项、暂存位置、容量和时间。只读检查 ' + diagnostic)
    evidence.update(method='signed_client_completed_row', dpi=dpi, frame_sha256=sha256(image.tobytes()).hexdigest(),
                    ocr_minimum_confidence=confidence, ocr_reading=reading, **local)
    return {'state': 'complete', 'path': str(target), 'progress_percent': 100, 'evidence': evidence}


def verify_completed_staging_amount(observation, files, total_bytes):
    from dsh_download_receipt import require

    evidence = observation.get('observation_evidence')
    if not isinstance(evidence, dict) or evidence.get('method') not in (
            'signed_client_completed_row', 'signed_client_accessible_completed_row'):
        return
    require(observation.get('state') == 'complete'
            and type(evidence.get('staging_files')) is int and evidence['staging_files'] == files > 0
            and type(evidence.get('staging_bytes')) is int and evidence['staging_bytes'] == total_bytes > 0
            and isinstance(evidence.get('displayed_size'), str) and _displayed_size_matches(evidence['displayed_size'], total_bytes),
            '本地文件数量或字节数已与官方已完成行关联的本次暂存不同，须先核对原结果')


def safe_mother_name(mother):
    name = PureWindowsPath(mother)
    reserved = getattr(os.path, 'isreserved', lambda value: PureWindowsPath(value).is_reserved())
    return (name.parts == (mother,) and mother not in ('.', '..') and not reserved(mother)
            and not any(char in mother for char in '/\\:\0'))


def staging_path(task_id, mother):
    from dsh_download_receipt import ID, require

    require(ID.fullmatch(task_id) and safe_mother_name(mother), '下载目录名不安全')
    return STAGING + task_id + '/' + mother


def unified_folder_path(workspace, binding, version, mother):
    from dsh_download_receipt import require

    require(isinstance(binding, dict) and binding.get('layout') == UNIFIED_INTAKE_LAYOUT and isinstance(binding.get('root'), str)
            and isinstance(version, str) and re.fullmatch(r'rv_[a-f0-9]{64}', version)
            and isinstance(mother, str) and safe_mother_name(mother), '下载的统一来件身份或目录无效')
    root = workspace / binding['root']
    require(root != workspace and root.is_relative_to(workspace) and '..' not in root.relative_to(workspace).parts,
            '统一收件根越出当前 G 盘项目')
    return root / version / mother


def stable_local_file(workspace, path, *, size, fingerprint, verify_bytes=True, file_observation=None):
    from dsh_download_receipt import local_file

    if not verify_bytes and file_observation is not None:
        return local_file(workspace, path, size=size, fingerprint=fingerprint,
                          verify_bytes=False, file_observation=file_observation)
    if os.name != 'nt':
        return local_file(workspace, path, size=size, fingerprint=fingerprint, verify_bytes=verify_bytes)
    kernel = ctypes.WinDLL('Kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                       ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    create.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = (ctypes.c_void_p,)
    # A concurrent writer cannot coexist with a handle that shares only reads.
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ValueError('实收文件正在写入、不可读取或已被替换')
    try:
        return local_file(workspace, path, size=size, fingerprint=fingerprint, verify_bytes=verify_bytes)
    finally:
        close(handle)


def frozen_folder_progress(workspace, policy, auth, receipt, auth_ref, task_id, output, scope, targets, *,
                           verify_bytes=True, file_observation=None):
    from dsh_download_receipt import HASH, ID, TASKS, checked_time, no_links, require

    _, task_bytes = policy['pin']({'path': TASKS + task_id + '.json', 'sha256': receipt.get('task_sha256')},
                                  TASKS, 65_536, workspace)
    attempt_ref = receipt.get('attempt_ref')
    attempt, _ = policy['pin'](attempt_ref, ATTEMPTS, 65_536, workspace)
    mother, target_id = next(iter(targets.items()))
    unified = (auth.get('intake_binding') or {}).get('layout') == UNIFIED_INTAKE_LAYOUT
    budget = folder_source_budget(scope, unified=unified)
    staging = output if unified else staging_path(task_id, mother)
    require(attempt_ref['path'] == ATTEMPTS + task_id + '.json'
            and policy['keys_match'](attempt, schema_version=1, record_type='dedicated_folder_download_attempt',
                                     task_id=task_id, session_id=auth['session_id'], authorization_ref=auth_ref,
                                     task_sha256=sha256(task_bytes).hexdigest(), target_root_id=target_id,
                                     staging_folder=staging, output_folder=output, state='reserved')
            and same_binary(auth['client_identity'], attempt.get('client_identity')),
            '整目录下载缺少本次提交前原母项目的正式尝试记录')
    transfer = receipt.get('client_transfer')
    require(isinstance(transfer, dict) and policy['keys_match'](
                transfer, observation='official_windows_transfer_panel', scope='whole_project_folder',
                target_root_id=target_id, staging_folder=staging, output_folder=output, account_ref=auth['client_account_ref'])
            and same_binary(attempt['client_identity'], transfer.get('client_identity'))
            and isinstance(transfer.get('operation_id'), str) and ID.fullmatch(transfer['operation_id'])
            and transfer.get('state') in TRANSFER_STATES and transfer.get('folder_selected_without_listing') is True,
            '下载回执没有同一官方客户端、账号、原母项目和收件位置的传输记录')
    observation, _ = policy['pin'](transfer.get('observation_ref'), OBSERVATIONS, 65_536, workspace)
    require(policy['keys_match'](observation, schema_version=1, record_type='official_client_transfer_observation',
                                 attempt_ref=attempt_ref, task_id=task_id, operation_id=transfer['operation_id'],
                                 state=transfer['state'], staging_folder=staging)
            and same_binary(auth['client_identity'], observation.get('client_identity')),
            '下载回执与官方客户端本机传输行的实际读回不同')
    started, observed, changed, reserved = [checked_time(value) for value in (
        transfer.get('started_at'), receipt.get('observed_at'), transfer.get('progress_changed_at'), attempt.get('reserved_at'))]
    native_observed = checked_time(observation.get('observed_at'))
    require(checked_time(auth['confirmed_at']) <= reserved <= started <= changed <= native_observed <= observed <= datetime.now(timezone.utc),
            '客户端传输状态和原尝试的时间顺序不匹配')
    require(transfer['started_at'] == observation.get('started_at')
            and transfer['progress_changed_at'] == observation.get('progress_changed_at')
            and observation.get('scope') == 'whole_project_folder', '客户端实际状态与原母项传输时序不同')
    final_rows = transfer.get('closed_files')
    require(isinstance(final_rows, list) and len(final_rows) <= 30_000, '本机完成文件范围无效')
    local, checked, names = workspace / output, [], set()
    for row in final_rows:
        require(isinstance(row, dict) and policy['relative_file'](row.get('file'))
                and type(row.get('bytes')) is int and row['bytes'] >= 0
                and isinstance(row.get('sha256'), str) and HASH.fullmatch(row['sha256'])
                and row['file'].casefold() not in names and row.get('official_closed') is True
                and not row['file'].casefold().endswith(('.part', '.tmp', '.crdownload', '.baiduyun.p.downloading', '.bdtmp')),
                '本机文件缺少官方完成身份或仍是临时文件')
        names.add(row['file'].casefold())
        closed_at = checked_time(row.get('completed_at'))
        require(started <= closed_at and closed_at + timedelta(seconds=STABILITY_WINDOW_SECONDS) <= observed,
                '文件正式完成后尚未达到核验条件')
        if transfer['state'] != 'complete':
            closed_file_observation, _ = policy['pin'](row.get('observation_ref'), OBSERVATIONS, 65_536, workspace)
            require(policy['keys_match'](closed_file_observation, schema_version=1, record_type='official_client_transfer_observation',
                                         attempt_ref=attempt_ref, task_id=task_id, operation_id=transfer['operation_id'],
                                         scope='local_file', file=row['file'], state='complete', staging_folder=staging)
                    and row['completed_at'] == closed_file_observation.get('observed_at'), '部分实收文件缺少本机已完成的传输行')
        else:
            require(closed_at >= native_observed, '整项目本地文件的核验早于正式完成回证')
        options = {} if verify_bytes else {'verify_bytes': False, 'file_observation': file_observation}
        collected = stable_local_file(workspace, local / row['file'], size=row['bytes'], fingerprint=row['sha256'], **options)
        checked.append({'file': row['file'], **collected})
    total = sum(row['bytes'] for row in checked)
    require(budget is None or total <= budget, '实收范围越出原整项目的容量预算')
    verify_completed_staging_amount(observation, len(checked), total)
    state = transfer['state']
    if state == 'complete':
        expected_dirs = transfer.get('closed_directories')
        require(bool(checked) and transfer.get('all_children_completed') is True
                and transfer.get('pending_count') == 0 and transfer.get('failed_count') == 0
                and isinstance(expected_dirs, list) and len(expected_dirs) <= 30_000
                and all(policy['relative_file'](name) for name in expected_dirs)
                and len(expected_dirs) == len(set(name.casefold() for name in expected_dirs)),
                '客户端整项完成回证缺少零待办与零失败')
        actual = set()
        actual_dirs = set()
        # A display reads only the committed file list. New actions still verify the whole tree and bytes.
        directories = [local] if verify_bytes else []
        while directories:
            directory = directories.pop()
            no_links(workspace, directory)
            for path in directory.iterdir():
                if path.is_symlink() or not path.is_dir():
                    no_links(workspace, path, file=True)
                    actual.add(path.relative_to(local).as_posix().casefold())
                else:
                    no_links(workspace, path)
                    actual_dirs.add(path.relative_to(local).as_posix().casefold())
                    directories.append(path)
        require((not verify_bytes or actual == names and actual_dirs == {name.casefold() for name in expected_dirs})
                and (scope['size_evidence']['kind'] != 'exact_bytes' or total == scope['bytes']),
                '正式收件有未核文件，或实收文件集合与官方整项大小不同')
    result_state = {'complete': 'bytes_verified', 'failed': 'reconcile', 'unknown': 'reconcile',
                    'paused': 'blocked'}.get(state, 'pending')
    percent = observation.get('progress_percent')
    require(percent is None or type(percent) is int and 0 <= percent <= 100, '官方客户端的进度读回无效')
    stalled = state == 'running' and percent is not None and observed - changed >= timedelta(seconds=STALL_SECONDS)
    if stalled:
        result_state = 'stalled'
    if checked and state != 'complete':
        result_state = 'partial'
    return {'state': result_state, 'download_complete': state == 'complete', 'stable_scope_verified': bool(checked),
            'client_state': state, 'stalled': stalled, 'stable_bytes': total, 'progress_percent': percent,
            'files': sorted(checked, key=lambda row: row['file']),
            'progress': [{'file': row['file'], 'bytes': row['bytes'], 'state': 'bytes_verified'} for row in checked]}


def copy_closed_file(workspace, source, target, size, fingerprint):
    from dsh_download_receipt import local_file, no_links, require

    stable_local_file(workspace, source, size=size, fingerprint=fingerprint)
    for parent in (*reversed(target.parent.relative_to(workspace).parents), target.parent.relative_to(workspace)):
        directory = workspace / parent
        directory.mkdir(exist_ok=True)
        no_links(workspace, directory)
    if target.exists() or target.is_symlink():
        return local_file(workspace, target, size=size, fingerprint=fingerprint)
    with NamedTemporaryFile(dir=target.parent, prefix='.worldanalysis-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            with source.open('rb') as original:
                shutil.copyfileobj(original, stream)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            local_file(workspace, temporary, size=size, fingerprint=fingerprint)
            try:
                os.link(temporary, target)
            except FileExistsError:
                require(not target.is_symlink(), '已有正式来件需要先对账')
        finally:
            temporary.unlink(missing_ok=True)
    return local_file(workspace, target, size=size, fingerprint=fingerprint)
