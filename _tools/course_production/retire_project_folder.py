"""Verify, isolate and retire the entire registered download folder of a course."""

from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import stat

from batch import COMPLETE
from independent_facts import configured_reviewer
from library_quality import registered_batches
from preservation import (companion_proofs, links, reader_link_count, run_isolated_reader, signed_parent,
                          utc_now, workspace_path)
from preservation_delivery import (check_formal_assets, digest_json, path_absent,
                                   remove_exact_windows_file, require_cleanup_coverage,
                                   single_data_stream)
from project import file_lock, local_child, put, read, sha
from storage_inventory import exact_digest, open_facts


METHOD = "staged_verified_project_folder"
RECEIPTS = "_exchange/codex/cleanup/project-folders"


def directory_identity(path):
    facts = path.lstat()
    if (not stat.S_ISDIR(facts.st_mode)
            or getattr(facts, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"目录是链接、挂载点或非普通目录 {path}")
    return {"volume_id": str(facts.st_dev), "file_id": str(facts.st_ino)}


def raise_walk_error(error):
    raise error


def inventory(root):
    identity = directory_identity(root)
    directories, files = [], []
    for folder, subdirs, names in root.walk(on_error=raise_walk_error, follow_symlinks=False):
        for name in sorted(subdirs):
            path = folder / name
            directories.append({"name": path.relative_to(root).as_posix(), **directory_identity(path)})
        for name in sorted(names):
            path = folder / name
            if getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"项目目录含未受支持的链接文件 {path}")
            single_data_stream(path)
            facts = open_facts(path)
            files.append({"name": path.relative_to(root).as_posix(), **facts,
                          "sha256": exact_digest({**facts, "path": str(path)})})
    return {**identity, "directories": sorted(directories, key=lambda row: row["name"]),
            "files": sorted(files, key=lambda row: row["name"])}


def course_basis(workspace, batch_file, sequence):
    from retire_originals import basis

    batch_file = workspace_path(workspace, batch_file)
    queues = [(queue, source, vault) for _, path, queue, source, vault in registered_batches(workspace)
              if path == batch_file]
    if len(queues) != 1:
        raise ValueError("必须使用唯一的正式批次")
    queue, source, vault = queues[0]
    rows = [row for row in queue["projects"] if row["sequence"] == sequence]
    if len(rows) != 1 or rows[0]["status"] != COMPLETE:
        raise ValueError("整个项目需完成独立验收，正在处理或有缺件的项目继续保留")
    row = rows[0]
    package = workspace_path(workspace, row["package"])
    origin = workspace_path(workspace, read(local_child(package, ".course/project.json"))["origin"])
    retained = local_child(package, "原始资料")
    publication = row["publication"]
    entry = workspace_path(workspace, publication["entry"])
    if (origin != local_child(source, row["name"]) or not entry.is_relative_to(vault)
            or origin.is_relative_to(package) or package.is_relative_to(origin)
            or origin.is_relative_to(vault) or vault.is_relative_to(origin)):
        raise ValueError("正式教材、保全目录与下载母目录身份不符或重叠")
    parent = publication["sha256"]
    if require_cleanup_coverage(package, parent) != "完整验收":
        raise ValueError("整套原件仅限具名完整验收的同版项目")
    intake = local_child(package, ".course/ledger/intake.json")
    intake_rows = read(intake)["sources"]
    source_files = {part["file"]: part["sha256"] for part in intake_rows}
    metadata = row["metadata"]
    if (len(source_files) != len(intake_rows) or len(metadata) != len(source_files)
            or {part["file"]: part["bytes"] for part in metadata} != {
                part["file"]: part["bytes"] for part in intake_rows}):
        raise ValueError("正式批次与签收实收清单的文件范围不一致")
    current = sha(entry)
    note = entry.relative_to(entry.parent.parent).as_posix()
    if current == parent:
        observed, body, record, _ = signed_parent(package, workspace, configured_reviewer())
        if observed != entry:
            raise ValueError("课程包的具名签收入口与正式批次入口不一致")
        outputs = record["outputs"]
        references = links(entry.parent.parent, entry, body)
        assets = {name: (source_files[name.removeprefix("原始资料/")] if name.startswith("原始资料/")
                         else outputs[name]) for name in references}
        companions = record["review"]["snapshot"].get("companions", {})
        assets.update(companions)
        reader_manifest = {"note": note, "retained": {name: {"sha256": digest,
                           "role": "companion" if name in companions else references[name]}
                           for name, digest in assets.items()}}
        figures = {Path(name).name for name, role in references.items() if role == "figure"}
        number_of_links = sum(role == "attachment" for role in references.values())
    else:
        _, reader_manifest, _, _, _ = basis(workspace, {"batch": str(batch_file), "sequence": sequence})
        check_formal_assets(entry, reader_manifest, entry)
        assets = {name: spec["sha256"] for name, spec in reader_manifest["retained"].items() if name != note}
        figures = {Path(name).name for name, spec in reader_manifest["retained"].items() if spec["role"] == "figure"}
        number_of_links = reader_link_count(reader_manifest)
    for name, digest in assets.items():
        if sha(local_child(entry.parent.parent, name)) != digest:
            raise ValueError(f"正式课件依赖已经变化 {name}")
    identity = {"batch": str(batch_file), "sequence": sequence, "project_id": row["id"],
                "package": str(package), "entry": str(entry), "vault": str(vault), "origin": str(origin),
                "parent_body_sha256": parent, "current_body_sha256": current, "source_sha256": row["source_sha256"],
                "intake_sha256": sha(intake)}
    return identity, retained, source_files, assets, (reader_manifest, figures, number_of_links)


