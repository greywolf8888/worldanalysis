from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cloud_destination_readback import BINDING, KIND, inspect_cloud_destinations, prepare_cloud_check
from transfer_requests import DISPATCHES, RECEIPTS, TASKS, protocol_path, publish_record, read_record
from workspace_paths import (
    CATALOG_CHECKPOINT_SCHEMA, CATALOG_DETAILS_SCHEMA, CLOUD_DESTINATION, INPUT, LEGACY_VERSION, UNIFIED_INTAKE_LAYOUT,
    PATH_CONFIG, REGISTRY, activate_version, cloud_destination, job_target, path_bindings,
    preflight, reader_roots, relocation_plan, rollback_version, save_relocated_version, save_version, snapshot,
)


class WorkspacePathsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name).resolve()
        self.registry = self.workspace / REGISTRY
        self.registry.parent.mkdir(parents=True)
        self.source = self.workspace / INPUT / "分类" / "储存"
        self.vault = self.source.parent / "分析结果"
        self.source.mkdir(parents=True)
        self.vault.mkdir()
        self.manifest = self.registry.parent / "批次.json"
        binding = {"source": str(self.source), "vault": str(self.vault)}
        self.manifest.write_text(json.dumps({**binding, "dispatch_registry": str(self.registry)}), encoding="utf8")
        self.registry.write_text(json.dumps({
            "schema": 1, "root": str(self.workspace / INPUT),
            "bindings": {"分类": {**binding, "category": "分类", "manifest": str(self.manifest)}},
        }), encoding="utf8")

    def verify(self, roles, **options):
        options.setdefault("revision", snapshot(self.workspace)["revision"])
        return preflight(roles, workspace=self.workspace, **options)

    def register_source(self, workspace, category, source):
        registry = workspace / REGISTRY
        registry.parent.mkdir(parents=True, exist_ok=True)
        vault = workspace / self.vault.relative_to(self.workspace)
        vault.mkdir(parents=True, exist_ok=True)
        source.mkdir(parents=True, exist_ok=True)
        manifest = registry.with_name(f"{category}-批次.json")
        binding = {"source": str(source), "vault": str(vault)}
        manifest.write_text(json.dumps({**binding, "dispatch_registry": str(registry)}), encoding="utf8")
        index = json.loads(registry.read_text(encoding="utf8")) if registry.exists() else {
            "schema": 1, "root": str(workspace / INPUT), "bindings": {},
        }
        index["bindings"][category] = {**binding, "category": category, "manifest": str(manifest)}
        registry.write_text(json.dumps(index), encoding="utf8")

    def unified_relocation(self, *, source_role="intake", source_category="统一收件", target_category="统一收件"):
        relative = INPUT / "储存"
        source = self.workspace / relative
        source.mkdir()
        proposal = {source_role: source.as_posix()}
        preview = self.verify(proposal)
        candidate = save_version(proposal, workspace=self.workspace, revision=preview["revision"],
                                 proposal_id=preview["proposal_id"])
        source_version = candidate["saved_version_id"]
        activate_version(source_version, workspace=self.workspace, revision=candidate["revision"])
        self.register_source(self.workspace, source_category, source)

        other = TemporaryDirectory(dir=self.workspace.parent)
        self.addCleanup(other.cleanup)
        target = Path(other.name).resolve()
        self.register_source(target, "分类", target / self.source.relative_to(self.workspace))
        self.register_source(target, target_category, target / relative)
        return target, target / relative, source_version

    def test_preflight_preserves_the_current_binding_and_does_not_create_a_directory(self):
        proposal = "未来收件"
        before = self.registry.read_bytes()
        initial = snapshot(self.workspace)
        self.assertEqual(initial["categories"][0]["state"], "observed")
        self.assertEqual(initial["categories"][0]["test_vault_state"], "missing")
        first = self.verify({"intake": proposal})
        self.assertEqual(first["proposal_id"], self.verify({"intake": proposal})["proposal_id"])
        self.assertFalse(first["applied"])
        self.assertFalse((self.workspace / proposal).exists())
        self.assertEqual(self.registry.read_bytes(), before)
        (self.vault.parent / "测试分析稿件").mkdir()
        with self.assertRaisesRegex(ValueError, "登记已变化"):
            self.verify({"intake": proposal}, revision=initial["revision"])

    def test_relocation_prepares_explicit_new_version_and_preserves_frozen_source(self):
        other = TemporaryDirectory(dir=self.workspace.parent)
        self.addCleanup(other.cleanup)
        target = Path(other.name).resolve()
        target_registry = target / REGISTRY
        target_registry.parent.mkdir(parents=True)
        source_dir = target / self.source.relative_to(self.workspace)
        vault = target / self.vault.relative_to(self.workspace)
        source_dir.mkdir(parents=True)
        vault.mkdir()
        manifest = target_registry.with_name("批次.json")
        binding = {"source": str(source_dir), "vault": str(vault)}
        manifest.write_text(json.dumps({**binding, "dispatch_registry": str(target_registry)}), encoding="utf8")
        target_registry.write_text(json.dumps({
            "schema": 1, "root": str(target / INPUT),
            "bindings": {"分类": {**binding, "category": "分类", "manifest": str(manifest)}},
        }), encoding="utf8")

        proposal = {"history_backup": "历史备份"}
        (self.workspace / "历史备份").mkdir()
        preview = self.verify(proposal)
        version = save_version(proposal, workspace=self.workspace, revision=preview["revision"],
                               proposal_id=preview["proposal_id"])
        activate_version(version["saved_version_id"], workspace=self.workspace, revision=version["revision"])
        original = (self.workspace / PATH_CONFIG).read_bytes()

        plan = relocation_plan(self.workspace, workspace=target)
        self.assertEqual(plan["state"], "prepare_target")
        with self.assertRaisesRegex(ValueError, "目标未就绪"):
            save_relocated_version(self.workspace, workspace=target, migration_id=plan["migration_id"])
        self.assertFalse((target / PATH_CONFIG).exists())
        (target / "历史备份").mkdir()
        plan = relocation_plan(self.workspace, workspace=target)
        self.assertEqual(plan["state"], "ready_to_save")
        self.assertFalse(plan["cloud_authorization_migrated"])
        with self.assertRaisesRegex(ValueError, "预检已变化"):
            save_relocated_version(self.workspace, workspace=target, migration_id="wrong")
        saved = save_relocated_version(self.workspace, workspace=target, migration_id=plan["migration_id"])
        self.assertEqual(path_bindings(workspace=target)["version_id"], LEGACY_VERSION)
        active = activate_version(saved["saved_version_id"], workspace=target, revision=saved["revision"])
        self.assertEqual(path_bindings(workspace=target)["paths"]["history_backup"], (target / "历史备份").as_posix())
        self.assertEqual((self.workspace / PATH_CONFIG).read_bytes(), original)
        self.assertEqual(path_bindings(workspace=self.workspace)["version_id"], version["saved_version_id"])
        restored = rollback_version(workspace=target, revision=active["revision"])
        self.assertEqual(restored["path_config"]["active_version_id"], LEGACY_VERSION)

    def test_relocation_rebinds_registered_unified_intake_for_future_target_jobs_only(self):
        target, intake, source_version = self.unified_relocation()
        source_config = (self.workspace / PATH_CONFIG).read_bytes()
        source_registry = self.registry.read_bytes()
        old_binding = path_bindings(workspace=self.workspace, version_id=source_version)
        target_initial = snapshot(target)

        with self.assertRaisesRegex(ValueError, "重叠"):
            preflight({"intake": intake.as_posix()}, workspace=target, revision=target_initial["revision"])
        plan = relocation_plan(self.workspace, workspace=target)
        self.assertEqual(plan["state"], "ready_to_save")
        self.assertEqual(plan["paths"], {"intake": intake.as_posix()})
        self.assertTrue(plan["existing_tasks_continue_at_source"])
        self.assertFalse(plan["cloud_authorization_migrated"])
        self.assertFalse((target / PATH_CONFIG).exists())
        saved = save_relocated_version(self.workspace, workspace=target, migration_id=plan["migration_id"])
        self.assertEqual(path_bindings(workspace=target)["version_id"], LEGACY_VERSION)

        active = activate_version(saved["saved_version_id"], workspace=target, revision=saved["revision"])
        new_binding = path_bindings(workspace=target)
        self.assertEqual(new_binding["paths"]["intake"], intake.as_posix())
        self.assertEqual(new_binding["intake_layout"], UNIFIED_INTAKE_LAYOUT)
        self.assertEqual(path_bindings(workspace=self.workspace, version_id=source_version), old_binding)
        self.assertEqual((self.workspace / PATH_CONFIG).read_bytes(), source_config)
        self.assertEqual(self.registry.read_bytes(), source_registry)
        rollback_version(workspace=target, revision=active["revision"])
        self.assertEqual(path_bindings(workspace=target)["version_id"], LEGACY_VERSION)
        self.assertEqual(path_bindings(workspace=target, version_id=saved["saved_version_id"]), new_binding)

    def test_relocation_rejects_wrong_role_and_protected_registered_paths(self):
        target, _, _ = self.unified_relocation(source_role="history_backup")
        with self.assertRaisesRegex(ValueError, "未来历史备份目录预检未通过.*重叠"):
            relocation_plan(self.workspace, workspace=target)

    def test_relocation_rejects_other_source_category_even_at_the_exact_path(self):
        target, _, _ = self.unified_relocation(source_category="旧分类")
        with self.assertRaisesRegex(ValueError, "重叠"):
            relocation_plan(self.workspace, workspace=target)

    def test_relocation_rejects_other_target_category_even_at_the_exact_path(self):
        target, _, _ = self.unified_relocation(target_category="旧分类")
        with self.assertRaisesRegex(ValueError, "重叠"):
            relocation_plan(self.workspace, workspace=target)

    def test_relocation_preserves_protection_for_nested_sources(self):
        target, intake, _ = self.unified_relocation()
        self.register_source(target, "另一正式收件", intake / "独立目录")
        with self.assertRaisesRegex(ValueError, "重叠"):
            relocation_plan(self.workspace, workspace=target)

    def test_relocation_rechecks_both_registries_before_save_and_target_before_activation(self):
        target, intake, _ = self.unified_relocation()
        plan = relocation_plan(self.workspace, workspace=target)
        self.register_source(self.workspace, "新增原分类", self.workspace / INPUT / "另一来源")
        with self.assertRaisesRegex(ValueError, "预检已变化"):
            save_relocated_version(self.workspace, workspace=target, migration_id=plan["migration_id"])
        plan = relocation_plan(self.workspace, workspace=target)
        self.register_source(target, "新增目标分类", target / INPUT / "新来源")
        with self.assertRaisesRegex(ValueError, "预检已变化"):
            save_relocated_version(self.workspace, workspace=target, migration_id=plan["migration_id"])
        plan = relocation_plan(self.workspace, workspace=target)
        saved = save_relocated_version(self.workspace, workspace=target, migration_id=plan["migration_id"])
        registry = target / REGISTRY
        index = json.loads(registry.read_text(encoding="utf8"))
        del index["bindings"]["统一收件"]
        registry.write_text(json.dumps(index), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "登记已变化"):
            activate_version(saved["saved_version_id"], workspace=target, revision=saved["revision"])
        with self.assertRaisesRegex(ValueError, "统一收件登记已变化"):
            activate_version(saved["saved_version_id"], workspace=target, revision=snapshot(target)["revision"])
        self.assertEqual(path_bindings(workspace=target)["version_id"], LEGACY_VERSION)
        self.assertTrue(intake.is_dir())

    def test_preflight_rejects_overlap_traversal_reparse_and_unavailable_capacity(self):
        for target in (self.source, self.vault.parent, self.manifest, "../超出范围"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.verify({"history_backup": str(target)})
        with self.assertRaisesRegex(ValueError, "其他拟用目录重叠"):
            self.verify({"intake": "未来", "analysis_work": "未来/子目录"})
        link = self.workspace / "链接"
        link.mkdir()
        real_lstat = Path.lstat

        def reparse_lstat(path, *args, **kwargs):
            meta = real_lstat(path, *args, **kwargs)
            if path == link:
                return SimpleNamespace(st_mode=meta.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return meta

        with patch.object(Path, "lstat", reparse_lstat), self.assertRaisesRegex(ValueError, "重解析点"):
            self.verify({"intake": "链接/新目录"})
        with patch("workspace_paths.disk_usage", return_value=SimpleNamespace(free=100)):
            with self.assertRaisesRegex(ValueError, "所需空间"):
                self.verify({"intake": "新目录"}, minimum_free_bytes=101)

    def test_saved_switch_and_rollback_only_rebind_future_work(self):
        initial = snapshot(self.workspace)
        legacy = path_bindings(workspace=self.workspace, category="分类")
        self.assertEqual(legacy["paths"]["delivery_vault"], self.vault.as_posix())
        self.assertIsNone(legacy["paths"]["history_backup"])
        proposal = {role["key"]: f'未来工作/{role["key"]}' for role in initial["proposal_roles"]
                    if role.get("kind") != "cloud"}
        before = self.registry.read_bytes()
        preview = self.verify(proposal)
        args = {"workspace": self.workspace, "revision": preview["revision"], "proposal_id": preview["proposal_id"]}
        with self.assertRaisesRegex(ValueError, "预检结果不一致"):
            save_version({**proposal, "intake": "另一个收件目录"}, **args)
        candidate = save_version(proposal, **args)
        version = candidate["saved_version_id"]
        self.assertEqual(path_bindings(workspace=self.workspace), legacy)
        with self.assertRaisesRegex(ValueError, "尚未启用"):
            path_bindings(workspace=self.workspace, version_id=version)
        self.assertFalse((self.workspace / "未来工作").exists())
        with self.assertRaisesRegex(ValueError, "先准备"):
            activate_version(version, revision=candidate["revision"], workspace=self.workspace)
        for relative in proposal.values():
            (self.workspace / relative).mkdir(parents=True)
        new_source = self.workspace / proposal["intake"] / "保留原件.txt"
        new_source.write_text("用户目录中的实际文件", encoding="utf-8")
        active = activate_version(version, revision=candidate["revision"], workspace=self.workspace)
        pinned = path_bindings(workspace=self.workspace)
        self.assertEqual(pinned["version_id"], version)
        self.assertEqual(pinned["paths"], {key: (self.workspace / relative).as_posix() for key, relative in proposal.items()})
        self.assertEqual(active["path_config"]["previous_version_id"], LEGACY_VERSION)
        self.assertEqual(reader_roots(self.workspace), (self.vault, Path(pinned["paths"]["delivery_vault"])))
        backup = job_target("history_backup", workspace=self.workspace, version_id=version, name="盘点.json")
        self.assertEqual(backup, Path(pinned["paths"]["history_backup"]) / "盘点.json")
        with self.assertRaisesRegex(ValueError, "单一文件或项目名"):
            job_target("history_backup", workspace=self.workspace, name="../越界.json")
        with self.assertRaisesRegex(ValueError, "登记已变化"):
            rollback_version(revision=candidate["revision"], workspace=self.workspace)
        restored = rollback_version(revision=active["revision"], workspace=self.workspace)
        self.assertEqual(restored["path_config"]["active_version_id"], LEGACY_VERSION)
        self.assertEqual(path_bindings(workspace=self.workspace), legacy)
        self.assertEqual(path_bindings(workspace=self.workspace, version_id=version), pinned)
        self.assertEqual(reader_roots(self.workspace), (self.vault,))
        self.assertEqual(new_source.read_text(encoding="utf-8"), "用户目录中的实际文件")
        self.assertEqual(self.registry.read_bytes(), before)
        (self.workspace / proposal["history_backup"]).rmdir()
        unavailable = path_bindings(workspace=self.workspace, version_id=version)
        self.assertEqual(unavailable["unavailable_roles"], ["history_backup"])
        self.assertIsNone(unavailable["paths"]["history_backup"])
        self.assertEqual(unavailable["paths"]["intake"], pinned["paths"]["intake"])

    def test_formal_registry_blocks_incompatible_switch_before_any_write(self):
        proposal = {"intake": "备用收件", "delivery_vault": "备用教材"}
        with patch("workspace_paths.BASE", self.workspace):
            preview = self.verify(proposal)
            saved = save_version(proposal, workspace=self.workspace, revision=preview["revision"],
                                 proposal_id=preview["proposal_id"])
            info = saved["path_config"]["versions"][0]
            self.assertEqual(set(info["blocked_roles"]), {"delivery_vault"})
            before = (self.workspace / PATH_CONFIG).read_bytes()
            with self.assertRaisesRegex(ValueError, "正式批次仍使用已签收的教材位置"):
                activate_version(info["version_id"], workspace=self.workspace, revision=saved["revision"])
            self.assertEqual((self.workspace / PATH_CONFIG).read_bytes(), before)

            proposal = {"catalog_data": "备用采集"}
            preview = self.verify(proposal, revision=saved["revision"])
            saved = save_version(proposal, workspace=self.workspace, revision=preview["revision"],
                                 proposal_id=preview["proposal_id"])
            version = saved["saved_version_id"]
            self.assertIn("catalog_data", saved["path_config"]["versions"][0]["blocked_roles"])
            target = self.workspace / proposal["catalog_data"]
            target.mkdir()
            for name in ("codex-public.json", "public-details.json"):
                (target / name).write_text("{}", encoding="utf-8")
            (target / "pipeline-runs.sqlite3").write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "请先准备采集目录"):
                activate_version(version, workspace=self.workspace, revision=saved["revision"])

    def test_unified_intake_only_switch_preserves_historical_layout(self):
        relative = INPUT / '储存'
        target = self.workspace / relative
        target.mkdir()
        original_registry = self.registry.read_bytes()
        proposal = {'intake': relative.as_posix()}
        preview = self.verify(proposal)
        saved = save_version(proposal, workspace=self.workspace, revision=preview['revision'], proposal_id=preview['proposal_id'])
        legacy = path_bindings(workspace=self.workspace)
        self.assertNotIn('intake_layout', legacy)
        active = activate_version(saved['saved_version_id'], workspace=self.workspace, revision=saved['revision'])
        pinned = path_bindings(workspace=self.workspace)
        self.assertEqual(pinned['paths']['intake'], target.as_posix())
        self.assertEqual(pinned['intake_layout'], UNIFIED_INTAKE_LAYOUT)
        rollback_version(workspace=self.workspace, revision=active['revision'])
        self.assertEqual(path_bindings(workspace=self.workspace), legacy)
        self.assertEqual(path_bindings(workspace=self.workspace, version_id=pinned['version_id']), pinned)
        self.assertEqual(self.registry.read_bytes(), original_registry)

    def test_catalog_activation_rejects_header_only_data_and_uses_readable_copy(self):
        target = self.workspace / "候选采集目录"
        target.mkdir()
        checkpoint = target / "codex-public.json"
        details = target / "public-details.json"
        database = target / "pipeline-runs.sqlite3"
        checkpoint.write_text("{", encoding="utf-8")
        details.write_text(json.dumps({"schema": CATALOG_DETAILS_SCHEMA, "site_id": "wangzjk.com",
                                       "articles": {}}), encoding="utf-8")
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE fixture (id INTEGER PRIMARY KEY)")
        with patch("workspace_paths.BASE", self.workspace):
            proposal = {"catalog_data": str(target)}
            preview = self.verify(proposal)
            saved = save_version(proposal, workspace=self.workspace, revision=preview["revision"],
                                 proposal_id=preview["proposal_id"])
            version = saved["saved_version_id"]
            config = self.workspace / PATH_CONFIG
            before = config.read_bytes()
            with self.assertRaisesRegex(ValueError, "无法完整读取"):
                activate_version(version, workspace=self.workspace, revision=saved["revision"])
            self.assertEqual(config.read_bytes(), before)
            checkpoint.write_text(json.dumps({"schema": CATALOG_CHECKPOINT_SCHEMA, "site": "wangzjk.com",
                                               "articles": {}, "details": {}, "history": {},
                                               "collection": {"read_only": True}}), encoding="utf-8")
            active = activate_version(version, workspace=self.workspace, revision=saved["revision"])
            self.assertEqual(path_bindings(workspace=self.workspace)["paths"]["catalog_data"], target.as_posix())
            self.assertEqual(rollback_version(workspace=self.workspace, revision=active["revision"])
                             ["path_config"]["active_version_id"], LEGACY_VERSION)

    def test_formal_analysis_work_uses_real_default_and_pinned_future_directory(self):
        default = self.workspace / "整理结果/课程教材"
        default.mkdir()
        self.assertEqual(job_target("analysis_work", workspace=self.workspace, name="原名"), default / "原名")
        target = self.workspace / "整理结果/未来工作"
        target.mkdir()
        proposal = {"analysis_work": target.as_posix()}
        with patch("workspace_paths.BASE", self.workspace):
            outside = self.workspace / "越出整理结果"
            outside.mkdir()
            invalid = {"analysis_work": outside.as_posix()}
            rejected = self.verify(invalid)
            blocked = save_version(invalid, workspace=self.workspace, revision=rejected["revision"],
                                   proposal_id=rejected["proposal_id"])
            with self.assertRaisesRegex(ValueError, "需要位于项目整理结果"):
                activate_version(blocked["saved_version_id"], workspace=self.workspace, revision=blocked["revision"])
            preview = self.verify(proposal)
            saved = save_version(proposal, workspace=self.workspace, revision=preview["revision"],
                                 proposal_id=preview["proposal_id"])
            version = saved["saved_version_id"]
            active = activate_version(version, workspace=self.workspace, revision=saved["revision"])
            self.assertEqual(active["path_config"]["paths"]["analysis_work"], target.as_posix())
            self.assertEqual(job_target("analysis_work", workspace=self.workspace, name="原名"), target / "原名")
            rollback_version(workspace=self.workspace, revision=active["revision"])
        self.assertEqual(job_target("analysis_work", workspace=self.workspace, name="原名"), default / "原名")
        self.assertEqual(job_target("analysis_work", workspace=self.workspace, version_id=version, name="原名"),
                         target / "原名")
        self.assertFalse((target / "原名").exists())
        self.assertFalse((default / "原名").exists())

    def test_new_cloud_requests_read_one_configured_root(self):
        self.assertEqual(cloud_destination(self.workspace), CLOUD_DESTINATION)
        path = self.workspace / PATH_CONFIG
        path.parent.mkdir(parents=True, exist_ok=True)
        candidate = {"schema_version": 1, "workspace": self.workspace.as_posix(), "versions": {},
                     "switches": [], "cloud_destination": "/apps/Worldanalysis/统一收件"}
        path.write_text(json.dumps(candidate), encoding="utf-8")
        self.assertEqual(cloud_destination(self.workspace), candidate["cloud_destination"])
        self.assertEqual(snapshot(self.workspace)["cloud_destination"]["path"], candidate["cloud_destination"])
        for unsafe in ("/", "/apps//收件", "/apps/../收件", "/apps/%2e%2e/收件", "/apps/收件/"):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(ValueError, "唯一的实际路径"):
                path.write_text(json.dumps({**candidate, "cloud_destination": unsafe}), encoding="utf-8")
                cloud_destination(self.workspace)

    def test_cloud_versions_bind_only_future_requests_after_exact_readback(self):
        candidate = "/apps/百度应用/拟用目录"
        registered = self.workspace / BINDING
        registered.parent.mkdir(parents=True)
        session = "session-88888888-8888-4888-8888-888888888888"
        registered.write_text(json.dumps({"schema_version": 2, "project_path": ".", "session_id": session,
                                           "purpose": "read_only_preflight"}), encoding="utf-8")
        for prefix in (TASKS, RECEIPTS):
            (self.workspace / prefix).mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "/Worldanalysis|网盘"):
            self.verify({"cloud_destination": "/普通目录"})
        for invalid in ("/apps/目录\u200b", "/apps/" + "汉" * 257):
            with self.assertRaisesRegex(ValueError, "不可见字符或名称过长"):
                self.verify({"cloud_destination": invalid})
        initial = path_bindings(workspace=self.workspace)
        proposal = {"cloud_destination": candidate}
        preview = self.verify(proposal)
        self.assertEqual(preview["paths"][0]["state"], "unverified")
        saved = save_version(proposal, workspace=self.workspace, revision=preview["revision"], proposal_id=preview["proposal_id"])
        version_id = saved["saved_version_id"]
        self.assertIn("cloud_destination", saved["path_config"]["versions"][0]["blocked_roles"])
        self.assertEqual(path_bindings(workspace=self.workspace), initial)
        with self.assertRaisesRegex(ValueError, "专用 DSH"):
            activate_version(version_id, workspace=self.workspace, revision=saved["revision"])

        pending = prepare_cloud_check(self.workspace, candidate)
        self.assertEqual(pending, prepare_cloud_check(self.workspace, candidate))
        self.assertEqual(pending["state"], "awaiting_notification")
        task_id = pending["task_id"]
        task, ref = read_record(self.workspace, TASKS, task_id)
        self.assertFalse(task["execution_allowed"])
        self.assertIsNone(task["authorization_ref"])
        self.assertEqual(task["inputs"], {"kind": KIND, "cloud_destination": candidate})
        identity = {"taskId": task_id, "sha256": ref["sha256"], "sessionId": session,
                    "kind": KIND, "at": task["observed_at"]}
        accepted = protocol_path(self.workspace, DISPATCHES, task_id, suffix=".accepted.json")
        accepted.parent.mkdir(parents=True)
        protocol_path(self.workspace, DISPATCHES, task_id, suffix=".attempt.json").write_text(json.dumps(identity), encoding="utf-8")
        accepted.write_text(json.dumps({**identity, "accepted": True, "sha256": "0" * 64}), encoding="utf-8")
        self.assertEqual(inspect_cloud_destinations(self.workspace, {candidate})[candidate]["state"], "needs_review")
        accepted.write_text(json.dumps({**identity, "accepted": True}), encoding="utf-8")
        self.assertEqual(inspect_cloud_destinations(self.workspace, {candidate})[candidate]["state"], "pending")
        proof = {"target": candidate, "observed_at": task["observed_at"], "evidence_class": "normal_dsh_browser_readback",
                 "account_matches": True, "account_logged_in": True, "current_official_challenge_visible": False,
                 "target_readback_verified": True, "cloud_submissions": 0,
                 "cloud_subdirectories_entered_or_listed": False, "legacy_queue_changed": False,
                 "browser_binding": {"browserSession": "test-browser", "accountTab": "actual-candidate-tab"}}
        receipt = {"schema_version": 1, "plan_version": "V4", "record_type": "dsh_receipt", "producer": "dsh",
                   "state": "ready_for_review", "task_id": task_id, "session_id": session, "task_sha256": ref["sha256"],
                   "cwd": ".", "execution_allowed": False, "authorization_ref": None, "result": {KIND: proof}}
        publish_record(self.workspace, RECEIPTS, task_id, receipt)
        checked = snapshot(self.workspace)
        self.assertEqual(checked["path_config"]["versions"][0]["cloud_destination"]["state"], "verified")
        self.assertEqual(checked["revision"], saved["revision"])
        active = activate_version(version_id, workspace=self.workspace, revision=saved["revision"])
        self.assertNotEqual(active["revision"], checked["revision"])
        self.assertEqual(path_bindings(workspace=self.workspace)["cloud_destination"], candidate)
        self.assertEqual(path_bindings(workspace=self.workspace, version_id=LEGACY_VERSION), initial)
        rolled = rollback_version(workspace=self.workspace, revision=active["revision"])
        self.assertEqual(rolled["cloud_destination"]["path"], CLOUD_DESTINATION)
        self.assertEqual(path_bindings(workspace=self.workspace, version_id=version_id)["cloud_destination"], candidate)

    def test_competing_save_and_failed_replace_preserve_consistent_versions(self):
        revision = snapshot(self.workspace)["revision"]
        barrier = Barrier(2)

        def save(target):
            proposal = {"intake": target}
            preview = self.verify(proposal, revision=revision)
            barrier.wait(timeout=5)
            try:
                return save_version(proposal, revision=revision, proposal_id=preview["proposal_id"],
                                    workspace=self.workspace)["saved_version_id"]
            except ValueError as error:
                self.assertRegex(str(error), "正在更新|登记已变化")
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(save, ("并发预案一", "并发预案二")))
        self.assertEqual(sum(version is not None for version in results), 1)
        settings = self.workspace / PATH_CONFIG
        before = settings.read_bytes()
        current = snapshot(self.workspace)
        proposal = {"analysis_work": "故障时不写入"}
        preview = self.verify(proposal, revision=current["revision"])
        with patch("workspace_paths.os.replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            save_version(proposal, revision=preview["revision"], proposal_id=preview["proposal_id"],
                         workspace=self.workspace)
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual(snapshot(self.workspace), current)
        self.assertFalse(list(settings.parent.glob("workspace-path-*.next")))


if __name__ == "__main__":
    unittest.main()
