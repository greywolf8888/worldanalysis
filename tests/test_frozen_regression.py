"""Targeted checks of the freeze, case decisions, and reuse boundaries."""

from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "_tools/course_production"
with patch.object(sys, "path", [str(TOOLS), *sys.path]):
    import frozen_regression as regression
    from frozen_regression import REVIEW
    from independent_facts import review_request
    from project import CourseProject, ENTRY, WORKSPACE, put, sha, write
    from reader_review import snapshot as reader_snapshot
    from source_coverage import fingerprint


BODY = "## 操作\n\n结算时先确认收款 300 元，后确认到账。\n\n备份留在本机。\n"
REVIEWER = {"role": "测试agent", "thread_id": "independent-reviewer", "reviewed_at": "2026-12-01T15:00:00+08:00"}


class FrozenRegressionTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=WORKSPACE / ".runtime")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.project = CourseProject(self.folder / "package")
        put(self.project.state / "project.json", {"schema": 1, "origin": str(self.folder / "source")})
        put(self.project.intake, {"sources": [{"file": "recording.mp4", "sha256": "1" * 64}]})
        evidence_path = self.folder / "independent-source-observation.txt"
        write(evidence_path, "Independent fixture fixed before either frozen wording is checked.\n")
        self.evidence = [{"path": evidence_path.relative_to(WORKSPACE).as_posix(),
                          "location": "proof at 00:03", "sha256": sha(evidence_path)}]
        self.freeze(BODY)

    def freeze(self, body, *, semantic=False):
        write(self.project.preview / ENTRY, body)
        snapshot = {**reader_snapshot(self.project.preview, body),
                    "evidence": {"ledger/intake.json": sha(self.project.intake)}}
        scope = {"videos": [], "documents": []}
        snapshot["source_scope_sha256"] = fingerprint(scope)
        if semantic:
            snapshot["semantic_review_schema"] = 1
        self.review = {"snapshot": snapshot, "source_scope": scope, "source_coverage": {"claims": []}}
        put(self.project.work / REVIEW, self.review)

    def case(self, case_id="direction", **overrides):
        case = {"id": case_id, "kind": "literal", "risks": ["F1"], "required": True,
                "expected": "PASS", "evidence": deepcopy(self.evidence),
                "check": {"anchor": "结算时", "contains": ["收款 300 元"], "excludes": ["付款"],
                          "ordered": ["先确认收款", "后确认到账"]}}
        return {**case, **overrides}

    def spec(self, *cases, assessment="historical"):
        return {"schema": 1, "version": "fixed-cases-v1", "assessment": assessment, "edition": "fixture",
                "source": regression.source_identity(self.project), "cases": list(cases)}

    def test_frozen_entry_preserves_body_and_does_not_call_production(self):
        body = self.project.preview / ENTRY
        before = body.read_bytes()
        with patch.object(CourseProject, "validate_raw", side_effect=AssertionError("raw rehash attempted")), \
             patch.object(CourseProject, "locked", side_effect=AssertionError("write lock attempted")), \
             patch.dict(sys.modules, {name: None for name in ("acceptance", "publish", "prepare", "prepare_documents", "gpu_asr")}):
            result = regression.evaluate_frozen(self.project, self.spec(self.case()))
        self.assertEqual(result["decision"], "PASS")
        self.assertEqual(result["identity"]["edition"]["body_sha256"], sha(body))
        self.assertTrue(result["frozen_inputs_verified"])
        self.assertEqual(body.read_bytes(), before)

    def test_wrong_project_and_changed_body_are_distinct_from_missing_input(self):
        case_set = self.spec(self.case())
        case_set["source"]["project_sha256"] = "0" * 64
        self.assertEqual(regression.evaluate_frozen(self.project, case_set)["decision"], "FAIL")
        body = self.project.preview / ENTRY
        write(body, BODY + "更新但未重新验收。\n")
        case_set = self.spec(self.case())
        mismatch = regression.evaluate_frozen(self.project, case_set)
        self.assertEqual((mismatch["decision"], mismatch["counts"]["NOT_RUN"]), ("FAIL", 1))
        body.unlink()
        blocked = regression.evaluate_frozen(self.project, case_set)
        self.assertEqual((blocked["decision"], blocked["counts"]["NOT_RUN"]), ("BLOCKED", 1))
        self.assertFalse(blocked["frozen_inputs_verified"])

    def test_empty_all_skipped_and_all_not_run_do_not_pass(self):
        examples = [(), (self.case(kind="not_applicable", check={"reason": "文档没有视频"}, expected="NOT_APPLICABLE"),),
                    (self.case(kind="not_run", check={"reason": "尚未执行"}, expected="NOT_RUN"),)]
        for cases in examples:
            with self.subTest(cases=cases):
                result = regression.evaluate_frozen(self.project, self.spec(*cases, assessment="mechanism"))
                self.assertEqual(result["decision"], "NOT_RUN")
                self.assertEqual(sum(result["counts"].values()), result["registered_cases"])

    def test_control_failure_waiting_and_evaluator_error_stay_distinct(self):
        case_set = self.spec(
            self.case("known-wrong", expected="FAIL", check={"anchor": "结算时", "contains": ["付款"]}),
            self.case("ambiguous", kind="manual", expected="NEEDS_REVIEW", check={"reason": "语义需原件裁决"}),
            self.case("no-proof", expected="INSUFFICIENT_EVIDENCE", evidence=[]),
            self.case("bad-check", expected="EVALUATOR_ERROR", check={"anchor": "结算时", "contains": 3}),
            assessment="mechanism")
        result = regression.evaluate_frozen(self.project, case_set)
        self.assertEqual(result["decision"], "PASS")
        self.assertEqual([row["decision"] for row in result["cases"]],
                         ["FAIL", "NEEDS_REVIEW", "INSUFFICIENT_EVIDENCE", "EVALUATOR_ERROR"])
        self.assertTrue(all(row["matches_expected"] for row in result["cases"]))

    def test_changed_paragraph_invalidates_only_dependent_case(self):
        case_set = self.spec(self.case(), self.case("backup", risks=["F4"],
                                                  check={"anchor": "备份", "contains": ["留在本机"]}))
        prior = regression.evaluate_frozen(self.project, case_set)
        self.freeze(BODY.replace("收款 300", "付款 300"))
        changed = regression.evaluate_frozen(self.project, case_set, previous=prior)
        self.assertEqual(changed["decision"], "FAIL")
        self.assertEqual(changed["comparison"]["invalidated"], ["direction"])
        self.assertEqual(changed["comparison"]["new_failures"], ["direction"])
        self.assertEqual([row["mode"] for row in changed["cases"]], ["executed", "reused"])
        repeated = regression.evaluate_frozen(self.project, case_set, previous=changed)
        self.assertEqual(repeated["cases"][0]["mode"], "executed")
        corrupted = deepcopy(changed)
        corrupted["cases"][0]["decision"] = "PASS"
        recovered = regression.evaluate_frozen(self.project, case_set, previous=corrupted)
        self.assertEqual((recovered["cases"][0]["decision"], recovered["cases"][0]["mode"]), ("FAIL", "executed"))

    def test_timeout_is_evaluator_error_for_only_affected_case(self):
        spec = self.spec(self.case("slow", expected="EVALUATOR_ERROR"), self.case("ready"), assessment="mechanism")
        decision = regression.subject_for

        def subject(case, *args):
            if case["id"] == "slow":
                raise TimeoutError("controlled evaluator timeout")
            return decision(case, *args)

        with patch.object(regression, "subject_for", side_effect=subject):
            result = regression.evaluate_frozen(self.project, spec)
        self.assertEqual(result["decision"], "PASS")
        self.assertEqual([row["decision"] for row in result["cases"]], ["EVALUATOR_ERROR", "PASS"])

    def test_without_current_receipt_case_mechanics_cannot_approve_candidate(self):
        spec = self.spec(self.case(risks=sorted(regression.RISKS)), assessment="candidate")
        with patch.object(regression, "load_independent_receipt", return_value=None):
            result = regression.evaluate_frozen(self.project, spec)
        self.assertEqual(result["cases"][0]["decision"], "PASS")
        self.assertEqual(result["decision"], "NEEDS_REVIEW")

    def test_native_semantic_receipt_rejected_when_frozen_edition_changes(self):
        self.freeze(BODY, semantic=True)
        with patch("independent_facts.configured_reviewer", return_value=REVIEWER["thread_id"]), \
             patch.object(regression, "configured_reviewer", return_value=REVIEWER["thread_id"]):
            receipt = review_request(BODY, self.review)
            receipt.update(reviewer=REVIEWER, decision="通过")
            for risk in receipt["semantic_review"]:
                risk.update(decision="支持", observation="重新核看本版相关原件与正文。", evidence="实际素材已复核。")
            spec = self.spec(self.case(), self.case("scope", kind="semantic_risk", risks=["F8"], check={}),
                             assessment="candidate")
            self.assertEqual(regression.evaluate_frozen(self.project, spec, approved_receipt=receipt)["cases"][1]["decision"], "PASS")
            self.freeze(BODY + "新正文。\n", semantic=True)
            rejected = regression.evaluate_frozen(self.project, spec, approved_receipt=receipt)
            self.assertEqual(rejected["cases"][1]["decision"], "NEEDS_REVIEW")
            self.assertNotEqual(rejected["decision"], "PASS")

    def test_assets_bound_and_archived_edition_cannot_be_a_candidate(self):
        archive = self.folder / "archive"
        body = archive / ENTRY
        image = body.parent / "原图/result.png"
        write(body, BODY + "![结果](原图/result.png)\n")
        write(image, "frozen image fixture")
        files = {path.relative_to(archive).as_posix(): sha(path) for path in (image, body)}
        spec = self.spec(self.case(kind="asset", risks=["F7"],
                                   check={"path": "课件/原图/result.png", "sha256": sha(image)}))
        result = regression.evaluate_frozen_archive(self.project, archive, sha(body), files, spec)
        self.assertEqual(result["decision"], "PASS")
        write(image, "changed image fixture")
        mismatch = regression.evaluate_frozen_archive(self.project, archive, sha(body), files, spec)
        self.assertEqual(mismatch["decision"], "FAIL")
        with self.assertRaisesRegex(ValueError, "历史冻结目录"):
            regression.evaluate_frozen_archive(self.project, archive, sha(body), files, {**spec, "assessment": "candidate"})


if __name__ == "__main__":
    unittest.main()
