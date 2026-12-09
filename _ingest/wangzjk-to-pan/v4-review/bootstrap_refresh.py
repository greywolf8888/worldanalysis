"""Refresh the exact prepublication browser stop without replacing its frozen work order."""

from hashlib import sha256
from pathlib import Path
from runpy import run_path

from batch_work_order import USER_EVENT, validate_user_batch_order
from catalog_model import digest
from confirm_gate import fresh, stamp, valid_browser_binding
from transfer_requests import (
    CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, DECISIONS, DISPATCHES, NATIVE_SCOPE_CONTRACT_STOP, RANGES, RECEIPTS, REQUESTS, TASKS,
    base_record, elastic_capacity_observation, native_bootstrap_stop_binds, now, payload,
    no_target_name_collision, publish_record, ranked_task_id, read_record, reference, require, scope_dispatch, task_record,
    validate_elastic_capacity, valid_scope_inputs,
)


REASON = "ORIGINAL_BOUND_BROWSER_REQUIRED"
INTENT = "native_bootstrap_refresh"
USER_ORDER = "native_bootstrap_refresh_user_order"
PLANS = "_exchange/dsh/plans/"
CLAIMS = "_ingest/wangzjk-to-pan/state/evidence/"
ROUTES = ".runtime/dsh-worldanalysis/"
VERSION_FIELDS = ("site_id", "article_id", "article_revision", "resource_version_id")
SOURCE_FIELDS = (*VERSION_FIELDS, "source_id", "source_revision", "share_sha256", "destination", "roots",
                 "files", "scope", "acquisition_scope", "capacity_policy_ref", "root_count")


def pinned(workspace, prefix, expected):
    require(isinstance(expected, dict) and set(expected) == {"path", "sha256"}
            and isinstance(expected["path"], str), "原转存交接缺少精确引用。")
    row, ref = read_record(workspace, prefix, Path(expected["path"]).stem)
    require(ref == expected, "原转存交接已变化。")
    return row


