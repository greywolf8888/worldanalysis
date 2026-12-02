"""Verify locally pinned archives for interrupted official download handoffs."""

import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import re
from unicodedata import normalize

from dsh_readback_reconcile import DISPATCHES, LINE_LIMIT, HISTORY_LIMIT, SHA, UUID
from dsh_readback_reconcile import file_history, read_record, require, timestamp


DOWNLOAD_ID = re.compile(r"download-[a-f0-9]{40}")
OBJECT_ID = re.compile(r"[0-9]{1,24}")
TOOLBAR = ".wp-s-core-pan__header-tool-bar--action .is-header-tool button[title='下载']"
CHECKED_ROWS = ".wp-s-pan-table__body-row:has(.u-checkbox.is-checked),.wp-s-pan-table__body-row:has(input[type=checkbox]:checked)"
EVENT_ROLES = (
    "delivery", "reserve_call", "reserve_result", "initial_call", "initial_result",
    "batch_call", "batch_result", "guard_call", "guard_result", "modal_call", "modal_result",
    "post_click_call", "post_click_result", "original_final", "original_end",
    "readonly_request", "window_call", "window_result", "history_call", "history_result",
    "web_call", "web_result", "panel_call", "panel_result", "readonly_final", "readonly_end",
)


def _text(message, *, allow_reasoning=False):
    content = message.get("content")
    require(isinstance(content, list) and all(isinstance(block, dict) for block in content),
            "会话记录的正文形态与原操作不符")
    if allow_reasoning:
        content = [block for block in content if block.get("type") != "reasoning"]
    require(len(content) == 1
            and content[0].get("type") == "text" and isinstance(content[0].get("text"), str),
            "会话记录的正文形态与原操作不符")
    return content[0]["text"]


def _args(event):
    arguments = event["data"].get("arguments")
    require(isinstance(arguments, str), "工具入参记录格式无效")
    value = json.loads(arguments)
    require(isinstance(value, dict), "工具入参记录格式无效")
    return value


def _tool_pair(events, name, kind, turn):
    call, result = events[name + "_call"], events[name + "_result"]
    invoked, reported = call["data"], result["data"]
    message = reported.get("message") or {}
    require(call["type"] == "tool/call" and result["type"] == "tool/result"
            and invoked.get("turn") == reported.get("turn") == turn and invoked.get("name") == kind
            and isinstance(invoked.get("callId"), str) and invoked["callId"]
            and message.get("toolCallId") == invoked["callId"] and message.get("isError") is False,
            "原宿主工具调用及结果不匹配")
    return _args(call), _text(message)


def _result(text, *, lead="", tail=""):
    value = text.replace("\r", "").strip()
    require(value.startswith(lead), "原工具记录没有预期的结构化结果")
    value = value[len(lead):]
    result, end = json.JSONDecoder().raw_decode(value)
    require(isinstance(result, dict) and value[end:].strip() == tail, "原工具记录结果及退出状态不符")
    return result


def _facts(value, expected):
    return all(type(value.get(key)) is type(wanted) and value[key] == wanted for key, wanted in expected.items())


def _read_events(source, workspace, session, sequences, *, raw_span=None):
    from compression import zstd

    by_seq = {seq: role for role, seq in sequences.items()}
    events, refs, actions = {}, {}, []
    first, last = min(by_seq), max(by_seq)
    with zstd.open(source, "rb") as stream:
        raw = stream.readline(LINE_LIMIT + 1)
        require(len(raw) <= LINE_LIMIT and raw.endswith(b"\n"), "专用会话档案头不完整")
        header = json.loads(raw)
        require(header.get("type") == "session" and header.get("id") == session
                and isinstance(header.get("cwd"), str) and Path(header["cwd"]) == workspace,
                "专用档案的会话或项目不同")
        previous, scanned = -1, len(raw)
        while raw := stream.readline(LINE_LIMIT + 1):
            scanned += len(raw)
            require(len(raw) <= LINE_LIMIT and scanned <= HISTORY_LIMIT and raw.endswith(b"\n"),
                    "专用会话历史记录超限或不完整")
            event = json.loads(raw)
            seq = event.get("seq")
            require(type(seq) is int and seq > previous and type(event.get("time")) is int,
                    "专用会话记录顺序无效")
            previous = seq
            if seq in by_seq:
                role = by_seq[seq]
                events[role] = event
                refs[role] = {"seq": seq, "sha256": sha256(raw).hexdigest()}
                if raw_span is not None:
                    raw_span.update(raw)
            if first < seq < last and event.get("type") == "tool/call":
                actions.append(event)
            if seq >= last:
                break
    require(events.keys() == sequences.keys(), "缺少原下载事件或后续只读对账")
    return events, refs, actions


