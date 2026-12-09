"""Validate V4 handoff evidence and select work without changing course identity."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
from runpy import run_path
import sys
from tempfile import NamedTemporaryFile
import unicodedata


ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}")
SHA = re.compile(r"[a-f0-9]{64}")
PROJECT_FOLDER = "project_folder"
LEGACY_SITES = {"wangzjk", "wangzjk.com", "site-wangzjk"}
MAX_RECORD_BYTES = 32 * 1024 * 1024
LEGACY_CONTROL_BINDING = ".runtime/dsh-worldanalysis/legacy-control-binding.json"
CONTROL_DECISIONS = ("_exchange", "control", "decisions")
CONTROL_TASKS = ("_exchange", "control", "tasks")
CONTROL_REQUESTS = ("_exchange", "control", "transfer-requests")
CONTROL_ACTIONS = ("_exchange", "control", "transfer-actions")
DSH_DISPATCHES = (".runtime", "v4-dsh-control-dispatches")
DSH_AUTHORIZATIONS = ("_exchange", "dsh", "authorizations")
DSH_RECEIPTS = ("_exchange", "dsh", "receipts")
DOWNLOAD_AUTHORIZATIONS = ("_exchange", "control", "download-authorizations")
DOWNLOAD_RECEIPTS = ("_exchange", "dsh", "download-receipts")
RANKED_DELIVERIES = ("_exchange", "codex", "ranked-deliveries")
COURSE_REGISTRY = "整理结果/.course-dispatch/分类索引.json"
COMMON = {
    "schema_version", "record_type", "record_id", "producer", "revision",
    "observed_at", "state", "execution_allowed",
}
PLAN_FIELDS = {
    "batch_id", "confirmation_seq", "confirmed_at", "authorization_ref",
    "order_mode", "order_revision", "selection_sha256", "items",
}
ITEM_FIELDS = {
    "queue_item_id", "resource_version_id", "site_id", "article_id", "source_id",
    "source_revision", "range_manifest_ref", "item_rank", "transfer_task_id",
}
CONFIRMATION_FIELDS = {
    "confirmation_actor", "batch_id", "confirmation_seq", "confirmed_at", "order_mode",
    "order_revision", "selection_sha256", "ordered_items_sha256",
}
INTAKE_FIELDS = {
    "batch_id", "queue_item_id", "resource_version_id", "source_id", "source_revision",
    "accepted_order_revision", "local_project_id", "source_folder", "range_manifest_ref",
    "files", "download_complete", "analysis_ready",
}
DSH_RANGE_FIELDS = {
    "article_id", "site_id", "resource_version_id", "article_revision", "recursive_evidence",
    "roots", "directories", "share_sha256", "destination",
}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def fields(value, expected, optional=()):
    require(isinstance(value, dict) and expected <= value.keys()
            and value.keys() <= expected | set(optional), "记录字段不符合契约")


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), "记录身份无效")


def positive(value):
    require(type(value) is int and value > 0, "记录顺位或修订无效")


def instant(value):
    require(isinstance(value, str), "交接时间无效")
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, "交接时间缺少时区")
    return parsed


def identity_revision(value):
    if type(value) is int:
        positive(value)
    else:
        identifier(value)


def fingerprint(value):
    require(isinstance(value, str) and SHA.fullmatch(value), "交接摘要无效")


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha_bytes(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8"))


def priority_article_keys(item, manifest=None):
    version, site, article, revision = (item.get(field) for field in (
        "resource_version_id", "site_id", "article_id", "article_revision"))
    yield version, site, article, revision
    share = re.fullmatch(r"src_([a-f0-9]{64})", item.get("source_id") or "")
    if (site != "wangzjk.com" or not manifest or not manifest.get("roots") or not share
            or version != "rv_" + digest(["unverified_article_reference", [site, article, [share[1]]]])):
        return
    roots = sorted([root["source_id"], root["name"], root["is_dir"], root["size"]]
                   for root in manifest["roots"])
    canonical = "rv_" + digest([share[1], "selected_roots_only", roots])
    yield canonical, site, article, revision


def relative(value):
    require(isinstance(value, str) and value and "\\" not in value and ":" not in value
            and "\x00" not in value, "交接相对路径无效")
    path = PurePosixPath(value)
    require(not path.is_absolute() and all(part not in ("", ".", "..") for part in value.split("/")),
            "交接路径超出许可范围")
    return path


def workspace_file(workspace, name):
    path = relative(name)
    current = workspace
    for part in path.parts:
        current = current / part
        require(not current.is_symlink() and not current.is_junction(), "交接路径含联接")
    return current


def no_duplicate_keys(pairs):
    value = dict(pairs)
    require(len(value) == len(pairs), "交接记录重复字段")
    return value


def read_json(path, ref=None):
    require(path.is_file() and path.stat().st_size <= MAX_RECORD_BYTES, "交接文件缺失或超出读取范围")
    with path.open("rb") as stream:
        data = stream.read(MAX_RECORD_BYTES + 1)
    require(len(data) <= MAX_RECORD_BYTES, "交接文件超出读取范围")
    if ref:
        require(sha_bytes(data) == ref["sha256"], "交接清单摘要已变")
    return json.loads(data, object_pairs_hook=no_duplicate_keys)


def record(value, expected, kind, producer, state, optional=()):
    fields(value, COMMON | expected, {"demo", "event_id", *optional})
    require(type(value["schema_version"]) is int and value["schema_version"] == 1
            and value["record_type"] == kind and value["producer"] == producer
            and value["state"] == state and value["execution_allowed"] is True
            and value.get("demo", False) is False, "交接记录未获生产接收")
    identifier(value["record_id"])
    if "event_id" in value:
        identifier(value["event_id"])
    positive(value["revision"])
    instant(value["observed_at"])


def reference(ref):
    fields(ref, {"path", "sha256"})
    path = relative(ref["path"])
    require(path.parts[:2] == ("_exchange", "dsh") and len(path.parts) > 3
            and path.suffix == ".json", "资料清单不在 DSH 记录目录")
    fingerprint(ref["sha256"])


def selection_sha(items):
    frozen = [{k: v for k, v in item.items() if k != "item_rank"}
              for item in sorted(items, key=lambda item: item["queue_item_id"])]
    return digest(frozen)


def ordered_items_sha(items):
    return digest([{"queue_item_id": item["queue_item_id"], "item_rank": item["item_rank"]}
                   for item in sorted(items, key=lambda item: item["item_rank"])])


def authorization_reference(ref):
    protocol_reference(ref, DSH_AUTHORIZATIONS, CONTROL_DECISIONS)


def protocol_reference(ref, *parents):
    fields(ref, {"path", "sha256"})
    path = relative(ref["path"])
    require(path.parts[:-1] in parents and path.suffix == ".json", "确认凭据不在指定交接目录")
    fingerprint(ref["sha256"])


def v4_policy_path(workspace):
    path = workspace_file(workspace, "_ingest/wangzjk-to-pan/v4-confirmed.py")
    for directory in (path.parent, path.parent / "v4-review"):
        source = str(directory)
        if source not in sys.path:
            sys.path.insert(0, source)
    return path


def legacy_control_session(workspace):
    """Read the installed legacy coordinator binding, never an identity chosen by a handoff."""
    location = workspace_file(workspace, LEGACY_CONTROL_BINDING)
    if not location.exists():
        return None
    policy = run_path(str(v4_policy_path(workspace)))
    binding = policy["legacy_control_binding"](workspace)
    return binding["primary_session_id"] if binding else None


def validate_plan(plan):
    record(plan, PLAN_FIELDS, "confirmed_plan", "dsh", "confirmed",
           ("batch_rank", "global_order_locked", "confirmation_task_ref", "acquisition_scope"))
    if "acquisition_scope" in plan:
        require(plan["acquisition_scope"] == PROJECT_FOLDER and "confirmation_task_ref" in plan,
                "母文件夹取得范围缺少正式确认凭据")
    positive(plan["order_revision"])
    require(plan["record_id"] == plan["batch_id"] and plan["revision"] == plan["order_revision"]
            and plan["order_mode"] in ("ready_ordered", "strict"), "计划身份、修订或顺序模式无效")
    authorization_reference(plan["authorization_ref"])
    positive(plan["confirmation_seq"])
    require(instant(plan["confirmed_at"]) <= instant(plan["observed_at"]), "确认晚于记录时间")
    if "batch_rank" in plan:
        positive(plan["batch_rank"])
    if "global_order_locked" in plan:
        require(type(plan["global_order_locked"]) is bool
                and plan["global_order_locked"] == ("batch_rank" in plan), "全局锁定状态与批次顺位不一致")
    items = plan["items"]
    require(isinstance(items, list) and items, "确认计划没有资料")
    for item in items:
        fields(item, ITEM_FIELDS, {"previous_cloud_root_id", "article_revision", "receive_target"})
        for key in ITEM_FIELDS - {"source_revision", "range_manifest_ref", "item_rank"}:
            identifier(item[key])
        if "previous_cloud_root_id" in item:
            identifier(item["previous_cloud_root_id"])
        if "article_revision" in item:
            identity_revision(item["article_revision"])
        if "receive_target" in item:
            require(isinstance(item["receive_target"], str) and item["receive_target"].startswith("/"),
                    "确认收件目录无效")
            relative(item["receive_target"][1:])
        identity_revision(item["source_revision"])
        positive(item["item_rank"])
        reference(item["range_manifest_ref"])
    require(sorted(item["item_rank"] for item in items) == list(range(1, len(items) + 1)),
            "确认计划项的顺位缺失或重复")
    for key in ("queue_item_id", "resource_version_id", "transfer_task_id"):
        require(len({item[key] for item in items}) == len(items), "确认计划存在重复资料或任务")
    require(plan["selection_sha256"] == selection_sha(items), "冻结选择范围的摘要不一致")
    if "confirmation_task_ref" in plan:
        protocol_reference(plan["confirmation_task_ref"], CONTROL_TASKS)


def scope_lineage(workspace, request_ref, scope_ref):
    """Verify the frozen scope is on the original request's persisted chain."""
    request_id = PurePosixPath(request_ref["path"]).stem
    initial_id = request_id + "-scope"
    scope_id = initial_id
    pinned_scope = None
    seen = set()
    while True:
        require(scope_id not in seen, "原申请的续核记录有循环")
        seen.add(scope_id)
        scope_path = "/".join((*CONTROL_TASKS, scope_id + ".json"))
        if scope_ref["path"] == scope_path:
            require(pinned_scope is None or pinned_scope == scope_ref, "范围回执与已登记的续核任务摘要不一致")
            return scope_id != initial_id
        link_path = "/".join((*CONTROL_ACTIONS, scope_id + "-next.json"))
        link_file = workspace_file(workspace, link_path)
        require(link_file.is_file(), "范围回执未对应原申请的续核任务")
        link = read_json(link_file)
        require(isinstance(link, dict), "原申请的续核记录格式无效")
        previous_scope = link.get("previous_scope_ref")
        previous_receipt = link.get("previous_receipt_ref")
        following_scope = link.get("next_scope_ref")
        protocol_reference(previous_scope, CONTROL_TASKS)
        protocol_reference(previous_receipt, DSH_RECEIPTS)
        protocol_reference(following_scope, CONTROL_TASKS)
        require(link.get("request_ref") == request_ref and previous_scope["path"] == scope_path
                and previous_receipt["path"] == "/".join((*DSH_RECEIPTS, scope_id + ".json"))
                and (pinned_scope is None or pinned_scope == previous_scope), "原申请的续核记录不一致")
        earlier = read_json(workspace_file(workspace, scope_path), previous_scope)
        readback = read_json(workspace_file(workspace, previous_receipt["path"]), previous_receipt)
        require(isinstance(earlier, dict) and isinstance(earlier.get("inputs"), dict) and isinstance(readback, dict)
                and earlier.get("task_id") == scope_id and earlier.get("execution_allowed") is False
                and earlier.get("authorization_ref") is None
                and earlier["inputs"].get("transfer_request_ref") == request_ref
                and readback.get("record_type") == "dsh_receipt" and readback.get("producer") == "dsh"
                and readback.get("execution_allowed") is False and readback.get("task_id") == scope_id
                and readback.get("task_sha256") == previous_scope["sha256"],
                "原申请的前一核对任务或回执不一致")
        scope_id = initial_id + "-" + digest([request_ref, previous_scope, previous_receipt])[:24]
        require(following_scope["path"] == "/".join((*CONTROL_TASKS, scope_id + ".json")), "原申请的续核任务身份不一致")
        pinned_scope = following_scope


