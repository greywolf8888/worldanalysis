"""Relocate one already signed teaching entry within its existing local Obsidian library."""

from argparse import ArgumentParser
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
from os.path import relpath
from pathlib import Path
from runpy import run_path
import sys
from urllib.parse import quote

from course import verify_reader
from independent_facts import configured_reviewer
from library_quality import REGISTRY, WORKSPACE, registered_batches
from project import CourseProject, copy_file, file_lock, inventory_files, local_child, named_entry, put, read, sha, write
from vault_catalog import COURSE_REDIRECT, refresh_catalog
from vault_dates import ACCEPTED_BATCH_STATES, DATE_INDEX, load_dates, same_edition
from vault_delivery import DELIVERY, RENDER_DIR, course_folder_parts, delivery, destination, obsidian_uri, verify_installed


TRANSACTION = "entry-relocation.json"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def business_categories(workspace):
    directory = local_child(workspace, "_ingest/wangzjk-to-pan/v4-review")
    source = local_child(directory, "catalog_topics.py")
    sys.path.insert(0, str(directory))
    try:
        return run_path(str(source))["BUSINESS_CATEGORIES"]
    finally:
        sys.path.pop(0)


def category_name(workspace, category):
    categories = business_categories(workspace)
    if category not in categories:
        raise ValueError("请选择项目已登记的业务大类")
    return categories[category]


def owned_scope(workspace, project, batch, vault, trial_root):
    if trial_root is not None:
        trial = trial_root.resolve(strict=True)
        evidence_root = local_child(workspace, "_qa")
        if (trial == evidence_root or not trial.is_relative_to(evidence_root)
                or any(not path.is_relative_to(trial) for path in (project.folder, batch, vault))):
            raise ValueError("迁移演练只可改写隔离验收目录下的课程包、批次和阅读库")
        return
    if not project.folder.is_relative_to(local_child(workspace, "整理结果")) or not any(
            batch == manifest and vault == registered_vault
            for _, manifest, _, _, registered_vault in registered_batches(workspace)):
        raise ValueError("正式迁移须使用登记的课程包、批次与同一阅读库")


def selected_row(queue, sequence, project):
    matches = [row for row in queue["projects"] if row["sequence"] == sequence and row.get("package") == str(project.folder)]
    if len(matches) != 1 or matches[0]["status"] not in ACCEPTED_BATCH_STATES or matches[0].get("same_source_primary"):
        raise ValueError("迁移对象须是已经同版签收的唯一课程批次记录")
    return matches[0]


def preview(workspace, project, batch, sequence, category, *, trial_root=None):
    batch = batch.resolve(strict=True)
    queue = read(batch)
    vault = Path(queue["vault"]).resolve(strict=True)
    owned_scope(workspace, project, batch, vault, trial_root)
    row = selected_row(queue, sequence, project)
    state = delivery(project)
    if not state or len(course_folder_parts(state["folder"])) != 1:
        raise ValueError("请选择尚在原入口的正式归档项目")
    folder = f"{category_name(workspace, category)}/{state['folder']}"
    _, target = destination(vault, folder)
    entry = named_entry(target)
    if (target.exists() or any((other.get("course_folder") or "").casefold() == folder.casefold()
                               for other in queue["projects"])):
        raise ValueError("拟用分类目录已有其他绑定，需先核对版本")
    result = same_edition(project.folder, vault)
    if (not result or result.get("preservation") or row["course_folder"] != state["folder"]
            or row["publication"]["entry"] != state["entry"] or row["publication"]["sha256"] != result["sha256"]):
        raise ValueError("迁移前须核实当前教材、批次和同版阅读回执")
    old = verify_installed(project, result["publication"], state)
    edition = result["sha256"]
    dates = load_dates(vault)["entries"]
    old_relative, new_relative = [path.relative_to(vault).as_posix() for path in (old, entry)]
    if new_relative in dates:
        raise ValueError("拟用入口已有历史日期记录，需先核对路径版本")
    render = local_child(project.work, f"{RENDER_DIR}/{edition}.json")
    if not render.is_file() or sha(render) != state["observation"].get("render_sha256"):
        raise ValueError("需要可回退的旧版 Obsidian 阅读回执")
    identity = {
        "schema": 1, "kind": "course_entry_relocation", "trial_only": trial_root is not None,
        "batch": str(batch), "package": str(project.folder), "sequence": sequence, "project_id": row["id"],
        "source_sha256": row["source_sha256"], "body_sha256": edition, "intake_sha256": result["intake_sha256"],
        "publication_sha256": sha(result["publication_path"]), "asset_fingerprint": fingerprint(inventory_files(old.parent.parent)),
        "category": category, "vault": str(vault), "original_entry": old_relative, "target_entry": new_relative,
        "original_delivery": state, "original_row": row, "original_dates": dates.get(old_relative),
        "target_folder": folder, "previous_render_sha256": sha(render),
    }
    return {**identity, "plan_sha256": fingerprint(identity)}


