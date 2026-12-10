"""Offer the selected course to the existing Codex session once per intake."""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
from uuid import uuid4

from course_queue_evidence import codex_rollout, observed_moment, queued_turn, verified_product
from grouped_acquisition import (CONSUMER_KEYS, CONSUMER_SETTING, CONSUMER_THREAD, GROUPS, PROOF_ERRORS,
                                 bound_group, effective_members, group_paths, valid_analysis_consumer)
from transfer_requests import (REQUESTS, batch_control_status, base_record, download_status, publish_record,
                               protocol_path, ranked_task_id, read_record)
from workspace_paths import BASE, REGISTRY, digest, dispatch_paths, read_bindings, read_object


CONFIG = ".runtime/"
OFFERS = "_exchange/codex/analysis-handoffs/"
INTAKE = "_exchange/codex/intake/"
PRODUCTION = "整理结果/生产控制/上线状态.json"
PENDING = "待处理"
CLOSED_FOR_INTAKE = {"待补原件", "已验收", "已验收（配套待补）", "已分析（核心待补）"}
UUID = CONSUMER_THREAD
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
COURSE_DISPATCH_TIMEOUT_SECONDS = 600
CHECK_AGAIN = 60
WORK_ARTIFACT_POLL_SECONDS = 0.5
RETRY_LATER = 75
ACTIVE = "处理中"
NO_EFFECT = "failed_known_no_effect"
UNKNOWN = "queue_result_unknown"
OFFER_ID = r"offer-[a-f0-9]{40}"


def configuration(workspace):
    config, _ = read_record(workspace, CONFIG, "codex-course-handoff", missing=True)
    if not config or config.get("enabled") is not True:
        return None
    roles = read_object(workspace / PRODUCTION)
    thread = config.get("thread_id", "")
    if (not isinstance(thread, str) or not re.fullmatch(UUID, thread)
            or thread != roles.get("analysis_thread") or thread != roles.get("continuous_goal_thread")):
        raise ValueError("分析会话与正式角色登记不符")
    return config


def consumer_settings(config):
    return {key: config[key] for key in CONSUMER_KEYS}


def matches_group_consumer(group, config):
    return "analysis_consumer" not in group or group["analysis_consumer"] == consumer_settings(config)


def configured_group_ids(workspace, config, *, include_mismatched_plans=False):
    """Keep the legacy chain and add only explicitly confirmed, bound analysis batches."""
    groups = [config["group_id"]]
    successors = {}
    planned = []
    for group_id in group_paths(workspace):
        try:
            record, _ = read_record(workspace, GROUPS, group_id)
            prior = record.get("prior_group_ref")
            if isinstance(prior, dict) and isinstance(prior.get("path"), str):
                successors.setdefault(prior["path"], []).append(group_id)
            if "analysis_plan" in record or "analysis_plan_ref" in record:
                group, _ = bound_group(workspace, group_id)
                if include_mismatched_plans or matches_group_consumer(group, config):
                    planned.append(group_id)
        except PROOF_ERRORS:
            continue
    while following := successors.get(GROUPS + groups[-1] + ".json"):
        verified = []
        for group_id in following:
            try:
                bound_group(workspace, group_id)
            except PROOF_ERRORS:
                continue
            verified.append(group_id)
        if not verified:
            break
        if len(verified) != 1 or verified[0] in groups:
            raise ValueError("原申请的后续取得组待核对")
        groups.append(verified[0])
    return tuple(dict.fromkeys(groups + planned))


def verified_consumer(workspace, config):
    exact = consumer_settings(config)
    if not valid_analysis_consumer(exact):
        raise ValueError("正式分析配置无效")
    bound_codex(workspace, config)
    return exact


def approved_consumer(workspace):
    config = configuration(workspace)
    return verified_consumer(workspace, config) if config else None


def planned_group_consumer(workspace, prior_group_id):
    if prior_group_id is None:
        return None
    config = configuration(workspace)
    if not config or prior_group_id not in configured_group_ids(workspace, config, include_mismatched_plans=True):
        return None
    prior, _ = bound_group(workspace, prior_group_id)
    if not matches_group_consumer(prior, config):
        raise ValueError("前一组的分析配置与当前正式配置不符")
    return verified_consumer(workspace, config)


def active_group_requests(workspace, config, *, group_id=None):
    for current_group in configured_group_ids(workspace, config):
        if group_id is not None and current_group != group_id:
            continue
        group, _ = bound_group(workspace, current_group)
        if not matches_group_consumer(group, config):
            continue
        for request, expected in effective_members(workspace, group):
            request_id = request["record_id"]
            current, ref = read_record(workspace, REQUESTS, request_id, missing=True)
            if current == request and ref == expected and not batch_control_status(workspace, request_id)["paused"]:
                yield current_group, request_id, request["items"][0]


def matches_intake_row(registered_source, row, intake):
    version = intake["resource_version_id"]
    project_name = row.get("project_name")
    row_name = row.get("name")
    if (row.get("id") != intake.get("local_project_id")
            or not isinstance(project_name, str) or project_name in {"", ".", ".."}
            or "/" in project_name or "\\" in project_name or row_name != f"{version}/{project_name}"
            or (registered_source / row_name).as_posix() != intake.get("source_folder")
            or row.get("metadata") != intake.get("files")):
        return False
    # Claim records v4_order after the first offer, so only a pending row may lack it.
    if "v4_order" not in row:
        return row.get("status") == PENDING
    order = row["v4_order"]
    return (isinstance(order, dict) and order.get("queue_item_id") == intake["queue_item_id"]
            and order.get("resource_version_id") == version and order.get("batch_id") == intake.get("batch_id"))


