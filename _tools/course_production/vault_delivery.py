"""Install the reviewed edition at the reader's existing Obsidian entry."""
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote, unquote

from course_companions import ORIGINALS, course_file_references, image_outputs, verify_published_companions
from project import ENTRY, ROOT, copy_file, file_lock, local_child, named_entry, put, read, sha
from publish import verify_links
import reader_revision as reader_edit
from reader_review import chapters
from vault_catalog import refresh_catalog


DELIVERY = "obsidian-delivery.json"
ENTRY_PATH = ENTRY.as_posix()
RENDER_DIR = "日常库接口验收"
RENDER_METHOD = "日常入口同版快照的 Obsidian 接口重开"


def obsidian_uri(entry):
    return "obsidian://open?path=" + quote(entry.as_posix(), safe="")


def delivery(project):
    path = project.ledger / DELIVERY
    return read(path) if path.is_file() else None


def course_folder_parts(folder):
    parts = folder.split("/") if isinstance(folder, str) else ()
    if (not 1 <= len(parts) <= 3 or len(parts) == 3 and not re.fullmatch(r"rv_[a-f0-9]{64}", parts[1]) or any(
            not part or part.startswith(".") or part.endswith((".", " "))
            or any(char in part for char in '\\:*?"<>|') or any(ord(char) < 32 for char in part)
            for part in parts)):
        raise ValueError("阅读库课程路径使用原课程目录，或业务大类下的原课程目录")
    return parts


def validate_unified_archive_folder(workspace, row, folder):
    from vault_relocation import business_categories

    parts = course_folder_parts(folder)
    if (len(parts) not in (2, 3) or parts[0] not in business_categories(workspace).values()
            or parts[-1] != row.get("project_name")
            or len(parts) == 3 and parts[1] != Path(row["name"]).parts[0]):
        raise ValueError("统一来件按实际教学用途归入正式业务大类，并保留原项目名和资料版本")


def registered_unified_project(project):
    from batch_dispatch import UNIFIED_LAYOUT
    from handoff_order import COURSE_REGISTRY

    workspace = ROOT.parent.parent if ROOT.parent.name == ".runtime" else ROOT
    if not project.folder.is_relative_to(workspace):
        return None
    registry = local_child(workspace, COURSE_REGISTRY)
    if not registry.is_file():
        return None
    origin = Path(read(project.state / "project.json")["origin"])
    for binding in read(registry)["bindings"].values():
        if binding.get("layout") != UNIFIED_LAYOUT:
            continue
        manifest = Path(binding["manifest"])
        if not manifest.is_relative_to(workspace / "整理结果") or not manifest.is_file():
            continue
        queue = read(local_child(workspace, manifest.relative_to(workspace).as_posix()))
        if (queue["source"], queue["vault"]) != (binding["source"], binding["vault"]):
            raise ValueError("统一来件批次与登记位置不一致")
        for row in queue["projects"]:
            if row.get("package") == str(project.folder) or origin == Path(queue["source"]) / row["name"]:
                if (row.get("package") != str(project.folder) or not row.get("package_ready")
                        or row.get("status") not in ("处理中", "已验收", "已验收（配套待补）", "已分析（核心待补）")):
                    raise ValueError("请从正式队列领取同一份统一来件后交付")
                return workspace, queue, row
    return None


def destination(vault, folder):
    vault = Path(vault).resolve(strict=True)
    if not local_child(vault, ".obsidian").is_dir():
        raise ValueError(f"请选择实际使用的 Obsidian 库 {vault}")
    course_folder_parts(folder)
    return vault, local_child(vault, folder)


def linked_originals(project, body):
    originals = {row["file"]: row["sha256"] for row in read(project.intake)["sources"]}
    references = {}
    for name in dict.fromkeys(course_file_references(body)):
        if not name.startswith(f"{ORIGINALS}/"):
            continue
        relative = name.removeprefix(f"{ORIGINALS}/")
        if relative not in originals:
            raise ValueError(f"阅读库资料入口未登记 {relative}")
        references[name] = originals[relative]
    return references