def original_binding(workspace, task_id, task_ref, task, original_receipt_ref):
    inputs = task["inputs"]
    stop, stop_ref = read_record(workspace, RECEIPTS, task_id)
    facts = stop["result"]["confirmed_transfer"]
    reason = facts.get("reason")
    require(reason in (REASON, NATIVE_SCOPE_CONTRACT_STOP)
            and facts.get("scope_receipt_ref") == original_receipt_ref == inputs.get("scope_receipt_ref")
            and native_bootstrap_stop_binds(workspace, task_id, task_ref, task, stop), "原任务无已证实的发布前浏览器停止。")
    request_ref = inputs["transfer_request_ref"]
    request = pinned(workspace, REQUESTS, request_ref)
    request_id = request["record_id"]
    rank = inputs.get("request_item_rank")
    require(type(rank) is int and rank == 1 and request.get("transport_first") is True
            and request.get("order_mode") == "strict" and request.get("acquisition_group_id")
            and len(request["items"]) == 1 and request["items"][0].get("item_rank") == 1
            and ranked_task_id(request_id, rank) == task_id and inputs.get("kind") == "confirmed_transfer"
            and inputs.get("acquisition_scope") == "project_folder", "续查只支持原分组的同一母项任务。")
    decision = pinned(workspace, DECISIONS, task["authorization_ref"])
    frozen = pinned(workspace, DECISIONS, inputs["frozen_selection_ref"])
    order_ref = inputs["batch_order_ref"]
    order = pinned(workspace, DECISIONS, order_ref)
    validate_user_batch_order(workspace, request_ref, order_ref, rank)
    require(decision.get("authorized_task_id") == task_id and decision.get("execution_allowed") is True
            and decision.get("confirmation_actor") == "user" and decision.get("confirmed_at") == order["confirmed_at"]
            and all(decision.get(key) == inputs.get(key) for key in (
                "frozen_selection_ref", "scope_receipt_ref", "transfer_request_ref", "current_account_ref",
                "capacity_policy_ref", "receive_target", "intake_binding", "batch_order_ref", "request_item_rank"))
            and frozen.get("batch_id") == task_id and len(frozen["items"]) == 1,
            "原审批、顺位、收件位置或用户委托不同。")
    item = frozen["items"][0]
    capacity_ref = inputs["capacity_policy_ref"]
    validate_elastic_capacity(workspace, request_ref, capacity_ref)
    account_ref = inputs["current_account_ref"]
    pinned(workspace, DECISIONS, account_ref)
    manifest_ref = item["range_manifest_ref"]
    manifest = pinned(workspace, RANGES, manifest_ref)
    require(all(request["items"][0].get(key) == item.get(key) == manifest.get(key) for key in VERSION_FIELDS)
            and manifest.get("source_id") == item.get("source_id")
            and manifest.get("source_revision") == item.get("source_revision")
            and manifest.get("destination") == inputs["receive_target"] == request["receive_target"]
            and manifest.get("capacity_policy_ref") == capacity_ref
            and manifest.get("scope") == "selected_roots_only" and manifest.get("root_count") == 1
            and manifest.get("acquisition_scope") == "project_folder" and manifest.get("files") == []
            and len(manifest["roots"]) == 1 and manifest["roots"][0].get("is_dir") is True,
            "原件、版本、母项或收件目标已变化。")
    scope, scope_task_ref = read_record(workspace, TASKS, Path(original_receipt_ref["path"]).stem)
    proof = pinned(workspace, RECEIPTS, original_receipt_ref)["result"]["dedicated_transfer_readback"]
    browser = proof["browser_binding"]
    require(valid_scope_inputs(scope["inputs"], request_ref) and scope["inputs"].get("item_rank") == rank
            and proof.get("range_manifests") == [manifest_ref] and valid_browser_binding(browser)
            and decision.get("scope_activation_at") == proof.get("observed_at")
            and all(scope["inputs"].get(key) == proof.get(key) == inputs.get(key)
                    for key in ("acquisition_scope", "current_account_ref", "capacity_policy_ref", "transfer_request_ref")),
            "原只读范围或浏览器证据已变化。")
    refs = {"task_ref": task_ref, "stop_ref": stop_ref, "acceptance_ref": facts["acceptance_ref"],
            "authorization_ref": task["authorization_ref"], "request_ref": request_ref, "scope_ref": original_receipt_ref,
            "scope_task_ref": scope_task_ref, "batch_order_ref": order_ref, "range_manifest_ref": manifest_ref}
    if reason == NATIVE_SCOPE_CONTRACT_STOP:
        route, route_ref = read_record(workspace, ROUTES, "transfer-route", max_bytes=4096)
        require(route.get("schema_version") == 1 and route.get("mode") == "dedicated" and "purpose" not in route
                and route.get("task_ref") == task_ref and route.get("readback_ref") == original_receipt_ref
                and route.get("session_id") == task["target_session_id"] and route.get("browser_binding") == browser
                and route.get("intake_binding") == inputs["intake_binding"], "原正式执行归属已变化。")
        refs |= {"reason": reason, "route_ref": route_ref}
    return request_id, scope["inputs"], browser, manifest, refs, stamp(facts["observed_at"])


def no_prior_effect(workspace, task_id, manifest):
    for suffix in ("", "-followup", "-corrective"):
        require(read_record(workspace, DISPATCHES, task_id, missing=True, suffix=f".native{suffix}-attempt.json")[0] is None
                and read_record(workspace, RECEIPTS, task_id + f"-native{suffix}-run", missing=True)[0] is None,
                "原转存已有 Native 尝试或回执，须按原记录对账。")
    require(read_record(workspace, PLANS, task_id, missing=True)[0] is None, "原转存已有计划，须按原记录对账。")
    claims = list((workspace / CLAIMS).glob("quick-v4-claim-scope-*.json"))
    require(len(claims) <= 10_000, "原申领记录过多，须对账后续核。")
    for path in claims:
        claim, _ = read_record(workspace, CLAIMS, path.stem)
        claim_ref = (claim.get("binding") or {}).get("task_ref") or {}
        require(claim_ref.get("path") != TASKS + task_id + ".json", "原任务已有独立申领记录，须按原记录对账。")
    branch = workspace / "_ingest/wangzjk-to-pan"
    journal = run_path(str(branch / "lib/journal.py"))["Journal"](branch / "state")
    require(journal.path.is_file() and not journal.lock_path.exists(), "网盘台账不可核对，保留原任务。")
    require(not any(manifest["article_id"] in item["article_ids"]
                    or sha256(item["share_url"].encode()).hexdigest() == manifest["share_sha256"]
                    for item in journal.operations()), "原项目已有转存台账操作，须按原记录对账。")


