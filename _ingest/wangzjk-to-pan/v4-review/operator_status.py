"""Read the most recent saved batch for the operator console."""

from datetime import datetime, timezone

from transfer_requests import (MAX_BATCH, REQUEST_ID, REQUESTS, batch_control_status,
                               protocol_path, read_record, request_status, stamp)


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