def _reader_binding(state):
    if not state:
        return None
    try:
        vault, target = destination(state["vault"], state["folder"])
        entry = named_entry(target)
        if Path(state["entry"]) == entry:
            return vault, entry
    except (OSError, ValueError, KeyError, TypeError):
        return None


def preservation_state(project, state=None):
    """Return only a verified current derivative, even if its formal reopen is pending."""
    state = delivery(project) if state is None else state
    binding = _reader_binding(state)
    if not binding:
        return None
    vault, entry = binding
    try:
        digest = sha(entry)
    except OSError:
        return None
    if digest == state["sha256"]:
        return None
    from preservation_delivery import installed_derivative

    return installed_derivative(project.folder, vault, entry, state["sha256"], digest)


def preservation_blocks_ordinary_install(project, state=None):
    """Protect the tracked entry even when its current bytes cannot be verified."""
    state = delivery(project) if state is None else state
    binding = _reader_binding(state)
    if not binding:
        return False
    vault, entry = binding
    from preservation_delivery import INSTALL, SHA256, TRANSITION, digest_json

    directory = local_child(project.ledger, "preservation")
    for path in directory.glob(f"*/{INSTALL}"):
        child = path.parent.name
        if not SHA256.fullmatch(child):
            continue
        try:
            proof_dir = local_child(directory, child)
            record = read(local_child(proof_dir, INSTALL))
            parent = record["parent_body_sha256"]
            if (record.get("schema_version") != 1 or record.get("record_type") != "course_preservation_install"
                    or Path(record["vault"]) != vault or Path(record["entry"]) != entry
                    or record["derived_body_sha256"] != child or not SHA256.fullmatch(parent) or parent == child):
                continue
            if parent == state["sha256"]:
                return True
            replacement = record.get("replacement")
            journal = local_child(proof_dir, TRANSITION)
            if not replacement or not journal.is_file():
                continue
            transition = read(journal)
            previous, next_state = transition["previous_delivery"], transition["next_delivery"]
            previous_reader = transition["previous_reader_sha256"]
            if (transition.get("schema_version") == 1
                    and transition.get("record_type") == "course_preservation_transition"
                    and state == previous and previous["sha256"] != parent
                    and next_state["sha256"] == parent
                    and next_state["folder"] == state["folder"]
                    and Path(next_state["vault"]) == vault and Path(next_state["entry"]) == entry
                    and SHA256.fullmatch(previous_reader)
                    and previous_reader == replacement["previous_reader_sha256"]
                    and SHA256.fullmatch(transition["previous_install_sha256"])
                    and transition["install_sha256"] == digest_json(record)):
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return False


def verify_installed(project, publication, state):
    _, target = destination(state["vault"], state["folder"])
    entry = Path(state["entry"])
    if entry not in (named_entry(target), local_child(target, ENTRY)):
        raise ValueError("阅读库教材路径不在已绑定的课程目录内")
    if state.get(reader_edit.PARENT, state["sha256"]) != publication["outputs"][ENTRY_PATH]:
        raise ValueError("阅读库还未交付课程包中的这一版")
    body = reading_body(project, publication, state)
    if {path for path in entry.parent.rglob("*.md")} != {entry}:
        raise ValueError("阅读库本课需要保留唯一教材入口")
    files = {**publication["outputs"], **linked_originals(project, body), ENTRY_PATH: state["sha256"]}
    for name, digest in files.items():
        path = entry if name == ENTRY_PATH else local_child(target, name)
        if not path.is_file() or sha(path) != digest:
            raise ValueError(f"阅读库的文件与验收版本不一致 {path}")
    verify_published_companions(target, {**publication, "body": body})
    verify_links(target, {entry.relative_to(target).as_posix(): body}, art_root=target)
    return entry


def reading_body(project, publication, state):
    binding = reader_edit.state_binding(state)
    return reader_edit.load(project, publication, binding)[1] if binding else publication["body"]