def fresh_records(task_id, request_id, scope_inputs, refs, observed_at):
    refresh_id = request_id + "-scope-" + digest(["native-bootstrap-refresh", refs["task_ref"], refs["stop_ref"]])[:24]
    refresh = task_record(refresh_id, observed_at, scope_inputs)
    refresh_ref = reference(TASKS + refresh_id + ".json", payload(refresh))
    intent_id = task_id + "-bootstrap-refresh"
    intent = {**base_record(INTENT, intent_id, "await_readback", observed_at), **refs,
              "refresh_task_ref": refresh_ref}
    return intent_id, intent, refresh_id, refresh


def prepare_bootstrap_refresh(workspace, task_id):
    """Persist one zero-write scope refresh for a positively identified unused first slot."""
    task, task_ref = read_record(workspace, TASKS, task_id)
    receipt_ref = task["inputs"]["scope_receipt_ref"]
    request_id, scope_inputs, _, manifest, refs, stopped = original_binding(
        workspace, task_id, task_ref, task, receipt_ref)
    prior, _ = read_record(workspace, DECISIONS, task_id + "-bootstrap-refresh", missing=True)
    at = prior["observed_at"] if prior is not None else now()
    require(stopped and stamp(at) and stopped <= stamp(at), "续核记录时间早于本次停止。")
    no_prior_effect(workspace, task_id, manifest)
    intent_id, intent, refresh_id, refresh = fresh_records(task_id, request_id, scope_inputs, refs, at)
    intent_ref = publish_record(workspace, DECISIONS, intent_id, intent)
    task_ref = publish_record(workspace, TASKS, refresh_id, refresh)
    return {"task_id": refresh_id, "task_ref": task_ref, "intent_ref": intent_ref}


def user_order(workspace, task_id, intent_ref, refs, stopped, clock, fields):
    keys = ("user_thread_id", "user_turn_id", "user_message_id")
    order = pinned(workspace, DECISIONS, refs["batch_order_ref"])
    confirmed = stamp(fields.get("confirmed_at"))
    original_at = stamp(order["confirmed_at"])
    require(confirmed and original_at and stopped and all(isinstance(fields.get(key), str)
            and USER_EVENT.fullmatch(fields[key]) for key in keys)
            and all(fields[key] != order[key] for key in ("user_turn_id", "user_message_id"))
            and original_at < stopped < confirmed <= clock, "发布前续核缺少本次实际用户确认。")
    record_id = task_id + "-bootstrap-user-order"
    return record_id, {**base_record(USER_ORDER, record_id, "confirmed", fields["confirmed_at"]),
                       "intent_ref": intent_ref, "task_ref": refs["task_ref"], "stop_ref": refs["stop_ref"],
                       "original_user_order_ref": refs["batch_order_ref"], "confirmed_at": fields["confirmed_at"],
                       "confirmation_actor": "user", "confirmation_channel": "codex_direct_user_work_order",
                       **{key: fields[key] for key in keys}}