def ranked_transfer_id(request_id, rank):
    return "transfer-" + digest(["ranked-transfer", request_id, rank])[:40]


def validate_ranked_request_item(workspace, request, task, decision, plan, scope, proof, *, successor):
    """Validate a singleton plan at its original ordinal after prior signed delivery."""
    rank = task["inputs"].get("request_item_rank")
    approved_rank = decision.get("request_item_rank")
    scope_rank = scope["inputs"].get("item_rank")
    request_id = request["record_id"]
    requested = request["items"]
    project_folder = plan.get("acquisition_scope") == PROJECT_FOLDER
    transport_first = request.get("transport_first") is True
    require(type(rank) is int and 1 <= rank <= len(requested) and (rank == 1 or project_folder),
            "单件转存的原申请顺位无效")
    child_id = ranked_transfer_id(request_id, rank)
    channels = {"local_operator_console:" + child_id}
    if project_folder:
        channels.add("local_operator_dialog:" + child_id)
    task_inputs = task["inputs"]
    if "batch_order_ref" in task_inputs or "batch_order_ref" in decision:
        order_ref = task_inputs.get("batch_order_ref")
        require(transport_first and project_folder and order_ref == decision.get("batch_order_ref"),
                "原批次的用户委托与本次正式任务不一致")
        protocol_reference(order_ref, CONTROL_DECISIONS)
        v4_policy_path(workspace)
        from batch_work_order import validate_user_batch_order

        channels = {validate_user_batch_order(workspace, task_inputs["transfer_request_ref"], order_ref, rank)}
    items = plan["items"]
    require((successor or transport_first and project_folder and rank == 1)
            and all(type(value) is int and value == rank for value in (approved_rank, scope_rank))
            and re.fullmatch(r"transfer-[a-f0-9]{40}", request_id)
            and request.get("order_mode") == decision.get("order_mode") == plan.get("order_mode") == "strict"
            and task["task_id"] == decision.get("batch_id") == plan.get("batch_id") == child_id
            and task.get("execution_allowed") is True
            and decision.get("user_message_reference") in channels
            and len(items) == 1,
            "单件授权须对应原申请的当前顺位及其实际续核任务")
    continuation = "previous_intake_ref" if transport_first else "previous_delivery_ref"
    incompatible = "previous_delivery_ref" if transport_first else "previous_intake_ref"
    scope_inputs = scope["inputs"]
    if len(requested) == 1:
        group_id = request.get("acquisition_group_id")
        request_ref = task_inputs.get("transfer_request_ref")
        require(group_id is not None and transport_first and rank == 1 and project_folder
                and task_inputs.get("acquisition_scope") == decision.get("acquisition_scope") == PROJECT_FOLDER
                and request_ref == decision.get("transfer_request_ref") == scope_inputs.get("transfer_request_ref"),
                "单件授权须对应原申请的当前顺位及其实际续核任务")
        protocol_reference(request_ref, CONTROL_REQUESTS)
        v4_policy_path(workspace)
        from grouped_acquisition import bound_group

        group, _ = bound_group(workspace, group_id)
        require(any(member == request and ref == request_ref
                    for member, ref in zip(group["requests"], group["request_refs"], strict=True)),
                "单项原申请与冻结取得组成员不一致")
    previous_ref = scope_inputs.get(continuation)
    require(previous_ref == task_inputs.get(continuation) == decision.get(continuation)
            and all(incompatible not in document for document in (scope_inputs, task_inputs, decision))
            and (previous_ref is None) == (rank == 1), "上项完成凭据与当前续核不一致")
    if previous_ref is not None:
        request_ref = task_inputs["transfer_request_ref"]
        if transport_first:
            validate_ranked_intake(workspace, request_ref, rank - 1, previous_ref, verify_bytes=False)
        else:
            validate_ranked_delivery(workspace, request_ref, rank - 1, previous_ref)
    original, picked = requested[rank - 1], items[0]
    identity = ("queue_item_id", "resource_version_id", "site_id", "article_id", "article_revision")
    require(type(original.get("item_rank")) is int and original["item_rank"] == rank
            and type(picked.get("item_rank")) is int and picked["item_rank"] == 1
            and all(original.get(key) == picked.get(key) for key in identity)
            and original.get("source_revision") in (None, picked["source_revision"])
            and picked.get("transfer_task_id") == f"{request_id}-{rank}",
            "单件转存与原申请当前顺位的资料版本不一致")
    observations = proof.get("item_results")
    require(isinstance(observations, list) and len(observations) == 1 and isinstance(observations[0], dict),
            "单件转存缺少唯一的同版资料观察")
    observed = observations[0]
    require(type(observed.get("item_rank")) is int and observed["item_rank"] == rank
            and all(observed.get(key) == picked.get(key) for key in ("article_id", "resource_version_id"))
            and not any(observed.get(key) is True for key in ("security_verification_visible", "login_required", "site_rejection_visible"))
            and proof.get("account_matches") is True and proof.get("target_readback_verified") is True
            and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0,
            "单件转存回执未核定原申请当前顺位的同版文件范围")
    if project_folder:
        manifest_ref = picked["range_manifest_ref"]
        manifest = read_json(workspace_file(workspace, manifest_ref["path"]), manifest_ref)
        validate_project_folder_range(picked, manifest)
        capacity_records = (manifest, scope_inputs, task_inputs, decision, proof)
        if any("capacity_policy_ref" in record for record in capacity_records):
            policy_ref = manifest.get("capacity_policy_ref")
            require(policy_ref is not None and all(record.get("capacity_policy_ref") == policy_ref for record in capacity_records),
                    "母文件夹容量政策引用与原申请的正式范围不一致")
            v4_policy_path(workspace)
            from transfer_requests import validate_elastic_capacity

            validate_elastic_capacity(workspace, task_inputs["transfer_request_ref"], policy_ref)
        browser = proof.get("browser_binding")
        require(scope["inputs"].get("acquisition_scope") == proof.get("acquisition_scope") == PROJECT_FOLDER
                and observed.get("project_folder_visible") is True
                and type(observed.get("root_count")) is int and observed["root_count"] == 1
                and observed.get("source_root_id") == manifest["roots"][0]["source_id"]
                and observed.get("size_evidence") == manifest["size_evidence"]
                and observed.get("canonical_share_sha256") == manifest["share_sha256"]
                and isinstance(browser, dict) and isinstance(browser.get("panTab"), str) and browser["panTab"]
                and observed.get("browser_tab_id") == browser["panTab"], "母文件夹的单项实际核对与确认范围不一致")
    else:
        require(observed.get("share_file_list_visible") is True, "单件转存未核定同版文件列表")


