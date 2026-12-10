from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import course_auto_queue as queue


class CourseAutoQueue(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name).resolve()
        self.manifest = self.workspace / "batch.json"
        self.manifest.touch()
        self.source = self.workspace / "分析目标下载地址/储存"
        self.project_name = "课程母目录"
        self.thread = "11111111-1111-4111-8111-111111111111"
        self.queue_id = "22222222-2222-4222-8222-222222222222"
        self.config = {"group_id": "group", "thread_id": self.thread, "model": "gpt-6.2-sol",
                       "reasoning_effort": "ultra"}
        self.request = {"record_id": "request", "items": [{"queue_item_id": "item",
                        "resource_version_id": "version", "item_rank": 1}]}
        self.second_request = {"record_id": "second", "items": [{"queue_item_id": "other",
                               "resource_version_id": "second-version", "item_rank": 1}]}
        self.group = {"record_id": "group", "requests": [self.request, self.second_request],
                      "request_refs": [{"sha256": "request"}, {"sha256": "second"}]}
        registered = patch.object(queue, "bound_group", return_value=(self.group, {}))
        registered.start()
        self.addCleanup(registered.stop)
        self.intake = {"record_type": "local_intake", "state": "matched", "producer": "codex-course",
                       "queue_item_id": "item", "resource_version_id": "version", "analysis_ready": True,
                       "download_complete": True, "download_receipt_ref": {"sha256": "receipt"},
                       "source_folder": (self.source / "version" / self.project_name).relative_to(self.workspace).as_posix(),
                       "local_project_id": "project", "batch_id": "child", "files": [{"file": "lesson.mp4"}]}
        order = {"queue_item_id": "item", "resource_version_id": "version", "batch_id": "child"}
        self.row = {"status": queue.PENDING, "ready_at": "ready", "id": "project", "sequence": 4,
                    "name": "version/" + self.project_name, "project_name": self.project_name,
                    "metadata": self.intake["files"], "v4_order": order}
        self.selection = {**self.row, "manifest": self.manifest.as_posix()}
        self.identity = {"request_id": "request", "queue_item_id": "item", "resource_version_id": "version",
                         "local_project_id": "project", "manifest": str(self.manifest), "sequence": 4,
                         "intake_ref": {"sha256": "intake"}}

    def candidates(self, *, paused=False, group_id=None, config=None):
        original = queue.read_record

        def read(workspace, prefix, record_id, **kwargs):
            if prefix == queue.REQUESTS:
                return (self.request, {"sha256": "request"}) if record_id == "request" else (
                    self.second_request, {"sha256": "second"}
                )
            if prefix == queue.INTAKE:
                return (self.intake, {"sha256": "intake"}) if record_id == "item" else (None, None)
            return original(workspace, prefix, record_id, **kwargs)

        group_id = group_id or self.config["group_id"]
        groups = {self.config["group_id"]: {"record_id": self.config["group_id"], "requests": [], "request_refs": []}, group_id: self.group}
        binding = {"state": "observed", "layout": "unified_version_container", "manifest": self.manifest, "source": self.source.as_posix()}
        with (patch.object(queue, "read_record", side_effect=read),
              patch.object(queue, "bound_group", side_effect=lambda _, name: (groups[name], {})),
              patch.object(queue, "configured_group_ids", return_value=tuple(groups)),
              patch.object(queue, "batch_control_status", return_value={"paused": paused}),
              patch.object(queue, "read_bindings", return_value=("observed", [binding])),
              patch.object(queue, "read_object", return_value={"dispatch_layout": "unified_version_container", "source": self.source.as_posix(), "projects": [self.row]})):
            return queue.candidates(self.workspace, config or self.config)[0]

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

    def test_only_follow_verified_groups_from_the_original_authorized_group(self):
        root = self.config["group_id"]
        chain = {"tail-2": "tail-1", "foreign-tail": "foreign", "tail-1": root, "bad-tail": root}

        def read_group(_, prefix, group_id):
            self.assertEqual(queue.GROUPS, prefix)
            return {"prior_group_ref": {"path": prefix + chain[group_id] + ".json"}}, {}

        def verify(_, group_id):
            if group_id == "bad-tail":
                raise ValueError("old reference does not match")
            return {}, {}

        with (patch.object(queue, "group_paths", return_value=list(chain)),
              patch.object(queue, "read_record", side_effect=read_group),
              patch.object(queue, "bound_group", side_effect=verify) as validate):
            self.assertEqual((root, "tail-1", "tail-2"), queue.configured_group_ids(self.workspace, self.config))
            self.assertNotIn("foreign-tail", [call.args[1] for call in validate.call_args_list])
            validate.side_effect = None
            with self.assertRaisesRegex(ValueError, "后续取得组待核对"):
                queue.configured_group_ids(self.workspace, self.config)

    def test_explicit_new_batch_admits_its_whole_item_without_an_unrelated_group_or_partner_intake(self):
        original_id = self.config["group_id"]
        exact = {key: self.config[key] for key in queue.CONSUMER_KEYS}
        plan = dict(self.group, analysis_plan={"reviews": ["frozen by the group"]}, analysis_consumer=exact)
        records = {original_id: {"record_id": self.config["group_id"], "requests": [], "request_refs": []}, "new-batch": plan,
                   "old-unrelated": self.group}
        real_reader = queue.read_record

        def read(workspace, prefix, record_id, **kwargs):
            if prefix == queue.GROUPS:
                return records[record_id], {}
            if prefix == queue.REQUESTS and record_id == "request":
                return self.request, {"sha256": "request"}
            if prefix == queue.INTAKE and record_id == "item":
                return self.intake, {"sha256": "intake"}
            return real_reader(workspace, prefix, record_id, **kwargs)

        binding = {"state": "observed", "layout": "unified_version_container", "manifest": self.manifest, "source": self.source.as_posix()}
        with (patch.object(queue, "read_record", side_effect=read),
              patch.object(queue, "group_paths", return_value=list(records)),
              patch.object(queue, "bound_group", side_effect=lambda _, name: (records[name], {})),
              patch.object(queue, "batch_control_status", return_value={"paused": False}),
              patch.object(queue, "read_bindings", return_value=("observed", [binding])),
              patch.object(queue, "read_object", return_value={"dispatch_layout": "unified_version_container", "source": self.source.as_posix(), "projects": [self.row]})):
            self.assertEqual(queue.configured_group_ids(self.workspace, self.config), (original_id, "new-batch"))
            pending, _ = queue.candidates(self.workspace, self.config)
            self.assertEqual(set(pending), {"item"})
            self.assertEqual(pending["item"][2], "new-batch")
            self.intake["download_complete"] = False
            self.assertEqual(queue.candidates(self.workspace, self.config)[0], {})

    def test_complete_tail_keeps_its_original_group_and_uses_the_same_consumer(self):
        tail = "continuation"
        self.assertFalse(self.candidates(group_id=tail, paused=True))
        pending = self.candidates(group_id=tail)
        self.assertEqual(tail, pending["item"][2])
        offer_id = pending["item"][0]
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue", return_value=("queued", self.queue_id)) as send):
            self.assertEqual("queued", queue.enqueue(self.workspace, self.config, pending, self.selection))
            self.assertEqual("already_reserved", queue.enqueue(self.workspace, self.config, pending, self.selection))
            send.assert_called_once()
        with self.assertRaisesRegex(ValueError, "正式角色或项目版本不符"):
            queue.acquire_offer(self.workspace, self.config, offer_id)
        with patch.object(queue, "configured_group_ids", return_value=(self.config["group_id"], tail)):
            offer, _ = queue.acquire_offer(self.workspace, self.config, offer_id)
            self.assertEqual(tail, offer["group_id"])
            self.assertEqual(self.thread, offer["consumer"]["thread_id"])
            self.assertEqual("ultra", offer["consumer"]["reasoning_effort"])
            self.assertEqual([tail], [found["group_id"] for found, _ in queue.configured_offers(self.workspace, self.config)])

    def test_frozen_consumer_holds_candidates_and_offers_until_the_exact_setting_returns(self):
        exact = {k: self.config[k] for k in queue.CONSUMER_KEYS}
        for changed in ({**self.config, "reasoning_effort": "high"}, {**self.config, "model": "different-model"},
                        {**self.config, "thread_id": "33333333-3333-4333-8333-333333333333"}):
            with self.subTest(changed=changed):
                self.group["analysis_consumer"] = exact
                self.assertEqual({}, self.candidates(config=changed))
                self.assertIn("item", self.candidates())

        selected = self.candidates()["item"]
        offer_id, identity, group_id = selected
        original = {**queue.base_record("course_analysis_offer", offer_id, "reserved", "2026-12-01T00:00:00Z"),
                    "consumer_contract": 2, "group_id": group_id, "course": identity, "consumer": exact}
        incompatible = {**self.config, "reasoning_effort": "high"}
        other_consumer = {**exact, "reasoning_effort": "high"}
        path = queue.protocol_path(self.workspace, queue.OFFERS, offer_id)
        queue.publish_record(self.workspace, queue.OFFERS, offer_id, {**original, "consumer": other_consumer})
        self.assertEqual([], list(queue.configured_offers(self.workspace, incompatible)))
        with self.assertRaisesRegex(ValueError, "取得组冻结的分析配置不符"):
            queue.acquire_offer(self.workspace, incompatible, offer_id, group_ids=(group_id,))
        path.unlink()
        queue.publish_record(self.workspace, queue.OFFERS, offer_id, original)
        self.assertEqual([], list(queue.configured_offers(self.workspace, incompatible)))
        restored, _ = queue.acquire_offer(self.workspace, self.config, offer_id)
        self.assertEqual(exact, restored["consumer"])
        self.assertEqual([original], [offer for offer, _ in queue.configured_offers(self.workspace, self.config)])

    def test_approved_and_planned_consumer_require_the_original_host_and_authorized_group_chain(self):
        exact = {k: self.config[k] for k in queue.CONSUMER_KEYS}
        with (patch.object(queue, "configuration", return_value=self.config) as configured,
              patch.object(queue, "configured_group_ids", return_value=(self.config["group_id"], "continuation")),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")) as host):
            self.assertIsNone(queue.planned_group_consumer(self.workspace, None))
            self.assertIsNone(queue.planned_group_consumer(self.workspace, "unrelated"))
            host.assert_not_called()
            self.assertEqual(exact, queue.approved_consumer(self.workspace))
            self.assertEqual(exact, queue.planned_group_consumer(self.workspace, "continuation"))
            self.assertEqual(host.call_count, 2)
            self.group["analysis_consumer"] = {**exact, "reasoning_effort": "high"}
            with self.assertRaisesRegex(ValueError, "前一组的分析配置"):
                queue.planned_group_consumer(self.workspace, "continuation")
            host.side_effect = ValueError("原会话无法核对")
            with self.assertRaisesRegex(ValueError, "原会话无法核对"):
                queue.approved_consumer(self.workspace)
            configured.return_value = None
            self.assertIsNone(queue.approved_consumer(self.workspace))
            self.assertIsNone(queue.planned_group_consumer(self.workspace, "continuation"))

    def test_actual_queue_result_and_restart_do_not_resend(self):
        pending = self.candidates()
        output = f"Queued message {self.queue_id} for thread {self.thread}.\n"
        process = MagicMock(returncode=0)
        process.communicate.return_value = (output, None)
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", side_effect=lambda *_: (self.candidates_without_patch(pending), ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue.subprocess, "Popen", return_value=process) as run):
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
        process = MagicMock()
        process.communicate.side_effect = [TimeoutExpired("codex", 20), ("", None)]
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue.subprocess, "Popen", return_value=process) as launch):
            self.assertEqual("queue_result_unknown", queue.enqueue(self.workspace, self.config, pending, self.selection))
            self.assertEqual("already_reserved", queue.enqueue(self.workspace, self.config, pending, self.selection))
            launch.assert_called_once()
            process.kill.assert_called_once()
        self.intake["files"] = [{"file": "lesson.mp4"}, {"file": "new.pdf"}]
        self.row["metadata"] = self.intake["files"]
        self.assertFalse(self.candidates())
        self.row["history"] = [{"status": "待补原件", "last_changed": "2026-12-02T14:50:00+08:00"}]
        self.assertIn("item", self.candidates())

    def test_unstarted_process_recovers_one_original_offer_without_erasing_attempt(self):
        pending = self.candidates()
        output = f"Queued message {self.queue_id} for thread {self.thread}.\n"
        process = MagicMock(returncode=0)
        process.communicate.return_value = (output, None)
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue.subprocess, "Popen", side_effect=[FileNotFoundError(), process]) as launch):
            self.assertEqual(queue.NO_EFFECT, queue.enqueue(self.workspace, self.config, pending, self.selection))
            failed = queue.request_offer_status(self.workspace, "request")
            self.assertIn("queue_failed_at", failed)
            self.assertNotIn("queued_at", failed)
            self.assertEqual("queued", queue.enqueue(self.workspace, self.config, pending, self.selection))
            self.assertEqual("already_reserved", queue.enqueue(self.workspace, self.config, pending, self.selection))
        self.assertEqual(2, launch.call_count)
        offer_id = pending["item"][0]
        first, first_ref = queue.read_record(self.workspace, queue.OFFERS, offer_id)
        retry, _ = queue.read_record(self.workspace, queue.OFFERS, offer_id + "-attempt-2")
        self.assertEqual(first_ref, retry["prior_offer_ref"])
        self.assertNotEqual(first["attempt_id"], retry["attempt_id"])
        self.assertEqual(first["course"], retry["course"])

    def test_dependency_failure_does_not_cache_and_same_candidate_recovers(self):
        pending = self.candidates()
        first = Mock(poll=Mock(return_value=queue.RETRY_LATER))
        second = Mock(poll=Mock(return_value=0))

        def start(*_):
            server.course_worker = first if launch.call_count == 1 else second
            return True

        launch = Mock(side_effect=start)
        server = SimpleNamespace(path_workspace=self.workspace, start_course_worker=launch)
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "missing_complete_intake", return_value=False),
              patch.object(queue, "monotonic", return_value=100) as clock):
            self.assertTrue(queue.start_due(server))
            self.assertFalse(queue.start_due(server))
            self.assertEqual(queue.RETRY_LATER, server.course_worker_last_exit)
            self.assertIsNone(getattr(server, "course_queue_checked", None))
            clock.return_value += queue.CHECK_AGAIN
            self.assertTrue(queue.start_due(server))
            self.assertFalse(queue.start_due(server))
            self.assertEqual(2, launch.call_count)

    def test_local_tick_is_independent_of_desktop_worker_and_catalog_pending(self):
        from server import LocalServer

        tick = Mock()
        server = SimpleNamespace(course_local_enabled=True, transfer_desktop_enabled=True, transfer_worker=None,
                                 snapshot=SimpleNamespace(lock=MagicMock(),
                                                          get=lambda: (None, None, SimpleNamespace(crawl={}), True)))
        review_tick = Mock()
        with patch.object(queue, "start_due", tick), patch.object(queue, "start_review_due", review_tick):
            LocalServer.recover_transfer_dispatch(server)
            server.transfer_worker = Mock(poll=Mock(return_value=None))
            LocalServer.recover_transfer_dispatch(server)
            server.transfer_desktop_enabled = False
            LocalServer.recover_transfer_dispatch(server)
        self.assertEqual(3, tick.call_count)
        self.assertEqual(3, review_tick.call_count)

    def test_codec_observes_the_original_queued_turn_and_its_actual_model(self):
        moment = datetime.now(timezone.utc).replace(microsecond=0)
        pending = self.candidates()
        offer_id = pending["item"][0]
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue", return_value=(queue.UNKNOWN, None))):
            self.assertEqual(queue.UNKNOWN, queue.enqueue(self.workspace, self.config, pending, self.selection))
        offer, ref = queue.acquire_offer(self.workspace, self.config, offer_id)
        path = self.workspace / "rollout.jsonl"
        next_moment = moment + timedelta(seconds=5)
        turn = {"turn_id": self.queue_id}
        stamp = next_moment.isoformat()

        def record(kind, payload):
            return {"timestamp": stamp, "type": kind, "payload": payload}

        events = [record("session_meta", {"id": self.thread}),
                  record("event_msg", {**turn, "type": "task_started",
                                       "turn_attribution": {"turn_trigger": "manual"}}),
                  record("turn_context", {**turn, "cwd": str(self.workspace), "model": "other",
                                           "effort": "low"}),
                  record("event_msg", {**turn, "type": "item_completed", "thread_id": self.thread,
                                       "item": {"type": "UserMessage", "id": "message", "client_id": "client",
                                                "content": [{"type": "text", "text": queue.offer_message(offer)}]}})]
        path.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "codex_rollout", return_value=path)):
            self.assertIsNone(queue.consumer_ack(self.workspace, self.config, offer, ref))
            self.assertEqual({"state": queue.UNKNOWN}, queue.request_offer_status(self.workspace, "request"))
            events[1]["payload"]["turn_attribution"]["turn_trigger"] = "queue"
            path.write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
            ack = queue.consumer_ack(self.workspace, self.config, offer, ref)
            self.assertEqual(self.queue_id, ack["turn_id"])
            self.assertFalse(ack["model_matches"])
            self.assertEqual({"state": "model_mismatch", "consumed_at": stamp, "actual_model": "other",
                              "actual_reasoning_effort": "low"}, queue.request_offer_status(self.workspace, "request"))

    def test_readback_remains_bound_to_the_finished_page_group_after_next_group_is_configured(self):
        pending = self.candidates()
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue", return_value=("queued", self.queue_id))):
            self.assertEqual("queued", queue.enqueue(self.workspace, self.config, pending, self.selection))

        next_config = {**self.config, "group_id": "next-group"}
        group = {"record_id": self.config["group_id"], "requests": [self.request, self.second_request], "request_refs": self.group["request_refs"]}
        with (patch.object(queue, "configuration", return_value=next_config),
              patch.object(queue, "bound_group", return_value=(group, {})),
              patch.object(queue, "send_queue") as send):
            self.assertIsNone(queue.request_offer_status(self.workspace, "request"))
            recorded = queue.request_offer_status(self.workspace, "request", group_id=self.config["group_id"])
            self.assertEqual("queued", recorded["state"])
            self.assertIn("queued_at", recorded)
            self.assertNotIn("actual_model", recorded)
            self.assertIsNone(queue.request_offer_status(self.workspace, "second", group_id=self.config["group_id"]))
            self.request["items"][0]["resource_version_id"] = "other-version"
            self.assertIsNone(queue.request_offer_status(self.workspace, "request", group_id=self.config["group_id"]))
            send.assert_not_called()

    def test_work_failure_time_requires_the_original_nonzero_exit_receipt(self):
        pending = self.candidates()
        offer_id = pending["item"][0]
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue", return_value=("queued", self.queue_id))):
            self.assertEqual("queued", queue.enqueue(self.workspace, self.config, pending, self.selection))
            offer, ref = queue.acquire_offer(self.workspace, self.config, offer_id)
            started = queue.phase_record(self.workspace, offer, ref, "work_started")
            running = queue.request_offer_status(self.workspace, "request")
            self.assertEqual(started["observed_at"], running["work_started_at"])
            self.assertNotIn("work_failed_at", running)
            failed = queue.phase_record(self.workspace, offer, ref, "work_exit", exit_code=1)
            report = queue.request_offer_status(self.workspace, "request")
            self.assertEqual("work_needs_review", report["state"])
            self.assertEqual(failed["observed_at"], report["work_failed_at"])
            self.assertEqual(started["observed_at"], report["work_started_at"])

    def test_work_product_must_exist_in_the_original_course_work_and_follow_start(self):
        package = self.workspace / "package"
        work = package / ".course/work/资料/document"
        work.mkdir(parents=True)
        early = datetime.now(timezone.utc) - timedelta(seconds=5)
        product = work / "f000001-native-text.txt"
        product.write_text("原件逐页提取的内容", encoding="utf-8")
        proof = queue.verified_product(package, product, started_at=early.isoformat())
        self.assertEqual(".course/work/资料/document/f000001-native-text.txt", proof["path"])
        self.assertRegex(proof["sha256"], r"^[a-f0-9]{64}$")
        with self.assertRaises(ValueError):
            queue.verified_product(package, product, started_at=(early + timedelta(minutes=1)).isoformat())
        scaffold = work / "inventory.json"
        scaffold.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            queue.verified_product(package, scaffold, started_at=early.isoformat())

    def test_consumption_claim_and_work_require_separate_actual_evidence(self):
        pending = self.candidates()
        offer_id = pending["item"][0]
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "candidates", return_value=(pending, ())),
              patch.object(queue, "bound_codex", return_value=Path("codex.exe")),
              patch.object(queue, "send_queue", return_value=("queued", self.queue_id))):
            self.assertEqual("queued", queue.enqueue(self.workspace, self.config, pending, self.selection))
        offer, ref = queue.acquire_offer(self.workspace, self.config, offer_id)
        ack = {"turn_id": "actual-turn"}
        package = self.workspace / "package"
        batch = {"source": str(self.workspace)}
        row = {"status": queue.PENDING, "name": "source"}
        source = self.workspace / "source"
        source.mkdir()

        def formal_claim(*_, **_unused):
            row.update(status=queue.ACTIVE, package=str(package), source_sha256="a" * 64,
                       last_changed=datetime.now(timezone.utc).isoformat(timespec="seconds"))

        def write_product(timeout=None):
            work = package / ".course/work/资料/document"
            work.mkdir(parents=True)
            (work / "f000001-native-text.txt").write_text("原件正文", encoding="utf-8")

        work_process = MagicMock(pid=42, returncode=0)
        work_process.__enter__.return_value = work_process
        work_process.wait.side_effect = write_product
        with (patch.object(queue, "configuration", return_value=self.config),
              patch.object(queue, "consumer_ack", return_value=None) as consume,
              patch.object(queue, "course_row", return_value=(self.manifest, batch, row)),
              patch.object(queue, "next_course", return_value=self.selection),
              patch.object(queue, "course_command", return_value=(["original-course"], self.workspace)) as course,
              patch.object(queue.subprocess, "run", side_effect=formal_claim) as claim,
              patch.object(queue.subprocess, "Popen", return_value=work_process) as spawn):
            self.assertEqual("queued", queue.request_offer_status(self.workspace, "request")["state"])
            self.assertRaisesRegex(ValueError, "消费回证", queue.consume_claim,
                                   self.workspace, self.config, offer, ref, package)
            claim.assert_not_called()
            consume.return_value = ack
            receipt = queue.consume_claim(self.workspace, self.config, offer, ref, package)
            self.assertEqual("claimed", queue.request_offer_status(self.workspace, "request")["state"])
            self.assertEqual("a" * 64, receipt["source_sha256"])
            self.assertEqual(receipt, queue.consume_claim(self.workspace, self.config, offer, ref, package))
            claim.assert_called_once()
            proof = queue.consume_work(self.workspace, self.config, offer, ref, receipt, batch, row)
            self.assertEqual("first_artifact", proof["state"])
            self.assertEqual("first_artifact", queue.request_offer_status(self.workspace, "request")["state"])
            self.assertEqual(proof, queue.consume_work(self.workspace, self.config, offer, ref, receipt, batch, row))
            self.assertEqual("start", course.call_args.args[1])
            spawn.assert_called_once()

    def test_completed_offer_duplicate_returns_existing_result_without_old_turn_or_work(self):
        offer = {"record_id": "offer-" + "a" * 40, "attempt_id": "attempt", "group_id": "group",
                 "course": self.identity, "consumer": self.config}
        ref = {"path": queue.OFFERS + offer["record_id"] + ".json", "sha256": "b" * 64}
        package = self.workspace / "package"
        claimed = queue.phase_record(self.workspace, offer, ref, "claimed", turn_id="old-turn",
            package=str(package), source_sha256="c" * 64, manifest_row_sha256="d" * 64)
        row = dict(self.row, status="已分析（核心待补）", package=str(package), source_sha256="c" * 64,
                   last_changed="2026-12-10T20:00:00+08:00")
        import processing_round
        finished = processing_round.round_state("finished", "source_insufficient", "received_scope_textbook")
        with (patch.object(queue, "course_row", return_value=(self.manifest, {}, row)),
              patch.object(processing_round, "project_round", return_value=finished) as checked,
              patch.object(queue, "consumer_ack", side_effect=ValueError("old turn is no longer active")) as ack,
              patch.object(queue, "course_command") as command,
              patch.object(queue.subprocess, "Popen") as launch):
            result = queue.consume_claim(self.workspace, self.config, offer, ref, package)
            self.assertEqual(result["state"], "finished")
            self.assertEqual(result["outcome_type"], "received_scope_textbook")
            self.assertEqual(result["source_sha256"], claimed["source_sha256"])
            self.assertEqual(result, queue.consume_work(self.workspace, self.config, offer, ref, claimed, {}, row))
            ack.assert_not_called(); command.assert_not_called(); launch.assert_not_called()
            checked.assert_called()
            with self.assertRaisesRegex(ValueError, "目录"):
                queue.consume_claim(self.workspace, self.config, offer, ref, self.workspace / "other")

    def test_completed_offer_does_not_hide_changed_intake_or_unverified_round(self):
        offer = {"record_id": "offer-" + "a" * 40, "attempt_id": "attempt", "group_id": "group",
                 "course": self.identity, "consumer": self.config}
        ref = {"path": queue.OFFERS + offer["record_id"] + ".json", "sha256": "b" * 64}
        package = self.workspace / "package"
        queue.phase_record(self.workspace, offer, ref, "claimed", turn_id="old-turn",
            package=str(package), source_sha256="c" * 64, manifest_row_sha256="d" * 64)
        row = dict(self.row, status="已验收", package=str(package), source_sha256="c" * 64,
                   last_changed="2026-12-10T20:00:00+08:00")
        import processing_round
        with (patch.object(queue, "course_row", return_value=(self.manifest, {}, row)) as current,
              patch.object(processing_round, "project_round", return_value={"processing_round_status": "waiting_review"}),
              patch.object(queue, "consumer_ack") as ack,
              patch.object(queue, "course_command") as command):
            with self.assertRaisesRegex(ValueError, "终态"):
                queue.consume_claim(self.workspace, self.config, offer, ref, package)
            current.side_effect = ValueError("同版完整实收已变化")
            with self.assertRaisesRegex(ValueError, "实收已变化"):
                queue.consume_claim(self.workspace, self.config, offer, ref, package)
            ack.assert_not_called(); command.assert_not_called()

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