def _verify_incident_actions(actions, sequences, task_id):
    expected = {sequences[role]: name for role, name in (
        ("reserve_call", "pwsh"), ("initial_call", "dsh_browser_execute"), ("batch_call", "dsh_browser_do"),
        ("guard_call", "pwsh"), ("modal_call", "pwsh"), ("post_click_call", "dsh_browser_execute"),
        ("window_call", "pwsh"), ("history_call", "dsh_browser_history"), ("web_call", "dsh_browser_execute"),
        ("panel_call", "pwsh"),
    )}
    known_reads = {"skill", "ops_discover_tools", "ops_read_files", "ops_glob", "ops_inspect_local_file",
                   "dsh_browser_switch_tab", "dsh_browser_doctor", "dsh_browser_history"}
    for action in actions:
        seq, name = action["seq"], action["data"].get("name")
        if seq in expected:
            require(name == expected[seq], "指定的原宿主调用与事件身份不同")
        elif name == "pwsh":
            command = _args(action).get("command", "")
            prefix = r"& '[A-Za-z]:/[^'\r\n]+/python\.exe' -B -X utf8 _tools/dsh_dedicated\.py "
            require((seq < sequences["original_final"] and re.fullmatch(
                        prefix + "download-folder-space " + task_id, command.strip()))
                    or (seq > sequences["readonly_request"] and re.fullmatch(
                        prefix + "focus-official-download-client", command.strip())),
                    "专用会话存在未核定的客户端命令")
        elif name == "dsh_browser_dialog":
            arguments = _args(action)
            require(set(arguments) == {"limit"} and type(arguments["limit"]) is int,
                    "专用会话存在未核定的对话框动作")
        else:
            require(name in known_reads, "专用会话存在额外未核定的下载动作")


def _rows_checked(old, current, mother, parent, initial, batch, history):
    def checkbox(object_id):
        return f"tr[data-id='{object_id}'] td.wp-s-pan-table__body-row--checkbox-block"

    def official_context(script):
        return all(token in script for token in ("location.origin==='https://pan.baidu.com'",
                                                  "location.pathname==='/disk/main'",
                                                  f"q.get('path')==='{parent}'", CHECKED_ROWS))

    initial_args, initial_result = initial
    script = initial_args.get("script", "")
    require(official_context(script) and f'tr[data-id="{current}"]' in script and mother in script
            and f"only_prior_mother_selected:selected.length===1&&selected[0].dataset.id==='{old}'" in script
            and _facts(_result(initial_result, lead="Result: "), {
                "atTarget": True, "exactMother": True, "gate": False, "logged": True,
                "only_current_mother_selected": False, "only_prior_mother_selected": True, "selected_count": 1}),
            "初始官方界面未证明只选中前一母项")
    batch_args, batch_result = batch
    steps = batch_args.get("steps")
    require(batch_args.get("autoDismiss") is False and isinstance(steps, list) and len(steps) == 6,
            "原官网下载动作没有完整的六步边界")
    for index, selector in ((1, checkbox(old)), (3, checkbox(current)), (5, TOOLBAR)):
        require(steps[index] == {"tap": {"target": {"by": "css", "value": selector}}},
                "原官网下载点击控件和顺序不同")
    checks = []
    for index in (0, 2, 4):
        entry = steps[index]
        require(isinstance(entry, dict) and set(entry) == {"check"} and isinstance(entry["check"], dict)
                and set(entry["check"]) == {"js"} and isinstance(entry["check"]["js"], str)
                and official_context(entry["check"]["js"]), "原官网下载缺少确切的官方父层界面检查")
        checks.append(entry["check"]["js"])
    require(f"s.length===1&&s[0].dataset.id==='{old}'" in checks[0]
            and f"!document.querySelector('{CHECKED_ROWS}')" in checks[1]
            and f'tr[data-id="{current}"]' in checks[1] and mother in checks[1]
            and f"s.length===1&&s[0].dataset.id==='{current}'&&b.length===1" in checks[2]
            and TOOLBAR.replace("'下载'", '"下载"') in checks[2],
            "六步动作未绑定原选中项、零选择和仅当前项")
    require(batch_result.strip().splitlines() == ["6/6 steps done.", "  1 check: 1 check(s) passed",
            "  2 tap: ok", "  3 check: 1 check(s) passed", "  4 tap: ok", "  5 check: 1 check(s) passed", "  6 tap: ok"],
            "六步官网动作未全部正常返回")
    history_args, history_result = history
    clicks = [(int(number), selector) for number, selector in re.findall(
        r'^#(\d+) click ok \{"target":\{"by":"css","value":"([^"\n]+)"\}\}$', history_result, re.M)]
    require(history_args == {"verbose": True} and len(clicks) == 3
            and [selector for _, selector in clicks] == [checkbox(old), checkbox(current), TOOLBAR]
            and clicks[1][0] == clicks[0][0] + 2 and clicks[2][0] == clicks[1][0] + 2,
            "浏览器独立历史未证实本轮仅一次普通下载点击")
    return clicks[-1][0]