def candidates(workspace, config):
    intakes_by_project = {}
    item_ids = set()
    for group_id, request_id, item in active_group_requests(workspace, config):
        item_id = item["queue_item_id"]
        intake, intake_ref = read_record(workspace, INTAKE, item_id, missing=True, max_bytes=4_000_000)
        if (intake and intake.get("record_type") == "local_intake" and intake.get("state") == "matched"
                and intake.get("producer") == "codex-course" and intake.get("queue_item_id") == item_id
                and intake.get("resource_version_id") == item["resource_version_id"]
                and intake.get("analysis_ready") is True and intake.get("download_complete") is True
                and intake.get("download_receipt_ref")):
            project_id = intake.get("local_project_id")
            if not isinstance(project_id, str) or not project_id:
                continue
            if item_id in item_ids or project_id in intakes_by_project:
                raise ValueError("同一原件绑定了多个取得申请")
            item_ids.add(item_id)
            intakes_by_project[project_id] = (group_id, request_id, intake, intake_ref)
    if not intakes_by_project:
        return {}, ()

    _, bindings = read_bindings(workspace)
    pending = {}
    seen = set()
    revisions = []
    for binding in bindings:
        if binding["state"] != "observed":
            continue
        manifest = Path(binding["manifest"])
        revisions.append((str(manifest), manifest.stat().st_mtime_ns))
        batch = read_object(manifest)
        if batch.get("dispatch_layout") != "unified_version_container":
            continue
        registered_source = Path(binding["source"]).relative_to(workspace)
        for row in batch["projects"]:
            if row.get("status") != PENDING or not row.get("ready_at"):
                continue
            match = intakes_by_project.get(row.get("id"))
            if not match:
                continue
            group_id, request_id, intake, intake_ref = match
            if not matches_intake_row(registered_source, row, intake):
                continue
            item_id = intake["queue_item_id"]
            version = intake["resource_version_id"]
            identity = {
                "request_id": request_id, "queue_item_id": item_id,
                "resource_version_id": version,
                "local_project_id": row["id"], "manifest": str(manifest),
                "sequence": row["sequence"], "intake_ref": intake_ref,
            }
            # Only closing the original work can open another offer cycle for the same version.
            previous = next((event for event in reversed(row.get("history") or [])
                             if event.get("status") in CLOSED_FOR_INTAKE), {})
            offer_id = "offer-" + digest([item_id, intake["resource_version_id"], row["id"],
                                          previous.get("last_changed")])[:40]
            if item_id in seen:
                raise ValueError("同一正式来件有多个待领取位置")
            seen.add(item_id)
            if available_attempt(workspace, offer_id, identity):
                pending[item_id] = (offer_id, identity, group_id)
    return pending, tuple(revisions)


def missing_complete_intake(workspace, config):
    for _, request_id, item in active_group_requests(workspace, config):
        intake, _ = read_record(workspace, INTAKE, item["queue_item_id"], missing=True, max_bytes=4_000_000)
        if not intake or intake.get("download_complete") is not True:
            try:
                if download_status(workspace, ranked_task_id(request_id, item["item_rank"])).get("state") == "verified":
                    return True
            except (OSError, ValueError, KeyError, TypeError):
                # A missing transfer task is normal before the official download starts.
                continue
    return False


def course_command(workspace, *args):
    paths = dispatch_paths(workspace)
    command = Path(paths["entry"])
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell or not command.is_file():
        raise ValueError("正式课程命令不可用")
    return [shell, "-NoProfile", "-NonInteractive", "-File", str(command), *map(str, args)], command.parent.parent.parent


def dispatch_course(workspace, *flags):
    paths = dispatch_paths(workspace)
    args, directory = course_command(workspace, "batch", "dispatch", paths["input"], "--registry",
                                     paths["registry"], *flags)
    # Intake and dispatch may revalidate the contents of a large, completed download.
    result = subprocess.run(
        args, cwd=directory, capture_output=True, encoding="utf-8", timeout=COURSE_DISPATCH_TIMEOUT_SECONDS,
        creationflags=CREATE_NO_WINDOW, check=True,
    )
    return json.loads(result.stdout)


def next_course(workspace):
    report = dispatch_course(workspace)
    if report.get("read_only") is not True or "next" not in report:
        raise ValueError("课程调度缺可核对的只读结果")
    return report["next"]


def matches_selection(selection, identity):
    order = selection.get("v4_order") or {}
    return (selection.get("status") == PENDING and selection.get("id") == identity["local_project_id"]
            and selection.get("sequence") == identity["sequence"]
            and Path(selection.get("manifest") or ".") == Path(identity["manifest"])
            and order.get("queue_item_id") == identity["queue_item_id"]
            and order.get("resource_version_id") == identity["resource_version_id"])


def bound_codex(workspace, config):
    executable = Path(config["codex_exe"])
    database = Path(config["state_db"])
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    if (executable.name.casefold() != "codex.exe" or not executable.is_file()
            or not database.is_file() or not database.resolve().parent.samefile(home)):
        raise ValueError("已核实的 Codex 本机入口不可用")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as connection:
        row = connection.execute(
            "SELECT cwd, archived, model_provider, model, reasoning_effort FROM threads WHERE id = ?",
            (config["thread_id"],),
        ).fetchone()
    if (not row or not Path(row[0]).samefile(workspace)
            or row[1:] != (0, "openai", config["model"], config["reasoning_effort"])):
        raise ValueError("原会话目录、模型或推理档与指定配置不符")
    return executable


