"""Qualify a received-scope reader copy without retiring its download originals.

This is the separately authorized redundancy operation. It never supplies or
relaxes a complete-course mother-folder cleanup receipt.
"""
from pathlib import Path

from independent_facts import configured_reviewer
from preservation import links, signed_parent, workspace_path
from preservation_delivery import digest_json
from project import ENTRY, local_child, read, sha
from storage_inventory import open_facts


METHOD = 'signed_received_scope_reader_video_allocation'
RECEIPTS = '_exchange/codex/cleanup/received-reader-media-sharing'
STABLE_FIELDS = ('volume_id', 'file_id', 'bytes', 'mtime_ns', 'allocated_bytes')
SIGNED_STATUSES = ('已验收', '已验收（配套待补）', '已分析（核心待补）')


def reference(path):
    return {'path': str(path), 'sha256': sha(path)}


def owner_dependency(workspace, selection, body):
    ref = selection['owner_dependency']
    path = workspace_path(workspace, ref['path'])
    if sha(path) != ref['sha256']:
        raise ValueError('正式分析的副本依赖说明已变化')
    value = read(path)
    roles = read(workspace / '整理结果/生产控制/上线状态.json')
    who = value.get('author', {})
    rows = [r for r in value.get('projects', []) if r.get('sequence') == selection['sequence']]
    if (value.get('kind') != 'received_scope_reader_copy_dependency'
            or who.get('thread_id') != roles['analysis_thread']
            or who.get('role') != '正式分析agent' or len(rows) != 1):
        raise ValueError('需要指定正式分析角色对当前项目的依赖说明')
    row = rows[0]
    if (row.get('body_sha256') != body or row.get('active_write') is not False
            or row.get('independent_reader_allocation_required') is not False
            or row.get('retain_original_and_canonical') is not True):
        raise ValueError('存在在办写入或独立阅读副本依赖，保留原分配')


def prepare_source(workspace, selection):
    batch_path = workspace_path(workspace, selection['batch'])
    rows = [r for r in read(batch_path)['projects'] if r['sequence'] == selection['sequence']]
    if len(rows) != 1 or rows[0]['status'] not in SIGNED_STATUSES:
        raise ValueError('需要已正式签收收到范围且当前已结束的同一项目')
    row = rows[0]
    package = workspace_path(workspace, row['package'])
    note, body, publication, evidence = signed_parent(package, workspace, configured_reviewer())
    body_sha = sha(note)
    if (sha(local_child(package, ENTRY)) != body_sha
            or Path(row['publication']['entry']) != note or row['publication']['sha256'] != body_sha
            or row['publication'].get('scope_status') != row.get('scope_status')):
        raise ValueError('批次与正式同版入口或缺件状态不一致')
    owner_dependency(workspace, selection, body_sha)
    manifest = package / '.course/project.json'
    origin = workspace_path(workspace, read(manifest)['origin'])
    kept_root, reading = local_child(package, '原始资料'), note.parent.parent
    if kept_root == reading / '原始资料' or origin in (kept_root, reading / '原始资料'):
        raise ValueError('本操作必须保留下载原件与正式保留件两个独立位置')
    intake_path = package / '.course/ledger/intake.json'
    sources = read(intake_path)['sources']
    signed = {'原始资料/' + s['file']: s['sha256'] for s in sources}
    outputs = dict(publication['outputs'])
    outputs[note.relative_to(reading).as_posix()] = outputs.pop(ENTRY.as_posix())
    assets = {}
    for name in links(reading, note, body):
        digest = outputs.get(name, signed.get(name))
        if not isinstance(digest, str) or len(digest) != 64:
            raise ValueError('正文依赖没有同版签收的逐件字节身份')
        assets[name] = digest
    assets[note.relative_to(reading).as_posix()] = body_sha
    retained, originals = [], []
    for source in sources:
        name, digest = source['file'], source['sha256']
        if Path(name).suffix.casefold() != '.mp4' or assets.get('原始资料/' + name) != digest:
            continue
        kept, original = local_child(kept_root, name), local_child(origin, name)
        keep_facts, original_facts = open_facts(kept), open_facts(original)
        if (keep_facts['bytes'] != original_facts['bytes']
                or (keep_facts['volume_id'], keep_facts['file_id']) ==
                   (original_facts['volume_id'], original_facts['file_id'])):
            raise ValueError('下载原件不是另一个仍完整保留的独立分配')
        retained.append({'name': name, 'sha256': digest, **keep_facts})
        originals.append({'path': str(original), 'sha256': digest, **original_facts})
    if not retained:
        raise ValueError('没有已签收且被当前教材引用的原片')
    value = {'method': METHOD, 'qualifier_sha256': sha(Path(__file__)), 'selection': selection,
             'basis': {'batch': str(batch_path), 'sequence': row['sequence'], 'project_id': row['id'],
                       'package': str(package), 'entry': str(note), 'vault': str(reading.parent),
                       'origin': str(origin), 'source_sha256': row['source_sha256'],
                       'parent_body_sha256': body_sha, 'current_body_sha256': body_sha,
                       'intake_sha256': sha(intake_path), 'course_status': row['status'],
                       'scope_status': row.get('scope_status')},
             'project_manifest': reference(manifest), 'formal_proofs': evidence,
             'retained_root': str(kept_root), 'retained': retained, 'originals': originals,
             'reader_assets': assets, 'isolation_evidence': evidence['reader']}
    return {**value, 'scope_sha256': digest_json(value)}


def validate_source(workspace, frozen):
    if (frozen.get('method') != METHOD or frozen.get('qualifier_sha256') != sha(Path(__file__))
            or digest_json({k: v for k, v in frozen.items() if k != 'scope_sha256'}) != frozen['scope_sha256']):
        raise ValueError('收到范围副本资格或执行版本已变化')
    current = prepare_source(workspace, frozen['selection'])
    old = {r['name']: r for r in frozen['retained']}
    for row in current['retained']:
        prior = old.get(row['name'])
        if prior is None or any(row[k] != prior[k] for k in STABLE_FIELDS):
            raise ValueError('正式保留件的物理身份已变化')
        # The sharing state machine checks the exact old or old+1 link count.
        row['hardlinks'] = prior['hardlinks']
    current['scope_sha256'] = digest_json({k: v for k, v in current.items() if k != 'scope_sha256'})
    if current != frozen:
        raise ValueError('原件、正式签收、任务依赖或缺件状态已变化')
    return frozen