def _wrong_modal(guard, modal, client, old_name_prefix, mother):
    guard_args, stopped = guard
    guarded = guard_args.get("command", "")
    outcome = _result(stopped, tail="[exit code: 1]")
    handle = outcome.get("original_dialog")
    require(type(handle) is int and handle > 0
            and _facts(outcome, {"stage": "identify_original_dialog", "error": "原弹窗母项标题未得到确证",
                                 "original_dialog_visible": True})
            and all(key in guarded for key in (client["binary_sha256"], client["ui_binary_sha256"],
                    "stage='identify_original_dialog'", "原弹窗母项标题未得到确证",
                    "r,im,rr=capture()", "stage='choose_version_parent_once'", "stage='confirmation_sending_once'"))
            and guarded.index("r,im,rr=capture()") < guarded.index("stage='choose_version_parent_once'")
            < guarded.index("stage='confirmation_sending_once'"), "原确认执行未明确停在首个母项核对")
    modal_args, modal_text = modal
    capture = modal_args.get("command", "")
    actual = _result(modal_text)
    require(actual.get("dialog") == handle and f"h={handle};" in capture
            and all(key in capture for key in ("c=windows_client()", str(client["pid"]), client["window"],
                    client["ui_binary_sha256"][:8], "g.GetForegroundWindow()==h",
                    "p.GetWindowThreadProcessId(h)[1]==c['pid']", "g.GetWindow(h,k.GW_OWNER)==int(c['window'])",
                    "ImageGrab.grab", "_capture_transfer_window")),
            "错项弹窗未证实来自同一验签客户端")
    reads = actual.get("relevant_reads")
    require(isinstance(reads, list) and all(isinstance(row, list) and len(row) == 6
            and isinstance(row[4], str) and type(row[5]) in (int, float) for row in reads),
            "签名客户端的原 OCR 记录格式无效")
    old_sources = {row[0] for row in reads if row[4].startswith(old_name_prefix) and row[5] >= .80}
    require(old_sources == {"screen", "window"} and not any(row[4].startswith(mother[:16]) for row in reads),
            "双重签名画面未明确显示前一母项，或仍可能是当前母项")