def register_bootstrap_user_order(workspace, task_id, *, user_thread_id, user_turn_id, user_message_id, confirmed_at):
    """Record the user's actual post-stop continuation separately from the frozen order."""
    task, task_ref = read_record(workspace, TASKS, task_id)
    request_id, scope_inputs, _, _, refs, stopped = original_binding(
        workspace, task_id, task_ref, task, task["inputs"]["scope_receipt_ref"])
    intent, intent_ref = read_record(workspace, DECISIONS, task_id + "-bootstrap-refresh")
    _, expected, _, _ = fresh_records(task_id, request_id, scope_inputs, refs, intent["observed_at"])
    require(intent == expected, "发布前续核没有绑定原交接。")
    record_id, record = user_order(workspace, task_id, intent_ref, refs, stopped, stamp(now()), {
        "confirmed_at": confirmed_at, "user_thread_id": user_thread_id,
        "user_turn_id": user_turn_id, "user_message_id": user_message_id})
    return publish_record(workspace, DECISIONS, record_id, record)


def _bootstrap_refresh(workspace, task_id, task_ref, task, original_receipt_ref, clock, *, require_new_order):
    intent, intent_ref = read_record(workspace, DECISIONS, task_id + "-bootstrap-refresh", missing=True)
    if intent is None:
        return None
    request_id, scope_inputs, browser, manifest, refs, stopped = original_binding(
        workspace, task_id, task_ref, task, original_receipt_ref)
    _, expected, refresh_id, refresh = fresh_records(task_id, request_id, scope_inputs, refs, intent["observed_at"])
    require(intent == expected, "发布前续核没有绑定原交接。")
    receipt, receipt_ref = read_record(workspace, RECEIPTS, refresh_id, missing=True)
    if receipt is None:
        return None
    refresh_task = pinned(workspace, TASKS, intent["refresh_task_ref"])
    attempt, _ = read_record(workspace, DISPATCHES, refresh_id, suffix=".attempt.json")
    accepted, _ = read_record(workspace, DISPATCHES, refresh_id, suffix=".accepted.json")
    session = task["target_session_id"]
    proof = receipt["result"]["dedicated_transfer_readback"]
    observed = stamp(proof.get("observed_at"))
    contract_stop = refs.get("reason") == NATIVE_SCOPE_CONTRACT_STOP
    if require_new_order:
        continuation, _ = read_record(workspace, DECISIONS, task_id + "-bootstrap-user-order", missing=True)
        require(continuation is not None and observed is not None, "发布前续核缺少本次实际用户确认或有效观察时间。")
        _, expected_order = user_order(workspace, task_id, intent_ref, refs, stopped, observed, continuation)
        require(continuation == expected_order and stamp(continuation["confirmed_at"]) < observed,
                "本次用户确认与原任务不一致或晚于续查。")
    else:
        authorization = pinned(workspace, DECISIONS, refs["authorization_ref"])
        original_acceptance, acceptance_ref = read_record(workspace, DISPATCHES, task_id, suffix=".accepted.json")
        admitted_at = original_acceptance.get("at")
        admission_clock = stamp(admitted_at)
        require(contract_stop and acceptance_ref == refs["acceptance_ref"] and admission_clock
                and fresh({"observed_at": authorization["scope_activation_at"]}, 1800, admission_clock)
                and fresh({"observed_at": admitted_at}, 1800, clock), "原正式授权已过期，须走原确认续核入口。")
    if contract_stop and read_record(workspace, PLANS, task_id, missing=True)[0] is None:
        no_prior_effect(workspace, task_id, manifest)
    times = (stopped, stamp(intent["observed_at"]), stamp(attempt.get("at")), stamp(accepted.get("at")), observed, clock)
    require(refresh_task == refresh and all(times) and list(times) == sorted(times)
            and scope_dispatch(workspace, refresh_id, intent["refresh_task_ref"]) == ("notification_accepted", session)
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("schema_version") == 1 and receipt.get("plan_version") == "V4"
            and receipt.get("execution_allowed") is False and receipt.get("state") == "needs_followup"
            and receipt.get("task_id") == refresh_id and receipt.get("task_sha256") == intent["refresh_task_ref"]["sha256"]
            and receipt.get("session_id") == session and Path(receipt.get("cwd", "")) == workspace
            and fresh(proof, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, clock), "当前专用续核未接收、身份不同或已过期。")
    require(type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
            and proof.get("evidence_class") == "normal_dsh_browser_readback" and proof.get("browser_binding") == browser
            and proof.get("target") == manifest["destination"]
            and all(proof.get(key) == scope_inputs[key] for key in (
                "acquisition_scope", "transfer_request_ref", "current_account_ref", "capacity_policy_ref"))
            and all(proof.get(key) is True for key in ("account_matches", "account_logged_in", "target_readback_verified",
                                                       "original_share_tab_restored"))
            and all(proof.get(key) is False for key in ("current_official_challenge_visible", "cloud_children_accessed",
                                                        "cloud_subdirectories_entered_or_listed", "legacy_queue_changed")),
            "当前浏览器、官方网盘账号、目标或零写入证明不同。")
    prior_proof = pinned(workspace, RECEIPTS, original_receipt_ref)["result"]["dedicated_transfer_readback"]
    if selection := prior_proof.get("account_selection_readback"):
        account_proof = proof.get("account_selection_readback") or {}
        require(account_proof.get("previous_official_receipt_ref") == selection.get("previous_official_receipt_ref")
                and account_proof.get("evidence_class") == selection.get("evidence_class")
                and all(account_proof.get(key) is True for key in ("same_registered_session",
                          "same_selected_browser_and_account_tab", "official_personal_drive_logged_in")),
                "当前官网账号的历史选择及续核观察不一致。")
    items, manifests = proof.get("item_results"), proof.get("range_manifests")
    require(isinstance(items, list) and len(items) == 1 and isinstance(manifests, list) and len(manifests) == 1,
            "当前只读续核须提供唯一母文件夹。")
    item = items[0]
    current = pinned(workspace, RANGES, manifests[0])
    size = manifest["size_evidence"]
    comparable_size = lambda value: {key: val for key, val in value.items() if key != "observed_at"}
    require(all(current.get(key) == manifest.get(key) for key in SOURCE_FIELDS)
            and comparable_size(current["size_evidence"]) == comparable_size(size)
            and all(item.get(key) == manifest[key] for key in VERSION_FIELDS)
            and item.get("canonical_share_sha256") == manifest["share_sha256"]
            and item.get("browser_tab_id") == browser["panTab"] and item.get("item_rank") == scope_inputs["item_rank"]
            and item.get("source_root_id") == manifest["roots"][0]["source_id"]
            and type(item.get("root_count")) is int and item["root_count"] == 1
            and item.get("size_evidence") == current["size_evidence"]
            and item.get("project_folder_visible") is True
            and all(item.get(key) is False for key in ("security_verification_visible", "login_required", "site_rejection_visible")),
            "当前分享、母项、资料版本或容量口径与原批准范围不一致。")
    occupancy = proof.get("target_occupancy") or {}
    collisions = occupancy.get("same_name_occupancy")
    capacity = proof.get("capacity") or {}
    clear_target = (no_target_name_collision(occupancy, manifest["destination"], elastic=True) if contract_stop else
                    all(occupancy.get(key) is True for key in ("direct_layer_only", "complete", "terminal_proven"))
                    and (collisions is False or type(collisions) is int and collisions == 0))
    require(clear_target
            and capacity.get("official_full_hint_visible") is not True
            and elastic_capacity_observation(capacity, size.get("bytes"), clock=observed),
            "当前目标同名占用或实际网盘余量未核清。")
    return observed, {"intent_ref": intent_ref, "refresh_task_ref": intent["refresh_task_ref"],
                      "refresh_receipt_ref": receipt_ref}


def bootstrap_refresh_time(workspace, task_id, task_ref, task, original_receipt_ref, clock):
    """Extend an expired admission only with a new actual user order and current readback."""
    result = _bootstrap_refresh(workspace, task_id, task_ref, task, original_receipt_ref, clock, require_new_order=True)
    return result[0] if result is not None else None


def preflight_contract_refresh(workspace, task_id, task_ref, task, original_receipt_ref, clock):
    """Use an additional exact scope readback during the original formal admission."""
    result = _bootstrap_refresh(workspace, task_id, task_ref, task, original_receipt_ref, clock, require_new_order=False)
    return result[1] if result is not None else None
