"""Guard candidate preparation without creating authorization or cloud actions."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cloud_cleanup_candidates import account_namespace, evaluate, write_candidate_result


class CandidatePreparation(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(__file__).resolve().parents[4]
        self.current = {"account_id_sha256": "a" * 64, "observed_at": "2026-12-10T00:00:00+00:00",
            "target": "/Worldanalysis", "target_verified": True, "account_logged_in": True,
            "current_official_challenge_visible": False, "listing_complete": True, "cloud_submissions": 0,
            "direct_children": [{"target_id": "42", "is_dir": True}]}
        self.local = {"resource_version_id": "rv_exact", "project_id": "p_exact",
            "object": (self.workspace / "intake/received").as_posix(), "state": "retain"}
        self.projection = {"sync_state": "live", "objects_available": True,
            "object_groups": {"local_originals": [self.local]}}
        self.mothers = [{"cloud_root_id": "42", "target": "/Worldanalysis", "account_namespace": "uid-" + "a" * 64,
            "resource_version_id": "rv_exact", "source": "intake/received", "evidence": {"path": "unused"}}]

    def run_case(self):
        return evaluate(self.workspace, self.projection, self.current, {"path": "memory-only"}, self.mothers)

    def test_received_but_not_preserved_is_retained(self):
        actual = self.run_case()
        self.assertTrue(actual["candidate_evaluation_complete"])
        self.assertEqual((actual["new_delete_candidates"], actual["retained_count"]), (0, 1))
        self.assertFalse(actual["execution_allowed"])

    def test_local_completion_is_only_a_dsh_handoff_never_cloud_authority(self):
        self.local.update(state="recycled", authorization_state="verified_prior_scope", evidence="local-only",
                          retained=["body", "sources"])
        actual = self.run_case()
        self.assertEqual(actual["local_candidate_count"], 1)
        self.assertEqual(actual["entries"][0]["state"], "awaiting_dsh_scope")
        self.assertIsNone(actual["new_delete_candidates"])
        self.assertFalse(actual["candidate_evaluation_complete"])
        self.assertFalse(actual["entries"][0]["cloud_deletion_authorized"])

    def test_cross_account_or_missing_historical_identity_never_reuses_candidate(self):
        for namespace in ["uid-" + "b" * 64, None]:
            with self.subTest(namespace=namespace):
                self.mothers[0]["account_namespace"] = namespace
                actual = self.run_case()
                self.assertEqual(actual["needs_identity_count"], 1)
                self.assertIsNone(actual["new_delete_candidates"])

    def test_extra_current_mother_is_not_hidden_by_known_one(self):
        self.current["direct_children"].append({"target_id": "43", "is_dir": True})
        actual = self.run_case()
        self.assertEqual(actual["evaluated_mothers"], 2)
        self.assertIsNone(actual["new_delete_candidates"])

    def test_missing_or_unparsed_folder_type_is_unknown_and_only_false_is_nonfolder(self):
        for value in [None, "false", 0, 1, "unparsed"]:
            with self.subTest(value=value):
                self.current["direct_children"][0]["is_dir"] = value
                actual = self.run_case()
                self.assertEqual(actual["needs_identity_count"], 1)
                self.assertIsNone(actual["new_delete_candidates"])
                self.assertFalse(actual["candidate_evaluation_complete"])
        del self.current["direct_children"][0]["is_dir"]
        self.assertEqual(self.run_case()["needs_identity_count"], 1)
        self.current["direct_children"][0]["is_dir"] = False
        self.assertEqual(self.run_case()["retained_count"], 1)
        self.assertEqual(self.run_case()["new_delete_candidates"], 0)

    def test_conflicting_versions_or_missing_local_identity_are_unknown(self):
        self.mothers.append({**self.mothers[0], "resource_version_id": "rv_other"})
        self.assertEqual(self.run_case()["needs_identity_count"], 1)
        self.mothers.pop()
        self.local["resource_version_id"] = "rv_other"
        self.assertEqual(self.run_case()["needs_identity_count"], 1)

    def test_incomplete_or_nonlive_or_challenge_is_rejected(self):
        for field, value in [("listing_complete", False), ("account_logged_in", False),
                             ("current_official_challenge_visible", True), ("cloud_submissions", 1)]:
            original = deepcopy(self.current)
            self.current[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.run_case()
            self.current = original
        self.projection["sync_state"] = "partial"
        with self.assertRaises(ValueError):
            self.run_case()

    def test_empty_identity_and_duplicate_cloud_id_are_rejected(self):
        self.current["account_id_sha256"] = __import__("hashlib").sha256(b"").hexdigest()
        with self.assertRaises(ValueError):
            self.run_case()
        self.current["account_id_sha256"] = "a" * 64
        self.current["direct_children"] *= 2
        with self.assertRaises(ValueError):
            self.run_case()

    def test_username_namespace_does_not_grant_course_deletion(self):
        self.current["account_id_sha256"] = None
        self.current["account_evidence"] = {"account_reference": {"kind": "official_username", "sha256": "c" * 64,
            "source": {"origin": "https://passport.baidu.com", "field_label": "用户名"}}}
        self.assertEqual(account_namespace(self.current), "username-" + "c" * 64)
        self.assertIsNone(self.run_case()["new_delete_candidates"])

    def test_redirected_parent_is_rejected_before_any_directory_or_file_is_created(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as scratch:
            root = Path(scratch).resolve()
            redirected = root / "_exchange/codex/cleanup/cloud-candidates"
            original = Path.is_junction
            with patch.object(Path, "is_junction", lambda path: path == redirected or original(path)):
                with self.assertRaises(ValueError):
                    write_candidate_result(root, {"account_namespace": "uid-" + "a" * 64})
            self.assertEqual(list(root.iterdir()), [])

    def test_valid_account_output_is_atomic_and_invalid_namespace_creates_nothing(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as scratch:
            root = Path(scratch).resolve()
            with self.assertRaises(ValueError):
                write_candidate_result(root, {"account_namespace": "../outside"})
            self.assertEqual(list(root.iterdir()), [])
            result = {"account_namespace": "uid-" + "a" * 64, "execution_allowed": False}
            target = write_candidate_result(root, result)
            self.assertEqual(__import__("json").loads(target.read_text(encoding="utf-8")), result)
            self.assertEqual(list(target.parent.iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
