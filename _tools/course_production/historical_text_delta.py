"""Exact, independently reviewed text changes to an existing historical edition."""

from hashlib import sha256
from pathlib import Path
import re

from project import local_child, sha


REUSE = "reuse_existing_historical_evidence_without_new_full_course_signoff"


def check_delta(parent, child, delta):
    if (delta.get("schema") != 1
            or delta.get("parent_note_sha256") != sha256(parent.encode("utf-8")).hexdigest()
            or delta.get("candidate_note_sha256") != sha256(child.encode("utf-8")).hexdigest()):
        raise ValueError("局部正文修订的父版或候选指纹不符")
    edits = delta.get("edits")
    if not isinstance(edits, list) or not 1 <= len(edits) <= 128:
        raise ValueError("局部正文修订缺逐块差分")
    positions, ids = [], set()
    for item in edits:
        identity = item.get("id")
        before, after = item.get("before"), item.get("after")
        if (not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", identity)
                or identity in ids or not isinstance(before, str) or not before
                or not isinstance(after, str) or before == after
                or not isinstance(item.get("reason"), str) or not item["reason"].strip()
                or parent.count(before) != 1):
            raise ValueError("局部正文修订缺唯一原段、实际改动或具名原因")
        evidence = item.get("source_evidence")
        if (not isinstance(evidence, list) or not 1 <= len(evidence) <= 32
                or any(not isinstance(row, dict) or not isinstance(row.get("locator"), str)
                       or not row["locator"].strip() for row in evidence)):
            raise ValueError("每处修订须定位实际来源证据")
        start = parent.index(before)
        positions.append((start, start + len(before), after))
        ids.add(identity)
    parts, end = [], 0
    for start, stop, replacement in sorted(positions):
        if start < end:
            raise ValueError("局部正文修订原段互相重叠")
        parts.extend((parent[end:start], replacement))
        end = stop
    parts.append(parent[end:])
    if "".join(parts) != child:
        raise ValueError("候选含逐块具名差额以外的变动")


def check_sources(workspace, delta):
    """Read only supplied small proofs, never rehash whole course media."""
    root = Path(workspace).resolve(strict=True)
    checked = {}
    for item in delta["edits"]:
        for reference in item["source_evidence"]:
            value = Path(reference["path"])
            path = local_child(root, value.relative_to(root) if value.is_absolute() else value)
            fingerprint = reference.get("sha256")
            if (not isinstance(fingerprint, str) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint)
                    or not path.is_file() or path.stat().st_size > 4_000_000
                    or path.suffix.casefold() not in (".json", ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp")):
                raise ValueError("局部修订须引用工作区内的清晰原图或有定位的小型文字证据")
            if path in checked and checked[path] != fingerprint:
                raise ValueError("同一差额来源出现冲突指纹")
            if path not in checked and sha(path) != fingerprint:
                raise ValueError("局部正文修订使用的来源证据已变化")
            checked[path] = fingerprint


def check_independent(signed, delta):
    if (signed.get("text_delta") != delta or signed.get("review_mode") != "specific_text_delta"
            or signed.get("unchanged_evidence_reuse") != REUSE
            or signed.get("no_unreviewed_changes") is not True):
        raise ValueError("局部正文修订须由原独验绑定完全相同差额及旧证据复用边界")
    checks = signed.get("delta_checks")
    expected = {item["id"] for item in delta["edits"]}
    if (not isinstance(checks, list) or len(checks) != len(expected)
            or {row.get("edit_id") for row in checks} != expected
            or any(row.get("decision") != "通过" or row.get("source_checked") is not True
                   or row.get("affected_reading_checked") is not True for row in checks)):
        raise ValueError("每个新增或修改块须有真实来源及受影响阅读的独立结论")
