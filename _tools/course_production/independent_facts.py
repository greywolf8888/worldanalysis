"""Release gate for fact/source pairs independently checked by the test role."""

from datetime import datetime
import hashlib
import os
from pathlib import Path
import re

from project import ROOT, local_child, read, sha
from scope_review import SCOPE_SCHEMAS, TEACHING_SCHEMA, scope_fields
from source_coverage import fingerprint, substantive_note


SCHEMA = 1
SEMANTIC_REVIEW_SCHEMA = 1
SEMANTIC_RISKS = {
    "F1": ("主体、对象及方向", {"actor", "object", "direction"}, {"步骤"}),
    "F2": ("数值、单位及范围", {"quantity_context"}, {"参数"}),
    "F3": ("条件、否定及顺序", {"condition", "negation", "sequence"}, {"条件", "步骤"}),
    "F4": ("实际状态及结果", {"state", "outcome"}, {"状态", "结果", "失败修正"}),
    "F5": ("讲师、外部与整理者归属", {"attribution"}, set()),
    "F6": ("项目、原件和正文身份", set(), set()),
    "F7": ("原图、实际时码、附件及可用性", set(), set()),
    "F8": ("独立从原件查漏及正文事实反查", set(), set()),
}
READER_WALKTHROUGH = "教材走查"
READER_METHODS = {
    "操作": {"本地操作", "隔离演示", "只读跟做"},
    "理论": {"理论推演", "只读跟做"},
    "商业": {"演算复核", "隔离演示", "只读跟做"},
    "素材与工具": {"本地操作", "隔离演示", "只读跟做"},
}


def required_facts(review):
    """Check written facts and each source-derived teaching point on the same edition."""
    rows = []
    coverage = review["source_coverage"]
    for claim in coverage["claims"]:
        for check in claim["fact_checks"]:
            rows.append({"claim_id": claim["id"], "paragraph_sha256": claim["paragraph_sha256"],
                         "anchor": check["anchor"], "origin": check["origin"], "source": check["source"],
                         "candidate_fact_sha256": fingerprint(check)})
    scope = review["source_scope"]
    if "teaching_points" in scope:
        from teaching_points import point_location

        claims = {claim["id"]: claim for claim in coverage["claims"]}
        links = {link["id"]: link for link in coverage["teaching_mappings"]}
        for point in scope["teaching_points"]:
            link = links[point["id"]]
            label, _ = point_location(scope, point["location"])
            rows.append({"claim_id": link["claim_id"], "paragraph_sha256": claims[link["claim_id"]]["paragraph_sha256"],
                         "anchor": link["anchor"], "origin": "原件", "source": label,
                         "source_point_id": point["id"], "source_point": point["summary"],
                         **({"source_semantics": point["semantics"]} if "semantics" in point else {}),
                         "candidate_fact_sha256": fingerprint([point, link])})
    return rows


def semantic_review_rows(review):
    scope = review["source_scope"]
    points = scope.get("teaching_points", [])
    rows = []
    for risk, (label, slots, kinds) in SEMANTIC_RISKS.items():
        related = [point["id"] for point in points if point["kind"] in kinds
                   or slots.intersection(point.get("semantics", {})) or (risk == "F2" and point.get("values"))]
        required = bool(related) or risk in {"F5", "F6", "F8"}
        if risk == "F7":
            required = bool(scope.get("videos") or scope.get("documents") or review["snapshot"].get("companions"))
        rows.append({"risk": risk, "check": label, "required": required, "point_ids": related,
                     "decision": "", "observation": "", "evidence": ""})
    return rows


def validate_semantic_review(review, receipt):
    """Bind the independent risk decisions to the same source scope and edition."""
    actual = receipt.get("semantic_review")
    expected = semantic_review_rows(review)
    if not isinstance(actual, list) or len(actual) != len(expected):
        raise ValueError("本版缺少测试 agent 对八类原文语义风险的逐项核对")
    for requested, observed in zip(expected, actual):
        decisions = {"支持"} if requested["required"] else {"支持", "不适用"}
        if (not isinstance(observed, dict)
                or any(observed.get(key) != requested[key] for key in ("risk", "check", "required", "point_ids"))
                or observed.get("decision") not in decisions
                or any(not substantive_note(observed.get(key)) for key in ("observation", "evidence"))):
            raise ValueError(f"独立语义核对尚未通过 {requested['risk']} · {requested['check']}")


def identity(body, review):
    facts = required_facts(review)
    result = {"schema": SCHEMA, "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
              "scope_sha256": fingerprint(review["source_scope"]), "facts_sha256": fingerprint(facts)}
    companions = review.get("snapshot", {}).get("companions")
    if companions:
        result["companions"] = companions
    if review.get("scope_review_schema") in SCOPE_SCHEMAS:
        result["scope_review_sha256"] = fingerprint({k: review[k] for k in scope_fields(review)})
        # Scope approval covers the received items even if no explicit critical facts exist.
        # Do not permit the writer to change any reviewed window/attachment decision after testing.
        result["received_review_sha256"] = fingerprint({k: review.get(k) for k in (
            "snapshot", "source_coverage", "episodes", "documents", "supplements", "follow_along")})
    if review.get("scope_review_schema") == TEACHING_SCHEMA:
        result["reader_task_sha256"] = fingerprint(review["reader_task"])
    if (schema := review.get("snapshot", {}).get("semantic_review_schema")) is not None:
        if schema != SEMANTIC_REVIEW_SCHEMA:
            raise ValueError("原文语义复核规则版本不可用")
        result["semantic_review_schema"] = schema
    return result