def check_readback(path, identity, spec):
    manifest, figures, count = spec
    result = read(path)
    if len(result["checks"]) != 1:
        raise ValueError("重开回执没有唯一教材")
    view = result["checks"][0]
    actual_figures = {item["name"] for item in view["images"] if item.get("fit") is True}
    if (view["document_sha256"] != identity["current_body_sha256"] or not view["reopened"]
            or not view["reachedBottom"] or view["mode"] != "preview" or view["missingRawLinks"]
            or view["horizontalOverflow"] or view["rawLinks"] != count or actual_figures != figures
            or result.get("companions", {}) != companion_proofs(manifest)):
        raise ValueError("隔离 Obsidian 阅读未核实当前同版及全部图文依赖")
    return {"path": str(path), "sha256": sha(path)}


def verify_references(workspace, folder):
    from retire_originals import scan_references

    root = Path(folder["path"])
    paths = [root, *(root / row["name"] for row in [*folder["files"], *folder["directories"]])]
    for _, _, _, _, vault in registered_batches(workspace):
        scan_references(vault, paths)


def plan(workspace, selection):
    identity, retained, signed, assets, spec = course_basis(workspace, selection["batch"], selection["sequence"])
    proof = workspace_path(workspace, selection["isolated_reader"])
    if proof.is_relative_to(Path(identity["origin"])):
        raise ValueError("隔离回执仍在拟清理目录中")
    observed = check_readback(proof, identity, spec)
    origin = Path(identity["origin"])
    folder = {"path": str(origin), **inventory(origin)}
    keep = inventory(retained)
    kept = {row["name"]: row for row in keep["files"]}
    if ({row["name"]: row["sha256"] for row in folder["files"]} != signed
            or {name: row["sha256"] for name, row in kept.items()} != signed
            or {row["name"] for row in folder["directories"]} != {row["name"] for row in keep["directories"]}
            or not signed or any(row["bytes"] != kept[row["name"]]["bytes"] or
                (row["volume_id"], row["file_id"]) == (kept[row["name"]]["volume_id"], kept[row["name"]]["file_id"])
                for row in folder["files"])):
        raise ValueError("下载母目录和正式保全件未逐件对应，整套继续保留")
    verify_references(workspace, folder)
    scope = {"record_type": "course_local_cleanup_scope", "method": METHOD, "basis": identity, "folder": folder,
             "retained_root": str(retained), "retained": keep["files"], "reader_assets": assets,
             "isolation_evidence": observed}
    files = folder["files"]
    return {"scope": {**scope, "scope_sha256": digest_json(scope)}, "read_only": True,
            "file_count": len(files), "directory_count": len(folder["directories"]),
            "logical_bytes": sum(row["bytes"] for row in files),
            "estimated_allocated_bytes": sum(row["allocated_bytes"] or 0 for row in files if row["hardlinks"] == 1),
            "unknown_allocations": sum(row["allocated_bytes"] is None for row in files)}


