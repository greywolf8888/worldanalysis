"""Read-only checks for one exact Journal refusal after a durable Native marker."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from runpy import run_path

from bootstrap_refresh import CLAIMS, PLANS, ROUTES, original_binding, pinned
from cloud_destination_readback import DEDICATED_ROOT
from confirm_gate import fresh, stamp
from transfer_requests import (DECISIONS, DISPATCHES, RECEIPTS, TASKS, protocol_path, read_record,
                               reference, require)


BRANCH = Path("_ingest/wangzjk-to-pan")
JOURNAL = (BRANCH / "state/journal.json").as_posix()
STOP_REASON = "PLAN_STOPPED_READ_JOURNAL_NO_REPLAY"
REASON = "JOURNAL_TARGET_REFUSED_BEFORE_CLAIM"
REPAIRS = {"repairedJournalRef": (BRANCH / "lib/journal.py").as_posix(),
           "repairedCheckpointRef": (BRANCH / "quick-checkpoint.py").as_posix(),
           "repairedFastRef": (BRANCH / "fast-agent.mjs").as_posix()}


def exact_file(workspace, path, *, max_bytes):
    target = workspace / path
    require(target.is_file() and not target.is_symlink() and target.resolve(strict=True) == target,
            "本机对账文件位置无法核实。")
    with target.open("rb") as stream:
        data = stream.read(max_bytes + 1)
    require(0 < len(data) <= max_bytes, "本机对账文件范围无效。")
    return data, reference(path, data)


def repair_refs(workspace, approved):
    require(isinstance(approved, dict) and set(approved) == set(REPAIRS), "缺少已核对的修复源码指纹。")
    for field, path in REPAIRS.items():
        _, actual = exact_file(workspace, path, max_bytes=512_000)
        require(actual == approved[field], "已核对的修复源码发生变化。")
    return approved


def stopped_task(workspace, task_id, clock):
    task, task_ref = read_record(workspace, TASKS, task_id)
    inputs = task["inputs"]
    session = task["target_session_id"]
    _, _, browser, manifest, original, _ = original_binding(
        workspace, task_id, task_ref, task, inputs["scope_receipt_ref"])
    _, route_ref = read_record(workspace, ROUTES, "transfer-route", max_bytes=4096)
    prior, prior_ref = read_record(workspace, DISPATCHES, task_id, suffix=".native-attempt.json")
    stopped, stopped_ref = read_record(workspace, RECEIPTS, task_id + "-native-run")
    normal_stop = pinned(workspace, RECEIPTS, original["stop_ref"])
    accepted, accepted_ref = read_record(workspace, DISPATCHES, task_id, suffix=".accepted.json")
    decision = pinned(workspace, DECISIONS, task["authorization_ref"])
    plan, plan_ref = read_record(workspace, PLANS, task_id)
    facts = stopped["result"]["confirmed_transfer"]
    refresh = prior.get("contractRefreshRef")
    repair_intent, _ = read_record(workspace, DECISIONS, task_id + "-bootstrap-refresh")
    accepted_at, attempt_at, stopped_at = map(stamp, (accepted.get("at"), prior.get("observed_at"), facts.get("observed_at")))
    require(route_ref == original["route_ref"] == repair_intent.get("route_ref")
            and repair_intent.get("task_ref") == task_ref and repair_intent.get("stop_ref") == original["stop_ref"]
            and isinstance(refresh, dict) and set(refresh) == {"path", "sha256"}
            and Path(refresh["path"]).stem == Path(repair_intent["refresh_task_ref"]["path"]).stem
            and pinned(workspace, RECEIPTS, refresh)["session_id"] == session
            and task.get("execution_allowed") is True and inputs.get("receive_target") == manifest["destination"] == DEDICATED_ROOT
            and prior.get("taskId") == task_id and prior.get("sessionId") == session and prior.get("taskRef") == task_ref
            and prior.get("acceptanceRef") == accepted_ref == original["acceptance_ref"]
            and prior.get("preflightRef") == inputs["scope_receipt_ref"]
            and prior.get("planRef") == facts.get("plan_ref") == plan_ref and plan.get("confirmation_task_ref") == task_ref
            and plan.get("execution_allowed") is True and plan.get("acquisition_scope") == "project_folder"
            and len(plan["items"]) == 1 and plan["items"][0].get("range_manifest_ref") == original["range_manifest_ref"]
            and plan["items"][0].get("receive_target") == DEDICATED_ROOT
            and stopped.get("record_type") == "dsh_receipt" and stopped.get("producer") == "dsh"
            and stopped.get("task_id") == task_id and stopped.get("task_sha256") == task_ref["sha256"]
            and stopped.get("session_id") == session and Path(stopped.get("cwd", "")) == workspace
            and stopped.get("state") == "needs_followup" and stopped.get("execution_allowed") is True
            and facts.get("state") == "readback_required" and facts.get("reason") == STOP_REASON
            and "cloud_submissions" in facts and facts["cloud_submissions"] is None
            and facts.get("verified") == [] and facts.get("unresolved") == [] and facts.get("human_verification") is False
            and facts.get("acquisition_scope") == "project_folder" and facts.get("item_rank") == 1
            and accepted_at and attempt_at and stopped_at and accepted_at <= attempt_at <= stopped_at <= clock
            and fresh({"observed_at": decision.get("scope_activation_at")}, 1800, accepted_at)
            and fresh({"observed_at": accepted.get("at")}, 1800, clock),
            "原正式申领、回执、专用会话或当次授权时效未核清。")
    for suffix in ("-followup", "-corrective"):
        require(read_record(workspace, DISPATCHES, task_id, missing=True, suffix=f".native{suffix}-attempt.json")[0] is None
                and read_record(workspace, RECEIPTS, task_id + f"-native{suffix}-run", missing=True)[0] is None,
                "原任务已有后续执行记录，继续对账。")
    return task, manifest, browser, attempt_at, stopped_at, {
        "taskRef": task_ref, "priorAttemptRef": prior_ref, "priorReceiptRef": stopped_ref, "planRef": plan_ref,
        "routeRef": route_ref, "journalRef": normal_stop["result"]["confirmed_transfer"][
            "journal_readonly_reconciliation"]["journal_ref"],
    }


def preclaim_evidence(workspace, manifest, attempt_at, stopped_at, source_id, target_id):
    require(re.fullmatch(r"quick-source-[a-f0-9]{32}", source_id)
            and re.fullmatch(r"quick-target-occupancy-[a-f0-9]{32}", target_id), "缺少原尝试的本机母项观察记录。")
    source, source_ref = read_record(workspace, CLAIMS, source_id)
    target, target_ref = read_record(workspace, CLAIMS, target_id)
    inventory = target["inventory"]
    times = [stamp(source.get("observedAt")), stamp(inventory.get("observed_at"))]
    target_time, source_time = (datetime.fromtimestamp(protocol_path(workspace, CLAIMS, item).stat().st_mtime,
                                                       timezone.utc) for item in (target_id, source_id))
    share = source.get("shareUrl")
    require(source.get("kind") == "share_root_observation" and target.get("kind") == "normal_target_occupancy"
            and source.get("articleId") == target.get("article_id") == manifest["article_id"]
            and isinstance(share, str) and target.get("source_share") == share
            and sha256(share.encode()).hexdigest() == manifest["share_sha256"]
            and source.get("roots") == manifest["roots"] and source.get("rootListingComplete") is True
            and source.get("totalRoots") == 1 and source.get("evidenceClass") == "normal_ui_dom"
            and inventory.get("destination") == manifest["destination"] and inventory.get("account_ref") == "pan-current-authorized-account"
            and inventory.get("complete") is True and inventory.get("includes_files") is True
            and all(t is not None and attempt_at <= t <= target_time for t in times)
            and target_time <= source_time <= stopped_at, "本机记录未绑定原尝试、同一母项或原写入顺序。")
    return {"sourcePreclaimRef": source_ref, "targetPreclaimRef": target_ref}, share


def no_journal_claim(workspace, journal_ref, manifest, share, task_ref):
    branch = workspace / BRANCH
    raw, actual = exact_file(workspace, JOURNAL, max_bytes=16_777_216)
    require(actual == journal_ref and not (branch / "state/.mutation.lock").exists()
            and not (branch / "state/.crawl-coordinator.lease").exists(), "原尝试前后的网盘台账或占用发生变化。")
    before = json.loads(raw)
    root = (before.get("target") or {}).get("path")
    require(isinstance(root, str) and root.startswith("/apps/")
            and manifest["destination"] != root and not manifest["destination"].startswith(root + "/"),
            "未核实旧台账根与本次已批准母层的冲突。")
    journal = run_path(str(branch / "lib/journal.py"))["Journal"](branch / "state")
    require(not any(manifest["article_id"] in op["article_ids"] or op["share_url"] == share
                    for op in journal.operations()), "原项目已经有网盘操作，保留原尝试对账。")
    claims = list((workspace / CLAIMS).glob("quick-v4-claim-scope-*.json"))
    require(len(claims) <= 10_000, "网盘申领记录尚不能完整核对。")
    for claim in claims:
        row, _ = read_record(workspace, CLAIMS, claim.stem)
        require(((row.get("binding") or {}).get("task_ref") or {}).get("path") != task_ref["path"],
                "原项目已有持久申领，继续对账。")
    require(exact_file(workspace, JOURNAL, max_bytes=16_777_216)[1] == journal_ref,
            "网盘台账在核对期间变化。")


def official_absence(workspace, task, manifest, browser, stopped_at, refs, official_readback_ref, clock):
    require(official_readback_ref is not None, "尚无同一已授权网盘父目录的正式事后只读回执。")
    expected_path = RECEIPTS + task["task_id"] + "-claim-stop-readback.json"
    require(official_readback_ref.get("path") == expected_path, "官网事后回执没有绑定原任务。")
    receipt = pinned(workspace, RECEIPTS, official_readback_ref)
    proof = receipt["result"]["claim_stop_readback"]
    observed = stamp(proof.get("observed_at"))
    live_browser = proof.get("browser_binding") or {}
    match = proof.get("match_basis") or {}
    manifest_ref = task["inputs"]["frozen_selection_ref"]
    frozen = pinned(workspace, DECISIONS, manifest_ref)
    require(receipt.get("schema_version") == 1 and receipt.get("plan_version") == "V4"
            and receipt.get("record_type") == "dsh_receipt" and receipt.get("producer") == "dsh"
            and receipt.get("task_id") == task["task_id"] and receipt.get("task_sha256") == refs["taskRef"]["sha256"]
            and receipt.get("session_id") == task["target_session_id"] and Path(receipt.get("cwd", "")) == workspace
            and receipt.get("state") == "needs_followup" and receipt.get("execution_allowed") is False
            and receipt.get("authorization_ref") is None
            and proof.get("formal_task_ref") == refs["taskRef"] and proof.get("native_attempt_ref") == refs["priorAttemptRef"]
            and proof.get("native_receipt_ref") == refs["priorReceiptRef"] and proof.get("plan_ref") == refs["planRef"]
            and proof.get("native_state") == "readback_required" and proof.get("native_reason") == STOP_REASON
            and "native_cloud_submissions" in proof and proof["native_cloud_submissions"] is None
            and proof.get("native_verified_target_object_ids") == []
            and proof.get("native_submission_outcome_determined_by_this_readback") is False
            and observed is not None and stopped_at < observed and fresh(proof, 300, clock)
            and proof.get("evidence_class") == "normal_dsh_browser_readback"
            and proof.get("current_account_ref") == task["inputs"]["current_account_ref"]
            and all(live_browser.get(key) == browser[key] for key in ("browserSession", "accountTab"))
            and proof.get("target") == manifest["destination"]
            and all(proof.get(key) is True for key in ("account_logged_in", "account_matches", "target_readback_verified"))
            and all(proof.get(key) is False for key in ("current_official_challenge_visible", "formal_tool_recalled",
                                                       "cloud_subdirectories_entered_or_listed", "save_or_download_attempted"))
            and type(proof.get("cloud_submissions_this_readback")) is int and proof["cloud_submissions_this_readback"] == 0
            and match.get("item_rank") == 1 and match.get("article_id") == manifest["article_id"]
            and match.get("resource_version_id") == manifest["resource_version_id"]
            and match.get("range_manifest_ref") == frozen["items"][0]["range_manifest_ref"]
            and match.get("comparison") == "exact_frozen_mother_folder_name_only", "事后回执没有核实同账号、项目或父目录。")
    occupancy = proof.get("target_occupancy") or {}
    coverage = occupancy.get("coverage") or {}
    pages = coverage.get("pages") or []
    require(all(occupancy.get(key) is True for key in ("direct_layer_only", "complete", "terminal_proven"))
            and occupancy.get("same_name_occupancy") is False and type(occupancy.get("exact_name_match_count")) is int
            and occupancy["exact_name_match_count"] == 0 and occupancy.get("exact_name_matches") == []
            and occupancy.get("target_object_ids_observed") == []
            and coverage.get("kind") == "normal_ui_list_pagination" and coverage.get("all_types") is True
            and coverage.get("directory") == manifest["destination"] and coverage.get("terminal") == "short_page"
            and type(coverage.get("page_size")) is int and coverage["page_size"] > 0
            and all(type(coverage.get(key)) is int and coverage[key] == wanted for key, wanted in
                    (("page_count", 1), ("returned_count", 0), ("pending", 0)))
            and len(pages) == 1, "未取得完整目标直属清单和空目录证据，保留原结果待核。")
    page = pages[0]
    started, responded = stamp(page.get("request_started_at")), stamp(page.get("response_observed_at"))
    require(all(type(page.get(key)) is int and page[key] == wanted for key, wanted in
                (("page", 1), ("count", 0), ("http_status", 200), ("errno", 0)))
            and page.get("has_more") in (None, False) and started and responded
            and stopped_at < started <= responded <= observed, "官网未返回原尝试之后的全类型空列表。")
    return official_readback_ref


def inspect_recovery(workspace, task_id, *, source_id, target_id, approved_repairs, official_readback_ref=None, clock=None):
    """Return the evidence references for a possible admission, without making it."""
    clock = clock or datetime.now(timezone.utc)
    task, manifest, browser, attempt_at, stopped_at, refs = stopped_task(workspace, task_id, clock)
    preclaim_refs, share = preclaim_evidence(workspace, manifest, attempt_at, stopped_at, source_id, target_id)
    no_journal_claim(workspace, refs["journalRef"], manifest, share, refs["taskRef"])
    approved = repair_refs(workspace, approved_repairs)
    official = official_absence(workspace, task, manifest, browser, stopped_at, refs, official_readback_ref, clock)
    return {"schema_version": 1, "producer": "codex-control", "reason": REASON, "observed_at": clock.isoformat(),
            **refs, **preclaim_refs, **approved, "officialReadbackRef": official}


def main():
    from workspace_paths import BASE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument("--source-id", required=True)
    parser.add_argument("--target-id", required=True)
    parser.add_argument("--official-sha256")
    for field in REPAIRS:
        parser.add_argument("--" + field.removesuffix("Ref").lower() + "-sha256", dest=field, required=True)
    args = parser.parse_args()
    approved = {field: {"path": path, "sha256": getattr(args, field)} for field, path in REPAIRS.items()}
    official = ({"path": RECEIPTS + args.task_id + "-claim-stop-readback.json", "sha256": args.official_sha256}
                if args.official_sha256 else None)
    try:
        result = inspect_recovery(BASE, args.task_id, source_id=args.source_id, target_id=args.target_id,
                                  approved_repairs=approved, official_readback_ref=official)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.exit(1, str(error) + "\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
