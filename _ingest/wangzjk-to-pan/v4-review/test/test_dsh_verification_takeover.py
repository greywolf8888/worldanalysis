"""Exercise the real readback and checkpoint guards with an isolated workspace."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


BRANCH = Path(__file__).resolve().parents[2]
WORKSPACE = BRANCH.parents[1]
sys.path[:0] = [str(WORKSPACE / "_tools"), str(BRANCH), str(BRANCH / "v4-review"), str(BRANCH / "tests")]

import dsh_dedicated as dsh
import dsh_verification_takeover as takeover
from confirm_gate import fresh
from lib import crawl
from lib.manual_verification import hold_id
from test_crawl import ReadOnlyJournal, SHARE_A, operation
import transfer_requests as requests


class VerificationTakeoverTest(unittest.TestCase):
    def store(self, relative, value):
        file = self.root / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(value).encode("utf-8")
        file.write_bytes(raw)
        return {"path": file.relative_to(self.root).as_posix(), "sha256": sha256(raw).hexdigest()}

    def setUp(self):
        runtime = WORKSPACE / ".runtime"
        runtime.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(prefix="dsh-takeover-test-", dir=runtime)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        branch = self.root / "_ingest/wangzjk-to-pan"
        self.session = "session-00000000-0000-0000-0000-000000000222"
        self.target = "/isolated/receive"
        self.request_id = "transfer-" + "f" * 40
        self.task_id = self.request_id + "-scope"
        self.hold = "platform:baidu"
        self.proof_file = requests.RECEIPTS + self.task_id + ".json"
        self.binding_file = ".runtime/dedicated-binding.json"
        self.accepted_file = requests.DISPATCHES + self.task_id + ".accepted.json"
        start = datetime.now(timezone.utc) - timedelta(seconds=5)
        self.clock = start.isoformat()
        self.journal = ReadOnlyJournal([operation(1, SHARE_A, "submission_unknown")])
        self.enterContext(patch.object(crawl, "BRANCH_ROOT", branch))
        self.enterContext(patch.multiple(dsh, PROJECT=self.root, DISPATCH_LOCK=self.root / requests.DISPATCHES / ".active.json",
                                       DESKTOP_READBACK_BINDING=self.root / self.binding_file))
        self.enterContext(patch.object(dsh, "desktop_preflight", return_value={"session": {"read_only_ready": True}}))
        self.consent = self.enterContext(patch.object(requests, "desktop_consent", return_value=True))
        self.queue = crawl.CrawlQueue(branch / "state", journal=self.journal)
        self.queue.set_phase("paused", "operator pause")
        self.queue.block_scope("share:" + SHARE_A, "previous result unknown")
        self.queue.block_scope(self.hold, "manual_verification_required")
        self.before = json.loads(self.queue.path.read_bytes())
        block = self.before["blocks"][self.hold]
        self.archive = self.store("_ingest/wangzjk-to-pan/state/evidence/" + takeover.CHECKPOINT, {
            "schema": takeover.CHECKPOINT_SCHEMA, "existing_persisted_platform_gate": [block],
            "canonical_share_sha256": "a" * 64, "same_live_session_and_work_tab": True,
            "no_scope_change_or_cloud_write": True,
        })
        self.store(self.binding_file, {"schema_version": 2, "project_path": ".", "purpose": "read_only_preflight",
                   "session_id": self.session, "workspace_id": "00000000-0000-0000-0000-000000000123", "title": "隔离测试"})
        request_ref = self.store(requests.REQUESTS + self.request_id + ".json", {"record_id": self.request_id})
        task_ref = self.store(requests.TASKS + self.task_id + ".json", requests.task_record(self.task_id, self.clock, {
            "kind": "dedicated_transfer_readback", "transfer_request_ref": request_ref,
        }))
        handoff = {"taskId": self.task_id, "sessionId": self.session, "sha256": task_ref["sha256"],
                   "kind": "dedicated_transfer_readback", "at": self.clock}
        self.store(requests.DISPATCHES + self.task_id + ".attempt.json", handoff)
        self.store(self.accepted_file, {**handoff, "accepted": True})
        self.receipt = {
            "schema_version": 1, "record_type": "dsh_receipt", "producer": "dsh", "plan_version": "V4",
            "task_id": self.task_id, "task_sha256": task_ref["sha256"], "session_id": self.session,
            "cwd": self.root.as_posix(), "state": "ready_for_review", "execution_allowed": False,
            "result": {"dedicated_transfer_readback": {
                "cloud_submissions": 0, "evidence_class": "normal_dsh_browser_readback", "account_matches": False,
                "target": self.target, "target_readback_verified": True, "observed_at": datetime.now(timezone.utc).isoformat(),
                "transfer_request_ref": request_ref, "browser_binding": {
                    "browserSession": "new-session", "siteTab": "publisher", "panTab": "historic-share", "accountTab": "account",
                },
                "verification_takeover": {
                    "episode": hold_id(block), "original_page_sha256": "a" * 64, "original_page_accessible": True,
                    "challenge_present": False, "cloud_writes": 0, "official_origin": takeover.OFFICIAL_ORIGIN,
                    "account_id_sha256": "b" * 64, "current_account_verified": True,
                    "account_evidence": {"basis": "official_visible_account_id", "account_tab_id": "account",
                                         "same_account_context": True, "read_challenge_present": False},
                },
            }},
        }
        self.proof = self.receipt["result"]["dedicated_transfer_readback"]
        self.store(self.proof_file, self.receipt)
        pin = runpy.run_path(str(BRANCH / "v4-confirmed.py"))["pin"]
        self.policy = SimpleNamespace(TASKS=requests.TASKS, fresh=fresh, pin=lambda *a: pin(*a, root=self.root),
                                      receive_target=lambda root: self.target,
                                      execution_route=lambda: {"mode": "legacy", "revision": 0})

    def run_takeover(self, *, apply=False):
        return takeover.recover(self.queue, self.policy, self.task_id, self.archive["sha256"], apply=apply)

    def assert_unchanged(self):
        self.assertEqual(self.before, json.loads(self.queue.path.read_bytes()))
        self.assertFalse(dsh.DISPATCH_LOCK.exists())

    def test_dry_run_cancel_and_exact_native_commit(self):
        self.assertEqual(self.run_takeover()["state"], "awaiting_native_confirmation")
        self.consent.assert_not_called()
        self.consent.return_value = False
        self.assertEqual(self.run_takeover(apply=True)["state"], "cancelled")
        self.assert_unchanged()
        self.consent.return_value = True
        self.assertTrue(self.run_takeover(apply=True)["verification_recovered"])
        after = json.loads(self.queue.path.read_bytes())
        decision = self.queue._check_evidence(after["blocks"][self.hold]["resolution"]["evidence"])
        self.assertEqual(decision["confirmation_channel"], "local_operator_dialog")
        self.assertFalse(decision["historical_identity_verified"])
        self.assertEqual(decision["browser_binding"]["browserSession"], "new-session")
        self.assertEqual(after["phase"], "paused")
        self.assertEqual(after["blocks"]["share:" + SHARE_A], self.before["blocks"]["share:" + SHARE_A])
        self.assertEqual(self.journal.operations(), [operation(1, SHARE_A, "submission_unknown")])
        with self.assertRaises(ValueError):
            self.run_takeover(apply=True)

    def test_expired_or_unrelated_or_unsafe_readback_is_rejected(self):
        fields = self.proof["verification_takeover"]
        for key, value in [("account_id_sha256", "display-name-only"), ("episode", "z" * 64),
                           ("original_page_sha256", "c" * 64), ("current_account_verified", False),
                           ("cloud_writes", False), ("challenge_present", True)]:
            with self.subTest(field=key):
                original = fields[key]
                fields[key] = value
                self.store(self.proof_file, self.receipt)
                with self.assertRaises(ValueError):
                    self.run_takeover(apply=True)
                fields[key] = original
        self.proof["observed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat()
        self.store(self.proof_file, self.receipt)
        with self.assertRaises(ValueError):
            self.run_takeover(apply=True)
        self.consent.assert_not_called()
        self.assert_unchanged()

    def test_current_account_readback_does_not_satisfy_formal_old_account_gate(self):
        binding = dsh.read_desktop_binding()
        with self.assertRaisesRegex(ValueError, "只读回执"):
            dsh.verified_readback(self.task_id, self.policy, binding, expected_target=self.target)
        self.proof.pop("account_matches")
        self.store(self.proof_file, self.receipt)
        self.assertEqual(self.run_takeover()["state"], "awaiting_native_confirmation")
        with self.assertRaisesRegex(ValueError, "只读回执"):
            dsh.verified_readback(self.task_id, self.policy, binding, expected_target=self.target)
        self.proof["account_matches"] = True
        self.store(self.proof_file, self.receipt)
        _, ordinary = dsh.verified_readback(self.task_id, self.policy, binding, expected_target=self.target)
        self.assertIs(ordinary["account_matches"], True)
        self.proof["verification_takeover"].pop("current_account_verified")
        self.store(self.proof_file, self.receipt)
        with self.assertRaisesRegex(ValueError, "只读回执"):
            self.run_takeover()
        self.assert_unchanged()

    def test_binding_changed_while_operator_dialog_is_open(self):
        def confirm(*_args, **_kwargs):
            self.proof["verification_takeover"]["account_id_sha256"] = "c" * 64
            self.store(self.proof_file, self.receipt)
            return True

        self.consent.side_effect = confirm
        with self.assertRaisesRegex(ValueError, "确认期间"):
            self.run_takeover(apply=True)
        self.assert_unchanged()

    def test_missing_native_delivery_ack_is_rejected(self):
        (self.root / self.accepted_file).unlink()
        with self.assertRaisesRegex(ValueError, "尚未回证"):
            self.run_takeover(apply=True)
        self.consent.assert_not_called()
        self.assert_unchanged()

    def test_unavailable_share_binds_current_account_and_requires_new_original_readback_to_restore(self):
        fields = self.proof["verification_takeover"]
        fields.update(original_page_accessible=False, original_page_unavailable_reason="ordinary_access_code_required",
                      challenge_present=None)
        self.proof["browser_binding"] = {"browserSession": "observed-browser", "accountTab": "account"}
        self.store(self.proof_file, self.receipt)
        saved = self.run_takeover(apply=True)
        self.assertEqual(saved["state"], "account_bound_hold_retained")
        self.assertFalse(saved["verification_recovered"])
        self.assert_unchanged()
        choice = self.queue._check_evidence(saved["binding_ref"])
        self.assertEqual(choice["account_id_sha256"], "b" * 64)
        self.assertFalse(choice["historical_identity_verified"])
        self.assertEqual(self.run_takeover(apply=True)["binding_ref"], saved["binding_ref"])
        self.consent.assert_called_once()

        self.proof["browser_binding"] = {"browserSession": "other-observed-browser", "accountTab": "account", "panTab": "share"}
        fields.update(original_page_accessible=True, challenge_present=False)
        del fields["original_page_unavailable_reason"]
        self.proof["observed_at"] = datetime.now(timezone.utc).isoformat()
        self.store(self.proof_file, self.receipt)
        self.assertEqual(self.run_takeover()["state"], "ready_to_restore")
        self.assertTrue(self.run_takeover(apply=True)["verification_recovered"])
        self.consent.assert_called_once()
        after = json.loads(self.queue.path.read_bytes())
        self.assertEqual(after["phase"], "paused")
        self.assertEqual(after["blocks"]["share:" + SHARE_A], self.before["blocks"]["share:" + SHARE_A])
        self.assertEqual(self.journal.operations(), [operation(1, SHARE_A, "submission_unknown")])

    def test_unavailable_share_requires_current_official_account_and_preserves_the_hold(self):
        fields = self.proof["verification_takeover"]
        fields.update(original_page_accessible=False, original_page_unavailable_reason="verification_required",
                      challenge_present=True)
        self.proof["browser_binding"] = {"browserSession": "observed-browser", "accountTab": "account"}
        fields["account_evidence"]["basis"] = "profile_nickname"
        self.store(self.proof_file, self.receipt)
        with self.assertRaisesRegex(ValueError, "当前官方账号"):
            self.run_takeover(apply=True)
        self.consent.assert_not_called()
        fields["account_evidence"]["basis"] = "official_oauth_uinfo"
        self.store(self.proof_file, self.receipt)
        self.assertEqual(self.run_takeover(apply=True)["state"], "account_bound_hold_retained")
        fields["account_id_sha256"] = "c" * 64
        self.store(self.proof_file, self.receipt)
        with self.assertRaisesRegex(ValueError, "已选绑定不同"):
            self.run_takeover(apply=True)
        self.consent.assert_called_once()
        self.assert_unchanged()
