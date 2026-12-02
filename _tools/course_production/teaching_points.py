"""Freeze source-derived teaching points and trace them to the published text."""

import json
from pathlib import Path
import re
import unicodedata

from project import ReceivedCoverageError, local_child, put, read, sha
import source_coverage as sources


POINT_DRAFT = "原件教学要点.json"
POINT_BASELINE = "teaching-points.json"
POLICY_KEY = "source_points_required"
KINDS = {"原理", "条件", "输入", "步骤", "参数", "状态", "结果", "判断", "失败修正", "案例", "商业", "配套"}
FIELDS = {"kind", "summary", "location", "values"}
SEMANTIC_FIELDS = {
    "actor", "object", "direction", "quantity_context", "condition", "negation",
    "sequence", "state", "outcome", "attribution",
}
WORD_TABLE = re.compile(r"word/[\w.-]+\.xml:table:\d+")
WORD_ROW = re.compile(r"(word/[\w.-]+\.xml:table:\d+)\s+第\s*(\d+)\s*行")
NUMBERED_TABLE_ROW = re.compile(r"第\s*(\d+)\s*(?:张|个)?表\s*(?:[·，,]\s*)?第\s*(\d+)\s*行")


def draft_path(project):
    return local_child(project.work, POINT_DRAFT)


def baseline_path(project):
    return local_child(project.ledger, POINT_BASELINE)


def required(project):
    marker = local_child(project.state, "project.json")
    return marker.is_file() and read(marker).get(POLICY_KEY) is True


def require_baseline(project):
    path = baseline_path(project)
    if required(project) and not path.is_file():
        raise ReceivedCoverageError("received_coverage_missing", POINT_DRAFT,
                                    "原件教学要点尚未锁定。先运行 coverage --write，从原件取材后运行 coverage --freeze-points")
    return path


def verify_baseline_snapshot(project, scope, snapshot):
    baseline = require_baseline(project)
    exists = baseline.is_file()
    if exists != ("teaching_points" in scope) or (exists and
            snapshot.get("evidence", {}).get(f"ledger/{POINT_BASELINE}") != sha(baseline)):
        raise ValueError("原件教学要点与当前同版预览不一致，请重新预览和独立核验")


def source_fingerprint(scope):
    # Reading order and locator suggestions can change without changing the original teaching material.
    videos = [{key: value for key, value in row.items() if key not in {"display_number", "candidates"}}
              for row in sorted(scope["videos"], key=lambda row: row["lesson"])]
    documents = [{key: value for key, value in row.items() if key != "candidates"}
                 for row in sorted(scope["documents"], key=lambda row: row["id"])]
    return sources.fingerprint({**scope, "videos": videos, "documents": documents})


def write_draft_template(project, scope):
    path = draft_path(project)
    if not path.exists():
        put(path, {"schema": 1, "source_scope_sha256": source_fingerprint(scope), "points": []})
    return path


def word_table_rows(extracted):
    """Keep the extractor's exact Word table IDs and physical row counts."""
    tables = {}
    for block in extracted.get("blocks", []):
        node = block.get("locator", {}).get("node_id")
        if block.get("kind") != "table" or not isinstance(node, str) or not WORD_TABLE.fullmatch(node):
            continue
        try:
            rows = json.loads(block.get("text", ""))
        except (ValueError, TypeError):
            continue
        if isinstance(rows, list) and rows and all(isinstance(row, list) for row in rows):
            tables[node] = len(rows)
    return tables


def validate_word_row(document, locator):
    if Path(document["source"]).suffix.lower() not in {".docx", ".docm"}:
        return
    if match := WORD_ROW.fullmatch(locator):
        node, row = match.groups()
    elif match := NUMBERED_TABLE_ROW.fullmatch(locator):
        human_number, row = map(int, match.groups())
        node = f"word/document.xml:table:{human_number - 1}"
    elif ":table:" in locator or re.search(r"第\s*\d+\s*(?:张|个)?表.*\d+\s*行", locator):
        raise ValueError(f"Word 表行须使用原件范围中登记的表标识和行号 {locator}")
    else:
        return
    if not 1 <= int(row) <= document.get("word_table_rows", {}).get(node, 0):
        raise ValueError(f"Word 教学要点超出提取到的表行 {document['source']} · {locator}")


