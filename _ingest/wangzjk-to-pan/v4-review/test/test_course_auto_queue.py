from contextlib import closing
import os
from pathlib import Path
import sqlite3
from subprocess import CompletedProcess, TimeoutExpired
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import course_auto_queue as queue


class CourseAutoQueue(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        self.manifest = self.workspace / "batch.json"
        self.manifest.touch()
        self.thread = "11111111-1111-4111-8111-111111111111"
        self.queue_id = "22222222-2222-4222-8222-222222222222"
        self.config = {"group_id": "group", "thread_id": self.thread, "model": "gpt-6.2-sol",
                       "reasoning_effort": "ultra"}
        self.request = {"record_id": "request", "items": [{"queue_item_id": "item",
                        "resource_version_id": "version"}]}
        self.second_request = {"record_id": "second", "items": [{"queue_item_id": "other",
                               "resource_version_id": "second-version"}]}
        self.intake = {"record_type": "local_intake", "state": "matched", "producer": "codex-course",
                       "queue_item_id": "item", "resource_version_id": "version", "analysis_ready": True,
                       "download_complete": True, "download_receipt_ref": {"sha256": "receipt"},
                       "local_project_id": "project", "batch_id": "child", "files": [{"file": "lesson.mp4"}]}
        order = {"queue_item_id": "item", "resource_version_id": "version", "batch_id": "child"}
        self.row = {"status": queue.PENDING, "ready_at": "ready", "id": "project", "sequence": 4,
                    "metadata": self.intake["files"], "v4_order": order}
        self.selection = {**self.row, "manifest": self.manifest.as_posix()}
        self.identity = {"request_id": "request", "queue_item_id": "item", "resource_version_id": "version",
                         "local_project_id": "project", "manifest": str(self.manifest), "sequence": 4,
                         "intake_ref": {"sha256": "intake"}}

    def candidates(self, *, paused=False):
        original = queue.read_record

        def read(workspace, prefix, record_id, **kwargs):
            if prefix == queue.REQUESTS:
                return (self.request, {"sha256": "request"}) if record_id == "request" else (
                    self.second_request, {"sha256": "second"}
                )
            if prefix == queue.INTAKE:
                return (self.intake, {"sha256": "intake"}) if record_id == "item" else (None, None)
            return original(workspace, prefix, record_id, **kwargs)

        group = {"requests": [self.request, self.second_request],
                 "request_refs": [{"sha256": "request"}, {"sha256": "second"}]}
        binding = {"state": "observed", "layout": "unified_version_container", "manifest": self.manifest}
        with (patch.object(queue, "read_record", side_effect=read),
              patch.object(queue, "bound_group", return_value=(group, {})),
              patch.object(queue, "batch_control_status", return_value={"paused": paused}),
              patch.object(queue, "read_bindings", return_value=("observed", [binding])),
              patch.object(queue, "read_object", return_value={"projects": [self.row]})):
            return queue.candidates(self.workspace, self.config)[0]

    def test_only_exact_complete_ready_item_while_partner_has_no_intake(self):
        self.assertIn("item", self.candidates())
        self.assertFalse(self.candidates(paused=True))
        self.intake["download_complete"] = False
        self.assertFalse(self.candidates())
        self.intake["download_complete"] = True
        for status in ("待补原件", "已分析（核心待补）", "已验收（配套待补）", "处理中"):
            with self.subTest(status=status):
                self.row["status"] = status
                self.assertFalse(self.candidates())
        self.row["status"] = queue.PENDING
        self.row["v4_order"]["resource_version_id"] = "other"
        self.assertFalse(self.candidates())

    def test_another_global_item_or_active_claim_does_not_queue(self):
        pending = self.candidates()
        with patch.object(queue, "bound_codex") as codex:
            for selection in (None, {**self.selection, "status": "处理中"},
                              {**self.selection, "id": "another-project"}):
                self.assertEqual("not_selected", queue.enqueue(self.workspace, self.config, pending, selection))
            codex.assert_not_called()

    def test_actual_queue_result_and_restart_do_not_resend(self):
        pending = self.candidates()
        output = f"Queued message {self.queue_id} for thread {self.thread}.\n"
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", side_effect=lambda *_: (self.candidates_without_patch(pending), ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue.subprocess, "run", return_value=CompletedProcess([], 0, output)) as run):
            self.assertEqual("queued", queue.enqueue(self.workspace, self.config, pending, self.selection))
            self.assertEqual("changed", queue.enqueue(self.workspace, self.config, pending, self.selection))
            run.assert_called_once()
            self.assertNotIn("--resume", run.call_args.args[0])
        offer_id = pending["item"][0]
        self.assertFalse(self.candidates())
        receipt, _ = queue.read_record(self.workspace, queue.OFFERS, offer_id + "-queue")
        self.assertEqual(self.queue_id, receipt["queue_id"])

    def candidates_without_patch(self, pending):
        reserved, _ = queue.read_record(self.workspace, queue.OFFERS, pending["item"][0], missing=True)
        return {} if reserved else pending

    def test_timeout_keeps_same_version_reserved_even_if_intake_updates(self):
        pending = self.candidates()
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue.subprocess, "run", side_effect=TimeoutExpired("codex", 20))):
            self.assertEqual("queue_result_unknown", queue.enqueue(self.workspace, self.config, pending, self.selection))
        self.intake["files"] = [{"file": "lesson.mp4"}, {"file": "new.pdf"}]
        self.row["metadata"] = self.intake["files"]
        self.assertFalse(self.candidates())
        self.row["history"] = [{"status": "待补原件", "last_changed": "2026-12-02T14:50:00+08:00"}]
        self.assertIn("item", self.candidates())

    def test_configuration_rejects_changed_formal_role(self):
        config = {**self.config, "enabled": True}
        with (patch.object(queue, "read_record", return_value=(config, {})),
              patch.object(queue, "read_object", return_value={"analysis_thread": self.thread,
                                                               "continuous_goal_thread": "another"})):
            with self.assertRaises(ValueError):
                queue.configuration(self.workspace)

    def test_model_check_accepts_the_same_windows_directory_with_extended_prefix(self):
        home = self.workspace / ".codex"
        home.mkdir()
        database = home / "state.db"
        executable = self.workspace / "codex.exe"
        executable.touch()
        cwd = str(self.workspace)
        if os.name == "nt":
            cwd = "\\\\?\\" + cwd
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("CREATE TABLE threads (id, cwd, archived, model_provider, model, reasoning_effort)")
            connection.execute("INSERT INTO threads VALUES (?, ?, 0, 'openai', 'gpt-6.2-sol', 'ultra')",
                               (self.thread, cwd))
        config = {**self.config, "codex_exe": str(executable), "state_db": str(database)}
        with patch.object(Path, "home", return_value=self.workspace), patch.object(queue.os, "environ", {}):
            self.assertEqual(executable, queue.bound_codex(self.workspace, config))
            with self.assertRaises(ValueError):
                queue.bound_codex(self.workspace, {**config, "reasoning_effort": "low"})


if __name__ == "__main__":
    unittest.main()
