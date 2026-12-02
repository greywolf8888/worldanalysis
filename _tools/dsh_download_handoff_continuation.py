"""One pre-confirmation recovery for the exact reserved official web handoff."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re

import dsh_dedicated as dsh
from dsh_baidu_client_download import ATTEMPTS, CLIENT_RECEIPT_TYPE, OBSERVATIONS, PROVIDER, same_binary, windows_client
from dsh_download_receipt import (DIRECT_REFERENCE, DOWNLOAD_CONFIRMATION_SECONDS, SINGLE_WORK_ORDER, TASKS,
                                  checked_time, latest_receipt, no_links, require, verify_download_receipt)


DOWNLOAD_ID = re.compile(r'download-[a-f0-9]{40}\Z')


def pinned_dispatch(task_id, suffix):
    path = dsh.DISPATCH_LOCK.parent / f'{task_id}.{suffix}.json'
    raw = dsh.read_record_bytes(path, 65_536)
    return {'path': path.relative_to(dsh.PROJECT).as_posix(), 'sha256': sha256(raw).hexdigest()}, json.loads(raw)


def original_download(task_id):
    require(isinstance(task_id, str) and DOWNLOAD_ID.fullmatch(task_id), '下载任务身份无效。')
    task, auth, attempt, auth_ref, attempt_ref = dsh.official_folder_attempt(task_id)
    task_ref = {'path': f'{TASKS}{task_id}.json', 'sha256': attempt['task_sha256']}
    accepted_ref, accepted = pinned_dispatch(task_id, 'accepted')
    dispatch_ref, dispatch = pinned_dispatch(task_id, 'attempt')
    session = task['session_id']
    require(accepted.get('accepted') is True and accepted.get('kind') == dispatch.get('kind') == 'dedicated_download'
            and all(row.get('taskId') == task_id and row.get('sha256') == task_ref['sha256']
                    and row.get('sessionId') == session for row in (accepted, dispatch))
            and type(accepted.get('cursorBefore')) is int and accepted['cursorBefore'] == dispatch.get('cursorBefore')
            and checked_time(dispatch.get('at')) <= checked_time(accepted.get('at')) <= checked_time(attempt['reserved_at'])
            and auth.get('direct_user_validity') == SINGLE_WORK_ORDER
            and auth.get('folder_initiation') == task.get('folder_initiation') == dsh.WEB_FOLDER_HANDOFF
            and attempt.get('state') == 'reserved' and len(task['target_roots']) == 1
            and next(iter(task['target_roots'].values())) == attempt.get('target_root_id')
            and task.get('staging_folder') == task.get('source_folder') == auth.get('output_folder')
            and attempt.get('staging_folder') == attempt.get('output_folder') == task['source_folder'],
            '续接只用于同一已接收的官网母项下载预留。')
    return task, auth, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref, accepted_ref


def verify_no_start(policy, task, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref, accepted_ref,
                    evidence_ref, now):
    from dsh_download_handoff_incident import validate_original_handoff_incident

    task_id = task['task_id']
    location = OBSERVATIONS + task_id + '-handoff-no-start.json'
    require(isinstance(evidence_ref, dict) and evidence_ref.get('path') == location,
            '缺少同一项的客户端下载未开始回证。')
    evidence, _ = policy.pin(evidence_ref, OBSERVATIONS, 65_536, dsh.PROJECT)
    counts = {'original_website_click_count': 1, 'native_confirmation_count': 0,
              'expected_popup_matches': 0, 'active_matches': 0, 'completed_matches': 0}
    require(policy.keys_match(evidence, schema_version=1, record_type='official_client_folder_handoff_no_start',
                              state='verified', task_id=task_id, task_ref=task_ref, authorization_ref=auth_ref,
                              attempt_ref=attempt_ref, session_id=task['session_id'],
                              target_root_id=attempt['target_root_id'], wrong_popup_cancelled=True)
            and evidence.get('producer') in ('dsh', 'codex-control')
            and evidence.get('wrong_popup_cancelled') is True
            and all(type(evidence.get(key)) is int and evidence[key] == value for key, value in counts.items())
            and same_binary(attempt['client_identity'], evidence.get('client_identity')),
            '客户端下载未开始的回证与原母项不符。')
    trace_location = OBSERVATIONS + task_id + '-handoff-original-trace.json'
    trace_ref = evidence.get('original_trace')
    require(isinstance(trace_ref, dict) and trace_ref.get('path') == trace_location,
            '缺少同一项的原宿主操作记录。')
    trace, _ = policy.pin(trace_ref, OBSERVATIONS, 65_536, dsh.PROJECT)
    validation = trace.get('validation')
    require(policy.keys_match(validation, schema_version=1, record_type='official_download_handoff_incident_evidence',
                              task_id=task_id, session_id=task['session_id'], task_ref=task_ref,
                              authorization_ref=auth_ref, original_attempt_ref=attempt_ref,
                              dispatch_attempt_ref=dispatch_ref, dispatch_accepted_ref=accepted_ref,
                              native_confirmation_sent=False, active_download_count=0,
                              requested_row_visible_in_completed=False)
            and isinstance(validation.get('event_refs'), dict),
            '原宿主操作记录与本项的任务、预留或派发不同。')
    sequences = {role: row.get('seq') for role, row in validation['event_refs'].items() if isinstance(row, dict)}
    observed_trace = validate_original_handoff_incident(dsh.PROJECT, task_id=task_id,
                                                        old_target_id=trace.get('old_target_id'),
                                                        old_name_prefix=trace.get('old_name_prefix'),
                                                        original_event_seqs=sequences)
    require(observed_trace == validation, '原宿主操作记录未能按原事件逐条读回。')
    observed = checked_time(evidence.get('observed_at'))
    require(checked_time(attempt['reserved_at']) <= checked_time(validation.get('readback_observed_at')) <= observed <= now,
            '客户端下载未开始的回证已经过期或时序有误。')
    require(latest_receipt(dsh.PROJECT, task_id, PROVIDER) is None, '本项已有下载回证，请沿原记录核对。')
    directory = dsh.PROJECT / OBSERVATIONS
    no_links(dsh.PROJECT, directory)
    evidence_names = {Path(location).name, Path(trace_location).name}
    require(not any(file.name not in evidence_names for file in directory.glob(task_id + '-*.json')),
            '本项已有其他客户端观察，须先沿原记录核对。')
    parent = (dsh.PROJECT / task['staging_folder']).parent
    no_links(dsh.PROJECT, parent)
    require(not any(parent.iterdir()), '本项收件目录已有内容，须先对账。')
    return parent, observed


def register_download_handoff_continuation(task_id, evidence_ref, user_message_reference, confirmed_at):
    """Register one direct continuation with its independently verified no-start evidence."""
    require(isinstance(user_message_reference, str) and DIRECT_REFERENCE.fullmatch(user_message_reference),
            '缺少本次续接的实际用户指令引用。')
    dsh.install_v4_import_path()
    from transfer_requests import local_desktop_job

    with local_desktop_job(dsh.PROJECT):
        task, auth, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref, accepted_ref = original_download(task_id)
        now = datetime.now(timezone.utc)
        confirmed = checked_time(confirmed_at)
        require(checked_time(attempt['reserved_at']) <= confirmed <= now
                and user_message_reference != auth.get('user_message_reference')
                and (now - confirmed).total_seconds() <= DOWNLOAD_CONFIRMATION_SECONDS,
                '本次须使用原尝试之后仍有效的续接指令。')
        verify_no_start(dsh.transfer_policy(), task, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref, accepted_ref,
                        evidence_ref, now)
        name = task_id + '-handoff-continuation'
        record = {'schema_version': 1, 'record_type': 'user_folder_download_handoff_continuation',
                  'producer': 'codex-control', 'record_id': name, 'state': 'confirmed', 'execution_allowed': False,
                  'confirmation_actor': 'user', 'task_id': task_id, 'task_ref': task_ref, 'authorization_ref': auth_ref,
                  'attempt_ref': attempt_ref, 'dispatch_ref': dispatch_ref, 'accepted_ref': accepted_ref,
                  'evidence_ref': evidence_ref, 'user_message_reference': user_message_reference,
                  'confirmed_at': confirmed_at}
        try:
            dsh.create_record(dsh.PROJECT / ATTEMPTS / (name + '.json'), record)
        except FileExistsError:
            pass
        _, continuation_ref, existing = dsh.task_file(name, ATTEMPTS, limit=65_536)
        require(existing == record, '原续接决定与本次指令不同，请先对账。')
        return {'task_id': task_id, 'continuation_ref': continuation_ref}


def admit_download_handoff_once(task_id):
    """Consume the exact continuation before a website handoff; still require the matching native popup."""
    dsh.install_v4_import_path()
    from transfer_requests import local_desktop_job

    with local_desktop_job(dsh.PROJECT):
        task, auth, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref, accepted_ref = original_download(task_id)
        now = datetime.now(timezone.utc)
        name = task_id + '-handoff-continuation'
        _, continuation_ref, continuation = dsh.task_file(name, ATTEMPTS, limit=65_536)
        user_ref = continuation.get('user_message_reference')
        confirmed = checked_time(continuation.get('confirmed_at'))
        policy = dsh.transfer_policy()
        require(policy.keys_match(continuation, schema_version=1, record_type='user_folder_download_handoff_continuation',
                                  producer='codex-control', record_id=name, state='confirmed', execution_allowed=False,
                                  confirmation_actor='user', task_id=task_id, task_ref=task_ref,
                                  authorization_ref=auth_ref, attempt_ref=attempt_ref, dispatch_ref=dispatch_ref,
                                  accepted_ref=accepted_ref)
                and continuation.get('execution_allowed') is False and isinstance(user_ref, str)
                and DIRECT_REFERENCE.fullmatch(user_ref) and user_ref != auth.get('user_message_reference')
                and checked_time(attempt['reserved_at']) <= confirmed <= now
                and (now - confirmed).total_seconds() <= DOWNLOAD_CONFIRMATION_SECONDS,
                '缺少仍有效的同项续接决定。')
        spent_id = task_id + '-handoff-continued'
        spent_scope = {'schema_version': 1, 'record_type': 'dedicated_folder_download_handoff_admission',
                       'producer': 'codex-control', 'record_id': spent_id, 'state': 'reserved', 'task_id': task_id,
                       'continuation_ref': continuation_ref, 'task_ref': task_ref, 'authorization_ref': auth_ref,
                       'attempt_ref': attempt_ref}
        watch = {'task_id': task_id, 'action': 'watch_existing_only', 'attempt_ref': attempt_ref}
        try:
            _, _, existing = dsh.task_file(spent_id, ATTEMPTS, limit=65_536)
        except FileNotFoundError:
            pass
        else:
            require(policy.keys_match(existing, **spent_scope), '本次续接预留存在但身份不同，须先对账。')
            return watch
        parent, no_start_observed = verify_no_start(policy, task, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref,
                                                   accepted_ref,
                                                   continuation['evidence_ref'], now)
        binding = dsh.read_desktop_binding()
        desktop = dsh.desktop_preflight()['session']
        route = policy.execution_route()
        transfer_ref = auth['transfer_task_ref']
        transfer_id = Path(transfer_ref['path']).stem
        _, current_transfer_ref, transfer = dsh.task_file(transfer_id, policy.TASKS, limit=65_536)
        session, browser = dsh.grouped_download_binding(policy, current_transfer_ref, transfer, route)
        require(transfer_ref == current_transfer_ref and task['session_id'] == binding['session_id'] == session
                and route.get('revision') == task['route_revision'] == auth['route_revision']
                and task['browser_binding'] == browser and desktop.get('state') == 'busy'
                and desktop.get('role_verified') is True and desktop.get('identity_verified') is True
                and same_binary(windows_client(), task['client_identity']), '专用会话、归属或验签客户端已变化。')
        progress = verify_download_receipt(dsh.PROJECT, authorization_ref=auth_ref, transfer_task_ref=transfer_ref,
                                           expected_session=session, for_execution_gate=True)
        queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
        require(dsh.download_stage_gate(policy, queue, route, progress['execution_scope']) == 'awaiting_verified_runner',
                '平台或旧队列状态改变，须核对原暂停。')
        scope = auth['download_readback_scope']
        runner_ref = dsh.latest_saved_download_runner_ref(policy, scope, auth['runner_receipt_ref'])
        dsh.verify_current_download_runner(auth, policy, binding, clock=now)
        require(runner_ref == dsh.latest_saved_download_runner_ref(policy, scope, auth['runner_receipt_ref']),
                '客户端验签回证在核对期间变化。')
        runner, _ = policy.pin(runner_ref, policy.RECEIPTS, 65_536, dsh.PROJECT)
        observed = checked_time(runner['result'][CLIENT_RECEIPT_TYPE]['observed_at'])
        require(max(no_start_observed, confirmed) <= observed <= now,
                '续接缺少本次读回与授权之后的验签客户端回证。')
        require(dsh.download_folder_space(task_id)['state'] == 'space_available', '实际收件卷空间不足。')

        spent = {**spent_scope, 'runner_receipt_ref': runner_ref, 'observed_at': now.isoformat()}
        try:
            dsh.create_record(dsh.PROJECT / ATTEMPTS / (spent_id + '.json'), spent)
        except FileExistsError:
            _, _, existing = dsh.task_file(spent_id, ATTEMPTS, limit=65_536)
            require(policy.keys_match(existing, **spent_scope), '本次续接预留存在但身份不同，须先对账。')
            return watch
        _, admission_ref, installed = dsh.task_file(spent_id, ATTEMPTS, limit=65_536)
        require(installed == spent, '本次续接预留未读回，须先对账。')
        return {'task_id': task_id, 'action': 'continue_once', 'attempt_ref': attempt_ref, 'admission_ref': admission_ref,
                'runner_receipt_ref': runner_ref, 'staging_parent': str(parent)}


def _require_native_resume(request_ref, task, resume_control_ref, previous_user_refs, handoff_time):
    from transfer_requests import ACTIONS, batch_control_status, read_record

    request_id = Path(request_ref['path']).stem
    control, actual_ref = read_record(dsh.PROJECT, ACTIONS, request_id + '-batch-continuation')
    state = batch_control_status(dsh.PROJECT, request_id)
    evidence = control.get('control_evidence')
    require(actual_ref == resume_control_ref and control.get('request_ref') == request_ref
            and control.get('state') == 'active' and state == {'paused': False, 'revision': control.get('revision')}
            and type(control.get('revision')) is int and control['revision'] >= 2
            and isinstance(evidence, dict) and evidence.get('source') == 'codex-user-resume'
            and evidence.get('task_id') == task['task_id'] and evidence.get('session_id') == task['session_id']
            and isinstance(evidence.get('pause_event_ref'), str)
            and re.fullmatch('codex-tool:exec-' + dsh.DSH_UUID, evidence['pause_event_ref'])
            and isinstance(evidence.get('user_message_reference'), str)
            and DIRECT_REFERENCE.fullmatch(evidence['user_message_reference'])
            and evidence['user_message_reference'] not in previous_user_refs
            and handoff_time <= checked_time(evidence.get('paused_at')) <= checked_time(evidence.get('observed_at'))
            <= checked_time(control.get('observed_at')) <= datetime.now(timezone.utc),
            '原请求暂停尚未按当前归还记录恢复，或控制状态已变化。')


def _native_confirmation_context(policy, task, auth, attempt, auth_ref, *, current_client=None):
    route = policy.execution_route()
    transfer_ref = auth['transfer_task_ref']
    transfer_id = Path(transfer_ref['path']).stem
    _, exact_transfer, transfer = dsh.task_file(transfer_id, policy.TASKS, limit=65_536)
    session, browser = dsh.grouped_download_binding(policy, exact_transfer, transfer, route)
    binding = dsh.read_desktop_binding()
    desktop = dsh.desktop_preflight()['session']
    require(exact_transfer == transfer_ref and session == task['session_id'] == binding['session_id']
            and browser == task['browser_binding'] and route.get('revision') == task['route_revision'] == auth['route_revision']
            and desktop.get('state') == 'ready' and desktop.get('read_only_ready') is True
            and desktop.get('role_verified') is True and desktop.get('identity_verified') is True,
            '原任务归属变化或原专用会话仍被占用。')
    progress = verify_download_receipt(dsh.PROJECT, authorization_ref=auth_ref, transfer_task_ref=transfer_ref,
                                       expected_session=session, for_execution_gate=True)
    queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
    require(dsh.download_stage_gate(policy, queue, route, progress['execution_scope'], in_dispatch=True)
            == 'awaiting_verified_runner',
            '平台暂停或本机下载占用已变化。')
    client = windows_client()
    require(client == (current_client or attempt['client_identity']) and same_binary(client, task['client_identity']),
            '原确认窗所在的验签客户端实例已变化。')
    return transfer['inputs']['transfer_request_ref'], session, browser, route['revision'], client


def _require_signed_confirmation_window(client, dialog):
    import win32con
    import win32gui
    import win32process

    main = int(client['window'])
    require(win32gui.IsWindow(dialog) and win32gui.IsWindowVisible(dialog)
            and win32process.GetWindowThreadProcessId(dialog)[1] == client['pid']
            and win32gui.GetClassName(dialog) == 'Chrome_WidgetWin_1'
            and win32gui.GetWindowText(dialog).strip() in ('下载', '设置下载路径', '设置下载存储路径'),
            '原生确认窗的签名进程、窗口类型或标题已变化。')
    owner = dialog
    for _ in range(8):
        owner = win32gui.GetWindow(owner, win32con.GW_OWNER)
        if owner == main:
            return
        if not owner:
            break
    raise ValueError('原生确认窗没有可核对的签名客户端所有者。')


def _require_no_native_download(task_id, parent):
    require(latest_receipt(dsh.PROJECT, task_id, PROVIDER) is None, '本项已有下载回证，请沿原记录核对。')
    observations = dsh.PROJECT / OBSERVATIONS
    no_links(dsh.PROJECT, observations)
    historical = {task_id + suffix for suffix in ('-handoff-no-start.json', '-handoff-original-trace.json')}
    require(not any(path.name not in historical for path in observations.glob(task_id + '-*.json')),
            '本项已有其他传输观察，请沿原记录核对。')
    no_links(dsh.PROJECT, parent)
    require(not any(parent.iterdir()), '本项接收位置已占用，请先对账。')


def _current_windows_boot():
    import ctypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetTickCount64.restype = ctypes.c_uint64
    return datetime.now(timezone.utc) - timedelta(milliseconds=kernel.GetTickCount64())


def _require_no_current_confirmation(client):
    import win32gui
    import win32process

    dialogs = []

    def visit(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == client['pid']
                and win32gui.GetClassName(hwnd) == 'Chrome_WidgetWin_1'
                and win32gui.GetWindowText(hwnd).strip() in ('下载', '设置下载路径', '设置下载存储路径')):
            dialogs.append(hwnd)
        return True

    win32gui.EnumWindows(visit, None)
    require(not dialogs, '已出现客户端下载确认窗，先核对本次原尝试。')


def _require_interactive_windows():
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL('user32', use_last_error=True)
    user.OpenInputDesktop.restype = wintypes.HANDLE
    user.GetUserObjectInformationW.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    user.CloseDesktop.argtypes = (wintypes.HANDLE,)
    desktop = user.OpenInputDesktop(0, False, 1)
    require(bool(desktop), '交互桌面尚未归还，下载交接保留原断点。')
    try:
        name = ctypes.create_unicode_buffer(128)
        length = wintypes.DWORD()
        require(user.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(length))
                and name.value == 'Default', 'Windows 仍处于锁屏或非交互桌面，已保留原断点。')
    finally:
        user.CloseDesktop(desktop)


def admit_rebooted_handoff_once(task_id):
    """Reopen one lost, unsubmitted handoff of the same download after a proven Windows reboot."""
    from dsh_download_handoff_incident import verify_abandoned_handoff

    dsh.install_v4_import_path()
    from transfer_requests import ACTIONS, local_desktop_job, read_record

    with local_desktop_job(dsh.PROJECT):
        task, auth, attempt, task_ref, auth_ref, attempt_ref, _, _ = original_download(task_id)
        policy = dsh.transfer_policy()
        _, old_ref, old = dsh.task_file(task_id + '-handoff-continued', ATTEMPTS, limit=65_536)
        spent_id = task_id + '-restart-handoff-continued'
        identity = {'schema_version': 1, 'record_type': 'rebooted_folder_handoff_admission',
                    'task_id': task_id, 'task_ref': task_ref, 'authorization_ref': auth_ref,
                    'attempt_ref': attempt_ref, 'previous_handoff_ref': old_ref,
                    'state': 'reserved', 'producer': 'codex-control', 'record_id': spent_id}
        watch = {'task_id': task_id, 'action': 'watch_existing_only', 'attempt_ref': attempt_ref}
        try:
            _, _, spent = dsh.task_file(spent_id, ATTEMPTS, limit=65_536)
        except FileNotFoundError:
            pass
        else:
            require(policy.keys_match(spent, **identity), '重启接续记录与原任务不同。')
            return watch
        _, checked_ref, checked = dsh.task_file(task_id + '-restart-reconcile', ATTEMPTS, limit=65_536)
        now = datetime.now(timezone.utc)
        observed = checked_time(checked.get('current_completed_panel_observed_at'))
        confirmed = checked_time(checked.get('confirmed_at'))
        boot = _current_windows_boot()
        user_ref = checked.get('user_message_reference')
        require(policy.keys_match(checked, schema_version=1, record_type='rebooted_folder_handoff_reconciliation',
                                  producer='codex-control', task_id=task_id, task_ref=task_ref, attempt_ref=attempt_ref,
                                  previous_handoff_ref=old_ref, state='verified',
                                  active_download_count=0, newest_row_predates_original_handoff=True)
                and policy.keys_match(old, task_ref=task_ref, authorization_ref=auth_ref, attempt_ref=attempt_ref)
                and isinstance(user_ref, str) and DIRECT_REFERENCE.fullmatch(user_ref)
                and user_ref != auth.get('user_message_reference')
                and isinstance(checked.get('current_completed_panel_cua_ref'), str)
                and re.fullmatch(r'codex-tool:call_[a-zA-Z0-9]+', checked['current_completed_panel_cua_ref'])
                and checked_time(checked.get('newest_visible_completion_at')) < checked_time(old.get('observed_at'))
                and boot <= confirmed <= observed <= now,
                '缺少本次重启之后的客户端对账和用户接续。')
        audit = verify_abandoned_handoff(dsh.PROJECT, task_id=task_id, handoff_ref=old_ref,
                                         reconciliation_ref=checked_ref)
        require(audit == checked.get('abandoned_handoff')
                and audit.get('native_confirmation_sent') is False
                and checked_time(audit.get('ended_at')) < boot,
                '原先已出现的确认窗或最终提交状态未知。')
        parent = (dsh.PROJECT / task['staging_folder']).parent
        _require_no_native_download(task_id, parent)
        try:
            dsh.task_file(task_id + '-native-confirmation-attempt', ATTEMPTS, limit=65_536)
        except FileNotFoundError:
            pass
        else:
            raise ValueError('本项已有原生确认尝试，请沿原操作对账。')
        binding = dsh.read_desktop_binding()
        desktop = dsh.desktop_preflight()['session']
        route = policy.execution_route()
        transfer_ref = auth['transfer_task_ref']
        _, exact_transfer, transfer = dsh.task_file(Path(transfer_ref['path']).stem, policy.TASKS, limit=65_536)
        session, browser = dsh.grouped_download_binding(policy, exact_transfer, transfer, route)
        require(exact_transfer == transfer_ref and session == task['session_id'] == binding['session_id']
                and browser == task['browser_binding'] and route.get('revision') == task['route_revision']
                and desktop.get('state') == 'busy' and desktop.get('role_verified') is True
                and desktop.get('identity_verified') is True,
                '重启后专用会话、原任务或浏览器归属待核对。')
        client = windows_client()
        require(client == checked.get('client_identity') and client != attempt['client_identity']
                and same_binary(client, task['client_identity']), '重启后官方客户端与刚核实的实例不同。')
        _require_interactive_windows()
        _require_no_current_confirmation(client)
        scope = auth['download_readback_scope']
        runner_ref = dsh.latest_saved_download_runner_ref(policy, scope, auth['runner_receipt_ref'])
        dsh.verify_download_runner({**auth, 'runner_receipt_ref': runner_ref, 'account_readback_ref': runner_ref},
                                   policy, binding, clock=now, frozen_confirmation_only=True)
        runner, _ = policy.pin(runner_ref, policy.RECEIPTS, 65_536, dsh.PROJECT)
        current = runner['result'][CLIENT_RECEIPT_TYPE]
        facts = current.get('client_observation') or {}
        web = current.get('web_readback') or {}
        require(observed <= checked_time(current.get('observed_at')) <= now
                and facts.get('active_download_count') == 0 and facts.get('native_download_confirmation_count') == 0
                and facts.get('completed_tab_selected') is True
                and facts.get('first_visible_completion_matches_prior_time') is True
                and current.get('download_started_or_resumed') is False
                and policy.keys_match(web, direct_parent_only=True, exact_frozen_mother_name_matched=True,
                                      ordinary_download_control_visible_and_enabled=True,
                                      ordinary_download_control_scope='target_row',
                                      button_parent_row_id=attempt['target_root_id'], button_parent_matches_root=True,
                                      button_inside_top_toolbar=False, selected_row_count=0, download_control_clicked=False),
                '当前客户端仍需核对后才能重开同一确认窗。')
        progress = verify_download_receipt(dsh.PROJECT, authorization_ref=auth_ref, transfer_task_ref=transfer_ref,
                                           expected_session=session, for_execution_gate=True)
        queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
        require(dsh.download_stage_gate(policy, queue, route, progress['execution_scope']) == 'awaiting_verified_runner'
                and dsh.download_folder_space(task_id)['state'] == 'space_available',
                '原任务或实际收件卷目前无法接续。')
        request_ref = transfer['inputs']['transfer_request_ref']
        request_id = Path(request_ref['path']).stem
        control, control_ref = read_record(dsh.PROJECT, ACTIONS, request_id + '-batch-continuation')
        require(control.get('state') == 'active' and control.get('request_ref') == request_ref,
                '原请求接续权限尚未归还。')
        record = {**identity, 'reconciliation_ref': checked_ref, 'runner_receipt_ref': runner_ref,
                  'client_identity': client, 'resume_control_ref': control_ref, 'observed_at': now.isoformat()}
        dsh.create_record(dsh.PROJECT / ATTEMPTS / (spent_id + '.json'), record)
        _, admission_ref, reread = dsh.task_file(spent_id, ATTEMPTS, limit=65_536)
        require(reread == record, '本次重开未读回，请沿原记录对账。')
        return {'task_id': task_id, 'action': 'continue_once', 'attempt_ref': attempt_ref,
                'admission_ref': admission_ref, 'staging_parent': str(parent)}


def confirm_existing_native_download(task_id, *, observe, submit, resume_control_ref):
    """Consume one native confirmation under the existing desktop operation lock.

    The trusted adapter provides observe(context) and submit(context, observation).
    The latter rechecks the exact native window before using its confirmation once.
    """
    dsh.install_v4_import_path()
    from transfer_requests import ACTIONS, local_desktop_job, read_record

    with local_desktop_job(dsh.PROJECT), dsh.dispatch_lock('native-download-confirmation'):
        task, auth, attempt, task_ref, auth_ref, attempt_ref, dispatch_ref, accepted_ref = original_download(task_id)
        policy = dsh.transfer_policy()
        common = {'schema_version': 1, 'producer': 'codex-control', 'state': 'reserved', 'task_id': task_id,
                  'task_ref': task_ref, 'authorization_ref': auth_ref, 'attempt_ref': attempt_ref}
        continuation_id = task_id + '-handoff-continuation'
        _, continuation_ref, continuation = dsh.task_file(continuation_id, ATTEMPTS, limit=65_536)
        require(policy.keys_match(continuation, schema_version=1, record_type='user_folder_download_handoff_continuation',
                                  producer='codex-control', record_id=continuation_id, state='confirmed',
                                  confirmation_actor='user', task_id=task_id, task_ref=task_ref, authorization_ref=auth_ref,
                                  attempt_ref=attempt_ref, dispatch_ref=dispatch_ref, accepted_ref=accepted_ref)
                and continuation.get('execution_allowed') is False, '缺少原网页续接的用户凭据。')
        previous_user_refs = auth.get('user_message_reference'), continuation.get('user_message_reference')
        handoff_id = task_id + '-handoff-continued'
        _, handoff_ref, handoff = dsh.task_file(handoff_id, ATTEMPTS, limit=65_536)
        handoff_time = checked_time(handoff.get('observed_at'))
        require(policy.keys_match(handoff, **common, record_type='dedicated_folder_download_handoff_admission',
                                  record_id=handoff_id, continuation_ref=continuation_ref)
                and checked_time(attempt['reserved_at']) <= checked_time(continuation['confirmed_at'])
                <= handoff_time <= datetime.now(timezone.utc), '缺少同一原尝试已消费的网页交接。')
        restart_id = task_id + '-restart-handoff-continued'
        try:
            _, restart_ref, restart = dsh.task_file(restart_id, ATTEMPTS, limit=65_536)
        except FileNotFoundError:
            restart = None
        else:
            require(policy.keys_match(restart, **common, record_type='rebooted_folder_handoff_admission',
                                      record_id=restart_id, previous_handoff_ref=handoff_ref)
                    and checked_time(restart.get('observed_at')) >= _current_windows_boot(),
                    '已重开的确认窗不属于本次原任务或当前 Windows 会话。')
            handoff_ref = restart_ref
        current_client = restart.get('client_identity') if restart else None
        native_id = task_id + '-native-confirmation-attempt'
        marker = {**common, 'record_id': native_id, 'record_type': 'dedicated_folder_download_native_confirmation_attempt',
                  'handoff_admission_ref': handoff_ref}

        def watch_existing():
            _, ref, value = dsh.task_file(native_id, ATTEMPTS, limit=65_536)
            require(policy.keys_match(value, **marker), '既有原生确认记录与原下载不同，请先对账。')
            return {'task_id': task_id, 'action': 'watch_existing_only', 'attempt_ref': attempt_ref,
                    'native_confirmation_ref': ref}

        try:
            return watch_existing()
        except FileNotFoundError:
            pass

        route = _native_confirmation_context(policy, task, auth, attempt, auth_ref, current_client=current_client)
        request_ref, session, browser, revision, client = route

        def require_control():
            _require_interactive_windows()
            if restart:
                request_id = Path(request_ref['path']).stem
                control, actual_ref = read_record(dsh.PROJECT, ACTIONS, request_id + '-batch-continuation')
                require(actual_ref == resume_control_ref == restart.get('resume_control_ref')
                        and control.get('state') == 'active' and control.get('request_ref') == request_ref,
                        '重开后原请求又已暂停或变更。')
            else:
                _require_native_resume(request_ref, task, resume_control_ref, previous_user_refs, handoff_time)

        require_control()
        staging = dsh.PROJECT / task['staging_folder']
        _require_no_native_download(task_id, staging.parent)
        require(dsh.download_folder_space(task_id)['state'] == 'space_available', '实际收件卷空间不足。')
        root_name, target_id = next(iter(task['target_roots'].items()))
        expected = {'task_id': task_id, 'session_id': session, 'route_revision': revision, 'browser_binding': browser,
                    'target_root_id': target_id, 'root_name': root_name, 'staging_parent': str(staging.parent),
                    'client_identity': client}
        context = {**expected, 'attempt_ref': attempt_ref, 'handoff_admission_ref': handoff_ref,
                   'resume_control_ref': resume_control_ref}
        observation_started = datetime.now(timezone.utc)
        observation = observe(context)
        require(isinstance(observation, dict) and policy.keys_match(observation, **expected)
                and observation.get('same_original_dialog') is True and observation.get('confirm_control_verified') is True
                and observation.get('control_return_verified') is True and observation.get('official_account_logged_in') is True
                and observation.get('official_challenge_visible') is False and observation.get('default_path_checked') is False
                and observation.get('other_downloads_active') is False and type(observation.get('native_dialog_count')) is int
                and observation['native_dialog_count'] == 1 and type(observation.get('dialog_window')) is int
                and observation['dialog_window'] > 0 and str(observation['dialog_window']) != client['window']
                and observation_started <= checked_time(observation.get('observed_at')) <= datetime.now(timezone.utc),
                '原生确认窗的现场身份、路径、权限或下载占用未核实。')
        require(_native_confirmation_context(policy, task, auth, attempt, auth_ref, current_client=current_client) == route,
                '下载现场读回期间原任务归属或客户端发生变化。')
        _require_signed_confirmation_window(client, observation['dialog_window'])
        require_control()
        _require_no_native_download(task_id, staging.parent)
        spent = {**marker, 'resume_control_ref': resume_control_ref, 'dialog_window': observation['dialog_window'],
                 'observed_at': observation['observed_at'], 'consumed_at': datetime.now(timezone.utc).isoformat()}
        try:
            dsh.create_record(dsh.PROJECT / ATTEMPTS / (native_id + '.json'), spent)
        except FileExistsError:
            return watch_existing()
        watch = watch_existing()
        _, _, installed = dsh.task_file(native_id, ATTEMPTS, limit=65_536)
        require(installed == spent, '原生确认消费未读回，请先对账。')
        _require_signed_confirmation_window(client, observation['dialog_window'])
        require_control()
        if submit(context, observation) is True:
            return {**watch, 'action': 'native_confirmation_sent'}
        return watch