def offer_message(record):
    identity = record["course"]
    settings = record["consumer"]
    evidence = f"{OFFERS}{record['record_id']}.json"
    return (
        f"Worldanalysis 正式自动接续。请先只读核对 {evidence}。"
        f"本次发送身份 {record['attempt_id']}。"
        f"只处理原申请 {identity['request_id']}、原批次顺位 {identity['sequence']}，"
        f"资料版本 {identity['resource_version_id']}。"
        f"确认本回合实际模型 {settings['model']}、推理档 {settings['reasoning_effort']}，"
        "并通过原正式调度确认同一项仍是可领取的下一项、原件齐备可分析且没有暂停。"
        "发现已有其他领取、来件或控制状态不一致，或缺原宿主消费证据时，记录断点后停止。"
        "沿原课程工具续作。先在项目根运行 Python 下列入口，完成带证据的领取和取材："
        f"`_ingest/wangzjk-to-pan/v4-review/course_auto_queue.py claim {record['record_id']} <原课程包路径>`；"
        f"`_ingest/wangzjk-to-pan/v4-review/course_auto_queue.py work {record['record_id']}`。"
        "工作入口运行原课程取材工具并读回首个可核产物。若产物另行生成，再用同一脚本的 "
        f"`artifact {record['record_id']} <包内取材文件>` 回读。随后继续原分析、独验和交付。"
        "保存本次接续身份与实际模型回证。"
    )


def available_attempt(workspace, offer_id, identity):
    first, ref = read_record(workspace, OFFERS, offer_id, missing=True)
    if not first:
        return 1
    outcome, _ = read_record(workspace, OFFERS, offer_id + "-queue", missing=True)
    if (first.get("course") != identity or not outcome or outcome.get("offer_ref") != ref
            or outcome.get("attempt_id") != first.get("attempt_id") or outcome.get("state") != NO_EFFECT):
        return None
    recovery, _ = read_record(workspace, OFFERS, offer_id + "-attempt-2", missing=True)
    return None if recovery else 2


def send_queue(executable, workspace, offer):
    return send_queue_message(executable, workspace, offer["consumer"]["thread_id"], offer_message(offer))


def send_queue_message(executable, workspace, thread_id, message):
    try:
        process = subprocess.Popen(
            [str(executable), "queue", "--thread", thread_id, "--message", message],
            cwd=workspace, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=CREATE_NO_WINDOW,
        )
    except OSError:
        return NO_EFFECT, None
    with process:
        try:
            stdout, _ = process.communicate(timeout=20)
            reply = re.search(rf"^Queued message ({UUID}) for thread ({UUID})\.$", stdout, re.MULTILINE)
            if process.returncode == 0 and reply and reply[2] == thread_id:
                return "queued", reply[1]
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    return UNKNOWN, None


def enqueue(workspace, config, pending, selection):
    order = (selection or {}).get("v4_order") or {}
    match = pending.get(order.get("queue_item_id"))
    if not match or not matches_selection(selection, match[1]):
        return "not_selected"
    offer_id, identity, group_id = match
    executable = bound_codex(workspace, config)
    # Re-read the original scope after selection and model resolution.
    if configuration(workspace) != config or candidates(workspace, config)[0].get(identity["queue_item_id"]) != match:
        return "changed"
    attempt = available_attempt(workspace, offer_id, identity)
    if attempt is None:
        return "already_reserved"
    moment = datetime.now(timezone.utc).isoformat()
    consumer = consumer_settings(config)
    offer = {**base_record("course_analysis_offer", offer_id, "reserved", moment),
             "attempt_id": str(uuid4()), "group_id": group_id, "course": identity, "consumer": consumer,
             "consumer_contract": 2}
    reservation = offer_id if attempt == 1 else offer_id + "-attempt-2"
    if attempt == 2:
        _, offer_ref = read_record(workspace, OFFERS, offer_id)
        offer["prior_offer_ref"] = offer_ref
    offer_ref = publish_record(workspace, OFFERS, reservation, offer)
    state, queue_id = send_queue(executable, workspace, offer)
    result_id = offer_id + ("-queue" if attempt == 1 else "-queue-2")
    outcome = {**base_record("course_analysis_queue_result", result_id, state, datetime.now(timezone.utc).isoformat()),
               "offer_ref": offer_ref, "attempt_id": offer["attempt_id"], "queue_id": queue_id}
    publish_record(workspace, OFFERS, result_id, outcome)
    return state


def acquire_offer(workspace, config, offer_id, *, group_ids=None):
    if not re.fullmatch(OFFER_ID, offer_id):
        raise ValueError("分析交接编号无效")
    original, original_ref = read_record(workspace, OFFERS, offer_id)
    retry, retry_ref = read_record(workspace, OFFERS, offer_id + "-attempt-2", missing=True)
    offer, ref = (retry, retry_ref) if retry else (original, original_ref)
    allowed_groups = configured_group_ids(workspace, config) if group_ids is None else group_ids
    if (offer.get("consumer_contract") != 2 or offer.get("record_type") != "course_analysis_offer"
            or offer.get("record_id") != offer_id or offer.get("state") != "reserved"
            or offer.get("group_id") not in allowed_groups or original.get("group_id") != offer.get("group_id")
            or offer.get("consumer") != consumer_settings(config)
            or (retry and (retry.get("prior_offer_ref") != original_ref or retry["course"] != original["course"]))):
        raise ValueError("原交接与正式角色或项目版本不符")
    group, _ = bound_group(workspace, offer["group_id"])
    if not matches_group_consumer(group, config):
        raise ValueError("原交接与取得组冻结的分析配置不符")
    return offer, ref


def phase_record(workspace, offer, offer_ref, phase, *, moment=None, **evidence):
    record_id = offer["record_id"] + "-" + phase
    value = {**base_record("course_analysis_consumer", record_id, phase,
                           moment or datetime.now(timezone.utc).isoformat()),
             "offer_ref": offer_ref, "attempt_id": offer["attempt_id"], **evidence}
    publish_record(workspace, OFFERS, record_id, value)
    return value


