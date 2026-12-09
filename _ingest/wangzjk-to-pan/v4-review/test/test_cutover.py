"""Local-only V4 wire and display tests. No plans are written to the shared exchange."""
import importlib.util
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from catalog_model import digest, read_bound
from confirm_gate import ordered_items_sha256, receipt_binds
from production_bridge import preservation_view
from v4_exchange import selection_sha256
from server import Draft, LiveSnapshot

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[3]
LEGACY_TEST_SESSION='session-77777777-7777-4777-8777-777777777777'
LEGACY_TEST_BINDING={'schema_version':1,'workspace_id':'11111111-1111-4111-8111-111111111111',
                     'primary_session_id':LEGACY_TEST_SESSION,'sessions':{LEGACY_TEST_SESSION:'Synthetic coordinator'}}

def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path); mod=importlib.util.module_from_spec(spec)
    sys.modules[name]=mod;spec.loader.exec_module(mod);return mod

sys.path.insert(0,str(HERE.parents[1]))
sender=load('fixture_cutover_sender',HERE.parents[1]/'v4-confirmed.py')
receiver_path=ROOT/'.runtime/course-production-worktree/_tools/course_production/handoff_order.py'
receiver=load('fixture_cutover_receiver',receiver_path if receiver_path.is_file() else ROOT/'_tools/course_production/handoff_order.py')
desktop=load('fixture_cutover_desktop',ROOT/'_tools/dsh_dedicated.py')