def dedicated_control_proof(workspace, task, decision, plan):
    inputs = task["inputs"]
    request_ref = inputs.get("transfer_request_ref")
    receipt_ref = inputs.get("scope_receipt_ref")
    session = task.get("target_session_id")
    require(task.get("target_role") == "dedicated_dsh" and isinstance(session, str)
            and re.fullmatch(r"session-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", session)
            and session != legacy_control_session(workspace) and session == decision.get("target_session_id")
            and (decision.get("user_message_reference") in {
                "local_operator_console:" + task["task_id"], "local_operator_dialog:" + task["task_id"]}
                or plan.get("acquisition_scope") == PROJECT_FOLDER and inputs.get("batch_order_ref") is not None)
            and request_ref == decision.get("transfer_request_ref")
            and receipt_ref == decision.get("scope_receipt_ref"),
            "专用 DSH 与本机当次授权未正确绑定")
    protocol_reference(request_ref, CONTROL_REQUESTS)
    protocol_reference(receipt_ref, DSH_RECEIPTS)
    request = read_json(workspace_file(workspace, request_ref["path"]), request_ref)
    receipt = read_json(workspace_file(workspace, receipt_ref["path"]), receipt_ref)
    require(isinstance(request, dict) and isinstance(receipt, dict), "专用 DSH 当次申请或回执格式无效")
    scope_id = PurePosixPath(receipt_ref["path"]).stem
    scope_path = "/".join((*CONTROL_TASKS, scope_id + ".json"))
    scope_ref = {"path": scope_path, "sha256": receipt.get("task_sha256")}
    protocol_reference(scope_ref, CONTROL_TASKS)
    successor = scope_lineage(workspace, request_ref, scope_ref)
    scope = read_json(workspace_file(workspace, scope_path), scope_ref)
    dispatch_files = [workspace_file(workspace, "/".join((*DSH_DISPATCHES, scope_id + "." + suffix + ".json")))
                      for suffix in ("attempt", "accepted")]
    if successor or request.get("transport_first") is True or any(path.exists() for path in dispatch_files):
        for path in dispatch_files:
            dispatch = read_json(path)
            require(isinstance(dispatch, dict) and dispatch.get("taskId") == scope_id and dispatch.get("sha256") == scope_ref["sha256"]
                    and dispatch.get("sessionId") == session and dispatch.get("kind") == "dedicated_transfer_readback"
                    and (path == dispatch_files[0] or dispatch.get("accepted") is True),
                    "专用 DSH 未接收这份续核任务")
    result = receipt.get("result")
    require(isinstance(scope, dict) and isinstance(scope.get("inputs"), dict) and isinstance(result, dict)
            and isinstance(result.get("dedicated_transfer_readback"), dict), "专用 DSH 当次范围任务或结果格式无效")
    proof = result["dedicated_transfer_readback"]
    ranked = "request_item_rank" in inputs or "request_item_rank" in decision
    require(scope.get("record_type") == "control_task" and scope.get("producer") == "codex-control"
            and scope.get("target_role") == "dedicated_dsh" and scope.get("execution_allowed") is False
            and scope.get("authorization_ref") is None and scope.get("task_id") == scope_id
            and scope["inputs"].get("kind") == "dedicated_transfer_readback"
            and scope["inputs"].get("transfer_request_ref") == request_ref
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("execution_allowed") is False and receipt.get("session_id") == session
            and receipt.get("task_id") == scope_id and receipt.get("state") == ("needs_followup" if ranked else "ready_for_review")
            and request.get("record_type") == "transfer_request"
            and request.get("record_id") == PurePosixPath(request_ref["path"]).stem
            and request.get("execution_allowed") is False and proof.get("transfer_request_ref") == request_ref
            and proof.get("range_manifests") == [item["range_manifest_ref"] for item in plan["items"]],
            "专用 DSH 当次范围回执不一致")
    requested = request.get("items")
    require(isinstance(requested, list) and all(isinstance(item, dict) for item in requested), "原申请的资料范围无效")
    if ranked:
        validate_ranked_request_item(workspace, request, task, decision, plan, scope, proof, successor=successor)
    else:
        require(task["task_id"] == request["record_id"] and "item_rank" not in scope["inputs"]
                and "acquisition_scope" not in plan,
                "专用 DSH 当次申请和正式任务身份不一致")
    identity_keys = ("queue_item_id", "resource_version_id", "site_id", "article_id", "article_revision")
    for item in plan["items"]:
        originals = [row for row in requested if all(row.get(key) == item.get(key) for key in identity_keys)]
        require(len(originals) == 1 and (not originals[0].get("source_id") or originals[0]["source_id"] == item["source_id"]),
                "续核范围中的资源或版本与原申请不一致")
    target = request.get("receive_target")
    require(isinstance(target, str) and target == inputs.get("receive_target") == decision.get("receive_target")
            == proof.get("target") and all(item.get("receive_target") == target for item in plan["items"]),
            "专用 DSH 当次收件目录不一致")


def control_proof(workspace, plan, confirmation):
    """Read through the standalone DSH receipt to the actual Codex user decision."""
    task_ref = plan.get("confirmation_task_ref")
    decision_ref = confirmation.get("control_decision_ref")
    require(task_ref is not None and decision_ref is not None
            and confirmation["producer"] == "dsh-ui"
            and confirmation.get("confirmation_channel") == "codex_control_record_of_actual_user_reply",
            "独立确认渠道缺少原始控制证据")
    protocol_reference(decision_ref, CONTROL_DECISIONS)
    task = read_json(workspace_file(workspace, task_ref["path"]), task_ref)
    decision = read_json(workspace_file(workspace, decision_ref["path"]), decision_ref)
    task_id = PurePosixPath(task_ref["path"]).stem
    require(isinstance(task, dict) and task.get("schema_version") == 1
            and task.get("record_type") == "control_task" and task.get("producer") == "codex-control"
            and task.get("state") == "ready" and task.get("plan_version") == "V4"
            and task.get("task_id") == task_id and task.get("demo", False) is False
            and task.get("execution_allowed", True) is True
            and task.get("authorization_ref") == decision_ref
            and isinstance(task.get("inputs"), dict), "原 DSH 控制任务未绑定实际用户决定")
    require(isinstance(decision, dict) and decision.get("schema_version") == 1
            and decision.get("record_type") == "user_confirmation" and decision.get("producer") == "codex-control"
            and decision.get("state") == "confirmed" and decision.get("execution_allowed") is True
            and decision.get("demo", False) is False and decision.get("confirmation_actor") == "user"
            and decision.get("authorized_task_id") == task_id
            and decision.get("operation") == "one_bounded_normal_baidu_ui_transfer_batch"
            and isinstance(decision.get("user_message_reference"), str)
            and 1 <= len(decision["user_message_reference"].strip()) <= 250,
            "原始用户决定没有授权当前任务")
    if decision.get("direct_reply") is not None:
        session = task.get("target_session_id")
        require(task["inputs"].get("kind") == "confirmed_transfer" and task.get("target_role") == "dedicated_dsh"
                and isinstance(session, str) and re.fullmatch(r"session-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", session)
                and session != legacy_control_session(workspace) and session == decision.get("target_session_id"),
                "专用 DSH 与本机当次授权未正确绑定")
        # The live executor freezes the user's direct reply and authenticates its
        # scope, retained admission and capacity basis. Reuse that same verifier
        # at the originally recorded activation time when consuming saved work.
        policy = run_path(str(v4_policy_path(workspace)))
        rebuilt, approved, proof, _ = policy["build_artifacts"](
            task_ref, root=workspace, clock=instant(decision.get("scope_activation_at")),
            expected_session=session, reconstruct_saved=True)
        relative_plan = f"_exchange/dsh/plans/{plan['batch_id']}.json"
        require(proof == evidence_file(workspace, relative_plan)
                and rebuilt == plan and approved == confirmation, "已转存计划或用户授权与原正式任务不一致")
        return True
    if task["inputs"].get("kind") == "confirmed_transfer":
        dedicated_control_proof(workspace, task, decision, plan)
    else:
        legacy_session = legacy_control_session(workspace)
        require(legacy_session is not None and task.get("target_session_id") == legacy_session
                and all("receive_target" not in item for item in plan["items"]),
                "旧执行任务与历史 DSH 绑定不一致")
    keys = ("batch_id", "confirmation_seq", "confirmed_at", "order_mode", "order_revision",
            "selection_sha256", "ordered_items_sha256", "batch_rank", "global_order_locked")
    require(all(confirmation.get(key) == decision.get(key) for key in keys)
            and decision.get("revision") == plan["order_revision"]
            and decision.get("reacquire_queue_item_ids", []) == confirmation.get("reacquire_queue_item_ids", []),
            "独立确认回执与原始用户决定内容不同")
    selection_ref = task["inputs"].get("frozen_selection_ref")
    require(selection_ref == decision.get("frozen_selection_ref"), "任务与用户决定锁定的选择不同")
    protocol_reference(selection_ref, CONTROL_DECISIONS)
    selection = read_json(workspace_file(workspace, selection_ref["path"]), selection_ref)
    require(isinstance(selection, dict) and selection.get("schema_version") == 1
            and selection.get("record_type") == "frozen_transfer_selection"
            and selection.get("state") == "frozen" and selection.get("demo", False) is False
            and all(selection.get(key) == confirmation.get(key) for key in (
                "batch_id", "order_mode", "order_revision", "selection_sha256", "ordered_items_sha256",
                "batch_rank", "global_order_locked"))
            and selection.get("items") == plan["items"],
            "冻结选择的资料、版本或顺序已经变化")
    require(all(value.get("acquisition_scope") == plan.get("acquisition_scope")
                for value in (task["inputs"], decision, selection, confirmation)), "母文件夹取得范围与确认凭据不一致")
    return False


def check_confirmation(workspace, plan):
    validate_plan(plan)
    ref = plan["authorization_ref"]
    confirmation = read_json(workspace_file(workspace, ref["path"]), ref)
    require(isinstance(confirmation, dict) and confirmation.get("producer") in ("dsh-ui", "codex-control"),
            "授权证据来源无效")
    record(confirmation, CONFIRMATION_FIELDS, "user_confirmation", confirmation["producer"],
           "confirmed", ("batch_rank", "global_order_locked", "reacquire_queue_item_ids",
                         "confirmation_channel", "control_decision_ref", "acquisition_scope"))
    shared = CONFIRMATION_FIELDS - {"ordered_items_sha256", "confirmation_actor"}
    require(confirmation["confirmation_actor"] == "user"
            and all(confirmation[key] == plan[key] for key in shared)
            and confirmation.get("batch_rank") == plan.get("batch_rank")
            and ("global_order_locked" not in confirmation or
                 confirmation["global_order_locked"] is plan.get("global_order_locked"))
            and confirmation["revision"] == plan["order_revision"]
            and instant(plan["confirmed_at"]) <= instant(confirmation["observed_at"]) <= instant(plan["observed_at"])
            and confirmation["ordered_items_sha256"] == ordered_items_sha(plan["items"]),
            "实际用户确认与计划身份、范围或顺序不一致")
    reacquire = confirmation.get("reacquire_queue_item_ids", [])
    require(isinstance(reacquire, list) and all(isinstance(value, str) for value in reacquire)
            and len(set(reacquire)) == len(reacquire)
            and set(reacquire) <= {item["queue_item_id"] for item in plan["items"]},
            "重新获取授权超出本批选择项")
    if ("confirmation_task_ref" in plan or "confirmation_channel" in confirmation
            or "control_decision_ref" in confirmation):
        require(confirmation["record_id"] == PurePosixPath(ref["path"]).stem
                and PurePosixPath(ref["path"]).parts[:-1] == DSH_AUTHORIZATIONS,
                "独立确认回执身份与实际凭据文件不同")
        if not control_proof(workspace, plan, confirmation):
            for item in plan["items"]:
                mode, _ = load_range(workspace, item, require_dsh=True)
                require((mode == "selected_roots_only") == (plan.get("acquisition_scope") == PROJECT_FOLDER),
                        "母文件夹清单与正式取得范围不一致")
    return set(reacquire)


