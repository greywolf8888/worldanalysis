"""Persistent browser requests and the separate local operator confirmation."""

from argparse import ArgumentParser
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from runpy import run_path
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile

from catalog_model import compact, digest, now
from confirm_gate import fresh, ordered_items_sha256, stamp
from v4_exchange import OPAQUE, selection_sha256


REQUESTS = "_exchange/control/transfer-requests/"
TASKS = "_exchange/control/tasks/"
DECISIONS = "_exchange/control/decisions/"
RECEIPTS = "_exchange/dsh/receipts/"
RANGES = "_exchange/dsh/catalog/"
ACTIONS = "_exchange/control/transfer-actions/"
DISPATCHES = ".runtime/v4-dsh-control-dispatches/"
DESKTOP_ACTIONS = {"readback": "await_dsh_scope", "approve": "scope_response_received",
                   "dispatch": "authorized_for_dsh", "continue_readback": "scope_can_continue",
                   "project_folder_readback": "scope_project_folder_available",
                   "project_folder_approve": "scope_project_folder_reviewable",
                   "project_folder_dispatch": "project_folder_authorized", "reconcile_readback": "scope_reconcile_available"}
READBACK_ACTIONS = ("readback", "continue_readback", "project_folder_readback", "reconcile_readback")
ORDER_MODES = ("ready_ordered", "strict")
REQUEST_ID = re.compile(r"transfer-[a-f0-9]{40}\Z")
ACQUISITION_GROUP_ID = re.compile(r"acquisition-group-[a-f0-9]{40}\Z")
SCOPE_ID = re.compile(r"transfer-[a-f0-9]{40}-scope(?:-[a-f0-9]{24})?\Z")
DIRECT_USER_MESSAGE_ID = r"msg_[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
MAX_BATCH = 4
MAX_LOCAL_INTAKE_BYTES = 8_388_608
# The signed scope records selection identity. Live target, quota and challenges
# are checked again by DSH before a claim or save, with their own shorter windows.
CURRENT_ACCOUNT_SCOPE_MAX_SECONDS = 900
CAPACITY_WARNING_BYTES = 100_000_000_000
IDENTITY = ("resource_version_id", "site_id", "article_id", "article_revision")
SOURCE_FIELDS = ("site_id", "article_id", "article_revision", "source_id", "source_revision")


def desktop_paused(holds, action):
    # The recorded Baidu write pause still permits normal authorized readback.
    return any(hold != "platform:baidu" or action not in READBACK_ACTIONS for hold in holds or ())


def desktop_step(report):
    flags = ("scope_reconcile_available", "scope_project_folder_reviewable", "scope_project_folder_available", "scope_can_continue")
    state = next((flag for flag in flags if report.get(flag)), report["state"])
    return next((action for action, expected in DESKTOP_ACTIONS.items() if expected == state), None)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def payload(record):
    return compact(record) + b"\n"


def reference(relative, raw):
    return {"path": relative, "sha256": sha256(raw).hexdigest()}


