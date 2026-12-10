"""Prepare account-scoped cloud candidates from existing receipts; never mutate cloud data."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re


HEX = re.compile(r"[a-f0-9]{64}\Z")
EMPTY = sha256(b"").hexdigest()
ERRORS = (OSError, ValueError, TypeError, KeyError)


def checked_json(workspace, reference, parent, maximum=4_000_000):
    path = workspace / reference["path"]
    if (not path.is_relative_to(workspace / parent) or path.resolve(strict=True) != path
            or not path.is_file() or path.stat().st_size > maximum):
        raise ValueError("清理依据位置待核对")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != reference["sha256"]:
        raise ValueError("清理依据已变化")
    return json.loads(raw.decode("utf-8-sig"))


def account_namespace(current):
    identity = current.get("account_id_sha256")
    if isinstance(identity, str) and HEX.fullmatch(identity) and identity != EMPTY:
        return "uid-" + identity
    reference = (current.get("account_evidence") or {}).get("account_reference") or {}
    fingerprint = reference.get("sha256")
    source = reference.get("source") or {}
    if (reference.get("kind") == "official_username" and isinstance(fingerprint, str)
            and HEX.fullmatch(fingerprint) and fingerprint != EMPTY
            and source.get("origin") == "https://passport.baidu.com"
            and source.get("field_label") == "用户名"):
        return "username-" + fingerprint
    raise ValueError("当前账号身份待核对")


def downloaded_mothers(workspace):
    """Only use exact whole-folder receipt/authorization bindings, never title matches."""
    paths = sorted((workspace / "_exchange/dsh/download-receipts").glob("*.json"))
    if len(paths) > 2048:
        raise ValueError("下载回证超出本次有界读取范围")
    for path in paths:
        try:
            if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 4_000_000:
                continue
            receipt = checked_json(workspace, {"path": path.relative_to(workspace).as_posix(),
                "sha256": sha256(path.read_bytes()).hexdigest()}, "_exchange/dsh/download-receipts")
            auth = checked_json(workspace, receipt["authorization_ref"], "_exchange/control/download-authorizations")
            transfer = receipt["client_transfer"]
            scope = auth["download_readback_scope"]
            if (receipt.get("record_type") != "dsh_download_receipt" or receipt.get("producer") != "dsh"
                    or receipt.get("acquisition_scope") != "project_folder"
                    or auth.get("authorized_task_id") != receipt.get("task_id")
                    or auth.get("operation") != "one_bounded_normal_baidu_ui_download"
                    or auth.get("confirmation_actor") != "user" or auth.get("state") != "confirmed"
                    or transfer.get("state") != "complete" or transfer.get("scope") != "whole_project_folder"
                    or transfer.get("target_root_id") != scope.get("target_root_id")
                    or transfer.get("account_ref") != auth.get("client_account_ref")
                    or transfer.get("output_folder") != auth.get("output_folder")):
                continue
            account = checked_json(workspace, auth["client_account_ref"], "_exchange/control/decisions")
            account_receipt = checked_json(workspace, account["official_receipt_ref"], "_exchange/dsh/receipts")
            prior = account_receipt["result"]["dedicated_transfer_readback"]
            try:
                namespace = account_namespace(prior)
            except ValueError:
                namespace = None
            yield {"cloud_root_id": scope["target_root_id"], "target": scope["target"],
                "account_namespace": namespace,
                "resource_version_id": scope["resource_version_id"], "source": auth["output_folder"],
                "evidence": {"path": path.relative_to(workspace).as_posix(),
                             "sha256": sha256(path.read_bytes()).hexdigest()}}
        except ERRORS:
            continue


def evaluate(workspace, projection, current, current_ref, mothers):
    """A candidate is only a local preservation handoff, never permission to delete."""
    namespace = account_namespace(current)
    children = current.get("direct_children")
    if (projection.get("sync_state") != "live" or projection.get("objects_available") is not True
            or current.get("target_verified") is not True or current.get("account_logged_in") is not True
            or current.get("current_official_challenge_visible") is not False
            or current.get("listing_complete") is not True or not isinstance(children, list)
            or current.get("cloud_submissions") != 0):
        raise ValueError("当前账号或正式本地状态尚不可用于候选计算")
    ids = [row.get("target_id") for row in children]
    if any(not isinstance(key, str) or not key.isdecimal() for key in ids) or len(ids) != len(set(ids)):
        raise ValueError("当前母项身份不唯一")
    originals = (projection.get("object_groups") or {}).get("local_originals") or []
    results = []
    for child in children:
        key = child["target_id"]
        matches = [row for row in mothers if row["cloud_root_id"] == key and row["target"] == current["target"]
                   and row.get("account_namespace") == namespace]
        unique = {(row["resource_version_id"], row["source"]) for row in matches}
        row = {"cloud_root_id": key, "state": "needs_identity", "local_candidate": False,
               "cloud_deletion_authorized": False, "reason": "该母项尚未对应到唯一同版实收。"}
        if child.get("is_dir") is False:
            row.update(state="retain", reason="直属非项目母目录资料继续保留。")
        elif child.get("is_dir") is True and len(unique) == 1:
            mother = matches[0]
            source = (workspace / mother["source"]).as_posix()
            local = [item for item in originals if item.get("resource_version_id") == mother["resource_version_id"]
                     and item.get("object") == source]
            if len(local) == 1:
                item = local[0]
                ready = (item.get("state") == "recycled" and item.get("authorization_state") == "verified_prior_scope"
                         and bool(item.get("evidence")) and len(item.get("retained") or []) >= 2)
                row.update(project_id=item["project_id"], resource_version_id=mother["resource_version_id"],
                    transport_evidence=mother["evidence"], local_candidate=ready,
                    state="awaiting_dsh_scope" if ready else "retain",
                    reason="本地保全已读回，等待DSH核当前同版全母项及独立云端授权。" if ready
                           else "当前项目尚未通过完整母目录保全和本地处理门禁，原件保留。")
        results.append(row)
    candidates = [row for row in results if row["local_candidate"]]
    complete = not any(row["state"] == "needs_identity" for row in results)
    return {"schema_version": 1, "record_type": "account_scoped_cloud_cleanup_candidates",
        "observed_at": datetime.now(timezone.utc).isoformat(), "account_namespace": namespace,
        "cloud_observed_at": current["observed_at"], "account_readback": current_ref,
        "target": current["target"], "evaluated_mothers": len(results), "local_candidate_count": len(candidates),
        "candidate_evaluation_complete": complete and not candidates,
        "new_delete_candidates": 0 if complete and not candidates else None,
        "needs_identity_count": sum(row["state"] == "needs_identity" for row in results),
        "retained_count": sum(row["state"] == "retain" for row in results), "entries": results,
        "execution_allowed": False, "automatic_cloud_execution_implemented": False,
        "boundary": "账号独立的本地保全候选计算；不继承运输授权作为删除授权，不核云端内部变更，不执行删除。"}


def current_candidates(workspace, projection):
    workspace = Path(workspace).resolve(strict=True)
    pointer = workspace / ".runtime/v4-storage-audit/cloud-readback-current.json"
    reference = json.loads(pointer.read_text(encoding="utf-8-sig"))
    receipt = checked_json(workspace, reference, "_exchange/dsh/receipts", 1_000_000)
    # A partial identity readback can identify missing prerequisites; it cannot authorize a course action.
    if (receipt.get("record_type") != "dsh_receipt" or receipt.get("producer") != "dsh"
            or receipt.get("state") not in ("ready_for_review", "needs_followup")
            or receipt.get("execution_allowed") is not False or receipt.get("authorization_ref") is not None):
        raise ValueError("当前账号只读回证状态待核对")
    current = receipt["result"]["dedicated_storage_readback"]
    return evaluate(workspace, projection, current, reference, list(downloaded_mothers(workspace)))


def write_candidate_result(workspace, result):
    """Reject redirected output before creating even an empty account directory."""
    import os
    from tempfile import NamedTemporaryFile

    workspace = Path(workspace).resolve(strict=True)
    namespace = result["account_namespace"]
    if not re.fullmatch(r"(?:uid|username)-[a-f0-9]{64}", namespace):
        raise ValueError("候选账号存储身份无效")
    output = workspace
    for part in ("_exchange", "codex", "cleanup", "cloud-candidates", namespace):
        output = output / part
        if (output.is_symlink() or output.is_junction() or output.resolve(strict=False) != output
                or output.exists() and not output.is_dir()):
            raise ValueError("候选存储位置不得重定向")
    target = output / "current.json"
    if target.is_symlink() or target.is_junction() or target.exists() and not target.is_file():
        raise ValueError("候选结果位置不得重定向")
    output.mkdir(parents=True, exist_ok=True)
    if output.resolve(strict=True) != output:
        raise ValueError("候选存储位置不得重定向")
    temporary = None
    try:
        with NamedTemporaryFile(dir=output, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        if temporary.resolve(strict=True).parent != output or output.resolve(strict=True) != output:
            raise ValueError("候选存储位置在写入期间变化")
        os.replace(temporary, target)
    finally:
        if temporary is not None and temporary.resolve(strict=False).is_relative_to(workspace):
            temporary.unlink(missing_ok=True)
    return target


def main():
    import argparse
    from urllib.request import urlopen

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    workspace = args.workspace.resolve(strict=True)
    # The existing local service supplies the authoritative preservation projection.
    with urlopen("http://127.0.0.1:8772/api/cleanup-readiness", timeout=30) as response:
        raw = response.read(4_000_001)
    if len(raw) > 4_000_000:
        raise ValueError("正式本地投影超出候选读取预算")
    result = current_candidates(workspace, json.loads(raw))
    result["local_projection_sha256"] = sha256(raw).hexdigest()
    write_candidate_result(workspace, result)
    print(json.dumps({key: result[key] for key in ("observed_at", "cloud_observed_at", "evaluated_mothers",
        "local_candidate_count", "new_delete_candidates", "needs_identity_count", "execution_allowed")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