def files_by_path(rows, *, local=False):
    require(isinstance(rows, list), "文件清单不是列表")
    files = {}
    for row in rows:
        fields(row, {"file", "bytes", "mtime_ns"} if local else {"file", "bytes"})
        path = normalized_file(row["file"])
        require(path not in files and type(row["bytes"]) is int and row["bytes"] >= 0,
                "文件清单路径重复或长度无效")
        if local:
            require(type(row["mtime_ns"]) is int and row["mtime_ns"] >= 0, "本地文件时间无效")
        files[path] = row["bytes"]
    return files


def normalized_file(value):
    return unicodedata.normalize("NFC", relative(value).as_posix()).casefold()


def validate_intake(intake):
    record(intake, INTAKE_FIELDS, "local_intake", "codex-course", "matched",
           ("download_authorization_ref", "download_receipt_ref", "observed_names"))
    require(intake["record_id"] == intake["queue_item_id"], "本地收件身份无效")
    for key in ("batch_id", "resource_version_id", "local_project_id", "source_id"):
        identifier(intake[key])
    identity_revision(intake["source_revision"])
    positive(intake["accepted_order_revision"])
    reference(intake["range_manifest_ref"])
    relative(intake["source_folder"])
    require(all(type(intake[key]) is bool for key in ("download_complete", "analysis_ready")),
            "本地下载和就绪状态无效")
    files_by_path(intake["files"], local=True)
    authorization = intake.get("download_authorization_ref")
    receipt = intake.get("download_receipt_ref")
    require((authorization is None) == (receipt is None), "下载实收缺少完整的绑定凭据")
    if authorization is not None:
        protocol_reference(authorization, DOWNLOAD_AUTHORIZATIONS)
        protocol_reference(receipt, DOWNLOAD_RECEIPTS)
        task_id = PurePosixPath(authorization["path"]).stem
        receipt_id = PurePosixPath(receipt["path"]).stem
        require(receipt_id == task_id or re.fullmatch(re.escape(task_id) + r"-[0-9]{6}", receipt_id),
                "下载授权和回执身份不一致")
    if "observed_names" in intake:
        names = intake["observed_names"]
        fields(names, {"strength", "mother", "children"})
        require(receipt is not None and names["strength"] == "weak" and names["children"] == "local_received_paths"
                and len(relative(names["mother"]).parts) == 1, "收件名称标记必须来自实际转存和本地来件")


def download_verifier(workspace, transfer_ref):
    protocol_reference(transfer_ref, CONTROL_TASKS)
    task = read_json(workspace_file(workspace, transfer_ref["path"]), transfer_ref)
    verifier_path = workspace_file(workspace, "_tools/dsh_download_receipt.py")
    v4_policy_path(workspace)
    verifier = run_path(str(verifier_path))["verify_download_receipt"]
    return verifier, task["target_session_id"]


def download_evidence(workspace, transfer_ref):
    directory = workspace_file(workspace, "/".join(DOWNLOAD_AUTHORIZATIONS))
    if not directory.exists():
        return {}
    verifier, session = download_verifier(workspace, transfer_ref)
    task = read_json(workspace_file(workspace, transfer_ref["path"]), transfer_ref)
    request_ref = (task.get("inputs") or {}).get("transfer_request_ref")
    complete_required = False
    if request_ref:
        protocol_reference(request_ref, CONTROL_REQUESTS)
        request = read_json(workspace_file(workspace, request_ref["path"]), request_ref)
        complete_required = request.get("acquisition_group_id") is not None
    matches = {}
    receipt_directory = workspace_file(workspace, "/".join(DOWNLOAD_RECEIPTS))
    for path in sorted(directory.glob("*.json")):
        name = path.relative_to(workspace).as_posix()
        try:
            auth_path = workspace_file(workspace, name)
            with auth_path.open("rb") as stream:
                raw = stream.read(65_537)
            require(len(raw) <= 65_536, "下载授权记录超长")
            auth = json.loads(raw, object_pairs_hook=no_duplicate_keys)
            require(type(auth) is dict, "下载授权记录格式无效")
            if auth.get("transfer_task_ref") != transfer_ref:
                continue
            launch = {"path": name, "sha256": sha_bytes(raw)}
            args = {"authorization_ref": launch, "transfer_task_ref": transfer_ref, "expected_session": session}
            result = verifier(workspace, **args)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        receipt = None
        try:
            versions = sorted(entry.name for entry in receipt_directory.glob(path.stem + "-*.json")
                              if re.fullmatch(re.escape(path.stem) + r"-[0-9]{6}\.json", entry.name))
            receipt_name = "/".join((*DOWNLOAD_RECEIPTS, versions[-1] if versions else path.name))
            receipt_path = workspace_file(workspace, receipt_name)
            if receipt_path.is_file():
                with receipt_path.open("rb") as stream:
                    received = stream.read(8_388_609)
                require(len(received) <= 8_388_608, "下载回执记录超长")
                receipt = {"path": receipt_name, "sha256": sha_bytes(received)}
                result = verifier(workspace, **args, receipt_ref=receipt)
        except (OSError, ValueError, KeyError, TypeError):
            result["state"] = "needs_review"
        item_id = result["queue_item_id"]
        prior = matches.get(item_id)
        if prior:
            prior.update(state="needs_review", download_complete=False,
                         extra_reserved_folders=[*prior.get("extra_reserved_folders", []), result["source_folder"]])
            continue
        matches[item_id] = {**result, "download_authorization_ref": launch, "download_receipt_ref": receipt,
                            "complete_group_download_required": complete_required}
    return matches


def stable_download_files(result):
    """The verified local scope, regardless of whether the whole source arrived."""
    if result.get("complete_group_download_required") and result.get("download_complete") is not True:
        return {}
    if (result.get("state") not in {"bytes_verified", "partial", "awaiting_evidence"}
            or not result.get("files") or type(result.get("download_complete")) is not bool
            or result["download_complete"] != (result["state"] == "bytes_verified")
            or (result.get("stable_scope_verified") is not True and not result["download_complete"])):
        return {}
    metadata_fields = {"file", "bytes", "mtime_ns"}
    metadata = []
    for row in result["files"]:
        fields(row, metadata_fields, {"sha256"})
        if "sha256" in row:
            fingerprint(row["sha256"])
        metadata.append({key: row[key] for key in metadata_fields})
    files_by_path(metadata, local=True)
    return {row["file"]: (row["bytes"], row["mtime_ns"]) for row in metadata}


def observed_download_names(result):
    roots = result.get("target_roots")
    if result.get("acquisition_scope") != PROJECT_FOLDER or not isinstance(roots, dict) or len(roots) != 1:
        return None
    name = next(iter(roots))
    require(len(relative(name).parts) == 1, "转存后母文件夹显示名无效")
    return {"strength": "weak", "mother": name, "children": "local_received_paths"}


def require_full_publication_scope(workspace, source, files, scope_status):
    if scope_status != "完整验收" or not source.is_relative_to(workspace / "分析目标下载地址"):
        return
    registry = workspace_file(workspace, COURSE_REGISTRY)
    if not registry.is_file():
        return
    folder = source.relative_to(workspace).as_posix()
    matches = [intake for intake in read_json(registry).get("v4_handoff", {}).get("intakes", {}).values()
               if intake.get("source_folder") == folder]
    if not matches:
        return
    require(len(matches) == 1, "正式课程原件对应多个来件身份")
    intake = matches[0]
    validate_intake(intake)
    actual = read_json(workspace_file(workspace, f"_exchange/codex/intake/{intake['record_id']}.json"))
    require(actual == intake, "正式课程的实收凭据已变化，请重新核对")
    require(intake["download_complete"] is True, "整项目录尚有范围待收，请按实收范围验收并注明缺口")
    incoming = files_by_path(intake["files"], local=True)
    prepared = {row["file"]: row["bytes"] for row in files}
    require(incoming == files_by_path([{"file": name, "bytes": size} for name, size in prepared.items()]),
            "工作包尚未纳入正式实收的全部原件，请从同一项目继续补件")


def verify_intake_download(workspace, plan, item, intake):
    return _verify_intake_download(workspace, plan, item, intake)


@contextmanager
def catalog_intake_verifier(workspace):
    """Share read-only journal validation for one catalog projection."""
    policy = run_path(str(v4_policy_path(workspace)))
    journal = policy["Journal"](workspace / "_ingest/wangzjk-to-pan/state")
    read_scope = getattr(journal, "catalog_read_operations", None)
    if read_scope is None:
        yield verify_intake_download
        return
    with read_scope() as read_only_journal:
        def verify(candidate_workspace, plan, item, intake):
            require(candidate_workspace == workspace, "教材目录的核验范围已变化")
            return _verify_intake_download(workspace, plan, item, intake, journal=read_only_journal)

        yield verify


def _verify_intake_download(workspace, plan, item, intake, *, journal=None):
    reference = plan["confirmation_task_ref"]
    verifier, session = download_verifier(workspace, reference)
    options = {"journal": journal} if journal is not None else {}
    result = verifier(workspace, authorization_ref=intake["download_authorization_ref"],
                      receipt_ref=intake["download_receipt_ref"], transfer_task_ref=reference,
                      expected_session=session, **options)
    observed = stable_download_files(result)
    require(observed and result["download_complete"] == intake["download_complete"]
            and result["queue_item_id"] == item["queue_item_id"]
            and result["source_folder"] == intake["source_folder"]
            and result["source_revision"] == item["source_revision"]
            and result["range_manifest_ref"] == item["range_manifest_ref"],
            "下载回执与当前正式收件不一致")
    expected = {file["file"]: (file["bytes"], file["mtime_ns"]) for file in intake["files"]}
    require(observed == expected, "下载文件已变化，先核对当前实际收件")
    if "observed_names" in intake:
        require(observed_download_names(result) == intake["observed_names"], "收件名称标记与实际转存显示不一致")
    return result