def validate_original_handoff_incident(workspace, *, task_id, old_target_id, old_name_prefix, original_event_seqs):
    """Return only the original evidence references. This does not authorize a retry."""
    require(isinstance(task_id, str) and DOWNLOAD_ID.fullmatch(task_id)
            and isinstance(old_target_id, str) and OBJECT_ID.fullmatch(old_target_id)
            and isinstance(old_name_prefix, str) and 16 <= len(old_name_prefix) <= 100,
            "原下载事件入参无效")
    require(isinstance(original_event_seqs, dict) and set(original_event_seqs) == set(EVENT_ROLES),
            "缺少原下载及只读对账的准确事件编号")
    sequence = [original_event_seqs[role] for role in EVENT_ROLES]
    require(all(type(value) is int and value > 0 for value in sequence)
            and sequence == sorted(set(sequence)), "原下载及只读对账的事件顺序无效")
    root = Path(workspace).resolve(strict=True)
    task, task_ref = read_record(root, f"_exchange/control/download-tasks/{task_id}.json")
    authorization, auth_ref = read_record(root, f"_exchange/control/download-authorizations/{task_id}.json")
    attempt, attempt_ref = read_record(root, f"_exchange/control/download-folder-attempts/{task_id}.json")
    sent, sent_ref = read_record(root, f"{DISPATCHES}{task_id}.attempt.json")
    accepted, accepted_ref = read_record(root, f"{DISPATCHES}{task_id}.accepted.json")
    session = task.get("session_id")
    dispatch = {"taskId": task_id, "sha256": task_ref["sha256"], "sessionId": session,
                "kind": "dedicated_download", "cursorBefore": accepted.get("cursorBefore")}
    require(isinstance(session, str) and re.fullmatch("session-" + UUID, session)
            and all(_facts(record, dispatch) for record in (sent, accepted))
            and accepted.get("accepted") is True and type(accepted.get("cursorBefore")) is int
            and 0 <= accepted["cursorBefore"] < sequence[0] and re.fullmatch(UUID, accepted.get("requestId") or "")
            and _facts(task, {"task_id": task_id, "authorization_ref": auth_ref, "acquisition_scope": "project_folder",
                             "download_provider": "baidu_windows_client", "folder_initiation": "official_web_to_windows"})
            and _facts(authorization, {"authorized_task_id": task_id, "session_id": session,
                                      "output_folder": task.get("source_folder"), "execution_allowed": True})
            and _facts(attempt, {"record_type": "dedicated_folder_download_attempt", "state": "reserved",
                                "task_id": task_id, "session_id": session, "task_sha256": task_ref["sha256"],
                                "authorization_ref": auth_ref, "staging_folder": task.get("staging_folder"),
                                "output_folder": task.get("source_folder")}),
            "原正式下载、预留或宿主确认与同一任务不符")
    targets, parent, client = task.get("target_roots"), task.get("cloud_folder"), attempt.get("client_identity")
    require(isinstance(targets, dict) and len(targets) == 1 and isinstance(parent, str) and parent.startswith("/apps/")
            and isinstance(client, dict) and all(client.get(field) == (task.get("client_identity") or {}).get(field)
                                                 for field in ("binary_sha256", "ui_binary_sha256"))
            and all(isinstance(client.get(field), str) and re.fullmatch(r"[a-f0-9]{64}", client[field])
                    for field in ("binary_sha256", "ui_binary_sha256"))
            and type(client.get("pid")) is int and isinstance(client.get("window"), str),
            "原正式任务缺少唯一母项、父层或签名客户端")
    mother, current = next(iter(targets.items()))
    require(isinstance(current, str) and OBJECT_ID.fullmatch(current) and current == attempt.get("target_root_id")
            and current != old_target_id and mother and not mother.startswith(old_name_prefix),
            "原下载母项和前一母项不能区分")
    archive = file_history(root, session)
    events, refs, actions = _read_events(archive, root, session, original_event_seqs)
    _verify_incident_actions(actions, original_event_seqs, task_id)
    observed = [events[role]["time"] for role in EVENT_ROLES]
    require(observed == sorted(observed), "专用下载事件时间顺序无效")
    delivery = events["delivery"]
    start = timestamp(sent.get("at"))
    require(start and delivery["time"] >= int(start.timestamp() * 1000) and delivery["type"] == "user/message"
            and delivery["data"].get("role") == "user"
            and _facts(delivery["data"].get("source") or {}, {"kind": "user", "rpcId": accepted["requestId"]})
            and _text(delivery["data"]).splitlines()[:2] == [
                f"Worldanalysis 专用 DSH 母文件夹整项下载 {task_id}",
                f"读取 {task_ref['path']}，核对 SHA-256 {task_ref['sha256']}、原正式转存对象、已核的同一账号和收件路径。任务禁止进入或枚举云端子文件夹。"],
            "专用会话中的原正式通知与派发确认不一致")
    original_turn = events["original_end"]["data"].get("turn")
    readonly_turn = events["readonly_end"]["data"].get("turn")
    require(type(original_turn) is int and type(readonly_turn) is int and readonly_turn == original_turn + 1,
            "缺少紧接原下载停止的只读对账轮次")
    check = lambda name, kind: _tool_pair(events, name, kind, original_turn)
    readonly = lambda name, kind: _tool_pair(events, name, kind, readonly_turn)
    command, reserved = check("reserve", "pwsh")
    reserved_at = timestamp(attempt.get("reserved_at"))
    require(reserved_at and events["reserve_call"]["time"] <= int(reserved_at.timestamp() * 1000)
            <= events["reserve_result"]["time"]
            and f"_tools/dsh_dedicated.py reserve-download-folder {task_id}" in command.get("command", "")
            and _facts(_result(reserved), {"action": "start_once", "attempt_ref": attempt_ref}),
            "原预留未确证为同一批准的一次官网交接")
    history_click = _rows_checked(old_target_id, current, mother, parent, check("initial", "dsh_browser_execute"),
                                  check("batch", "dsh_browser_do"), readonly("history", "dsh_browser_history"))
    _wrong_modal(check("guard", "pwsh"), check("modal", "pwsh"), client, old_name_prefix, mother)
    post, post_text = check("post_click", "dsh_browser_execute")
    require(current in post.get("script", "") and old_target_id in post.get("script", "")
            and _facts(_result(post_text, lead="Result: "), {"approved_parent": True,
                       "only_requested_row_selected": True, "previous_row_selected": False, "verification_visible": False}),
            "原点击后同一官网的唯一母项状态不符")
    request = events["readonly_request"]
    require(request["type"] == "user/message" and request["data"].get("role") == "user"
            and (request["data"].get("source") or {}).get("kind") == "user"
            and re.fullmatch(UUID, (request["data"].get("source") or {}).get("rpcId") or "")
            and _text(request["data"]).startswith(f"请只读对账原下载 {task_id}。")
            and "未点击下载确认" in _text(request["data"]) and "不要再点任何官网或客户端下载" in _text(request["data"]),
            "后续只读对账未绑定原下载及错项取消")
    window, window_text = readonly("window", "pwsh")
    observed_windows = _result(window_text)
    require(client["ui_binary_sha256"] in window.get("command", "") and observed_windows.get("exact_client_signed") is True
            and isinstance(observed_windows.get("windows"), list) and observed_windows["windows"]
            and all(row.get("title_class") in ("百度网盘", "设置", "网盘设置", "传输设置")
                    for row in observed_windows["windows"]), "后续验签客户端仍可能有待确认下载")
    web, web_text = readonly("web", "dsh_browser_execute")
    require(current in web.get("script", "") and mother in web.get("script", "")
            and _facts(_result(web_text, lead="Result: "), {"approved_parent": True, "official_logged_in": True,
                       "selected_count": 1, "selected_id_matches": True, "selected_title_matches": True,
                       "ordinary_toolbar_download_visible_and_enabled": True, "visible_dialog_count": 0,
                       "waiting_handoff_visible": False, "failure_signal_visible": False, "verification_visible": False}),
            "后续官网仍可能存在原交接提示或下载结果")
    panel, panel_text = readonly("panel", "pwsh")
    require("windows_client()" in panel.get("command", "") and client["ui_binary_sha256"] in panel["command"]
            and _facts(_result(panel_text), {"foreground_verified": True, "active_download_count": 0,
                       "active_view_title_matches": [], "completed_view_selected": True,
                       "completed_visible_requested_rows": [], "native_download_dialogs_visible": 0,
                       "client_failed_signal_for_requested_row": False}),
            "原客户端未证明零活动、本项未在可见完成记录及无待确认窗口")
    for phase, turn, required in (
            ("original", original_turn, ("未选址、未确认", "未再次点击下载", "watch_existing_only")),
            ("readonly", readonly_turn, ("客户端确认前", "下载中（0）", "本轮未重新提交或预留"))):
        final, end = events[phase + "_final"], events[phase + "_end"]
        message = final["data"].get("message") or {}
        require(final["type"] == "assistant/message" and message.get("role") == "assistant"
                and final["data"].get("turn") == turn
                and all(part in _text(message, allow_reasoning=True) for part in required)
                and end["type"] == "turn/end" and (end["data"].get("reason") or {}).get("kind") == "completed",
                "专用会话未正常保存原下载停止及后续只读结果")
    return {"schema_version": 1, "record_type": "official_download_handoff_incident_evidence",
            "task_id": task_id, "session_id": session, "task_ref": task_ref, "authorization_ref": auth_ref,
            "original_attempt_ref": attempt_ref, "dispatch_attempt_ref": sent_ref, "dispatch_accepted_ref": accepted_ref,
            "archive_path": archive.relative_to(root).as_posix(), "event_refs": refs,
            "browser_download_click_index": history_click, "native_confirmation_sent": False,
            "active_download_count": 0, "requested_row_visible_in_completed": False,
            "completed_history_fully_covered": False,
            "readback_observed_at": datetime.fromtimestamp(
                events["readonly_end"]["time"] / 1000, timezone.utc).isoformat(timespec="milliseconds")}