def needs_receipt(review):
    return bool(required_facts(review) or review.get("scope_review_schema") in SCOPE_SCHEMAS
                or review.get("snapshot", {}).get("companions") or review.get("snapshot", {}).get("semantic_review_schema"))


def review_runtime():
    default_runtime = ROOT.parent if ROOT.parent.name == ".runtime" else ROOT / ".runtime"
    return Path(os.environ.get("WORLDANALYSIS_COURSE_RUNTIME", default_runtime)).resolve()


def configured_reviewer():
    runtime = review_runtime()
    state = runtime.parent / "整理结果/生产控制/上线状态.json"
    if not state.is_file():
        if ROOT.parent.name == ".runtime" and runtime == ROOT.parent:
            raise ValueError(f"正式出版需有效的分析与测试角色配置 {state}")
        return None
    roles = read(state)
    tester = roles.get("test_thread") if isinstance(roles, dict) else None
    analyst = roles.get("analysis_thread") if isinstance(roles, dict) else None
    if not substantive_note(tester) or not substantive_note(analyst) or tester == analyst:
        raise ValueError(f"分析与独立测试角色配置必须为不同会话 {state}")
    return tester


def receipt_path(body, review):
    current = identity(body, review)
    directory = local_child(review_runtime(), "independent-fact-reviews")
    return local_child(directory, f"{fingerprint(current)}.json")


def review_request(body, review):
    """Copy candidate expectations only, never generate a tester approval."""
    request = {**identity(body, review), "receipt_path": str(receipt_path(body, review)),
               "reviewer": {"role": "", "thread_id": "", "reviewed_at": ""}, "decision": "",
               "facts": [{**row, "decision": "", "observation": "", "evidence": "", "evidence_files": []}
                         for row in required_facts(review)]}
    if reviewer := configured_reviewer():
        request["expected_reviewer_thread_id"] = reviewer
    if "teaching_points" in review["source_scope"]:
        request["source_points_observation"] = ""
    if "semantic_review_schema" in request:
        request["semantic_review"] = semantic_review_rows(review)
    if review.get("scope_review_schema") in SCOPE_SCHEMAS:
        request["scope_acceptance"] = {"scope_status": review["scope_status"], "prior_scope": review["scope_prior"], "decision": "",
            "coverage_observation": "", "gaps": [{**row, "decision": "", "review_observation": ""}
                for row in review["scope_gaps"]], "teaching": [{**row, "decision": "", "review_observation": ""}
                for row in review["scope_teaching"]], "resolutions": [{**row, "decision": "", "review_observation": ""}
                for row in review["scope_resolutions"]]}
    if review.get("scope_review_schema") == TEACHING_SCHEMA:
        task = review["reader_task"]
        request["reader_task"] = {"kind": task["kind"], "goal": task["goal"], "decision": "",
            "method": READER_WALKTHROUGH,
            "source_comparison": "", "steps": [], "result": "", "result_check": "", "evidence_files": [],
            "core_inputs": [{"name": row["name"], "usable": None, "observation": ""} for row in task["core_inputs"]],
            "attachments": [{"path": row["path"], "opened": None, "observation": ""} for row in task["attachments"]]}
    return request


def valid_evidence_files(files):
    return isinstance(files, list) and all(isinstance(file, dict) and isinstance(file.get("path"), str)
                   and file["path"].strip() and isinstance(file.get("sha256"), str)
                   and re.fullmatch(r"[a-f0-9]{64}", file["sha256"]) for file in files)


def validate_reader_receipt(task, proof):
    methods = READER_METHODS.get(task["kind"])
    if (not isinstance(proof, dict) or any(proof.get(key) != task[key] for key in ("kind", "goal"))
            or proof.get("decision") != "通过" or not isinstance(proof.get("method"), str)
            or not methods or proof["method"] not in methods | {READER_WALKTHROUGH}
            or any(not substantive_note(proof.get(key)) for key in ("source_comparison", "result", "result_check"))):
        raise ValueError("具名测试须记录原件对照、教材步骤、原文支持的预期结果与判断标准")
    steps = proof.get("steps")
    if not isinstance(steps, list) or not steps or any(not substantive_note(step) for step in steps):
        raise ValueError("具名测试须记录已核对的教材步骤")
    for field, key, checked in (("core_inputs", "name", "usable"), ("attachments", "path", "opened")):
        rows = proof.get(field)
        expected = task[field]
        if not isinstance(rows, list) or len(rows) != len(expected) or any(
            not isinstance(row, dict) or row.get(key) != reference[key] or row.get(checked) is not True
            or not substantive_note(row.get("observation")) for row, reference in zip(rows, expected)
        ):
            raise ValueError("具名测试须验证每项核心输入可用及必要附件实际打开")
    files = proof.get("evidence_files", [])
    if not valid_evidence_files(files):
        raise ValueError("附带走查证据须登记本地相对路径和 SHA-256")
    if proof["method"] in {"本地操作", "隔离演示"} and not files:
        raise ValueError("声称已有实际操作或隔离演示须保留其可核证据")


