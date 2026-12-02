"""Exercise retirement on disposable files while leaving signed courses alone."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "_tools/course_production"
with patch.object(sys, "path", [str(TOOLS), *sys.path]):
    import native_dedup
    import preservation_delivery
    import retire_originals as retirement
    import scope_review
    from preservation import file_identity, proved_file
    from project import CourseProject, inventory_files, local_child, put, read, sha


OBSIDIAN = os.environ.get("WORLDANALYSIS_TEST_OBSIDIAN")
RETIREMENT_BASIS = retirement.basis


@unittest.skipUnless(os.name == "nt", "Windows exact-handle file operations")
class RetireOriginalsTest(unittest.TestCase):
    name = "录屏 #01.mp4"

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name).resolve()
        self.batch = self.workspace / "整理结果/批次.json"
        self.package = self.workspace / "整理结果/课程包"
        self.origin = self.workspace / "收到/当前课程"
        self.vault = self.workspace / "成果"
        self.entry = self.vault / "当前课程/课件/当前课程.md"
        self.source = self.origin / self.name
        self.reader_copy = self.entry.parent.parent / "原始资料" / self.name
        self.canonical = self.package / "原始资料" / self.name
        self.data = os.urandom(1024 * 1024)
        for path in (self.source, self.reader_copy, self.canonical):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.data)
        (self.package / ".course/ledger").mkdir(parents=True)
        (self.vault / ".obsidian").mkdir()
        self.entry.parent.mkdir()
        self.entry.write_text("# 当前课程\n", "utf-8")
        put(self.batch, {"fixture": True})
        self.digest = hashlib.sha256(self.data).hexdigest()
        put(self.package / ".course/ledger/01.json", {"source": self.name, "audio_source": self.name,
            "sha256": self.digest, "audio_processed": True, "media": {"streams": [{"codec_type": "audio"}]},
            "speech_windows": [{"text": "仅为该测试准备的模拟原始语音"}]})
        self.identity = {"batch": str(self.batch), "sequence": 1, "project_id": "synthetic-only", "package": str(self.package),
                         "entry": str(self.entry), "vault": str(self.vault), "origin": str(self.origin)}
        self.manifest = {"retained": {}, "source_videos": {self.name: {"signed_intake_sha256": self.digest, "copies": {
            role: {"path": str(path), **file_identity(path)} for role, path in (
                ("manual_download", self.source), ("reading_vault", self.reader_copy), ("package_snapshot", self.canonical))}}}}
        self.row = {"status": "已验收"}
        self.intake = {"sources": [{"file": self.name, "sha256": self.digest}]}
        self.selection = {"batch": str(self.batch), "sequence": 1,
                          "copies": [{"file": self.name, "role": role} for role in retirement.ROLES]}
        binding = patch.object(retirement, "basis", return_value=(self.identity, self.manifest, self.row,
                                                                 self.intake, "完整验收"))
        self.basis = binding.start()
        self.addCleanup(binding.stop)

    def approve_fixture(self, scope):
        decision = local_child(self.workspace, "_exchange/control/decisions/test-only.json")
        put(decision, {"schema_version": 1, "record_type": "course_local_cleanup_authorization", "actor": "user",
                       "decision": "approve", "method": scope["method"], "scope_sha256": scope["scope_sha256"],
                       "candidates": scope["candidates"], "human_message_ref": "synthetic isolated test fixture"})
        return decision

    def test_staged_copies_restore_and_retire_with_readback(self):
        preview = retirement.plan(self.workspace, self.selection, stage_complete=True)
        scope = preview["scope"]
        self.assertTrue(preview["pressure"]["cleanup_preflight_needed"])
        self.assertEqual(len(scope["candidates"]), 2)
        decision = self.approve_fixture(scope)
        with self.assertRaisesRegex(ValueError, "尚未提交"):
            retirement.operate(self.workspace, scope, "finalize", decision)
        staged = retirement.operate(self.workspace, scope, "stage", decision)
        self.assertEqual(staged["state"], "staged")
        self.assertEqual(retirement.operate(self.workspace, scope, "status")["locations"], ["staged", "staged"])
        self.assertTrue(self.canonical.is_file())
        self.assertNotIn("observed_volume_delta_bytes", staged)
        self.assertEqual(retirement.operate(self.workspace, scope, "restore")["state"], "restored")
        self.assertTrue(self.source.is_file() and self.reader_copy.is_file())
        self.assertEqual(retirement.operate(self.workspace, scope, "stage", decision)["state"], "staged")
        with patch.object(retirement, "reader", return_value={"synthetic_reader_fixture": True}) as reader:
            result = retirement.operate(self.workspace, scope, "finalize", decision)
            self.assertEqual(reader.call_count, 2)
        self.assertEqual(result["state"], "verified")
        self.assertFalse(result["downstream"]["execution_allowed"])
        self.assertEqual(retirement.operate(self.workspace, scope, "status")["locations"], ["absent", "absent"])
        self.assertEqual(self.canonical.read_bytes(), self.data)
        self.assertIsInstance(result["observed_volume_delta_bytes"], int)

    def test_unauthorized_changed_and_protected_files_stay_at_original_paths(self):
        scope = retirement.plan(self.workspace, self.selection)["scope"]
        decision = self.approve_fixture(scope)
        with self.assertRaises(FileNotFoundError):
            retirement.operate(self.workspace, scope, "stage", decision.with_name("unapproved.json"))
        self.reader_copy.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "路径发生变化"):
            retirement.operate(self.workspace, scope, "stage", decision)
        self.assertTrue(self.source.is_file())
        self.reader_copy.write_bytes(self.data)
        self.basis.return_value = (self.identity, self.manifest, self.row, self.intake, "配套待补")
        with self.assertRaisesRegex(ValueError, "尚无完整验收"):
            retirement.plan(self.workspace, self.selection)
        self.basis.return_value = (self.identity, self.manifest, self.row, self.intake, "完整验收")
        self.entry.write_text(f"[尚需原片](<../原始资料/{self.name.replace('#', '%23')}>)", "utf-8")
        with self.assertRaisesRegex(ValueError, "仍引用"):
            retirement.plan(self.workspace, self.selection)

    def test_signed_received_scope_only_supports_the_detached_reading_copy(self):
        body = self.entry.read_bytes().decode("utf-8")
        parent = sha(self.entry)
        ledger = self.package / ".course/ledger"
        preserving = ledger / "preservation" / parent
        put(ledger / "publications" / f"{parent}.json", {"body": body})
        put(ledger / "intake.json", self.intake)
        put(self.package / ".course/project.json", {"origin": str(self.origin)})
        for name in (retirement.INSTALL, retirement.FORMAL_READER, retirement.MANIFEST):
            put(preserving / name, {"fixture": True})
        signed = {**self.row, "id": "synthetic-only", "sequence": 1, "name": self.origin.name,
                  "status": "已分析（核心待补）", "package": str(self.package),
                  "publication": {"entry": str(self.entry), "sha256": parent}}
        put(self.batch, {"vault": str(self.vault), "source": str(self.origin.parent), "projects": [signed]})
        reading = {**self.selection, "copies": [{"file": self.name, "role": "reading_vault"}]}
        other_vault = self.workspace / "另一登记阅读库"
        other_vault.mkdir()
        with (patch.object(retirement, "basis", wraps=RETIREMENT_BASIS),
              patch.object(retirement, "checkout_entry", return_value=({"sha256": parent}, self.vault, self.entry)),
              patch.object(retirement, "installed_derivative", return_value=True),
              patch.object(retirement, "course_from_manifest", return_value=self.manifest),
              patch.object(retirement, "check_parent_evidence"),
              patch.object(retirement, "check_reader"),
              patch.object(retirement, "registered_batches", return_value=[(None, None, None, None, other_vault)]),
              patch.object(scope_review, "publication_scope", return_value={"scope_status": "核心待补"}) as scope):
            preview = retirement.plan(self.workspace, reading)
            self.assertEqual([str(self.reader_copy)], [row["path"] for row in preview["scope"]["candidates"]])
            self.assertEqual([str(self.canonical)], [row["path"] for row in preview["scope"]["retained_originals"]])
            frozen = preview["scope"]
            decision = self.approve_fixture(frozen)
            self.assertEqual("staged", retirement.operate(self.workspace, frozen, "stage", decision)["state"])
            where = retirement.operate(self.workspace, frozen, "status")
            self.assertEqual(["staged"], where["locations"])
            self.assertTrue(self.source.is_file() and self.canonical.is_file())
            self.assertEqual("restored", retirement.operate(self.workspace, frozen, "restore")["state"])
            with self.assertRaisesRegex(ValueError, "需要完整验收"):
                retirement.plan(self.workspace, self.selection)
            with self.assertRaisesRegex(ValueError, "保留原件"):
                preservation_delivery.require_cleanup_coverage(self.package, parent)
            with self.assertRaisesRegex(ValueError, "需要完整验收"):
                native_dedup.custody_scope(self.workspace, {**reading, "file": self.name})
            read_path = self.reader_copy.as_posix().replace("#", "%23")
            other_note = other_vault / "引用.md"
            other_note.write_text(f"[原片](<{read_path}>)", "utf-8")
            with self.assertRaisesRegex(ValueError, "仍引用"):
                retirement.plan(self.workspace, reading)
            other_note.write_text("# 无引用\n", "utf-8")
            reader_note = self.entry.with_name("引用.md")
            reader_note.write_text(f"[原片](<../原始资料/{self.name.replace('#', '%23')}>)", "utf-8")
            with self.assertRaisesRegex(ValueError, "仍引用"):
                retirement.plan(self.workspace, reading)
            reader_note.write_text("# 无引用\n", "utf-8")
            Path(f"{self.reader_copy}:test_extra_data").write_bytes(b"keep the extra stream")
            with self.assertRaisesRegex(ValueError, "另行保存的数据流"):
                retirement.plan(self.workspace, reading)
            Path(f"{self.reader_copy}:test_extra_data").unlink()
            scope.return_value = {"scope_status": None}
            with self.assertRaisesRegex(ValueError, "保留原件"):
                retirement.plan(self.workspace, reading)
        self.assertTrue(all(path.is_file() for path in (self.reader_copy, self.source, self.canonical)))

    def test_interrupted_final_removal_keeps_unknown_effect_out_of_handoff(self):
        scope = retirement.plan(self.workspace, self.selection)["scope"]
        decision = self.approve_fixture(scope)
        retirement.operate(self.workspace, scope, "stage", decision)
        remove = retirement.remove_exact_windows_file

        def interrupted(candidate):
            remove(candidate)
            raise OSError("simulate interruption before persisting disposition")

        with (patch.object(retirement, "reader", return_value={"synthetic_reader_fixture": True}),
              patch.object(retirement, "remove_exact_windows_file", side_effect=interrupted),
              self.assertRaises(OSError)):
            retirement.operate(self.workspace, scope, "finalize", decision)
        self.assertEqual(retirement.operate(self.workspace, scope, "status")["locations"], ["absent", "staged"])
        with self.assertRaisesRegex(ValueError, "禁止重复提交"):
            retirement.operate(self.workspace, scope, "finalize", decision)
        with self.assertRaisesRegex(ValueError, "还没有"):
            retirement.operate(self.workspace, scope, "handoff")
        self.assertEqual(self.canonical.read_bytes(), self.data)

    def native_fixture(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("requires FFmpeg and FFprobe for native footage")
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                        "testsrc2=size=64x64:rate=5:duration=10", "-f", "lavfi", "-i",
                        "sine=frequency=250:sample_rate=24000:duration=10", "-c:v", "mpeg4", "-c:a", "aac",
                        str(self.canonical)], check=True, capture_output=True, timeout=30)
        self.data = self.canonical.read_bytes()
        self.digest = sha(self.canonical)
        video = self.manifest["source_videos"][self.name]
        video["signed_intake_sha256"] = self.digest
        video["copies"]["package_snapshot"] = {"path": str(self.canonical), **file_identity(self.canonical)}
        media = self.package / ".course/ledger/01.json"
        put(media, {**read(media), "sha256": self.digest})
        current = {"sources": inventory_files(self.canonical.parent)}
        put(self.package / ".course/project.json", {"schema": 1})
        put(self.package / ".course/ledger/intake.json", current)
        custody = self.package / ".course/raw-custody"
        custody.mkdir()
        keeper = custody / f"{self.digest}.mp4"
        keeper.write_bytes(self.data)
        evidence = keeper.with_suffix(".review.json")
        selection = {**self.selection, "file": self.name}
        binding = patch.object(native_dedup, "basis", return_value=(self.identity, self.manifest, self.row,
                                                                   current, "完整验收"))
        binding.start()
        self.addCleanup(binding.stop)
        roles = patch.object(native_dedup, "configured_reviewer", return_value="independent-fixture")
        roles.start()
        self.addCleanup(roles.stop)
        record = {"schema_version": 1, "record_type": "course_native_custody_review", "basis": self.identity,
                  "candidate": {"file": self.name, "path": str(self.canonical), "sha256": self.digest,
                                **native_dedup.open_facts(self.canonical)},
                  "keeper": {"path": str(keeper), **proved_file(keeper, self.digest)}, "decision": "通过",
                  "reviewer": {"thread_id": "independent-fixture", "role": "测试agent",
                               "reviewed_at": "2026-01-01T00:00:00+00:00"},
                  "readback": {"reopened_keeper": True, "original_audio_confirmed": True, "media_duration_ms": 10_000,
                               "excerpts": [
                      {"at_ms": place, "position": label, "observation": "模拟片段，仅校验技术门禁"}
                      for place, label in zip((150, 5_250, 9_625), ("开头", "中段", "结尾"))]}}
        return selection, keeper, evidence, record

    def test_native_allocation_release_preserves_current_raw_and_restore(self):
        actual_reader = OBSIDIAN and Path(OBSIDIAN).is_file()
        if actual_reader:
            self.readable_fixture()
        selection, keeper, evidence, record = self.native_fixture()
        request = native_dedup.review_request(self.workspace, selection)
        self.assertEqual(request["keeper"], record["keeper"])
        self.assertEqual(request["receipt_path"], str(evidence))
        self.assertEqual(request["media_duration_ms"], 10_000)
        self.assertEqual(request["excerpt_windows_ms"]["结尾"], {"start_ms": 9_000, "end_ms": 9_999})
        with self.assertRaises(FileNotFoundError):
            native_dedup.plan(self.workspace, selection)
        put(evidence, record)
        scope = native_dedup.plan(self.workspace, selection)["scope"]
        with self.assertRaises(FileNotFoundError):
            native_dedup.operate(self.workspace, scope, "stage", self.workspace / "_exchange/control/decisions/missing.json")
        decision = self.workspace / "_exchange/control/decisions/native-test-only.json"
        put(decision, {"schema_version": 1, "record_type": "course_local_cleanup_authorization", "actor": "user",
                       "decision": "approve", "method": scope["method"], "scope_sha256": scope["scope_sha256"],
                       "candidate": scope["candidate"], "human_message_ref": "synthetic isolated test fixture"})
        self.assertEqual(native_dedup.operate(self.workspace, scope, "stage", decision)["state"], "staged")
        self.assertTrue(self.canonical.samefile(keeper))
        self.assertEqual(CourseProject.open(self.package).validate_raw()[0]["sha256"], self.digest)
        self.assertEqual(native_dedup.operate(self.workspace, scope, "restore")["state"], "restored")
        self.assertFalse(self.canonical.samefile(keeper))
        self.assertEqual(native_dedup.operate(self.workspace, scope, "stage", decision)["state"], "staged")
        if actual_reader:
            result = native_dedup.operate(self.workspace, scope, "finalize", decision, Path(OBSIDIAN))
            self.assertNotEqual(result["reader_before_release"]["path"], result["reader_after_release"]["path"])
        else:
            with patch.object(native_dedup, "reader", return_value={"synthetic_reader_fixture": True}) as observer:
                result = native_dedup.operate(self.workspace, scope, "finalize", decision)
            self.assertEqual(observer.call_count, 2)
        self.assertEqual(result["state"], "verified")
        self.assertFalse(result["cloud_execution_allowed"])
        self.assertEqual(result["verified_retired_allocation_bytes"], scope["candidate"]["allocated_bytes"])
        self.assertEqual(native_dedup.operate(self.workspace, scope, "status")["location"], "released")
        self.assertEqual(CourseProject.open(self.package).validate_raw()[0]["sha256"], self.digest)
        self.assertTrue(self.canonical.samefile(keeper))
        self.assertEqual(self.canonical.stat().st_nlink, 2)

    def test_native_scope_protects_alternate_streams_and_changed_file_bytes(self):
        selection, keeper, evidence, record = self.native_fixture()
        put(evidence, record)
        stream = Path(f"{self.canonical}:custody-proof")
        stream.write_bytes(b"must remain part of the original")
        with self.assertRaisesRegex(ValueError, "另行保存的数据流"):
            native_dedup.plan(self.workspace, selection)
        self.assertEqual(stream.read_bytes(), b"must remain part of the original")
        stream.unlink()
        keeper.write_bytes(b"different native bytes")
        with self.assertRaisesRegex(ValueError, "登记指纹不一致"):
            native_dedup.plan(self.workspace, selection)
        self.canonical.write_bytes(b"different native bytes")
        with self.assertRaisesRegex(ValueError, "入库后的原件有增删或变更"):
            CourseProject.open(self.package).validate_raw()

    def test_native_review_rejects_early_or_unbound_observations(self):
        selection, _, evidence, record = self.native_fixture()
        readback = record["readback"]
        for position, bad_timestamp in ((0, 1_001), (1, 1), (2, 2), (2, 10_000)):
            with self.subTest(position=position, timestamp=bad_timestamp):
                excerpt = readback["excerpts"][position]
                valid = excerpt["at_ms"]
                excerpt["at_ms"] = bad_timestamp
                put(evidence, record)
                with self.assertRaisesRegex(ValueError, "时码须属于实际时长"):
                    native_dedup.plan(self.workspace, selection)
                excerpt["at_ms"] = valid
        readback["media_duration_ms"] = 9_999
        put(evidence, record)
        with self.assertRaisesRegex(ValueError, "时码须属于实际时长"):
            native_dedup.plan(self.workspace, selection)

    def readable_fixture(self):
        old = "> - 模拟原件出处。\n"
        new = "> - 可按正文复现实例。\n"
        body = "# 当前课程\n\n按示例说明复核设置。 <!-- 段落出处 合成测试输入 -->\n\n> [!info]- 原课与配套资料\n" + new
        self.entry.write_bytes(body.encode("utf-8"))
        self.manifest.update(course_dir="vault/当前课程", note="课件/当前课程.md",
            derived_body_sha256=sha(self.entry), parent_body_sha256=hashlib.sha256(body.replace(new, old).encode("utf-8")).hexdigest(),
            changes=[{"line": len(body.splitlines()), "original": old, "replacement": new}])
        self.identity["derived_body_sha256"] = sha(self.entry)

    @unittest.skipUnless(OBSIDIAN and Path(OBSIDIAN).is_file(), "local Obsidian required")
    def test_actual_obsidian_reopens_detached_and_retired_synthetic_course(self):
        self.readable_fixture()
        scope = retirement.plan(self.workspace, self.selection)["scope"]
        decision = self.approve_fixture(scope)
        retirement.operate(self.workspace, scope, "stage", decision)
        receipt = retirement.operate(self.workspace, scope, "finalize", decision, Path(OBSIDIAN))
        handoff = retirement.operate(self.workspace, scope, "handoff")
        self.assertEqual(receipt["state"], "verified")
        self.assertNotEqual(receipt["detached_reader"]["path"], receipt["post_cleanup_reader"]["path"])
        self.assertEqual(handoff["current_body_sha256"], sha(self.entry))
        self.assertFalse(handoff["execution_allowed"])


if __name__ == "__main__":
    unittest.main()