ABANDONED_TOOLS = (
    ("admit", "pwsh"), ("row", "dsh_browser_do"), ("popup", "pwsh"),
    ("capture", "pwsh"), ("uia", "pwsh"), ("layout", "pwsh"), ("focus", "pwsh"),
    ("tooltip", "pwsh"), ("confirm", "pwsh"), ("location", "pwsh"),
)
ABANDONED_EVENT_LIMIT = 256
NATIVE_ACTIVATION = re.compile(
    r"SendMessage|PostMessage|BM_CLICK|mouse_event|keybd_event|SendInput|SendKeys|"
    r"InvokePattern|\.(?:click|invoke|press|tap)\s*\(", re.IGNORECASE
)


def _abandoned_events(archive, workspace, session, witness):
    pins = witness.get("event_refs")
    digest = witness.get("span_sha256")
    require(isinstance(pins, dict) and len(pins) == 2 * len(ABANDONED_TOOLS) + 2
            and isinstance(digest, str) and SHA.fullmatch(digest),
            "缺少已消费续接的本地归档区间与事件摘要")
    for key, pin in pins.items():
        require(isinstance(pin, dict) and set(pin) == {"seq", "sha256"}
                and type(pin["seq"]) is int and pin["seq"] > 0 and key == str(pin["seq"])
                and isinstance(pin["sha256"], str) and SHA.fullmatch(pin["sha256"]),
                "已消费续接的本地事件摘要无效")
    ordered = sorted(pin["seq"] for pin in pins.values())
    start, end = ordered[0], ordered[-1]
    require(end - start < ABANDONED_EVENT_LIMIT, "已消费续接的本地归档区间超限")
    sequences = {seq: seq for seq in range(start, end + 1)}
    span = sha256()
    events, refs, _ = _read_events(archive, workspace, session, sequences, raw_span=span)
    activity = [seq for seq, event in events.items() if event["type"] in ("tool/call", "tool/result")]
    require(span.hexdigest() == digest and all(refs[seq] == pins[str(seq)] for seq in ordered)
            and activity == ordered[:-2],
            "已消费续接的归档区间、事件摘要或完整工具序列不同")
    times = [event["time"] for event in events.values()]
    require(times == sorted(times), "已消费续接的原事件时间不同")
    return events, ordered


