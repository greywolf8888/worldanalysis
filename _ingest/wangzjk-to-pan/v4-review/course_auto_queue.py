"""Offer the selected course to the existing Codex session once per intake."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from grouped_acquisition import bound_group
from transfer_requests import REQUESTS, batch_control_status, base_record, publish_record, read_record
from workspace_paths import BASE, REGISTRY, digest, dispatch_paths, read_bindings, read_object


CONFIG = ".runtime/"
OFFERS = "_exchange/codex/analysis-handoffs/"
INTAKE = "_exchange/codex/intake/"
PRODUCTION = "整理结果/生产控制/上线状态.json"
PENDING = "待处理"
CLOSED_FOR_INTAKE = {"待补原件", "已验收", "已验收（配套待补）", "已分析（核心待补）"}
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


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


def candidates(workspace, config):
    group, _ = bound_group(workspace, config["group_id"])
    group_items = {}
    for request, expected in zip(group["requests"], group["request_refs"], strict=True):
        request_id = request["record_id"]
        current, ref = read_record(workspace, REQUESTS, request_id, missing=True)
        if current != request or ref != expected or batch_control_status(workspace, request_id)["paused"]:
            continue
        item = request["items"][0]
        item_id = item["queue_item_id"]
        intake, intake_ref = read_record(workspace, INTAKE, item_id, missing=True, max_bytes=4_000_000)
        if (intake and intake.get("record_type") == "local_intake" and intake.get("state") == "matched"
                and intake.get("producer") == "codex-course" and intake.get("queue_item_id") == item_id
                and intake.get("resource_version_id") == item["resource_version_id"]
                and intake.get("analysis_ready") is True and intake.get("download_complete") is True
                and intake.get("download_receipt_ref")):
            group_items[item_id] = (request_id, intake, intake_ref)
    if not group_items:
        return {}, ()

    _, bindings = read_bindings(workspace)
    pending = {}
    revisions = []
    for binding in bindings:
        if binding["state"] != "observed":
            continue
        manifest = Path(binding["manifest"])
        revisions.append((str(manifest), manifest.stat().st_mtime_ns))
        if binding.get("layout") != "unified_version_container":
            continue
        for row in read_object(manifest)["projects"]:
            if row.get("status") != PENDING or not row.get("ready_at"):
                continue
            order = row.get("v4_order") or {}
            item_id = order.get("queue_item_id")
            if item_id not in group_items:
                continue
            request_id, intake, intake_ref = group_items[item_id]
            if (row.get("id") != intake.get("local_project_id")
                    or order.get("resource_version_id") != intake["resource_version_id"]
                    or order.get("batch_id") != intake.get("batch_id")
                    or row.get("metadata") != intake.get("files")):
                continue
            identity = {
                "request_id": request_id, "queue_item_id": item_id,
                "resource_version_id": intake["resource_version_id"],
                "local_project_id": row["id"], "manifest": str(manifest),
                "sequence": row["sequence"], "intake_ref": intake_ref,
            }
            # Only closing the original work can open another offer cycle for the same version.
            previous = next((event for event in reversed(row.get("history") or [])
                             if event.get("status") in CLOSED_FOR_INTAKE), {})
            offer_id = "offer-" + digest([item_id, intake["resource_version_id"], row["id"],
                                          previous.get("last_changed")])[:40]
            if item_id in pending:
                raise ValueError("同一正式来件有多个待领取位置")
            reserved, _ = read_record(workspace, OFFERS, offer_id, missing=True)
            if not reserved:
                pending[item_id] = (offer_id, identity)
    return pending, tuple(revisions)


def next_course(workspace):
    paths = dispatch_paths(workspace)
    command = Path(paths["entry"])
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell or not command.is_file():
        return None
    result = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-File", str(command), "batch", "dispatch",
         paths["input"], "--registry", paths["registry"]],
        cwd=command.parent.parent.parent, capture_output=True, encoding="utf-8", timeout=55,
        creationflags=CREATE_NO_WINDOW, check=True,
    )
    report = json.loads(result.stdout)
    return report.get("next") if report.get("read_only") is True else None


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
            or not database.is_file() or database.resolve().parent != home):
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
        f"只处理原申请 {identity['request_id']}、原批次顺位 {identity['sequence']}，"
        f"资料版本 {identity['resource_version_id']}。"
        f"确认本回合实际模型 {settings['model']}、推理档 {settings['reasoning_effort']}，"
        "并通过原正式调度确认同一项仍是可领取的下一项、原件齐备可分析且没有暂停。"
        "不一致、已领取、结果未知或不能核实时记录断点后停止。"
        "通过后沿原工具执行正式领取、实际取材并记录首个真实产物，继续原分析、独验和交付。"
        "保存本次接续身份与实际模型回证。"
    )


def enqueue(workspace, config, pending, selection):
    order = (selection or {}).get("v4_order") or {}
    match = pending.get(order.get("queue_item_id"))
    if not match or not matches_selection(selection, match[1]):
        return "not_selected"
    offer_id, identity = match
    executable = bound_codex(workspace, config)
    # Re-read the original scope after selection and model resolution.
    if configuration(workspace) != config or candidates(workspace, config)[0].get(identity["queue_item_id"]) != match:
        return "changed"
    moment = datetime.now(timezone.utc).isoformat()
    consumer = {key: config[key] for key in ("thread_id", "model", "reasoning_effort")}
    offer = {**base_record("course_analysis_offer", offer_id, "reserved", moment),
             "attempt_id": str(uuid4()), "group_id": config["group_id"], "course": identity, "consumer": consumer}
    offer_ref = publish_record(workspace, OFFERS, offer_id, offer)
    state = "queue_result_unknown"
    queue_id = None
    try:
        result = subprocess.run(
            [str(executable), "queue", "--thread", consumer["thread_id"], "--message", offer_message(offer)],
            cwd=workspace, capture_output=True, encoding="utf-8", timeout=20, creationflags=CREATE_NO_WINDOW,
        )
        reply = re.search(rf"^Queued message ({UUID}) for thread ({UUID})\.$", result.stdout, re.MULTILINE)
        if result.returncode == 0 and reply and reply[2] == consumer["thread_id"]:
            queue_id = reply[1]
            state = "queued"
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    result_id = offer_id + "-queue"
    outcome = {**base_record("course_analysis_queue_result", result_id, state, datetime.now(timezone.utc).isoformat()),
               "offer_ref": offer_ref, "attempt_id": offer["attempt_id"], "queue_id": queue_id}
    publish_record(workspace, OFFERS, result_id, outcome)
    return state


def start_due(server):
    workspace = server.path_workspace
    try:
        config = configuration(workspace)
        if not config:
            return False
        pending, revisions = candidates(workspace, config)
        if not pending:
            server.course_queue_checked = None
            return False
        signature = (digest([config, pending]), (workspace / REGISTRY).stat().st_mtime_ns, revisions)
        if signature == getattr(server, "course_queue_checked", None):
            return False
        server.start_local_worker([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve())],
                                  Path(__file__).resolve().parent)
        server.course_queue_checked = signature
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


if __name__ == "__main__":
    config = configuration(BASE)
    if config:
        pending, _ = candidates(BASE, config)
        if pending:
            print(enqueue(BASE, config, pending, next_course(BASE)))
