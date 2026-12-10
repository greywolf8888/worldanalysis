"""Share immutable, exact-byte course videos without changing any reading path.

Editable companions and personal notes are excluded. Old mother-folder receipts
remain immutable; a separately reviewed successor records the added hard link.
"""
import argparse
from contextlib import ExitStack
from datetime import datetime
import json
import os
from pathlib import Path
import shutil

from independent_facts import configured_reviewer
from preservation import companion_proofs, run_isolated_reader, utc_now, workspace_path
from preservation_delivery import (digest_json,
                                   locked_windows_candidate, move_exact_windows_file,
                                   path_absent, remove_exact_windows_file, single_data_stream)
from project import file_lock, local_child, put, read, sha
from storage_inventory import exact_digest, open_facts

METHOD = 'same_project_exact_reader_video_allocation'
RECEIPTS = '_exchange/codex/cleanup/reader-media-sharing'
FIELDS = ('volume_id', 'file_id', 'bytes', 'hardlinks', 'mtime_ns')


def reference(path):
    return {'path': str(path), 'sha256': sha(path)}


def checked_ref(workspace, ref):
    path = workspace_path(workspace, ref['path'])
    if sha(path) != ref['sha256']:
        raise ValueError('引用的同版证据已变化')
    return read(path)


def mother(workspace, ref):
    result = checked_ref(workspace, ref)
    scope = result['scope']
    digest = scope['scope_sha256']
    if (result['state'] != 'verified' or scope['method'] != 'staged_verified_project_folder'
            or digest_json({k: v for k, v in scope.items() if k != 'scope_sha256'}) != digest
            or Path(ref['path']) != local_child(workspace, f'_exchange/codex/cleanup/project-folders/{digest}/receipt.json')
            or not path_absent(workspace_path(workspace, scope['basis']['origin']))
            or not path_absent(Path(ref['path']).parent / 'original')):
        raise ValueError('需要已完成整目录清理且未被改写的正式回执')
    b = scope['basis']
    batch = read(workspace_path(workspace, b['batch']))
    rows = [row for row in batch['projects'] if row['sequence'] == b['sequence']]
    if len(rows) != 1:
        raise ValueError('批次项目身份不唯一')
    row = rows[0]
    if (row['id'] != b['project_id'] or row['status'] != '已验收'
            or Path(row['package']) != Path(b['package']) or row['source_sha256'] != b['source_sha256']
            or Path(row['publication']['entry']) != Path(b['entry'])
            or row['publication']['sha256'] != b['parent_body_sha256']
            or sha(workspace_path(workspace, b['entry'])) != b['current_body_sha256']
            or sha(local_child(Path(b['package']), '.course/ledger/intake.json')) != b['intake_sha256']):
        raise ValueError('正式课程正在续作或已不属于清理回执的同一版本')
    return scope


def plan(workspace, selection):
    if set(selection) == {'received_scope'}:
        from received_reader_sharing import METHOD as received_method, prepare_source
        scope = prepare_source(workspace, selection['received_scope'])
        source = {'received_source': scope}
        source_digest_field = 'source_scope_sha256'
        method = received_method
    elif set(selection) == {'mother_receipt'}:
        receipt = workspace_path(workspace, selection['mother_receipt'])
        original = reference(receipt)
        scope = mother(workspace, original)
        source = {'mother_receipt': original}
        source_digest_field = 'mother_scope_sha256'
        method = METHOD
    else:
        raise ValueError('只允许一个明确的整目录或收到范围副本资格入口')
    b = scope['basis']
    package = workspace_path(workspace, b['package'])
    reading = workspace_path(workspace, b['entry']).parent.parent
    kept_root = local_child(package, '原始资料')
    if kept_root == reading / '原始资料' or Path(scope['retained_root']) != kept_root:
        raise ValueError('需要独立的正式保留和阅读路径')
    signed = {item['file']: item['sha256'] for item in read(package / '.course/ledger/intake.json')['sources']}
    pairs = []
    for frozen in scope['retained']:
        name = frozen['name']
        if Path(name).suffix.casefold() != '.mp4' or scope['reader_assets'].get('原始资料/' + name) != signed.get(name):
            continue
        keeper, candidate = local_child(kept_root, name), local_child(reading, '原始资料/' + name)
        expected = frozen['sha256']
        keep = {'path': str(keeper), 'sha256': expected, **open_facts(keeper)}
        old = {'path': str(candidate), 'sha256': expected, **open_facts(candidate)}
        if any(keep[key] != frozen[key] for key in FIELDS):
            raise ValueError('正式保留件已不属于原签收身份')
        if (old['file_id'], old['volume_id']) == (keep['file_id'], keep['volume_id']):
            continue
        if (old['hardlinks'] != 1 or old['volume_id'] != keep['volume_id']
                or old['bytes'] != keep['bytes'] or expected != signed[name]
                or old['allocated_bytes'] is None):
            raise ValueError('阅读副本没有可独立释放且同卷的分配')
        single_data_stream(keeper)
        single_data_stream(candidate)
        pairs.append({'name': name, 'keeper': keep, 'candidate': old})
    if not pairs:
        raise ValueError('没有满足条件的重复原片分配')
    if len({(p['keeper']['volume_id'], p['keeper']['file_id']) for p in pairs}) != len(pairs):
        raise ValueError('同一正式分配在项目中有多个候选名，需先具名核对，禁止递增加链接')
    value = {'method': method, 'executor_sha256': sha(Path(__file__)),
             **source, source_digest_field: scope['scope_sha256'],
             'basis': b, 'pairs': pairs, 'editable_companions_included': False}
    return {**value, 'scope_sha256': digest_json(value)}


