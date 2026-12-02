"""Record an explicitly confirmed download of one verified DSH transfer item."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sys

import dsh_dedicated as dsh
from dsh_baidu_client_download import (ATTEMPTS, CLIENT_RECEIPT_TYPE, PROVIDER as WINDOWS_CLIENT, UNIFIED_INTAKE_LAYOUT,
                                      folder_source_budget, local_folder_space, unified_folder_path, valid_client,
                                      windows_client)
from dsh_download_receipt import (CLAIMS, CONFIRMATIONS, DIRECT_CHANNEL, DOWNLOAD_CONFIRMATION_SECONDS,
                                  DOWNLOAD_OPERATION, ID, SINGLE_WORK_ORDER, checked_time, direct_download_instruction,
                                  direct_download_successor_id, latest_receipt, no_links, require, verified_transfer,
                                  verify_download_receipt)


NATIVE_MAX_BYTES = 256 * 1024 * 1024


def claim_reference(workspace, operation_id, task_ref, rank):
    candidates = []
    for path in (workspace / CLAIMS).glob('quick-v4-claim-scope-*.json'):
        try:
            _, reference, record = dsh.task_file(path.stem, CLAIMS, limit=65_536)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(record, dict):
            continue
        binding = record.get('binding') or {}
        if (record.get('operation_id') == operation_id and isinstance(binding, dict) and binding.get('task_ref') == task_ref
                and binding.get('item_rank') == rank):
            candidates.append(reference)
    require(len(candidates) == 1, '缺少当前转存任务及顺位唯一的原始领取回证')
    return candidates[0]


def intake_destination(workspace, policy, frozen, requested, *, fixed_output=None):
    from workspace_paths import read_bindings

    intake = Path(dsh.intake_binding(frozen)['root'])
    supplied = Path(requested)
    absolute = supplied if supplied.is_absolute() else workspace / supplied
    require(absolute.is_relative_to(intake) and absolute != intake, '下载项目必须位于已确认的正式收件根')
    relative = absolute.relative_to(intake).parts
    output = absolute.relative_to(workspace).as_posix()
    is_reserved = getattr(os.path, 'isreserved', lambda name: PureWindowsPath(name).is_reserved())
    require(policy.relative_file(output) and not any(is_reserved(part) for part in relative), '正式收件路径不可用')
    if fixed_output is not None:
        require(absolute == fixed_output, '请使用同一版本及原母文件夹名称对应的固定收件位置')
        no_links(workspace, intake)
        if absolute.parent.exists() or absolute.parent.is_symlink():
            no_links(workspace, absolute.parent)
    else:
        require(len(relative) == 3 and relative[1] == '储存', '请指定正式收件根下的「分类/储存/独立项目」目录')
        registry, categories = read_bindings(workspace)
        require(registry == 'observed' and any(row['category'] == relative[0]
                and row['state'] == 'observed' and Path(row['source']) == absolute.parent for row in categories),
                '指定收件目录尚未登记为正式分类的储存入口')
        no_links(workspace, absolute.parent)
    try:
        absolute.lstat()
    except FileNotFoundError:
        pass
    else:
        no_links(workspace, absolute)
        require(fixed_output is None and next(absolute.iterdir(), None) is None,
                '正式收件目录已有对象，请先核对原来件及任务')
    return output


def ensure_unapproved(workspace, operation_id, task_ref, rank, output):
    directory = workspace / CONFIRMATIONS
    if not directory.exists():
        require(not directory.is_symlink(), '下载授权记录路径不可用')
        return
    no_links(workspace, directory)
    for path in directory.glob('*.json'):
        try:
            _, _, record = dsh.task_file(path.stem, CONFIRMATIONS, limit=65_536)
        except (OSError, ValueError, TypeError) as error:
            raise ValueError('下载授权记录需先对账，再确认本次范围') from error
        require(isinstance(record, dict), '下载授权记录需先对账，再确认本次范围')
        if (record.get('operation_id') == operation_id
                or (record.get('transfer_task_ref') == task_ref and record.get('item_rank') == rank)):
            raise ValueError('本项已有下载授权，请先按原编号核对结果')
        if isinstance(record.get('output_folder'), str) and Path(record['output_folder']) == Path(output):
            raise ValueError('该正式收件目录已绑定其他下载授权')


def settled_transfer(workspace, task_ref, task, plan_ref, rank, operation_id, policy):
    """Read durable transfer evidence without requiring the old route to stay enabled."""
    require(type(rank) is int and rank > 0 and isinstance(operation_id, str) and re.fullmatch(r'op-[a-f0-9]{64}', operation_id),
            '请输入已验证转存的同一项目顺位和流水编号')
    project_folder = (task.get('inputs') or {}).get('acquisition_scope') == 'project_folder'
    journal = policy.Journal((workspace / CLAIMS).parent)
    operation = journal.get(operation_id)
    require(operation.get('state') == 'saved_root_verified' and operation.get('readback'),
            '该项尚未取得真实转存成功及网盘目标目录读回')
    successful = [entry['evidence'] for entry in operation['receipts'] if entry.get('success') is True]
    require(len(successful) == 1, '该项缺少唯一的原转存成功回执')
    evidence = {
        'transfer_task_ref': task_ref, 'transfer_plan_ref': plan_ref, 'item_rank': rank, 'operation_id': operation_id,
        'transfer_claim_ref': claim_reference(workspace, operation_id, task_ref, rank),
        'journal_success_ref': successful[0], 'journal_readback_ref': operation['readback'],
        **({'acquisition_scope': 'project_folder'} if project_folder else {}),
    }
    _, item, scope, targets = verified_transfer(vars(policy), workspace,
                       {**evidence, 'confirmed_at': datetime.now(timezone.utc).isoformat()}, task_ref, journal)
    return evidence, item, scope, targets


def reviewed_transfer(transfer_id, rank, operation_id, policy, *, settled=None):
    workspace = dsh.PROJECT
    _, task_ref, task = dsh.task_file(transfer_id, policy.TASKS, limit=65_536)
    route = policy.execution_route(workspace)
    require(route.get('mode') == 'dedicated' and route.get('task_ref') == task_ref,
            '当前专用执行归属未绑定该份已发布的转存任务')
    if 'purpose' in route:
        session, browser = dsh.grouped_download_binding(policy, task_ref, task, route)
    else:
        session, browser = policy.execution_target(task_ref, workspace)
    registered = dsh.read_desktop_binding()
    require(session == registered['session_id'] == task.get('target_session_id')
            and browser == route.get('browser_binding') and ID.fullmatch(browser['browserSession']),
            '登记会话或实际网盘浏览器与正式转存任务不同')
    frozen = task['inputs']['intake_binding']
    require(frozen == route.get('intake_binding') and (task['inputs'].get('kind') != 'confirmed_transfer'
            or task['inputs'].get('scope_receipt_ref') == route.get('readback_ref')),
            '当前专用归属的正式收件或原范围回证与转存任务不同')
    if settled is None:
        decision, _ = policy.pin(task['authorization_ref'], policy.DECISIONS, 65_536, workspace)
        _, plan_ref, _ = dsh.task_file(decision['batch_id'], policy.PLANS, limit=65_536)
        evidence, item, scope, targets = settled_transfer(workspace, task_ref, task, plan_ref, rank, operation_id, policy)
    else:
        require(rank == 1 and settled['transfer_task_ref'] == task_ref and settled['task'] == task
                and settled['operation_id'] == operation_id, '原母项转存已核回执与当前下载范围不一致')
        evidence, item, scope, targets = (settled[key] for key in ('auth', 'item', 'scope', 'targets'))
    auth = {
        **evidence,
        'download_provider': WINDOWS_CLIENT if evidence.get('acquisition_scope') == 'project_folder' else 'dsh_builtin_browser',
        'session_id': session, 'browser_session': browser['browserSession'],
        'intake_binding': frozen,
    }
    return task, route, registered, auth, item, scope, targets


def saved_download_readback_scope(task, route, auth, item, scope, targets):
    """Freeze the transfer facts, including its historical browser binding."""
    require(auth.get('acquisition_scope') == 'project_folder' and len(targets) == 1,
            '客户端下载能力任务仅用于已转存并读回的唯一母文件夹')
    mother, target_id = next(iter(targets.items()))
    frozen = auth['intake_binding']
    local = {}
    if frozen.get('layout') == UNIFIED_INTAKE_LAYOUT:
        target = unified_folder_path(dsh.PROJECT, frozen, item['resource_version_id'], mother)
        local['local_intake'] = {'layout': UNIFIED_INTAKE_LAYOUT,
                                 'default_root': target.parent.parent.relative_to(dsh.PROJECT).as_posix(),
                                 'download_parent': target.parent.relative_to(dsh.PROJECT).as_posix()}
    return {'transfer_task_ref': auth['transfer_task_ref'], 'transfer_claim_ref': auth['transfer_claim_ref'],
            'operation_id': auth['operation_id'], 'journal_readback_ref': auth['journal_readback_ref'],
            'resource_version_id': item['resource_version_id'], 'target': scope['destination'],
            'root_name': mother, 'target_root_id': target_id, 'browser_binding': route['browser_binding'],
            'client_account_ref': (task.get('inputs') or {}).get('current_account_ref') or route['readback_ref'], **local}


def require_download_gate(policy, route, item, scope):
    queue = policy.CrawlQueue(policy.BRANCH / 'state').status()
    execution_scope = {'article_id': item['article_id'], 'source_sha256': scope['source_sha256'],
                       'permission': scope.get('download_historical_hold')}
    state = dsh.download_stage_gate(policy, queue, route, execution_scope)
    require(state == 'awaiting_verified_runner', {
        'platform_hold': '平台仍暂停，须先完成原会话的只读验证回证',
        'project_hold': '该项目仍有暂停记录，请先按原任务对账',
        'dispatch_requires_reconciliation': '旧队列须保持暂停，已有执行须先对账',
        'dedicated_route_not_enabled': '当前没有专用 DSH 的正式转存归属',
    }.get(state, '当前下载门禁尚未就绪'))


def inspect(transfer_id, rank, operation_id, output_folder, runner_id, account_id, policy):
    workspace = dsh.PROJECT
    task, route, registered, auth, item, scope, targets = reviewed_transfer(transfer_id, rank, operation_id, policy)
    require_download_gate(policy, route, item, scope)
    project_folder = auth.get('acquisition_scope') == 'project_folder'
    frozen = auth['intake_binding']
    unified = frozen.get('layout') == UNIFIED_INTAKE_LAYOUT
    fixed_output = None
    if unified:
        require(project_folder and len(targets) == 1, '统一收件入口须绑定唯一官方母文件夹')
        fixed_output = unified_folder_path(workspace, frozen, item['resource_version_id'], next(iter(targets)))
    output = intake_destination(workspace, policy, frozen, output_folder, fixed_output=fixed_output)
    ensure_unapproved(workspace, operation_id, auth['transfer_task_ref'], rank, output)
    auth['output_folder'] = output
    files = scope['files']
    budget = scope['bytes']
    if project_folder:
        require(not files and len(targets) == 1, '缺少母文件夹正式范围及下载容量依据')
        budget = folder_source_budget(scope, unified=unified)
        reserve_volume = fixed_output.parent.parent if unified else workspace
        require(local_folder_space(reserve_volume, budget, unified=unified)['state'] == 'space_available',
                '下载卷无法容纳本次母文件夹正式收件，当前可用空间不足')
        auth['client_identity'] = windows_client()
    else:
        require(bool(files), '逐文件下载必须有已确认的实际文件清单')
        require(all(row['bytes'] <= NATIVE_MAX_BYTES for row in files),
                '已确认范围包含超过内置浏览器 256 MiB 单文件上限的文件')

    _, runner_ref, runner = dsh.task_file(runner_id, policy.RECEIPTS, limit=65_536)
    auth['runner_receipt_ref'] = runner_ref
    if project_folder:
        downloaded_scope = saved_download_readback_scope(task, route, auth, item, scope, targets)
        require(account_id in (None, runner_id), '母文件夹使用同次已转存的客户端下载账号读回')
        auth.update(client_account_ref=downloaded_scope['client_account_ref'], account_readback_ref=runner_ref,
                    range_manifest_ref=item['range_manifest_ref'], download_readback_scope=downloaded_scope)
        proof = (runner.get('result') or {}).get('dedicated_baidu_client_readback') or {}
        handoff = proof.get('web_client_handoff')
        if isinstance(handoff, dict) and handoff.get('method') == dsh.WEB_FOLDER_HANDOFF:
            auth['folder_initiation'] = dsh.WEB_FOLDER_HANDOFF
    else:
        expected_account_ref = route['readback_ref']
        checked_account = account_id or Path(expected_account_ref['path']).stem
        account_ref, account = dsh.verified_readback(checked_account, policy, registered, expected_target=scope['destination'])
        require((account_id is not None or account_ref == expected_account_ref) and account['browser_binding'] == route['browser_binding'],
                '当前网盘账号和目标读回与该项转存会话不同')
        auth['account_readback_ref'] = account_ref
    dsh.verify_download_runner(auth, policy, registered)
    require(policy.execution_route(workspace) == route,
            '核对期间专用 DSH 执行归属或平台状态发生变化')
    require_download_gate(policy, route, item, scope)
    return {'authorization': auth, 'route_revision': route['revision'], 'article_id': item['article_id'],
            'range_manifest_ref': item['range_manifest_ref'], 'title': scope.get('title'), 'cloud_folder': scope['destination'],
            'files': files, 'target_roots': targets, 'project_folder': project_folder, 'budget_bytes': budget}


def authorize(transfer_id, rank, operation_id, output_folder, runner_id, account_id, policy, consent, *,
              direct_user_ref=None):
    require(type(rank) is int and rank > 0, '请输入正式转存范围内的项目顺位')
    require(isinstance(operation_id, str) and re.fullmatch(r'op-[a-f0-9]{64}', operation_id), '请输入正式转存流水编号')
    inputs = (transfer_id, rank, operation_id, output_folder, runner_id, account_id, policy)
    reviewed = inspect(*inputs)
    auth = reviewed['authorization']
    ident = sha256(f'{transfer_id}:{rank}:{operation_id}'.encode('utf-8')).hexdigest()[:40]
    task_id = 'download-' + ident
    if direct_user_ref is None:
        files = reviewed['files']
        title = reviewed['title'] or f"原发布项目 {reviewed['article_id']}"
        lines = [title, f"网盘目录 {reviewed['cloud_folder']}", f"正式收件 {dsh.PROJECT / auth['output_folder']}", '',
                 *(f"{row['file']}  ·  {row['bytes']:,} 字节" for row in files)]
        if reviewed['project_folder']:
            lines.append('从官网下载客户端的传输面板核对原项目，稳定实收后进入正式收件。')
            budget = reviewed['budget_bytes']
            caption = ('确认下载一个母文件夹。整项大小待核实，下载期间查看收件盘和原传输状态。'
                       if budget is None else f'确认下载一个母文件夹，按 {budget:,} 字节预算。')
        else:
            caption = f"确认下载这个项目的 {len(files)} 个文件，共 {sum(row['bytes'] for row in files):,} 字节。"
        if consent(lines, caption, title='Worldanalysis · 确认百度网盘下载', confirm_label='确认本次下载') is not True:
            return None
    require(inspect(*inputs) == reviewed, '确认期间任务、网盘读回、能力凭据或收件范围已变化，请重新核对')
    now = datetime.now(timezone.utc)
    confirmation = {'confirmed_at': now.isoformat(), 'user_message_reference': 'local_operator_download_dialog:' + task_id}
    if direct_user_ref is not None:
        transfer, _ = policy.pin(auth['transfer_task_ref'], policy.TASKS, 65_536, dsh.PROJECT)
        direct = direct_download_instruction(vars(policy), dsh.PROJECT, direct_user_ref, task_id, auth, transfer,
                                             reviewed['target_roots'])
        age = (now - checked_time(direct['confirmed_at'])).total_seconds()
        validity = direct.get('validity')
        require(age >= 0 and (age <= DOWNLOAD_CONFIRMATION_SECONDS or validity == SINGLE_WORK_ORDER),
                '直接用户下载授权已过期或时间尚未生效')
        confirmation = {'confirmed_at': direct['confirmed_at'], 'user_message_reference': direct['user_message_reference'],
                        'confirmation_channel': DIRECT_CHANNEL, 'direct_user_instruction_ref': direct_user_ref,
                        'bound_at': now.isoformat(),
                        **({'direct_user_validity': validity} if validity is not None else {})}
    record = {**auth, 'schema_version': 1, 'record_type': 'user_confirmation', 'producer': 'codex-control',
              'state': 'confirmed', 'execution_allowed': True, 'confirmation_actor': 'user', 'authorized_task_id': task_id,
              'operation': DOWNLOAD_OPERATION, **confirmation,
              'route_revision': reviewed['route_revision'], 'range_manifest_ref': reviewed['range_manifest_ref']}
    path = dsh.PROJECT / CONFIRMATIONS / f'{task_id}.json'
    try:
        dsh.create_record(path, record)
    except FileExistsError:
        raise ValueError('本项下载授权已存在，请按原编号核对') from None
    return {'task_id': task_id, 'authorization_ref': {'path': path.relative_to(dsh.PROJECT).as_posix(),
                                                     'sha256': dsh.digest(path)}}


def current_batch_download(request_id, expected_child=None):
    dsh.install_v4_import_path()
    from batch_work_order import validate_user_batch_order
    from transfer_requests import REQUESTS, batch_control_status, ranked_task_id, read_record, request_status

    workspace = dsh.PROJECT
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    control = batch_control_status(workspace, request_id)
    report = request_status(workspace, request_id)
    rank = report.get('active_item_rank')
    require(request.get('transport_first') is True and control['paused'] is False
            and report.get('state') in ('execution_response_received', 'projects_delivered')
            and type(rank) is int and 1 <= rank <= len(request['items']),
            '当前批次没有已按顺位转存的待下载项目')
    transfer_id = ranked_task_id(request_id, rank)
    require(report.get('active_task_id') == transfer_id and expected_child in (None, transfer_id),
            '当前项目与原批次顺位不同')
    context = dsh._native_saved_download_context(transfer_id)
    require(context is not None, '缺少当前母项目的唯一正式转存成功回执')
    policy, _, _, _, verified, _ = context
    _, task_ref, transfer = dsh.task_file(transfer_id, policy.TASKS, limit=65_536)
    inputs = transfer['inputs']
    order_ref = inputs.get('batch_order_ref')
    require(task_ref == verified['transfer_task_ref'] and inputs.get('transfer_request_ref') == request_ref
            and inputs.get('request_item_rank') == rank and isinstance(order_ref, dict),
            '当前母项目缺少原批次的明确下载委托')
    validate_user_batch_order(workspace, request_ref, order_ref, rank, operation='download_project_folder')
    return report['state'], control, request_ref, context, task_ref, inputs


def settled_batch_download_runner(policy, scope, identity):
    _, original, _ = dsh.task_file(identity['task_id'], policy.RECEIPTS, limit=65_536)
    runner_ref = dsh.latest_saved_download_runner_ref(policy, scope, original)
    runner_id = Path(runner_ref['path']).stem
    receipt, _ = policy.pin(runner_ref, policy.RECEIPTS, 65_536, dsh.PROJECT)
    proof = (receipt.get('result') or {}).get(CLIENT_RECEIPT_TYPE) or {}
    require(dsh.preflight_task(runner_id).get('dispatch_state') == 'response_received'
            and receipt.get('state') == 'ready_for_review' and proof.get('download_readback_scope') == scope
            and proof.get('official_account_logged_in') is True and proof.get('official_challenge_visible') is False
            and proof.get('provider') == WINDOWS_CLIENT and valid_client(proof.get('client_identity'))
            and proof.get('client_account_ref') == scope['client_account_ref']
            and proof.get('verified_web_root_id') == scope['target_root_id']
            and proof.get('root_download_control_read_only') is True
            and proof.get('cloud_subdirectories_entered_or_listed') is False
            and policy.fresh(proof, 300, datetime.now(timezone.utc)),
            '等待登记专用 DSH 核实同一项目的官方客户端下载能力')
    return runner_id, runner_ref


def authorize_current_batch_download(request_id):
    """Bind the existing user work order to one settled item's exact native download."""
    dsh.install_v4_import_path()
    from transfer_requests import batch_control_status, local_desktop_job

    workspace = dsh.PROJECT
    with local_desktop_job(workspace):
        state, control, request_ref, context, task_ref, inputs = current_batch_download(request_id)
        transfer_id = Path(task_ref['path']).stem
        policy, route, item, _, verified, identity = context
        order_ref = inputs['batch_order_ref']
        order, _ = policy.pin(order_ref, policy.DECISIONS, 65_536, workspace)
        task_id, operation_id = identity['download_task_id'], identity['operation_id']
        output = unified_folder_path(workspace, inputs['intake_binding'], item['resource_version_id'], verified['root_name'])
        require(output.parent.relative_to(workspace).as_posix() == verified['local_intake']['download_parent'],
                '正式下载位置与同版母项能力读回不同')
        try:
            _, auth_ref, prior = dsh.task_file(task_id, CONFIRMATIONS, limit=65_536)
        except FileNotFoundError:
            pass
        else:
            require(prior.get('item_rank') == 1 and prior.get('operation_id') == operation_id
                    and prior.get('output_folder') == output.relative_to(workspace).as_posix(),
                    '已有下载确认与同一转存流水或收件位置不同，请按原任务核对')
            verify_download_receipt(workspace, authorization_ref=auth_ref, transfer_task_ref=task_ref,
                                    expected_session=route['session_id'])
            return {'state': 'authorization_present', 'task_id': task_id, 'authorization_ref': auth_ref}
        require(state == 'execution_response_received', '已交付批次不能新建下载确认')
        runner_id, runner_ref = settled_batch_download_runner(policy, verified, identity)
        review_inputs = (transfer_id, 1, operation_id, str(output), runner_id, None, policy)
        reviewed = inspect(*review_inputs)
        require(reviewed['authorization']['runner_receipt_ref'] == runner_ref
                and reviewed['authorization']['download_readback_scope'] == verified
                and batch_control_status(workspace, request_id) == control,
                '下载能力读回或原批次暂停状态已改变')
        user_ref, confirmed = 'codex-turn:' + order['user_turn_id'], order['confirmed_at']
        record_id = direct_download_successor_id(task_id, user_ref, confirmed, SINGLE_WORK_ORDER)
        decision = {'schema_version': 1, 'record_type': 'user_direct_g_drive_download', 'producer': 'codex-control',
                    'record_id': record_id, 'state': 'confirmed', 'confirmation_actor': 'user',
                    'confirmation_channel': DIRECT_CHANNEL, 'execution_allowed': False, 'operation': DOWNLOAD_OPERATION,
                    'transfer_task_ref': task_ref, 'transfer_request_ref': request_ref, 'item_rank': 1,
                    'request_item_rank': inputs['request_item_rank'], 'operation_id': operation_id,
                    'output_folder': output.relative_to(workspace).as_posix(), 'user_message_reference': user_ref,
                    'confirmed_at': confirmed, 'validity': SINGLE_WORK_ORDER, 'batch_order_ref': order_ref}
        try:
            dsh.create_record(workspace / policy.DECISIONS / f'{record_id}.json', decision)
        except FileExistsError:
            pass
        _, direct_ref, pinned = dsh.task_file(record_id, policy.DECISIONS, limit=65_536)
        require(pinned == decision, '已存在的下载委托与原用户指令或正式收件不同')
        result = authorize(*review_inputs, None, direct_user_ref=direct_ref)
        require(result['task_id'] == task_id, '下载确认的任务编号与原转存流水不同')
        return {'state': 'authorized', **result}


