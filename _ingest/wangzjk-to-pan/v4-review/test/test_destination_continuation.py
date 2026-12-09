"""A new destination changes transport, leaving the original group and course fixed."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cloud_destination_readback import BINDING, KIND, check_prefix, inputs
from destination_continuation import continuation_id, continue_destination
from grouped_acquisition import (GROUPS, bound_group, effective_members, group_identity, group_status,
                                 submit_analysis_batch, website_capacity_policy)
from transfer_requests import (
    ACTIONS, DECISIONS, DISPATCHES, RECEIPTS, REQUESTS, TASKS, base_record, batch_control_status,
    publish_record, publish_submitted_request, ranked_task_id, read_record, request_status, saved_request, task_record,
    validate_elastic_capacity,
)
from catalog_model import now


SESSION = "session-11111111-1111-4111-8111-111111111111"
MESSAGE = "msg_7a9df8db-b8e2-4fdd-a0bb-7bf6b859a86e"
OLD = "/apps/old"
NEW = "/apps/new"


class DestinationContinuationTests(unittest.TestCase):
    def setUp(self):
        self.prepare_fixture()

    def prepare_fixture(self, *, website_capacity=False):
        fixture = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name).resolve()
        self.timestamp = now()
        self.item = {"item_rank": 1, "site_id": "wangzjk.com", "article_id": "166540", "article_revision": "first",
                     "resource_version_id": "rv_" + "a" * 64, "queue_item_id": "draft_" + "a" * 64}
        self.original_id = "transfer-" + "a" * 40
        self.group_id = group_identity("b" * 64, 1, ["review"], [self.item["resource_version_id"]])
        self.original = {**base_record("transfer_request", self.original_id, "await_dsh_scope", self.timestamp),
                         "acquisition_group_id": self.group_id, "receive_target": OLD, "transport_first": True,
                         "order_mode": "strict", "items": [self.item], "review_id": "review", "selection_sha256": "c" * 64,
                         "draft_revision": 1, "snapshot_id": "b" * 64, "intake_binding": {"root": "g-relative"}}
        if website_capacity:
            self.item.update(source_id=None, source_revision=None)
            review = {"event_id": "review", "created_at": self.timestamp, "revision": 1, "order_mode": "strict",
                      "selection_sha256": "c" * 64, "items": [self.item]}
            destination = {"receive_target": OLD, "intake_binding": {"root": "g-relative", "version_id": "fixture",
                                                                     "layout": "unified_version_container"}}
            result = submit_analysis_batch(self.root, [review], "b" * 64, confirmed_destination=destination,
                                           draft_tail=None, draft_order_sha256="f" * 64, website_submission=True,
                                           analysis_consumer={"thread_id": "11111111-1111-4111-8111-111111111111",
                                                              "model": "fixture", "reasoning_effort": "low"})
            self.group_id = result["group_id"]
            self.group, self.group_ref = bound_group(self.root, self.group_id)
            self.original, self.original_ref = self.group["requests"][0], self.group["request_refs"][0]
            self.original_id = self.original["record_id"]
        else:
            publish_submitted_request(self.root, self.original)
            _, self.original_ref = read_record(self.root, REQUESTS, self.original_id)
            self.group = {**base_record("grouped_acquisition", self.group_id, "prepared", self.timestamp),
                          "snapshot_id": "b" * 64, "draft_revision": 1,
                          "resource_version_ids": [self.item["resource_version_id"]],
                          "requests": [self.original], "request_refs": [self.original_ref]}
            self.group_ref = publish_record(self.root, GROUPS, self.group_id, self.group)
        old_scope = self.original_id + "-scope"
        _, self.scope_ref = read_record(self.root, TASKS, old_scope)
        self.dispatch(old_scope, self.scope_ref["sha256"], "dedicated_transfer_readback")
        self.receipt(old_scope, self.scope_ref, "needs_followup", "dedicated_transfer_readback", {
            "acquisition_scope": "project_folder", "transfer_request_ref": self.original_ref,
            "target": OLD, "observed_at": now(), "cloud_submissions": 0, "evidence_class": "normal_dsh_browser_readback",
            "item_results": [{**self.item, "project_folder_visible": True, "root_count": 1,
                              "source_root_id": "123", "canonical_share_sha256": "d" * 64}],
        })
        binding = self.root / BINDING
        binding.parent.mkdir(parents=True)
        binding.write_text(json.dumps({"schema_version": 2, "project_path": ".", "purpose": "read_only_preflight",
                                       "session_id": SESSION}), encoding="utf-8")
        journal = self.root / "_ingest/wangzjk-to-pan/state/journal.json"
        journal.parent.mkdir(parents=True)
        journal.write_text(json.dumps({"schema": "wangzjk-to-pan.journal.v1", "revision": 1,
                                       "target": None, "operations": {}}), encoding="utf-8")
        self.candidate = check_prefix(NEW) + "f" * 32
        candidate_ref = publish_record(self.root, TASKS, self.candidate, task_record(self.candidate, now(), inputs(NEW)))
        self.dispatch(self.candidate, candidate_ref["sha256"], KIND)
        self.receipt(self.candidate, candidate_ref, "ready_for_review", KIND, {
            "target": NEW, "observed_at": now(), "evidence_class": "normal_dsh_browser_readback", "cloud_submissions": 0,
            "cloud_subdirectories_entered_or_listed": False, "legacy_queue_changed": False,
            "target_readback_verified": True, "account_logged_in": True, "account_matches": True,
            "current_official_challenge_visible": False,
            "browser_binding": {"browserSession": "browser-fixture", "accountTab": "tab-fixture"},
        })

    def dispatch(self, task, sha, kind):
        directory = self.root / DISPATCHES
        directory.mkdir(parents=True, exist_ok=True)
        report = {"taskId": task, "sessionId": SESSION, "sha256": sha, "kind": kind, "at": now()}
        (directory / (task + ".attempt.json")).write_text(json.dumps(report), encoding="utf-8")
        (directory / (task + ".accepted.json")).write_text(json.dumps({**report, "accepted": True}), encoding="utf-8")

    def receipt(self, task, ref, state, kind, proof):
        publish_record(self.root, RECEIPTS, task, {
            "schema_version": 1, "plan_version": "V4", "record_type": "dsh_receipt", "producer": "dsh",
            "task_id": task, "task_sha256": ref["sha256"], "session_id": SESSION, "state": state,
            "execution_allowed": False, "cwd": ".", "result": {kind: proof},
        })

    def resume(self, **changes):
        fields = {"workspace": self.root, "group_id": self.group_id, "request_id": self.original_id,
                  "destination": NEW, "readback_id": self.candidate, "user_message": MESSAGE, "confirmed_at": self.timestamp}
        return continue_destination(**{**fields, **changes})

    def test_continuation_reopens_transport_once_without_changing_group_or_queue(self):
        replacement = self.resume()
        self.assertNotEqual(replacement["record_id"], self.original_id)
        self.assertEqual(replacement["items"], [self.item])
        self.assertEqual(replacement["intake_binding"], self.original["intake_binding"])
        self.assertEqual(replacement["receive_target"], NEW)
        self.assertFalse(replacement["execution_allowed"])
        self.assertEqual(read_record(self.root, REQUESTS, self.original_id), (self.original, self.original_ref))
        self.assertEqual(bound_group(self.root, self.group_id), (self.group, self.group_ref))
        self.assertTrue(batch_control_status(self.root, self.original_id)["paused"])
        self.assertEqual(effective_members(self.root, self.group)[0][0], replacement)
        self.assertEqual(group_status(self.root, self.group_id)["items"][0]["request_id"], replacement["record_id"])
        self.assertEqual(request_status(self.root, replacement["record_id"])["state"], "await_dsh_scope")
        self.assertEqual(saved_request(self.root, 1, "strict", [self.item["resource_version_id"]],
                                       transport_first=True, acquisition_group_id=self.group_id), self.original_id)
        self.assertEqual(self.resume(), replacement)
        self.assertFalse((self.root / DECISIONS).exists())

    def test_refuses_unverified_directory_or_formal_attempt_without_pausing_original(self):
        with self.assertRaisesRegex(ValueError, "同一目标核对"):
            self.resume(destination="/apps/different")
        before = self.root / DISPATCHES / (ranked_task_id(self.original_id, 1) + ".native-followup-attempt.json")
        before.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已有正式尝试"):
            self.resume()
        self.assertFalse(batch_control_status(self.root, self.original_id)["paused"])

    def test_website_capacity_follows_only_the_verified_replacement(self):
        self.prepare_fixture(website_capacity=True)
        old_scope = read_record(self.root, TASKS, self.original_id + "-scope")
        with patch('grouped_acquisition.ensure_members', side_effect=RuntimeError('interrupted before scope')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted before scope'):
                self.resume()
        continuation, continuation_ref = read_record(self.root, ACTIONS, continuation_id(self.group_id))
        replacement, replacement_ref = effective_members(self.root, self.group)[0]
        scope_id = replacement["record_id"] + "-scope"
        self.assertFalse((self.root / TASKS / (scope_id + ".json")).exists())
        self.assertEqual(group_status(self.root, self.group_id)["state"], "prepare_pending")
        self.assertEqual(self.resume(), replacement)
        self.assertEqual(continuation["replacement_request_ref"], replacement_ref)
        scope, _ = read_record(self.root, TASKS, scope_id)
        policy_ref = scope["inputs"]["capacity_policy_ref"]
        policy = validate_elastic_capacity(self.root, replacement_ref, policy_ref)
        self.assertEqual(policy["analysis_plan_ref"], self.group_ref)
        self.assertEqual(policy["destination_continuation_ref"], continuation_ref)
        self.assertFalse(policy["execution_allowed"])
        self.assertIsNone(scope["authorization_ref"])
        self.assertEqual(read_record(self.root, TASKS, self.original_id + "-scope"), old_scope)
        self.assertEqual(request_status(self.root, replacement["record_id"])["state"], "await_dsh_scope")

        forged_id = "transfer-" + "e" * 40
        forged = {**replacement, "record_id": forged_id}
        forged_ref = publish_record(self.root, REQUESTS, forged_id, forged)
        self.assertIsNone(website_capacity_policy(self.root, self.group, self.group_ref, forged, forged_ref))
        old_formal = self.root / DISPATCHES / (ranked_task_id(self.original_id, 1) + ".native-attempt.json")
        old_formal.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已有正式尝试"):
            validate_elastic_capacity(self.root, replacement_ref, policy_ref)
