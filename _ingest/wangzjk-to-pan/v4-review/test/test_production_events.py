"""Mechanism fixtures only: no official queues, actors or cloud operations."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from hashlib import sha256
import json
import time
import unittest
from threading import Thread, Event
from urllib.request import urlopen

from cloud_cleanup_bridge import CloudCleanupCoordinator
from production_events import ProductionVersion, projection_version
import production_bridge


class ProductionEvents(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.manifest = self.root / "整理结果/batch.json"
        self.manifest.parent.mkdir()
        self.manifest.write_text("{}", encoding="utf-8")
        self.data = {"projection_status": "available", "observed_at": "fixture",
                     "categories": [{"manifest": {"path": str(self.manifest)}}]}

    def test_registered_manifest_change_invalidates_projection_before_old_ttl(self):
        load = Mock(return_value=self.data)
        local = production_bridge.LocalProjection(SimpleNamespace(by_id={}), load=load)
        with patch.object(production_bridge, "BASE", self.root):
            local.get(); local.get()
            initial_reads = load.call_count
            local.get()
            self.assertEqual(load.call_count, initial_reads)
            self.manifest.write_text('{"phase":"review"}', encoding="utf-8")
            started = time.perf_counter()
            local.get()
            self.assertEqual(load.call_count, initial_reads + 1)
            self.assertLess(time.perf_counter() - started, 1)

    def test_version_is_stable_and_ignores_unregistered_media(self):
        version = ProductionVersion(self.root)
        before = version.read(self.data)
        self.assertEqual(version.read(self.data), before)
        (self.root / "unregistered-video.mp4").write_bytes(b"fixture")
        self.assertEqual(version.read(self.data), before)
        self.manifest.write_bytes(b'{"done":true}')
        self.assertNotEqual(version.read(self.data)["version"], before["version"])

    def test_output_feedback_has_its_own_version_without_reading_files(self):
        version = ProductionVersion(self.root)
        first = version.read(self.data)
        next_version = version.read(self.data, extra={"sha256": "a" * 64})
        self.assertNotEqual(first["version"], next_version["version"])
        self.assertEqual(next_version, version.read(self.data, extra={"sha256": "a" * 64}))

    def test_legacy_web_entry_requires_own_matching_publication_not_a_title_match(self):
        entry = self.root / "reader/course/课件/course.md"
        entry.parent.mkdir(parents=True)
        entry.write_bytes(b"existing signed legacy lesson")
        fingerprint = sha256(entry.read_bytes()).hexdigest()
        project = {"local_project_id": "fixture-project", "title": "same title",
                   "analysis": {"state": "historical_same_edition"},
                   "acceptance": {"state": "historical_same_edition"},
                   "textbook": {"entry": str(entry), "relation": "own",
                                "state": "registered_edition_matches",
                                "registered_sha256": fingerprint, "current_sha256": fingerprint}}
        local = production_bridge.LocalProjection(SimpleNamespace(by_id={}))
        with (patch.object(production_bridge, "BASE", self.root),
              patch.object(local, "roots", return_value=[self.root]),
              patch.object(production_bridge, "completion_fields", return_value={"textbook": "historical_readable"}),
              patch.object(production_bridge, "verified_companion_install", return_value=True),
              patch("web_reader.publication_assets", return_value={}) as assets):
            self.assertIsNotNone(local.project_view(project, {}, "fixture")["web_book_id"])
            assets.return_value = None
            self.assertIsNone(local.project_view(project, {}, "fixture")["web_book_id"])
            assets.return_value = {}
            project["textbook"]["relation"] = "same_source_reuse"
            self.assertIsNone(local.project_view(project, {}, "fixture")["web_book_id"])
            project["textbook"]["relation"] = "own"
            entry.write_bytes(b"personal edit")
            self.assertIsNone(local.project_view(project, {}, "fixture")["web_book_id"])

    def make_coordinator(self):
        self.pointer = self.root / ".runtime/v4-storage-audit/cloud-readback-current.json"
        self.pointer.parent.mkdir(parents=True)
        self.pointer.write_text(json.dumps({"path": "_exchange/dsh/receipts/fixture.json", "sha256": "a" * 64}))
        local = SimpleNamespace(last_good=self.data, cleanup_preparation=Mock(return_value={
            "sync_state": "live", "objects_available": True,
            "object_groups": {"local_originals": []}}))
        calculate = Mock(return_value={"account_namespace": "uid-" + "a" * 64,
            "observed_at": "fixture", "execution_allowed": False,
            "new_delete_candidates": None, "candidate_evaluation_complete": False,
            "evaluated_mothers": 1, "local_candidate_count": 0, "needs_identity_count": 1,
            "entries": [{"cloud_root_id": "1", "state": "needs_identity", "local_candidate": False}]})
        advance = Mock(return_value={"state": "needs_identity", "new_delete_candidates": None,
                                    "candidate_evaluation_complete": False})
        return CloudCleanupCoordinator(self.root, calculate=calculate, advance=advance), local, calculate, advance

    def test_get_only_reads_cache_and_unknown_never_becomes_zero(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        self.assertIsNone(coordinator.view(local)["new_delete_candidates"])
        self.assertFalse(calculate.called or advance.called)
        self.assertTrue(coordinator.refresh(local))
        self.assertIsNone(coordinator.view(local)["new_delete_candidates"])
        self.assertFalse(coordinator.refresh(local))
        self.assertEqual(calculate.call_count, 1)
        self.assertEqual(local.cleanup_preparation.call_count, 1)
        for _ in range(8): coordinator.view(local)
        self.assertEqual(calculate.call_count, 1)

    def test_account_change_immediately_hides_previous_result_before_recalculation(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        coordinator.refresh(local)
        self.pointer.write_text(json.dumps({"path": "_exchange/dsh/receipts/other.json", "sha256": "b" * 64}))
        self.assertEqual(coordinator.view(local)["cloud_candidate_state"], "refresh_pending")
        self.assertIsNone(coordinator.view(local)["cloud_cleanup"])
        self.assertEqual(calculate.call_count, 1)
        coordinator.refresh(local)
        self.assertEqual(calculate.call_count, 2)

    def test_changed_account_during_calculation_never_advances_old_candidate(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        def changed(*_):
            self.pointer.write_text('{"path":"_exchange/dsh/receipts/changed.json"}')
            return {"account_namespace": "uid-" + "a" * 64}
        calculate.side_effect = changed
        self.assertFalse(coordinator.refresh(local))
        advance.assert_not_called()
        self.assertIsNone(coordinator.view(local)["new_delete_candidates"])

    def test_independent_cli_output_change_cannot_leave_a_false_cached_reference(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        coordinator.refresh(local)
        output = self.root / coordinator.result_ref['path']
        output.write_bytes(b'{"standalone_cli":"changed"}')
        self.assertIsNone(coordinator.view(local)['cloud_cleanup'])
        self.assertTrue(coordinator.refresh(local))
        self.assertEqual(sha256(output.read_bytes()).hexdigest(), coordinator.result_ref['sha256'])
        self.assertIn('workflow', json.loads(output.read_bytes()))

    def test_http_read_paths_do_not_calculate_or_dispatch_and_report_changes(self):
        from server import make_server
        local = SimpleNamespace(last_good=self.data, cleanup_preparation=Mock(return_value={
            "new_delete_candidates": 0, "object_groups": {}, "sync_state": "live"}))
        with make_server(SimpleNamespace(by_id={}), self.root / "draft.sqlite", 0,
                         local=local, path_workspace=self.root) as http:
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                def fetch(route):
                    with urlopen('http://' + http.authority + route, timeout=5) as response:
                        return json.load(response)
                with patch.object(http.cloud_cleanup, 'refresh') as calculate:
                    first = fetch('/api/production-version')
                    self.assertEqual(first, fetch('/api/production-version'))
                    self.assertIsNone(fetch('/api/cleanup-readiness')['new_delete_candidates'])
                    runtime = fetch('/api/runtime-version')
                    self.assertGreater(runtime['pid'], 0)
                    self.assertTrue(all(symbol['matches_installed_at_start']
                                        for module in runtime['modules'] for symbol in module['symbols']))
                    self.manifest.write_bytes(b'{"formal":"changed"}')
                    changed = fetch('/api/production-version')
                    self.assertNotEqual(first['version'], changed['version'])
                    calculate.assert_not_called()
            finally:
                http.shutdown()
                thread.join(timeout=5)

    def test_new_transport_consumer_uses_exact_permanent_identity_and_current_preservation(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        coordinator.refresh(local)
        core = {'project_id': 'p1', 'local_preservation_sha256': 'a' * 64,
                'account_namespace': 'uid-' + 'a' * 64, 'target': '/Worldanalysis',
                'cloud_root_id': '42', 'resource_version_id': 'rv1'}
        directory = self.root / '_exchange/codex/cleanup/cloud-candidates' / core['account_namespace']
        directory.mkdir(exist_ok=True)
        (directory / ('processed-' + 'b' * 40 + '.json')).write_text(json.dumps({'candidate_identity': core}))
        task = self.root / '_exchange/control/tasks/fixture-recycle.json'
        task.parent.mkdir(parents=True)
        task.write_text(json.dumps({'inputs': {'local_projection_ref': {'path': 'fixture', 'sha256': 'a' * 64}}}))
        result = coordinator.result
        result['target'] = '/Worldanalysis'
        result['workflow']['entries'] = [{'state': 'recycled', 'resource_version_id': 'rv1',
                                         'cloud_root_id': '42', 'project_id': 'p1'}]
        with (patch('cloud_cleanup_candidates.checked_json', return_value={}),
              patch.object(coordinator, 'current_account', return_value=(core['account_namespace'], '/Worldanalysis')),
              patch('cloud_cleanup_dispatch.processed_cloud_identity', return_value={'candidate_identity': core, 'original_operation_id': 'fixture-recycle'}) as lookup,
              patch('cloud_cleanup_dispatch.current_local_object', return_value={'state': 'recycled'}),
              patch('cloud_cleanup_dispatch.digest', return_value='a' * 64)):
            self.assertEqual(coordinator.blocked_reacquisitions(['rv1'], local), ['rv1'])
            self.assertEqual(lookup.call_args.kwargs['cloud_root_id'], '42')
            self.assertEqual(coordinator.blocked_reacquisitions(['different_version'], local), [])
            lookup.return_value = None
            with self.assertRaises(ValueError): coordinator.blocked_reacquisitions(['rv1'], local)
            lookup.return_value = {'candidate_identity': core, 'original_operation_id': 'fixture-recycle'}
            coordinator.result = None  # Same durable identity must also work after restart.
            self.assertEqual(coordinator.blocked_reacquisitions(['rv1'], local), ['rv1'])
            with patch('cloud_cleanup_dispatch.current_local_object', side_effect=ValueError('changed')):
                with self.assertRaises(ValueError): coordinator.blocked_reacquisitions(['rv1'], local)
                with patch.object(coordinator, 'known_local_gap', return_value=True):
                    self.assertEqual(coordinator.blocked_reacquisitions(['rv1'], local), [])

    def test_manifest_mutation_during_load_is_not_relabelled_as_live(self):
        initial = dict(self.data)
        local = production_bridge.LocalProjection(SimpleNamespace(by_id={}), load=lambda: initial)
        with patch.object(production_bridge, 'BASE', self.root):
            local.get()
            def changed():
                self.manifest.write_text('{"new":true}', encoding='utf-8')
                return {**initial, 'observed_at': 'old-data'}
            local.load = changed; local.loaded_at = -float('inf')
            current = local.get()
            self.assertEqual(current['sync_state'], 'pending_sync')
            self.assertNotEqual(current['observed_at'], 'old-data')

    def test_account_change_during_advance_never_publishes_old_current_candidate(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        def changed(*_):
            self.pointer.write_text('{"path":"_exchange/dsh/receipts/account-B.json"}')
            return {'state': 'awaiting_authorization', 'new_delete_candidates': 1}
        advance.side_effect = changed
        self.assertFalse(coordinator.refresh(local))
        self.assertIsNone(coordinator.view(local)['new_delete_candidates'])
        self.assertIsNone(coordinator.view(local).get('cloud_cleanup'))

    def test_receipt_arriving_during_advance_is_consumed_on_next_tick(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        def received(*_):
            path = self.root / '_exchange/dsh/receipts/result.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}')
            return {'state': 'awaiting_dsh'}
        advance.side_effect = received
        coordinator.refresh(local)
        self.assertEqual(coordinator.view(local)['cloud_candidate_state'], 'refresh_pending')
        coordinator.refresh(local)
        self.assertEqual(calculate.call_count, 2)
        self.assertIsNotNone(coordinator.view(local)['cloud_cleanup'])

    def test_slow_cloud_notification_does_not_block_existing_coordinator(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        entered, release = Event(), Event()
        def wait(*_):
            entered.set(); release.wait(3)
            return {'state': 'awaiting_dsh'}
        advance.side_effect = wait
        started = time.perf_counter()
        try:
            self.assertTrue(coordinator.schedule(local))
            self.assertLess(time.perf_counter() - started, 1)
            self.assertTrue(entered.wait(2))
            self.assertFalse(coordinator.schedule(local))
        finally:
            release.set(); coordinator.worker.join(timeout=5)

    def test_existing_large_preservation_snapshot_is_reused_after_an_unrelated_event(self):
        coordinator, local, calculate, advance = self.make_coordinator()
        local.cleanup_preparation.return_value['object_groups']['local_originals'] = [
            {'fixture': 'metadata' * 16_000}]
        self.assertTrue(coordinator.refresh(local))
        pointer = self.root / '整理结果/生产控制/上线状态.json'
        pointer.parent.mkdir(parents=True)
        pointer.write_text('{"unrelated_progress":true}')
        coordinator.refresh(local)
        self.assertIsNotNone(coordinator.result_ref)
        self.assertIsNone(coordinator.view(local)['new_delete_candidates'])

    def test_only_unattempted_executor_wait_retries_without_a_new_business_event(self):
        from transfer_requests import publish_record
        coordinator, local, calculate, advance = self.make_coordinator()
        ref = publish_record(self.root, '_exchange/control/tasks/', 'fixture-wait', {'fixture_only': True})
        advance.return_value = {'state': 'awaiting_dsh_scope', 'entries': [
            {'state': 'awaiting_dsh_scope', 'task_ref': ref}]}
        coordinator.refresh(local)
        self.assertIsNotNone(coordinator.retry_at)
        self.assertFalse(coordinator.schedule(local))
        coordinator.retry_at = 0
        coordinator.refresh(local)
        self.assertEqual(advance.call_count, 2)
        publish_record(self.root, '_exchange/dsh/receipts/', 'fixture-wait', {'fixture_partial': True})
        coordinator.refresh(local)
        self.assertIsNone(coordinator.retry_at)

    def test_runtime_records_loaded_code_even_when_the_disk_file_differs(self):
        from runtime_version import capture
        file = self.root / 'runtime-fixture.py'
        file.write_text('def value():\n return 1\n', encoding='utf-8')
        namespace = {'__file__': str(file)}
        exec(compile(file.read_bytes(), str(file), 'exec'), namespace)
        self.assertTrue(capture([(namespace, ('value',))])['modules'][0]['symbols'][0]['matches_installed_at_start'])
        file.write_text('def value():\n return 2\n', encoding='utf-8')
        self.assertFalse(capture([(namespace, ('value',))])['modules'][0]['symbols'][0]['matches_installed_at_start'])

    def test_new_request_guard_is_explicit_and_does_not_submit_anything(self):
        from server import Handler, RequestError
        cleanup = SimpleNamespace(blocked_reacquisitions=Mock(return_value=['rv1']))
        handler = SimpleNamespace(server=SimpleNamespace(cloud_cleanup=cleanup,
                                  snapshot=SimpleNamespace(get=lambda: (None, None, 'local', False))))
        with self.assertRaises(RequestError) as rejected:
            Handler.check_processed_versions(handler, ['rv1'])
        self.assertEqual(rejected.exception.reason, 'already_preserved')
        cleanup.blocked_reacquisitions.return_value = []
        Handler.check_processed_versions(handler, ['new-version'])


if __name__ == "__main__":
    unittest.main()
