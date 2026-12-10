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


@contextmanager
def sealed_video(spec):
    """Keep verified bytes read-only while permitting our own alias renames."""
    if os.name != 'nt':
        raise ValueError('Windows file identities are required')
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = create(spec['path'], 0x80000000, 0x1 | 0x4, None, 3, 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(fd, 'rb') as stream:
        stat = os.fstat(stream.fileno())
        actual = (str(stat.st_dev), str(stat.st_ino), stat.st_size, stat.st_mtime_ns, stat.st_nlink)
        expected = tuple(spec[k] for k in ('volume_id', 'file_id', 'bytes', 'mtime_ns', 'hardlinks'))
        if actual != expected or hashlib.file_digest(stream, 'sha256').hexdigest() != spec['sha256']:
            raise ValueError('The retained video identity or bytes changed')
        yield


def alias_dependencies(workspace, plan_path, review_path):
    """Validate the named, exact closed-isolation scope before any mutation."""
    def inside(value):
        path = Path(value)
        if not path.is_absolute() or not path.is_relative_to(workspace) or path.resolve(strict=True) != path:
            raise ValueError('All paths must be actual workspace paths')
        return path

    def bound(ref):
        path = inside(ref['path'])
        if path.stat().st_size > 4_000_000 or hashlib.sha256(path.read_bytes()).hexdigest() != ref['sha256']:
            raise ValueError('A frozen dependency changed')
        return json.loads(path.read_text('utf-8-sig'))

    plan_file = inside(plan_path)
    if plan_file.stat().st_size > 4_000_000:
        raise ValueError('Plan exceeds the bounded input limit')
    plan_raw = plan_file.read_bytes()
    plan = json.loads(plan_raw)
    digest = hashlib.sha256(plan_raw).hexdigest()
    review_file = inside(review_path)
    if review_file.stat().st_size > 1_000_000:
        raise ValueError('Review exceeds the bounded input limit')
    review_raw = review_file.read_bytes()
    review = json.loads(review_raw)
    roles = json.loads((workspace / '整理结果/生产控制/上线状态.json').read_text('utf-8-sig'))
    who = review.get('reviewer', {})
    if (not isinstance(roles.get('test_thread'), str) or not roles['test_thread'].strip()
            or not isinstance(roles.get('analysis_thread'), str) or not roles['analysis_thread'].strip()
            or roles['test_thread'] == roles['analysis_thread']
            or review.get('kind') != 'exact_inactive_source_aliases_review' or review.get('decision') != '通过'
            or who.get('role') != '测试agent' or who.get('thread_id') != roles['test_thread']
            or not datetime.fromisoformat(who.get('reviewed_at', '')).tzinfo
            or review.get('approved_plan_sha256') != digest
            or review.get('executor_sha256') != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            or review.get('preserve_all_paths_and_bytes') is not True
            or review.get('no_active_writes_or_physical_independence_required') is not True):
        raise ValueError('Named independent code, scope and dependency review required')
    author = bound(review['author_dependency'])
    if (author.get('metadata_candidates', {}).get('sha256') != digest
            or author.get('this_chat_has_active_write', author.get(f"this_chat_has_active_{plan['sequence']}_write")) is not False
            or author.get('requires_independent_physical_allocation_for_current_author_task') is not False):
        raise ValueError('The owning analysis task must close its old isolation dependency')
    old, current = (bound(plan[k]) for k in ('old_isolation_intake', 'current_formal_intake'))
    if old != current:
        raise ValueError('The old and retained intakes differ')
    originals = {row['file']: row for row in current['sources']}
    roots = [inside(root) for root in plan['allowed_inactive_roots']]
    for root in roots:
        parts = root.relative_to(workspace).parts
        if (root.name != '原始资料' or not (parts[0] in ('_qa', '_temp')
                or parts[0] == '.runtime' and len(parts) > 1 and parts[1].startswith('repair-'))):
            raise ValueError('Only named closed test or repair material roots are eligible')
    files = plan['files']
    seen, allocations, keepers = set(), set(), set()
    if not files or len(files) > 1000 or len(roots) != len(set(roots)):
        raise ValueError('Invalid bounded alias plan')
    for row in files:
        relative = Path(row['name'])
        expected = originals[row['name']]
        keeper = inside(row['keeper']['path'])
        aliases = [inside(path) for path in row['all_candidate_aliases']]
        candidate = row['candidate_allocation']
        physical = candidate['volume_id'], candidate['file_id']
        kept = row['keeper']['volume_id'], row['keeper']['file_id']
        if (relative.is_absolute() or '..' in relative.parts or relative.suffix.lower() != '.mp4'
                or expected['sha256'] != row['expected_sha256'] or expected['bytes'] != candidate['bytes']
                or row['keeper']['bytes'] != candidate['bytes']
                or not keeper.is_relative_to(workspace / '整理结果/课程教材')
                or keeper != Path(plan['current_formal_intake']['path']).parents[2] / '原始资料' / relative
                or keeper in aliases or kept == physical or kept[0] != physical[0]
                or physical in allocations or kept in keepers
                or not aliases or len(aliases) != candidate['hardlinks']
                or len(set(aliases)) != len(aliases) or any(path in seen for path in aliases)
                or type(candidate.get('allocated_bytes')) is not int or candidate['allocated_bytes'] < 0
                or any(path not in [root / relative for root in roots] for path in aliases)):
            raise ValueError('Alias, type, allocation or source identity is outside the approved scope')
        seen.update(aliases)
        allocations.add(physical)
        keepers.add(kept)
    readers = review.get('required_readers')
    if not isinstance(readers, list) or not readers:
        raise ValueError('Exact old reading entries must be included in the named scope')
    for reader in readers:
        course = inside(reader['course'])
        note = Path(reader['note'])
        if (course not in [root.parent for root in roots] or note.parent != Path('课件')
                or note.suffix != '.md' or hashlib.sha256(inside(course / note).read_bytes()).hexdigest() != reader['body_sha256']
                or type(reader['images']) is not int or type(reader['raw_links']) is not int):
            raise ValueError('Old reader identity changed')
    return plan, review, digest, hashlib.sha256(review_raw).hexdigest()


def inactive_aliases(workspace, plan_path, *, review, phase, maximum_hash_bytes,
                     evidence_directory, authorization_reference, executable=None):
    """Convert all aliases, retain one custody link, then release only after named reading."""
    workspace = workspace.resolve(strict=True)
    if phase not in ('stage', 'finalize', 'verify') or not authorization_reference:
        raise ValueError('Explicit phase and current authorization reference required')
    out = evidence_directory.resolve()
    if (not out.is_relative_to(workspace / '_exchange/codex/cleanup/inactive-source-aliases')
            or out == workspace / '_exchange/codex/cleanup/inactive-source-aliases'):
        raise ValueError('Execution receipts must stay within the workspace')
    plan, approved, plan_sha, review_sha = alias_dependencies(workspace, plan_path, review)
    open_facts, _ = toolkit(workspace)
    from preservation_delivery import locked_windows_candidate, remove_exact_windows_file, single_data_stream
    from preservation import run_isolated_reader
    from project import put
    fields = ('volume_id', 'file_id', 'bytes', 'mtime_ns', 'hardlinks')

    def check(path, expected):
        actual = open_facts(Path(path))
        if any(actual[k] != expected[k] for k in fields):
            raise ValueError('File identity changed: ' + str(path))
        return actual

    def reading(prefix):
        if executable is None:
            raise ValueError('Actual Obsidian is required for pre-release and post-release reading')
        receipts = []
        for index, spec in enumerate(approved['required_readers']):
            target = out / f'{prefix}-reader-{index}.json'
            if target.exists():
                raise ValueError('Existing reader attempt must be reconciled; do not overwrite evidence')
            run_isolated_reader(Path(spec['course']), {'note': spec['note'], 'retained': {}}, target, executable)
            checks = json.loads(target.read_text('utf-8-sig'))['checks']
            if (len(checks) != 1 or checks[0]['document_sha256'] != spec['body_sha256']
                    or not checks[0]['reopened'] or not checks[0]['reachedBottom']
                    or checks[0]['missingRawLinks'] or checks[0]['horizontalOverflow']
                    or checks[0]['mode'] != 'preview' or checks[0]['rawLinks'] != spec['raw_links']
                    or len(checks[0]['images']) != spec['images']
                    or any(image.get('fit') is not True for image in checks[0]['images'])):
                raise ValueError('The exact converted old book did not pass native reading')
            receipts.append({'path': str(target), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()})
        return receipts

    cost = 0 if phase == 'verify' else sum(row['candidate_allocation']['bytes'] *
               (1 + len(row['all_candidate_aliases']) if phase == 'stage' else 2) for row in plan['files'])
    if cost > maximum_hash_bytes:
        raise ValueError('Complete operation exceeds the explicit hash budget')
    out.mkdir(parents=True, exist_ok=True)
    stage_path, result_path = out / 'inactive-source-alias-stage.json', out / 'inactive-source-alias-result.json'
    with locked(out / 'inactive-source-alias.lock'):
        if phase == 'stage':
            if stage_path.exists() or result_path.exists():
                raise ValueError('Existing attempt requires reconciliation; do not repeat it')
            # All paths and link counts are checked before changing the first file.
            for row in plan['files']:
                check(row['keeper']['path'], row['keeper'])
                for alias in row['all_candidate_aliases']:
                    check(alias, row['candidate_allocation'])
            state = {'state': 'staging', 'method': 'closed_isolation_exact_video_aliases',
                     'plan_sha256': plan_sha, 'review_sha256': review_sha,
                     'executor_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                     'authorization_reference': authorization_reference, 'groups': [], 'pending': None,
                     'before_free_bytes': shutil.disk_usage(workspace).free, 'hash_bytes_read_at_most': 0,
                     'media_copies_created': 0, 'started_at': datetime.now(timezone.utc).isoformat()}
            put(stage_path, state)
            for i, row in enumerate(plan['files']):
                aliases = [Path(path) for path in row['all_candidate_aliases']]
                keeper, candidate = row['keeper'], row['candidate_allocation']
                custody = out / f'custody-{i:04}.mp4'
                temporary = [path.with_name('.wa-source-link-' + uuid4().hex) for path in aliases]
                group = {'index': i, 'custody': str(custody), 'replaced': [], 'temporaries': [str(p) for p in temporary]}
                state['pending'] = group
                put(stage_path, state)
                os.link(aliases[0], custody)
                check(custody, {**candidate, 'hardlinks': candidate['hardlinks'] + 1})
                for path in temporary:
                    os.link(keeper['path'], path)
                retained = {**keeper, 'hardlinks': keeper['hardlinks'] + len(aliases),
                            'sha256': row['expected_sha256']}
                try:
                    single_data_stream(Path(keeper['path']))
                    state['hash_bytes_read_at_most'] += keeper['bytes']
                    with sealed_video(retained):
                        for j, (alias, temp) in enumerate(zip(aliases, temporary)):
                            check(temp, retained)
                            old = {**candidate, 'path': str(alias), 'sha256': row['expected_sha256'],
                                   'hardlinks': candidate['hardlinks'] + 1 - j}
                            single_data_stream(alias)
                            state['hash_bytes_read_at_most'] += candidate['bytes']
                            group['pending_alias'] = str(alias)
                            put(stage_path, state)
                            remove_exact_windows_file(old)
                            # No overwrite: an unexpected new object is preserved for reconciliation.
                            temp.rename(alias)
                            check(alias, retained)
                            group['replaced'].append(str(alias))
                            group['pending_alias'] = None
                            put(stage_path, state)
                    check(custody, {**candidate, 'hardlinks': 1})
                except BaseException:
                    # Restore a just-removed path from its already verified retained alias.
                    for alias, temp in zip(aliases, temporary):
                        if not alias.exists() and temp.exists():
                            check(temp, {**retained, 'hardlinks': open_facts(temp)['hardlinks']})
                            temp.rename(alias)
                    state['state'] = 'failed_preserved_requires_reconciliation'
                    put(stage_path, state)
                    raise
                group['keeper_after'] = retained
                group['custody_after'] = {**candidate, 'path': str(custody), 'hardlinks': 1,
                                          'sha256': row['expected_sha256']}
                state['groups'].append(group)
                state['pending'] = None
                put(stage_path, state)
                if i % 10 == 0:
                    print(json.dumps({'phase': phase, 'groups': i + 1, 'total': len(plan['files'])}), flush=True)
            state.update(state='staged', staged_at=datetime.now(timezone.utc).isoformat(),
                         actual_release_bytes=0, custody_allocations=len(state['groups']))
            put(stage_path, state)
            return state
        if result_path.exists() and phase != 'verify':
            raise ValueError('Existing release result requires reconciliation')
        state = json.loads(stage_path.read_text('utf-8-sig'))
        if (state['state'] != 'staged' or state['pending'] is not None or state['plan_sha256'] != plan_sha
                or state['review_sha256'] != review_sha or state['authorization_reference'] != authorization_reference):
            raise ValueError('The exact staged operation is required')
        if len(state['groups']) != len(plan['files']):
            raise ValueError('Incomplete staged collection')
        if phase == 'verify':
            result = json.loads(result_path.read_text('utf-8-sig'))
            if result['state'] != 'released' or result['pending'] is not None or result['plan_sha256'] != plan_sha:
                raise ValueError('Only a known fully released collection can be read back again')
            for row, group in zip(plan['files'], state['groups'], strict=True):
                if Path(group['custody_after']['path']).exists():
                    raise ValueError('Release outcome must be reconciled')
                for alias in row['all_candidate_aliases']:
                    check(alias, group['keeper_after'])
            prefix = 'post-' + uuid4().hex
            result['post_release_readers'] = reading(prefix)
            result.update(state='verified', verified_at=datetime.now(timezone.utc).isoformat())
            put(result_path, result)
            return result
        pre_readers = reading('pre')
        result = {'state': 'releasing', 'method': state['method'], 'plan_sha256': plan_sha,
                  'stage_sha256': hashlib.sha256(stage_path.read_bytes()).hexdigest(),
                  'review_sha256': review_sha, 'pre_release_readers': pre_readers,
                  'before_free_bytes': shutil.disk_usage(workspace).free, 'removed': [], 'pending': None,
                  'hash_bytes_read_at_most': 0, 'replaced_files': sum(len(g['replaced']) for g in state['groups']),
                  'released_allocated_bytes': 0, 'media_copies_created': 0}
        put(result_path, result)
        for row, group in zip(plan['files'], state['groups'], strict=True):
            keeper, old = group['keeper_after'], group['custody_after']
            for alias in row['all_candidate_aliases']:
                check(alias, keeper)
            check(old['path'], old)
            single_data_stream(Path(old['path']))
            single_data_stream(Path(keeper['path']))
            result['pending'] = group['index']
            put(result_path, result)
            result['hash_bytes_read_at_most'] += keeper['bytes'] + old['bytes']
            with locked_windows_candidate(keeper):
                remove_exact_windows_file(old)
            if Path(old['path']).exists():
                raise ValueError('Custody removal result is unknown')
            result['removed'].append(group['index'])
            result['released_allocated_bytes'] += old['allocated_bytes']
            result['pending'] = None
            put(result_path, result)
        result.update(state='released', released_at=datetime.now(timezone.utc).isoformat(),
                      after_free_bytes=shutil.disk_usage(workspace).free)
        result['volume_delta_bytes'] = result['after_free_bytes'] - result['before_free_bytes']
        put(result_path, result)
        result['post_release_readers'] = reading('post')
        for row, group in zip(plan['files'], state['groups'], strict=True):
            for alias in row['all_candidate_aliases']:
                check(alias, group['keeper_after'])
        result.update(state='verified', verified_at=datetime.now(timezone.utc).isoformat())
        put(result_path, result)
        return result


def inactive_alias_operation(workspace, path):
    """Read bounded completed receipts; staged custody is never counted as release."""
    try:
        if path.resolve(strict=True) != path or path.stat().st_size > 4_000_000:
            return None
        raw = path.read_bytes()
        result = json.loads(raw)
        stage_path = path.with_name('inactive-source-alias-stage.json')
        if stage_path.resolve(strict=True) != stage_path or stage_path.stat().st_size > 4_000_000:
            return None
        stage_raw = stage_path.read_bytes()
        stage = json.loads(stage_raw)
        groups = stage['groups']
        if (result['state'] != 'verified' or result['pending'] is not None or stage['state'] != 'staged'
                or result['stage_sha256'] != hashlib.sha256(stage_raw).hexdigest()
                or result['plan_sha256'] != stage['plan_sha256'] or result['review_sha256'] != stage['review_sha256']
                or set(result['removed']) != {g['index'] for g in groups}
                or len(result['removed']) != len(groups) or not groups
                or result['released_allocated_bytes'] != sum(g['custody_after']['allocated_bytes'] for g in groups)
                or type(result['volume_delta_bytes']) is not int):
            return None
        observations = []
        for key in ('pre_release_readers', 'post_release_readers'):
            seen = []
            for ref in result[key]:
                target = Path(ref['path'])
                if (target.parent != path.parent or target.resolve(strict=True) != target
                        or target.stat().st_size > 1_000_000):
                    return None
                data = target.read_bytes()
                if hashlib.sha256(data).hexdigest() != ref['sha256']:
                    return None
                check, = json.loads(data)['checks']
                if (not check['reopened'] or not check['reachedBottom'] or check['missingRawLinks']
                        or check['horizontalOverflow'] or check['mode'] != 'preview'
                        or any(image.get('fit') is not True for image in check['images'])):
                    return None
                seen.append((check['document_sha256'], len(check['images']), check['rawLinks']))
            observations.append(sorted(seen))
        if not observations[0] or observations[0] != observations[1]:
            return None
        return {'title': '已闭合验收库的原片重复占用', 'files': len(result['removed']),
                'preserved_aliases': result['replaced_files'],
                'retired_allocation_bytes': result['released_allocated_bytes'],
                'observed_volume_delta_bytes': result['volume_delta_bytes'],
                'evidence': {'path': path.relative_to(workspace).as_posix(),
                             'sha256': hashlib.sha256(raw).hexdigest()}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def received_reader_operation(workspace, path):
    """Read one qualified successor; do not grant mother-folder retirement."""
    try:
        receipt_root = workspace / '_exchange/codex/cleanup/received-reader-media-sharing'

        def small(reference):
            target = Path(reference['path'])
            if (not target.is_absolute() or not target.is_relative_to(workspace)
                    or target.resolve(strict=True) != target or target.stat().st_size > 4_000_000):
                raise ValueError('Not a bounded workspace evidence file')
            raw = target.read_bytes()
            if hashlib.sha256(raw).hexdigest() != reference['sha256']:
                raise ValueError('Evidence changed')
            return json.loads(raw)

        def digest(value):
            return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                             separators=(',', ':')).encode('utf8')).hexdigest()

        if (path.parent.parent != receipt_root or path.name != 'receipt.json'
                or path.resolve(strict=True) != path or path.stat().st_size > 4_000_000):
            return None
        raw = path.read_bytes()
        row = json.loads(raw)
        verified_at = datetime.fromisoformat(row['verified_at'])
        if verified_at.tzinfo is None or verified_at.utcoffset() is None:
            return None
        scope, source = row['scope'], row['scope']['received_source']
        basis, pairs = scope['basis'], scope['pairs']
        if (row['state'] != 'verified' or row.get('pending') is not None
                or type(row.get('observed_volume_delta_bytes')) is not int
                or scope['method'] != 'signed_received_scope_reader_video_allocation'
                or source['method'] != scope['method'] or 'mother_receipt' in scope
                or digest({k:v for k,v in scope.items() if k != 'scope_sha256'}) != scope['scope_sha256']
                or digest({k:v for k,v in source.items() if k != 'scope_sha256'}) != source['scope_sha256']
                or path.parent.name != source['scope_sha256'] or scope['source_scope_sha256'] != source['scope_sha256']
                or basis != source['basis'] or not pairs
                or row['removed'] != list(range(len(pairs)))
                or row['retired_allocation_bytes'] != sum(p['candidate']['allocated_bytes'] for p in pairs)):
            return None
        roles = json.loads((workspace / '整理结果/生产控制/上线状态.json').read_text(encoding='utf8'))
        review = small(row['independent_review'])
        if (review['kind'] != 'exact_reader_video_allocation_review' or review['decision'] != '通过'
                or review['reviewer']['thread_id'] != roles['test_thread']
                or review['reviewer']['role'] != '测试agent'
                or scope['scope_sha256'] not in review['approved_scope_sha256']):
            return None
        small(source['selection']['owner_dependency'])
        small(source['project_manifest'])
        if set(source['formal_proofs']) != {'publication', 'independent_review', 'reader'}:
            return None
        proofs = {k: small(v) for k, v in source['formal_proofs'].items()}
        expected = proofs['reader']['checks'][0]
        for field in ('reader_while_staged', 'reader_after_release'):
            checked = small(row[field])['checks']
            if (len(checked) != 1 or checked[0]['document_sha256'] != basis['current_body_sha256']
                    or checked[0]['mode'] != 'preview' or checked[0]['reopened'] is not True
                    or checked[0]['reachedBottom'] is not True or checked[0]['missingRawLinks']
                    or checked[0]['horizontalOverflow'] or checked[0]['rawLinks'] != expected['rawLinks']
                    or {p['name'] for p in checked[0]['images'] if p.get('fit') is True} !=
                       {p['name'] for p in expected['images']}):
                return None
        entry = Path(basis['entry'])
        if (not entry.is_relative_to(workspace) or entry.resolve(strict=True) != entry
                or entry.stat().st_size > 4_000_000
                or hashlib.sha256(entry.read_bytes()).hexdigest() != basis['current_body_sha256']):
            return None
        batch_path = Path(basis['batch'])
        if (not batch_path.is_relative_to(workspace) or batch_path.resolve(strict=True) != batch_path
                or batch_path.stat().st_size > 4_000_000):
            return None
        batch = json.loads(batch_path.read_text(encoding='utf8'))
        current = [r for r in batch['projects'] if r['sequence'] == basis['sequence']]
        if (len(current) != 1 or current[0]['id'] != basis['project_id']
                or current[0]['status'] != basis['course_status']
                or current[0].get('scope_status') != basis['scope_status']
                or current[0]['source_sha256'] != basis['source_sha256']
                or Path(current[0]['publication']['entry']) != entry
                or current[0]['publication']['sha256'] != basis['current_body_sha256']):
            return None
        facts, _ = toolkit(workspace)
        for original in source['originals']:
            actual = facts(Path(original['path']))
            if any(actual[k] != original[k] for k in actual):
                return None
        for i, pair in enumerate(pairs):
            kept, candidate = facts(Path(pair['keeper']['path'])), facts(Path(pair['candidate']['path']))
            if (kept != candidate or kept['hardlinks'] != pair['keeper']['hardlinks'] + 1
                    or any(kept[k] != pair['keeper'][k] for k in ('volume_id', 'file_id', 'bytes', 'mtime_ns'))
                    or (path.parent / f'{i}.mp4').exists()):
                return None
        return {'title': '已签收教材阅读副本的重复占用', 'files': len(pairs),
                'observed_volume_delta_bytes': row['observed_volume_delta_bytes'],
                'retired_allocation_bytes': row['retired_allocation_bytes'], 'verified_at': row['verified_at'],
                'evidence': {'path': path.relative_to(workspace).as_posix(),
                             'sha256': hashlib.sha256(raw).hexdigest()}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _same_cloud_test_account(current, test):
    """Bind the empty-object test to an account, not just a reused browser."""
    def valid_digest(value):
        return (isinstance(value, str) and len(value) == 64
                and value != hashlib.sha256(b'').hexdigest()
                and all(c in '0123456789abcdef' for c in value))

    current_id = current.get('account_id_sha256')
    test_id = test.get('account_id_sha256')
    if current_id is not None or test_id is not None:
        return valid_digest(current_id) and valid_digest(test_id) and current_id == test_id

    evidence = current.get('account_evidence')
    current_reference = evidence.get('account_reference') if isinstance(evidence, dict) else None
    test_reference = test.get('account_reference')
    for reference in (current_reference, test_reference):
        if not isinstance(reference, dict) or reference.get('kind') != 'official_username':
            return False
        source = reference.get('source')
        if (not valid_digest(reference.get('sha256')) or not isinstance(source, dict)
                or source.get('origin') != 'https://passport.baidu.com'
                or source.get('field_label') != '用户名'):
            return False
    # This alternative is limited to the already authorized empty-object test;
    # it grants no course-cleanup eligibility or immutable-ID claim.
    return current_reference['sha256'] == test_reference['sha256']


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
        ('unused-dsh-runtime-cleanup.json', '未使用的程序副本', 'all_removed_paths_absent'),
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
    alias_root = workspace / '_exchange/codex/cleanup/inactive-source-aliases'
    for path in alias_root.glob('*/inactive-source-alias-result.json'):
        completed = inactive_alias_operation(workspace, path)
        if completed is not None:
            operations.append(completed)
    for path in (workspace / '_exchange/codex/cleanup/received-reader-media-sharing').glob('*/receipt.json'):
        completed = received_reader_operation(workspace, path)
        if completed is not None and datetime.fromisoformat(completed['verified_at']) >= baseline_at:
            operations.append(completed)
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
                    and _same_cloud_test_account(current, test)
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
    parser.add_argument('operation', choices=('deduplicate-reader-snapshots', 'inactive-video-aliases', 'status'))
    parser.add_argument('workspace', type=Path)
    parser.add_argument('plan', type=Path, nargs='?')
    parser.add_argument('--maximum-hash-gib', type=int)
    parser.add_argument('--authorization-reference')
    parser.add_argument('--evidence-directory', type=Path)
    parser.add_argument('--review', type=Path)
    parser.add_argument('--phase', choices=('stage', 'finalize', 'verify'))
    parser.add_argument('--obsidian-exe', type=Path)
    args = parser.parse_args()
    if args.operation == 'status':
        print(json.dumps(refresh_status(args.workspace), ensure_ascii=False))
        return
    if args.plan is None or args.maximum_hash_gib is None or not 1 <= args.maximum_hash_gib <= 128:
        parser.error('Hash budget must be between 1 and 128 GiB')
    if not args.authorization_reference:
        parser.error('Provide the actual current user authorization reference')
    if args.operation == 'inactive-video-aliases':
        if args.review is None or args.phase is None or args.evidence_directory is None:
            parser.error('Provide exact independent review, phase and evidence directory')
        print(json.dumps(inactive_aliases(args.workspace, args.plan, review=args.review, phase=args.phase,
                         maximum_hash_bytes=args.maximum_hash_gib * 1024 ** 3,
                         authorization_reference=args.authorization_reference,
                         evidence_directory=args.evidence_directory, executable=args.obsidian_exe), ensure_ascii=False))
        return
    print(json.dumps(deduplicate(args.workspace, args.plan,
                     maximum_hash_bytes=args.maximum_hash_gib * 1024 ** 3,
                     authorization_reference=args.authorization_reference,
                     evidence_directory=args.evidence_directory), ensure_ascii=False))


if __name__ == '__main__':
    main()
