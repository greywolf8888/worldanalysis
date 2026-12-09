"""Bind an opt-in reader edit to its unchanged, reviewed course publication."""
from datetime import datetime
from pathlib import PurePosixPath
import re
from urllib.parse import unquote

from course_companions import companion_hashes, image_outputs
from project import ENTRY, copy_file, local_child, put, read, sha
from reader_review import COMMENT, IMAGE, chapters, markdown_segments


PARENT = "publication_sha256"
READER = "sha256"
REVIEW = "reader_review_sha256"
FOLDER = "reader-revisions"
HEX = re.compile(r"[a-f0-9]{64}")
SOURCE_APPENDIX = re.compile(r"^\s*>\s*\[!info\][+-]?\s*原课与配套资料\s*$", re.M)


def revision_paths(project, binding):
    if (not isinstance(binding, dict) or set(binding) != {PARENT, READER, REVIEW} or any(
            not isinstance(value, str) or not HEX.fullmatch(value) for value in binding.values())):
        raise ValueError("阅读精修版身份记录不完整")
    directory = local_child(project.ledger, f"{FOLDER}/{binding[PARENT]}/{binding[READER]}")
    return local_child(directory, "正文.md"), local_child(directory, "独立核验.json")


def selection_path(project, publication):
    return local_child(project.ledger, f"{FOLDER}/{publication['outputs'][ENTRY.as_posix()]}/选择.json")


def state_binding(state):
    return {key: state[key] for key in (PARENT, READER, REVIEW)} if PARENT in state else None


def validate(project, publication, body_path, review_path, binding):
    revision_paths(project, binding)
    if binding[PARENT] != publication["outputs"][ENTRY.as_posix()] or binding[READER] == binding[PARENT]:
        raise ValueError("阅读精修的父版与当前已签收正文不一致")
    if sha(body_path) != binding[READER] or sha(review_path) != binding[REVIEW]:
        raise ValueError("阅读精修正文或具名回执已改变")
    receipt = read(review_path)
    if not isinstance(receipt, dict) or not isinstance(receipt.get("reviewer"), dict):
        raise ValueError("阅读精修缺少具名核验身份")
    signer = receipt["reviewer"]
    expected = (publication.get("review", {}).get("independent_fact_review") or {}).get("reviewer", {})
    try:
        stamp = datetime.fromisoformat(signer.get("reviewed_at", ""))
    except (TypeError, ValueError) as error:
        raise ValueError("阅读精修需具名独立核验及带时区的核验时间") from error
    if (receipt.get("schema_version") != 1 or receipt.get("record_type") != "course_reader_revision_review"
            or receipt.get("parent_body_sha256") != binding[PARENT]
            or receipt.get("reader_body_sha256") != binding[READER] or receipt.get("decision") != "通过"
            or signer.get("role") != "测试agent" or not signer.get("thread_id")
            or signer["thread_id"] != expected.get("thread_id") or stamp.utcoffset() is None
            or not isinstance(receipt.get("review_note"), str) or not receipt["review_note"].strip()):
        raise ValueError("阅读精修缺少原课程具名测试角色的同父版、同正文通过记录")
    body = body_path.read_bytes().decode("utf-8")
    if (not body.startswith("# ") or not chapters(body)
            or any(COMMENT.search(part) or SOURCE_APPENDIX.search(part)
                   for code, part in markdown_segments(body) if not code)):
        raise ValueError("阅读精修正文须可按章节阅读，并移除课内出处注释和旧来源附录")
    companion_expected = publication.get("review", {}).get("snapshot", {}).get("companions", {})
    if companion_hashes(project.folder, body) != companion_expected:
        raise ValueError("阅读精修须保留已验收的同版配套入口及其字节")
    figures = {(PurePosixPath(ENTRY.parent.as_posix()) / unquote(link)).as_posix()
               for code, part in markdown_segments(body) if not code for link in IMAGE.findall(part)}
    if figures != set(image_outputs(publication)):
        raise ValueError("阅读精修须保留已验收的同版配图")
    return body


def load(project, publication, binding):
    body_path, review_path = revision_paths(project, binding)
    return body_path, validate(project, publication, body_path, review_path, binding)


def pick(project, publication, reader_revision):
    """Resolve a new approval or the saved selection for this exact publication."""
    if reader_revision:
        body_path, review_path = reader_revision
        binding = {PARENT: publication["outputs"][ENTRY.as_posix()],
                   READER: sha(body_path), REVIEW: sha(review_path)}
        return binding, body_path, validate(project, publication, body_path, review_path, binding)
    selector = selection_path(project, publication)
    if selector.is_file():
        binding = read(selector)
        return binding, *load(project, publication, binding)
    return None, project.entry, publication["body"]


def save(project, publication, binding, reader_revision):
    body, review = revision_paths(project, binding)
    if (body.exists() and sha(body) != binding[READER]) or (review.exists() and sha(review) != binding[REVIEW]):
        raise ValueError("同一阅读精修正文已有不同的归档核验记录")
    copy_file(reader_revision[0], body, binding[READER])
    copy_file(reader_revision[1], review, binding[REVIEW])
    # Persist the verified selection before writing the live note so deliver can resume an interrupted update.
    put(selection_path(project, publication), binding)
    return body