def _continued_native_observation(call):
    command = call.get("command", "")
    require(isinstance(command, str) and "windows_client()" in command
            and "GetWindowThreadProcessId" in command and not NATIVE_ACTIVATION.search(command),
            "历史客户端观察包含未核定的激活动作")


def _continued_row_download(call, result, mother, target, cloud):
    selector = f"tr[data-id='{target}'] :is(button[title='下载'],button[aria-label='下载'])"
    steps = call.get("steps")
    require(call.get("autoDismiss") is False and isinstance(steps, list) and len(steps) == 2
            and isinstance(steps[0], dict) and set(steps[0]) == {"check"}
            and isinstance(steps[0]["check"], dict)
            and steps[1] == {"tap": {"target": {"by": "css", "value": selector}}},
            "原网页续接不是对应母项的唯一行内下载")
    check = steps[0]["check"].get("js", "")
    require(isinstance(check, str)
            and all(value in check for value in (target, mother, cloud, "https://pan.baidu.com", "/disk/main"))
            and result.strip().splitlines() == [
                "2/2 steps done.", "  1 check: 1 check(s) passed", "  2 tap: ok"],
            "原行内下载缺少同一官网、原父层和确切母项的结果")


def _continued_window(call, result, tooltip_call, tooltip_result, mother, signer, dialog):
    owner_checks = ("windows_client()", "GW_OWNER", "GetWindowThreadProcessId", "IsWindowVisible")
    require(all(value in call.get("command", "") for value in (*owner_checks, signer))
            and all(value in tooltip_call.get("command", "") for value in (
                *owner_checks, str(dialog), mother, "GetForegroundWindow", "RapidOCR")),
            "原弹窗或母项提示的签名进程、窗口归属不同")
    captured, _ = json.JSONDecoder().raw_decode(result.replace("\r", "").strip())
    windows = captured.get("related_windows")
    require(isinstance(windows, list) and len(windows) == 1 and isinstance(windows[0], list)
            and len(windows[0]) == 4 and type(windows[0][0]) is int and windows[0][0] == dialog
            and windows[0][2] is True,
            "缺少原官网行内交接打开的唯一客户端窗")
    rows = json.loads(tooltip_result)
    def letters(value):
        return "".join(char for char in normalize("NFKC", value).casefold() if char.isalnum())

    require(isinstance(rows, list), "原签名窗缺少可读的母项提示")
    title = letters(mother)
    matches = [letters(row[2])[len(title):] for row in rows if isinstance(row, list) and len(row) == 5
               and isinstance(row[2], str) and type(row[3]) is float and row[3] >= .80
               and letters(row[2]).startswith(title)]
    require(title and len(matches) == 3 and len(set(matches)) == 1
            and re.fullmatch(r"(?:0?[1-9]|1[0-2])月(?:0?[1-9]|[12][0-9]|3[01])日", matches[0]),
            "原签名窗的历史提示缺少该母项全名及相邻日期")


