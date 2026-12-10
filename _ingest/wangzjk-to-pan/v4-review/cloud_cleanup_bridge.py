"""Consume the signed readonly calculator in the existing coordinator, never in GET."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock, Thread
from time import monotonic

from cloud_cleanup_candidates import current_candidates, write_candidate_result
from production_events import metadata, production_version
from transfer_requests import publish_record
from transfer_requests import protocol_path, read_record, payload, TASKS


UNKNOWN = {"new_delete_candidates": None, "candidate_evaluation_complete": False,
           "cloud_candidate_state": "not_calculated", "execution_allowed": False}


def preservation_input(projection):
    return {"sync_state": projection.get("sync_state"),
            "objects_available": projection.get("objects_available"),
            "object_groups": {"local_originals": (projection.get("object_groups") or {}).get("local_originals", [])}}


def preservation_reference(workspace, projection):
    """Reuse a bounded content-addressed projection without the small task-record read limit."""
    from cloud_cleanup_candidates import checked_json
    raw = payload(projection)
    if len(raw) > 4_000_000:
        raise ValueError('本地保全投影超出有界读取范围。')
    digest = sha256(raw).hexdigest()
    prefix = '_exchange/codex/cleanup/cloud-candidates/'
    name = 'local-' + digest
    path = protocol_path(workspace, prefix, name)
    ref = {'path': prefix + name + '.json', 'sha256': digest}
    def existing():
        if checked_json(workspace, ref, prefix, 4_000_000) != projection:
            raise ValueError('已有本地保全投影需要对账。')
        return ref
    if path.exists():
        return existing()
    try:
        return publish_record(workspace, prefix, name, projection)
    except (OSError, ValueError):
        # A concurrent immutable publication is reconciled by exact bytes;
        # no second write or relaxed path check is attempted.
        if path.exists():
            return existing()
        raise


class CloudCleanupCoordinator:
    def __init__(self, workspace, *, calculate=current_candidates, advance=None):
        self.workspace = Path(workspace).resolve(strict=True)
        self.calculate = calculate
        self.advance = advance
        self.guard = Lock()
        self.inputs = None
        self.result = None
        self.result_ref = None
        self.output_version = None
        self.worker_guard = Lock()
        self.worker = None
        self.retry_at = None

    def input_version(self, local):
        output = (self.workspace / "_exchange/codex/cleanup/cloud-candidates").as_posix()
        basis = tuple(row for row in production_version(self.workspace, getattr(local, "last_good", None))
                      if row[0] != output)
        pointer = self.workspace / ".runtime/v4-storage-audit/cloud-readback-current.json"
        try:
            if pointer.resolve(strict=True) != pointer or pointer.stat().st_size > 16_384:
                raise ValueError("当前账号依据位置待核对")
            ref = json.loads(pointer.read_bytes())
            path = self.workspace / ref["path"]
            if not path.is_relative_to(self.workspace / "_exchange/dsh/receipts"):
                raise ValueError("当前账号依据位置待核对")
            return basis + (metadata(path),)
        except (OSError, ValueError, KeyError, TypeError):
            return basis + (("current_account", "unavailable"),)

    def basis_version(self, local):
        # Task delivery/receipt events trigger the next tick, but are not
        # permission to relabel a calculation with a different account/batch.
        progress = {str(self.workspace / name).replace('\\', '/') for name in
                    ('.runtime/independent-fact-reviews', '.runtime/v4-dsh-control-dispatches',
                     '_exchange/codex/intake', '_exchange/codex/analysis-handoffs',
                     '_exchange/control/tasks', '_exchange/dsh/receipts')}
        return tuple(row for row in self.input_version(local) if row[0] not in progress)

    def output_current(self):
        return (self.result_ref is None or
                metadata(self.workspace / self.result_ref['path']) == self.output_version)

    def schedule(self, local):
        """One bounded changed-input job; slow DSH notification cannot stall the coordinator."""
        with self.worker_guard:
            if self.worker is not None and self.worker.is_alive():
                return False
            if (self.input_version(local) == self.inputs and self.output_current()
                    and (self.retry_at is None or monotonic() < self.retry_at)):
                return False
            self.worker = Thread(target=self.refresh, args=(local,), daemon=True)
            self.worker.start()
            return True

    def refresh(self, local):
        if not self.guard.acquire(blocking=False):
            return False
        inputs = None
        try:
            if callable(getattr(local, 'get', None)):
                local.get()
            inputs = self.input_version(local)
            if (inputs == self.inputs and self.output_current()
                    and (self.retry_at is None or monotonic() < self.retry_at)):
                return False
            basis = self.basis_version(local)
            # This is the local authority itself, not a request back to this HTTP service.
            projection = preservation_input(local.cleanup_preparation(self.workspace))
            if self.basis_version(local) != basis:
                raise ValueError("本地保全依据更新中，等待下一次核对。")
            projection_ref = preservation_reference(self.workspace, projection)
            result = self.calculate(self.workspace, projection)
            if self.basis_version(local) != basis:
                raise ValueError("账号或本地依据更新中，等待下一次核对。")
            result.update(local_projection_ref=projection_ref, local_projection_sha256=projection_ref["sha256"])
            advance = self.advance
            if advance is None:
                from cloud_cleanup_dispatch import advance_cloud_cleanup
                advance = advance_cloud_cleanup
            result["workflow"] = advance(self.workspace, result)
            if self.basis_version(local) != basis:
                raise ValueError("账号、授权或保全依据在推进期间变化，原结果不作当前依据。")
            # Only a known pre-submission busy reply gets a local retry. Partial
            # scope, rejected notifications and unknown attempts remain fenced.
            from transfer_requests import DISPATCHES
            waiting = False
            for row in result['workflow'].get('entries', []):
                ref = row.get('task_ref') or {}
                if row.get('state') not in ('executable', 'awaiting_dsh_scope') or not isinstance(ref.get('path'), str):
                    continue
                name = Path(ref['path']).stem
                task, actual_ref = read_record(self.workspace, TASKS, name)
                if actual_ref != ref:
                    raise ValueError('待通知任务的版本需要核对。')
                attempt, _ = read_record(self.workspace, DISPATCHES, name, missing=True, suffix='.attempt.json')
                rejected, _ = read_record(self.workspace, DISPATCHES, name + '-notification-rejected', missing=True)
                receipt, _ = read_record(self.workspace, '_exchange/dsh/receipts/', name, missing=True)
                waiting |= attempt is None and rejected is None and receipt is None
            self.retry_at = monotonic() + 60 if waiting else None
            old = {key: value for key, value in (self.result or {}).items() if key != "observed_at"}
            current = {key: value for key, value in result.items() if key != "observed_at"}
            output_changed = (self.result_ref is not None and
                              metadata(self.workspace / self.result_ref['path']) != self.output_version)
            if current != old or output_changed:
                target = write_candidate_result(self.workspace, result)
                self.result_ref = {"path": target.relative_to(self.workspace).as_posix(),
                                   "sha256": sha256(target.read_bytes()).hexdigest()}
                self.result = result
                self.output_version = metadata(target)
            # Own task publication may cause one additional cheap tick. A
            # receipt that arrives during advance must still be consumed then.
            self.inputs = inputs
            return current != old or output_changed
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
            self.result = {**UNKNOWN, "cloud_candidate_state": "needs_evidence",
                           "reason": str(error), "entries": []}
            self.result_ref = None
            self.retry_at = None
            self.inputs = inputs
            return False
        finally:
            self.guard.release()

    def view(self, local):
        # A changed account or preservation basis invalidates the display immediately.
        # GET does not calculate, publish, notify DSH or perform cloud actions.
        if self.result is None or self.input_version(local) != self.inputs or not self.output_current():
            return {**UNKNOWN, "cloud_candidate_state": "refresh_pending", "cloud_cleanup": None,
                    "cloud_basis_current": False}
        result = deepcopy(self.result)
        workflow = result.get("workflow") or {}
        return {"new_delete_candidates": workflow.get("new_delete_candidates", result.get("new_delete_candidates")),
                "candidate_evaluation_complete": workflow.get("candidate_evaluation_complete", result.get("candidate_evaluation_complete", False)),
                "execution_allowed": False, "cloud_candidate_state": workflow.get("state", "needs_evidence"),
                "cloud_basis_current": self.result_ref is not None,
                "cloud_cleanup": result, "cloud_candidate_result_ref": deepcopy(self.result_ref)}

    def blocked_reacquisitions(self, resource_versions, local):
        """Consume exact permanent identities before creating a new transport request.

        Existing requests are returned by their caller first.  This never uses
        names, another account, or a changed/unknown local preservation result.
        """
        namespace, target = self.current_account()
        from cloud_cleanup_dispatch import processed_cloud_identity, current_local_object, digest
        from cloud_cleanup_candidates import checked_json
        prefix = '_exchange/codex/cleanup/cloud-candidates/' + namespace + '/'
        directory = protocol_path(self.workspace, prefix, 'unused').parent
        paths = sorted(directory.glob('processed-*.json'))
        if len(paths) > 2048:
            raise ValueError('当前账号的处理记录超出有界核对范围。')
        blocked = []
        for path in paths:
            record, _ = read_record(self.workspace, prefix, path.stem)
            core = record.get('candidate_identity') or {}
            version = core.get('resource_version_id')
            if version not in resource_versions:
                continue
            if core.get('account_namespace') != namespace or core.get('target') != target:
                raise ValueError('已有处理记录的账号或目录身份需要核对。')
            saved = processed_cloud_identity(self.workspace, account_namespace=namespace,
                target=target, cloud_root_id=core.get('cloud_root_id'),
                resource_version_id=version, project_id=core.get('project_id'))
            if saved is None:
                raise ValueError('该版本已有处理记录，但原回收依据尚不能核实。')
            core = saved['candidate_identity']
            action, _ = read_record(self.workspace, TASKS, saved['original_operation_id'])
            projection = checked_json(self.workspace, action['inputs']['local_projection_ref'],
                                      '_exchange/codex/cleanup/cloud-candidates/', 4_000_000)
            try:
                current = current_local_object(self.workspace, projection, core)
                if digest(current) == core['local_preservation_sha256']:
                    blocked.append(version)
                else:
                    raise ValueError('本地保全版本需要核对。')
            except (OSError, ValueError, KeyError, TypeError, RuntimeError):
                if not self.known_local_gap(projection, core):
                    raise ValueError('该版本的本地保全需要先对账，保留原申请。') from None
        if self.current_account() != (namespace, target):
            raise ValueError('核对期间账号或目录已变化，请保留原申请。')
        return blocked

    def current_account(self):
        """Read the existing current-account authority, not the optional warm cache."""
        from cloud_cleanup_candidates import account_namespace, checked_json
        pointer = self.workspace / '.runtime/v4-storage-audit/cloud-readback-current.json'
        if pointer.resolve(strict=True) != pointer or pointer.stat().st_size > 16_384:
            raise ValueError('当前账号依据需要核对。')
        ref = json.loads(pointer.read_bytes())
        receipt = checked_json(self.workspace, ref, '_exchange/dsh/receipts', 1_000_000)
        if (receipt.get('record_type') != 'dsh_receipt' or receipt.get('producer') != 'dsh'
                or receipt.get('state') not in ('ready_for_review', 'needs_followup')
                or receipt.get('execution_allowed') is not False or receipt.get('authorization_ref') is not None):
            raise ValueError('当前账号只读依据需要核对。')
        current = receipt['result']['dedicated_storage_readback']
        if (current.get('account_logged_in') is not True or current.get('target_verified') is not True
                or current.get('current_official_challenge_visible') is not False):
            raise ValueError('当前网盘账号或目录需要核对。')
        return account_namespace(current), current['target']

    def known_local_gap(self, projection, core):
        """An observed missing formal body permits recovery; an edit alone does not."""
        from cleanup_projection import PROJECT_FOLDER, checked_receipt, exact_path
        rows = [row for row in (projection.get('object_groups') or {}).get('local_originals', [])
                if row.get('project_id') == core['project_id'] and row.get('resource_version_id') == core['resource_version_id']]
        if len(rows) != 1:
            return False
        try:
            _, scope = checked_receipt(self.workspace, self.workspace / rows[0]['evidence'], PROJECT_FOLDER)
            basis = scope['basis']
            entry = exact_path(self.workspace, basis['entry'], 'file', allow_missing=True)
            if not entry.exists():
                return True
            if entry.stat().st_size > 12_000_000:
                return False
            # A new approved edition or a personal edit is not evidence that
            # the old source must be acquired again. Preserve it for reconcile.
            return False
        except (OSError, ValueError, KeyError, TypeError):
            return False
