"""Exercise the existing preparation entry with an isolated signed teaching parent."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_tools/course_production"))

import course
import preservation
from independent_facts import identity, receipt_path
from project import ENTRY, put, read, sha, write


class PreservationPrepareTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.package = self.root / "formal-package"
        self.staged_package = self.root / "staged-package"
        self.vault = self.root / "formal-reader"
        self.relative_note = "同名课程/课件/同名课程.md"
        self.formal = self.vault / self.relative_note
        self.staged = self.root / "isolated-reader" / self.relative_note
        self.source = "lesson.mp4"
        self.source_sha = "1" * 64
        self.reviewer = "independent-reviewer-fixture"
        self.old_parent = "2" * 64
        self.old = "# 已签保全版\n\n原片来源索引。\n"
        self.parent = (
            "# 已签新教学父版\n\n教案中的订正。\n\n"
            "> [!info]- 原课与配套资料\n>\n"
            "> - 第 1 讲 · [lesson.mp4](../原始资料/lesson.mp4) · 00:40\n"
        )
        write(self.formal, self.old)
        write(self.staged, self.parent)
        for package in (self.package, self.staged_package):
            put(package / ".course/project.json", {"origin": str(self.root / "same-intake")})
            put(package / ".course/ledger/intake.json", {"sources": [
                {"file": self.source, "sha256": self.source_sha}]})
        self.old_installation = {"vault": str(self.vault), "folder": "同名课程",
                                 "entry": str(self.formal), "sha256": self.old_parent}
        put(self.package / ".course/ledger/obsidian-delivery.json", self.old_installation)
        self.previous = sha(self.formal)
        put(self.package / f".course/ledger/preservation/{self.previous}/{preservation.MANIFEST}",
            {"source_videos": {self.source: {"signed_intake_sha256": self.source_sha}}})
        self.parent_hash = sha(self.staged)
        review = self.root / "test-receipt.json"
        proof = {"body_sha256": self.parent_hash, "scope_sha256": "3" * 64, "facts_sha256": "4" * 64,
                 "reviewer": {"thread_id": self.reviewer}, "decision": "通过"}
        put(review, proof)
        self.staged_ledger = self.staged_package / ".course/ledger"
        put(self.staged_ledger / f"publications/{self.parent_hash}.json",
            {"body": self.parent, "outputs": {ENTRY.as_posix(): self.parent_hash},
             "review": {"snapshot": {}, "independent_fact_review": {**proof, "receipt_path": str(review)}}})
        render = self.staged_package / f".course/work/日常库接口验收/{self.parent_hash}.json"
        put(render, {"checks": [{"document_sha256": self.parent_hash, "reopened": True, "reachedBottom": True}]})
        put(self.staged_ledger / "obsidian-delivery.json", {
            "entry": str(self.staged), "sha256": self.parent_hash,
            "observation": {"entry": str(self.staged), "sha256": self.parent_hash, "render_sha256": sha(render)}})
        self.plan = {"schema_version": 1, "workspace": str(self.root), "package": str(self.package),
                     "staged_package": str(self.staged_package), "previous_reader_sha256": self.previous,
                     "reviewer": self.reviewer, "provenance_only": {self.source: "已签来源索引"},
                     "attachments": [], "candidates": []}
        self.output = self.root / "candidate"
        role = patch("independent_facts.configured_reviewer", return_value=self.reviewer)
        install_proof = patch("preservation_delivery.installed_derivative",
                              return_value={"status": "独立成品已重开"})
        role.start()
        self.installed = install_proof.start()
        self.addCleanup(role.stop)
        self.addCleanup(install_proof.stop)

    def prepare(self):
        path = self.root / "plan.json"
        put(path, self.plan)
        return preservation.prepare(path, self.output)

    def test_prepares_signed_parent_without_replacing_reader_or_proposing_cleanup(self):
        result = self.prepare()
        manifest = read(self.output / preservation.MANIFEST)
        candidate = self.output / manifest["course_dir"] / manifest["note"]
        body = candidate.read_text(encoding="utf-8")
        self.assertEqual(result["parent_body_sha256"], self.parent_hash)
        self.assertEqual(preservation.restore_parent(body, manifest["changes"]), self.parent)
        self.assertNotIn("](../原始资料/lesson.mp4)", body)
        self.assertEqual(sha(self.formal), self.previous)
        self.assertEqual(sha(self.staged), self.parent_hash)
        self.assertEqual(manifest["formal_entry"], str(self.formal))
        self.assertEqual(manifest["replacement"], {"staged_package": str(self.staged_package),
                                                   "previous_reader_sha256": self.previous})
        self.assertIsNone(manifest["source_videos"][self.source]["proposed_removal"])
        self.assertEqual(manifest["executed_removals"], [])
        self.installed.assert_called_once_with(self.package, self.vault, self.formal, self.old_parent, self.previous)

    def test_rejects_cleanup_during_a_reader_replacement(self):
        self.plan["candidates"] = [self.source]
        with self.assertRaisesRegex(ValueError, "清理另行"):
            self.prepare()
        self.assertFalse(self.output.exists())
        self.assertEqual(sha(self.formal), self.previous)

    def test_rejects_changed_intake_or_missing_current_reader_proof(self):
        intake = self.staged_ledger / "intake.json"
        original = read(intake)
        put(intake, {"sources": []})
        with self.assertRaisesRegex(ValueError, "原实收台账"):
            self.prepare()
        put(intake, original)
        self.installed.return_value = {"status": "独立成品已接入，待原入口重开"}
        with self.assertRaisesRegex(ValueError, "重开回证"):
            self.prepare()
        self.assertFalse(self.output.exists())

    def test_main_acceptance_detects_preserved_entry_before_compilation_or_commit(self):
        with (patch("vault_delivery.preservation_blocks_ordinary_install", return_value=True),
              patch.object(course, "reviewed_preview") as preview,
              self.assertRaisesRegex(ValueError, "正式入口已有保全版")):
            course.accept(self.package, None)
        preview.assert_not_called()

    def legacy_parent(self):
        publication = self.staged_ledger / f"publications/{self.parent_hash}.json"
        record = read(publication)
        record["review"].update(source_scope={"lesson": "same-intake"}, source_coverage={"claims": []})
        proof = {**identity(self.parent, record["review"]),
                 "reviewer": {"thread_id": self.reviewer}, "decision": "通过"}
        record["review"]["independent_fact_review"] = proof
        put(publication, record)
        path = receipt_path(self.parent, record["review"])
        put(path, proof)
        return publication, record, path

    def test_legacy_parent_uses_the_canonical_receipt_for_its_exact_body_scope_and_facts(self):
        with patch.dict("os.environ", {"WORLDANALYSIS_COURSE_RUNTIME": str(self.root / ".runtime")}):
            publication, _, path = self.legacy_parent()
            before = sha(publication)
            note, _, _, evidence = preservation.signed_parent(self.staged_package, self.root, self.reviewer)
            self.assertEqual(note, self.staged)
            self.assertEqual(evidence["independent_review"]["path"], str(path))
            self.assertEqual(sha(publication), before)

    def test_legacy_parent_rejects_changed_scope_receipt_or_reviewer(self):
        with patch.dict("os.environ", {"WORLDANALYSIS_COURSE_RUNTIME": str(self.root / ".runtime")}):
            _, _, path = self.legacy_parent()
            original = read(path)
            for changed in ({"scope_sha256": "f" * 64}, {"reviewer": {"thread_id": "another-role"}}):
                put(path, {**original, **changed})
                with self.assertRaisesRegex(ValueError, "同版独立签收"):
                    preservation.signed_parent(self.staged_package, self.root, self.reviewer)

    def test_explicit_receipt_path_does_not_fall_back_to_a_valid_canonical_receipt(self):
        with patch.dict("os.environ", {"WORLDANALYSIS_COURSE_RUNTIME": str(self.root / ".runtime")}):
            publication, record, _ = self.legacy_parent()
            record["review"]["independent_fact_review"]["receipt_path"] = str(self.root / "missing-proof.json")
            put(publication, record)
            with self.assertRaises((OSError, ValueError)):
                preservation.signed_parent(self.staged_package, self.root, self.reviewer)
