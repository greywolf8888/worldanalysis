"""Static Codex projection binding; separate identity, presence, coverage and authority."""
from __future__ import annotations
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from shutil import disk_usage
import subprocess
import sys
from threading import Lock
from time import monotonic
from typing import NamedTuple
from production_events import projection_version
from urllib.parse import unquote
from course_completion import checked_file, completion_fields, current_received_issue, verified_companion_install
from course_followups import CourseFollowups
from cleanup_projection import cleanup_objects, maintenance_status
from catalog_model import ROOT, SITE, digest, exact_root_fact, now, read_bound, safe_text, source_key
from catalog_topics import BUSINESS_CATEGORIES
from native_reader import OBSIDIAN_OPEN, obsidian_href
from workspace_paths import (INPUT, REGISTRY, RESULTS, UNIFIED_INTAKE_LAYOUT, inspect_path, normalize_path,
                             overlaps, path_bindings, read_bindings, read_object, reader_roots, FileObservation)

BASE=ROOT.parents[2]
CONTRACT=BASE/'_exchange/control/decisions/v4-local-integration-classified-r4.json'
SCRIPT=BASE/'_tools/v4-local-status-preservation.py'
SCRIPT_SHA='64d10e14e801d67e826e96673d612f6195189d48d30137383495ae0342577def'
PREVIOUS_SCRIPT=BASE/'.runtime/formal-projection-v2/v4-local-status-preservation.py'
PREVIOUS_SCRIPT_SHA='7d158324f54a9401fc20aab241a5f8f50c1a9dac1b5ce95bf3737ae5892c0f96'
HISTORICAL_SCRIPT = BASE / '.runtime/course-production-worktree/_tools/course_production/history_inventory.py'
HISTORICAL_REGISTER = BASE / RESULTS / '.course-dispatch/历史教材关联.json'
HEX=re.compile(r'[a-f0-9]{64}\Z')
PROJECTION_CACHE_SECONDS = 25
PRODUCTION_STATUS = RESULTS / '生产控制/上线状态.json'
INACTIVE_PROJECT_STATES = {
    '待处理', '待补原件', '已验收', '已验收（配套待补）', '已分析（核心待补）', '历史验收待复验', '同源复用', '留档',
}
MAX_DOWNLOAD_METADATA_BYTES = 8_388_608
OVERVIEW_LINK = re.compile(r'^- \[.*\]\(\.\./([^()]+)\) · 分析 ')
READER_UNAVAILABLE = '教材尚未核实或已经变化，请刷新后重试。'
TEXTBOOK_DISPLAY_FIELDS = {
    'title', 'category', 'category_label', 'course_completion', 'receipt_status', 'analysis_state',
    'analysis_scope', 'acceptance_state', 'scope_gaps', 'download_complete', 'analysis_date',
    'production_date', 'historical_readback_date', 'local_cleanup_state', 'local_cleanup_reader_state',
    'topic', 'topic_label',
}
TEXTBOOK_SCOPE = {
    'documented_scope_usable': 'complete',
    'core_usable': 'support_missing',
    'received_scope_usable': 'core_missing',
    'historical_readable': 'historical_readable',
    'legacy_entry_pending': 'historical_readable',
}
TEXTBOOK_TOPIC = {label: key for key, label in BUSINESS_CATEGORIES.items()}


def display_only_textbook(item):
    return {**{key: deepcopy(value) for key, value in item.items()
               if key in TEXTBOOK_DISPLAY_FIELDS}, 'display_only': True}


def textbook_topic(path, category, roots):
    for root in roots:
        if path.is_relative_to(root):
            parts = path.relative_to(root).parts
            if len(parts) >= 4 and parts[0] in TEXTBOOK_TOPIC:
                return TEXTBOOK_TOPIC[parts[0]]
    if category in BUSINESS_CATEGORIES:
        return category
    return TEXTBOOK_TOPIC.get(category, '')


def stamp(value):
    try:
        x=datetime.fromisoformat(value.replace('Z','+00:00'))
        return x if x.tzinfo is not None else None
    except (ValueError, AttributeError):return None


def exact_map(rows):
    """No title fallback and no many-to-one conflict overwrite."""
    m=defaultdict(set)
    for r in rows:
        a,c,p=(r.get(k) for k in ('article_id','cloud_root_id','local_project_id'))
        evidence=r.get('evidence',{}); fp=evidence.get('sha256'); ep=evidence.get('path','')
        ep=ep.removeprefix('_ingest/wangzjk-to-pan/') if isinstance(ep,str) else ''
        if (r.get('site_id')==SITE and r.get('basis')=='historical_exact_root_and_source_sha256'
            and isinstance(a,str) and a.isascii() and a.isdecimal() and isinstance(c,str) and c.isascii() and c.isdecimal()
            and isinstance(p,str) and 0<len(p)<=140 and isinstance(fp,str) and HEX.fullmatch(fp)
            and isinstance(ep,str) and ep.startswith('state/evidence/') and '/' not in ep[15:] and '..' not in ep):m[(a,c)].add(p)
    return {k:next(iter(v)) for k,v in m.items() if len(v)==1}


def file_inside(value, roots):
    if not isinstance(value,str) or len(value)>1500:return None
    p=Path(value)
    if not p.is_absolute() or p.suffix.lower()!='.md':return None
    try:
        if p.resolve(strict=True)!=p or not p.is_file():return None
        for root in roots:
            if p.is_relative_to(root):return p
    except (OSError,ValueError):pass
    return None


def reader_href_path(workspace, href):
    if not isinstance(href, str) or not href.startswith(OBSIDIAN_OPEN):
        raise ValueError(READER_UNAVAILABLE)
    try:
        decoded = Path(unquote(href.removeprefix(OBSIDIAN_OPEN), errors='strict'))
        if not decoded.is_absolute() or decoded.suffix.lower() != '.md':
            raise ValueError()
        path = normalize_path(workspace, decoded)
        if obsidian_href(path) != href:
            raise ValueError()
    except (ValueError, UnicodeError) as error:
        raise ValueError(READER_UNAVAILABLE) from error
    return path


def check_reader_path(path, roots):
    try:
        if file_inside(str(path), roots) != path or inspect_path(path, 'file')[0] != 'observed':
            raise ValueError()
    except (OSError, ValueError) as error:
        raise ValueError(READER_UNAVAILABLE) from error
    return path


def overview_textbook_order(overview, root):
    """Read ordering from the generated analysis-date list of the formal vault."""
    start, end = '<!-- Worldanalysis:course-catalog -->', '<!-- /Worldanalysis:course-catalog -->'
    try:
        with overview.open('rb') as stream:
            raw = stream.read(4_000_001)
        if len(raw) > 4_000_000:
            return []
        text = raw.decode('utf-8-sig')
    except (OSError, ValueError):
        return []
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) >= text.index(end):
        return []
    managed = text.split(start, 1)[1].split(end, 1)[0]
    order = []
    in_analysis_view = False
    for line in managed.splitlines():
        if line.startswith('## '):
            in_analysis_view = line == '## 按分析日期（新到旧）'
        if not in_analysis_view or not (match := OVERVIEW_LINK.match(line)):
            continue
        try:
            decoded = unquote(match[1], errors='strict')
        except ValueError:
            continue
        relative = Path(decoded)
        if (relative.is_absolute() or relative.as_posix() != decoded or len(relative.parts) not in (3, 4)
                or any(part.startswith('.') for part in relative.parts[:-1]) or relative.parts[-2] != '课件'
                or relative.parts[-1] != relative.parts[-3] + '.md' or any(c in decoded for c in '\\:\0')):
            continue
        order.append(root / relative)
    return list(dict.fromkeys(order))


def legacy_reuse_textbooks(projects, roots, overview_paths):
    """Show a same-edition reused note as an entrance only, without creating a project or copying a sign-off."""
    candidates = defaultdict(set)
    for project in projects:
        book = project.get('textbook') or {}
        matched = book.get('registered_sha256')
        if (book.get('relation') != 'same_source_reuse' or book.get('state') != 'registered_edition_matches'
                or (project.get('acceptance') or {}).get('state') != 'same_source_reuse'
                or not isinstance(matched, str) or not HEX.fullmatch(matched)
                or book.get('current_sha256') != matched or not isinstance(book.get('entry'), str)):
            continue
        path = Path(book['entry'])
        if path in overview_paths:
            candidates[path].add(matched)
    items = {}
    for path, hashes in candidates.items():
        if len(hashes) != 1 or not file_inside(str(path), roots):
            continue
        try:
            with path.open('rb') as stream:
                body = stream.read(12_000_001)
            if len(body) > 12_000_000 or sha256(body).hexdigest() not in hashes:
                continue
        except OSError:
            continue
        items[path] = {'title': safe_text(path.stem, 500), 'category': overview_paths[path],
                       'textbook_state': 'legacy_reuse_entry', 'course_completion': {'textbook': 'legacy_entry_pending'},
                       'analysis_date': None, 'production_date': None,
                       'obsidian_href': obsidian_href(path)}
    return items