def ranked_item_reference(workspace, request_ref, rank):
    protocol_reference(request_ref, CONTROL_REQUESTS)
    request_id = PurePosixPath(request_ref["path"]).stem
    request = read_json(workspace_file(workspace, request_ref["path"]), request_ref)
    require(re.fullmatch(r"transfer-[a-f0-9]{40}", request_id)
            and request.get("record_id") == request_id and request.get("record_type") == "transfer_request"
            and request.get("order_mode") == "strict" and request.get("execution_allowed") is False
            and type(rank) is int and 1 <= rank <= len(request["items"]), "顺序交付记录不属于该原申请")
    item = request["items"][rank - 1]
    require(type(item["item_rank"]) is int and item["item_rank"] == rank, "原申请的交付顺位已变化")
    relative = "/".join((*RANKED_DELIVERIES, f"{request_id}-rank-{rank}.json"))
    return item, ranked_transfer_id(request_id, rank), relative, request.get("transport_first") is True


def evidence_file(workspace, path):
    path = workspace_file(workspace, path)
    require(path.is_file() and path.stat().st_size <= MAX_RECORD_BYTES, "缺少可验证的交付凭据文件")
    with path.open("rb") as stream:
        raw = stream.read(MAX_RECORD_BYTES + 1)
    require(len(raw) <= MAX_RECORD_BYTES, "交付凭据文件超出读取范围")
    return {"path": path.relative_to(workspace).as_posix(), "sha256": sha_bytes(raw)}


def ranked_receipt_intake(workspace, original, child_id, plan_ref, intake_ref):
    require(plan_ref["path"] == f"_exchange/dsh/plans/{child_id}.json"
            and intake_ref["path"] == f"_exchange/codex/intake/{original['queue_item_id']}.json", "交付凭据的路径与顺位不符")
    plan = read_json(workspace_file(workspace, plan_ref["path"]), plan_ref)
    intake = read_json(workspace_file(workspace, intake_ref["path"]), intake_ref)
    validate_plan(plan)
    validate_intake(intake)
    require(plan["batch_id"] == child_id and plan.get("acquisition_scope") == PROJECT_FOLDER
            and len(plan["items"]) == 1 and intake["batch_id"] == child_id and intake["analysis_ready"]
            and intake["download_complete"] and intake.get("download_receipt_ref")
            and plan["order_revision"] == intake["accepted_order_revision"], "上项整目录实收尚未完成")
    item = plan["items"][0]
    require(all(original.get(key) == item.get(key) for key in ("queue_item_id", "resource_version_id", "site_id", "article_id", "article_revision"))
            and original.get("source_revision") in (None, item["source_revision"])
            and all(item[key] == intake[key] for key in ("queue_item_id", "resource_version_id", "source_id",
                                                       "source_revision", "range_manifest_ref")), "实收与原申请的资料版本不符")
    return plan, item, intake


def validate_ranked_intake(workspace, request_ref, rank, intake_ref, *, verify_bytes=True):
    """Bind a completed transport receipt to its one original request item."""
    original, child_id, _, _ = ranked_item_reference(workspace, request_ref, rank)
    plan_ref = evidence_file(workspace, f"_exchange/dsh/plans/{child_id}.json")
    plan, item, intake = ranked_receipt_intake(workspace, original, child_id, plan_ref, intake_ref)
    task_ref = plan["confirmation_task_ref"]
    require(task_ref["path"] == f"_exchange/control/tasks/{child_id}.json", "上项实收未绑定正式转存任务")
    task = read_json(workspace_file(workspace, task_ref["path"]), task_ref)
    inputs = task["inputs"]
    require(task.get("task_id") == child_id and task.get("execution_allowed") is True
            and inputs.get("transfer_request_ref") == request_ref and inputs.get("request_item_rank") == rank
            and inputs.get("acquisition_scope") == PROJECT_FOLDER
            and item["transfer_task_id"] == f"{PurePosixPath(request_ref['path']).stem}-{rank}",
            "上项实收的正式任务、顺位或资料版本不符")
    for ref in (intake["download_authorization_ref"], intake["download_receipt_ref"]):
        read_json(workspace_file(workspace, ref["path"]), ref)
    if verify_bytes:
        verify_intake_download(workspace, plan, item, intake)
    return {"intake_ref": intake_ref, "plan_ref": plan_ref, "intake": intake}


def signed_replacement(workspace, original, child_id, proof, previous, installed):
    """Recognize an authorized same-entry revision without reopening earlier transport."""
    try:
        candidate = ranked_delivery_candidate(workspace, original, child_id)
        if candidate is None:
            return False
        *_, queue, row = candidate
        prior_path = PurePosixPath(proof["publication_ref"]["path"])
        require(prior_path.parts[-4:-1] == (".course", "ledger", "publications"), "原发布回执路径无效")
        package = prior_path.parents[3]
        digest_now = installed["sha256"]
        noted = workspace_file(workspace, installed["path"])
        published = row["publication"]
        require(Path(row["package"]) == workspace / package and row["source_sha256"] == proof["source_sha256"]
                and Path(published["entry"]) == noted and published["sha256"] == digest_now,
                "当前教材与同一项目签收不符")
        ledger = package / ".course/ledger"
        kept = ledger / "obsidian-previous" / proof["publication_sha256"] / noted.name
        require(evidence_file(workspace, kept.as_posix())["sha256"] == proof["publication_sha256"],
                "上项原交付版未保留")
        current = read_json(workspace_file(workspace, (ledger / "publications" / (digest_now + ".json")).as_posix()))
        review = current["review"]
        prior_intake = previous["review"]["snapshot"]["evidence"]["ledger/intake.json"]
        configured = read_json(workspace_file(workspace, "整理结果/生产控制/上线状态.json"))["test_thread"]
        independent = review["independent_fact_review"]
        require(current["outputs"]["课件/00 开始学习.md"] == sha_bytes(current["body"].encode("utf-8")) == digest_now
                and current["scope_status"] == published["scope_status"]
                and review["snapshot"]["evidence"]["ledger/intake.json"] == prior_intake
                and independent["body_sha256"] == digest_now and independent["decision"] == "通过"
                and independent["reviewer"]["role"] == "测试agent" and independent["reviewer"]["thread_id"] == configured,
                "同入口新版没有同来源的具名独立签收")
        delivery = read_json(workspace_file(workspace, (ledger / "obsidian-delivery.json").as_posix()))
        observed = delivery["observation"]
        render = package / ".course/work/日常库接口验收" / (digest_now + ".json")
        return (Path(delivery["vault"]) == Path(queue["vault"]) and delivery["folder"] == row["course_folder"]
                and Path(delivery["entry"]) == noted and noted.is_relative_to(Path(queue["vault"]))
                and delivery["sha256"] == digest_now
                and all(observed[k] == delivery[k] for k in ("entry", "sha256", "installed_at"))
                and observed["mode"] == "preview" and observed["visible_citations"] is False
                and all(observed[k] is True for k in ("reopened", "reached_bottom", "references_collapsed"))
                and observed["method"] == published["method"] == "日常入口同版快照的 Obsidian 接口重开"
                and evidence_file(workspace, render.as_posix())["sha256"] == observed["render_sha256"])
    except (KeyError, OSError, TypeError, ValueError, AttributeError):
        return False


def resource_evidence_path(workspace, ref):
    fields(ref, {"path", "sha256"})
    fingerprint(ref["sha256"])
    return workspace_file(workspace, ref["path"])


def verified_resource_archive(workspace, row, item, intake_ref, intake):
    """Read the named independent disposition and the exact formal resource entry."""
    registered = row.get("archive_evidence") or {}
    if not registered.get("path") or not registered.get("sha256"):
        return None
    path = Path(registered["path"])
    require(path.is_relative_to(workspace), "资源留档证据不在正式项目内")
    archive_ref = {"path": path.relative_to(workspace).as_posix(), "sha256": registered["sha256"]}
    archive = read_json(resource_evidence_path(workspace, archive_ref), archive_ref)
    entry_ref = archive.get("resource_entry_ref")
    if not entry_ref:
        return None
    entry_path = resource_evidence_path(workspace, entry_ref)
    entry = relative(entry_ref["path"])
    require(entry.parts[0] == "整理结果" and entry.suffix.casefold() == ".md"
            and not {"课件", "阅读预览", ".course"}.intersection(entry.parts), "资源说明须在正式资源位置")
    review_ref = archive.get("independent_review_ref", archive_ref)
    review = archive if review_ref == archive_ref else read_json(resource_evidence_path(workspace, review_ref), review_ref)
    identity = {"source_id": row["id"], "source_sha256": row["source_sha256"]}
    fingerprint(identity["source_sha256"])
    require(archive.get("schema") == 1 and archive.get("kind") == "archive"
            and all(archive.get(key) == value for key, value in identity.items())
            and isinstance(archive.get("basis"), str) and archive["basis"].strip(), "正式资源留档处置仍待核对")
    edition = {**identity, "content_sha256": row["content_sha256"],
               "resource_version_id": intake["resource_version_id"], "source_revision": intake["source_revision"]}
    article = str(item["article_id"])
    settings = read_json(workspace_file(workspace, "整理结果/生产控制/上线状态.json"))
    reviewer = review.get("reviewer") or {}
    tester, analyst = settings.get("test_thread"), settings.get("analysis_thread")
    require(bool(tester) and bool(analyst) and tester != analyst
            and review.get("schema") == 1 and review.get("kind") == "archive" and review.get("decision") == "通过"
            and reviewer.get("role") == "测试agent" and reviewer.get("thread_id") == review.get("reviewer_thread_id") == tester
            and instant(reviewer.get("reviewed_at")) == instant(review.get("reviewed_at"))
            and review.get("resource_entry_ref") == entry_ref and str(review.get("article_id")) == article
            and all(review.get(key) == value for key, value in edition.items())
            and review.get("intake_ref", intake_ref) == intake_ref
            and review.get("independent_teaching_in_received_originals") is False, "资源留档缺少具名同版独立决定")
    candidate_ref = review["candidate"]
    candidate_path = resource_evidence_path(workspace, candidate_ref)
    require(review["candidate_sha256"] == candidate_ref["sha256"]
            and archive.get("disposition_candidate_ref", candidate_ref) == candidate_ref, "留档候选与同版复验不一致")
    candidate = read_json(candidate_path, candidate_ref)
    require(candidate.get("schema") == 1 and candidate.get("kind") == "archive" and str(candidate.get("article_id")) == article
            and all(candidate.get(key) == value for key, value in edition.items())
            and workspace / Path(candidate.get("source_folder", "")) == workspace_file(workspace, intake["source_folder"])
            and all(candidate.get(key) == intake[key] for key in ("queue_item_id", "range_manifest_ref",
                "download_authorization_ref", "download_receipt_ref"))
            and candidate.get("transfer_batch_id") == intake["batch_id"] and candidate.get("download_complete") is True,
            "资源留档候选与正式实收不是同一版本")

    readback_ref = review["resource_readback_ref"]
    require(archive.get("resource_readback_ref", readback_ref) == readback_ref, "留档证据引用了不同的阅读回证")
    readback = read_json(resource_evidence_path(workspace, readback_ref), readback_ref)
    entry_size = entry_path.stat().st_size
    require(readback.get("reached_end") is True and readback.get("entry") == entry_ref
            and readback.get("candidate") == candidate_ref and str(readback.get("article_id")) == article
            and all(readback.get("source_identity", {}).get(key) == edition[key] for key in ("source_sha256", "content_sha256"))
            and entry_size > 0 and readback.get("file_bytes") == entry_size and evidence_file(workspace, entry_ref["path"]) == entry_ref,
            "正式资源入口缺少同版实际阅读回证或在位文件已变化")
    return {"record_type": "ranked_resource_archive", "scope_status": "留档", "archive_ref": archive_ref,
            "resource_entry_ref": entry_ref, "independent_review_ref": review_ref, "resource_readback_ref": readback_ref}