def check_legacy_links(vault, entry):
    legacy = ENTRY.stem
    for note in vault.rglob("*.md"):
        if note == entry or note.is_symlink() or any(part.startswith(".") for part in note.relative_to(vault).parts):
            continue
        text = unquote(note.read_text(encoding="utf-8-sig", errors="replace"))
        links = re.findall(r"\[\[([^\]]+)\]\]|\]\(([^)]+)\)", text)
        if any(legacy in (wikilink or markdown) for wikilink, markdown in links):
            raise ValueError(f"旧笔记有入链，请先在 Obsidian 内重命名以更新引用 {note}")


def install_new_folder(project, vault, target, entry, body, assets, digest, source):
    # One folder arrival lets the open reader index a complete course rather than a burst of partial files.
    config = local_child(vault, ".obsidian")
    staging_parent = vault.parent if vault.parent != vault and vault.parent.stat().st_dev == vault.stat().st_dev else config
    try:
        staging = TemporaryDirectory(prefix=".worldanalysis-course-", dir=staging_parent)
    except PermissionError:
        if staging_parent == config:
            raise
        staging = TemporaryDirectory(prefix=".worldanalysis-course-", dir=config)
    with staging as scratch:
        staged = local_child(Path(scratch), target.name)
        relative_entry = entry.relative_to(target)
        for name, fingerprint in assets.items():
            copy_file(local_child(project.folder, name), local_child(staged, name), fingerprint)
        copy_file(source, local_child(staged, relative_entry), digest)
        verify_links(staged, {relative_entry.as_posix(): body}, art_root=staged)
        with file_lock(local_child(vault, ".obsidian/worldanalysis-install.lock"), blocking=True):
            relative_target = target.relative_to(vault)
            target = local_child(vault, relative_target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target = local_child(vault, relative_target)
            if target.exists():
                raise ValueError(f"交付期间出现同名项目目录，请重新核对后续作 {target}")
            staged.rename(target)


def update_existing_folder(project, target, entry, current, old_sha, body, assets, digest, source):
    missing = []
    for name, fingerprint in assets.items():
        asset = local_child(target, name)
        if not asset.exists():
            missing.append((name, fingerprint))
        elif not asset.is_file() or sha(asset) != fingerprint:
            raise ValueError(f"阅读库已有同名但不同的文件，请先核对 {asset}")

    if old_sha and (old_sha != digest or current != entry):
        archive = local_child(project.ledger, f"obsidian-previous/{old_sha}/{current.name}")
        copy_file(current, archive, old_sha)
    for name, fingerprint in missing:
        asset = local_child(target, name)
        if asset.exists() and (not asset.is_file() or sha(asset) != fingerprint):
            raise ValueError(f"交付期间出现不同的同名文件 {asset}")
        copy_file(local_child(project.folder, name), asset, fingerprint)
    current_sha = sha(current) if current.is_file() else None
    if current_sha != old_sha:
        raise ValueError("交付期间阅读库教材已变更，请保留并对照修改")
    verify_links(target, {entry.relative_to(target).as_posix(): body}, art_root=target)
    if current != entry:
        if entry.exists():
            raise ValueError(f"交付期间出现同名教材 {entry}")
        current.rename(entry)
    copy_file(source, entry, digest)
    return not missing


def install(project, publication, vault=None, folder=None, reviewed_previous=None, *, reader_revision=None):
    previous = delivery(project)
    if preservation_blocks_ordinary_install(project, previous):
        raise ValueError("正式入口使用独立保全版或正在保全换版，请沿原保全入口处理")
    if vault is None and previous is None:
        raise ValueError("首次交付请指定日常阅读所用的 Obsidian 库")
    vault, target = destination(vault or previous["vault"],
                                folder or (previous["folder"] if previous else project.folder.name))
    binding = {"vault": str(vault), "folder": target.relative_to(vault).as_posix()}
    if registered := registered_unified_project(project):
        workspace, queue, row = registered
        if vault != Path(queue["vault"]):
            raise ValueError("当前项目沿领取时绑定的正式阅读库交付")
        validate_unified_archive_folder(workspace, row, binding["folder"])
        if previous is None and target.exists():
            raise ValueError("相同项目名已有阅读入口，请在业务大类下使用本项目的稳定版本目录")
    if previous and any(previous[key] != value for key, value in binding.items()):
        raise ValueError("课程已经绑定阅读库入口，请沿同一入口更新")
    if reader_revision and not previous:
        raise ValueError("须先交付原已签收教材，再对同一阅读入口精修")
    if target != project.folder and (target.is_relative_to(project.folder)
                                     or project.folder.is_relative_to(target)
                                     or project.folder.is_relative_to(vault)):
        raise ValueError("请选择独立阅读库或沿课程包在该库中的既有入口交付")

    entry = named_entry(target)
    legacy = local_child(target, ENTRY)
    if legacy != entry and legacy.exists() and entry.exists():
        raise ValueError("阅读库同时存在旧入口和同名教材，请先核对两篇内容")
    current = legacy if legacy.is_file() else entry
    revision, source, body = reader_edit.pick(project, publication, reader_revision)
    expected = revision["sha256"] if revision else publication["outputs"][ENTRY_PATH]
    old_sha = sha(current) if current.is_file() else None
    if old_sha and old_sha not in {expected, reviewed_previous, previous["sha256"] if previous else None}:
        raise ValueError(f"阅读库已有不同的教材，请核对并保留读者修改后再接管 {current} ({old_sha})")
    if set(entry.parent.rglob("*.md")) - {current}:
        raise ValueError("阅读库本课有其他 Markdown，请先核对唯一教材入口")
    if current != entry:
        check_legacy_links(vault, current)

    verify_published_companions(project.folder, publication)
    if reader_revision:
        verify_links(project.folder, {ENTRY_PATH: body}, art_root=project.folder)
    assets = {**publication["outputs"], **linked_originals(project, body)}
    assets.pop(ENTRY_PATH)
    if reader_revision:
        source = reader_edit.save(project, publication, revision, reader_revision)
    if target.exists():
        assets_unchanged = update_existing_folder(
            project, target, entry, current, old_sha, body, assets, expected, source)
    else:
        install_new_folder(project, vault, target, entry, body, assets, expected, source)
        assets_unchanged = False

    verify_published_companions(target, {**publication, "body": body})

    already_installed = (previous and previous["entry"] == str(entry) and previous["sha256"] == expected
                         and reader_edit.state_binding(previous) == revision and old_sha == expected and assets_unchanged)
    if already_installed:
        state = previous
    else:
        state = {**binding, "entry": str(entry), "uri": obsidian_uri(entry), "sha256": expected,
                 **(revision or {}),
                 "installed_at": datetime.now(timezone.utc).isoformat(), "observation": None}
        put(project.ledger / DELIVERY, state)
    # Register this delivery even before reader confirmation, so an intervening
    # empty-context refresh cannot mistake it for a scope-accepted edition.
    refresh_catalog(vault, packages=(project.folder,))
    return state


def confirm(project, publication, observed, *, refresh=True):
    state = delivery(project)
    if not state:
        raise ValueError("请先交付到日常 Obsidian 阅读库")
    entry = verify_installed(project, publication, state)
    images = image_outputs(publication)
    if (observed.get("entry") != str(entry) or observed.get("sha256") != state["sha256"]
            or observed.get("installed_at") != state["installed_at"]
            or observed.get("mode") != "preview" or not all(
                observed.get(key) is True for key in ("reopened", "reached_bottom", "references_collapsed")
            ) or observed.get("visible_citations") is not False
            or observed.get("section_seen") not in chapters(reading_body(project, publication, state))
            or images and observed.get("image_seen") not in images
            or not observed.get("note", "").strip()):
        raise ValueError("需记录同一版教材在日常 Obsidian 库重开后的章节、配图和阅读结果")
    state["observation"] = observed
    put(project.ledger / DELIVERY, state)
    if refresh:
        refresh_catalog(Path(state["vault"]), packages=(project.folder,))
    return state


def automated_observation(project, publication, state, render_file):
    from acceptance import check_render

    entry = verify_installed(project, publication, state)
    render = read(render_file)
    check_render(render, state["sha256"],
                 companions=publication.get("review", {}).get("snapshot", {}).get("companions"),
                 require_companion_reading="companion_reading" in publication.get("obsidian", {}),
                 require_source_appendix=reader_edit.PARENT not in state)
    view = render["checks"][0]
    target = entry.parent.parent
    relative = f"{target.name}/{entry.relative_to(target).as_posix()}"
    sections = tuple(chapters(reading_body(project, publication, state)))
    files = image_outputs(publication)
    rendered_images = set()
    for item in view["images"]:
        # Old flat receipts remain readable; new receipts must identify the actual resource path.
        image_path = item.get("path") if "path" in item else f"{ENTRY.parent.as_posix()}/原图/{item['name']}"
        if not isinstance(image_path, str):
            raise ValueError("渲染配图缺少可核对的实际路径")
        parsed = PurePosixPath(image_path)
        if (parsed.is_absolute() or parsed.as_posix() != image_path or "\\" in image_path
                or ".." in parsed.parts or parsed.parts[:2] != ("课件", "原图")
                or parsed.name != item.get("name")):
            raise ValueError("渲染配图的实际路径不属于当前教材原图")
        rendered_images.add(image_path)
    if (view["file"] != relative or not view.get("reopened")
            or not sections or any(section not in view["sections"] for section in sections)
            or not files.issubset(rendered_images)):
        raise ValueError("Obsidian 应重开日常交付同路径快照并读取所有章节与图片")
    return {
        **{key: state[key] for key in ("entry", "sha256", "installed_at")},
        "method": RENDER_METHOD,
        "render_sha256": sha(render_file),
        "mode": "preview", "reopened": True, "reached_bottom": True, "references_collapsed": True,
        "visible_citations": False, "section_seen": sections[-1], "image_seen": next(iter(sorted(files)), None),
        "note": "从阅读库交付文件建立同路径快照，在独立 Obsidian 环境重开并核阅至页尾。",
    }


def delivery_status(project, publication, required=False):
    state = delivery(project)
    if state and state.get(reader_edit.PARENT, state["sha256"]) == publication["outputs"][ENTRY_PATH]:
        if preserved := preservation_state(project, state):
            reopened = preserved["status"] == "独立成品已重开"
            if required and not reopened:
                raise ValueError("保全版已安装，尚待正式同版重开核验")
            return {"status": "已记录日常库重开" if reopened else "待在日常库重开",
                    "entry": state["entry"], "uri": obsidian_uri(Path(state["entry"])),
                    "sha256": preserved["derived_body_sha256"], "parent_sha256": state["sha256"],
                    "method": "独立保全版正式阅读回证" if reopened else None, "preservation": preserved}
        try:
            entry = verify_installed(project, publication, state)
        except (OSError, ValueError) as error:
            if required:
                raise
            return {"status": "阅读库文件待核对", "entry": state["entry"], "detail": str(error)}
        observation = state["observation"]
        if observation and observation.get("method") == RENDER_METHOD:
            render = local_child(project.work, f"{RENDER_DIR}/{state['sha256']}.json")
            if not render.is_file() or sha(render) != observation.get("render_sha256"):
                observation = None
        result = {"status": "已记录日常库重开" if observation else "待在日常库重开",
                  "entry": state["entry"], "uri": obsidian_uri(entry), "sha256": state["sha256"],
                  "method": observation.get("method", "日常窗口观察") if observation else None}
        if revision := reader_edit.state_binding(state):
            result.update(revision)
        if required and not observation:
            raise ValueError(f"已更新 {entry}，尚待 Obsidian 重开核验")
        return result
    if required:
        raise ValueError("当前课程包版本尚未交付到日常 Obsidian 库")
    return {"status": "阅读库待更新" if state else "尚未交付日常阅读库"}
