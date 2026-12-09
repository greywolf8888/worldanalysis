"""Exercise the acquisition barrier and immutable restart without a cloud client."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import grouped_acquisition as grouped
from transfer_requests import REQUESTS, TASKS, publish_record, read_record, saved_request, submit_request, transfer_destination_snapshot


class GroupedAcquisitionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        intake = self.root / "intake"
        intake.mkdir()
        from workspace_paths import UNIFIED_INTAKE_LAYOUT

        paths = patch("workspace_paths.path_bindings", return_value={
            "cloud_destination": "/apps/教育分析学习/wangzjk.com", "paths": {"intake": str(intake)},
            "intake_layout": UNIFIED_INTAKE_LAYOUT, "version_id": "path-test",
        })
        paths.start()
        self.addCleanup(paths.stop)
        self.snapshot = "e" * 64
        self.reviews = [self.review("a"), self.review("b")]

    @staticmethod
    def review(key):
        return {"revision": 9, "event_id": "draft_" + key * 64, "selection_sha256": key * 64,
                "order_mode": "strict", "created_at": "2026-12-02T00:00:00+08:00",
                "items": [{"resource_version_id": "rv_" + key * 64, "site_id": "wangzjk.com",
                           "article_id": "123" if key == "a" else "456", "article_revision": "arv_" + key * 64,
                           "source_id": None, "source_revision": None, "queue_item_id": "draft_" + key * 64,
                           "item_rank": 1}]}

    def submit(self):
        report = grouped.submit_group(self.root, self.reviews, self.snapshot)
        group, ref = grouped.bound_group(self.root, report["group_id"])
        return report, group, ref

    def test_next_group_requires_verified_processing_round_for_both_received_projects(self):
        _, group, _ = self.submit()
        request_ids = [item["record_id"] for item in group["requests"]]
        members = [
            {"article_id": request["items"][0]["article_id"],
             "resource_version_id": request["items"][0]["resource_version_id"],
             "request_id": request["record_id"], "state": "received", "received": True,
             "transferred": True, "delivered": index == 1}
            for index, request in enumerate(group["requests"])
        ]
        finished = grouped.round_state("finished", "source_insufficient", "resource_note")
        statuses = {request_ids[0]: finished, request_ids[1]: grouped.round_state(
            "repair_required", "received_content_unresolved")}
        paused = set()
        with (
            patch.object(grouped, "group_progress", return_value=members),
            patch.object(grouped, "project_round", side_effect=lambda w, req, ref, member, verify_bytes: statuses[req["record_id"]]),
            patch.object(grouped, "batch_control_status", side_effect=lambda w, req: {"paused": req in paused}),
        ):
            self.assertFalse(grouped.groups_allow_submission(self.root))
            first = grouped.group_status(self.root, group["record_id"])
            self.assertEqual(first["processing_round_status"], "repair_required")
            self.assertEqual(first["received_count"], 2)
            statuses[request_ids[1]] = grouped.round_state("finished", "source_insufficient", "received_scope_textbook")
            self.assertTrue(grouped.groups_allow_submission(self.root))
            self.assertEqual(grouped.group_summaries(self.root)["items"][0]["delivered_count"], 1)
            paused.add(request_ids[0])
            self.assertFalse(grouped.groups_allow_submission(self.root))

    def test_group_retry_keeps_two_exact_request_refs_and_original_draft_discovery_separate(self):
        report, group, ref = self.submit()
        self.assertNotIn("analysis_consumer", group)
        self.assertEqual(report["state"], "transfers_pending")
        self.assertEqual(grouped.saved_group(self.root, 9, group["resource_version_ids"]), group["record_id"])
        self.assertEqual(grouped.submit_group(self.root, self.reviews, self.snapshot), report)
        self.assertEqual(grouped.bound_group(self.root, group["record_id"])[1], ref)
        for req, expected_ref in zip(group["requests"], group["request_refs"], strict=True):
            request, request_ref = read_record(self.root, REQUESTS, req["record_id"])
            scope, _ = read_record(self.root, TASKS, req["record_id"] + "-scope")
            self.assertEqual(request["acquisition_group_id"], group["record_id"])
            self.assertEqual(scope["inputs"]["transfer_request_ref"], request_ref)
            self.assertEqual(request_ref, expected_ref)
            self.assertFalse(scope["execution_allowed"])
            self.assertIsNone(saved_request(self.root, 9, "strict", [req["items"][0]["resource_version_id"]]))
        ordinary = submit_request(self.root, self.reviews[0], self.snapshot, transport_first=True)
        self.assertNotEqual(ordinary["request_id"], report["items"][0]["request_id"])
        self.assertEqual(saved_request(self.root, 9, "strict", group["resource_version_ids"][:1]), ordinary["request_id"])

    def test_group_freezes_only_exact_analysis_settings_and_preserves_retry_identity(self):
        consumer = {"thread_id": "11111111-1111-4111-8111-111111111111", "model": "gpt-6.2-sol",
                    "reasoning_effort": "ultra"}
        report = grouped.submit_group(self.root, self.reviews, self.snapshot, analysis_consumer=consumer)
        group_id = report["group_id"]
        group, ref = grouped.bound_group(self.root, group_id)
        self.assertEqual(consumer, group["analysis_consumer"])
        legacy = grouped.group_identity(self.snapshot, 9, [r["event_id"] for r in self.reviews],
                                        group["resource_version_ids"])
        self.assertNotEqual(legacy, group_id)
        self.assertEqual(report, grouped.submit_group(self.root, self.reviews, self.snapshot, analysis_consumer=consumer))
        for different in (None, {**consumer, "reasoning_effort": "high"}):
            with self.assertRaisesRegex(ValueError, "取得组已存在"):
                grouped.submit_group(self.root, self.reviews, self.snapshot, analysis_consumer=different)
        for invalid in ({**consumer, "extra": "secret"}, {**consumer, "thread_id": "someone"},
                        {**consumer, "model": "bad/model"}):
            with self.assertRaisesRegex(ValueError, "分析配置"):
                grouped.submit_group(self.root, self.reviews, self.snapshot, analysis_consumer=invalid)
        self.assertEqual(ref, grouped.bound_group(self.root, group_id)[1])

        path = self.root / grouped.GROUPS / (group_id + ".json")
        altered = dict(group, analysis_consumer={**consumer, "reasoning_effort": "high"})
        path.write_bytes(grouped.payload(altered))
        with self.assertRaisesRegex(ValueError, "顺序或来源"):
            grouped.bound_group(self.root, group_id)
        path.write_bytes(grouped.payload({**group, "analysis_consumer": None}))
        with self.assertRaisesRegex(ValueError, "分析配置"):
            grouped.bound_group(self.root, group_id)

    def test_one_confirmation_freezes_five_items_and_original_dispatch_creates_only_the_next_group(self):
        from course_auto_queue import configured_group_ids

        reviews = self.reviews + [self.review(key) for key in "cde"]
        for rank, review in enumerate(reviews[2:], start=3):
            review["items"][0]["article_id"] = str(600 + rank)
        versions = [review["items"][0]["resource_version_id"] for review in reviews]
        _, target = transfer_destination_snapshot(self.root)
        consumer = {"thread_id": "11111111-1111-4111-8111-111111111111", "model": "gpt-6.2-sol",
                    "reasoning_effort": "ultra"}
        order = "d" * 64
        options = {"confirmed_destination": target, "draft_tail": None, "draft_order_sha256": order,
                   "analysis_consumer": consumer}
        first = grouped.submit_analysis_batch(self.root, reviews, self.snapshot, **options)
        root_id = first["group_id"]
        root, ref = grouped.bound_group(self.root, root_id)
        self.assertEqual(grouped.find_analysis_batch(self.root, 9, versions, draft_order_sha256=order), (root, ref))
        self.assertIsNone(grouped.find_analysis_batch(self.root, 9, versions, draft_order_sha256="f" * 64))
        self.assertIsNone(grouped.find_analysis_batch(self.root, 9, list(reversed(versions)), draft_order_sha256=order))
        self.assertEqual(root["analysis_plan"]["reviews"], reviews)
        self.assertEqual([root_id], grouped.group_paths(self.root))
        self.assertEqual((5, 2, "in_progress"), (first["planned_count"], first["prepared_count"], first["analysis_batch_state"]))
        self.assertEqual(first, grouped.submit_analysis_batch(self.root, reviews, self.snapshot, **options))
        for group_request in root["requests"]:
            self.assertIsNone(saved_request(self.root, 9, "strict", [group_request["items"][0]["resource_version_id"]]))

        finished = set()
        held = set()
        library = SimpleNamespace(by_id={item["resource_version_id"]: {**item, "requestable": True}
                                          for review in reviews for item in review["items"]})
        snapshot = Mock(return_value=(library, None, None, False))
        server = SimpleNamespace(snapshot=SimpleNamespace(get=snapshot))
        policy = SimpleNamespace(execution_route=lambda _: {"mode": "paused"})

        def progress(_, group, group_ref=None, *, pairs=None):
            return [{"article_id": req["items"][0]["article_id"], "resource_version_id": req["items"][0]["resource_version_id"],
                     "request_id": req["record_id"], "state": "received", "transferred": True,
                     "received": True, "delivered": False} for req in group["requests"]]

        def outcome(_, request, ref, member, *, verify_bytes):
            return grouped.round_state("finished" if request["acquisition_group_id"] in finished else "waiting_review")

        with (patch.object(grouped, "recover_group", return_value=False),
              patch.object(grouped, "group_progress", side_effect=progress),
              patch.object(grouped, "project_round", side_effect=outcome) as evidence,
              patch.object(grouped, "dsh_backend", return_value=SimpleNamespace(transfer_policy=lambda: policy)),
              patch.object(grouped, "batch_control_status", side_effect=lambda _, request_id: {"paused": request_id in held})):
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            finished.add(root_id)
            self.assertFalse(grouped.groups_allow_submission(self.root, verify_bytes=False))
            held.add(root["requests"][0]["record_id"])
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            held.clear()
            unrelated = self.review("f")
            unrelated["revision"] = 10
            with self.assertRaisesRegex(ValueError, "完成前一组"):
                grouped.submit_group(self.root, [unrelated], self.snapshot)
            changed = library.by_id[versions[2]]
            changed["requestable"] = False
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            changed["requestable"] = True
            original_article_revision = changed["article_revision"]
            changed["article_revision"] = "arv_" + "f" * 64
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            changed["article_revision"] = original_article_revision
            snapshot.return_value = (library, None, None, True)
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            snapshot.return_value = (library, None, None, False)
            self.assertTrue(grouped.recover_groups(server, self.root, None, None))
            second_id = grouped.saved_group(self.root, 9, versions[2:4])
            second, second_ref = grouped.bound_group(self.root, second_id)
            self.assertEqual(ref, second["analysis_plan_ref"])
            self.assertEqual(ref, second["prior_group_ref"])
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            self.assertEqual(grouped.group_status(self.root, root_id)["prepared_count"], 4)
            finished.add(second_id)
            self.assertTrue(grouped.recover_groups(server, self.root, None, None))
            third_id = grouped.saved_group(self.root, 9, versions[4:])
            third, _ = grouped.bound_group(self.root, third_id)
            self.assertEqual(ref, third["analysis_plan_ref"])
            self.assertEqual(second_ref, third["prior_group_ref"])
            self.assertEqual((5, 5, third_id, "in_progress"),
                             tuple(grouped.group_status(self.root, root_id)[k] for k in
                                   ("planned_count", "prepared_count", "analysis_batch_group_id", "analysis_batch_state")))
            finished.add(third_id)
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            self.assertEqual("finished", grouped.group_status(self.root, root_id)["analysis_batch_state"])
            self.assertTrue(grouped.groups_allow_submission(self.root))
            self.assertTrue(any(call.kwargs["verify_bytes"] for call in evidence.call_args_list))
        config = {"group_id": "old-authorized-group", **consumer}
        self.assertEqual(set(configured_group_ids(self.root, config)), {config["group_id"], root_id, second_id, third_id})
        self.assertEqual(configured_group_ids(self.root, {**config, "reasoning_effort": "high"}), (config["group_id"],))

    def test_batch_root_can_reuse_a_finished_legacy_prefix_without_including_it_in_the_plan(self):
        _, original, original_ref = self.submit()
        following = [self.review("c"), self.review("d"), self.review("e")]
        for rank, review in enumerate(following, start=3):
            review["revision"] = 10
            review["items"][0]["article_id"] = str(600 + rank)
        versions = [review["items"][0]["resource_version_id"] for review in following]
        order = "d" * 64
        tail = {"prior_group_ref": original_ref, "prior_draft_revision": 9, "draft_order_sha256": order,
                "draft_offset": 2, "draft_adjacent_version_ids": original["resource_version_ids"] + versions[:2]}
        _, target = transfer_destination_snapshot(self.root)
        consumer = {"thread_id": "11111111-1111-4111-8111-111111111111", "model": "gpt-6.2-sol",
                    "reasoning_effort": "ultra"}
        ready = {"next_group_eligible": True}
        with patch.object(grouped, "group_status", return_value=ready):
            grouped.submit_analysis_batch(self.root, following, self.snapshot, confirmed_destination=target,
                                          draft_tail=tail, draft_order_sha256=order, analysis_consumer=consumer)
        root, root_ref = grouped.find_analysis_batch(self.root, 10, original["resource_version_ids"] + versions,
                                                    draft_order_sha256=order)
        self.assertEqual(2, root["draft_offset"])
        self.assertEqual(original_ref, root["prior_group_ref"])
        self.assertEqual(following, root["analysis_plan"]["reviews"])
        self.assertIsNone(grouped.saved_group(self.root, 10, versions[2:]))
        self.assertEqual(original_ref, grouped.bound_group(self.root, original["record_id"])[1])
        self.assertNotEqual(root_ref, original_ref)

    def test_received_group_members_retain_verified_offer_after_round_finishes(self):
        _, group, _ = self.submit()
        first, second = group["requests"]
        members = [{"article_id": req["items"][0]["article_id"],
                    "resource_version_id": req["items"][0]["resource_version_id"], "request_id": req["record_id"],
                    "state": "delivered", "received": True, "transferred": True, "delivered": True}
                   for req in group["requests"]]
        outcome = grouped.round_state("finished", outcome="complete_textbook")
        actual = {"state": "first_artifact", "first_artifact_at": "2026-12-02T14:47:39+08:00"}

        def lookup(workspace, request_id, **kwargs):
            self.assertEqual(kwargs["group_id"], group["record_id"])
            return actual if request_id == first["record_id"] else None

        with (patch.object(grouped, "group_progress", return_value=members),
              patch.object(grouped, "project_round", return_value=outcome),
              patch("course_auto_queue.request_offer_status", side_effect=lookup) as read_offer):
            result = grouped.group_status(self.root, group["record_id"])
            self.assertEqual(result["processing_round_status"], "finished")
            self.assertEqual(result["items"][0]["analysis_offer"], actual)
            self.assertNotIn("analysis_offer", result["items"][1])
            read_offer.reset_mock()
            self.assertTrue(grouped.groups_allow_submission(self.root))
            read_offer.assert_not_called()

    def test_crash_before_second_scope_is_reconstructed_from_original_frozen_bytes(self):
        publish = grouped.publish_submitted_request
        observed = []

        def interrupt(workspace, request, **options):
            observed.append(request["record_id"])
            self.assertIsNotNone(grouped.bound_group(self.root, request["acquisition_group_id"]))
            if len(observed) == 2:
                raise OSError("simulated interrupted submit")
            publish(workspace, request, **options)

        with patch.object(grouped, "publish_submitted_request", side_effect=interrupt), self.assertRaises(OSError):
            grouped.submit_group(self.root, self.reviews, self.snapshot)
        group_id = grouped.group_paths(self.root)[0]
        self.assertEqual(grouped.group_status(self.root, group_id)["state"], "prepare_pending")
        self.assertFalse(grouped.allows_group_transfer(self.root, observed[0]))
        fake_route = SimpleNamespace(transfer_policy=lambda: SimpleNamespace(execution_route=lambda workspace: {"mode": "paused"}))
        server = Mock()
        with patch.object(grouped, "dsh_backend", return_value=fake_route):
            self.assertTrue(grouped.recover_groups(server, self.root, None, None))
        self.assertEqual(grouped.group_status(self.root, group_id)["state"], "transfers_pending")
        server.recover_saved_request.assert_called_once_with(self.root, None, None, observed[0], phase="transfer")

    def test_changed_child_bytes_cannot_recover_or_admit_a_group(self):
        _, group, _ = self.submit()
        request_id = group["requests"][0]["record_id"]
        path = self.root / REQUESTS / (request_id + ".json")
        path.write_bytes(path.read_bytes() + b" ")
        server = Mock()
        with self.assertRaisesRegex(ValueError, "存档不符"):
            grouped.group_status(self.root, group["record_id"])
        self.assertFalse(grouped.allows_group_transfer(self.root, request_id))
        self.assertFalse(grouped.recover_groups(server, self.root, None, None))
        server.recover_saved_request.assert_not_called()

    def test_download_gate_requires_two_settled_native_results_and_preserves_slot_order(self):
        _, group, group_ref = self.submit()
        first, second = group["requests"]
        request_ids = [row["record_id"] for row in (first, second)]
        transfer_ids = [grouped.ranked_task_id(request_id, 1) for request_id in request_ids]
        proved = {transfer_ids[0]: {"request_ref": group["request_refs"][0]}}
        dsh = SimpleNamespace(settled_native_saved_download=lambda transfer_id, **_: proved.get(transfer_id))
        states = {request_ids[0]: "execution_response_received", request_ids[1]: "await_dsh_scope"}
        with (
            patch.object(grouped, "dsh_backend", return_value=dsh),
            patch.object(grouped, "request_status", side_effect=lambda w, r: {"state": states[r]}),
        ):
            self.assertEqual(grouped.group_status(self.root, group["record_id"])["transferred_count"], 1)
            self.assertTrue(grouped.allows_group_transfer(self.root, request_ids[1]))
            with self.assertRaises(ValueError):
                grouped.assert_group_download_ready(self.root, request_ids[0], transfer_ids[0])
            states[request_ids[1]] = "execution_response_received"
            proved[transfer_ids[1]] = {"request_ref": group["request_refs"][0]}
            self.assertEqual(grouped.group_status(self.root, group["record_id"])["state"], "needs_attention")
            with self.assertRaises(ValueError):
                grouped.assert_group_download_ready(self.root, request_ids[0], transfer_ids[0])
            proved[transfer_ids[1]] = {"request_ref": group["request_refs"][1]}
            with self.assertRaises(ValueError):
                grouped.assert_group_download_ready(self.root, request_ids[1], transfer_ids[1])
            self.assertEqual(grouped.assert_group_download_ready(self.root, request_ids[0], transfer_ids[0]),
                             {"group_id": group["record_id"], "group_ref": group_ref})

    def test_route_moves_in_order_and_delivery_waits_for_both_intakes(self):
        _, group, group_ref = self.submit()
        members = [{"request_id": request["record_id"], "transfer_id": grouped.ranked_task_id(request["record_id"], 1),
                    "state": "transferred", "transferred": True, "received": False, "delivered": False}
                   for request in group["requests"]]
        first, second = members
        route = {"mode": "dedicated", "task_ref": {"path": TASKS + first["transfer_id"] + ".json"}}
        server = Mock()

        def release(workspace, transfer_id):
            self.assertEqual(route["task_ref"]["path"], TASKS + transfer_id + ".json")
            route.clear()
            route.update(mode="paused")

        def enable(request_id, transfer_id):
            self.assertEqual(route["mode"], "paused")
            route.update(mode="dedicated", purpose="grouped_saved_download", group_ref=group_ref,
                         task_ref={"path": TASKS + transfer_id + ".json"})

        dsh = SimpleNamespace(
            transfer_policy=lambda: SimpleNamespace(execution_route=lambda workspace: route),
            enable_group_download=Mock(side_effect=enable),
        )
        with (
            patch.object(grouped, "group_progress", return_value=members),
            patch.object(grouped, "dsh_backend", return_value=dsh),
            patch.object(grouped, "release_project_folder_route", side_effect=release) as released,
            patch.object(grouped, "batch_control_status", return_value={"paused": False}),
            patch.object(grouped, "delivery_helper", return_value={"ranked_delivery_ready": lambda *args: True}),
        ):
            second.update(transferred=False, state="await_dsh_scope")
            grouped.recover_group(server, self.root, None, None, group, group_ref)
            released.assert_called_once_with(self.root, first["transfer_id"])
            server.recover_saved_request.assert_called_with(self.root, None, None, second["request_id"], phase="transfer")
            dsh.enable_group_download.assert_not_called()
            second.update(transferred=True, state="transferred")
            route.update(mode="dedicated", task_ref={"path": TASKS + second["transfer_id"] + ".json"})
            grouped.recover_group(server, self.root, None, None, group, group_ref)
            dsh.enable_group_download.assert_called_once_with(first["request_id"], first["transfer_id"])
            server.recover_saved_request.assert_called_with(self.root, None, None, first["request_id"], phase="download")
            grouped.recover_group(server, self.root, None, None, group, group_ref)
            self.assertEqual(released.call_count, 2)
            server.start_transfer_worker.assert_not_called()
            first.update(received=True, state="received")
            grouped.recover_group(server, self.root, None, None, group, group_ref)
            dsh.enable_group_download.assert_called_with(second["request_id"], second["transfer_id"])
            server.start_transfer_worker.assert_not_called()
            second.update(received=True, state="received")
            grouped.recover_group(server, self.root, None, None, group, group_ref)
            server.start_transfer_worker.assert_called_once_with(first["request_id"], "advance_project_folder")

    def test_a_received_flag_without_matching_plan_cannot_release_a_download(self):
        report = grouped.submit_group(self.root, self.reviews[:1], self.snapshot)
        self.assertEqual(report["item_count"], 1)
        group, ref = grouped.bound_group(self.root, report["group_id"])
        first = group["requests"][0]
        request_ref = group["request_refs"][0]
        transfer_id = grouped.ranked_task_id(first["record_id"], 1)
        intake_ref = publish_record(self.root, grouped.INTAKES, first["items"][0]["queue_item_id"],
                                   {"download_complete": True, "analysis_ready": True})
        route = {"mode": "dedicated", "purpose": "grouped_saved_download", "group_ref": ref,
                 "task_ref": {"path": TASKS + transfer_id + ".json"}}
        dsh = SimpleNamespace(
            settled_native_saved_download=lambda work, **_: {"request_ref": request_ref, "transfer_plan_ref": "exact"},
            transfer_policy=lambda: SimpleNamespace(execution_route=lambda workspace: route),
        )
        server = Mock()
        with (
            patch.object(grouped, "dsh_backend", return_value=dsh),
            patch.object(grouped, "request_status", return_value={"state": "execution_response_received"}),
            patch.object(grouped, "delivery_helper", return_value={
                "validate_ranked_intake": lambda *args, **kwargs: {"intake_ref": intake_ref, "plan_ref": "wrong"},
            }),
            patch.object(grouped, "release_project_folder_route") as released,
        ):
            state = grouped.group_status(self.root, group["record_id"])
            self.assertEqual((state["state"], state["transferred_count"], state["received_count"]),
                             ("needs_attention", 1, 0))
            self.assertFalse(grouped.recover_groups(server, self.root, None, None))
            released.assert_not_called()
            server.start_transfer_worker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