def protocol_path(workspace, prefix, record_id, *, suffix=".json"):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", record_id or "") is not None,
            "记录名称无效。")
    require(not re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", record_id, re.I), "记录名称无效。")
    root = Path(workspace).resolve(strict=True)
    for name in Path(prefix).parts:
        root /= name
        require(not root.is_symlink() and not getattr(root, "is_junction", lambda: False)(), "交接目录不能使用链接。")
    path = root / (record_id + suffix)
    require(not path.is_symlink() and not getattr(path, "is_junction", lambda: False)() and path.resolve() == path,
            "交接记录位置不正确。")
    return path


def read_record(workspace, prefix, record_id, *, missing=False, suffix=".json", max_bytes=65_536):
    relative = prefix + record_id + suffix
    path = protocol_path(workspace, prefix, record_id, suffix=suffix)
    if missing and not path.exists():
        return None, None
    require(path.is_file(), "所需交接回执还未到。")
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    require(len(raw) <= max_bytes, "交接记录超过大小限制。")
    record = json.loads(raw)
    require(type(record) is dict, "交接记录格式不正确。")
    return record, reference(relative, raw)


def publish_record(workspace, prefix, record_id, record):
    """Install a complete record in one operation, leaving any earlier bytes intact."""
    path = protocol_path(workspace, prefix, record_id)
    raw = payload(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    protocol_path(workspace, prefix, record_id)
    with NamedTemporaryFile(dir=path.parent, prefix=".transfer-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.link(temporary, path)
        except FileExistsError:
            previous, found = read_record(workspace, prefix, record_id)
            require(previous == record and found == reference(prefix + path.name, raw),
                    "记录已有不同版本，请先核对已有交接。")
        finally:
            temporary.unlink(missing_ok=True)
    return reference(prefix + path.name, raw)


def base_record(record_type, identifier, state, stamp, *, allowed=False):
    return {"schema_version": 1, "record_type": record_type, "producer": "codex-control",
            "record_id": identifier, "state": state, "observed_at": stamp, "revision": 1,
            "execution_allowed": allowed}


def task_record(task_id, stamp, inputs, *, session=None, authorization=None):
    return {
        **base_record("control_task", task_id, "ready", stamp, allowed=authorization is not None),
        "plan_version": "V4", "task_id": task_id, "target_role": "dedicated_dsh",
        "receipt_path": f"{RECEIPTS}{task_id}.json",
        **({"target_session_id": session} if session else {}),
        "authorization_ref": authorization, "inputs": inputs,
    }


def saved_request(workspace, draft_revision, order_mode, ids, *, transport_first=None, acquisition_group_id=None):
    directory = protocol_path(workspace, REQUESTS, "unused").parent
    matches = []
    for path in sorted(directory.glob("transfer-*.json"), key=lambda item: item.name):
        if not REQUEST_ID.fullmatch(path.stem):
            continue
        row, _ = read_record(workspace, REQUESTS, path.stem)
        if (row.get("record_id") == path.stem and row.get("record_type") == "transfer_request"
                and "replaces_request_ref" not in row
                and row.get("acquisition_group_id") == acquisition_group_id
                and row.get("draft_revision") == draft_revision
                and (order_mode is None or row.get("order_mode") == order_mode)
                and (transport_first is None or (row.get("transport_first") is True) == transport_first)
                and [item.get("resource_version_id") for item in row["items"]] == ids):
            if order_mode is not None:
                return path.stem
            matches.append(path.stem)
    if len(matches) == 1:
        return matches[0]


def scope_dispatch(workspace, scope_id, scope_ref):
    attempt, _ = read_record(workspace, DISPATCHES, scope_id, missing=True, suffix=".attempt.json")
    accepted, _ = read_record(workspace, DISPATCHES, scope_id, missing=True, suffix=".accepted.json")
    if attempt is None and accepted is None:
        return "awaiting_notification", None
    if (not attempt or not scope_ref or attempt.get("taskId") != scope_id
            or attempt.get("kind") != "dedicated_transfer_readback" or attempt.get("sha256") != scope_ref["sha256"]
            or not isinstance(attempt.get("sessionId"), str) or not attempt["sessionId"]):
        return "reconcile_required", None
    session = attempt["sessionId"]
    if (accepted and accepted.get("accepted") is True and accepted.get("taskId") == scope_id
            and accepted.get("sha256") == scope_ref["sha256"] and accepted.get("sessionId") == session):
        return "notification_accepted", session
    return "reconcile_required", session


def readback_reconciled(workspace, scope_id, scope_ref, session):
    mark = protocol_path(workspace, DISPATCHES, scope_id, suffix=".receipt-reconciled.json")
    if not session or not mark.is_file():
        return False
    helper = workspace / "_tools/dsh_readback_reconcile.py"
    return bool(helper.is_file() and run_path(str(helper))["reconciled_session"](workspace, scope_id, scope_ref) == session)


def scope_successor_id(request_id, request_ref, task_ref, receipt_ref):
    return request_id + "-scope-" + digest([request_ref, task_ref, receipt_ref])[:24]


def ranked_task_id(request_id, rank):
    return "transfer-" + digest(["ranked-transfer", request_id, rank])[:40]


def source_preflight_task_id(request_id, rank):
    return request_id + "-scope-" + digest(["source-preflight-only", request_id, rank])[:24]


def validate_elastic_capacity(workspace, request_ref, policy_ref):
    request = _pinned_account_record(workspace, REQUESTS, request_ref)
    request_id = request.get("record_id")
    require(isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id)
            and request_ref["path"] == REQUESTS + request_id + ".json"
            and request.get("record_type") == "transfer_request" and request.get("producer") == "codex-control"
            and request.get("transport_first") is True and request.get("execution_allowed") is False
            and request.get("order_mode") == "strict" and request.get("state") == "await_dsh_scope",
            "可变网盘预留仅适用原新批次。")
    record_id = request_id + "-elastic-capacity"
    policy, pinned = read_record(workspace, DECISIONS, record_id)
    require(policy_ref == pinned, "容量规则与原记录不符。")
    if policy.get("record_type") == "analysis_batch_elastic_cloud_capacity":
        from grouped_acquisition import validate_website_capacity_policy

        validate_website_capacity_policy(workspace, request, request_ref, policy)
        return policy
    expected = {"schema_version": 1, "record_type": "user_elastic_cloud_capacity", "producer": "codex-control",
                "record_id": record_id, "state": "confirmed", "execution_allowed": False, "confirmation_actor": "user",
                "confirmation_channel": "codex_direct_user_choice", "request_ref": request_ref,
                "warning_free_bytes": CAPACITY_WARNING_BYTES}
    selected_at = stamp(policy.get("confirmed_at"))
    request_at = stamp(request.get("observed_at"))
    user_ref = policy.get("user_message_reference")
    require(all(type(policy.get(k)) is type(v) and policy[k] == v for k, v in expected.items())
            and isinstance(user_ref, str) and re.fullmatch(rf"(?:call_[a-f0-9]{{16,64}}|{DIRECT_USER_MESSAGE_ID})", user_ref)
            and request_at and selected_at and request_at <= selected_at <= datetime.now(timezone.utc),
            "可变网盘预留未绑定原批次的用户决定。")
    return policy


def elastic_capacity_observation(fact, budget, *, clock=None):
    if not isinstance(fact, dict) or (budget is not None and (type(budget) is not int or budget <= 0)):
        return False
    remaining = fact.get("remaining_bytes")
    return (fact.get("allow") is True and fact.get("account_matches") is True
            and fact.get("capacity_region_confirmed") is True and fact.get("evidence_class") == "normal_ui_dom"
            and fact.get("source_url") == "https://pan.baidu.com/disk/main"
            and fact.get("minimum_free_bytes") == CAPACITY_WARNING_BYTES
            and type(remaining) is int and 0 < remaining < 2**53
            and (budget is None or budget <= remaining)
            and fresh(fact, 30, clock or datetime.now(timezone.utc)))


def no_target_name_collision(occupancy, target, *, elastic=False):
    if not isinstance(occupancy, dict) or not all(occupancy.get(key) is True for key in (
        "direct_layer_only", "complete", "terminal_proven",
    )):
        return False
    same_name = occupancy.get("same_name_occupancy")
    if same_name is False:
        return True
    if not elastic:
        return False
    if type(same_name) is int:
        return same_name == 0
    coverage = occupancy.get("coverage")
    match_count = occupancy.get("exact_name_match_count")
    return (same_name == "none" and type(match_count) is int and match_count == 0
            and isinstance(coverage, dict) and coverage.get("kind") == "normal_ui_list_pagination"
            and coverage.get("directory") == target and coverage.get("all_types") is True
            and coverage.get("returned_count") == 0 and coverage.get("terminal") == "short_page"
            and coverage.get("http_status") == 200 and coverage.get("errno") == 0)


def source_preflight_inputs(request, request_ref, rank):
    items = request.get("items")
    require(request.get("record_type") == "transfer_request" and request.get("producer") == "codex-control"
            and request.get("state") == "await_dsh_scope" and request.get("execution_allowed") is False
            and request.get("transport_first") is True and request.get("order_mode") == "strict"
            and request_ref.get("path") == REQUESTS + str(request.get("record_id")) + ".json"
            and isinstance(items, list) and type(rank) is int and 2 <= rank <= len(items) <= MAX_BATCH
            and items[rank - 1].get("item_rank") == rank and items[rank - 1].get("site_id") == "wangzjk.com",
            "仅可提前只读核对同一新批次的后续站点资料。")
    return {"kind": "dedicated_transfer_readback", "transfer_request_ref": request_ref, "item_rank": rank,
            "source_preflight_only": True}


def valid_source_preflight(task, request, request_ref, task_id, rank):
    try:
        inputs = source_preflight_inputs(request, request_ref, rank)
        observed = task.get("observed_at")
        return (task_id == source_preflight_task_id(request["record_id"], rank)
                and stamp(observed) is not None and task == task_record(task_id, observed, inputs))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def source_preflight_status(workspace, request_id, rank):
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    source_preflight_inputs(request, request_ref, rank)
    item = request["items"][rank - 1]
    task_id = source_preflight_task_id(request_id, rank)
    task, task_ref = read_record(workspace, TASKS, task_id, missing=True)
    result = {"task_id": task_id, "item_rank": rank, "state": "not_prepared", "execution_allowed": False}
    state, session = scope_dispatch(workspace, task_id, task_ref)
    receipt, _ = read_record(workspace, RECEIPTS, task_id, missing=True)
    if task is None:
        if state != "awaiting_notification" or receipt is not None:
            result["state"] = "reconcile_required"
        return result
    require(valid_source_preflight(task, request, request_ref, task_id, rank), "已有的提前核对任务需要核对。")
    if receipt:
        proof = (receipt.get("result") or {}).get("dedicated_transfer_readback") or {}
        rows = proof.get("item_results")
        attempt, _ = read_record(workspace, DISPATCHES, task_id, missing=True, suffix=".attempt.json")
        attempted_at = stamp((attempt or {}).get("at"))
        observed_at = stamp(proof.get("observed_at"))
        admitted = (state == "notification_accepted" or (
            state == "reconcile_required" and readback_reconciled(workspace, task_id, task_ref, session)))
        verified = (admitted and receipt.get("task_id") == task_id and receipt.get("task_sha256") == task_ref["sha256"]
                    and receipt.get("producer") == "dsh" and receipt.get("record_type") == "dsh_receipt"
                    and receipt.get("plan_version") == "V4" and type(receipt.get("schema_version")) is int
                    and receipt["schema_version"] == 1 and receipt.get("session_id") == session
                    and receipt.get("execution_allowed") is False and receipt.get("state") == "needs_followup"
                    and receipt.get("demo") is not True and isinstance(receipt.get("cwd"), str)
                    and (receipt["cwd"] == "." or Path(receipt["cwd"]) == workspace)
                    and proof.get("transfer_request_ref") == request_ref and proof.get("source_preflight_only") is True
                    and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
                    and all(type(proof.get(key, 0)) is int and proof.get(key, 0) == 0
                            for key in ("transfers", "downloads", "cloud_writes"))
                    and proof.get("cloud_children_accessed") is False and proof.get("range_manifests") == []
                    and attempted_at is not None and observed_at is not None
                    and attempted_at <= observed_at <= datetime.now(timezone.utc)
                    and isinstance(rows, list) and len(rows) == 1
                    and isinstance(rows[0], dict) and all(rows[0].get(key) == item[key] for key in
                        ("item_rank", "article_id", "resource_version_id")))
        state = "probe_complete" if verified else "reconcile_required"
        if verified:
            result["project_folder_visible"] = rows[0].get("project_folder_visible")
    return {**result, "state": state}


def dispatch_source_preflight(workspace, request_id, rank, dsh):
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    inputs = source_preflight_inputs(request, request_ref, rank)
    existing = source_preflight_status(workspace, request_id, rank)
    if existing["state"] not in ("not_prepared", "awaiting_notification"):
        return existing
    active = request_status(workspace, request_id)
    require(active["state"] != "projects_delivered" and rank > active.get("active_item_rank", 1)
            and not batch_control_status(workspace, request_id)["paused"], "只可提前核对原批次尚未到达的项目。")
    for other_rank in range(2, len(request["items"]) + 1):
        if other_rank != rank:
            other = source_preflight_status(workspace, request_id, other_rank)
            require(other["state"] not in ("notification_accepted", "reconcile_required"), "上一项提前核对尚未完成对账。")
    status = dsh.cutover_inspect()
    require(status["legacy_queue"] == "paused" and not desktop_paused(status["hold_scopes"], "readback")
            and not status["coordinator_held"] and not status["dispatch_unsettled"]
            and status["desktop"]["session"]["read_only_ready"], "平台或专用 DSH 当前尚未就绪。")
    task_id = existing["task_id"]
    if existing["state"] == "not_prepared":
        publish_record(workspace, TASKS, task_id, task_record(task_id, now(), inputs))
    dsh.notify_readback(task_id)
    return source_preflight_status(workspace, request_id, rank)


def delivery_helper(workspace):
    return run_path(str(workspace / ".runtime/course-production-worktree/_tools/course_production/handoff_order.py"))


def verified_previous_delivery(workspace, request_ref, rank, receipt_ref):
    if rank == 1:
        return receipt_ref is None
    return bool(receipt_ref and delivery_helper(workspace)["validate_ranked_delivery"](workspace, request_ref, rank - 1, receipt_ref))


def previous_step_key(request):
    return "previous_intake_ref" if request.get("transport_first") is True else "previous_delivery_ref"


def verified_previous_step(workspace, request, request_ref, rank, inputs):
    key = previous_step_key(request)
    prior = inputs.get(key)
    other = "previous_delivery_ref" if key == "previous_intake_ref" else "previous_intake_ref"
    if other in inputs:
        return False
    if rank == 1 or key == "previous_delivery_ref":
        return verified_previous_delivery(workspace, request_ref, rank, prior)
    return bool(prior and delivery_helper(workspace)["validate_ranked_intake"](
        workspace, request_ref, rank - 1, prior, verify_bytes=False))


def _pinned_account_record(workspace, prefix, reference):
    require(isinstance(reference, dict) and isinstance(reference.get('path'), str),
            '前项实收或账号复核的凭据不完整。')
    record, actual = read_record(workspace, prefix, Path(reference['path']).stem)
    require(reference == actual, '前项实收或账号复核的凭据已经变化。')
    return record


def ranked_account_rebind(workspace, request, request_ref, selection_ref, selected, browser_binding, session, readback_ref):
    """Rebind the same account after a browser replacement using the prior private result."""
    from confirm_gate import valid_browser_binding

    require(valid_browser_binding(browser_binding) and isinstance(readback_ref, dict)
            and isinstance(readback_ref.get('path'), str), '原账号或当前浏览器未核对。')
    scope_id = Path(readback_ref['path']).stem
    require(SCOPE_ID.fullmatch(scope_id), '当前账号复核须属于原申请的范围任务。')
    _, task, scope_ref = current_scope(workspace, request['record_id'], request_ref, stop_at_scope_id=scope_id)
    inputs = (task or {}).get('inputs') or {}
    rank = inputs.get('item_rank')
    prior_key = previous_step_key(request)
    prior = inputs.get(prior_key)
    require(type(rank) is int and 2 <= rank <= len(request['items']) and inputs.get('acquisition_scope') == 'project_folder'
            and inputs.get('current_account_ref') == selection_ref and inputs.get('transfer_request_ref') == request_ref
            and isinstance(prior, dict) and scope_dispatch(workspace, scope_id, scope_ref) == ('notification_accepted', session),
            '当前账号复核须绑定原申请、下一顺位及已接收的专用 DSH。')
    receipt = _pinned_account_record(workspace, RECEIPTS, readback_ref)
    proof = (receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
    live = proof.get('account_rebind')
    require(isinstance(live, dict) and receipt.get('record_type') == 'dsh_receipt' and receipt.get('producer') == 'dsh'
            and receipt.get('session_id') == session and receipt.get('task_id') == scope_id
            and receipt.get('task_sha256') == scope_ref['sha256'] and receipt.get('execution_allowed') is False
            and proof.get('browser_binding') == browser_binding and proof.get('current_account_ref') == selection_ref
            and proof.get('transfer_request_ref') == request_ref and proof.get('acquisition_scope') == 'project_folder'
            and proof.get('account_logged_in') is True and proof.get('account_matches') is True
            and proof.get('target_readback_verified') is True and proof.get('target') == request['receive_target']
            and proof.get('current_official_challenge_visible') is False
            and type(proof.get('cloud_submissions')) is int and proof['cloud_submissions'] == 0
            and live.get('evidence_class') == 'normal_official_private_target_readback'
            and live.get('original_browser_session') == selected['browser_session']
            and live.get(prior_key) == prior and live.get('direct_parent_only') is True
            and live.get('same_official_account_context') is True
            and live.get('target') == request['receive_target'], '新浏览器没有同一已授权网盘账号的实际回证。')

    helper = delivery_helper(workspace)
    if prior_key == 'previous_delivery_ref':
        delivery = helper['validate_ranked_delivery'](workspace, request_ref, rank - 1, prior)
    else:
        delivery = helper['validate_ranked_intake'](workspace, request_ref, rank - 1, prior, verify_bytes=False)
    intake = _pinned_account_record(workspace, '_exchange/codex/intake/', delivery['intake_ref'])
    auth_ref = intake.get('download_authorization_ref')
    download = _pinned_account_record(workspace, '_exchange/dsh/download-receipts/', intake.get('download_receipt_ref'))
    authorization = _pinned_account_record(workspace, '_exchange/control/download-authorizations/', auth_ref)
    downloaded = download.get('client_transfer') or {}
    old_scope = authorization.get('download_readback_scope') or {}
    target_id = old_scope.get('target_root_id')
    previous_version = request['items'][rank - 2].get('resource_version_id')
    require(intake.get('download_complete') is True and authorization.get('record_type') == 'user_confirmation'
            and authorization.get('producer') == 'codex-control' and authorization.get('confirmation_actor') == 'user'
            and authorization.get('execution_allowed') is True and authorization.get('client_account_ref') == selection_ref
            and authorization.get('acquisition_scope') == 'project_folder'
            and isinstance(delivery.get('plan_ref'), dict) and authorization.get('transfer_plan_ref') == delivery['plan_ref']
            and isinstance(previous_version, str) and previous_version == intake.get('resource_version_id') == old_scope.get('resource_version_id')
            and isinstance(authorization.get('transfer_task_ref'), dict) and old_scope.get('transfer_task_ref') == authorization['transfer_task_ref']
            and old_scope.get('target') == request['receive_target'] and old_scope.get('client_account_ref') == selection_ref
            and download.get('record_type') == 'dsh_download_receipt' and download.get('producer') == 'dsh'
            and download.get('authorization_ref') == auth_ref and download.get('session_id') == session
            and download.get('task_id') == authorization.get('authorized_task_id')
            and download.get('provider') == authorization.get('download_provider') == 'baidu_windows_client'
            and downloaded.get('state') == 'complete' and downloaded.get('all_children_completed') is True
            and downloaded.get('account_ref') == selection_ref and isinstance(target_id, str) and target_id.isdigit()
            and downloaded.get('target_root_id') == live.get('verified_previous_target_root_id') == target_id,
            '当前官网父目录没有读回前一项已交付的同一私有母文件夹。')
    return {'browserSession': browser_binding['browserSession'], 'accountTab': browser_binding['accountTab'],
            'target': request['receive_target'], 'selectionRef': selection_ref, 'receiptRef': readback_ref}


def _official_account_scope(workspace, request, request_ref, receipt_ref, session):
    scope_id = Path(receipt_ref['path']).stem
    require(SCOPE_ID.fullmatch(scope_id), '账号读回不属于正式范围核对。')
    _, task, scope_ref = current_scope(workspace, request['record_id'], request_ref, stop_at_scope_id=scope_id)
    inputs = (task.get('inputs') or {})
    receipt = _pinned_account_record(workspace, RECEIPTS, receipt_ref)
    proof = (receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
    require(scope_dispatch(workspace, scope_id, scope_ref) == ('notification_accepted', session)
            and inputs.get('kind') == 'dedicated_transfer_readback' and inputs.get('transfer_request_ref') == request_ref
            and inputs.get('acquisition_scope') == 'project_folder' and task.get('record_type') == 'control_task'
            and task.get('producer') == 'codex-control' and task.get('plan_version') == 'V4'
            and task.get('authorization_ref') is None and task.get('execution_allowed') is False
            and receipt.get('authorization_ref') is None and receipt.get('execution_allowed') is False
            and receipt.get('record_type') == 'dsh_receipt' and receipt.get('producer') == 'dsh'
            and receipt.get('session_id') == session and receipt.get('task_id') == scope_id
            and receipt.get('task_sha256') == scope_ref['sha256']
            and proof.get('evidence_class') == 'normal_dsh_browser_readback'
            and proof.get('transfer_request_ref') == request_ref and proof.get('acquisition_scope') == 'project_folder'
            and proof.get('account_logged_in') is True and proof.get('target_readback_verified') is True
            and proof.get('current_official_challenge_visible') is False and proof.get('target') == request['receive_target']
            and type(proof.get('cloud_submissions')) is int and proof['cloud_submissions'] == 0
            and proof.get('cloud_subdirectories_entered_or_listed') is False and proof.get('legacy_queue_changed') is False,
            '缺少原专用 DSH 已接收的实际账号、目标和零操作只读回证。')
    return inputs, scope_ref, proof


def _settled_account_private_root(workspace, prior, selection_ref, session, live):
    tools = str(workspace / "_tools")
    if tools not in sys.path:
        sys.path.append(tools)
    from dsh_download_authorize import settled_transfer
    import dsh_dedicated as dsh

    delivery_ref = live['previous_delivery_ref']
    delivery = _pinned_account_record(workspace, '_exchange/codex/ranked-deliveries/', delivery_ref)
    intake = _pinned_account_record(workspace, '_exchange/codex/intake/', delivery['intake_ref'])
    auth_ref, receipt_ref = live['previous_download_authorization_ref'], live['previous_download_receipt_ref']
    authorization = _pinned_account_record(workspace, '_exchange/control/download-authorizations/', auth_ref)
    receipt = _pinned_account_record(workspace, '_exchange/dsh/download-receipts/', receipt_ref)
    downloaded, old_scope = receipt.get('client_transfer') or {}, authorization.get('download_readback_scope') or {}
    root = old_scope.get('target_root_id')
    require(delivery.get('record_type') == 'ranked_course_delivery' and delivery.get('producer') == 'codex-course'
            and delivery.get('request_ref') == prior['ref'] and delivery.get('item_rank') == 1
            and intake.get('download_complete') is True and intake.get('download_authorization_ref') == auth_ref
            and intake.get('download_receipt_ref') == receipt_ref
            and authorization.get('record_type') == 'user_confirmation' and authorization.get('producer') == 'codex-control'
            and authorization.get('confirmation_actor') == 'user' and authorization.get('execution_allowed') is True
            and authorization.get('client_account_ref') == old_scope.get('client_account_ref') == selection_ref
            and authorization.get('acquisition_scope') == 'project_folder' and authorization.get('item_rank') == 1
            and authorization.get('transfer_plan_ref') == delivery.get('plan_ref')
            and intake.get('resource_version_id') == old_scope.get('resource_version_id') == prior['item']['resource_version_id']
            and prior['item']['article_id'] == live.get('prior_article_id') and old_scope.get('target') == prior['target']
            and receipt.get('record_type') == 'dsh_download_receipt' and receipt.get('producer') == 'dsh'
            and receipt.get('authorization_ref') == auth_ref and receipt.get('session_id') == session
            and receipt.get('task_id') == authorization.get('authorized_task_id')
            and receipt.get('provider') == authorization.get('download_provider') == 'baidu_windows_client'
            and downloaded.get('state') == 'complete' and downloaded.get('all_children_completed') is True
            and downloaded.get('account_ref') == selection_ref and isinstance(root, str) and root.isdigit()
            and downloaded.get('target_root_id') == live.get('verified_previous_target_root_id') == root,
            '跨申请核对缺少已收到的同一账号同一私有母项记录。')
    task_ref = authorization['transfer_task_ref']
    task = _pinned_account_record(workspace, TASKS, task_ref)
    require(task_ref == old_scope.get('transfer_task_ref') and (task.get('inputs') or {}).get('transfer_request_ref') == prior['ref'],
            '前次正式已保存母项不属于所选账号的原申请。')
    _, item, scope, targets = settled_transfer(workspace, task_ref, task, delivery['plan_ref'], 1,
                                              authorization['operation_id'], dsh.transfer_policy())
    require(item['resource_version_id'] == prior['item']['resource_version_id'] and scope['destination'] == prior['target']
            and len(targets) == 1 and set(targets.values()) == {root}, '原已保存的私有母项未通过持久凭据复核。')
    return root


def _continuous_dsh_account(workspace, selected, selection_ref, request_ref, browser_binding, session, readback_ref):
    from confirm_gate import valid_browser_binding

    request_id = Path(request_ref['path']).stem
    request = _pinned_account_record(workspace, REQUESTS, request_ref)
    require(selected == {'schema_version': 1, 'record_type': 'dsh_account_continuity', 'producer': 'codex-control',
                         'record_id': request_id + '-current-account', 'execution_allowed': False, 'request_ref': request_ref,
                         'prior_request_ref': selected.get('prior_request_ref'), 'prior_account_ref': selected.get('prior_account_ref'),
                         'source_preflight_ref': selected.get('source_preflight_ref')}
            and type(selected['schema_version']) is int and selected['execution_allowed'] is False
            and request.get('transport_first') is True and selected['prior_request_ref'] != request_ref,
            '账号延续只用于新运输申请的账号核定。')
    old_ref, old_selection = selected['prior_request_ref'], selected['prior_account_ref']
    prior = _pinned_account_record(workspace, REQUESTS, old_ref)
    old_choice = _pinned_account_record(workspace, DECISIONS, old_selection)
    require(old_choice.get('record_type') == 'user_current_dsh_account' and isinstance(old_choice.get('desktop_session_id'), str),
            '账号延续必须指向原用户真实选择。')
    original_session = old_choice['desktop_session_id']
    original = current_account_selection(workspace, old_selection, old_ref, session=original_session)
    target = request['receive_target']
    require(session in (None, original_session) and target == prior['receive_target'] == original['target']
            and isinstance(target, str) and target.startswith('/apps/'), '所属账号会话或私有接收根变化。')
    preflight = _pinned_account_record(workspace, RANGES, selected['source_preflight_ref'])
    live = preflight.get('account_continuity') or {}
    candidate = preflight.get('browser_binding')
    require(preflight.get('schema_version') == 1 and preflight.get('record_type') == 'new_batch_source_preflight'
            and preflight.get('producer') == 'dsh' and preflight.get('execution_allowed') is False
            and preflight.get('acquisition_scope') == 'project_folder' and preflight.get('transfer_request_ref') == request_ref
            and type(preflight.get('cloud_submissions')) is int and preflight['cloud_submissions'] == 0
            and preflight.get('cloud_subdirectories_entered_or_listed') is False and preflight.get('legacy_queue_changed') is False
            and valid_browser_binding(candidate) and live.get('evidence_class') == 'normal_official_private_target_readback'
            and live.get('approved_target') == target and type(live.get('matching_direct_row_count')) is int
            and live['matching_direct_row_count'] == 1 and live.get('direct_parent_only') is True
            and live.get('official_logged_in') is True and live.get('official_challenge_visible') is False
            and live.get('same_official_account_context') is True, '新申请缺少官方父层同一私有原母项目的实证。')
    base_ref = preflight['existing_rank_1_readback_ref']
    inputs, scope_ref, base = _official_account_scope(workspace, request, request_ref, base_ref, original_session)
    gap = preflight.get('protected_share_scope_gap') or {}
    previous, _, old_proof = _official_account_scope(workspace, prior, old_ref, live['reference_rank_2_readback'], original_session)
    old_rebind = old_proof.get('account_rebind') or {}
    old_browser = old_proof.get('browser_binding') or {}
    require(inputs.get('item_rank') == 1 and gap.get('dispatch_ref') == scope_ref and base.get('browser_binding') == candidate
            and previous.get('item_rank') == 2 and previous.get('current_account_ref') == old_selection
            and previous.get('previous_delivery_ref') == live.get('previous_delivery_ref')
            and old_proof.get('current_account_ref') == old_selection and old_proof.get('account_matches') is True
            and old_rebind.get('evidence_class') == 'normal_official_private_target_readback'
            and old_rebind.get('original_browser_session') == original['browserSession']
            and old_rebind.get('previous_delivery_ref') == live.get('previous_delivery_ref')
            and old_rebind.get('verified_previous_target_root_id') == live.get('verified_previous_target_root_id')
            and old_rebind.get('target') == target and old_rebind.get('direct_parent_only') is True
            and old_rebind.get('same_official_account_context') is True
            and all(old_browser.get(key) == candidate[key] for key in ('browserSession', 'accountTab')),
            '两次官方只读会话或前次私有母项身份不一致。')
    times = [stamp(value) for value in (old_choice.get('confirmed_at'), old_proof.get('observed_at'),
                                        base.get('observed_at'), live.get('observed_at'))]
    require(all(times) and times == sorted(times), '账号选择与实际读回时间不一致。')
    root = _settled_account_private_root(workspace, {'ref': old_ref, 'item': prior['items'][0], 'target': target},
                                         old_selection, original_session, live)
    if browser_binding is not None:
        require(valid_browser_binding(browser_binding), '新申请没有有效的官网浏览器与账号页。')
        if any(browser_binding.get(key) != candidate[key] for key in ('browserSession', 'accountTab')):
            return ranked_account_rebind(workspace, request, request_ref, selection_ref,
                                         {'browser_session': candidate['browserSession']}, browser_binding,
                                         original_session, readback_ref)
        if readback_ref is not None and readback_ref != base_ref:
            current, _, proof = _official_account_scope(workspace, request, request_ref, readback_ref, original_session)
            continuity = proof.get('account_continuity') or {}
            observed = stamp(proof.get('observed_at'))
            require(current.get('current_account_ref') == selection_ref and proof.get('current_account_ref') == selection_ref
                    and proof.get('browser_binding') == browser_binding and proof.get('account_matches') is True
                    and observed and times[-1] <= observed
                    and continuity.get('evidence_class') == 'normal_official_private_target_readback'
                    and continuity.get('target') == target and continuity.get('verified_previous_target_root_id') == root
                    and continuity.get('direct_parent_only') is True and continuity.get('same_official_account_context') is True,
                    '当前核对尚未读到同一已保存的私有母项和账号。')
    return {'browserSession': candidate['browserSession'], 'accountTab': candidate['accountTab'], 'target': target,
            'selectionRef': selection_ref, 'receiptRef': base_ref}


def current_account_selection(workspace, selection_ref, request_ref, browser_binding=None, session=None, *, readback_ref=None):
    """A direct user choice of the recorded, currently logged-in account for this application."""
    request_id = Path(request_ref["path"]).stem
    name = request_id + "-current-account"
    require(REQUEST_ID.fullmatch(request_id) and isinstance(selection_ref, dict)
            and selection_ref.get("path") == DECISIONS + name + ".json",
            "当前账号选择须属于原申请。")
    selected, ref = read_record(workspace, DECISIONS, name)
    require(ref == selection_ref, '当前账号选择凭据已经变化。')
    if selected.get('record_type') == 'dsh_account_continuity':
        return _continuous_dsh_account(workspace, selected, ref, request_ref, browser_binding, session, readback_ref)
    user_ref = selected.get("user_message_reference")
    require(ref == selection_ref and selected.get("schema_version") == 1
            and selected.get("record_type") == "user_current_dsh_account" and selected.get("producer") == "codex-control"
            and selected.get("record_id") == name and selected.get("request_ref") == request_ref
            and selected.get("confirmation_channel") == "codex_direct_user_choice"
            and selected.get("confirmation_actor") == "user" and selected.get("execution_allowed") is False
            and selected.get("origin") == "https://pan.baidu.com"
            and isinstance(user_ref, str) and re.fullmatch(rf"(?:call_[a-f0-9]{{32}}|{DIRECT_USER_MESSAGE_ID})", user_ref)
            and all(isinstance(selected.get(key), str) and selected[key] for key in ("confirmed_at", "desktop_session_id", "browser_session", "account_tab")),
            "当前账号缺少用户的直接选择记录。")
    request, current_ref = read_record(workspace, REQUESTS, request_id)
    prior_id = Path(selected["official_receipt_ref"]["path"]).stem
    require(SCOPE_ID.fullmatch(prior_id) and prior_id.startswith(request_id + "-scope") and current_ref == request_ref,
            "当前账号选择未绑定原申请核对。")
    prior_receipt, prior_ref = read_record(workspace, RECEIPTS, prior_id)
    _, prior_task = read_record(workspace, TASKS, prior_id)
    dispatch = scope_dispatch(workspace, prior_id, prior_task)
    proof = (prior_receipt.get("result") or {}).get("dedicated_transfer_readback") or {}
    prior_browser = proof.get("browser_binding") or {}
    require(prior_ref == selected["official_receipt_ref"] and prior_task == selected["scope_ref"]
            and dispatch == ("notification_accepted", selected["desktop_session_id"])
            and prior_receipt.get("task_sha256") == prior_task["sha256"]
            and prior_receipt.get("producer") == "dsh" and prior_receipt.get("record_type") == "dsh_receipt"
            and prior_receipt.get("session_id") == selected["desktop_session_id"] and prior_receipt.get("execution_allowed") is False
            and proof.get("transfer_request_ref") == request_ref and proof.get("account_logged_in") is True
            and proof.get("target_readback_verified") is True and proof.get("target") == selected["target"] == request["receive_target"]
            and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
            and prior_browser.get("browserSession") == selected["browser_session"]
            and prior_browser.get("accountTab") == selected["account_tab"], "当前账号选择与专用 DSH 的实际登录回读不一致。")
    require(session is None or selected["desktop_session_id"] == session, "已选账号的实际会话发生变化。")
    if browser_binding is not None:
        require(isinstance(browser_binding, dict), "已选账号的实际浏览器无效。")
        if (browser_binding.get("browserSession") != selected["browser_session"]
                or browser_binding.get("accountTab") != selected["account_tab"]):
            return ranked_account_rebind(workspace, request, request_ref, selection_ref, selected, browser_binding,
                                         session or selected["desktop_session_id"], readback_ref)
    return {"browserSession": selected["browser_session"], "accountTab": selected["account_tab"], "target": selected["target"],
            "selectionRef": ref, "receiptRef": prior_ref}


def direct_scope_reply(workspace, account_ref, request_ref, reply, *, session):
    """Link an actual desktop-account reply and the existing whole-folder instruction."""
    account, _ = read_record(workspace, DECISIONS, Path(account_ref["path"]).stem)
    require(account.get('record_type') == 'user_current_dsh_account', '账号延续不能替代本次正式转存授权。')
    current_account_selection(workspace, account_ref, request_ref, session=session)
    message = r"msg_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
    require(isinstance(reply, dict) and set(reply) == {"scope_message", "scope_authorized_at", "account_message", "account_reply_at"}
            and all(isinstance(reply[key], str) and re.fullmatch(message, reply[key]) for key in ("scope_message", "account_message"))
            and all(isinstance(reply[key], str) for key in ("scope_authorized_at", "account_reply_at"))
            and reply["scope_message"] != reply["account_message"], "正式确认缺少实际用户回复引用。")
    scope_at, reply_at, recorded_at = (datetime.fromisoformat(value.replace("Z", "+00:00"))
        for value in (reply["scope_authorized_at"], reply["account_reply_at"], account["confirmed_at"]))
    require(all(value.tzinfo is not None for value in (scope_at, reply_at, recorded_at))
            and scope_at <= reply_at <= recorded_at and (recorded_at - reply_at).total_seconds() <= 300,
            "正式确认与已登记的实际账号回复时间不一致。")
    return "codex_direct_user_scope:" + account["user_message_reference"]


def native_followup_time(workspace, task_id, task_ref, session, clock):
    """Keep exact zero-submission proofs when admitting a bounded continuation."""
    admission, admission_ref = read_record(workspace, DISPATCHES, task_id, missing=True, suffix=".native-followup-admission.json")
    if admission is None:
        return None
    attempt, attempt_ref = read_record(workspace, DISPATCHES, task_id, suffix=".native-attempt.json")
    receipt, receipt_ref = read_record(workspace, RECEIPTS, task_id + "-native-run")
    result = (receipt.get("result") or {}).get("confirmed_transfer") or {}
    reason = "LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED"
    attempted_at, stopped_at, admitted_at = map(stamp, (attempt.get("observed_at"), result.get("observed_at"), admission.get("observed_at")))
    require(admission.get("schema_version") == 1 and admission.get("producer") == "codex-control"
            and admission.get("reason") == reason and admission.get("taskRef") == task_ref
            and admission.get("priorAttemptRef") == attempt_ref and admission.get("priorReceiptRef") == receipt_ref
            and attempt.get("taskId") == task_id and attempt.get("sessionId") == session and attempt.get("taskRef") == task_ref
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("task_id") == task_id and receipt.get("task_sha256") == task_ref["sha256"]
            and receipt.get("session_id") == session and result.get("plan_ref") == attempt.get("planRef")
            and result.get("state") == "stopped_before_submission" and result.get("reason") == reason
            and type(result.get("cloud_submissions")) is int and result["cloud_submissions"] == 0
            and result.get("verified") == [] and result.get("unresolved") == []
            and attempted_at and stopped_at and admitted_at and attempted_at <= stopped_at <= admitted_at <= clock,
            "正式续作缺少原零提交和当前接续记录。")
    correction, _ = read_record(workspace, DISPATCHES, task_id, missing=True, suffix=".native-corrective-admission.json")
    if correction is None:
        require(fresh(admission, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, clock), "正式接续记录已失效。")
        return admitted_at

    second, second_ref = read_record(workspace, DISPATCHES, task_id, suffix=".native-followup-attempt.json")
    second_receipt, second_receipt_ref = read_record(workspace, RECEIPTS, task_id + "-native-followup-run")
    second_result = (second_receipt.get("result") or {}).get("confirmed_transfer") or {}
    chain = {"admissionRef": admission_ref, "priorAttemptRef": attempt_ref, "priorReceiptRef": receipt_ref}
    source = workspace / "_ingest/wangzjk-to-pan/v4-source-ui.mjs"
    inspected_source = {"path": source.relative_to(workspace).as_posix(), "sha256": sha256(source.read_bytes()).hexdigest()}
    second_at, second_stopped_at, corrected_at = map(stamp, (second.get("observed_at"), second_result.get("observed_at"),
                                                           correction.get("observed_at")))
    require(correction.get("schema_version") == 1 and correction.get("producer") == "codex-control"
            and correction.get("reason") == reason and correction.get("taskRef") == task_ref
            and correction.get("priorAttemptRef") == attempt_ref and correction.get("priorReceiptRef") == receipt_ref
            and correction.get("followupAttemptRef") == second_ref and correction.get("followupReceiptRef") == second_receipt_ref
            and correction.get("repairedSourceRef") == inspected_source and source.resolve(strict=True) == source
            and second.get("taskId") == task_id and second.get("sessionId") == session and second.get("taskRef") == task_ref
            and second.get("followup") == chain and second.get("planRef") == attempt.get("planRef")
            and second_receipt.get("record_type") == "dsh_receipt" and second_receipt.get("producer") == "dsh"
            and second_receipt.get("session_id") == session and second_receipt.get("task_id") == task_id
            and second_receipt.get("task_sha256") == task_ref["sha256"] and second_result.get("followup") == chain
            and second_result.get("plan_ref") == second.get("planRef") and second_result.get("reason") == reason
            and second_result.get("state") == "stopped_before_submission" and second_result.get("human_verification") is False
            and type(second_result.get("cloud_submissions")) is int and second_result["cloud_submissions"] == 0
            and second_result.get("verified") == [] and second_result.get("unresolved") == []
            and second_at and second_stopped_at and corrected_at and admitted_at <= second_at <= second_stopped_at <= corrected_at <= clock
            and fresh(admission, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, second_at)
            and fresh(correction, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, clock), "修复后接续缺少完整的原零提交证据或当前修复指纹。")
    return corrected_at


NATIVE_SCOPE_CONTRACT_STOP = "PINNED_BATCH_MOTHER_FOLDER_PREFLIGHT_REQUIRED"


def native_bootstrap_stop_binds(workspace, task_id, task_ref, task, receipt):
    """Accept the original DSH report of a Native wrapper stop, before publication."""
    facts = (receipt.get("result") or {}).get("confirmed_transfer") or {}
    inputs = task.get("inputs") or {}
    attempt, _ = read_record(workspace, DISPATCHES, task_id, missing=True, suffix=".attempt.json")
    accepted, accepted_ref = read_record(workspace, DISPATCHES, task_id, missing=True, suffix=".accepted.json")
    if not attempt or not accepted:
        return False
    identity = {"taskId": task_id, "sha256": task_ref["sha256"], "sessionId": task["target_session_id"]}
    attempted, received, observed = (stamp(attempt.get("at")), stamp(accepted.get("at")), stamp(facts.get("observed_at")))
    rank = inputs.get("request_item_rank")
    reason = facts.get("reason")
    native = {"state": "stopped", "reason": reason, "cloud_submissions": None, "plan_published": False}
    if reason in ("ORIGINAL_BOUND_BROWSER_REQUIRED", NATIVE_SCOPE_CONTRACT_STOP):
        native["runner_version"] = "1.0.6" if reason == NATIVE_SCOPE_CONTRACT_STOP else "1.0.5"
        scope_ref = inputs.get("scope_receipt_ref")
        if (not isinstance(scope_ref, dict) or facts.get("scope_receipt_ref") != scope_ref
                or not isinstance(scope_ref.get("path"), str)
                or (receipt.get("record_type"), receipt.get("producer"), receipt.get("task_id"),
                    receipt.get("task_sha256"), receipt.get("session_id"))
                != ("dsh_receipt", "dsh", task_id, task_ref["sha256"], task["target_session_id"])):
            return False
        scope_id = Path(scope_ref["path"]).stem
        try:
            scope, observed_ref = read_record(workspace, RECEIPTS, scope_id, missing=True)
            scope_task, scope_task_ref = read_record(workspace, TASKS, scope_id, missing=True)
        except (OSError, ValueError, TypeError):
            return False
        if (not scope or not scope_task or observed_ref != scope_ref
                or scope.get("task_id") != scope_id or scope.get("task_sha256") != scope_task_ref["sha256"]
                or scope.get("session_id") != task["target_session_id"] or scope.get("producer") != "dsh"
                or scope.get("execution_allowed") is not False
                or any((scope_task.get("inputs") or {}).get(key) != expected for key, expected in
                       (("kind", "dedicated_transfer_readback"), ("acquisition_scope", "project_folder"),
                        ("item_rank", rank), ("transfer_request_ref", inputs.get("transfer_request_ref"))))):
            return False
        if reason == NATIVE_SCOPE_CONTRACT_STOP and (
                facts.get("stopped_at") != "accepted_handoff_scope_receipt_contract_before_plan_publication"
                or facts.get("transfer_request_ref") != inputs.get("transfer_request_ref")
                or "operation_id" not in facts or facts["operation_id"] is not None):
            return False
    elif reason != "NATIVE_COMPONENT_UNAVAILABLE":
        return False
    return (type(receipt.get("schema_version")) is int and receipt["schema_version"] == 1
            and receipt.get("plan_version") == "V4" and receipt.get("state") == "needs_followup"
            and receipt.get("demo") is not True and receipt.get("execution_allowed") is False
            and isinstance(receipt.get("cwd"), str) and Path(receipt["cwd"]) == workspace
            and facts.get("state") == "native_tool_stopped" and facts.get("acquisition_scope") == "project_folder"
            and inputs.get("acquisition_scope") == "project_folder" and type(rank) is int
            and type(facts.get("item_rank")) is int and facts["item_rank"] == rank
            and facts.get("authorization_ref") == task.get("authorization_ref")
            and accepted.get("accepted") is True and facts.get("acceptance_ref") == accepted_ref
            and all(attempt.get(key) == val and accepted.get(key) == val for key, val in identity.items())
            and type(attempt.get("cursorBefore")) is int and attempt["cursorBefore"] >= 0
            and accepted.get("cursorBefore") == attempt["cursorBefore"]
            and bool(attempted and received and observed and attempted <= received <= observed <= datetime.now(timezone.utc))
            and type(facts.get("native_tool_call_count")) is int and facts["native_tool_call_count"] == 1
            and facts.get("native_tool_return") == native
            and facts["native_tool_return"]["plan_published"] is False
            and "cloud_submissions" in facts and facts["cloud_submissions"] is None
            and facts.get("saved_target_object_id") is None
            and all(facts.get(key) is False for key in ("plan_published", "saved_target_readback_verified", "download_started",
                    "prior_claim_or_journal_effect_verified", "alternate_ui_submission_attempted",
                    "cloud_children_accessed_by_operator", "legacy_queue_changed_by_operator"))
            and type(facts.get("postcondition_files")) is dict
            and set(facts["postcondition_files"]) == {"formal_plan_present", "native_attempt_marker_present", "native_run_receipt_present"}
            and all(value is False for value in facts["postcondition_files"].values()))


def automatic_native_origin(workspace, request, task, scope, scope_ref, dispatch):
    """Resolve the exact accepted first-slot bootstrap of a new frontend batch."""
    if request.get("transport_first") is not True or not scope or not scope_ref:
        return None
    inputs = task["inputs"]
    session = task.get("target_session_id")
    attempt, attempt_ref, accepted, accepted_ref = dispatch
    scope_id = scope["task_id"]
    rank = inputs.get("request_item_rank")
    source = scope.get("inputs") or {}
    if (inputs.get("kind") != "confirmed_transfer" or inputs.get("acquisition_scope") != "project_folder"
            or not all(inputs.get(key) for key in ("current_account_ref", "capacity_policy_ref", "batch_order_ref"))
            or scope.get("execution_allowed") is not False or scope.get("authorization_ref") is not None
            or not valid_scope_inputs(source, inputs["transfer_request_ref"])
            or source.get("acquisition_scope") != "project_folder" or source.get("item_rank") != rank
            or any(source.get(key) != inputs[key] for key in ("current_account_ref", "capacity_policy_ref"))
            or type(attempt.get("cursorBefore")) is not int or attempt["cursorBefore"] < 0
            or type(accepted.get("cursorBefore")) is not int or attempt["cursorBefore"] != accepted["cursorBefore"]):
        return None
    attempted_at, accepted_at = stamp(attempt.get("at")), stamp(accepted.get("at"))
    if not attempted_at or not accepted_at or not attempted_at <= accepted_at <= datetime.now(timezone.utc):
        return None
    try:
        from batch_work_order import validate_user_batch_order

        validate_user_batch_order(workspace, inputs["transfer_request_ref"], inputs["batch_order_ref"], rank)
        decision, decision_ref = read_record(workspace, DECISIONS, task["task_id"] + "-approved")
        receipt, receipt_ref = read_record(workspace, RECEIPTS, scope_id)
        proof = (receipt.get("result") or {}).get("dedicated_transfer_readback") or {}
        if (decision_ref != task.get("authorization_ref") or decision.get("execution_allowed") is not True
                or decision.get("record_type") != "user_confirmation" or decision.get("confirmation_actor") != "user"
                or decision.get("authorized_task_id") != task["task_id"]
                or decision.get("transfer_request_ref") != inputs["transfer_request_ref"]
                or decision.get("batch_order_ref") != inputs["batch_order_ref"]
                or decision.get("scope_receipt_ref") != receipt_ref or receipt_ref != inputs.get("scope_receipt_ref")
                or receipt.get("task_id") != scope_id or receipt.get("task_sha256") != scope_ref["sha256"]
                or receipt.get("producer") != "dsh" or receipt.get("record_type") != "dsh_receipt"
                or receipt.get("execution_allowed") is not False or receipt.get("session_id") != session
                or receipt.get("state") != "needs_followup" or proof.get("acquisition_scope") != "project_folder"
                or type(proof.get("cloud_submissions")) is not int or proof["cloud_submissions"] != 0
                or proof.get("account_matches") is not True or proof.get("current_official_challenge_visible") is not False
                or any(proof.get(key) != inputs[key] for key in (
                    "transfer_request_ref", "current_account_ref", "capacity_policy_ref"))
                or scope_dispatch(workspace, scope_id, scope_ref) != ("notification_accepted", session)):
            return None
        return {"attemptRef": attempt_ref, "acceptanceRef": accepted_ref, "preflightRef": receipt_ref}, accepted_at
    except (OSError, ValueError, KeyError, TypeError):
        return None


def native_transfer_state(workspace, task_id, task_ref, task, *, no_primary=False, automatic_origin=None):
    for suffix in ("-corrective", "-followup", ""):
        attempt, _ = read_record(workspace, DISPATCHES, task_id, missing=True, suffix=f".native{suffix}-attempt.json")
        receipt, _ = read_record(workspace, RECEIPTS, task_id + f"-native{suffix}-run", missing=True)
        if receipt is None and attempt is None:
            continue
        session = task.get("target_session_id")
        if not (attempt and receipt and attempt.get("taskId") == task_id and attempt.get("taskRef") == task_ref
                and attempt.get("sessionId") == session and receipt.get("record_type") == "dsh_receipt"
                and receipt.get("producer") == "dsh" and receipt.get("task_id") == task_id
                and receipt.get("task_sha256") == task_ref["sha256"] and receipt.get("session_id") == session):
            return "execution_reconcile_required"
        result = (receipt.get("result") or {}).get("confirmed_transfer") or {}
        verified = result.get("verified")
        count = result.get("cloud_submissions")
        if no_primary:
            if suffix or automatic_origin is None:
                return "execution_reconcile_required"
            origin_refs, accepted_at = automatic_origin
            attempted_at, observed_at = stamp(attempt.get("observed_at")), stamp(result.get("observed_at"))
            if (any(attempt.get(key) != ref for key, ref in origin_refs.items())
                    or type(attempt.get("schema_version")) is not int or attempt["schema_version"] != 1
                    or type(receipt.get("schema_version")) is not int or receipt["schema_version"] != 1
                    or receipt.get("plan_version") != "V4" or receipt.get("demo") is True
                    or receipt.get("execution_allowed") is not True
                    or not isinstance(receipt.get("cwd"), str) or Path(receipt["cwd"]) != workspace
                    or not attempted_at or not observed_at or not accepted_at <= attempted_at <= observed_at <= datetime.now(timezone.utc)
                    or result.get("acquisition_scope") != "project_folder"
                    or type(result.get("item_rank")) is not int or result["item_rank"] != task["inputs"]["request_item_rank"]
                    or result.get("plan_ref") != attempt.get("planRef") or result.get("unresolved") != []
                    or receipt.get("state") != ("completed" if result.get("state") == "transferred" else "needs_followup")):
                return "execution_reconcile_required"
        if result.get("state") == "stopped_before_submission" and type(count) is int and count == 0 and verified == []:
            return "execution_scope_blocked"
        if (result.get("state") == "transferred" and type(count) is int and count == 1
                and isinstance(verified, list) and len(verified) == 1 and result.get("unresolved") == []
                and isinstance(verified[0], dict) and verified[0].get("state") == "saved_root_verified"
                and result.get("plan_ref") == attempt.get("planRef")):
            sys.path.insert(0, str(workspace / "_tools"))
            try:
                import dsh_dedicated
                from dsh_download_authorize import settled_transfer

                _, _, _, targets = settled_transfer(workspace, task_ref, task, attempt.get("planRef"), 1,
                                                    verified[0].get("operation_id"), dsh_dedicated.transfer_policy())
                if set(targets.values()) == set(verified[0].get("target_ids") or []):
                    return "execution_response_received"
            except (OSError, ValueError, KeyError, TypeError, ImportError):
                pass
        return "execution_reconcile_required"
    return None if no_primary else "execution_blocked_before_save"


def valid_scope_inputs(inputs, request_ref):
    if not isinstance(inputs, dict):
        return False
    base = {"kind": "dedicated_transfer_readback", "transfer_request_ref": request_ref}
    rank = inputs.get("item_rank")
    if inputs == base:
        return True
    if type(rank) is not int or not 1 <= rank <= MAX_BATCH:
        return False
    ranked = {**base, "item_rank": rank}
    if inputs == ranked:
        return True
    mother = {**ranked, "acquisition_scope": "project_folder"}
    capacity_policy = inputs.get("capacity_policy_ref")
    if capacity_policy is not None:
        if not (type(capacity_policy) is dict and set(capacity_policy) == {"path", "sha256"}
                and capacity_policy["path"] == DECISIONS + Path(request_ref["path"]).stem + "-elastic-capacity.json"
                and isinstance(capacity_policy["sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", capacity_policy["sha256"])):
            return False
        mother["capacity_policy_ref"] = capacity_policy
    estimate = inputs.get("capacity_estimate_ref")
    if estimate is not None:
        if not (type(estimate) is dict and set(estimate) == {"path", "sha256"}
                and isinstance(estimate["path"], str) and isinstance(estimate["sha256"], str)
                and re.fullmatch(r"_exchange/dsh/catalog/[0-9]+-capacity-[0-9]{8}\.json", estimate["path"])
                and re.fullmatch(r"[a-f0-9]{64}", estimate["sha256"])):
            return False
        mother["capacity_estimate_ref"] = estimate
    account = inputs.get("current_account_ref")
    if account is not None:
        if not (type(account) is dict and set(account) == {"path", "sha256"}
                and account["path"] == DECISIONS + Path(request_ref["path"]).stem + "-current-account.json"
                and isinstance(account["sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", account["sha256"])):
            return False
        mother["current_account_ref"] = account
    if rank == 1:
        return inputs == mother
    refs = {key: inputs[key] for key in ("previous_delivery_ref", "previous_intake_ref") if key in inputs}
    prior = next(iter(refs.values()), None)
    return (len(refs) == 1 and type(prior) is dict and set(prior) == {"path", "sha256"}
            and isinstance(prior["path"], str) and isinstance(prior["sha256"], str)
            and re.fullmatch(r"[a-f0-9]{64}", prior["sha256"]) is not None
            and inputs == {**mother, **refs})


def current_scope(workspace, request_id, request_ref, *, stop_at_scope_id=None):
    scope_id = request_id + "-scope"
    scope, scope_ref = read_record(workspace, TASKS, scope_id, missing=True)
    seen = {scope_id}
    while True:
        if stop_at_scope_id == scope_id:
            require(scope_ref is not None, "指定的范围核对任务不存在。")
            return scope_id, scope, scope_ref
        link, _ = read_record(workspace, ACTIONS, scope_id + "-next", missing=True)
        if link is None:
            require(stop_at_scope_id is None, "指定的范围核对任务不属于本申请。")
            return scope_id, scope, scope_ref
        _, receipt_ref = read_record(workspace, RECEIPTS, scope_id)
        next_id = scope_successor_id(request_id, request_ref, scope_ref, receipt_ref)
        require(next_id not in seen and scope_ref and link.get("request_ref") == request_ref
                and link.get("previous_scope_ref") == scope_ref and link.get("previous_receipt_ref") == receipt_ref,
                "原申请的续核记录需要核对。")
        previous_inputs = scope["inputs"]
        scope, scope_ref = read_record(workspace, TASKS, next_id)
        require(link.get("next_scope_ref") == scope_ref
                and valid_scope_inputs(scope.get("inputs"), request_ref)
                and scope.get("execution_allowed") is False and scope.get("authorization_ref") is None,
                "原申请的续核任务需要核对。")
        following = scope["inputs"]
        previous_rank, next_rank = previous_inputs.get("item_rank"), following.get("item_rank")
        if previous_rank is not None and previous_rank != next_rank:
            request = _pinned_account_record(workspace, REQUESTS, request_ref)
            require(next_rank == previous_rank + 1 and following.get("acquisition_scope") == "project_folder"
                    and verified_previous_step(workspace, request, request_ref, next_rank, following),
                    "前一项缺少原申请所需的同版结果。")
        scope_id = next_id
        seen.add(scope_id)


def publish_scope_successor(workspace, request_id, previous_scope, *, item_rank=None, project_folder=False,
                            previous_delivery_ref=None, previous_intake_ref=None,
                            capacity_estimate_ref=None, current_account_ref=None, capacity_policy_ref=None,
                            grouped_target_recheck=False):
    report = request_status(workspace, request_id)
    action = "project_folder_readback" if project_folder else "continue_readback"
    advancing = previous_delivery_ref is not None or previous_intake_ref is not None
    has_new_budget = capacity_estimate_ref is not None and project_folder and not advancing
    has_new_account = current_account_ref is not None and project_folder and not advancing
    has_new_policy = capacity_policy_ref is not None and project_folder and not advancing
    recheck_target = (grouped_target_recheck is True and project_folder and not advancing
                      and report["state"] == "scope_needs_followup"
                      and (report.get("scope_progress") or {}).get("project_folder_verified") is True)
    require((advancing and project_folder and report["state"] == "execution_response_received")
            or (has_new_budget and report["state"] == "scope_needs_followup"
                and (report.get("scope_progress") or {}).get("whole_folder_size_missing") is True)
            or (has_new_account and report["state"] == "scope_needs_followup"
                and (report.get("scope_progress") or {}).get("project_folder_verified") is True)
            or (has_new_policy and report["state"] == "scope_needs_followup"
                and (report.get("scope_progress") or {}).get("project_folder_verified") is True)
            or recheck_target
            or (not advancing and desktop_step(report) == action), "本次资料范围尚不能续核。")
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    scope_id, previous_task, task_ref = current_scope(workspace, request_id, request_ref)
    require(previous_scope == scope_id, "原申请已有新的核对任务，请刷新。")
    previous_rank = previous_task["inputs"].get("item_rank")
    if previous_rank is not None:
        next_rank = previous_rank + int(advancing)
        require(item_rank is None or item_rank == next_rank, "请先完成原申请当前项目。")
        item_rank = next_rank
    if item_rank is not None:
        require(type(item_rank) is int and request["order_mode"] == "strict"
                and 1 <= item_rank <= len(request["items"]), "单项核对须匹配原申请顺序。")
    receipt, receipt_ref = read_record(workspace, RECEIPTS, scope_id)
    if grouped_target_recheck:
        from grouped_acquisition import allows_group_transfer

        proof = (receipt.get("result") or {}).get("dedicated_transfer_readback") or {}
        child = ranked_task_id(request_id, item_rank)
        _, decision = read_record(workspace, DECISIONS, child + "-approved", missing=True)
        _, formal = read_record(workspace, TASKS, child, missing=True)
        require(recheck_target and request.get("acquisition_group_id")
                and allows_group_transfer(workspace, request_id) and decision is None and formal is None
                and scope_dispatch(workspace, scope_id, task_ref) == ("notification_accepted", receipt.get("session_id"))
                and receipt.get("task_sha256") == task_ref["sha256"] and receipt.get("execution_allowed") is False
                and proof.get("transfer_request_ref") == request_ref and proof.get("account_logged_in") is True
                and proof.get("current_official_challenge_visible") is False
                and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
                and proof.get("target_readback_verified") is not True,
                "分组父目录续核须绑定原只读回执及零提交，且当前无正式转存授权。")
    next_id = scope_successor_id(request_id, request_ref, task_ref, receipt_ref)
    observed_at = receipt["result"]["dedicated_transfer_readback"]["observed_at"]
    inputs = {"kind": "dedicated_transfer_readback", "transfer_request_ref": request_ref}
    if item_rank is not None:
        inputs["item_rank"] = item_rank
    if project_folder:
        require(item_rank is not None, "请沿原申请核对当前项目母文件夹。")
        inputs["acquisition_scope"] = "project_folder"
        prior_policy = previous_task["inputs"].get("capacity_policy_ref")
        if capacity_policy_ref is not None:
            _, decision = read_record(workspace, DECISIONS, ranked_task_id(request_id, item_rank) + "-approved", missing=True)
            require(decision is None and prior_policy is None, "本项已有容量授权或正式决定，先核对原任务。")
        if (capacity_policy := capacity_policy_ref or prior_policy) is not None:
            validate_elastic_capacity(workspace, request_ref, capacity_policy)
            inputs["capacity_policy_ref"] = capacity_policy
        key = previous_step_key(request)
        if advancing:
            for field, value in (("previous_delivery_ref", previous_delivery_ref), ("previous_intake_ref", previous_intake_ref)):
                if value is not None:
                    inputs[field] = value
        elif key in previous_task["inputs"]:
            inputs[key] = previous_task["inputs"][key]
        require(verified_previous_step(workspace, request, request_ref, item_rank, inputs),
                "请先核实前一项整目录实收。" if key == "previous_intake_ref" else "请先核实前一项正式交付。")
        account = current_account_ref or previous_task["inputs"].get("current_account_ref")
        if account is not None:
            inputs["current_account_ref"] = account
            require(valid_scope_inputs(inputs, request_ref), "当前账号选择引用无效。")
            if current_account_ref is not None:
                require(previous_task["inputs"].get("current_account_ref") is None, "该账号选择已用于原核对，不重派。")
                recorded = current_account_selection(workspace, account, request_ref)
                require(recorded["receiptRef"] == receipt_ref, "当前账号选择须绑定最新原回证。")
        estimate = capacity_estimate_ref or previous_task["inputs"].get("capacity_estimate_ref")
        if estimate is not None and not advancing:
            inputs["capacity_estimate_ref"] = estimate
            require(valid_scope_inputs(inputs, request_ref), "估算引用无效。")
            if capacity_estimate_ref is not None:
                record_id = Path(estimate["path"]).stem
                basis, pinned = read_record(workspace, RANGES, record_id)
                _, decision = read_record(workspace, DECISIONS, ranked_task_id(request_id, item_rank) + "-approved", missing=True)
                require(decision is None and previous_task["inputs"].get("capacity_estimate_ref") is None
                        and pinned == estimate and basis.get("record_type") == "prior_official_listing_capacity_estimate"
                        and basis.get("transfer_request_ref") == request_ref and basis.get("mother_scope_ref") == task_ref
                        and basis.get("mother_receipt_ref") == receipt_ref
                        and basis.get("article_id") == request["items"][item_rank - 1]["article_id"],
                        "新估算没有绑定原母文件夹核对。")
    task = task_record(next_id, observed_at, inputs)
    next_ref = publish_record(workspace, TASKS, next_id, task)
    publish_record(workspace, ACTIONS, scope_id + "-next", {"request_ref": request_ref,
                   "previous_scope_ref": task_ref, "previous_receipt_ref": receipt_ref, "next_scope_ref": next_ref})
    return next_id


def request_status(workspace, request_id):
    require(REQUEST_ID.fullmatch(request_id or "") is not None, "请求编号无效。")
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    task, task_ref = read_record(workspace, TASKS, request_id, missing=True)
    state = "await_dsh_scope"
    scope_blockers = {}
    scope_progress = None
    can_continue = False
    project_folder_available = False
    project_folder_reviewable = False
    project_folder_refresh = False
    project_folder_followup = False
    scope_reconcile_available = False
    reconciled_while_locked = False
    scope_id = None
    active_task_id = request_id
    active_rank = 1
    if task is None and request["order_mode"] == "strict":
        scope_id, scope, scope_ref = current_scope(workspace, request_id, request_ref)
        selected_rank = ((scope or {}).get("inputs") or {}).get("item_rank")
        if type(selected_rank) is int and 1 <= selected_rank <= len(request["items"]):
            active_rank = selected_rank
        child_id = ranked_task_id(request_id, active_rank)
        child, child_ref = read_record(workspace, TASKS, child_id, missing=True)
        inputs = (child or {}).get("inputs") or {}
        if (child and child.get("task_id") == child_id and inputs.get("request_item_rank") == active_rank
                and inputs.get("transfer_request_ref") == request_ref and inputs.get("acquisition_scope") == "project_folder"):
            task, task_ref, active_task_id = child, child_ref, child_id
    if task and task.get("execution_allowed") is True and (task.get("inputs") or {}).get("transfer_request_ref") == request_ref:
        receipt, _ = read_record(workspace, RECEIPTS, active_task_id, missing=True)
        if (receipt and receipt.get("producer") == "dsh" and receipt.get("record_type") == "dsh_receipt"
                and receipt.get("task_id") == active_task_id and receipt.get("task_sha256") == task_ref["sha256"]
                and receipt.get("session_id") == task.get("target_session_id")):
            outcome = (receipt.get("result") or {}).get("confirmed_transfer") or {}
            before_save = (outcome.get("state") == "blocked_before_plan_publication"
                           and type(outcome.get("cloud_submissions")) is int and outcome["cloud_submissions"] == 0
                           and outcome.get("operation_id") is None)
            bootstrap_stop = outcome.get("state") == "native_tool_stopped"
            state = "execution_blocked_before_save" if before_save else "execution_response_received"
            if bootstrap_stop:
                state = ("execution_blocked_before_save" if active_task_id != request_id
                         and native_bootstrap_stop_binds(workspace, active_task_id, task_ref, task, receipt)
                         else "execution_reconcile_required")
            if state == "execution_blocked_before_save" and active_task_id != request_id:
                state = native_transfer_state(workspace, active_task_id, task_ref, task)
        elif active_task_id != request_id:
            attempt, attempt_ref = read_record(workspace, DISPATCHES, active_task_id, missing=True, suffix=".attempt.json")
            accepted, accepted_ref = read_record(workspace, DISPATCHES, active_task_id, missing=True, suffix=".accepted.json")
            identity = {"taskId": active_task_id, "sha256": task_ref["sha256"], "sessionId": task.get("target_session_id")}
            matched = (receipt is None and attempt and accepted and accepted.get("accepted") is True
                       and all(attempt.get(key) == val and accepted.get(key) == val for key, val in identity.items()))
            origin = (automatic_native_origin(workspace, request, task, scope, scope_ref,
                                              (attempt, attempt_ref, accepted, accepted_ref)) if matched else None)
            native = native_transfer_state(workspace, active_task_id, task_ref, task, no_primary=True, automatic_origin=origin)
            if native is not None:
                state = native
            elif receipt is not None or attempt is not None or accepted is not None:
                state = "execution_notification_accepted" if matched else "execution_reconcile_required"
            else:
                timing = task
                if inputs.get("current_account_ref") or inputs.get("batch_order_ref"):
                    decision, decision_ref = read_record(workspace, DECISIONS, active_task_id + "-approved", missing=True)
                    if (decision and decision_ref == task.get("authorization_ref")
                            and (decision.get("direct_reply") or decision.get("batch_order_ref"))
                            and decision.get("authorized_task_id") == active_task_id):
                        timing = {"observed_at": decision.get("scope_activation_at")}
                state = "project_folder_authorized" if fresh(timing, 1800, datetime.now(timezone.utc)) else "authorization_expired"
        else:
            state = ("authorized_for_dsh" if fresh(task, 1800, datetime.now(timezone.utc))
                     else "authorization_expired")
        if state == "execution_response_received" and active_task_id != request_id and active_rank == len(request["items"]):
            final, _ = read_record(workspace, ACTIONS, request_id + "-delivered", missing=True)
            if (final and final.get("request_ref") == request_ref and final.get("item_rank") == active_rank
                    and verified_final_deliveries(workspace, request, request_ref, active_rank, final)):
                state = "projects_delivered"
    else:
        scope_id, scope, scope_ref = current_scope(workspace, request_id, request_ref)
        receipt, _ = read_record(workspace, RECEIPTS, scope_id, missing=True)
        dispatch, session = scope_dispatch(workspace, scope_id, scope_ref)
        if dispatch != "awaiting_notification":
            state = dispatch
        elif not scope:
            state = "scope_submission_incomplete"
        elif scope_id == request_id + "-scope" and desktop_status(workspace, request_id).get("readback") == "notified":
            state = "reconcile_required"
        if receipt:
            proof = (receipt.get("result") or {}).get("dedicated_transfer_readback") or {}
            manifests = proof.get("range_manifests")
            focused_rank = (scope.get("inputs") or {}).get("item_rank") if scope else None
            project_folder = (scope.get("inputs") or {}).get("acquisition_scope") == "project_folder" if scope else False
            matched = (scope and scope.get("execution_allowed") is False
                       and (scope.get("inputs") or {}).get("transfer_request_ref") == request_ref
                       and receipt.get("producer") == "dsh" and receipt.get("record_type") == "dsh_receipt"
                       and receipt.get("task_id") == scope_id and receipt.get("task_sha256") == scope_ref["sha256"]
                       and (receipt.get("session_id") == session if session else dispatch == "awaiting_notification")
                       and receipt.get("execution_allowed") is False and proof.get("transfer_request_ref") == request_ref)
            ready = (matched and receipt.get("state") == "ready_for_review"
                     and (focused_rank is None or len(request["items"]) == 1)
                     and isinstance(manifests, list) and len(manifests) == len(request["items"]))
            state = "scope_response_received" if ready else "scope_needs_followup"
            if ready and not fresh(proof, 300, datetime.now(timezone.utc)):
                state = "scope_response_expired"
            if matched and state == "scope_needs_followup":
                results = proof.get("item_results")
                if isinstance(results, list):
                    expected = {(item["item_rank"], item["article_id"], item["resource_version_id"])
                                for item in request["items"] if focused_rank in (None, item["item_rank"])}
                    access_codes = {item["item_rank"] for item in results if isinstance(item, dict)
                                    and item.get("status") == "ordinary_access_code_required"
                                    and item.get("security_verification_visible") is False
                                    and (item.get("item_rank"), item.get("article_id"),
                                         item.get("resource_version_id")) in expected}
                    if access_codes:
                        scope_blockers["access_code_required"] = len(access_codes)
                    form_checks = {item["item_rank"] for item in results if isinstance(item, dict)
                                   and item.get("status") == "protected_share_form_unverified"
                                   and item.get("security_verification_visible") is False
                                   and (item.get("item_rank"), item.get("article_id"),
                                        item.get("resource_version_id")) in expected}
                    if form_checks:
                        scope_blockers["share_form_unverified"] = len(form_checks)
                    if any(isinstance(item, dict)
                           and item.get("status") == "share_readable_exact_bytes_unavailable"
                           and item.get("share_file_list_visible") is True
                           and item.get("ordinary_access_code_succeeded_by_readback") is True
                           and (item.get("item_rank"), item.get("article_id"),
                                item.get("resource_version_id")) in expected for item in results):
                        scope_progress = {"project_folder_only": True}
                    if project_folder and proof.get("acquisition_scope") == "project_folder":
                        selected = [item for item in results if isinstance(item, dict)
                                    and item.get("project_folder_visible") is True
                                    and (item.get("item_rank"), item.get("article_id"),
                                         item.get("resource_version_id")) in expected]
                        if len(selected) == 1:
                            capacity = selected[0].get("size_evidence")
                            has_size = (isinstance(capacity, dict) and capacity.get("kind") in ("exact_bytes", "upper_bound_bytes")
                                        and type(capacity.get("bytes")) is int and capacity["bytes"] > 0)
                            scope_progress = {"project_folder_only": True, "project_folder_verified": True,
                                              "whole_folder_size_missing": not has_size}
                            scope_age = CURRENT_ACCOUNT_SCOPE_MAX_SECONDS if proof.get("current_account_ref") else 300
                            current_observation = fresh(proof, scope_age, datetime.now(timezone.utc))
                            needs_target_readback = bool(proof.get("current_account_ref")
                                and (proof.get("target_occupancy") or {}).get("complete") is not True)
                            target_occupied = False
                            capacity_policy = (scope.get("inputs") or {}).get("capacity_policy_ref")
                            elastic_size_observed = False
                            elastic_observed = False
                            if capacity_policy is not None and proof.get("capacity_policy_ref") == capacity_policy:
                                try:
                                    rule = validate_elastic_capacity(workspace, request_ref, capacity_policy)
                                    if rule["record_type"] == "analysis_batch_elastic_cloud_capacity":
                                        occupancy = proof.get("target_occupancy")
                                        covered = (isinstance(occupancy, dict) and all(occupancy.get(key) is True
                                                   for key in ("direct_layer_only", "complete", "terminal_proven")))
                                        collisions = occupancy.get("same_name_occupancy") if covered else None
                                        no_collision = no_target_name_collision(occupancy, request["receive_target"],
                                                                                elastic=True)
                                        target_occupied = collisions is True or (type(collisions) is int and collisions > 0)
                                        needs_target_readback = not (
                                            proof.get("target") == request["receive_target"]
                                            and proof.get("target_readback_verified") is True
                                            and (no_collision or target_occupied))
                                    elastic_size_observed = (has_size or (
                                        isinstance(capacity, dict)
                                        and set(capacity) == {"kind", "observed_at", "evidence_class"}
                                        and capacity.get("kind") == "unknown"
                                        and capacity.get("evidence_class") == "normal_ui_official_folder_size_unavailable"
                                        and bool(stamp(capacity.get("observed_at")))))
                                    elastic_observed = elastic_size_observed and elastic_capacity_observation(
                                        proof.get("capacity"), capacity.get("bytes"), clock=stamp(proof.get("observed_at")))
                                except (OSError, ValueError, KeyError, TypeError):
                                    pass
                            if needs_target_readback:
                                scope_progress["target_listing_unconfirmed"] = True
                            if target_occupied:
                                scope_blockers["target_name_occupied"] = 1
                            capacity_ready = elastic_observed if capacity_policy is not None else has_size
                            if capacity_policy is not None:
                                scope_progress["cloud_capacity_elastic"] = True
                                scope_progress["cloud_capacity_ready"] = elastic_observed
                                if elastic_observed and proof["capacity"]["remaining_bytes"] <= CAPACITY_WARNING_BYTES:
                                    scope_progress["cloud_capacity_warning"] = True
                            project_folder_refresh = ((capacity_ready and (not current_observation or needs_target_readback))
                                                      or (elastic_size_observed and not elastic_observed))
                            root = selected[0]
                            target_capacity = proof.get("capacity")
                            capacity_unconfirmed = (not isinstance(target_capacity, dict)
                                                    or target_capacity.get("allow") is None)
                            project_folder_followup = (
                                proof.get("evidence_class") == "normal_dsh_browser_readback"
                                and type(root.get("root_count")) is int and root["root_count"] == 1
                                and isinstance(root.get("source_root_id"), str) and bool(root["source_root_id"])
                                and (not has_size or capacity_unconfirmed or proof.get("account_matches") is not True)
                            )
                            project_folder_reviewable = (capacity_ready and not needs_target_readback and not target_occupied
                                                         and focused_rank == active_rank and task is None
                                                         and dispatch == "notification_accepted"
                                                         and proof.get("cloud_submissions") == 0
                                                         and current_observation
                                                         and isinstance(manifests, list) and len(manifests) == 1)
                    tools = proof.get("protected_tools")
                    if isinstance(tools, dict) and (tools.get("dsh_worldanalysis_open_share_published") is False
                            or tools.get("dsh_worldanalysis_submit_share_code_published") is False):
                        unavailable = {item["item_rank"] for item in results if isinstance(item, dict)
                                       and item.get("status") == "protected_tool_unavailable"
                                       and (item.get("item_rank"), item.get("article_id"),
                                            item.get("resource_version_id")) in expected}
                        if unavailable:
                            scope_blockers["protected_tool_unavailable"] = len(unavailable)
            if matched and dispatch == "reconcile_required" and session:
                reconciled = readback_reconciled(workspace, scope_id, scope_ref, session)
                scope_reconcile_available = not reconciled
                reconciled_while_locked = reconciled and (workspace / DISPATCHES / ".active-dispatch.json").exists()
            else:
                reconciled = False
            if (matched and (dispatch == "notification_accepted" or (reconciled and not reconciled_while_locked)) and task is None
                    and (receipt.get("state") == "needs_followup" or state == "scope_response_expired")
                    and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
                    and isinstance(proof.get("observed_at"), str) and proof["observed_at"]):
                decision, _ = read_record(workspace, DECISIONS, request_id + "-approved", missing=True)
                ranked_id = ranked_task_id(request_id, active_rank)
                ranked_decision, _ = read_record(workspace, DECISIONS, ranked_id + "-approved", missing=True)
                without_formal_attempt = decision is None and ranked_decision is None
                if project_folder_followup and without_formal_attempt:
                    formal_paths = ((TASKS, ".json"), (RECEIPTS, ".json"),
                                    (DISPATCHES, ".attempt.json"), (DISPATCHES, ".accepted.json"))
                    project_folder_followup = not any(
                        protocol_path(workspace, prefix, formal_id, suffix=suffix).exists()
                        for formal_id in (request_id, ranked_id) for prefix, suffix in formal_paths
                    )
                project_folder_reviewable = project_folder_reviewable and without_formal_attempt
                can_continue = without_formal_attempt and scope_progress is None and not project_folder
                project_folder_available = (without_formal_attempt and (not project_folder or reconciled or project_folder_refresh
                                                                        or project_folder_followup)
                                            and scope_progress is not None and request["order_mode"] == "strict"
                                            and focused_rank == active_rank)
    return {"request_id": request_id, "state": state, "item_count": len(request["items"]),
            "order_mode": request["order_mode"],
            "draft_revision": request["draft_revision"], "snapshot_id": request["snapshot_id"],
            **({"active_item_rank": active_rank} if active_rank != 1 or active_task_id != request_id
                or request.get("transport_first") is True else {}),
            **({"active_task_id": active_task_id} if active_task_id != request_id else {}),
            **({"scope_id": scope_id} if scope_id else {}),
            **({"scope_blockers": scope_blockers} if scope_blockers else {}),
            **({"scope_progress": scope_progress} if scope_progress else {}),
            **({"scope_project_folder_available": True} if project_folder_available else {}),
            **({"scope_project_folder_refresh": True} if project_folder_available and project_folder_refresh else {}),
            **({"scope_project_folder_reviewable": True} if project_folder_reviewable else {}),
            **({"scope_reconcile_available": True} if scope_reconcile_available else {}),
            **({"scope_dispatch_held": True} if reconciled_while_locked else {}),
            **({"scope_can_continue": True} if can_continue else {})}


def verified_final_deliveries(workspace, request, request_ref, rank, final):
    check = delivery_helper(workspace)["validate_ranked_delivery"]
    if request.get("transport_first") is not True:
        return bool(check(workspace, request_ref, rank, final.get("delivery_ref")))
    refs = final.get("delivery_refs")
    return (isinstance(refs, list) and len(refs) == rank and refs[-1] == final.get("delivery_ref")
            and all(check(workspace, request_ref, item_rank, ref) for item_rank, ref in enumerate(refs, 1)))


def transfer_destination_snapshot(workspace):
    """Return the displayed destination and exact request fields from one path binding."""
    from workspace_paths import (UNIFIED_INTAKE_LAYOUT, inspect_path, normalize_path, path_bindings,
                                 validate_cloud_destination)

    binding = path_bindings(workspace=workspace)
    version = binding["version_id"]
    require(isinstance(version, str) and bool(version) and binding.get("intake_layout") == UNIFIED_INTAKE_LAYOUT,
            "请先在设置中启用统一收件位置。")
    root = normalize_path(workspace, binding["paths"].get("intake"))
    require(root.is_absolute() and inspect_path(root, "directory")[0] == "observed"
            and root.resolve(strict=True) == root, "统一收件位置暂不可用。")
    target = validate_cloud_destination(binding["cloud_destination"])
    frozen = {"receive_target": target, "intake_binding": {
        "version_id": version, "root": root.relative_to(workspace).as_posix(), "layout": UNIFIED_INTAKE_LAYOUT}}
    display = {"local_root": root.as_posix(), "cloud_parent": target,
               "proof": digest(["transfer_destination_v1", frozen, root.as_posix()])}
    return display, frozen


def prepare_request(workspace, review, snapshot_id, *, transport_first=False, acquisition_group_id=None,
                    confirmed_destination=None):
    """Freeze the exact request bytes before installing a request or its scope task."""
    items = review["items"]
    require(1 <= len(items) <= MAX_BATCH, "每次最多核对 4 项转存资料。")
    require(all(all(isinstance(row.get(name), str) and OPAQUE.fullmatch(row[name])
                    for name in IDENTITY) for row in items), "请先核对资料的版本和发布来源。")
    if acquisition_group_id is not None:
        require(isinstance(acquisition_group_id, str) and ACQUISITION_GROUP_ID.fullmatch(acquisition_group_id)
                and transport_first and len(items) == 1 and type(items[0].get("item_rank")) is int
                and items[0]["item_rank"] == 1,
                "同组取得需要原有的单项母文件夹申请。")
    from workspace_paths import UNIFIED_INTAKE_LAYOUT, path_bindings, validate_cloud_destination

    existing_id = saved_request(workspace, review["revision"], review["order_mode"],
                                [item["resource_version_id"] for item in items], transport_first=transport_first,
                                acquisition_group_id=acquisition_group_id)
    previous, _ = read_record(workspace, REQUESTS, existing_id) if existing_id else (None, None)
    binding = None
    if previous is not None:
        receive_target = previous["receive_target"]
    elif confirmed_destination is not None:
        require(transport_first, "当前申请不使用统一收件位置。")
        receive_target = confirmed_destination["receive_target"]
    else:
        binding = path_bindings(workspace=workspace)
        receive_target = binding["cloud_destination"]
    receive_target = validate_cloud_destination(receive_target)
    identity = [review["event_id"], review["selection_sha256"], snapshot_id, receive_target]
    if transport_first:
        require(review["order_mode"] == "strict", "连续制作按清单顺位取得资料。")
        identity.append("transport_first")
    if acquisition_group_id is not None:
        identity.append(acquisition_group_id)
    request_id = "transfer-" + digest(identity)[:40]
    require(existing_id is None or request_id == existing_id, "原申请的资料或接收目录不一致，请核对原记录。")
    stamp = review["created_at"]
    fixed_intake = {}
    if transport_first:
        if previous is not None:
            fixed_intake = {"intake_binding": previous["intake_binding"]}
        elif confirmed_destination is not None:
            fixed_intake = {"intake_binding": confirmed_destination["intake_binding"]}
        else:
            path = binding["paths"].get("intake")
            require(path and binding.get("intake_layout") == UNIFIED_INTAKE_LAYOUT,
                    "请先在设置中启用统一收件位置。")
            root = Path(path)
            require(root.is_relative_to(workspace) and root.is_dir(), "统一收件位置暂不可用。")
            fixed_intake = {"intake_binding": {"version_id": binding["version_id"],
                           "root": root.relative_to(workspace).as_posix(), "layout": UNIFIED_INTAKE_LAYOUT}}
    return {
        **base_record("transfer_request", request_id, "await_dsh_scope", stamp),
        "snapshot_id": snapshot_id, "draft_revision": review["revision"], "review_id": review["event_id"],
        "selection_sha256": review["selection_sha256"], "order_mode": review["order_mode"], "receive_target": receive_target,
        **({"transport_first": True} if transport_first else {}),
        **({"acquisition_group_id": acquisition_group_id} if acquisition_group_id is not None else {}),
        **fixed_intake,
        "items": [{name: row[name] for name in (*IDENTITY, "source_id", "source_revision", "queue_item_id", "item_rank")}
                  for row in items],
    }


def first_scope_inputs(request, request_ref, capacity_policy_ref=None):
    inputs = {"kind": "dedicated_transfer_readback", "transfer_request_ref": request_ref}
    if request.get("transport_first") is True:
        inputs.update(item_rank=1, acquisition_scope="project_folder")
    if capacity_policy_ref is not None:
        inputs["capacity_policy_ref"] = capacity_policy_ref
    return inputs


def publish_submitted_request(workspace, request, *, capacity_policy_ref=None):
    request_id, stamp = request["record_id"], request["observed_at"]
    ref = publish_record(workspace, REQUESTS, request_id, request)
    if capacity_policy_ref is not None:
        validate_elastic_capacity(workspace, ref, capacity_policy_ref)
    scope_id = request_id + "-scope"
    inputs = first_scope_inputs(request, ref, capacity_policy_ref)
    poll = task_record(scope_id, stamp, inputs)
    publish_record(workspace, TASKS, scope_id, poll)


def submit_request(workspace, review, snapshot_id, *, transport_first=False, acquisition_group_id=None,
                   confirmed_destination=None):
    """The website can freeze intent and ask for evidence. It cannot attest a user."""
    request = prepare_request(workspace, review, snapshot_id, transport_first=transport_first,
                              acquisition_group_id=acquisition_group_id,
                              confirmed_destination=confirmed_destination)
    publish_submitted_request(workspace, request)
    request_id = request["record_id"]
    return request_status(workspace, request_id)


def checked_selection(workspace, request_id, current_review, library, checked_scope, policy, *, receive_target,
                      expected_item_rank=None, acquisition_scope=None):
    """Bind the authorized DSH range to the same version the website displayed."""
    checked = request_status(workspace, request_id)
    request, ref = read_record(workspace, REQUESTS, checked["request_id"])
    require(request["review_id"] == current_review["event_id"]
            and request["selection_sha256"] == current_review["selection_sha256"]
            and all(all(library.by_id.get(row["resource_version_id"], {}).get(name) == row[name]
                        for name in SOURCE_FIELDS) for row in request["items"]),
            "网页资料或顺序已变化，请重新核对当前清单。")
    receipt_ref, proof = checked_scope
    require(acquisition_scope in (None, "project_folder")
            and (acquisition_scope is None or type(expected_item_rank) is int)
            and proof.get("acquisition_scope") == acquisition_scope,
            "单项母文件夹与核对方式不一致。")
    scope_options = {} if acquisition_scope is None else {"acquisition_scope": acquisition_scope}
    capacity_policy = None
    require(proof.get("transfer_request_ref") == ref and proof.get("target") == receive_target
            and request["receive_target"] == receive_target,
            "专用 DSH 的核对回执与当前请求或接收目录不符。")
    rows = request["items"]
    if expected_item_rank is not None:
        rank = expected_item_rank
        require(type(rank) is int and request["order_mode"] == "strict" and 1 <= rank <= len(rows)
                and (rank == 1 or acquisition_scope == "project_folder")
                and (len(rows) > 1 or request.get("transport_first") is True) and rows[rank - 1]["item_rank"] == rank,
                "仅能授权原按序申请当前可办理的项目。")
        _, current, _ = current_scope(workspace, request_id, ref)
        scope_input = (current or {}).get("inputs") or {}
        capacity_policy = scope_input.get("capacity_policy_ref")
        require(proof.get("capacity_policy_ref") == capacity_policy, "容量规则与当前正式只读回执不一致。")
        if capacity_policy is not None:
            validate_elastic_capacity(workspace, ref, capacity_policy)
            scope_options["capacity_policy_ref"] = capacity_policy
        prior_key = previous_step_key(request)
        prior = scope_input.get(prior_key)
        require(verified_previous_step(workspace, request, ref, rank, scope_input), "请先核对前一项同版结果。")
        if prior is not None:
            scope_options[prior_key] = prior
        account = scope_input.get("current_account_ref")
        if account is not None:
            require(proof.get("current_account_ref") == account and proof.get("current_official_challenge_visible") is False,
                    "当前用户所选账号未获当次官网回证。")
            current_account_selection(workspace, account, ref, proof.get("browser_binding"), readback_ref=receipt_ref)
            scope_options["current_account_ref"] = account
        rows = rows[rank - 1:rank]
    manifests = proof.get("range_manifests")
    require(isinstance(manifests, list) and len(manifests) == len(rows),
            "专用 DSH 需要核对每项实际授权范围。")
    items, facts = [], []
    for row, manifest_ref in zip(rows, manifests, strict=True):
        manifest, _ = policy.pin(manifest_ref, RANGES, root=workspace)
        item = {name: row[name] for name in (*IDENTITY, "queue_item_id", "item_rank")}
        source = manifest.get("source_id")
        require(isinstance(source, str) and OPAQUE.fullmatch(source)
                and (not row["source_id"] or row["source_id"] == source),
                "资料分享身份与网页版本不一致。")
        require(all(item[name] == manifest.get(name) for name in IDENTITY),
                "资料范围回执的来源或版本已变化。")
        item.update(source_id=source, source_revision=manifest.get("source_revision"),
                    range_manifest_ref=manifest_ref, transfer_task_id=request_id + "-" + str(row["item_rank"]),
                    receive_target=receive_target)
        if expected_item_rank is not None:
            item["item_rank"] = 1
        fact = policy.range_facts(item, manifest, root=workspace,
                                  **({"acquisition_scope": acquisition_scope} if acquisition_scope else {}))
        require(fact["destination"] == receive_target and fact.get("capacity_policy_ref") == capacity_policy,
                "资料的接收目录或容量规则与核对结果不一致。")
        items.append(item)
        facts.append(fact)
    require(len({item["source_id"] for item in items}) == len(items), "同一分享只能确认一次。")
    capacity = proof["capacity"]
    total = sum(row["bytes"] for row in facts) if all(row["bytes"] is not None for row in facts) else None
    if capacity_policy is not None:
        require(elastic_capacity_observation(capacity, total, clock=stamp(proof.get("observed_at"))), "官方网盘当前可用空间不足或未核实。")
    else:
        capacity_floor = capacity.get("minimum_free_bytes")
        require(type(capacity_floor) is int and capacity_floor > 0
                and type(capacity.get("remaining_bytes")) is int and type(total) is int
                and capacity["remaining_bytes"] - total > capacity_floor, "核对后的容量不足。")
    return {
        "request": request, "request_ref": ref, "receipt_ref": receipt_ref, "items": items,
        "target": receive_target, "total_bytes": total, "facts": facts, **scope_options,
    }


def publish_authorized(workspace, request_id, selection, *, session, intake,
                       confirmation_channel="local_operator_console", expected_item_rank=None, acquisition_scope=None,
                       direct_reply=None, batch_order_ref=None):
    """Only the operator entry calls this after a current verified scope and explicit input."""
    request_ref = selection["request_ref"]
    items = selection["items"]
    request = selection["request"]
    rank = expected_item_rank
    require((batch_order_ref is not None) == (confirmation_channel == "codex_user_batch_order"),
            "请选择原用户委托入口。")
    require(acquisition_scope in (None, "project_folder") and acquisition_scope == selection.get("acquisition_scope")
            and (acquisition_scope is None or type(rank) is int and 1 <= rank <= len(request["items"])),
            "正式授权的取得范围不一致。")
    scope_binding = {} if acquisition_scope is None else {"acquisition_scope": acquisition_scope}
    if (capacity_policy := selection.get("capacity_policy_ref")) is not None:
        require(acquisition_scope == "project_folder" and rank is not None, "可变网盘预留限于母文件夹整项转存。")
        validate_elastic_capacity(workspace, request_ref, capacity_policy)
        scope_binding["capacity_policy_ref"] = capacity_policy
    account_binding = {"current_account_ref": selection["current_account_ref"]} if selection.get("current_account_ref") else {}
    child_id = ranked_task_id(request_id, rank or 1)
    rank_binding = {}
    if rank is not None:
        require(type(rank) is int and 1 <= rank <= len(request["items"]) and (rank == 1 or acquisition_scope == "project_folder")
                and request["order_mode"] == "strict"
                and (len(request["items"]) > 1 or request.get("transport_first") is True)
                and len(items) == 1 and items[0]["item_rank"] == 1
                and all(items[0].get(key) == request["items"][rank - 1].get(key) for key in (*IDENTITY, "queue_item_id")),
                "正式范围与原申请当前顺位不一致。")
        require(confirmation_channel == "local_operator_console"
                or (acquisition_scope == "project_folder" and confirmation_channel in (
                    "local_operator_dialog", "codex_direct_user_scope", "codex_user_batch_order")),
                "本项须由本机操作者确认。")
        prior_key = previous_step_key(request)
        prior = selection.get(prior_key)
        require(verified_previous_step(workspace, request, request_ref, rank, selection), "请先核实前一项同版结果。")
        rank_binding = {"request_item_rank": rank, **({prior_key: prior} if prior else {})}
    else:
        require(items and len(items) == len(request["items"]), "整批授权须核对原申请全部项目。")
    task_id, other_id = (child_id, request_id) if rank_binding else (request_id, child_id)
    for suffix in ("-frozen", "-approved"):
        other, _ = read_record(workspace, DECISIONS, other_id + suffix, missing=True)
        require(other is None, "原申请已有另一种正式授权记录，请核对原任务。")
    other_task, _ = read_record(workspace, TASKS, other_id, missing=True)
    require(other_task is None, "原申请已有另一种正式转存任务，请核对原任务。")
    frozen_id = task_id + "-frozen"
    decision_id = task_id + "-approved"
    prior, _ = read_record(workspace, DECISIONS, decision_id, missing=True)
    user_reference = confirmation_channel + ":" + task_id
    direct_fields = {}
    order_binding = {}
    if confirmation_channel == "codex_direct_user_scope":
        require(rank is not None and acquisition_scope == "project_folder" and account_binding,
                "用户直接回复须绑定当前母文件夹及所选账号。")
        user_reference = direct_scope_reply(workspace, selection["current_account_ref"], request_ref, direct_reply, session=session)
        activation = selection.get("scope_observed_at")
        direct_fields = {"direct_reply": direct_reply, "scope_activation_at": activation}
        stamp = direct_reply["account_reply_at"]
        require((prior is None or (prior["confirmed_at"] == stamp and prior.get("scope_activation_at") == activation))
                and fresh({"observed_at": activation}, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, datetime.now(timezone.utc)),
                "用户授权仍在原申请内，当前官网读回须更新。")
    elif confirmation_channel == "codex_user_batch_order":
        from batch_work_order import validate_user_batch_order

        require(rank is not None and acquisition_scope == "project_folder" and batch_order_ref is not None
                and direct_reply is None, "用户委托须绑定本批和当前母文件夹。")
        user_reference = validate_user_batch_order(workspace, request_ref, batch_order_ref, rank)
        order = _pinned_account_record(workspace, DECISIONS, batch_order_ref)
        stamp = order["confirmed_at"]
        activation = selection.get("scope_observed_at")
        require((prior is None or (prior["confirmed_at"] == stamp and prior.get("scope_activation_at") == activation))
                and fresh({"observed_at": activation}, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, datetime.now(timezone.utc)),
                "沿原委托接续前，当前官网读回须更新。")
        order_binding = {"batch_order_ref": batch_order_ref}
        direct_fields = {"scope_activation_at": activation}
    else:
        require(direct_reply is None and batch_order_ref is None, "本机窗口和用户直接回复使用不同确认入口。")
        stamp = prior["confirmed_at"] if prior else now()
    config = {"batch_id": task_id, "order_mode": request["order_mode"], "order_revision": 1,
              "selection_sha256": selection_sha256(items), "ordered_items_sha256": ordered_items_sha256(items),
              **scope_binding}
    frozen = {
        **base_record("frozen_transfer_selection", frozen_id, "frozen", selection["request"]["observed_at"]),
        **config, "items": items,
    }
    frozen_ref = publish_record(workspace, DECISIONS, frozen_id, frozen)
    decision = {
        **base_record("user_confirmation", decision_id, "confirmed", stamp, allowed=True), **config,
        "confirmation_actor": "user", "confirmed_at": stamp, "confirmation_seq": 1,
        "authorized_task_id": task_id, "operation": "one_bounded_normal_baidu_ui_transfer_batch",
        "user_message_reference": user_reference, **rank_binding, **account_binding, **direct_fields, **order_binding,
        "frozen_selection_ref": frozen_ref, "transfer_request_ref": request_ref,
        "scope_receipt_ref": selection["receipt_ref"], "intake_binding": intake, "target_session_id": session,
        "receive_target": selection["target"],
    }
    decision_ref = publish_record(workspace, DECISIONS, decision_id, decision)
    task = task_record(task_id, stamp, {
        "kind": "confirmed_transfer", "frozen_selection_ref": frozen_ref, "transfer_request_ref": request_ref,
        "scope_receipt_ref": selection["receipt_ref"], "intake_binding": intake, "receive_target": selection["target"],
        **rank_binding, **scope_binding, **account_binding, **order_binding,
    }, session=session, authorization=decision_ref)
    return publish_record(workspace, TASKS, task_id, task)


def action_record_id(request_id, action, item_rank):
    if action.startswith("project_folder_") and item_rank > 1:
        return f"{request_id}-{item_rank}-{action}"
    return request_id + "-" + action


def desktop_status(workspace, request_id, *, item_rank=1):
    rows = {}
    for action in DESKTOP_ACTIONS:
        record, _ = read_record(workspace, ACTIONS, action_record_id(request_id, action, item_rank), missing=True)
        if record:
            rows[action] = record.get("state")
    return rows


def batch_control_status(workspace, request_id, *, report=None):
    record_id = request_id + "-batch-continuation"
    row, _ = read_record(workspace, ACTIONS, record_id, missing=True)
    if row is None:
        state, revision = "active", 0
    else:
        _, request_ref = read_record(workspace, REQUESTS, request_id)
        state, revision = row.get("state"), row.get("revision")
        require(row.get("record_type") == "batch_continuation_control" and row.get("request_ref") == request_ref
                and state in ("paused", "active") and type(revision) is int and revision > 0
                and isinstance(row.get("observed_at"), str), "本批接续记录需要核对。")
    result = {"paused": state == "paused", "revision": revision}
    if report is not None:
        result["expected"] = digest(json.dumps([request_id, revision, report.get("state"),
                                                report.get("active_item_rank"), report.get("active_task_id"),
                                                report.get("scope_id")], separators=(",", ":")))
    return result


def change_batch_control(workspace, request_id, action, expected, report, *, control_evidence=None):
    current = batch_control_status(workspace, request_id, report=report)
    require(expected == current["expected"] and report["state"] != "projects_delivered", "申请状态已变化，请刷新。")
    require((action == "resume" and current["paused"]) or (action == "pause" and not current["paused"]),
            "申请状态已变化，请刷新。")
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    if action == "resume" and request.get("acquisition_group_id"):
        from destination_continuation import continuation_id

        continuation, _ = read_record(workspace, ACTIONS, continuation_id(request["acquisition_group_id"]), missing=True)
        require(not continuation or continuation.get("original_request_ref") != request_ref,
                "原保存位置已换用新目录，请从现有申请继续。")
    record_id = request_id + "-batch-continuation"
    record = {
        "record_type": "batch_continuation_control", "request_ref": request_ref,
        "revision": current["revision"] + 1, "observed_at": now(), "state": "paused" if action == "pause" else "active",
    }
    if control_evidence is not None:
        fields = {"source", "task_id", "session_id", "pause_event_ref", "paused_at"}
        if action == "resume":
            fields.update(("user_message_reference", "observed_at"))
        source = "codex-physical-pause" if action == "pause" else "codex-user-resume"
        require(isinstance(control_evidence, dict) and set(control_evidence) == fields
                and control_evidence["source"] == source
                and re.fullmatch(r"download-[a-f0-9]{40}", control_evidence["task_id"])
                and re.fullmatch(r"session-[a-f0-9-]{36}", control_evidence["session_id"])
                and re.fullmatch(r"codex-tool:exec-[a-f0-9-]{36}", control_evidence["pause_event_ref"]),
                "原生下载接续缺少可核对的控制权事件。")
        paused_at = stamp(control_evidence["paused_at"])
        recorded_at = stamp(record["observed_at"])
        require(paused_at is not None and recorded_at is not None and paused_at <= recorded_at,
                "原生下载的暂停时间无法核对。")
        if action == "resume":
            previous, _ = read_record(workspace, ACTIONS, record_id)
            earlier = previous.get("control_evidence")
            observed = stamp(control_evidence["observed_at"])
            require(isinstance(earlier, dict) and earlier.get("source") == "codex-physical-pause"
                    and all(earlier.get(field) == control_evidence[field] for field in fields
                            - {"source", "user_message_reference", "observed_at"})
                    and re.fullmatch(r"codex-turn:[a-f0-9-]{36}", control_evidence["user_message_reference"])
                    and observed is not None and paused_at <= observed <= recorded_at,
                    "原生下载的用户接续与本次暂停不符。")
        record["control_evidence"] = control_evidence
    write_action_record(workspace, record_id, record)
    return batch_control_status(workspace, request_id, report=report)


def download_status(workspace, request_id):
    _, task_ref = read_record(workspace, TASKS, request_id)
    receiver = workspace / ".runtime/course-production-worktree/_tools/course_production/handoff_order.py"
    if not receiver.is_file():
        return {"state": "pending", "verified_files": 0, "expected_files": None}
    try:
        items = list(run_path(str(receiver))["download_evidence"](workspace, task_ref).values())
    except (OSError, KeyError, ValueError, TypeError, RuntimeError):
        return {"state": "needs_review", "verified_files": 0, "expected_files": None}
    if not items:
        return {"state": "pending", "verified_files": 0, "expected_files": None}
    task, _ = read_record(workspace, TASKS, request_id)
    selection_ref = (task.get("inputs") or {}).get("frozen_selection_ref")
    selection, checked = read_record(workspace, DECISIONS, request_id + "-frozen")
    require(checked == selection_ref, "正式转存范围已变化")
    complete = len(items) == len(selection["items"]) and all(row["download_complete"] for row in items)
    verified_files = sum(len(row["files"]) for row in items)
    folder = any(row.get("acquisition_scope") == "project_folder" for row in items)
    if any(row["state"] in ("needs_review", "reconcile") or row.get("client_state") in ("failed", "unknown") for row in items):
        state = "needs_review"
    elif complete:
        state = "verified"
    elif any(row.get("stalled") for row in items):
        state = "stalled"
    elif any(row["state"] == "blocked" or row.get("client_state") == "paused" for row in items):
        state = "paused"
    elif verified_files:
        state = "partial"
    elif all(row["state"] == "awaiting_project_folder_provider" for row in items):
        state = "awaiting_project_folder_provider"
    else:
        state = "pending"
    percent = items[0].get("progress_percent") if folder and len(items) == 1 else None
    return {"state": state,
            "verified_files": verified_files,
            "expected_files": sum(len(row["progress"]) for row in items)
                if len(items) == len(selection["items"]) and (complete or not folder) else None,
            **({"progress_percent": percent} if type(percent) is int else {})}


def write_action(workspace, request_id, action, state, *, item_rank=1):
    identity = action_record_id(request_id, action, item_rank)
    write_action_record(workspace, identity, {"state": state, "observed_at": now()})


def write_action_record(workspace, identity, record):
    path = protocol_path(workspace, ACTIONS, identity)
    path.parent.mkdir(parents=True, exist_ok=True)
    protocol_path(workspace, ACTIONS, identity)
    with NamedTemporaryFile(dir=path.parent, prefix=".action-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload(record))
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def local_desktop_job(workspace):
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    create.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    ctypes.set_last_error(0)
    handle = create(None, True, "Local\\WorldanalysisTransfer-" + digest(str(workspace).casefold())[:32])
    found = ctypes.get_last_error()
    if not handle:
        raise OSError("无法取得本机转存操作")
    try:
        require(found != 183, "本机已有转存操作，请先读回。")
        yield
    finally:
        kernel.CloseHandle(handle)


def desktop_consent(lines, description, *, title="Worldanalysis · 确认百度网盘转存", confirm_label="确认本次转存"):
    from tkinter import BOTH, Button, END, Frame, Label, RIGHT, Tk
    from tkinter.scrolledtext import ScrolledText

    dialog = Tk()
    dialog.title(title)
    dialog.minsize(560, 440)
    dialog.geometry("760x560")
    Label(dialog, text=description, anchor="w", padx=16, pady=12, wraplength=710).pack(fill="x")
    details = ScrolledText(dialog, wrap="word", padx=10, pady=6)
    details.insert(END, "\n".join(lines))
    details.configure(state="disabled")
    details.pack(fill=BOTH, expand=True, padx=16)
    actions = Frame(dialog, padx=16, pady=12)
    actions.pack(fill="x")
    accepted = False

    def confirm():
        nonlocal accepted
        accepted = True
        dialog.destroy()

    Button(actions, text=confirm_label, padx=10, command=confirm).pack(side=RIGHT, padx=(8, 0))
    cancel = Button(actions, text="取消", padx=10, command=dialog.destroy)
    cancel.pack(side=RIGHT)
    cancel.focus_set()
    dialog.after(180000, dialog.destroy)
    dialog.mainloop()
    return accepted


def scoped_project_folder_available(workspace, request_id, action, holds):
    """Only the current mother-folder action can use a matching historical-stop exception."""
    if not desktop_paused(holds, action):
        return True
    if action not in ("project_folder_approve", "project_folder_dispatch") or set(holds) != {"platform:baidu"}:
        return False
    sys.path.insert(0, str(workspace / "_tools"))
    import dsh_dedicated as dsh

    try:
        report = request_status(workspace, request_id)
        require(desktop_step(report) == action, "项目状态已变化。")
        request, request_ref = read_record(workspace, REQUESTS, request_id)
        scope_id, task, scope_ref = current_scope(workspace, request_id, request_ref)
        inputs = task["inputs"]
        account_ref = inputs.get("current_account_ref")
        rank = report.get("active_item_rank", 1)
        if not account_ref or inputs.get("item_rank") != rank:
            return False
        policy = dsh.transfer_policy()
        receipt, receipt_ref = read_record(workspace, RECEIPTS, scope_id)
        proof = receipt["result"]["dedicated_transfer_readback"]
        manifest, _ = policy.pin(proof["range_manifests"][0], RANGES, root=workspace)
        item = {**request["items"][rank - 1], "source_id": manifest["source_id"], "source_revision": manifest["source_revision"]}
        fact = policy.range_facts(item, manifest, acquisition_scope="project_folder", root=workspace)
        view = policy.CrawlQueue(workspace / "_ingest/wangzjk-to-pan/state").status()
        permission = policy.historical_hold_for_scope(view, request_ref=request_ref, scope_ref=scope_ref,
                                                      receipt_ref=receipt_ref, account_ref=account_ref, item=item, fact=fact, root=workspace)
        return bool(permission and not dsh.route_holds(policy, view, permission))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return False


def ready_dsh(workspace, request_id, action, expected_scope=None, *, expected_item_rank=None, acquisition_scope=None):
    sys.path.insert(0, str(workspace / "_tools"))
    import dsh_dedicated

    require(REQUEST_ID.fullmatch(request_id or "") is not None, "请求编号无效。")
    latest = request_status(workspace, request_id)
    if expected_item_rank is None:
        require(desktop_step(latest) == action, "请求状态已变化，请刷新。")
    else:
        require(action == "approve" and type(expected_item_rank) is int
                and expected_item_rank == latest.get("active_item_rank", 1)
                and latest["state"] == "scope_needs_followup", "原申请尚无可确认的当前范围回证。")
        previous, _ = read_record(workspace, TASKS, ranked_task_id(request_id, expected_item_rank), missing=True)
        require(previous is None, "当前正式任务已保存，请核对原任务。")
    if action in READBACK_ACTIONS:
        expected_scope = expected_scope or (request_id + "-scope" if action == "readback" else None)
        require(latest.get("scope_id") == expected_scope, "核对任务已变化，请刷新。")
    status = dsh_dedicated.cutover_inspect()
    platform_action = "project_folder_approve" if acquisition_scope == "project_folder" else action
    if platform_action == "project_folder_approve":
        from grouped_acquisition import allows_group_transfer

        require(allows_group_transfer(workspace, request_id), "取得组仍在处理前一项。")
    require(status["legacy_queue"] == "paused"
            and scoped_project_folder_available(workspace, request_id, platform_action, status["hold_scopes"])
            and not status["coordinator_held"] and not status["dispatch_unsettled"]
            and status["desktop"]["session"]["read_only_ready"], "平台或专用 DSH 当前尚未就绪。")
    return dsh_dedicated, status


def scope_for_request(workspace, request_id):
    _, request_ref = read_record(workspace, REQUESTS, request_id)
    scope, _, _ = current_scope(workspace, request_id, request_ref)
    return scope


def perform_approval(workspace, request_id, confirm, *, channel, expected_item_rank=None, acquisition_scope=None,
                     direct_reply=None, batch_order_ref=None):
    require(acquisition_scope in (None, "project_folder")
            and (acquisition_scope is None or type(expected_item_rank) is int and 1 <= expected_item_rank <= MAX_BATCH),
            "母文件夹授权须与原申请的当前项目一致。")
    rank_options = {} if expected_item_rank is None else {"expected_item_rank": expected_item_rank}
    scope_options = {} if acquisition_scope is None else {"acquisition_scope": acquisition_scope}
    local_dialog = channel == "local_operator_dialog"
    direct = channel == "codex_direct_user_scope"
    ordered = channel == "codex_user_batch_order"
    unattended = direct or ordered
    require((batch_order_ref is not None) == ordered, "请选择原用户委托入口。")
    if rank_options:
        require(channel == "local_operator_console" or ((local_dialog or unattended) and scope_options), "本项须由本机操作者确认。")

    def inspect():
        from workspace_paths import validate_cloud_destination

        dsh, status = ready_dsh(workspace, request_id, "approve", **rank_options, **scope_options)
        allowed_modes = ("paused", "legacy") if local_dialog or scope_options else ("paused",)
        require(status["mode"] in allowed_modes, "专用执行归属尚未暂停。")
        binding = dsh.read_desktop_binding()
        policy = dsh.transfer_policy()
        library, review = current_desktop_review(workspace, request_id)
        request, _ = read_record(workspace, REQUESTS, request_id)
        target = validate_cloud_destination(request["receive_target"])
        proof = dsh.verified_readback(scope_for_request(workspace, request_id), policy, binding, expected_target=target, library=library,
                                     **rank_options, **scope_options)
        selection = checked_selection(workspace, request_id, review, library, proof, policy, receive_target=target,
                                      **rank_options, **scope_options)
        selection['scope_observed_at'] = proof[1]['observed_at']
        permission = None
        if selection.get("current_account_ref") is not None:
            _, _, scope_ref = current_scope(workspace, request_id, selection["request_ref"])
            view = policy.CrawlQueue(workspace / "_ingest/wangzjk-to-pan/state").status()
            permission = policy.historical_hold_for_scope(view, request_ref=selection["request_ref"], scope_ref=scope_ref,
                                                          receipt_ref=selection["receipt_ref"], account_ref=selection["current_account_ref"],
                                                          item=selection["items"][0], fact=selection["facts"][0], root=workspace)
        policy.review_selection(library, selection["items"], selection["facts"], root=workspace, permission=permission)
        frozen_intake = selection["request"].get("intake_binding")
        intake = dsh.intake_binding(frozen_intake) if frozen_intake else status["intake"]
        relative = Path(intake["root"]).relative_to(workspace).as_posix()
        return binding["session_id"], {**intake, "root": relative}, selection

    session, intake, selection = inspect()
    if direct:
        direct_scope_reply(workspace, selection.get("current_account_ref"), selection["request_ref"], direct_reply, session=session)
    if ordered:
        from batch_work_order import validate_user_batch_order

        validate_user_batch_order(workspace, selection["request_ref"], batch_order_ref, expected_item_rank)
    lines = []
    for item, fact in zip(selection["items"], selection["facts"], strict=True):
        heading = f"{expected_item_rank or item['item_rank']}. {item['site_id']} / {item['article_id']}"
        if scope_options:
            size_label = "整项大小" if fact["size_evidence"]["kind"] == "exact_bytes" else "整项容量上界"
            amount = f"{size_label} {fact['bytes']} 字节" if fact["bytes"] is not None else "整项大小未知"
            lines.append(f"{heading}，唯一母文件夹 {fact['roots'][0]['name']}，{amount}")
        else:
            lines.append(f"{heading}，{len(fact['files'])} 个文件，{fact['bytes']} 字节")
            lines.extend(f"    {file['file']}，{file['bytes']} 字节" for file in fact["files"])
    caption = f"网盘收件目录 {selection['target']}，合计 {selection['total_bytes']} 字节"
    if scope_options:
        caption = f"只确认原申请第 {expected_item_rank} 项母文件夹整项转存。网盘收件目录 {selection['target']}。本机收件根 {intake['root']}"
    elif rank_options:
        caption = f"仅授权原申请第 1 项。{caption}。本机收件根 {intake['root']}"
    phrase = "确认转存 " + digest([selection, intake, session])[:12]
    if not unattended and confirm(lines, caption, phrase) is not True:
        return None
    if not unattended:
        require((session, intake, selection) == inspect(), "确认期间资料或执行环境变化，请重新核对。")
    if local_dialog or scope_options:
        if unattended:
            sys.path.insert(0, str(workspace / "_tools"))
            import dsh_dedicated as dsh
            route = dsh.transfer_policy().execution_route()
            status = {"mode": route["mode"], "revision": route["revision"]}
        else:
            dsh, status = ready_dsh(workspace, request_id, "approve", **rank_options, **scope_options)
        if status["mode"] == "legacy":
            dsh.change_route("suspend", status["revision"])
            require((session, intake, selection) == inspect(), "切换期间范围已变化，请重新核对。")
    return publish_authorized(workspace, request_id, selection, session=session, intake=intake,
                              confirmation_channel=channel, direct_reply=direct_reply, batch_order_ref=batch_order_ref,
                              **rank_options, **scope_options)


def dispatch_project_folder(workspace, request_id):
    sys.path.insert(0, str(workspace / "_tools"))
    import dsh_dedicated as dsh

    from grouped_acquisition import allows_group_transfer

    require(REQUEST_ID.fullmatch(request_id or "") is not None, "原申请编号无效。")
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    if request.get("acquisition_group_id") is not None:
        require(allows_group_transfer(workspace, request_id), "取得组仍在处理前一项。")
    rank = request_status(workspace, request_id).get("active_item_rank", 1)
    child = ranked_task_id(request_id, rank)
    task, _ = read_record(workspace, TASKS, child)
    inputs = task.get("inputs") or {}
    require(task.get("task_id") == child and task.get("execution_allowed") is True
            and inputs.get("kind") == "confirmed_transfer" and inputs.get("transfer_request_ref") == request_ref
            and type(inputs.get("request_item_rank")) is int and inputs["request_item_rank"] == rank
            and inputs.get("acquisition_scope") == "project_folder"
            and verified_previous_step(workspace, request, request_ref, rank, inputs),
            "原申请当前项目尚无正式母文件夹授权。")
    _, existing = read_record(workspace, RECEIPTS, child, missing=True)
    _, attempted = read_record(workspace, DISPATCHES, child, suffix=".attempt.json", missing=True)
    _, accepted = read_record(workspace, DISPATCHES, child, suffix=".accepted.json", missing=True)
    require(not (existing or attempted or accepted), "正式母文件夹已有派发记录，请先读回原结果。")
    status = dsh.cutover_inspect(child)
    require(status["legacy_queue"] == "paused" and scoped_project_folder_available(workspace, request_id, "project_folder_dispatch", status["hold_scopes"])
            and not status["coordinator_held"]
            and not status["dispatch_unsettled"] and status["desktop"]["session"]["read_only_ready"],
            "平台或专用 DSH 当前尚未就绪。")
    if status["mode"] == "paused":
        dsh.change_route("enable", status["revision"], child, scope_for_request(workspace, request_id))
    else:
        require(status["mode"] == "dedicated" and status["claim_enabled"], "当前执行归属未绑定此正式任务。")
    return dsh.notify_transfer(child)


def advance_project_folder(workspace, request_id):
    """Advance the next acquisition from the proof frozen by the request."""
    report = request_status(workspace, request_id)
    if report["state"] != "execution_response_received" or not report.get("active_task_id"):
        return None
    rank, child = report["active_item_rank"], report["active_task_id"]
    request, request_ref = read_record(workspace, REQUESTS, request_id)
    if group_id := request.get("acquisition_group_id"):
        from grouped_acquisition import assert_group_delivery_ready

        assert_group_delivery_ready(workspace, group_id, request_id)
    queue_item = request["items"][rank - 1]["queue_item_id"]
    intake, intake_ref = read_record(workspace, "_exchange/codex/intake/", queue_item, missing=True,
                                     max_bytes=MAX_LOCAL_INTAKE_BYTES)
    if not intake or intake.get("download_complete") is not True:
        return None
    if request.get("transport_first") is True and rank < report["item_count"]:
        require(delivery_helper(workspace)["validate_ranked_intake"](workspace, request_ref, rank, intake_ref),
                "前一项未取得同版整目录实收证明。")
        release_project_folder_route(workspace, child)
        return publish_scope_successor(workspace, request_id, report["scope_id"], project_folder=True,
                                       item_rank=rank + 1, previous_intake_ref=intake_ref)
    ranks = range(1, rank + 1) if request.get("transport_first") is True else (rank,)
    deliveries = {item_rank: seal_ranked_delivery(workspace, request_id, request_ref, item_rank) for item_rank in ranks}
    if not all(deliveries.values()):
        return None
    delivered = deliveries[rank]
    release_project_folder_route(workspace, child)
    if rank == report["item_count"]:
        publish_record(workspace, ACTIONS, request_id + "-delivered", {"request_ref": request_ref, "delivery_ref": delivered,
                       "item_rank": rank, **({"delivery_refs": list(deliveries.values())}
                                             if request.get("transport_first") is True else {})})
        return None
    return publish_scope_successor(workspace, request_id, report["scope_id"], project_folder=True,
                                   item_rank=rank + 1, previous_delivery_ref=delivered)


def seal_ranked_delivery(workspace, request_id, request_ref, rank):
    worktree = workspace / ".runtime/course-production-worktree"
    course = worktree / "_tools/course_production/course.ps1"
    shell = shutil.which("pwsh") or shutil.which("powershell")
    require(shell and course.is_file(), "正式课程同版核验入口不可用。")
    try:
        checked = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(course), "ranked-delivery", request_id, str(rank)],
                                 cwd=worktree, check=True, capture_output=True, timeout=120)
    except subprocess.SubprocessError as error:
        raise ValueError("正式课程同版交付尚未核实。") from error
    delivered = json.loads(checked.stdout).get("delivery_ref")
    if not delivered:
        return None
    require(delivery_helper(workspace)["validate_ranked_delivery"](workspace, request_ref, rank, delivered),
            "正式课程同版交付回证已变化。")
    return delivered


def release_project_folder_route(workspace, child):
    sys.path.insert(0, str(workspace / "_tools"))
    import dsh_dedicated as dsh

    policy = dsh.transfer_policy()
    route = policy.execution_route()
    if route["mode"] == "dedicated":
        require(route["task_ref"]["path"] == TASKS + child + ".json", "当前专用入口仍被另一任务占用。")
        dsh.change_route("rollback", route["revision"])


def project_folder_advance_ready(workspace, request, request_ref, report):
    rank = report["active_item_rank"]
    helper = delivery_helper(workspace)
    if request.get("transport_first") is not True:
        return helper["ranked_delivery_ready"](workspace, request_ref, rank)
    if rank < report["item_count"]:
        queue_item = request["items"][rank - 1]["queue_item_id"]
        intake, intake_ref = read_record(workspace, "_exchange/codex/intake/", queue_item, missing=True,
                                         max_bytes=MAX_LOCAL_INTAKE_BYTES)
        return bool(intake and intake.get("download_complete") is True and helper["validate_ranked_intake"](
            workspace, request_ref, rank, intake_ref, verify_bytes=False))
    return all(helper["ranked_delivery_ready"](workspace, request_ref, item_rank) for item_rank in range(1, rank + 1))


def current_desktop_review(workspace, request_id):
    from catalog_model import open_index
    from server import Draft, ROOT

    request, _ = read_record(workspace, REQUESTS, request_id)
    library = open_index()
    review = Draft(ROOT / "data" / "draft.sqlite3", library).saved_review(request, workspace)
    require(review is not None, "转存清单、资料版本或接收位置已变化，请重新核对。")
    return library, review


def desktop_action(workspace, request_id, action, expected_scope=None, *, item_rank=None):
    with local_desktop_job(workspace):
        active_rank = request_status(workspace, request_id).get("active_item_rank", 1)
        write_action(workspace, request_id, action, "working", item_rank=active_rank)
        try:
            if action == "reconcile_readback":
                latest = request_status(workspace, request_id)
                require(desktop_step(latest) == action and latest.get("scope_id") == expected_scope,
                        "只读回执状态已变化，请刷新。")
                current_desktop_review(workspace, request_id)
                reconcile = run_path(str(workspace / "_tools/dsh_readback_reconcile.py"))
                reconcile["record"](workspace, expected_scope)
                reconcile["release_settled_lock"](workspace, expected_scope)
                write_action(workspace, request_id, action, "finished", item_rank=active_rank)
                return
            if (workspace / DISPATCHES / ".active-dispatch.json").is_file():
                active = request_status(workspace, request_id)
                pending_task = active.get("scope_id") if action == "readback" else active.get("active_task_id")
                if pending_task:
                    run_path(str(workspace / "_tools/dsh_readback_reconcile.py"))["release_unforwarded_lock"](workspace, pending_task)
            dsh, status = ready_dsh(workspace, request_id, action, expected_scope)
            if action != "approve":
                current_desktop_review(workspace, request_id)
            if action == "readback":
                dsh.notify_readback(expected_scope or request_id + "-scope")
            if action == "continue_readback":
                dsh.notify_readback(publish_scope_successor(workspace, request_id, expected_scope, item_rank=item_rank))
            if action == "project_folder_readback":
                dsh.notify_readback(publish_scope_successor(workspace, request_id, expected_scope, project_folder=True))
            if action == "project_folder_approve":
                confirmed = perform_approval(workspace, request_id, lambda rows, caption, _: desktop_consent(rows, caption),
                                             channel="local_operator_dialog", expected_item_rank=active_rank,
                                             acquisition_scope="project_folder")
                if confirmed is None:
                    write_action(workspace, request_id, action, "cancelled", item_rank=active_rank)
                    return
            if action == "project_folder_dispatch":
                dispatch_project_folder(workspace, request_id)
            if action == "approve":
                confirmed = perform_approval(workspace, request_id, lambda rows, caption, _: desktop_consent(rows, caption),
                                             channel="local_operator_dialog")
                if confirmed is None:
                    write_action(workspace, request_id, action, "cancelled", item_rank=active_rank)
                    return
            if action == "dispatch":
                if status["mode"] == "paused":
                    dsh.change_route("enable", status["revision"], request_id, scope_for_request(workspace, request_id))
                dsh.notify_transfer(request_id)
        except Exception:
            write_action(workspace, request_id, action, "needs_review", item_rank=active_rank)
            raise
        write_action(workspace, request_id, action, "finished" if action in ("approve", "project_folder_approve") else "notified",
                     item_rank=active_rank)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "approve", "approve-head", "approve-project-folder", "dispatch-project-folder", "advance-project-folder",
                                           "approve-user-order", "refresh-elastic-scope", "check-continued-website-capacity",
                                           "source-preflight", "source-preflight-status",
                                           *("desktop-" + action for action in DESKTOP_ACTIONS)))
    parser.add_argument("request_id")
    parser.add_argument("scope_id", nargs="?")
    parser.add_argument("--item-rank", type=int)
    parser.add_argument("--policy-sha256")
    args = parser.parse_args(argv)
    from workspace_paths import BASE

    try:
        require(REQUEST_ID.fullmatch(args.request_id or "") is not None, "请求编号无效。")
        check_policy = args.action == "check-continued-website-capacity"
        require(bool(args.policy_sha256) == check_policy, "只读校验须指定容量规则指纹。")
        source_preflight = args.action in ("source-preflight", "source-preflight-status")
        require((args.item_rank is not None if source_preflight else
                 args.item_rank is None or args.action == "desktop-continue_readback"), "单项仅用于原申请续核。")
        scope_actions = ("refresh-elastic-scope", *("desktop-" + action for action in READBACK_ACTIONS))
        if args.scope_id and (args.action not in scope_actions or not SCOPE_ID.fullmatch(args.scope_id)):
            raise ValueError("只读核对任务无效。")
        if check_policy:
            require(re.fullmatch(r"[a-f0-9]{64}", args.policy_sha256), "容量规则指纹无效。")
            _, request_ref = read_record(BASE, REQUESTS, args.request_id)
            policy_ref = {"path": DECISIONS + args.request_id + "-elastic-capacity.json", "sha256": args.policy_sha256}
            policy = validate_elastic_capacity(BASE, request_ref, policy_ref)
            require(policy.get("destination_continuation_ref"), "本项没有核准的换目录容量规则。")
            result = {"destination_continuation_ref": policy["destination_continuation_ref"]}
        elif args.action == "status":
            result = request_status(BASE, args.request_id)
        elif args.action == "source-preflight-status":
            result = source_preflight_status(BASE, args.request_id, args.item_rank)
        elif args.action == "source-preflight":
            sys.path.insert(0, str(BASE / "_tools"))
            import dsh_dedicated

            with local_desktop_job(BASE) if os.name == "nt" else nullcontext():
                result = dispatch_source_preflight(BASE, args.request_id, args.item_rank, dsh_dedicated)
        elif args.action == "refresh-elastic-scope":
            require(args.scope_id is not None, "请指定当前原范围回执的任务编号。")
            _, capacity_policy = read_record(BASE, DECISIONS, args.request_id + "-elastic-capacity")
            with local_desktop_job(BASE) if os.name == "nt" else nullcontext():
                result = publish_scope_successor(BASE, args.request_id, args.scope_id, project_folder=True,
                                                 capacity_policy_ref=capacity_policy)
        elif args.action == "approve-user-order":
            _, batch_order = read_record(BASE, DECISIONS, args.request_id + "-user-work-order")
            with local_desktop_job(BASE) if os.name == "nt" else nullcontext():
                status = request_status(BASE, args.request_id)
                require(not batch_control_status(BASE, args.request_id)["paused"], "本批接续已暂停。")
                result = perform_approval(BASE, args.request_id, None, channel="codex_user_batch_order",
                                          expected_item_rank=status.get("active_item_rank", 1), acquisition_scope="project_folder",
                                          batch_order_ref=batch_order)
        elif args.action.startswith("desktop-"):
            desktop_action(BASE, args.request_id, args.action.removeprefix("desktop-"), args.scope_id, item_rank=args.item_rank)
            return
        elif args.action == "dispatch-project-folder":
            with local_desktop_job(BASE) if os.name == "nt" else nullcontext():
                result = dispatch_project_folder(BASE, args.request_id)
        elif args.action == "advance-project-folder":
            with local_desktop_job(BASE) if os.name == "nt" else nullcontext():
                result = advance_project_folder(BASE, args.request_id)
        else:
            require(sys.stdin.isatty() and sys.stdout.isatty(), "正式授权请由操作者在本机控制台输入。")

            def console_consent(rows, caption, phrase):
                print("\n".join([caption, *rows]))
                return input(f"同意以上范围请输入 {phrase}：") == phrase

            with local_desktop_job(BASE) if os.name == "nt" else nullcontext():
                approval_options = {}
                if args.action == "approve-head":
                    approval_options["expected_item_rank"] = 1
                if args.action == "approve-project-folder":
                    approval_options = {"expected_item_rank": request_status(BASE, args.request_id).get("active_item_rank", 1),
                                        "acquisition_scope": "project_folder"}
                result = perform_approval(BASE, args.request_id, console_consent, channel="local_operator_console",
                                          **approval_options)
            require(result is not None, "未收到明确确认。")
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    main()
