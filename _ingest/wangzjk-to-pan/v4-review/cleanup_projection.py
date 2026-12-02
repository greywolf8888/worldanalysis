"""Read the existing cleanup scopes and observed storage without submitting actions."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import disk_usage

from workspace_paths import RESULTS, digest, inspect_path, normalize_path, path_bindings, read_object


HEX = re.compile(r"[a-f0-9]{64}\Z")
RECEIPTS = {
    "retirements": "staged_verified_original_copies",
    "native-dedup": "staged_native_exact_custody_link",
}
PROOF_ERRORS = (OSError, TypeError, ValueError, KeyError, RuntimeError, ImportError)
KEEP_REASON = "这是当前原件位置。缺少逐件保全、引用核对和适用授权前，原件继续保留。"


def current_volume(workspace):
    empty = {"state": "unknown", "root": None, "total_bytes": None, "used_bytes": None,
             "free_bytes": None, "observed_at": None}
    try:
        root = exact_path(workspace, path_bindings(workspace=workspace)["paths"]["intake"], "directory")
        usage = disk_usage(root)
    except PROOF_ERRORS:
        return empty
    return {"state": "observed", "root": root.as_posix(), "total_bytes": usage.total, "used_bytes": usage.used,
            "free_bytes": usage.free, "observed_at": datetime.now(timezone.utc).isoformat()}


def exact_path(workspace, value, kind, *, allow_missing=False):
    path = normalize_path(workspace, value)
    status, _ = inspect_path(path, kind)
    if status not in (("observed", "missing") if allow_missing else ("observed",)):
        raise ValueError("清理对象路径待核对")
    return path


def object_row(kind, title, state, reason, **facts):
    return {"type": kind, "title": title, "state": state, "reason": reason, "object": None,
            "retained": [], "logical_bytes": None, "allocated_bytes": None,
            "authorization_state": "unverified", "restore_available": None, **facts}


def registered_originals(workspace, projects):
    manifests = {}
    for project in projects.values():
        identity = project["local_project_id"]
        title = project.get("title") or "未命名项目"
        source = (project.get("download") or {}).get("directory")
        analysis = project.get("analysis") or {}
        try:
            manifest = exact_path(workspace, (project.get("evidence") or {})["manifest"], "file")
            if not manifest.is_relative_to(workspace / RESULTS):
                raise ValueError("清理对象不属于正式批次")
            if manifest not in manifests:
                record = read_object(manifest)
                by_id = {row["id"]: row for row in record["projects"]}
                if len(by_id) != len(record["projects"]):
                    raise ValueError("正式批次存在重复项目")
                manifests[manifest] = (record["source"], by_id)
            parent, by_id = manifests[manifest]
            registration = by_id[identity]
            path = exact_path(workspace, source, "directory")
            if path != exact_path(workspace, Path(parent) / registration["name"], "directory"):
                raise ValueError("原件位置与登记不符")
            stat = path.stat()
        except PROOF_ERRORS:
            yield object_row("local_originals", title, "needs_identity", "尚未核实当前原件位置，保留原登记。",
                             project_id=identity)
            continue
        facts = registration.get("metadata")
        sizes = [row.get("bytes") for row in facts if isinstance(row, dict)] if isinstance(facts, list) else []
        logical = (sum(sizes) if isinstance(facts, list) and len(sizes) == len(facts)
                   and all(type(size) is int and size >= 0 for size in sizes) else None)
        book = (project.get("textbook") or {}).get("entry")
        retained = []
        if book:
            try:
                retained.append(exact_path(workspace, book, "file").as_posix())
            except PROOF_ERRORS:
                pass
        yield object_row(
            "local_originals", title, "retain",
            "正在整理或等待独立复核，当前原件继续保留。"
            if analysis.get("state") in ("in_progress", "awaiting_acceptance") else KEEP_REASON,
            project_id=identity, resource_version_id=(registration.get("v4_order") or {}).get("resource_version_id"),
            object=path.as_posix(), retained=retained, logical_bytes=logical,
            logical_bytes_basis="registered_metadata" if logical is not None else None,
            volume_id=str(stat.st_dev), file_id=str(stat.st_ino),
            sha256=(project.get("source_version") or {}).get("source_sha256"), authorization_state="not_approved",
        )


def checked_bytes(path, expected, maximum):
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum or sha256(raw).hexdigest() != expected:
        raise ValueError("原依据超出读取范围或已有变化")
    return raw


def checked_receipt(workspace, path, method):
    receipt = read_object(exact_path(workspace, path, "file"), 1_000_000)
    basis = receipt["scope"]
    if (basis["record_type"] != "course_local_cleanup_scope" or basis["method"] != method
            or path.parent.name != basis["scope_sha256"]
            or digest({key: value for key, value in basis.items() if key != "scope_sha256"}) != path.parent.name):
        raise ValueError("退场回执的原冻结范围不符")
    authorization = receipt["authorization"]
    decision = exact_path(workspace, authorization["path"], "file")
    if decision.parent != workspace / "_exchange/control/decisions":
        raise ValueError("退场授权位置不符")
    decision_data = json.loads(checked_bytes(decision, authorization["sha256"], 65_536).decode("utf-8-sig"))
    key = "candidate" if method == RECEIPTS["native-dedup"] else "candidates"
    expected = {"schema_version": 1, "record_type": "course_local_cleanup_authorization", "actor": "user",
                "decision": "approve", "method": method, "scope_sha256": basis["scope_sha256"], key: basis[key]}
    if (not isinstance(decision_data, dict) or any(decision_data.get(name) != value for name, value in expected.items())
            or not isinstance(event := decision_data.get("human_message_ref"), str) or not event.strip()
            or authorization.get("human_message_ref") != event):
        raise ValueError("退场授权未覆盖该对象")
    if receipt["state"] == "verified":
        reader_name = "reader_after_release" if key == "candidate" else "post_cleanup_reader"
        reader = receipt[reader_name]
        reader_path = exact_path(workspace, reader["path"], "file")
        if reader_path.parent != path.parent:
            raise ValueError("同版阅读依据不在该退场范围")
        checked_bytes(reader_path, reader["sha256"], 1_000_000)
    return receipt, basis


def matching_file(workspace, candidate, *, path=None, links=None):
    location = exact_path(workspace, path or candidate["path"], "file")
    facts = location.stat()
    return (str(facts.st_dev), str(facts.st_ino), facts.st_size, facts.st_nlink) == (
        candidate["volume_id"], candidate["file_id"], candidate["bytes"], links if links is not None else candidate["hardlinks"])


def exists(workspace, path):
    return inspect_path(normalize_path(workspace, path), "file")[0] == "observed"


def retirement_object(workspace, path, method, receipt, scope, index, candidate, keeper, project):
    source = exact_path(workspace, candidate["path"], "file", allow_missing=True)
    kept = exact_path(workspace, keeper["path"], "file")
    archived = method == RECEIPTS["native-dedup"]
    staged = path.parent / ("original.mp4" if archived else f"objects/{index:05}.mp4")
    if (candidate["hardlinks"] != 1
            or (candidate["volume_id"], candidate["file_id"]) == (keeper["volume_id"], keeper["file_id"])):
        raise ValueError("范围并非独立磁盘副本")
    state, reason, recovery = "reconcile", "原提交需要核对实物与回执。", None
    exact_keeper = matching_file(workspace, keeper, links=2 if archived else None)
    exact_source = (exists(workspace, source) and matching_file(workspace, keeper, path=source, links=2)
                    if archived else not exists(workspace, source))
    if receipt["state"] == "verified" and not exists(workspace, staged) and exact_source and exact_keeper:
        state, reason, recovery = "recycled", "原副本已退场，保留件及同版阅读已有核对回证。", False
    elif (receipt["state"] == "staged" and exists(workspace, staged) and matching_file(workspace, candidate, path=staged)
          and exact_keeper and exact_source):
        state, reason, recovery = "staged", "已隔离到同一卷，按原记录可恢复。", True
    elif receipt["state"] == "restored" and matching_file(workspace, candidate):
        state, reason, recovery = "retain", "已按原记录恢复，文件留在原位置。", None
    return object_row(
        "redundant_copies", project.get("title") or candidate["file"], state, reason,
        project_id=scope["basis"]["project_id"], object=source.as_posix(), retained=[kept.as_posix()],
        sha256=candidate["sha256"], logical_bytes=candidate["bytes"], allocated_bytes=candidate["allocated_bytes"],
        volume_id=candidate["volume_id"], file_id=candidate["file_id"], hardlinks=candidate["hardlinks"],
        authorization_state="verified_prior_scope", restore_available=recovery,
        observed_at=receipt.get("verified_at") or receipt.get("staged_at"), evidence=path.relative_to(workspace).as_posix(),
        observed_volume_delta_bytes=receipt.get("observed_volume_delta_bytes") if state == "recycled" else None,
    )


def retirement_objects(workspace, projects):
    for directory, method in RECEIPTS.items():
        root = workspace / "_exchange/codex/cleanup" / directory
        for path in sorted(root.glob("*/receipt.json")):
            if not HEX.fullmatch(path.parent.name):
                continue
            try:
                receipt, scope = checked_receipt(workspace, path, method)
                candidates = scope.get("candidates") or [scope["candidate"]]
                retained = scope.get("retained_originals") or [scope["keeper"]]
                keepers = {entry["file"]: entry for entry in retained}
                identity = scope["basis"]["project_id"]
                registered = projects.get(identity, {})
                for index, candidate in enumerate(candidates):
                    try:
                        yield retirement_object(workspace, path, method, receipt, scope, index, candidate,
                                                keepers[candidate["file"]], registered)
                    except PROOF_ERRORS:
                        yield object_row("redundant_copies", registered.get("title") or candidate.get("file", "副本"),
                                         "reconcile", "本次位置、保留件或物理身份待核对。",
                                         project_id=identity, evidence=path.relative_to(workspace).as_posix())
            except PROOF_ERRORS:
                yield object_row("redundant_copies", "待核对的副本记录", "reconcile", "已登记退场范围，但实物或授权待复核。",
                                 evidence=path.relative_to(workspace).as_posix())


def historic_reading_copies(workspace, projects, known):
    for identity, project in projects.items():
        cleanup = project.get("cleanup") or {}
        if cleanup.get("scope") != "one_reading_vault_copy":
            continue
        candidate = cleanup.get("candidate") or {}
        try:
            path = exact_path(workspace, candidate.get("path"), "file", allow_missing=True)
            if path.as_posix() in known:
                continue
        except PROOF_ERRORS:
            continue
        removed = (cleanup.get("state") == "removed" and cleanup.get("physical_state") == "removed_verified"
                   and cleanup.get("post_cleanup_reader_state") == "verified" and not exists(workspace, path))
        reason = ("旧副本有退场及同版阅读回证。"
                  if removed else "该阅读副本已有历史定位，须核本次的保留件、依赖和授权。")
        yield object_row("redundant_copies", project.get("title") or path.name,
                         "recycled" if removed else "needs_evidence", reason,
                         project_id=identity, object=path.as_posix(), logical_bytes=candidate.get("bytes"),
                         authorization_state="verified_prior_scope" if removed else "unverified",
                         restore_available=False if removed else None)


def cloud_mother_folders(workspace, catalog):
    from grouped_acquisition import bound_group, dsh_backend, group_paths
    from transfer_requests import ranked_task_id

    seen = set()
    for group_id in group_paths(workspace):
        try:
            group, _ = bound_group(workspace, group_id)
            for request, ref in zip(group["requests"], group["request_refs"], strict=True):
                transfer = ranked_task_id(request["record_id"], 1)
                settled = dsh_backend(workspace).settled_native_saved_download(transfer, workspace=workspace)
                if not settled or settled["request_ref"] != ref:
                    continue
                (name, root_id), = settled["targets"].items()
                if settled.get("target_root_ids") != [root_id]:
                    continue
                item = request["items"][0]
                version = item["resource_version_id"]
                location = settled["scope"]["destination"].rstrip("/") + "/" + name
                identity = (version, root_id, location)
                if identity in seen:
                    continue
                seen.add(identity)
                yield object_row(
                    "cloud_roots", (catalog.get(version) or {}).get("title") or name, "needs_evidence",
                    "原转存母项已定位。清理前须由专用 DSH 核对当前账号、同版全母项、保全和当次授权。",
                    resource_version_id=version, object=location,
                    cloud_root_id=root_id,
                    authorization_state="not_approved", evidence=(settled.get("receipt_ref") or {}).get("path"),
                )
        except PROOF_ERRORS:
            continue


def cleanup_objects(workspace, observation, catalog):
    available = observation["sync_state"] in ("live", "partial")
    projects = {row["local_project_id"]: row for row in (observation.get("data") or {}).get("projects", [])} if available else {}
    originals = list(registered_originals(workspace, projects))
    copies = list(retirement_objects(workspace, projects)) if available else []
    copies.extend(historic_reading_copies(workspace, projects, {row["object"] for row in copies}))
    fetched = [row for row in copies if type(row.get("observed_volume_delta_bytes")) is int and row.get("observed_at")]
    most_recent = max(fetched, key=lambda row: row["observed_at"]) if fetched else None
    return {"objects_available": available, "local_volume": current_volume(workspace),
            "object_groups": {"local_originals": originals, "redundant_copies": copies,
                              "cloud_roots": list(cloud_mother_folders(workspace, catalog)) if available else [],
                              "unidentified": [
                                  object_row("unidentified", "NC 版本", "needs_identity", "待确认项目、实际目录和版本，目前保留。"),
                                  object_row("unidentified", "Alink 版本", "needs_identity", "待确认实际项目和当前、历史版本范围。"),
                              ]},
            "actual_local_release_bytes": most_recent["observed_volume_delta_bytes"] if most_recent else None,
            "actual_local_release_observed_at": most_recent["observed_at"] if most_recent else None,
            "actual_cloud_recycle_bytes": None}
