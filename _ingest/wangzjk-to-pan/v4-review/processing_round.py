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


def retired_project_round(workspace, request_ref, candidate, helper, *, verify_bytes=False):
    """A qualified whole-folder retirement preserves its existing formal round, not a new claim."""
    import json
    from catalog_model import read_bound
    from cleanup_projection import (PROJECT_FOLDER, checked_bytes, exact_path, inspect_path,
                                    project_folder_object, project_folder_receipts)
    from workspace_paths import digest

    _, _, _, item, intake, _, row, manifest = candidate
    source = helper["workspace_file"](workspace, intake["source_folder"])
    if row.get("status") != "已验收" or inspect_path(source, "directory")[0] != "missing":
        return None
    version = item["resource_version_id"]
    order = row.get("v4_order") or {}
    if (source.parent.name != version or order.get("resource_version_id") != version
            or order.get("queue_item_id") != intake["queue_item_id"]
            or order.get("batch_id") != intake.get("batch_id")):
        return None
    signature = row["publication"]
    if signature.get("scope_status") != "完整验收":
        return None
    identity = row["id"]
    matches = []
    for path, receipt, scope in project_folder_receipts(workspace, {identity: {}}).get(identity, ()):
        if receipt.get("state") != "verified":
            continue
        basis = scope["basis"]
        if basis.get("project_id") != identity or scope.get("method") != PROJECT_FOLDER:
            continue
        project = {"local_project_id": identity, "textbook": {"entry": signature["entry"], "relation": "own",
                   "current_sha256": basis["current_body_sha256"], "registered_sha256": signature["sha256"]}}
        view = project_folder_object(workspace, path, receipt, scope, project, manifest, row, source)
        if view.get("state") != "recycled":
            continue
        package = exact_path(workspace, row["package"], "directory")
        intake_path = exact_path(workspace, package / ".course/ledger/intake.json", "file")
        originals = json.loads(checked_bytes(intake_path, basis["intake_sha256"], 4_000_000))["sources"]
        if (digest([(part["file"], part["bytes"], part["sha256"]) for part in originals]) != row["source_sha256"]
                or digest(sorted((part["bytes"], part["sha256"]) for part in originals)) != row.get("content_sha256")):
            raise ValueError("已退场项目的原件或内容版次已变化")
        _, reference = read_record(workspace, DELIVERIES, Path(request_ref["path"]).stem + "-rank-1", missing=True)
        if reference is None:
            continue
        proof = helper["validate_ranked_delivery"](workspace, request_ref, 1, reference)
        if proof.get("record_type") != "ranked_course_delivery":
            continue
        entry = exact_path(workspace, signature["entry"], "file")
        concrete = signed_reader_files(workspace, package, entry, signature)
        if not concrete.get("files"):
            raise ValueError("已退场项目的正式配套已变化")
        if verify_bytes:
            from hashlib import file_digest
            from os import fstat

            assets = [(Path(scope["retained_root"]) / part["name"], part["sha256"]) for part in scope["retained"]]
            assets.extend((entry.parent.parent / name, checksum) for name, checksum in scope["reader_assets"].items())
            verified = {}
            def stamp(info):
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink
            for location, checksum in assets:
                asset = exact_path(workspace, location, "file")
                before = stamp(asset.lstat())
                if before in verified:
                    if verified[before] != checksum:
                        raise ValueError("已退场项目的共用资产摘要冲突")
                    continue
                with asset.open("rb") as stream:
                    if (stamp(fstat(stream.fileno())) != before
                            or file_digest(stream, "sha256").hexdigest() != checksum
                            or stamp(fstat(stream.fileno())) != before or stamp(asset.lstat()) != before):
                        raise ValueError("已退场项目的正式资产已变化")
                verified[before] = checksum
        current_receipt, receipt_hash = read_bound(path, 1_000_000)
        if current_receipt != receipt:
            raise ValueError("清理回执在终态核对期间已变化")
        matches.append({**round_state("finished", outcome="complete_textbook"),
                        "local_retirement_ref": {"path": path.relative_to(workspace).as_posix(),
                                                 "sha256": receipt_hash},
                        "retirement_scope_sha256": scope["scope_sha256"]})
    if len(matches) > 1:
        raise ValueError("已退场项目有多份当前清理结果，须对账")
    return matches[0] if matches else None


def project_round(workspace, request, request_ref, member, *, verify_bytes=False):
    if not member["received"]:
        return round_state("waiting_transport", "transport_incomplete")
    helper = delivery_helper(workspace)
    candidate = helper["ranked_round_candidate"](workspace, request_ref, 1)
    if not candidate:
        return round_state("waiting_review")
    _, intake_ref, _, item, intake, _, row, manifest = candidate
    if retired := retired_project_round(workspace, request_ref, candidate, helper, verify_bytes=verify_bytes):
        return retired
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
