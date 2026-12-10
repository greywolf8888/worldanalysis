"""Exact changes retain legacy provenance and need a separate named delta review."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_tools/course_production"))
from historical_companions import check_reviewed_delta
from historical_text_delta import REUSE, check_delta, check_independent, check_sources


def fingerprint(text):
    return sha256(text.encode()).hexdigest()


class HistoricalTextDelta(unittest.TestCase):
    def setUp(self):
        self.parent = "# 教材\n正确内容保持。\n账号：old-id。\n图片仍在准备中。\n"
        self.child = self.parent.replace("账号：old-id。", "账号：source-id。")
        self.delta = {"schema": 1, "parent_note_sha256": fingerprint(self.parent),
            "candidate_note_sha256": fingerprint(self.child), "edits": [{"id": "D01", "before": "账号：old-id。",
            "after": "账号：source-id。", "reason": "按原图逐字校正", "source_evidence": [{"path": "frame.png",
            "sha256": fingerprint("pixels"), "locator": "原第4讲 01:23，作者栏"}]}]}
        self.signed = {"text_delta": self.delta, "review_mode": "specific_text_delta",
            "unchanged_evidence_reuse": REUSE, "no_unreviewed_changes": True,
            "delta_checks": [{"edit_id": "D01", "decision": "通过", "source_checked": True,
                              "affected_reading_checked": True}]}

    def test_exact_replay_uses_existing_historical_gate(self):
        check_reviewed_delta(self.parent, self.child, {"text_delta": self.delta})
        check_independent(self.signed, self.delta)

    def test_unlisted_change_is_rejected_even_with_candidate_hash(self):
        changed = self.child.replace("图片仍在准备中。", "图片已经制作完成。")
        self.delta["candidate_note_sha256"] = fingerprint(changed)
        with self.assertRaises(ValueError):
            check_delta(self.parent, changed, self.delta)

    def test_parent_or_candidate_changed(self):
        for parent, child in [(self.parent + "追加", self.child), (self.parent, self.child + "追加")]:
            with self.subTest(parent=parent), self.assertRaises(ValueError):
                check_delta(parent, child, self.delta)

    def test_duplicate_or_overlapping_before_is_rejected(self):
        for other in [deepcopy(self.delta["edits"][0]), {**self.delta["edits"][0], "id": "D02", "before": "old-id"}]:
            self.delta["edits"].append(other)
            with self.assertRaises(ValueError):
                check_delta(self.parent, self.child, self.delta)
            self.delta["edits"].pop()
        original = self.parent + "账号：old-id。"
        self.delta["parent_note_sha256"] = fingerprint(original)
        with self.assertRaises(ValueError):
            check_delta(original, self.child, self.delta)

    def test_review_must_bind_every_change_and_keep_original_evidence_type(self):
        for key, value in [("text_delta", {}), ("review_mode", "full_course"), ("unchanged_evidence_reuse", "new_signoff"),
                           ("no_unreviewed_changes", False), ("delta_checks", [])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_independent({**self.signed, key: value}, self.delta)
        for change in [{"edit_id": "D02"}, {"source_checked": False}, {"affected_reading_checked": False}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_independent({**self.signed, "delta_checks": [{**self.signed["delta_checks"][0], **change}]}, self.delta)

    def test_existing_independent_role_and_real_reader_binding_still_apply(self):
        import historical_companions as historical
        digest = self.delta["candidate_note_sha256"]
        reader = "a" * 64
        signed = {**self.signed, "sequence": 17, "decision": "通过",
                  "parent_note_sha256": self.delta["parent_note_sha256"], "candidate_note_sha256": digest,
                  "reader": {"sha256": reader}}
        approval = {"decision": "通过", "reviewer": {"role": "测试agent", "thread_id": "designated",
                    "reviewed_at": "2026-12-10T12:00:00+08:00"}, "items": [signed]}
        revision = {"sequence": 17, "text_delta": self.delta,
                    "parent_body_sha256": self.delta["parent_note_sha256"], "reader_sha256": reader}
        render = {"checks": [{"file": "course/课件/course.md", "document_sha256": digest, "reopened": True,
            "reachedBottom": True, "horizontalOverflow": False, "visibleCitations": [], "missingRawLinks": [],
            "images": []}]}
        with patch("independent_facts.configured_reviewer", return_value="designated"):
            historical.check_independent(approval, render, revision, digest, {}, {}, "course")
            approval["reviewer"]["thread_id"] = "author"
            with self.assertRaises(ValueError):
                historical.check_independent(approval, render, revision, digest, {}, {}, "course")
            approval["reviewer"]["thread_id"] = "designated"
            render["checks"][0]["reachedBottom"] = False
            with self.assertRaises(ValueError):
                historical.check_independent(approval, render, revision, digest, {}, {}, "course")

    def test_small_sources_are_read_but_tamper_escape_and_media_are_rejected(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as scratch:
            root = Path(scratch).resolve()
            (root / "frame.png").write_bytes(b"pixels")
            check_sources(root, self.delta)
            (root / "frame.png").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                check_sources(root, self.delta)
            self.delta["edits"][0]["source_evidence"][0]["path"] = "../outside.png"
            with self.assertRaises(ValueError):
                check_sources(root, self.delta)
            (root / "original.mp4").write_bytes(b"pixels")
            self.delta["edits"][0]["source_evidence"][0]["path"] = "original.mp4"
            with self.assertRaises(ValueError):
                check_sources(root, self.delta)


if __name__ == "__main__":
    unittest.main()