def authorize(workspace, decision, scope):
    if decision is None:
        raise ValueError("需要当次整个项目目录的用户确认")
    path = workspace_path(workspace, decision)
    if path.parent != local_child(workspace, "_exchange/control/decisions") or path.suffix != ".json":
        raise ValueError("需要当次整个项目目录的用户授权文件")
    before = sha(path)
    record = read(path)
    expected = {"schema_version": 1, "record_type": "course_local_cleanup_authorization", "actor": "user",
                "decision": "approve", "method": METHOD, "folder": scope["folder"],
                "scope_sha256": scope["scope_sha256"]}
    event = record.get("human_message_ref")
    if (any(record.get(key) != value for key, value in expected.items()) or not isinstance(event, str)
            or not event.strip() or sha(path) != before):
        raise ValueError("此次授权没有绑定整个母目录及其逐件范围")
    return {"path": str(path), "sha256": before, "human_message_ref": event}


def expected_tree(folder, *, removed=()):
    return {key: (value if key != "files" else [row for row in value if row["name"] not in removed])
            for key, value in folder.items() if key != "path"}


def verify_kept(scope):
    if inventory(Path(scope["retained_root"]))["files"] != scope["retained"]:
        raise ValueError("正式保全范围已变化，先核对材料")


def native_read(entry, spec, identity, output, executable):
    if not output.exists():
        run_isolated_reader(entry.parent.parent, spec[0], output, executable)
    return check_readback(output, identity, spec)


