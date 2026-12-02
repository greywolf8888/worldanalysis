import hashlib
import json
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
PROJECTOR = run_path(str(HERE.parent / "_tools" / "v4-local-status-preservation.py"))
CATEGORY_PROJECTS = PROJECTOR["category_projects"]
MATCH_PROGRESS = PROJECTOR["match_progress"]
PRESERVATION_STATE = PROJECTOR["preservation_state"]
VERSION = "rv_" + "1" * 64
OTHER_VERSION = "rv_" + "2" * 64
PROJECT_NAME = "同名原项目"
APPROVED = "技术工具与自动化"
BATCH = "统一收件"
BODY = b"# Projection regression fixture\n"
HASH = hashlib.sha256(BODY).hexdigest()


class UnifiedIntakeProjectionTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=HERE)
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.results = root / "results"
        self.inbox = root / "intake"
        self.source = self.inbox / "received"
        self.original = self.source / VERSION / PROJECT_NAME
        self.registry = self.results / "registry.json"
        self.manifest = self.results / "manifest.json"
        self.vault = self.inbox / "registered-reader"
        self.results.mkdir()
        self.original.mkdir(parents=True)
        self.vault.mkdir()
        settings = patch.dict(CATEGORY_PROJECTS.__globals__, RESULTS=self.results,
                              INBOX=self.inbox, REGISTRY=self.registry)
        settings.start()
        self.addCleanup(settings.stop)

    def project(self, course_folder, *, source_name=None, edition_hash=HASH, status="已验收", unified=True):
        entry = self.vault / course_folder / "课件" / f"{PROJECT_NAME}.md"
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_bytes(BODY)
        row = {"id": "d" * 64, "sequence": 1, "status": status, "project_name": PROJECT_NAME,
               "course_folder": course_folder, "name": source_name or f"{VERSION}/{PROJECT_NAME}",
               "source_sha256": "3" * 64, "content_sha256": "4" * 64,
               "scope_status": "完整验收", "publication": {"entry": str(entry), "sha256": edition_hash,
                                                               "scope_status": "完整验收"}}
        binding = {"category": BATCH, "source": str(self.source), "vault": str(self.vault),
                   "manifest": str(self.manifest)}
        queue = {"schema": 1, "source": str(self.source), "vault": str(self.vault),
                 "dispatch_registry": str(self.registry), "projects": [row]}
        if unified:
            binding["layout"] = queue["dispatch_layout"] = "unified_version_container"
        self.manifest.write_text(json.dumps(queue), encoding="utf-8")
        projects, _ = CATEGORY_PROJECTS(BATCH, binding)
        return projects[0]

    def test_recognizes_signed_first_install_and_same_name_version_archive(self):
        for folder in (f"{APPROVED}/{PROJECT_NAME}", f"{APPROVED}/{VERSION}/{PROJECT_NAME}"):
            with self.subTest(folder=folder):
                project = self.project(folder)
                self.assertEqual(project["download"]["directory"], self.original.as_posix())
                self.assertIsNone(project["download"]["download_complete"])
                self.assertEqual(project["category"], APPROVED)
                self.assertEqual(project["textbook"]["state"], "registered_edition_matches")
                self.assertEqual(project["acceptance"]["state"], "scope_accepted")

    def test_rejects_wrong_version_wrong_original_name_and_unknown_category(self):
        for folder, source_name in (
            (f"{APPROVED}/{OTHER_VERSION}/{PROJECT_NAME}", None),
            (f"{APPROVED}/{PROJECT_NAME}", f"{VERSION}/另一项目"),
            (f"未登记主题/{PROJECT_NAME}", None),
        ):
            with self.subTest(folder=folder, source_name=source_name):
                project = self.project(folder, source_name=source_name)
                self.assertIsNone(project["category"])
                self.assertIsNone(project["textbook"]["entry"])
                self.assertEqual(project["acceptance"]["state"], "recorded_edition_unverified")
        self.assertIsNone(self.project(f"{APPROVED}/{PROJECT_NAME}", source_name="../outside")["download"]["directory"])

    def test_pending_or_changed_edition_does_not_supply_business_category(self):
        folder = f"{APPROVED}/{PROJECT_NAME}"
        changed = self.project(folder, edition_hash="5" * 64)
        self.assertIsNone(changed["category"])
        self.assertEqual(changed["textbook"]["state"], "registered_edition_mismatch")
        pending = self.project(PROJECT_NAME, status="处理中")
        self.assertIsNone(pending["category"])
        self.assertEqual(pending["download"]["directory"], self.original.as_posix())
        detail = MATCH_PROGRESS({"category": BATCH, "current_sequence": 1, "next_production": {
            "sequence": 1, "source_sha256": "3" * 64, "content_sha256": "4" * 64,
        }}, pending)
        self.assertEqual(detail["local_project_id"], pending["local_project_id"])

    def test_legacy_nonunified_root_uses_existing_single_folder(self):
        original = self.source / PROJECT_NAME
        original.mkdir()
        project = self.project(PROJECT_NAME, source_name=PROJECT_NAME, unified=False)
        self.assertEqual(project["category"], BATCH)
        self.assertNotIn("registry_category", project)
        self.assertEqual(project["textbook"]["state"], "registered_edition_matches")
        self.assertEqual(project["download"]["directory"], original.as_posix())

    def test_replacement_projects_readable_child_without_copy_cleanup_or_stale_batch_binding(self):
        project = self.project(f"{APPROVED}/{PROJECT_NAME}")
        entry = Path(project["textbook"]["entry"])
        parent = "7" * 64
        package = self.results / "课程包"
        records = package / ".course/ledger/preservation" / HASH
        records.mkdir(parents=True)
        install = {"parent_body_sha256": parent, "derived_body_sha256": HASH, "candidates": [],
                   "replacement": {"previous_reader_sha256": "6" * 64, "staged_package": str(package)}}
        (records / "install.json").write_text(json.dumps(install), encoding="utf-8")
        for name in ("独立成品清单.json", "independent-review.json", "independent-reader.json", "formal-reader.json"):
            (records / name).write_text("{}", encoding="utf-8")
        book = {**project["textbook"], "state": "registered_edition_mismatch", "registered_sha256": parent}
        row = {"status": "已验收", "scope_status": "完整验收", "publication": {"reader_sha256": HASH}}
        edition = {"entry": entry.relative_to(self.vault).as_posix(), "sha256": HASH, "parent_sha256": parent,
                   "parent_scope_status": "完整验收", "preservation": {
                       "parent_body_sha256": parent, "derived_body_sha256": HASH, "status": "独立成品已重开",
                       "source_storage": "原件保留"}}
        with patch.dict(PRESERVATION_STATE.__globals__, formal_edition_reader=lambda: (lambda *args: edition)):
            cleanup = PRESERVATION_STATE(row, book, self.vault, package)
            self.assertEqual(book["state"], "registered_independent_derivative_matches")
            self.assertEqual(book["preservation"]["formal_reader_state"], "verified")
            self.assertEqual(cleanup["state"], "unknown")
            self.assertNotIn("candidate", cleanup)
            for invalid in ({"publication": {"reader_sha256": "5" * 64}}, {"scope_status": "配套待补"}):
                with self.subTest(invalid=invalid):
                    unverified = {**book, "state": "registered_edition_mismatch"}
                    PRESERVATION_STATE({**row, **invalid}, unverified, self.vault, package)
                    self.assertEqual(unverified["state"], "registered_edition_mismatch")


if __name__ == "__main__":
    unittest.main()
