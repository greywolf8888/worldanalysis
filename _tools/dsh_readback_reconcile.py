"""Reconcile a settled read-only receipt when the sender's acknowledgement was lost."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile


WORKSPACE = Path(__file__).resolve().parents[1]
DISPATCHES = ".runtime/v4-dsh-control-dispatches/"
TASKS = "_exchange/control/tasks/"
RECEIPTS = "_exchange/dsh/receipts/"
BINDING = ".runtime/dsh-worldanalysis/desktop-session-readback.json"
SESSIONS = ".runtime/dsh-worldanalysis/home/sessions"
KIND = "dedicated_transfer_readback"
TASK_ID = re.compile(r"(?:transfer-[a-f0-9]{40}-scope(?:-[A-Za-z0-9_-]{1,24})?|dsh-readback-[a-f0-9]{32})\Z")
UUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
SESSION = re.compile(r"session-" + UUID + r"\Z")
SHA = re.compile(r"[a-f0-9]{64}\Z")
RECEIPT_STATES = {"ready_for_review", "needs_followup"}
RECORD_LIMIT = 65_536
HISTORY_LIMIT = 512 * 1024 * 1024
LINE_LIMIT = 8 * 1024 * 1024


def require(ok, why):
    if not ok:
        raise ValueError(why)


def confined(root, relative):
    path = root / relative
    require(path.is_relative_to(root) and path.resolve() == path, "对账路径发生变化")
    for entry in (path, *path.parents):
        if entry == root:
            break
        require(not entry.is_symlink() and not getattr(entry, "is_junction", lambda: False)(), "对账路径不能使用链接")
    return path


def read_record(root, relative, *, missing=False):
    path = confined(root, relative)
    try:
        with path.open("rb") as file:
            raw = file.read(RECORD_LIMIT + 1)
    except FileNotFoundError:
        if missing:
            return None, None
        raise
    require(len(raw) <= RECORD_LIMIT, "对账记录超过大小限制")
    data = json.loads(raw)
    require(type(data) is dict, "对账记录格式无效")
    return data, {"path": relative, "sha256": sha256(raw).hexdigest()}


def matches_path(value, root, relative):
    return isinstance(value, str) and (value == relative or Path(value) == root / relative)


def timestamp(value):
    if not isinstance(value, str) or len(value) > 50:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def pinned_readback(root, task_id, expected_task=None):
    require(isinstance(task_id, str) and TASK_ID.fullmatch(task_id), "仅能对账专用只读任务")
    task, task_ref = read_record(root, f"{TASKS}{task_id}.json")
    attempt, attempt_ref = read_record(root, f"{DISPATCHES}{task_id}.attempt.json")
    receipt, receipt_ref = read_record(root, f"{RECEIPTS}{task_id}.json")
    accepted, _ = read_record(root, f"{DISPATCHES}{task_id}.accepted.json", missing=True)
    require(accepted is None, "原任务已有宿主确认记录，请沿原记录核对")
    session = attempt.get("sessionId")
    request = task.get("inputs")
    proof = (receipt.get("result") or {}).get(KIND)
    attempted_at = timestamp(attempt.get("at"))
    observed_at = timestamp(proof.get("observed_at")) if type(proof) is dict else None
    started = attempt.get("cursorBefore")
    require(expected_task in (None, task_ref) and task.get("task_id") == task_id
            and task.get("record_type") == "control_task" and task.get("producer") == "codex-control"
            and task.get("plan_version") == "V4" and type(task.get("schema_version")) is int and task["schema_version"] == 1
            and task.get("target_role") == "dedicated_dsh" and task.get("execution_allowed") is False
            and "authorization_ref" in task and task["authorization_ref"] is None and task.get("demo") is not True
            and task.get("state") == "ready" and matches_path(task.get("receipt_path"), root, receipt_ref["path"])
            and type(request) is dict and request.get("kind") == KIND,
            "原任务缺少完全一致的只读授权边界")
    require(attempt.get("taskId") == task_id and attempt.get("sha256") == task_ref["sha256"] and attempt.get("kind") == KIND
            and isinstance(session, str) and SESSION.fullmatch(session)
            and task.get("target_session_id") in (None, session) and type(started) is int and started >= 0 and attempted_at,
            "原任务缺少匹配的专用只读派发尝试")
    require(receipt.get("task_id") == task_id and receipt.get("task_sha256") == task_ref["sha256"]
            and receipt.get("session_id") == session and receipt.get("execution_allowed") is False
            and receipt.get("producer") == "dsh" and receipt.get("record_type") == "dsh_receipt"
            and receipt.get("plan_version") == "V4" and type(receipt.get("schema_version")) is int and receipt["schema_version"] == 1
            and receipt.get("demo") is not True and receipt.get("state") in RECEIPT_STATES
            and isinstance(receipt.get("cwd"), str) and (receipt["cwd"] == "." or Path(receipt["cwd"]) == root)
            and type(proof) is dict and proof.get("transfer_request_ref") == request.get("transfer_request_ref")
            and type(proof.get("cloud_submissions")) is int and proof["cloud_submissions"] == 0
            and all(type(proof.get(key, 0)) is int and proof.get(key, 0) == 0
                    for key in ("transfers", "downloads", "cloud_writes"))
            and observed_at and attempted_at <= observed_at <= datetime.now(timezone.utc),
            "现有回执无法证明同一只读任务的零写入结果")
    return task_ref, attempt_ref, receipt_ref, attempt, receipt


def file_history(root, session, *, current_binding=True):
    if current_binding:
        binding, _ = read_record(root, BINDING)
        require(binding.get("session_id") == session and binding.get("purpose") == "read_only_preflight"
                and isinstance(binding.get("workspace_id"), str) and re.fullmatch(UUID, binding["workspace_id"])
                and ((binding.get("schema_version") == 1 and isinstance(binding.get("project_path"), str)
                      and Path(binding["project_path"]) == root)
                     or (binding.get("schema_version") == 2 and binding.get("project_path") == ".")),
                "当前登记的专用会话和工作区不同")
    installed = confined(root, SESSIONS)
    histories = list(installed.glob(f"*/{session}/session.v4.jsonl.zstd"))
    require(len(histories) == 1, "没有唯一的专用宿主持久记录")
    history = confined(root, histories[0].relative_to(root))
    require(history.is_file() and 0 < history.stat().st_size <= HISTORY_LIMIT, "专用宿主持久记录不可读或过大")
    return history


def message_matches(data, task_id, task_ref):
    source = data.get("source") or {}
    if data.get("role") != "user" or source.get("kind") != "user" or not re.fullmatch(UUID, source.get("rpcId") or ""):
        return False
    content = data.get("content") or []
    if len(content) != 1 or content[0].get("type") != "text" or not isinstance(content[0].get("text"), str):
        return False
    expected = [f"Worldanalysis 专用 DSH 只读交接 {task_id}",
                f"请在当前项目目录读取 {task_ref['path']}，核对 SHA-256 {task_ref['sha256']}。"]
    return content[0]["text"].splitlines()[:2] == expected


def _matching_write(data, root, receipt_ref):
    if data.get("name") != "ops_write_file" or not isinstance(data.get("arguments"), str):
        return False
    args = json.loads(data["arguments"])
    content = args.get("content")
    return (args.get("expectedRevision") == "absent" and matches_path(args.get("path"), root, receipt_ref["path"])
            and isinstance(content, str) and sha256(content.encode()).hexdigest() == receipt_ref["sha256"])


def verify_history(lines, root, task_id, task_ref, receipt_ref, attempt, receipt):
    header = lines.readline(LINE_LIMIT + 1)
    require(len(header) <= LINE_LIMIT and header.endswith("\n"), "宿主持久记录的会话记录不完整")
    identity = json.loads(header)
    require(identity.get("type") == "session" and identity.get("id") == attempt["sessionId"]
            and isinstance(identity.get("cwd"), str) and Path(identity["cwd"]) == root,
            "宿主记录的会话身份或工作区不同")
    after = int(timestamp(attempt["at"]).timestamp() * 1000)
    observed = int(timestamp(receipt["result"][KIND]["observed_at"]).timestamp() * 1000)
    cursor = attempt["cursorBefore"]
    running, delivery, write_call, written, settled = None, None, None, None, None
    previous, scanned = -1, 0
    while line := lines.readline(LINE_LIMIT + 1):
        scanned += len(line)
        require(scanned <= HISTORY_LIMIT and len(line) <= LINE_LIMIT and line.endswith("\n"), "宿主持久记录超限或尚未完整写入")
        row = json.loads(line)
        seq, when, event, data = row.get("seq"), row.get("time"), row.get("type"), row.get("data") or {}
        require(type(seq) is int and seq > previous and type(when) is int, "宿主持久记录的顺序无效")
        previous = seq
        if seq <= cursor:
            continue
        if event == "turn/start":
            running = data.get("turn")
        elif event == "user/message" and message_matches(data, task_id, task_ref):
            require(delivery is None and type(running) is int and when >= after, "原只读通知重复或不在预期轮次")
            delivery = (running, seq, when)
        elif delivery and running == delivery[0] and data.get("turn") == running:
            if event == "tool/call" and _matching_write(data, root, receipt_ref):
                require(write_call is None and when >= max(delivery[2], observed)
                        and isinstance(data.get("callId"), str) and data["callId"], "回执写入调用不唯一或时间不符")
                write_call = (data["callId"], seq)
            if event == "tool/result" and write_call:
                message = data.get("message") or {}
                if message.get("toolCallId") == write_call[0]:
                    outcome = (data.get("meta") or {}).get("opsOutcome") or {}
                    require(written is None and seq > write_call[1] and message.get("isError") is False
                            and outcome.get("status") == "completed" and outcome.get("complete") is True
                            and outcome.get("dryRun") is False, "未核实宿主真实写入回执")
                    written = seq
            if event == "turn/end":
                require(written is not None and (data.get("reason") or {}).get("kind") == "completed",
                        "原只读轮次尚未正常结案")
                settled, running = seq, None
    require(settled is not None, "无法从宿主持久记录确认原任务已结案")
    return {"delivery_seq": delivery[1], "receipt_write_seq": written, "settled_seq": settled}


def host_witness(root, task_id, task_ref, receipt_ref, attempt, receipt, *, current_binding):
    from compression import zstd

    history = file_history(root, attempt["sessionId"], current_binding=current_binding)
    with zstd.open(history, "rt", encoding="utf-8") as lines:
        return verify_history(lines, root, task_id, task_ref, receipt_ref, attempt, receipt)


def inspect(workspace, task_id):
    root = Path(workspace).resolve(strict=True)
    task_ref, attempt_ref, receipt_ref, attempt, receipt = pinned_readback(root, task_id)
    witness = host_witness(root, task_id, task_ref, receipt_ref, attempt, receipt, current_binding=True)
    current = pinned_readback(root, task_id, task_ref)
    require(current[1:3] == (attempt_ref, receipt_ref), "对账时原派发或回执发生变化")
    return {"schema_version": 1, "kind": "read_only_receipt_reconciled", "task_id": task_id,
            "session_id": attempt["sessionId"], "task_ref": task_ref, "attempt_ref": attempt_ref,
            "receipt_ref": receipt_ref, "witness": witness}


def record(workspace, task_id):
    root = Path(workspace).resolve(strict=True)
    proof = inspect(root, task_id)
    relative = f"{DISPATCHES}{task_id}.receipt-reconciled.json"
    path = confined(root, relative)
    with NamedTemporaryFile(dir=path.parent, prefix=".receipt-reconcile-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write((json.dumps(proof, sort_keys=True) + "\n").encode())
            file.flush()
            os.fsync(file.fileno())
            file.close()
            os.link(temporary, path)
        except FileExistsError:
            require(read_record(root, relative)[0] == proof, "已有不同的只读对账记录")
        finally:
            temporary.unlink(missing_ok=True)
    return proof


def reconciled_session(workspace, task_id, task_ref):
    """Return a proved receipt owner for continuation only, never for execution approval."""
    try:
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id) or not task_ref:
            return None
        root = Path(workspace).resolve(strict=True)
        mark, _ = read_record(root, f"{DISPATCHES}{task_id}.receipt-reconciled.json", missing=True)
        if mark is None:
            return None
        pinned_task, attempt_ref, receipt_ref, attempt, receipt = pinned_readback(root, task_id, task_ref)
        expected = {"schema_version": 1, "kind": "read_only_receipt_reconciled", "task_id": task_id,
                    "session_id": attempt["sessionId"], "task_ref": pinned_task, "attempt_ref": attempt_ref,
                    "receipt_ref": receipt_ref}
        witness = mark.get("witness") or {}
        positions = tuple(witness.get(key) for key in ("delivery_seq", "receipt_write_seq", "settled_seq"))
        require({key: value for key, value in mark.items() if key != "witness"} == expected
                and len(witness) == 3 and all(type(seq) is int for seq in positions)
                and attempt["cursorBefore"] < positions[0] < positions[1] < positions[2], "已有对账记录不完整")
        observed = host_witness(root, task_id, task_ref, receipt_ref, attempt, receipt, current_binding=False)
        if observed == witness:
            return attempt["sessionId"]
    except (OSError, KeyError, TypeError, ValueError, AttributeError, ImportError):
        return None
    return None


def sender_exited(pid):
    """Only Windows can prove exit for the controller that created this lock."""
    if os.name != "nt" or type(pid) is not int or pid <= 0:
        return False
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 87  # Windows uses ERROR_INVALID_PARAMETER for a missing PID.
    try:
        return kernel.WaitForSingleObject(handle, 0) == 0
    finally:
        kernel.CloseHandle(handle)


def archive_dispatch_lock(root, task_id, owner, relative, active_ref):
    original = confined(root, relative)
    archive = confined(root, f"{DISPATCHES}{task_id}.released.{owner['nonce']}.json")
    require(read_record(root, relative)[1] == active_ref and not archive.exists(), "对账期间派发锁已变化")
    original.rename(archive)


def release_unforwarded_lock(workspace, task_id):
    """Recover from process loss before the bridge made a send attempt."""
    if not task_id:
        return False
    root = Path(workspace).resolve(strict=True)
    relative = DISPATCHES + ".active-dispatch.json"
    active, active_ref = read_record(root, relative, missing=True)
    if not active or active.get("taskId") != task_id:
        return False
    owner = active.get("owner")
    if not (type(owner) is dict and owner.get("protocol") == 2
            and isinstance(owner.get("nonce"), str) and re.fullmatch(UUID, owner["nonce"])
            and sender_exited(owner.get("pid"))):
        return False
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", task_id) or active.get("kind") == "dedicated_download":
        return False
    task, task_ref = read_record(root, f"{TASKS}{task_id}.json")
    if task.get("task_id") != task_id or active.get("sha256") != task_ref["sha256"]:
        return False
    checks = (f"{DISPATCHES}{task_id}.attempt.json", f"{DISPATCHES}{task_id}.accepted.json",
              f"{RECEIPTS}{task_id}.json")
    if any(confined(root, candidate).exists() for candidate in checks):
        return False
    archive_dispatch_lock(root, task_id, owner, relative, active_ref)
    return True


def release_settled_lock(workspace, task_id):
    """Archive a dead sender's matching read-only lock after genuine host reconciliation."""
    root = Path(workspace).resolve(strict=True)
    relative = DISPATCHES + ".active-dispatch.json"
    active, active_ref = read_record(root, relative, missing=True)
    if active is None:
        return "no_active_lock"
    if active.get("taskId") != task_id:
        return "another_lock"
    task_ref, _, _, attempt, _ = pinned_readback(root, task_id)
    owner = active.get("owner")
    if not (type(owner) is dict and owner.get("protocol") == 2 and owner == attempt.get("owner")
            and isinstance(owner.get("nonce"), str) and re.fullmatch(UUID, owner["nonce"])
            and all(active.get(key) == attempt[key] for key in ("taskId", "sha256", "sessionId", "kind"))):
        return "sender_identity_unverified"
    if not sender_exited(owner.get("pid")):
        return "sender_not_proven_exited"
    require(reconciled_session(root, task_id, task_ref) == attempt["sessionId"], "原只读回执尚未对账")
    archive_dispatch_lock(root, task_id, owner, relative, active_ref)
    return "archived_read_only_lock"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id")
    parser.add_argument("--record", action="store_true", help="保存独立对账记录，保留原派发锁及原记录")
    args = parser.parse_args(argv)
    try:
        print(json.dumps((record if args.record else inspect)(WORKSPACE, args.task_id), ensure_ascii=False))
    except (OSError, KeyError, TypeError, ValueError, AttributeError, ImportError) as error:
        print(str(error) if type(error) is ValueError else "只读派发对账证据不完整", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
