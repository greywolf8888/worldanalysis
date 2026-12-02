"""Exercise the browser request and owner authorization records without Netdisk."""

from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from catalog_model import Library, digest, now, source_key
from production_bridge import LocalProjection
from server import BASE, PRODUCTION_INTEGRATION, make_server
from test_v4 import S, adapter, resource
from transfer_requests import DECISIONS, DISPATCHES, RECEIPTS, RANGES, REQUESTS, TASKS, checked_selection, publish_authorized
from transfer_requests import direct_scope_reply, publish_record, publish_scope_successor, ranked_task_id, read_record, request_status


class DirectScopeReplyTests(unittest.TestCase):
    def test_account_reply_is_separate_from_the_scope_instruction_and_must_match_recording_time(self):
        choice = {"record_type": "user_current_dsh_account", "confirmed_at": "2026-11-30T02:00:10+08:00",
                  "user_message_reference": "call_" + "a" * 32}
        reply = {"scope_message": "msg_4a35e447-cc5a-4b91-af46-da262dea64fa", "scope_authorized_at": "2026-11-29T16:00:00Z",
                 "account_message": "msg_dceccd7e-3336-4d13-a144-c8d836b1f1f0", "account_reply_at": "2026-11-29T18:00:00Z"}
        account_ref = {"path": "_exchange/control/decisions/selection.json"}
        with patch("transfer_requests.current_account_selection") as select, \
                patch("transfer_requests.read_record", return_value=(choice, account_ref)):
            args = (Path.cwd(), account_ref, {"path": "original"})
            self.assertEqual(direct_scope_reply(*args, reply, session="session"), "codex_direct_user_scope:call_" + "a" * 32)
            select.assert_called_once_with(*args, session="session")
            with self.assertRaises(ValueError):
                direct_scope_reply(*args, {**reply, "account_message": reply["scope_message"]}, session="session")
            with self.assertRaises(ValueError):
                direct_scope_reply(*args, {**reply, "account_reply_at": "2026-11-29T17:45:00Z"}, session="session")
            choice["record_type"] = "dsh_account_continuity"
            with self.assertRaisesRegex(ValueError, "账号延续不能替代"):
                direct_scope_reply(*args, reply, session="session")


class TransferRequestsTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.lib = Library([adapter([resource(1101)], [])])
        self.lib.snapshot_id = "a" * 64
        self.local = LocalProjection(self.lib, load=lambda: {
            "projection_status": "partial", "observed_at": None, "projects": [],
        })
        self.local.crawl = {"global_holds": ["platform:baidu"]}
        self.http = None
        self.start_server()
        self.addCleanup(self.stop_server)
        self.site = next(iter(self.lib.by_id))
        self.assertEqual(self.request("/api/draft", {
            "action": "toggle", "id": self.site, "selected": True, "revision": 0,
        })[0], 200)
        self.input = {"revision": 1, "snapshot_id": self.lib.snapshot_id, "order_mode": "strict"}

    def start_server(self):
        self.local.lib = self.lib
        self.http = make_server(self.lib, self.root / "draft.sqlite", 0, local=self.local,
                                path_workspace=self.root, enable_confirmation=True)
        self.thread = Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def stop_server(self):
        self.http.shutdown()
        self.thread.join()
        self.http.server_close()

    def request(self, path, body=None, *, origin=None, fetch_site="same-origin"):
        with closing(HTTPConnection(self.http.authority, timeout=5)) as client:
            headers = {"Origin": origin or "http://" + self.http.authority,
                       "Content-Type": "application/json", "Sec-Fetch-Site": fetch_site}
            client.request("GET" if body is None else "POST", path,
                           None if body is None else json.dumps(body), headers)
            reply = client.getresponse()
            return reply.status, json.load(reply)

    def test_browser_submits_scope_only_and_recovers_across_server_restart(self):
        readiness = self.request("/api/preconfirmation")[1]
        self.assertTrue(readiness["platform_hold_present"])
        self.assertTrue(readiness["request_available"])
        status, accepted = self.request("/api/confirm", self.input)
        self.assertEqual(status, 202)
        self.assertEqual(accepted["state"], "await_dsh_scope")
        ticket = accepted["request_id"]
        request, ref = read_record(self.root, REQUESTS, ticket)
        prep, _ = read_record(self.root, TASKS, ticket + "-scope")
        self.assertIsNone(request["items"][0]["source_id"])
        self.assertEqual(prep["inputs"]["transfer_request_ref"], ref)
        self.assertFalse(prep["execution_allowed"])
        self.assertIsNone(prep["authorization_ref"])
        self.assertFalse((self.root / DECISIONS).exists())
        self.assertFalse((self.root / TASKS / f"{ticket}.json").exists())
        self.stop_server()
        self.start_server()
        details = {**accepted, "batch_items": [{
            "item_rank": 1, "resource_version_id": self.site, "title": self.lib.by_id[self.site]["title"],
            "phase": "checking", "folders": {},
        }], "open_folder_available": False}
        self.assertEqual(self.request("/api/confirm?request_id=" + ticket), (200, details))
        self.assertEqual(self.request("/api/confirm?order_mode=strict"), (200, details))
        self.assertEqual(self.request("/api/confirm?order_mode=recover"), (200, details))
        self.assertEqual(accepted["order_mode"], "strict")
        self.assertIsNone(self.request("/api/confirm?order_mode=ready_ordered")[1]["request_id"])
        self.assertEqual(self.request("/api/confirm", self.input), (202, accepted))
        self.assertEqual(len(list((self.root / REQUESTS).glob("*.json"))), 1)

    def test_service_repairs_interrupted_submission_but_does_not_repeat_unknown_send(self):
        _, submitted = self.request("/api/confirm", self.input)
        request_id, scope_id = submitted["request_id"], submitted["scope_id"]
        _, original = read_record(self.root, TASKS, scope_id)
        (self.root / TASKS / (scope_id + ".json")).unlink()
        self.stop_server()
        self.start_server()
        self.http.transfer_desktop_enabled = True
        with patch.object(self.http, "start_transfer_worker") as dispatch:
            self.http.recover_transfer_dispatch()
            dispatch.assert_called_once_with(request_id, "readback", scope_id)
            _, restored = read_record(self.root, TASKS, scope_id)
            self.assertEqual(restored, original)
            attempt_path = self.root / DISPATCHES / (scope_id + ".attempt.json")
            attempt_path.parent.mkdir(parents=True)
            attempt_path.write_text(json.dumps({"taskId": scope_id, "sha256": restored["sha256"],
                                                "kind": "dedicated_transfer_readback", "sessionId": "known"}),
                                    encoding="utf-8")
            self.http.recover_transfer_dispatch()
            dispatch.assert_called_once()
        self.assertEqual(request_status(self.root, request_id)["state"], "reconcile_required")

    def test_browsers_cannot_claim_operator_authority_or_submit_stale_choices(self):
        self.assertEqual(self.request("/api/confirm", self.input, origin="http://other.invalid")[0], 403)
        self.assertEqual(self.request("/api/confirm", self.input, fetch_site="none")[0], 403)
        self.assertEqual(self.request("/api/confirm", {**self.input, "confirmation_actor": "user"})[0], 400)
        self.assertEqual(self.request("/api/confirm", {**self.input, "revision": 0})[0], 409)
        self.assertEqual(self.request("/api/confirm", {**self.input, "snapshot_id": "b" * 64})[0], 409)
        self.assertFalse((self.root / REQUESTS).exists())

    def test_open_folder_uses_only_the_current_project_selector(self):
        _, accepted = self.request("/api/confirm", self.input)
        route = "/api/confirm/open-folder"
        selector = {"request_id": accepted["request_id"], "item_rank": 1, "area": "source"}
        bound = self.root / "pinned-project"
        with patch("server.os.startfile", create=True) as open_folder:
            self.assertEqual(self.request(route, selector, origin="http://other.invalid")[0], 403)
            self.assertEqual(self.request(route, {**selector, "path": str(bound)})[0], 400)
            self.assertEqual(self.request(route, {**selector, "area": str(bound)})[0], 400)
            self.assertEqual(self.request(route, selector)[0], 403)
            open_folder.assert_not_called()
            if os.name != "nt":
                return
            with patch.object(self.http, "path_workspace", BASE), patch("server.read_record", return_value=({}, {})), \
                    patch.object(self.local, "batch_folder", return_value=bound) as verify:
                self.assertEqual(self.request(route, selector), (200, {"opened": True}))
                verify.assert_called_once_with(BASE, {}, 1, "source")
                open_folder.assert_called_once_with(str(bound), "explore")

    def test_batch_pause_survives_restart_and_resumes_only_the_original_eligible_task(self):
        _, accepted = self.request("/api/confirm", self.input)
        request_id, scope_id = accepted["request_id"], accepted["scope_id"]
        self.http.transfer_desktop_enabled = True
        route = "/api/confirm/continuation"
        query = "/api/confirm?request_id=" + request_id
        original_scope, original_ref = read_record(self.root, TASKS, scope_id)
        control = self.request(query)[1]["batch_control"]
        pause = {"request_id": request_id, "action": "pause", "expected": control["expected"]}
        self.assertEqual(self.request(route, pause, fetch_site="cross-site")[0], 403)
        self.assertEqual(self.request(route, pause)[0], 200)
        self.assertEqual(self.request(route, pause)[0], 409)

        self.stop_server()
        self.start_server()
        self.http.transfer_desktop_enabled = True
        status = self.request(query)[1]
        self.assertTrue(status["batch_control"]["paused"])
        self.assertFalse(status["desktop_available"])
        with patch.object(self.http, "start_transfer_worker") as start:
            self.http.recover_transfer_dispatch()
            self.assertEqual(self.request("/api/confirm/desktop", {
                "request_id": request_id, "action": "readback", "scope_id": scope_id,
            })[0], 409)
            start.assert_not_called()
            resume = {**pause, "action": "resume", "expected": status["batch_control"]["expected"]}
            self.assertEqual(self.request(route, resume)[0], 200)
            self.assertEqual(self.request(route, resume)[0], 409)
            self.local.crawl["global_holds"].append("site")
            self.http.recover_transfer_dispatch()
            start.assert_not_called()
            self.local.crawl["global_holds"].remove("site")
            self.http.recover_transfer_dispatch()
            start.assert_called_once_with(request_id, "readback", scope_id)
        self.assertEqual(read_record(self.root, TASKS, scope_id), (original_scope, original_ref))
        self.assertEqual(self.local.crawl["global_holds"], ["platform:baidu"])

    def test_inflight_attempt_is_visible_during_pause_and_never_replayed_on_resume(self):
        _, accepted = self.request("/api/confirm", self.input)
        request_id, scope_id = accepted["request_id"], accepted["scope_id"]
        self.http.transfer_desktop_enabled = True
        query = "/api/confirm?request_id=" + request_id
        route = "/api/confirm/continuation"
        control = self.request(query)[1]["batch_control"]
        self.assertEqual(self.request(route, {
            "request_id": request_id, "action": "pause", "expected": control["expected"],
        })[0], 200)
        before_attempt = self.request(query)[1]["batch_control"]["expected"]
        _, scope_ref = read_record(self.root, TASKS, scope_id)
        attempt = self.root / DISPATCHES / (scope_id + ".attempt.json")
        attempt.parent.mkdir(parents=True)
        attempt.write_text(json.dumps({
            "taskId": scope_id, "sha256": scope_ref["sha256"], "sessionId": "memory-only",
        }), encoding="utf-8")
        status = self.request(query)[1]
        self.assertEqual(status["state"], "reconcile_required")
        self.assertTrue(status["batch_control"]["paused"])
        resume = {"request_id": request_id, "action": "resume", "expected": before_attempt}
        self.assertEqual(self.request(route, resume)[0], 409)
        resume["expected"] = status["batch_control"]["expected"]
        self.assertEqual(self.request(route, resume)[0], 200)
        with patch.object(self.http, "start_transfer_worker") as start:
            self.http.recover_transfer_dispatch()
            start.assert_not_called()
        self.assertEqual(self.request(query)[1]["state"], "reconcile_required")

    def test_baidu_pause_accepts_only_local_notification_and_rejects_forgery(self):
        from unittest.mock import patch

        _, accepted = self.request("/api/confirm", self.input)
        ticket = accepted["request_id"]
        self.http.transfer_desktop_enabled = True
        route = "/api/confirm/desktop"
        body = {"request_id": ticket, "action": "readback"}
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request(route, body, origin="http://other.invalid")[0], 403)
            self.assertEqual(self.request(route, {**body, "confirmed": True})[0], 400)
            self.assertEqual(self.request(route, {**body, "action": "approve"})[0], 409)
            self.assertEqual(self.request(route, {**body, "action": "dispatch"})[0], 409)
            self.local.crawl["global_holds"].append("site")
            self.assertEqual(self.request(route, body)[0], 409)
            spawn.assert_not_called()
            self.local.crawl["global_holds"].remove("site")
            self.assertTrue(self.request("/api/confirm?order_mode=strict")[1]["desktop_available"])
            self.assertEqual(self.request(route, body)[0], 202)
            self.assertEqual(spawn.call_args.args[0][-2:], ["desktop-readback", ticket])
        self.assertFalse((self.root / DECISIONS).exists())

    def test_saved_request_recovers_through_unrelated_catalog_changes_and_blocks_drift(self):
        from unittest.mock import patch

        _, accepted = self.request("/api/confirm", self.input)
        ticket = accepted["request_id"]
        self.http.transfer_desktop_enabled = True
        self.lib.snapshot_id = "c" * 64
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertEqual(status["request_id"], ticket)
        self.assertTrue(status["desktop_available"])
        self.assertEqual(self.request("/api/confirm", {**self.input, "snapshot_id": self.lib.snapshot_id}), (202, accepted))
        self.assertEqual(len(list((self.root / REQUESTS).glob("*.json"))), 1)
        self.lib.by_id[self.site]["article_revision"] = "new-revision"
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertEqual(status["request_id"], ticket)
        self.assertEqual(status["desktop_block"], "selection_changed")
        self.assertFalse(status["desktop_available"])
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request("/api/confirm/desktop", {"request_id": ticket, "action": "readback"})[0], 409)
            spawn.assert_not_called()

    def test_saved_ranked_review_retains_delivered_head_without_admitting_a_new_ineligible_rank(self):
        self.stop_server()
        self.lib = Library([adapter([resource(1101), resource(1102, S + "_TAIL")], [])])
        self.lib.snapshot_id = self.input["snapshot_id"]
        self.start_server()
        tail = next(key for key, row in self.lib.by_id.items() if row["article_id"] == "1102")
        self.assertEqual(self.request("/api/draft", {"action": "toggle", "id": tail, "selected": True, "revision": 1})[0], 200)
        status, created = self.request("/api/confirm", {**self.input, "revision": 2})
        self.assertEqual(status, 202)
        parent = created["request_id"]
        request, request_ref = read_record(self.root, REQUESTS, parent)
        head = request["items"][0]["resource_version_id"]
        item_id = request["items"][0]["queue_item_id"]
        child = ranked_task_id(parent, 1)
        draft = self.http.snapshot.get()[1]
        self.lib.by_id[head]["requestable"] = False
        self.http.transfer_desktop_enabled = True
        scope = {"inputs": {"item_rank": 1, "acquisition_scope": "project_folder"}}
        first = {**created, "state": "execution_response_received", "active_item_rank": 1, "active_task_id": child}
        receipt_ref = {"path": "_exchange/dsh/download-receipts/mock.json", "sha256": "d" * 64}
        auth_ref = {"path": "_exchange/control/download-authorizations/mock.json", "sha256": "e" * 64}
        ready = Mock(return_value=False)
        with (patch("server.current_scope", return_value=(created["scope_id"], scope, {})),
              patch("server.transfer_status", return_value=first),
              patch("server.delivery_helper", return_value={"ranked_delivery_ready": ready}),
              patch.object(self.http, "start_transfer_worker") as worker):
            self.http.recover_transfer_dispatch()
            worker.assert_not_called()
            ready.assert_not_called()
            publish_record(self.root, "_exchange/codex/intake/", item_id, {
                "record_id": item_id, "queue_item_id": item_id, "record_type": "local_intake", "producer": "codex-course",
                "state": "matched", "batch_id": child, "resource_version_id": head, "download_complete": True,
                "analysis_ready": True, "download_authorization_ref": auth_ref, "download_receipt_ref": receipt_ref})
            self.assertIsNone(draft.saved_review(request, self.root))
            self.assertIsNotNone(draft.saved_review(request, self.root, include_received=True))
            self.http.recover_transfer_dispatch()
            ready.assert_called_once_with(self.root, request_ref, 1)
            worker.assert_not_called()
            ready.return_value = True
            self.http.recover_transfer_dispatch()
            worker.assert_called_once_with(parent, "advance_project_folder")
        proof = {"path": f"_exchange/codex/ranked-deliveries/{parent}-rank-1.json", "sha256": "1" * 64}
        successor = {"inputs": {"item_rank": 2, "acquisition_scope": "project_folder", "previous_delivery_ref": proof}}
        with (patch("server.current_scope", return_value=("successor", successor, {})),
              patch("server.verified_previous_step", return_value=True) as verified):
            self.assertIsNotNone(draft.saved_review(request, self.root))
            verified.assert_called_once_with(self.root, request, request_ref, 2, successor["inputs"])
            draft.mutate({"action":"clear", "revision":2})
            self.assertIsNotNone(draft.saved_review(request, self.root))
            self.lib.by_id[tail]["requestable"] = False
            self.assertIsNone(draft.saved_review(request, self.root))
            self.lib.by_id[tail]["requestable"] = True
            self.lib.by_id[head]["article_revision"] = "other-revision"
            self.assertIsNone(draft.saved_review(request, self.root))

    def test_make_textbooks_freezes_unified_root_and_dispatches_exact_first_parent(self):
        from workspace_paths import CLOUD_DESTINATION, PATH_CONFIG, UNIFIED_INTAKE_LAYOUT

        root = self.root / "unified"
        root.mkdir()
        fields = {**self.input, "order_mode": "strict", "transport_first": True}
        binding = {"version_id": "a" * 64, "paths": {"intake": str(root)}, "intake_layout": UNIFIED_INTAKE_LAYOUT,
                   "cloud_destination": CLOUD_DESTINATION}
        with patch("workspace_paths.path_bindings", return_value=binding):
            code, report = self.request("/api/confirm", fields)
        self.assertEqual(code, 202)
        request, ref = read_record(self.root, REQUESTS, report["request_id"])
        self.assertTrue(request["transport_first"])
        self.assertEqual(request["intake_binding"], {
            "version_id": binding["version_id"], "root": "unified", "layout": UNIFIED_INTAKE_LAYOUT})
        scope, _ = read_record(self.root, TASKS, report["scope_id"])
        self.assertEqual(scope["inputs"], {"kind": "dedicated_transfer_readback", "transfer_request_ref": ref,
                                          "item_rank": 1, "acquisition_scope": "project_folder"})
        self.assertFalse(scope["execution_allowed"])

        config = self.root / PATH_CONFIG
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"schema_version": 1, "workspace": self.root.as_posix(), "versions": {},
                                      "switches": [], "cloud_destination": "/apps/future-intake"}), encoding="utf-8")
        (self.root / TASKS / (report["scope_id"] + ".json")).unlink()
        with patch("workspace_paths.path_bindings") as changed_paths:
            repeated, same = self.request("/api/confirm", fields)
            changed_paths.assert_not_called()
        self.assertEqual((repeated, same["request_id"]), (202, report["request_id"]))
        self.assertEqual(read_record(self.root, REQUESTS, same["request_id"]), (request, ref))
        self.assertEqual(read_record(self.root, TASKS, same["scope_id"])[0], scope)
        self.assertEqual(len(list((self.root / REQUESTS).glob("*.json"))), 1)

    def test_displayed_destination_refuses_stale_binding_then_freezes_the_reconfirmed_paths(self):
        from workspace_paths import UNIFIED_INTAKE_LAYOUT

        first = self.root / "first-intake"
        moved = self.root / "new-intake"
        first.mkdir()
        moved.mkdir()
        original = {"version_id": "a" * 64, "paths": {"intake": str(first)},
                    "intake_layout": UNIFIED_INTAKE_LAYOUT, "cloud_destination": "/apps/first-target"}
        newest = {**original, "version_id": "b" * 64, "paths": {"intake": str(moved)},
                  "cloud_destination": "/apps/new-target"}
        with patch("workspace_paths.path_bindings", return_value=original):
            code, status = self.request("/api/preconfirmation")
        self.assertEqual(code, 200)
        preview = status["destination"]
        self.assertEqual((preview["local_root"], preview["cloud_parent"]), (first.as_posix(), "/apps/first-target"))
        body = {**self.input, "order_mode": "strict", "transport_first": True,
                "expected_destination": preview["proof"]}
        draft = self.http.snapshot.get()[1]
        with (patch("workspace_paths.path_bindings", return_value=newest),
              patch.object(draft, "freeze", wraps=draft.freeze) as freeze):
            self.assertEqual(self.request("/api/confirm", body)[1]["reason"], "destination_changed")
            freeze.assert_not_called()
            _, check = self.request("/api/preconfirmation")
            current = check["destination"]
            code, report = self.request("/api/confirm", {**body, "expected_destination": current["proof"]})
        self.assertEqual(code, 202)
        request, ref = read_record(self.root, REQUESTS, report["request_id"])
        self.assertEqual(request["receive_target"], "/apps/new-target")
        self.assertEqual(request["intake_binding"], {"root": "new-intake", "version_id": "b" * 64,
                                                    "layout": UNIFIED_INTAKE_LAYOUT})
        with patch("workspace_paths.path_bindings", side_effect=AssertionError("existing request must use its own paths")):
            code, restored = self.request("/api/confirm", body)
        self.assertEqual((code, restored["request_id"]), (202, report["request_id"]))
        self.assertEqual(read_record(self.root, REQUESTS, restored["request_id"]), (request, ref))

    def prepare_grouped_selection(self, amount):
        from workspace_paths import CLOUD_DESTINATION, UNIFIED_INTAKE_LAYOUT

        if amount > 1:
            self.stop_server()
            cards = [resource(1101)] + [resource(1101 + n, S + str(n), title=f'项目 {n + 1}')
                                        for n in range(1, amount)]
            self.lib = Library([adapter(cards, [])])
            self.lib.snapshot_id = self.input['snapshot_id']
            self.start_server()
            for index, row in enumerate(sorted(self.lib.by_id.values(), key=lambda item: item['article_id'])[1:], 1):
                self.assertEqual(self.request('/api/draft', {'action': 'toggle', 'id': row['id'],
                                                             'selected': True, 'revision': index})[0], 200)
        self.lib.meta = {}
        self.assertEqual(self.request('/api/meta')[1]['production_integration'], PRODUCTION_INTEGRATION)
        destination = self.root / 'unified'
        destination.mkdir()
        binding = {'version_id': 'a' * 64, 'paths': {'intake': str(destination)},
                   'intake_layout': UNIFIED_INTAKE_LAYOUT, 'cloud_destination': CLOUD_DESTINATION}
        choice = self.request('/api/draft?view=selection')[1]
        body = {**self.input, 'revision': choice['revision'], 'transport_first': True, 'grouped': True}
        return body, choice, binding

    def submit_grouped_selection(self, amount, *, verified_destination=False):
        body, choice, binding = self.prepare_grouped_selection(amount)
        with patch('workspace_paths.path_bindings', return_value=binding):
            if verified_destination:
                preview = self.request('/api/preconfirmation')[1]['destination']
                body['expected_destination'] = preview['proof']
            status, report = self.request('/api/confirm', body)
        self.assertEqual(status, 202, report)
        return body, report, choice

    def test_one_browser_confirmation_saves_full_order_and_recovers_without_repeating(self):
        from grouped_acquisition import GROUPS, bound_group

        body, choice, binding = self.prepare_grouped_selection(5)
        consumer = {'thread_id':'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', 'model':'gpt-6.2-sol', 'reasoning_effort':'ultra'}
        preview_path = '/api/preconfirmation?view=analysis'
        with (patch('workspace_paths.path_bindings', return_value=binding),
              patch('course_auto_queue.approved_consumer', return_value=consumer) as configured):
            code, preview = self.request(preview_path)
            self.assertEqual(code, 200)
            batch = preview['analysis_batch']
            self.assertTrue(batch['can_submit'])
            self.assertEqual([item['resource_version_id'] for item in batch['ordered_items']], choice['ids'])
            self.assertFalse((self.root / GROUPS).exists())
            confirmed = {**body, 'analysis_batch':True, 'expected_batch':batch['proof'],
                         'expected_group':preview['group_window']['proof'], 'expected_destination':preview['destination']['proof'],
                         'expected_analysis':preview['analysis_setup']['proof']}
            bad = {**confirmed, 'expected_batch':'b' * 64}
            self.assertEqual(self.request('/api/confirm', bad)[1]['reason'], 'analysis_batch_changed')
            configured.return_value = None
            self.assertEqual(self.request('/api/confirm', confirmed)[1]['reason'], 'analysis_setup_changed')
            self.assertFalse((self.root / GROUPS).exists())
            configured.return_value = consumer
            code, saved = self.request('/api/confirm', confirmed)
            self.assertEqual(code, 202, saved)
            self.assertEqual((saved['planned_count'], saved['item_count']), (5, 2))
            group, ref = bound_group(self.root, saved['group_id'])
            self.assertEqual([review['items'][0]['resource_version_id'] for review in group['analysis_plan']['reviews']], choice['ids'])
            self.assertEqual(group['analysis_consumer'], consumer)
            self.assertTrue(all(not request['execution_allowed'] for request in group['requests']))
            self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 2)
            configured.return_value = None
            restored = self.request(preview_path)[1]['analysis_batch']
            self.assertEqual((restored['proof'], restored['existing_group_id']), (batch['proof'], saved['group_id']))
            self.assertFalse(restored['can_submit'])
            self.assertEqual(self.request('/api/confirm', confirmed), (202, saved))
            self.assertEqual(bound_group(self.root, saved['group_id']), (group, ref))

    def test_analysis_batch_preview_holds_oversized_selection_without_creating_requests(self):
        from grouped_acquisition import GROUPS, MAX_ANALYSIS_BATCH

        _, _, binding = self.prepare_grouped_selection(MAX_ANALYSIS_BATCH + 1)
        with patch('workspace_paths.path_bindings', return_value=binding):
            code, preview = self.request('/api/preconfirmation?view=analysis')
        self.assertEqual(code, 200)
        plan = preview['analysis_batch']
        self.assertEqual(plan['item_count'], MAX_ANALYSIS_BATCH + 1)
        self.assertFalse(plan['can_submit'])
        self.assertFalse((self.root / GROUPS).exists())

    def test_grouped_browser_freezes_only_first_two_and_keeps_the_existing_draft(self):
        body, report, choice = self.submit_grouped_selection(3)
        self.assertEqual(report['state'], 'transfers_pending')
        self.assertEqual(report['transferred_count'], 0)
        self.assertEqual([item['resource_version_id'] for item in report['items']], choice['ids'][:2])
        self.assertEqual(self.request('/api/draft?view=selection')[1], choice)
        self.assertEqual(self.request('/api/preconfirmation')[1]['saved_group_id'], report['group_id'])
        get_group = '/api/confirm?group_id=' + report['group_id']
        self.assertEqual(self.request(get_group), (200, report))
        self.assertEqual(self.request(get_group + '&extra=1')[0], 400)
        children = [read_record(self.root, REQUESTS, row['request_id'])[0] for row in report['items']]
        self.assertEqual(len({child['review_id'] for child in children}), 2)
        self.assertTrue(all(child['acquisition_group_id'] == report['group_id'] and len(child['items']) == 1
                            and child['draft_revision'] == choice['revision'] for child in children))
        self.assertEqual(self.request('/api/confirm', body), (202, report))
        self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 2)
        self.assertEqual(self.request('/api/confirm', {**body, 'grouped': False})[0], 409)
        self.assertEqual(self.request('/api/confirm', {**body, 'revision': choice['revision'] - 1})[0], 409)
        self.assertEqual(self.request('/api/confirm', {**body, 'order_mode': 'ready_ordered'})[0], 400)

    def test_grouped_browser_accepts_a_single_selection(self):
        _, report, choice = self.submit_grouped_selection(1)
        self.assertEqual(report['item_count'], 1)
        self.assertEqual([row['resource_version_id'] for row in report['items']], choice['ids'])

    def test_analysis_batch_preview_reuses_only_its_checked_completed_prefix(self):
        from workspace_paths import CLOUD_DESTINATION, UNIFIED_INTAKE_LAYOUT

        body, first, choice = self.submit_grouped_selection(3, verified_destination=True)
        binding = {'version_id': 'a' * 64, 'paths': {'intake': str(self.root / 'unified')},
                   'intake_layout': UNIFIED_INTAKE_LAYOUT, 'cloud_destination': CLOUD_DESTINATION}
        consumer = {'thread_id':'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', 'model':'gpt-6.2-sol', 'reasoning_effort':'ultra'}

        def eligibility(workspace, group_id, *, verify_bytes, include_batch):
            self.assertEqual((workspace, group_id, include_batch), (self.root, first['group_id'], False))
            return {'processing_round_status': 'repair_required' if verify_bytes else 'finished',
                    'next_group_eligible': not verify_bytes}

        with (patch('workspace_paths.path_bindings', return_value=binding),
              patch('course_auto_queue.approved_consumer', return_value=consumer),
              patch('grouped_acquisition.group_status', side_effect=eligibility) as status):
            code, preview = self.request('/api/preconfirmation?view=analysis')
            self.assertEqual(code, 200)
            batch = preview['analysis_batch']
            self.assertTrue(batch['can_submit'])
            self.assertEqual([item['resource_version_id'] for item in batch['ordered_items']], choice['ids'][2:])
            status.assert_called_once_with(self.root, first['group_id'], verify_bytes=False, include_batch=False)
            code, result = self.request('/api/confirm', {**body, 'analysis_batch':True, 'expected_batch':batch['proof'],
                                        'expected_group':preview['group_window']['proof'],
                                        'expected_destination':preview['destination']['proof'],
                                        'expected_analysis':preview['analysis_setup']['proof']})
            self.assertEqual((code, result['reason']), (409, 'group_window_changed'))
            status.assert_called_with(self.root, first['group_id'], verify_bytes=True, include_batch=False)
            self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 2)

    def test_finished_group_exposes_the_original_drafts_tail_with_fresh_confirmation(self):
        from course_auto_queue import configured_group_ids
        from grouped_acquisition import bound_group, group_status
        from workspace_paths import CLOUD_DESTINATION, UNIFIED_INTAKE_LAYOUT

        old, first, choice = self.submit_grouped_selection(3, verified_destination=True)
        binding = {'version_id': 'a' * 64, 'paths': {'intake': str(self.root / 'unified')},
                   'intake_layout': UNIFIED_INTAKE_LAYOUT, 'cloud_destination': CLOUD_DESTINATION}
        draft = self.http.snapshot.get()[1]
        first_id = first['group_id']
        _, first_ref = bound_group(self.root, first_id)
        decisions = {'processing_round_status': 'finished', 'next_group_eligible': True}
        consumer = {'thread_id': 'a' * 8 + '-aaaa-aaaa-aaaa-' + 'a' * 12,
                    'model': 'gpt-6.2-sol', 'reasoning_effort': 'ultra'}

        def live_status(workspace, group_id, **kwargs):
            result = group_status(workspace, group_id, **kwargs)
            return {**result, **decisions} if group_id == first_id else result

        with (patch('workspace_paths.path_bindings', return_value=binding),
              patch('grouped_acquisition.group_status', side_effect=live_status),
              patch('course_auto_queue.planned_group_consumer', return_value=consumer) as plan):
            status, preview = self.request('/api/preconfirmation')
            self.assertEqual(status, 200)
            plan.assert_called_once_with(self.root, first_id)
            self.assertEqual(preview['analysis_setup'], {'engine': 'codex', 'model': 'gpt-6.2-sol',
                                                         'reasoning_effort': 'ultra', 'proof': digest(consumer)})
            self.assertEqual(preview['draft_revision'], choice['revision'])
            self.assertTrue(preview['platform_hold_present'])
            self.assertFalse(preview['execution_allowed'])
            self.assertEqual(preview['group_window']['resource_version_ids'], choice['ids'][2:])
            self.assertNotIn('saved_group_id', preview)
            self.assertEqual(preview['group_window']['saved'][0]['group_id'], first_id)
            with patch.object(draft, 'freeze', wraps=draft.freeze) as freeze:
                code, rejected = self.request('/api/confirm', old)
                self.assertEqual((code, rejected['reason']), (409, 'group_window_changed'))
                freeze.assert_not_called()
            fields = {**old, 'expected_group': preview['group_window']['proof'],
                      'expected_destination': preview['destination']['proof']}
            stale = {**fields, 'expected_group': preview['group_window']['saved'][0]['proof']}
            self.assertEqual(self.request('/api/confirm', stale)[1]['reason'], 'group_window_changed')
            self.assertEqual(self.request('/api/confirm', {**fields, 'grouped': False, 'expected_group': None})[0], 400)
            self.assertEqual(self.request('/api/confirm', {key: value for key, value in fields.items()
                                                            if key != 'expected_group'} | {'grouped': False})[0], 409)
            confirmed = {**fields, 'expected_analysis': preview['analysis_setup']['proof']}
            with patch.object(draft, 'freeze', wraps=draft.freeze) as freeze:
                for wrong in (fields, {**confirmed, 'expected_analysis': '0' * 64}):
                    code, rejected = self.request('/api/confirm', wrong)
                    self.assertEqual((code, rejected['reason']), (409, 'analysis_setup_changed'))
                plan.side_effect = ValueError('Model unavailable')
                self.assertIsNone(self.request('/api/preconfirmation')[1]['analysis_setup'])
                code, rejected = self.request('/api/confirm', confirmed)
                self.assertEqual((code, rejected['reason']), (409, 'analysis_setup_changed'))
                freeze.assert_not_called()
                self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 2)
            plan.side_effect = None
            status, tail = self.request('/api/confirm', confirmed)
            self.assertEqual(status, 202)
            self.assertEqual([row['resource_version_id'] for row in tail['items']], choice['ids'][2:])
            request, _ = read_record(self.root, REQUESTS, tail['items'][0]['request_id'])
            self.assertEqual(request['draft_revision'], choice['revision'])
            self.assertFalse(request['execution_allowed'])
            record, _ = bound_group(self.root, tail['group_id'])
            self.assertEqual(record['analysis_consumer'], consumer)
            self.assertEqual(record['prior_group_ref'], first_ref)
            self.assertEqual(record['draft_offset'], 2)
            self.assertEqual(record['draft_adjacent_version_ids'], choice['ids'])
            self.assertEqual(configured_group_ids(self.root, {'group_id': first_id}), (first_id, tail['group_id']))
            self.assertEqual(self.request('/api/confirm?group_id=' + first_id)[0], 200)
            plan.side_effect = ValueError('Model changed after original save')
            self.assertEqual(self.request('/api/confirm', confirmed), (202, tail))
            self.assertNotIn('analysis_setup', self.request('/api/preconfirmation')[1])
            self.assertEqual(self.request('/api/draft?view=selection')[1], choice)
            self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 3)
            self.assertEqual(bound_group(self.root, first_id)[1], first_ref)

    def test_pending_paused_or_changed_prefix_only_returns_the_original_group(self):
        from grouped_acquisition import group_status

        _, first, choice = self.submit_grouped_selection(3)
        proof = {'processing_round_status': 'finished', 'next_group_eligible': False}

        def live_status(workspace, group_id, **kwargs):
            return {**group_status(workspace, group_id, **kwargs), **proof}

        with patch('grouped_acquisition.group_status', side_effect=live_status):
            code, unavailable = self.request('/api/preconfirmation')
            self.assertEqual(code, 200)
            self.assertEqual(unavailable['saved_group_id'], first['group_id'])
            self.assertEqual(unavailable['group_window']['resource_version_ids'], choice['ids'][:2])
            proof['next_group_eligible'] = True
            self.lib.by_id[choice['ids'][0]]['article_id'] = 'changed-identity'
            _, changed = self.request('/api/preconfirmation')
            self.assertEqual(changed['saved_group_id'], first['group_id'])
            self.assertIsNone(changed['destination'])

    def test_same_order_at_a_new_draft_revision_reuses_the_finished_prefix(self):
        import course_auto_queue as queue
        from grouped_acquisition import bound_group, draft_tail_binding, group_status
        from workspace_paths import CLOUD_DESTINATION, UNIFIED_INTAKE_LAYOUT

        old, first, choice = self.submit_grouped_selection(3, verified_destination=True)
        binding = {'version_id': 'a' * 64, 'paths': {'intake': str(self.root / 'unified')},
                   'intake_layout': UNIFIED_INTAKE_LAYOUT, 'cloud_destination': CLOUD_DESTINATION}
        first_id = first['group_id']
        _, first_ref = bound_group(self.root, first_id)
        decisions = {'processing_round_status': 'finished', 'next_group_eligible': False}

        def live_status(workspace, group_id, **kwargs):
            outcome = group_status(workspace, group_id, **kwargs)
            return {**outcome, **decisions} if group_id == first_id else outcome

        with (patch('workspace_paths.path_bindings', return_value=binding),
              patch('grouped_acquisition.group_status', side_effect=live_status)):
            for revision in range(choice['revision'], choice['revision'] + 2):
                self.assertEqual(self.request('/api/draft', {'revision': revision, 'action': 'prefs', 'prefs': {}})[0], 200)
            _, paused = self.request('/api/preconfirmation')
            self.assertEqual(paused['saved_group_id'], first_id)
            self.assertIsNone(paused['destination'])
            decisions['next_group_eligible'] = True
            original = self.lib.by_id[choice['ids'][0]]['article_revision']
            self.lib.by_id[choice['ids'][0]]['article_revision'] = 'changed-article-revision'
            _, changed_source = self.request('/api/preconfirmation')
            self.assertEqual(changed_source['saved_group_id'], first_id)
            self.assertIsNone(changed_source['destination'])
            self.lib.by_id[choice['ids'][0]]['article_revision'] = original
            _, current = self.request('/api/preconfirmation')
            self.assertEqual(current['draft_revision'], choice['revision'] + 2)
            self.assertTrue(current['platform_hold_present'])
            self.assertFalse(current['execution_allowed'])
            self.assertEqual(current['group_window']['resource_version_ids'], choice['ids'][2:])
            self.assertEqual(self.request('/api/confirm', old)[0], 409)
            body = {**old, 'revision': current['draft_revision'], 'expected_group': current['group_window']['proof'],
                    'expected_destination': current['destination']['proof']}
            code, report = self.request('/api/confirm', body)
            self.assertEqual(code, 202)
            tail, _ = bound_group(self.root, report['group_id'])
            self.assertEqual(tail['prior_group_ref'], first_ref)
            self.assertEqual(tail['prior_draft_revision'], choice['revision'])
            self.assertEqual(tail['draft_revision'], current['draft_revision'])
            with self.assertRaisesRegex(ValueError, '前序'):
                draft_tail_binding(self.root, {**tail, 'prior_draft_revision': choice['revision'] - 1})
            consumer = {'thread_id': '11111111-1111-4111-8111-111111111111', 'model': 'gpt-6.2-sol',
                        'reasoning_effort': 'ultra'}
            config = {**consumer, 'group_id': first_id}
            self.assertEqual(queue.configured_group_ids(self.root, config), (first_id, report['group_id']))
            offer_id = 'offer-' + 'f' * 40
            offer = {'record_type': 'course_analysis_offer', 'record_id': offer_id, 'consumer_contract': 2,
                     'state': 'reserved', 'group_id': report['group_id'], 'consumer': consumer}
            publish_record(self.root, queue.OFFERS, offer_id, offer)
            self.assertEqual(queue.acquire_offer(self.root, config, offer_id)[0], offer)
            with self.assertRaisesRegex(ValueError, '正式角色'):
                queue.acquire_offer(self.root, {**config, 'reasoning_effort': 'high'}, offer_id)
            self.assertEqual(self.request('/api/confirm', body), (202, report))
            self.assertEqual(self.request('/api/draft', {'revision': current['draft_revision'], 'action': 'prefs', 'prefs': {}})[0], 200)
            _, recovered = self.request('/api/preconfirmation')
            self.assertEqual(recovered['saved_group_id'], report['group_id'])
            self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 3)

    def test_reordered_old_prefix_cannot_open_a_new_group(self):
        old, first, choice = self.submit_grouped_selection(3, verified_destination=True)
        code, changed = self.request('/api/draft', {'revision': choice['revision'], 'action': 'move',
                                                   'id': choice['ids'][0], 'position': 2})
        self.assertEqual(code, 200)
        self.assertEqual(self.request('/api/preconfirmation')[0], 409)
        code, refused = self.request('/api/confirm', {**old, 'revision': changed['revision']})
        self.assertEqual((code, refused['reason']), (409, 'group_window_changed'))
        self.assertEqual(self.request('/api/confirm?group_id=' + first['group_id'])[0], 200)
        self.assertEqual(len(list((self.root / REQUESTS).glob('transfer-*.json'))), 2)

    def test_grouped_confirmation_freezes_one_destination_in_each_exact_child(self):
        _, report, _ = self.submit_grouped_selection(2, verified_destination=True)
        children = [read_record(self.root, REQUESTS, child["request_id"])[0] for child in report["items"]]
        self.assertEqual(len(children), 2)
        self.assertTrue(all(child["intake_binding"]["root"] == "unified" for child in children))
        self.assertEqual({child["intake_binding"]["version_id"] for child in children}, {"a" * 64})
        self.assertEqual(len({child["receive_target"] for child in children}), 1)

    def test_grouped_members_stay_out_of_the_generic_scanner_and_use_one_phase(self):
        _, report, _ = self.submit_grouped_selection(2)
        child = report['items'][0]['request_id']
        draft = self.http.snapshot.get()[1]
        self.http.transfer_desktop_enabled = True
        with (patch('grouped_acquisition.recover_groups', return_value=False),
              patch.object(self.http, 'recover_saved_request') as generic):
            self.http.recover_transfer_dispatch()
            generic.assert_not_called()
        phase = {'state': 'execution_response_received', 'active_item_rank': 1,
                 'active_task_id': ranked_task_id(child, 1)}
        with (patch('server.transfer_status', return_value=phase),
              patch('server.download_status', return_value={'state': 'verified'}) as download,
              patch.object(self.http, 'refresh_course_intake', return_value=True) as intake,
              patch.object(self.http, 'start_transfer_worker') as cloud):
            self.assertFalse(self.http.recover_saved_request(self.root, draft, self.local, child))
            self.assertFalse(self.http.recover_saved_request(self.root, draft, self.local, child, phase='transfer'))
            download.assert_not_called()
            intake.assert_not_called()
            self.assertTrue(self.http.recover_saved_request(self.root, draft, self.local, child, phase='download'))
            intake.assert_called_once_with()
            cloud.assert_not_called()
            phase['state'] = 'project_folder_authorized'
            self.assertFalse(self.http.recover_saved_request(self.root, draft, self.local, child, phase='download'))
            cloud.assert_not_called()
        with (patch('grouped_acquisition.allows_group_transfer', return_value=False),
              patch.object(self.http, 'start_transfer_worker') as cloud):
            status, response = self.request('/api/confirm/desktop', {'request_id': child, 'action': 'project_folder_dispatch'})
            self.assertEqual(status, 409)
            self.assertIn('同组前序', response['error'])
            cloud.assert_not_called()

    def test_formal_entry_uses_each_requests_frozen_destination(self):
        from hashlib import sha256

        sender = runpy.run_path(str(Path(__file__).resolve().parents[2] / "v4-confirmed.py"))
        frozen = "/apps/approved-intake"
        share = "https://pan.baidu.com/s/1WorldanalysisFrozenExample1"
        site, article_id, version, revision = sender["SITE"], "900001", "fixture-version", "fixture-revision"
        item = {"site_id": site, "article_id": article_id, "resource_version_id": version, "item_rank": 1,
                "source_id": "src_" + source_key(share), "receive_target": frozen}
        catalog = {article_id: {"url": f'{sender["ORIGIN"]}/{article_id}.html', "access_state": "public",
                               "shares": [{"url": share}]}}
        versions = {version: {"article_id": article_id, "article_revision": revision, "selectable": True}}
        view = {"control_phase": "paused", "lease": {"held": False}}
        scope = {"destination": frozen, "article_revision": revision, "source_sha256": sha256(share.encode()).hexdigest(),
                 "roots": [{"name": "course"}]}
        entries = sender["confirmed_entries"]
        with patch.dict(entries.__globals__, {"receive_target": Mock(return_value="/apps/future-intake")}) as context:
            self.assertEqual(entries({"items": [item]}, [scope], view, catalog, versions, [], [])[0]["range"], scope)
            context["receive_target"].assert_not_called()
            with self.assertRaisesRegex(ValueError, "EXACT_RECEIVE_TARGET_CHANGED"):
                entries({"items": [item]}, [{**scope, "destination": "/apps/future-intake"}], view, catalog, versions, [], [])

    def test_original_dispatch_records_recovered_without_notification_retry(self):
        from unittest.mock import patch

        _, accepted = self.request("/api/confirm", self.input)
        ticket = accepted["request_id"]
        scope_id = ticket + "-scope"
        _, ref = read_record(self.root, TASKS, scope_id)
        self.http.transfer_desktop_enabled = True
        dispatches = self.root / DISPATCHES
        dispatches.mkdir(parents=True)
        first = {"taskId": scope_id, "sha256": ref["sha256"], "kind": "dedicated_transfer_readback",
                 "sessionId": "session-11111111-1111-4111-8111-111111111111"}
        (dispatches / (scope_id + ".attempt.json")).write_text(json.dumps(first), encoding="utf-8")
        route = "/api/confirm/desktop"
        body = {"request_id": ticket, "action": "readback"}
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request("/api/confirm?order_mode=strict")[1]["state"], "reconcile_required")
            self.assertEqual(self.request(route, body)[0], 409)
            (dispatches / (scope_id + ".accepted.json")).write_text(json.dumps({**first, "accepted": True}), encoding="utf-8")
            status = self.request("/api/confirm?order_mode=strict")[1]
            self.assertEqual(status["state"], "notification_accepted")
            self.assertFalse(status["desktop_available"])
            self.assertEqual(self.request(route, body)[0], 409)
            spawn.assert_not_called()
        self.assertFalse((self.root / DECISIONS).exists())

    def test_followup_uses_one_new_scope_with_immutable_ancestry(self):
        from unittest.mock import patch

        _, saved = self.request("/api/confirm", self.input)
        ticket = saved["request_id"]
        scope = saved["scope_id"]
        request, request_ref = read_record(self.root, REQUESTS, ticket)
        _, scope_ref = read_record(self.root, TASKS, scope)
        session = "session-11111111-1111-4111-8111-111111111111"
        dispatch = {"taskId": scope, "sha256": scope_ref["sha256"], "kind": "dedicated_transfer_readback",
                    "sessionId": session}
        dispatches = self.root / DISPATCHES
        dispatches.mkdir(parents=True)
        (dispatches / (scope + ".attempt.json")).write_text(json.dumps(dispatch), encoding="utf-8")
        proof = {"transfer_request_ref": request_ref, "observed_at": now(), "cloud_submissions": 0,
                 "item_results": [{**request["items"][0], "status": "ordinary_access_code_required",
                                   "security_verification_visible": False}]}
        receipt = {"producer": "dsh", "record_type": "dsh_receipt", "task_id": scope, "state": "needs_followup",
                   "execution_allowed": False, "session_id": session, "task_sha256": scope_ref["sha256"],
                   "result": {"dedicated_transfer_readback": proof}}
        receipt_ref = publish_record(self.root, RECEIPTS, scope, receipt)
        self.http.transfer_desktop_enabled = True
        route = "/api/confirm/desktop"
        body = {"request_id": ticket, "action": "continue_readback", "scope_id": scope}
        self.assertEqual(self.request(route, body)[0], 409)
        (dispatches / (scope + ".accepted.json")).write_text(json.dumps({**dispatch, "accepted": True}), encoding="utf-8")
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertEqual(status["scope_blockers"], {"access_code_required": 1})
        self.assertTrue(status["scope_can_continue"])
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request(route, body)[0], 202)
            self.assertEqual(spawn.call_args.args[0][-3:], ["desktop-continue_readback", ticket, scope])
        self.http.transfer_worker = None
        successor = publish_scope_successor(self.root, ticket, scope)
        self.assertEqual(read_record(self.root, RECEIPTS, scope), (receipt, receipt_ref))
        task, successor_ref = read_record(self.root, TASKS, successor)
        self.assertEqual(task["inputs"]["transfer_request_ref"], request_ref)
        self.assertFalse(task["execution_allowed"])
        self.assertIsNone(task["authorization_ref"])
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertEqual((status["request_id"], status["scope_id"]), (ticket, successor))
        self.assertEqual(status["state"], "await_dsh_scope")
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request(route, body)[0], 409)
            self.assertEqual(self.request(route, {**body, "action": "readback"})[0], 409)
            spawn.assert_not_called()
        later = {**dispatch, "taskId": successor, "sha256": successor_ref["sha256"]}
        (dispatches / (successor + ".attempt.json")).write_text(json.dumps(later), encoding="utf-8")
        self.assertEqual(self.request("/api/confirm?order_mode=strict")[1]["state"], "reconcile_required")
        with self.assertRaisesRegex(ValueError, "不能续核"):
            publish_scope_successor(self.root, ticket, successor)
        (dispatches / (successor + ".accepted.json")).write_text(json.dumps({**later, "accepted": True}), encoding="utf-8")
        unavailable = {**proof, "protected_tools": {"dsh_worldanalysis_open_share_published": False},
                       "item_results": [{**request["items"][0], "status": "protected_tool_unavailable"}]}
        publish_record(self.root, RECEIPTS, successor, {**receipt, "task_id": successor,
                       "task_sha256": successor_ref["sha256"],
                       "result": {"dedicated_transfer_readback": unavailable}})
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertEqual(status["scope_blockers"], {"protected_tool_unavailable": 1})
        self.assertTrue(status["scope_can_continue"])
        with self.assertRaisesRegex(ValueError, "原申请顺序"):
            publish_scope_successor(self.root, ticket, successor, item_rank=2)
        focused = publish_scope_successor(self.root, ticket, successor, item_rank=1)
        row, focused_ref = read_record(self.root, TASKS, focused)
        self.assertEqual(row["inputs"]["item_rank"], 1)
        self.assertEqual(row["inputs"]["transfer_request_ref"], request_ref)
        self.assertEqual(self.request("/api/confirm?order_mode=strict")[1]["scope_id"], focused)
        focus_dispatch = {**dispatch, "taskId": focused, "sha256": focused_ref["sha256"]}
        for tag, data in [("attempt", focus_dispatch), ("accepted", {**focus_dispatch, "accepted": True})]:
            (dispatches / f"{focused}.{tag}.json").write_text(json.dumps(data), encoding="utf-8")
        form_blocked = {**proof, "item_results": [{**proof["item_results"][0],
                                                   "status": "protected_share_form_unverified"}]}
        publish_record(self.root, RECEIPTS, focused, {**receipt, "task_id": focused,
                       "task_sha256": focused_ref["sha256"],
                       "result": {"dedicated_transfer_readback": form_blocked}})
        self.assertEqual(self.request("/api/confirm?order_mode=strict")[1]["scope_blockers"], {"share_form_unverified": 1})
        inherited = publish_scope_successor(self.root, ticket, focused)
        inherited_task, inherited_ref = read_record(self.root, TASKS, inherited)
        self.assertEqual(inherited_task["inputs"], row["inputs"])
        inherited_dispatch = {**dispatch, "taskId": inherited, "sha256": inherited_ref["sha256"]}
        for tag, data in [("attempt", inherited_dispatch), ("accepted", {**inherited_dispatch, "accepted": True})]:
            (dispatches / f"{inherited}.{tag}.json").write_text(json.dumps(data), encoding="utf-8")
        missing_sizes = {**proof, "item_results": [{**proof["item_results"][0],
                         "status": "share_readable_exact_bytes_unavailable", "share_file_list_visible": True,
                         "ordinary_access_code_succeeded_by_readback": True, "recursive_file_count": 11,
                         "rounded_file_count": 6, "exact_file_count": 5}]}
        publish_record(self.root, RECEIPTS, inherited, {**receipt, "task_id": inherited,
                       "task_sha256": inherited_ref["sha256"],
                       "result": {"dedicated_transfer_readback": missing_sizes}})
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertEqual(status["scope_progress"], {"project_folder_only": True})
        self.assertNotIn("scope_can_continue", status)
        parent = publish_scope_successor(self.root, ticket, inherited, project_folder=True)
        parent_task, parent_ref = read_record(self.root, TASKS, parent)
        self.assertEqual(parent_task["inputs"], {**row["inputs"], "acquisition_scope": "project_folder"})
        parent_dispatch = {**dispatch, "taskId": parent, "sha256": parent_ref["sha256"]}
        for tag, data in [("attempt", parent_dispatch), ("accepted", {**parent_dispatch, "accepted": True})]:
            (dispatches / f"{parent}.{tag}.json").write_text(json.dumps(data), encoding="utf-8")
        expired = {**proof, "observed_at": "2026-01-01T00:00:00Z", "acquisition_scope": "project_folder",
                   "item_results": [{**request["items"][0], "project_folder_visible": True,
                                     "size_evidence": {"kind": "upper_bound_bytes", "bytes": 42}}]}
        parent_receipt = {**receipt, "task_id": parent, "task_sha256": parent_ref["sha256"],
                          "result": {"dedicated_transfer_readback": expired}}
        saved_parent_receipt = publish_record(self.root, RECEIPTS, parent, parent_receipt)
        status = self.request("/api/confirm?order_mode=strict")[1]
        self.assertTrue(status["scope_project_folder_refresh"])
        self.assertNotIn("scope_project_folder_reviewable", status)
        renewed = publish_scope_successor(self.root, ticket, parent, project_folder=True)
        self.assertNotEqual(renewed, parent)
        self.assertEqual(read_record(self.root, TASKS, renewed)[0]["inputs"], parent_task["inputs"])
        self.assertEqual(read_record(self.root, RECEIPTS, parent), (parent_receipt, saved_parent_receipt))
        self.assertFalse((self.root / DECISIONS).exists())

    def test_ranked_successor_consumes_delivery_and_keeps_original_request(self):
        parent = "transfer-" + "b" * 40
        original = {"order_mode": "strict", "draft_revision": 1, "snapshot_id": "f" * 64,
                    "items": [{"item_rank": 1}, {"item_rank": 2}]}
        request_ref = publish_record(self.root, REQUESTS, parent, original)
        scope = parent + "-scope"
        publish_record(self.root, TASKS, scope, {"inputs": {"kind": "dedicated_transfer_readback",
                       "transfer_request_ref": request_ref, "item_rank": 1, "acquisition_scope": "project_folder"}})
        initial = {"result": {"dedicated_transfer_readback": {"observed_at": now()}}}
        initial_ref = publish_record(self.root, RECEIPTS, scope, initial)
        child = ranked_task_id(parent, 1)
        task = {"task_id": child, "execution_allowed": True, "target_session_id": "registered",
                "inputs": {"request_item_rank": 1, "acquisition_scope": "project_folder", "transfer_request_ref": request_ref}}
        task_ref = publish_record(self.root, TASKS, child, task)
        publish_record(self.root, RECEIPTS, child, {"producer": "dsh", "record_type": "dsh_receipt", "task_id": child,
                       "task_sha256": task_ref["sha256"], "session_id": "registered"})
        proof = {"path": f"_exchange/codex/ranked-deliveries/{parent}-rank-1.json", "sha256": "d" * 64}
        with patch("transfer_requests.verified_previous_delivery", return_value=False):
            with self.assertRaisesRegex(ValueError, "前一项正式交付"):
                publish_scope_successor(self.root, parent, scope, item_rank=2, project_folder=True, previous_delivery_ref=proof)
        with patch("transfer_requests.verified_previous_delivery", side_effect=lambda workspace, ref, rank, checked:
                   (workspace, ref, rank, checked) == (self.root, request_ref, 2, proof)):
            advanced = publish_scope_successor(self.root, parent, scope, item_rank=2, project_folder=True, previous_delivery_ref=proof)
            state = request_status(self.root, parent)
            self.assertEqual((state["state"], state["active_item_rank"], state["scope_id"]), ("await_dsh_scope", 2, advanced))
            with self.assertRaisesRegex(ValueError, "尚不能续核"):
                publish_scope_successor(self.root, parent, scope, item_rank=2, project_folder=True, previous_delivery_ref=proof)
        self.assertEqual(read_record(self.root, REQUESTS, parent), (original, request_ref))
        self.assertEqual(read_record(self.root, RECEIPTS, scope), (initial, initial_ref))

    def test_member_scope_requires_one_trusted_bound_locator(self):
        from share_locations import ShareLocation

        policy = runpy.run_path(str(Path(__file__).resolve().parents[2] / "v4-confirmed.py"))
        current_article = policy["current_article"]
        row = self.lib.by_id[self.site]
        site, aid = row["site_id"], row["article_id"]
        item = {"site_id": site, "article_id": aid, "receive_target": "/allowed"}
        article = {"article_id": aid, "url": row["url"], "shares": [], "access_state": "unknown"}
        bound = ShareLocation(S, ("owner_export",), "test")
        resolved = current_article({aid: article}, {(site, aid): (bound,)}, item)
        self.assertEqual(resolved["shares"], [{"url": S, "code": "test"}])
        with self.assertRaisesRegex(ValueError, "EXACT_AUTHORIZED_PUBLISHER_ENTRY_REQUIRED"):
            current_article({aid: article}, {(site, aid): (bound, bound)}, item)
        with self.assertRaisesRegex(ValueError, "EXACT_AUTHORIZED_PUBLISHER_ENTRY_REQUIRED"):
            current_article({aid: {**article, "access_state": "needs_login"}}, {(site, aid): (bound,)}, item)

    def test_verified_scope_places_exact_existing_executor_task(self):
        from unittest.mock import patch

        _, accepted = self.request("/api/confirm", self.input)
        ticket = accepted["request_id"]
        request, request_ref = read_record(self.root, REQUESTS, ticket)
        scope, scope_ref = read_record(self.root, TASKS, ticket + "-scope")
        policy_module = runpy.run_path(str(Path(__file__).resolve().parents[2] / "v4-confirmed.py"))
        policy = SimpleNamespace(**{name: policy_module[name] for name in ("pin", "range_facts", "build_artifacts")})
        roots = [{"source_id": "sample-dir", "name": "项目资料", "is_dir": True, "size": 0}]
        directories = ["项目资料"]
        files = [{"file": "项目资料/讲义.pdf", "bytes": 12}]
        target = request["receive_target"]
        identity = {key: request["items"][0][key] for key in (
            "resource_version_id", "site_id", "article_id", "article_revision")}
        manifest = {
            **identity, "schema_version": 1, "record_type": "range_manifest", "scope": "recursive",
            "complete_recursive": True, "root_count": 1, "roots": roots, "directories": directories,
            "files": files, "share_sha256": "c" * 64, "destination": target,
            "source_id": "src_" + source_key(S), "source_revision": "sr_" + digest([roots, directories, files]),
            "recursive_evidence": "normal_ui_exact_directory_listing",
        }
        manifest_ref = publish_record(self.root, RANGES, "scope-manifest", manifest)
        proof = {"transfer_request_ref": request_ref, "target": target, "range_manifests": [manifest_ref], "observed_at": now(),
                 "capacity": {"minimum_free_bytes": 100, "remaining_bytes": 1000}}
        session = "session-11111111-1111-4111-8111-111111111111"
        receipt_ref = publish_record(self.root, RECEIPTS, scope["task_id"], {
            "producer": "dsh", "task_sha256": scope_ref["sha256"], "task_id": scope["task_id"],
            "record_type": "dsh_receipt", "session_id": session, "state": "ready_for_review",
            "execution_allowed": False,
            "result": {"dedicated_transfer_readback": proof},
        })
        self.assertEqual(request_status(self.root, ticket)["state"], "scope_response_received")
        self.http.transfer_desktop_enabled = True
        self.assertEqual(self.request("/api/confirm?order_mode=strict")[1]["desktop_block"], "paused")
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request("/api/confirm/desktop", {"request_id": ticket, "action": "approve"})[0], 409)
            spawn.assert_not_called()
        review = self.http.snapshot.get()[1].freeze({"revision": 1, "order_mode": "strict"})
        with self.assertRaisesRegex(ValueError, "当前请求或接收目录"):
            checked_selection(self.root, ticket, review, self.lib, (receipt_ref, proof), policy,
                              receive_target=target + "/错误")
        selection = checked_selection(self.root, ticket, review, self.lib, (receipt_ref, proof),
                                      policy, receive_target=target)
        kwargs = {"session": session, "intake": {"root": str(self.root), "version_id": "test-version"}}
        official = publish_authorized(self.root, ticket, selection, **kwargs)
        self.assertEqual(publish_authorized(self.root, ticket, selection, **kwargs), official)
        plan, authorization, _, scope_facts = policy.build_artifacts(official, root=self.root, expected_session=session)
        self.assertEqual(plan["items"][0]["receive_target"], target)
        self.assertEqual(scope_facts[0]["bytes"], 12)
        workspace = Path(__file__).resolve().parents[4]
        receiver = runpy.run_path(str(workspace / "_tools/course_production/handoff_order.py"))
        auth_path = Path(plan["authorization_ref"]["path"])
        publish_record(self.root, auth_path.parent.as_posix() + "/", auth_path.stem, authorization)
        self.assertEqual(receiver["check_confirmation"](self.root, plan), set())
        self.assertEqual(request_status(self.root, ticket)["state"], "authorized_for_dsh")
        self.assertEqual(self.request("/api/confirm?order_mode=strict")[1]["desktop_block"], "paused")
        with patch("server.subprocess.Popen") as spawn:
            self.assertEqual(self.request("/api/confirm/desktop", {"request_id": ticket, "action": "dispatch"})[0], 409)
            spawn.assert_not_called()
        (self.root / RECEIPTS / (scope["task_id"] + ".json")).write_text("{}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "REFERENCE_BYTES_CHANGED"):
            policy.build_artifacts(official, root=self.root, expected_session=session)
        with self.assertRaisesRegex(ValueError, "摘要已变"):
            receiver["check_confirmation"](self.root, plan)


if __name__ == "__main__":
    unittest.main()
