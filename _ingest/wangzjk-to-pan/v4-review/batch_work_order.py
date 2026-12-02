"""Validate the user's explicit order for one frozen local website batch."""
from datetime import datetime, timezone
from pathlib import Path
import re

from confirm_gate import stamp


USER_EVENT = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
OPERATIONS = ("transfer_project_folder", "download_project_folder")


def verify_work_order(workspace, request_ref, record, rank, *, operation=OPERATIONS[0]):
    from transfer_requests import REQUESTS, read_record, require

    request_id = Path(request_ref["path"]).stem
    request, pinned = read_record(workspace, REQUESTS, request_id)
    name = request_id + "-user-work-order"
    require(isinstance(record, dict) and request_ref == pinned
            and request.get("record_id") == request_id and request.get("transport_first") is True
            and type(rank) is int and 1 <= rank <= len(request["items"])
            and request["items"][rank - 1].get("item_rank") == rank, "用户委托与本批资料顺位不符。")
    fields = ("user_thread_id", "user_turn_id", "user_message_id")
    require(record == {"schema_version": 1, "record_type": "user_batch_acquisition_order", "producer": "codex-control",
                       "record_id": name, "request_ref": request_ref, "execution_allowed": False,
                       "confirmed_at": record.get("confirmed_at"), "operations": list(OPERATIONS),
                       "confirmation_actor": "user", "confirmation_channel": "codex_direct_user_work_order",
                       **{key: record.get(key) for key in fields}}
            and type(record["schema_version"]) is int and record["execution_allowed"] is False
            and all(isinstance(record[key], str) and USER_EVENT.fullmatch(record[key]) for key in fields)
            and operation in OPERATIONS, "缺少用户对原批次的明确办理委托。")
    authorized_at = stamp(record["confirmed_at"])
    saved_at = stamp(request["observed_at"])
    require(authorized_at is not None and saved_at is not None
            and authorized_at <= saved_at <= datetime.now(timezone.utc), "用户委托与原申请时间不符。")
    return "codex_user_batch_order:" + name


def validate_user_batch_order(workspace, request_ref, order_ref, rank, *, operation=OPERATIONS[0]):
    from transfer_requests import DECISIONS, read_record, require

    name = Path(request_ref["path"]).stem + "-user-work-order"
    stored, observed = read_record(workspace, DECISIONS, name)
    require(observed == order_ref, "原批次的用户委托已变化。")
    return verify_work_order(workspace, request_ref, stored, rank, operation=operation)


def register_user_batch_order(workspace, request_ref, *, user_thread_id, user_turn_id, user_message_id,
                              confirmed_at):
    """Persist the actual user turn for a request already checked by the operator."""
    from transfer_requests import DECISIONS, publish_record

    identifier = Path(request_ref["path"]).stem + "-user-work-order"
    record = {"schema_version": 1, "record_type": "user_batch_acquisition_order", "producer": "codex-control",
              "record_id": identifier, "request_ref": request_ref, "execution_allowed": False,
              "confirmed_at": confirmed_at, "operations": list(OPERATIONS), "confirmation_actor": "user",
              "confirmation_channel": "codex_direct_user_work_order", "user_thread_id": user_thread_id,
              "user_turn_id": user_turn_id, "user_message_id": user_message_id}
    verify_work_order(workspace, request_ref, record, 1)
    return publish_record(workspace, DECISIONS, identifier, record)
