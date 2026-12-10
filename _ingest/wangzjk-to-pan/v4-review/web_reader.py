"""Read a registered textbook and its edition-pinned publishing outputs."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
import string
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from course_completion import checked_file
from native_reader import obsidian_href
from production_bridge import check_reader_path
from workspace_paths import reader_roots


HEX = re.compile(r"[a-f0-9]{64}\Z")
HEADING = re.compile(r"^(#{1,6})[ \t]+(.+)$")
LIST_ITEM = re.compile(r"^[ \t]*(?P<bullet>[-+*]|[0-9]+[.)])[ \t]+(?P<text>.+)$")
FENCE = re.compile(r"^[ \t]*([\x60~]{3,})[ \t]*([^\x60~\s]*)[ \t]*$")
TABLE_DIVIDER = re.compile(r":?-{3,}:?\Z")
CALLOUT = re.compile(r"^>[ \t]*\[![A-Za-z][\w-]*\]([-+])[ \t]*(.*)$")
QUOTED_LINE = re.compile(r"^[ \t]*>[ \t]?(.*)$")
LABEL_ESCAPE = re.compile(r"\\([" + re.escape(string.punctuation) + r"])")
INLINE = re.compile(
    r"(?P<image>!?)\[(?P<label>(?:\\[^\r\n]|[^\]\\\r\n])*)\]\((?P<target><[^<>\n]+>|[^)\n]+)\)"
    r"|\x60(?P<code>[^\x60\n]+)\x60|\*\*(?P<strong>[^*\n]+)\*\*"
)
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif"}
COMPANION_TYPES = {".md", ".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".txt", ".zip"}
BODY_LIMIT = 4_000_000
ASSET_LIMIT = 64 * 1024 * 1024


def web_book_id(href):
    return sha256(href.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Edition:
    entry: Path
    title: str
    href: str
    book: str
    fingerprint: str
    markdown: str
    assets: dict


def preserved_assets(package, entry, parent, child, preservation):
    if (not isinstance(child, str) or not HEX.fullmatch(child)
            or preservation.get("parent_body_sha256") != parent
            or preservation.get("derived_body_sha256") != child
            or preservation.get("formal_reader_state") != "verified"):
        raise ValueError("独立保全读本尚未正式核验。")
    folder = package / ".course/ledger/preservation" / child
    install = json.loads(checked_file(folder / "install.json", package, 128_000))
    raw = checked_file(folder / "独立成品清单.json", package, 32_000_000)
    manifest = json.loads(raw)
    reader = json.loads(checked_file(folder / "formal-reader.json", package, 32_000_000))["checks"]
    if (install.get("record_type") != "course_preservation_install"
            or Path(install["entry"]) != entry or Path(manifest["formal_entry"]) != entry
            or (install["parent_body_sha256"], install["derived_body_sha256"]) != (parent, child)
            or (manifest["parent_body_sha256"], manifest["derived_body_sha256"]) != (parent, child)
            or sha256(raw).hexdigest() != install["manifest_sha256"]
            or len(reader) != 1 or reader[0].get("document_sha256") != child
            or reader[0].get("file") != f"{Path(manifest['course_dir']).name}/{manifest['note']}"
            or reader[0].get("reopened") is not True or reader[0].get("reachedBottom") is not True
            or reader[0].get("mode") != "preview"
            or not isinstance(manifest["retained"], dict)):
        raise ValueError("独立保全读本的配套依据已变化。")
    return manifest["retained"]


def publication_assets(workspace, project, entry):
    book = project["textbook"]
    parent_hash = book.get("registered_sha256")
    if not isinstance(parent_hash, str) or not HEX.fullmatch(parent_hash):
        return None
    results = workspace / "整理结果"
    manifest = Path(project["evidence"]["manifest"])
    snapshot = json.loads(checked_file(manifest, results, 32_000_000))
    rows = [row for row in snapshot["projects"] if row.get("id") == project["local_project_id"]]
    if len(rows) != 1:
        return None
    row = rows[0]
    binding = row["publication"]
    child = book.get("current_sha256")
    if (binding.get("sha256") != parent_hash or Path(binding.get("entry", ".")) != entry
            or ("reader_sha256" in binding and binding["reader_sha256"] != child)):
        return None
    package = Path(row["package"])
    receipt = package / ".course/ledger/publications" / (parent_hash + ".json")
    signed = json.loads(checked_file(receipt, results, 32_000_000))
    outputs = signed["outputs"]
    if (signed["schema"] != 1 or signed["review"]["snapshot"]["text_sha256"] != parent_hash
            or not isinstance(outputs, dict) or len(outputs) > 2000):
        return None
    retained = None
    if book.get("state") == "registered_independent_derivative_matches":
        if child == parent_hash or sha256(signed["body"].encode("utf-8")).hexdigest() != parent_hash:
            return None
        retained = preserved_assets(package, entry, parent_hash, child, book.get("preservation") or {})
    assets = {}
    for name, digest in outputs.items():
        relative = PurePosixPath(name)
        if (len(relative.parts) < 2 or relative.as_posix() != name or not isinstance(digest, str)
                or not HEX.fullmatch(digest) or "\\" in name or ":" in name
                or any(part.startswith(".") for part in relative.parts)):
            continue
        image = relative.parts[:2] == ("课件", "原图") and relative.suffix.lower() in IMAGE_TYPES
        companion = (relative.parts[0] == "配套资料"
                     and relative.suffix.lower() in COMPANION_TYPES | IMAGE_TYPES.keys())
        if image or companion:
            if retained is not None:
                approved = retained.get(name)
                if (not isinstance(approved, dict) or approved.get("sha256") != digest
                        or approved.get("role") != ("figure" if image else "companion")):
                    continue
            assets[name] = digest
    return assets


HISTORICAL_INDEX = Path("整理结果/.course-dispatch/历史教材关联.json")
HISTORICAL_KIND = "worldanalysis_historical_textbook_bindings"
HISTORICAL_STATE = "historical_same_edition_readback"


def historical_records(workspace):
    data = json.loads(checked_file(workspace / HISTORICAL_INDEX, workspace, 1_000_000))
    rows = data.get("entries")
    if (data.get("schema") != 1 or data.get("kind") != HISTORICAL_KIND
            or not isinstance(rows, list) or len(rows) > 1024
            or any(not isinstance(row, dict) for row in rows)):
        raise ValueError("历史教材登记暂不可核实。")
    return rows


def historical_path(workspace, name):
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or any(part in (".", "..") for part in PurePosixPath(name).parts)
            or PurePosixPath(name).as_posix() != name or PurePosixPath(name).is_absolute()):
        raise ValueError("历史教材路径不属于登记范围。")
    return workspace / name


def historical_edition(workspace, row):
    """Read an exact historical registration; it does not create an own project or a new sign-off."""
    workspace = Path(workspace).absolute()
    rows = historical_records(workspace)
    if (not isinstance(row, dict) or row.get("status") != HISTORICAL_STATE
            or sum(item.get("id") == row.get("id") for item in rows) != 1
            or sum(item.get("entry") == row.get("entry") for item in rows) != 1
            or row not in rows):
        raise ValueError("历史教材身份不唯一或已经变化。")
    edition, original, source_hash = (row[key] for key in ("edition_sha256", "original_edition_sha256", "source_sha256"))
    if any(not isinstance(value, str) or not HEX.fullmatch(value) for value in (edition, original, source_hash, row["intake_sha256"])):
        raise ValueError("历史教材版本依据不完整。")
    identity = sha256(f"worldanalysis-historical-textbook-v1\0{source_hash}\0{original}".encode()).hexdigest()
    if row.get("id") != "historical_" + identity:
        raise ValueError("历史教材来源身份不符。")
    entry, vault, package, source = (historical_path(workspace, row[key]) for key in ("entry", "vault", "package", "source"))
    if (vault not in reader_roots(workspace) or not entry.is_relative_to(vault)
            or entry.parent.name != "课件" or entry.parent.parent.name != row["title"]
            or entry.name != row["title"] + ".md" or source != entry.parent.parent / "原始资料"
            or package == workspace / "整理结果" or not package.is_relative_to(workspace / "整理结果")):
        raise ValueError("历史教材不属于当前正式阅读位置。")
    check_reader_path(entry, (vault,))
    marker = json.loads(checked_file(package / ".course/project.json", package, 128_000))
    intake = checked_file(package / ".course/ledger/intake.json", package, 4_000_000)
    if marker.get("schema") != 1 or Path(marker.get("origin", ".")) != source or sha256(intake).hexdigest() != row["intake_sha256"]:
        raise ValueError("历史教材来源与制作包不一致。")
    pub = historical_path(workspace, row["publication_receipt"])
    delivery_path = historical_path(workspace, row["reader_receipt"])
    if (pub != package / ".course/ledger/publications" / (edition + ".json")
            or delivery_path != package / ".course/ledger/obsidian-delivery.json"):
        raise ValueError("历史教材回执不属于登记制作包。")
    signed = json.loads(checked_file(pub, package, 4_000_000))
    delivery = json.loads(checked_file(delivery_path, package, 128_000))
    body = checked_file(entry, vault, BODY_LIMIT)
    snapshot, outputs = signed["review"]["snapshot"], signed["outputs"]
    observation = delivery.get("observation") or {}
    if (signed.get("schema") != 1 or not isinstance(signed.get("body"), str)
            or not isinstance(outputs, dict) or len(outputs) > 2000
            or sha256(body).hexdigest() != edition or sha256(signed["body"].encode()).hexdigest() != edition
            or snapshot.get("text_sha256") != edition or outputs.get("课件/00 开始学习.md") != edition
            or Path(delivery.get("entry", ".")) != entry or delivery.get("sha256") != edition
            or delivery.get("uri") != obsidian_href(entry) or delivery.get("installed_at") != row.get("historical_readback_timestamp")
            or Path(observation.get("entry", ".")) != entry or observation.get("sha256") != edition
            or observation.get("reopened") is not True or observation.get("reached_bottom") is not True
            or observation.get("mode") != "preview"):
        raise ValueError("历史教材正文或原同版阅读依据已经变化。")
    images, companions = snapshot.get("images"), snapshot.get("companions") or {}
    if not isinstance(images, dict) or not isinstance(companions, dict):
        raise ValueError("历史教材资产许可不完整。")
    if any(not isinstance(name, str) or not name.startswith("原图/")
           or outputs.get("课件/" + name) != digest for name, digest in images.items()):
        raise ValueError("历史教材配图清单与出版不一致。")
    assets = {}
    for name, digest in outputs.items():
        relative = PurePosixPath(name)
        if (relative.is_absolute() or relative.as_posix() != name or "\\" in name or ":" in name
                or any(part.startswith(".") for part in relative.parts)
                or not isinstance(digest, str) or not HEX.fullmatch(digest)):
            raise ValueError("历史教材资产路径或版本无效。")
        image = relative.parts[:2] == ("课件", "原图") and relative.suffix.lower() in IMAGE_TYPES
        companion = relative.parts[0] == "配套资料" and relative.suffix.lower() in COMPANION_TYPES | IMAGE_TYPES.keys()
        if not (image or companion):
            continue
        approved = images.get(name.removeprefix("课件/")) if image else companions.get(name)
        path = entry.parent.parent / name
        if (approved != digest or path.resolve(strict=True) != path or not path.is_file()
                or path.stat().st_size > ASSET_LIMIT):
            raise ValueError("历史教材配图或配套暂不可核实。")
        assets[name] = digest
    href = obsidian_href(entry)
    return Edition(entry, row["title"], href, web_book_id(href), edition, body.decode("utf-8-sig"), assets)


def historical_web_book_id(workspace, row):
    try:
        return historical_edition(workspace, row).book
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return None


def resolve_historical_edition(workspace, book_id):
    try:
        candidates = []
        for row in historical_records(workspace):
            try:
                href = obsidian_href(historical_path(workspace, row.get("entry")))
            except (ValueError, TypeError):
                continue
            if web_book_id(href) == book_id:
                candidates.append(row)
        if len(candidates) == 1:
            return historical_edition(workspace, candidates[0])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        pass
    raise ValueError("历史教材尚未核实或已经变化。")


def resolve_edition(local, workspace, book_id):
    data = local.reader_data()
    candidates = []
    for project in data.get("projects", []):
        value = (project.get("textbook") or {}).get("entry")
        if isinstance(value, str) and web_book_id(obsidian_href(Path(value))) == book_id:
            candidates.append((Path(value), project))
    if not candidates:
        return resolve_historical_edition(workspace, book_id)
    owners = [(path, project) for path, project in candidates if project["textbook"].get("relation") == "own"]
    if len(owners) != 1:
        raise ValueError("教材尚未核实或已变化。")
    path, project = owners[0]
    book = project["textbook"]
    for alias_path, alias in candidates:
        if alias is project:
            continue
        reuse = alias["textbook"]
        if (alias_path != path or reuse.get("relation") != "same_source_reuse"
                or (alias.get("acceptance") or {}).get("state") != "same_source_reuse"
                or reuse.get("state") != "registered_edition_matches"
                or reuse.get("registered_sha256") != book.get("registered_sha256")
                or reuse.get("current_sha256") != book.get("current_sha256")
                or reuse.get("current_sha256") != reuse.get("registered_sha256")):
            raise ValueError("教材尚未核实或已变化。")
    entry = check_reader_path(path, reader_roots(workspace, local.roots(data)))
    view = local.project_view(project, data, "independently_registered")
    href = obsidian_href(entry)
    if view.get("web_book_id") != book_id or view.get("obsidian_href") != href:
        raise ValueError("教材尚未核实或已变化。")
    current = book["current_sha256"]
    raw = checked_file(entry, entry.parent.parent, BODY_LIMIT)
    if sha256(raw).hexdigest() != current:
        raise ValueError("教材版本已变化。")
    try:
        assets = publication_assets(workspace, project, entry)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        assets = None
    if assets is None and view.get("textbook_integrity") == "same_verified_independent_derivative":
        raise ValueError("独立保全读本的配套依据暂不可读。")
    return Edition(entry, view["title"], href, book_id, current, raw.decode("utf-8-sig"), assets or {})


def relative_reference(target, from_companion):
    target = unquote(target.removeprefix("<").removesuffix(">"), errors="strict")
    if target.startswith("../配套资料/"):
        return target.removeprefix("../")
    if target.startswith("原图/") and not from_companion:
        return "课件/" + target
    if target.startswith("../课件/原图/") and from_companion:
        return target.removeprefix("../")
    if from_companion and "/" not in target:
        return "配套资料/" + target
    return None


def reference(edition, raw, *, from_companion=False):
    try:
        name = relative_reference(raw, from_companion)
        if name in edition.assets:
            asset = sha256(name.encode("utf-8")).hexdigest()
            if PurePosixPath(name).suffix.lower() == ".md":
                return "companion", asset
            url = "/api/textbook/asset?" + urlencode({
                "book": edition.book, "edition": edition.fingerprint, "asset": asset,
            })
            return "image" if PurePosixPath(name).suffix.lower() in IMAGE_TYPES else "download", url
        decoded = unquote(raw.removeprefix("<").removesuffix(">"), errors="strict")
        if name or decoded.startswith("../原始资料/"):
            return "desktop_only", None
        target = raw.removeprefix("<").removesuffix(">")
        external = urlsplit(target)
        if (external.scheme == "https" and external.hostname and not external.username
                and not external.password and "\\" not in target and not any(ord(c) <= 32 for c in target)):
            return "link", target
    except (ValueError, UnicodeError):
        pass
    return "text", None


def inline(edition, text, *, from_companion=False):
    result = []
    start = 0
    for token in INLINE.finditer(text):
        if start < token.start():
            result.append({"kind": "text", "text": text[start:token.start()]})
        if token["label"] is not None:
            label = token["label"].split("|", 1)[0] if token["image"] else token["label"]
            kind, target = reference(edition, token["target"], from_companion=from_companion)
            if kind == "image" and not token["image"]:
                kind = "link"
            if token["image"] and kind not in ("image", "desktop_only"):
                kind, target = "text", None
            item = {"kind": kind, "text": LABEL_ESCAPE.sub(r"\1", label)}
            if target is not None:
                item["target"] = target
            result.append(item)
        elif token["code"] is not None:
            result.append({"kind": "code", "text": token["code"]})
        else:
            result.append({"kind": "strong", "text": token["strong"]})
        start = token.end()
    if start < len(text):
        result.append({"kind": "text", "text": text[start:]})
    return result


def markdown_blocks(edition, markdown, *, from_companion=False, _callout_depth=0):
    lines = markdown.splitlines()
    if lines and lines[0] == "---":
        try:
            lines = lines[lines.index("---", 1) + 1:]
        except ValueError:
            pass
    blocks, paragraph, table = [], [], []
    fence = None
    code = []
    in_comment = False

    def text(value):
        return inline(edition, value, from_companion=from_companion)

    def finish_paragraph():
        if paragraph:
            blocks.append({"kind": "paragraph", "parts": text(" ".join(paragraph))})
            paragraph.clear()

    def finish_table():
        if len(table) >= 2 and len(table[0]) == len(table[1]) and all(TABLE_DIVIDER.fullmatch(cell) for cell in table[1]):
            blocks.append({"kind": "table", "head": [text(cell) for cell in table[0]],
                           "rows": [[text(cell) for cell in row] for row in table[2:]]})
        else:
            blocks.extend({"kind": "paragraph", "parts": text(" | ".join(row))} for row in table)
        table.clear()

    index = 0
    while index < len(lines):
        raw = lines[index]
        index += 1
        marker = FENCE.fullmatch(raw)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2]:
                blocks.append({"kind": "code_block", "text": "\n".join(code)})
                code.clear()
                fence = None
            else:
                code.append(raw)
            continue
        if in_comment:
            _, end, raw = raw.partition("-->")
            if not end:
                continue
            in_comment = False
        while "<!--" in raw:
            before, _, comment = raw.partition("<!--")
            _, end, after = comment.partition("-->")
            raw = before + after
            if not end:
                in_comment = True
                break
        line = raw.strip()
        callout = CALLOUT.fullmatch(line)
        if callout and _callout_depth < 8:
            finish_paragraph()
            finish_table()
            begin = index - 1
            quoted = []
            while index < len(lines) and (child := QUOTED_LINE.fullmatch(lines[index])):
                quoted.append(child[1])
                index += 1
            # Keep the old flat quote count so same-edition reading anchors do not shift.
            legacy_count = len(markdown_blocks(edition, "\n".join(lines[begin:index]),
                                              from_companion=from_companion, _callout_depth=8))
            blocks.append({"kind": "callout", "title": text(callout[2] or "补充说明"),
                           "collapsed": callout[1] == "-",
                           "source_block_count": legacy_count,
                           "blocks": markdown_blocks(edition, "\n".join(quoted),
                                                     from_companion=from_companion,
                                                     _callout_depth=_callout_depth + 1)})
            continue
        if line.startswith("|") and line.endswith("|") and len(line) >= 3:
            finish_paragraph()
            table.append([cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line[1:-1])])
            continue
        finish_table()
        heading, item = HEADING.fullmatch(line), LIST_ITEM.fullmatch(raw)
        if not line or line == "---" or marker or heading or item or line.startswith(">"):
            finish_paragraph()
        if heading:
            blocks.append({"kind": "heading", "level": int(len(heading[1])), "parts": text(heading[2])})
        elif marker:
            fence = marker[1]
        elif item:
            ordered = len(item["bullet"]) > 1
            if not blocks or blocks[-1]["kind"] != "list" or blocks[-1]["ordered"] != ordered:
                blocks.append({"kind": "list", "ordered": ordered, "items": []})
            blocks[-1]["items"].append(text(item["text"]))
        elif line.startswith(">"):
            blocks.append({"kind": "quote", "parts": text(line[1:].lstrip())})
        elif line and line != "---":
            parts = text(line)
            if len(parts) == 1 and parts[0]["kind"] == "image":
                finish_paragraph()
                blocks.append(parts[0])
            else:
                paragraph.append(line)
    finish_paragraph()
    finish_table()
    if fence:
        blocks.append({"kind": "code_block", "text": "\n".join(code)})
    return blocks


def asset_content(edition, asset_id):
    for name, digest in edition.assets.items():
        if sha256(name.encode("utf-8")).hexdigest() != asset_id:
            continue
        path = edition.entry.parent.parent / name
        raw = checked_file(path, edition.entry.parent.parent, ASSET_LIMIT)
        if sha256(raw).hexdigest() != digest:
            raise ValueError("配套资料版本已变化。")
        return path, raw
    raise ValueError("配套资料不属于本版教材。")


def web_read(local, workspace, route, query):
    params = parse_qs(query, keep_blank_values=True, max_num_fields=3)
    required = {"book", "edition", "asset"} if route == "asset" else {"book"}
    allowed = required if route == "asset" else {"book", "companion", "edition"}
    if (not required <= params.keys() <= allowed
            or any(len(values) != 1 or not HEX.fullmatch(values[0]) for values in params.values())
            or route == "content" and (("companion" in params) != ("edition" in params))):
        raise ValueError("请选择已登记的教材或本版的配套资料。")
    edition = resolve_edition(local, workspace, params["book"][0])
    if "edition" in params and params["edition"][0] != edition.fingerprint:
        raise ValueError("教材版本已变化。")
    if route == "asset":
        path, raw = asset_content(edition, params["asset"][0])
        return raw, IMAGE_TYPES.get(path.suffix.lower(), "application/octet-stream")
    companion = "companion" in params
    if companion:
        path, raw = asset_content(edition, params["companion"][0])
        if path.suffix.lower() != ".md" or len(raw) > BODY_LIMIT:
            raise ValueError("此配套资料请在 Obsidian 打开。")
        title, markdown = path.stem, raw.decode("utf-8-sig")
    else:
        title, markdown = edition.title, edition.markdown
    return {
        "title": title, "textbook_title": edition.title, "edition_sha256": edition.fingerprint, "obsidian_href": edition.href,
        "blocks": markdown_blocks(edition, markdown, from_companion=companion),
    }, "application/json"
