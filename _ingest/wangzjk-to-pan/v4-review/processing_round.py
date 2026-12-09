"""Determine grouped processing outcomes from the same edition's formal evidence."""

from pathlib import Path

from course_completion import current_received_issue
from production_bridge import (
    formal_claim_time, pending_resource_ref, pinned_resource_receipt, received_file_facts,
    signed_reader_files,
)
from transfer_requests import delivery_helper, read_record

DELIVERIES = "_exchange/codex/ranked-deliveries/"
EXTERNAL_SCOPES = {"配套待补", "核心待补"}


def round_state(state, gap=None, outcome=None):
    return {"processing_round_status": state, "gap_reason": gap, "outcome_type": outcome}


def dated_source_note(workspace, item, intake, manifest, row, source, facts, helper):
    package = helper["workspace_file"](workspace, Path(row["package"]).relative_to(workspace).as_posix())
    work = package / ".course/work"
    candidate = pending_resource_ref(workspace, item, intake, manifest, row, package, facts)
    if candidate is None or formal_claim_time(row) is None:
        return False
    receipt_path = helper["workspace_file"](workspace, (work / f"{item['article_id']}待补原件正式读回.json")
                                           .relative_to(workspace).as_posix())
    record = helper["read_json"](receipt_path)
    review = pinned_resource_receipt(workspace, record["independent_review"], workspace / "_qa")
    reading = pinned_resource_receipt(workspace, review["reader"], workspace / "_qa")["reader"]
    if ((review.get("reviewer") or {}).get("role") != "测试agent"
            or review.get("independent_teaching_in_received_originals") is not False
            or review.get("dedicated_course_companions_in_received_originals") is not False
            or record["outstanding"] not in review.get("materials_pending", ())):
        return False
    reviewed = {(entry["original"]["path"], entry["bytes"], entry["original"]["sha256"])
                for entry in review["originals"]}
    observed = set()
    for entry in intake["files"]:
        name = (source / entry["file"]).relative_to(workspace).as_posix()
        observed.add((name, entry["bytes"], helper["evidence_file"](workspace, name)["sha256"]))
    read_items = {(entry["bytes"], entry["sha256"]) for entry in reading["links"] if entry.get("clicked") is True}
    return len(reviewed) == len(intake["files"]) and reviewed == observed and all(
        (size, checksum) in read_items for _, size, checksum in reviewed)


def project_round(workspace, request, request_ref, member, *, verify_bytes=False):
    if not member["received"]:
        return round_state("waiting_transport", "transport_incomplete")
    helper = delivery_helper(workspace)
    candidate = helper["ranked_round_candidate"](workspace, request_ref, 1)
    if not candidate:
        return round_state("waiting_review")
    _, intake_ref, _, item, intake, _, row, manifest = candidate
    if verify_bytes and not helper["validate_ranked_intake"](workspace, request_ref, 1, intake_ref):
        return round_state("repair_required", "received_content_unresolved")
    source = helper["workspace_file"](workspace, intake["source_folder"])
    facts = received_file_facts(workspace, source, intake["files"])
    if facts is None:
        return round_state("repair_required", "received_content_unresolved")
    if row["status"] == "处理中":
        issue = current_received_issue({"analysis": {"state": "in_progress"},
            "evidence": {"manifest": str(manifest)}, "local_project_id": row["id"]}, workspace)
        return round_state("repair_required", "received_content_unresolved") if issue else round_state("in_progress")
    if row["status"] == "待补原件":
        return (round_state("finished", "source_insufficient", "resource_note")
                if dated_source_note(workspace, item, intake, manifest, row, source, facts, helper)
                else round_state("waiting_review"))
    _, reference = read_record(workspace, DELIVERIES, request["record_id"] + "-rank-1", missing=True)
    if reference is None:
        return round_state("waiting_review")
    proof = helper["validate_ranked_delivery"](workspace, request_ref, 1, reference)
    if proof["record_type"] == "ranked_resource_archive":
        return round_state("finished", outcome="resource_archive")
    signature = row["publication"]
    package = helper["workspace_file"](workspace, Path(row["package"]).relative_to(workspace).as_posix())
    concrete = signed_reader_files(workspace, package, Path(signature["entry"]), signature, verify_hashes=verify_bytes)
    if (not concrete.get("files") or signature.get("scope_status") not in EXTERNAL_SCOPES | {"完整验收"}):
        return round_state("repair_required", "received_content_unresolved")
    if signature["scope_status"] in EXTERNAL_SCOPES:
        return round_state("finished", "source_insufficient", "received_scope_textbook")
    return round_state("finished", outcome="complete_textbook")