def validate_plan(scope):
    from received_reader_sharing import METHOD as received_method
    if (scope.get('method') not in (METHOD, received_method) or scope.get('editable_companions_included') is not False
            or digest_json({k: v for k, v in scope.items() if k != 'scope_sha256'}) != scope['scope_sha256']
            or not scope['pairs'] or len({p['name'] for p in scope['pairs']}) != len(scope['pairs'])):
        raise ValueError('原片共用范围摘要不符')


def source_scope(workspace, scope):
    if scope['method'] == METHOD:
        return mother(workspace, scope['mother_receipt'])
    from received_reader_sharing import validate_source
    return validate_source(workspace, scope['received_source'])


def selection_for(scope):
    if scope['method'] == METHOD:
        return {'mother_receipt': scope['mother_receipt']['path']}
    return {'received_scope': scope['received_source']['selection']}


def source_digest(scope):
    return scope['mother_scope_sha256' if scope['method'] == METHOD else 'source_scope_sha256']


def review_proof(workspace, review_ref, scope):
    reviewed = checked_ref(workspace, review_ref)
    who = reviewed.get('reviewer', {})
    if (reviewed.get('decision') != '通过' or who.get('thread_id') != configured_reviewer()
            or who.get('role') != '测试agent' or not datetime.fromisoformat(who.get('reviewed_at', '')).tzinfo
            or reviewed.get('kind') != 'exact_reader_video_allocation_review'
            or scope['scope_sha256'] not in reviewed.get('approved_scope_sha256', [])):
        raise ValueError('需要指定独立角色对这些确切文件及执行代码的具名复核')
    return reviewed


def location(pair, directory, index):
    old, keep = pair['candidate'], pair['keeper']
    staged = {**old, 'path': str(directory / f'{index}.mp4')}
    linked = {**keep, 'hardlinks': keep['hardlinks'] + 1}
    reader = {**linked, 'path': old['path']}
    def matches(spec):
        try:
            observed = open_facts(Path(spec['path']))
            return all(observed[k] == spec[k] for k in FIELDS)
        except (OSError, ValueError):
            return False
    if matches(linked) and matches(reader):
        if matches(staged):
            return 'linked'
        if path_absent(Path(staged['path'])):
            return 'released'
    if matches(keep):
        if matches(old) and path_absent(Path(staged['path'])):
            return 'original'
        if path_absent(Path(old['path'])) and matches(staged):
            return 'detached'
    return 'conflict'


