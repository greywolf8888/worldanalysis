"""Verify preserved reader promotion with isolated, synthetic version and receipt fixtures."""
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_tools/course_production"))

import independent_facts
import preservation
import preservation_delivery as delivery
from project import ENTRY, CourseProject, file_lock, named_entry, put, read, sha, write


class PreservedReplacementTest(unittest.TestCase):
    reviewer = "isolated-test-role"
    title = "课程"
    mp4 = "录屏.mp4"
    pdf = "附页.pdf"

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        source = self.root / "原件"
        write(source / self.mp4, "synthetic video identity")
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.write(source / self.pdf)
        self.project = CourseProject.initialize(source, self.root / "生产包" / self.title)
        self.staged = CourseProject.initialize(source, self.root / "隔离生产包" / self.title)
        self.sources = {row["file"]: row for row in read(self.project.intake)["sources"]}
        self.vault, self.entry = self.reader_folder("正式阅读", self.project)
        self.staged_vault, self.staged_entry = self.reader_folder("隔离阅读", self.staged)
        self.provenance = {self.mp4: "附页和画面已记录相同步骤"}
        self.old_body = self.body("原步骤")
        self.prior = self.standard_publication(self.project, self.vault, self.entry, self.old_body)
        self.old_parent = self.prior["sha256"]
        old_reader, changes = preservation.derive(self.old_body, self.provenance, self.sources)
        self.old_child = preservation.text_sha(old_reader)
        write(self.entry, old_reader)
        self.old_archive = self.project.folder / delivery.LEDGER / self.old_child
        retained = {
            self.entry.relative_to(self.entry.parent.parent).as_posix(): {
                "role": "note", "bytes": self.entry.stat().st_size, "sha256": self.old_child,
            },
            f"原始资料/{self.pdf}": {
                "role": "attachment", "bytes": (self.entry.parent.parent / "原始资料" / self.pdf).stat().st_size,
                "sha256": self.sources[self.pdf]["sha256"],
            },
        }
        original = self.entry.parent.parent / "原始资料" / self.mp4
        raw_identity = {"path": str(original), "sha256": sha(original), **preservation.file_identity(original)}
        old_publication = self.project.ledger / f"publications/{self.old_parent}.json"
        old_manifest = {
            "schema_version": 1, "state": "等待独立签收", "course_dir": f"vault/{self.title}",
            "note": self.entry.relative_to(self.entry.parent.parent).as_posix(), "formal_entry": str(self.entry),
            "reviewer_thread_id": self.reviewer, "parent_body_sha256": self.old_parent, "derived_body_sha256": self.old_child,
            "changes": changes, "retained": retained, "parent_intake_sha256": sha(self.project.intake),
            "parent_evidence": {"publication": {"path": str(old_publication), "sha256": sha(old_publication)}},
            "source_videos": {self.mp4: {"signed_intake_sha256": sha(original), "proposed_removal": str(original),
                                       "copies": {"reading_vault": raw_identity}}},
        }
        chosen, observed = self.sign(self.old_archive, old_manifest, self.old_archive / delivery.REVIEWER_READER)
        shutil.copyfile(observed, self.old_archive / delivery.FORMAL_READER)
        put(self.old_archive / delivery.INSTALL, {
            "schema_version": 1, "record_type": "course_preservation_install",
            "vault": str(self.vault), "entry": str(self.entry),
            "parent_body_sha256": self.old_parent, "derived_body_sha256": self.old_child,
            "manifest_sha256": sha(self.old_archive / preservation.MANIFEST), "review_sha256": sha(chosen),
            "reader_sha256": sha(observed), "candidates": [raw_identity],
        })
        self.old_manifest_bytes = (self.old_archive / preservation.MANIFEST).read_bytes()
        self.raw_identity = raw_identity
        self.old_reader_bytes = self.entry.read_bytes()
        self.new_body = self.body("补全已收的原件条件")
        self.new_parent = self.standard_publication(self.staged, self.staged_vault, self.staged_entry, self.new_body)["sha256"]
        self.stage = self.root / "待签成品"
        plan = self.root / "准备方案.json"
        put(plan, {
            "schema_version": 1, "workspace": str(self.root), "package": str(self.project.folder),
            "staged_package": str(self.staged.folder), "previous_reader_sha256": self.old_child,
            "reviewer": self.reviewer, "provenance_only": self.provenance, "attachments": [self.pdf], "candidates": [],
        })
        with patch.object(independent_facts, "configured_reviewer", return_value=self.reviewer):
            prepared = preservation.prepare(plan, self.stage)
        self.new_child = prepared["derived_body_sha256"]
        manifest = read(self.stage / preservation.MANIFEST)
        self.approval = self.root / "独验" / delivery.REVIEW
        self.independent_reader = self.root / "独验" / delivery.REVIEWER_READER
        self.write_reader(self.independent_reader, manifest)
        self.approval_for(self.approval, manifest, self.independent_reader, self.stage / preservation.MANIFEST)
        self.options = {"staged_package": self.staged.folder, "previous_reader_sha256": self.old_child}
        for mock in (
            patch.object(delivery, "configured_reviewer", return_value=self.reviewer),
            patch("acceptance.verify_publication", side_effect=self.verified_staged_publication),
            patch("scope_review.publication_scope", side_effect=lambda publication: {"scope_status": publication["scope_status"]}),
            patch("vault_catalog.refresh_catalog"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def verified_staged_publication(self, project):
        self.assertEqual(project.folder, self.staged.folder)
        return read(project.ledger / f"publications/{self.new_parent}.json")

    def reader_folder(self, name, project):
        vault = self.root / name
        (vault / ".obsidian").mkdir(parents=True)
        course = vault / self.title
        shutil.copytree(project.raw, course / "原始资料")
        return vault, named_entry(course)

    def body(self, paragraph):
        return (f"# 教材\n\n{paragraph}。 <!-- 段落出处 第 1 讲 00:00–00:01 -->\n\n{preservation.APPENDIX}\n>\n"
                f"> - 第 1 讲 · [原片](../原始资料/{self.mp4}) · 0:01\n"
                f"> - [辅读](../原始资料/{self.pdf})\n")

    def standard_publication(self, project, vault, entry, body):
        write(project.entry, body)
        write(entry, body)
        digest = sha(project.entry)
        review = {"source_scope": {"videos": [], "documents": []}, "source_coverage": {"claims": []},
                  "snapshot": {"companions": {}}}
        facts = self.root / f"{digest}.json"
        approval = {**independent_facts.identity(body, review), "reviewer": self.signer(), "facts": [],
                    "decision": "通过", "receipt_path": str(facts)}
        put(facts, approval)
        put(project.ledger / f"publications/{digest}.json", {
            "body": body, "outputs": {ENTRY.as_posix(): digest}, "scope_status": "完整验收", "scope_gaps": [],
            "review": {**review, "independent_fact_review": approval},
        })
        render = project.work / "日常库接口验收" / f"{digest}.json"
        put(render, {"checks": [{"document_sha256": digest, "reopened": True, "reachedBottom": True}]})
        state = {"vault": str(vault), "folder": self.title, "entry": str(entry), "sha256": digest,
                 "observation": {"entry": str(entry), "sha256": digest, "render_sha256": sha(render)},
                 "installed_at": "2026-12-02T12:00:00+00:00"}
        put(project.ledger / "obsidian-delivery.json", state)
        return state

    def signer(self):
        return {"role": "测试agent", "thread_id": self.reviewer, "reviewed_at": "2026-12-02T12:00:00+00:00"}

    def write_reader(self, path, manifest):
        put(path, {"checks": [{"document_sha256": manifest["derived_body_sha256"], "mode": "preview",
                "file": f"{self.title}/{manifest['note']}", "reopened": True, "reachedBottom": True, "rawLinks": 1,
                "missingRawLinks": [], "visibleCitations": [], "horizontalOverflow": False, "images": []}]})

    def approval_for(self, approval, manifest, reader, manifest_path):
        put(approval, {
            "schema_version": 1, "record_type": "course_preservation_review",
            "parent_body_sha256": manifest["parent_body_sha256"], "derived_body_sha256": manifest["derived_body_sha256"],
            "manifest_sha256": sha(manifest_path), "reader": {"path": str(reader), "sha256": sha(reader)},
            "reviewer": self.signer(), "decision": "通过", "confirmed": dict.fromkeys(delivery.CONFIRMED, True),
        })

    def sign(self, folder, manifest, reader):
        put(folder / preservation.MANIFEST, manifest)
        self.write_reader(reader, manifest)
        approval = folder / delivery.REVIEW
        self.approval_for(approval, manifest, reader, folder / preservation.MANIFEST)
        return approval, reader

    @property
    def delivery_path(self):
        return self.project.ledger / "obsidian-delivery.json"

    def release(self):
        return delivery.reviewed_install(self.project.folder, self.stage, self.approval, self.root, **self.options)

    def status(self):
        return delivery.installed_derivative(self.project.folder, self.vault, self.entry,
                                              read(self.delivery_path)["sha256"], sha(self.entry))

    def test_only_new_derived_bytes_reach_old_entry_and_cleanup_remains_separate(self):
        prepared, *_ = delivery.prepare_plan(self.project.folder, self.stage, self.approval, self.root, **self.options)
        self.assertEqual(sha(self.entry), self.old_child)
        self.assertEqual(sha(self.project.entry), self.old_parent)
        called = []
        copy_file = delivery.copy_file

        def observe(source, target, digest):
            if target == self.entry:
                called.append(digest)
                self.assertNotIn(f"](../原始资料/{self.mp4})", source.read_text(encoding="utf-8"))
            return copy_file(source, target, digest)

        with patch.object(delivery, "copy_file", side_effect=observe):
            self.assertEqual(self.release(), prepared)
        self.assertEqual(called, [self.new_child])
        self.assertEqual(read(self.delivery_path)["sha256"], self.new_parent)
        self.assertEqual(sha(self.project.entry), self.new_parent)
        self.assertEqual(sha(self.entry), self.new_child)
        self.assertEqual(self.old_manifest_bytes, (self.old_archive / preservation.MANIFEST).read_bytes())
        self.assertEqual(sha(Path(self.raw_identity["path"])), self.raw_identity["sha256"])
        self.assertEqual(self.status()["status"], "独立成品已接入，待原入口重开")
        with self.assertRaisesRegex(ValueError, "未登记原件退场对象"):
            delivery.cleanup_plan(self.project.folder)
        self.assertEqual(self.release(), prepared)

    def test_interrupted_delivery_pointer_can_resume_from_signed_child(self):
        original_put = delivery.put

        def interruption(path, value):
            if path == self.delivery_path:
                raise OSError("fixture pointer failure")
            return original_put(path, value)

        with patch.object(delivery, "put", side_effect=interruption):
            with self.assertRaisesRegex(OSError, "fixture pointer failure"):
                self.release()
        self.assertEqual(sha(self.entry), self.new_child)
        self.assertEqual(read(self.delivery_path), self.prior)
        self.assertIsNone(self.status())
        self.release()
        self.assertEqual(self.status()["derived_body_sha256"], self.new_child)
        ledger = self.project.folder / delivery.LEDGER / self.new_child
        self.assertEqual((ledger / delivery.PREVIOUS_READER).read_bytes(), self.old_reader_bytes)

    def test_invalid_signature_and_changed_live_attachment_leave_both_editions_unchanged(self):
        old_signature = self.approval.read_bytes()
        wrong = read(self.approval)
        wrong["reviewer"]["thread_id"] = "different-test-role"
        put(self.approval, wrong)
        with self.assertRaisesRegex(ValueError, "指定测试"):
            self.release()
        self.approval.write_bytes(old_signature)
        write(self.entry.parent.parent / "原始资料" / self.pdf, "changed pdf fixture")
        with self.assertRaisesRegex(ValueError, "登记指纹不一致"):
            self.release()
        self.assertEqual(sha(self.entry), self.old_child)
        self.assertEqual(sha(self.project.entry), self.old_parent)
        self.assertEqual(read(self.delivery_path), self.prior)
        self.assertFalse((self.project.folder / delivery.LEDGER / self.new_child).exists())

    def test_mismatched_teaching_parent_receipt_cannot_publish(self):
        receipt = self.root / f"{self.new_parent}.json"
        fact = read(receipt)
        fact["body_sha256"] = self.old_parent
        put(receipt, fact)
        with self.assertRaisesRegex(ValueError, "同版独立签收"):
            self.release()
        self.assertEqual(sha(self.entry), self.old_child)
        self.assertEqual(sha(self.project.entry), self.old_parent)
        self.assertEqual(read(self.delivery_path), self.prior)

    def test_reopen_can_use_outer_lock_without_refresh(self):
        self.release()

        def simulated_reader(course, manifest, receipt, executable):
            self.assertEqual(course, self.entry.parent.parent)
            self.assertIsNone(executable)
            self.write_reader(receipt, manifest)

        with file_lock(self.project.state / "lock"), patch.object(
                delivery, "run_isolated_reader", side_effect=simulated_reader):
            observed = delivery.verify_installed_reader(self.project.folder, None, refresh=False, already_locked=True)
        self.assertEqual(observed["status"], "独立成品已重开")
        self.assertEqual(self.status()["derived_body_sha256"], self.new_child)

    def test_failed_reader_receipt_is_not_committed_and_can_be_retried(self):
        self.release()
        formal = self.project.folder / delivery.LEDGER / self.new_child / delivery.FORMAL_READER

        def invalid_reader(course, manifest, receipt, executable):
            self.write_reader(receipt, manifest)
            result = read(receipt)
            result["checks"][0]["reachedBottom"] = False
            put(receipt, result)

        with patch.object(delivery, "run_isolated_reader", side_effect=invalid_reader):
            with self.assertRaisesRegex(ValueError, "重开回执"):
                delivery.verify_installed_reader(self.project.folder, None, refresh=False)
        self.assertFalse(formal.exists())
        self.assertEqual(self.status()["status"], "独立成品已接入，待原入口重开")
        with patch.object(delivery, "run_isolated_reader",
                          side_effect=lambda course, manifest, receipt, executable: self.write_reader(receipt, manifest)):
            delivery.verify_installed_reader(self.project.folder, None, refresh=False)
        self.assertTrue(formal.exists())
        self.assertEqual(self.status()["status"], "独立成品已重开")

    def test_other_pending_replacement_protects_unchanged_predecessor(self):
        pending = self.project.folder / delivery.LEDGER / ("a" * 64) / delivery.TRANSITION
        put(pending, {"previous_reader_sha256": self.old_child})
        with self.assertRaisesRegex(ValueError, "另一份保全换版待恢复"):
            self.release()
        self.assertEqual(sha(self.entry), self.old_child)
        self.assertEqual(sha(self.project.entry), self.old_parent)
        self.assertEqual(read(self.delivery_path), self.prior)


if __name__ == "__main__":
    unittest.main()
