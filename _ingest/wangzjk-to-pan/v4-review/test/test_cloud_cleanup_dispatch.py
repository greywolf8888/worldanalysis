"""Isolated protocol tests; fixtures are never sent to a live DSH or business queue."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cloud_cleanup_dispatch as wire


class CloudCleanupWireTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.session = "session-11111111-1111-1111-1111-111111111111"
        self.local = {"project_id": "fixture-project", "resource_version_id": "rv_fixture",
                      "state": "recycled", "authorization_state": "verified_prior_scope",
                      "object": "fixture-original", "retained": ["fixture-body", "fixture-source"],
                      "evidence": "fixture-only-not-real-evidence"}
        self.projection = {"sync_state": "live", "objects_available": True,
                           "object_groups": {"local_originals": [self.local]}}
        local_ref = self.put_projection(self.projection)
        self.result = {"execution_allowed": False, "account_namespace": "uid-" + "a" * 64,
                       "target": "/Worldanalysis", "local_projection_ref": local_ref,
                       "local_projection_sha256": local_ref["sha256"],
                       "account_readback": {"path": "fixture-account", "sha256": "a" * 64},
                       "candidate_evaluation_complete": False, "new_delete_candidates": None,
                       "entries": [{"cloud_root_id": "42", "project_id": "fixture-project",
                                    "resource_version_id": "rv_fixture", "local_candidate": True,
                                    "state": "awaiting_dsh_scope"}]}
        self.core = wire.identity(self.result, self.result["entries"][0], self.projection)
        self.key = wire.digest(self.core)
        self.notifications = []
        self.put(".runtime/v4-storage-audit/cloud-readback-current.json", self.result["account_readback"])
        self.real_validate_basis = wire.validate_basis
        # Only physical preservation extraction is stubbed: the task, separate
        # authorization, attempt/accepted, exact receipt and outcome gates are real.
        for name, value in [("registered_session", self.session), ("validate_basis", self.core),
                            ("current_local_object", self.local)]:
            mock = patch.object(wire, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)

    def put(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()
        path.write_bytes(raw)
        return {"path": relative, "sha256": sha256(raw).hexdigest()}

    def put_projection(self, value):
        raw = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode()
        key = sha256(raw).hexdigest()
        return self.put(wire.CANDIDATES + "local-" + key + ".json", value)

    def notify(self, name):
        self.notifications.append(name)
        task, ref = wire.read_record(self.root, wire.TASKS, name)
        record = {"taskId": name, "sha256": ref["sha256"], "sessionId": self.session,
                  "kind": task["inputs"]["kind"]}
        self.put(wire.DISPATCHES + name + ".attempt.json", record)
        self.put(wire.DISPATCHES + name + ".accepted.json", {**record, "accepted": True})
        return {"accepted": True}

    def advance(self, result=None):
        return wire.advance_cloud_cleanup(self.root, result or self.result, notify=self.notify)

    def receipt(self, phase, proof, state="ready_for_review"):
        name = wire.task_id(self.key, phase)
        task, ref = wire.read_record(self.root, wire.TASKS, name)
        return self.put(wire.RECEIPTS + name + ".json", {
            "schema_version": 1, "record_type": "dsh_receipt", "producer": "dsh", "plan_version": "V4",
            "task_id": name, "task_sha256": ref["sha256"], "session_id": self.session,
            "execution_allowed": task["execution_allowed"], "authorization_ref": task["authorization_ref"],
            "cwd": ".", "state": state, "result": {task["inputs"]["kind"]: proof}})

    def qualified_review(self, **changes):
        if "observed_at" in changes:
            with patch.object(wire, "now", return_value=changes["observed_at"]):
                self.advance()
        else:
            self.advance()
        evidence = self.put("_exchange/dsh/cloud-cleanup/fixture/review.json", {
            "candidate_identity": self.core, "evidence_class": "normal_dsh_browser_readback",
            "unchanged_scope_basis": "Isolated protocol fixture; no real business observation."})
        proof = {"candidate_identity": self.core, "evidence_class": "normal_dsh_browser_readback",
                 "observed_at": wire.now(), "cloud_submissions": 0, "direct_parent_only": True,
                 "cloud_subdirectories_entered_or_listed": False, "account_matches": True,
                 "target_verified": True, "current_official_challenge_visible": False,
                 "mother_is_same_preserved_version": True, "no_unpreserved_changes_proven": True,
                 "scope_evidence_ref": evidence, **changes}
        self.receipt("review", proof)
        return proof

    def authorize(self, **changes):
        return self.put(wire.DECISIONS + "cloud-cleanup-" + self.key[:40] + ".json", {
            "schema_version": 1, "record_type": "course_cloud_cleanup_authorization", "actor": "user",
            "decision": "approve", "operation": "recycle_one_exact_course_mother", "execution_allowed": True,
            "candidate_identity": self.core, "session_id": self.session, "permanent_delete": False,
            "empty_recycle_bin": False, "human_message_ref": "isolated fixture authorization, not user consent", **changes})

    def test_unknown_identity_or_no_qualified_object_never_creates_task_or_notifies(self):
        result = {**self.result, "entries": [{"cloud_root_id": "42", "state": "needs_identity", "local_candidate": False}]}
        self.assertEqual(self.advance(result)["entries"][0]["state"], "needs_identity")
        result.update(entries=[], new_delete_candidates=0, candidate_evaluation_complete=True)
        self.assertEqual(self.advance(result)["new_delete_candidates"], 0)
        self.assertFalse((self.root / wire.TASKS).exists())
        self.assertEqual(self.notifications, [])

    def test_stable_offer_is_not_notified_twice_and_candidate_flag_stays_readonly(self):
        self.advance()
        first = list((self.root / wire.TASKS).glob("*.json"))[0].read_bytes()
        self.advance()
        self.assertEqual(len(self.notifications), 1)
        self.assertEqual(list((self.root / wire.TASKS).glob("*.json"))[0].read_bytes(), first)
        self.assertFalse(self.result["execution_allowed"])

    def test_scope_success_without_independent_delete_authority_only_waits(self):
        self.qualified_review()
        row = self.advance()["entries"][0]
        self.assertEqual(row["state"], "awaiting_authorization")
        self.assertEqual(len(self.notifications), 1)
        self.assertFalse((self.root / wire.TASKS / (wire.task_id(self.key, "recycle") + ".json")).exists())

    def test_partial_scope_followup_is_terminal_for_same_evidence_without_repeated_model_wake(self):
        self.advance()
        self.receipt("review", {"candidate_identity": self.core}, state="needs_followup")
        for _ in range(3):
            self.assertEqual(self.advance()["entries"][0]["state"], "awaiting_dsh_scope")
        self.assertEqual(len(self.notifications), 1)

    def test_transport_authority_cannot_authorize_recycle(self):
        self.qualified_review()
        self.authorize(record_type="download_authorization", operation="download")
        self.assertEqual(self.advance()["entries"][0]["state"], "needs_reconcile")
        self.assertEqual(len(self.notifications), 1)

    def test_unknown_operation_result_keeps_original_fence_and_does_not_resend(self):
        self.qualified_review()
        self.authorize()
        self.advance()
        name = wire.task_id(self.key, "recycle")
        (self.root / wire.DISPATCHES / (name + ".accepted.json")).unlink()
        self.assertEqual(self.advance()["entries"][0]["state"], "result_unknown")
        self.assertEqual(len(self.notifications), 2)

    def test_old_or_wrong_candidate_receipt_cannot_advance_current_candidate(self):
        self.qualified_review(candidate_identity={**self.core, "resource_version_id": "rv_old"})
        self.authorize()
        self.assertEqual(self.advance()["entries"][0]["state"], "needs_reconcile")
        self.assertEqual(len(self.notifications), 1)

    def test_late_valid_authority_refreshes_expired_scope_once_then_uses_same_operation(self):
        old = self.qualified_review(observed_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
        auth = self.authorize()
        first = self.advance()
        successor_phase = wire.refresh_phase(auth, self.result["account_readback"])
        self.assertEqual(first["entries"][0]["task_ref"]["path"], wire.TASKS + wire.task_id(self.key, successor_phase) + ".json")
        self.assertEqual(len(self.notifications), 2)
        self.advance()
        self.assertEqual(len(self.notifications), 2)
        original, original_ref = wire.read_record(self.root, wire.TASKS, wire.task_id(self.key, "review"))
        original_receipt, _ = wire.bound_receipt(self.root, original, original_ref)
        self.receipt(successor_phase, {**old, "observed_at": wire.now()})
        self.advance()
        self.assertEqual(self.notifications[-1], wire.task_id(self.key, "recycle"))
        self.assertEqual(len(list((self.root / wire.DECISIONS).glob("cloud-cleanup-*.json"))), 1)
        current_original, _ = wire.bound_receipt(self.root, original, original_ref)
        self.assertEqual(current_original, original_receipt)

    def test_expired_successor_waits_quietly_until_genuine_new_account_observation(self):
        old = self.qualified_review(observed_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
        auth = self.authorize()
        past = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
        with patch.object(wire, "now", return_value=past):
            self.advance()
        phase = wire.refresh_phase(auth, self.result["account_readback"])
        self.receipt(phase, {**old, "observed_at": past})
        for _ in range(2):
            self.assertEqual(self.advance()["state"], "awaiting_fresh_scope")
        self.assertEqual(len(self.notifications), 2)
        changed = {**self.result, "account_readback": {"path": "fixture-genuine-new-account-observation", "sha256": "b" * 64}}
        self.put(".runtime/v4-storage-audit/cloud-readback-current.json", changed["account_readback"])
        self.advance(changed)
        self.advance(changed)
        self.assertEqual(len(self.notifications), 3)
        self.assertEqual(len(list((self.root / wire.TASKS).glob("*-recycle.json"))), 0)

    def test_verified_outcome_survives_parent_removal_and_account_switch_is_separate(self):
        self.qualified_review()
        self.authorize()
        self.advance()
        name = wire.task_id(self.key, "recycle")
        reserved = wire.reserve_operation(self.root, name)
        self.assertEqual(reserved["state"], "start_once")
        repeated = wire.reserve_operation(self.root, name)
        self.assertEqual(repeated["state"], "reconcile_existing_only")
        evidence = self.put("_exchange/dsh/cloud-cleanup/fixture/recycle.json", {
            "candidate_identity": self.core, "parent_same_id_present": False, "recycle_bin_same_id_present": True})
        self.receipt("recycle", {"candidate_identity": self.core, "evidence_class": "normal_dsh_browser_readback",
                     "operation_reservation_ref": reserved["operation_reservation_ref"],
                     "operation_state": "recycled_verified_exact_id", "cloud_submissions": 1,
                     "parent_same_id_present": False, "recycle_bin_same_id_present": True,
                     "cloud_subdirectories_entered_or_listed": False, "permanent_delete_attempted": False,
                     "recycle_bin_emptied": False, "recycle_readback_ref": evidence})
        self.assertEqual(self.advance()["recycled_count"], 1)
        absent = {**self.result, "entries": [], "new_delete_candidates": 0, "candidate_evaluation_complete": True}
        self.assertEqual(self.advance(absent)["recycled_count"], 1)
        switched = {**absent, "account_namespace": "uid-" + "b" * 64}
        self.assertEqual(self.advance(switched)["recycled_count"], 0)
        self.assertEqual(len(self.notifications), 2)
        self.assertEqual(len(list((self.root / wire.CANDIDATES).glob("*/processed-*.json"))), 1)
        query = {"account_namespace": self.core["account_namespace"], "target": self.core["target"],
                 "cloud_root_id": self.core["cloud_root_id"], "resource_version_id": self.core["resource_version_id"],
                 "project_id": self.core["project_id"]}
        with patch.object(wire, "current_local_object", side_effect=AssertionError("history lookup must not read media")):
            prior = wire.processed_cloud_identity(self.root, **query)
        self.assertEqual(prior["original_operation_id"], name)
        self.assertTrue(prior["prevent_unchanged_reacquisition"])
        self.assertIsNone(wire.processed_cloud_identity(self.root, **{**query, "resource_version_id": "rv_other"}))
        with patch.object(wire, "current_local_object", side_effect=ValueError("later user edit")):
            changed = self.advance(absent)
        self.assertEqual(changed["recycled_count"], 1)
        self.assertEqual(changed["entries"][0]["local_preservation_current"], "needs_reconcile")

    def test_another_projects_change_does_not_change_object_operation_identity(self):
        original = deepcopy(self.projection)
        original["object_groups"]["local_originals"].append({"project_id": "another", "state": "retain"})
        self.assertEqual(wire.identity(self.result, self.result["entries"][0], original), self.core)

    def test_changed_current_account_is_rejected_even_with_pinned_old_local_projection(self):
        inputs = {"kind": wire.REVIEW, "candidate_identity": self.core,
                  "local_projection_ref": self.result["local_projection_ref"],
                  "local_projection_sha256": self.result["local_projection_sha256"],
                  "account_readback_ref": self.result["account_readback"]}
        with patch.object(wire, "current_candidates", return_value={**self.result, "account_namespace": "uid-" + "b" * 64}):
            with self.assertRaisesRegex(ValueError, "当前云账号"):
                self.real_validate_basis(self.root, inputs)

    def test_explicit_or_unexplained_notification_rejection_is_recorded_not_retried(self):
        calls = []
        def rejected(name):
            calls.append(name)
            raise ValueError("blocked by policy")
        first = wire.advance_cloud_cleanup(self.root, self.result, notify=rejected)
        second = wire.advance_cloud_cleanup(self.root, self.result, notify=rejected)
        self.assertEqual(first["state"], "dispatch_rejected")
        self.assertEqual(second["state"], "dispatch_rejected")
        self.assertEqual(len(calls), 1)
        saved = list((self.root / wire.DISPATCHES).glob("*-notification-rejected.json"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(json.loads(saved[0].read_text())["returned_error"], "blocked by policy")

    def test_notification_transport_loses_return_after_attempt_is_not_sent_again(self):
        calls = []
        def unknown(name):
            calls.append(name)
            task, ref = wire.read_record(self.root, wire.TASKS, name)
            self.put(wire.DISPATCHES + name + ".attempt.json", {
                "taskId": name, "sha256": ref["sha256"], "sessionId": self.session,
                "kind": task["inputs"]["kind"]})
            raise TimeoutError("fixture transport outcome unknown")
        for _ in range(2):
            actual = wire.advance_cloud_cleanup(self.root, self.result, notify=unknown)
            self.assertEqual(actual["state"], "result_unknown")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
