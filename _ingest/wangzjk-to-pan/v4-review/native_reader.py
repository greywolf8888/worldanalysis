"""Launch the registered Windows reader for a resolved formal textbook."""

import os
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.parse import quote


OBSIDIAN_OPEN = 'obsidian://open?path='


class ReaderLaunchError(OSError):
    """An immediate, user-actionable error from the desktop handoff."""


def obsidian_href(path):
    return OBSIDIAN_OPEN + quote(path.as_posix(), safe='')


def registered_obsidian():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r'obsidian\shell\open\command') as key:
            command, _ = winreg.QueryValueEx(key, None)
        if isinstance(command, str):
            command = winreg.ExpandEnvironmentStrings(command)
    except OSError as error:
        raise ReaderLaunchError('Windows 未登记 Obsidian。请先在桌面启动 Obsidian，再回来重试。') from error
    match = re.match(r'\s*(?:"([^"]+)"|([^\s"]+))\s', command) if isinstance(command, str) else None
    executable = Path(match[1] or match[2]) if match else None
    if executable is None or not executable.is_absolute() or executable.name.lower() != 'obsidian.exe' or not executable.is_file():
        raise ReaderLaunchError('找不到已登记的 Obsidian 程序。请检查安装位置，再重试。')
    return executable


def visible_obsidian_title(stem, executable):
    from ctypes import WinDLL, WINFUNCTYPE, byref, create_unicode_buffer, wintypes

    windows = WinDLL('user32', use_last_error=True)
    processes = WinDLL('kernel32', use_last_error=True)
    callback_type = WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    windows.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    windows.IsWindowVisible.argtypes = (wintypes.HWND,)
    windows.IsIconic.argtypes = (wintypes.HWND,)
    windows.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, wintypes.INT)
    windows.GetWindowThreadProcessId.argtypes = (wintypes.HWND, wintypes.LPDWORD)
    processes.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    processes.OpenProcess.restype = wintypes.HANDLE
    processes.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, wintypes.LPDWORD)
    processes.CloseHandle.argtypes = (wintypes.HANDLE,)
    found = False

    @callback_type
    def matches(handle, _):
        nonlocal found
        if not windows.IsWindowVisible(handle) or windows.IsIconic(handle):
            return True
        caption = create_unicode_buffer(2048)
        windows.GetWindowTextW(handle, caption, len(caption))
        title_parts = caption.value.rsplit(' - ', 2)
        if len(title_parts) != 3 or title_parts[0] != stem or not re.fullmatch(r'Obsidian(?: \S+)?', title_parts[2]):
            return True
        process_id = wintypes.DWORD()
        windows.GetWindowThreadProcessId(handle, byref(process_id))
        process = processes.OpenProcess(0x1000, False, process_id)
        if not process:
            return True
        try:
            image = create_unicode_buffer(32_768)
            length = wintypes.DWORD(len(image))
            found = bool(processes.QueryFullProcessImageNameW(process, 0, image, byref(length))
                         and Path(image.value) == executable)
        finally:
            processes.CloseHandle(process)
        return not found

    windows.EnumWindows(matches, 0)
    return found


def wait_for_obsidian_title(stem, executable):
    deadline = monotonic() + 2.5
    try:
        while True:
            if visible_obsidian_title(stem, executable):
                return True
            remaining = deadline - monotonic()
            if remaining <= 0:
                return False
            sleep(min(0.15, remaining))
    except OSError:
        return False


def open_obsidian(path):
    """Submit a launch and report whether Windows showed the expected title."""
    if os.name != 'nt':
        raise ReaderLaunchError('请在运行此工作区的 Windows 电脑上打开教材。')
    executable = registered_obsidian()
    try:
        os.startfile(obsidian_href(path))
    except OSError as error:
        raise ReaderLaunchError('Windows 未能启动 Obsidian。请检查 Obsidian 安装，或打开教材位置。') from error
    return 'window_seen' if wait_for_obsidian_title(path.stem, executable) else 'requested'
