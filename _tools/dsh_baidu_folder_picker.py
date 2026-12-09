"""Select the exact Worldanalysis staging parent in the official Windows folder picker."""

import argparse
import ctypes
from ctypes import wintypes
import json
from pathlib import Path, PureWindowsPath
import re
import sys
import time

from dsh_baidu_client_download import STAGING, UNIFIED_INTAKE_LAYOUT
from dsh_download_receipt import no_links, require


PROJECT = Path(__file__).resolve().parents[1]
SELECT_FOLDER = {'选择文件夹', '选定文件夹', 'select folder'}
KEY_UP = 0x0002
KEY_UNICODE = 0x0004
PICKER_FOCUS_SETTLE_SECONDS = 0.8


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('flags', wintypes.DWORD),
                *((name, wintypes.HWND) for name in ('active', 'focus', 'capture', 'menu', 'move', 'caret')),
                ('caret_rect', wintypes.RECT)]


class KeyInput(ctypes.Structure):
    _fields_ = [('vk', wintypes.WORD), ('scan', wintypes.WORD), ('flags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]


class MouseInput(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('data', wintypes.DWORD),
                ('flags', wintypes.DWORD), ('time', wintypes.DWORD), ('extra', ctypes.c_size_t)]


class InputValue(ctypes.Union):
    _fields_ = [('key', KeyInput), ('mouse', MouseInput)]


class Input(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('value', InputValue)]


def staging_parent_path(value, *, task_id=None):
    path = Path(value)
    require(path.is_absolute(), '请选择已经登记的 G 盘原件目录')
    legacy = path.parent == PROJECT / STAGING and re.fullmatch(r'download-[a-f0-9]{40}', path.name)
    if not legacy or task_id is not None:
        import dsh_dedicated as dsh

        dsh.install_v4_import_path()
        if task_id is None:
            binding = dsh.intake_binding()
            require(binding.get('layout') == UNIFIED_INTAKE_LAYOUT and path == Path(binding['root']),
                    '客户端默认目录必须是当前登记的统一收件根')
        else:
            task, auth, _, _, _ = dsh.official_folder_attempt(task_id)
            binding = dsh.intake_binding(auth['intake_binding'])
            require(binding.get('layout') == UNIFIED_INTAKE_LAYOUT and task.get('intake_layout') == UNIFIED_INTAKE_LAYOUT
                    and task['staging_folder'] == task['source_folder']
                    and path == (PROJECT / task['source_folder']).parent and path.parent == Path(binding['root'])
                    and re.fullmatch(r'rv_[a-f0-9]{64}', path.name), '该对话框只允许选择本次已预留的固定版本目录')
    no_links(PROJECT, path)
    require(path.resolve(strict=True) == path, '暂存父目录与实际路径不同')
    return path


def wait_for(check, error, *, seconds=2.5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(.05)
    raise ValueError(error)


def choose_official_download_parent(hwnd, staging_parent, *, task_id=None):
    """Navigate and submit this native picker once. Verify the enclosing setting separately."""
    import win32con
    import win32gui
    import win32process
    from dsh_baidu_web_handoff import focus_official_download_client

    path = staging_parent_path(staging_parent, task_id=task_id)
    require(type(hwnd) is int and hwnd > 0 and win32gui.IsWindow(hwnd)
            and win32gui.GetClassName(hwnd) == '#32770', '未识别到官方客户端的原生选目录对话框')
    thread, original_pid = win32process.GetWindowThreadProcessId(hwnd)
    original_title = win32gui.GetWindowText(hwnd).strip()
    activation = focus_official_download_client(owned_window=hwnd)
    client = activation['client_identity']
    process = client['pid']
    root = int(client['window'])
    require(original_pid == process, '原生选目录窗口不属于本次已验签的客户端进程')
    require(activation.get('foreground') is not True or activation.get('active_window') == str(hwnd),
            '置前结果指向其他窗口，已停在原任务')
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.GetGUIThreadInfo.argtypes = (wintypes.DWORD, ctypes.POINTER(GuiThreadInfo))
    user32.GetGUIThreadInfo.restype = wintypes.BOOL
    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
    user32.SendInput.restype = wintypes.UINT
    user32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                                           wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t

    def current_dialog(*, allow_background=False):
        require(win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd), '原生选目录窗口已关闭或不可见')
        require(win32gui.GetClassName(hwnd) == '#32770', '原生选目录窗口类型已改变')
        current_thread, current_pid = win32process.GetWindowThreadProcessId(hwnd)
        require(current_pid == process, '原生选目录窗口的已验签进程已改变')
        require(current_thread == thread, '原生选目录窗口实例已改变')
        title = win32gui.GetWindowText(hwnd).strip()
        require(title == original_title and (win32gui.GetAncestor(hwnd, win32con.GA_ROOTOWNER) == root
                                             or title == '选择下载目录'), '原生选目录窗口标题或客户端归属已改变')
        foreground = win32gui.GetForegroundWindow() == hwnd
        require(allow_background or foreground, '原生选目录窗口失去前景，停在原任务核对')
        return foreground

    def send_message(handle, message, wparam=0, lparam=0):
        result = ctypes.c_size_t()
        require(user32.SendMessageTimeoutW(handle, message, wparam, lparam, win32con.SMTO_ABORTIFHUNG, 1500,
                                           ctypes.byref(result)), '原生选目录控件未确认响应，先核对现场')

    def control_text(handle):
        value = ctypes.create_unicode_buffer(1024)
        send_message(handle, win32con.WM_GETTEXT, len(value), ctypes.addressof(value))
        return value.value

    def focused_edit():
        current_dialog()
        details = GuiThreadInfo(size=ctypes.sizeof(GuiThreadInfo))
        require(user32.GetGUIThreadInfo(thread, ctypes.byref(details)), '无法核对原生选目录输入焦点')
        edit = details.focus
        if (edit and win32gui.IsChild(hwnd, edit) and win32gui.GetClassName(edit) == 'Edit'
                and win32process.GetWindowThreadProcessId(edit)[1] == process
                and win32gui.IsWindowVisible(edit) and win32gui.IsWindowEnabled(edit)
                and not win32gui.GetWindowLong(edit, win32con.GWL_STYLE) & win32con.ES_READONLY):
            return edit
        return None

    def keyboard(events, *, edit=None):
        current_dialog()
        require(edit is None or focused_edit() == edit, '地址输入焦点已变化')
        values = (Input * len(events))(*(Input(1, InputValue(key=KeyInput(vk, scan, flags))) for vk, scan, flags in events))
        require(user32.SendInput(len(values), values, ctypes.sizeof(Input)) == len(values),
                'Windows 未接收完整地址操作，先核对原对话框')

    def chord(modifier, key):
        return [(modifier, 0, 0), (key, 0, 0), (key, 0, KEY_UP), (modifier, 0, KEY_UP)]

    def is_select(handle):
        return (win32gui.GetClassName(handle) == 'Button' and win32gui.GetDlgCtrlID(handle) == 1
                and win32process.GetWindowThreadProcessId(handle)[1] == process
                and win32gui.IsWindowVisible(handle) and win32gui.IsWindowEnabled(handle)
                and re.sub(r'\(&[A-Za-z]\)', '', control_text(handle)).replace('&', '').strip().casefold() in SELECT_FOLDER)

    def folder_controls():
        if original_title != '选择下载目录':
            return None
        controls = {1090: [], 1152: [], 1: []}

        def collect(handle, unused):
            if win32gui.GetParent(handle) == hwnd and (identifier := win32gui.GetDlgCtrlID(handle)) in controls:
                controls[identifier].append(handle)
            return True

        win32gui.EnumChildWindows(hwnd, collect, None)
        if any(len(handles) != 1 for handles in controls.values()):
            return None
        label, edit, button = (controls[identifier][0] for identifier in (1090, 1152, 1))
        if (not all(win32process.GetWindowThreadProcessId(handle)[1] == process and win32gui.IsWindowVisible(handle)
                    for handle in (label, edit, button))
                or win32gui.GetClassName(label) != 'Static'
                or control_text(label).strip().replace('：', ':') != '文件夹:'
                or win32gui.GetClassName(edit) != 'Edit' or not win32gui.IsWindowEnabled(edit)
                or win32gui.GetWindowLong(edit, win32con.GWL_STYLE) & win32con.ES_READONLY or not is_select(button)):
            return None
        return label, edit, button

    def read_exact_folder(edit):
        current_dialog()
        return PureWindowsPath(control_text(edit)) == PureWindowsPath(path)

    wait_for(lambda: current_dialog(allow_background=True), '原生选目录窗口首次输入前未稳定置前',
             seconds=PICKER_FOCUS_SETTLE_SECONDS)
    original_controls = folder_controls()
    if original_controls:
        _, folder_edit, button = original_controls
        original_owner = win32gui.GetWindow(hwnd, win32con.GW_OWNER)

        def same_folder_controls():
            current_dialog()
            return (win32gui.GetWindow(hwnd, win32con.GW_OWNER) == original_owner
                    and folder_controls() == original_controls)

        value = ctypes.create_unicode_buffer(str(path))
        require(same_folder_controls(), '原生文件夹输入框或选择按钮已变化')
        current_dialog()
        send_message(folder_edit, win32con.WM_SETTEXT, 0, ctypes.addressof(value))
        require(same_folder_controls() and read_exact_folder(folder_edit), '文件夹输入框未精确读回本次预留 G 盘路径')
        require(staging_parent_path(path, task_id=task_id) == path, '本次预留 G 盘路径已变化')
        require(same_folder_controls() and read_exact_folder(folder_edit)
                and same_folder_controls(), '提交前文件夹输入框、路径或选择按钮已变化')
    else:
        keyboard(chord(win32con.VK_MENU, ord('D')))
        address = wait_for(focused_edit, 'Alt+D 后未找到该对话框的实际地址输入框')
        require(PureWindowsPath(control_text(address)).is_absolute(), '当前 Edit 未显示实际文件夹地址')
        utf16 = str(path).encode('utf-16-le')
        units = [int.from_bytes(utf16[index:index + 2], 'little') for index in range(0, len(utf16), 2)]
        unicode_keys = [(0, unit, flags) for unit in units for flags in (KEY_UNICODE, KEY_UNICODE | KEY_UP)]
        keyboard(chord(win32con.VK_CONTROL, ord('A')) + unicode_keys, edit=address)
        wait_for(lambda: focused_edit() == address and PureWindowsPath(control_text(address)) == PureWindowsPath(path),
                 '实际地址框未精确读回本次预留 G 盘路径')
        keyboard([(win32con.VK_RETURN, 0, 0), (win32con.VK_RETURN, 0, KEY_UP)], edit=address)
        wait_for(lambda: focused_edit() != address, '原生目录导航未确认完成，请保持原对话框')
        keyboard(chord(win32con.VK_MENU, ord('D')))
        address = wait_for(focused_edit, '导航后未能重新核对实际地址框')
        require(read_exact_folder(address), '原生对话框未实际进入本次 G 盘暂存位置')
        buttons = []

        def find_select(handle, unused):
            if is_select(handle):
                buttons.append(handle)
            return True

        win32gui.EnumChildWindows(hwnd, find_select, None)
        require(len(buttons) == 1 and staging_parent_path(path, task_id=task_id) == path,
                '没有找到唯一可核对的原生「选择文件夹」按钮')
        button = buttons[0]
        current_dialog()
        require(focused_edit() == address and read_exact_folder(address)
                and win32gui.IsChild(hwnd, button) and is_select(button), '提交前原生对话框的地址或按钮已变化')
    uncertain = '选择结果未知，请回读官方客户端设置，勿重复点击'
    current_dialog()
    try:
        send_message(button, win32con.BM_CLICK)
    except ValueError as error:
        raise ValueError(uncertain) from error
    wait_for(lambda: not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd), uncertain)
    return {'staging_parent': str(path), 'picker_closed': True, 'client_setting_readback_required': True}


def dismiss_optional_download_picker(hwnd):
    """Close only the signed client's separate optional directory picker."""
    import win32con
    import win32gui
    import win32process
    from dsh_baidu_client_download import windows_client

    client = windows_client()
    require(win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd)
            and win32gui.GetClassName(hwnd) == '#32770'
            and win32gui.GetWindowText(hwnd).strip() == '选择下载目录'
            and win32process.GetWindowThreadProcessId(hwnd)[1] == client['pid'],
            '当前窗口不是已验签客户端的可选目录选择器')
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    wait_for(lambda: not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd),
             '目录选择器关闭结果未知，先读回原窗口')
    return {'picker_closed': True, 'destination_changed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('hwnd', type=int)
    parser.add_argument('staging_parent', nargs='?')
    parser.add_argument('--dismiss-unchanged', action='store_true')
    parser.add_argument('--task-id', help='仅用于已预留的统一收件版本目录')
    args = parser.parse_args()
    if args.dismiss_unchanged == (args.staging_parent is not None) or (args.dismiss_unchanged and args.task_id):
        parser.error('选择一个 G 盘位置，或关闭独立的可选目录选择器')
    try:
        result = (dismiss_optional_download_picker(args.hwnd) if args.dismiss_unchanged
                  else choose_official_download_parent(args.hwnd, args.staging_parent, task_id=args.task_id))
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