def validate_independent_receipt(body, review, receipt, *, expected_reviewer=None):
    """Require a version-bound independent review of each fact, including attribution."""
    expected = required_facts(review)
    if not needs_receipt(review) and receipt is None:
        return
    current_identity = identity(body, review)
    if not isinstance(receipt, dict) or any(receipt.get(field) != value for field, value in current_identity.items()):
        raise ValueError("独立事实核验回执与当前正文、原件范围或事实归属不一致，须交测试 agent 复核")
    reviewer = receipt.get("reviewer")
    if (not isinstance(reviewer, dict) or reviewer.get("role") != "测试agent"
            or not substantive_note(reviewer.get("thread_id")) or receipt.get("decision") != "通过"):
        raise ValueError("独立事实核验未获测试 agent 明确签收")
    if expected_reviewer is not None and reviewer["thread_id"] != expected_reviewer:
        raise ValueError("独立事实核验回执须由当前指定的测试 agent 签收")
    try:
        if datetime.fromisoformat(reviewer["reviewed_at"]).utcoffset() is None:
            raise ValueError("missing timezone")
    except (KeyError, ValueError, TypeError):
        raise ValueError("独立事实核验需记录带时区的实际复核日期") from None
    facts = receipt.get("facts")
    if not isinstance(facts, list) or len(facts) != len(expected):
        raise ValueError("独立事实核验缺项或包含不同版本的额外事实")
    for actual, requested in zip(facts, expected):
        if (not isinstance(actual, dict) or any(actual.get(field) != value for field, value in requested.items())
                or actual.get("decision") != "通过" or not substantive_note(actual.get("observation"))
                or not substantive_note(actual.get("evidence"))):
            raise ValueError(f"独立事实核验缺该句实际证据、结论或来源不一致 {requested['claim_id']} · {requested['anchor']}")
        files = actual.get("evidence_files", [])
        if not valid_evidence_files(files):
            raise ValueError(f"独立事实附带证据需登记本地相对路径和 SHA-256 {requested['claim_id']}")
    if ("teaching_points" in review["source_scope"]
            and not substantive_note(receipt.get("source_points_observation"))):
        raise ValueError("需记录独立从原件查漏的范围、核对方式和实际差额处置")
    if "semantic_review_schema" in current_identity:
        validate_semantic_review(review, receipt)
    if review.get("scope_review_schema") in SCOPE_SCHEMAS:
        scope_acceptance = receipt.get("scope_acceptance")
        if (not isinstance(scope_acceptance, dict) or scope_acceptance.get("scope_status") != review["scope_status"]
                or "prior_scope" not in scope_acceptance or scope_acceptance["prior_scope"] != review["scope_prior"]
                or scope_acceptance.get("decision") != "通过"
                or not substantive_note(scope_acceptance.get("coverage_observation"))):
            raise ValueError("范围与缺件需由测试 agent 独立核实并签收")
        for field, review_field in (("gaps", "scope_gaps"), ("teaching", "scope_teaching"), ("resolutions", "scope_resolutions")):
            actual = scope_acceptance.get(field)
            expected_rows = review[review_field]
            if not isinstance(actual, list) or len(actual) != len(expected_rows) or any(
                not isinstance(row, dict) or any(row.get(k) != v for k, v in expected.items())
                or row.get("decision") != "通过" or not substantive_note(row.get("review_observation"))
                for row, expected in zip(actual, expected_rows)
            ):
                raise ValueError("独立测试须逐项确认未收到缺件、此前缺件处置及实际教学原件证据")
    if review.get("scope_review_schema") == TEACHING_SCHEMA:
        validate_reader_receipt(review["reader_task"], receipt.get("reader_task"))


def load_independent_receipt(body, review):
    path = receipt_path(body, review)
    if not path.is_file():
        if needs_receipt(review):
            raise ValueError(f"当前关键事实或范围待独立测试 agent 复核，回执应写入 {path}")
        return None
    receipt = read(path)
    validate_independent_receipt(body, review, receipt, expected_reviewer=configured_reviewer())
    # Optional attachments refer to the Worldanalysis directory, not the system disk.
    root = path.parent.parent.parent
    evidence_rows = [*receipt["facts"]]
    if review.get("scope_review_schema") == TEACHING_SCHEMA:
        evidence_rows.append({"claim_id": "读者任务", **receipt["reader_task"]})
    for row in evidence_rows:
        for proof in row.get("evidence_files", []):
            file = local_child(root, proof["path"])
            if not file.is_file() or sha(file) != proof["sha256"]:
                raise ValueError(f"独立事实附带证据文件缺失或变动 {row['claim_id']} · {proof['path']}")
    return receipt