def ranked_resource_entry(workspace, request_ref, rank):
    """Expose a verified G-relative resource entry to the existing batch view."""
    original, child_id, _, transport_first = ranked_item_reference(workspace, request_ref, rank)
    if not transport_first:
        return None
    try:
        candidate = ranked_delivery_candidate(workspace, original, child_id, allow_resource_archive=True)
        if candidate and candidate[-1].get("status") == "留档":
            archive = verified_resource_archive(workspace, candidate[-1], candidate[3], candidate[1], candidate[4])
            return archive["resource_entry_ref"] if archive else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def validate_ranked_delivery(workspace, request_ref, rank, delivery_ref):
    original, child_id, relative, transport_first = ranked_item_reference(workspace, request_ref, rank)
    protocol_reference(delivery_ref, RANKED_DELIVERIES)
    require(delivery_ref["path"] == relative, "上项交付凭据与原申请顺位不一致")
    proof = read_json(workspace_file(workspace, relative), delivery_ref)
    disposition = proof.get("record_type")
    require(proof.get("schema_version") == 1
            and (disposition == "ranked_course_delivery" or transport_first and disposition == "ranked_resource_archive")
            and proof.get("producer") == "codex-course" and proof.get("request_ref") == request_ref
            and type(proof.get("item_rank")) is int and proof["item_rank"] == rank, "上项交付凭据身份无效")
    plan, item, intake = ranked_receipt_intake(workspace, original, child_id, proof["plan_ref"], proof["intake_ref"])
    task_ref = plan["confirmation_task_ref"]
    require(task_ref["path"] == f"_exchange/control/tasks/{child_id}.json", "上项交付未绑定正式转存任务")
    task = read_json(workspace_file(workspace, task_ref["path"]), task_ref)
    inputs = task["inputs"]
    require(task.get("task_id") == child_id and task.get("execution_allowed") is True
            and inputs.get("transfer_request_ref") == request_ref and inputs.get("request_item_rank") == rank
            and item["transfer_task_id"] == f"{PurePosixPath(request_ref['path']).stem}-{rank}"
            and proof.get("local_project_id") == intake["local_project_id"] and proof.get("source_revision") == item["source_revision"],
            "上项交付的正式任务、顺位或资料版本不符")
    fingerprint(proof["source_sha256"])
    if disposition == "ranked_resource_archive":
        candidate = ranked_delivery_candidate(workspace, original, child_id, allow_resource_archive=True)
        require(candidate and candidate[-1].get("status") == "留档", "上项缺少正式资源留档台账")
        expected = verified_resource_archive(workspace, candidate[-1], item, proof["intake_ref"], intake)
        require(expected is not None and all(proof.get(key) == value for key, value in expected.items())
                and proof["source_sha256"] == candidate[-1]["source_sha256"], "上项资源留档签收或正式阅读入口已变化")
        return proof
    fingerprint(proof["publication_sha256"])
    publication_ref = proof["publication_ref"]
    publication = read_json(workspace_file(workspace, publication_ref["path"]), publication_ref)
    require(PurePosixPath(publication_ref["path"]).name == proof["publication_sha256"] + ".json"
            and publication.get("outputs", {}).get("课件/00 开始学习.md") == proof["publication_sha256"]
            and publication.get("scope_status") == proof.get("scope_status")
            and bool(publication.get("review", {}).get("independent_fact_review")), "上项缺少同版独立验收交付")
    installed_ref = proof["installed_ref"]
    installed = evidence_file(workspace, installed_ref["path"])
    require(installed_ref["sha256"] == proof["publication_sha256"]
            and (installed == installed_ref or signed_replacement(workspace, original, child_id, proof, publication, installed)),
            "上项正式教材入口或已验收版已变化")
    return proof


def ranked_delivery_candidate(workspace, original, child_id, *, allow_resource_archive=False,
                              allow_unpublished_round=False):
    plan_name = f"_exchange/dsh/plans/{child_id}.json"
    intake_name = f"_exchange/codex/intake/{original['queue_item_id']}.json"
    if not all(workspace_file(workspace, path).is_file() for path in (COURSE_REGISTRY, plan_name, intake_name)):
        return None
    if read_json(workspace_file(workspace, intake_name)).get("download_complete") is not True:
        return None
    plan_ref, intake_ref = (evidence_file(workspace, path) for path in (plan_name, intake_name))
    plan, item, intake = ranked_receipt_intake(workspace, original, child_id, plan_ref, intake_ref)
    registry = read_json(workspace_file(workspace, COURSE_REGISTRY))
    require(registry.get("schema") == 1 and Path(registry["root"]) == workspace / "分析目标下载地址", "正式课程调度绑定无效")
    source = workspace_file(workspace, intake["source_folder"])
    matches = []
    for binding in registry["bindings"].values():
        if not source.is_relative_to(Path(binding["source"])):
            continue
        manifest = Path(binding["manifest"])
        if not manifest.is_relative_to(workspace / "整理结果"):
            continue
        queue = read_json(workspace_file(workspace, manifest.relative_to(workspace).as_posix()))
        if (queue.get("source"), queue.get("vault")) == (binding["source"], binding["vault"]):
            matches.extend((queue, row, manifest) for row in queue["projects"]
                           if row["id"] == intake["local_project_id"])
    if not matches:
        return None
    require(len(matches) == 1, "上项对应多个正式课程项目")
    queue, row, manifest = matches[0]
    is_archive = allow_resource_archive and row.get("status") == "留档"
    is_unpublished = allow_unpublished_round and row.get("status") in ("待补原件", "处理中")
    if not (is_archive or is_unpublished) and row.get("status") not in (
            "已验收", "已验收（配套待补）", "已分析（核心待补）"):
        return None
    order = row.get("v4_order", {})
    # A formal claim is recorded before its package is initialized. Only the
    # unpublished-round observer may report this exact, still-active claim;
    # completed-delivery callers continue to require a ready package.
    claim_before_package = is_unpublished and row["status"] == "处理中" and row.get("package_ready") is False
    if claim_before_package:
        fingerprint(row.get("source_sha256"))
        require(instant(row.get("last_changed")) >= instant(intake["observed_at"])
                and order.get("resource_version_id") == item["resource_version_id"]
                and order.get("batch_id") == plan["batch_id"]
                and order.get("item_rank") == item["item_rank"]
                and order.get("order_revision") == intake["accepted_order_revision"], "正式领取未绑定该下载版本")
        package = workspace_file(workspace, Path(row["package"]).relative_to(workspace).as_posix())
        require(not package.exists() or package.is_dir(), "正式领取的课程目录无效")
    require((is_archive or row.get("package_ready") or claim_before_package) and row["metadata"] == intake["files"]
            and (Path(queue["source"]) / row["name"]).relative_to(workspace).as_posix() == intake["source_folder"]
            and order.get("queue_item_id") == item["queue_item_id"], "正式批次未签收该下载版本")
    candidate = (plan_ref, intake_ref, plan, item, intake, queue, row)
    return (*candidate, manifest) if allow_unpublished_round else candidate


def ranked_round_candidate(workspace, request_ref, rank):
    """Use the same edition and registered source for grouped round checks."""
    original, child_id, _, transport_first = ranked_item_reference(workspace, request_ref, rank)
    if transport_first:
        return ranked_delivery_candidate(workspace, original, child_id, allow_resource_archive=True,
                                         allow_unpublished_round=True)


def ranked_delivery_ready(workspace, request_ref, rank):
    """Readiness to verify the proof, without hashing source files or writing it."""
    original, child_id, relative, transport_first = ranked_item_reference(workspace, request_ref, rank)
    if workspace_file(workspace, relative).is_file():
        return True
    candidate = ranked_delivery_candidate(workspace, original, child_id, allow_resource_archive=transport_first)
    if candidate and candidate[-1].get("status") == "留档":
        try:
            return verified_resource_archive(workspace, candidate[-1], candidate[3], candidate[1], candidate[4]) is not None
        except (OSError, ValueError, KeyError, TypeError):
            return False
    return candidate is not None


