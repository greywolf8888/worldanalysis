"""Resolve one approved share inside the dedicated DSH host's private pipe."""

import json
import os
import re
import sys

import dsh_dedicated as dsh


def require(value):
    if not value:
        raise ValueError('protected_share_unavailable')


def resolve_reference(purpose, task_id, rank, session_id):
    dsh.install_v4_import_path()
    from catalog_model import open_index, source_key
    from share_locations import EXTRACTION_CODE, SITE
    import transfer_requests as protocol

    scope_id = re.fullmatch(r'(transfer-[a-f0-9]{40})-scope(?:-[a-zA-Z0-9_-]{1,24})?', task_id)
    require(scope_id and purpose in {'open', 'submit'})
    binding = dsh.read_desktop_binding()
    discovery = dsh.read_json(dsh.DESKTOP_DISCOVERY)
    require(discovery.get('pid') == os.getppid() and binding['session_id'] == session_id)
    observed = dsh.bridge_probe(discovery, session_id=session_id)['session']
    observed_role = dsh.desktop_session_summary(observed, binding)
    require(observed_role['identity_verified'] and observed_role['role_verified'] and observed['state']['running'] is True
            and observed_role['state'] == 'busy')

    root = dsh.PROJECT
    scope, scope_ref = protocol.read_record(root, protocol.TASKS, task_id)
    request_id = scope_id[1]
    request, request_ref = protocol.read_record(root, protocol.REQUESTS, request_id)
    active = dsh.preflight_task(task_id)
    inputs = scope.get('inputs')
    source_preflight = isinstance(inputs, dict) and inputs.get('source_preflight_only') is True
    matched_scope = (protocol.valid_source_preflight(scope, request, request_ref, task_id, rank)
                     if source_preflight else protocol.valid_scope_inputs(inputs, request_ref))
    require(scope.get('target_role') == 'dedicated_dsh' and scope.get('state') == 'ready'
            and scope.get('execution_allowed') is False and scope.get('authorization_ref') is None
            and matched_scope
            and inputs.get('item_rank', rank) == rank
            and active.get('receipt') == 'missing' and active.get('dispatch_state') == 'notification_accepted'
            and active.get('dispatch_session_id') == session_id)
    _, published_ref = protocol.read_record(root, protocol.TASKS, request_id, missing=True)
    require(published_ref is None and request.get('record_id') == request_id and request.get('record_type') == 'transfer_request'
            and request.get('producer') == 'codex-control' and request.get('execution_allowed') is False
            and request.get('state') == 'await_dsh_scope')
    items = request.get('items')
    require(isinstance(items, list) and 1 <= rank <= len(items) <= protocol.MAX_BATCH)
    if source_preflight:
        status = protocol.request_status(root, request_id)
        require(status['state'] != 'projects_delivered' and rank > status.get('active_item_rank', 1))
    item = items[rank - 1]
    require(item.get('item_rank') == rank and item.get('site_id') == SITE)
    library = open_index()
    version = library.by_id.get(item['resource_version_id']) or {}
    require(any(all(source.get(key) == item.get(key) for key in ('site_id', 'article_id', 'article_revision'))
                for source in version.get('sources', [])))
    locations = library.share_locations.get((SITE, item['article_id']), ())
    require(len(locations) == 1 and 'owner_export' in locations[0].origins)
    location = locations[0]
    require(isinstance(location.extraction_code, str) and EXTRACTION_CODE.fullmatch(location.extraction_code))
    if source_preflight and item.get('source_id'):
        require(item['source_id'] == 'src_' + (source_key(location.url) or ''))
    result = {'source': location.url, 'taskSha256': scope_ref['sha256']}
    if purpose == 'submit':
        result['code'] = location.extraction_code
    return result


def main():
    try:
        purpose, task_id, rank, session_id = sys.argv[1:]
        # The sole destination is an anonymous pipe to the registered DSH host.
        require(sys.stdout is not None and not sys.stdout.isatty())
        reference = resolve_reference(purpose, task_id, int(rank), session_id)
        sys.stdout.write(json.dumps(reference, separators=(',', ':')))
        return 0
    except Exception:
        # Resolver errors may contain protected catalog details. No exception text crosses this boundary.
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
