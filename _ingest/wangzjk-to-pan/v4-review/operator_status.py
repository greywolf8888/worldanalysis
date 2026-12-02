"""Read saved status for the operator console."""

from datetime import datetime, timezone
from pathlib import Path
import re

from transfer_requests import (MAX_BATCH, REQUEST_ID, REQUESTS, batch_control_status,
                               protocol_path, read_record, request_status, stamp)

REVIEW_PROGRESS = Path('整理结果/生产控制/20261201-v3阶段.json')
REVIEW_RUN_ID = '20261201-v3-local'
REVIEW_STAGES = (
    ('source', '原文与项目选择'), ('acquisition', '资料取得'), ('intake', '本地实收'),
    ('receipt', '实收签收'), ('dispatch', '派发与领取'), ('extraction', '原件取材'),
    ('points', '教学要点'), ('draft', '教材成稿'), ('semantic', '出处与原意核对'),
    ('regression', '成稿复查'), ('review', '独立验收'), ('revision', '问题修订'),
    ('publication', '正式收纳'), ('readback', '同版阅读'),
)
REVIEW_STATES = {'not_run', 'pending', 'running', 'done', 'blocked', 'failed', 'review', 'unknown', 'not_applicable'}
REVIEW_METHODS = {'executed', 'reused', 'read_only', 'unverified'}
PRIVATE_LOCATION = re.compile(r'[a-z][a-z0-9+.-]{1,20}://|\b[a-z]:[/\\]|\\\\', re.IGNORECASE)


def review_text(value, limit):
    if (not isinstance(value, str) or len(value) > limit or (value and not value.isprintable())
            or PRIVATE_LOCATION.search(value)):
        raise ValueError('invalid display text')
    return value.strip()


def review_progress(workspace):
    """Read only the current run's public summary, independent of the catalog index."""
    from workspace_paths import inspect_path, read_object

    try:
        path = workspace / REVIEW_PROGRESS
        if inspect_path(path, 'file')[0] == 'missing':
            return {'sync_state': 'unavailable'}
        record = read_object(path, 64 * 1024)
        recorded_at = stamp(record.get('updated_at'))
        if (type(record.get('schema_version')) is not int or record['schema_version'] != 1
                or record.get('run_id') != REVIEW_RUN_ID or not recorded_at
                or recorded_at > datetime.now(timezone.utc)):
            raise ValueError('invalid run identity or time')
        stage_labels = dict(REVIEW_STAGES)
        rows = record['stages']
        if not isinstance(rows, list) or len(rows) > len(stage_labels):
            raise ValueError('invalid stage list')
        stages = {}
        for row in rows:
            key, state, method = row['id'], row['state'], row['method']
            seen_at = stamp(row.get('observed_at'))
            if (key not in stage_labels or key in stages or state not in REVIEW_STATES
                    or method not in REVIEW_METHODS or not seen_at or seen_at > recorded_at
                    or (state == 'done' and method == 'unverified')
                    or (state == 'running' and method != 'executed')):
                raise ValueError('invalid stage identity or state')
            stages[key] = {'id': key, 'state': state, 'method': method, 'observed_at': row['observed_at'],
                           **{name: review_text(row[name], limit) for name, limit in (
                               ('owner', 80), ('scope', 180), ('result', 360), ('next', 360),
                           ) if name in row}}
        return {
            'sync_state': 'live', 'updated_at': record['updated_at'],
            'title': review_text(record['title'], 80),
            'scope': review_text(record['scope'], 180) if 'scope' in record else '',
            'stages': [
                {**stages.get(key, {'id': key, 'state': 'unknown', 'method': 'unverified'}), 'label': label}
                for key, label in REVIEW_STAGES
            ],
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {'sync_state': 'unavailable'}


def latest_batch(workspace, local):
    try:
        directory = protocol_path(workspace, REQUESTS, 'unused').parent
    except (OSError, ValueError):
        return None

    recorded = []
    now = datetime.now(timezone.utc)
    for path in directory.glob('transfer-*.json'):
        if not REQUEST_ID.fullmatch(path.stem):
            continue
        try:
            request, _ = read_record(workspace, REQUESTS, path.stem)
            observed = stamp(request.get('observed_at'))
            if (request.get('record_id') == path.stem and request.get('record_type') == 'transfer_request'
                    and request.get('producer') == 'codex-control' and observed and observed <= now
                    and isinstance(request.get('items'), list) and 1 <= len(request['items']) <= MAX_BATCH):
                recorded.append((observed, path.stem, request))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    if not recorded:
        return None

    _, request_id, request = max(recorded, key=lambda entry: entry[:2])
    count = len(request['items'])
    result = {'href': '/?batch=' + request_id, 'submitted_at': request['observed_at'],
              'item_count': count, 'state': 'needs_review', 'received_files': None,
              'delivered_count': None, 'resource_count': None}
    try:
        report = request_status(workspace, request_id)
        result['paused'] = batch_control_status(workspace, request_id)['paused']
        items = local.batch_items(workspace, request, report)
        if len(items) != count or {row['item_rank'] for row in items} != set(range(1, count + 1)):
            return result
        delivered = sum(row.get('phase') == 'delivered' for row in items)
        resources = sum(row.get('phase') == 'resource_archived' for row in items)
        state = report['state']
        if state == 'projects_delivered' and delivered + resources != count:
            state = 'needs_review'
        files = [(row.get('folders') or {}).get('source', {}).get('files') for row in items]
        result.update(state=state, delivered_count=delivered, resource_count=resources)
        if all(row.get('download_complete') is True for row in items) and all(type(n) is int and n > 0 for n in files):
            result['received_files'] = sum(files)
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return result
