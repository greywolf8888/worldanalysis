"""Regression checks for locally configured formal-course roles."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_tools/course_production"))

from historical_companions import check_independent


class LocalRoleBindings(unittest.TestCase):
    def test_historical_companion_role_is_the_locally_registered_independent_role(self):
        tester = "11111111-1111-4111-8111-111111111111"
        analyst = "22222222-2222-4222-8222-222222222222"
        body = "b" * 64
        parent = "a" * 64
        reader = "c" * 64
        revision = {"sequence": 1, "parent_body_sha256": parent, "reader_sha256": reader}
        approval = {"decision": "通过", "reviewer": {"role": "测试agent", "thread_id": tester,
                    "reviewed_at": "2026-01-01T00:00:00+00:00"},
                    "items": [{"sequence": 1, "decision": "通过", "parent_note_sha256": parent,
                               "candidate_note_sha256": body, "reader": {"sha256": reader}}]}
        render = {"checks": [{"file": "Sample/课件/Sample.md", "document_sha256": body, "reopened": True,
                              "reachedBottom": True, "horizontalOverflow": False, "visibleCitations": [],
                              "missingRawLinks": [], "images": []}]}
        args = (approval, render, revision, body, {}, set(), "Sample")
        with TemporaryDirectory(dir=ROOT / "tests") as directory:
            root = Path(directory).resolve()
            roles = root / "整理结果/生产控制/上线状态.json"
            roles.parent.mkdir(parents=True)
            with patch.dict(os.environ, {"WORLDANALYSIS_COURSE_RUNTIME": str(root / ".runtime")}):
                with self.assertRaisesRegex(ValueError, "具名独立签收"):
                    check_independent(*args)
                roles.write_text(json.dumps({"test_thread": tester, "analysis_thread": analyst}), encoding="utf-8")
                check_independent(*args)
                foreign = {**approval, "reviewer": {**approval["reviewer"], "thread_id": analyst}}
                with self.assertRaisesRegex(ValueError, "具名独立签收"):
                    check_independent(foreign, *args[1:])
                roles.write_text(json.dumps({"test_thread": tester, "analysis_thread": tester}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "必须为不同会话"):
                    check_independent(*args)