def _continued_native_stop(call, result, location_call, location_result, mother, version_parent, signer, dialog):
    command = call.get("command", "")
    stages = ("read_exact_mother_first", "exact_mother_initial", "pick_reserved_parent", "apply_same_picker_once",
              "independent_exact_path", "final_exact_title_path_checkbox", "same_dialog_readback",
              "final_download_click_once", "final_download_sent")
    positions = [command.find("stage='" + stage + "'") for stage in stages]
    stopped = _result(result, tail="[exit code: 1]")
    require(all(value in command for value in (str(dialog), mother, version_parent, signer))
            and min(positions) >= 0 and positions == sorted(set(positions))
            and _facts(stopped, {"stage": stages[0], "same_dialog_visible": True, "error": ""}),
            "历史客户端动作未明确停在选址和最终确认之前")
    command = location_call.get("command", "")
    location_text = location_result.replace("\r", "").strip()
    location, end = json.JSONDecoder().raw_decode(location_text)
    require(all(value in command for value in (str(dialog), signer, "windows_client()",
                       "GetForegroundWindow", "GetWindowThreadProcessId", "GW_OWNER"))
            and _facts(location, {"dialog_visible": True, "foreground": False})
            and "Traceback (most recent call last)" in location_text[end:]
            and location_text.endswith("[exit code: 1]"),
            "最后一次路径只读探测未明确未置前且退出")


