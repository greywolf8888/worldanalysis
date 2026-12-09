"""Validate an exact same-task renewal after the Native followup lost scope freshness."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from batch_work_order import USER_EVENT
from bootstrap_refresh import CLAIMS, PLANS, RANGES, SOURCE_FIELDS, VERSION_FIELDS, original_binding, pinned
from confirm_gate import fresh, stamp
from journal_target_recovery import REASON as JOURNAL_ADMISSION, STOP_REASON, no_journal_claim, repair_refs
from transfer_requests import (CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, DECISIONS, DISPATCHES, RECEIPTS, TASKS,
                               elastic_capacity_observation, no_target_name_collision, read_record, require,
                               scope_dispatch, task_record)


REASON = "FRESH_SCOPE_EXPIRED_BEFORE_CLAIM"
USER_KEYS = {"thread_id", "turn_id", "message_id", "confirmed_at"}


def native_stop(workspace, task, task_ref, plan_ref, suffix, acceptance_ref):
    task_id = task["task_id"]
    attempt, attempt_ref = read_record(workspace, DISPATCHES, task_id, suffix=f".native{suffix}-attempt.json")
    receipt, receipt_ref = read_record(workspace, RECEIPTS, task_id + f"-native{suffix}-run")
    result = receipt["result"]["confirmed_transfer"]
    began, ended = stamp(attempt.get("observed_at")), stamp(result.get("observed_at"))
    session = task["target_session_id"]
    require(attempt.get("schema_version") == 1 and attempt.get("taskId") == task_id
            and attempt.get("taskRef") == task_ref and attempt.get("sessionId") == session
            and attempt.get("planRef") == plan_ref and attempt.get("acceptanceRef") == acceptance_ref
            and receipt.get("schema_version") == 1 and receipt.get("plan_version") == "V4"
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("task_id") == task_id and receipt.get("task_sha256") == task_ref["sha256"]
            and receipt.get("session_id") == session and Path(receipt.get("cwd", "")) == workspace
            and receipt.get("execution_allowed") is True and receipt.get("state") == "needs_followup"
            and result.get("plan_ref") == plan_ref and result.get("acquisition_scope") == "project_folder"
            and result.get("item_rank") == 1 and result.get("state") == "readback_required"
            and result.get("reason") == STOP_REASON and "cloud_submissions" in result and result["cloud_submissions"] is None
            and result.get("human_verification") is False and result.get("verified") == [] and result.get("unresolved") == []
            and began and ended and began <= ended, "原正式尝试未取得同任务、同计划的停止凭据。")
    return attempt, attempt_ref, result, receipt_ref, began, ended


def fixed_attempts(workspace, task_id):
    task, task_ref = read_record(workspace, TASKS, task_id)
    inputs = task["inputs"]
    _, scope_inputs, browser, manifest, original, _ = original_binding(workspace, task_id, task_ref, task,
                                                                       inputs["scope_receipt_ref"])
    plan, plan_ref = read_record(workspace, PLANS, task_id)
    require(plan.get("confirmation_task_ref") == task_ref and plan.get("execution_allowed") is True
            and plan.get("acquisition_scope") == "project_folder" and len(plan["items"]) == 1
            and plan["items"][0].get("range_manifest_ref") == original["range_manifest_ref"]
            and plan["items"][0].get("receive_target") == manifest["destination"], "原正式计划已变化。")
    first, first_ref, _, first_receipt, _, first_ended = native_stop(
        workspace, task, task_ref, plan_ref, "", original["acceptance_ref"])
    second, second_ref, second_result, second_receipt, second_started, second_ended = native_stop(
        workspace, task, task_ref, plan_ref, "-followup", original["acceptance_ref"])
    prior, prior_ref = read_record(workspace, DISPATCHES, task_id, suffix=".native-followup-admission.json")
    chain = {"admissionRef": prior_ref, "priorAttemptRef": first_ref, "priorReceiptRef": first_receipt}
    contract_ref = first.get("contractRefreshRef")
    require(contract_ref and contract_ref == second.get("contractRefreshRef"), "两次执行未沿同一只读补证。")
    old_scope = pinned(workspace, RECEIPTS, contract_ref)["result"]["dedicated_transfer_readback"]
    old_observed = stamp(old_scope.get("observed_at"))
    admitted = stamp(prior.get("observed_at"))
    require(prior.get("schema_version") == 1 and prior.get("producer") == "codex-control"
            and prior.get("reason") == JOURNAL_ADMISSION and prior.get("taskRef") == task_ref
            and prior.get("routeRef") == original["route_ref"] and prior.get("planRef") == plan_ref
            and prior.get("priorAttemptRef") == first_ref and prior.get("priorReceiptRef") == first_receipt
            and second.get("followup") == second_result.get("followup") == chain
            and admitted and first_ended <= admitted <= second_started and old_observed
            and old_observed <= second_started <= old_observed + timedelta(seconds=CURRENT_ACCOUNT_SCOPE_MAX_SECONDS) < second_ended,
            "原接续证明未绑定，或时间顺序不能证明确实跨过了原只读回证时效。")
    _, baseline = read_record(workspace, RECEIPTS, task_id)
    baseline_stop = pinned(workspace, RECEIPTS, baseline)["result"]["confirmed_transfer"]
    require(prior.get("journalRef") == baseline_stop["journal_readonly_reconciliation"]["journal_ref"],
            "首轮前的网盘台账记录不一致。")
    repairs = repair_refs(workspace, {key: prior.get(key) for key in
                                     ("repairedJournalRef", "repairedCheckpointRef", "repairedFastRef")})
    return task, scope_inputs, manifest, browser, second_started, second_ended, prior, {
        "taskRef": task_ref, "routeRef": original["route_ref"], "planRef": plan_ref,
        "priorAttemptRef": first_ref, "priorReceiptRef": first_receipt, "followupAdmissionRef": prior_ref,
        "followupAttemptRef": second_ref, "followupReceiptRef": second_receipt,
        "journalRef": prior["journalRef"], **repairs,
    }


def empty_official_list(proof, target, earliest, *, exact_match_count=True):
    occupancy = proof.get("target_occupancy") or {}
    coverage = occupancy.get("coverage") or {}
    pages = coverage.get("pages") or []
    page = pages[0] if len(pages) == 1 else {}
    first, last = stamp(page.get("request_started_at")), stamp(page.get("response_observed_at"))
    observed = stamp(proof.get("observed_at"))
    return (all(occupancy.get(key) is True for key in ("direct_layer_only", "complete", "terminal_proven"))
            and no_target_name_collision(occupancy, target, elastic=True)
            and (not exact_match_count and "exact_name_match_count" not in occupancy
                 or type(occupancy.get("exact_name_match_count")) is int and occupancy["exact_name_match_count"] == 0)
            and coverage.get("kind") == "normal_ui_list_pagination" and coverage.get("all_types") is True
            and coverage.get("directory") == target and coverage.get("terminal") == "short_page"
            and type(coverage.get("page_size")) is int and coverage["page_size"] > 0
            and all(type(coverage.get(key)) is int and coverage[key] == count for key, count in
                    (("page_count", 1), ("returned_count", 0)))
            and all(type(page.get(key)) is int and page[key] == value for key, value in
                    (("page", 1), ("count", 0), ("http_status", 200), ("errno", 0)))
            and page.get("has_more") is not True and first and last and observed and earliest < first <= last <= observed)


def stopped_readback(workspace, task, manifest, browser, stopped_at, refs):
    receipt, receipt_ref = read_record(workspace, RECEIPTS, task["task_id"] + "-followup-stop-readback")
    proof = receipt["result"]["followup_stop_readback"]
    official_browser = proof.get("browser_binding") or {}
    match = proof.get("match_basis") or {}
    frozen = pinned(workspace, DECISIONS, task["inputs"]["frozen_selection_ref"])
    require(receipt.get("schema_version") == 1 and receipt.get("plan_version") == "V4"
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("task_id") == task["task_id"] and receipt.get("task_sha256") == refs["taskRef"]["sha256"]
            and receipt.get("session_id") == task["target_session_id"] and Path(receipt.get("cwd", "")) == workspace
            and receipt.get("state") == "needs_followup" and receipt.get("execution_allowed") is False
            and receipt.get("authorization_ref") is None
            and proof.get("formal_task_ref") == refs["taskRef"] and proof.get("plan_ref") == refs["planRef"]
            and proof.get("native_followup_attempt_ref") == refs["followupAttemptRef"]
            and proof.get("native_followup_receipt_ref") == refs["followupReceiptRef"]
            and stamp(proof.get("native_followup_receipt_observed_at")) == stopped_at
            and proof.get("native_state") == "readback_required" and proof.get("native_reason") == STOP_REASON
            and "native_cloud_submissions" in proof and proof["native_cloud_submissions"] is None
            and proof.get("native_submission_outcome_determined_by_this_readback") is False
            and proof.get("current_account_ref") == task["inputs"]["current_account_ref"]
            and all(official_browser.get(key) == browser[key] for key in ("browserSession", "accountTab"))
            and all(proof.get(key) is True for key in ("account_logged_in", "account_matches", "target_readback_verified"))
            and all(proof.get(key) is False for key in ("current_official_challenge_visible", "formal_tool_recalled",
                                                       "cloud_subdirectories_entered_or_listed", "save_or_download_attempted"))
            and proof.get("evidence_class") == "normal_dsh_browser_readback"
            and proof.get("target") == manifest["destination"]
            and all(match.get(key) == manifest[key] for key in ("article_id", "resource_version_id"))
            and match.get("item_rank") == 1 and match.get("comparison") == "exact_frozen_mother_folder_name_only"
            and match.get("range_manifest_ref") == frozen["items"][0]["range_manifest_ref"]
            and type(proof.get("cloud_submissions_this_readback")) is int and proof["cloud_submissions_this_readback"] == 0
            and empty_official_list(proof, manifest["destination"], stopped_at), "缺少原续槽停止后同账号、同目标的完整官网读回。")
    return receipt_ref, stamp(proof["observed_at"])


def validate_user_event(user_event, after, clock):
    require(isinstance(user_event, dict) and set(user_event) == USER_KEYS
            and all(isinstance(user_event[key], str) and USER_EVENT.fullmatch(user_event[key])
                    for key in ("thread_id", "turn_id", "message_id")), "缺少同一原任务的新用户授权记录。")
    confirmed = stamp(user_event.get("confirmed_at"))
    require(confirmed and after < confirmed <= clock and fresh({"observed_at": user_event["confirmed_at"]}, 1800, clock),
            "新用户授权必须晚于原续槽对账，并处于当前办理时效内。")
    return confirmed


def fresh_scope(workspace, task, manifest, browser, scope_inputs, scope_id, confirmed, clock):
    require(isinstance(scope_id, str) and scope_id.startswith(Path(scope_inputs["transfer_request_ref"]["path"]).stem + "-scope-"),
            "新核对任务未绑定原申请。")
    scope, scope_ref = read_record(workspace, TASKS, scope_id)
    receipt, receipt_ref = read_record(workspace, RECEIPTS, scope_id, missing=True)
    require(receipt is not None, "原专用 DSH 的本次实际只读回执尚未到达。")
    attempt, _ = read_record(workspace, DISPATCHES, scope_id, suffix=".attempt.json")
    accepted, _ = read_record(workspace, DISPATCHES, scope_id, suffix=".accepted.json")
    proof = receipt["result"]["dedicated_transfer_readback"]
    observed = stamp(proof.get("observed_at"))
    sequence = (confirmed, stamp(scope.get("observed_at")), stamp(attempt.get("at")), stamp(accepted.get("at")), observed, clock)
    session = task["target_session_id"]
    require(scope == task_record(scope_id, scope["observed_at"], scope_inputs) and all(sequence)
            and list(sequence) == sorted(sequence) and confirmed < observed
            and scope_dispatch(workspace, scope_id, scope_ref) == ("notification_accepted", session)
            and receipt.get("schema_version") == 1 and receipt.get("plan_version") == "V4"
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("task_id") == scope_id and receipt.get("task_sha256") == scope_ref["sha256"]
            and receipt.get("session_id") == session and Path(receipt.get("cwd", "")) == workspace
            and receipt.get("execution_allowed") is False and receipt.get("state") == "needs_followup"
            and fresh(proof, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, clock), "新官网范围回证未按原会话接收或已过期。")
    require(proof.get("evidence_class") == "normal_dsh_browser_readback" and proof.get("browser_binding") == browser
            and proof.get("target") == manifest["destination"] and type(proof.get("cloud_submissions")) is int
            and proof["cloud_submissions"] == 0
            and all(proof.get(key) == scope_inputs[key] for key in (
                "acquisition_scope", "transfer_request_ref", "current_account_ref", "capacity_policy_ref"))
            and all(proof.get(key) is True for key in ("account_matches", "account_logged_in", "target_readback_verified",
                                                       "original_share_tab_restored"))
            and all(proof.get(key) is False for key in ("current_official_challenge_visible", "cloud_children_accessed",
                                                        "cloud_subdirectories_entered_or_listed", "legacy_queue_changed")),
            "新官网浏览器、选择的账号、目标或只读范围不一致。")
    earlier = pinned(workspace, RECEIPTS, task["inputs"]["scope_receipt_ref"])["result"]["dedicated_transfer_readback"]
    if choice := earlier.get("account_selection_readback"):
        actual = proof.get("account_selection_readback") or {}
        require(actual.get("previous_official_receipt_ref") == choice.get("previous_official_receipt_ref")
                and actual.get("evidence_class") == choice.get("evidence_class")
                and all(actual.get(key) is True for key in ("same_registered_session", "same_selected_browser_and_account_tab",
                                                            "official_personal_drive_logged_in")), "新官网账号不能与已选账号对应。")
    items, ranges = proof.get("item_results"), proof.get("range_manifests")
    require(isinstance(items, list) and len(items) == 1 and isinstance(ranges, list) and len(ranges) == 1,
            "新官方范围须仍为原唯一母文件夹。")
    item = items[0]
    new_manifest = pinned(workspace, RANGES, ranges[0])
    size = new_manifest["size_evidence"]
    compare_size = lambda evidence: {key: value for key, value in evidence.items() if key != "observed_at"}
    capacity = proof.get("capacity") or {}
    require(all(new_manifest.get(key) == manifest.get(key) for key in SOURCE_FIELDS)
            and compare_size(size) == compare_size(manifest["size_evidence"])
            and all(item.get(key) == manifest[key] for key in VERSION_FIELDS)
            and item.get("item_rank") == 1 and type(item.get("root_count")) is int and item["root_count"] == 1
            and item.get("browser_tab_id") == browser["panTab"] and item.get("project_folder_visible") is True
            and item.get("canonical_share_sha256") == manifest["share_sha256"]
            and item.get("source_root_id") == manifest["roots"][0]["source_id"] and item.get("size_evidence") == size
            and all(item.get(key) is False for key in ("security_verification_visible", "login_required", "site_rejection_visible"))
            and capacity.get("official_full_hint_visible") is not True
            and elastic_capacity_observation(capacity, size.get("bytes"), clock=observed)
            and empty_official_list(proof, manifest["destination"], confirmed, exact_match_count=False),
            "新官网母项、容量或目标占用未核实，保留原操作。")
    return scope_ref, receipt_ref, observed


def verify_no_later_preclaim(workspace, task, manifest, started, ended, prior, refs):
    source = pinned(workspace, CLAIMS, prior["sourcePreclaimRef"])
    pinned(workspace, CLAIMS, prior["targetPreclaimRef"])
    share = source["shareUrl"]
    no_journal_claim(workspace, refs["journalRef"], manifest, share, refs["taskRef"])
    for glob, key in (("quick-source-*.json", "articleId"), ("quick-target-occupancy-*.json", "article_id")):
        for path in (workspace / CLAIMS).glob(glob):
            written = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if started <= written <= ended:
                row, _ = read_record(workspace, CLAIMS, path.stem)
                require(row.get(key) != manifest["article_id"], "第二次执行出现新的已写申领前证据，须独立对账。")
    require(read_record(workspace, DISPATCHES, task["task_id"], missing=True, suffix=".native-corrective-attempt.json")[0] is None
            and read_record(workspace, RECEIPTS, task["task_id"] + "-native-corrective-run", missing=True)[0] is None,
            "原任务已有再次接续结果，只能对账。")


def build_renewal(workspace, task_id, scope_id, user_event, *, clock, observed_at=None, phase):
    task, scope_inputs, manifest, browser, began, stopped_at, prior, refs = fixed_attempts(workspace, task_id)
    official_ref, official_at = stopped_readback(workspace, task, manifest, browser, stopped_at, refs)
    confirmed = validate_user_event(user_event, official_at, clock)
    new_task_ref, new_receipt_ref, scope_at = fresh_scope(workspace, task, manifest, browser, scope_inputs,
                                                         scope_id, confirmed, clock)
    made_at = observed_at or clock.isoformat()
    made = stamp(made_at)
    require(made and scope_at <= made <= clock and fresh({"observed_at": made_at}, CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, clock),
            "追加办理依据已过期或早于本次只读回执。")
    if phase == "before_start":
        verify_no_later_preclaim(workspace, task, manifest, began, stopped_at, prior, refs)
    else:
        require(phase == "execution", "续作校验阶段不受支持。")
    return {"schema_version": 1, "producer": "codex-control", "reason": REASON, "observed_at": made_at,
            **refs, "officialReadbackRef": official_ref, "refreshTaskRef": new_task_ref,
            "refreshReceiptRef": new_receipt_ref, "userEvent": user_event}


def inspect_renewal(workspace, task_id, *, scope_id, user_event, clock=None):
    """Prepare a candidate admission in memory; never write or dispatch it."""
    return build_renewal(workspace, task_id, scope_id, user_event,
                         clock=clock or datetime.now(timezone.utc), phase="before_start")


def verify_renewal(workspace, task_id, admission, *, clock=None, phase="before_start"):
    """Verify an already-pinned admission before launch or while its exact slot runs."""
    scope_id = Path(admission["refreshTaskRef"]["path"]).stem
    expected = build_renewal(workspace, task_id, scope_id, admission["userEvent"],
                             clock=clock or datetime.now(timezone.utc), observed_at=admission["observed_at"], phase=phase)
    return admission == expected