def read_phase(workspace, offer, offer_ref, phase):
    receipt, _ = read_record(workspace, OFFERS, offer["record_id"] + "-" + phase, missing=True)
    if receipt and (receipt.get("offer_ref") != offer_ref or receipt.get("attempt_id") != offer["attempt_id"]
                    or receipt.get("state") != phase or receipt.get("record_type") != "course_analysis_consumer"):
        raise ValueError("接续回证与原发送身份不符")
    return receipt


def consumer_ack(workspace, config, offer, offer_ref, *, require_active=False):
    trace = queued_turn(codex_rollout(config), config["thread_id"], workspace,
                        offer_message(offer), offer["observed_at"])
    if not trace:
        return None
    if require_active and (not trace["active"] or os.environ.get("CODEX_THREAD_ID") != config["thread_id"]):
        raise ValueError("请在原队列自动启动的正式分析回合中领取")
    evidence = {key: value for key, value in trace.items() if key not in ("active", "queued")}
    allowed = all(trace[key] == config[key] for key in ("model", "reasoning_effort"))
    ack = phase_record(workspace, offer, offer_ref, "consumer_ack",
                       moment=trace["received_at"], model_matches=allowed, **evidence)
    if require_active and not allowed:
        raise ValueError("分析回合实际模型或推理档与指定值不符")
    return ack


def course_row(workspace, config, offer, *, include_paused=False):
    identity = offer["course"]
    if include_paused:
        group, _ = bound_group(workspace, offer["group_id"])
        pairs = effective_members(workspace, group)
        item = next((request["items"][0] for request, _ in pairs
                     if request["record_id"] == identity["request_id"]
                     and request["items"][0]["queue_item_id"] == identity["queue_item_id"]), None)
    else:
        item = next((item for _, request_id, item in active_group_requests(workspace, config, group_id=offer["group_id"])
                     if request_id == identity["request_id"] and item["queue_item_id"] == identity["queue_item_id"]), None)
    intake, ref = read_record(workspace, INTAKE, identity["queue_item_id"], max_bytes=4_000_000)
    if (not item or item["resource_version_id"] != identity["resource_version_id"] or ref != identity["intake_ref"]
            or intake.get("record_type") != "local_intake" or intake.get("state") != "matched"
            or intake.get("producer") != "codex-course" or intake.get("queue_item_id") != identity["queue_item_id"]
            or intake.get("resource_version_id") != identity["resource_version_id"]
            or intake.get("local_project_id") != identity["local_project_id"]
            or not intake.get("download_receipt_ref") or intake.get("download_complete") is not True
            or intake.get("analysis_ready") is not True):
        raise ValueError("原申请已暂停或同版完整实收已变化")
    expected_manifest = Path(identity["manifest"])
    manifest = expected_manifest.resolve(strict=True)
    if manifest != expected_manifest or not manifest.is_relative_to(workspace.resolve()):
        raise ValueError("原批次不在项目工作区")
    batch = read_object(manifest)
    row = next((row for row in batch["projects"] if row.get("sequence") == identity["sequence"]), None)
    if (not row or batch.get("dispatch_layout") != "unified_version_container"
            or not matches_intake_row(Path(batch["source"]).relative_to(workspace), row, intake)):
        raise ValueError("原领取顺位与同版来件不符")
    return manifest, batch, row


def completed_offer(workspace, config, offer, offer_ref):
    """Return an already signed round, without requiring its old queued turn to be active."""
    claimed = read_phase(workspace, offer, offer_ref, "claimed")
    if not claimed:
        return None
    _, _, row = course_row(workspace, config, offer, include_paused=True)
    if row.get("status") not in CLOSED_FOR_INTAKE | {"留档"}:
        return None
    if (row.get("package") != claimed.get("package")
            or row.get("source_sha256") != claimed.get("source_sha256")):
        raise ValueError("已完成交接的原件或制作目录已变化，须沿原记录对账")
    group, _ = bound_group(workspace, offer["group_id"])
    pair = next(((request, reference) for request, reference in effective_members(workspace, group)
                 if request["record_id"] == offer["course"]["request_id"]), None)
    if pair is None:
        raise ValueError("已完成交接的原申请不在冻结取得组中")
    request, request_ref = pair
    from processing_round import project_round

    outcome = project_round(workspace, request, request_ref, {"received": True})
    if outcome.get("processing_round_status") != "finished":
        raise ValueError("已完成交接的同版正式终态尚未核实")
    return {"record_type": "course_analysis_existing_result", "state": "finished", **outcome,
            "offer_ref": offer_ref, "attempt_id": offer["attempt_id"], "course": offer["course"],
            "package": claimed["package"], "source_sha256": claimed["source_sha256"],
            "finished_at": row["last_changed"]}


