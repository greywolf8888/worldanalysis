"""Consume qualified cloud candidates through the existing dedicated DSH exchange.

Called by the existing coordinator, never by a GET handler.  Candidate preparation
is read-only.  A separate, exact user authorization and a current DSH scope proof
are required before a single mother-folder recycle task can be sent.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from cloud_cleanup_candidates import checked_json, current_candidates
from transfer_requests import (TASKS, RECEIPTS, DECISIONS, DISPATCHES, publish_record,
                               read_record, task_record)

REVIEW = "dedicated_cloud_cleanup_review"
RECYCLE = "dedicated_cloud_cleanup_recycle"
CANDIDATES = "_exchange/codex/cleanup/cloud-candidates/"
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)
KEYS = ("account_namespace", "target", "cloud_root_id", "project_id",
        "resource_version_id", "local_preservation_sha256")
SESSION = re.compile(r"session-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def require(test, message):
    if not test:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def fresh(value, seconds=900):
    try:
        at = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return at.tzinfo is not None and 0 <= (datetime.now(timezone.utc) - at).total_seconds() <= seconds
    except (ValueError, TypeError, AttributeError):
        return False


def registered_session(workspace):
    from cloud_destination_readback import registered_session as read_session
    session = read_session(workspace)
    require(isinstance(session, str) and SESSION.fullmatch(session), "专用DSH会话待核对")
    return session


def identity(result, row, projection):
    local = [item for item in projection["object_groups"]["local_originals"]
             if item.get("project_id") == row["project_id"]
             and item.get("resource_version_id") == row["resource_version_id"]]
    require(len(local) == 1, "本地项目保全版本不唯一")
    return dict(account_namespace=result["account_namespace"], target=result["target"],
                cloud_root_id=row["cloud_root_id"], project_id=row["project_id"],
                resource_version_id=row["resource_version_id"],
                local_preservation_sha256=digest(local[0]))


def task_id(key, phase):
    return f"cloud-cleanup-{key[:40]}-{phase}"


def current_local_object(workspace, projection, core):
    """Reuse the existing physical-identity and same-edition retirement verifier."""
    from cleanup_projection import (PROJECT_FOLDER, checked_receipt, exact_path,
                                    project_folder_object)
    rows = [row for row in projection["object_groups"]["local_originals"]
            if row.get("project_id") == core["project_id"]
            and row.get("resource_version_id") == core["resource_version_id"]]
    require(len(rows) == 1, "本地项目保全依据不唯一")
    row = rows[0]
    path = workspace / row["evidence"]
    require(path.is_relative_to(workspace / "_exchange/codex/cleanup/project-folders"),
            "本地保全未绑定整母目录回执")
    receipt, scope = checked_receipt(workspace, path, PROJECT_FOLDER)
    basis = scope["basis"]
    batch = exact_path(workspace, basis["batch"], "file")
    with batch.open("rb") as stream:
        raw = stream.read(16_000_001)
    require(len(raw) <= 16_000_000, "本地批次超出核对范围")
    registration = [item for item in json.loads(raw.decode("utf-8-sig"))["projects"]
                    if item.get("id") == core["project_id"]]
    require(len(registration) == 1, "当前本地批次项目不唯一")
    require(basis["project_id"] == core["project_id"], "本地保全项目不一致")
    project = {"title": row.get("title"), "textbook": {
        "entry": basis["entry"], "relation": "own", "current_sha256": basis["current_body_sha256"],
        "registered_sha256": basis["parent_body_sha256"]}}
    actual = project_folder_object(workspace, path, receipt, scope, project, batch,
                                   registration[0], exact_path(workspace, basis["origin"], "directory", allow_missing=True))
    require(all(actual.get(key) == row.get(key) for key in
                ("project_id", "resource_version_id", "object", "evidence", "retained"))
            and actual.get("state") == "recycled"
            and actual.get("authorization_state") == "verified_prior_scope", "本地保全或当前保留件已经变化")
    return actual


def validate_basis(workspace, inputs):
    core = inputs["candidate_identity"]
    require(set(core) == set(KEYS) and all(isinstance(core[k], str) and core[k] for k in KEYS)
            and re.fullmatch(r"(?:uid|username)-[a-f0-9]{64}", core["account_namespace"])
            and re.fullmatch(r"[a-f0-9]{64}", core["local_preservation_sha256"])
            and core["cloud_root_id"].isdecimal(),
            "云清理对象身份不完整")
    ref = inputs["local_projection_ref"]
    require(re.fullmatch(re.escape(CANDIDATES) + r"local-[a-f0-9]{64}\.json", ref["path"] or "")
            and ref["sha256"] == inputs["local_projection_sha256"], "本地保全投影引用无效")
    projection = checked_json(workspace, ref, CANDIDATES, 4_000_000)
    latest = current_candidates(workspace, projection)
    require(latest["account_namespace"] == core["account_namespace"] and latest["target"] == core["target"],
            "当前云账号或目标已经变化")
    matches = [row for row in latest["entries"] if row.get("cloud_root_id") == core["cloud_root_id"]
               and row.get("project_id") == core["project_id"]
               and row.get("resource_version_id") == core["resource_version_id"] and row.get("local_candidate") is True]
    require(len(matches) == 1 and latest.get("execution_allowed") is False, "当前母项没有唯一合格本地保全候选")
    # A later account observation or another project's preservation does not
    # create a new cleanup operation or revoke an unchanged object authorization.
    original_account = checked_json(workspace, inputs["account_readback_ref"], RECEIPTS, 1_000_000)
    from cloud_cleanup_candidates import account_namespace
    require(account_namespace(original_account["result"]["dedicated_storage_readback"]) == core["account_namespace"],
            "原任务所属账号不一致")
    local = current_local_object(workspace, projection, core)
    require(digest(local) == core["local_preservation_sha256"], "本地项目保全版本已变化")
    return core


def bound_receipt(workspace, task, task_ref):
    name = task["task_id"]
    receipt, ref = read_record(workspace, RECEIPTS, name, missing=True, max_bytes=1_000_000)
    if receipt is None:
        return None, None
    attempt, _ = read_record(workspace, DISPATCHES, name, missing=True, suffix=".attempt.json")
    accepted, _ = read_record(workspace, DISPATCHES, name, missing=True, suffix=".accepted.json")
    expected = {"taskId": name, "sessionId": task["target_session_id"], "sha256": task_ref["sha256"],
                "kind": task["inputs"]["kind"]}
    require(attempt and accepted and accepted.get("accepted") is True
            and all(attempt.get(k) == v and accepted.get(k) == v for k, v in expected.items()),
            "云任务发送或接收身份尚未对账")
    require(receipt.get("schema_version") == 1 and receipt.get("record_type") == "dsh_receipt"
            and receipt.get("producer") == "dsh" and receipt.get("plan_version") == "V4"
            and receipt.get("demo") is not True and receipt.get("task_id") == name
            and receipt.get("session_id") == task["target_session_id"]
            and receipt.get("task_sha256") == task_ref["sha256"]
            and receipt.get("execution_allowed") is task["execution_allowed"]
            and receipt.get("authorization_ref") == task["authorization_ref"]
            and receipt.get("cwd") in (".", str(workspace), workspace.as_posix())
            and receipt.get("state") in ("needs_followup", "ready_for_review"), "云回执与原任务不一致")
    proof = (receipt.get("result") or {}).get(task["inputs"]["kind"])
    require(isinstance(proof, dict) and proof.get("candidate_identity") == task["inputs"]["candidate_identity"],
            "云回执属于其它对象或保全版本")
    return receipt, ref


def verified_review(workspace, task, task_ref, *, require_fresh=False):
    receipt, ref = bound_receipt(workspace, task, task_ref)
    require(receipt is not None and receipt.get("state") == "ready_for_review", "DSH当前母项范围尚未合格")
    proof = receipt["result"][REVIEW]
    require(proof.get("evidence_class") == "normal_dsh_browser_readback"
            and proof.get("cloud_submissions") == 0 and proof.get("direct_parent_only") is True
            and proof.get("cloud_subdirectories_entered_or_listed") is False
            and proof.get("account_matches") is True and proof.get("target_verified") is True
            and proof.get("current_official_challenge_visible") is False
            and proof.get("mother_is_same_preserved_version") is True
            and proof.get("no_unpreserved_changes_proven") is True, "云母项尚不能证明没有未保全变化")
    evidence = checked_json(workspace, proof["scope_evidence_ref"], "_exchange/dsh/cloud-cleanup", 1_000_000)
    require(evidence.get("candidate_identity") == proof["candidate_identity"]
            and evidence.get("evidence_class") == "normal_dsh_browser_readback"
            and isinstance(evidence.get("unchanged_scope_basis"), str)
            and bool(evidence["unchanged_scope_basis"].strip()), "云母项范围实证不完整")
    if require_fresh:
        require(fresh(proof.get("observed_at")), "云母项范围读回已过期，保留原任务待核")
    return ref


def refresh_phase(auth_ref, account_ref):
    # A genuine new authorization/account observation can trigger one successor.
    # Time passing or repeated coordinator ticks cannot change this identity.
    return "review-" + digest([auth_ref, account_ref])[:12]


def active_review(workspace, key, auth_ref):
    original, original_ref = read_record(workspace, TASKS, task_id(key, "review"))
    original_scope = verified_review(workspace, original, original_ref)
    receipt, _ = bound_receipt(workspace, original, original_ref)
    if fresh(receipt["result"][REVIEW].get("observed_at")):
        return original_scope
    pointer = workspace / ".runtime/v4-storage-audit/cloud-readback-current.json"
    account_ref = json.loads(pointer.read_text(encoding="utf-8-sig"))
    successor, successor_ref = read_record(workspace, TASKS, task_id(key, refresh_phase(auth_ref, account_ref)), missing=True)
    require(successor is not None and successor["inputs"].get("scope_refresh_authorization_ref") == auth_ref
            and successor["inputs"].get("previous_review_receipt_ref") == original_scope
            and successor["inputs"].get("candidate_identity") == original["inputs"]["candidate_identity"],
            "旧范围已过期，等待原操作的同版只读后继")
    return verified_review(workspace, successor, successor_ref, require_fresh=True)


def authorization(workspace, key, core, session):
    record, ref = read_record(workspace, DECISIONS, f"cloud-cleanup-{key[:40]}", missing=True)
    if record is None:
        return None
    require(record.get("schema_version") == 1 and record.get("record_type") == "course_cloud_cleanup_authorization"
            and record.get("actor") == "user" and record.get("decision") == "approve"
            and record.get("operation") == "recycle_one_exact_course_mother"
            and record.get("execution_allowed") is True and record.get("candidate_identity") == core
            and record.get("session_id") == session and record.get("permanent_delete") is False
            and record.get("empty_recycle_bin") is False
            and isinstance(record.get("human_message_ref"), str) and bool(record["human_message_ref"].strip()),
            "云清理授权不覆盖当前账号、母项、版本及目的")
    return ref


def ensure_task(workspace, key, phase, inputs, session, authorization_ref=None):
    name = task_id(key, phase)
    prior, ref = read_record(workspace, TASKS, name, missing=True)
    if prior is not None:
        require(prior.get("inputs", {}).get("candidate_identity") == inputs["candidate_identity"]
                and prior.get("inputs", {}).get("kind") == inputs["kind"]
                and prior.get("target_session_id") == session
                and prior.get("authorization_ref") == authorization_ref, "原云任务绑定已变化，需先对账")
        return prior, ref
    task = task_record(name, now(), inputs, session=session, authorization=authorization_ref)
    return task, publish_record(workspace, TASKS, name, task)


def notify_once(workspace, task, task_ref, notify):
    name = task["task_id"]
    attempt, _ = read_record(workspace, DISPATCHES, name, missing=True, suffix=".attempt.json")
    if attempt is not None:
        require(attempt.get("sha256") == task_ref["sha256"] and attempt.get("sessionId") == task["target_session_id"],
                "既有云操作尝试需对账")
        accepted, _ = read_record(workspace, DISPATCHES, name, missing=True, suffix=".accepted.json")
        matched = (accepted and accepted.get("accepted") is True
                   and all(accepted.get(k) == v for k, v in
                           {"taskId": name, "sha256": task_ref["sha256"], "sessionId": task["target_session_id"]}.items()))
        return "awaiting_dsh" if matched else "result_unknown"
    rejected_id = name + "-notification-rejected"
    rejected, _ = read_record(workspace, DISPATCHES, rejected_id, missing=True)
    if rejected is not None:
        require(rejected.get("task_ref") == task_ref, "原通知拒绝记录需对账")
        return "dispatch_rejected"
    try:
        if notify is None:
            args = [sys.executable, "-B", "-X", "utf8", str(workspace / "_tools/dsh_dedicated.py"),
                    "notify-cloud-cleanup", name]
            response = subprocess.run(args, cwd=workspace, capture_output=True, timeout=40, check=True,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            require(len(response.stdout) <= 65_536, "云通知结果超出范围，请核原尝试")
            result = json.loads(response.stdout)
        else:
            result = notify(name)
        require(result.get("accepted") is True, "云任务尚未确认接收，请核原尝试")
    except ERRORS as error:
        # An attempted notification stays fenced even when its return is lost.
        attempt, _ = read_record(workspace, DISPATCHES, name, missing=True, suffix=".attempt.json")
        if attempt is not None:
            return "result_unknown"
        detail = str(error)
        if isinstance(error, subprocess.CalledProcessError):
            detail = (error.stderr or b"").decode("utf-8", errors="replace")[:2048] or detail
        # A known pre-submission busy response is a wait condition.  Unknown or
        # policy/permission failures are recorded once, never retried by variants.
        if "Dispatch requires an idle main session" in detail:
            return "executable" if task["execution_allowed"] else "awaiting_dsh_scope"
        publish_record(workspace, DISPATCHES, rejected_id,
                       {"record_type": "cloud_cleanup_notification_rejected", "task_ref": task_ref,
                        "observed_at": now(), "returned_error": detail, "retry_allowed": False})
        return "dispatch_rejected"
    return "awaiting_dsh"


def verified_effect(workspace, action, action_ref):
    receipt, receipt_ref = bound_receipt(workspace, action, action_ref)
    if receipt is None:
        return None
    core = action["inputs"]["candidate_identity"]
    require(action["inputs"].get("kind") == RECYCLE and action.get("execution_allowed") is True
            and action.get("task_id") == task_id(digest(core), "recycle")
            and action.get("authorization_ref") == authorization(workspace, digest(core), core, action["target_session_id"])
            and action.get("authorization_ref") is not None, "回收回执缺少原确切执行身份与授权")
    reservation, reservation_ref = read_record(workspace, DISPATCHES, action["task_id"] + "-operation", missing=True)
    require(reservation and reservation.get("task_ref") == action_ref
            and reservation.get("candidate_identity") == core
            and reservation.get("session_id") == action["target_session_id"], "实际云操作未绑定原单次预留")
    proof = receipt["result"][RECYCLE]
    require(receipt.get("state") == "ready_for_review"
            and proof.get("operation_state") == "recycled_verified_exact_id"
            and proof.get("cloud_submissions") == 1 and proof.get("parent_same_id_present") is False
            and proof.get("recycle_bin_same_id_present") is True
            and proof.get("cloud_subdirectories_entered_or_listed") is False
            and proof.get("permanent_delete_attempted") is False and proof.get("recycle_bin_emptied") is False,
            "原云操作结果尚未核清，禁止再次删除")
    require(proof.get("operation_reservation_ref") == reservation_ref, "实际云操作回证不属于原单次预留")
    require(proof.get("evidence_class") == "normal_dsh_browser_readback", "云结果缺少官方正常读回依据")
    verified = checked_json(workspace, proof["recycle_readback_ref"], "_exchange/dsh/cloud-cleanup", 1_000_000)
    require(verified.get("candidate_identity") == core and verified.get("parent_same_id_present") is False
            and verified.get("recycle_bin_same_id_present") is True, "实际回收读回缺失或错对象")
    return core, receipt_ref


def consume_recycle(workspace, action, action_ref):
    effect = verified_effect(workspace, action, action_ref)
    if effect is None:
        return None
    core, receipt_ref = effect
    projection = checked_json(workspace, action["inputs"]["local_projection_ref"], CANDIDATES, 4_000_000)
    local_state, local_reason = "verified", None
    try:
        local = current_local_object(workspace, projection, core)
        require(digest(local) == core["local_preservation_sha256"], "本地保全版本已变化")
    except ERRORS as error:
        # A later local/user edit cannot erase an already observed cloud effect.
        # Preserve the exact historical cloud result and expose the new local gap.
        local_state, local_reason = "needs_reconcile", str(error)
    permanent = {"schema_version": 1, "record_type": "cloud_cleanup_result", "candidate_identity": core,
                 "state": "recycled_verified_exact_id", "receipt_ref": receipt_ref,
                 "prevent_unchanged_reacquisition": True}
    permanent_ref = publish_record(workspace, CANDIDATES + core["account_namespace"] + "/",
                                   "processed-" + digest(core)[:40], permanent)
    return {"state": "recycled", "receipt_ref": receipt_ref, "permanent_record_ref": permanent_ref,
            "local_preservation_current": local_state, "local_preservation_reason": local_reason}


def processed_cloud_identity(workspace, *, account_namespace, target, cloud_root_id,
                             resource_version_id, project_id=None):
    """Lightweight exact-identity lookup for existing transport/dedup readers.

    This reads only bounded exchange records, never media or a cloud surface.
    A name match, another account/version, or an ambiguous identity returns None.
    The coordinator may cache the result; it is not a new source of authority.
    """
    workspace = Path(workspace).resolve(strict=True)
    require(re.fullmatch(r"(?:uid|username)-[a-f0-9]{64}", account_namespace or ""), "处理记录账号无效")
    prefix = CANDIDATES + account_namespace + "/"
    paths = sorted((workspace / prefix).glob("processed-*.json"))
    require(len(paths) <= 2048, "账号处理记录超出有界范围")
    matches = []
    for path in paths:
        if not re.fullmatch(r"processed-[a-f0-9]{40}", path.stem):
            continue
        try:
            record, record_ref = read_record(workspace, prefix, path.stem)
            core = record["candidate_identity"]
            expected = dict(account_namespace=account_namespace, target=target, cloud_root_id=cloud_root_id,
                            resource_version_id=resource_version_id)
            if any(core.get(key) != value for key, value in expected.items()) or project_id is not None and core.get("project_id") != project_id:
                continue
            require(record.get("record_type") == "cloud_cleanup_result" and record.get("state") == "recycled_verified_exact_id"
                    and record.get("prevent_unchanged_reacquisition") is True
                    and path.stem == "processed-" + digest(core)[:40], "永久处理身份不一致")
            action, action_ref = read_record(workspace, TASKS, task_id(digest(core), "recycle"))
            effect = verified_effect(workspace, action, action_ref)
            require(effect is not None and effect == (core, record["receipt_ref"]), "永久处理记录与原真实回执不一致")
            matches.append({**record, "permanent_record_ref": record_ref, "original_operation_id": action["task_id"]})
        except ERRORS:
            continue
    return matches[0] if len(matches) == 1 else None


def reserve_operation(workspace, name):
    """DSH calls immediately before the normal official recycle click, once only."""
    workspace = Path(workspace).resolve(strict=True)
    task, task_ref = read_record(workspace, TASKS, name)
    require((task.get("inputs") or {}).get("kind") == RECYCLE and task.get("execution_allowed") is True,
            "仅确切已授权回收任务可预留操作")
    prior, ref = read_record(workspace, DISPATCHES, name + "-operation", missing=True)
    if prior is not None:
        require(prior.get("task_ref") == task_ref and prior.get("candidate_identity") == task["inputs"]["candidate_identity"]
                and prior.get("session_id") == task["target_session_id"], "原云操作预留身份不一致")
        return {"state": "reconcile_existing_only", "operation_reservation_ref": ref,
                "task_id": name, "candidate_identity": prior["candidate_identity"]}
    checked = check_dispatch(workspace, name)
    prior_receipt, _ = read_record(workspace, RECEIPTS, name, missing=True, max_bytes=1_000_000)
    require(prior_receipt is None, "已有云操作回执，禁止新增预留")
    reservation = {"record_type": "cloud_cleanup_operation_reservation", "task_ref": task_ref,
                   "candidate_identity": task["inputs"]["candidate_identity"],
                   "session_id": task["target_session_id"], "reserved_at": now(), "owner": uuid4().hex,
                   "review_receipt_ref": checked["current_review_receipt_ref"]}
    # publish_record uses exclusive link installation. A race cannot replace the
    # first reservation; a second invocation never receives start_once.
    try:
        ref = publish_record(workspace, DISPATCHES, name + "-operation", reservation)
    except (FileExistsError, ValueError):
        prior, ref = read_record(workspace, DISPATCHES, name + "-operation")
        require(prior.get("task_ref") == task_ref, "并发云操作预留需核对")
        return {"state": "reconcile_existing_only", "operation_reservation_ref": ref, "task_id": name,
                "candidate_identity": task["inputs"]["candidate_identity"]}
    return {"state": "start_once", "operation_reservation_ref": ref, "task_id": name,
            "candidate_identity": task["inputs"]["candidate_identity"]}


def check_dispatch(workspace, name, session=None):
    """Normal bridge preflight, repeated under its existing exclusive dispatch lock."""
    workspace = Path(workspace).resolve(strict=True)
    task, ref = read_record(workspace, TASKS, name)
    session = session or registered_session(workspace)
    inputs = task.get("inputs") or {}
    kind = inputs.get("kind")
    base_inputs = {"kind", "candidate_identity", "local_projection_ref", "local_projection_sha256", "account_readback_ref"}
    additional = {"review_receipt_ref"} if kind == RECYCLE else {"scope_refresh_authorization_ref", "previous_review_receipt_ref"}
    require(base_inputs <= inputs.keys() <= base_inputs | additional, "云任务包含不适用的输入字段")
    core = validate_basis(workspace, inputs)
    key = digest(core)
    require(kind in (REVIEW, RECYCLE)
            and task.get("target_role") == "dedicated_dsh" and task.get("target_session_id") == session
            and task.get("record_type") == "control_task" and task.get("producer") == "codex-control"
            and task.get("schema_version") == 1 and task.get("revision") == 1
            and task.get("record_id") == name and task.get("task_id") == name and task.get("demo") is not True
            and task.get("plan_version") == "V4" and task.get("state") == "ready"
            and task.get("receipt_path") == RECEIPTS + name + ".json"
            and task.get("execution_allowed") is (kind == RECYCLE), "云任务身份或执行阶段不一致")
    if kind == REVIEW:
        require(task.get("authorization_ref") is None, "只读核对不能带云删除授权")
        if name != task_id(key, "review"):
            auth_ref = authorization(workspace, key, core, session)
            require(auth_ref is not None and inputs.get("scope_refresh_authorization_ref") == auth_ref
                    and name == task_id(key, refresh_phase(auth_ref, inputs["account_readback_ref"])),
                    "只读后继缺少同范围有效授权或实际新依据")
            original, original_ref = read_record(workspace, TASKS, task_id(key, "review"))
            scope_ref = verified_review(workspace, original, original_ref)
            receipt, _ = bound_receipt(workspace, original, original_ref)
            try:
                prior_at = datetime.fromisoformat(receipt["result"][REVIEW]["observed_at"].replace("Z", "+00:00"))
                created_at = datetime.fromisoformat(task["observed_at"].replace("Z", "+00:00"))
                overdue_at_creation = (created_at - prior_at).total_seconds() > 900
            except (KeyError, ValueError, TypeError):
                overdue_at_creation = False
            require(inputs.get("previous_review_receipt_ref") == scope_ref and overdue_at_creation,
                    "只读后继未绑定已过期的原同版范围")
    else:
        require(name == task_id(key, "recycle"), "云操作身份与原母项不一致")
        auth_ref = authorization(workspace, key, core, session)
        require(task.get("authorization_ref") == auth_ref and auth_ref is not None, "云操作缺少独立具体授权")
        scope_ref = active_review(workspace, key, auth_ref)
    return {"task_id": name, "sha256": ref["sha256"], "session_id": session, "kind": kind,
            "relative": ref["path"], "execution_allowed": kind == RECYCLE,
            "candidate_identity": core,
            **({"current_review_receipt_ref": scope_ref} if kind == RECYCLE else {})}


def advance_cloud_cleanup(workspace, result, *, notify=None):
    """Advance only qualified objects; repeated/ambiguous notifications remain fenced."""
    workspace = Path(workspace).resolve(strict=True)
    require(result.get("execution_allowed") is False, "只读候选计算不能代替云操作授权")
    output = {"entries": [], "new_delete_candidates": result.get("new_delete_candidates"),
              "candidate_evaluation_complete": result.get("candidate_evaluation_complete") is True,
              "execution_allowed": False, "recycled_count": 0}
    for candidate in result.get("entries") or []:
        row = dict(candidate)
        output["entries"].append(row)
        if candidate.get("local_candidate") is not True:
            continue
        try:
            projection = checked_json(workspace, result["local_projection_ref"], CANDIDATES, 4_000_000)
            core = identity(result, candidate, projection)
            key = digest(core)
            session = registered_session(workspace)
            existing_action, existing_ref = read_record(workspace, TASKS, task_id(key, "recycle"), missing=True)
            if existing_action is not None:
                old_receipt, _ = bound_receipt(workspace, existing_action, existing_ref)
                if old_receipt is not None:
                    row.update(consume_recycle(workspace, existing_action, existing_ref))
                    output["recycled_count"] += 1
                    continue
                attempted, _ = read_record(workspace, DISPATCHES, existing_action["task_id"], missing=True, suffix=".attempt.json")
                reserved, _ = read_record(workspace, DISPATCHES, existing_action["task_id"] + "-operation", missing=True)
                if attempted is not None or reserved is not None:
                    row.update(state=notify_once(workspace, existing_action, existing_ref, notify)
                               if attempted is not None else "result_unknown", task_ref=existing_ref)
                    continue
            inputs = {"kind": REVIEW, "candidate_identity": core,
                      "local_projection_ref": result["local_projection_ref"],
                      "local_projection_sha256": result["local_projection_sha256"],
                      "account_readback_ref": result["account_readback"]}
            validate_basis(workspace, inputs)
            review, review_ref = ensure_task(workspace, key, "review", inputs, session)
            review_receipt, _ = bound_receipt(workspace, review, review_ref)
            if review_receipt is None:
                row["state"] = notify_once(workspace, review, review_ref, notify)
                row["task_ref"] = review_ref
                continue
            if review_receipt.get("state") != "ready_for_review":
                row.update(state="awaiting_dsh_scope", reason="当前母项范围尚未证明；保留原核对回执，不重复唤醒。")
                continue
            scope_ref = verified_review(workspace, review, review_ref)
            auth_ref = authorization(workspace, key, core, session)
            if auth_ref is None:
                row.update(state="awaiting_authorization", review_receipt_ref=scope_ref,
                           reason="确切母项已核，等待覆盖该对象的独立云回收授权。")
                continue
            if not fresh(review_receipt["result"][REVIEW].get("observed_at")):
                phase = refresh_phase(auth_ref, result["account_readback"])
                refresh_inputs = {**inputs, "scope_refresh_authorization_ref": auth_ref,
                                  "previous_review_receipt_ref": scope_ref}
                refreshed, refreshed_ref = ensure_task(workspace, key, phase, refresh_inputs, session)
                current_receipt, _ = bound_receipt(workspace, refreshed, refreshed_ref)
                if current_receipt is None:
                    row.update(state=notify_once(workspace, refreshed, refreshed_ref, notify), task_ref=refreshed_ref)
                    continue
                if current_receipt.get("state") != "ready_for_review":
                    row.update(state="awaiting_dsh_scope", task_ref=refreshed_ref,
                               reason="同版只读后继仍待核；同授权与依据不重复唤醒。")
                    continue
                scope_ref = verified_review(workspace, refreshed, refreshed_ref)
                if not fresh(current_receipt["result"][REVIEW].get("observed_at")):
                    row.update(state="awaiting_fresh_scope", task_ref=refreshed_ref,
                               reason="后继范围已过期；等待新的真实账号读回，再沿原操作接续，不重复授权或删除。")
                    continue
            action_inputs = {**inputs, "kind": RECYCLE, "review_receipt_ref": scope_ref}
            action, action_ref = ensure_task(workspace, key, "recycle", action_inputs, session, auth_ref)
            receipt, receipt_ref = bound_receipt(workspace, action, action_ref)
            if receipt is None:
                check_dispatch(workspace, action["task_id"], session)
                row.update(state=notify_once(workspace, action, action_ref, notify), task_ref=action_ref,
                           cloud_deletion_authorized=True)
                continue
            row.update(consume_recycle(workspace, action, action_ref))
            output["recycled_count"] += 1
        except ERRORS as error:
            row.update(state="needs_reconcile", reason=str(error), cloud_deletion_authorized=False)
    # A fresh official parent listing may already omit a recycled mother before
    # its receipt is consumed.  Read only this bounded existing task namespace;
    # never manufacture a fresh candidate or send a replacement operation.
    seen = {(row.get("project_id"), row.get("resource_version_id"), row.get("cloud_root_id")) for row in output["entries"]}
    paths = sorted((workspace / TASKS).glob("cloud-cleanup-*-recycle.json"))
    require(len(paths) <= 2048, "云回收待对账任务超出有界范围")
    for path in paths:
        if not re.fullmatch(r"cloud-cleanup-[a-f0-9]{40}-recycle", path.stem):
            continue
        try:
            action, action_ref = read_record(workspace, TASKS, path.stem)
            core = action["inputs"]["candidate_identity"]
            index = (core["project_id"], core["resource_version_id"], core["cloud_root_id"])
            if core["account_namespace"] != result.get("account_namespace") or core["target"] != result.get("target") or index in seen:
                continue
            outcome = consume_recycle(workspace, action, action_ref)
            if outcome is not None:
                output["entries"].append({**core, **outcome, "local_candidate": False})
                output["recycled_count"] += 1
        except ERRORS:
            # Keep the exact task and receipt available for explicit reconcile.
            # A malformed or old-account record cannot advance the current account.
            continue
    ready = [row for row in output["entries"] if row.get("state") == "executable"]
    if any(row.get("local_candidate") is True and row.get("state") not in ("retain", "recycled") for row in output["entries"]):
        output.update(new_delete_candidates=None, candidate_evaluation_complete=False)
    output["executable_count"] = len(ready)
    states = {row.get("state") for row in output["entries"]}
    output["state"] = next((value for value in ("dispatch_rejected", "result_unknown", "needs_reconcile", "needs_identity",
                                               "awaiting_authorization", "awaiting_fresh_scope", "executable", "awaiting_dsh", "awaiting_dsh_scope")
                            if value in states),
                           "recycled" if output["recycled_count"] else
                           "no_qualified_objects" if output["candidate_evaluation_complete"] else "not_calculated")
    return output
