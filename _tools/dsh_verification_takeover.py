"""Bind the current account and recover only the historical verification actually read back."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

import dsh_dedicated as dsh


SCOPE = "platform:baidu"
HASH = re.compile(r"[0-9a-f]{64}\Z")
CHECKPOINT = "20261126-100gb-baidu-platform-gate-cleared-page-only.json"
CHECKPOINT_SCHEMA = "wangzjk-baidu-verified-readable-original-page-checkpoint.v1"
OFFICIAL_ORIGIN = "https://pan.baidu.com"
ACCOUNT_BASIS = {"official_visible_account_id", "official_oauth_uinfo"}
UNAVAILABLE_REASONS = {"ordinary_access_code_required", "revoked", "not_found", "provider_unavailable",
                       "protected_input_unavailable", "verification_required"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def recovery_path(takeover, browser):
    available = takeover.get("original_page_accessible")
    reason = takeover.get("original_page_unavailable_reason")
    challenge = takeover.get("challenge_present")
    account = takeover.get("account_evidence")
    require(isinstance(account, dict) and account.get("basis") in ACCOUNT_BASIS
            and account.get("account_tab_id") == browser["accountTab"]
            and account.get("same_account_context") is True and account.get("read_challenge_present") is False,
            "需提供当前官方账号与目标的同一环境只读回证。")
    if available is True and reason is None and challenge is False:
        return "original_page_verified"
    require(available is False and isinstance(reason, str) and reason in UNAVAILABLE_REASONS
            and (challenge is True if reason == "verification_required" else challenge is None or challenge is False),
            "原暂停页不可用时，需保留具体原因及实际验证状态。")
    return "account_read_only_original_unavailable"


def inspect(queue, policy, task_id, checkpoint_sha256):
    from lib.manual_verification import hold_id, timestamp, verification_blocks
    import transfer_requests as requests

    workspace = dsh.PROJECT
    live = queue.status()
    route = policy.execution_route()
    require(live["control_phase"] == "paused" and route["mode"] in ("legacy", "paused")
            and (not live["lease"]["held"] or live["lease"]["owned_by_this_instance"]),
            "旧队列或转存任务在运行，请先核对当前状态。")
    blocks = {block["scope"]: block for block in live["blocks"]}
    block = next((row for row in verification_blocks({"blocks": blocks}) if row["scope"] == SCOPE), None)
    require(block is not None, "没有本入口可以处理的百度验证暂停。")
    episode = hold_id(block)
    original, original_ref = queue._evidence(queue.state_dir / "evidence" / CHECKPOINT)
    page_sha = original.get("canonical_share_sha256")
    require(original_ref["sha256"] == checkpoint_sha256 and original.get("schema") == CHECKPOINT_SCHEMA
            and original.get("existing_persisted_platform_gate") == [block]
            and isinstance(page_sha, str) and HASH.fullmatch(page_sha)
            and original.get("same_live_session_and_work_tab") is True
            and original.get("no_scope_change_or_cloud_write") is True,
            "原始暂停记录或原分享页指纹不匹配。")

    binding = dsh.read_desktop_binding()
    _, task_ref, task = dsh.task_file(task_id, requests.TASKS)
    require(task.get("target_role") == "dedicated_dsh" and task.get("execution_allowed") is False,
            "需使用登记专用会话的只读核对任务。")
    request_ref = (task.get("inputs") or {}).get("transfer_request_ref")
    if request_ref is not None:
        request_id = Path(request_ref["path"]).stem
        _, current_request = requests.read_record(workspace, requests.REQUESTS, request_id)
        current_task_id, _, current_task_ref = requests.current_scope(workspace, request_id, current_request)
        require(current_request == request_ref and current_task_id == task_id and current_task_ref == task_ref,
                "需使用同一申请当前的只读核对任务。")
    require(requests.scope_dispatch(workspace, task_id, task_ref) == ("notification_accepted", binding["session_id"]),
            "专用 DSH 尚未回证接收同一只读任务。")
    accepted, accepted_ref = requests.read_record(workspace, requests.DISPATCHES, task_id, suffix=".accepted.json")
    target = policy.receive_target(workspace)
    receipt_ref, proof = dsh.verified_takeover_readback(task_id, policy, binding, expected_target=target)
    takeover = proof.get("verification_takeover")
    observed = timestamp(proof.get("observed_at"))
    accepted_at = timestamp(accepted.get("at"))
    require(type(takeover) is dict and observed and accepted_at and observed >= accepted_at
            and takeover.get("episode") == episode and takeover.get("original_page_sha256") == page_sha
            and takeover.get("official_origin") == OFFICIAL_ORIGIN
            and type(takeover.get("cloud_writes")) is int and takeover["cloud_writes"] == 0,
            "需回证同一原暂停对象和当前官方环境，且云盘零写入。")
    recovery = recovery_path(takeover, proof["browser_binding"])
    return {
        "scope": SCOPE, "episode": episode, "queue_revision": live["revision"],
        "journal_revision": live["source_revisions"]["journal_revision"], "route": route,
        "original_checkpoint": original_ref, "original_page_sha256": page_sha,
        "session_id": binding["session_id"], "workspace_id": binding["workspace_id"],
        "task_ref": task_ref, "accepted_ref": accepted_ref, "receipt_ref": receipt_ref,
        "browser_binding": proof["browser_binding"], "account_id_sha256": takeover["account_id_sha256"],
        "target": target, "observed_at": proof["observed_at"], "recovery_path": recovery,
        "original_page_unavailable_reason": takeover.get("original_page_unavailable_reason"),
    }


def account_choice(queue, proposal):
    from lib.manual_verification import timestamp

    path = queue.state_dir / "evidence" / f"verification-account-{proposal['episode']}.json"
    identity = {name: proposal[name] for name in ("scope", "episode", "workspace_id", "account_id_sha256", "target")}
    identity["kind"] = "dedicated_verification_account_binding"
    if not path.exists() and not path.is_symlink():
        return path, identity, None
    binding, ref = queue._evidence(path)
    chosen_at = timestamp(binding.get("confirmed_at"))
    require(all(binding.get(name) == value for name, value in identity.items())
            and binding.get("confirmation_channel") == "local_operator_dialog"
            and binding.get("historical_identity_verified") is False
            and chosen_at and chosen_at <= datetime.now(timezone.utc),
            "当前官方账号或目标与已选绑定不同，需核对所选账号。")
    return path, identity, ref


def recover(queue, policy, task_id, checkpoint_sha256, *, apply=False):
    import transfer_requests as requests

    require(not dsh.DISPATCH_LOCK.exists() and not dsh.DISPATCH_LOCK.is_symlink(),
            "专用会话有未完成派发，请先核对。")
    proposal = inspect(queue, policy, task_id, checkpoint_sha256)
    path, identity, selected = account_choice(queue, proposal)
    release = proposal["recovery_path"] == "original_page_verified"
    base = {"scope": SCOPE, "episode": proposal["episode"], "target": proposal["target"],
            "receipt_ref": proposal["receipt_ref"], "recovery_path": proposal["recovery_path"],
            "original_page_unavailable_reason": proposal["original_page_unavailable_reason"]}
    if not apply:
        state = "awaiting_native_confirmation" if selected is None else (
            "ready_to_restore" if release else "account_bound_hold_retained")
        return {**base, "state": state}
    if selected is None and not requests.desktop_consent([
        f"网盘目标 {proposal['target']}", "接续范围 当前官方网盘账号与同一暂停资料",
    ], "请核对专用 DSH 窗口中当前登录的百度网盘账号。确认本次采用该账号。只有官方原暂停页的验证通过，程序才解除该次暂停。旧队列与结果未知的操作仍保留。",
            title="Worldanalysis · 确认采用的网盘账号", confirm_label="确认采用当前账号"):
        return {"state": "cancelled", "scope": SCOPE}
    confirmed_at = datetime.now(timezone.utc).isoformat()
    with dsh.dispatch_lock("verification_takeover"), queue.lease("verification-takeover"):
        require(inspect(queue, policy, task_id, checkpoint_sha256) == proposal,
                "确认期间网盘账号、回执或暂停记录有变化，请重新核对。")
        _, _, current_choice = account_choice(queue, proposal)
        require(current_choice == selected, "当前账号选择记录已变化，请重新核对。")
        if selected is None:
            choice = {**identity, "confirmation_channel": "local_operator_dialog", "confirmed_at": confirmed_at,
                      "initial_receipt_ref": proposal["receipt_ref"], "historical_identity_verified": False}
            dsh.create_record(path, choice)
            _, _, current_choice = account_choice(queue, proposal)
        if not release:
            return {**base, "state": "account_bound_hold_retained", "binding_ref": current_choice,
                    "verification_recovered": False, "queue_phase": "paused", "cloud_submissions": 0}
        decision = {**proposal, "kind": "dedicated_verification_takeover",
                    "historical_identity_verified": False, "account_binding_ref": current_choice,
                    "confirmation_channel": "local_operator_dialog" if selected is None else "existing_local_account_binding",
                    "confirmed_at": confirmed_at if selected is None else None}
        evidence = queue.state_dir / "evidence" / f"verification-takeover-{uuid4().hex}.json"
        dsh.create_record(evidence, decision)
        written, decision_ref = queue._evidence(evidence)
        require(written == decision, "本机确认记录写入后有变化，请先对账。")
        return queue._recover_dedicated_verification(proposal["episode"], evidence,
                    decision_sha256=decision_ref["sha256"], queue_revision=proposal["queue_revision"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="按原暂停记录与专用 DSH 实读回证恢复当次百度验证。")
    parser.add_argument("task_id", help="已完成的专用 DSH 只读核对任务编号")
    parser.add_argument("--checkpoint-sha256", required=True, help="原暂停页存档的 SHA-256")
    parser.add_argument("--apply", action="store_true", help="打开本机确认窗口并在确认后再次核对")
    args = parser.parse_args(argv)
    try:
        require(HASH.fullmatch(args.checkpoint_sha256), "原暂停存档指纹无效。")
        policy = dsh.transfer_policy()
        queue = policy.CrawlQueue(policy.BRANCH / "state")
        result = recover(queue, policy, args.task_id, args.checkpoint_sha256, apply=args.apply)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