def consume_claim(workspace, config, offer, offer_ref, package):
    if finished := completed_offer(workspace, config, offer, offer_ref):
        if str(package.resolve()) != finished["package"]:
            raise ValueError("已完成交接的制作目录与本次请求不同")
        return finished
    ack = consumer_ack(workspace, config, offer, offer_ref, require_active=True)
    if not ack:
        raise ValueError("原发送尚无可核对的正式消费回证")
    manifest, _, row = course_row(workspace, config, offer)
    package = package.resolve()
    if package == workspace or not package.is_relative_to(workspace):
        raise ValueError("课程制作目录须在项目内")
    if existing := read_phase(workspace, offer, offer_ref, "claimed"):
        if existing["package"] != str(package) or row.get("package") != str(package) or row.get("status") != ACTIVE:
            raise ValueError("课程已领取位置或状态发生变化")
        return existing
    intent = read_phase(workspace, offer, offer_ref, "claim_intent")
    if not intent:
        current = next_course(workspace)
        if row.get("status") != PENDING or not current or not matches_selection(current, offer["course"]):
            raise ValueError("原项目当前不可正式领取")
        intent = phase_record(workspace, offer, offer_ref, "claim_intent", turn_id=ack["turn_id"], package=str(package))
        args, directory = course_command(workspace, "batch", "claim", manifest, offer["course"]["sequence"], package)
        subprocess.run(args, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, timeout=COURSE_DISPATCH_TIMEOUT_SECONDS,
                        creationflags=CREATE_NO_WINDOW, check=True)
        manifest, _, row = course_row(workspace, config, offer)
    if (intent["turn_id"] != ack["turn_id"] or intent["package"] != str(package)
            or row.get("status") != ACTIVE or row.get("package") != str(package)
            or observed_moment(row["last_changed"]) < observed_moment(intent["observed_at"]).replace(microsecond=0)
            or not re.fullmatch(r"[a-f0-9]{64}", row.get("source_sha256", ""))):
        raise ValueError("领取结果待沿原批次核对")
    return phase_record(workspace, offer, offer_ref, "claimed", moment=row["last_changed"],
                        turn_id=ack["turn_id"], package=str(package), source_sha256=row["source_sha256"],
                        manifest_row_sha256=digest(row))


def claimed_course(workspace, config, offer, offer_ref):
    claimed = read_phase(workspace, offer, offer_ref, "claimed")
    _, batch, row = course_row(workspace, config, offer)
    if (not claimed or row.get("status") != ACTIVE or row.get("package") != claimed["package"]
            or row.get("source_sha256") != claimed["source_sha256"]):
        raise ValueError("尚未看到同一正式领取，或课程原件已变化")
    return claimed, batch, row


def consume_artifact(workspace, offer, offer_ref, claimed, artifact, *, settled_before=None):
    if saved := read_phase(workspace, offer, offer_ref, "first_artifact"):
        return saved
    started = read_phase(workspace, offer, offer_ref, "work_started")
    if not started or started.get("turn_id") != claimed["turn_id"] or started.get("source_sha256") != claimed["source_sha256"]:
        raise ValueError("本次正式取材尚无实际启动回证")
    fingerprint = verified_product(Path(claimed["package"]), artifact, started_at=started["observed_at"])
    if settled_before is not None and observed_moment(fingerprint["modified_at"]) > settled_before:
        raise ValueError("首个取材文件仍可能在写入")
    return phase_record(workspace, offer, offer_ref, "first_artifact", moment=fingerprint["modified_at"],
                        turn_id=claimed["turn_id"], source_sha256=claimed["source_sha256"], artifact=fingerprint)


def consume_work(workspace, config, offer, offer_ref, claimed, batch, row):
    if finished := completed_offer(workspace, config, offer, offer_ref):
        return finished
    ack = consumer_ack(workspace, config, offer, offer_ref, require_active=True)
    if not ack or ack["turn_id"] != claimed["turn_id"]:
        raise ValueError("实际取材须从原自动领取回合开始")
    if prior := read_phase(workspace, offer, offer_ref, "work_started"):
        return earliest_product(workspace, offer, offer_ref, claimed) or (
            read_phase(workspace, offer, offer_ref, "work_exit") or prior)
    if read_phase(workspace, offer, offer_ref, "work_intent"):
        raise ValueError("上一次取材结果未知，请沿原工作区核对")
    package = Path(claimed["package"])
    source = (Path(batch["source"]) / row["name"]).resolve(strict=True)
    if not source.is_relative_to(workspace):
        raise ValueError("原件不在正式工作区内")
    args, directory = course_command(workspace, *(
        ("prepare", package) if (package / ".course").is_dir() else ("start", source, "--output", package)))
    phase_record(workspace, offer, offer_ref, "work_intent", turn_id=claimed["turn_id"], package=str(package))
    launch_at = datetime.now(timezone.utc).isoformat()
    with subprocess.Popen(args, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW) as process:
        result = phase_record(workspace, offer, offer_ref, "work_started", moment=launch_at, pid=process.pid,
                              turn_id=claimed["turn_id"], source_sha256=claimed["source_sha256"])
        artifact = None
        while artifact is None:
            try:
                process.wait(timeout=WORK_ARTIFACT_POLL_SECONDS)
            except subprocess.TimeoutExpired:
                settled_before = datetime.now(timezone.utc) - timedelta(seconds=WORK_ARTIFACT_POLL_SECONDS)
                artifact = earliest_product(workspace, offer, offer_ref, claimed, settled_before=settled_before)
            else:
                break
        else:
            process.wait()
        exited = phase_record(workspace, offer, offer_ref, "work_exit", pid=process.pid, exit_code=process.returncode,
                              turn_id=claimed["turn_id"], source_sha256=claimed["source_sha256"])
    return artifact or earliest_product(workspace, offer, offer_ref, claimed) or (exited if exited["exit_code"] else result)


