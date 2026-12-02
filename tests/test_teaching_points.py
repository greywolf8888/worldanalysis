"""Regression for source-side omissions that a coarse coverage window cannot detect."""

from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


TOOLS = Path(__file__).resolve().parents[1] / "_tools/course_production"
with patch.object(sys, "path", [str(TOOLS), *sys.path]):
    from independent_facts import review_request, validate_independent_receipt
    from project import CourseProject, ReceivedCoverageError, put, read, sha
    from source_coverage import claim_review_rows, fingerprint
    from teaching_points import (freeze_baseline, normalize_points, read_baseline, require_baseline,
                                 validate_mappings, validate_reviewed_units, verify_baseline_snapshot,
                                 word_table_rows, write_draft_template)


BODY = """进阶档按月费 240 元、月产 12 件算出 20 元一件。 <!-- 段落出处 成本表.pdf · 第 2 页第 4 行 -->

暂停时保持面板打开，检查指示灯熄灭后再继续。 <!-- 段落出处 第 1 讲 00:10–00:19 -->
"""
SCOPE = {"intake_sha256": "registered-source", "videos": [{"lesson": 1, "display_number": 1, "duration_s": 120}],
         "documents": [{"id": "D001", "source": "成本表.pdf",
                        "units": [{"key": "page:2", "kind": "page", "value": 2}]}]}
POINTS = [
    {"kind": "商业", "summary": "进阶档月费、月产和折算必须属于同一档",
     "location": {"document_id": "D001", "unit": "page:2", "locator": "第 2 页第 4 行"},
     "values": ["240", "12", "20"]},
    {"kind": "判断", "summary": "观察指示灯熄灭才可以继续",
     "location": {"lesson": 1, "range_s": [13, 16]}, "values": []},
]


