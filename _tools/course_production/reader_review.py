"""Record the follow-along review of a compiled textbook and its inline figures."""
import hashlib
from html import unescape
from pathlib import Path
import re
from urllib.parse import unquote

from project import ENTRY, sha


ITEMS = {
    "input": "准备和输入",
    "operation": "入口和顺序",
    "setting": "参数或选择条件",
    "result": "产物和验收",
    "recovery": "卡点和修正",
}
READER_CHECKS = {
    "操作": ("reason", "input", "procedure", "result", "verification"),
    "理论": ("concept", "reasoning", "condition", "example", "verification"),
    "商业": ("audience", "method", "cost", "conversion", "condition"),
    "素材与工具": ("purpose", "procedure", "result", "verification"),
}
IMAGE = re.compile(r"!\[[^\]\n]+\]\(([^)\n]+)\)")
FENCE = re.compile(r"^ {0,3}(\x60{3,}|~{3,})(.*)$")
COMMENT = re.compile(r"<!--[\s\S]*?-->")
COLLAPSED = re.compile(r"^ {0,3}>[ \t]*\[![^\]\n]+\]-[^\n]*(?:\n[ \t]*>[^\n]*)*"
                       r"|<details\b[^>]*>[\s\S]*?</details\s*>", re.M | re.I)


def markdown_segments(body):
    """Keep source markers inside fenced examples literal."""
    fence = None
    lines = []
    for line in body.splitlines(keepends=True):
        mark = FENCE.match(line.rstrip("\r\n"))
        if not fence and mark:
            yield False, "".join(lines)
            lines = [line]
            fence = mark[1]
            continue
        lines.append(line)
        if fence and mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not mark[2].strip():
            yield True, "".join(lines)
            fence, lines = None, []
    if lines:
        yield bool(fence), "".join(lines)


def chapters(body):
    sections = {}
    part = None
    fence = None
    for line in body.splitlines():
        mark = FENCE.match(line)
        if mark:
            token, rest = mark.groups()
            if not fence:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not rest.strip():
                fence = None
        elif not fence and line.startswith("## "):
            title = line[3:].strip()
            if title in sections:
                raise ValueError(f"跟做定位重复 {title}")
            part = sections[title] = []
            continue
        if part is not None:
            part.append(line)
    return {title: "\n".join(lines) for title, lines in sections.items()}


def reader_text(body, *, include_code=True):
    return "".join(part if code else COMMENT.sub("", COLLAPSED.sub("", part))
                   for code, part in markdown_segments(body) if include_code or not code)


def reader_task_template():
    return {"kind": "", "goal": "", "chapter": "", "checks": {}, "sources": [],
            "core_inputs": [], "attachments": []}


def validate_reader_task(body, task, companions):
    """Locate the intended result and all usable inputs in the reader's chapter."""
    from course_companions import course_file_references
    from source_coverage import substantive_note

    if (not isinstance(task, dict) or set(task) != set(reader_task_template())
            or not isinstance(task["kind"], str) or task["kind"] not in READER_CHECKS):
        raise ValueError("新版须登记与课程类型相符的一项主要学习成果")
    section = chapters(body).get(task["chapter"], "") if isinstance(task["chapter"], str) else ""
    visible = reader_text(section, include_code=False)
    checks = task["checks"]
    if (not visible or not substantive_note(task["goal"]) or not isinstance(checks, dict)
            or checks.keys() != set(READER_CHECKS[task["kind"]])
            or any(not substantive_note(value) or value not in visible for value in checks.values())
            or len(set(checks.values())) != len(checks)):
        raise ValueError("读者任务缺少该章节可见的输入、做法、例子或成果判断")
    citations = [f" · {unescape(note)} · " for code, part in markdown_segments(section) if not code
                 for note in re.findall(r"<!-- 段落出处 ([^\n]+?) -->", part)]

    def cited(source):
        return any(f" · {source} · " in note for note in citations)

    sources = task["sources"]
    if not isinstance(sources, list) or not sources or any(not substantive_note(source) or not cited(source) for source in sources):
        raise ValueError("读者任务须定位该章节实际采用的原件出处")
    links = set(course_file_references(visible))
    inputs = task["core_inputs"]
    if not isinstance(inputs, list) or task["kind"] in {"操作", "素材与工具"} and not inputs:
        raise ValueError("操作及素材工具任务须登记读者真正需要的核心输入")
    names = set()
    copyable = reader_text(section)
    for item in inputs:
        if (not isinstance(item, dict) or set(item) != {"name", "mode", "value", "source"}
                or any(not substantive_note(value) for value in item.values()) or item["name"] in names):
            raise ValueError("核心输入须可复制或有可打开的配套，并绑定原件位置")
        names.add(item["name"])
        value = item["value"]
        present = item["mode"] == "可复制" and value in copyable or item["mode"] == "课内文件" and value in links
        if not present or not cited(item["source"]):
            raise ValueError(f"读者缺少可使用的核心输入 {item['name']}")
    attachments = task["attachments"]
    if not isinstance(attachments, list) or any(not isinstance(row, dict) or set(row) != {"path", "use"}
            or not substantive_note(row.get("path")) or not substantive_note(row.get("use"))
            or row["path"] not in links for row in attachments):
        raise ValueError("读者任务的必要附件须在使用章节有可打开入口和具体用途")
    paths = {row["path"] for row in attachments}
    if (len(paths) != len(attachments) or any(item["mode"] == "课内文件" and item["value"] not in paths for item in inputs)
            or any(path.startswith("配套资料/") and path not in companions for path in paths)):
        raise ValueError("读者任务的核心输入和必要附件须绑定同版可用文件")


def validate_cases(body, cases):
    if not isinstance(cases, list) or not cases:
        raise ValueError("跟做检查需要记录关键操作和原件依据")
    indexed = chapters(body)
    names = set()
    for case in cases:
        goal = case.get("goal", "").strip()
        if not goal or goal in names:
            raise ValueError("每项跟做任务需要有唯一名称")
        names.add(goal)
        content = indexed.get(case.get("chapter"))
        if content is None:
            raise ValueError(f"{goal} 找不到所核验的正文标题")
        for key, label in ITEMS.items():
            phrase = case.get("checks", {}).get(key)
            if not isinstance(phrase, str) or not phrase.strip() or phrase not in content:
                raise ValueError(f"{goal} 的{label}在核验章节中无法定位")
        sources = case.get("sources", [])
        source_text = unescape(content)
        if not sources or any(not isinstance(s, str) or not s.strip() or s not in source_text for s in sources):
            raise ValueError(f"{goal} 的原课时间、页码或单元格在该章节中无法定位")
        figures = {Path(unquote(path)).name for path in IMAGE.findall(content)}
        chosen = case.get("figures", [])
        if any(name not in figures for name in chosen):
            raise ValueError(f"{goal} 缺少核验过的配图")
        if not chosen and not case.get("visual_note", "").strip():
            raise ValueError(f"{goal} 需要记录配图或足以跟做的文字、表格依据")


def snapshot(course, body):
    parent = (course / ENTRY).parent
    images = {}
    for href in dict.fromkeys(IMAGE.findall(body)):
        relative = unquote(href)
        item = (parent / relative).resolve()
        if not item.is_relative_to((parent / "原图").resolve()) or not item.is_file():
            raise ValueError(f"跟做检查找不到课内原图 {relative}")
        images[relative] = sha(item)
    return {"text_sha256": hashlib.sha256(body.encode("utf8")).hexdigest(), "images": images}