def earliest_product(workspace, offer, offer_ref, claimed, *, settled_before=None):
    work = Path(claimed["package"]) / ".course" / "work"
    try:
        if saved := read_phase(workspace, offer, offer_ref, "first_artifact"):
            return saved
        started = read_phase(workspace, offer, offer_ref, "work_started")
        if not started:
            return None
        earliest_ns = int(observed_moment(started["observed_at"]).timestamp() * 1_000_000_000)
        latest_ns = int(settled_before.timestamp() * 1_000_000_000) if settled_before is not None else None
        products = []
        for pattern in ("资料/*/*-native-text.txt", "* 转写.md"):
            for product in work.glob(pattern):
                try:
                    modified = product.stat().st_mtime_ns
                except OSError:
                    continue
                if modified >= earliest_ns and (latest_ns is None or modified <= latest_ns):
                    products.append((modified, product))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    for _, product in sorted(products, key=lambda item: (item[0], str(item[1]))):
        try:
            return consume_artifact(workspace, offer, offer_ref, claimed, product, settled_before=settled_before)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def configured_offers(workspace, config, *, group_ids=None):
    directory = protocol_path(workspace, OFFERS, "offer-index").parent
    group_ids = configured_group_ids(workspace, config) if group_ids is None else group_ids
    for path in directory.glob("offer-*.json"):
        if not re.fullmatch(OFFER_ID, path.stem):
            continue
        original, _ = read_record(workspace, OFFERS, path.stem)
        if (original.get("group_id") not in group_ids or original.get("consumer_contract") != 2
                or original.get("consumer") != consumer_settings(config)):
            continue
        group, _ = bound_group(workspace, original["group_id"])
        if not matches_group_consumer(group, config):
            continue
        yield acquire_offer(workspace, config, path.stem, group_ids=group_ids)


def outstanding_ack(workspace, config):
    for offer, ref in configured_offers(workspace, config):
        if read_phase(workspace, offer, ref, "consumer_ack"):
            continue
        suffix = "-queue-2" if offer.get("prior_offer_ref") else "-queue"
        queue_result, _ = read_record(workspace, OFFERS, offer["record_id"] + suffix, missing=True)
        if not queue_result or queue_result.get("state") != NO_EFFECT:
            yield offer, ref


def outstanding_artifacts(workspace, config):
    for offer, ref in configured_offers(workspace, config):
        if (read_phase(workspace, offer, ref, "work_started")
                and not read_phase(workspace, offer, ref, "first_artifact")):
            try:
                claimed, _, _ = claimed_course(workspace, config, offer, ref)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            yield offer, ref, claimed


def request_offer_status(workspace, request_id, *, group_id=None):
    """Read durable queue and consumer stages for a request without triggering work."""
    config = configuration(workspace)
    if not config:
        return None
    item = None
    group_ids = None
    if group_id is not None:
        group, _ = bound_group(workspace, group_id)
        item = next((request["items"][0] for request, _ in effective_members(workspace, group)
                     if request["record_id"] == request_id), None)
        if item is None:
            return None
        # Use the page's frozen request group for history, with the same verified analysis role.
        group_ids = (group_id,)
    offers = [(offer, ref) for offer, ref in configured_offers(workspace, config, group_ids=group_ids)
              if offer["course"]["request_id"] == request_id and (item is None or all(
                  offer["course"][key] == item[key] for key in ("queue_item_id", "resource_version_id")))]
    if not offers:
        return None
    offer, ref = max(offers, key=lambda pair: observed_moment(pair[0]["observed_at"]))
    suffix = "-queue-2" if offer.get("prior_offer_ref") else "-queue"
    submitted, _ = read_record(workspace, OFFERS, offer["record_id"] + suffix, missing=True)
    if submitted and (submitted.get("offer_ref") != ref or submitted.get("attempt_id") != offer["attempt_id"]):
        raise ValueError("排队回应与原发送不符")
    result = {"state": submitted["state"] if submitted else "reserved"}
    if submitted and (field := {"queued": "queued_at", NO_EFFECT: "queue_failed_at"}.get(submitted["state"])):
        result[field] = submitted["observed_at"]
    for phase, field in (("consumer_ack", "consumed_at"), ("claimed", "claimed_at"),
                         ("work_started", "work_started_at"), ("first_artifact", "first_artifact_at")):
        if receipt := read_phase(workspace, offer, ref, phase):
            result[field] = receipt["observed_at"]
            result["state"] = "model_mismatch" if phase == "consumer_ack" and not receipt["model_matches"] else phase
            if phase == "consumer_ack":
                model, effort = receipt.get("model"), receipt.get("reasoning_effort")
                if all(isinstance(value, str) and re.fullmatch(CONSUMER_SETTING, value)
                       for value in (model, effort)):
                    result.update(actual_model=model, actual_reasoning_effort=effort)
    if (result.get("work_started_at") and (exited := read_phase(workspace, offer, ref, "work_exit"))
            and exited["exit_code"]):
        result["work_failed_at"] = exited["observed_at"]
        if result["state"] == "work_started":
            result["state"] = "work_needs_review"
    return result


def start_due(server):
    # One existing scheduler tick drives two workers. A completed local attempt, rather
    # than a successful spawn, determines when to read this candidate again.
    running = getattr(server, "course_worker", None)
    if running is not None:
        exit_code = running.poll()
        if exit_code is None:
            return False
        server.course_worker = None
        server.course_worker_last_exit = exit_code
        worker_kind = getattr(server, "course_worker_kind", "analysis")
        server.course_worker_kind = None
        if worker_kind == "review_ready":
            server.course_review_retry_at = monotonic() + CHECK_AGAIN if exit_code else 0
            server.course_review_watch = None
        elif exit_code:
            server.course_queue_retry_at = monotonic() + CHECK_AGAIN
        else:
            server.course_queue_checked = getattr(server, "course_queue_inflight", None)
    if monotonic() < getattr(server, "course_queue_retry_at", 0):
        return False

    workspace = server.path_workspace
    try:
        config = configuration(workspace)
        if not config:
            return False
        pending, revisions = candidates(workspace, config)
        refresh = missing_complete_intake(workspace, config)
        observe = (monotonic() >= getattr(server, "course_queue_observe_at", 0)
                   and (next(outstanding_ack(workspace, config), None) is not None
                        or next(outstanding_artifacts(workspace, config), None) is not None))
        if not pending and not refresh and not observe:
            server.course_queue_checked = None
            return False
        registry = workspace / REGISTRY
        signature = (digest([config, pending]), registry.stat().st_mtime_ns if registry.is_file() else None, revisions)
        if not refresh and not observe and signature == getattr(server, "course_queue_checked", None):
            return False
        entry = Path(__file__).resolve()
        started = server.start_course_worker([sys.executable, "-B", "-X", "utf8", str(entry), "dispatch"], entry.parent)
        if not started:
            return False
        server.course_worker_kind = "analysis"
        server.course_queue_inflight = None if refresh else signature
        if observe:
            server.course_queue_observe_at = monotonic() + CHECK_AGAIN
        return True
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        server.course_queue_retry_at = monotonic() + CHECK_AGAIN
        return False


