"""Historical identities survive additional intake roots sharing a reading vault."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_tools/course_production"))

import history_inventory as history
from project import put, read


class HistoricalBindings(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name).resolve()
        self.vault = self.workspace / "分析结果"
        self.registry = [self.registration("原业务类")]
        self.editions = {}
        self.gaps = []
        self.day = "2026-12-01T10:00:00+08:00"
        self.registered = patch.object(history, "registered_batches", side_effect=lambda _: iter(self.registry))
        self.registered.start()
        self.addCleanup(self.registered.stop)
        self.edition = patch.object(history, "same_edition", side_effect=lambda package, _: self.editions[package])
        self.edition.start()
        self.addCleanup(self.edition.stop)
        self.scope = patch.object(history, "current_scope", return_value={"status": history.HISTORICAL_STATUS})
        self.scope.start()
        self.addCleanup(self.scope.stop)
        for title in ("历史甲", "历史乙", "历史丙", "历史丁"):
            self.add_course(title)
        self.report = {"schema": 1, "kind": "worldanalysis_historical_inventory", "observed_at": self.day,
                       "scope": {"workspace": str(self.workspace)}, "reader_registration_gaps": self.gaps}
        (self.workspace / history.HISTORICAL_BINDINGS).parent.mkdir(parents=True, exist_ok=True)
        self.assertEqual(history.store_historical_bindings(self.workspace, self.report)["bound_now"], 4)

    def registration(self, category):
        return (category, self.workspace / f"{category}.json", {"projects": []},
                self.workspace / "收件" / category, self.vault)

    def add_course(self, title):
        project = self.vault / title
        entry = project / "课件" / f"{title}.md"
        entry.parent.mkdir(parents=True)
        entry.write_text(f"# {title}\n已发布正文\n", encoding="utf-8")
        source = project / "原始资料"
        source.mkdir()
        original = source / "讲义.txt"
        original.write_bytes(b"original")
        package = self.workspace / "整理结果" / title
        put(package / history.MARKER, {"schema": 1, "origin": str(source)})
        put(package / history.INTAKE, {"sources": [{"file": original.name, "bytes": 8,
                                                    "sha256": sha256(b"original").hexdigest()}]})
        publication = package / ".course/ledger/publication.json"
        delivery = package / history.DELIVERY
        put(publication, {"schema": 1})
        put(delivery, {"installed_at": self.day})
        edition = {"entry": entry.relative_to(self.vault).as_posix(), "sha256": sha256(entry.read_bytes()).hexdigest(),
                   "intake_sha256": sha256((package / history.INTAKE).read_bytes()).hexdigest(),
                   "publication_path": publication, "delivery_path": delivery}
        self.editions[package] = edition
        relative = lambda path: path.relative_to(self.workspace).as_posix()
        self.gaps.append({"entry": relative(entry), "title": title, "retained_source": relative(source),
                          "state": history.HISTORICAL_STATE, "receipts": [{
                              "package": relative(package), "same_edition_sha256": edition["sha256"],
                              "intake_sha256": edition["intake_sha256"], "publication_receipt": relative(publication),
                              "reader_receipt": relative(delivery), "historical_readback_date": "2026-12-01"}]})

    def test_shared_vault_preserves_all_entries_in_either_registration_order(self):
        expected = history.read_historical_bindings(self.workspace)["entries"]
        self.registry.append(self.registration("统一收件"))
        for registrations in (self.registry[:], list(reversed(self.registry))):
            with self.subTest(order=[row[0] for row in registrations]):
                self.registry = registrations
                self.assertEqual(history.read_historical_bindings(self.workspace)["entries"], expected)
        self.registry = [self.registration("统一收件")]
        self.assertEqual(history.read_historical_bindings(self.workspace)["entries"], [])

    def test_rebinding_preserves_recorded_category_and_identity(self):
        expected = history.read_historical_bindings(self.workspace)["entries"]
        target = self.workspace / history.HISTORICAL_BINDINGS
        original_receipt = target.read_bytes()
        self.registry.append(self.registration("统一收件"))
        outcome = history.store_historical_bindings(self.workspace, self.report)
        self.assertEqual(outcome["bound_now"], 4)
        self.assertEqual(outcome["rejected"], [])
        self.assertEqual(history.read_historical_bindings(self.workspace)["entries"], expected)
        self.assertEqual(target.read_bytes(), original_receipt)

    def test_new_ambiguous_bindings_do_not_guess_from_registration_order(self):
        (self.workspace / history.HISTORICAL_BINDINGS).unlink()
        self.registry.append(self.registration("统一收件"))
        outcome = history.store_historical_bindings(self.workspace, self.report)
        self.assertEqual(outcome["bound_now"], 0)
        self.assertEqual(len(outcome["rejected"]), 4)
        for item in outcome["rejected"]:
            self.assertIn("多个分类", item["issue"])
        self.assertEqual(history.read_historical_bindings(self.workspace)["entries"], [])

    def test_unregistered_category_and_changed_edition_still_fail_validation(self):
        target = self.workspace / history.HISTORICAL_BINDINGS
        original = read(target)
        altered = deepcopy(original)
        altered["entries"][0]["category"] = "未登记类"
        put(target, altered)
        self.registry.append(self.registration("统一收件"))
        self.assertEqual(len(history.read_historical_bindings(self.workspace)["entries"]), 3)
        put(target, original)
        package = self.workspace / original["entries"][0]["package"]
        self.editions[package]["sha256"] = "0" * 64
        self.assertEqual(len(history.read_historical_bindings(self.workspace)["entries"]), 3)

    def test_source_origin_and_current_scope_remain_required(self):
        original = history.read_historical_bindings(self.workspace)["entries"]
        package = self.workspace / original[0]["package"]
        put(package / history.MARKER, {"schema": 1, "origin": str(self.workspace / "另一来源")})
        self.assertEqual(len(history.read_historical_bindings(self.workspace)["entries"]), 3)
        with patch.object(history, "current_scope", return_value=None):
            self.assertEqual(history.read_historical_bindings(self.workspace)["entries"], [])


if __name__ == "__main__":
    unittest.main()