def ranked_delivery(workspace, request_ref, rank):
    """Seal a completed item from the authoritative course ledger and real delivery."""
    workspace = Path(workspace).resolve(strict=True)
    original, child_id, relative, transport_first = ranked_item_reference(workspace, request_ref, rank)
    output = workspace_file(workspace, relative)
    if output.is_file():
        ref = evidence_file(workspace, relative)
        validate_ranked_delivery(workspace, request_ref, rank, ref)
        return ref
    candidate = ranked_delivery_candidate(workspace, original, child_id, allow_resource_archive=transport_first)
    if candidate is None:
        return None
    plan_ref, intake_ref, plan, item, intake, queue, row = candidate
    archive = (verified_resource_archive(workspace, row, item, intake_ref, intake)
               if row.get("status") == "留档" else None)
    if row.get("status") == "留档" and archive is None:
        return None
    check_confirmation(workspace, plan)
    verify_intake_download(workspace, plan, item, intake)
    tools = str(Path(__file__).resolve().parent)
    sys.path.insert(0, tools)
    try:
        import batch
        from project import CourseProject

        require(Path(batch.__file__).parent == Path(tools), "正式课程验证模块路径不同")
        source, originals, identity = batch.identify(queue, row)
        if archive:
            publication = archive
        else:
            package = workspace_file(workspace, Path(row["package"]).relative_to(workspace).as_posix())
            project = CourseProject.open(package)
            snapshot = batch.verify_identity(project, source, originals, row)
            require(snapshot == originals, "教材快照与正式实收文件范围不同")
            signed = batch.current_delivery(queue, project, row["course_folder"])
            require(signed == row["publication"] and batch.SCOPE_STATE.get(signed["scope_status"]) == row["status"],
                    "上项正式阅读与批次签收版本不一致")
            published = (project.ledger / "publications" / f"{signed['sha256']}.json").relative_to(workspace).as_posix()
            installed = Path(signed["entry"]).relative_to(workspace).as_posix()
            publication = {"record_type": "ranked_course_delivery", "publication_sha256": signed["sha256"],
                           "scope_status": signed["scope_status"], "publication_ref": evidence_file(workspace, published),
                           "installed_ref": evidence_file(workspace, installed)}
    finally:
        sys.path.remove(tools)
    proof = {"schema_version": 1, "producer": "codex-course", "request_ref": request_ref, "item_rank": rank,
             "plan_ref": plan_ref, "intake_ref": intake_ref, "local_project_id": intake["local_project_id"],
             "source_revision": intake["source_revision"], "source_sha256": identity["source_sha256"], **publication}
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, prefix=".ranked-delivery-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write((json.dumps(proof, ensure_ascii=False, sort_keys=True) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            try:
                os.link(temporary, output)
            except FileExistsError:
                require(read_json(output) == proof, "上项已绑定另一份正式交付，请对账后续作")
        finally:
            temporary.unlink(missing_ok=True)
    ref = evidence_file(workspace, relative)
    validate_ranked_delivery(workspace, request_ref, rank, ref)
    return ref


def validate_dsh_range(item, manifest):
    require(DSH_RANGE_FIELDS <= manifest.keys()
            and manifest["scope"] == "recursive" and manifest.get("complete_recursive") is True
            and manifest["recursive_evidence"] == "normal_ui_exact_directory_listing",
            "DSH 根及目录证据不足以绑定完整资料范围")
    keys = ("site_id", "article_id", "article_revision", "resource_version_id",
            "source_id", "source_revision")
    require(all(manifest[key] == item.get(key) for key in keys), "DSH 资料范围与冻结来源身份不一致")
    fingerprint(manifest["share_sha256"])
    require(isinstance(manifest["article_revision"], str)
            and re.fullmatch(r"arv_[0-9a-f]{64}", manifest["article_revision"]),
            "DSH 文章版本缺少实际证据摘要")
    destination = manifest["destination"]
    require(isinstance(destination, str) and destination.startswith("/"), "DSH 目标路径无效")
    relative(destination[1:])
    require("receive_target" not in item or destination == item["receive_target"], "DSH 范围与确认收件目录不一致")
    roots = manifest["roots"]
    require(isinstance(roots, list) and 1 <= len(roots) <= 20
            and type(manifest.get("root_count")) is int and manifest["root_count"] == len(roots),
            "DSH 原目录根数量不一致")
    root_names, root_ids = set(), set()
    for root in roots:
        fields(root, {"name", "source_id", "is_dir", "size"})
        name = relative(root["name"])
        identifier(root["source_id"])
        require(len(name.parts) == 1 and root["is_dir"] is True
                and type(root["size"]) is int and root["size"] == 0
                and root["name"] not in root_names and root["source_id"] not in root_ids,
                "DSH 原目录根身份不一致")
        root_names.add(root["name"])
        root_ids.add(root["source_id"])

    directories = manifest["directories"]
    files = manifest["files"]
    require(isinstance(directories, list) and len(roots) <= len(directories) <= 1200
            and 1 <= len(files) <= 10000, "DSH 目录及成员范围不完整")
    for directory in directories:
        relative(directory)
    local_names = [*directories, *(row["file"] for row in files)]
    collision_keys = {unicodedata.normalize("NFKC", path).casefold() for path in local_names}
    require(len(collision_keys) == len(local_names), "DSH 范围含相互重叠的目录或文件")
    directory_set = set(directories)
    require(root_names <= directory_set
            and all((value.rsplit("/", 1)[0] in directory_set if "/" in value else value in root_names)
                    for value in directories)
            and all("/" in row["file"] and row["file"].rsplit("/", 1)[0] in directory_set for row in files),
            "DSH 文件并不位于已证实的目录根内")
    require(manifest["source_revision"] == "sr_" + digest([
        sorted(roots, key=lambda root: root["source_id"]), sorted(directories),
        sorted(files, key=lambda row: row["file"]),
    ]), "DSH 原目录或文件已超出源版本摘要")
    require(0 < sum(row["bytes"] for row in files) < 2**53, "DSH 内容字节总量不能确认")
    return root_names


def validate_project_folder_range(item, manifest):
    identity = ("site_id", "article_id", "article_revision", "resource_version_id", "source_id", "source_revision")
    require(isinstance(manifest, dict) and manifest.get("acquisition_scope") == PROJECT_FOLDER
            and manifest.get("scope") == "selected_roots_only" and manifest.get("files") == []
            and manifest.get("directories") in (None, []) and "recursive_evidence" not in manifest
            and all(manifest.get(key) == item.get(key) for key in identity)
            and isinstance(manifest.get("destination"), str) and manifest["destination"].startswith("/")
            and manifest["destination"] == item.get("receive_target"),
            "母文件夹清单含越界明细或与确认身份不一致")
    fingerprint(manifest.get("share_sha256"))
    relative(manifest["destination"][1:])
    roots = manifest.get("roots")
    require(type(manifest.get("root_count")) is int and manifest["root_count"] == 1
            and isinstance(roots, list) and len(roots) == 1, "整项清单只允许一个已核母文件夹")
    root = roots[0]
    fields(root, {"source_id", "name", "is_dir", "size"})
    identifier(root["source_id"])
    require(len(relative(root["name"]).parts) == 1 and root["is_dir"] is True
            and type(root["size"]) is int and root["size"] == 0, "母文件夹根身份不一致")
    require(manifest["source_revision"] == "sr_" + digest([PROJECT_FOLDER, roots]), "母文件夹身份摘要不一致")
    evidence = manifest.get("size_evidence")
    require(isinstance(evidence, dict), "缺少母文件夹整项容量依据")
    if evidence.get("kind") == "unknown":
        require(set(evidence) == {"kind", "evidence_class", "observed_at"}
                and evidence.get("evidence_class") == "normal_ui_official_folder_size_unavailable",
                "母文件夹容量未知时不得填入推测值")
        require("capacity_policy_ref" in manifest, "母文件夹容量未知缺少本次用户政策引用")
    else:
        require(set(evidence) == {"kind", "bytes", "evidence_class", "observed_at"}
                and evidence.get("kind") in ("exact_bytes", "upper_bound_bytes")
                and type(evidence.get("bytes")) is int and 0 < evidence["bytes"] < 2**53
                and evidence.get("evidence_class") == "normal_ui_official_folder_size", "缺少母文件夹整项容量依据")
    if "capacity_policy_ref" in manifest:
        protocol_reference(manifest["capacity_policy_ref"], CONTROL_DECISIONS)
    instant(evidence.get("observed_at"))


def _range_files(workspace, item, *, require_dsh=False):
    ref = item["range_manifest_ref"]
    manifest = read_json(workspace_file(workspace, ref["path"]), ref)
    is_project_folder = isinstance(manifest, dict) and manifest.get("acquisition_scope") == PROJECT_FOLDER
    project_folder_fields = {"capacity_policy_ref", "producer", "observed_at"} if is_project_folder else set()
    fields(manifest, {"schema_version", "record_type", "source_id", "source_revision", "scope", "files"},
           {"event_id", "demo", "execution_allowed", "root_count", "complete_recursive", "acquisition_scope",
            "size_evidence"} | DSH_RANGE_FIELDS | project_folder_fields)
    if "producer" in manifest or "observed_at" in manifest:
        require(manifest.get("producer") == "dsh", "母文件夹清单的核对来源无效")
        instant(manifest.get("observed_at"))
    if "event_id" in manifest:
        identifier(manifest["event_id"])
    if "root_count" in manifest:
        positive(manifest["root_count"])
    if "complete_recursive" in manifest:
        require(type(manifest["complete_recursive"]) is bool
                and manifest["complete_recursive"] == (manifest["scope"] == "recursive"), "递归资料范围声明不一致")
    require(type(manifest["schema_version"]) is int and manifest["schema_version"] == 1
            and manifest["record_type"] == "range_manifest"
            and manifest.get("demo", False) is False and manifest.get("execution_allowed", True) is True
            and manifest["scope"] in ("recursive", "selected_roots_only")
            and (manifest["source_id"], manifest["source_revision"])
            == (item["source_id"], item["source_revision"]), "资料清单版本或身份不一致")
    files = files_by_path(manifest["files"])
    if "acquisition_scope" in manifest:
        validate_project_folder_range(item, manifest)
        return manifest["scope"], files, ()
    roots = ()
    if require_dsh or DSH_RANGE_FIELDS & manifest.keys():
        roots = validate_dsh_range(item, manifest)
    return manifest["scope"], files, roots


def load_range(workspace, item, *, local_shapes=False, require_dsh=False):
    scope, files, roots = _range_files(workspace, item, require_dsh=require_dsh)
    if not local_shapes:
        return scope, files
    if len(roots) == 1:
        # A manual single-root download can use that root as the project folder.
        return scope, (files, {path.split("/", 1)[1]: size for path, size in files.items()})
    return scope, (files,)


