"""Cheap versions of already registered production inputs; no scans or model work."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path


def metadata(path):
    try:
        if path.resolve(strict=False) != path or path.is_symlink() or path.is_junction():
            return (path.as_posix(), "redirected")
        stat = path.stat()
        return (path.as_posix(), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return (path.as_posix(), "unavailable")


def projection_version(workspace, data=None):
    """Watch exact manifests from the last authoritative projection, never source media."""
    workspace = Path(workspace).resolve()
    paths = {workspace / "整理结果/.course-dispatch/分类索引.json",
             workspace / "整理结果/.course-dispatch/历史教材关联.json"}
    for category in (data or {}).get("categories", []):
        for key in ("manifest", "date_index"):
            ref = category.get(key)
            if isinstance(ref, dict) and isinstance(ref.get("path"), str):
                path = Path(ref["path"])
                if path.is_absolute() and path.is_relative_to(workspace) and path.suffix.lower() == ".json":
                    paths.add(path)
    return tuple(metadata(path) for path in sorted(paths))


def production_version(workspace, data=None):
    workspace = Path(workspace).resolve()
    names = ("整理结果/生产控制/上线状态.json",
             ".runtime/v4-storage-audit/cloud-readback-current.json",
             ".runtime/v4-storage-audit/space-state.json",
             ".runtime/independent-fact-reviews", "_exchange/codex/intake",
             ".runtime/v4-dsh-control-dispatches",
             "_exchange/codex/analysis-handoffs", "_exchange/codex/cleanup/cloud-candidates",
             "_exchange/control/tasks", "_exchange/control/decisions",
             "_exchange/control/download-authorizations", "_exchange/dsh/receipts",
             "_exchange/dsh/download-receipts", "_ingest/wangzjk-to-pan/state/workspace-path-versions.json")
    return projection_version(workspace, data) + tuple(metadata(workspace / name) for name in names)


class ProductionVersion:
    def __init__(self, workspace):
        self.workspace = workspace
        self.version = None
        self.observed_at = None

    def read(self, data=None, *, extra=None):
        version = sha256(json.dumps((production_version(self.workspace, data), extra),
                                    ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        if version != self.version:
            self.version = version
            self.observed_at = datetime.now(timezone.utc).isoformat()
        return {"version": self.version, "observed_at": self.observed_at, "state": "observed"}
