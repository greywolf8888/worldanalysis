"""Check stable partial intake and ordered release on isolated local artifacts."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

WORKTREE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKTREE / "_tools/course_production"))

import batch
from batch_dispatch import (UNIFIED_LAYOUT, brief_next, candidates, discover, dispatch_selection, load_bound,
                            match_intakes, planned_work, require_global_turn)
import handoff_order as handoff
from project import CourseProject, sha


class CourseHandoffProgress(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=WORKTREE.parent)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.folder = self.root / "分析目标下载地址/技术工具/储存/验证项目"
        self.folder.mkdir(parents=True)
        self.item = {"queue_item_id": "item-1", "resource_version_id": "version-1", "site_id": "test",
                     "article_id": "sample-1", "article_revision": "article-1", "source_id": "source-1",
                     "source_revision": "revision-1", "item_rank": 1, "receive_target": "/authorised",
                     "range_manifest_ref": {"path": "_exchange/dsh/catalog/range.json", "sha256": "1" * 64}}

    def write(self, relative, value):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return handoff.evidence_file(self.root, relative)

    def put_partial(self):
        (self.folder / "讲义.pdf").write_bytes(b"%PDF-1.7 fake revision fixture")
        self.manifest = self.root / "整理结果/技术工具批次.json"
        self.binding = {"source": str(self.folder.parent), "category": "技术工具", "manifest": str(self.manifest)}
        self.row = batch.observe_folder(self.folder.parent, self.folder, 1)
        self.plan = {"batch_id": "batch", "order_revision": 1, "order_mode": "strict", "observed_at": "2026-11-29T12:00:00Z",
                     "acquisition_scope": "project_folder", "items": [self.item], "confirmation_seq": 1,
                     "confirmation_task_ref": {"path": "_exchange/control/tasks/first.json"}}
        self.proof = {"queue_item_id": "item-1", "source_revision": "revision-1", "acquisition_scope": "project_folder",
                      "source_folder": self.folder.relative_to(self.root).as_posix(), "state": "partial",
                      "stable_scope_verified": True, "download_complete": False, "files": self.row["metadata"],
                      "target_roots": {"转存后实际母文件夹": "verified-target-1"},
                      "range_manifest_ref": self.item["range_manifest_ref"],
                      "download_authorization_ref": {"path": "_exchange/control/download-authorizations/fixture.json", "sha256": "2" * 64},
                      "download_receipt_ref": {"path": "_exchange/dsh/download-receipts/fixture.json", "sha256": "3" * 64}}
        self.plans, self.pairs = {"batch": self.plan}, [(self.binding, self.row)]

    def test_stable_partial_progress_does_not_allow_analysis_or_full_acceptance(self):
        self.put_partial()
        self.proof["files"] = [{**entry, "sha256": sha(self.folder / entry["file"])} for entry in self.proof["files"]]
        intakes = {}
        with patch.object(handoff, "download_evidence", return_value={"item-1": self.proof}):
            warnings, _ = match_intakes(self.root, self.plans, intakes, self.pairs, {})
            self.assertFalse(warnings)
            intake = intakes["item-1"]
            self.assertFalse(intake["analysis_ready"])
            self.assertFalse(intake["download_complete"])
            self.assertEqual(intake["observed_names"], {"strength": "weak", "mother": "转存后实际母文件夹",
                            "children": "local_received_paths"})
            intake_path = "_exchange/codex/intake/item-1.json"
            self.assertEqual(json.loads((self.root / intake_path).read_text(encoding="utf-8")), intake)
            registry = {"root": str(self.root / "分析目标下载地址"), "bindings": {"技术工具": self.binding},
                        "v4_handoff": {"plans": self.plans, "intakes": intakes}}
            self.write(self.manifest.relative_to(self.root).as_posix(), {"schema": batch.SCHEMA, "projects": [self.row]})
            registry_path = self.root / handoff.COURSE_REGISTRY
            with patch.object(handoff, "download_verifier", return_value=(lambda *_args, **_kwargs: self.proof, "session")):
                for analysis_ready in (False, True):
                    with self.subTest(stored_analysis_ready=analysis_ready):
                        intakes["item-1"] = {**intake, "analysis_ready": analysis_ready}
                        self.write(intake_path, intakes["item-1"])
                        self.write(handoff.COURSE_REGISTRY, registry)
                        self.assertFalse(planned_work(registry, self.pairs)[0].ready)
                        selection = dispatch_selection(load_bound(registry), registry)
                        self.assertIsNone(selection.pair)
                        self.assertEqual(selection.waiting["queue_item_id"], "item-1")
                        with self.assertRaisesRegex(ValueError, "不可领取"):
                            require_global_turn(registry_path, self.manifest, self.row)
                        with self.assertRaisesRegex(ValueError, "实收"):
                            require_global_turn(registry_path, self.manifest, self.row, "用户明确指定验证项目优先")
                intakes["item-1"] = intake
                self.write(intake_path, intake)
                self.write(handoff.COURSE_REGISTRY, registry)
                incorrect = {**intake, "observed_names": {**intake["observed_names"], "mother": "别的文件夹"}}
                with self.assertRaisesRegex(ValueError, "实际转存显示不一致"):
                    handoff.verify_intake_download(self.root, self.plan, self.item, incorrect)
                with self.assertRaisesRegex(ValueError, "尚有范围待收"):
                    handoff.require_full_publication_scope(self.root, self.folder, self.row["metadata"], "完整验收")
                handoff.require_full_publication_scope(self.root, self.folder, self.row["metadata"], "核心待补")
                (self.folder / "进行中的附件.download").write_bytes(b"still downloading")
                self.row["metadata"] = batch.metadata(self.folder)
                self.assertEqual(match_intakes(self.root, self.plans, intakes, self.pairs, {})[1], {self.row["id"]})
                self.assertFalse(planned_work(registry, self.pairs)[0].ready)

    def test_original_rank_cannot_advance_from_partial_or_wrong_parent(self):
        self.put_partial()
        request_id = "transfer-" + "a" * 40
        request = {"record_id": request_id, "record_type": "transfer_request", "order_mode": "strict",
                   "execution_allowed": False, "items": [self.item, {**self.item, "article_id": "other", "item_rank": 2}]}
        request_ref = self.write(f"_exchange/control/transfer-requests/{request_id}.json", request)
        self.write(handoff.COURSE_REGISTRY, {"present": True})
        child = handoff.ranked_transfer_id(request_id, 1)
        self.write(f"_exchange/dsh/plans/{child}.json", {"present": True})
        self.write("_exchange/codex/intake/item-1.json", {"download_complete": False})
        self.assertIsNone(handoff.ranked_delivery(self.root, request_ref, 1))
        self.assertFalse((self.root / "_exchange/codex/ranked-deliveries").exists())
        with self.assertRaisesRegex(ValueError, "原申请顺位不一致"):
            handoff.validate_ranked_delivery(self.root, request_ref, 1, {
                "path": f"_exchange/codex/ranked-deliveries/{request_id}-rank-2.json", "sha256": "0" * 64})

    def test_grouped_partial_download_is_reserved_until_this_project_is_complete(self):
        self.put_partial()
        intakes = {}
        grouped = {**self.proof, "complete_group_download_required": True}
        with patch.object(handoff, "download_evidence", return_value={"item-1": grouped}):
            _, held = match_intakes(self.root, self.plans, intakes, self.pairs, {})
            self.assertEqual(held, {self.row["id"]})
            self.assertFalse(intakes)
            grouped.update(state="bytes_verified", download_complete=True)
            _, held = match_intakes(self.root, self.plans, intakes, self.pairs, {})
            self.assertFalse(held)
            self.assertTrue(intakes["item-1"]["analysis_ready"])
            self.assertTrue(intakes["item-1"]["download_complete"])

    def test_complete_group_member_is_available_while_siblings_partial_intake_waits(self):
        self.put_partial()
        other_folder = self.folder.with_name("另一项目")
        other_folder.mkdir()
        (other_folder / "另一讲义.pdf").write_bytes(b"%PDF-1.7 other revision fixture")
        other_row = batch.observe_folder(other_folder.parent, other_folder, 2)
        other_item = {**self.item, "queue_item_id": "item-2", "resource_version_id": "version-2",
                      "article_id": "sample-2", "source_id": "source-2", "source_revision": "revision-2"}
        other_task = {"path": "_exchange/control/tasks/second.json"}
        other_plan = {**self.plan, "batch_id": "other-batch", "confirmation_seq": 2, "items": [other_item],
                      "confirmation_task_ref": other_task}
        complete = {**self.proof, "state": "bytes_verified", "download_complete": True,
                    "complete_group_download_required": True}
        partial = {**self.proof, "queue_item_id": "item-2", "source_revision": "revision-2",
                   "source_folder": other_folder.relative_to(self.root).as_posix(), "files": other_row["metadata"],
                   "download_authorization_ref": {"path": "_exchange/control/download-authorizations/other.json", "sha256": "4" * 64},
                   "download_receipt_ref": {"path": "_exchange/dsh/download-receipts/other.json", "sha256": "5" * 64}}
        downloads = {self.plan["confirmation_task_ref"]["path"]: complete, other_task["path"]: partial}

        def evidence(_workspace, task_ref):
            proof = downloads[task_ref["path"]]
            return {proof["queue_item_id"]: proof}

        def verify(_workspace, *, transfer_task_ref, **_refs):
            return downloads[transfer_task_ref["path"]]

        plans = {**self.plans, "other-batch": other_plan}
        pairs = [*self.pairs, (self.binding, other_row)]
        bound = [(self.binding, {"projects": [self.row, other_row]})]
        intakes = {}
        info = {"root": str(self.root / "分析目标下载地址"), "v4_handoff": {"plans": plans, "intakes": intakes}}
        with (patch.object(handoff, "download_evidence", side_effect=evidence),
              patch.object(handoff, "download_verifier", return_value=(verify, "session"))):
            match_intakes(self.root, plans, intakes, pairs, {})
            selection = dispatch_selection(bound, info)
            self.assertEqual(selection.pair, (self.binding, self.row))
            self.assertEqual(selection.order["queue_item_id"], "item-1")
            self.assertEqual(selection.waiting["queue_item_id"], "item-2")
        self.assertTrue(intakes["item-1"]["download_complete"])
        self.assertTrue(intakes["item-1"]["analysis_ready"])
        self.assertFalse(intakes["item-2"]["download_complete"])
        self.assertFalse(intakes["item-2"]["analysis_ready"])

    def test_unified_intake_preserves_original_names_and_requires_exact_version_before_claim(self):
        root = self.root / "分析目标下载地址"
        source = root / "储存"
        vault = root / "技术工具/分析结果"
        vault.mkdir()
        policy = self.root / "_ingest/wangzjk-to-pan/v4-review/workspace_paths.py"
        policy.parent.mkdir(parents=True)
        policy.write_text("", encoding="utf-8")
        version, other = "rv_" + "a" * 64, "rv_" + "b" * 64
        intact, unrelated = (source / token / "同名课程" for token in (version, other))
        for path in (intact, unrelated):
            path.mkdir(parents=True)
            (path / "操作说明.txt").write_text("原作者的稳定文本由指定分析者核定。", encoding="utf-8")
        bindings = {"paths": {"intake": str(source), "delivery_vault": str(vault)}, "intake_layout": UNIFIED_LAYOUT}
        with patch("batch_dispatch.run_path", return_value={"path_bindings": lambda **_opts: bindings}):
            groups, unknown = discover(root)
        binding = next(group for group in groups if group.get("layout") == UNIFIED_LAYOUT)
        binding["manifest"] = str(self.root / "整理结果/统一批次.json")
        self.assertTrue(any(group.get("category") == "技术工具" for group in groups))
        self.assertNotIn("储存", [row["category"] for row in unknown])
        self.assertCountEqual(candidates(source, UNIFIED_LAYOUT), (intact, unrelated))
        first, second = (batch.observe_folder(source, path, pos) for pos, path in enumerate((intact, unrelated), 1))
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(brief_next((binding, first))["name"], "同名课程")
        queue = {"source": str(source), "vault": str(vault), "projects": [first, second]}
        bound = [(binding, queue)]
        info = {"root": str(root)}
        self.assertIsNone(dispatch_selection(bound, info).pair)
        self.put_partial()
        item = {**self.item, "resource_version_id": version}
        plan = {**self.plan, "confirmation_seq": 1, "items": [item]}
        proof = {**self.proof, "state": "bytes_verified", "download_complete": True,
                 "source_folder": intact.relative_to(self.root).as_posix(), "files": first["metadata"]}
        intakes = {}
        with patch.object(handoff, "download_evidence", return_value={"item-1": {
                **proof, "source_folder": unrelated.relative_to(self.root).as_posix(), "files": second["metadata"]}}):
            self.assertEqual(match_intakes(self.root, {"batch": plan}, intakes, [(binding, second)], {})[1], {second["id"]})
            self.assertFalse(intakes)
        with patch.object(handoff, "download_evidence", return_value={"item-1": proof}):
            self.assertEqual(match_intakes(self.root, {"batch": plan}, intakes, [(binding, first)], {}), ([], set()))
        info["v4_handoff"] = {"plans": {"batch": plan}, "intakes": intakes}
        with patch.object(handoff, "download_verifier", return_value=(lambda *_args, **_kwargs: proof, "session")):
            self.assertEqual(dispatch_selection(bound, info).pair, (binding, first))

    def test_direct_user_scope_consumes_the_same_frozen_plan_only_after_executor_verification(self):
        task_id = "transfer-" + "c" * 40
        session = "session-11111111-1111-4111-8111-111111111111"
        activated = "2026-11-30T02:10:00+08:00"
        decision = {"schema_version": 1, "record_type": "user_confirmation", "producer": "codex-control",
                    "state": "confirmed", "execution_allowed": True, "confirmation_actor": "user",
                    "authorized_task_id": task_id, "operation": "one_bounded_normal_baidu_ui_transfer_batch",
                    "user_message_reference": "codex_direct_user_scope:call_" + "a" * 32,
                    "target_session_id": session, "direct_reply": {}, "scope_activation_at": activated}
        decision_ref = self.write(f"_exchange/control/decisions/{task_id}.json", decision)
        task_ref = self.write(f"_exchange/control/tasks/{task_id}.json", {
            "schema_version": 1, "record_type": "control_task", "producer": "codex-control", "state": "ready",
            "plan_version": "V4", "task_id": task_id, "target_role": "dedicated_dsh", "target_session_id": session,
            "authorization_ref": decision_ref, "inputs": {"kind": "confirmed_transfer"}})
        plan = {"batch_id": task_id, "confirmation_task_ref": task_ref, "acquisition_scope": "project_folder"}
        relative = f"_exchange/dsh/plans/{task_id}.json"
        plan_ref = self.write(relative, plan)
        confirmation = {"producer": "dsh-ui", "confirmation_channel": "codex_control_record_of_actual_user_reply",
                        "control_decision_ref": decision_ref}
        verify = Mock()
        with patch.object(handoff, "run_path", return_value={"build_artifacts": verify}):
            verify.return_value = (plan, confirmation, plan_ref, [])
            self.assertTrue(handoff.control_proof(self.root, plan, confirmation))
            verify.assert_called_once_with(task_ref, root=self.root, clock=handoff.instant(activated),
                                           expected_session=session, reconstruct_saved=True)
            verify.return_value = (plan, confirmation, {**plan_ref, "sha256": "1" * 64}, [])
            with self.assertRaisesRegex(ValueError, "原正式任务不一致"):
                handoff.control_proof(self.root, plan, confirmation)

    def test_named_resource_disposition_pins_exact_intake_and_readable_entry(self):
        source_id, source_hash, content_hash = "local-project", "1" * 64, "2" * 64
        item = {"article_id": "123"}
        intake = {"resource_version_id": "rv-example", "source_revision": "sr-example", "queue_item_id": "item",
                  "source_folder": self.folder.relative_to(self.root).as_posix(), "batch_id": "frozen-batch",
                  "range_manifest_ref": {"path": "fixture-manifest", "sha256": "3" * 64},
                  "download_authorization_ref": {"path": "fixture-auth", "sha256": "4" * 64},
                  "download_receipt_ref": {"path": "fixture-download", "sha256": "5" * 64}}
        intake_ref = self.write("_exchange/codex/intake/item.json", intake)
        root = {"schema": 1, "kind": "archive", "source_id": source_id, "source_sha256": source_hash,
                "content_sha256": content_hash, "resource_version_id": intake["resource_version_id"],
                "source_revision": intake["source_revision"], "basis": "收到的是软件资料"}
        candidate = {**root, "article_id": 123, "source_folder": str(self.folder), "transfer_batch_id": intake["batch_id"],
                     "download_complete": True, **{key: intake[key] for key in ("queue_item_id", "range_manifest_ref",
                         "download_authorization_ref", "download_receipt_ref")}}
        candidate_ref = self.write("_temp/资源留档候选.json", candidate)
        entry_name = "整理结果/软件资源/正式资源.md"
        entry = self.root / entry_name
        entry.parent.mkdir(parents=True)
        entry.write_text("# 正式软件资源及来件入口\n", encoding="utf-8")
        entry_ref = handoff.evidence_file(self.root, entry_name)
        readback_ref = self.write("_qa/资源末段读回.json", {"article_id": 123, "candidate": candidate_ref, "entry": entry_ref,
            "reached_end": True, "file_bytes": entry.stat().st_size,
            "source_identity": {"source_sha256": source_hash, "content_sha256": content_hash}})
        self.write("整理结果/生产控制/上线状态.json", {"test_thread": "designated-reviewer", "analysis_thread": "analyst"})
        stamp = "2026-11-30T22:30:35+08:00"
        review = {**root, "decision": "通过", "article_id": "123", "candidate": candidate_ref,
                  "candidate_sha256": candidate_ref["sha256"], "resource_entry_ref": entry_ref, "resource_readback_ref": readback_ref,
                  "reviewed_at": stamp, "reviewer_thread_id": "designated-reviewer", "independent_teaching_in_received_originals": False,
                  "reviewer": {"role": "测试agent", "thread_id": "designated-reviewer", "reviewed_at": stamp}}
        review_ref = self.write("_qa/资源签收.json", review)
        archive_ref = self.write("_temp/正式留档证据.json", {**root, "resource_entry_ref": entry_ref,
            "disposition_candidate_ref": candidate_ref, "resource_readback_ref": readback_ref, "independent_review_ref": review_ref})
        row = {"id": source_id, "status": batch.ARCHIVED, "source_sha256": source_hash, "content_sha256": content_hash,
               "archive_evidence": {**archive_ref, "path": str(self.root / archive_ref["path"])}}

        self.assertEqual(handoff.verified_resource_archive(self.root, row, item, intake_ref, intake)["resource_entry_ref"], entry_ref)
        with self.assertRaisesRegex(ValueError, "不是同一版本"):
            handoff.verified_resource_archive(self.root, row, item, intake_ref, {**intake, "queue_item_id": "other"})
        entry.write_text("# 留档签收后的不同正文\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "实际阅读回证或在位文件已变化"):
            handoff.verified_resource_archive(self.root, row, item, intake_ref, intake)

    def test_exact_signed_delivery_is_sealed_once_with_real_intake_and_installed_bytes(self):
        self.put_partial()
        request_id = "transfer-" + "b" * 40
        request_ref = self.write(f"_exchange/control/transfer-requests/{request_id}.json", {
            "record_id": request_id, "record_type": "transfer_request", "order_mode": "strict", "execution_allowed": False,
            "items": [self.item, {**self.item, "article_id": "other", "item_rank": 2}]})
        child = handoff.ranked_transfer_id(request_id, 1)
        task_ref = self.write(f"_exchange/control/tasks/{child}.json", {"task_id": child, "execution_allowed": True,
            "inputs": {"transfer_request_ref": request_ref, "request_item_rank": 1, "acquisition_scope": "project_folder"}})
        item = {**self.item, "transfer_task_id": f"{request_id}-1"}
        observed = "2026-11-29T12:00:00Z"
        plan = {**self.plan, "batch_id": child, "record_id": child, "confirmed_at": observed,
                "schema_version": 1, "record_type": "confirmed_plan", "producer": "dsh", "revision": 1,
                "state": "confirmed", "execution_allowed": True, "confirmation_seq": 1,
                "items": [item], "selection_sha256": handoff.selection_sha([item]), "confirmation_task_ref": task_ref,
                "authorization_ref": {"path": "_exchange/dsh/authorizations/one.json", "sha256": "5" * 64}}
        self.write(f"_exchange/dsh/plans/{child}.json", plan)
        intake = {key: self.proof[key] for key in ("queue_item_id", "source_revision", "source_folder", "files",
                  "range_manifest_ref", "download_authorization_ref", "download_receipt_ref")}
        intake.update(schema_version=1, record_type="local_intake", producer="codex-course", revision=1,
                      observed_at=observed, state="matched", execution_allowed=True, batch_id=child, record_id="item-1",
                      resource_version_id=item["resource_version_id"], source_id=item["source_id"],
                      accepted_order_revision=1, local_project_id=self.row["id"], download_complete=True, analysis_ready=True)
        for field in ("download_authorization_ref", "download_receipt_ref"):
            intake[field] = self.write(intake[field]["path"], {"fixture": field})
        intake_ref = self.write("_exchange/codex/intake/item-1.json", intake)
        self.assertEqual(handoff.validate_ranked_intake(self.root, request_ref, 1, intake_ref, verify_bytes=False)["intake"], intake)
        with self.assertRaises(ValueError):
            handoff.validate_ranked_intake(self.root, request_ref, 2, intake_ref, verify_bytes=False)
        vault = self.root / "整理结果/阅读"
        installed = vault / "验证项目/课件/验证项目.md"
        installed.parent.mkdir(parents=True)
        installed.write_text("# 已正式交付的同版验证素材\n", encoding="utf-8")
        published = {"entry": str(installed), "sha256": sha(installed), "scope_status": "完整验收"}
        project = CourseProject.initialize(self.folder, self.root / "整理结果/课程包")
        original_evidence = {"snapshot": {"evidence": {"ledger/intake.json": sha(project.intake)}}}
        self.write(f"整理结果/课程包/.course/ledger/publications/{published['sha256']}.json", {
            "outputs": {"课件/00 开始学习.md": published["sha256"]}, "scope_status": "完整验收",
            "review": {**original_evidence, "independent_fact_review": {"signed": True}}})
        self.row.update(status=batch.COMPLETE, package=str(project.folder), package_ready=True, course_folder="验证项目",
                        publication=published, v4_order={"queue_item_id": "item-1"})
        source = str(self.folder.parent)
        manifest = self.write("整理结果/批次.json", {"source": source, "vault": str(vault), "projects": [self.row]})
        self.write(handoff.COURSE_REGISTRY, {"schema": 1, "root": str(self.root / "分析目标下载地址"), "bindings": {
            "技术工具": {"source": source, "vault": str(vault), "manifest": str(self.root / manifest["path"])},
            "统一收件": {"source": str(self.root / "分析目标下载地址/储存"), "vault": str(vault),
                         "manifest": str(self.root / "整理结果/已登记尚无来件的批次.json")}}})
        self.assertTrue(handoff.ranked_delivery_ready(self.root, request_ref, 1))
        self.write("整理结果/批次.json", {"source": source, "vault": str(vault), "projects": [{**self.row, "status": batch.ACTIVE}]})
        self.assertFalse(handoff.ranked_delivery_ready(self.root, request_ref, 1))
        self.write("整理结果/批次.json", {"source": source, "vault": str(vault), "projects": [self.row]})
        with (patch.object(handoff, "check_confirmation") as confirm,
              patch.object(handoff, "verify_intake_download") as verify_download,
              patch.object(batch, "current_delivery", return_value=published) as verify_signed):
            ref = handoff.ranked_delivery(self.root, request_ref, 1)
            self.assertEqual(handoff.ranked_delivery(self.root, request_ref, 1), ref)
            proof = handoff.validate_ranked_delivery(self.root, request_ref, 1, ref)
            self.assertEqual(proof["publication_sha256"], sha(installed))
            confirm.assert_called_once_with(self.root, plan)
            verify_download.assert_called_once_with(self.root, plan, item, intake)
            verify_signed.assert_called_once()
        installed.write_text("# 未签收的替换\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已验收版已变化"):
            handoff.validate_ranked_delivery(self.root, request_ref, 1, ref)
        old = project.ledger / "obsidian-previous" / published["sha256"] / installed.name
        old.parent.mkdir(parents=True)
        old.write_text("# 已正式交付的同版验证素材\n", encoding="utf-8")
        newer, now_digest = installed.read_bytes().decode("utf-8"), sha(installed)
        method = "日常入口同版快照的 Obsidian 接口重开"
        self.write("整理结果/生产控制/上线状态.json", {"test_thread": "fixture-tester"})
        self.write(f"整理结果/课程包/.course/ledger/publications/{now_digest}.json", {"body": newer,
            "outputs": {"课件/00 开始学习.md": now_digest}, "scope_status": "完整验收", "review": {
            **original_evidence, "independent_fact_review": {"body_sha256": now_digest, "decision": "通过",
              "reviewer": {"role": "测试agent", "thread_id": "fixture-tester"}}}})
        render = self.write(f"整理结果/课程包/.course/work/日常库接口验收/{now_digest}.json", {"rendered": True})
        installation = {"entry": str(installed), "sha256": now_digest, "installed_at": observed}
        self.write("整理结果/课程包/.course/ledger/obsidian-delivery.json", {**installation, "vault": str(vault),
            "folder": "验证项目", "observation": {**installation, "method": method, "mode": "preview",
            "visible_citations": False, "reopened": True, "reached_bottom": True, "references_collapsed": True,
            "render_sha256": render["sha256"]}})
        self.row["source_sha256"] = proof["source_sha256"]
        self.row["publication"] = {**published, "sha256": now_digest, "method": method}
        self.write("整理结果/批次.json", {"source": source, "vault": str(vault), "projects": [self.row]})
        self.assertEqual(handoff.validate_ranked_delivery(self.root, request_ref, 1, ref), proof)

    def test_grouped_round_recognizes_exact_claim_before_package_without_allowing_delivery(self):
        self.put_partial()
        request_id = "transfer-" + "c" * 40
        request_ref = self.write(f"_exchange/control/transfer-requests/{request_id}.json", {
            "record_id": request_id, "record_type": "transfer_request", "order_mode": "strict",
            "execution_allowed": False, "transport_first": True, "items": [self.item]})
        child = handoff.ranked_transfer_id(request_id, 1)
        intake = {**self.proof, "download_complete": True, "local_project_id": self.row["id"],
                  "accepted_order_revision": 1, "observed_at": "2026-11-29T12:00:00Z"}
        self.write(f"_exchange/dsh/plans/{child}.json", self.plan)
        self.write("_exchange/codex/intake/item-1.json", intake)
        source = str(self.folder.parent)
        vault = str(self.root / "整理结果/阅读")
        manifest_name = "整理结果/批次.json"
        self.write(handoff.COURSE_REGISTRY, {"schema": 1, "root": str(self.root / "分析目标下载地址"), "bindings": {
            "技术工具": {"source": source, "vault": vault, "manifest": str(self.root / manifest_name)}}})
        order = {"queue_item_id": "item-1", "resource_version_id": self.item["resource_version_id"],
                 "batch_id": self.plan["batch_id"], "item_rank": 1, "order_revision": 1}
        claimed = {**self.row, "status": batch.ACTIVE, "package": str(self.root / "整理结果/待初始化课程包"),
                   "package_ready": False, "last_changed": "2026-11-29T12:05:00Z", "v4_order": order,
                   "source_sha256": "5" * 64}

        def write_row(row):
            self.write(manifest_name, {"source": source, "vault": vault, "projects": [row]})

        with patch.object(handoff, "ranked_receipt_intake", return_value=(self.plan, self.item, intake)):
            write_row(claimed)
            self.assertEqual(handoff.ranked_round_candidate(self.root, request_ref, 1)[-2], claimed)
            self.assertFalse(handoff.ranked_delivery_ready(self.root, request_ref, 1))
            self.assertIsNone(handoff.ranked_delivery(self.root, request_ref, 1))
            for changes in ({"status": batch.COMPLETE}, {"status": "待补原件"}, {"source_sha256": ""},
                            {"metadata": []}, {"v4_order": {**order, "resource_version_id": "other"}},
                            {"v4_order": {**order, "batch_id": "other"}},
                            {"v4_order": {**order, "item_rank": 2}},
                            {"v4_order": {**order, "order_revision": 2}},
                            {"v4_order": {**order, "queue_item_id": "other"}},
                            {"last_changed": "2026-11-29T11:59:00Z"},
                            {"package": str(self.root.parent / "outside-package")},
                            {"package": str(self.folder / "讲义.pdf")}):
                with self.subTest(changes=changes):
                    write_row({**claimed, **changes})
                    with self.assertRaises(ValueError):
                        handoff.ranked_round_candidate(self.root, request_ref, 1)




if __name__ == "__main__":
    unittest.main()