def multi_root_download_layouts(workspace, item):
    """Return the verified wrapped range and the layouts of separately downloaded roots."""
    scope, files, roots = _range_files(workspace, item)
    if scope != "recursive" or len(roots) < 2:
        return None
    separate = {normalized_file(root): {} for root in roots}
    for path, size in files.items():
        root, suffix = path.split("/", 1)
        separate[root][suffix] = size
    return files, tuple(separate.values())


def historical_files(record, article, root_id):
    for entry in record.get("records", ()):
        locator = entry["p"]
        if (str(locator.get("root_id")) == root_id
                and article in map(str, locator.get("articles", ())) and entry.get("matched") is True):
            return entry["files"]
    if (str(record.get("article_id")) == article
            and record.get("exact_relative_name_size_manifest_match") is True):
        return record["files"]
    for entry in record.get("projects", ()):
        if str(entry.get("id")) == root_id and str(entry.get("article")) == article:
            return entry["fresh_files"]
    raise ValueError("历史实收证据未绑定相同文章和网盘对象")


def historical_ref(workspace, ref, cache):
    raw_path = Path(ref["path"])
    path = raw_path.relative_to(workspace) if raw_path.is_absolute() else raw_path
    require(path.parts[:4] == ("_ingest", "wangzjk-to-pan", "state", "evidence"),
            "历史清理证据路径超出记录目录")
    key = path.as_posix(), ref["sha256"]
    if key not in cache:
        cache[key] = read_json(workspace_file(workspace, path.as_posix()), ref)
    return cache[key]


def historical_blocks(workspace, plans, approved):
    """Recognize retired Wangzjk versions by the recorded article/object pair."""
    candidates = [item for plan in plans.values() for item in plan["items"]
                  if item["site_id"] in LEGACY_SITES
                  and item["queue_item_id"] not in approved.get(plan["batch_id"], ())]
    if not candidates:
        return {}
    marker_path = workspace_file(workspace, "_ingest/wangzjk-to-pan/state/downloaded-project-markers.json")
    if not marker_path.is_file():
        return {}
    markers = read_json(marker_path)
    require(markers.get("schema") == "worldanalysis-baidu-downloaded-project-markers.v1",
            "历史清理记录版本不一致")
    withdrawn = {(str(mark["article_id"]), str(mark["cloud_root_id"])): mark
                 for mark in markers["entries"] if mark["cloud_cleanup_state"] == "recycled_verified_exact_id"}
    candidates = [item for item in candidates if any(key[0] == item["article_id"] for key in withdrawn)]
    if not candidates:
        return {}
    journal = read_json(workspace_file(workspace, "_ingest/wangzjk-to-pan/state/journal.json"))
    require(journal.get("schema") == "wangzjk-to-pan.journal.v1", "历史网盘操作版本不一致")
    targets = {(str(article), str(row["target_id"])) for op in journal["operations"].values()
               if op["state"] == "saved_root_verified" for row in op.get("verified_rows", ())
               for article in op["article_ids"]}
    cache, blocked = {}, {}
    for item in candidates:
        item_id = item["queue_item_id"]
        try:
            scope, shapes = load_range(workspace, item, local_shapes=True)
            for (article, root_id), mark in withdrawn.items():
                if article != item["article_id"]:
                    continue
                require((article, root_id) in targets, "历史网盘对象证据待对账")
                historical_ref(workspace, mark["cloud_cleanup_result_ref"], cache)
                exact_root = item.get("previous_cloud_root_id") == root_id
                if exact_root:
                    blocked[item_id] = "同版网盘自有副本已经回收，须明确授权重新获取"
                    break
                if scope != "recursive":
                    raise ValueError("有历史清理记录，须核对新版本的实质范围")
                evidence = historical_ref(workspace, mark["download_completion_evidence_ref"], cache)
                names_and_bytes = files_by_path([
                    {"file": "/".join(part) if isinstance(part, list) else part,
                     "bytes": row.get("size", row.get("bytes"))}
                    for row in historical_files(evidence, article, root_id) if not row.get("is_dir")
                    for part in (row.get("part", row.get("name")),)
                ])
                if names_and_bytes in shapes:
                    blocked[item_id] = "与已清理的文章和网盘对象实收范围相同，须明确授权重新获取"
                    break
        except (KeyError, OSError, TypeError, ValueError) as error:
            blocked[item_id] = str(error).splitlines()[0]
    return blocked


def exchange_records(workspace, section, validator, previous):
    directory = workspace_file(workspace, section)
    records = dict(previous)
    warnings = []
    if not directory.exists():
        return records, [{"record": key, "reason": "交接入口暂不可见，沿用最后验真的记录"} for key in previous]
    require(directory.is_dir(), "交接记录入口不是目录")
    current = set()
    for path in sorted(directory.glob("*.json")):
        current.add(path.stem)
        try:
            value = read_json(workspace_file(workspace, path.relative_to(workspace).as_posix()))
            validator(value)
            key = value["record_id"]
            require(path.stem == key, "交接文件名与记录身份不同")
            old = previous.get(key)
            if old and value != old:
                require(value["revision"] > old["revision"]
                        and instant(value["observed_at"]) >= instant(old["observed_at"]), "拒绝旧修订或同版冲突")
                if value["record_type"] == "confirmed_plan":
                    immutable = ("confirmation_seq", "confirmed_at", "selection_sha256")
                else:
                    immutable = ("batch_id", "resource_version_id", "source_id", "source_revision",
                                 "range_manifest_ref", "local_project_id", "source_folder")
                    require(value["accepted_order_revision"] >= old["accepted_order_revision"],
                            "收件记录回退至更早的计划版本")
                require(all(value[field] == old[field] for field in immutable), "已确认范围或本地身份变更")
            records[key] = value
        except (OSError, ValueError) as error:
            warnings.append({"record": path.stem, "reason": str(error).splitlines()[0]})
    warnings.extend({"record": key, "reason": "交接记录暂不可见，沿用最后验真的版本"}
                    for key in sorted(previous.keys() - current))
    return records, warnings


@dataclass(frozen=True)
class Planned:
    plan: dict
    item: dict
    binding: dict | None
    row: dict | None
    ready: bool
    blocker: str

    def summary(self):
        return {
            "batch_id": self.plan["batch_id"], "queue_item_id": self.item["queue_item_id"],
            "resource_version_id": self.item["resource_version_id"], "item_rank": self.item["item_rank"],
            "order_mode": self.plan["order_mode"], "order_revision": self.plan["order_revision"],
            "observed_at": self.plan["observed_at"], "blocker": self.blocker,
        }


@dataclass(frozen=True)
class Selection:
    pair: tuple | None
    waiting: dict | None = None
    order: dict | None = None
    plan_items: tuple = ()
    analysis_priority: dict | None = None
    analysis_submission: dict | None = None
    analysis_waiting: tuple = ()


def select(pairs, *, planned=(), held=(), eligible, review_priority, natural, active_state, analysis_priorities=None):
    """The shared selection rule operates on all rows, including strict plan placeholders."""
    active = [pair for pair in pairs if pair[1]["status"] == active_state]
    if len(active) > 1:
        raise ValueError(f"发现 {len(active)} 个正式在办项目，须对账后继续唯一生产")
    if active:
        return Selection(active[0])

    plan_items = tuple({**item.summary(), "analysis_ready": item.ready,
                        "local_project_id": item.row["id"] if item.row is not None else None}
                       for item in planned)
    ready = [pair for pair in pairs if eligible(pair[1]) and pair[1]["id"] not in held]
    reserved = {id(item.row) for item in planned if item.row is not None}
    plan_ready = {id(item.row) for item in planned if item.ready}
    analysis_priorities = analysis_priorities or {}
    user_ordered = [pair for pair in ready if pair[1]["id"] in analysis_priorities
                    and (id(pair[1]) not in reserved or id(pair[1]) in plan_ready)]
    if user_ordered:
        pair = min(user_ordered, key=lambda value: (analysis_priorities[value[1]["id"]]["rank"], value[1]["id"]))
        transfer = next((item.summary() for item in planned if item.ready and item.row is pair[1]), None)
        return Selection(pair, order=transfer, plan_items=plan_items,
                         analysis_priority=analysis_priorities[pair[1]["id"]])
    explicit = [pair for pair in ready if review_priority(pair[1]) is not None
                and (id(pair[1]) not in reserved or id(pair[1]) in plan_ready)]
    if explicit:
        pair = min(explicit, key=lambda pair: (
            review_priority(pair[1]), natural(pair[0]["category"]), pair[1]["id"]))
        order = next((item.summary() for item in planned if item.ready and item.row is pair[1]), None)
        return Selection(pair, order=order, plan_items=plan_items)

    def plan_key(value):
        plan = value.plan
        rank = (0, plan["batch_rank"]) if "batch_rank" in plan else (1, -plan["confirmation_seq"])
        return rank, plan["batch_id"], value.item["item_rank"], value.item["queue_item_id"]

    pending = sorted(planned, key=plan_key)
    waiting = None
    blocked_batches = set()
    for item in pending:
        batch_id = item.plan["batch_id"]
        if batch_id in blocked_batches:
            continue
        if item.ready and item.row["id"] not in held:
            return Selection((item.binding, item.row), waiting=waiting, order=item.summary(), plan_items=plan_items)
        if item.plan["order_mode"] == "strict":
            blocked_batches.add(batch_id)
            if waiting is None:
                waiting = item.summary()
                if item.ready:
                    waiting = {**waiting, "blocker": "所选分析版本尚待核对"}

    ready = [pair for pair in ready if id(pair[1]) not in reserved]
    arrivals = [pair for pair in ready if pair[1].get("arrival_at")]
    if arrivals:
        newest = max(instant(row["arrival_at"]) for _, row in arrivals)
        tied = [pair for pair in arrivals if instant(pair[1]["arrival_at"]) == newest]
        def arrival_key(pair):
            category, name = natural(pair[0]["category"]), natural(pair[1]["name"])
            return (name, category, pair[1]["id"]) if planned else (category, name, pair[1]["id"])
        return Selection(min(tied, key=arrival_key), waiting=waiting, plan_items=plan_items)
    pair = min(ready, key=lambda pair: (
        natural(pair[0]["category"]), natural(pair[1]["name"]), pair[1]["id"]), default=None)
    return Selection(pair, waiting=waiting, plan_items=plan_items)