def point_location(scope, location):
    if not isinstance(location, dict):
        raise ValueError("教学要点需定位实际讲次时段或附件原页、表行和档内成员")
    if set(location) == {"lesson", "range_s"}:
        lesson = location["lesson"]
        times = location["range_s"]
        video = next((row for row in scope["videos"] if row["lesson"] == lesson), None)
        if (type(lesson) is not int or video is None or not isinstance(times, list) or len(times) != 2
                or any(type(t) not in (int, float) for t in times)
                or not 0 <= times[0] < video["duration_s"]
                or not times[0] <= times[1] <= video["duration_s"]):
            raise ValueError(f"教学要点超出实收原片范围 {location}")
        label = f"第 {video['display_number']} 讲 {times[0]:g}–{times[1]:g} 秒"
        return label, lambda citations: sources.video_covers(citations, video["display_number"], times)
    if set(location) == {"document_id", "unit", "locator"}:
        document = next((row for row in scope["documents"] if row["id"] == location["document_id"]), None)
        unit = next((row for row in document["units"] if row["key"] == location["unit"]), None) if document else None
        locator = location["locator"]
        if (unit is None or not sources.substantive_note(locator) or "\n" in locator or "\r" in locator
                or not sources.unit_matches(unit, locator) or not sources.document_locator_valid(document, locator)):
            raise ValueError(f"教学要点不在核定的附件位置 {location}")
        validate_word_row(document, locator)
        label = f"{document['source']} · {locator}"
        return label, lambda citations: ("document", document["source"], locator) in citations
    raise ValueError(f"教学要点位置格式不符 {location}")


def normalize_points(scope, points):
    if not isinstance(points, list) or not points:
        raise ValueError("请先逐集逐件取材，登记实际独立教学要点")
    indexed = {}
    for row in points:
        if (not isinstance(row, dict) or not FIELDS <= row.keys() <= FIELDS | {"semantics"}
                or not isinstance(row["kind"], str)
                or row["kind"] not in KINDS or not sources.substantive_note(row["summary"])
                or "\n" in row["summary"] or "\r" in row["summary"]
                or not isinstance(row["values"], list)
                or any(not sources.substantive_note(value) or value.strip() != value
                       or "\n" in value or "\r" in value for value in row["values"])):
            raise ValueError("每条教学要点需独立、单行，注明性质、原件位置和必须保留的明示值")
        if "semantics" in row:
            semantics = row["semantics"]
            if (not isinstance(semantics, dict) or not semantics or not semantics.keys() <= SEMANTIC_FIELDS
                    or any(not sources.substantive_note(value) or value.strip() != value
                           or "\n" in value or "\r" in value for value in semantics.values())):
                raise ValueError(f"原件语义仅登记适用且可回源的观察 {row['summary']}")
        point_location(scope, row["location"])
        values = sorted(set(row["values"]))
        if len(values) != len(row["values"]):
            raise ValueError(f"教学要点明示值重复 {row['summary']}")
        key = "T-" + sources.fingerprint([row["location"], row["summary"]])[:24]
        if key in indexed:
            raise ValueError(f"同一来源教学要点重复 {row['summary']}")
        indexed[key] = {**row, "values": values, "id": key}
    return [indexed[key] for key in sorted(indexed)]


def freeze_baseline(project, scope):
    path = draft_path(project)
    if not path.is_file():
        raise ValueError(f"请先生成并填写原件教学要点 {path}")
    draft = read(path)
    source_digest = source_fingerprint(scope)
    if (not isinstance(draft, dict) or draft.get("schema") != 1
            or draft.get("source_scope_sha256") != source_digest):
        raise ValueError("教学要点的原件范围已变化，请保留旧记录并按当前范围只复核受影响要点")
    frozen = {"schema": 1, "source_scope_sha256": source_digest,
              "points": normalize_points(scope, draft.get("points"))}
    baseline = baseline_path(project)
    if not baseline.is_file() or read(baseline) != frozen:
        put(baseline, frozen)
    return baseline