def readback(workspace, scope, directory, name, executable):
    original = source_scope(workspace, scope)
    previous = checked_ref(workspace, original['isolation_evidence'])
    old_view = previous['checks'][0]
    figures = {row['name'] for row in old_view['images']}
    companions = previous.get('companions', {})
    entry = workspace_path(workspace, scope['basis']['entry'])
    manifest = {'note': entry.relative_to(entry.parent.parent).as_posix(), 'retained': {
        key: {'sha256': digest, 'role': ('companion' if key in companions else
             'figure' if Path(key).name in figures else 'attachment')}
        for key, digest in original['reader_assets'].items()}}
    output = directory / name
    if not output.exists():
        run_isolated_reader(entry.parent.parent, manifest, output, executable)
    report = read(output)
    view, = report['checks']
    if (view['document_sha256'] != scope['basis']['current_body_sha256'] or not view['reopened']
            or not view['reachedBottom'] or view['mode'] != 'preview' or view['missingRawLinks']
            or view['horizontalOverflow'] or view['rawLinks'] != old_view['rawLinks']
            or {row['name'] for row in view['images'] if row.get('fit') is True} != figures
            or report.get('companions', {}) != companion_proofs(manifest)):
        raise ValueError('原入口同版正式教材的图文与附件未通过重开读取')
    for asset, digest in original['reader_assets'].items():
        if sha(local_child(entry.parent.parent, asset)) != digest:
            raise ValueError('正式阅读依赖的实际字节已经变化')
    return reference(output)