def review_ready_candidate(workspace, config):
    """Only the current frozen candidate may notify its original author after review."""
    from catalog_model import read_bound
    from production_bridge import bound_course_review_stage, current_registration

    status = read_object(workspace / PRODUCTION)
    if status.get("analysis_thread") != config["thread_id"]:
        raise ValueError("独验接续的正式作者已变化")
    registration = current_registration(workspace, status)
    if registration is None:
        return None
    row, manifest, source, package, _ = registration
    project = {"local_project_id": row["id"], "analysis": {"state": "in_progress"},
               "evidence": {"manifest": str(manifest)}}
    stage = bound_course_review_stage(workspace, project, row, source, package, current_status=status)
    if stage is None or stage.phase != "archive_pending":
        return None
    request_path = package / ".course/work/独立事实核验待查.json"
    request, request_hash = read_bound(request_path, 16_000_000)
    receipt_path = Path(request["receipt_path"])
    expected_root = workspace / ".runtime/independent-fact-reviews"
    if (receipt_path.parent != expected_root or receipt_path.resolve(strict=True) != receipt_path
            or expected_root.resolve(strict=True) != expected_root):
        raise ValueError("独验接续回执不在原正式运行目录")
    receipt, receipt_hash = read_bound(receipt_path, 16_000_000)
    if (receipt.get("decision") != "通过" or receipt.get("body_sha256") != request["body_sha256"]
            or (receipt.get("reviewer") or {}).get("role") != "测试agent"
            or (receipt.get("reviewer") or {}).get("thread_id") != status.get("test_thread")):
        raise ValueError("独验接续回执不是当前指定角色的同版通过")
    course = {"local_project_id": row["id"], "manifest": str(manifest), "sequence": row["sequence"],
              "package": str(package), "source_sha256": row["source_sha256"],
              "candidate_sha256": request["body_sha256"]}
    proof = {"request_ref": {"path": request_path.relative_to(workspace).as_posix(),
                             "sha256": request_hash},
             "receipt_ref": {"path": receipt_path.relative_to(workspace).as_posix(),
                             "sha256": receipt_hash},
             "reviewed_at": stage.observed_at.isoformat()}
    # Re-observe after pinning both references. A changed candidate is never advanced by a late approval.
    if bound_course_review_stage(workspace, project, row, source, package, current_status=status) != stage:
        raise ValueError("独验接续观察期间候选已变化")
    consumer = consumer_settings(config)
    identifier = "review-ready-" + digest([course, proof["receipt_ref"], consumer])[:40]
    return {"record_id": identifier, "consumer": consumer, "course": course, **proof}


def review_ready_message(record):
    return ("Worldanalysis 当前课程同版独验回执已就绪。请只读核对 "
            f"{OFFERS}{record['record_id']}.json，接续原项目 "
            f"{record['course']['local_project_id']}、原制作目录 {record['course']['package']}。"
            f"冻结候选 {record['course']['candidate_sha256']}；具名回执 {record['receipt_ref']['path']}。"
            "原指定测试角色的该课回执已就绪，不等待其聊天或其他工程审查结束。"
            "先用原课程接口完整核同版签收及当前状态，仅补正式采用、原生同版阅读和登记等未完成后继；"
            "已采用则复用已有结果，不重取原件、不重复分析或发布。此通知不是新的签收或发布授权。")


def dispatch_review_ready(workspace):
    config = configuration(workspace)
    candidate = review_ready_candidate(workspace, config) if config else None
    if candidate is None:
        return "nothing_ready"
    identifier, identity = candidate["record_id"], candidate["course"]
    first, _ = read_record(workspace, OFFERS, identifier, missing=True)
    if first and (first.get("record_type") != "course_review_ready_offer"
                  or first.get("consumer") != candidate["consumer"] or first.get("course") != identity
                  or first.get("receipt_ref") != candidate["receipt_ref"]):
        raise ValueError("独验接续已有不同的冻结身份")
    attempt = available_attempt(workspace, identifier, identity)
    if attempt is None:
        return "already_reserved"
    executable = bound_codex(workspace, config)
    if configuration(workspace) != config or review_ready_candidate(workspace, config) != candidate:
        return "changed"
    offer = {**base_record("course_review_ready_offer", identifier, "reserved", datetime.now(timezone.utc).isoformat()),
             **candidate, "attempt_id": str(uuid4())}
    reservation = identifier if attempt == 1 else identifier + "-attempt-2"
    if attempt == 2:
        _, original_ref = read_record(workspace, OFFERS, identifier)
        offer["prior_offer_ref"] = original_ref
    reference = publish_record(workspace, OFFERS, reservation, offer)
    state, queue_id = send_queue_message(executable, workspace, config["thread_id"], review_ready_message(offer))
    result_id = identifier + ("-queue" if attempt == 1 else "-queue-2")
    publish_record(workspace, OFFERS, result_id,
                   {**base_record("course_review_ready_queue_result", result_id, state,
                                  datetime.now(timezone.utc).isoformat()),
                    "offer_ref": reference, "attempt_id": offer["attempt_id"], "queue_id": queue_id})
    return state


