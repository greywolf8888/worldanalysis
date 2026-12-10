"""Production contract regression. Synthetic approvals stay in memory, never publish files."""
import json
import os
import subprocess
from copy import deepcopy
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from urllib.parse import quote
import unittest
from unittest.mock import patch
from catalog_model import open_index, compact, digest, SITE
from course_completion import verified_companion_install
import production_bridge
from production_bridge import LocalProjection, exact_map, batch_directory, historical_textbooks, received_file_facts, signed_reader_files
from confirm_gate import inspect_for_original_executor,receipt_binds,readiness,ordered_items_sha256
from v4_exchange import selection_sha256

def fixture(scope='recursive'):
    day=datetime(2026,11,26,15,0,tzinfo=timezone.utc)
    raw=compact({'schema_version':1,'record_type':'range_manifest','scope':scope,'complete_recursive':scope=='recursive','root_count':1,'source_id':'test-source','source_revision':'v1','files':[{'file':'folder/file.bin','bytes':99}]})
    item={'queue_item_id':'test-item','resource_version_id':'test-version','site_id':SITE,'article_id':'1','source_id':'test-source','source_revision':'v1','range_manifest_ref':{'path':'_exchange/dsh/catalog/test-no-file.json','sha256':sha256(raw).hexdigest()},'item_rank':1,'transfer_task_id':'test-task'}
    p={'schema_version':1,'record_type':'confirmed_plan','producer':'dsh','state':'confirmed','execution_allowed':True,'batch_id':'test-batch','revision':1,'order_revision':1,'confirmation_seq':1,'confirmed_at':day.isoformat(),'order_mode':'strict','items':[item]}
    p['selection_sha256']=selection_sha256(p['items']); receipt={**{k:p[k] for k in ('schema_version','batch_id','revision','order_revision','confirmation_seq','confirmed_at','order_mode','selection_sha256')},'record_type':'user_confirmation','record_id':'test-only','producer':'dsh-ui','state':'confirmed','execution_allowed':True,'observed_at':day.isoformat(),'confirmation_actor':'user','ordered_items_sha256':ordered_items_sha256(p['items'])}
    auth=compact(receipt);p['authorization_ref']={'path':'_exchange/dsh/authorizations/test-only.json','sha256':sha256(auth).hexdigest()}
    obs={**{k:item[k] for k in ('resource_version_id','site_id','article_id','source_id','source_revision')},'observed_at':day.isoformat(),'evidence_class':'normal_ui_dom','account_matches':True,'source_document_fresh':True,'source_root_count_verified':True,'target_list_complete':True,'target_collision':False,'original_root_count':1,'destination_binding_verified':True,'range_manifest_sha256':item['range_manifest_ref']['sha256']}
    capacity={'observed_at':day.isoformat(),'evidence_class':'normal_ui_dom','account_matches':True,'minimum_free_bytes':10**11,'remaining_bytes':10**11+200}
    args={'host_attestation_id':'memory-test','trusted_host_check':lambda a,b:True,'load_manifest':lambda r:raw,'observe_exact':lambda r:obs,'capacity':capacity,'duplicate_block':lambda x,y:False,'crawl':{'phase':'paused','platform_cleared':True,'original_session_account':True,'no_other_coordinator':True},'clock':day}
    return p,auth,args

class ConfirmationGate(unittest.TestCase):
    def test_plausible_receipt_cannot_replace_host_attestation(self):
        p,a,k=fixture();self.assertTrue(receipt_binds(p,a));k['trusted_host_check']=None
        self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'NO_TRUSTED_DESKTOP_USER_DECISION')
    def test_in_memory_pass_still_does_not_allow_execution(self):
        p,a,k=fixture(); r=inspect_for_original_executor(p,a,**k); self.assertEqual(r['admission'],'preflight_matches');self.assertFalse(r['execution_allowed']);self.assertEqual(r['selected_bytes'],99)
    def test_scope_and_order_and_revision_are_not_interchangeable(self):
        p,a,k=fixture();self.assertFalse(receipt_binds({**p,'order_mode':'ready_ordered'},a)); self.assertFalse(receipt_binds({**p,'order_revision':2,'revision':2},a));self.assertFalse(receipt_binds({**p,'demo':True},a));self.assertFalse(receipt_binds(p,a+b' '))
        p,a,k=fixture('selected_roots_only'); self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'EXACT_RECURSIVE_SCOPE_REQUIRED')
    def test_capacity_stale_at_floor_and_package_above_reserve(self):
        p,a,k=fixture();k['clock']+=timedelta(seconds=31); self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'FRESH_ACTUAL_ACCOUNT_CAPACITY_REQUIRED')
        p,a,k=fixture();k['capacity']['remaining_bytes']=10**11; self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'CAPACITY_RESERVE_HIT_OR_UNKNOWN')
        p,a,k=fixture();k['capacity']['remaining_bytes']=10**11+99; self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'PACKAGE_SCOPE_CROSSES_RESERVE')
    def test_unknown_duplicate_proof_and_platform_hold(self):
        p,a,k=fixture();k['duplicate_block']=lambda x,y:None;self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'SOURCE_OR_TARGET_PREVIOUSLY_RESERVED_OR_CLAIMED')
        p,a,k=fixture();k['crawl']['platform_cleared']=False;self.assertEqual(inspect_for_original_executor(p,a,**k)['code'],'ORIGINAL_COORDINATOR_OR_PLATFORM_HOLD')

