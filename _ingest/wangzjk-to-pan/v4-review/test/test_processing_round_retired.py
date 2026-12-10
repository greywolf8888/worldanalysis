"""Tiny isolated retirement receipts exercise resumed rounds; none are production authority."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cleanup_projection as cleanup
import processing_round as rounds
from workspace_paths import digest


class RetiredProcessingRound(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.version = "rv_" + "a" * 64
        self.origin = self.root / "intake" / self.version / "course"
        self.origin.mkdir(parents=True)
        self.package = self.root / "整理结果/package"
        kept = self.package / "原始资料/lesson.txt"
        kept.parent.mkdir(parents=True)
        kept.write_bytes(b"tiny source")
        original = self.origin / kept.name
        original.write_bytes(kept.read_bytes())
        self.source_hash = hashlib.sha256(kept.read_bytes()).hexdigest()
        self.originals = [{"file": kept.name, "bytes": kept.stat().st_size, "sha256": self.source_hash}]
        intake = self.package / ".course/ledger/intake.json"
        self.write(intake, {"sources": self.originals})
        self.entry = self.root / "vault/course/课件/course.md"
        self.entry.parent.mkdir(parents=True)
        self.entry.write_text("# Course\nBody\n", encoding="utf-8")
        self.body = hashlib.sha256(self.entry.read_bytes()).hexdigest()
        self.manifest = self.root / "整理结果/batch.json"
        self.manifest.touch()
        self.row = {"id": "b" * 64, "sequence": 7, "status": "已验收", "package": str(self.package),
                    "source_sha256": digest([(p["file"], p["bytes"], p["sha256"]) for p in self.originals]),
                    "content_sha256": digest([(p["bytes"], p["sha256"]) for p in self.originals]),
                    "metadata": [{"file": kept.name, "bytes": kept.stat().st_size}],
                    "v4_order": {"queue_item_id": "item", "batch_id": "batch", "resource_version_id": self.version},
                    "publication": {"entry": str(self.entry), "sha256": self.body, "scope_status": "完整验收"}}
        publication = self.package / ".course/ledger/publications" / (self.body + ".json")
        self.write(publication, {"schema": 1, "outputs": {"课件/00 开始学习.md": self.body},
                    "review": {"snapshot": {"text_sha256": self.body}}})
        self.reader = {"checks": [{"file": self.entry.relative_to(self.entry.parents[2]).as_posix(),
                       "document_sha256": self.body, "mode": "preview", "reopened": True,
                       "reachedBottom": True, "missingRawLinks": []}]}
        self.scope = {"record_type": "course_local_cleanup_scope", "method": cleanup.PROJECT_FOLDER,
            "basis": {"batch": str(self.manifest), "sequence": 7, "project_id": self.row["id"],
                      "package": str(self.package), "entry": str(self.entry), "vault": str(self.root / "vault"),
                      "origin": str(self.origin), "parent_body_sha256": self.body, "current_body_sha256": self.body,
                      "source_sha256": self.row["source_sha256"], "intake_sha256": hashlib.sha256(intake.read_bytes()).hexdigest()},
            "folder": {"path": str(self.origin), "directories": [], "files": [self.facts(original)]},
            "retained_root": str(kept.parent), "retained": [self.facts(kept)], "reader_assets": {}}
        # Reader paths depend on the final scope directory; bind a stable independent fixture file first.
        isolated = self.root / "isolated-reader.json"
        self.scope["isolation_evidence"] = self.write(isolated, self.reader)
        self.scope["scope_sha256"] = digest(self.scope)
        directory = self.root / cleanup.PROJECT_FOLDER_RECEIPTS / self.scope["scope_sha256"]
        reader = self.write(directory / "reader-after-removal.json", self.reader)
        author = self.write(self.root / "_exchange/control/decisions/fixture.json",
            {"schema_version": 1, "record_type": "course_local_cleanup_authorization", "actor": "user",
             "decision": "approve", "method": cleanup.PROJECT_FOLDER, "scope_sha256": self.scope["scope_sha256"],
             "folder": self.scope["folder"], "human_message_ref": "isolated-fixture-only-not-human-authorization"})
        author["human_message_ref"] = "isolated-fixture-only-not-human-authorization"
        self.receipt = directory / "receipt.json"
        self.receipt_data = {"state": "verified", "scope": self.scope, "authorization": author,
                             "post_cleanup_reader": reader, "verified_at": "2026-12-10T20:00:00+08:00"}
        self.write(self.receipt, self.receipt_data)
        original.unlink(); self.origin.rmdir()
        self.intake = {"source_folder": self.origin.relative_to(self.root).as_posix(), "queue_item_id": "item",
                       "batch_id": "batch", "files": self.row["metadata"]}
        self.candidate = ({}, {}, {}, {"resource_version_id": self.version}, self.intake, {}, self.row, self.manifest)
        self.validate = Mock(return_value={"record_type": "ranked_course_delivery"})
        self.helper = {"ranked_round_candidate": Mock(return_value=self.candidate),
                       "workspace_file": lambda w, rel: w / rel,
                       "validate_ranked_delivery": self.validate}
        self.request_ref = {"path": "_exchange/control/transfer-requests/fixture.json", "sha256": "c" * 64}

    @staticmethod
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        path.write_bytes(raw)
        return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest()}

    @staticmethod
    def facts(path):
        s = path.stat()
        return {"name": path.name, "bytes": s.st_size, "volume_id": str(s.st_dev), "file_id": str(s.st_ino),
                "hardlinks": s.st_nlink, "mtime_ns": s.st_mtime_ns, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def check(self, *, verify_bytes=False):
        with (patch.object(rounds, "delivery_helper", return_value=self.helper),
              patch.object(rounds, "read_record", return_value=({}, {"path": "existing-delivery", "sha256": "e" * 64}))):
            return rounds.project_round(self.root, {"record_id": "fixture"}, self.request_ref, {"received": True},
                                        verify_bytes=verify_bytes)

    def test_verified_retirement_finishes_before_reading_missing_originals(self):
        with patch.object(rounds, "received_file_facts", side_effect=AssertionError("must not re-read retired original")):
            result = self.check()
        self.assertEqual(result["processing_round_status"], "finished")
        self.assertEqual(result["outcome_type"], "complete_textbook")
        self.assertEqual(result["retirement_scope_sha256"], self.scope["scope_sha256"])
        self.validate.assert_called_once()
        self.assertFalse(self.origin.exists())
        with patch.object(rounds, "received_file_facts", side_effect=AssertionError("original was retired")):
            self.assertEqual(self.check(verify_bytes=True)["processing_round_status"], "finished")

    def test_unknown_fake_retirement_and_new_version_never_finish(self):
        self.receipt_data["state"] = "removing"
        self.write(self.receipt, self.receipt_data)
        self.assertNotEqual(self.check()["processing_round_status"], "finished")
        self.receipt_data["state"] = "verified"
        original_authorization = self.receipt_data["authorization"]["sha256"]
        self.receipt_data["authorization"]["sha256"] = "f" * 64
        self.write(self.receipt, self.receipt_data)
        self.assertNotEqual(self.check()["processing_round_status"], "finished")
        self.receipt_data["authorization"]["sha256"] = original_authorization
        self.write(self.receipt, self.receipt_data)
        self.row["v4_order"]["resource_version_id"] = "rv_" + "f" * 64
        self.assertNotEqual(self.check()["processing_round_status"], "finished")
        self.validate.assert_not_called()

    def test_changed_source_content_new_material_or_body_is_not_an_old_terminal(self):
        for key in ("source_sha256", "content_sha256"):
            previous = self.row[key]
            self.row[key] = "f" * 64
            with self.assertRaises(ValueError):
                self.check()
            self.row[key] = previous
        self.row["metadata"].append({"file": "new-material.txt", "bytes": 12})
        with self.assertRaisesRegex(ValueError, "清单"):
            self.check()
        self.row["metadata"].pop()
        self.entry.write_text("# changed\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.check()

    def test_missing_reader_or_changed_delivery_remains_unfinished(self):
        (self.receipt.parent / "reader-after-removal.json").write_text("{}", encoding="utf-8")
        self.assertNotEqual(self.check()["processing_round_status"], "finished")
        self.write(self.receipt.parent / "reader-after-removal.json", self.reader)
        self.validate.side_effect = ValueError("formal delivery changed")
        with self.assertRaisesRegex(ValueError, "delivery changed"):
            self.check()

    def test_cleanup_result_changing_during_observation_is_not_a_terminal(self):
        actual = rounds.signed_reader_files
        def changing(*args, **kwargs):
            result = actual(*args, **kwargs)
            self.receipt_data["state"] = "removing"
            self.write(self.receipt, self.receipt_data)
            return result
        with patch.object(rounds, "signed_reader_files", side_effect=changing):
            with self.assertRaisesRegex(ValueError, "核对期间已变化"):
                self.check()


if __name__ == "__main__":
    unittest.main()