def batch_download_notification_state(task_id):
    workspace = dsh.PROJECT
    if latest_receipt(workspace, task_id, WINDOWS_CLIENT) is not None:
        return 'download_receipt_present'
    markers = [dsh.DISPATCH_LOCK.parent / f'{task_id}.{suffix}.json'
               for suffix in ('attempt', 'accepted', 'notification-uncertain')]
    markers.append(workspace / ATTEMPTS / f'{task_id}.json')
    if any(path.exists() or path.is_symlink() for path in markers):
        return 'download_notification_recorded'
    if dsh.DISPATCH_LOCK.exists() or dsh.DISPATCH_LOCK.is_symlink():
        return 'dispatch_busy'
    return 'awaiting_download_notification'


def batch_download_dispatch_pending(request_id, transfer_id):
    """Read the current signed-client evidence and transport fences without contacting DSH."""
    try:
        state, _, _, context, _, _ = current_batch_download(request_id, transfer_id)
        policy, route, item, scope, verified, identity = context
        if (state != 'execution_response_received'
                or batch_download_notification_state(identity['download_task_id']) != 'awaiting_download_notification'):
            return False
        require_download_gate(policy, route, item, scope)
        settled_batch_download_runner(policy, verified, identity)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ensure_current_batch_download(request_id):
    """Prepare and notify the one original dedicated receiver after exact download authorization."""
    dsh.install_v4_import_path()
    from transfer_requests import local_desktop_job

    state, _, _, context, task_ref, _ = current_batch_download(request_id)
    policy, _, _, _, verified, identity = context
    task_id = identity['download_task_id']
    if state == 'projects_delivered':
        return {'task_id': task_id, 'dispatch_state': 'projects_delivered'}
    dispatch = batch_download_notification_state(task_id)
    if dispatch != 'awaiting_download_notification':
        return {'task_id': task_id, 'dispatch_state': dispatch}
    try:
        settled_batch_download_runner(policy, verified, identity)
    except (OSError, ValueError, KeyError, TypeError):
        return {'task_id': task_id, 'dispatch_state': 'awaiting_verified_download_runner'}
    if not dsh.desktop_preflight()['session']['read_only_ready']:
        return {'task_id': task_id, 'dispatch_state': 'desktop_not_ready'}
    authorized = authorize_current_batch_download(request_id)
    require(authorized['task_id'] == task_id, '正式下载确认对应的当前项目已改变')
    with local_desktop_job(dsh.PROJECT):
        _, _, _, latest, _, _ = current_batch_download(request_id, Path(task_ref['path']).stem)
        require(latest[-1]['download_task_id'] == task_id, '当前母项下载任务已改变')
        dispatch = batch_download_notification_state(task_id)
        if dispatch != 'awaiting_download_notification':
            return {'task_id': task_id, 'dispatch_state': dispatch}
        prepared = dsh.prepare_download(task_id)
        require(prepared['task_id'] == task_id, '正式下载任务与已确认的下载范围不同')
        try:
            sent = dsh.notify_bound_task('dsh_send_dedicated_download', {'taskId': task_id})
        except (OSError, ValueError, KeyError, TypeError):
            dispatch = batch_download_notification_state(task_id)
            if dispatch == 'awaiting_download_notification':
                raise
            return {'task_id': task_id, 'dispatch_state': dispatch}
        require(sent.get('accepted') is True and sent.get('taskId') == task_id and sent.get('sha256') == prepared['sha256'],
                '下载通知结果不明，须按原派发尝试及回执对账')
        return {'task_id': task_id, 'dispatch_state': 'download_notification_accepted'}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    operations = {'authorize-current-batch-download': authorize_current_batch_download,
                  'ensure-current-batch-download': ensure_current_batch_download}
    if argv and argv[0] in operations:
        batch = argparse.ArgumentParser(description='按原委托办理当前实际转存成功项目的正式下载')
        batch.add_argument('request_id', help='现有批次原申请编号')
        args = batch.parse_args(argv[1:])
        try:
            print(json.dumps(operations[argv[0]](args.request_id), ensure_ascii=False))
            return 0
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(str(error), file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(description='在本机确认一项已实际转存并读回目标的百度网盘下载')
    parser.add_argument('transfer_task', help='现有正式转存任务编号')
    parser.add_argument('item_rank', type=int)
    parser.add_argument('operation_id', help='已读回的原转存流水编号')
    parser.add_argument('--output-folder', required=True, help='已登记分类的独立项目收件目录')
    parser.add_argument('--runner-readback', required=True, help='当前登记 DSH 本机下载读回的任务编号')
    parser.add_argument('--account-readback', help='原账号回执已过期时提供新读回任务编号')
    parser.add_argument('--direct-user-ref', help='原申请和本次实际转存的独立直接用户授权记录路径')
    parser.add_argument('--direct-user-sha256', help='独立直接用户授权记录的固定指纹')
    args = parser.parse_args(argv)
    if (args.direct_user_ref is None) != (args.direct_user_sha256 is None):
        parser.error('--direct-user-ref 和 --direct-user-sha256 必须一起提供')
    direct_ref = ({'path': args.direct_user_ref, 'sha256': args.direct_user_sha256}
                  if args.direct_user_ref is not None else None)
    try:
        policy = dsh.transfer_policy()
        from transfer_requests import desktop_consent, local_desktop_job

        with local_desktop_job(dsh.PROJECT):
            result = authorize(args.transfer_task, args.item_rank, args.operation_id, args.output_folder,
                               args.runner_readback, args.account_readback, policy, desktop_consent,
                               direct_user_ref=direct_ref)
        print(json.dumps(result or {'state': 'cancelled'}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
