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


def resolve_edition(local, workspace, book_id):
    data = local.reader_data()
    candidates = []
    for project in data.get("projects", []):
        value = (project.get("textbook") or {}).get("entry")
        if isinstance(value, str) and web_book_id(obsidian_href(Path(value))) == book_id:
            candidates.append((Path(value), project))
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
