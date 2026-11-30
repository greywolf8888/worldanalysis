"""A later-rank source probe stays separate from formal acquisition."""

from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from catalog_model import now
from transfer_requests import (
    DECISIONS, DISPATCHES, RECEIPTS, REQUESTS, TASKS, current_scope, dispatch_source_preflight,
    publish_record, read_record, source_preflight_status, source_preflight_task_id, task_record, valid_scope_inputs,
)


PROJECT = Path(__file__).resolve().parents[4]
SESSION = "session-11111111-1111-4111-8111-111111111111"
REQUEST_ID = "transfer-" + "1" * 40


class SourcePreflightTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.items = [
            {"item_rank": rank, "site_id": "wangzjk.com", "article_id": str(166476 + rank),
             "article_revision": "first", "resource_version_id": "rv_" + str(rank) * 64}
            for rank in (1, 2, 3)
        ]
        self.request = {"record_type": "transfer_request", "producer": "codex-control", "record_id": REQUEST_ID,
                        "order_mode": "strict", "transport_first": True, "state": "await_dsh_scope",
                        "execution_allowed": False, "items": self.items, "snapshot_id": "a" * 64, "draft_revision": 2}
        self.reference = publish_record(self.root, REQUESTS, REQUEST_ID, self.request)
        scope_id = REQUEST_ID + "-scope"
        self.head = task_record(scope_id, now(), {
            "kind": "dedicated_transfer_readback", "transfer_request_ref": self.reference,
            "item_rank": 1, "acquisition_scope": "project_folder",
        })
        self.head_ref = publish_record(self.root, TASKS, scope_id, self.head)
        self.dsh = Mock()
        self.dsh.cutover_inspect.return_value = {
            "legacy_queue": "paused", "hold_scopes": ["platform:baidu"], "coordinator_held": False,
            "dispatch_unsettled": False, "desktop": {"session": {"read_only_ready": True}},
        }
        self.dsh.notify_readback.side_effect = self.accept

    def accept(self, task_id):
        _, task_ref = read_record(self.root, TASKS, task_id)
        directory = self.root / DISPATCHES
        directory.mkdir(parents=True, exist_ok=True)
        attempt = {"taskId": task_id, "sha256": task_ref["sha256"], "sessionId": SESSION,
                   "kind": "dedicated_transfer_readback", "at": now()}
        (directory / (task_id + ".attempt.json")).write_text(json.dumps(attempt), encoding="utf-8")
        (directory / (task_id + ".accepted.json")).write_text(json.dumps({**attempt, "accepted": True}), encoding="utf-8")

    def receipt(self, rank, **proof_changes):
        task_id = source_preflight_task_id(REQUEST_ID, rank)
        _, reference = read_record(self.root, TASKS, task_id)
        proof = {"source_preflight_only": True, "transfer_request_ref": self.reference, "observed_at": now(),
                 "cloud_submissions": 0, "cloud_children_accessed": False, "range_manifests": [],
                 "item_results": [{**self.items[rank - 1], "project_folder_visible": True}], **proof_changes}
        return publish_record(self.root, RECEIPTS, task_id, {
            "record_type": "dsh_receipt", "producer": "dsh", "schema_version": 1, "plan_version": "V4",
            "task_id": task_id, "task_sha256": reference["sha256"], "session_id": SESSION, "cwd": ".",
            "state": "needs_followup", "execution_allowed": False, "result": {"dedicated_transfer_readback": proof},
        })

    def test_serial_probes_keep_formal_head_and_do_not_repeat_notification(self):
        with self.assertRaises(ValueError):
            dispatch_source_preflight(self.root, REQUEST_ID, 1, self.dsh)
        second = dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh)
        self.assertEqual(second["state"], "notification_accepted")
        self.assertEqual(dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh), second)
        with self.assertRaises(ValueError):
            dispatch_source_preflight(self.root, REQUEST_ID, 3, self.dsh)
        self.dsh.notify_readback.assert_called_once_with(second["task_id"])
        task, _ = read_record(self.root, TASKS, second["task_id"])
        self.assertIs(task["execution_allowed"], False)
        self.assertIsNone(task["authorization_ref"])
        self.assertFalse(valid_scope_inputs(task["inputs"], self.reference))
        with self.assertRaises(ValueError):
            current_scope(self.root, REQUEST_ID, self.reference, stop_at_scope_id=second["task_id"])
        self.receipt(2)
        observed = source_preflight_status(self.root, REQUEST_ID, 2)
        self.assertEqual(observed["state"], "probe_complete")
        self.assertIs(observed["project_folder_visible"], True)
        third = dispatch_source_preflight(self.root, REQUEST_ID, 3, self.dsh)
        self.assertEqual(third["state"], "notification_accepted")
        self.assertEqual(current_scope(self.root, REQUEST_ID, self.reference),
                         (self.head["task_id"], self.head, self.head_ref))
        self.assertFalse((self.root / DECISIONS).exists())

    def test_claimed_cloud_access_is_quarantined(self):
        dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh)
        self.receipt(2, cloud_children_accessed=True)
        self.assertEqual(source_preflight_status(self.root, REQUEST_ID, 2)["state"], "reconcile_required")
        with self.assertRaises(ValueError):
            dispatch_source_preflight(self.root, REQUEST_ID, 3, self.dsh)
        self.dsh.notify_readback.assert_called_once()

    def test_missing_task_with_an_attempt_stays_held_for_reconciliation(self):
        started = dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh)
        (self.root / TASKS / (started["task_id"] + ".json")).unlink()
        self.assertEqual(dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh)["state"], "reconcile_required")
        self.assertFalse((self.root / TASKS / (started["task_id"] + ".json")).exists())
        self.dsh.notify_readback.assert_called_once()

    @unittest.skipUnless(shutil.which("node"), "Node is required for the actual bridge loader test")
    def test_native_bridge_admits_only_the_deterministic_later_rank_scope(self):
        probe = dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh)
        bad_id = REQUEST_ID + "-scope-" + "c" * 24
        body, _ = read_record(self.root, TASKS, probe["task_id"])
        publish_record(self.root, TASKS, bad_id, task_record(bad_id, now(), body["inputs"]))
        forged_id = REQUEST_ID + "-scope-" + "d" * 24
        publish_record(self.root, TASKS, forged_id, task_record(forged_id, now(), body["inputs"], session=SESSION,
            authorization={"path": DECISIONS + "fixture.json", "sha256": "a" * 64}))
        directory = self.root / "_tools"
        directory.mkdir()
        bridge = (PROJECT / "_tools/v4-dsh-control.mjs").read_text(encoding="utf-8")
        (directory / "v4-dsh-control.mjs").write_text(bridge + "\nexport { loadTask };\n", encoding="utf-8")
        harness = directory / "bridge-test.mjs"
        harness.write_text("""
import assert from 'node:assert/strict';
import { loadTask } from './v4-dsh-control.mjs';
const [valid, wrong, forged, sessionId] = process.argv.slice(2);
const args = (taskId) => ({ taskId, sessionId, taskPath: `_exchange/control/tasks/${taskId}.json` });
const observed = await loadTask(args(valid), true);
assert.equal(observed.itemRank, 2);
assert.equal(observed.sourcePreflightOnly, true);
await assert.rejects(loadTask(args(wrong), true), /canonical task file/);
await assert.rejects(loadTask(args(valid), false), /canonical task file/);
await assert.rejects(loadTask(args(forged), false), /canonical task file/);
""", encoding="utf-8")
        completed = subprocess.run([shutil.which("node"), str(harness), probe["task_id"], bad_id, forged_id, SESSION],
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_protected_resolver_accepts_only_the_pinned_rank_after_host_acknowledgement(self):
        probe = dispatch_source_preflight(self.root, REQUEST_ID, 2, self.dsh)
        item = self.items[1]
        self.dsh.PROJECT = self.root
        self.dsh.read_desktop_binding.return_value = {"session_id": SESSION}
        self.dsh.read_json.return_value = {"pid": os.getppid()}
        self.dsh.bridge_probe.return_value = {"session": {"state": {"running": True}}}
        self.dsh.desktop_session_summary.return_value = {"identity_verified": True, "role_verified": True, "state": "busy"}
        self.dsh.preflight_task.return_value = {"receipt": "missing", "dispatch_state": "notification_accepted",
                                                  "dispatch_session_id": SESSION}
        library = SimpleNamespace(by_id={item["resource_version_id"]: {"sources": [item]}},
                                  share_locations={("wangzjk.com", item["article_id"]): [SimpleNamespace(
                                      origins=["owner_export"], extraction_code="M4xO", url="https://pan.baidu.com/s/1fixture")]})
        path = PROJECT / "_tools/dsh_protected_share_code.py"
        spec = spec_from_file_location("protected_source_preflight_fixture", path)
        module = module_from_spec(spec)
        with patch.dict(sys.modules, {"dsh_dedicated": self.dsh}), patch("catalog_model.open_index", return_value=library):
            spec.loader.exec_module(module)
            self.assertEqual(set(module.resolve_reference("open", probe["task_id"], 2, SESSION)),
                             {"source", "taskSha256"})
            with self.assertRaises(ValueError):
                module.resolve_reference("open", probe["task_id"], 3, SESSION)
            self.dsh.preflight_task.return_value["dispatch_state"] = "awaiting_notification"
            with self.assertRaises(ValueError):
                module.resolve_reference("open", probe["task_id"], 2, SESSION)