class ProductionProjection(unittest.TestCase):
    def test_pending_originals_explanation_requires_named_same_edition_and_formal_claim_history(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            workspace = Path(scratch).resolve()
            package = workspace / '整理结果/课程教材/来件项目'
            work = package / '.course/work'
            work.mkdir(parents=True)
            receipt_dir = workspace / '_qa/来件复核'
            receipt_dir.mkdir(parents=True)
            source = workspace / 'intake/version/原件'
            source.mkdir(parents=True)
            original = source / '发放说明.txt'
            original.write_bytes(b'pointer')
            files = [{'file': original.name, 'bytes': 7, 'mtime_ns': original.stat().st_mtime_ns}]

            def record(path, value):
                raw = compact(value)
                path.write_bytes(raw)
                return {'path': path.relative_to(workspace).as_posix(), 'sha256': sha256(raw).hexdigest()}

            roles = workspace / '整理结果/生产控制/上线状态.json'
            roles.parent.mkdir()
            role_value = {'test_thread': 'named-independent', 'analysis_thread': 'named-producer'}
            record(roles, role_value)
            body = '实收只有资料入口。'.encode()
            note = work / f'{package.name}.md'
            note.write_bytes(body)
            candidate = {'path': note.relative_to(workspace).as_posix(), 'sha256': sha256(body).hexdigest()}
            claim_at = '2026-12-02T02:26:09+08:00'
            changed_at = '2026-12-02T02:40:56+08:00'
            identity = {'source_sha256': 'a' * 64, 'package': str(package)}
            queue_id, project_id = 'queue-identity', 'local-identity'
            registration = {'id': project_id, 'sequence': 4, 'name': source.name, 'metadata': files,
                            'status': '待补原件', 'package_ready': True, 'last_changed': changed_at, **identity,
                            'v4_order': {'queue_item_id': queue_id},
                            'history': [{'status': '处理中', 'last_changed': claim_at, **identity}]}
            manifest = workspace / '整理结果/batch.json'
            manifest_value = {'source': str(source.parent), 'projects': [registration]}
            batch = record(manifest, manifest_value)
            reader = record(receipt_dir / '独立重开.json', {
                'observed_at': '2026-12-02T02:32:00+08:00', 'reader': {'reopened': True, 'reached_bottom': True,
                    'body': {'bytes': len(body), 'sha256': candidate['sha256']}},
            })
            version = {'source_id': 'original', 'source_revision': 'revision', 'resource_version_id': 'version'}
            independent = record(receipt_dir / '具名结果.json', {
                'schema': 1, 'kind': 'received_resource_candidate_independent_review', 'decision': '通过',
                'disposition': '待补原件', 'candidate_kind': '资源说明', 'candidate': candidate, 'reader': reader,
                'candidate_sha256': candidate['sha256'], 'article_id': 606044, 'local_project_id': project_id,
                'sequence': 4, 'rank': 1, 'batch_ref': batch['path'], 'source_sha256': identity['source_sha256'],
                **version, 'count': 1, 'bytes': 7, 'course_acceptance_completed': False,
                'formal_publication_applied': False, 'reviewer_thread_id': role_value['test_thread'],
                'reviewer': {'thread_id': role_value['test_thread']}, 'reviewed_at': '2026-12-02T02:34:00+08:00',
            })
            command = record(work / '登记命令.json', {
                'observed_at': '2026-12-02T02:41:00+08:00', 'exit_code': 0, 'status_readback': '待补原件',
                'changed_rows': [4], 'batch_after': batch, 'source_sha256': identity['source_sha256'],
                'signed_review': independent, 'reader': reader, 'candidate': candidate,
            })
            record(work / '606044待补原件正式读回.json', {
                'schema': 1, 'project_number': 606044, 'status': '待补原件', 'course_complete': False,
                'official_textbook_entry_exists': False, 'batch': batch, 'sequence': 4, 'candidate': candidate,
                'source_sha256': identity['source_sha256'], 'intake_file_count': 1, 'intake_bytes': 7,
                'independent_review': independent, 'same_edition_obsidian': reader, 'command_receipt': command,
                'observed_at': '2026-12-02T02:43:00+08:00',
            })
            local = LocalProjection(SimpleNamespace(by_id={}))
            project = {'local_project_id': project_id, 'analysis': {'state': 'awaiting_originals'},
                       'evidence': {'manifest': str(manifest)}, 'download': {'directory': str(source)}}
            item = {'item_rank': 1, 'queue_item_id': queue_id, 'article_id': '606044', **version}
            intake = {'local_project_id': project_id, 'files': files, 'download_complete': True, **version}
            bindings = [{'state': 'observed', 'category': '统一收件', 'manifest': str(manifest),
                         'analysis_work': str(package.parent)}]

            def display():
                references = {}
                with patch('production_bridge.path_bindings', side_effect=ValueError('no override')):
                    view = local.batch_item(workspace, item, intake, source, {project_id: project}, {}, bindings, {},
                                            resource_refs=references)
                return view, references

            view, references = display()
            self.assertEqual(view['phase'], 'awaiting_originals')
            self.assertEqual(view['claimed_at'], claim_at)
            self.assertEqual(view['phase_updated_at'], changed_at)
            self.assertTrue(view['resource_entry'])
            self.assertNotIn('reader_href', view)
            self.assertNotIn('started_at', view)
            self.assertEqual(references, {1: candidate})
            self.assertNotIn('candidate', view)

            record(roles, {**role_value, 'test_thread': 'wrong-role'})
            view, references = display()
            self.assertEqual(view['phase'], 'awaiting_originals')
            self.assertNotIn('resource_entry', view)
            self.assertEqual(references, {})
            record(roles, role_value)
            note.write_bytes(body + b'changed')
            self.assertNotIn('resource_entry', display()[0])
            note.write_bytes(body)
            registration['history'] = []
            record(manifest, manifest_value)
            view, _ = display()
            self.assertTrue(view['resource_entry'])
            self.assertNotIn('claimed_at', view)
            original.write_bytes(b'changed source bytes')
            self.assertEqual(display()[0]['phase'], 'files_review')

    def test_confirmed_batch_folders_require_project_children_and_current_file_metadata(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            base = Path(scratch).resolve()
            business_root = base / 'intake'
            folder = business_root / 'actual-project'
            folder.mkdir(parents=True)
            source = folder / 'original.txt'
            source.write_bytes(b'original')
            file_info = source.stat()
            facts = [{'file': source.name, 'bytes': file_info.st_size, 'mtime_ns': file_info.st_mtime_ns}]
            self.assertEqual(batch_directory(base, source.parent, (business_root,)), folder)
            self.assertIsNone(batch_directory(base, business_root, (business_root,)))
            self.assertIsNone(batch_directory(base, base / 'unrelated', (business_root,)))
            with patch('production_bridge.inspect_path', side_effect=ValueError('reparse point')):
                self.assertIsNone(batch_directory(base, folder, (business_root,)))
            result = received_file_facts(base, folder, facts)
            self.assertEqual((result['files'], result['bytes']), (1, 8))
            self.assertIsNone(received_file_facts(base, folder, facts * 2))
            source.write_bytes(b'incomplete source')
            self.assertIsNone(received_file_facts(base, folder, facts))

    def test_legacy_batch_progress_cannot_be_attributed_to_one_item(self):
        box = LocalProjection(SimpleNamespace(by_id={}))
        item = {'item_rank': 1, 'resource_version_id': 'version'}
        report = {'item_count': 2, 'state': 'execution_response_received', 'download': {
            'state': 'partial', 'progress_percent': 51,
        }}
        old = box.batch_item(Path.cwd(), item, None, None, {}, {}, [], report)
        self.assertEqual(old['phase'], 'download')
        self.assertNotIn('progress_percent', old)
        current = box.batch_item(Path.cwd(), item, None, None, {}, {}, [], {
            **report, 'active_item_rank': 1, 'active_task_id': 'separate-rank-task',
        })
        self.assertEqual(current['phase'], 'partial')
        self.assertEqual(current['progress_percent'], 51)

    def test_unified_batch_status_requires_same_edition_named_review_request(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            base = Path(scratch).resolve()
            source = base / 'input/version/project'
            source.mkdir(parents=True)
            original = source / 'original.txt'
            original.write_bytes(b'course')
            files = [{'file': original.name, 'bytes': 6, 'mtime_ns': original.stat().st_mtime_ns}]
            package = base / '整理结果/课程教材/example'
            work = package / '.course/work'
            preview = work / '阅读预览/课件/00 开始学习.md'
            preview.parent.mkdir(parents=True)
            preview.write_bytes(b'published candidate')
            draft = work / '教材.md'
            draft.write_bytes(b'course draft')
            (work / '范围验收.json').write_bytes(b'{}')
            snapshot = {'text_sha256': sha256(b'published candidate').hexdigest()}
            review = {'snapshot': snapshot, 'source_scope': {'version': 'original'}}
            (work / '验收填写模板.json').write_bytes(compact(review))
            review_path = work / '验收记录.json'
            review_path.write_bytes(compact(review))
            (package / '.course/project.json').write_bytes(compact({'schema': 1, 'origin': str(source)}))
            roles = base / '整理结果/生产控制/上线状态.json'
            roles.parent.mkdir()
            roles.write_bytes(compact({'test_thread': 'named-independent', 'analysis_thread': 'named-producer'}))
            receipts = base / '.runtime/independent-fact-reviews'
            receipts.mkdir(parents=True)
            fields = ('snapshot', 'source_coverage', 'episodes', 'documents', 'supplements', 'follow_along')
            identity = {'schema': 1, 'body_sha256': snapshot['text_sha256'], 'facts_sha256': digest([]),
                        'scope_sha256': digest(review['source_scope']),
                        'received_review_sha256': digest({key: review.get(key) for key in fields})}
            receipt = receipts / f'{digest(identity)}.json'
            request = work / '独立事实核验待查.json'
            pending = {**identity, 'decision': '', 'expected_reviewer_thread_id': 'named-independent',
                       'receipt_path': str(receipt)}
            request.write_bytes(compact(pending))
            project_id, queue_id = 'exact-local', 'exact-queue'
            manifest = base / '整理结果/manifest.json'
            manifest.write_bytes(compact({'source': str(source.parent), 'dispatch_layout': 'unified_version_container',
                                           'projects': [{'id': project_id, 'name': source.name,
                                                         'v4_order': {'queue_item_id': queue_id}, 'metadata': files,
                                                         'status': '处理中', 'package_ready': True,
                                                         'package': str(package)}]}))
            project = {'local_project_id': project_id, 'analysis': {'state': 'in_progress'},
                       'evidence': {'manifest': str(manifest)}, 'download': {'directory': str(source)}}
            item = {'item_rank': 2, 'resource_version_id': 'version', 'queue_item_id': queue_id}
            intake = {'local_project_id': project_id, 'files': files, 'download_complete': True}
            bindings = [{'state': 'observed', 'category': '统一收件', 'manifest': str(manifest),
                         'analysis_work': str(package.parent)}]
            box = LocalProjection(SimpleNamespace(by_id={}))

            def display():
                with patch('production_bridge.path_bindings', side_effect=ValueError('no override')):
                    return box.batch_item(base, item, intake, source, {project_id: project}, {}, bindings, {})

            stage = display()
            self.assertEqual(stage['phase'], 'review')
            self.assertNotIn('reader_href', stage)
            request.write_bytes(compact({**pending, 'expected_reviewer_thread_id': 'wrong-role'}))
            self.assertEqual(display()['phase'], 'analysis')
            request.write_bytes(compact(pending))
            receipt.write_bytes(compact({**identity, 'decision': '通过', 'reviewer': {'thread_id': 'named-independent'}}))
            stage = display()
            self.assertEqual(stage['phase'], 'archive_pending')
            self.assertNotIn('reader_href', stage)
            # Modern semantic identities must use their own receipt path; an old
            # edition's late pass is history, not readiness of the new request.
            old_review = deepcopy(review)
            review['snapshot']['semantic_review_schema'] = 1
            (work / '验收填写模板.json').write_bytes(compact(review))
            review_path.write_bytes(compact(review))
            modern = {**identity, 'semantic_review_schema': 1,
                      'received_review_sha256': digest({key: review.get(key) for key in fields})}
            modern_receipt = receipts / f'{digest(modern)}.json'
            request.write_bytes(compact({**pending, **modern, 'receipt_path': str(modern_receipt)}))
            self.assertEqual(display()['phase'], 'review')
            modern_receipt.write_bytes(compact({**modern, 'decision': '通过',
                                                'reviewer': {'thread_id': 'named-independent'}}))
            self.assertEqual(display()['phase'], 'archive_pending')
            (work / '验收填写模板.json').write_bytes(compact(old_review))
            review_path.write_bytes(compact(old_review))
            request.write_bytes(compact(pending))
            receipt.write_bytes(compact({**identity, 'body_sha256': digest('old body'), 'decision': '通过',
                                         'reviewer': {'thread_id': 'named-independent'}}))
            self.assertEqual(display()['phase'], 'analysis')
            receipt.write_bytes(compact({**identity, 'decision': '需修订', 'reviewer': {'thread_id': 'named-independent'}}))
            self.assertEqual(display()['phase'], 'analysis')
            receipt.unlink()
            original_draft_time = draft.stat().st_mtime_ns
            newer = request.stat().st_mtime_ns + 2_000_000_000
            os.utime(draft, ns=(newer, newer))
            self.assertEqual(display()['phase'], 'analysis')
            os.utime(draft, ns=(original_draft_time, original_draft_time))
            preview.write_bytes(b'modified candidate')
            self.assertEqual(display()['phase'], 'analysis')
            original.write_bytes(b'partial')
            self.assertEqual(display()['phase'], 'files_review')

    def test_current_project_reads_the_bound_stage_without_refreshing_the_catalog(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            base = Path(scratch).resolve()
            results = base / '整理结果'
            registry = results / '.course-dispatch/分类索引.json'
            pointer = results / '生产控制/上线状态.json'
            manifest = results / 'formal-batch.json'
            intake = base / '分析目标下载地址'
            source_root = intake / '储存'
            vault = intake / '分析结果'
            source = source_root / '课程原目录'
            package = results / '课程教材/原课程'
            work = package / '.course/work'
            preview = work / '阅读预览/课件/00 开始学习.md'
            current_request = work / '独立事实核验待查.json'
            receipts = base / '.runtime/independent-fact-reviews'
            for directory in (registry.parent, pointer.parent, source, vault, preview.parent, receipts):
                directory.mkdir(parents=True, exist_ok=True)

            def write(path, value):
                path.write_bytes(compact(value))

            category = '02_短视频与自媒体'
            file_sha = digest('original file')
            matched = {'id': digest('course'), 'source_sha256': digest([('course.txt', 12, file_sha)]),
                       'content_sha256': digest([(12, file_sha)]), 'sequence': 2}
            row = {**matched, 'name': source.name, 'course_folder': '原课程',
                   'status': '处理中', 'package_ready': True, 'package': str(package)}
            batch = {'source': str(source_root), 'vault': str(vault), 'dispatch_registry': str(registry)}
            status = {'schema': 1, 'category': category, 'current_sequence': 2,
                      'next_production': {**matched, 'phase': 'archive_pending'},
                      'test_thread': 'independent-role', 'analysis_thread': 'analysis-role'}
            write(registry, {'schema': 1, 'root': str(intake), 'bindings': {
                category: {'category': category, 'manifest': str(manifest), 'source': str(source_root),
                           'vault': str(vault), 'layout': 'container'},
                '其它登记分类': {'category': '其它登记分类', 'manifest': str(results / 'unreadable.json')},
            }})
            write(manifest, {**batch, 'projects': [row]})
            write(pointer, status)
            write(package / '.course/project.json', {'schema': 1, 'origin': str(source)})
            course_intake = package / '.course/ledger/intake.json'
            course_intake.parent.mkdir()
            write(course_intake, {'sources': [{'file': 'course.txt', 'bytes': 12, 'sha256': file_sha}]})
            body = b'current candidate'
            preview.write_bytes(body)
            (work / '教材.md').write_bytes(b'author draft')
            write(work / '范围验收.json', {})
            review = {'snapshot': {'text_sha256': sha256(body).hexdigest()},
                      'source_scope': {'intake_sha256': sha256(course_intake.read_bytes()).hexdigest()}}
            write(work / '验收记录.json', review)
            write(work / '验收填写模板.json', review)
            facts = ('snapshot', 'source_coverage', 'episodes', 'documents', 'supplements', 'follow_along')
            identity = {'schema': 1, 'body_sha256': review['snapshot']['text_sha256'],
                        'scope_sha256': digest(review['source_scope']), 'facts_sha256': digest([]),
                        'received_review_sha256': digest({k: review.get(k) for k in facts})}
            receipt = receipts / f'{digest(identity)}.json'
            request = {**identity, 'decision': '', 'expected_reviewer_thread_id': 'independent-role',
                       'receipt_path': str(receipt)}
            accepted = {**identity, 'decision': '通过', 'reviewer': {
                'role': '测试agent', 'thread_id': 'independent-role', 'reviewed_at': '2026-11-29T12:00:00+08:00',
            }}

            read_count = []
            def directory_snapshot():
                read_count.append(True)
                return {'projection_status': 'available', 'observed_at': '2026-11-29T01:00:00Z',
                        'counts': {'registered_projects': 167}, 'projects': []}

            local = LocalProjection(SimpleNamespace(), load=directory_snapshot)
            with patch('production_bridge.BASE', base):
                first = local.overview()
                self.assertEqual(first['current_production']['phase'], 'analysis')
                self.assertEqual(first['current_production']['project_id'], matched['id'])
                self.assertNotIn('review_stage', first['current_production'])
                write(current_request, request)
                self.assertEqual(local.overview()['current_production']['review_stage'], 'review')
                write(receipt, {**accepted, 'scope_sha256': digest('wrong source scope')})
                self.assertNotIn('review_stage', local.overview()['current_production'])
                write(receipt, {**accepted, 'reviewer': {**accepted['reviewer'], 'thread_id': 'stale-role'}})
                self.assertNotIn('review_stage', local.overview()['current_production'])
                write(receipt, accepted)
                current = local.overview()['current_production']
                self.assertEqual(current['phase'], 'archive_pending')
                self.assertEqual(current['review_stage'], 'archive_pending')
                self.assertEqual(current['updated_at'], accepted['reviewer']['reviewed_at'])
                self.assertIsNone(current.get('obsidian_href'))
                self.assertIsNone(current.get('web_book_id'))
                write(pointer, {**status, 'next_production': {**matched, 'candidate_sha256': digest('old candidate')}})
                self.assertNotIn('review_stage', local.overview()['current_production'])
                write(pointer, {**status, 'next_production': {**matched, 'content_sha256': digest('stale content')}})
                failed = local.overview()
                self.assertEqual(failed['sync_state'], 'pending_sync')
                self.assertIsNone(failed['current_production'])
                self.assertEqual(failed['counts'], first['counts'])
                self.assertEqual(failed['observed_at'], first['observed_at'])
                write(pointer, status)
                self.assertEqual(local.overview()['current_production']['phase'], 'archive_pending')
                newer = {**matched, 'content_sha256': digest('newly received material')}
                write(manifest, {**batch, 'projects': [{**row, **newer}]})
                write(pointer, {**status, 'next_production': newer})
                self.assertEqual(local.overview()['current_production']['phase'], 'analysis')
                self.assertTrue(receipt.is_file())
                write(pointer, status)
                write(manifest, {**batch, 'projects': [{**row, 'status': '已验收'}]})
                ended = local.overview()
                self.assertEqual(ended['sync_state'], 'live')
                self.assertIsNone(ended['current_production'])
            self.assertEqual(len(read_count), 1)

    def test_projection_runs_the_pinned_release_script_under_the_previous_contract(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            contract = Path(scratch).resolve() / 'projection.json'
            previous = production_bridge.PREVIOUS_SCRIPT
            expected = {'schema_version': 1, 'observed_at': datetime.now(timezone.utc).isoformat(),
                        'projection_status': 'available'}
            spec = {'path': previous.as_posix(), 'sha256': production_bridge.PREVIOUS_SCRIPT_SHA,
                    'read_only': True, 'command': ['python', '-B', '-X', 'utf8', previous.as_posix()]}
            contract.write_bytes(compact({'revision': 4, 'projection': spec}))
            with (patch('production_bridge.CONTRACT', contract),
                  patch('production_bridge.subprocess.run',
                        return_value=SimpleNamespace(returncode=0, stdout=compact(expected))) as launch):
                self.assertEqual(production_bridge.projection_snapshot(), expected)
                self.assertIn(str(production_bridge.SCRIPT), launch.call_args.args[0])
                contract.write_bytes(compact({'revision': 4, 'projection': {**spec, 'sha256': digest('unknown')}}))
                with self.assertRaisesRegex(ValueError, 'invalid pinned local projection contract'):
                    production_bridge.projection_snapshot()
                launch.assert_called_once()

    def test_signed_reader_metadata_counts_only_this_versions_installed_files(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            base = Path(scratch).resolve()
            entry = base / 'vault/this-project/课件/课程原名.md'
            image = entry.parent / '原图/picture.png'
            image.parent.mkdir(parents=True)
            entry.write_bytes(b'body')
            image.write_bytes(b'image')
            (entry.parent / 'old-draft.md').write_bytes(b'should not count')
            package = base / 'work/this-project'
            digest = sha256(b'body').hexdigest()
            proof = package / '.course/ledger/publications' / (digest + '.json')
            proof.parent.mkdir(parents=True)
            proof.write_bytes(compact({
                'schema': 1, 'outputs': {'课件/教材.md': digest, '课件/原图/picture.png': sha256(b'image').hexdigest()},
                'review': {'snapshot': {'text_sha256': digest}}
            }))
            publication = {'entry': entry.as_posix(), 'sha256': digest}
            result = signed_reader_files(base, package, entry, publication)
            self.assertEqual((result['files'], result['images'], result['bytes']), (2, 1, 9))
            self.assertEqual(signed_reader_files(base, package, image, publication), {})
            image.unlink()
            self.assertEqual(signed_reader_files(base, package, entry, publication), {'files_needing_review': True})

    def test_companion_install_binds_signed_body_slot_to_the_installed_entry(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            workspace = Path(scratch).resolve()
            entry = workspace / '分析结果/课程原名/课件/课程原名.md'
            entry.parent.mkdir(parents=True)
            body = '# 课程原名\n[模板](../配套资料/模板.txt)\n'.encode('utf-8')
            entry.write_bytes(body)
            companion_name = '配套资料/模板.txt'
            companion = entry.parent.parent / companion_name
            companion.parent.mkdir()
            companion_bytes = '完整模板'.encode('utf-8')
            companion.write_bytes(companion_bytes)
            body_sha = sha256(body).hexdigest()
            companions = {companion_name: sha256(companion_bytes).hexdigest()}
            results = workspace / '整理结果'
            manifest = results / '批次状态.json'
            package = results / '课程工作包'
            receipt = package / f'.course/ledger/publications/{body_sha}.json'
            receipt.parent.mkdir(parents=True)
            published = {'entry': entry.as_posix(), 'sha256': body_sha}
            manifest.write_bytes(compact({'projects': [{
                'id': 'expected-id', 'package': package.as_posix(), 'publication': published,
            }]}))
            project = {'local_project_id': 'expected-id', 'evidence': {'manifest': manifest.as_posix()}}
            signed = {'schema': 1, 'body': body.decode('utf-8'), 'outputs': dict(companions),
                      'review': {'snapshot': {'text_sha256': body_sha, 'companions': companions}}}
            for slot in ('课件/00 开始学习.md', '课件/教材.md'):
                with self.subTest(slot=slot):
                    signed['outputs'] = {**companions, slot: body_sha}
                    receipt.write_bytes(compact(signed))
                    self.assertTrue(verified_companion_install(project, entry, workspace, body))

            for broken in (
                {**signed, 'outputs': {**companions, '别处/教材.md': body_sha}},
                {**signed, 'outputs': {**signed['outputs'], '课件/另一本.md': body_sha}},
                {**signed, 'body': '# 另一版课件'},
                {**signed, 'review': {'snapshot': {'text_sha256': 'a' * 64, 'companions': companions}}},
            ):
                receipt.write_bytes(compact(broken))
                self.assertFalse(verified_companion_install(project, entry, workspace, body))

            receipt.write_bytes(compact(signed))
            moved = entry.with_name('其他课程.md')
            moved.write_bytes(body)
            self.assertFalse(verified_companion_install(project, moved, workspace, body))
            companion.write_text('已变更模板', encoding='utf-8')
            self.assertFalse(verified_companion_install(project, entry, workspace, body))

    def test_textbook_overview_retains_one_readable_legacy_entry_without_status_or_dates(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parent) as scratch:
            vault = Path(scratch).resolve() / '分析结果'
            overview = vault / '00 入口/00 项目总览.md'
            overview.parent.mkdir(parents=True)

            def entry(title, contents):
                path = vault / title / '课件' / (title + '.md')
                path.parent.mkdir(parents=True)
                path.write_bytes(contents)
                return path

            legacy, registered, altered, absent_from_overview = (
                entry(title, title.encode('utf-8')) for title in ('旧课', '正式课', '已变更', '未列出')
            )
            links = '\n'.join(
                f'- [{path.stem}](../{quote(path.relative_to(vault).as_posix())}) · 分析 待核实'
                for path in (legacy, registered, altered)
            )
            overview.write_text(
                f'<!-- Worldanalysis:course-catalog -->\n## 按分析日期（新到旧）\n{links}\n'
                '<!-- /Worldanalysis:course-catalog -->\n', encoding='utf-8',
            )

            def projection(path, project_id, relation, digest=None):
                digest = digest or sha256(path.read_bytes()).hexdigest()
                return {'local_project_id': project_id, 'title': path.stem, 'textbook': {
                    'entry': path.as_posix(), 'state': 'registered_edition_matches', 'relation': relation,
                    'current_sha256': digest, 'registered_sha256': digest,
                }, 'acceptance': {'state': 'same_source_reuse' if relation == 'same_source_reuse'
                                 else 'historical_same_edition'}}

            rows = [projection(registered, 'owner', 'own'),
                    projection(legacy, 'alias-1', 'same_source_reuse'),
                    projection(legacy, 'alias-2', 'same_source_reuse'),
                    projection(altered, 'changed', 'same_source_reuse', 'a' * 64),
                    projection(absent_from_overview, 'outside-overview', 'same_source_reuse')]
            box = LocalProjection(SimpleNamespace(), load=lambda: {
                'projection_status': 'available', 'observed_at': '2026-11-26T14:00:00Z',
                'categories': [{'vault': vault.as_posix()}], 'projects': rows,
            })
            box.history_at = monotonic()
            page = box.textbooks(1)
            self.assertEqual(page['count'], 2)
            self.assertEqual([book['title'] for book in page['items']], ['旧课', '正式课'])
            item = page['items'][0]
            self.assertEqual(item['course_completion'], {'textbook': 'legacy_entry_pending'})
            self.assertNotIn('project_id', item)
            self.assertNotIn('acceptance_state', item)
            self.assertIsNone(item['analysis_date'])
            self.assertIsNone(item['production_date'])

    def test_duplicate_double_key_and_title_not_used(self):
        row={'site_id':SITE,'article_id':'33','cloud_root_id':'123','local_project_id':'project1','title':'unrelated name','basis':'historical_exact_root_and_source_sha256','evidence':{'path':'_ingest/wangzjk-to-pan/state/evidence/a.json','sha256':'a'*64}}
        self.assertEqual(exact_map([row]),{('33','123'):'project1'});self.assertEqual(exact_map([row,{**row,'local_project_id':'other'}]),{});self.assertEqual(exact_map([{**row,'article_id':None}]),{})
    def test_cleanup_count_is_unknown_until_current_cloud_evaluation_exists(self):
        box = LocalProjection(SimpleNamespace(by_id={}), load=lambda: {
            'projection_status': 'available', 'observed_at': '2026-12-10T00:00:00Z',
            'projects': [], 'legacy_links': [],
        })
        with patch('production_bridge.cleanup_objects', return_value={}):
            result = box.cleanup_preparation()
        self.assertIsNone(result['new_delete_candidates'])
        self.assertIsNone(result['A_verified_current'])
        self.assertIsNone(result['B_verified_current'])
        self.assertIs(result['candidate_evaluation_complete'], False)
        self.assertIs(result['execution_allowed'], False)

    def test_real_bridge_and_cleanup_do_not_infer_current_completeness(self):
        lib=open_index();box=LocalProjection(lib); o=box.overview();self.assertIn(o['sync_state'],('live','partial'));self.assertGreaterEqual(o['legacy_exact_identity_links'],100);self.assertFalse(o['cloud_deletion_allowed']);self.assertGreaterEqual(o['counts']['registered_projects'],160)
        r=box.cleanup_preparation();self.assertEqual(r['historic_exact_recycled'],163);self.assertIsNone(r['new_delete_candidates']);self.assertIs(r['candidate_evaluation_complete'],False)
        for p in list(lib.by_id.values())[:16]:
            v=box.detail(p);self.assertIsNone(v['scope_download_complete']);self.assertIsNone(v['current_cloud_presence'])
    def test_pending_sync_retains_observed_time_and_draft_remains_inert(self):
        lib=open_index(); box=LocalProjection(lib,load=lambda:{'observed_at':'2026-11-26T14:00:00Z','projection_status':'available'})
        self.assertEqual(box.get()['sync_state'],'live')
        def broken():raise ValueError('test unavailable')
        box.load=broken;box.loaded_at=-10000000; g=box.get(); self.assertEqual(g['sync_state'],'pending_sync');self.assertEqual(g['observed_at'],'2026-11-26T14:00:00Z')
        p=readiness(lib,box,{'ids':[],'bindings':{},'revision':0});self.assertEqual(p['eligible_for_confirmation'],0);self.assertIsNone(p['actual_remaining_bytes']);self.assertFalse(p['execution_allowed'])

    def test_local_project_count_distinguishes_unknown_empty_and_last_observed(self):
        def unavailable():
            raise ValueError('projection unavailable')

        box = LocalProjection(SimpleNamespace(), load=unavailable)
        self.assertEqual(box.local_rows(1), {'sync_state': 'pending_sync', 'observed_at': None,
                                             'page': 1, 'count': None, 'items': []})

        observed_at = '2026-11-26T14:00:00Z'
        last = {'projection_status': 'available', 'observed_at': observed_at, 'projects': []}
        box.load = lambda: last
        box.loaded_at = -10000000
        self.assertEqual(box.local_rows(1), {'sync_state': 'live', 'observed_at': observed_at,
                                             'page': 1, 'count': 0, 'items': []})

        box.load = unavailable
        box.loaded_at = -10000000
        self.assertEqual(box.local_rows(1), {'sync_state': 'pending_sync', 'observed_at': observed_at,
                                             'page': 1, 'count': 0, 'items': []})

    def test_historical_child_failure_cannot_report_an_empty_healthy_library(self):
        box = LocalProjection(SimpleNamespace(), load=lambda: {'projection_status': 'available',
                              'observed_at': '2026-11-26T14:00:00Z', 'projects': []})
        empty = SimpleNamespace(stdout=compact({'schema': 1, 'kind': 'worldanalysis_historical_textbook_bindings',
                                                'observed_at': None, 'entries': []}))
        with (patch('production_bridge.HISTORICAL_SCRIPT', Path(__file__).resolve()),
              patch('production_bridge.subprocess.run') as launch):
            launch.side_effect = subprocess.TimeoutExpired('history', 8)
            self.assertIsNone(historical_textbooks())
            launch.side_effect = None
            launch.return_value = empty
            self.assertEqual(historical_textbooks(), [])

        with (patch.object(box, 'roots', return_value={Path(__file__).resolve().parent}),
              patch('production_bridge.historical_textbooks', side_effect=[None, []])):
            self.assertEqual(box.textbooks(1)['sync_state'], 'partial')
            box.history_at = -float('inf')
            verified = box.textbooks(1)
        self.assertEqual(verified['sync_state'], 'live')
        self.assertEqual(verified['count'], 0)