def operate(workspace, scope, action, *, review, authorization_reference, executable=None):
    validate_plan(scope)
    if scope['executor_sha256'] != sha(Path(__file__)):
        raise ValueError('执行代码已变化，需要重新核对当前范围')
    original = source_scope(workspace, scope)
    if original['basis'] != scope['basis'] or original['scope_sha256'] != source_digest(scope):
        raise ValueError('原清理回执的同版身份不符')
    frozen = {p['name']: p for p in original['retained']}
    for pair in scope['pairs']:
        name = pair['name']
        old = frozen[name]
        entry = workspace_path(workspace, scope['basis']['entry'])
        keeper = workspace_path(workspace, pair['keeper']['path'])
        candidate = workspace_path(workspace, pair['candidate']['path'])
        if (Path(name).suffix.casefold() != '.mp4'
                or keeper != local_child(Path(original['retained_root']), name)
                or candidate != local_child(entry.parent.parent, '原始资料/' + name)
                or any(pair['keeper'][k] != old[k] for k in (*FIELDS, 'sha256'))
                or pair['candidate']['sha256'] != old['sha256']
                or original['reader_assets'].get('原始资料/' + name) != old['sha256']
                or pair['candidate']['hardlinks'] != 1 or pair['candidate']['bytes'] != old['bytes']
                or pair['candidate']['volume_id'] != old['volume_id']
                or pair['candidate']['file_id'] == old['file_id']):
            raise ValueError('拟共用路径、类型或字节身份超出原签收范围')
    reviewed_ref = reference(workspace_path(workspace, review))
    review_proof(workspace, reviewed_ref, scope)
    if not isinstance(authorization_reference, str) or not authorization_reference.strip():
        raise ValueError('缺少当前实际授权出处')
    from received_reader_sharing import RECEIPTS as received_receipts
    receipt_root = RECEIPTS if scope['method'] == METHOD else received_receipts
    directory = local_child(workspace, f"{receipt_root}/{source_digest(scope)}")
    directory.mkdir(parents=True, exist_ok=True)
    receipt = directory / 'receipt.json'
    b = scope['basis']
    with ExitStack() as locks:
        batch, package, vault = (workspace_path(workspace, b[k]) for k in ('batch', 'package', 'vault'))
        for lock in (batch.with_suffix(batch.suffix + '.lock'), package / '.course/lock',
                     vault / '.obsidian/worldanalysis-install.lock', directory / 'lock'):
            locks.enter_context(file_lock(lock, blocking=True))
        source_scope(workspace, scope)
        state = read(receipt) if receipt.is_file() else None
        if state is None:
            if action != 'stage' or plan(workspace, selection_for(scope)) != scope:
                raise ValueError('暂存前物理范围发生变化')
            state = {'state': 'staging', 'scope': scope, 'independent_review': reviewed_ref,
                     'authorization_reference': authorization_reference, 'removed': [], 'pending': None,
                     'volume_free_before_bytes': shutil.disk_usage(workspace).free, 'started_at': utc_now()}
            put(receipt, state)
        if (state['scope'] != scope or state['independent_review'] != reviewed_ref
                or state['authorization_reference'] != authorization_reference or state['pending'] is not None):
            raise ValueError('存在不同范围或结果未知的动作，先对账')
        positions = [location(p, directory, i) for i, p in enumerate(scope['pairs'])]
        if state['state'] == 'verified' and all(p == 'released' for p in positions):
            return state
        if 'conflict' in positions:
            raise ValueError('物理身份发生变化，保留现场')
        if action == 'restore':
            if state['removed']:
                raise ValueError('已释放的独立分配不可伪称恢复，原阅读路径仍由同字节保留件提供')
            for i, p in reversed(list(enumerate(scope['pairs']))):
                linked = {**p['keeper'], 'hardlinks': p['keeper']['hardlinks'] + 1, 'path': p['candidate']['path']}
                pos = location(p, directory, i)
                if pos == 'linked':
                    remove_exact_windows_file(linked)
                if location(p, directory, i) == 'detached':
                    move_exact_windows_file({**p['candidate'], 'path': str(directory / f'{i}.mp4')}, Path(p['candidate']['path']))
                if location(p, directory, i) != 'original':
                    raise ValueError('恢复后身份未读回')
            state.update(state='restored', restored_at=utc_now())
        elif action == 'stage':
            if state['state'] not in ('staging', 'staged', 'restored'):
                raise ValueError('当前阶段不能重新暂存')
            for i, p in enumerate(scope['pairs']):
                pos = location(p, directory, i)
                if pos == 'original':
                    if exact_digest(p['keeper']) != p['keeper']['sha256']:
                        raise ValueError('正式保留件的实际字节不符')
                    move_exact_windows_file(p['candidate'], directory / f'{i}.mp4')
                    pos = 'detached'
                if pos == 'detached':
                    try:
                        os.link(p['keeper']['path'], p['candidate']['path'])
                    except OSError:
                        if location(p, directory, i) == 'detached':
                            move_exact_windows_file({**p['candidate'], 'path': str(directory / f'{i}.mp4')}, Path(p['candidate']['path']))
                        raise
                if location(p, directory, i) != 'linked':
                    raise ValueError('暂存后同路径保留件未读回')
            state.update(state='staged', staged_at=utc_now(), media_copies_created=0)
        elif action == 'finalize':
            if state['state'] not in ('staged', 'releasing', 'released') or executable is None:
                raise ValueError('须先暂存并实际重开正式教材')
            state['reader_while_staged'] = readback(workspace, scope, directory, 'reader-while-staged.json', executable)
            for i, p in enumerate(scope['pairs']):
                if i in state['removed']:
                    if location(p, directory, i) != 'released':
                        raise ValueError('已释放项需对账')
                    continue
                if location(p, directory, i) != 'linked':
                    raise ValueError('暂存项需对账')
                checked_ref(workspace, reviewed_ref)
                source_scope(workspace, scope)
                staged = {**p['candidate'], 'path': str(directory / f'{i}.mp4')}
                keep = {**p['keeper'], 'hardlinks': p['keeper']['hardlinks'] + 1}
                single_data_stream(Path(staged['path']))
                single_data_stream(Path(keep['path']))
                state.update(state='releasing', pending=i)
                put(receipt, state)
                with locked_windows_candidate(keep):
                    remove_exact_windows_file(staged)
                if location(p, directory, i) != 'released':
                    raise ValueError('释放结果未知，禁止重复提交')
                state['removed'].append(i)
                state['pending'] = None
                put(receipt, state)
            state.update(state='released', volume_free_after_bytes=shutil.disk_usage(workspace).free)
            put(receipt, state)
            state['reader_after_release'] = readback(workspace, scope, directory, 'reader-after-release.json', executable)
            if not all(location(p, directory, i) == 'released' for i, p in enumerate(scope['pairs'])):
                raise ValueError('最终原片路径不符')
            state.update(state='verified', verified_at=utc_now(),
                         retired_allocation_bytes=sum(p['candidate']['allocated_bytes'] for p in scope['pairs']),
                         observed_volume_delta_bytes=state['volume_free_after_bytes'] - state['volume_free_before_bytes'])
        else:
            raise ValueError('未知动作')
        put(receipt, state)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('plan', 'stage', 'finalize', 'restore'))
    parser.add_argument('workspace', type=Path)
    parser.add_argument('input', type=Path)
    parser.add_argument('--review', type=Path)
    parser.add_argument('--authorization-reference')
    parser.add_argument('--obsidian-exe', type=Path)
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    value = read(workspace_path(workspace, args.input))
    result = plan(workspace, value) if args.action == 'plan' else operate(
        workspace, value, args.action, review=args.review, authorization_reference=args.authorization_reference,
        executable=args.obsidian_exe)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
