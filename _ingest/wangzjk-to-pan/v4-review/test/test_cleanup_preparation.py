import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cleanup_projection as cleanup


class CleanupPreparationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.input = self.root / "分析目标下载地址/储存"
        self.input.mkdir(parents=True)
        self.project = self.input / "版本/课程"
        self.project.mkdir(parents=True)
        self.manifest = self.root / "整理结果/批次.json"
        self.write(self.manifest, {"source": str(self.input), "projects": [{
            "id": "origin", "name": "版本/课程", "metadata": [{"file": "已收.docx", "bytes": 42}],
            "v4_order": {"resource_version_id": "edition"}
        }]})
        self.record = {"local_project_id": "origin", "title": "课程", "evidence": {"manifest": str(self.manifest)},
                       "download": {"directory": str(self.project)}, "analysis": {"state": "in_progress"}}
        self.observation = {"sync_state": "live", "data": {"projects": [self.record]}}

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def file_facts(path):
        state = path.stat()
        return {"path": str(path), "file": "原片.mp4", "volume_id": str(state.st_dev), "file_id": str(state.st_ino),
                "bytes": state.st_size, "hardlinks": state.st_nlink, "allocated_bytes": 4096,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    def get(self, observation=None):
        with (patch.object(cleanup, "path_bindings", return_value={"paths": {"intake": str(self.input)}}),
              patch.object(cleanup, "cloud_mother_folders", return_value=[])):
            return cleanup.cleanup_objects(self.root, observation or self.observation, {})

    def test_local_volume_uses_current_bound_intake_and_retains_current_originals(self):
        report = self.get()
        self.assertEqual(self.input.as_posix(), report["local_volume"]["root"])
        self.assertIn("free_bytes", report["local_volume"])
        self.assertEqual(report["local_volume"]["total_bytes"],
                         report["local_volume"]["used_bytes"] + report["local_volume"]["free_bytes"])
        item, = report["object_groups"]["local_originals"]
        self.assertEqual((item["object"], item["state"], item["logical_bytes"], item["allocated_bytes"]),
                         (self.project.as_posix(), "retain", 42, None))
        self.assertEqual("registered_metadata", item["logical_bytes_basis"])
        self.assertEqual("edition", item["resource_version_id"])
        self.assertIsNone(report["actual_local_release_bytes"])

    def test_stale_input_cannot_create_candidates_or_publish_unidentified_developer_stubs(self):
        report = self.get({**self.observation, "sync_state": "pending_sync"})
        self.assertFalse(report["objects_available"])
        self.assertEqual([], report["object_groups"]["local_originals"])
        self.assertEqual([], report["object_groups"]["cloud_roots"])
        self.assertEqual([], report["object_groups"]["unidentified"])
        self.assertIsNone(report["actual_local_release_bytes"])

    def retirement(self):
        original = self.project / "原片.mp4"
        original.write_bytes(b"same video bytes")
        keeper = self.root / "整理结果/原片保全.mp4"
        keeper.write_bytes(original.read_bytes())
        candidate, held = self.file_facts(original), self.file_facts(keeper)
        method = cleanup.RECEIPTS["retirements"]
        scope = {"record_type": "course_local_cleanup_scope", "method": method, "basis": {"project_id": "origin"},
                 "candidates": [candidate], "retained_originals": [held]}
        scope["scope_sha256"] = cleanup.digest(scope)
        folder = self.root / "_exchange/codex/cleanup/retirements" / scope["scope_sha256"]
        decision = self.root / "_exchange/control/decisions/copy.json"
        event = "isolated-fixture-consent"
        self.write(decision, {"schema_version": 1, "record_type": "course_local_cleanup_authorization", "actor": "user",
                              "decision": "approve", "method": method, "scope_sha256": scope["scope_sha256"],
                              "candidates": [candidate], "human_message_ref": event})
        authorization = {"path": str(decision), "sha256": hashlib.sha256(decision.read_bytes()).hexdigest(),
                         "human_message_ref": event}
        receipt = {"scope": scope, "authorization": authorization}
        return original, folder, receipt

    def test_staging_is_recoverable_and_does_not_record_net_release(self):
        original, folder, receipt = self.retirement()
        staging = folder / "objects/00000.mp4"
        staging.parent.mkdir(parents=True)
        original.replace(staging)
        self.write(folder / "receipt.json", {**receipt, "state": "staged", "observed_volume_delta_bytes": 4096})
        report = self.get()
        staged, = report["object_groups"]["redundant_copies"]
        self.assertEqual(staged["state"], "staged")
        self.assertTrue(staged["restore_available"])
        self.assertIsNone(report["actual_local_release_bytes"])
        self.assertTrue(staging.is_file())
        self.assertFalse(original.exists())

    def test_release_requires_absence_and_exact_same_version_reader_evidence(self):
        original, folder, receipt = self.retirement()
        archived = self.root / "fixture-outside-retirement"
        original.replace(archived)
        note_readback = folder / "reader-after-removal.json"
        self.write(note_readback, {"read": True})
        self.write(folder / "receipt.json", {**receipt, "state": "verified",
                                            "post_cleanup_reader": {"path": str(note_readback),
                                                                    "sha256": hashlib.sha256(note_readback.read_bytes()).hexdigest()},
                                            "verified_at": "2026-12-02T14:21:00Z",
                                            "observed_volume_delta_bytes": 512})
        report = self.get()
        removed, = report["object_groups"]["redundant_copies"]
        self.assertEqual(removed["state"], "recycled")
        self.assertEqual(512, report["actual_local_release_bytes"])
        self.assertIsNone(report["actual_cloud_recycle_bytes"])
        self.write(note_readback, {"read": False})
        report = self.get()
        self.assertEqual(report["object_groups"]["redundant_copies"][0]["state"], "reconcile")
        self.assertIsNone(report["actual_local_release_bytes"])

    def test_cloud_mother_identity_is_held_without_live_scope_or_authorization(self):
        group = {"requests": [{"record_id": "exact-original-request", "items": [{"resource_version_id": "version"}]}],
                 "request_refs": [{"sha256": "expected"}]}
        proof = {"request_ref": group["request_refs"][0], "targets": {"母目录": "225"}, "target_root_ids": ["225"],
                 "scope": {"destination": "/原转存"}, "receipt_ref": {"path": "receipt.json"}}
        backend = SimpleNamespace(settled_native_saved_download=lambda *_, **_kwargs: proof)
        with (patch("grouped_acquisition.group_paths", return_value=["original", "duplicate"]),
              patch("grouped_acquisition.bound_group", return_value=(group, {})),
              patch("grouped_acquisition.dsh_backend", return_value=backend)):
            row, = cleanup.cloud_mother_folders(self.root, {"version": {"title": "同版项目"}})
        self.assertEqual(row["object"], "/原转存/母目录")
        self.assertEqual(row["cloud_root_id"], "225")
        self.assertEqual(row["state"], "needs_evidence")
        self.assertEqual(row["authorization_state"], "not_approved")
        self.assertIsNone(row["allocated_bytes"])

    def test_frozen_candidate_name_is_only_accepted_for_isolation_not_final_reader(self):
        entry = self.root / "阅读库/课程/课件/课程.md"
        current = hashlib.sha256(b"same signed edition").hexdigest()
        report = self.root / "reader.json"
        check = {"file": "课程/课件/00 开始学习.md", "document_sha256": current, "mode": "preview",
                 "reopened": True, "reachedBottom": True, "missingRawLinks": []}

        def pin(value):
            self.write(report, {"checks": [value]})
            return {"path": str(report), "sha256": hashlib.sha256(report.read_bytes()).hexdigest()}

        proof = pin(check)
        cleanup.checked_folder_reader(self.root, proof, entry, current, candidate_entry=True)
        with self.assertRaisesRegex(ValueError, "同版阅读"):
            cleanup.checked_folder_reader(self.root, proof, entry, current)
        for changed in ({"file": "别的课程/课件/00 开始学习.md"}, {"document_sha256": "f" * 64},
                        {"reachedBottom": False}, {"missingRawLinks": ["missing.mp4"]}):
            with self.assertRaisesRegex(ValueError, "同版阅读"):
                cleanup.checked_folder_reader(self.root, pin({**check, **changed}), entry, current,
                                              candidate_entry=True)