class CutoverBatch(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory(prefix='V4-DEMO-CUTOVER-',dir=HERE);self.addCleanup(t.cleanup);self.root=Path(t.name).resolve()
        self.clock=datetime.now(timezone.utc)
        self.store('fixture_marker.json',{'demo':True,'real_authorization':False,'external_effects':0})

    def store(self,path,body):
        p=self.root/path;p.parent.mkdir(exist_ok=True,parents=True);p.write_bytes(sender.bytes_for(body));return sender.reference(path,body)

    def fixture(self,revision=1,article_change=False):
        self.store(sender.LEGACY_BINDING,LEGACY_TEST_BINDING)
        installed = self.root / '_ingest/wangzjk-to-pan/v4-confirmed.py'
        installed.parent.mkdir(parents=True, exist_ok=True)
        copyfile(sender.__file__, installed)
        roots=[{'name':'目录','source_id':'DEMO_root1','size':0,'is_dir':True}];dirs=['目录'];files=[{'file':'目录/课程.txt','bytes':17}]
        identity={'article_id':'900001','site_id':'wangzjk.com','resource_version_id':'rv_'+('c'*64),
                  'source_id':'src_'+('a'*64),'source_revision':'sr_'+digest([roots,dirs,files]),'article_revision':'arv_'+('f'*64)}
        manifest={**identity,'schema_version':1,'record_type':'range_manifest','recursive_evidence':'normal_ui_exact_directory_listing',
                  'roots':roots,'directories':dirs,'files':files,'root_count':1,'scope':'recursive','complete_recursive':True,
                  'share_sha256':'b'*64,'destination':'/apps/教育分析学习/wangzjk.com/99_综合与待分类'}
        item={**identity,'range_manifest_ref':self.store(sender.RANGES+'fixture-range.json',manifest),
              'queue_item_id':'demo-item','item_rank':1,'transfer_task_id':'demo-transfer'}
        if article_change:item['article_revision']='arv_'+('2'*64)
        order={'batch_id':'fixture-stable-batch','order_revision':revision,'order_mode':'strict','batch_rank':5,'global_order_locked':True,
               'selection_sha256':selection_sha256([item]),'ordered_items_sha256':ordered_items_sha256([item])}
        f=self.store(sender.DECISIONS+'fixture-scope.json',{'schema_version':1,'record_type':'frozen_transfer_selection','state':'frozen',**order,'items':[item]})
        at=self.clock.isoformat();d=self.store(sender.DECISIONS+'fixture-user-input.json',{'schema_version':1,'record_type':'user_confirmation',
             'producer':'codex-control','state':'confirmed','execution_allowed':True,'confirmation_actor':'user',
             'authorized_task_id':'fixture-task','operation':'one_bounded_normal_baidu_ui_transfer_batch','revision':revision,
             'confirmed_at':at,'confirmation_seq':1,'user_message_reference':'isolated synthetic fixture no user decision',
             'frozen_selection_ref':f,**order})
        return self.store(sender.TASKS+'fixture-task.json',{'schema_version':1,'task_id':'fixture-task','producer':'codex-control',
             'record_type':'control_task','plan_version':'V4','state':'ready','target_session_id':LEGACY_TEST_SESSION,
             'authorization_ref':d,'inputs':{'frozen_selection_ref':f}})

    def test_wire_bytes_accepted_by_installed_receiver(self):
        task=self.fixture();p,a,ref,_=sender.build_artifacts(task,root=self.root,clock=self.clock)
        self.assertEqual(ref['path'],sender.PLANS+p['batch_id']+'.json');self.assertEqual(p['record_id'],p['batch_id']);self.assertEqual(p['event_id'],a['record_id']);self.assertEqual(a['event_id'],a['record_id']);self.assertEqual((a['batch_rank'],a['global_order_locked']),(5,True));self.assertNotEqual(p['record_id'],a['record_id']);self.assertEqual(sender.build_artifacts(task,root=self.root,clock=self.clock)[:3],(p,a,ref))
        self.assertEqual(self.store(ref['path'],p),ref)
        self.assertEqual(self.store(p['authorization_ref']['path'],a),p['authorization_ref'])
        receiver.validate_plan(p);receiver.check_confirmation(self.root,p);self.assertEqual(receiver.load_range(self.root,p['items'][0],require_dsh=True)[0],'recursive')
        self.assertEqual(sender.load_for_execution(task,ref,root=self.root,clock=self.clock)[0],p)
        different={**a,'batch_rank':6};changed={**p,'authorization_ref':sender.reference(p['authorization_ref']['path'],different)}
        self.assertFalse(receipt_binds(changed,sender.bytes_for(different)))

    def test_later_order_revision_holds_without_rewrite(self):
        initial=self.fixture();p,a,ref,_=sender.build_artifacts(initial,root=self.root,clock=self.clock)
        self.store(ref['path'],p);self.store(p['authorization_ref']['path'],a)
        later=self.fixture(2)
        with self.assertRaisesRegex(ValueError,'BATCH_ORDER_REVISION_NOT_ENABLED_NO_REPLAY'):sender.build_artifacts(later,root=self.root,clock=self.clock)
        self.assertEqual((self.root/ref['path']).read_bytes(),sender.bytes_for(p))
        self.assertEqual((self.root/p['authorization_ref']['path']).read_bytes(),sender.bytes_for(a))

    def test_no_ranked_item_with_different_article_version(self):
        with self.assertRaisesRegex(ValueError,'FROZEN_ARTICLE_REVISION_MISMATCH'):sender.build_artifacts(self.fixture(article_change=True),root=self.root,clock=self.clock)

    def test_dedicated_route_keeps_one_bound_task_and_rejects_changed_receipt(self):
        old = self.fixture()
        self.store(sender.EXECUTOR_ROUTE, {'mode':'paused','schema_version':1,'revision':1})
        with self.assertRaisesRegex(ValueError, 'FORMAL_EXECUTOR_PAUSED'):
            sender.build_artifacts(old, root=self.root, clock=self.clock)
        session = 'session-00000000-0000-0000-0000-000000000111'
        intake = {'version_id':'legacy', 'root':(self.root/'intake').as_posix()}
        task,_ = sender.pin(old,sender.TASKS,root=self.root)
        task['target_session_id'] = session
        task['inputs']['intake_binding'] = intake
        dedicated = self.store(old['path'], task)
        binding = self.store(sender.DEDICATED_BINDING, {'purpose':'read_only_preflight',
                             'project_path':self.root.as_posix(),'session_id':session})
        receipt = self.store('_exchange/dsh/receipts/fixture-readback.json',
                             {'session_id':session,'producer':'dsh','execution_allowed':False})
        tabs = {'browserSession':'fixture','siteTab':'site','panTab':'share','accountTab':'account'}
        route = {'mode':'dedicated','schema_version':1,'revision':2,'task_ref':dedicated,'session_id':session,
                 'desktop_binding_ref':binding,'readback_ref':receipt,'browser_binding':tabs,'intake_binding':intake}
        self.store(sender.EXECUTOR_ROUTE,route)
        self.assertEqual(sender.execution_target(dedicated,self.root),(session,tabs))
        sender.build_artifacts(dedicated, root=self.root, clock=self.clock)
        with self.assertRaisesRegex(ValueError, 'DEDICATED_EXECUTOR_ONLY_FOR_BOUND_TASK'):
            sender.execution_target(old,self.root)
        self.store(receipt['path'], {'modified':True})
        with self.assertRaisesRegex(ValueError, 'REFERENCE_BYTES_CHANGED'):
            sender.build_artifacts(dedicated, root=self.root, clock=self.clock)

    def test_cutover_revision_conflict_and_recovery_keep_native_queue_paused(self):
        queue = sender.CrawlQueue(self.root/'state')
        queue.set_phase('paused','isolated fixture ignores cloud operations')
        policy = SimpleNamespace(BRANCH=self.root,CrawlQueue=sender.CrawlQueue,EXECUTOR_ROUTE=sender.EXECUTOR_ROUTE,
                                 execution_route=lambda:sender.execution_route(self.root))
        lock = self.root/'dispatches/.active-dispatch.json'
        ready = {'read_only_ready':True}
        with patch.multiple(desktop,PROJECT=self.root,DISPATCH_LOCK=lock), \
                patch.object(desktop,'transfer_policy',return_value=policy), \
                patch.object(desktop,'legacy_preflight',return_value={
                    'state':'offline_verified','read_only_ready':False,'routing_can_suspend':True}) as legacy_status, \
                patch.object(desktop,'desktop_preflight',return_value={'session':ready}):
            with queue.lease('fixture-lock'):
                with self.assertRaisesRegex(ValueError, 'lease exists'):
                    desktop.change_route('suspend',0)
            self.assertFalse(lock.exists())
            self.assertEqual(desktop.change_route('suspend',0)['mode'],'paused')
            with self.assertRaisesRegex(ValueError, '执行归属已变化'):
                desktop.change_route('restore-legacy',0)
            with self.assertRaisesRegex(ValueError, '双端会话尚未核实空闲'):
                desktop.change_route('restore-legacy',1)
            legacy_status.return_value=ready
            self.assertEqual(desktop.change_route('restore-legacy',1)['mode'],'legacy')
        self.assertEqual(queue.status()['control_phase'],'paused')
        self.assertFalse(lock.exists())

    def test_legacy_offline_branch_requires_refusal_and_a_closed_schedule_chain(self):
        discovery = {'pid': 12345}
        policy = SimpleNamespace(legacy_control_binding=lambda _: LEGACY_TEST_BINDING)
        with patch.object(desktop, 'read_json', return_value=discovery), \
                patch.object(desktop, 'legacy_offline_preflight', return_value=True) as offline, \
                patch.object(desktop, 'bridge_probe', side_effect=TimeoutError) as probe:
            self.assertEqual(desktop.legacy_preflight(policy)['state'], 'unavailable')
            offline.assert_not_called()
            probe.side_effect=ConnectionRefusedError
            self.assertTrue(desktop.legacy_preflight(policy)['routing_can_suspend'])
            offline.assert_called_once_with(discovery, LEGACY_TEST_SESSION)

        prior_path, completed_path = 'receipts/first.json', 'receipts/followup.json'
        side_effects = {'baidu_pan_actions': 0, 'source_or_business_writes': 0, 'discovery_runs_or_writes': 0}
        prior = {'state': 'blocked', 'side_effects': side_effects}
        followup = {'state': 'completed', 'authorization_verified': True, 'unresolved': [], 'side_effects': side_effects,
                    'predecessor_receipt': {'path': prior_path, 'sha256': 'a' * 64},
                    'schedule': {'paused_readback_verified': True, 'after': {'status': 'paused'},
                                 'possible_in_flight_delivery': False, 'before_delivery_has_completed_checkpoint': True},
                    'discovery_checkpoint': {'unchanged': True}, 'protected_state': {'all_six_sha256_unchanged': True}}
        records = {prior_path: (prior, 'a' * 64), completed_path: (followup, 'b' * 64)}
        self.assertTrue(desktop.legacy_schedule_closed(records))
        followup['schedule']['possible_in_flight_delivery'] = True
        self.assertFalse(desktop.legacy_schedule_closed(records))
        followup['schedule']['possible_in_flight_delivery'] = False
        self.assertFalse(desktop.legacy_schedule_closed({**records, 'receipts/unknown.json': ({}, 'c' * 64)}))

    def test_intake_binding_reads_real_directory_and_rejects_task_path_drift(self):
        directory = self.root/'分析目标下载地址'
        directory.mkdir()
        binding = {'version_id':'legacy', 'root':directory.as_posix()}
        with patch.object(desktop,'PROJECT',self.root):
            self.assertEqual(desktop.intake_binding(),binding)
            self.assertEqual(desktop.intake_binding(binding),binding)
            guessed = {**binding, 'root':(self.root/'other').as_posix()}
            with self.assertRaisesRegex(ValueError, '固定收件位置'):
                desktop.intake_binding(guessed)

    def test_portable_readback_keeps_exact_attempt_and_receipt_after_copy(self):
        original = self.root / 'original'
        moved = self.root / '迁移 验证'
        original.mkdir()
        moved.mkdir()
        session = 'session-00000000-0000-0000-0000-000000000222'
        with patch.multiple(desktop, PROJECT=original):
            task = desktop.new_readback_task('dedicated_local_readback')
        location = Path(task['task_path'])
        task_id = task['task_id']
        raw = (original / location).read_bytes()
        (moved / location).parent.mkdir(parents=True)
        (moved / location).write_bytes(raw)
        attempt_path = moved / 'dispatches' / f'{task_id}.attempt.json'
        attempt_path.parent.mkdir()
        attempt_path.write_bytes(sender.bytes_for({'taskId': task_id, 'sessionId': session, 'sha256': sha256(raw).hexdigest(),
                                                  'kind': 'dedicated_local_readback'}))
        receipt_path = moved / '_exchange/dsh/receipts' / f'{task_id}.json'
        receipt_path.parent.mkdir(parents=True)
        receipt = {'task_id': task_id, 'task_sha256': sha256(raw).hexdigest(), 'session_id': session,
                   'producer': 'dsh', 'record_type': 'dsh_receipt', 'plan_version': 'V4',
                   'schema_version': 1, 'execution_allowed': False}
        receipt_path.write_bytes(sender.bytes_for(receipt))
        with patch.multiple(desktop, PROJECT=moved, DISPATCH_LOCK=attempt_path.parent / '.active-dispatch.json'):
            self.assertEqual(desktop.preflight_task(task_id)['receipt'], 'task_identity_matched')
            receipt_path.write_bytes(sender.bytes_for({**receipt, 'task_sha256': '0' * 64}))
            self.assertEqual(desktop.preflight_task(task_id)['receipt'], 'unmatched')
        self.assertEqual((moved / location).read_bytes(), raw)

    def test_rebind_validates_current_session_and_persists_root_relative_binding(self):
        app = self.root / '.runtime/dsh-worldanalysis'
        app.mkdir(parents=True)
        discovery = app / 'mcp-bridge.json'
        discovery.write_text('{}', encoding='utf-8')
        lock = self.root / 'dispatches/.active-dispatch.json'
        binding_path = app / 'desktop-session-readback.json'
        workspace = '00000000-0000-0000-0000-000000000331'
        session = 'session-00000000-0000-0000-0000-000000000333'
        state = {'running': False, 'pendingInput': [], 'queue': [], 'cursor': 2}
        row = {'sessionId': session, 'workspaceId': workspace, 'workspacePath': str(self.root), 'cwd': str(self.root),
               'live': True, 'interactionMode': 'ui', 'state': state, 'pendingInteractions': [], 'turnSettled': True,
               'projections': {'title': '测试接收端', 'workingDirectory': str(self.root), 'plan': {'active': False},
                               'permissions': {'preset': 'danger-full-access', 'approval': 'never'}}}
        with patch.multiple(desktop, PROJECT=self.root, ROOT=app, DISPATCH_LOCK=lock,
                            DESKTOP_READBACK_BINDING=binding_path, DESKTOP_DISCOVERY=discovery), \
                patch.object(desktop, 'bridge_probe', return_value={'session': row}):
            binding = desktop.rebind_desktop(session)
            self.assertEqual((binding['schema_version'], binding['project_path']), (2, '.'))
            self.assertEqual(desktop.read_desktop_binding()['session_id'], session)
            readback = desktop.new_readback_task('dedicated_local_readback')
            readback_id = readback['task_id']
            attempt_path = lock.parent / f'{readback_id}.attempt.json'
            attempt = {'taskId': readback_id, 'sessionId': session, 'kind': 'dedicated_local_readback',
                       'sha256': sha256((self.root / readback['task_path']).read_bytes()).hexdigest()}
            self.store(attempt_path.relative_to(self.root).as_posix(), attempt)
            next_session = 'session-00000000-0000-0000-0000-000000000334'
            row['sessionId'] = next_session
            replacement = desktop.rebind_desktop(next_session)
            self.assertEqual(replacement['unresolved_readbacks'], [readback_id])
            self.assertEqual(desktop.read_desktop_binding()['session_id'], next_session)
            self.assertEqual(json.loads(attempt_path.read_bytes()), attempt)
            self.assertEqual(desktop.preflight_task(readback_id)['dispatch_session_id'], session)
            self.store('dispatches/formal-task.attempt.json', {'taskId': 'formal-task',
                       'sessionId': next_session, 'kind': 'confirmed_transfer'})
            row['sessionId'] = session
            with self.assertRaisesRegex(ValueError, '仍有无回执任务'):
                desktop.rebind_desktop(session)
            self.assertEqual(desktop.read_desktop_binding()['session_id'], next_session)
            row['sessionId'] = next_session
            row['workspacePath'] = str(self.root / 'another')
            with self.assertRaisesRegex(ValueError, '空闲专用接收端'):
                desktop.rebind_desktop(next_session)
        self.assertFalse(lock.exists())

    def test_enable_requires_fresh_readback_and_rolls_back_to_paused(self):
        queue = sender.CrawlQueue(self.root/'state')
        queue.set_phase('paused','isolated fixture')
        self.store(sender.EXECUTOR_ROUTE, {'mode':'paused','schema_version':1,'revision':1})
        self.store('state/capacity-policy.json', {'minimum_free_bytes':sender.FLOOR})
        session = 'session-00000000-0000-0000-0000-000000000222'
        dedicated_binding = self.store(sender.DEDICATED_BINDING, {
            'schema_version':1,'purpose':'read_only_preflight','project_path':self.root.as_posix(),
            'session_id':session,'workspace_id':'00000000-0000-0000-0000-000000000331','title':'隔离测试'})
        task_ref = self.fixture()
        task,_ = sender.pin(task_ref,sender.TASKS,root=self.root)
        directory = self.root/'分析目标下载地址'
        directory.mkdir()
        task['target_session_id'] = session
        task['inputs']['intake_binding'] = {'version_id':'legacy','root':directory.as_posix()}
        self.store(task_ref['path'],task)
        receipt_path = '_exchange/dsh/receipts/fixture-check.json'
        check_ref = self.store(sender.TASKS+'fixture-check.json', {
            'task_id':'fixture-check','record_type':'control_task','plan_version':'V4','producer':'codex-control',
            'schema_version':1,'state':'ready',
            'receipt_path':(self.root/receipt_path).as_posix(),'target_session_id':session,
            'inputs':{'kind':'dedicated_transfer_readback'}})
        result = {'evidence_class':'normal_dsh_browser_readback','cloud_submissions':0,'account_matches':True,
                  'target':sender.TARGET,'target_readback_verified':True,'observed_at':self.clock.isoformat(),
                  'browser_binding':{'browserSession':'isolated','siteTab':'site','panTab':'share','accountTab':'account'},
                  'capacity':{'allow':True,'observed_at':self.clock.isoformat(), 'remaining_bytes':sender.FLOOR+1000,
                              'minimum_free_bytes':sender.FLOOR}}
        receipt = {'producer':'dsh','record_type':'dsh_receipt','task_id':'fixture-check','session_id':session,
                   'schema_version':1,'plan_version':'V4','cwd':self.root.as_posix(),
                   'task_sha256':check_ref['sha256'],'state':'ready_for_review','execution_allowed':False,
                   'result':{'dedicated_transfer_readback':result}}
        policy = SimpleNamespace(BRANCH=self.root,CrawlQueue=sender.CrawlQueue,EXECUTOR_ROUTE=sender.EXECUTOR_ROUTE,
                                 DEDICATED_BINDING=sender.DEDICATED_BINDING,TASKS=sender.TASKS,TARGET=sender.TARGET,
                                 fresh=sender.fresh,revalidate_capacity=sender.revalidate_capacity,
                                 execution_route=lambda:sender.execution_route(self.root),
                                 pin=lambda *args:sender.pin(*args,root=self.root),
                                 build_artifacts=lambda *args,**kw:sender.build_artifacts(*args,root=self.root,**kw))
        installed = self.root / '_ingest/wangzjk-to-pan/v4-confirmed.py'
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_text('# fixture marker\n', encoding='utf-8')
        live_desktop = {'session':{'read_only_ready':True}}
        with patch.multiple(desktop,PROJECT=self.root,DISPATCH_LOCK=self.root/'dispatches/.active-dispatch.json',
                            DESKTOP_READBACK_BINDING=self.root/dedicated_binding['path']), \
                patch.object(desktop,'transfer_policy',return_value=policy), \
                patch.object(desktop,'desktop_preflight',return_value=live_desktop):
            self.store(receipt_path,{**receipt,'task_sha256':'0'*64})
            with self.assertRaisesRegex(ValueError, '缺少专用会话'):
                desktop.change_route('enable',1,'fixture-task','fixture-check')
            self.assertEqual(sender.execution_route(self.root)['mode'],'paused')
            self.store(receipt_path,receipt)
            self.assertEqual(desktop.change_route('enable',1,'fixture-task','fixture-check')['mode'],'dedicated')
            admitted = desktop.formal_route_status(live_desktop, 'fixture-task')
            self.assertEqual(admitted['execution_gate'], 'ready_for_bound_task')
            self.assertTrue(admitted['claim_enabled'])
            self.assertFalse(admitted['download_enabled'])
            self.assertFalse(desktop.formal_route_status(live_desktop, 'other-task')['claim_enabled'])
            self.assertEqual(desktop.change_route('rollback',2)['mode'],'paused')
        self.assertEqual(queue.status()['control_phase'],'paused')

    def test_enable_rejects_another_readback_of_the_same_web_request(self):
        queue = sender.CrawlQueue(self.root / 'state')
        queue.set_phase('paused', 'isolated fixture')
        paused = {'mode': 'paused', 'schema_version': 1, 'revision': 1}
        self.store(sender.EXECUTOR_ROUTE, paused)
        request_ref = {'path': sender.TRANSFER_REQUESTS + 'fixture-web.json', 'sha256': 'a' * 64}
        approved = {'path': sender.RECEIPTS + 'fixture-scope.json', 'sha256': 'b' * 64}
        frozen_target = '/apps/核对夹/原申请接收目录'
        task = {'inputs': {'transfer_request_ref': request_ref, 'scope_receipt_ref': approved,
                           'receive_target': frozen_target}}
        readback_task = {'inputs': {'transfer_request_ref': request_ref}}
        policy = SimpleNamespace(BRANCH=self.root, CrawlQueue=sender.CrawlQueue, TASKS=sender.TASKS,
                                 execution_route=lambda: sender.execution_route(self.root),
                                 receive_target=lambda _: sender.TARGET)
        binding = {'session_id': 'session-00000000-0000-0000-0000-000000000222'}
        with patch.multiple(desktop, PROJECT=self.root, DISPATCH_LOCK=self.root / 'dispatches/.active.json'), \
                patch.object(desktop, 'transfer_policy', return_value=policy), \
                patch.object(desktop, 'read_desktop_binding', return_value=binding), \
                patch.object(desktop, 'task_file', side_effect=lambda task_id, _: (
                    None, None, task if task_id == 'fixture-transfer' else readback_task)), \
                patch.object(desktop, 'verified_readback') as readback:
            for wrong in ({**approved, 'path': sender.RECEIPTS + 'fixture-successor.json'},
                          {**approved, 'sha256': 'c' * 64}):
                with self.subTest(wrong=wrong):
                    readback.return_value = wrong, {}
                    with self.assertRaisesRegex(ValueError, '与正式任务锁定的回执不一致'):
                        desktop.change_route('enable', 1, 'fixture-transfer', 'fixture-live-scope')
                    readback.assert_called_with('fixture-live-scope', policy, binding, expected_target=frozen_target)
                    self.assertEqual(sender.execution_route(self.root), paused)

    def test_partial_scope_is_opt_in_and_requires_actual_matching_readback(self):
        self._exercise_ranked_scope()

    def test_project_folder_approval_binds_a_whole_folder_budget_without_child_evidence(self):
        self._exercise_ranked_scope(project_folder=True)

    def test_current_account_can_set_aside_only_the_exact_historical_stop(self):
        request_id = 'transfer-' + 'a' * 40
        request_ref = {'path': sender.TRANSFER_REQUESTS + request_id + '.json', 'sha256': 'a' * 64}
        account_ref = {'path': sender.DECISIONS + request_id + '-current-account.json', 'sha256': 'b' * 64}
        scope_id = request_id + '-scope-' + 'b' * 24
        scope_ref = {'path': sender.TASKS + scope_id + '.json', 'sha256': 'c' * 64}
        receipt_ref = {'path': sender.RECEIPTS + scope_id + '.json', 'sha256': 'd' * 64}
        previous_ref = {'path': sender.RECEIPTS + request_id + '-scope.json', 'sha256': 'e' * 64}
        target, at, session = '/fixture/destination', self.clock.isoformat(), 'registered-fixture'
        old = {'scope': 'platform:baidu', 'resolved': False, 'reason': 'archived verification'}
        view = {'blocks': [old], 'invalid': [], 'control_phase': 'paused'}
        item = {'article_id': '900001', 'resource_version_id': 'fixture-version', 'site_id': 'fixture-site',
                'article_revision': 'fixture-revision', 'item_rank': 1}
        size = {'kind': 'upper_bound_bytes', 'bytes': 17}
        fact = {'destination': target, 'roots': [{'source_id': 'fixture-root'}], 'acquisition_scope': 'project_folder',
                'source_sha256': 'f' * 64, 'size_evidence': size, 'bytes': 17}
        browser = {'browserSession': 'browser', 'accountTab': 'official-account', 'panTab': 'official-share'}
        proof = {'current_account_ref': account_ref, 'target': target, 'observed_at': at, 'browser_binding': browser,
                 'account_matches': True, 'target_readback_verified': True, 'current_official_challenge_visible': False,
                 'target_occupancy': {'direct_layer_only': True, 'complete': True, 'terminal_proven': True, 'same_name_occupancy': False},
                 'capacity': {'allow': True, 'remaining_bytes': sender.FLOOR + 18,
                              'minimum_free_bytes': sender.FLOOR, 'observed_at': at}}

        def receipt(task_id, observation):
            return {'task_id': task_id, 'session_id': session, 'result': {'dedicated_transfer_readback': observation}}

        records = {request_ref['path']: {'record_id': request_id, 'items': [item]},
                   account_ref['path']: {'schema_version': 1, 'record_type': 'user_current_dsh_account', 'producer': 'codex-control',
                       'record_id': request_id + '-current-account', 'confirmation_actor': 'user',
                       'confirmation_channel': 'codex_direct_user_choice', 'execution_allowed': False,
                       'request_ref': request_ref, 'origin': 'https://pan.baidu.com', 'target': target,
                       'user_message_reference': 'call_' + 'a' * 32, 'official_receipt_ref': previous_ref,
                       'desktop_session_id': session, 'account_tab': browser['accountTab'],
                       'browser_session': browser['browserSession'], 'confirmed_at': at},
                   receipt_ref['path']: receipt(scope_id, proof),
                   previous_ref['path']: receipt(request_id + '-scope', {'account_logged_in': True, 'cloud_submissions': 0,
                       'transfer_request_ref': request_ref, 'target': target, 'target_readback_verified': True,
                       'observed_at': at, 'browser_binding': browser}),
                   sender.HISTORICAL_BAIDU_CHECKPOINT['path']: {'current_work_item': '165905', 'no_claim_for_share': True,
                       'no_scope_change_or_cloud_write': True, 'existing_persisted_platform_gate': [old]}}
        selected = {'project_folder_visible': True, 'source_root_id': 'fixture-root',
                    'browser_tab_id': 'official-share', 'size_evidence': size}
        from transfer_requests import current_account_selection

        with patch.object(sender, 'pin', side_effect=lambda ref, *_: (records[ref['path']], b'')), \
                patch.object(sender, 'capacity_readback', return_value=(selected, self.clock)), \
                patch('transfer_requests.current_scope', return_value=(scope_id, {'inputs': {
                    'item_rank': 1, 'current_account_ref': account_ref}}, scope_ref)), \
                patch('transfer_requests.current_account_selection', autospec=current_account_selection,
                      return_value={'browserSession': browser['browserSession']}):
            def verify(current_view):
                return sender.historical_hold_for_scope(current_view, request_ref=request_ref, scope_ref=scope_ref,
                            receipt_ref=receipt_ref, account_ref=account_ref, item=item, fact=fact, root=self.root)

            permit = verify(view)
            self.assertTrue(sender.scoped_historical_block(old, permit))
            self.assertEqual(sender.item_block_scopes(view, [item], [fact], permit), set())
            self.assertEqual(view['blocks'], [old])
            changed = {**old, 'reason': 'new actual challenge'}
            with self.assertRaisesRegex(ValueError, 'CURRENT_ACTUAL_PLATFORM_HOLD_UNCHANGED'):
                verify({**view, 'blocks': [changed]})
            self.assertEqual(sender.item_block_scopes({**view, 'invalid': [{'scope': 'platform:baidu'}]},
                                                 [item], [fact], permit), {'platform:baidu'})
            self.assertEqual(sender.item_block_scopes({**view, 'blocks': [old, {'scope': 'share:fixture', 'resolved': False}]},
                                                 [item], [fact], permit), {'share:fixture'})
            with self.assertRaisesRegex(ValueError, 'CURRENT_ACCOUNT_SCOPE_CHANGED'):
                sender.item_block_scopes(view, [{**item, 'article_id': '900002'}], [fact], permit)
            for field in ('account_matches', 'current_official_challenge_visible'):
                with self.subTest(field=field), patch.dict(proof, {field: not proof[field]}):
                    with self.assertRaisesRegex(ValueError, 'CURRENT_OFFICIAL_READBACK_INCOMPLETE'):
                        verify(view)

    def test_project_folder_execution_uses_the_frozen_budget_with_a_smaller_readback(self):
        at = self.clock.isoformat()
        roots = [{'name': '目录', 'source_id': 'fixture-root', 'is_dir': True, 'size': 0}]
        share = 'https://pan.baidu.com/s/1WorldanalysisCutoverExample1'
        destination = '/fixture/destination'
        source_revision = 'sr_' + digest(['project_folder', roots])
        entry = {'article': {'article_id': '900001'}, 'share_url': share,
                 'confirmed_item': {'source_revision': source_revision, 'range_manifest_ref': {'sha256': 'a' * 64}},
                 'range': {'destination': destination, 'roots': roots, 'acquisition_scope': 'project_folder',
                           'bytes': 17, 'size_evidence': {'kind': 'upper_bound_bytes', 'bytes': 17}}}
        evidence = {'scope': 'selected_roots_only', 'acquisition_scope': 'project_folder', 'whole_share': True,
                    'evidence_class': 'normal_ui_official_folder_size', 'source_root_id': 'fixture-root',
                    'range_manifest_sha256': 'a' * 64, 'source_revision': source_revision, 'observed_at': at}
        claim = {'article_id': '900001', 'selected_destination': destination, 'declared_count': 1,
                 'source': {'share_url': share, 'roots': roots, 'observed_at': at},
                 'v4_capacity': {'allow': True, 'observed_at': at, 'remaining_bytes': sender.FLOOR + 18,
                                 'minimum_free_bytes': sender.FLOOR}}

        def check(kind, size, **changes):
            sender.exact_claim_input(entry, {**claim, 'v4_project_folder': {
                **evidence, 'size_kind': kind, 'size_bytes': size, **changes}})

        check('exact_bytes', 9)
        check('upper_bound_bytes', 15)
        for kind, size in [('exact_bytes', 18), ('upper_bound_bytes', 0), ('upper_bound_bytes', False)]:
            with self.subTest(kind=kind, size=size), self.assertRaisesRegex(ValueError, 'CAPACITY_OR_ROOT_CHANGED'):
                check(kind, size)
        with self.assertRaisesRegex(ValueError, 'CAPACITY_OR_ROOT_CHANGED'):
            check('exact_bytes', 9, observed_at=(self.clock - timedelta(seconds=121)).isoformat())

        claim['v4_capacity']['remaining_bytes'] = sender.FLOOR + 17
        with self.assertRaisesRegex(ValueError, 'LIVE_EXACT_PACKAGE_CAPACITY_RESERVE'):
            check('exact_bytes', 9)
        claim['v4_capacity']['remaining_bytes'] = sender.FLOOR + 18
        basis_ref = {'path': sender.RANGES + '900001-capacity-fixture.json', 'sha256': 'b' * 64}
        entry['range']['size_evidence'].update(evidence_class=sender.ESTIMATE_EVIDENCE, basis_ref=basis_ref)
        check('upper_bound_bytes', 17, evidence_class=sender.ESTIMATE_EVIDENCE, basis_ref=basis_ref)
        with self.assertRaisesRegex(ValueError, 'CAPACITY_OR_ROOT_CHANGED'):
            check('upper_bound_bytes', 17, evidence_class=sender.ESTIMATE_EVIDENCE, basis_ref={**basis_ref, 'sha256': 'c' * 64})
        self.assertEqual(sender.displayed_size_upper('417B'), 417)
        self.assertEqual(sender.displayed_size_upper('22.8M'), 24_012_391)
        entry['range']['size_evidence']['kind'] = 'exact_bytes'
        check('exact_bytes', 17)
        for kind, size in [('exact_bytes', 16), ('upper_bound_bytes', 17)]:
            with self.subTest(kind=kind, size=size), self.assertRaisesRegex(ValueError, 'CAPACITY_OR_ROOT_CHANGED'):
                check(kind, size)

    def _exercise_ranked_scope(self, *, project_folder=False):
        import transfer_requests as protocol

        request_id = 'transfer-' + 'a' * 40
        initial_id = request_id + '-scope'
        share = 'https://pan.baidu.com/s/1WorldanalysisCutoverExample1'
        session = 'session-00000000-0000-0000-0000-000000000222'
        at = self.clock.isoformat()
        prior = (self.clock - timedelta(seconds=5)).isoformat()
        target = sender.TARGET
        source_id = 'src_' + sender.source_key(share)
        self.fixture()
        manifest_path = sender.RANGES + 'fixture-range.json'
        manifest = {**json.loads((self.root / manifest_path).read_bytes()), 'source_id': source_id,
                    'destination': target, 'share_sha256': sha256(share.encode()).hexdigest()}
        scope_options = {'acquisition_scope': 'project_folder'} if project_folder else {}
        if project_folder:
            manifest.pop('recursive_evidence')
            manifest.pop('directories')
            manifest.pop('complete_recursive')
            manifest.update(**scope_options, scope='selected_roots_only', files=[],
                            source_revision='sr_' + digest(['project_folder', manifest['roots']]),
                            size_evidence={'kind': 'upper_bound_bytes', 'bytes': 17,
                                           'evidence_class': 'normal_ui_official_folder_size', 'observed_at': at})
        manifest_ref = self.store(manifest_path, manifest)
        item = {**{key: manifest[key] for key in protocol.IDENTITY}, 'item_rank': 1,
                'source_id': None, 'source_revision': None, 'queue_item_id': 'fixture-first'}
        other = {**item, 'article_id': '900002', 'resource_version_id': 'rv_' + 'd' * 64, 'item_rank': 2,
                 'queue_item_id': 'fixture-second'}
        review = {'event_id': 'fixture-review', 'selection_sha256': 'd' * 64}
        request = {**protocol.base_record('transfer_request', request_id, 'await_dsh_scope', prior),
                   'items': [item, other], 'order_mode': 'strict', 'receive_target': target,
                   'review_id': review['event_id'], 'selection_sha256': review['selection_sha256'],
                   'draft_revision': 1, 'snapshot_id': 'c' * 64}
        request_ref = protocol.publish_record(self.root, protocol.REQUESTS, request_id, request)
        initial = protocol.task_record(initial_id, prior, {'kind': 'dedicated_transfer_readback',
                                                            'transfer_request_ref': request_ref})
        initial_ref = protocol.publish_record(self.root, protocol.TASKS, initial_id, initial)

        def accept_scope(task_id, task_ref, *, received_at=prior):
            dispatch = {'taskId': task_id, 'sha256': task_ref['sha256'], 'sessionId': session,
                        'kind': 'dedicated_transfer_readback', 'at': prior}
            self.store(f'{protocol.DISPATCHES}{task_id}.attempt.json', dispatch)
            return self.store(f'{protocol.DISPATCHES}{task_id}.accepted.json',
                              {**dispatch, 'accepted': True, 'at': received_at})

        accept_scope(initial_id, initial_ref)
        initial_receipt = {'record_type': 'dsh_receipt', 'producer': 'dsh', 'task_id': initial_id,
                           'session_id': session, 'execution_allowed': False, 'state': 'needs_followup',
                           'task_sha256': initial_ref['sha256'], 'result': {'dedicated_transfer_readback': {
                               'transfer_request_ref': request_ref, 'observed_at': prior, 'cloud_submissions': 0}}}
        protocol.publish_record(self.root, protocol.RECEIPTS, initial_id, initial_receipt)
        successor = protocol.publish_scope_successor(self.root, request_id, initial_id, item_rank=1)
        _, task_ref = protocol.read_record(self.root, protocol.TASKS, successor)
        accepted = accept_scope(successor, task_ref)
        if project_folder:
            old_result = {'transfer_request_ref': request_ref, 'observed_at': prior, 'cloud_submissions': 0,
                          'item_results': [{**item, 'status': 'share_readable_exact_bytes_unavailable',
                                            'share_file_list_visible': True, 'ordinary_access_code_succeeded_by_readback': True}]}
            protocol.publish_record(self.root, protocol.RECEIPTS, successor, {**initial_receipt, 'task_id': successor,
                                    'task_sha256': task_ref['sha256'], 'result': {'dedicated_transfer_readback': old_result}})
            successor = protocol.publish_scope_successor(self.root, request_id, successor, project_folder=True)
            _, task_ref = protocol.read_record(self.root, protocol.TASKS, successor)
            accepted = accept_scope(successor, task_ref)
        proof = {'evidence_class': 'normal_dsh_browser_readback', 'cloud_submissions': 0, 'account_matches': True,
                 'transfer_request_ref': request_ref, 'target': target, 'target_readback_verified': True,
                 'observed_at': at, 'browser_binding': {'browserSession': 'isolated', 'siteTab': 'source',
                                                       'panTab': 'share', 'accountTab': 'account'},
                 'range_manifests': [manifest_ref], 'item_results': [
                     {'item_rank': 1, 'article_id': item['article_id'], 'resource_version_id': item['resource_version_id'],
                      'observed_at': at, 'share_file_list_visible': True, 'security_verification_visible': False,
                      'browser_tab_id': 'share', 'canonical_share_sha256': manifest['share_sha256'],
                      'root_count': 1, 'recursive_file_count': 1, 'total_bytes': 17}],
                 'capacity': {'allow': True, 'observed_at': at, 'remaining_bytes': sender.FLOOR + 100,
                              'minimum_free_bytes': sender.FLOOR}}
        if project_folder:
            proof.update(scope_options)
            observation = proof['item_results'][0]
            for key in ('recursive_file_count', 'total_bytes', 'share_file_list_visible'):
                observation.pop(key)
            observation.update(project_folder_visible=True, source_root_id=manifest['roots'][0]['source_id'],
                               size_evidence=manifest['size_evidence'])
        receipt = {**initial_receipt, 'schema_version': 1, 'plan_version': 'V4', 'cwd': self.root.as_posix(),
                   'task_id': successor, 'task_sha256': task_ref['sha256']}

        def write_receipt(scope_proof):
            return self.store(protocol.RECEIPTS + successor + '.json',
                              {**receipt, 'result': {'dedicated_transfer_readback': scope_proof}})

        self.store('state/capacity-policy.json', {'minimum_free_bytes': sender.FLOOR})
        version = {**item, 'sources': [item]}
        article = {'url': f"{sender.ORIGIN}/{item['article_id']}.html", 'access_state': 'public',
                   'shares': [{'url': share, 'code': None}]}
        library = SimpleNamespace(by_id={item['resource_version_id']: version, other['resource_version_id']: other},
                                  share_locations={},
                                  adapters={sender.SITE: SimpleNamespace(articles={item['article_id']: article})})
        policy = SimpleNamespace(BRANCH=self.root, TASKS=sender.TASKS, TARGET=target, SITE=sender.SITE,
                                 pin=lambda *args, root=self.root: sender.pin(*args, root=root), fresh=sender.fresh,
                                 revalidate_capacity=sender.revalidate_capacity, range_facts=sender.range_facts,
                                 source_key=sender.source_key, current_article=sender.current_article,
                                 receive_target=lambda _: target, review_selection=lambda *args, **kwargs: None)
        binding = {'session_id': session}
        receipt_ref = write_receipt(proof)
        with patch.multiple(desktop, PROJECT=self.root,
                            DISPATCH_LOCK=self.root / protocol.DISPATCHES / '.active-dispatch.json'), \
                patch.object(desktop, 'read_desktop_binding', return_value=binding), \
                patch.object(desktop, 'desktop_preflight', return_value={'session': {'read_only_ready': True}}), \
                patch('catalog_model.open_index', return_value=library):
            def read(rank=1):
                return desktop.verified_readback(successor, policy, binding, expected_item_rank=rank, **scope_options)

            self.assertEqual(read(), (receipt_ref, proof))
            with self.assertRaisesRegex(ValueError, '母文件夹范围' if project_folder else '缺少专用会话'):
                desktop.verified_readback(successor, policy, binding)
            for rank in (2, True):
                with self.assertRaisesRegex(ValueError, '母文件夹范围' if project_folder else '原申请、顺位及目标目录'):
                    read(rank)
            (self.root / accepted['path']).unlink()
            with self.assertRaisesRegex(ValueError, '专用 DSH 接收记录'):
                read()
            accept_scope(successor, task_ref, received_at=(self.clock + timedelta(seconds=1)).isoformat())
            with self.assertRaisesRegex(ValueError, '接收与观察时间'):
                read()
            accept_scope(successor, task_ref)

            different_share = self.store(manifest_path, {**manifest, 'share_sha256': 'e' * 64})
            cases = (
                ({'range_manifests': []}, '唯一的实际清单'),
                ({'range_manifests': [manifest_ref, manifest_ref]}, '唯一的实际清单'),
                ({'range_manifests': [different_share]}, '同版获授权分享不一致'),
                ({'account_matches': False}, '缺少专用会话'),
            )
            for changes, expected in cases:
                with self.subTest(changes=changes):
                    write_receipt({**proof, **changes})
                    with self.assertRaisesRegex(ValueError, expected):
                        read()
            self.store(manifest_path, manifest)
            if project_folder:
                zero = self.store(manifest_path, {**manifest, 'size_evidence': {**manifest['size_evidence'], 'bytes': 0}})
                write_receipt({**proof, 'range_manifests': [zero]})
                with self.assertRaisesRegex(ValueError, 'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED'):
                    read()
                self.store(manifest_path, manifest)
            write_receipt({**proof, 'item_results': [{**proof['item_results'][0], 'browser_tab_id': 'wrong'}]})
            with self.assertRaisesRegex(ValueError, '原分享标签或网址指纹不一致'):
                read()
            write_receipt({**proof, 'capacity': {**proof['capacity'], 'remaining_bytes': sender.FLOOR + 2}})
            with self.assertRaisesRegex(ValueError, 'LIVE_EXACT_PACKAGE_CAPACITY_RESERVE'):
                read()
            self._check_head_approval(protocol, request_id, request_ref, successor, proof, write_receipt,
                                      library, review, policy, session, scope_options)

    def _check_head_approval(self, protocol, request_id, request_ref, scope, proof, write_receipt, library, review,
                             policy, session, scope_options):
        approved_scope = write_receipt(proof)
        child_id = protocol.ranked_task_id(request_id, 1)
        request_before = (self.root / request_ref['path']).read_bytes()
        intake_path = self.root / '分析目标下载地址'
        intake_path.mkdir()
        intake = {'version_id': 'legacy', 'root': intake_path.as_posix()}
        status = {'mode': 'paused', 'intake': intake}
        channel = 'local_operator_console'
        with patch.object(protocol, 'ready_dsh', return_value=(desktop, status)), \
                patch.object(protocol, 'current_desktop_review', return_value=(library, review)), \
                patch.object(desktop, 'transfer_policy', return_value=policy):
            self.assertIsNone(protocol.perform_approval(self.root, request_id, lambda *_: False, channel=channel,
                                                         expected_item_rank=1, **scope_options))
            self.assertFalse((self.root / protocol.TASKS / (child_id + '.json')).exists())

            def changed_during_consent(*_):
                write_receipt({**proof, 'account_matches': False})
                return True

            with self.assertRaisesRegex(ValueError, '缺少专用会话'):
                protocol.perform_approval(self.root, request_id, changed_during_consent, channel=channel,
                                          expected_item_rank=1, **scope_options)
            self.assertFalse((self.root / protocol.TASKS / (child_id + '.json')).exists())
            write_receipt(proof)
            official = protocol.perform_approval(self.root, request_id, lambda *_: True, channel=channel,
                                                 expected_item_rank=1, **scope_options)

        self.assertEqual((self.root / request_ref['path']).read_bytes(), request_before)
        self.assertFalse((self.root / protocol.TASKS / (request_id + '.json')).exists())
        self.assertFalse((self.root / protocol.REQUESTS / (child_id + '.json')).exists())
        self.assertFalse(protocol.request_status(self.root, request_id).get('scope_can_continue'))
        task, task_ref = protocol.read_record(self.root, protocol.TASKS, child_id)
        self.assertEqual(official, task_ref)
        self.assertEqual(task['inputs']['scope_receipt_ref'], approved_scope)
        self.assertEqual(task['inputs']['request_item_rank'], 1)
        plan, downstream_consent, _, facts = sender.build_artifacts(official, root=self.root, expected_session=session)
        if scope_options:
            self.assertEqual(plan['acquisition_scope'], 'project_folder')
            self.assertEqual(downstream_consent['acquisition_scope'], 'project_folder')
            self.assertEqual(facts[0]['files'], [])
            self.assertEqual(facts[0]['bytes'], 17)
        self.assertEqual(plan['batch_id'], child_id)
        self.assertEqual([(item['item_rank'], item['article_id'], item['transfer_task_id']) for item in plan['items']],
                         [(1, '900001', request_id + '-1')])
        decision, _ = sender.pin(task['authorization_ref'], sender.DECISIONS, root=self.root)
        with self.assertRaisesRegex(ValueError, 'FROZEN_BROWSER_ORDER_CHANGED'):
            sender.web_intent_binds(task, {**decision, 'request_item_rank': 2}, plan['items'], self.root)
        with self.assertRaisesRegex(ValueError, 'FROZEN_BROWSER_ORDER_CHANGED'):
            sender.web_intent_binds(task, decision, plan['items'] * 2, self.root)

        queue = sender.CrawlQueue(self.root / 'state')
        queue.set_phase('paused', 'isolated ranked fixture')
        self.store(sender.EXECUTOR_ROUTE, {'mode': 'paused', 'schema_version': 1, 'revision': 1})
        desktop_binding = self.store(sender.DEDICATED_BINDING, {'schema_version': 2, 'project_path': '.',
                                     'purpose': 'read_only_preflight', 'session_id': session})
        policy.CrawlQueue = sender.CrawlQueue
        policy.EXECUTOR_ROUTE = sender.EXECUTOR_ROUTE
        policy.DEDICATED_BINDING = sender.DEDICATED_BINDING
        policy.execution_route = lambda: sender.execution_route(self.root)
        policy.build_artifacts = lambda *args, **options: sender.build_artifacts(*args, root=self.root, **options)
        with patch.object(desktop, 'transfer_policy', return_value=policy), \
                patch.object(desktop, 'DESKTOP_READBACK_BINDING', self.root / desktop_binding['path']):
            self.assertEqual(desktop.change_route('enable', 1, child_id, scope)['mode'], 'dedicated')
        route = sender.execution_route(self.root)
        self.assertEqual((route['task_ref'], route['readback_ref']), (official, approved_scope))
        self.assertEqual(sender.build_artifacts(official, root=self.root)[0], plan)
        if scope_options:
            admission = {'legacy_queue': 'paused', 'platform_hold': False, 'hold_scopes': [], 'coordinator_held': False,
                         'dispatch_unsettled': False, 'desktop': {'session': {'read_only_ready': True}},
                         'mode': 'dedicated', 'claim_enabled': True}
            with patch.dict(sys.modules, {'dsh_dedicated': desktop}), \
                    patch.object(desktop, 'cutover_inspect', return_value=admission), \
                    patch.object(desktop, 'notify_transfer', return_value={'accepted': True}) as notify:
                self.assertEqual(protocol.dispatch_project_folder(self.root, request_id), {'accepted': True})
                notify.assert_called_once_with(child_id)
                self.store(f'{protocol.DISPATCHES}{child_id}.attempt.json', {'taskId': child_id, 'sha256': official['sha256']})
                with self.assertRaisesRegex(ValueError, '已有派发记录'):
                    protocol.dispatch_project_folder(self.root, request_id)
                notify.assert_called_once_with(child_id)

    def test_formal_notification_requires_current_bound_admission(self):
        task = 'fixture-task'
        session = 'session-00000000-0000-0000-0000-000000000222'
        state = {'claim_enabled': False, 'execution_gate': 'platform_hold'}
        with patch.object(desktop, 'preflight', return_value=state), \
                patch.object(desktop, 'read_desktop_binding', return_value={'session_id': session}), \
                patch.object(desktop, 'notify_bound_task', return_value={'accepted': True}) as send:
            with self.assertRaisesRegex(ValueError, 'platform_hold'):
                desktop.notify_transfer(task)
            send.assert_not_called()
            state.update(claim_enabled=True, execution_gate='ready_for_bound_task')
            self.assertEqual(desktop.notify_transfer(task), {'accepted': True})
            send.assert_called_once_with('dsh_send_message', {'sessionId': session, 'taskId': task,
                                    'taskPath': '_exchange/control/tasks/fixture-task.json'})


class CutoverDisplay(unittest.TestCase):
    def test_old_unknown_and_distinct_single_file_reopen_stages(self):
        self.assertEqual(preservation_view({}, {'state':'unknown'})['preservation_state'],'unknown')
        book={'current_sha256':'b'*64,'registered_sha256':'a'*64,'state':'registered_independent_derivative_matches','relation':'own',
              'preservation':{'state':'installed_verified','independent_review_state':'verified','formal_reader_state':'verified',
                              'derived_body_sha256':'b'*64,'parent_body_sha256':'a'*64}}
        rule={'scope':'one_reading_vault_copy','state':'removed','physical_state':'removed_verified','post_cleanup_reader_state':'awaiting_reopen','evidence':{'receipt':'fixture receipt'}}
        self.assertEqual(preservation_view(book,rule)['local_cleanup_reader_state'],'awaiting_reopen')
        rule['post_cleanup_reader_state']='verified'
        self.assertEqual(preservation_view(book,rule)['local_cleanup_state'],'unknown')
        rule['evidence']['post_cleanup_reader']='fixture reader';out=preservation_view(book,rule)
        self.assertEqual(out['local_cleanup_reader_state'],'verified');self.assertIsNone(out['actual_released_bytes'])
        self.assertEqual(preservation_view(book,rule,False)['local_cleanup_state'],'unknown')
        self.assertEqual(preservation_view(book,{**rule,'state':'candidate_present','physical_state':'present_identity_matches','post_cleanup_reader_state':'not_applicable'})['local_cleanup_state'],'candidate_present')

    def test_atomic_public_reload_preserves_real_sqlite_draft(self):
        with TemporaryDirectory(prefix='V4-DEMO-RELOAD-',dir=HERE) as name:
            base=Path(name).resolve();head=base/'head.json';head.write_text('{}',encoding='utf-8')
            lib=SimpleNamespace(discovery={'checkpoint_sha256':read_bound(head)[1]}, snapshot_id='before', share_locations={})
            draft=Draft(base/'draft.sqlite3',lib);before={**draft.blank(),'revision':1,'ids':['fixture_second','fixture_first']}
            with closing(draft.connect()) as c, c:
                c.execute('INSERT INTO draft(single,body) VALUES(1,?)',(json.dumps(before),))
            current=LiveSnapshot(lib,draft,object(),head);self.assertFalse(current.get()[-1]);self.assertEqual(draft.read(),before)
            tmp=base/'next.json';tmp.write_text('{"changed":true}',encoding='utf-8');tmp.replace(head)
            now=SimpleNamespace(discovery={'checkpoint_sha256':read_bound(head)[1]}, snapshot_id='after', share_locations={})
            with patch('server.open_index',return_value=now),patch('server.LocalProjection',return_value=object()):
                self.assertIs(current.get()[0],lib)
                self.assertTrue(current.get()[-1])
                current.refresh()
                new,dr,_,pend=current.get();self.assertIs(new,now);self.assertFalse(pend);self.assertEqual(dr.path,draft.path);self.assertEqual(dr.read(),before)
            head.write_text('bad json',encoding='utf-8')
            with patch('server.open_index',side_effect=ValueError('invalid checkpoint')):
                self.assertTrue(current.get()[-1]);self.assertEqual(current.get()[1].read(),before)
