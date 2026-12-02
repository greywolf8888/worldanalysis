"""Retire a separate native allocation with a verified exact-byte custody link."""

import argparse
import ctypes
from ctypes import wintypes
from contextlib import ExitStack
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from independent_facts import configured_reviewer
from native_equivalence import run
from preservation import proved_file, require_original_mp4_audio, utc_now, workspace_path
from preservation_delivery import (approved_decision, digest_json, identity_matches, locked_windows_candidate,
                                   move_exact_windows_file, path_absent, remove_exact_windows_file)
from project import CourseProject, file_lock, local_child, put, read, sha
from retire_originals import FIELDS, basis, reader
from storage_inventory import open_facts


METHOD = "staged_native_exact_custody_link"
RECEIPTS = "_exchange/codex/cleanup/native-dedup"
REVIEW_POSITIONS = ("开头", "中段", "结尾")


def single_data_stream(path):
    if os.name != "nt":
        raise ValueError("只支持 Windows 上可验证的同卷原件硬链接")

    class StreamData(ctypes.Structure):
        _fields_ = [("size", ctypes.c_longlong), ("name", wintypes.WCHAR * 296)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FindFirstStreamW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(StreamData), wintypes.DWORD)
    kernel.FindFirstStreamW.restype = wintypes.HANDLE
    kernel.FindNextStreamW.argtypes = (wintypes.HANDLE, ctypes.POINTER(StreamData))
    kernel.FindNextStreamW.restype = wintypes.BOOL
    kernel.FindClose.argtypes = (wintypes.HANDLE,)
    kernel.FindClose.restype = wintypes.BOOL
    stream = StreamData()
    handle = kernel.FindFirstStreamW(str(path), 0, ctypes.byref(stream), 0)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if stream.name != "::$DATA" or kernel.FindNextStreamW(handle, ctypes.byref(stream)):
            raise ValueError("原件存在另行保存的数据流，须留存原件")
        if ctypes.get_last_error() != 38:  # ERROR_HANDLE_EOF
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.FindClose(handle)


