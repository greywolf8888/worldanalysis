"""Read the existing cleanup scopes and observed storage without submitting actions."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import disk_usage
import stat

from workspace_paths import RESULTS, digest, inspect_path, normalize_path, path_bindings, read_object


HEX = re.compile(r"[a-f0-9]{64}\Z")
RECEIPTS = {
    "retirements": "staged_verified_original_copies",
    "native-dedup": "staged_native_exact_custody_link",
}
PROJECT_FOLDER = "staged_verified_project_folder"
PROJECT_FOLDER_RECEIPTS = "_exchange/codex/cleanup/project-folders"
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
    folders = project_folder_receipts(workspace, projects)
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
            path = exact_path(workspace, source or Path(parent) / registration["name"], "directory", allow_missing=True)
            if path != normalize_path(workspace, Path(parent) / registration["name"]):
                raise ValueError("原件位置与登记不符")
            matched = []
            for receipt_path, receipt, scope in folders.get(identity, ()):
                try:
                    matched.append(project_folder_object(workspace, receipt_path, receipt, scope, project,
                                                         manifest, registration, path))
                except PROOF_ERRORS:
                    continue
            if len(matched) == 1:
                yield matched[0]
                continue
            if len(matched) > 1:
                yield object_row("local_originals", title, "reconcile", "该项目有多条清理记录，需先核对实际目录。",
                                 project_id=identity, object=path.as_posix())
                continue
            if not source:
                raise ValueError("原件位置待核对")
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
    key, decision_limit = {
        RECEIPTS["native-dedup"]: ("candidate", 65_536),
        RECEIPTS["retirements"]: ("candidates", 65_536),
        PROJECT_FOLDER: ("folder", 1_000_000),
    }[method]
    decision_data = json.loads(checked_bytes(decision, authorization["sha256"], decision_limit).decode("utf-8-sig"))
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


def project_folder_receipts(workspace, projects):
    receipts = {}
    root = workspace / PROJECT_FOLDER_RECEIPTS
    for path in sorted(root.glob("*/receipt.json")):
        if not HEX.fullmatch(path.parent.name):
            continue
        try:
            receipt, scope = checked_receipt(workspace, path, PROJECT_FOLDER)
            identity = scope["basis"]["project_id"]
            if identity in projects:
                receipts.setdefault(identity, []).append((path, receipt, scope))
        except PROOF_ERRORS:
            continue
    return receipts


def item_identity(info):
    return str(info.st_dev), str(info.st_ino)


def recorded_identity(item):
    return str(item["volume_id"]), str(item["file_id"])


def scoped_members(entries):
    members = {entry["name"]: entry for entry in entries}
    if len(members) != len(entries) or any(Path(name).anchor or not Path(name).parts or ".." in Path(name).parts
                                          or Path(name).as_posix() != name for name in members):
        raise ValueError("项目目录清单有重复或无效相对位置")
    return members


def member_matches(path, expected):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and item_identity(info) == recorded_identity(expected) and (
        info.st_size, info.st_nlink, info.st_mtime_ns
    ) == (expected["bytes"], expected["hardlinks"], expected["mtime_ns"])


def folder_matches(workspace, root, expected):
    if item_identity(root.lstat()) != recorded_identity(expected):
        return False
    directories = scoped_members(expected["directories"])
    files = scoped_members(expected["files"])
    pending = [root]
    while pending:
        for child in pending.pop().iterdir():
            name = child.relative_to(root).as_posix()
            if name in directories:
                exact_path(workspace, child, "directory")
                if item_identity(child.lstat()) != recorded_identity(directories.pop(name)):
                    return False
                pending.append(child)
            elif name in files:
                exact_path(workspace, child, "file")
                if not member_matches(child, files.pop(name)):
                    return False
            else:
                return False
    return not directories and not files


def shared_video_members(workspace, scope, entry):
    """Read an independently approved custody successor; never relax old execution scopes."""
    path = workspace / '_exchange/codex/cleanup/reader-media-sharing' / scope['scope_sha256'] / 'receipt.json'
    if not path.is_file():
        return {}
    path = exact_path(workspace, path, 'file')
    state = read_object(path, limit=4_000_000)
    shared = state['scope']
    pairs = shared['pairs']
    review_ref = state['independent_review']
    review_path = exact_path(workspace, review_ref['path'], 'file')
    review = json.loads(checked_bytes(review_path, review_ref['sha256'], 2_000_000).decode('utf-8-sig'))
    roles = read_object(workspace / RESULTS / '生产控制/上线状态.json')
    who = review['reviewer']
    original_ref = shared['mother_receipt']
    original = exact_path(workspace, original_ref['path'], 'file')
    checked_bytes(original, original_ref['sha256'], 8_000_000)
    if (state['state'] != 'verified' or state['pending'] is not None
            or state['removed'] != list(range(len(pairs))) or not pairs
            or shared['method'] != 'same_project_exact_reader_video_allocation'
            or shared['editable_companions_included'] is not False
            or shared['mother_scope_sha256'] != scope['scope_sha256'] or shared['basis'] != scope['basis']
            or digest({k: v for k, v in shared.items() if k != 'scope_sha256'}) != shared['scope_sha256']
            or original != workspace / PROJECT_FOLDER_RECEIPTS / scope['scope_sha256'] / 'receipt.json'
            or review['kind'] != 'exact_reader_video_allocation_review' or review['decision'] != '通过'
            or who['role'] != '测试agent' or who['thread_id'] != roles['test_thread']
            or not datetime.fromisoformat(who['reviewed_at']).tzinfo
            or shared['scope_sha256'] not in review['approved_scope_sha256']
            or not isinstance(state['authorization_reference'], str) or not state['authorization_reference'].strip()):
        raise ValueError('正式原片共用缺少同版独验和释放回读')
    checked_folder_reader(workspace, state['reader_after_release'], entry, scope['basis']['current_body_sha256'])
    frozen = scoped_members(scope['retained'])
    result = {}
    for index, pair in enumerate(pairs):
        name = pair['name']
        keeper, candidate = pair['keeper'], pair['candidate']
        old = frozen[name]
        linked = {**keeper, 'hardlinks': keeper['hardlinks'] + 1}
        canonical = exact_path(workspace, keeper['path'], 'file')
        reader = exact_path(workspace, candidate['path'], 'file')
        if (name in result or Path(name).suffix.casefold() != '.mp4'
                or canonical != normalize_path(workspace, Path(scope['retained_root']) / name)
                or reader != normalize_path(workspace, entry.parent.parent / '原始资料' / name)
                or any(keeper[k] != old[k] for k in ('volume_id', 'file_id', 'bytes', 'hardlinks', 'mtime_ns', 'sha256'))
                or candidate['sha256'] != old['sha256'] or candidate['hardlinks'] != 1
                or candidate['bytes'] != old['bytes'] or candidate['volume_id'] != old['volume_id']
                or candidate['file_id'] == old['file_id']
                or scope['reader_assets'].get('原始资料/' + name) != old['sha256']
                or not member_matches(canonical, linked) or not member_matches(reader, linked)
                or (path.parent / f'{index}.mp4').exists()):
            raise ValueError('正式原片共用的路径或物理身份已变化')
        result[name] = linked
    return result


def checked_folder_reader(workspace, reference, entry, current, *, candidate_entry=False):
    path = exact_path(workspace, reference["path"], "file")
    report = json.loads(checked_bytes(path, reference["sha256"], 1_000_000).decode("utf-8-sig"))
    views = report["checks"]
    expected_file = entry.relative_to(entry.parents[2]).as_posix()
    allowed_files = {expected_file}
    if candidate_entry:
        allowed_files.add(Path(expected_file).with_name("00 开始学习.md").as_posix())
    if (len(views) != 1 or views[0]["file"] not in allowed_files or views[0]["document_sha256"] != current
            or views[0]["mode"] != "preview" or views[0]["reopened"] is not True
            or views[0]["reachedBottom"] is not True or views[0]["missingRawLinks"]):
        raise ValueError("整套目录缺少同版阅读结果")


def project_folder_object(workspace, receipt_path, receipt, scope, project, batch, registration, origin):
    basis, folder = scope["basis"], scope["folder"]
    package = exact_path(workspace, basis["package"], "directory")
    book = project["textbook"]
    entry = exact_path(workspace, book["entry"], "file")
    vault = exact_path(workspace, basis["vault"], "directory")
    current = basis["current_body_sha256"]
    if (batch != normalize_path(workspace, basis["batch"]) or registration["sequence"] != basis["sequence"]
            or registration["status"] != "已验收" or package != normalize_path(workspace, registration["package"])
            or origin != normalize_path(workspace, basis["origin"]) or origin != normalize_path(workspace, folder["path"])
            or basis["source_sha256"] != registration["source_sha256"] or book.get("relation") != "own"
            or entry != normalize_path(workspace, basis["entry"]) or not entry.is_relative_to(vault)
            or entry.is_relative_to(origin) or book["current_sha256"] != current
            or book["registered_sha256"] != basis["parent_body_sha256"]
            or registration["publication"]["sha256"] != basis["parent_body_sha256"]):
        raise ValueError("整套项目与当前登记或课件版本不一致")
    checked_bytes(entry, current, 12_000_000)
    intake = exact_path(workspace, package / ".course/ledger/intake.json", "file")
    intake_sources = json.loads(checked_bytes(intake, basis["intake_sha256"], 4_000_000).decode("utf-8-sig"))["sources"]
    signed_sources = {item["file"]: item["sha256"] for item in intake_sources}
    checked_folder_reader(workspace, scope["isolation_evidence"], entry, current, candidate_entry=True)
    kept_root = exact_path(workspace, scope["retained_root"], "directory")
    if kept_root != package / "原始资料" or kept_root.is_relative_to(origin):
        raise ValueError("无法确认课程包保全位置独立于下载目录")
    source_files = scoped_members(folder["files"])
    kept_files = scoped_members(scope["retained"])
    registered = registration["metadata"]
    registered_sizes = {item["file"]: item["bytes"] for item in registered}
    if (not source_files or source_files.keys() != kept_files.keys() or len(registered_sizes) != len(registered)
            or len(signed_sources) != len(intake_sources)
            or {name: item["bytes"] for name, item in source_files.items()} != registered_sizes
            or {name: item["sha256"] for name, item in source_files.items()} != signed_sources):
        raise ValueError("原件与保留件清单不一致")
    shared = (shared_video_members(workspace, scope, entry)
              if any(not member_matches(exact_path(workspace, kept_root / name, 'file'), kept)
                     for name, kept in kept_files.items()) else {})
    for name, kept in kept_files.items():
        if (kept["sha256"] != source_files[name]["sha256"]
                or not member_matches(exact_path(workspace, kept_root / name, "file"), shared.get(name, kept))):
            raise ValueError("项目保留件已有变化")
    original_present = inspect_path(origin, "directory")[0] == "observed"
    staged = exact_path(workspace, receipt_path.parent / "original", "directory", allow_missing=True)
    staged_present = inspect_path(staged, "directory")[0] == "observed"
    state, reason, recoverable = "reconcile", "整套下载目录的处理结果需核对。", None
    if receipt["state"] == "staged" and not original_present and staged_present and folder_matches(workspace, staged, folder):
        state, reason, recoverable = "staged", "整套下载目录已暂存，可以按记录恢复。", True
    elif receipt["state"] == "restored" and original_present and not staged_present and folder_matches(workspace, origin, folder):
        state, reason = "retain", "整套下载目录已恢复到原位置。"
    elif receipt["state"] == "verified" and not original_present and not staged_present:
        checked_folder_reader(workspace, receipt["post_cleanup_reader"], entry, current)
        state, reason, recoverable = "recycled", "整套下载目录已清理，正式课件已重新打开。", False
    allocation = [item.get("allocated_bytes") for item in source_files.values() if item["hardlinks"] == 1]
    return object_row(
        "local_originals", project.get("title") or origin.name, state, reason,
        project_id=basis["project_id"], resource_version_id=(registration.get("v4_order") or {}).get("resource_version_id"),
        object=origin.as_posix(), retained=[entry.as_posix(), kept_root.as_posix()],
        file_count=len(source_files), logical_bytes=sum(item["bytes"] for item in source_files.values()),
        allocated_bytes=sum(allocation) if all(type(value) is int for value in allocation) else None,
        authorization_state="verified_prior_scope", restore_available=recoverable,
        observed_at=receipt.get("verified_at") or receipt.get("staged_at"), evidence=receipt_path.relative_to(workspace).as_posix(),
        observed_volume_delta_bytes=receipt.get("observed_volume_delta_bytes") if state == "recycled" else None,
    )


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


def maintenance_status(workspace):
    try:
        status_file = exact_path(workspace, '.runtime/v4-storage-audit/space-state.json', 'file')
        if status_file.stat().st_size <= 65536:
            candidate = read_object(status_file)
            if candidate.get('schema_version') == 1 and candidate.get('record_type') == 'workspace_storage_status':
                return candidate
    except PROOF_ERRORS:
        pass
    return None


def cleanup_objects(workspace, observation, catalog):
    available = observation["sync_state"] in ("live", "partial")
    projects = {row["local_project_id"]: row for row in (observation.get("data") or {}).get("projects", [])} if available else {}
    originals = list(registered_originals(workspace, projects))
    copies = list(retirement_objects(workspace, projects)) if available else []
    copies.extend(historic_reading_copies(workspace, projects, {row["object"] for row in copies}))
    fetched = [row for row in [*originals, *copies]
               if type(row.get("observed_volume_delta_bytes")) is int and row.get("observed_at")]
    most_recent = max(fetched, key=lambda row: row["observed_at"]) if fetched else None
    volume = current_volume(workspace)
    maintenance = maintenance_status(workspace)
    cloud = (maintenance or {}).get('current_cloud')
    return {"objects_available": available, "local_volume": volume, "maintenance": maintenance,
            "object_groups": {"local_originals": originals, "redundant_copies": copies,
                              "cloud_roots": list(cloud_mother_folders(workspace, catalog)) if available and not cloud else [],
                              "unidentified": []},
            "actual_local_release_bytes": most_recent["observed_volume_delta_bytes"] if most_recent else None,
            "actual_local_release_observed_at": most_recent["observed_at"] if most_recent else None,
            "actual_cloud_recycle_bytes": None}