def formal_review_stage(project, data, *, package_pending=None):
    analysis = project.get('analysis') or {}
    if analysis.get('state') != 'in_progress':
        return project
    if package_pending is not None:
        return {**project, 'analysis': {**analysis, 'state': 'awaiting_acceptance'}} if package_pending else project
    progress = data.get('current_production') or {}
    paths = progress.get('evidence') or {}
    body_sha = progress.get('candidate_sha256')
    if (progress.get('local_project_id') != project.get('local_project_id')
            or not isinstance(body_sha, str) or not HEX.fullmatch(body_sha)
            or not paths.get('candidate_manifest') or not paths.get('independent_review_request')):
        return project
    try:
        path = Path(paths['independent_review_request'])
        candidate = Path(paths['candidate_manifest'])
        results = BASE / '整理结果'
        if (not path.is_relative_to(results) or not candidate.is_relative_to(results)
                or candidate.resolve(strict=True) != candidate or not candidate.is_file()
                or current_received_issue(project, BASE)):
            return project
        request, _ = read_bound(path, 16_000_000)
        if request.get('body_sha256') != body_sha or request.get('decision') != '':
            return project
    except (OSError, ValueError, TypeError, AttributeError):
        return project
    return {**project, 'analysis': {**analysis, 'state': 'awaiting_acceptance'}}


class CourseReviewStage(NamedTuple):
    phase: str
    observed_at: datetime


def bound_course_review_stage(workspace, project, registration, source, package, *, current_status=None):
    """Recognize the current review stage without implying a formal delivery."""
    if (package is None or package == source or registration.get('status') != '处理中'
            or registration.get('package_ready') is not True or current_received_issue(project, workspace)):
        return None
    state = package / '.course'
    work = state / 'work'
    try:
        marker, _ = read_bound(state / 'project.json', 16_000)
        origin = source
        supplement = current_status is not None and registration.get('supplemented_origin')
        if supplement:
            if registration.get('supplemented_confirmed') is not True:
                return None
            origin = batch_directory(workspace, supplement, [workspace])
        if marker.get('schema') != 1 or Path(marker['origin']) != origin:
            return None
        request_path = work / '独立事实核验待查.json'
        request, request_hash = read_bound(request_path, 16_000_000)
        roles = current_status if current_status is not None else read_bound(workspace / PRODUCTION_STATUS, 1_000_000)[0]
        reviewer, analyst = roles.get('test_thread'), roles.get('analysis_thread')
        if (request.get('schema') != 1 or request.get('decision') != '' or not reviewer or not analyst
                or reviewer == analyst or request.get('expected_reviewer_thread_id') != reviewer):
            return None
        review, review_hash = read_bound(work / '验收记录.json', 16_000_000)
        template, _ = read_bound(work / '验收填写模板.json', 16_000_000)
        snapshot = template['snapshot']
        preview = work / '阅读预览/课件/00 开始学习.md'
        body_sha = sha256(checked_file(preview, work, 4_000_000)).hexdigest()
        received_fields = ('snapshot', 'source_coverage', 'episodes', 'documents', 'supplements', 'follow_along')
        expected_body = (current_status or {}).get('next_production', {}).get('candidate_sha256')
        if (review.get('snapshot') != snapshot or review.get('source_scope') != template['source_scope']
                or body_sha != snapshot.get('text_sha256') or body_sha != request.get('body_sha256')
                or expected_body not in (None, '', body_sha)
                or request.get('companions') != snapshot.get('companions')
                or request.get('semantic_review_schema') != snapshot.get('semantic_review_schema')
                or request.get('scope_sha256') != digest(review['source_scope'])
                or request.get('received_review_sha256') != digest({key: review.get(key) for key in received_fields})
                or review.get('reader_task') and request.get('reader_task_sha256') != digest(review['reader_task'])):
            return None
        if current_status is not None:
            intake, intake_sha = read_bound(state / 'ledger/intake.json', 16_000_000)
            sources = [(record['file'], record['bytes'], record['sha256']) for record in intake['sources']]
            source_field = 'supplemented_sha256' if supplement else 'source_sha256'
            if (not sources or intake_sha != review['source_scope'].get('intake_sha256')
                    or digest(sources) != registration.get(source_field)
                    or (not supplement and digest(sorted((size, sha) for _, size, sha in sources))
                        != registration.get('content_sha256'))):
                return None
        identity = {key: request[key] for key in ('schema', 'body_sha256', 'scope_sha256', 'facts_sha256')}
        for key in ('companions', 'scope_review_sha256', 'received_review_sha256', 'reader_task_sha256', 'semantic_review_schema'):
            if key in request:
                identity[key] = request[key]
        receipts = workspace / '.runtime/independent-fact-reviews'
        receipt = receipts / f'{digest(identity)}.json'
        if Path(request['receipt_path']) != receipt or receipts.resolve(strict=True) != receipts:
            return None
        stage, reviewed_at = 'review', None
        if receipt.exists() or receipt.is_symlink():
            resolution, _ = read_bound(receipt, 16_000_000)
            signer = resolution.get('reviewer') or {}
            if (resolution.get('decision') != '通过' or signer.get('thread_id') != reviewer
                    or any(resolution.get(key) != value for key, value in identity.items())):
                return None
            reviewed_at = stamp(signer.get('reviewed_at'))
            if current_status is not None:
                if signer.get('role') != '测试agent' or not reviewed_at or reviewed_at > datetime.now(timezone.utc):
                    return None
            stage = 'archive_pending'
        requested_at = request_path.stat().st_mtime_ns
        draft = work / '教材.md'
        declaration = work / '范围验收.json'
        if (all(path.resolve(strict=True) == path and path.is_file() and path.stat().st_mtime_ns <= requested_at
                for path in (draft, declaration, work / '验收记录.json', preview))
                and read_bound(request_path, 16_000_000)[1] == request_hash
                and read_bound(work / '验收记录.json', 16_000_000)[1] == review_hash):
            return CourseReviewStage(stage, reviewed_at or datetime.fromtimestamp(requested_at / 1_000_000_000, timezone.utc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        pass
    return None


def projection_snapshot():
    if CONTRACT.exists() or CONTRACT.is_symlink():
        contract, _ = read_bound(CONTRACT, 80_000)
        spec = contract['projection']
        path = Path(spec['path'])
        supported = {(SCRIPT, SCRIPT_SHA), (PREVIOUS_SCRIPT, PREVIOUS_SCRIPT_SHA)}
        if (contract.get('revision') != 4 or (path, spec['sha256']) not in supported
                or spec['read_only'] is not True
                or spec['command'] != ['python', '-B', '-X', 'utf8', path.as_posix()]):
            raise ValueError('invalid pinned local projection contract')
    def pinned():
        if (SCRIPT.resolve(strict=True)!=SCRIPT or not SCRIPT.is_file() or SCRIPT.stat().st_size>100_000
                or sha256(SCRIPT.read_bytes().replace(b'\r\n', b'\n')).hexdigest()!=SCRIPT_SHA):
            raise ValueError('projection script drift')
    pinned()
    res=subprocess.run([sys.executable,'-B','-X','utf8',str(SCRIPT),'--with-legacy-links'],cwd=BASE,
                       env={'PYTHONUTF8':'1','PYTHONDONTWRITEBYTECODE':'1'},capture_output=True,timeout=22,check=False)
    pinned()
    if res.returncode!=0 or len(res.stdout)>4_000_000:raise ValueError('local projection unavailable')
    d=json.loads(res.stdout); at=stamp(d.get('observed_at'))
    if d.get('schema_version')!=1 or d.get('projection_status') not in ('available','partial') or not at or abs((datetime.now(timezone.utc)-at).total_seconds())>180:
        raise ValueError('invalid or stale projection')
    return d


class PartialHistoricalReadback(NamedTuple):
    entries: list
    unavailable_entries: list


def historical_textbooks():
    try:
        try:
            canonical = HISTORICAL_SCRIPT.resolve(strict=True)
        except FileNotFoundError:
            try:
                HISTORICAL_REGISTER.lstat()
            except FileNotFoundError:
                return []
            return None
        if canonical != HISTORICAL_SCRIPT or not canonical.is_file():
            return None
        response = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(HISTORICAL_SCRIPT),
                                   '--read-historical'], cwd=BASE, capture_output=True, timeout=8, check=True)
        data = json.loads(response.stdout) if len(response.stdout) <= 1_000_000 else None
        if (isinstance(data, dict) and type(data.get('schema')) is int and data['schema'] == 1
                and data.get('kind') == 'worldanalysis_historical_textbook_bindings'
                and isinstance(data.get('entries'), list)
                and all(isinstance(row, dict) for row in data['entries'])):
            unavailable = data.get('unavailable_entries', [])
            if (isinstance(unavailable, list) and all(isinstance(row, dict) for row in unavailable)
                    and (not (data['entries'] or unavailable) or stamp(data.get('observed_at')))):
                return PartialHistoricalReadback(data['entries'], unavailable) if unavailable else data['entries']
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def historical_identity(row, roots, formal_entries):
    entry, identifier, edition = (row.get(key) for key in ('entry', 'id', 'edition_sha256'))
    if (not isinstance(entry, str) or not 0 < len(entry) <= 1500 or not isinstance(identifier, str) or not identifier
            or not isinstance(edition, str) or not HEX.fullmatch(edition)):
        return None
    relative = Path(entry)
    if relative.anchor or '..' in relative.parts or relative.suffix.lower() != '.md':
        return None
    path = BASE / relative
    if path not in formal_entries and any(path.is_relative_to(root) for root in roots):
        return path, identifier, edition
    return None


