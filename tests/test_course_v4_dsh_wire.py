"""Exercise the exact DSH builder against the Codex receiver without a live task."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import runpy
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

TREE = Path(__file__).resolve().parents[1]
BRANCH = TREE / "_ingest/wangzjk-to-pan"
if not (BRANCH / "v4-confirmed.py").is_file():
    BRANCH = TREE.parents[1] / "_ingest/wangzjk-to-pan"
LEGACY_TEST_SESSION = "session-77777777-7777-4777-8777-777777777777"
sys.path.insert(0, str(TREE / "_tools/course_production"))
sys.path.insert(0, str(BRANCH))

import batch_dispatch
import handoff_order as handoff
from project import read


class Clock(datetime):
    current = datetime(2026, 11, 26, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz)


@unittest.skipUnless((BRANCH / "v4-confirmed.py").is_file(), "production DSH sender is unavailable")
class DshWireTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix="course-v4-wire-", dir=TREE.parent)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        # The builder has no browser or network calls and receives only the
        # synthetic temporary references below. Its CLI is never invoked.
        self.sender = runpy.run_path(str(BRANCH / "v4-confirmed.py"), run_name="dsh_wire_fixture")
        self.clock = datetime(2026, 11, 26, 20, 0, tzinfo=timezone.utc)
        self.when = self.clock.isoformat()
        self.actual = b"%PDF-1.4\nwire fixture\n%%EOF\n"
        self.publish(self.sender["LEGACY_BINDING"], {"schema_version": 1,
            "workspace_id": "11111111-1111-4111-8111-111111111111",
            "primary_session_id": LEGACY_TEST_SESSION, "sessions": {LEGACY_TEST_SESSION: "Synthetic coordinator"}})
        policy = self.root / "_ingest/wangzjk-to-pan/v4-confirmed.py"
        policy.parent.mkdir(parents=True)
        copyfile(BRANCH / "v4-confirmed.py", policy)

    def publish(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.sender["bytes_for"](value))
        return self.sender["reference"](relative, value)

    def record(self, kind, record_id, producer, state):
        return {"schema_version": 1, "record_type": kind, "record_id": record_id, "producer": producer,
                "state": state, "observed_at": self.when, "revision": 1, "execution_allowed": True}

    def prepare(self, *, rank=True, multiple=False):
        root_name = "课包原始目录"
        root = {"source_id": "5881", "name": root_name, "is_dir": True, "size": 0}
        directories = [root_name, root_name + "/项目附件"]
        roots = [root]
        files = [{"file": root_name + "/项目附件/讲义.pdf", "bytes": len(self.actual)}]
        if multiple:
            roots.append({"source_id": "5894", "name": "第二根", "is_dir": True, "size": 0})
            directories.append("第二根")
            files.append({"file": "第二根/素材.pdf", "bytes": len(self.actual)})
        identity = {
            "site_id": self.sender["SITE"], "article_id": "901238",
            "resource_version_id": "rv_static_fixture", "source_id": "src_static_fixture",
            "source_revision": "sr_" + handoff.digest([roots, sorted(directories),
                                                        sorted(files, key=lambda row: row["file"])]),
            "article_revision": "arv_" + "a" * 64,
        }
        range_payload = {
            **identity, "schema_version": 1, "record_type": "range_manifest", "scope": "recursive",
            "complete_recursive": True, "root_count": len(roots), "roots": roots,
            "directories": directories, "files": files, "share_sha256": "b" * 64,
            "destination": self.sender["TARGET"] + "/fixture",
            "recursive_evidence": "normal_ui_exact_directory_listing",
        }
        item = {
            **identity, "queue_item_id": "wire-item", "item_rank": 1, "transfer_task_id": "wire-transfer",
            "range_manifest_ref": self.publish("_exchange/dsh/catalog/wire-range.json", range_payload),
        }
        config = {"batch_id": "wire-batch", "order_mode": "strict", "order_revision": 1,
                  "selection_sha256": handoff.selection_sha([item]),
                  "ordered_items_sha256": handoff.ordered_items_sha([item])}
        if rank:
            config.update(batch_rank=1, global_order_locked=True)
        frozen_ref = self.publish("_exchange/control/decisions/wire-frozen.json", {
            **self.record("frozen_transfer_selection", "wire-frozen", "codex-control", "frozen"),
            **config, "items": [item],
        })
        decision_ref = self.publish("_exchange/control/decisions/wire-user.json", {
            **self.record("user_confirmation", "wire-user", "codex-control", "confirmed"),
            **config, "confirmed_at": self.when, "confirmation_seq": 1, "confirmation_actor": "user",
            "authorized_task_id": "wire-task", "operation": "one_bounded_normal_baidu_ui_transfer_batch",
            "user_message_reference": "isolated user-reply fixture", "frozen_selection_ref": frozen_ref,
        })
        ref = self.publish("_exchange/control/tasks/wire-task.json", {
            **self.record("control_task", "wire-task", "codex-control", "ready"),
            "task_id": "wire-task", "plan_version": "V4", "target_session_id": LEGACY_TEST_SESSION,
            "authorization_ref": decision_ref, "inputs": {"frozen_selection_ref": frozen_ref},
        })
        plan, approval, sender_ref, facts = self.sender["build_artifacts"](ref, root=self.root, clock=self.clock)
        self.assertEqual(facts[0]["roots"], roots)
        self.assertEqual(facts[0]["bytes"], sum(row["bytes"] for row in files))
        return plan, approval, sender_ref

    def publish_contract(self, plan, approval):
        """Publish the exact sender records in the isolated fixture workspace."""
        plan["authorization_ref"] = self.publish(plan["authorization_ref"]["path"], approval)
        self.publish(f"_exchange/dsh/plans/{plan['batch_id']}.json", plan)

    def local_fixture_project(self, name, files):
        category = self.root / "分析目标下载地址/02"
        (category / "分析结果/.obsidian").mkdir(parents=True, exist_ok=True)
        source = category / "储存" / name
        for filename in files:
            target = source / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.actual)

    def dispatch_fixture(self, files=("项目附件/讲义.pdf",)):
        inputs = self.root / "分析目标下载地址"
        name = "后来人工下载使用的文件夹名"
        source = inputs / "02/储存" / name
        if not source.exists():
            self.local_fixture_project(name, files)
        registry = self.root / "调度/索引.json"
        with patch.object(batch_dispatch, "datetime", Clock):
            Clock.current = self.clock
            batch_dispatch.dispatch(inputs, registry, refresh=True, settle_seconds=1)
            Clock.current += timedelta(seconds=2)
            return batch_dispatch.dispatch(inputs, registry, refresh=True, settle_seconds=1)

    def test_builder_shape_accepts_exact_control_chain_and_single_root_projection(self):
        plan, approval, sender_ref = self.prepare()
        expected_plan_path = "_exchange/dsh/plans/wire-batch.json"
        self.assertEqual(sender_ref["path"], expected_plan_path)
        self.assertEqual(sender_ref, self.sender["reference"](expected_plan_path, plan))
        self.assertEqual(plan["authorization_ref"], self.sender["reference"](plan["authorization_ref"]["path"], approval))
        self.assertEqual((approval["batch_rank"], approval["global_order_locked"]), (1, True))
        self.publish_contract(plan, approval)
        self.assertEqual(handoff.check_confirmation(self.root, plan), set())
        outcome = self.dispatch_fixture()
        next_item = outcome["next"]
        self.assertEqual(next_item["name"], "后来人工下载使用的文件夹名")
        self.assertEqual(next_item["v4_order"]["queue_item_id"], "wire-item")
        receipt = read(self.root / "_exchange/codex/intake/wire-item.json")
        self.assertEqual(receipt["files"][0]["file"], "项目附件/讲义.pdf")
        self.assertTrue(receipt["download_complete"])

    def test_control_ref_is_independently_checked_after_repinning_outer_receipt(self):
        plan, approval, _ = self.prepare(rank=False)
        approval["control_decision_ref"]["sha256"] = "f" * 64
        self.publish_contract(plan, approval)
        with self.assertRaisesRegex(ValueError, "摘要已变"):
            handoff.check_confirmation(self.root, plan)
        outcome = self.dispatch_fixture()
        self.assertNotIn("v4_order", outcome["next"])
        self.assertIn("摘要已变", outcome["v4_order"]["warnings"][0]["reason"])

    def test_multi_root_rejects_only_first_root_download(self):
        plan, approval, _ = self.prepare(rank=False, multiple=True)
        self.publish_contract(plan, approval)
        outcome = self.dispatch_fixture()
        self.assertEqual(outcome["v4_order"]["waiting"]["queue_item_id"], "wire-item")
        self.assertFalse((self.root / "_exchange/codex/intake/wire-item.json").exists())
        self.assertIsNone(outcome["next"])
        inputs = self.root / "分析目标下载地址"
        registry = self.root / "调度/索引.json"
        self.assertIsNone(batch_dispatch.dispatch(inputs, registry)["next"])
        manifest = Path(read(registry)["bindings"]["02"]["manifest"])
        row, = read(manifest)["projects"]
        with self.assertRaisesRegex(ValueError, "整项下载"):
            batch_dispatch.require_global_turn(registry, manifest, row, user_order_reason="按指定顺序领取")

    def test_multi_root_rejects_wrapped_first_root_download(self):
        plan, approval, _ = self.prepare(rank=False, multiple=True)
        self.publish_contract(plan, approval)
        outcome = self.dispatch_fixture(("课包原始目录/项目附件/讲义.pdf",))
        self.assertEqual(outcome["v4_order"]["waiting"]["queue_item_id"], "wire-item")
        self.assertFalse((self.root / "_exchange/codex/intake/wire-item.json").exists())
        self.assertIsNone(outcome["next"])

    def test_multi_root_complete_download_becomes_eligible(self):
        plan, approval, _ = self.prepare(rank=False, multiple=True)
        self.publish_contract(plan, approval)
        files = ("课包原始目录/项目附件/讲义.pdf", "第二根/素材.pdf")
        partial = self.dispatch_fixture(files[:1])
        self.assertEqual(partial["v4_order"]["waiting"]["queue_item_id"], "wire-item")
        self.local_fixture_project("后来人工下载使用的文件夹名", files[1:])
        self.clock += timedelta(seconds=3)
        outcome = self.dispatch_fixture()
        self.assertEqual(outcome["registered_projects"], 1)
        self.assertEqual(outcome["next"]["v4_order"]["queue_item_id"], "wire-item")
        self.assertIsNone(outcome["v4_order"]["waiting"])
        receipt = read(self.root / "_exchange/codex/intake/wire-item.json")
        self.assertTrue(receipt["download_complete"])
        self.assertTrue(receipt["analysis_ready"])
        self.assertCountEqual([row["file"] for row in receipt["files"]], files)

    def test_multi_root_waiting_does_not_block_an_independent_project(self):
        plan, approval, _ = self.prepare(rank=False, multiple=True)
        self.publish_contract(plan, approval)
        self.local_fixture_project("独立项目", ("独立讲义.pdf",))
        outcome = self.dispatch_fixture()
        self.assertEqual(outcome["v4_order"]["waiting"]["queue_item_id"], "wire-item")
        self.assertFalse((self.root / "_exchange/codex/intake/wire-item.json").exists())
        self.assertEqual(outcome["next"]["name"], "独立项目")
        self.assertNotIn("v4_order", outcome["next"])

    def dedicated(self, *, successor=True, ranked=False, picked_index=0, scope_rank=1, project_folder=False):
        from transfer_requests import ACTIONS, DISPATCHES, RECEIPTS, REQUESTS, TASKS, scope_successor_id, task_record

        plan, _, _ = self.prepare()
        request_id = "transfer-" + "a" * 40
        target = "/isolated/receive"
        session = "session-00000000-0000-0000-0000-000000000222"
        scope_mode = {"acquisition_scope": "project_folder"} if project_folder else {}
        plan["items"][0]["receive_target"] = target
        requested = plan["items"]
        task_id = request_id
        if ranked:
            task_id = "transfer-" + handoff.digest(["ranked-transfer", request_id, 1])[:40]
            item = {**requested[0], "transfer_task_id": request_id + "-1"}
            ref = item["range_manifest_ref"]
            manifest = read(self.root / ref["path"])
            manifest["destination"] = target
            if project_folder:
                manifest.pop("directories")
                manifest.pop("recursive_evidence")
                revision = "sr_" + handoff.digest(["project_folder", manifest["roots"]])
                manifest.update(**scope_mode, scope="selected_roots_only", complete_recursive=False, files=[],
                                size_evidence={"kind": "upper_bound_bytes", "bytes": len(self.actual) * 2,
                                               "evidence_class": "normal_ui_official_folder_size", "observed_at": self.when},
                                source_revision=revision)
                item["source_revision"] = revision
            item["range_manifest_ref"] = self.publish(ref["path"], manifest)
            later = {**item, "item_rank": 2, "queue_item_id": "wire-later", "resource_version_id": "rv_later",
                     "article_id": "901239", "source_id": "src_later"}
            requested = [item, later]
            plan.update(**scope_mode, batch_id=task_id, record_id=task_id, items=[{**requested[picked_index], "item_rank": 1}])
        request_ref = self.publish(REQUESTS + request_id + ".json", {
            "record_id": request_id, "record_type": "transfer_request", "execution_allowed": False,
            "receive_target": target, "order_mode": "strict", "items": requested, "observed_at": self.when,
        })
        inputs = {"kind": "dedicated_transfer_readback", "transfer_request_ref": request_ref}

        def scope(scope_id, *, ranked_scope=False):
            scope_inputs = {**inputs, **scope_mode, "item_rank": scope_rank} if ranked_scope else inputs
            task_ref = self.publish(TASKS + scope_id + ".json", task_record(scope_id, self.when, scope_inputs))
            proof = {"transfer_request_ref": request_ref, "target": target,
                     "range_manifests": [item["range_manifest_ref"] for item in plan["items"]]}
            if ranked_scope:
                picked = plan["items"][0]
                visibility = {"share_file_list_visible": True}
                if project_folder:
                    visibility = {"project_folder_visible": True, "root_count": 1,
                                  "size_evidence": manifest["size_evidence"], "source_root_id": manifest["roots"][0]["source_id"]}
                proof.update(**scope_mode, account_matches=True, target_readback_verified=True, cloud_submissions=0,
                             observed_at=self.when,
                             browser_binding={"browserSession": "test-browser", "siteTab": "site", "panTab": "share", "accountTab": "account"},
                             item_results=[{"item_rank": scope_rank, "article_id": picked["article_id"], "observed_at": self.when,
                                            "resource_version_id": picked["resource_version_id"], "browser_tab_id": "share",
                                            "canonical_share_sha256": manifest["share_sha256"], **visibility}])
            receipt_ref = self.publish(RECEIPTS + scope_id + ".json", {
                "task_id": scope_id, "task_sha256": task_ref["sha256"], "session_id": session,
                "record_type": "dsh_receipt", "producer": "dsh", "execution_allowed": False,
                "state": "needs_followup" if ranked_scope else "ready_for_review",
                "result": {"dedicated_transfer_readback": proof},
            })
            return task_ref, receipt_ref

        scope_id = request_id + "-scope"
        task_ref, receipt_ref = scope(scope_id)
        link_path = ACTIONS + scope_id + "-next.json"
        dispatch_path = None
        if successor:
            next_id = scope_successor_id(request_id, request_ref, task_ref, receipt_ref)
            next_task, next_receipt = scope(next_id, ranked_scope=ranked)
            self.publish(link_path, {"request_ref": request_ref, "previous_scope_ref": task_ref,
                          "previous_receipt_ref": receipt_ref, "next_scope_ref": next_task})
            attempt = {"taskId": next_id, "sha256": next_task["sha256"], "sessionId": session,
                       "kind": "dedicated_transfer_readback"}
            self.publish(DISPATCHES + next_id + ".attempt.json", attempt)
            dispatch_path = DISPATCHES + next_id + ".accepted.json"
            self.publish(dispatch_path, {**attempt, "accepted": True})
            receipt_ref = next_receipt
        bindings = {"transfer_request_ref": request_ref, "scope_receipt_ref": receipt_ref, "receive_target": target}
        bindings.update(scope_mode)
        if ranked:
            bindings["request_item_rank"] = 1
        task = {"task_id": task_id, "target_role": "dedicated_dsh", "target_session_id": session,
                "inputs": {**bindings, "kind": "confirmed_transfer"}, "execution_allowed": True}
        channel = "local_operator_console" if ranked and not project_folder else "local_operator_dialog"
        decision = {**bindings, "target_session_id": session, "batch_id": task_id, "order_mode": "strict",
                    "user_message_reference": f"{channel}:{task_id}"}
        return task, decision, plan, link_path, dispatch_path

    def test_dedicated_successor_uses_same_request_and_pinned_scope(self):
        task, decision, plan, link_path, _ = self.dedicated()
        handoff.dedicated_control_proof(self.root, task, decision, plan)
        link = read(self.root / link_path)
        link["request_ref"] = {**link["request_ref"], "sha256": "1" * 64}
        self.publish(link_path, link)
        with self.assertRaisesRegex(ValueError, "续核记录不一致"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)

    def test_dedicated_successor_requires_matching_dispatch_and_resource(self):
        task, decision, plan, _, dispatch_path = self.dedicated()
        plan["items"][0]["resource_version_id"] = "rv_changed"
        with self.assertRaisesRegex(ValueError, "资源或版本"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)
        plan["items"][0]["resource_version_id"] = "rv_static_fixture"
        plan["items"][0]["source_id"] = "src_changed"
        with self.assertRaisesRegex(ValueError, "资源或版本"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)
        plan["items"][0]["source_id"] = "src_static_fixture"
        dispatch = read(self.root / dispatch_path)
        self.publish(dispatch_path, {**dispatch, "sessionId": "foreign-session"})
        with self.assertRaisesRegex(ValueError, "未接收"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)

    def test_dedicated_initial_scope_legacy_without_dispatch_records(self):
        task, decision, plan, _, _ = self.dedicated(successor=False)
        handoff.dedicated_control_proof(self.root, task, decision, plan)
        self.dedicated()
        handoff.dedicated_control_proof(self.root, task, decision, plan)

    def publish_head_fixture(self, task, plan):
        from transfer_requests import publish_authorized

        inputs = task["inputs"]
        request_ref = inputs["transfer_request_ref"]
        request = read(self.root / request_ref["path"])
        selection = {"request_ref": request_ref, "request": request, "receipt_ref": inputs["scope_receipt_ref"],
                     "items": plan["items"], "target": request["receive_target"]}
        mode = inputs.get("acquisition_scope")
        if mode is not None:
            selection["acquisition_scope"] = mode
        session = task["target_session_id"]
        child_ref = publish_authorized(self.root, request["record_id"], selection, session=session,
                                       intake={"version_id": "legacy", "root": "分析目标下载地址"}, expected_item_rank=1,
                                       acquisition_scope=mode,
                                       confirmation_channel="local_operator_dialog" if mode else "local_operator_console")
        child = read(self.root / child_ref["path"])
        user_confirmation = read(self.root / child["authorization_ref"]["path"])
        actual, approval, plan_ref, _ = self.sender["build_artifacts"](
            child_ref, root=self.root, clock=datetime.fromisoformat(user_confirmation["confirmed_at"]), expected_session=session)
        self.assertEqual(plan_ref["path"], f"_exchange/dsh/plans/{task['task_id']}.json")
        self.assertEqual(actual["items"], selection["items"])
        self.publish_contract(actual, approval)
        return actual

    def test_first_item_uses_exact_child_and_existing_material_checks(self):
        task, decision, plan, _, _ = self.dedicated(ranked=True)
        actual = self.publish_head_fixture(task, plan)
        self.assertEqual(handoff.check_confirmation(self.root, actual), set())
        decision["request_item_rank"] = True
        with self.assertRaisesRegex(ValueError, "对应原申请的当前顺位及其实际续核任务"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)

    def test_project_folder_plan_does_not_substitute_a_file_inventory(self):
        task, _, plan, _, _ = self.dedicated(ranked=True, project_folder=True)
        actual = self.publish_head_fixture(task, plan)
        self.assertEqual(handoff.check_confirmation(self.root, actual), set())
        item = actual["items"][0]
        self.assertEqual(handoff.load_range(self.root, item, require_dsh=True), ("selected_roots_only", {}))
        ref = item["range_manifest_ref"]
        manifest = read(self.root / ref["path"])
        tampered = {**manifest, "files": [{"file": "伪造/内容.txt", "bytes": 1}]}
        wrong = {**item, "range_manifest_ref": self.publish(ref["path"], tampered)}
        with self.assertRaisesRegex(ValueError, "越界明细"):
            handoff.load_range(self.root, wrong, require_dsh=True)

    def test_project_folder_official_unknown_capacity_never_supplies_fabricated_bytes(self):
        _, _, plan, _, _ = self.dedicated(ranked=True, project_folder=True)
        item = plan["items"][0]
        ref = item["range_manifest_ref"]
        manifest = read(self.root / ref["path"])
        unknown = {"kind": "unknown", "evidence_class": "normal_ui_official_folder_size_unavailable",
                   "observed_at": self.when}
        manifest["size_evidence"] = unknown
        with self.assertRaisesRegex(ValueError, "引用"):
            handoff.validate_project_folder_range(item, manifest)
        manifest["capacity_policy_ref"] = self.publish(
            "_exchange/control/decisions/transfer-fixture-elastic-capacity.json", {"capacity_policy": "fixture"})
        manifest.update(producer="dsh", observed_at=self.when)
        item = {**item, "range_manifest_ref": self.publish(ref["path"], manifest)}
        self.assertEqual(handoff.load_range(self.root, item, require_dsh=True), ("selected_roots_only", {}))
        for invalid in ({"producer": "codex-control"}, {"observed_at": "2026-11-30T12:00:00"}):
            wrong = {**item, "range_manifest_ref": self.publish(ref["path"], {**manifest, **invalid})}
            with self.assertRaises(ValueError):
                handoff.load_range(self.root, wrong, require_dsh=True)
        with self.assertRaisesRegex(ValueError, "不得填入推测值"):
            handoff.validate_project_folder_range(item, {**manifest, "size_evidence": {**unknown, "bytes": 0}})

    def test_ranked_singleton_requires_exact_project_folder_member_of_frozen_acquisition_group(self):
        from grouped_acquisition import GROUPS, group_identity
        from transfer_requests import REQUESTS, base_record, payload, publish_record, reference

        task, decision, plan, _, _ = self.dedicated(ranked=True, project_folder=True)
        request_path = task["inputs"]["transfer_request_ref"]["path"]
        original = read(self.root / request_path)
        receipt = read(self.root / task["inputs"]["scope_receipt_ref"]["path"])
        proof = receipt["result"]["dedicated_transfer_readback"]
        scope = read(self.root / "_exchange/control/tasks" / (receipt["task_id"] + ".json"))
        items = original["items"]
        versions = [item["resource_version_id"] for item in items]
        review_ids = ["review-first", "review-second"]
        snapshot, revision = "snapshot-group", 4
        group_id = group_identity(snapshot, revision, review_ids, versions)
        shared = {**original, "producer": "codex-control", "transport_first": True, "snapshot_id": snapshot,
                  "draft_revision": revision, "acquisition_group_id": group_id}
        first = {**shared, "review_id": review_ids[0], "items": [items[0]]}
        second_id = "transfer-" + "b" * 40
        second = {**shared, "record_id": second_id, "review_id": review_ids[1],
                  "items": [{**items[1], "item_rank": 1}]}
        first_ref = reference(request_path, payload(first))
        second_ref = reference(REQUESTS + second_id + ".json", payload(second))
        (self.root / request_path).write_bytes(payload(first))
        for record in (task["inputs"], decision, scope["inputs"], proof):
            record["transfer_request_ref"] = first_ref

        def verify(request=first, *, successor=False):
            handoff.validate_ranked_request_item(self.root, request, task, decision, plan, scope, proof,
                                                 successor=successor)

        with self.assertRaisesRegex(ValueError, "原申请的当前顺位"):
            verify({**first, "acquisition_group_id": None}, successor=True)
        with self.assertRaisesRegex(ValueError, "交接回执还未到"):
            verify()
        publish_record(self.root, GROUPS, group_id, {
            **base_record("grouped_acquisition", group_id, "prepared", self.when),
            "snapshot_id": snapshot, "draft_revision": revision, "resource_version_ids": versions,
            "requests": [first, second], "request_refs": [first_ref, second_ref],
        })
        verify()
        with self.assertRaisesRegex(ValueError, "冻结取得组成员不一致"):
            verify({**first, "review_id": "review-changed"})
        for record in (task["inputs"], decision, scope["inputs"], proof):
            record["transfer_request_ref"] = {**first_ref, "sha256": second_ref["sha256"]}
        with self.assertRaisesRegex(ValueError, "冻结取得组成员不一致"):
            verify()

    def test_ranked_elastic_capacity_and_batch_work_order_require_the_same_user_bound_request(self):
        from transfer_requests import CAPACITY_WARNING_BYTES, DECISIONS

        task, decision, plan, _, _ = self.dedicated(ranked=True, project_folder=True)
        inputs = task["inputs"]
        original = inputs["transfer_request_ref"]["path"]
        request = {**read(self.root / original), "producer": "codex-control",
                   "state": "await_dsh_scope", "transport_first": True}
        request_ref = self.publish(original, request)
        request_id = request["record_id"]
        context = {"schema_version": 1, "producer": "codex-control", "execution_allowed": False,
                   "confirmation_actor": "user", "confirmed_at": self.when, "request_ref": request_ref}
        policy_name = request_id + "-elastic-capacity"
        policy_ref = self.publish(DECISIONS + policy_name + ".json", {
            **context, "record_type": "user_elastic_cloud_capacity", "record_id": policy_name, "state": "confirmed",
            "confirmation_channel": "codex_direct_user_choice", "warning_free_bytes": CAPACITY_WARNING_BYTES,
            "user_message_reference": "call_" + "1" * 24,
        })
        work_name = request_id + "-user-work-order"
        order_ref = self.publish(DECISIONS + work_name + ".json", {
            **context, "record_type": "user_batch_acquisition_order", "record_id": work_name,
            "confirmation_channel": "codex_direct_user_work_order",
            "operations": ["transfer_project_folder", "download_project_folder"],
            **{key: "12345678-1234-1234-1234-123456789012"
               for key in ("user_thread_id", "user_turn_id", "user_message_id")},
        })
        bindings = {"transfer_request_ref": request_ref, "capacity_policy_ref": policy_ref, "batch_order_ref": order_ref}
        inputs.update(bindings)
        decision.update(**bindings, user_message_reference="codex_user_batch_order:" + work_name)
        receipt = read(self.root / inputs["scope_receipt_ref"]["path"])
        proof = receipt["result"]["dedicated_transfer_readback"]
        scope = read(self.root / "_exchange/control/tasks" / (receipt["task_id"] + ".json"))
        scope["inputs"]["capacity_policy_ref"] = policy_ref
        proof["capacity_policy_ref"] = policy_ref
        item = plan["items"][0]
        manifest_path = item["range_manifest_ref"]["path"]
        manifest = read(self.root / manifest_path)
        evidence = {"kind": "unknown", "evidence_class": "normal_ui_official_folder_size_unavailable",
                    "observed_at": self.when}
        manifest.update(size_evidence=evidence, capacity_policy_ref=policy_ref)
        proof["item_results"][0]["size_evidence"] = evidence
        item["range_manifest_ref"] = self.publish(manifest_path, manifest)
        handoff.validate_ranked_request_item(self.root, request, task, decision, plan, scope, proof, successor=True)
        with self.assertRaisesRegex(ValueError, "容量政策引用"):
            proof["capacity_policy_ref"] = {**policy_ref, "sha256": "0" * 64}
            handoff.validate_ranked_request_item(self.root, request, task, decision, plan, scope, proof, successor=True)
        proof["capacity_policy_ref"] = policy_ref
        with self.assertRaisesRegex(ValueError, "用户委托已变化"):
            inputs["batch_order_ref"] = decision["batch_order_ref"] = {**order_ref, "sha256": "0" * 64}
            handoff.validate_ranked_request_item(self.root, request, task, decision, plan, scope, proof, successor=True)

    def test_project_folder_partial_reservation_blocks_claim_and_reuses_the_same_identity(self):
        task, _, plan, _, _ = self.dedicated(ranked=True, project_folder=True)
        actual = self.publish_head_fixture(task, plan)
        item = actual["items"][0]
        binding = {"source": str(self.root / "分析目标下载地址/02/储存")}
        row = {"name": "原项目", "id": "local-project", "status": batch_dispatch.batch.PENDING,
               "metadata": [{"file": "暂存内容.zip", "bytes": 1, "mtime_ns": 1}]}
        source = "分析目标下载地址/02/储存/原项目"
        receipt = {"acquisition_scope": "project_folder", "source_folder": source,
                   "download_complete": False, "state": "awaiting_project_folder_provider"}
        plans = {actual["batch_id"]: actual}
        intakes = {}
        with patch.object(handoff, "download_evidence", return_value={item["queue_item_id"]: receipt}):
            for _ in range(2):
                self.assertEqual(batch_dispatch.match_intakes(self.root, plans, intakes, [(binding, row)], {}),
                                 ([], {row["id"]}))
        self.assertEqual(intakes, {})
        self.assertFalse((self.root / "_exchange/codex/intake").exists())

    def test_first_item_rejects_later_item_even_if_all_selected_records_agree(self):
        task, decision, plan, _, _ = self.dedicated(ranked=True, picked_index=1)
        with self.assertRaisesRegex(ValueError, "原申请当前顺位的资料版本不一致"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)
        task, decision, plan, _, _ = self.dedicated(ranked=True, scope_rank=2)
        with self.assertRaisesRegex(ValueError, "对应原申请的当前顺位及其实际续核任务"):
            handoff.dedicated_control_proof(self.root, task, decision, plan)


if __name__ == "__main__":
    unittest.main()