def verify_abandoned_handoff(workspace, *, task_id, handoff_ref, reconciliation_ref=None):
    """Prove the closed historical handoff interval without authorizing another action."""
    require(isinstance(task_id, str) and DOWNLOAD_ID.fullmatch(task_id), "原下载任务身份无效")
    root = Path(workspace).resolve(strict=True)
    attempt_dir = "_exchange/control/download-folder-attempts/"
    reconciliation_path = f"{attempt_dir}{task_id}-restart-reconcile.json"
    require(isinstance(reconciliation_ref, dict)
            and reconciliation_ref.get("path") == reconciliation_path
            and isinstance(reconciliation_ref.get("sha256"), str)
            and SHA.fullmatch(reconciliation_ref["sha256"]),
            "缺少原下载任务的本地重启对账")
    checked, checked_ref = read_record(root, reconciliation_path, missing=True)
    require(checked is not None and checked_ref == reconciliation_ref,
            "原下载任务的本地重启对账已变更或找不到")
    task, task_ref = read_record(root, f"_exchange/control/download-tasks/{task_id}.json")
    authorization, auth_ref = read_record(root, f"_exchange/control/download-authorizations/{task_id}.json")
    attempt, attempt_ref = read_record(root, f"{attempt_dir}{task_id}.json")
    admission, installed_ref = read_record(root, f"{attempt_dir}{task_id}-handoff-continued.json")
    session = task.get("session_id")
    require(handoff_ref == installed_ref
            and _facts(checked, {"schema_version": 1, "record_type": "rebooted_folder_handoff_reconciliation",
                                 "producer": "codex-control", "state": "verified", "task_id": task_id,
                                 "task_ref": task_ref, "attempt_ref": attempt_ref,
                                 "previous_handoff_ref": handoff_ref})
            and _facts(task, {"task_id": task_id, "authorization_ref": auth_ref,
                             "acquisition_scope": "project_folder", "download_provider": "baidu_windows_client",
                             "folder_initiation": "official_web_to_windows"})
            and _facts(authorization, {"authorized_task_id": task_id, "session_id": session,
                                      "output_folder": task.get("source_folder"), "execution_allowed": True})
            and _facts(attempt, {"state": "reserved", "task_id": task_id, "session_id": session,
                                "authorization_ref": auth_ref, "task_sha256": task_ref["sha256"],
                                "staging_folder": task.get("source_folder"), "output_folder": task.get("source_folder")})
            and _facts(admission, {"record_type": "dedicated_folder_download_handoff_admission",
                                  "state": "reserved", "task_id": task_id, "task_ref": task_ref,
                                  "authorization_ref": auth_ref, "attempt_ref": attempt_ref})
            and isinstance(session, str) and re.fullmatch("session-" + UUID, session),
            "原已消费续接与下载任务、授权或预留不一致")
    witness = checked.get("abandoned_handoff")
    require(isinstance(witness, dict), "本地重启对账缺少已消费续接的历史证据")
    common = {"schema_version": 1, "record_type": "official_download_abandoned_continuation_evidence",
              "task_id": task_id, "session_id": session, "task_ref": task_ref, "original_attempt_ref": attempt_ref,
              "handoff_ref": handoff_ref, "website_click_count": 1, "native_confirmation_sent": False,
              "execution_allowed": False}
    dialog = witness.get("original_dialog")
    require(set(witness) == set(common) | {"original_dialog", "ended_at", "event_refs", "span_sha256"}
            and _facts(witness, common) and type(dialog) is int and dialog > 0,
            "历史证据的任务、会话、原预留、窗口或未执行状态不同")
    targets = task.get("target_roots")
    require(isinstance(targets, dict) and len(targets) == 1, "原下载缺少唯一母项")
    mother, target = next(iter(targets.items()))
    cloud = task.get("cloud_folder")
    signer = (task.get("client_identity") or {}).get("ui_binary_sha256")
    require(isinstance(target, str) and OBJECT_ID.fullmatch(target) and target == attempt.get("target_root_id")
            and isinstance(cloud, str) and cloud.startswith("/apps/")
            and isinstance(signer, str) and re.fullmatch(r"[a-f0-9]{64}", signer)
            and signer == (attempt.get("client_identity") or {}).get("ui_binary_sha256"),
            "原母项或签名客户端下载身份不同")
    archive = file_history(root, session)
    events, ordered = _abandoned_events(archive, root, session, witness)
    first, end = events[ordered[0]], events[ordered[-1]]
    turn = end["data"].get("turn")
    require(type(turn) is int and end["type"] == "turn/end"
            and (end["data"].get("reason") or {}).get("kind") == "completed",
            "原正确窗已停止轮次未完整结案")
    for event in events.values():
        if event["type"] in ("tool/call", "tool/result", "assistant/message"):
            require(event["data"].get("turn") == turn, "归档包含同一次续接以外的回合")
    calls = {}
    for index, (role, kind) in enumerate(ABANDONED_TOOLS):
        call_seq, result_seq = ordered[index * 2:index * 2 + 2]
        selected = {f"{role}_call": events[call_seq], f"{role}_result": events[result_seq]}
        calls[role] = _tool_pair(selected, role, kind, turn)
        if kind == "pwsh" and role not in ("admit", "confirm"):
            _continued_native_observation(calls[role][0])

    command, response = calls["admit"]
    proof = _result(response)
    seen = timestamp(admission.get("observed_at"))
    destination = root / task["staging_folder"]
    admit_command = r"& '[A-Za-z]:/[^'\r\n]+/python\.exe' -B -X utf8 _tools/dsh_dedicated\.py "
    require(seen and first["time"] <= int(seen.timestamp() * 1000) <= events[ordered[1]]["time"]
            and isinstance(command.get("command"), str)
            and re.fullmatch(admit_command + "continue-download-folder-handoff " + task_id,
                             command["command"].strip())
            and _facts(proof, {"task_id": task_id, "action": "continue_once", "attempt_ref": attempt_ref,
                               "admission_ref": handoff_ref, "runner_receipt_ref": admission["runner_receipt_ref"]})
            and Path(proof["staging_parent"]) == destination.parent,
            "原网页续接不是一次性原预留许可")
    _continued_row_download(*calls["row"], mother, target, cloud)
    _continued_window(*calls["popup"], *calls["tooltip"], mother, signer, dialog)
    _continued_native_stop(*calls["confirm"], *calls["location"], mother, destination.parent.name, signer, dialog)
    final = events[ordered[-2]]
    message = final["data"].get("message") or {}
    require(final["type"] == "assistant/message" and message.get("role") == "assistant"
            and all(value in _text(message, allow_reasoning=True) for value in (task_id, "未选址", "未点击最终「下载」")),
            "原会话结案缺少未选址和未最终确认")
    ended_at = datetime.fromtimestamp(end["time"] / 1000, timezone.utc).isoformat(timespec="milliseconds")
    require(_facts(witness, {"ended_at": ended_at}), "本地历史证据与原结案时间不同")
    return witness