CLEANUP_STAGES={
    'candidate_present':('present_identity_matches','not_applicable'),
    'candidate_identity_unverified':('unverified','unknown'),
    'candidate_missing_unverified':('absent_unexplained','unknown'),
    'cleanup_pending_reconciliation':('unverified','unknown'),
}


def preservation_view(book, cleanup, body_bytes_match=True):
    # The signed derivative and receipt combination is read by the R3 projector.
    # Never infer deletion, completeness or freed bytes from a missing directory.
    unknown={'preservation_state':'unknown','independent_review_state':'unknown','formal_reader_state':'unknown',
             'local_cleanup_state':'unknown','local_cleanup_physical_state':'unknown','local_cleanup_reader_state':'unknown',
             'local_cleanup_scope':None,'actual_released_bytes':None}
    given=book.get('preservation'); obs=book.get('current_sha256'); reg=book.get('registered_sha256')
    if (not body_bytes_match or book.get('state')!='registered_independent_derivative_matches' or book.get('relation')!='own'
        or not isinstance(given,dict) or given.get('state')!='installed_verified' or given.get('independent_review_state')!='verified'
        or given.get('formal_reader_state') not in ('verified','awaiting_reopen')
        or not all(isinstance(h,str) and HEX.fullmatch(h) for h in (obs,reg)) or obs==reg
        or given.get('derived_body_sha256')!=obs or given.get('parent_body_sha256')!=reg):return unknown
    stage={**unknown,'preservation_state':'installed_verified','independent_review_state':'verified','formal_reader_state':given['formal_reader_state']}
    if cleanup.get('scope')!='one_reading_vault_copy':return stage
    name,physical,post=(cleanup.get(k) for k in ('state','physical_state','post_cleanup_reader_state'))
    evidence=cleanup.get('evidence')
    if name=='removed':
        if (physical!='removed_verified' or given['formal_reader_state']!='verified' or post not in ('awaiting_reopen','verified')
            or not isinstance(evidence,dict) or not evidence.get('receipt') or (post=='verified' and not evidence.get('post_cleanup_reader'))):return stage
    elif CLEANUP_STAGES.get(name)!=(physical,post):return stage
    return {**stage,'local_cleanup_state':name,'local_cleanup_physical_state':physical,'local_cleanup_reader_state':post,
            'local_cleanup_scope':'one_reading_vault_copy'}


def batch_directory(workspace, value, roots):
    try:
        path = normalize_path(workspace, value)
        if (any(path != root and path.is_relative_to(root) for root in roots)
                and inspect_path(path, 'directory')[0] == 'observed' and path.resolve(strict=True) == path):
            return path
    except (OSError, ValueError, TypeError):
        pass
    return None


def current_registration(workspace, status):
    """Resolve the current pointer through exactly one registered batch."""
    progress = status.get('next_production')
    sequence = status.get('current_sequence')
    if type(status.get('schema')) is not int or status['schema'] != 1:
        raise ValueError('正式进度格式无效')
    if sequence is None and progress in (None, {}):
        return None
    if not isinstance(progress, dict):
        raise ValueError('正式当前项目待核实')
    if progress.get('sequence') is None and progress.get('status') in INACTIVE_PROJECT_STATES:
        return None
    category = status.get('category')
    if type(sequence) is not int or sequence < 1 or progress.get('sequence') != sequence or not isinstance(category, str):
        raise ValueError('正式当前项目待核实')

    registry = workspace / REGISTRY
    index, _ = read_bound(registry, 32_000_000)
    binding = index['bindings'][category]
    if (type(index.get('schema')) is not int or index['schema'] != 1
            or Path(index['root']) != workspace / INPUT or binding.get('category') != category):
        raise ValueError('当前项目的分类登记已变化')
    source_root = normalize_path(workspace, binding['source'])
    vault = normalize_path(workspace, binding['vault'])
    manifest = normalize_path(workspace, binding['manifest'])
    if (not source_root.is_relative_to(workspace / INPUT) or not vault.is_relative_to(workspace / INPUT)
            or overlaps(source_root, vault) or not manifest.is_relative_to(workspace / RESULTS)):
        raise ValueError('当前项目的登记路径无效')
    batch, _ = read_bound(manifest, 32_000_000)
    if tuple(Path(batch[key]) for key in ('source', 'vault', 'dispatch_registry')) != (source_root, vault, registry):
        raise ValueError('当前项目的批次登记已变化')
    rows = batch['projects']
    if not isinstance(rows, list) or len(rows) > 10_000:
        raise ValueError('当前项目的批次格式无效')
    matches = [row for row in rows if row.get('sequence') == sequence]
    if len(matches) != 1:
        raise ValueError('当前项目的顺位不能唯一核实')
    row = matches[0]
    project_id = row['id']
    reported_ids = [progress[key] for key in ('id', 'local_project_id', 'project_id') if progress.get(key) is not None]
    if (not isinstance(project_id, str) or not HEX.fullmatch(project_id)
            or any(value != project_id for value in reported_ids)
            or sum(block.get('id') == project_id for block in rows) != 1
            or any(not isinstance(row.get(key), str) or not HEX.fullmatch(row[key])
                   or row[key] != progress.get(key) for key in ('source_sha256', 'content_sha256'))):
        raise ValueError('当前项目身份或原件版本已变化')
    if row.get('status') in INACTIVE_PROJECT_STATES:
        return None
    if row.get('status') != '处理中':
        raise ValueError('当前项目状态待核实')

    unified = binding.get('layout') == UNIFIED_INTAKE_LAYOUT
    if unified != (batch.get('dispatch_layout') == UNIFIED_INTAKE_LAYOUT):
        raise ValueError('当前项目的原件结构已变化')
    name = row.get('name')
    if not isinstance(name, str) or not name or '\\' in name:
        raise ValueError('当前项目的原件目录无效')
    parts = name.split('/')
    if ((unified and (len(parts) != 2 or not re.fullmatch(r'rv_[a-f0-9]{64}', parts[0])
                      or parts[1] != row.get('project_name')))
            or (not unified and len(parts) != 1)
            or any(part in ('', '.', '..') for part in parts)):
        raise ValueError('当前项目的原件目录无效')
    source = batch_directory(workspace, source_root.joinpath(*parts), [source_root])
    if source is None:
        raise ValueError('当前项目的原件目录待核实')
    package = batch_directory(workspace, row.get('package'), [workspace / RESULTS, vault.parent / '正在分析'])
    return row, manifest, source, package, None if unified else category


def batch_reference(workspace, prefix, reference, *, max_bytes=65_536):
    from transfer_requests import read_record

    if not isinstance(reference, dict) or not isinstance(reference.get('path'), str):
        raise ValueError('缺少该资料版本的文件记录')
    row, seen = read_record(workspace, prefix, Path(reference['path']).stem, max_bytes=max_bytes)
    if seen != reference:
        raise ValueError('该资料版本的文件记录已变化')
    return row