def read_baseline(scope, record):
    if (not isinstance(record, dict) or record.get("schema") != 1
            or record.get("source_scope_sha256") != source_fingerprint(scope)):
        raise ValueError("已锁定的原件教学要点与当前取材范围不一致，请按变化原件续核后重新锁定")
    points = record.get("points")
    if not isinstance(points, list) or any(not isinstance(row, dict) for row in points):
        raise ValueError("原件教学要点锁定记录损坏")
    if normalize_points(scope, [{k: v for k, v in point.items() if k != "id"} for point in points]) != points:
        raise ValueError("原件教学要点锁定记录不一致")
    return points


def has_literal(text, value):
    value = unicodedata.normalize("NFKC", value)
    left = r"(?<![\d.])" if value[0].isdigit() else ""
    right = r"(?!\d|\.\d)" if value[-1].isdigit() else ""
    return re.search(left + re.escape(value) + right, unicodedata.normalize("NFKC", text)) is not None


def validate_mappings(body, scope, mappings):
    """Validate anchors and exact source links, leaving semantic equivalence to the tester."""
    points = scope["teaching_points"]
    indexed = {}
    for row in mappings if isinstance(mappings, list) else ():
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or key in indexed:
            raise ValueError("原件教学要点映射缺标识或出现重复")
        indexed[key] = row
    if indexed.keys() - {point["id"] for point in points}:
        raise ValueError("教材引用了当前原件教学要点基线以外的记录")
    claims = {f"P{index:04}": (text, notes)
              for index, (text, notes, _) in enumerate(sources.claim_details(body), 1)}
    syntax = sources.citation_syntax(scope["documents"])
    missing = []
    for point in points:
        label, source_matches = point_location(scope, point["location"])
        row = indexed.get(point["id"], {})
        claim = claims.get(row.get("claim_id")) if isinstance(row.get("claim_id"), str) else None
        anchor = row.get("anchor")
        if (claim is None or not sources.substantive_note(anchor) or anchor not in claim[0]
                or not source_matches([token for note in claim[1] for token in sources.cite_tokens(note, syntax)])):
            missing.append((label, point["summary"]))
        elif absent := [value for value in point["values"] if not has_literal(claim[0], value)]:
            missing.append((label, f"{point['summary']}（缺明示值 {'、'.join(absent)}）"))
    if missing:
        lines = "；".join(f"{label} · {point}" for label, point in missing[:8])
        extra = f"；另有 {len(missing) - 8} 项未覆盖" if len(missing) > 8 else ""
        raise ReceivedCoverageError("received_coverage_missing", missing[0][0],
                                    f"原件教学要点未完整落入可见正文及同段出处：{lines}{extra}")


def validate_reviewed_units(scope, coverage):
    points = [point["location"] for point in scope["teaching_points"]]
    for video in coverage["videos"]:
        for window in video["windows"]:
            if window["outcome"] == "正文已覆盖" and not any(
                    point.get("lesson") == video["lesson"] and
                    (sources.intersects(point["range_s"], window["range_s"])
                     or window["range_s"][0] <= point["range_s"][0] < window["range_s"][1]) for point in points):
                where = f"原片 {video['lesson']} · {window['range_s']}"
                raise ReceivedCoverageError("received_coverage_missing", where, f"已标覆盖的教学窗缺独立原件要点 {where}")
    for document in coverage["documents"]:
        for unit in document["units"]:
            if unit["outcome"] == "正文已覆盖" and not any(
                    point.get("document_id") == document["id"] and point["unit"] == unit["key"] for point in points):
                where = f"附件 {document['id']} · {unit['key']}"
                raise ReceivedCoverageError("received_coverage_missing", where, f"已标覆盖的教学页或表缺独立原件要点 {where}")
