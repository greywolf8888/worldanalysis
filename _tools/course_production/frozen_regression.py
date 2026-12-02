"""Evaluate already frozen course editions without invoking the production stages."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from urllib.parse import unquote

from course_companions import companion_hashes
from independent_facts import configured_reviewer, load_independent_receipt, validate_independent_receipt
from project import ENTRY, WORKSPACE, local_child, read, sha
from reader_review import IMAGE, reader_text, snapshot
from source_coverage import fingerprint


STATUSES = (
    "PASS", "FAIL", "NEEDS_REVIEW", "INSUFFICIENT_EVIDENCE", "EVALUATOR_ERROR",
    "BLOCKED", "NOT_APPLICABLE", "NOT_RUN",
)
RISKS = {f"F{number}" for number in range(1, 9)}
CHECKS = {"literal", "asset", "independent_fact", "semantic_risk", "reader", "manual", "not_applicable", "not_run"}
RECEIPT_CHECKS = {"independent_fact", "semantic_risk", "reader"}
ASSESSMENTS = {"candidate", "historical", "mechanism"}
REVIEW = "验收记录.json"
RULE_MODULES = ("course_companions.py", "independent_facts.py", "project.py", "reader_review.py",
                "scope_review.py", "source_coverage.py", "teaching_points.py")


class EditionMismatch(ValueError):
    """The bytes read do not belong to the requested edition."""


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_digest(value):
    return isinstance(value, str) and len(value) == 64 and set(value) <= set("0123456789abcdef")


def source_identity(project):
    """Pin both origin and intake. A course display name has no binding authority."""
    marker = read(local_child(project.state, "project.json"))
    origin = marker.get("origin") if isinstance(marker, dict) else None
    if not is_text(origin) or marker.get("schema") != 1:
        raise EditionMismatch("课程包缺少已登记的原件来源")
    return {"project_sha256": fingerprint(str(Path(origin))), "intake_sha256": sha(project.intake)}


def validate_cases(spec):
    if (not isinstance(spec, dict) or spec.get("schema") != 1 or not is_text(spec.get("version"))
            or spec.get("assessment") not in ASSESSMENTS or not is_text(spec.get("edition"))
            or not isinstance(spec.get("cases"), list)):
        raise ValueError("冻结回归用例须登记版本、对象类型和用例列表")
    seen = set()
    for case in spec["cases"]:
        if (not isinstance(case, dict) or not is_text(case.get("id")) or case["id"] in seen
                or case.get("kind") not in CHECKS or case.get("expected") not in STATUSES
                or type(case.get("required")) is not bool or not isinstance(case.get("check"), dict)
                or not isinstance(case.get("risks"), list) or not case["risks"]
                or any(not isinstance(risk, str) or risk not in RISKS for risk in case["risks"])
                or not isinstance(case.get("evidence"), list)):
            raise ValueError("冻结回归用例的身份、风险、预期或检查条件无效")
        seen.add(case["id"])


def rule_identity():
    current = Path(__file__)
    return fingerprint({path.name: sha(path) for path in
                        [current, *(current.with_name(name) for name in RULE_MODULES)]})


def live_edition(project):
    review_path = local_child(project.work, REVIEW)
    review_digest = sha(review_path)
    review = read(review_path)
    if not isinstance(review, dict) or not isinstance(review.get("snapshot"), dict):
        raise ValueError("原验收记录没有冻结版身份")
    frozen = review["snapshot"]
    if sha(review_path) != review_digest:
        raise EditionMismatch("读取期间验收记录发生变化")
    body_path = local_child(project.preview, ENTRY)
    body_digest = sha(body_path)
    body = body_path.read_text(encoding="utf-8")
    for href in set(IMAGE.findall(body)):
        image = Path(unquote(href))
        if not image.is_relative_to("原图"):
            raise EditionMismatch("教材原图入口超出冻结目录")
        if not local_child(project.preview, ENTRY.parent / image).is_file():
            raise FileNotFoundError(f"冻结原图缺失 {image}")
    actual = snapshot(project.preview, body)
    actual["companions"] = companion_hashes(project.preview, body)
    if (body_digest != actual["text_sha256"] or actual["text_sha256"] != frozen.get("text_sha256")
            or actual["images"] != frozen.get("images") or actual.get("companions", {}) != frozen.get("companions", {})):
        raise EditionMismatch("已存正文、原图或配套与原验收快照不一致")
    scope = fingerprint(review["source_scope"])
    if (frozen.get("source_scope_sha256") != scope
            or frozen.get("evidence", {}).get("ledger/intake.json") != sha(project.intake)):
        raise EditionMismatch("原件范围或实收清单与原验收快照不一致")
    assets = {(ENTRY.parent / unquote(name)).as_posix(): digest for name, digest in actual["images"].items()}
    assets.update(actual.get("companions", {}))
    return {"body_sha256": body_digest, "assets": assets, "scope_sha256": scope,
            "review_sha256": review_digest}, body, review


def archived_edition(root, body_sha256, files):
    if not is_digest(body_sha256) or files.get(ENTRY.as_posix()) != body_sha256:
        raise EditionMismatch("历史正文不属于所登记的冻结版")
    for name, digest in files.items():
        if not is_digest(digest) or sha(local_child(root, name)) != digest:
            raise EditionMismatch(f"历史冻结文件与清单不一致 {name}")
    body = local_child(root, ENTRY).read_text(encoding="utf-8")
    if sha256(body.encode("utf-8")).hexdigest() != body_sha256:
        raise EditionMismatch("历史冻结正文在读取期间发生变化")
    assets = {name: digest for name, digest in files.items() if name.startswith(("课件/原图/", "配套资料/"))}
    return {"body_sha256": body_sha256, "assets": assets, "archive_sha256": fingerprint(files)}, body, None


def evidence_status(references, observed):
    if not references:
        return "INSUFFICIENT_EVIDENCE", "缺少独立原件依据", {}
    digests = {}
    for reference in references:
        if (not isinstance(reference, dict) or not is_text(reference.get("path"))
                or not is_text(reference.get("location")) or not is_digest(reference.get("sha256"))):
            return "INSUFFICIENT_EVIDENCE", "独立依据缺少位置或内容身份", {}
        name = reference["path"]
        if name not in observed:
            path = local_child(WORKSPACE, name)
            observed[name] = sha(path) if path.is_file() else None
        if observed[name] != reference["sha256"]:
            return "INSUFFICIENT_EVIDENCE", "独立依据缺失或已变化", {}
        digests[name] = observed[name]
    return None, None, digests


def read_receipt(body, review, approved):
    if review is None:
        return None, "历史冻结稿没有可用的同版审核记录"
    try:
        receipt = load_independent_receipt(body, review) if approved is None else approved
        if receipt is not None:
            validate_independent_receipt(body, review, receipt, expected_reviewer=configured_reviewer())
        return receipt, "等待指定测试角色完成同版复核"
    except (FileNotFoundError, ValueError) as error:
        return None, str(error)


def literal_subject(visible, check):
    anchor = check.get("anchor")
    present = check.get("contains", [])
    absent = check.get("excludes", [])
    ordered = check.get("ordered", [])
    if (not is_text(anchor) or not isinstance(present, list) or not isinstance(absent, list)
            or not isinstance(ordered, list) or len(ordered) == 1 or not (present or absent or ordered)
            or any(not is_text(value) for value in present + absent + ordered) or set(present) & set(absent)):
        raise ValueError("正文定点检查须给出唯一正文段落锚点及明确的字面约束")
    return [part for part in visible if anchor in part]


def subject_for(case, edition, visible, receipt):
    check = case["check"]
    match case["kind"]:
        case "literal":
            return literal_subject(visible, check)
        case "asset":
            name = check.get("path")
            if not is_text(name) or not is_digest(check.get("sha256")):
                raise ValueError("配套检查须提供冻结相对路径及独立确定的内容身份")
            return edition["assets"].get(name)
        case "independent_fact":
            if not is_text(check.get("anchor")):
                raise ValueError("独立事实用例缺少受核断言的准确锚点")
            return [row for row in receipt["facts"] if row["anchor"] == check["anchor"]] if receipt else None
        case "semantic_risk":
            if len(case["risks"]) != 1:
                raise ValueError("语义风险待查用例须准确对应一个独立审查风险")
            if receipt and receipt.get("semantic_review_schema"):
                return next((row for row in receipt.get("semantic_review", []) if row["risk"] == case["risks"][0]), None)
            return None
        case "reader":
            return receipt.get("reader_task") if receipt and receipt.get("reader_task_sha256") else None
        case _:
            if not is_text(check.get("reason")):
                raise ValueError("待审、未运行或不适用须记录具体理由")
            return check["reason"]


def check_decision(case, subject, receipt_reason):
    check = case["check"]
    match case["kind"]:
        case "literal":
            if not subject:
                return "FAIL", "正文没有登记的定点段落"
            if len(subject) != 1:
                return "NEEDS_REVIEW", "存在多个符合此锚点的正文位置"
            line = subject[0]
            if any(value not in line for value in check.get("contains", [])) or any(
                    value in line for value in check.get("excludes", [])):
                return "FAIL", "定点段落不符合固定字面约束"
            cursor = 0
            for term in check.get("ordered", []):
                position = line.find(term, cursor)
                if position < 0:
                    return "FAIL", "定点段落缺少指定的表达顺序"
                cursor = position + len(term)
            return "PASS", "已核指定正文段落的字面约束"
        case "asset":
            if subject is None:
                return "FAIL", "冻结版没有约定的配套或原图"
            if subject != check["sha256"]:
                return "FAIL", "配套或原图偏离独立登记的内容身份"
            return "PASS", "配套或原图与指定文件内容一致"
        case "independent_fact":
            if subject is None:
                return "NEEDS_REVIEW", receipt_reason
            if len(subject) != 1:
                return "NEEDS_REVIEW", "具名回执没有唯一对应的断言，需独立裁决"
            return "PASS", "收到对应断言的具名同版事实回执"
        case "semantic_risk":
            if subject is None:
                return "NEEDS_REVIEW", "没有指定风险的具名同版裁决"
            if subject["decision"] == "不适用" and subject["required"] is False:
                return "NOT_APPLICABLE", subject["observation"]
            if subject["decision"] == "支持":
                return "PASS", "收到对应风险的具名同版裁决"
            return "NEEDS_REVIEW", "指定风险尚待具名同版裁决"
        case "reader":
            if subject is None:
                return "NEEDS_REVIEW", "没有具名同版跟做回执"
            return "PASS", "收到具名同版跟做回执"
        case "not_applicable":
            return "NOT_APPLICABLE", subject
        case "not_run":
            return "NOT_RUN", subject
        case _:
            return "NEEDS_REVIEW", subject


def all_counts(rows):
    return {status: sum(row["decision"] == status for row in rows) for status in STATUSES}


def prior_index(previous):
    if not isinstance(previous, dict) or not isinstance(previous.get("cases"), list):
        return {}
    return {row["id"]: row for row in previous["cases"]
            if isinstance(row, dict) and is_text(row.get("id")) and row.get("decision") in STATUSES}


def result_row(case, decision, detail, dependency=None, mode="executed"):
    return {"id": case["id"], "kind": case["kind"], "risks": case["risks"], "required": case["required"],
            "expected": case["expected"], "decision": decision, "matches_expected": decision == case["expected"],
            "detail": detail, "evidence": case["evidence"], "dependency_sha256": dependency, "mode": mode,
            "result_sha256": fingerprint([dependency, decision, detail])}


def run_case(case, identity, visible, receipt, receipt_reason, observed, prior, *, allow_reuse):
    dependency = None
    mode = "executed"
    try:
        decision, detail, evidence = evidence_status(case["evidence"], observed)
        if decision is None:
            subject = subject_for(case, identity["edition"], visible, receipt)
            dependency = fingerprint([identity["source"], identity["rules_sha256"], case, evidence, subject])
            if (allow_reuse and case["kind"] in {"asset", "literal"} and prior.get("dependency_sha256") == dependency
                    and prior.get("decision") == "PASS" and is_text(prior.get("detail"))
                    and prior.get("result_sha256") == fingerprint([dependency, "PASS", prior["detail"]])):
                decision, detail, mode = "PASS", prior["detail"], "reused"
            else:
                decision, detail = check_decision(case, subject, receipt_reason)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        decision, detail = "EVALUATOR_ERROR", f"评估器没有形成有效判定：{error}"
    return result_row(case, decision, detail, dependency, mode)


def compare(rows, previous):
    result = {"added": [], "removed": [], "invalidated": [], "unchanged": [], "resolved": [], "new_failures": []}
    if not previous:
        return result
    result["removed"] = sorted(previous.keys() - {row["id"] for row in rows})
    for row in rows:
        key = row["id"]
        before = previous.get(key)
        if before is None:
            result["added"].append(key)
            continue
        tab = "unchanged" if row["dependency_sha256"] and before.get("dependency_sha256") == row["dependency_sha256"] else "invalidated"
        result[tab].append(key)
        if before["decision"] != "PASS" and row["decision"] == "PASS":
            result["resolved"].append(key)
        if before["decision"] != "FAIL" and row["decision"] == "FAIL":
            result["new_failures"].append(key)
    return result


def overall(spec, rows, receipt):
    required = [row for row in rows if row["required"] and row["decision"] != "NOT_APPLICABLE"]
    if not required:
        return "NOT_RUN", "没有强制适用用例"
    if spec["assessment"] == "mechanism":
        if all(row["decision"] == "NOT_RUN" for row in required):
            return "NOT_RUN", "强制适用用例均未运行"
        if all(row["matches_expected"] for row in required):
            return "PASS", "机制用例判定符合预先登记的预期"
        return "FAIL", "机制用例判定偏离预期"
    for status in ("EVALUATOR_ERROR", "BLOCKED", "FAIL", "INSUFFICIENT_EVIDENCE", "NEEDS_REVIEW", "NOT_RUN"):
        if any(row["decision"] == status for row in required):
            return status, "有强制适用用例未通过"
    if spec["assessment"] == "candidate":
        if any(row["required"] and row["kind"] == "not_applicable" for row in rows):
            return "NEEDS_REVIEW", "正式候选的不适用风险须以具名同版语义裁决为依据"
        missing = RISKS - {risk for row in rows if row["required"] for risk in row["risks"]}
        if missing:
            return "INSUFFICIENT_EVIDENCE", f"强制用例未覆盖 {'、'.join(sorted(missing))}"
        if receipt is None:
            return "NEEDS_REVIEW", "等待指定测试角色独立复核当前版"
    return "PASS", "强制适用用例已通过"


def evaluate(project, spec, edition_loader, *, previous=None, approved_receipt=None):
    started = perf_counter()
    rows = []
    observed = {}
    identity = None
    cases = []
    verified = False
    previous_rows = prior_index(previous)
    try:
        validate_cases(spec)
        cases = spec["cases"]
        source = source_identity(project)
        if spec.get("source") != source:
            raise EditionMismatch("用例登记的项目或实收版本与当前课程包不符")
        edition, body, review = edition_loader()
        if previous_rows and (previous.get("identity") or {}).get("source") != source:
            previous_rows = {}
        identity = {"source": source, "edition": edition, "rules_sha256": rule_identity(),
                    "cases_sha256": fingerprint(spec), "case_version": spec["version"]}
        needs_receipt = spec["assessment"] == "candidate" or any(
            case["kind"] in RECEIPT_CHECKS for case in cases)
        receipt, reason = read_receipt(body, review, approved_receipt) if needs_receipt else (None, "")
        if receipt is not None:
            identity["independent_receipt_sha256"] = fingerprint(receipt)
            from independent_facts import identity as approval_identity

            native_keys = approval_identity(body, review)
            receipt = {key: value for key, value in receipt.items() if
                       (key not in {"semantic_review_schema", "reader_task_sha256"} or key in native_keys)}
        visible = reader_text(body, include_code=False).splitlines()
        for case in cases:
            rows.append(run_case(case, identity, visible, receipt, reason, observed, previous_rows.get(case["id"], {}),
                                 allow_reuse=spec["assessment"] != "candidate"))
        after, _, _ = edition_loader()
        if after != edition or source_identity(project) != source:
            raise EditionMismatch("回归期间冻结正文、配套、验收记录或实收版本发生变化")
        for name, digest in observed.items():
            path = local_child(WORKSPACE, name)
            if (sha(path) if path.is_file() else None) != digest:
                raise EditionMismatch("回归期间有独立依据发生变化")
        verified = True
        decision, detail = overall(spec, rows, receipt)
    except FileNotFoundError as error:
        decision, detail = "BLOCKED", f"缺少冻结输入：{error}"
        rows = []
    except EditionMismatch as error:
        decision, detail = "FAIL", str(error)
        rows = []
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        decision, detail = "EVALUATOR_ERROR", f"评估器没有形成有效判定：{error}"
        rows = []
    if not verified:
        rows = [result_row(case, "NOT_RUN", "冻结输入未通过检查", mode="not_run") for case in cases]
    return {"schema": 1, "decision": decision, "detail": detail, "identity": identity,
            "assessment": spec.get("assessment") if isinstance(spec, dict) else None,
            "edition": spec.get("edition") if isinstance(spec, dict) else None,
            "observed_at": datetime.now(timezone.utc).isoformat(), "elapsed_s": round(perf_counter() - started, 6),
            "counts": all_counts(rows), "required_counts": all_counts([row for row in rows if row["required"]]),
            "registered_cases": len(cases), "cases": rows,
            "comparison": compare(rows, previous_rows) if verified else compare([], {}),
            "frozen_inputs_verified": verified}


def evaluate_frozen(project, case_set, *, previous=None, approved_receipt=None):
    """Evaluate the current frozen preview and its original same-version review."""
    return evaluate(project, case_set, lambda: live_edition(project), previous=previous, approved_receipt=approved_receipt)


def evaluate_frozen_archive(project, root, body_sha256, files, case_set, *, previous=None):
    """Compare frozen historical copies without promoting them to candidates."""
    if not isinstance(case_set, dict) or case_set.get("assessment") not in {"historical", "mechanism"}:
        raise ValueError("历史冻结目录只能用于历史或机制比较")
    return evaluate(project, case_set, lambda: archived_edition(root, body_sha256, files), previous=previous)
