"""Verify a dedicated DSH download and the local bytes it actually produced.

The caller supplies the authenticated DSH session and independently pinned refs.
This module only reads existing records and files. It never dispatches a browser
action or issues a course intake receipt.
"""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
import os
import re
import runpy
import stat
import sys

_tools_root = str(Path(__file__).resolve().parent)
if _tools_root not in sys.path:
    sys.path.insert(0, _tools_root)
from dsh_baidu_client_download import (PROVIDER as WINDOWS_CLIENT, UNIFIED_INTAKE_LAYOUT, folder_source_budget,
                                      frozen_folder_progress, unified_folder_path, valid_client)


BRANCH = Path(__file__).resolve().parents[1] / '_ingest/wangzjk-to-pan'
CONFIRMATIONS = '_exchange/control/download-authorizations/'
RECEIPTS = '_exchange/dsh/download-receipts/'
TASKS = '_exchange/control/download-tasks/'
MAX_RECEIPT = 8 * 1024 * 1024
CLAIMS = '_ingest/wangzjk-to-pan/state/evidence/'
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z')
SESSION = re.compile(r'session-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z')
HASH = re.compile(r'[a-f0-9]{64}\Z')
DIRECT_CHANNEL = 'codex_direct_user_instruction'
DIRECT_REFERENCE = re.compile(r'codex-turn:[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z')
DOWNLOAD_OPERATION = 'one_bounded_normal_baidu_ui_download'
DOWNLOAD_CONFIRMATION_SECONDS = 1800
SINGLE_WORK_ORDER = 'until_first_download_attempt'
NONFINAL = {
    'dialog_pending': 'pending',
    'running': 'pending',
    'blocked': 'blocked',
    'failed': 'reconcile',
    'uncertain': 'reconcile',
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def download_provider(auth):
    provider = auth.get('download_provider', 'browser_skill_dsh')
    require(isinstance(provider, str) and provider in ('dsh_builtin_browser', 'browser_skill_dsh', WINDOWS_CLIENT),
            '下载授权的专用 DSH 执行方式无效')
    return provider


def checked_time(text):
    value = datetime.fromisoformat(text) if isinstance(text, str) else None
    require(value is not None and value.utcoffset() is not None, '记录需要明确时区')
    return value


def direct_download_successor_id(task_id, user_message_reference, confirmed_at, validity=None):
    content = f'{user_message_reference}\n{confirmed_at}'
    if validity is not None:
        content += '\n' + validity
    fingerprint = sha256(content.encode('utf-8')).hexdigest()[:24]
    return f'{task_id}-direct-user-{fingerprint}'


def direct_download_instruction(policy, workspace, ref, task_id, auth, transfer, targets):
    transfer_inputs = transfer.get('inputs') or {}
    request_ref = transfer_inputs.get('transfer_request_ref')
    rank = transfer_inputs.get('request_item_rank')
    base_id = task_id + '-direct-user'
    output = auth.get('output_folder')
    path = ref.get('path') if isinstance(ref, dict) else None
    require(auth.get('acquisition_scope') == 'project_folder' and auth.get('download_provider') == WINDOWS_CLIENT
            and transfer_inputs.get('kind') == 'confirmed_transfer' and isinstance(request_ref, dict)
            and type(rank) is int and rank > 0 and type(auth.get('item_rank')) is int and auth['item_rank'] > 0
            and isinstance(path, str) and re.fullmatch(re.escape(policy['DECISIONS'] + base_id) + r'(?:-[a-f0-9]{24})?\.json', path)
            and policy['relative_file'](output) and len(targets) == 1 and PurePosixPath(output).name in targets,
            '直接用户授权须绑定原申请顺位、已读回的唯一母文件夹及同名正式收件目录')
    record, _ = policy['pin'](ref, policy['DECISIONS'], 65_536, workspace)
    record_id = PurePosixPath(path).stem
    user_ref = record.get('user_message_reference')
    time = record.get('confirmed_at')
    validity = record.get('validity')
    batch_order_ref = record.get('batch_order_ref')
    require(validity in (None, SINGLE_WORK_ORDER), '直接用户委托的有效范围无效')
    require(record == {
        'schema_version': 1, 'record_type': 'user_direct_g_drive_download', 'producer': 'codex-control',
        'record_id': record_id, 'state': 'confirmed', 'confirmation_actor': 'user',
        'confirmation_channel': DIRECT_CHANNEL, 'execution_allowed': False, 'operation': DOWNLOAD_OPERATION,
        'transfer_task_ref': auth['transfer_task_ref'], 'transfer_request_ref': request_ref,
        'item_rank': auth['item_rank'], 'request_item_rank': rank,
        'operation_id': auth['operation_id'], 'output_folder': output,
        'user_message_reference': user_ref, 'confirmed_at': time,
        **({'validity': validity} if validity is not None else {}),
        **({'batch_order_ref': batch_order_ref} if batch_order_ref is not None else {}),
    } and all(type(record.get(key)) is int for key in ('schema_version', 'item_rank', 'request_item_rank'))
        and record.get('execution_allowed') is False
        and isinstance(user_ref, str) and DIRECT_REFERENCE.fullmatch(user_ref),
        '直接用户授权与原任务、转存流水、顺位或收件路径不一致')
    checked_time(time)
    if batch_order_ref is not None:
        from batch_work_order import validate_user_batch_order

        validate_user_batch_order(workspace, request_ref, batch_order_ref, rank, operation='download_project_folder')
        order, _ = policy['pin'](batch_order_ref, policy['DECISIONS'], 65_536, workspace)
        require(batch_order_ref == transfer_inputs.get('batch_order_ref') and validity == SINGLE_WORK_ORDER
                and time == order['confirmed_at'] and user_ref == 'codex-turn:' + order['user_turn_id'],
                '下载确认与原批次用户委托不一致')
    successor = direct_download_successor_id(task_id, user_ref, time, validity)
    require(record_id == successor or (validity is None and record_id == base_id),
            '续授权记录编号与原用户消息及其确认时间不同')
    return record


def download_binding_time(auth):
    user_ref = auth.get('user_message_reference')
    direct = (auth.get('confirmation_channel') == DIRECT_CHANNEL or 'direct_user_instruction_ref' in auth
              or 'bound_at' in auth or isinstance(user_ref, str) and DIRECT_REFERENCE.fullmatch(user_ref))
    if not direct:
        return checked_time(auth.get('confirmed_at'))
    require(auth.get('confirmation_channel') == DIRECT_CHANNEL and isinstance(auth.get('direct_user_instruction_ref'), dict),
            '缺少独立的直接用户授权及其下载绑定')
    confirmed = checked_time(auth.get('confirmed_at'))
    bound = checked_time(auth.get('bound_at'))
    age = (bound - confirmed).total_seconds()
    require(age >= 0 and bound <= datetime.now(timezone.utc)
            and (age <= DOWNLOAD_CONFIRMATION_SECONDS or auth.get('direct_user_validity') == SINGLE_WORK_ORDER),
            '绑定时间不在原下载授权有效期内')
    return bound


def download_dispatch_time(auth):
    return (download_binding_time(auth).isoformat() if auth.get('direct_user_validity') == SINGLE_WORK_ORDER
            else auth.get('confirmed_at'))


def latest_receipt(workspace, task_id, provider):
    require(isinstance(task_id, str) and ID.fullmatch(task_id), '下载任务身份无效')
    directory = workspace / RECEIPTS
    if not directory.exists():
        return None
    no_links(workspace, directory)
    if provider == WINDOWS_CLIENT:
        candidates = [path for path in directory.glob(task_id + '-*.json')
                      if re.fullmatch(re.escape(task_id) + r'-[0-9]{6}\.json', path.name)]
        if not candidates:
            return None
        location = max(candidates)
    else:
        location = directory / (task_id + '.json')
        if not location.exists():
            return None
    no_links(workspace, location, file=True)
    with location.open('rb') as stream:
        raw = stream.read(MAX_RECEIPT + 1)
    require(len(raw) <= MAX_RECEIPT, '下载回执文件过大')
    return {'path': location.relative_to(workspace).as_posix(), 'sha256': sha256(raw).hexdigest()}


def no_links(workspace, path, *, file=False):
    require(path.is_relative_to(workspace), '文件越出项目目录')
    information = None
    for part in (*reversed(path.parents), path):
        if not part.is_relative_to(workspace):
            continue
        information = part.lstat()
        reparse = getattr(information, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        require(not reparse and not stat.S_ISLNK(information.st_mode), '收件路径包含重解析点')
        if part == path and file:
            require(stat.S_ISREG(information.st_mode) and information.st_nlink == 1, '收件须为独立普通文件')
        else:
            require(stat.S_ISDIR(information.st_mode), '收件目录不可用')
    return information


def file_version(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode, info.st_nlink)


def local_file(workspace, path, *, size, fingerprint, verify_bytes=True, file_observation=None):
    require(file_observation is None or verify_bytes is False, '缓存观察仅用于展示读取')
    require(path.is_relative_to(workspace), '实收文件不属于工作区')
    before = file_observation.file(path) if file_observation is not None else no_links(workspace, path, file=True)
    require(before.st_size == size, '实收文件字节数不同')
    if not verify_bytes:
        after = file_observation.file(path) if file_observation is not None else no_links(workspace, path, file=True)
        require(file_version(after) == file_version(before),
                '观察期间实收文件已变化')
        return {'bytes': size, 'sha256': fingerprint, 'mtime_ns': before.st_mtime_ns}
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        require(file_version(os.fstat(stream.fileno())) == file_version(before), '核验时实收文件已变化')
        observed = sha256()
        remaining = size
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            require(bool(block), '核验时实收文件已缩短')
            observed.update(block)
            remaining -= len(block)
        require(not stream.read(1) and file_version(os.fstat(stream.fileno())) == file_version(before),
                '核验时实收文件已变化')
    require(file_version(no_links(workspace, path, file=True)) == file_version(before)
            and observed.hexdigest() == fingerprint, '实收文件或其指纹已变化')
    return {'bytes': size, 'sha256': fingerprint, 'mtime_ns': before.st_mtime_ns}


def verified_transfer(policy, workspace, authorization, task_ref, journal):
    pin = policy['pin']
    task, _ = pin(task_ref, policy['TASKS'], 65_536, workspace)
    decision, _ = pin(task.get('authorization_ref'), policy['DECISIONS'], 65_536, workspace)
    past_confirmation = checked_time(decision.get('confirmed_at'))
    scoped_user_order = decision.get('direct_reply') is not None or decision.get('batch_order_ref') is not None
    activation = checked_time(decision.get('scope_activation_at')) if scoped_user_order else past_confirmation
    transfer_session = task.get('target_session_id')
    require(isinstance(transfer_session, str) and SESSION.fullmatch(transfer_session), '原转存会话无效')
    options = {'reconstruct_saved': True} if (task.get('inputs') or {}).get('current_account_ref') else {}
    plan, approved, plan_ref, scopes = policy['build_artifacts'](
        task_ref, root=workspace, clock=activation, expected_session=transfer_session, **options)
    require(authorization.get('transfer_plan_ref') == plan_ref, '下载授权与已确认转存范围不同')
    acquisition = authorization.get('acquisition_scope')
    require(acquisition in (None, 'project_folder') and plan.get('acquisition_scope') == acquisition,
            '下载授权与正式转存取得范围不同')
    _, plan_bytes = pin(plan_ref, policy['PLANS'], 65_536, workspace)
    _, approved_bytes = pin(plan['authorization_ref'], policy['AUTH'], 65_536, workspace)
    require(plan_bytes == policy['bytes_for'](plan) and approved_bytes == policy['bytes_for'](approved),
            '正式转存清单或确认凭据已变化')
    rank = authorization.get('item_rank')
    require(type(rank) is int and 1 <= rank <= len(scopes), '下载项目不在确认范围')
    index = rank - 1
    item, scope = plan['items'][index], scopes[index]
    operation_id = authorization.get('operation_id')
    require(isinstance(operation_id, str) and re.fullmatch(r'op-[a-f0-9]{64}', operation_id), '转存流水身份无效')
    operation = journal.get(operation_id)
    if acquisition == 'project_folder':
        require(operation.get('verification_scope') == 'selected_roots_only', '母文件夹须使用原根对象的转存读回')
    require(operation.get('ever_claimed') is True and operation.get('receipt_success') is True
            and operation.get('state') == 'saved_root_verified'
            and operation.get('operation_id') == operation_id
            and operation.get('article_ids') == [item['article_id']]
            and operation.get('destination') == scope['destination']
            and sha256(operation['share_url'].encode()).hexdigest() == scope['source_sha256']
            and policy['roots'](operation['roots']) == scope['roots']
            and operation.get('readback') == authorization.get('journal_readback_ref'),
            '未见该项目转存后原目录的正式读回')
    success_ref = authorization.get('journal_success_ref')
    require(any(row.get('evidence') == success_ref and row.get('success') is True for row in operation['receipts']),
            '下载授权缺少正式转存成功回执')
    # Reuse the Journal's read-only digest and evidence boundary.
    success = journal._check_evidence(success_ref)
    readback = journal._check_evidence(operation['readback'])
    require(success.get('kind') == 'transfer_receipt' and success.get('operation_id') == operation_id
            and success.get('success') is True and success.get('account_ref') == operation['account_ref']
            and success.get('destination') == scope['destination']
            and readback.get('kind') == 'root_readback' and readback.get('operation_id') == operation_id
            and readback.get('account_matches') is True and readback.get('destination') == scope['destination'],
            '正式转存成功或目标目录证据不匹配')
    claim_ref = authorization.get('transfer_claim_ref')
    claim, _ = pin(claim_ref, CLAIMS, 65_536, workspace)
    binding = claim.get('binding') or {}
    require(PurePosixPath(claim_ref['path']).name.startswith('quick-v4-claim-scope-')
            and claim.get('kind') == 'immutable_order_and_scope_preclaim' and claim.get('operation_id') == operation_id
            and binding.get('task_ref') == task_ref and binding.get('plan_ref') == plan_ref
            and binding.get('item_rank') == rank and binding.get('queue_item_id') == item['queue_item_id']
            and binding.get('range_manifest_ref') == item['range_manifest_ref'], '正式转存执行范围未绑定')
    if acquisition == 'project_folder':
        require(binding.get('acquisition_scope') == 'project_folder' and not scope['files'] and len(scope['roots']) == 1,
                '母文件夹转存记录缺少对应的整项取得范围')
    targets = {row['name']: row['target_id'] for row in readback['rows']}
    require(len(targets) == len(scope['roots']) and len(set(targets.values())) == len(targets)
            and targets == {row['name']: row['target_id'] for row in operation['verified_rows']}
            and targets.keys() == {row['name'] for row in scope['roots']}, '正式转存对象的目录身份不匹配')
    require(past_confirmation <= checked_time(operation['verified_at']) <= download_binding_time(authorization),
            '正式下载绑定必须晚于本项转存读回')
    permission = binding.get('current_project_historical_hold')
    if permission is not None:
        from lib.manual_verification import hold_id

        inputs = task.get('inputs') or {}
        require(acquisition == 'project_folder' and isinstance(inputs.get('current_account_ref'), dict)
                and isinstance(permission, dict), '原历史暂停例外缺少同一母文件夹的领取证据')
        frozen, _ = pin(policy['HISTORICAL_BAIDU_CHECKPOINT'], CLAIMS, 65_536, workspace)
        actual = frozen.get('existing_persisted_platform_gate')
        require(policy['keys_match'](frozen, current_work_item='165905', no_claim_for_share=True,
                                    no_scope_change_or_cloud_write=True)
                and isinstance(actual, list) and len(actual) == 1 and actual[0].get('scope') == 'platform:baidu',
                '此前百度暂停不属于本项目允许续接的历史范围')
        expected = {key: item[key] for key in ('article_id', 'resource_version_id', 'site_id', 'article_revision')}
        expected.update(hold_id=hold_id(actual[0]), source_sha256=scope['source_sha256'],
                        target=scope['destination'], receipt_ref=inputs['scope_receipt_ref'])
        require(permission == expected, '历史暂停例外与原领取和转存成功范围不同')
        scope = {**scope, 'download_historical_hold': permission}
    return task, item, scope, targets


def verify_download_receipt(workspace, *, authorization_ref, transfer_task_ref, expected_session,
                            receipt_ref=None, journal=None, for_execution_gate=False, verify_bytes=True,
                            file_observation=None):
    """Return progress and exact local file facts for one already-approved item.

    File states are awaiting_evidence, pending, captured, blocked, reconcile,
    or bytes_verified. Missing records and browser capture alone never imply that
    a file is usable. The caller checks a live execution gate before any action.
    """
    workspace = Path(workspace).resolve(strict=True)
    require(type(verify_bytes) is bool and (verify_bytes or not for_execution_gate),
            '执行门禁必须核对真实字节')
    require(file_observation is None or verify_bytes is False, '缓存观察仅用于展示读取')
    require(isinstance(expected_session, str) and SESSION.fullmatch(expected_session), '需要已核验的专用 DSH 会话')
    policy = runpy.run_path(str(BRANCH / 'v4-confirmed.py'))
    pin = policy['pin']
    auth, _ = pin(authorization_ref, CONFIRMATIONS, 65_536, workspace)
    task_id = PurePosixPath(authorization_ref['path']).stem
    require(policy['keys_match'](auth, schema_version=1, record_type='user_confirmation', producer='codex-control',
                                 state='confirmed', execution_allowed=True, confirmation_actor='user',
                                 operation=DOWNLOAD_OPERATION, authorized_task_id=task_id,
                                 session_id=expected_session, transfer_task_ref=transfer_task_ref)
            and auth.get('demo') is not True and isinstance(auth.get('user_message_reference'), str)
            and 0 < len(auth['user_message_reference'].strip()) <= 250
            and isinstance(auth.get('browser_session'), str) and ID.fullmatch(auth['browser_session']),
            '下载缺少独立用户授权或专用浏览器绑定')
    provider = download_provider(auth)
    if journal is None:
        journal = policy['Journal'](workspace / CLAIMS.rstrip('/').rsplit('/', 1)[0])
    transfer, item, scope, targets = verified_transfer(policy, workspace, auth, transfer_task_ref, journal)
    gate_scope = {'execution_scope': {'article_id': item['article_id'], 'source_sha256': scope['source_sha256'],
                                      'permission': scope.get('download_historical_hold')}} if for_execution_gate else {}
    intake = (transfer.get('inputs') or {}).get('intake_binding') or {}
    require(isinstance(intake.get('root'), str) and auth.get('intake_binding') == intake, '收件配置与原任务不同')
    output = auth.get('output_folder')
    require(policy['relative_file'](output), '项目独立收件目录无效')
    intake_root = workspace / intake['root']
    local_root = workspace / output
    require(intake_root != workspace and local_root.is_relative_to(intake_root), '项目收件目录越出已确认收件根')
    relative = local_root.relative_to(intake_root).parts
    unified = intake.get('layout') == UNIFIED_INTAKE_LAYOUT
    if unified:
        require(provider == WINDOWS_CLIENT and auth.get('acquisition_scope') == 'project_folder' and len(targets) == 1
                and local_root == unified_folder_path(workspace, intake, item['resource_version_id'], next(iter(targets))),
                '统一收件位置与原母文件夹或稳定版本不同')
    else:
        require('layout' not in intake and len(relative) == 3 and relative[1] == '储存', '只接收分类内储存下的独立项目')
    bound = download_binding_time(auth)
    if auth.get('confirmation_channel') == DIRECT_CHANNEL:
        direct = direct_download_instruction(policy, workspace, auth['direct_user_instruction_ref'], task_id, auth,
                                             transfer, targets)
        require(auth['confirmed_at'] == direct['confirmed_at'] and auth['user_message_reference'] == direct['user_message_reference']
                and auth.get('direct_user_validity') == direct.get('validity'),
                '直接用户授权时间或原消息已变化')
    receipt = None
    if receipt_ref is not None:
        receipt, _ = pin(receipt_ref, RECEIPTS, MAX_RECEIPT, workspace)
        valid_path = (re.fullmatch(re.escape(RECEIPTS + task_id) + r'-[0-9]{6}\.json', receipt_ref['path'])
                      if provider == WINDOWS_CLIENT else receipt_ref['path'] == RECEIPTS + task_id + '.json')
        require(valid_path
                and policy['keys_match'](receipt, schema_version=1, record_type='dsh_download_receipt', producer='dsh',
                                         task_id=task_id, authorization_ref=authorization_ref, session_id=expected_session,
                                         browser_session=auth['browser_session'], provider=provider)
                and receipt.get('demo') is not True and checked_time(receipt.get('observed_at')) >= bound,
                '下载回执与授权或实际执行会话不同')
    acquisition = auth.get('acquisition_scope')
    if acquisition == 'project_folder':
        require(auth.get('range_manifest_ref') == item['range_manifest_ref']
                and (receipt is None or receipt.get('acquisition_scope') == acquisition and 'files' not in receipt),
                '母文件夹下载回执与已确认的整项范围不同')
        budget = folder_source_budget(scope, unified=unified) if provider == WINDOWS_CLIENT else scope.get('bytes')
        progress = {'state': 'awaiting_project_folder_provider', 'acquisition_scope': acquisition,
                'download_complete': False, 'queue_item_id': item['queue_item_id'], 'source_revision': item['source_revision'],
                'range_manifest_ref': item['range_manifest_ref'], 'source_folder': output,
                'cloud_folder': scope['destination'], 'target_roots': targets, 'files': [], 'progress': [],
                'folder_budget_bytes': budget, **gate_scope,
                **({'intake_binding': intake} if unified else {})}
        if provider != WINDOWS_CLIENT:
            return progress
        inputs = transfer.get('inputs') or {}
        expected_account = inputs.get('current_account_ref')
        if expected_account is None:
            expected_account = inputs.get('scope_receipt_ref') if auth.get('download_readback_scope') else auth.get('account_readback_ref')
        require(valid_client(auth.get('client_identity')) and auth.get('client_account_ref') == expected_account
                and isinstance(expected_account, dict), '缺少已登记的官方 Windows 客户端及同账号依据')
        if receipt is None:
            return {**progress, 'state': 'awaiting_evidence'}
        return {**progress, **frozen_folder_progress(workspace, policy, auth, receipt, authorization_ref,
                                                     task_id, output, scope, targets, verify_bytes=verify_bytes,
                                                     file_observation=file_observation)}
    require(provider != WINDOWS_CLIENT, '官方 Windows 客户端入口只用于经过授权的母文件夹')
    expected = {row['file']: row['bytes'] for row in scope['files']}
    require(bool(expected), '没有可核实的逐文件下载范围')
    require(receipt is None or 'acquisition_scope' not in receipt, '逐文件下载回执不能使用母文件夹取得范围')
    results = [] if receipt is None else receipt.get('files')
    require(isinstance(results, list) and len(results) <= len(expected), '下载登记超出已确认文件范围')
    files, states, calls, operations = [], {}, set(), set()
    for row in results:
        require(type(row) is dict and isinstance(row.get('file'), str), '下载登记无有效文件')
        name = row['file']
        call = row.get('originating_call_id')
        run = row.get('browser_operation_id')
        require(name in expected and name not in states and isinstance(call, str) and ID.fullmatch(call) and call not in calls
                and (run is None or (isinstance(run, str) and ID.fullmatch(run) and run not in operations))
                and row.get('output') == (PurePosixPath(output) / name).as_posix()
                and row.get('remote_path') == scope['destination'] + '/' + name
                and row.get('target_root_id') == targets[name.split('/', 1)[0]], '下载记录的对象或输出有冲突')
        calls.add(call)
        if run is not None:
            operations.add(run)
        status = row.get('state')
        saved = row.get('saved')
        if status in ('dialog_pending', 'running') or (status == 'completed' and saved is False):
            require(run is not None, '缺少同一待续浏览器操作身份')
        if isinstance(status, str) and status in NONFINAL:
            require(saved is False, '未完成操作不能登记已保存')
            states[name] = NONFINAL[status]
        elif status == 'completed' and saved is False:
            states[name] = 'captured'
        else:
            fingerprint = row.get('sha256')
            require(status == 'completed' and saved is True and type(row.get('bytes')) is int
                    and row['bytes'] == expected[name] and isinstance(fingerprint, str) and HASH.fullmatch(fingerprint),
                    '下载未取得同一文件的可核保存结果')
            files.append({'file': name, **local_file(workspace, local_root / name, size=expected[name], fingerprint=fingerprint,
                                                    verify_bytes=verify_bytes, file_observation=file_observation)})
            states[name] = 'bytes_verified'
    complete = len(files) == len(expected)
    return {
        'state': 'bytes_verified' if complete else 'awaiting_evidence', 'download_complete': complete,
        'stable_scope_verified': bool(files),
        'queue_item_id': item['queue_item_id'], 'source_revision': item['source_revision'],
        'range_manifest_ref': item['range_manifest_ref'], 'source_folder': output,
        'cloud_folder': scope['destination'], 'target_roots': targets,
        'files': sorted(files, key=lambda row: row['file']), **gate_scope,
        'progress': [{'file': name, 'bytes': size, 'state': states.get(name, 'awaiting_evidence')} for name, size in expected.items()],
    }