def operate(workspace, scope, action, decision=None, executable=None):
    digest = scope["scope_sha256"]
    if scope["method"] != METHOD or digest != digest_json({k: v for k, v in scope.items() if k != "scope_sha256"}):
        raise ValueError("整套目录清理范围摘要不符")
    identity = scope["basis"]
    batch, package, vault, entry, original = (workspace_path(workspace, identity[k]) for k in
                                              ("batch", "package", "vault", "entry", "origin"))
    folder = scope["folder"]
    if workspace_path(workspace, folder["path"]) != original:
        raise ValueError("母目录与原始登记不符")
    directory = local_child(workspace, f"{RECEIPTS}/{digest}")
    receipt_path = directory / "receipt.json"
    staged = local_child(directory, "original")
    if action == "status":
        return {"read_only": True, "original_present": not path_absent(original),
                "staged_present": not path_absent(staged), "receipt": read(receipt_path) if receipt_path.is_file() else None}
    author = authorize(workspace, decision, scope) if action in ("stage", "finalize") else None
    if action in ("restore", "handoff", "finalize") and not receipt_path.is_file():
        raise ValueError("该项目尚无整套暂存记录")
    directory.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        for lock in (batch.with_suffix(batch.suffix + ".lock"), local_child(package, ".course/lock"),
                     local_child(vault, ".obsidian/worldanalysis-install.lock"), directory / "lock"):
            locks.enter_context(file_lock(lock, blocking=True))
        current = read(receipt_path) if receipt_path.is_file() else None
        if current and (current["scope"] != scope or author and current["authorization"] != author):
            raise ValueError("此目录已有不同范围或授权的记录")
        if action == "restore":
            if not current or current["state"] not in ("staging", "staged", "restored"):
                raise ValueError("目录未完整暂存或原位置已被占用，保留现场")
            if path_absent(original) and not path_absent(staged):
                if inventory(staged) != expected_tree(folder):
                    raise ValueError("暂存目录已经变化，保留现场")
                os.rename(staged, original)
            if inventory(original) != expected_tree(folder) or not path_absent(staged):
                raise ValueError("恢复后的目录需要对账")
            current.update(state="restored", restored_at=utc_now())
            put(receipt_path, current)
            return current
        actual, retained, _, assets, spec = course_basis(workspace, batch, identity["sequence"])
        if actual != identity or str(retained) != scope["retained_root"] or assets != scope["reader_assets"]:
            raise ValueError("已经验收的教材或来源版本发生变化，须重新核对范围")
        verify_kept(scope)
        verify_references(workspace, folder)
        if action == "handoff":
            if (not current or current["state"] != "verified" or not path_absent(original) or not path_absent(staged)
                    or check_readback(local_child(directory, "reader-after-removal.json"), identity, spec)
                    != current["post_cleanup_reader"]):
                raise ValueError("缺少该整套本地原件的实际退场和读回")
            return {"schema_version": 1, "record_type": "course_local_retirement_verified", "execution_allowed": False,
                    "local_project_id": identity["project_id"], "scope_sha256": digest,
                    "local_retirement_receipt": {"path": str(receipt_path), "sha256": sha(receipt_path)},
                    "current_body_sha256": identity["current_body_sha256"], "next": "专用 DSH 独立核对网盘母目录"}
        if action == "stage":
            if not current or current["state"] == "restored":
                isolated = scope["isolation_evidence"]["path"]
                if plan(workspace, {"batch": str(batch), "sequence": identity["sequence"], "isolated_reader": isolated})["scope"] != scope:
                    raise ValueError("本地母目录在确认后已变化")
                if directory.stat().st_dev != original.stat().st_dev or not path_absent(staged):
                    raise ValueError("暂存必须是同卷空位置")
                current = {"state": "staging", "scope": scope, "authorization": author,
                           "removed_files": [], "volume_free_before_bytes": shutil.disk_usage(workspace).free}
                put(receipt_path, current)
            if current["state"] == "staging" and path_absent(staged) and inventory(original) == expected_tree(folder):
                if sha(Path(author["path"])) != author["sha256"]:
                    raise ValueError("暂存前授权已变化")
                os.rename(original, staged)
            if (current["state"] not in ("staged", "staging") or not path_absent(original)
                    or inventory(staged) != expected_tree(folder)):
                raise ValueError("暂存位置或范围需要对账，先保留实物")
            current.update(state="staged", staged_at=utc_now())
        elif action == "finalize":
            if not current or not path_absent(original) or current.get("pending_removal") is not None:
                raise ValueError("缺少确切暂存或有未核实的移除结果")
            if current["state"] == "verified" and path_absent(staged):
                return current
            if current["state"] in ("staged", "removing"):
                done = current["removed_files"]
                if inventory(staged) != expected_tree(folder, removed=done):
                    raise ValueError("暂存目录在清理前已变化")
                current["detached_reader"] = native_read(entry, spec, identity, directory / "reader-while-detached.json", executable)
                kept = {row["name"]: row for row in scope["retained"]}
                for row in (item for item in folder["files"] if item["name"] not in done):
                    if sha(Path(author["path"])) != author["sha256"] or not path_absent(original):
                        raise ValueError("移除前授权或原目录状态已变化")
                    keep = kept[row["name"]]
                    keep_path = local_child(Path(scope["retained_root"]), row["name"])
                    if exact_digest({**keep, "path": str(keep_path)}) != row["sha256"]:
                        raise ValueError(f"对应正式保留件已经变化 {row['name']}")
                    path = local_child(staged, row["name"])
                    single_data_stream(path)
                    current.update(state="removing", pending_removal=row["name"])
                    put(receipt_path, current)
                    remove_exact_windows_file({**row, "path": str(path)})
                    if not path_absent(path):
                        raise ValueError("移除未读回，停止重复提交")
                    done.append(row["name"])
                    current["pending_removal"] = None
                    put(receipt_path, current)
                current["state"] = "files_removed"
                put(receipt_path, current)
            if current["state"] == "files_removed":
                for row in sorted(folder["directories"], key=lambda row: row["name"].count("/"), reverse=True):
                    path = local_child(staged, row["name"])
                    if not path_absent(path):
                        if directory_identity(path) != {key: row[key] for key in ("volume_id", "file_id")}:
                            raise ValueError("暂存子目录的身份已变化")
                        path.rmdir()
                if not path_absent(staged):
                    if directory_identity(staged) != {key: folder[key] for key in ("volume_id", "file_id")}:
                        raise ValueError("暂存母目录的身份已变化")
                    staged.rmdir()
                current["state"] = "removed"
                put(receipt_path, current)
            if current["state"] != "removed" or not path_absent(staged):
                raise ValueError("暂存母目录尚未核实移除")
            current["post_cleanup_reader"] = native_read(entry, spec, identity, directory / "reader-after-removal.json", executable)
            verify_kept(scope)
            if not path_absent(original) or not path_absent(staged):
                raise ValueError("最终目录状态已变化，停止网盘交接")
            current.update(state="verified", verified_at=utc_now(),
                           observed_volume_delta_bytes=shutil.disk_usage(workspace).free - current["volume_free_before_bytes"])
        else:
            raise ValueError("不支持的整目录操作")
        put(receipt_path, current)
        return current
