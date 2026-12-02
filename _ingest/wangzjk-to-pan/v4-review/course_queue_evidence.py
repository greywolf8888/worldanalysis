"""Read actual Codex consumer turns and verify a course work product."""

import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from pathlib import Path


MAX_ROLLOUT_READ = 16 * 1024 * 1024
MAX_ARTIFACT = 32 * 1024 * 1024


def codex_rollout(config):
    database = Path(config["state_db"]).resolve(strict=True)
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    if not database.parent.samefile(home):
        raise ValueError("Codex 本机状态库与正式宿主不符")
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=2)) as connection:
        row = connection.execute("SELECT rollout_path FROM threads WHERE id = ?", (config["thread_id"],)).fetchone()
    if not row:
        raise ValueError("找不到正式分析会话的回合记录")
    path = Path(row[0]).resolve(strict=True)
    sessions = home / "sessions"
    if path.suffix != ".jsonl" or not any(parent.samefile(sessions) for parent in path.parents):
        raise ValueError("分析会话回合记录不在正式宿主目录")
    return path


def observed_moment(value):
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("回执时间缺少时区")
    return moment.astimezone(timezone.utc)


def queued_turn(path, thread_id, workspace, message, reserved_at):
    """Find the immutable queued message and the actual settings for its own turn."""
    since = observed_moment(reserved_at)
    found = []
    current = None
    with path.open("rb") as stream:
        header = json.loads(stream.readline(1_048_577))
        if header.get("type") != "session_meta" or header["payload"]["id"] != thread_id:
            raise ValueError("回合记录与原分析会话不符")
        header_end = stream.tell()
        size = os.fstat(stream.fileno()).st_size
        if size - header_end > MAX_ROLLOUT_READ:
            stream.seek(size - MAX_ROLLOUT_READ)
            stream.readline(MAX_ROLLOUT_READ)
        for raw in stream.read(MAX_ROLLOUT_READ).splitlines():
            try:
                row = json.loads(raw)
                stamp = observed_moment(row["timestamp"])
                payload = row["payload"]
            except (ValueError, TypeError, KeyError):
                continue
            if stamp < since or not isinstance(payload, dict):
                continue
            kind = payload.get("type")
            turn_id = payload.get("turn_id")
            if row.get("type") == "event_msg" and kind == "task_started":
                if current:
                    current["active"] = False
                current = {"turn_id": turn_id, "turn_started_at": stamp.isoformat(),
                           "turn_started_sha256": sha256(raw).hexdigest(), "active": True,
                           "queued": (payload.get("turn_attribution") or {}).get("turn_trigger") == "queue"}
            elif not current or not current["queued"] or not turn_id or turn_id != current["turn_id"]:
                continue
            elif row.get("type") == "turn_context":
                try:
                    same_workspace = Path(payload.get("cwd", "")).samefile(workspace)
                except OSError:
                    same_workspace = False
                if same_workspace:
                    current.update(model=payload.get("model"), reasoning_effort=payload.get("effort"),
                                   turn_context_sha256=sha256(raw).hexdigest())
            elif row.get("type") == "event_msg" and kind == "item_completed" and payload.get("thread_id") == thread_id:
                item = payload.get("item") or {}
                if item.get("type") != "UserMessage":
                    continue
                fragments = [part.get("text") for part in item.get("content", []) if part.get("type") == "text"]
                if fragments == [message] and item.get("id") and item.get("client_id"):
                    current.update(message_id=item["id"], client_message_id=item["client_id"],
                                   received_at=stamp.isoformat(), message_evidence_sha256=sha256(raw).hexdigest())
                    found.append(current)
            elif row.get("type") == "event_msg" and kind in ("task_complete", "turn_aborted"):
                current["active"] = False

    if len(found) != 1:
        return None
    result = found[0]
    if not all(result.get(field) for field in ("turn_id", "model", "reasoning_effort")):
        return None
    return result


def verified_product(package, artifact, *, started_at):
    work = package / ".course" / "work"
    requested = Path(artifact)
    path = (package / requested).resolve(strict=True)
    if work.resolve(strict=True) != work or not path.is_relative_to(work) or not path.is_file():
        raise ValueError("首个产物须是同一课程包的实际取材文件")
    # Existing intake manifests, prompt skeletons and empty folders are not work products.
    relative = path.relative_to(work)
    verified_text = (len(relative.parts) > 1 and relative.parts[0] == "资料"
                     and re.fullmatch(r"f[0-9]+-native-text\.txt", path.name))
    transcription = len(relative.parts) == 1 and re.fullmatch(r"[0-9]+ 转写\.md", path.name)
    if not verified_text and not (transcription or path.name == "教材.md" or
                                  path.suffix.casefold() in {".srt", ".vtt", ".png", ".jpg", ".jpeg", ".webp"}):
        raise ValueError("文件类型不能证明已实际完成取材")
    before = path.stat()
    changed = datetime.fromtimestamp(before.st_mtime, tz=timezone.utc)
    if not 0 < before.st_size <= MAX_ARTIFACT or changed < observed_moment(started_at):
        raise ValueError("文件为空、过大或早于本次取材")
    with path.open("rb") as stream:
        fingerprint = file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
    settled = path.stat()
    if len({(entry.st_ino, entry.st_size, entry.st_mtime_ns) for entry in (before, after, settled)}) != 1:
        raise ValueError("首个真实产物仍在写入，请等稳定后读回")
    return {"path": path.relative_to(package).as_posix(), "sha256": fingerprint,
            "bytes": before.st_size, "modified_at": changed.isoformat()}
