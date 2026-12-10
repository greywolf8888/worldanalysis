"""Bound review notifications use the existing queue; fixtures never enter the real workspace."""

from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import course_auto_queue as queue
import production_bridge


class CourseReviewReady(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.config = {"thread_id": "11111111-1111-4111-8111-111111111111",
                       "model": "gpt-6.2-sol", "reasoning_effort": "ultra"}
        self.package = self.workspace / "整理结果/package"
        self.work = self.package / ".course/work"
        self.work.mkdir(parents=True)
        self.receipt = self.workspace / ".runtime/independent-fact-reviews" / ("a" * 64 + ".json")
        self.receipt.parent.mkdir(parents=True)
        self.tester = "22222222-2222-4222-8222-222222222222"
        self.body = "b" * 64
        self.request = self.work / "独立事实核验待查.json"
        self.request.write_text(json.dumps({"receipt_path": str(self.receipt), "body_sha256": self.body}), encoding="utf-8")
        self.receipt.write_text(json.dumps({"decision": "通过", "body_sha256": self.body,
            "reviewer": {"thread_id": self.tester, "role": "测试agent"}}), encoding="utf-8")
        status = self.workspace / queue.PRODUCTION
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"analysis_thread": self.config["thread_id"], "test_thread": self.tester}), encoding="utf-8")
        self.row = {"id": "c" * 64, "sequence": 8, "source_sha256": "d" * 64}
        self.registration = (self.row, self.workspace / "batch.json", self.workspace / "source", self.package, None)
        self.stage = production_bridge.CourseReviewStage("archive_pending", datetime(2026, 12, 10, tzinfo=timezone.utc))

    def candidate(self):
        with (patch.object(production_bridge, "current_registration", return_value=self.registration),
              patch.object(production_bridge, "bound_course_review_stage", return_value=self.stage)):
            return queue.review_ready_candidate(self.workspace, self.config)

    def test_same_current_approval_notifies_once_without_inspecting_tester_chat(self):
        candidate = self.candidate()
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "review_ready_candidate", return_value=candidate),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue_message", return_value=("queued", "actual-queue-id")) as send):
            self.assertEqual(queue.dispatch_review_ready(self.workspace), "queued")
            self.assertEqual(queue.dispatch_review_ready(self.workspace), "already_reserved")
            send.assert_called_once()
            self.assertEqual(send.call_args.args[2], self.config["thread_id"])
            self.assertIn("不等待其聊天", send.call_args.args[3])
            first, _ = queue.read_record(self.workspace, queue.OFFERS, candidate["record_id"])
            self.assertEqual(first["receipt_ref"], candidate["receipt_ref"])
            self.assertEqual(first["execution_allowed"], False)

    def test_unknown_queue_result_is_held_and_known_no_effect_has_one_bounded_retry(self):
        candidate = self.candidate()
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "review_ready_candidate", return_value=candidate),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue_message", return_value=(queue.UNKNOWN, None)) as send):
            self.assertEqual(queue.dispatch_review_ready(self.workspace), queue.UNKNOWN)
            self.assertEqual(queue.dispatch_review_ready(self.workspace), "already_reserved")
            self.assertEqual(send.call_count, 1)
        # A different genuine approval identity has its own finite send history.
        self.receipt.write_text(self.receipt.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        next_candidate = self.candidate()
        self.assertNotEqual(next_candidate["record_id"], candidate["record_id"])
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "review_ready_candidate", return_value=next_candidate),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue_message", return_value=(queue.NO_EFFECT, None)) as send):
            self.assertEqual(queue.dispatch_review_ready(self.workspace), queue.NO_EFFECT)
            self.assertEqual(queue.dispatch_review_ready(self.workspace), queue.NO_EFFECT)
            self.assertEqual(queue.dispatch_review_ready(self.workspace), "already_reserved")
            self.assertEqual(send.call_count, 2)

    def test_late_approval_or_changed_candidate_never_dispatches_newer_work(self):
        candidate = self.candidate()
        self.request.write_text(json.dumps({"receipt_path": str(self.receipt), "body_sha256": "e" * 64}), encoding="utf-8")
        with (patch.object(production_bridge, "current_registration", return_value=self.registration),
              patch.object(production_bridge, "bound_course_review_stage", return_value=self.stage)):
            with self.assertRaisesRegex(ValueError, "同版通过"):
                queue.review_ready_candidate(self.workspace, self.config)
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "review_ready_candidate", side_effect=[candidate, None]),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue_message") as send):
            self.assertEqual(queue.dispatch_review_ready(self.workspace), "changed")
            send.assert_not_called()
            self.assertFalse((self.workspace / queue.OFFERS / (candidate["record_id"] + ".json")).exists())

    def test_formal_adoption_is_quiet_and_real_new_candidate_has_new_identity(self):
        first = self.candidate()
        with patch.object(production_bridge, "current_registration", return_value=None):
            self.assertIsNone(queue.review_ready_candidate(self.workspace, self.config))
        for path in (self.request, self.receipt):
            path.write_text(path.read_text(encoding="utf-8").replace(self.body, "e" * 64), encoding="utf-8")
        second = self.candidate()
        self.assertNotEqual(first["record_id"], second["record_id"])

    def test_worker_busy_waits_and_unchanged_watch_does_not_repeat_full_read(self):
        candidate = self.candidate()
        launch = Mock(return_value=True)
        server = SimpleNamespace(path_workspace=self.workspace, start_course_worker=launch,
                                 course_worker=Mock(poll=Mock(return_value=None)))
        with patch.object(queue, "review_ready_candidate") as inspect:
            self.assertFalse(queue.start_review_due(server))
            self.assertEqual(server.course_review_state, "waiting_local_worker")
            inspect.assert_not_called(); launch.assert_not_called()
        server.course_worker = None
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "review_watch_paths", return_value=(self.request, self.receipt)),
              patch.object(queue, "review_ready_candidate", return_value=candidate) as inspect):
            self.assertTrue(queue.start_review_due(server))
            self.assertFalse(queue.start_review_due(server))
            inspect.assert_called_once(); launch.assert_called_once()
            self.assertEqual(server.course_worker_kind, "review_ready")

    def test_review_worker_failure_does_not_delay_unrelated_analysis_queue(self):
        server = SimpleNamespace(path_workspace=self.workspace, course_worker_kind="review_ready",
                                 course_worker=Mock(poll=Mock(return_value=queue.RETRY_LATER)))
        with patch.object(queue, "configuration", return_value=None), patch.object(queue, "monotonic", return_value=100):
            self.assertFalse(queue.start_due(server))
        self.assertEqual(server.course_review_retry_at, 100 + queue.CHECK_AGAIN)
        self.assertFalse(hasattr(server, "course_queue_retry_at"))


if __name__ == "__main__":
    unittest.main()
