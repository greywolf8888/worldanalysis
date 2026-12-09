"""Continue one unchanged group member at a newly verified private destination."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from datetime import datetime, timezone

from cloud_destination_readback import check_prefix, read_candidate, registered_session, validate_new_cloud_destination
from confirm_gate import fresh, stamp
from transfer_requests import (
    ACTIONS, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, DECISIONS, DIRECT_USER_MESSAGE_ID, DISPATCHES,
    RECEIPTS, REQUESTS, TASKS, base_record, batch_control_status, change_batch_control, current_scope,
    digest, local_desktop_job, protocol_path, publish_record,
    ranked_task_id, read_record, request_status, require, scope_dispatch,
)


def continuation_id(group_id):
    return group_id + "-destination-continuation"


def user_authorization(request, user_message, confirmed_at):
    observed = stamp(confirmed_at)
    original = stamp(request.get("observed_at"))
    require(isinstance(user_message, str) and re.fullmatch(DIRECT_USER_MESSAGE_ID, user_message)
            and original and observed and original <= observed <= datetime.now(timezone.utc),
            "改用新接收目录需要此项目当次明确的用户确认。")
    return observed


def positive_target(workspace, destination, task_id, session):
    target = validate_new_cloud_destination(destination)
    require(isinstance(session, str) and isinstance(task_id, str)
            and re.fullmatch(re.escape(check_prefix(target)) + r"[a-f0-9]{32}", task_id),
            "新接收目录缺少专用 DSH 的同一目标核对。")
    proof = read_candidate(workspace, target, task_id, session)
    require(proof.get("state") == "verified" and stamp(proof.get("observed_at")),
            "请先由专用 DSH 核实当前账号中实际存在的新接收目录。")
    _, receipt_ref = read_record(workspace, RECEIPTS, task_id)
    return proof, receipt_ref


def checked_old_scope(workspace, request, request_ref):
    request_id = request["record_id"]
    report = request_status(workspace, request_id)
    require(report["state"] in ("scope_needs_followup", "scope_response_expired", "scope_response_received"),
            "原申请尚未结束只读核对，或已进入正式办理。")
    scope_id, scope, scope_ref = current_scope(workspace, request_id, request_ref)
    receipt_ref, share_digest = verified_old_readback(workspace, request, request_ref, scope_id, scope, scope_ref)
    return report, scope_ref, receipt_ref, share_digest


def verified_old_readback(workspace, request, request_ref, scope_id, scope, scope_ref):
    receipt, receipt_ref = read_record(workspace, RECEIPTS, scope_id)
    proof = (receipt.get("result") or {}).get("dedicated_transfer_readback") or {}
    entries = proof.get("item_results")
    item = request["items"][0]
    identity = ("item_rank", "site_id", "article_id", "article_revision", "resource_version_id")
    require(scope.get("execution_allowed") is False and scope["inputs"].get("transfer_request_ref") == request_ref
            and scope["inputs"].get("item_rank") == 1 and scope["inputs"].get("acquisition_scope") == "project_folder"
            and scope_dispatch(workspace, scope_id, scope_ref) == ("notification_accepted", receipt.get("session_id"))
            and receipt.get("task_id") == scope_id and receipt.get("task_sha256") == scope_ref["sha256"]
            and receipt.get("producer") == "dsh" and receipt.get("record_type") == "dsh_receipt"
            and receipt.get("execution_allowed") is False and receipt.get("state") in ("needs_followup", "ready_for_review")
            and proof.get("transfer_request_ref") == request_ref and proof.get("target") == request["receive_target"]
            and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
            and proof.get("evidence_class") == "normal_dsh_browser_readback"
            and isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict)
            and all(entries[0].get(key) == item[key] for key in identity)
            and entries[0].get("project_folder_visible") is True
            and type(entries[0].get("root_count")) is int and entries[0]["root_count"] == 1
            and isinstance(entries[0].get("source_root_id"), str) and entries[0]["source_root_id"]
            and isinstance(entries[0].get("canonical_share_sha256"), str)
            and re.fullmatch(r"[a-f0-9]{64}", entries[0]["canonical_share_sha256"]),
            "原申请缺少已结束的同版母文件夹核对及零转存证据。")
    return receipt_ref, entries[0]["canonical_share_sha256"]


def require_no_old_formal_records(workspace, request):
    request_id = request["record_id"]
    locations = ((TASKS, ".json"), (DECISIONS, "-approved.json"), (DECISIONS, "-frozen.json"),
                 (RECEIPTS, ".json"), ("_exchange/dsh/plans/", ".json"),
                 ("_exchange/codex/ranked-deliveries/", "-rank-1.json"))
    for formal_id in (request_id, ranked_task_id(request_id, 1)):
        require(not any(protocol_path(workspace, directory, formal_id, suffix=suffix).exists()
                        for directory, suffix in locations)
                and not any(protocol_path(workspace, DISPATCHES, formal_id).parent.glob(formal_id + ".*"))
                and not any(protocol_path(workspace, RECEIPTS, formal_id).parent.glob(formal_id + "-native*-run.json")),
                "原项目已有正式尝试或结果，请沿已有流水核对。")


def require_no_formal_attempt(workspace, request, share_digest):
    require_no_old_formal_records(workspace, request)
    intake = protocol_path(workspace, "_exchange/codex/intake/", request["items"][0]["queue_item_id"])
    require(not intake.exists(), "原项目已有本机收件记录，请沿已有结果核对。")
    branch = str(Path(__file__).resolve().parent.parent)
    if branch not in sys.path:
        sys.path.insert(0, branch)
    from lib.journal import Journal

    article_id = request["items"][0]["article_id"]
    journal = Journal(workspace / "_ingest/wangzjk-to-pan/state")
    require(journal.path.is_file() and not journal.lock_path.exists(), "网盘流水暂不能核对，请保留原申请。")
    require(not any(article_id in {str(article) for article in operation.get("article_ids", ())}
                    or sha256(str(operation.get("share_url", "")).encode()).hexdigest() == share_digest
                    for operation in journal.operations()), "原项目已有网盘流水，请沿已有流水对账。")


def replacement_request(original, original_ref, group_ref, record):
    replacement_id = "transfer-" + digest([group_ref, original_ref, record["scope_receipt_ref"],
                                            record["destination_receipt_ref"], record["destination"],
                                            record["user_message_reference"]])[:40]
    return {**original, "record_id": replacement_id, "receive_target": record["destination"],
            "observed_at": record["observed_at"], "replaces_request_ref": original_ref}


def effective_members(workspace, group):
    from grouped_acquisition import GROUPS

    members = list(zip(group["requests"], group["request_refs"], strict=True))
    group_id = group["record_id"]
    record, _ = read_record(workspace, ACTIONS, continuation_id(group_id), missing=True)
    if record is None:
        return members
    require(len(members) == 1, "接收目录变更仅支持原单项目取得组。")
    original, original_ref = members[0]
    _, group_ref = read_record(workspace, GROUPS, group_id)
    destination = record["destination"]
    readback_id = Path(record["destination_receipt_ref"]["path"]).stem
    user_at = user_authorization(original, record["user_message_reference"], record["confirmed_at"])
    proof, proof_ref = positive_target(workspace, destination, readback_id, record["desktop_session_id"])
    scope, scope_ref = read_record(workspace, TASKS, Path(record["old_scope_ref"]["path"]).stem)
    previous, previous_ref = read_record(workspace, RECEIPTS, scope["task_id"])
    previous_proof = (previous.get("result") or {}).get("dedicated_transfer_readback") or {}
    require(record.get("record_type") == "group_destination_continuation" and record.get("schema_version") == 1
            and record.get("record_id") == continuation_id(group_id) and record.get("producer") == "codex-control"
            and record.get("state") == "confirmed" and record.get("execution_allowed") is False
            and record.get("confirmation_actor") == "user" and record.get("group_ref") == group_ref
            and record.get("original_request_ref") == original_ref and destination != original["receive_target"]
            and scope_ref == record["old_scope_ref"] and scope["inputs"].get("transfer_request_ref") == original_ref
            and previous_ref == record["scope_receipt_ref"] and previous.get("task_sha256") == scope_ref["sha256"]
            and scope.get("execution_allowed") is False and previous.get("execution_allowed") is False
            and scope_dispatch(workspace, scope["task_id"], scope_ref) == ("notification_accepted", previous.get("session_id"))
            and previous_proof.get("transfer_request_ref") == original_ref
            and type(previous_proof.get("cloud_submissions")) is int and previous_proof["cloud_submissions"] == 0
            and proof_ref == record["destination_receipt_ref"]
            and record["observed_at"] == max(user_at, stamp(proof["observed_at"])).isoformat()
            and batch_control_status(workspace, original["record_id"])["paused"],
            "原取得组的接收目录变更凭据已变化。")
    replacement = replacement_request(original, original_ref, group_ref, record)
    installed, installed_ref = read_record(workspace, REQUESTS, replacement["record_id"])
    require(installed == replacement and installed_ref == record.get("replacement_request_ref"),
            "新接收目录对应的同版申请已变化。")
    return [(installed, installed_ref)]


def capacity_continuation_ref(workspace, group, request, request_ref):
    """Check the exact replacement of a previously authorized website member."""
    record, continuation_ref = read_record(workspace, ACTIONS, continuation_id(group["record_id"]), missing=True)
    if record is None or record.get("replacement_request_ref") != request_ref:
        return None
    require(effective_members(workspace, group) == [(request, request_ref)], "换目录的容量规则须绑定实际接续申请。")
    original, original_ref = group["requests"][0], group["request_refs"][0]
    scope_id, scope, scope_ref = current_scope(workspace, original["record_id"], original_ref)
    receipt_ref, _ = verified_old_readback(workspace, original, original_ref, scope_id, scope, scope_ref)
    require(scope_ref == record["old_scope_ref"] and receipt_ref == record["scope_receipt_ref"],
            "换目录的原范围证据已经变化。")
    # Later attempts and intake of the replacement share the same project identity.
    # Only the exact old request may be checked here; the shared journal is checked at cutover.
    require_no_old_formal_records(workspace, original)
    return continuation_ref


def continue_destination(workspace, group_id, request_id, destination, readback_id, user_message, confirmed_at):
    from grouped_acquisition import bound_group, ensure_members

    with local_desktop_job(workspace):
        group, group_ref = bound_group(workspace, group_id)
        require(len(group["requests"]) == 1 and group["requests"][0]["record_id"] == request_id,
                "只可为原单项目申请更换收件目录。")
        original, original_ref = group["requests"][0], group["request_refs"][0]
        require(destination != original["receive_target"], "新接收目录与原目录相同，请继续原申请。")
        existing, _ = read_record(workspace, ACTIONS, continuation_id(group_id), missing=True)
        if existing:
            require(existing.get("destination") == destination and existing.get("user_message_reference") == user_message
                    and existing.get("confirmed_at") == confirmed_at
                    and Path(existing["destination_receipt_ref"]["path"]).stem == readback_id,
                    "原组已更换接收目录，请从现有申请继续。")
            ensure_members(workspace, group, group_ref)
            replacement, _ = effective_members(workspace, group)[0]
            return replacement
        at = user_authorization(original, user_message, confirmed_at)
        session = registered_session(workspace)
        proof, proof_ref = positive_target(workspace, destination, readback_id, session)
        require(fresh(proof, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, datetime.now(timezone.utc)), "请重新核对当前新目录。")
        report, scope_ref, scope_receipt, share_digest = checked_old_scope(workspace, original, original_ref)
        require_no_formal_attempt(workspace, original, share_digest)
        status = batch_control_status(workspace, request_id, report=report)
        if not status["paused"]:
            change_batch_control(workspace, request_id, "pause", status["expected"], report)
        record = {**base_record("group_destination_continuation", continuation_id(group_id), "confirmed",
                                max(at, stamp(proof["observed_at"])).isoformat()),
                  "group_ref": group_ref, "original_request_ref": original_ref, "old_scope_ref": scope_ref,
                  "scope_receipt_ref": scope_receipt, "destination_receipt_ref": proof_ref, "destination": destination,
                  "desktop_session_id": session, "confirmation_actor": "user", "user_message_reference": user_message,
                  "confirmed_at": confirmed_at}
        replacement = replacement_request(original, original_ref, group_ref, record)
        record["replacement_request_ref"] = publish_record(workspace, REQUESTS, replacement["record_id"], replacement)
        publish_record(workspace, ACTIONS, continuation_id(group_id), record)
        ensure_members(workspace, group, group_ref)
        return effective_members(workspace, group)[0][0]


def main(argv=None):
    from workspace_paths import BASE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group_id")
    parser.add_argument("request_id")
    parser.add_argument("--destination", required=True)
    parser.add_argument("--readback-task", required=True)
    parser.add_argument("--user-message-ref", required=True)
    parser.add_argument("--confirmed-at", required=True)
    args = parser.parse_args(argv)
    try:
        result = continue_destination(BASE, args.group_id, args.request_id, args.destination, args.readback_task,
                                      args.user_message_ref, args.confirmed_at)
        print(json.dumps({"group_id": args.group_id, "request_id": result["record_id"],
                          "scope_id": result["record_id"] + "-scope", "destination": result["receive_target"]}, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