class TeachingPointsTest(unittest.TestCase):
    def setUp(self):
        self.scope = {**SCOPE, "teaching_points": normalize_points(SCOPE, POINTS)}
        targets = {"商业": ("P0001", "进阶档"), "判断": ("P0002", "指示灯熄灭")}
        self.mappings = [{"id": point["id"], "claim_id": targets[point["kind"]][0],
                          "anchor": targets[point["kind"]][1]} for point in self.scope["teaching_points"]]

    def test_same_page_and_window_do_not_prove_missing_details(self):
        validate_mappings(BODY, self.scope, self.mappings)
        with self.assertRaisesRegex(ReceivedCoverageError, "缺明示值 20、240"):
            validate_mappings(BODY.replace("240 元", "1240 元").replace("20 元一件", "120 元一件"),
                              self.scope, self.mappings)
        with self.assertRaisesRegex(ReceivedCoverageError, "观察指示灯熄灭才可以继续"):
            validate_mappings(BODY.replace("检查指示灯熄灭后再继续", "显示控制面板"),
                              self.scope, self.mappings)
        with self.assertRaisesRegex(ReceivedCoverageError, "进阶档"):
            validate_mappings(BODY.replace("第 2 页第 4 行", "第 2 页第 1 行"), self.scope, self.mappings)

    def test_duplicate_or_incomplete_mapping_does_not_count_as_coverage(self):
        with self.assertRaisesRegex(ValueError, "出现重复"):
            validate_mappings(BODY, self.scope, [*self.mappings, self.mappings[0]])
        with self.assertRaises(ReceivedCoverageError):
            validate_mappings(BODY, self.scope, self.mappings[:1])
        coarse = {"videos": [{"lesson": 1, "windows": [{"outcome": "正文已覆盖", "range_s": [20, 50]}]}],
                  "documents": []}
        with self.assertRaisesRegex(ReceivedCoverageError, "教学窗缺独立原件要点"):
            validate_reviewed_units(self.scope, coarse)

    def test_semantics_fills_only_applicable_slots_without_changing_source_id(self):
        source = deepcopy(POINTS[1])
        before = normalize_points(SCOPE, [source])[0]
        source["semantics"] = {"state": "指示灯已熄灭", "condition": "在原画确认熄灭才继续"}
        after = normalize_points(SCOPE, [source])[0]
        self.assertEqual(before["id"], after["id"])
        self.assertEqual(after["semantics"], source["semantics"])
        for invalid in ({}, {"status": "已完成"}, {"condition": ""}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "原件语义"):
                normalize_points(SCOPE, [{**source, "semantics": invalid}])

    def test_required_flag_is_enrolled_only_for_new_production_packages(self):
        with TemporaryDirectory(dir=Path(__file__).parent) as scratch:
            root = Path(scratch)
            source = root / "输入"
            source.mkdir()
            (source / "原文.txt").write_text("课程原文", encoding="utf-8")
            existing = CourseProject.initialize(source, root / "既有")
            CourseProject.initialize(source, existing.folder, source_points_required=True, frozen_quality_required=True)
            self.assertFalse(require_baseline(existing).exists())
            self.assertFalse(existing.frozen_quality_required)
            project = CourseProject.initialize(source, root / "新包", source_points_required=True,
                                               frozen_quality_required=True)
            self.assertTrue(project.frozen_quality_required)
            with self.assertRaisesRegex(ReceivedCoverageError, "尚未锁定"):
                require_baseline(project)
            path = write_draft_template(project, SCOPE)
            put(path, {**read(path), "points": POINTS})
            lock = freeze_baseline(project, SCOPE)
            self.assertEqual(require_baseline(project), lock)
            self.assertEqual(read_baseline(SCOPE, read(lock)), self.scope["teaching_points"])
            adjusted_order = {**SCOPE, "videos": [{**SCOPE["videos"][0], "display_number": 2,
                                                   "candidates": [{"cue": "新识别的定位提示"}]}]}
            self.assertEqual(read_baseline(adjusted_order, read(lock)), self.scope["teaching_points"])
            adjusted_source = {**SCOPE, "videos": [{**SCOPE["videos"][0],
                                                    "media_basis": {"recovery": {"file_sha256": "new"}}}]}
            with self.assertRaisesRegex(ValueError, "当前取材"):
                read_baseline(adjusted_source, read(lock))
            snapshot = {"evidence": {"ledger/teaching-points.json": sha(lock)}}
            verify_baseline_snapshot(project, self.scope, snapshot)
            draft = read(path)
            draft["points"][0]["summary"] += "。"
            put(path, draft)
            freeze_baseline(project, SCOPE)
            with self.assertRaisesRegex(ValueError, "请重新预览"):
                verify_baseline_snapshot(project, self.scope, snapshot)
            with self.assertRaisesRegex(ValueError, "当前取材"):
                read_baseline({**SCOPE, "intake_sha256": "different-source"}, read(lock))

    def test_independent_receipt_must_cover_source_points_at_the_exact_edition(self):
        review = {"source_scope": self.scope,
                  "source_coverage": {"claims": claim_review_rows(BODY), "teaching_mappings": self.mappings}}
        with patch("independent_facts.configured_reviewer", return_value=None):
            receipt = review_request(BODY, review)
        self.assertEqual(len(receipt["facts"]), 2)
        self.assertTrue(all(fact["source_point_id"].startswith("T-") for fact in receipt["facts"]))
        receipt.update(reviewer={"role": "测试agent", "thread_id": "fixture-reviewer",
                                 "reviewed_at": "2026-12-01T12:00:00+08:00"}, decision="通过")
        for fact in receipt["facts"]:
            fact.update(decision="通过", observation="原件已独立核对，正文保留该项判断",
                        evidence="本夹具核定的原件位置")
        with self.assertRaisesRegex(ValueError, "独立从原件查漏"):
            validate_independent_receipt(BODY, review, receipt)
        receipt["source_points_observation"] = "先查录像状态及表的比较行，并回查正文表述"
        validate_independent_receipt(BODY, review, receipt)
        missing = deepcopy(receipt)
        missing["facts"].pop()
        with self.assertRaisesRegex(ValueError, "缺项"):
            validate_independent_receipt(BODY, review, missing)
        changed = deepcopy(review)
        changed["source_scope"]["teaching_points"][0]["summary"] += "。"
        self.assertNotEqual(fingerprint(review["source_scope"]), fingerprint(changed["source_scope"]))
        with self.assertRaisesRegex(ValueError, "仍须|不一致"):
            validate_independent_receipt(BODY, changed, receipt)

    def test_word_row_locator_must_exist_in_the_extracted_office_table(self):
        structures = {"blocks": [{"kind": "table", "locator": {"node_id": "word/document.xml:table:1"},
                                  "text": '[["费用", "年产"], ["480", "24"]]'}]}
        word = {"id": "D002", "source": "课程讲义.docx",
                "units": [{"key": "file", "kind": "file", "value": "整份原件"}],
                "word_table_rows": word_table_rows(structures)}
        scope = {**SCOPE, "documents": [word]}
        point = {"kind": "商业", "summary": "核对定价表里同一档的实际费用",
                 "location": {"document_id": "D002", "unit": "file", "locator": "第 2 表第 2 行"},
                 "values": ["480"]}
        current = normalize_points(scope, [point])
        body = "年费为 480 元。 <!-- 段落出处 课程讲义.docx · 第 2 表第 2 行 -->"
        validate_mappings(body, {**scope, "teaching_points": current},
                          [{"id": current[0]["id"], "claim_id": "P0001", "anchor": "年费为 480 元"}])
        point["location"]["locator"] = "第 2 表第 999 行"
        with self.assertRaisesRegex(ValueError, "超出提取到的表行"):
            normalize_points(scope, [point])


if __name__ == "__main__":
    unittest.main()