def batch_intake(workspace, request, request_ref, item):
    from transfer_requests import DECISIONS, MAX_LOCAL_INTAKE_BYTES, TASKS, ranked_task_id, read_record

    queue_item = item['queue_item_id']
    intake, _ = read_record(workspace, '_exchange/codex/intake/', queue_item, missing=True,
                            max_bytes=MAX_LOCAL_INTAKE_BYTES)
    allowed_tasks = {request['record_id'], ranked_task_id(request['record_id'], item['item_rank'])}
    if (not intake or intake.get('producer') != 'codex-course' or intake.get('record_type') != 'local_intake'
            or intake.get('state') != 'matched' or intake.get('record_id') != queue_item
            or intake.get('queue_item_id') != queue_item or intake.get('batch_id') not in allowed_tasks
            or intake.get('resource_version_id') != item['resource_version_id']
            or any(item.get(key) and item[key] != intake.get(key) for key in ('source_id', 'source_revision'))):
        return None, None
    task, task_ref = read_record(workspace, TASKS, intake['batch_id'])
    task_inputs = task.get('inputs') or {}
    selection = batch_reference(workspace, DECISIONS, task_inputs.get('frozen_selection_ref'))
    matching = [row for row in selection.get('items', []) if row.get('queue_item_id') == queue_item]
    authorization_ref = intake.get('download_authorization_ref')
    auth = batch_reference(workspace, '_exchange/control/download-authorizations/', authorization_ref)
    receipt = batch_reference(workspace, '_exchange/dsh/download-receipts/', intake.get('download_receipt_ref'),
                              max_bytes=MAX_DOWNLOAD_METADATA_BYTES)
    if (task.get('execution_allowed') is not True or task_inputs.get('transfer_request_ref') != request_ref
            or task_inputs.get('request_item_rank', item['item_rank']) != item['item_rank']
            or len(matching) != 1 or any(matching[0].get(key) != intake.get(key) for key in
                ('resource_version_id', 'range_manifest_ref', 'source_id', 'source_revision'))
            or auth.get('transfer_task_ref') != task_ref
            or ('range_manifest_ref' in auth and auth['range_manifest_ref'] != intake.get('range_manifest_ref'))
            or auth.get('output_folder') != intake.get('source_folder') or auth.get('execution_allowed') is not True
            or receipt.get('producer') != 'dsh' or receipt.get('record_type') != 'dsh_download_receipt'
            or receipt.get('authorization_ref') != authorization_ref or receipt.get('task_id') != auth.get('authorized_task_id')
            or receipt.get('session_id') != task.get('target_session_id')):
        return None, None
    root = normalize_path(workspace, (task_inputs.get('intake_binding') or {}).get('root', workspace / INPUT))
    source = batch_directory(workspace, intake.get('source_folder'), (root,))
    return intake, source


def received_file_facts(workspace, folder, files):
    if folder is None or not isinstance(files, list) or not files:
        return None
    bytes_present, paths = 0, set()
    observation = FileObservation()
    try:
        for row in files:
            if not isinstance(row, dict) or not isinstance(row.get('file'), str) or Path(row['file']).anchor:
                return None
            path = normalize_path(workspace, folder / row['file'])
            if not path.is_relative_to(folder) or path in paths:
                return None
            info = observation.file(path)
            if (info.st_size, info.st_mtime_ns) != (row.get('bytes'), row.get('mtime_ns')):
                return None
            paths.add(path)
            bytes_present += info.st_size
        if not observation.unchanged():
            return None
        return {'files': len(paths), 'bytes': bytes_present, 'free_bytes': disk_usage(folder).free}
    except (OSError, ValueError, TypeError):
        return None


def formal_claim_time(registration):
    source, package = registration.get('source_sha256'), registration.get('package')
    if not isinstance(source, str) or not HEX.fullmatch(source) or not isinstance(package, str) or not package:
        return None
    history = registration.get('history')
    rows = [*(history if isinstance(history, list) else ()), registration]
    times = [point for row in rows if isinstance(row, dict) and row.get('status') == '处理中'
             and row.get('source_sha256') == source and row.get('package') == package
             and (point := stamp(row.get('last_changed')))]
    return min(times).isoformat() if times else None


def pinned_resource_receipt(workspace, reference, root):
    if not isinstance(reference, dict) or set(reference) != {'path', 'sha256'} or Path(reference['path']).is_absolute():
        raise ValueError('缺少同版资源说明回证')
    raw = checked_file(workspace / reference['path'], root, 1_000_000)
    if sha256(raw).hexdigest() != reference['sha256']:
        raise ValueError('同版资源说明回证已变化')
    return json.loads(raw)


def pending_resource_ref(workspace, item, intake, manifest_path, registration, package, facts):
    """Verify a signed resource explanation without treating it as a textbook."""
    article = item.get('article_id')
    if (not isinstance(article, str) or not re.fullmatch(r'[0-9]{1,20}', article) or package is None
            or registration.get('status') != '待补原件' or registration.get('package_ready') is not True
            or intake.get('download_complete') is not True or facts is None):
        return None
    work = package / '.course/work'
    try:
        record, _ = read_bound(work / f'{article}待补原件正式读回.json', 65_536)
        candidate = {'path': (work / f'{package.name}.md').relative_to(workspace).as_posix(),
                     'sha256': record['candidate']['sha256']}
        batch = record['batch']
        source_sha = registration['source_sha256']
        if (type(record.get('schema')) is not int or record['schema'] != 1 or record.get('project_number') != int(article)
                or record.get('status') != '待补原件' or record.get('course_complete') is not False
                or record.get('official_textbook_entry_exists') is not False or record.get('candidate') != candidate
                or batch['path'] != manifest_path.relative_to(workspace).as_posix() or not HEX.fullmatch(batch['sha256'])
                or record.get('sequence') != registration['sequence'] or record.get('source_sha256') != source_sha
                or record.get('intake_file_count') != facts['files'] or record.get('intake_bytes') != facts['bytes']):
            return None
        body = checked_file(workspace / candidate['path'], work, 4_000_000)
        if not body or sha256(body).hexdigest() != candidate['sha256']:
            return None
        roles, _ = read_bound(workspace / RESULTS / '生产控制/上线状态.json', 1_000_000)
        reviewer, analyst = roles.get('test_thread'), roles.get('analysis_thread')
        review_ref, reader_ref = record['independent_review'], record['same_edition_obsidian']
        review = pinned_resource_receipt(workspace, review_ref, workspace / '_qa')
        reader = pinned_resource_receipt(workspace, reader_ref, workspace / '_qa')
        command = pinned_resource_receipt(workspace, record['command_receipt'], work)
        expected = {'schema': 1, 'kind': 'received_resource_candidate_independent_review', 'decision': '通过',
                    'disposition': '待补原件', 'candidate_kind': '资源说明', 'candidate': candidate,
                    'candidate_sha256': candidate['sha256'], 'reader': reader_ref, 'article_id': int(article),
                    'local_project_id': registration['id'], 'sequence': registration['sequence'],
                    'rank': item['item_rank'], 'batch_ref': batch['path'], 'source_sha256': source_sha,
                    'source_id': intake['source_id'], 'source_revision': intake['source_revision'],
                    'resource_version_id': item['resource_version_id'], 'count': facts['files'], 'bytes': facts['bytes'],
                    'course_acceptance_completed': False, 'formal_publication_applied': False}
        reading = reader['reader']
        dates = [stamp(value) for value in (reader.get('observed_at'), review.get('reviewed_at'),
                                           registration.get('last_changed'), command.get('observed_at'), record.get('observed_at'))]
        if (not isinstance(reviewer, str) or not reviewer or not isinstance(analyst, str) or not analyst or reviewer == analyst
                or review.get('reviewer_thread_id') != reviewer or (review.get('reviewer') or {}).get('thread_id') != reviewer
                or any(type(review.get(key)) is not type(value) or review[key] != value for key, value in expected.items())
                or reading.get('reopened') is not True or reading.get('reached_bottom') is not True
                or reading.get('body') != {'bytes': len(body), 'sha256': candidate['sha256']}
                or type(command.get('exit_code')) is not int or command['exit_code'] != 0
                or command.get('status_readback') != '待补原件' or command.get('batch_after') != batch
                or command.get('changed_rows') != [registration['sequence']] or command.get('source_sha256') != source_sha
                or command.get('signed_review') != review_ref or command.get('reader') != reader_ref
                or command.get('candidate') != candidate or not all(dates) or dates != sorted(dates)):
            return None
        return candidate
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return None


def signed_reader_files(workspace, package, entry, publication, *, verify_hashes=False):
    """Measure only current local files named by this edition's existing publication receipt."""
    expected = publication.get('sha256')
    if package is None or not isinstance(expected, str) or not HEX.fullmatch(expected):
        return {}
    if Path(publication.get('entry') or '.') != entry:
        return {}
    record = package / '.course/ledger/publications' / (expected + '.json')
    try:
        if inspect_path(record, 'file')[0] != 'observed':
            return {}
        signed = read_object(record)
        outputs = signed['outputs']
        snapshot = signed['review']['snapshot']
        if (signed['schema'] != 1 or snapshot['text_sha256'] != expected
                or not isinstance(outputs, dict) or not outputs or len(outputs) > 2000):
            return {}
        counts = Counter()
        paths = set()
        for name, digest in outputs.items():
            relative = Path(name)
            if (relative.anchor or '..' in relative.parts or len(relative.parts) < 2
                    or relative.as_posix() != name or ':' in name or not isinstance(digest, str) or not HEX.fullmatch(digest)):
                return {}
            parts = relative.parts
            if parts[0] == '课件' and len(parts) == 2 and relative.suffix == '.md' and digest == expected:
                target, kind = entry, 'body'
            elif parts[:2] == ('课件', '原图'):
                target, kind = entry.parent.joinpath(*parts[1:]), 'images'
            elif parts[0] == '配套资料':
                target, kind = entry.parent.parent / relative, 'companions'
            else:
                return {}
            path = normalize_path(workspace, target)
            if path in paths or inspect_path(path, 'file')[0] != 'observed':
                return {'files_needing_review': True}
            if verify_hashes:
                with path.open('rb') as stream:
                    if file_digest(stream, 'sha256').hexdigest() != digest:
                        return {'files_needing_review': True}
            paths.add(path)
            counts['bytes'] += path.lstat().st_size
            counts[kind] += 1
        if counts['body'] != 1:
            return {}
        return {'files': len(paths), 'bytes': counts['bytes'], 'free_bytes': disk_usage(entry.parent).free,
                'images': counts['images'], 'companions': counts['companions']}
    except (OSError, ValueError, KeyError, TypeError):
        return {'files_needing_review': True}