def verify_approval(plan, approval_path):
    tester = configured_reviewer()
    if not tester or approval_path is None:
        raise ValueError("正式迁移需要指定独立测试 Agent 的实际复核回执")
    raw = approval_path.read_bytes()
    approval = json.loads(raw.decode("utf-8-sig"))
    if (approval.get("plan_sha256") != plan["plan_sha256"] or approval.get("project_id") != plan["project_id"]
            or approval.get("body_sha256") != plan["body_sha256"] or approval.get("decision") != "通过"
            or approval.get("reviewer_role") != "测试agent" or approval.get("reviewer_thread_id") != tester
            or datetime.fromisoformat(approval["reviewed_at"]).utcoffset() is None
            or not isinstance(approval.get("finding"), str) or not approval["finding"].strip()
            or approval.get("same_version_contents_and_links_read") is not True):
        raise ValueError("独立复核回执与本次具体迁移、教材版次或审核身份不一致")
    return sha256(raw).hexdigest()


def paths(plan):
    vault = Path(plan["vault"])
    return vault, local_child(vault, plan["original_entry"]), local_child(vault, plan["target_entry"])


def redirect_text(old, new):
    target = quote(Path(relpath(new, old.parent)).as_posix(), safe="/")
    return f"{COURSE_REDIRECT}\n# {old.stem}\n\n[打开教材]({target})\n"


def transaction_files(project, plan):
    render = local_child(project.work, f"{RENDER_DIR}/{plan['body_sha256']}.json")
    backup = local_child(project.ledger, f"entry-relocations/{plan['plan_sha256']}/previous-reader.json")
    return render, backup


def update_dates(vault, plan, *, revert=False, observed=None):
    index = local_child(vault, DATE_INDEX)
    lock = local_child(vault, ".obsidian/worldanalysis-catalog.lock")
    with file_lock(lock, blocking=True):
        dates = load_dates(vault)
        if revert:
            if dates["entries"].get(plan["target_entry"]) != observed:
                raise ValueError("回退期间归档入口的日期记录变化")
            if dates["entries"].pop(plan["target_entry"], None) is None:
                return
        elif plan["original_dates"]:
            if plan["target_entry"] in dates["entries"]:
                raise ValueError("复核期间归档入口的日期记录变化")
            dates["entries"][plan["target_entry"]] = plan["original_dates"]
        else:
            return
        put(index, dates)


def registry_guard(workspace, queue, *, trial):
    index = queue.get("dispatch_registry")
    if trial:
        return nullcontext()
    path = Path(index) if index else None
    if path != local_child(workspace, REGISTRY):
        raise ValueError("迁移批次未指向正式索引")
    return file_lock(path.with_suffix(path.suffix + ".lock"))


def apply(workspace, project, batch, plan, *, executable=None, approval=None, trial_root=None):
    batch = batch.resolve(strict=True)
    queue = read(batch)
    owned_scope(workspace, project, batch, Path(queue["vault"]).resolve(strict=True), trial_root)
    with registry_guard(workspace, queue, trial=trial_root is not None), file_lock(batch.with_suffix(batch.suffix + ".lock")), project.locked():
        actual = preview(workspace, project, batch, plan["sequence"], plan["category"], trial_root=trial_root)
        if plan != actual:
            raise ValueError("预检后项目、文件或路径已变化，请重新核对")
        signature = None
        if trial_root is None:
            from batch_workers import require_worker_publication

            require_worker_publication(project.folder, "verify-reader", vault=Path(plan["vault"]),
                                       folder=plan["original_delivery"]["folder"])
            if approval is not None:
                approval = approval.resolve(strict=True)
                if not approval.is_relative_to(workspace):
                    raise ValueError("独立复核回执须保存在项目目录")
            signature = verify_approval(plan, approval)
        record_path = local_child(project.ledger, TRANSACTION)
        if record_path.is_file() and read(record_path)["state"] != "restored":
            raise ValueError("此课程已有未关闭的入口迁移记录")
        render, backup = transaction_files(project, plan)
        copy_file(render, backup, plan["previous_render_sha256"])
        record = {"plan": plan, "state": "started", "approval_sha256": signature, "started_at": utc_now()}
        put(record_path, record)
        try:
            vault, old, new = paths(plan)
            old_dir, new_dir = old.parent.parent, new.parent.parent
            new_dir.parent.mkdir(exist_ok=True)
            if old_dir.stat().st_dev != new_dir.parent.stat().st_dev:
                raise ValueError("此迁移仅支持同一卷的阅读库")
            old_dir.rename(new_dir)
            write(old, redirect_text(old, new))
            state = {**plan["original_delivery"], "entry": str(new), "folder": plan["target_folder"],
                     "uri": obsidian_uri(new), "installed_at": utc_now(), "observation": None}
            put(project.ledger / DELIVERY, state)
            publication = read(local_child(project.ledger, f"publications/{plan['body_sha256']}.json"))
            verify_reader(project, publication, executable, refresh=False)
            queue = read(batch)
            row = selected_row(queue, plan["sequence"], project)
            if row != plan["original_row"]:
                raise ValueError("读回期间正式批次发生变化")
            row["course_folder"] = plan["target_folder"]
            row["publication"] = {**row["publication"], "entry": str(new), "uri": obsidian_uri(new)}
            update_dates(vault, plan)
            put(batch, queue)
            refresh_catalog(vault, packages=(project.folder,), manifests=(batch,))
            record["state"] = "trial_completed" if trial_root is not None else "completed"
            record["new_reader_sha256"] = sha(render)
            record["new_date_binding"] = load_dates(vault)["entries"].get(plan["target_entry"])
            record["completed_at"] = utc_now()
            put(record_path, record)
            return record
        except BaseException:
            restore_locked(project, batch, record, record_path)
            raise


