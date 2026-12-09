"""Project and request dedicated, read-only checks of an exact cloud target."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
import sys
from unicodedata import category
from uuid import uuid4


KIND = 'dedicated_cloud_destination_readback'
PREFIX = 'dsh-cloud-destination-'
SESSION = re.compile(r'session-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z')
BINDING = Path('.runtime/dsh-worldanalysis/desktop-session-readback.json')
DEDICATED_ROOT = '/Worldanalysis'


def normalize_cloud_destination(path, *, private=False):
    if (not isinstance(path, str) or not path.startswith('/') or len(path) > 768
            or any(ord(char) < 32 or ord(char) == 127 or '\ud800' <= char <= '\udfff' or char in '%\\:' for char in path)
            or any(not part or part in ('.', '..') or part != part.strip() or part.endswith('.')
                   for part in path[1:].split('/'))):
        raise ValueError('网盘收件目录需填写完整且唯一的实际路径')
    if private:
        if path != DEDICATED_ROOT and not path.startswith('/apps/'):
            raise ValueError('请选择网盘根目录中的 /Worldanalysis，或网盘「应用」内的收件目录。')
        if (len(path.encode('utf-16-le')) > 1536 or any(category(char) in ('Cc', 'Cf') for char in path)
                or any(len(part.encode('utf-16-le')) > 512 for part in path[1:].split('/'))):
            raise ValueError('网盘收件目录含不可见字符或名称过长')
    return path


def is_private_cloud_destination(path):
    try:
        normalize_cloud_destination(path, private=True)
    except ValueError:
        return False
    return True


def validate_new_cloud_destination(path):
    target = normalize_cloud_destination(path, private=True)
    if target != DEDICATED_ROOT and len(target.removeprefix('/apps/').split('/')) > 2:
        raise ValueError('请在网盘「应用」下选择最多两层的接收目录，给项目母文件夹留一层。')
    return target


def registered_session(workspace):
    from workspace_paths import inspect_path, read_object

    path = workspace / BINDING
    try:
        if inspect_path(path, 'file')[0] != 'observed':
            return None
        binding = read_object(path, 8192)
        project_bound = ((binding.get('schema_version') == 1 and Path(binding.get('project_path', '')) == workspace)
                         or (binding.get('schema_version') == 2 and binding.get('project_path') == '.'))
        session = binding.get('session_id')
        if (project_bound and binding.get('purpose') == 'read_only_preflight'
                and isinstance(session, str) and SESSION.fullmatch(session)):
            return session
    except (OSError, TypeError, ValueError):
        pass
    return None


def check_prefix(path):
    return PREFIX + sha256(path.encode('utf-8')).hexdigest()[:32] + '-'


def inputs(path):
    return {'kind': KIND, 'cloud_destination': path}


def state(path, status='unverified', *, observed_at=None, **extra):
    return {'path': path, 'state': status, 'observed_at': observed_at, **extra}


def public_view(view):
    return {key: view[key] for key in ('path', 'state', 'observed_at')}


def read_candidate(workspace, path, task_id, session):
    from confirm_gate import stamp, valid_browser_binding
    from transfer_requests import DISPATCHES, RECEIPTS, TASKS, read_record, task_record

    task, ref = read_record(workspace, TASKS, task_id)
    checked_at = stamp(task.get('observed_at'))
    if checked_at is None or task != task_record(task_id, task.get('observed_at'), inputs(path)):
        return state(path, 'needs_review', task_id=task_id)
    attempt, _ = read_record(workspace, DISPATCHES, task_id, missing=True, suffix='.attempt.json')
    accepted, _ = read_record(workspace, DISPATCHES, task_id, missing=True, suffix='.accepted.json')
    receipt, _ = read_record(workspace, RECEIPTS, task_id, missing=True)
    if not any((attempt, accepted, receipt)):
        return state(path, 'awaiting_notification', task_id=task_id)
    dispatched_session = (attempt or {}).get('sessionId')
    identity = {'taskId': task_id, 'sessionId': dispatched_session, 'sha256': ref['sha256'], 'kind': KIND}
    if (not isinstance(dispatched_session, str) or not SESSION.fullmatch(dispatched_session)
            or not accepted or accepted.get('accepted') is not True
            or any(attempt.get(key) != value or accepted.get(key) != value for key, value in identity.items())):
        return state(path, 'needs_review', task_id=task_id)
    if receipt is None:
        return state(path, 'pending' if dispatched_session == session else 'needs_review', task_id=task_id)
    body = receipt.get('result')
    proof = body.get(KIND) if isinstance(body, dict) else None
    if (not isinstance(proof, dict) or type(receipt.get('schema_version')) is not int
            or receipt['schema_version'] != 1 or receipt.get('plan_version') != 'V4'
            or receipt.get('record_type') != 'dsh_receipt' or receipt.get('producer') != 'dsh'
            or receipt.get('state') not in ('needs_followup', 'ready_for_review')
            or receipt.get('authorization_ref') is not None or receipt.get('execution_allowed') is not False
            or receipt.get('demo') is True or receipt.get('task_id') != task_id or receipt.get('session_id') != dispatched_session
            or receipt.get('task_sha256') != ref['sha256'] or receipt.get('cwd') not in ('.', str(workspace), workspace.as_posix())
            or proof.get('target') != path or type(proof.get('cloud_submissions')) is not int or proof['cloud_submissions'] != 0
            or proof.get('cloud_subdirectories_entered_or_listed') is not False
            or proof.get('legacy_queue_changed') is not False):
        return state(path, 'needs_review', task_id=task_id)
    started, observed = stamp(attempt.get('at')), stamp(proof.get('observed_at'))
    if not started or not observed or not checked_at <= started <= observed <= datetime.now(timezone.utc):
        return state(path, 'needs_review', task_id=task_id)
    if receipt.get('state') == 'needs_followup' or dispatched_session != session:
        return state(path, 'unverified', observed_at=proof['observed_at'], task_id=task_id)
    if (receipt.get('state') != 'ready_for_review' or proof.get('evidence_class') != 'normal_dsh_browser_readback'
            or proof.get('target_readback_verified') is not True or proof.get('account_logged_in') is not True
            or proof.get('account_matches') is not True or proof.get('current_official_challenge_visible') is not False
            or not valid_browser_binding(proof.get('browser_binding'), share_required=False)):
        return state(path, 'needs_review', task_id=task_id)
    return state(path, 'verified', observed_at=proof['observed_at'], task_id=task_id)


def candidate_status(workspace, path, session):
    from transfer_requests import TASKS, protocol_path

    prefix = check_prefix(path)
    directory = protocol_path(workspace, TASKS, 'unused').parent
    candidates = []
    for item in directory.glob(f'{prefix}*.json'):
        if re.fullmatch(re.escape(prefix) + '[a-f0-9]{32}', item.stem):
            candidates.append((item.stat().st_mtime_ns, item.stem))
    if candidates:
        return read_candidate(workspace, path, max(candidates)[1], session)


def historical_readbacks(workspace, paths, session):
    """Use the latest pinned accepted ranked proof as a last observation, not a live operation."""
    from confirm_gate import stamp
    from transfer_requests import (RECEIPTS, REQUESTS, SCOPE_ID, _official_account_scope, _pinned_account_record,
                                   protocol_path, read_record)

    if not paths or not session:
        return {}
    directory = protocol_path(workspace, RECEIPTS, 'unused').parent
    found = {}
    for item in directory.glob('transfer-*-scope*.json'):
        if not SCOPE_ID.fullmatch(item.stem):
            continue
        try:
            receipt, ref = read_record(workspace, RECEIPTS, item.stem)
            proof = (receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
            target = proof.get('target')
            observed = stamp(proof.get('observed_at'))
            if (target not in paths or not observed or observed > datetime.now(timezone.utc)
                    or proof.get('account_matches') is not True or receipt.get('session_id') != session
                    or receipt.get('demo') is True or receipt.get('plan_version') != 'V4'
                    or receipt.get('state') not in ('ready_for_review', 'needs_followup')
                    or receipt.get('cwd') not in ('.', str(workspace), workspace.as_posix())
                    or (target in found and found[target][0] >= observed)):
                continue
            request_ref = proof['transfer_request_ref']
            request = _pinned_account_record(workspace, REQUESTS, request_ref)
            _official_account_scope(workspace, request, request_ref, ref, session)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        found[target] = observed, state(target, 'verified', observed_at=proof['observed_at'])
    return {path: row for path, (_, row) in found.items()}


def inspect_cloud_destinations(workspace, paths):
    session = registered_session(workspace)
    results = {}
    for path in paths:
        try:
            observed = candidate_status(workspace, path, session)
        except (OSError, ValueError, TypeError, KeyError):
            observed = state(path, 'needs_review')
        if observed is not None:
            results[path] = observed
    try:
        results.update(historical_readbacks(workspace, set(paths) - results.keys(), session))
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return {path: results.get(path, state(path)) for path in paths}


def prepare_cloud_check(workspace, path):
    """While the settings write lock is held, keep one unresolved task per target."""
    from transfer_requests import TASKS, now, publish_record, task_record

    status = inspect_cloud_destinations(workspace, {path})[path]
    if status['state'] != 'unverified':
        return status
    task_id = check_prefix(path) + uuid4().hex
    publish_record(workspace, TASKS, task_id, task_record(task_id, now(), inputs(path)))
    return state(path, 'awaiting_notification', task_id=task_id)


def dispatch_cloud_check(workspace, status):
    tools = str(workspace / '_tools')
    if tools not in sys.path:
        sys.path.append(tools)
    import dsh_dedicated
    from transfer_requests import desktop_paused

    route = dsh_dedicated.cutover_inspect()
    if (route['legacy_queue'] != 'paused' or desktop_paused(route['hold_scopes'], 'readback')
            or route['coordinator_held'] or route['dispatch_unsettled']
            or not route['desktop']['session']['read_only_ready']):
        raise ValueError('专用 DSH 当前无法只读核对，请稍后重试。')
    dsh_dedicated.notify_readback(status['task_id'])