class LocalProjection:
    def __init__(self, lib, load=projection_snapshot):
        self.lib=lib;self.load=load;self.guard=Lock();self.last_good=None;self.loaded_at=-10000000
        self.followups=CourseFollowups(BASE)
        self.last_result=None
        self.last_input_version=None
        self.history_guard=Lock(); self.history_at=-float('inf'); self.history=[]
        self.history_read_at=None; self.history_observed_at=None; self.history_display={}; self.history_count_known=False
        self.textbook_guard=Lock(); self.textbook_snapshot=None; self.textbook_history_snapshot=None; self.textbook_pages={}
        self.ops={};self.catalog={};self.markers={};self.exact_recycle={}
        if getattr(lib,'provenance',None):
            state=ROOT.parent/'state'; expected=lib.provenance
            for name in ('journal.json','catalog.json','downloaded-project-markers.json','crawl_state.JSON'):
                d,h=read_bound(state/name)
                if h!=expected[name]:raise ValueError('upstream changed before production integration')
                if name=='journal.json':self.ops=d['operations']
                elif name=='catalog.json':self.catalog=d['articles']
                elif name=='downloaded-project-markers.json':
                    self.markers={(r['article_id'],r['cloud_root_id']):r for r in d['entries'] if isinstance(r.get('article_id'),str) and isinstance(r.get('cloud_root_id'),str)}
                else:self.crawl={'phase':d.get('phase'),'global_holds':[k for k,v in d.get('blocks',{}).items() if k in ('site','platform:wangzjk','platform:baidu') and not v.get('resolved')],'revision':d.get('revision')}
        else:self.crawl={'phase':'unavailable','global_holds':[],'revision':None}
    def get(self):
        with self.guard:
            inputs=projection_version(BASE,self.last_good)
            if monotonic()-self.loaded_at<PROJECTION_CACHE_SECONDS and inputs==self.last_input_version:return self.last_result
            try:
                watched=self.last_good
                d=self.load()
                if projection_version(BASE,watched)!=inputs:
                    raise ValueError('production inputs changed during projection')
                expanded=projection_version(BASE,d)
                if expanded!=inputs:
                    # A first observation can discover additional registered
                    # manifests. Rebuild once under those exact dependencies.
                    watched=d;inputs=expanded;d=self.load()
                    if projection_version(BASE,watched)!=inputs or projection_version(BASE,d)!=inputs:
                        raise ValueError('production inputs changed during initial projection')
                self.last_good=d
                result={'data':d,'sync_state':'live' if d['projection_status']=='available' else 'partial','observed_at':d['observed_at']}
            except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError,AssertionError):
                result={'data':self.last_good,'sync_state':'pending_sync','observed_at':(self.last_good or {}).get('observed_at')}
            self.last_result=result;self.loaded_at=monotonic();self.last_input_version=inputs;return result
    def analysis_anchor(self, project_id):
        script = BASE / '.runtime/course-production-worktree/_tools/course_production/analysis_priority_order.py'
        if script.resolve(strict=True) != script or not script.is_file():
            raise ValueError('正式分析入口不可用')
        try:
            result = subprocess.run(
                [sys.executable, '-B', '-X', 'utf8', str(script), '--anchor', project_id],
                cwd=BASE, capture_output=True, timeout=120, check=True,
            )
        except subprocess.SubprocessError as error:
            raise ValueError('本地项目当前无法核对') from error
        if len(result.stdout) > 8_000:
            raise ValueError('本地项目返回无效')
        return json.loads(result.stdout)
    @staticmethod
    def roots(d):
        roots=[]
        for c in d.get('categories') or []:
            if not isinstance(c,dict) or not isinstance(c.get('vault'),str):continue
            p=Path(c['vault'])
            try:
                if p.is_absolute() and p.is_relative_to(BASE) and p.resolve(strict=True)==p and p.is_dir():roots.append(p)
            except (OSError,ValueError):pass
        return roots
    def project_view(self,p,d,basis,*,package_pending=None):
        p=formal_review_stage(p,d,package_pending=package_pending)
        dw=p.get('download') or {};an=p.get('analysis') or {};ac=p.get('acceptance') or {};bk=p.get('textbook') or {};cl=p.get('cleanup') or {};curr=p.get('dates') or {}
        f=file_inside(bk.get('entry'),self.roots(d)); verified_hash=bk.get('current_sha256'); expected_hash=bk.get('registered_sha256')
        same_bytes=False
        companions_readable=True
        if f and isinstance(verified_hash,str) and HEX.fullmatch(verified_hash):
            try:
                with f.open('rb') as stream: raw=stream.read(12_000_001)
                same_bytes=len(raw)<=12_000_000 and sha256(raw).hexdigest()==verified_hash
                if same_bytes and bk.get('state') == 'registered_edition_matches' and bk.get('relation') == 'own':
                    companions_readable=verified_companion_install(p, f, BASE, raw)
            except OSError:pass
        preservation=preservation_view(bk,cl,same_bytes)
        integrity=('same_registered_bytes' if same_bytes and verified_hash==expected_hash else
                   'same_verified_independent_derivative' if preservation['preservation_state']=='installed_verified' else 'unverified_or_changed')
        href=obsidian_href(f) if f else None
        completion = completion_fields(p, BASE) if same_bytes or an.get('state') == 'in_progress' else completion_fields({'analysis': an})
        if not companions_readable:
            completion['textbook'] = 'companions_unavailable'
            completion.pop('cleanup', None)
        historical_publication = False
        if (f and integrity == 'same_registered_bytes' and bk.get('relation') == 'own'
                and completion.get('textbook') == 'historical_readable'
                and ac.get('state') == 'historical_same_edition'):
            try:
                from web_reader import publication_assets
                historical_publication = publication_assets(BASE, p, f) is not None
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
                pass
        web_reader_id = (sha256(href.encode('utf-8')).hexdigest()
                         if href and integrity in ('same_registered_bytes', 'same_verified_independent_derivative')
                         and (integrity == 'same_registered_bytes' or preservation['formal_reader_state'] == 'verified')
                         and (completion.get('textbook') in ('received_scope_usable', 'core_usable', 'documented_scope_usable')
                              or historical_publication)
                         else None)
        return {'project_id':p.get('local_project_id'),'title':safe_text(p.get('title'),500),'category':p.get('category'),'sequence':p.get('sequence'),
                'link_basis':basis,'receipt_status':p.get('batch_status'),'directory_present':dw.get('directory_present'),'download_complete':dw.get('download_complete'),
                'file_count_in_registration':dw.get('registered_file_count'),'analysis_state':an.get('state'),'analysis_scope':an.get('scope_status'),'scope_gaps':an.get('scope_gap_count'),
                'acceptance_state':ac.get('state'),'textbook_state':bk.get('state'),'textbook_integrity':integrity,'obsidian_href':href,
                'web_book_id':web_reader_id,
                'analysis_date':curr.get('analysis'),'production_date':curr.get('production'),
                'course_completion':completion,**preservation}

    def batch_items(self, workspace, request, report, *, resource_refs=None):
        """Project exact request items from existing intake and formal course records."""
        from transfer_requests import REQUESTS, read_record

        observed, request_ref = read_record(workspace, REQUESTS, request['record_id'])
        if observed != request:
            raise ValueError('原申请已变化')
        rows = []
        for item in request['items']:
            try:
                intake, source = batch_intake(workspace, request, request_ref, item)
            except (OSError, ValueError, KeyError, TypeError):
                intake, source = None, None
            rows.append((item, intake, source))
        snapshot = self.get() if any(intake for _, intake, _ in rows) else {}
        data = (snapshot.get('data') or {}) if snapshot.get('sync_state') in ('live', 'partial') else {}
        try:
            _, bindings = read_bindings(workspace) if data.get('projects') else (None, [])
        except (OSError, ValueError, KeyError, TypeError):
            bindings = []
        projects = {row['local_project_id']: row for row in data.get('projects', [])}
        return [self.batch_item(workspace, item, intake, source, projects, data, bindings, report, request_ref=request_ref,
                                resource_refs=resource_refs)
                for item, intake, source in rows]

    def batch_item(self, workspace, item, intake, source, projects, data, bindings, report, *, request_ref=None,
                   resource_refs=None):
        rank = item['item_rank']
        active = bool(report) and rank == report.get('active_item_rank', 1)
        resource = self.lib.by_id.get(item['resource_version_id']) or {}
        result = {'item_rank': rank, 'resource_version_id': item['resource_version_id'],
                  'title': safe_text(resource.get('title'), 500) or f'第 {rank} 项资料',
                  'phase': 'checking' if active else 'waiting', 'folders': {}}
        state = report.get('state')
        if active and state in ('execution_notification_accepted', 'project_folder_authorized', 'authorized_for_dsh'):
            result['phase'] = 'transfer'
        elif active and state in ('execution_blocked_before_save', 'execution_scope_blocked',
                                  'execution_reconcile_required', 'authorization_expired'):
            result['phase'] = 'transfer_review'
        elif active and state == 'execution_response_received':
            result['phase'] = 'download'
            download = report.get('download') or {}
            if report.get('item_count') != 1 and not report.get('active_task_id'):
                download = {}  # A legacy multi-item aggregate cannot identify this item's files.
            if type(download.get('progress_percent')) is int and 0 <= download['progress_percent'] <= 100:
                result['progress_percent'] = download['progress_percent']
            if download.get('state') == 'partial':
                result['phase'] = 'partial'
            elif download.get('state') in ('needs_review', 'stalled', 'paused'):
                result['phase'] = 'download_review'
        if not intake:
            return result
        result['project_id'] = intake.get('local_project_id')
        facts = received_file_facts(workspace, source, intake.get('files'))
        if facts is not None:
            result['folders']['source'] = {'path': source.as_posix(), **facts}
            result['phase'] = 'intake' if intake.get('download_complete') is True else 'partial'
            result['download_complete'] = intake.get('download_complete') is True
            if observed := stamp(intake.get('observed_at')):
                result['intake_at'] = observed.isoformat()
        else:
            result['phase'] = 'files_review'
            result['files_needing_review'] = True
        project = projects.get(intake.get('local_project_id'))
        if not project or not source:
            return result
        projected_source = (project.get('download') or {}).get('directory')
        if projected_source and Path(projected_source) != source:
            return result
        result['title'] = safe_text(project.get('title'), 500) or result['title']
        binding = next((row for row in bindings if row.get('state') == 'observed'
                        and Path(row['manifest']) == Path((project.get('evidence') or {}).get('manifest') or '.')), None)
        if binding is None:
            return result
        try:
            manifest = read_object(Path(binding['manifest']))
            matches = [row for row in manifest.get('projects', []) if row.get('id') == intake['local_project_id']
                       and (row.get('v4_order') or {}).get('queue_item_id') == item['queue_item_id']
                       and Path(manifest['source']) / row['name'] == source and row.get('metadata') == intake.get('files')]
            if len(matches) != 1:
                return result
            registration = matches[0]
            roots = [workspace / RESULTS, Path(binding['analysis_work'])]
            try:
                configured = path_bindings(workspace=workspace, category=binding['category'])['paths']['analysis_work']
                if configured:
                    roots.append(Path(configured))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            package = batch_directory(workspace, registration.get('package'), roots)
            if package is not None and package != source:
                result['folders']['work'] = {'path': package.as_posix()}
        except (OSError, ValueError, KeyError, TypeError):
            return result
        if facts is not None and (claimed := formal_claim_time(registration)):
            result['claimed_at'] = claimed
        if facts is not None and registration.get('status') == '待补原件':
            result['phase'] = 'awaiting_originals'
            if updated := stamp(registration.get('last_changed')):
                result['phase_updated_at'] = updated.isoformat()
            reference = pending_resource_ref(workspace, item, intake, Path(binding['manifest']), registration, package, facts)
            if reference:
                result['resource_entry'] = True
                if resource_refs is not None:
                    resource_refs[rank] = reference
            return result
        if facts is not None and registration.get('status') == '留档' and request_ref is not None:
            reference = self.batch_resource_ref(workspace, request_ref, rank)
            if reference:
                result.update(phase='resource_archived', resource_entry=True)
                return result
        unified = manifest.get('dispatch_layout') == 'unified_version_container'
        package_review = bound_course_review_stage(workspace, project, registration, source, package) if unified and facts is not None else None
        view = self.project_view(project, data, 'exact_request_version_and_intake',
                                 package_pending=package_review is not None if unified else None)
        course = view.get('course_completion') or {}
        if (view.get('obsidian_href') and course.get('received_analysis') == 'accepted_for_edition'
                and course.get('textbook') in ('received_scope_usable', 'core_usable', 'documented_scope_usable')):
            result['phase'] = 'delivered'
            result['reader_href'] = view['obsidian_href']
            result['web_book_id'] = view.get('web_book_id')
            result['scope'] = course.get('originals')
            roots = reader_roots(workspace, self.roots(data))
            location = file_inside((project.get('textbook') or {}).get('entry'), roots)
            reader = batch_directory(workspace, location.parent, roots) if location else None
            reader_facts = signed_reader_files(workspace, package, location, registration.get('publication') or {}) if reader else {}
            if reader_facts.pop('files_needing_review', False):
                result['phase'] = 'reader_review'
                result.pop('reader_href')
                result.pop('web_book_id')
            if reader and reader.as_posix() not in {row['path'] for row in result['folders'].values()}:
                result['folders']['reader'] = {'path': reader.as_posix(), **reader_facts}
        elif facts is not None and view.get('analysis_state') == 'in_progress':
            result['phase'] = 'analysis'
        elif facts is not None and view.get('analysis_state') == 'awaiting_acceptance':
            result['phase'] = package_review.phase if package_review else 'review'
        return result

    @staticmethod
    def batch_resource_ref(workspace, request_ref, rank):
        from transfer_requests import delivery_helper

        try:
            entry = delivery_helper(workspace).get('ranked_resource_entry')
            return entry(workspace, request_ref, rank) if entry else None
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return None

    def batch_resource(self, workspace, request, rank):
        from transfer_requests import REQUESTS, read_record

        actual, request_ref = read_record(workspace, REQUESTS, request['record_id'])
        if actual != request:
            raise ValueError('原申请已变化')
        reference = self.batch_resource_ref(workspace, request_ref, rank)
        if not reference:
            pending = {}
            self.batch_items(workspace, request, {}, resource_refs=pending)
            reference = pending.get(rank)
        if not reference:
            raise ValueError('资源说明尚未验收或已经变化')
        path = normalize_path(workspace, reference['path'])
        if path.suffix.lower() != '.md' or inspect_path(path, 'file')[0] != 'observed' or path.resolve(strict=True) != path:
            raise ValueError('资源说明尚未核实或已经变化')
        return path

    def batch_folder(self, workspace, request, rank, area):
        item = next((row for row in self.batch_items(workspace, request, {}) if row['item_rank'] == rank), None)
        folder = (item or {}).get('folders', {}).get(area)
        if not folder:
            raise ValueError('此位置尚未核实或已经变化')
        path = normalize_path(workspace, folder['path'])
        if inspect_path(path, 'directory')[0] != 'observed' or path.resolve(strict=True) != path:
            raise ValueError('此位置已经变化，请刷新')
        return path

    def batch_reader(self, workspace, request, rank):
        item = next((row for row in self.batch_items(workspace, request, {}) if row['item_rank'] == rank), None)
        if not item or item.get('phase') != 'delivered':
            raise ValueError(READER_UNAVAILABLE)
        path = reader_href_path(workspace, item.get('reader_href'))
        return check_reader_path(path, reader_roots(workspace, self.roots(self.reader_data())))

    def local_pending_resource(self, workspace, project, data, bindings):
        """Find an exact open action for a registered pending project's original request."""
        from transfer_requests import REQUESTS, TASKS, read_record

        try:
            project_id = project['local_project_id']
            manifest_path = Path((project.get('evidence') or {})['manifest'])
            if not any(row.get('state') == 'observed' and Path(row['manifest']) == manifest_path for row in bindings):
                return {}
            manifest = read_object(manifest_path)
            matches = [row for row in manifest.get('projects', ()) if row.get('id') == project_id]
            if len(matches) != 1 or matches[0].get('status') != '待补原件':
                return {}
            order = matches[0]['v4_order']
            task, _ = read_record(workspace, TASKS, order['batch_id'])
            request_ref = task['inputs']['transfer_request_ref']
            request = batch_reference(workspace, REQUESTS, request_ref)
            items = [item for item in request['items'] if item['queue_item_id'] == order['queue_item_id']]
            if len(items) != 1:
                return {}
            item = items[0]
            intake, source = batch_intake(workspace, request, request_ref, item)
            result = self.batch_item(workspace, item, intake, source, {project_id: project}, data, bindings, {},
                                     request_ref=request_ref)
            if result.get('phase') != 'awaiting_originals':
                return {}
            details = {key: result[key] for key in ('claimed_at', 'phase_updated_at') if key in result}
            if result.get('resource_entry') is True and sys.platform == 'win32':
                details['resource_open'] = {'request_id': request['record_id'], 'item_rank': item['item_rank']}
            return details
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            return {}

    def exact_targets(self,row):
        found=set(); roots=set(); histories=set()
        for source in row.get('sources',[]):
            aid=source['article_id']; cat=self.catalog.get(aid,{})
            observed={source_key(s.get('url')) for s in cat.get('shares',[])}-{None}
            for oref in row.get('operations',[]):
                o=self.ops.get(oref['id']); fact=exact_root_fact(o) if o else None
                if fact and source.get('site_id')==SITE and aid in o.get('article_ids',[]) and fact['share_key'] in observed:
                    for k in fact['target_ids']:found.add((aid,k));roots.add(k)
                    histories.add(o['operation_id'])
        return found, roots, histories
    def detail(self,row):
        pairs, all_ids, _ = self.exact_targets(row)
        if pairs:
            r = self.get()
            d = (r['data'] or {}) if r['sync_state'] in ('live', 'partial') else {}
        else:
            # A new share alone cannot prove a historical root or join a signed project.
            cached = self.last_result if monotonic() - self.loaded_at < PROJECTION_CACHE_SECONDS else None
            r = cached or {'observed_at': None, 'sync_state': 'not_applicable'}
            d = {}
        links=exact_map(d.get('legacy_links') or []); present=set()
        projects={x['local_project_id']:x for x in d.get('projects',[])}; known=set()
        for a,k in pairs:
            if (a,k) in links: known.add(links[(a,k)])
            if (a,k) in self.markers and self.markers[(a,k)].get('cloud_cleanup_state')=='recycled_verified_exact_id':present.add(k)
        only=next(iter(known)) if len(known)==1 else None
        # A trusted historical join presents related state, but never proves current download completeness for the scope.
        v=self.project_view(projects[only],d,'historical_exact_article_and_cloud_root_plus_source_digest') if only in projects else None
        return {'observed_at':r['observed_at'],'sync_state':r['sync_state'],'linked_project':v,'link_state':'ambiguous' if len(known)>1 else 'observed_historical' if v else 'no_exact_link',
                'computed_cloud_historical_roots':len(all_ids),'verified_recycled_targets':len(present),
                'cloud_cleanup_state':'all_historical_targets_recycled' if present and present==all_ids else 'some_historical_targets_recycled' if present else 'unknown',
                'scope_download_complete':None,'scope_local_ready':None,'current_cloud_presence':None}
    def overview(self):
        s=self.get();d=s['data'] or {};l=exact_map(d.get('legacy_links') or []); counts=d.get('counts') or {}
        rows=d.get('projects') or []; ids={p['local_project_id'] for p in rows}
        exact={p for p in l.values() if p in ids}
        fresh=s['sync_state'] in ('live','partial')
        statuses=[preservation_view(p.get('textbook') or {},p.get('cleanup') or {}) for p in rows] if fresh else []
        reopened_ids={p['local_project_id'] for p in rows if fresh and preservation_view(
            p.get('textbook') or {},p.get('cleanup') or {})['local_cleanup_reader_state']=='verified'}
        retirement_readers=(maintenance_status(BASE) or {}).get('completed_retirement_readers', [])
        reopened_ids.update(row['project_id'] for row in retirement_readers if isinstance(row,dict)
                            and isinstance(row.get('project_id'),str))
        stages={'installed_verified':sum(t['preservation_state']=='installed_verified' for t in statuses) if fresh else None,
                'cleanup_states':dict(Counter(t['local_cleanup_state'] for t in statuses)),
                'verified_post_cleanup_reopens':len(reopened_ids) if fresh or reopened_ids else None,
                'observed_at':s['observed_at'],'released_bytes':None}
        sync_state = s['sync_state']
        try:
            current = self.current_project()
            if current and not fresh:
                sync_state = 'partial'
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
            current = None
            sync_state = 'pending_sync'
        return {'sync_state':sync_state,'observed_at':s['observed_at'],'counts':counts,'legacy_exact_identity_links':len([k for k,p in l.items() if p in ids]),
                'linked_local_projects':len(exact),'independent_local_projects':len(ids-exact),
                'projection_contract_revision':3,'local_preservation':stages,
                'current_production':current,
                'scope_note':'本地目录已见、完整下载、分析、验收、教材、清理分别读取；历史双键只连接过去确证身份。',
                'cloud_live_confirmation_for_cleanup':False,'cloud_deletion_allowed':False,'current_site_total_unknown':True}

    def current_project(self):
        status, _ = read_bound(BASE / PRODUCTION_STATUS, 1_000_000)
        registration = current_registration(BASE, status)
        if registration is None:
            return None
        row, manifest, source, package, category = registration
        files = row.get('metadata')
        title = row.get('project_name') or Path(row.get('course_folder') or row['name']).name
        project = {'local_project_id': row['id'], 'title': title, 'category': category, 'sequence': row['sequence'],
                   'batch_status': '处理中', 'analysis': {'state': 'in_progress'},
                   'download': {'directory_present': True, 'registered_file_count': len(files) if isinstance(files, list) else None},
                   'evidence': {'manifest': manifest.as_posix()}}
        review = bound_course_review_stage(BASE, project, row, source, package, current_status=status)
        view = self.project_view(project, {}, 'registered_current_production', package_pending=review is not None)
        if review:
            return {**view, 'phase': review.phase, 'review_stage': review.phase,
                    'updated_at': review.observed_at.isoformat()}
        updated = stamp(status['next_production'].get('updated_at'))
        return {**view, 'phase': 'analysis',
                'updated_at': updated.isoformat() if updated else formal_claim_time(row)}

    def local_rows(self,page):
        observation = self.get()
        data = observation['data'] or {}
        records = data.get('projects')
        count = len(records) if isinstance(records, list) else None
        result = {'sync_state': observation['sync_state'], 'observed_at': observation['observed_at'],
                  'page': page, 'count': count, 'items': []}
        if count is None or observation['sync_state'] not in ('live', 'partial'):
            return result
        start = (page - 1) * 16
        links = set(exact_map(data.get('legacy_links') or []).values())
        bindings = None
        for project in records[start:start + 16]:
            view = self.project_view(project, data, 'historical_exact_link_available'
                                     if project['local_project_id'] in links else 'independently_registered')
            if view.get('analysis_state') == 'awaiting_originals':
                if bindings is None:
                    try:
                        _, bindings = read_bindings(BASE)
                    except (OSError, ValueError, KeyError, TypeError):
                        bindings = []
                view.update(self.local_pending_resource(BASE, project, data, bindings))
            result['items'].append(view)
        return result
    def historical_items(self, roots, formal_entries):
        with self.history_guard:
            if monotonic() - self.history_at >= PROJECTION_CACHE_SECONDS:
                self.history = historical_textbooks()
                self.history_at = monotonic()
                if self.history is not None:
                    self.history_read_at = datetime.now(timezone.utc).isoformat()
            if self.history is None:
                cached = {path: deepcopy(item) for (path, _, _), item in self.history_display.items()
                          if path not in formal_entries and any(path.is_relative_to(root) for root in roots)}
                return cached, False, self.history_observed_at, self.history_count_known
            records, source_unavailable = (self.history if isinstance(self.history, PartialHistoricalReadback)
                                           else (self.history, ()))
            items, unavailable = self.verified_historical_items(records, roots, formal_entries)
            unavailable.update(identity for row in source_unavailable
                               if (identity := historical_identity(row, roots, formal_entries)) is not None)
            current_paths = {path for path, _, _ in items}
            retained = {identity: deepcopy(item) for identity, item in self.history_display.items()
                        if identity in unavailable and identity[0] not in current_paths}
            self.history_display = {**retained, **{identity: display_only_textbook(item)
                                                   for identity, item in items.items()}}
            ready = not unavailable
            if ready:
                self.history_observed_at = self.history_read_at
            self.history_count_known = not (unavailable - items.keys() - retained.keys())
            ordered = sorted({**retained, **items}.items(), key=lambda pair: (pair[1]['title'], pair[0][1]))
            return {identity[0]: item for identity, item in ordered}, ready, self.history_observed_at, self.history_count_known

    @staticmethod
    def verified_historical_items(records, roots, formal_entries):
        items = {}
        unavailable, seen = set(), set()
        for row in records:
            if row.get('status') != 'historical_same_edition_readback':
                continue
            identity = historical_identity(row, roots, formal_entries)
            if identity is None:
                continue
            path, identifier, edition = identity
            if path in seen:
                continue
            try:
                if inspect_path(path, 'file')[0] != 'observed' or path.resolve(strict=True) != path:
                    continue
                with path.open('rb') as stream:
                    body = stream.read(12_000_001)
                if len(body) > 12_000_000 or sha256(body).hexdigest() != edition:
                    continue
            except (FileNotFoundError, NotADirectoryError, ValueError):
                continue
            except OSError:
                unavailable.add(identity)
                continue
            day = stamp(row.get('historical_readback_timestamp'))
            seen.add(path)
            items[identity] = {'project_id': identifier, 'title': safe_text(row['title'], 500),
                              'category': row['category'], 'textbook_state': 'registered_edition_matches',
                              'course_completion': {'textbook': 'historical_readable'},
                              'obsidian_href': obsidian_href(path),
                              'historical_readback_date': row.get('historical_readback_date') if day else None}
            from web_reader import historical_web_book_id
            items[identity]['web_book_id'] = historical_web_book_id(BASE, row)
        return items, unavailable

    def textbook_index(self, data):
        projects = data.get('projects', [])
        rows = [project for project in projects if completion_fields(project).get('textbook')]

        def date_order(project):
            analysis = ((project.get('dates') or {}).get('analysis') or {}).get('date')
            return -int(analysis.replace('-', '')) if isinstance(analysis, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', analysis) else 0

        rows.sort(key=lambda project: (date_order(project), project.get('title') or '', project['local_project_id']))
        roots = self.roots(data)
        formal_entries = {Path(entry) for project in projects
                          if isinstance(entry := (project.get('textbook') or {}).get('entry'), str)}
        history, history_ready, history_observed_at, history_count_known = (
            self.historical_items(roots, formal_entries) if roots else ({}, True, None, True))
        overviews = []
        overview_paths = {}
        for root in sorted(roots):
            overview = file_inside(str(root / '00 入口/00 项目总览.md'), (root,))
            if overview:
                overviews.append({'title': root.parent.name, 'obsidian_href': obsidian_href(overview)})
                overview_paths.update((path, root.parent.name) for path in overview_textbook_order(overview, root))
        formal = {Path(project['textbook']['entry']): project for project in rows if project['textbook'].get('entry')}
        reused = legacy_reuse_textbooks(projects, roots, overview_paths)
        readers = {**reused, **history}
        entries = dict.fromkeys([*formal, *history, *reused])
        ordered = [path for path in overview_paths if path in entries]
        ordered.extend(path for path in entries if path not in overview_paths)
        return formal, readers, ordered, overviews, roots, history_ready, history_observed_at, history_count_known

    def textbooks(self, page, *, q='', scope='', topic='', order='analysis', page_size=16):
        if order not in ('analysis', 'production', 'name') or page_size not in (16, 32, 64):
            raise ValueError('教材排序或分页条件无效')
        query = tuple(q.casefold().split())
        cache_key = (page, query, scope, topic, order, page_size)
        with self.textbook_guard:
            observation = self.get()
            if observation['sync_state'] not in ('live', 'partial'):
                cached = self.textbook_pages.get(cache_key)
                # A past display is neither a current file check nor authority for any action.
                return {'sync_state': 'pending_sync', 'page': page, 'page_size': page_size, 'order': order,
                        'observed_at': cached['observed_at'] if cached else observation['observed_at'],
                        'history_sync_state': 'pending_sync',
                        'history_observed_at': cached['history_observed_at'] if cached else None,
                        'display_only': cached is not None, 'count': cached['count'] if cached else None,
                        'visible_count': cached['visible_count'] if cached else None,
                        'topics': deepcopy(cached['topics']) if cached else [],
                        'items': [display_only_textbook(item) for item in cached['items']] if cached else [],
                        'overviews': [display_only_textbook(item) for item in cached['overviews']] if cached else []}
            data = observation['data'] or {}
            formal, readers, ordered, overviews, roots, history_ready, history_observed_at, history_count_known = self.textbook_index(data)
            selected = []
            active_topics = set()
            for path in ordered:
                row = formal[path] if path in formal else readers[path]
                topic_key = textbook_topic(path, row.get('category'), roots)
                if topic_key:
                    active_topics.add(topic_key)
                if topic and topic != topic_key:
                    continue
                if query and not all(term in safe_text(row.get('title'), 500).casefold() for term in query):
                    continue
                completion = completion_fields(row) if path in formal else row['course_completion']
                if scope and TEXTBOOK_SCOPE.get(completion.get('textbook')) != scope:
                    continue
                selected.append((path, topic_key))
            def day(row, name):
                value = ((row.get('dates') or {}).get(name) if row.get('dates') else row.get(name + '_date'))
                if isinstance(value, dict):
                    value = value.get('date')
                return int(value.replace('-', '')) if isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) else None

            def sorting(selected_item):
                path, _ = selected_item
                row = formal.get(path, readers.get(path, {}))
                analysis_day, production_day = day(row, 'analysis'), day(row, 'production')
                name = (row.get('title') or path.stem).casefold()
                if order == 'name':
                    return (name, str(path))
                if order == 'production':
                    return (production_day is None, production_day or 0,
                            analysis_day is None, -(analysis_day or 0), name, str(path))
                return (analysis_day is None, -(analysis_day or 0),
                        production_day is None, production_day or 0, name, str(path))

            selected.sort(key=sorting)
            page = min(page, max(1, (len(selected) + page_size - 1) // page_size))
            start = (page - 1) * page_size
            items = []
            for path, topic_key in selected[start:start+page_size]:
                row = (self.project_view(formal[path], data, 'independently_registered')
                       if path in formal else readers[path])
                if row['course_completion'].get('textbook'):
                    items.append({**row, 'topic': topic_key, 'topic_label': BUSINESS_CATEGORIES.get(topic_key, '')})
            result = {'sync_state': observation['sync_state'] if history_ready else 'partial',
                      'observed_at': observation['observed_at'], 'display_only': False, 'page': page,
                      'page_size': page_size, 'order': order,
                      'history_sync_state': 'live' if history_ready else 'pending_sync',
                      'history_observed_at': history_observed_at,
                      'count': len(selected) if history_count_known else None,
                      'visible_count': len(selected),
                      'topics': [{'value': key, 'label': label} for key, label in BUSINESS_CATEGORIES.items()
                                 if key in active_topics],
                      'items': items, 'overviews': overviews}
            history_snapshot = (history_ready, history_count_known, self.history_display if roots else {})
            if self.textbook_snapshot is not data or self.textbook_history_snapshot != history_snapshot:
                self.textbook_pages = {}
                self.textbook_snapshot = data
                self.textbook_history_snapshot = history_snapshot
            if page == 1 or 0 <= start < len(selected):
                if cache_key not in self.textbook_pages and len(self.textbook_pages) >= 64:
                    self.textbook_pages.pop(next(iter(self.textbook_pages)))
                self.textbook_pages[cache_key] = deepcopy(result)
            return result

    def textbook_reader(self, workspace, href):
        path = reader_href_path(workspace, href)
        data = self.reader_data()
        formal, readers, _, overviews, roots, _, _, _ = self.textbook_index(data)
        if path in formal:
            view = self.project_view(formal[path], data, 'independently_registered')
            available = (view.get('obsidian_href') == href
                         and view['course_completion'].get('textbook') not in (None, 'companions_unavailable'))
        else:
            available = (readers.get(path, {}).get('obsidian_href') == href
                         or any(overview['obsidian_href'] == href for overview in overviews))
        if not available:
            raise ValueError(READER_UNAVAILABLE)
        return check_reader_path(path, reader_roots(workspace, roots))

    def reader_data(self):
        observation = self.get()
        if observation['sync_state'] not in ('live', 'partial'):
            raise ValueError(READER_UNAVAILABLE)
        return observation['data'] or {}
    def cleanup_preparation(self, workspace=BASE):
        s=self.get();d=s['data'] or {};l=exact_map(d.get('legacy_links') or []);ids={p['local_project_id'] for p in d.get('projects',[])}
        prior={k for k,v in self.markers.items() if v.get('cloud_cleanup_state')=='recycled_verified_exact_id'}
        mapped=sum(k in l and l[k] in ids for k in prior);blocks=[]
        for r in self.lib.by_id.values():
            if len(blocks)>=6:break
            keys,all_ids,_=self.exact_targets(r)
            if all_ids and not any(k in prior for k in keys):
                blocks.append({'article_id':r['article_id'],'resource_version_id':r['id'],'title':r['title'],'historical_roots':len(all_ids),
                      'state':'needs_live_self_owned_id_and_exact_file_scope','A':'current exact local files, completeness and availability unverified',
                      'B':'current signed textbook coverage for every cloud child unverified','cloud_only_children':None,'deletion_authorized':False})
        return {'observed_at':s['observed_at'],'sync_state':s['sync_state'],'historic_exact_recycled':len(prior),'prior_recycled_linked_to_current_local_registration':mapped,
                'A_verified_current':None,'B_verified_current':None,'new_delete_candidates':None,
                'candidate_evaluation_complete':False,'needs_evidence_examples':blocks,
                'execution_allowed':False,**cleanup_objects(workspace,s,self.lib.by_id)}
    def discovery(self):
        return {'catalog_observed_at':self.lib.observed_at,'existing_discovery_control':self.crawl,'public_checkpoint':getattr(self.lib,'discovery',None),
                'discovery_network_started_by_review_ui':False,'old_whole_site_transfer':'paused',
                'state':'public_refresh_observed' if getattr(self.lib,'discovery',None) else 'wait_original_read_only_discovery_control',
                'next':'公开发现断点只读；后续按总控明确范围接续，不恢复旧转存、游标或调度。',
                'confirmed_transfers_only':True,'public_details_observed':self.lib.meta['totals']['details'],'known_total':None}