def restore_locked(project, batch, record, record_path):
    plan = record["plan"]
    vault, old, new = paths(plan)
    original, relocated = old.parent.parent, new.parent.parent
    render, backup = transaction_files(project, plan)
    if not backup.is_file() or sha(backup) != plan["previous_render_sha256"]:
        raise ValueError("原阅读回执备份缺失，暂不能回退")
    queue = read(batch)
    row = selected_row(queue, plan["sequence"], project)
    previous = plan["original_row"]
    expected_moved = {**previous, "course_folder": plan["target_folder"], "publication": {
        **previous["publication"], "entry": str(new), "uri": obsidian_uri(new)}}
    if row not in (previous, expected_moved):
        raise ValueError("批次身份、内容或入口已被其他任务更改，需人工核对回退")
    moved_dates = load_dates(vault)["entries"].get(plan["target_entry"])
    if moved_dates not in (None, plan["original_dates"], record.get("new_date_binding")):
        raise ValueError("归档入口已登记新的日期依据，需先保留后续证据")
    if relocated.exists():
        if fingerprint(inventory_files(relocated)) != plan["asset_fingerprint"]:
            raise ValueError("归档后的教材或附件已改变，须先保留当前内容再处理回退")
        if original.exists():
            if (not original.is_dir() or set(original.iterdir()) - {old.parent}
                    or old.parent.exists() and (not old.parent.is_dir() or set(old.parent.iterdir()) - {old})
                    or old.exists() and (not old.is_file() or old.read_bytes() != redirect_text(old, new).encode())):
                raise ValueError("原入口已出现其他内容，暂不能回退")
            old.unlink(missing_ok=True)
            if old.parent.exists():
                old.parent.rmdir()
            original.rmdir()
        relocated.rename(original)
    if not original.is_dir() or fingerprint(inventory_files(original)) != plan["asset_fingerprint"]:
        raise ValueError("无法回读迁移前的同一教材包")
    copy_file(backup, render, plan["previous_render_sha256"])
    put(render.parent / "当前回执.json", plan["original_delivery"]["observation"])
    put(project.ledger / DELIVERY, plan["original_delivery"])
    row["course_folder"] = previous["course_folder"]
    row["publication"] = previous["publication"]
    put(batch, queue)
    update_dates(vault, plan, revert=True, observed=moved_dates)
    refresh_catalog(vault, packages=(project.folder,), manifests=(batch,))
    record["state"], record["restored_at"] = "restored", utc_now()
    put(record_path, record)
    return record


def restore(workspace, project, batch, *, trial_root=None):
    batch = batch.resolve(strict=True)
    queue = read(batch)
    owned_scope(workspace, project, batch, Path(queue["vault"]).resolve(strict=True), trial_root)
    with registry_guard(workspace, queue, trial=trial_root is not None), file_lock(batch.with_suffix(batch.suffix + ".lock")), project.locked():
        record_path = local_child(project.ledger, TRANSACTION)
        record = read(record_path)
        plan = record["plan"]
        owned_scope(workspace, project, batch, Path(plan["vault"]), trial_root)
        if (plan["batch"] != str(batch) or plan["package"] != str(project.folder)
                or plan["trial_only"] != (trial_root is not None) or record["state"] == "restored"):
            raise ValueError("未找到该范围当前可回退的迁移记录")
        return restore_locked(project, batch, record, record_path)


def add_arguments(parser):
    parser.add_argument("relocation_action", choices=("preview", "apply", "restore"))
    parser.add_argument("project", type=Path)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--sequence", type=int)
    parser.add_argument("--category")
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--obsidian-exe", type=Path)
    parser.add_argument("--trial-root", type=Path)


def run(args):
    project = CourseProject.open(args.project)
    options = {"trial_root": args.trial_root}
    if args.relocation_action == "preview":
        result = preview(WORKSPACE, project, args.batch, args.sequence, args.category, **options)
    elif args.relocation_action == "apply":
        if args.plan is None:
            raise ValueError("请给出本次复核的迁移预检记录")
        result = apply(WORKSPACE, project, args.batch, read(args.plan), executable=args.obsidian_exe,
                       approval=args.approval, **options)
    else:
        result = restore(WORKSPACE, project, args.batch, **options)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main():
    parser = ArgumentParser(description=__doc__)
    add_arguments(parser)
    try:
        return run(parser.parse_args())
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"入口迁移未完成 {error}\n")


if __name__ == "__main__":
    main()