def review_watch_paths(workspace):
    """Watch current small records and the exact expected receipt; never scan course media."""
    from production_bridge import current_registration

    paths = [workspace / PRODUCTION, workspace / REGISTRY, workspace / CONFIG / "codex-course-handoff.json"]
    status = read_object(workspace / PRODUCTION)
    current = current_registration(workspace, status)
    if current:
        _, manifest, _, package, _ = current
        paths.append(manifest)
        if package:
            state, work = package / ".course", package / ".course/work"
            paths.extend([state / "project.json", state / "ledger/intake.json"])
            paths.extend(work / name for name in ("独立事实核验待查.json", "验收记录.json", "验收填写模板.json",
                                                  "教材.md", "范围验收.json", "阅读预览/课件/00 开始学习.md"))
            try:
                receipt = Path(read_object(work / "独立事实核验待查.json", limit=16_000_000)["receipt_path"])
                if receipt.parent == workspace / ".runtime/independent-fact-reviews":
                    paths.append(receipt)
            except (OSError, ValueError, KeyError, TypeError):
                pass
    return tuple(paths)


def review_watch_signature(paths):
    result = []
    for path in paths:
        try:
            stamp = path.lstat()
            result.append((str(path), stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns))
        except FileNotFoundError:
            result.append((str(path), None))
    return tuple(result)


def start_review_due(server):
    """Use the existing local worker, independently of the tester chat's running state."""
    running = getattr(server, "course_worker", None)
    if running is not None and running.poll() is None:
        server.course_review_state = "waiting_local_worker"
        return False
    if monotonic() < getattr(server, "course_review_retry_at", 0):
        return False
    workspace = server.path_workspace
    try:
        cached = getattr(server, "course_review_watch", None)
        if cached and review_watch_signature(cached[0]) == cached[1]:
            return False
        paths = review_watch_paths(workspace)
        before = review_watch_signature(paths)
        config = configuration(workspace)
        candidate = review_ready_candidate(workspace, config) if config else None
        if review_watch_signature(paths) != before:
            return False
        if candidate is None:
            server.course_review_watch = (paths, before)
            server.course_review_state = "nothing_ready"
            return False
        if available_attempt(workspace, candidate["record_id"], candidate["course"]) is None:
            server.course_review_watch = (paths, before)
            server.course_review_state = "already_reserved"
            return False
        entry = Path(__file__).resolve()
        started = server.start_course_worker([sys.executable, "-B", "-X", "utf8", str(entry), "review-dispatch"], entry.parent)
        if not started:
            server.course_review_state = "waiting_local_worker"
            return False
        server.course_worker_kind = "review_ready"
        server.course_queue_inflight = None
        server.course_review_watch = (paths, before)
        server.course_review_state = "dispatching"
        return True
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        server.course_review_retry_at = monotonic() + CHECK_AGAIN
        server.course_review_state = "needs_review"
        return False


def run_dispatch(workspace):
    config = configuration(workspace)
    if not config:
        return "disabled"
    for offer, ref in outstanding_ack(workspace, config):
        try:
            consumer_ack(workspace, config, offer, ref)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            # Local host evidence may not be available yet. An unknown send stays held.
            continue
    for offer, ref, claimed in outstanding_artifacts(workspace, config):
        try:
            earliest_product(workspace, offer, ref, claimed)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    if missing_complete_intake(workspace, config):
        dispatch_course(workspace, "--refresh")
    pending, _ = candidates(workspace, config)
    return enqueue(workspace, config, pending, next_course(workspace)) if pending else "nothing_ready"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("dispatch", "review-dispatch", "claim", "work", "artifact"), nargs="?", default="dispatch")
    parser.add_argument("offer_id", nargs="?")
    parser.add_argument("target", type=Path, nargs="?")
    args = parser.parse_args()
    if (bool(args.offer_id) != (args.operation not in ("dispatch", "review-dispatch"))
            or bool(args.target) != (args.operation in ("claim", "artifact"))):
        parser.error("请提供与操作对应的交接编号和路径")
    try:
        if args.operation in ("dispatch", "review-dispatch"):
            outcome = run_dispatch(BASE) if args.operation == "dispatch" else dispatch_review_ready(BASE)
            print(outcome)
            return RETRY_LATER if outcome == NO_EFFECT else 0
        config = configuration(BASE)
        if not config:
            raise ValueError("正式分析接续未启用")
        offer, offer_ref = acquire_offer(BASE, config, args.offer_id)
        if args.operation != "claim" and (finished := completed_offer(BASE, config, offer, offer_ref)):
            print(json.dumps(finished, ensure_ascii=False))
            return 0
        if args.operation == "claim":
            outcome = consume_claim(BASE, config, offer, offer_ref, args.target)
        else:
            claimed, batch, row = claimed_course(BASE, config, offer, offer_ref)
            outcome = (consume_work(BASE, config, offer, offer_ref, claimed, batch, row) if args.operation == "work"
                       else consume_artifact(BASE, offer, offer_ref, claimed, args.target))
        print(json.dumps(outcome, ensure_ascii=False))
        return RETRY_LATER if outcome.get("exit_code") else 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        if args.operation != "dispatch":
            print(str(error), file=sys.stderr)
        return RETRY_LATER


if __name__ == "__main__":
    raise SystemExit(main())