def review_timing(path):
    try:
        media = json.loads(run(["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
                                "-show_entries", "format=duration:stream=codec_type", "-of", "json", str(path)], 30))
        duration = Decimal(media["format"]["duration"])
    except (KeyError, TypeError, InvalidOperation, subprocess.TimeoutExpired) as error:
        raise ValueError("保全原片没有可核实的实际时长") from error
    if (not duration.is_finite() or duration < Decimal("0.003")
            or not {"video", "audio"} <= {stream.get("codec_type") for stream in media.get("streams", [])}):
        raise ValueError("保全原片没有可核实的音画及实际时长")
    length = int(duration * 1000)
    edge = min(length // 10, 30_000)
    middle = length // 2
    around_middle = min(length // 20, 30_000)
    return {"media_duration_ms": length, "excerpt_windows_ms": {
        "开头": {"start_ms": 0, "end_ms": edge},
        "中段": {"start_ms": middle - around_middle, "end_ms": middle + around_middle},
        "结尾": {"start_ms": min(length - edge, length - 1), "end_ms": length - 1},
    }}


def review_proof(path, scope):
    frozen = sha(path)
    receipt = read(path)
    role = receipt.get("reviewer", {})
    reviewer = configured_reviewer()
    if (not reviewer or role.get("thread_id") != reviewer or role.get("role") != "测试agent"
            or not datetime.fromisoformat(role.get("reviewed_at", "")).tzinfo
            or receipt.get("schema_version") != 1 or receipt.get("record_type") != "course_native_custody_review"
            or receipt.get("decision") != "通过"
            or any(receipt.get(key) != scope[key] for key in ("basis", "candidate", "keeper"))):
        raise ValueError("原件保全须由指定测试 Agent 针对当前同版与具体文件签收")
    readback = receipt.get("readback", {})
    excerpts = readback.get("excerpts", [])
    windows = scope["excerpt_windows_ms"]
    duration = readback.get("media_duration_ms")
    if (readback.get("reopened_keeper") is not True or readback.get("original_audio_confirmed") is not True
            or type(duration) is not int or duration != scope["media_duration_ms"]
            or [excerpt.get("position") for excerpt in excerpts] != list(REVIEW_POSITIONS)
            or any(type(excerpt.get("at_ms")) is not int
                   or not windows[position]["start_ms"] <= excerpt["at_ms"] <= windows[position]["end_ms"]
                   for excerpt, position in zip(excerpts, REVIEW_POSITIONS))
            or any(not isinstance(excerpt.get("observation"), str) or not excerpt["observation"].strip()
                   for excerpt in excerpts)
            or sha(path) != frozen):
        raise ValueError("需要实际重开的原声及原画复读证据，时码须属于实际时长的开头、中段和结尾")
    return {"path": str(path), "sha256": frozen}


def custody_scope(workspace, selection):
    identity, manifest, row, intake, status = basis(workspace, selection)
    name = selection["file"]
    if status != "完整验收" or row["status"] != "已验收" or Path(name).suffix.casefold() != ".mp4":
        raise ValueError("仅限完整验收、可核原声的普通 MP4 正式快照")
    digest = next((source["sha256"] for source in intake["sources"] if source["file"] == name), None)
    proof = manifest["source_videos"].get(name)
    if not digest or not proof or proof["signed_intake_sha256"] != digest or f"原始资料/{name}" in manifest["retained"]:
        raise ValueError("原件仍用于阅读或缺少同版独立保全")
    package = Path(identity["package"])
    require_original_mp4_audio(package, name, digest)
    CourseProject.open(package).validate_raw()
    canonical = local_child(package, f"原始资料/{name}")
    preserved = local_child(package, f".course/raw-custody/{digest}.mp4")
    candidate = {"file": name, "path": str(canonical), "sha256": digest, **open_facts(canonical)}
    signed = proof["copies"]["package_snapshot"]
    keeper = {"path": str(preserved), **proved_file(preserved, digest)}
    if (Path(signed["path"]) != canonical or candidate["hardlinks"] != 1 or keeper["hardlinks"] != 1
            or any(candidate[field] != signed[field] for field in FIELDS)
            or keeper["volume_id"] != candidate["volume_id"] or keeper["file_id"] == candidate["file_id"]):
        raise ValueError("需要已签收的原件快照和同卷另一份独立的完整保全")
    single_data_stream(canonical)
    single_data_stream(preserved)
    timing = review_timing(preserved)
    if not identity_matches(keeper, True):
        raise ValueError("核对保全原片时长期间文件发生变化")
    evidence = local_child(package, f".course/raw-custody/{digest}.review.json")
    scope = {"record_type": "course_local_cleanup_scope", "method": METHOD, "basis": identity,
             "candidate": candidate, "keeper": keeper, **timing}
    return scope, evidence


def review_request(workspace, selection):
    scope, evidence = custody_scope(workspace, selection)
    reviewer = configured_reviewer()
    if not reviewer:
        raise ValueError("缺少独立测试 Agent 设置")
    return {"schema_version": 1, "record_type": "course_native_custody_review_request",
            **{key: scope[key] for key in ("basis", "candidate", "keeper", "media_duration_ms", "excerpt_windows_ms")},
            "expected_reviewer": reviewer,
            "receipt_path": str(evidence), "read_only": True}


def plan(workspace, selection):
    scope, evidence = custody_scope(workspace, selection)
    scope["independent_custody_review"] = review_proof(evidence, scope)
    return {"scope": {**scope, "scope_sha256": digest_json(scope)},
            "read_only": True, "estimated_allocated_bytes": scope["candidate"]["allocated_bytes"]}


def placement(source, staged, keeper):
    origin, quarantine, preserved = (Path(proof["path"]) for proof in (source, staged, keeper))
    newer = {**keeper, "hardlinks": 2}
    linked = identity_matches(newer, True) and identity_matches({**newer, "path": str(origin)})
    old_in_staging = identity_matches(staged, True)
    if linked and (old_in_staging or path_absent(quarantine)):
        return "linked" if old_in_staging else "released"
    if not identity_matches(keeper, True):
        return "conflict"
    if path_absent(quarantine) and identity_matches(source, True):
        return "original"
    if old_in_staging and path_absent(origin) and not path_absent(preserved):
        return "detached"
    return "conflict"


def recheck(workspace, scope):
    identity, manifest, row, _, status = basis(workspace, scope["basis"])
    review = scope["independent_custody_review"]
    path = workspace_path(workspace, review["path"])
    if (identity != scope["basis"] or status != "完整验收" or row["status"] != "已验收"
            or review_proof(path, scope) != review):
        raise ValueError("同版教材、入库或独立保全签收发生变化")
    return manifest


def operate(workspace, scope, action, decision=None, executable=None):
    digest = scope["scope_sha256"]
    if scope["method"] != METHOD or digest_json({k: v for k, v in scope.items() if k != "scope_sha256"}) != digest:
        raise ValueError("范围摘要不符，请重新预检")
    ident, source, keeper = (scope[key] for key in ("basis", "candidate", "keeper"))
    batch, package, vault, entry = (workspace_path(workspace, ident[key]) for key in ("batch", "package", "vault", "entry"))
    origin, preserved = (workspace_path(workspace, proof["path"]) for proof in (source, keeper))
    directory = local_child(workspace, f"{RECEIPTS}/{digest}")
    receipt = local_child(directory, "receipt.json")
    staged = {**source, "path": str(local_child(directory, "original.mp4"))}
    if action == "status":
        return {"receipt": read(receipt) if receipt.is_file() else None,
                "location": placement(source, staged, keeper), "read_only": True}
    author = None
    if action != "restore":
        decision = workspace_path(workspace, decision)
        message, authorization_sha = approved_decision(workspace, decision, scope)
        author = {"path": str(decision), "sha256": authorization_sha, "human_message_ref": message}
    if action == "stage":
        directory.mkdir(parents=True, exist_ok=True)
    elif not directory.is_dir():
        raise ValueError("当前范围尚未暂存")
    with ExitStack() as locks:
        for lock in (batch.with_suffix(batch.suffix + ".lock"), local_child(package, ".course/lock"),
                     local_child(vault, ".obsidian/worldanalysis-install.lock"), local_child(directory, "lock")):
            locks.enter_context(file_lock(lock, blocking=True))
        state = read(receipt) if receipt.is_file() else None
        position = placement(source, staged, keeper)
        if not state:
            if action != "stage" or position != "original" or plan(workspace, {**ident, "file": source["file"]})["scope"] != scope:
                raise ValueError("当前范围未依法暂存或实际状态已变化")
            state = {"state": "staging", "scope": scope, "authorization": author, "submitted_at": utc_now(),
                     "volume_free_before_bytes": shutil.disk_usage(workspace).free}
            put(receipt, state)
        if (state["scope"] != scope or (author and state["authorization"] != author)
                or position == "conflict" or state["state"] == "release_submitted"):
            raise ValueError("保全身份、授权或移除状态待对账，禁止重复提交")
        if state["state"] == "verified" and position == "released":
            if action == "restore":
                raise ValueError("已移除旧磁盘分配，同一路径由已核保全原件继续提供")
            return state
        if action == "restore":
            if position == "linked":
                remove_exact_windows_file({**keeper, "path": str(origin), "hardlinks": 2})
                position = placement(source, staged, keeper)
            if position == "detached":
                move_exact_windows_file(staged, origin)
            if placement(source, staged, keeper) != "original":
                raise ValueError("原件恢复回读不符")
            state.update(state="restored", restored_at=utc_now())
        elif action == "stage":
            recheck(workspace, scope)
            if position == "original":
                if sha(decision) != author["sha256"]:
                    raise ValueError("暂存前授权发生变化")
                move_exact_windows_file(source, Path(staged["path"]))
                position = "detached"
            if position == "detached":
                try:
                    os.link(preserved, origin)
                except OSError:
                    if placement(source, staged, keeper) == "detached":
                        move_exact_windows_file(staged, origin)
                    raise
            if placement(source, staged, keeper) != "linked":
                raise ValueError("暂存后保全原件没有实际回读")
            CourseProject.open(package).validate_raw()
            state.update(state="staged", staged_at=utc_now())
        elif action == "finalize":
            manifest = recheck(workspace, scope)
            if (state["state"], position) not in (("staged", "linked"), ("released", "released")):
                raise ValueError("先暂存且确认正式快照仍可读取")
            CourseProject.open(package).validate_raw()
            if position == "linked":
                state["reader_before_release"] = reader(entry, manifest, directory, "reader-while-staged.json", executable)
                if sha(decision) != author["sha256"] or placement(source, staged, keeper) != "linked":
                    raise ValueError("移除前确切授权或保全发生变化")
                single_data_stream(Path(staged["path"]))
                single_data_stream(preserved)
                state.update(state="release_submitted", release_submitted_at=utc_now())
                put(receipt, state)
                with locked_windows_candidate({**keeper, "hardlinks": 2}):
                    remove_exact_windows_file(staged)
                if placement(source, staged, keeper) != "released":
                    raise ValueError("未确认旧实物分配已移除，先对账")
                free = shutil.disk_usage(workspace).free
                state.update(state="released", volume_free_after_bytes=free,
                             observed_volume_delta_bytes=free - state["volume_free_before_bytes"])
                put(receipt, state)
            state["reader_after_release"] = reader(entry, manifest, directory, "reader-after-release.json", executable)
            CourseProject.open(package).validate_raw()
            if placement(source, staged, keeper) != "released":
                raise ValueError("正式快照或保全读回发生变化")
            state.update(state="verified", verified_at=utc_now(),
                         verified_retired_allocation_bytes=source["allocated_bytes"], cloud_execution_allowed=False)
        else:
            raise ValueError("未知的退场动作")
        put(receipt, state)
        return state


def main():
    parser = argparse.ArgumentParser(description="核对同版独立签收并退场同卷重复的原件磁盘分配")
    parser.add_argument("action", choices=("review-request", "plan", "status", "stage", "restore", "finalize"))
    parser.add_argument("workspace", type=Path)
    parser.add_argument("input", type=Path)
    parser.add_argument("--decision", type=Path)
    parser.add_argument("--obsidian-exe", type=Path)
    args = parser.parse_args()
    try:
        workspace = args.workspace.resolve(strict=True)
        payload = read(workspace_path(workspace, args.input))
        if args.action in ("stage", "finalize") and args.decision is None:
            raise ValueError("须提供当前范围的具体用户授权")
        if args.action == "finalize" and args.obsidian_exe is None:
            raise ValueError("须实际重开同版 Obsidian 教材")
        if args.action == "review-request":
            result = review_request(workspace, payload)
        elif args.action == "plan":
            result = plan(workspace, payload)
        else:
            result = operate(workspace, payload.get("scope", payload), args.action, args.decision, args.obsidian_exe)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (TypeError, OSError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
