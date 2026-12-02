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
from library_quality import audit_row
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
        self.edition = patch.object(history, "same_edition", side_effect=lambda package, _, current=None: self.editions[package])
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

    def add_course(self, title, parents=()):
        project = self.vault.joinpath(*parents, title)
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
        digest = sha256(entry.read_bytes()).hexdigest()
        publication = package / ".course/ledger/publications" / f"{digest}.json"
        delivery = package / history.DELIVERY
        put(publication, {"schema": 1})
        put(delivery, {"installed_at": self.day})
        edition = {"entry": entry.relative_to(self.vault).as_posix(), "sha256": digest,
                   "intake_sha256": sha256((package / history.INTAKE).read_bytes()).hexdigest(),
                   "publication_path": publication, "delivery_path": delivery}
        self.editions[package] = edition
        relative = lambda path: path.relative_to(self.workspace).as_posix()
        self.gaps.append({"entry": relative(entry), "title": title, "retained_source": relative(source),
                          "state": history.HISTORICAL_STATE, "receipts": [{
                              "package": relative(package), "same_edition_sha256": edition["sha256"],
                              "intake_sha256": edition["intake_sha256"], "publication_receipt": relative(publication),
                              "reader_receipt": relative(delivery), "historical_readback_date": "2026-12-01"}]})
        return entry, package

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

    def test_temporary_single_binding_failure_reports_only_its_exact_identity(self):
        original = history.read_historical_bindings(self.workspace)
        affected = original["entries"][0]
        remaining = original["entries"][1:]
        open_path = Path.open
        target = self.workspace / history.HISTORICAL_BINDINGS
        saved = target.read_bytes()
        for field in ("entry", "reader_receipt", "publication_receipt"):
            unreadable = self.workspace / affected[field]
            for error in (PermissionError, FileNotFoundError, NotADirectoryError):
                def read_one(path, *args, **kwargs):
                    if path == unreadable:
                        raise error("test fixture")
                    return open_path(path, *args, **kwargs)

                with self.subTest(field=field, error=error), patch.object(Path, "open", read_one):
                    observed = history.read_historical_bindings(self.workspace)
                self.assertEqual(observed["entries"], remaining)
                self.assertEqual(observed["observed_at"], original["observed_at"])
                if error is PermissionError:
                    self.assertEqual(observed["unavailable_entries"], [
                        {key: affected[key] for key in ("id", "entry", "edition_sha256")}
                    ])
                else:
                    self.assertNotIn("unavailable_entries", observed)
        self.assertEqual(history.read_historical_bindings(self.workspace), original)
        self.assertEqual(target.read_bytes(), saved)

        note = self.workspace / affected["entry"]
        note.write_text("# 已改成另一版", encoding="utf-8")
        unreadable = self.workspace / affected["reader_receipt"]

        def read_one(path, *args, **kwargs):
            if path == unreadable:
                raise PermissionError("test fixture")
            return open_path(path, *args, **kwargs)

        with patch.object(Path, "open", read_one):
            self.assertEqual(history.read_historical_bindings(self.workspace), {**original, "entries": remaining})

    def test_source_origin_and_current_scope_remain_required(self):
        original = history.read_historical_bindings(self.workspace)["entries"]
        package = self.workspace / original[0]["package"]
        put(package / history.MARKER, {"schema": 1, "origin": str(self.workspace / "另一来源")})
        self.assertEqual(len(history.read_historical_bindings(self.workspace)["entries"]), 3)
        with patch.object(history, "current_scope", return_value=None):
            self.assertEqual(history.read_historical_bindings(self.workspace)["entries"], [])

    def test_nested_registered_vault_paths_share_the_same_historical_rules(self):
        categorized, package = self.add_course("细分历史", ("商业经营与副业",))
        versioned, version_package = self.add_course("有版次历史", ("AI 图文视频", "rv_" + "a" * 64))
        unsupported, _ = self.add_course("不受支持的层", ("工件", "一般包材"))
        index = history.reader_gaps(self.workspace, {self.vault}, set(),
                                    {categorized: [package], versioned: [version_package]})
        indexed = {row["entry"]: row for row in index}
        self.assertNotIn(unsupported.relative_to(self.workspace).as_posix(), indexed)
        for entry in (categorized, versioned):
            self.assertEqual(indexed[entry.relative_to(self.workspace).as_posix()]["state"], history.HISTORICAL_STATE)
        self.report["reader_registration_gaps"] = index
        self.assertEqual(history.store_historical_bindings(self.workspace, self.report)["bound_now"], 2)
        self.assertEqual({row["title"] for row in history.read_historical_bindings(self.workspace)["entries"]},
                         {"历史甲", "历史乙", "历史丙", "历史丁", "细分历史", "有版次历史"})

    def test_version_receipts_and_work_artifacts_keep_distinct_roles(self):
        entry, package = self.add_course("作品版次")
        current_sha = sha256(entry.read_bytes()).hexdigest()
        former_sha = "a" * 64
        draft = package / ".course/work/教材.md"
        draft.parent.mkdir(parents=True)
        draft.write_text("候选内容", encoding="utf-8")
        for digest in (current_sha, former_sha, "b" * 64):
            put(package / ".course/ledger/publications" / (digest + ".json"), {"schema": 1})
        row = {"id": "one", "package": str(package), "publication": {"entry": str(entry), "sha256": current_sha},
               "history": [{"package": str(package), "publication": {"entry": str(entry), "sha256": former_sha}}]}
        report = history.edition_inventory(self.workspace, [("类", self.workspace, row)],
                                           [package], {entry: current_sha}, [])
        self.assertEqual({row["role"] for row in report["registered"]}, {"current", "historical"})
        self.assertEqual({row["role"] for row in report["package_artifacts"]},
                         {"current_publication", "historical_publication", "unbound_frozen_publication", "candidate"})

    def test_registered_version_container_is_not_an_unregistered_project(self):
        source = self.workspace / "统一收件"
        known = source / ("rv_" + "a" * 64) / "已登记"
        known.mkdir(parents=True)
        extra = known.parent / "待核目录"
        extra.mkdir()
        unmatched = source / ("rv_" + "b" * 64)
        unmatched.mkdir()
        gaps, containers = history.source_registration_gaps(self.workspace, {source}, {known})
        self.assertEqual(gaps, [extra.relative_to(self.workspace).as_posix()])
        self.assertEqual(containers, [{"path": known.parent.relative_to(self.workspace).as_posix(),
                                       "registered": True, "registered_projects": 1, "unregistered_project_directories": 1},
                                      {"path": unmatched.relative_to(self.workspace).as_posix(),
                                       "registered": False, "registered_projects": 0, "unregistered_project_directories": 0}])

    def test_resource_archive_audit_checks_disposition_without_promoting_an_ordinary_draft(self):
        source = self.workspace / "收件"
        (source / "独立软件").mkdir(parents=True)
        work = self.workspace / "_temp" / "资源处置包"
        work.mkdir(parents=True)
        receipt_path = work.parent / "留档证据.json"
        digest = "a" * 64
        put(receipt_path, {"schema": 1, "kind": "archive", "source_id": "id", "source_sha256": digest,
                           "basis": "只有软件与指引"})
        row = {
            "sequence": 1, "id": "id", "name": "独立软件", "status": "留档", "package": str(work),
            "metadata": [], "source_sha256": digest,
            "archive_evidence": {"path": str(receipt_path), "sha256": sha256(receipt_path.read_bytes()).hexdigest()},
        }
        audited = audit_row(self.workspace, "类", row, source, self.vault)
        self.assertEqual(audited["edition"], "resource_archive")
        self.assertIsNone(audited["has_intake"])
        self.assertIsNone(audited["entry"])
        receipt_path.write_text("{}", encoding="utf-8")
        self.assertEqual(audit_row(self.workspace, "类", row, source, self.vault)["edition"],
                         "resource_archive_needs_review")
        with self.assertRaises(ValueError):
            audit_row(self.workspace, "类", {**row, "status": "待补原件"}, source, self.vault)

        historical_entry = {"sequence": 1, "id": "id", "folder": "独立软件", "batch_status": "待补原件",
                            "inventory": {"files": 0, "bytes": 0},
                            "audit_status": "archive_or_restricted_not_missing", "audit_summary": "旧轮仅留档"}
        put(receipt_path, {"schema": 1, "source_root": str(source), "rows": [historical_entry]})
        row["archive_evidence"] = {"audit": str(receipt_path), "summary": "旧轮仅留档",
                                   "sha256": sha256(receipt_path.read_bytes()).hexdigest()}
        self.assertEqual(audit_row(self.workspace, "类", row, source, self.vault)["edition"],
                         "historical_resource_archive")
        self.assertEqual(audit_row(self.workspace, "类", {**row, "id": "different"}, source, self.vault)["edition"],
                         "resource_archive_needs_review")


if __name__ == "__main__":
    unittest.main()
