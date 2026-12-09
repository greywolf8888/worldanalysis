"""Bounded storage work over an existing inventory; never scans during browsing."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
from datetime import datetime, timezone, timedelta
from uuid import uuid4


def toolkit(workspace):
    location = workspace / '.runtime/course-production-worktree/_tools/course_production'
    if str(location) not in sys.path:
        sys.path.insert(0, str(location))
    from storage_inventory import open_facts, exact_digest
    return open_facts, exact_digest


def snapshot_path(workspace, relative):
    path = workspace / relative
    if Path(relative).is_absolute() or not path.is_relative_to(workspace):
        raise ValueError('Snapshot must stay within the workspace')
    parts = path.relative_to(workspace).parts
    if parts[0] not in ('_qa', '_temp', '.runtime'):
        raise ValueError('Canonical originals and formal libraries are excluded')
    moved = [i for i, part in enumerate(parts) if part.startswith('obsidian-render-')]
    if (len(moved) != 1 or moved[0] + 2 >= len(parts)
            or parts[moved[0] + 1] != '搬移后的学习库' or '原始资料' not in parts[moved[0] + 2:]):
        raise ValueError('Only disposable moved-reader material snapshots are eligible')
    if path.resolve(strict=True) != path:
        raise ValueError('Snapshot links are excluded')
    return path


def identity(facts):
    return tuple(facts[k] for k in ('volume_id', 'file_id', 'bytes', 'mtime_ns'))


@contextmanager
def locked(path):
    with path.open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def deduplicate(workspace, plan, *, maximum_hash_bytes, evidence_directory=None,
                authorization_reference):
    workspace = workspace.resolve(strict=True)
    if not plan.resolve(strict=True).is_relative_to(workspace):
        raise ValueError('Plan must stay in the workspace')
    raw = plan.read_bytes()
    selection = json.loads(raw)
    if not isinstance(authorization_reference, str) or not authorization_reference.strip():
        raise ValueError('The actual current authorization reference is required')
    out = evidence_directory or workspace / '.runtime/v4-storage-audit'
    if not out.resolve().is_relative_to(workspace):
        raise ValueError('Evidence must stay in the workspace')
    out.mkdir(parents=True, exist_ok=True)
    open_facts, exact_digest = toolkit(workspace)
    report = {'method': 'exact_same_bytes_in_inactive_moved_reader_snapshots',
              'authorization': authorization_reference,
              'plan': str(plan), 'plan_sha256': hashlib.sha256(raw).hexdigest(),
              'before_free_bytes': shutil.disk_usage(workspace).free, 'started_at': time.time(),
              'maximum_hash_bytes': maximum_hash_bytes, 'hashed_bytes': 0, 'released_allocated_bytes': 0,
              'replaced_files': 0, 'skipped': [], 'canonical_originals_changed': 0,
              'media_copies_created': 0, 'state': 'running'}
    summary = out / 'reader-snapshot-dedup-result.json'
    journal = out / 'reader-snapshot-dedup.jsonl'
    if summary.exists():
        previous = json.loads(summary.read_text(encoding='utf8'))
        if previous.get('state') == 'verified' and previous.get('plan_sha256') == report['plan_sha256']:
            return {**previous, 'already_completed': True}
        raise ValueError('Existing cleanup evidence needs reconciliation or a distinct execution receipt directory')
    summary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')

    def append(record):
        with journal.open('a', encoding='utf8') as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())

    with locked(out / '.reader-snapshot-dedup.lock'):
        for index, group in enumerate(selection['groups']):
            keeper_spec = group['keeper']
            try:
                keeper = snapshot_path(workspace, keeper_spec['path'])
                kept = open_facts(keeper)
                if identity(kept) != identity(keeper_spec):
                    raise ValueError('Keeper changed after selection')
                need = sum(spec['bytes'] for spec in group['candidates']) + kept['bytes']
                if report['hashed_bytes'] + need > maximum_hash_bytes:
                    report['skipped'].append({'group': index, 'reason': 'bounded_hash_budget'})
                    continue
                kept_hash = exact_digest({**kept, 'path': str(keeper)})
                report['hashed_bytes'] += kept['bytes']
                for spec in group['candidates']:
                    candidate = snapshot_path(workspace, spec['path'])
                    facts = open_facts(candidate)
                    if identity(facts) != identity(spec):
                        raise ValueError('Candidate changed after selection')
                    if facts['file_id'] == kept['file_id'] and facts['volume_id'] == kept['volume_id']:
                        continue
                    if facts['hardlinks'] != 1 or facts['volume_id'] != kept['volume_id']:
                        raise ValueError('Candidate allocation is shared or on another volume')
                    fingerprint = exact_digest({**facts, 'path': str(candidate)})
                    report['hashed_bytes'] += facts['bytes']
                    if fingerprint != kept_hash:
                        report['skipped'].append({'path': spec['path'], 'reason': 'different_bytes'})
                        continue
                    latest_kept, latest = open_facts(keeper), open_facts(candidate)
                    if identity(latest_kept) != identity(kept) or latest != facts:
                        raise ValueError('File changed before replacement')
                    event = {'operation': uuid4().hex, 'at': time.time(), 'path': spec['path'],
                             'keeper': keeper_spec['path'], 'sha256': fingerprint,
                             'candidate_before': facts, 'keeper_before': latest_kept}
                    append({**event, 'state': 'prepared'})
                    alias = candidate.with_name('.wa-snapshot-link-' + event['operation'])
                    try:
                        os.link(keeper, alias)
                        if identity(open_facts(alias)) != identity(kept) or open_facts(candidate) != facts:
                            raise ValueError('Replacement precondition changed')
                        os.replace(alias, candidate)
                    finally:
                        alias.unlink(missing_ok=True)
                    actual, actual_keeper = open_facts(candidate), open_facts(keeper)
                    if identity(actual) != identity(kept) or actual != actual_keeper:
                        raise RuntimeError('Replacement requires reconciliation')
                    append({**event, 'state': 'verified', 'after': actual,
                            'released_allocated_bytes': facts['allocated_bytes']})
                    report['released_allocated_bytes'] += facts['allocated_bytes'] or 0
                    report['replaced_files'] += 1
            except (OSError, ValueError) as error:
                report['skipped'].append({'group': index, 'reason': str(error)})
            report['after_free_bytes'] = shutil.disk_usage(workspace).free
            report['volume_delta_bytes'] = report['after_free_bytes'] - report['before_free_bytes']
            summary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
            if index % 5 == 0:
                print(json.dumps({'group': index, 'groups': len(selection['groups']),
                                  'replaced_files': report['replaced_files'],
                                  'released_allocated_bytes': report['released_allocated_bytes'],
                                  'hashed_bytes': report['hashed_bytes']}, ensure_ascii=False), flush=True)
    report.update(state='verified', finished_at=time.time(), after_free_bytes=shutil.disk_usage(workspace).free)
    report['volume_delta_bytes'] = report['after_free_bytes'] - report['before_free_bytes']
    summary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    return report


def peak_budget(available_bytes, components, *, reserve_bytes=0):
    """Count each future allocation once; already received bytes need no second reservation."""
    seen = set()
    incremental = 0
    unknown = []
    for item in components:
        key = item['allocation_id']
        if key in seen:
            raise ValueError('A future allocation was reserved twice')
        seen.add(key)
        total, received = item.get('peak_bytes'), item.get('already_allocated_bytes', 0)
        if total is None:
            unknown.append(key)
        elif type(total) is not int or type(received) is not int or not 0 <= received <= total:
            raise ValueError('Invalid allocation budget')
        else:
            incremental += total - received
    required = incremental + reserve_bytes
    return {'incremental_peak_bytes': incremental, 'reserve_bytes': reserve_bytes,
            'available_bytes': available_bytes, 'required_free_bytes': required,
            'unknown_allocations': unknown,
            'state': 'unknown' if unknown else 'ready' if available_bytes >= required else 'insufficient'}


def refresh_status(workspace):
    workspace = workspace.resolve(strict=True)
    evidence = workspace / '.runtime/v4-storage-audit'
    baseline = json.loads((evidence / 'workspace-inventory.json').read_text(encoding='utf8'))
    operations = []
    completed_retirements = {}
    baseline_at = (datetime.fromisoformat(baseline['observed_at'])-
                   timedelta(seconds=baseline.get('elapsed_seconds',0)))
    for name, label, good in (
        ('regenerable-cache-cleanup.json', '可重新生成的程序缓存', 'all_removed_paths_absent'),
        ('git-expired-object-cleanup.json', '过期且无引用的开发对象', 'refs_unchanged'),
        ('reader-snapshot-dedup-result.json', '历史阅读快照的重复占用', 'state'),
        ('model-download-cache-cleanup.json', '模型下载分块和重复文件', 'all_removed_paths_absent'),
    ):
        path = evidence / name
        if not path.is_file():
            continue
        raw = path.read_bytes()
        row = json.loads(raw)
        if (row.get(good) not in (True, 'verified') or row.get('state') not in (None, 'verified', 'removed_verified')
                or row.get('volume_delta_bytes') is None):
            continue
        count = row.get('replaced_files', row.get('removed_objects', len(row.get('removed', []))))
        operations.append({'title':label, 'files':count, 'observed_volume_delta_bytes':row['volume_delta_bytes'],
                           'evidence':{'path':path.relative_to(workspace).as_posix(),
                                       'sha256':hashlib.sha256(raw).hexdigest()}})
    for path in (workspace / '_exchange/codex/cleanup/project-folders').glob('*/receipt.json'):
        if path.is_symlink() or path.stat().st_size > 4_000_000:
            continue
        raw = path.read_bytes()
        row = json.loads(raw)
        at = datetime.fromisoformat(row['verified_at']) if row.get('verified_at') else None
        if row.get('state') == 'verified' and at:
            reference = row.get('post_cleanup_reader') or {}
            reader_path = Path(reference.get('path', ''))
            if (reader_path.is_relative_to(workspace) and reader_path.is_file()
                    and reader_path.resolve(strict=True) == reader_path
                    and reader_path.stat().st_size <= 1_000_000):
                reader_raw = reader_path.read_bytes()
                reader = json.loads(reader_raw)
                basis = row['scope']['basis']
                checks = reader.get('checks', [])
                if (hashlib.sha256(reader_raw).hexdigest() == reference.get('sha256')
                        and len(checks) == 1 and checks[0].get('document_sha256') == basis['current_body_sha256']
                        and checks[0].get('reopened') is True and checks[0].get('reachedBottom') is True
                        and checks[0].get('missingRawLinks') == []):
                    completed_retirements[basis['project_id']] = {
                        'project_id':basis['project_id'], 'verified_at':row['verified_at'],
                        'edition_sha256':basis['current_body_sha256']}
            if at >= baseline_at and type(row.get('observed_volume_delta_bytes')) is int:
                operations.append({'title':'已保全教材的重复下载目录', 'files':len(row['removed_files']),
                    'observed_volume_delta_bytes':row['observed_volume_delta_bytes'],
                    'evidence':{'path':path.relative_to(workspace).as_posix(),
                                'sha256':hashlib.sha256(raw).hexdigest()}})
    shared_root = workspace / '_exchange/codex/cleanup/reader-media-sharing'
    for path in shared_root.glob('*/receipt.json'):
        if path.resolve() != path or path.stat().st_size > 4_000_000:
            continue
        raw = path.read_bytes()
        row = json.loads(raw)
        if row.get('state') != 'verified' or type(row.get('observed_volume_delta_bytes')) is not int:
            continue
        at = datetime.fromisoformat(row['verified_at'])
        if at < baseline_at:
            continue
        scope = row['scope']
        original_ref = scope['mother_receipt']
        original_path = Path(original_ref['path'])
        try:
            if (not original_path.is_relative_to(workspace) or original_path.resolve() != original_path
                    or original_path.stat().st_size > 4_000_000):
                continue
            original_raw = original_path.read_bytes()
            if hashlib.sha256(original_raw).hexdigest() != original_ref['sha256']:
                continue
            sys.path.insert(0, str(workspace / '_ingest/wangzjk-to-pan/v4-review'))
            from cleanup_projection import shared_video_members
            mother_scope = json.loads(original_raw)['scope']
            members = shared_video_members(workspace, mother_scope, Path(scope['basis']['entry']))
            if len(members) != len(scope['pairs']):
                continue
        except (OSError, ValueError, KeyError, TypeError, ImportError):
            continue
        operations.append({'title': '正式保留库与阅读库的原片重复占用', 'files': len(members),
            'observed_volume_delta_bytes': row['observed_volume_delta_bytes'],
            'retired_allocation_bytes': row['retired_allocation_bytes'],
            'evidence': {'path': path.relative_to(workspace).as_posix(),
                         'sha256': hashlib.sha256(raw).hexdigest()}})
    usage = shutil.disk_usage(workspace)
    report = {'schema_version':1, 'record_type':'workspace_storage_status',
              'observed_at':datetime.now(timezone.utc).isoformat(),
              'baseline_free_bytes':baseline['before']['free'],
              'baseline_observed_at':baseline_at.isoformat(),
              'free_bytes':usage.free, 'total_bytes':usage.total,
              'observed_net_volume_delta_bytes':usage.free-baseline['before']['free'],
              'operations':operations, 'minimum_free_percent':10,
              'completed_retirement_readers':list(completed_retirements.values()),
              'warning':usage.free < usage.total / 10,
              'retained':['正式教材和个人笔记','正式课程原件与必要附件','关键核验记录','在用运行环境和有效回退记录']}
    # Cloud observations stay separate from both local bytes and historical-account receipts.
    pointer = evidence / 'cloud-readback-current.json'
    cloud = None
    if pointer.is_file():
        reference = json.loads(pointer.read_text(encoding='utf8'))
        value = reference.get('path', '')
        candidate = workspace / value
        if (value.startswith('_exchange/dsh/receipts/') and candidate.suffix == '.json'
                and candidate.resolve(strict=True).is_relative_to(workspace)
                and hashlib.sha256(candidate.read_bytes()).hexdigest() == reference.get('sha256')):
            cloud = candidate
    if cloud is not None:
        raw = cloud.read_bytes()
        receipt = json.loads(raw)
        current = receipt.get('result', {}).get('dedicated_storage_readback', {})
        if current.get('cloud_submissions') == 0 and current.get('target_verified') is True:
            report['current_cloud'] = {key:current.get(key) for key in (
                'observed_at','target','account_id_sha256','capacity','listing_complete',
                'eligible_candidate_count','authorized_test_object','cloud_submissions')}
            report['current_cloud']['direct_child_count'] = len(current.get('direct_children', []))
            report['current_cloud']['evidence'] = {'path':cloud.relative_to(workspace).as_posix(),
                                                    'sha256':hashlib.sha256(raw).hexdigest()}
    test_pointer = evidence / 'cloud-test-current.json'
    if cloud is not None and test_pointer.is_file():
        reference = json.loads(test_pointer.read_text(encoding='utf8'))
        candidate = workspace / reference.get('path', '')
        if (candidate.resolve(strict=True).is_relative_to(workspace / '_exchange/dsh/receipts')
                and candidate.is_file() and candidate.stat().st_size <= 65536):
            raw = candidate.read_bytes()
            receipt = json.loads(raw)
            test = receipt.get('result', {}).get('dedicated_storage_test', {})
            if (hashlib.sha256(raw).hexdigest() == reference.get('sha256')
                    and receipt.get('state') == 'ready_for_review' and test.get('test_completed') is True
                    and test.get('target') == current.get('target')
                    and test.get('browser_binding') == current.get('browser_binding')
                    and test.get('empty_verified') is True and test.get('other_material_changed') is False
                    and test.get('permanent_delete_attempted') is False and test.get('recycle_bin_emptied') is False
                    and test.get('restored_object_id') == test.get('created_object_id')
                    and test.get('final_parent_state', {}).get('frozen_id_present') is False
                    and test.get('final_recycle_bin_state', {}).get('same_frozen_id_visible') is True):
                report['cloud_empty_test'] = {'completed':True, 'observed_at':test['observed_at'],
                    'final_state':'recycle_bin', 'course_material_changed':False,
                    'actual_cloud_release_bytes':0, 'evidence':reference}
    target = evidence / 'space-state.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    os.replace(temporary, target)
    return report


def sample_pressure(workspace):
    """Called by the existing coordinator tick; reads no course trees or model data."""
    path = workspace / '.runtime/v4-storage-audit/space-state.json'
    if not path.is_file() or path.stat().st_size > 65536:
        return None
    current = json.loads(path.read_text(encoding='utf8'))
    if current.get('record_type') != 'workspace_storage_status':
        return None
    usage = shutil.disk_usage(workspace)
    warning = usage.free < usage.total * current.get('minimum_free_percent', 10) / 100
    previous_free, previous_warning = current.get('free_bytes'), current.get('warning')
    current.update(free_bytes=usage.free, total_bytes=usage.total, warning=warning,
                   observed_at=datetime.now(timezone.utc).isoformat(),
                   observed_net_volume_delta_bytes=usage.free-current['baseline_free_bytes'])
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding='utf8')
    os.replace(temporary, path)
    if warning != previous_warning or previous_free is None or abs(usage.free-previous_free) >= 1024**3:
        with path.with_name('capacity-events.jsonl').open('a',encoding='utf8') as stream:
            stream.write(json.dumps({k:current[k] for k in ('observed_at','free_bytes','total_bytes','warning')})+'\n')
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('deduplicate-reader-snapshots', 'status'))
    parser.add_argument('workspace', type=Path)
    parser.add_argument('plan', type=Path, nargs='?')
    parser.add_argument('--maximum-hash-gib', type=int)
    parser.add_argument('--authorization-reference')
    parser.add_argument('--evidence-directory', type=Path)
    args = parser.parse_args()
    if args.operation == 'status':
        print(json.dumps(refresh_status(args.workspace), ensure_ascii=False))
        return
    if args.plan is None or args.maximum_hash_gib is None or not 1 <= args.maximum_hash_gib <= 128:
        parser.error('Hash budget must be between 1 and 128 GiB')
    if not args.authorization_reference:
        parser.error('Provide the actual current user authorization reference')
    print(json.dumps(deduplicate(args.workspace, args.plan,
                     maximum_hash_bytes=args.maximum_hash_gib * 1024 ** 3,
                     authorization_reference=args.authorization_reference,
                     evidence_directory=args.evidence_directory), ensure_ascii=False))


if __name__ == '__main__':
    main()
