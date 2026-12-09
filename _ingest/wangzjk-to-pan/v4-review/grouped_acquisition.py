"""Order the acquisition phases without changing the individual request contracts."""

from pathlib import Path
import re
import sys

from catalog_model import digest
from destination_continuation import capacity_continuation_ref, effective_members
from processing_round import project_round, round_state
from transfer_requests import (
    ACQUISITION_GROUP_ID, CAPACITY_WARNING_BYTES, DECISIONS, REQUESTS, REQUEST_ID, SOURCE_FIELDS, TASKS,
    base_record, batch_control_status, delivery_helper, first_scope_inputs, payload, prepare_request, protocol_path, publish_record,
    publish_submitted_request, ranked_task_id, read_record, reference, release_project_folder_route,
    request_status, require,
)


GROUP_ID = ACQUISITION_GROUP_ID
GROUP_SIZE = 2
MAX_ANALYSIS_BATCH = 6
GROUPS = "_exchange/control/acquisition-groups/"
WEBSITE_CLOUD_CAPACITY = "official_positive_remaining_v1"
WEBSITE_CAPACITY_RECORD = "analysis_batch_elastic_cloud_capacity"
INTAKES = "_exchange/codex/intake/"
DRAFT_TAIL_FIELDS = ("prior_group_ref", "draft_order_sha256", "draft_adjacent_version_ids", "draft_offset")
PRIOR_DRAFT_REVISION = "prior_draft_revision"
CONSUMER_KEYS = ("thread_id", "model", "reasoning_effort")
CONSUMER_THREAD = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CONSUMER_SETTING = r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}"
PROOF_ERRORS = (OSError, ValueError, KeyError, TypeError, ImportError)
TRANSFER_STOPS = {
    "reconcile_required", "execution_reconcile_required", "execution_scope_blocked",
    "execution_blocked_before_save", "authorization_expired",
}


def valid_analysis_consumer(consumer):
    return (isinstance(consumer, dict) and set(consumer) == set(CONSUMER_KEYS)
            and all(isinstance(consumer[key], str) for key in CONSUMER_KEYS)
            and bool(re.fullmatch(CONSUMER_THREAD, consumer["thread_id"]))
            and all(re.fullmatch(CONSUMER_SETTING, consumer[key]) for key in ("model", "reasoning_effort")))


def group_identity(snapshot, revision, review_ids, versions, draft_tail=None, analysis_consumer=None,
                   *, analysis_plan=None, analysis_plan_ref=None):
    identity = [snapshot, revision, review_ids, versions]
    if draft_tail:
        identity.append(draft_tail)
    if analysis_consumer is not None:
        identity.append({"analysis_consumer": analysis_consumer})
    if analysis_plan is not None:
        identity.append({"analysis_plan": analysis_plan})
    if analysis_plan_ref is not None:
        identity.append({"analysis_plan_ref": analysis_plan_ref})
    return "acquisition-group-" + digest(identity)[:40]


def group_paths(workspace):
    directory = protocol_path(workspace, GROUPS, "unused").parent
    return sorted(path.stem for path in directory.glob("acquisition-group-*.json") if GROUP_ID.fullmatch(path.stem))


def draft_tail_binding(workspace, group):
    if not any(field in group for field in (*DRAFT_TAIL_FIELDS, PRIOR_DRAFT_REVISION)):
        return None
    tail = {field: group[field] for field in DRAFT_TAIL_FIELDS}
    ref, order_sha, adjacent, offset = (tail[field] for field in DRAFT_TAIL_FIELDS)
    require(isinstance(ref, dict) and isinstance(ref.get("path"), str)
            and isinstance(order_sha, str) and re.fullmatch(r"[a-f0-9]{64}", order_sha)
            and isinstance(adjacent, list) and all(isinstance(key, str) for key in adjacent)
            and len(adjacent) == len(set(adjacent)) and type(offset) is int and offset >= GROUP_SIZE
            and offset % GROUP_SIZE == 0 and adjacent[GROUP_SIZE:] == group["resource_version_ids"],
            "后组与原清单范围不符。")
    prior_id = Path(ref["path"]).stem
    require(GROUP_ID.fullmatch(prior_id) and ref["path"] == GROUPS + prior_id + ".json"
            and prior_id != group["record_id"], "后组缺少原前组身份。")
    revision = group["draft_revision"]
    prior_revision = revision
    if PRIOR_DRAFT_REVISION in group:
        prior_revision = group[PRIOR_DRAFT_REVISION]
        require(type(prior_revision) is int and 0 <= prior_revision < revision, "后组前序草稿版本不符。")
        tail[PRIOR_DRAFT_REVISION] = prior_revision
    prior, actual = read_record(workspace, GROUPS, prior_id)
    require(ref == actual and prior.get("record_id") == prior_id
            and prior.get("record_type") == "grouped_acquisition" and prior.get("producer") == "codex-control"
            and prior.get("state") == "prepared" and prior.get("execution_allowed") is False
            and prior["draft_revision"] == prior_revision
            and prior["resource_version_ids"] == adjacent[:GROUP_SIZE]
            and prior.get("draft_offset", 0) == offset - GROUP_SIZE
            and (offset == GROUP_SIZE or prior_revision < revision or prior.get("draft_order_sha256") == order_sha),
            "后组前序与原清单顺位不符。")
    return tail


def analysis_reviews(reviews, revision):
    require(isinstance(reviews, list) and 1 <= len(reviews) <= MAX_ANALYSIS_BATCH
            and all(isinstance(review, dict) and review.get("revision") == revision
                    and review.get("order_mode") == "strict" and isinstance(review.get("items"), list)
                    and len(review["items"]) == 1 and isinstance(review["items"][0], dict)
                    and type(review["items"][0].get("item_rank")) is int and review["items"][0]["item_rank"] == 1
                    for review in reviews), "批量分析清单中的项目或顺位无效。")
    items = [review["items"][0] for review in reviews]
    require(len({item["resource_version_id"] for item in items}) == len(items)
            and len({(item["site_id"], item["article_id"]) for item in items}) == len(items)
            and len({review["event_id"] for review in reviews}) == len(items),
            "批量分析清单包含重复项目。")
    return items


def analysis_destination(plan):
    destination = plan["confirmed_destination"]
    intake = destination.get("intake_binding") if isinstance(destination, dict) else None
    require(isinstance(destination, dict) and set(destination) == {"receive_target", "intake_binding"}
            and isinstance(destination["receive_target"], str) and bool(destination["receive_target"])
            and isinstance(intake, dict) and set(intake) == {"version_id", "root", "layout"}
            and all(isinstance(value, str) and bool(value) for value in intake.values()),
            "批量分析的原确认收件位置无效。")
    return destination


def analysis_plan_binding(workspace, group, tail):
    if not any(key in group for key in ("analysis_plan", "analysis_plan_ref")):
        return
    require(valid_analysis_consumer(group.get("analysis_consumer")), "批量分析缺少原确认的分析配置。")
    root = group
    relative_offset = 0
    if "analysis_plan_ref" in group:
        ref = group["analysis_plan_ref"]
        require("analysis_plan" not in group and tail is not None
                and isinstance(ref, dict) and isinstance(ref.get("path"), str), "后组缺少批量分析的原确认记录。")
        root_id = Path(ref["path"]).stem
        require(GROUP_ID.fullmatch(root_id) and root_id != group["record_id"]
                and ref["path"] == GROUPS + root_id + ".json", "后组的批量分析确认身份无效。")
        raw_root, actual = read_record(workspace, GROUPS, root_id)
        require(actual == ref and "analysis_plan" in raw_root and "analysis_plan_ref" not in raw_root,
                "后组的批量分析确认已变化。")
        root, _ = bound_group(workspace, root_id)
        relative_offset = group["draft_offset"] - root.get("draft_offset", 0)
        require(GROUP_SIZE <= relative_offset < MAX_ANALYSIS_BATCH and relative_offset % GROUP_SIZE == 0
                and group["draft_revision"] == root["draft_revision"] and group["snapshot_id"] == root["snapshot_id"]
                and group["analysis_consumer"] == root["analysis_consumer"], "后组与原批量分析顺位或模型不符。")
        prior_ref = tail["prior_group_ref"]
        if relative_offset == GROUP_SIZE:
            require(prior_ref == ref, "后组没有承接本批第一组。")
        else:
            prior, _ = bound_group(workspace, Path(prior_ref["path"]).stem)
            require(prior.get("analysis_plan_ref") == ref, "后组没有承接本批的原前组。")
    plan = root["analysis_plan"]
    known_fields = {"reviews", "draft_order_sha256", "confirmed_destination"}
    require(isinstance(plan, dict) and (set(plan) == known_fields or (
                set(plan) == known_fields | {"cloud_capacity_mode"}
                and plan["cloud_capacity_mode"] == WEBSITE_CLOUD_CAPACITY))
            and isinstance(plan["draft_order_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", plan["draft_order_sha256"])
            and (tail is None or tail["draft_order_sha256"] == plan["draft_order_sha256"]),
            "批量分析清单的确认顺序无效。")
    reviews = plan["reviews"]
    items = analysis_reviews(reviews, root["draft_revision"])
    destination = analysis_destination(plan)
    selected = items[relative_offset:relative_offset + GROUP_SIZE]
    targets = reviews[relative_offset:relative_offset + GROUP_SIZE]
    require(selected and len(selected) == len(group["requests"])
            and group["resource_version_ids"] == [item["resource_version_id"] for item in selected]
            and all(request["review_id"] == review["event_id"]
                    and request["selection_sha256"] == review["selection_sha256"]
                    and all(item.get(name) == value for name, value in request["items"][0].items())
                    and all(request[key] == value for key, value in destination.items())
                    for request, review, item in zip(group["requests"], targets, selected, strict=True)),
            "实际取得组与本次原确认的项目或接收位置不符。")


def bound_group(workspace, group_id):
    require(isinstance(group_id, str) and GROUP_ID.fullmatch(group_id), "取得组编号无效。")
    group, group_ref = read_record(workspace, GROUPS, group_id)
    requests, refs = group["requests"], group["request_refs"]
    versions = group["resource_version_ids"]
    snapshot, revision = group["snapshot_id"], group["draft_revision"]
    require(group.get("record_id") == group_id and group.get("schema_version") == 1
            and group.get("record_type") == "grouped_acquisition" and group.get("producer") == "codex-control"
            and group.get("execution_allowed") is False and group.get("state") == "prepared"
            and isinstance(requests, list) and isinstance(refs, list) and isinstance(versions, list)
            and 1 <= len(requests) <= GROUP_SIZE and len(requests) == len(refs) == len(versions) == len(set(versions)),
            "取得组记录不完整。")
    request_ids, source_items = set(), set()
    for request, ref, version in zip(requests, refs, versions, strict=True):
        request_id = request["record_id"]
        items = request["items"]
        require(isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id)
                and request_id not in request_ids and ref == reference(REQUESTS + request_id + ".json", payload(request))
                and request.get("acquisition_group_id") == group_id and request.get("record_type") == "transfer_request"
                and request.get("execution_allowed") is False and request.get("transport_first") is True
                and request.get("order_mode") == "strict" and request.get("draft_revision") == revision
                and request.get("snapshot_id") == snapshot and len(items) == 1
                and items[0].get("item_rank") == 1 and items[0].get("resource_version_id") == version
                and request.get("receive_target") == requests[0].get("receive_target")
                and request.get("intake_binding") == requests[0].get("intake_binding"),
                "取得组与原单项申请不符。")
        request_ids.add(request_id)
        source_items.add((items[0]["site_id"], items[0]["article_id"]))
    tail = draft_tail_binding(workspace, group)
    consumer = group.get("analysis_consumer")
    require("analysis_consumer" not in group or valid_analysis_consumer(consumer), "取得组的分析配置无效。")
    require(len(source_items) == len(requests)
            and group_id == group_identity(snapshot, revision, [r["review_id"] for r in requests],
                                            versions, tail, consumer, analysis_plan=group.get("analysis_plan"),
                                            analysis_plan_ref=group.get("analysis_plan_ref")),
            "取得组的顺序或来源已变化。")
    analysis_plan_binding(workspace, group, tail)
    return group, group_ref


def saved_group(workspace, draft_revision, resource_version_ids):
    matches = []
    for group_id in group_paths(workspace):
        group, _ = bound_group(workspace, group_id)
        if (group["draft_revision"] == draft_revision
                and group["resource_version_ids"] == list(resource_version_ids)):
            matches.append(group_id)
    require(len(matches) <= 1, "同一清单已有多份取得组，请核对原记录。")
    return matches[0] if matches else None


def draft_group_window(workspace, draft, rows, snapshot, *, verify_bytes=True):
    """Advance only past an exact completed prefix, retaining each original request."""
    ids, revision = draft["ids"], draft["revision"]
    windows = [tuple(ids[offset:offset + GROUP_SIZE]) for offset in range(0, len(ids), GROUP_SIZE)]
    positions = {versions: index * GROUP_SIZE for index, versions in enumerate(windows)}
    selected = set(ids)
    order_sha = digest([revision, ids, draft["bindings"]])
    saved = {}
    for group_id in group_paths(workspace):
        group, ref = bound_group(workspace, group_id)
        versions = tuple(group["resource_version_ids"])
        if group["draft_revision"] != revision and selected.isdisjoint(versions):
            continue
        require(group["draft_revision"] <= revision and versions in positions and versions not in saved
                and group.get("draft_offset", 0) == positions[versions], "已保存的组与原清单顺位不符，请查看原组进度。")
        saved[versions] = group, ref

    history, prior, prior_ref = [], None, None
    for index, versions in enumerate(windows):
        identity = [draft["bindings"].get(key) for key in versions]
        proof = digest([snapshot, order_sha, index, prior_ref])
        tail = ({"prior_group_ref": prior_ref, "draft_order_sha256": order_sha,
                 "draft_adjacent_version_ids": list(windows[index - 1] + versions), "draft_offset": index * GROUP_SIZE}
                if index else None)
        if tail and prior["draft_revision"] != revision:
            tail[PRIOR_DRAFT_REVISION] = prior["draft_revision"]
        window = {"offset": index * GROUP_SIZE, "resource_version_ids": list(versions), "proof": proof,
                  "saved": history, "saved_group_id": None, "draft_tail": tail}
        if versions not in saved:
            require(not any(later in saved for later in windows[index + 1:]), "后组已保存，请核对原组顺位。")
            return window
        group, ref = saved[versions]
        if index:
            # A prior submission keeps its original full-order proof. A new one freezes today's proof.
            keys = DRAFT_TAIL_FIELDS if group["draft_revision"] == revision else (
                "prior_group_ref", "draft_adjacent_version_ids", "draft_offset")
            require(all(group.get(key) == tail[key] for key in keys), "已保存的后组与原清单不符。")
        prior, prior_ref = group, ref
        group_id = group["record_id"]
        window["saved_group_id"] = group_id
        history.append({"proof": proof, "group_id": group_id})
        if index == len(windows) - 1 or not all(
                isinstance(binding, dict) and all(field in binding and field in rows.get(key, {})
                and request["items"][0][field] == binding[field] == rows[key][field] for field in SOURCE_FIELDS)
                for key, binding, request in zip(versions, identity, group["requests"], strict=True)):
            return window
        try:
            status = group_status(workspace, group_id, verify_bytes=verify_bytes, include_batch=False)
        except PROOF_ERRORS:
            return window
        if status["processing_round_status"] != "finished" or status["next_group_eligible"] is not True:
            return window
    return {"offset": 0, "resource_version_ids": [], "proof": None, "saved": [], "saved_group_id": None}


def active_group_for(workspace, resource_version_ids):
    versions = set(resource_version_ids)
    for group_id in group_paths(workspace):
        group, _ = bound_group(workspace, group_id)
        if versions.intersection(group["resource_version_ids"]) and group_status(workspace, group_id)["state"] != "projects_delivered":
            return group_id
    return None


def analysis_batch_tip(root, root_ref, groups):
    members = [root, *(group for group, _ in groups if group.get("analysis_plan_ref") == root_ref)]
    require(len({group.get("draft_offset", 0) for group in members}) == len(members),
            "同一批量分析顺位有重复取得组。")
    return max(members, key=lambda group: group.get("draft_offset", 0))


def prepared_in_batch(root, tip):
    return tip.get("draft_offset", 0) - root.get("draft_offset", 0) + len(tip["requests"])


def groups_allow_submission(workspace, *, plan_ref=None, prior_ref=None, verify_bytes=True, preview_finished_ref=None):
    groups = [bound_group(workspace, group_id) for group_id in group_paths(workspace)]
    waiting = []
    for root, ref in groups:
        if "analysis_plan" not in root:
            continue
        tip = analysis_batch_tip(root, ref, groups)
        if prepared_in_batch(root, tip) < len(root["analysis_plan"]["reviews"]):
            actual_prior = next(saved for group, saved in groups if group["record_id"] == tip["record_id"])
            waiting.append((ref, tip["record_id"], actual_prior))
    if waiting:
        return (len(waiting) == 1 and (waiting[0][0], waiting[0][2]) == (plan_ref, prior_ref)
                and group_status(workspace, waiting[0][1], verify_bytes=verify_bytes,
                                 include_batch=False)["next_group_eligible"])
    if plan_ref is not None:
        return False
    latest = max(groups, key=lambda pair: (pair[0]["draft_revision"], pair[0].get("draft_offset", 0),
                                          pair[0]["observed_at"], pair[0]["record_id"]), default=None)
    if latest is None:
        return True
    prior, exact_ref = latest
    if not verify_bytes and exact_ref == preview_finished_ref:
        # The draft preview already checked completion against this exact record in the same read.
        return True
    return group_status(workspace, prior["record_id"], verify_bytes=verify_bytes, include_batch=False)["next_group_eligible"]


def website_capacity_policy(workspace, group, group_ref, request, request_ref):
    if not any(key in group for key in ("analysis_plan", "analysis_plan_ref")):
        return None
    root, root_ref = analysis_batch_root(workspace, group, group_ref)
    if root["analysis_plan"].get("cloud_capacity_mode") != WEBSITE_CLOUD_CAPACITY:
        return None
    continuation_ref = None
    if request_ref not in group["request_refs"]:
        continuation_ref = capacity_continuation_ref(workspace, group, request, request_ref)
        if continuation_ref is None:
            return None
    identifier = request["record_id"] + "-elastic-capacity"
    return {**base_record(WEBSITE_CAPACITY_RECORD, identifier, "configured", request["observed_at"]),
            "capacity_mode": WEBSITE_CLOUD_CAPACITY, "warning_free_bytes": CAPACITY_WARNING_BYTES,
            "request_ref": request_ref, "group_ref": group_ref, "analysis_plan_ref": root_ref,
            **({"destination_continuation_ref": continuation_ref} if continuation_ref is not None else {})}


def validate_website_capacity_policy(workspace, request, request_ref, policy):
    group_id = request.get("acquisition_group_id")
    require(isinstance(group_id, str) and GROUP_ID.fullmatch(group_id), "容量规则须属于新提交的分析批次。")
    group, group_ref = bound_group(workspace, group_id)
    expected = website_capacity_policy(workspace, group, group_ref, request, request_ref)
    require(expected is not None and payload(policy) == payload(expected), "容量规则与原分析计划或原项目不符。")


def capacity_policy_reference(policy):
    return reference(DECISIONS + policy["record_id"] + ".json", payload(policy)) if policy else None


def submitted_member(workspace, request, expected_ref, capacity_policy_ref=None):
    request_id = request["record_id"]
    installed, ref = read_record(workspace, REQUESTS, request_id, missing=True)
    if installed is None:
        return False
    require(installed == request and ref == expected_ref, "取得组的原申请回执与存档不符。")
    scope, _ = read_record(workspace, TASKS, request_id + "-scope", missing=True)
    if scope is None:
        return False
    require(scope.get("inputs") == first_scope_inputs(request, ref, capacity_policy_ref)
            and scope.get("execution_allowed") is False,
            "取得组的原只读任务已变化。")
    if capacity_policy_ref is not None:
        _, stored = read_record(workspace, DECISIONS, request_id + "-elastic-capacity")
        require(stored == capacity_policy_ref, "取得组的原容量规则已变化。")
    return True


def ensure_members(workspace, group, group_ref):
    for request, ref in effective_members(workspace, group):
        policy = website_capacity_policy(workspace, group, group_ref, request, ref)
        policy_ref = capacity_policy_reference(policy)
        if not submitted_member(workspace, request, ref, policy_ref):
            if policy is not None:
                publish_record(workspace, DECISIONS, policy["record_id"], policy)
            publish_submitted_request(workspace, request, capacity_policy_ref=policy_ref)


def submit_group(workspace, reviews, snapshot_id, *, confirmed_destination=None, draft_tail=None,
                 analysis_consumer=None, analysis_plan=None, analysis_plan_ref=None):
    """Persist ownership and exact child requests before either child becomes visible."""
    require(isinstance(reviews, (tuple, list)) and 1 <= len(reviews) <= GROUP_SIZE and isinstance(snapshot_id, str)
            and re.fullmatch(r"[a-f0-9]{64}", snapshot_id)
            and all(review.get("order_mode") == "strict" and len(review.get("items", ())) == 1 for review in reviews),
            "请选择一至两项按顺序整项取得的资料。")
    require(draft_tail is None or (isinstance(draft_tail, dict) and
            set(draft_tail) in (set(DRAFT_TAIL_FIELDS), {*DRAFT_TAIL_FIELDS, PRIOR_DRAFT_REVISION})),
            "后组缺少原清单接续记录。")
    require(analysis_consumer is None or valid_analysis_consumer(analysis_consumer), "取得组的分析配置无效。")
    revision = reviews[0]["revision"]
    require(type(revision) is int and all(review["revision"] == revision for review in reviews),
            "各项资料应来自同一已保存清单。")
    items = [review["items"][0] for review in reviews]
    versions = [item["resource_version_id"] for item in items]
    review_ids = [review["event_id"] for review in reviews]
    require(len(set(versions)) == len(set(review_ids)) == len(items)
            and len({(item["site_id"], item["article_id"]) for item in items}) == len(items),
            "取得组内的资料须来自不同项目。")
    group_id = group_identity(snapshot_id, revision, review_ids, versions, draft_tail, analysis_consumer,
                              analysis_plan=analysis_plan, analysis_plan_ref=analysis_plan_ref)
    if previous := saved_group(workspace, revision, versions):
        require(previous == group_id, "取得组已存在，请从原申请继续。")
    else:
        require(active_group_for(workspace, versions) is None, "所选资料已有尚未结束的取得组。")
        require(groups_allow_submission(workspace, plan_ref=analysis_plan_ref,
                                        prior_ref=(draft_tail or {}).get("prior_group_ref")),
                "请先完成前一组已收到的资料、独立验收和正式阅读核对。")
        if analysis_plan is not None and draft_tail:
            prior_id = Path(draft_tail["prior_group_ref"]["path"]).stem
            require(group_status(workspace, prior_id, verify_bytes=True, include_batch=False)["next_group_eligible"],
                    "原清单前组尚未完成正式核对。")
        requests = [prepare_request(workspace, review, snapshot_id, transport_first=True,
                                    acquisition_group_id=group_id, confirmed_destination=confirmed_destination)
                    for review in reviews]
        require(all(request["receive_target"] == requests[0]["receive_target"]
                    and request["intake_binding"] == requests[0]["intake_binding"] for request in requests),
                "取得组的保存位置已变化，请重新核对。")
        refs = [reference(REQUESTS + req["record_id"] + ".json", payload(req)) for req in requests]
        record = {**base_record("grouped_acquisition", group_id, "prepared", reviews[0]["created_at"]),
                  "snapshot_id": snapshot_id, "draft_revision": revision, "resource_version_ids": versions,
                  "request_refs": refs, "requests": requests, **(draft_tail or {})}
        if analysis_consumer is not None:
            record["analysis_consumer"] = dict(analysis_consumer)
        if analysis_plan is not None:
            record["analysis_plan"] = analysis_plan
        if analysis_plan_ref is not None:
            record["analysis_plan_ref"] = analysis_plan_ref
        if draft_tail:
            draft_tail_binding(workspace, record)
        analysis_plan_binding(workspace, record, draft_tail)
        publish_record(workspace, GROUPS, group_id, record)
    group, group_ref = bound_group(workspace, group_id)
    ensure_members(workspace, group, group_ref)
    return group_status(workspace, group_id)


def submit_analysis_batch(workspace, reviews, snapshot_id, *, confirmed_destination, draft_tail,
                          draft_order_sha256, analysis_consumer, website_submission=False):
    """Confirm all remaining reviews; install only the first transport group."""
    require(isinstance(reviews, (list, tuple)) and bool(reviews) and valid_analysis_consumer(analysis_consumer),
            "须有已核对的批量分析项目与分析配置。")
    frozen = list(reviews)
    analysis_reviews(frozen, frozen[0]["revision"])
    plan = {"reviews": frozen, "draft_order_sha256": draft_order_sha256,
            "confirmed_destination": confirmed_destination}
    if website_submission:
        plan["cloud_capacity_mode"] = WEBSITE_CLOUD_CAPACITY
    analysis_destination(plan)
    return submit_group(workspace, frozen[:GROUP_SIZE], snapshot_id,
                        confirmed_destination=confirmed_destination, draft_tail=draft_tail,
                        analysis_consumer=analysis_consumer, analysis_plan=plan)


def find_analysis_batch(workspace, revision, versions, *, draft_order_sha256=None):
    if draft_order_sha256 is None:
        return None
    requested = list(versions)
    matches = []
    for group_id in group_paths(workspace):
        root, ref = bound_group(workspace, group_id)
        plan = root.get("analysis_plan")
        if not plan or root["draft_revision"] != revision or plan["draft_order_sha256"] != draft_order_sha256:
            continue
        frozen = [review["items"][0]["resource_version_id"] for review in plan["reviews"]]
        if frozen in (requested, requested[root.get("draft_offset", 0):]):
            matches.append((root, ref))
    require(len(matches) <= 1, "同次确认已有多个批量分析申请。")
    return matches[0] if matches else None

def dsh_backend(workspace):
    tools = str(Path(workspace) / "_tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import dsh_dedicated

    return dsh_dedicated


def member_progress(workspace, request, request_ref):
    request_id = request["record_id"]
    item = request["items"][0]
    transfer_id = ranked_task_id(request_id, 1)
    status = request_status(workspace, request_id)["state"]
    member = {"article_id": item["article_id"], "resource_version_id": item["resource_version_id"],
              "request_id": request_id, "transfer_id": transfer_id, "state": status,
              "transferred": False, "received": False, "delivered": False}
    try:
        # A primary execution response alone can also represent a partial/failed result.
        if status not in ("execution_response_received", "projects_delivered"):
            return member
        settled = dsh_backend(workspace).settled_native_saved_download(transfer_id, workspace=workspace)
        if not settled or settled["request_ref"] != request_ref:
            return {**member, "state": "execution_reconcile_required"}
        member.update(transferred=True, state="transferred")
        intake, intake_ref = read_record(workspace, INTAKES, item["queue_item_id"], missing=True,
                                         max_bytes=8_388_608)
        if not intake or intake.get("download_complete") is not True or intake.get("analysis_ready") is not True:
            return member
        verified = delivery_helper(workspace)["validate_ranked_intake"](
            workspace, request_ref, 1, intake_ref, verify_bytes=False)
        require(verified and verified["intake_ref"] == intake_ref
                and verified["plan_ref"] == settled["transfer_plan_ref"], "取得组的实收与原转存不同。")
        member.update(received=True, delivered=status == "projects_delivered",
                      state="delivered" if status == "projects_delivered" else "received")
    except PROOF_ERRORS:
        member["state"] = "execution_reconcile_required"
    return member


def group_progress(workspace, group, group_ref, *, pairs=None):
    pairs = effective_members(workspace, group) if pairs is None else pairs
    if not all(submitted_member(workspace, request, ref, capacity_policy_reference(
            website_capacity_policy(workspace, group, group_ref, request, ref))) for request, ref in pairs):
        return []
    return [member_progress(workspace, request, ref) for request, ref in pairs]


def group_status(workspace, group_id, *, verify_bytes=False, include_batch=True):
    group, group_ref = bound_group(workspace, group_id)
    pairs = effective_members(workspace, group)
    item_count = len(pairs)
    members = group_progress(workspace, group, group_ref, pairs=pairs)
    counts = {key + "_count": sum(member[key] for member in members)
              for key in ("transferred", "received", "delivered")}
    if not members:
        state = "prepare_pending"
        items = [{"article_id": req["items"][0]["article_id"], "resource_version_id": req["items"][0]["resource_version_id"],
                  "request_id": req["record_id"], "state": "prepare_pending",
                  **round_state("waiting_transport", "transport_incomplete")} for req, _ in pairs]
    else:
        items = []
        for member, (request, ref) in zip(members, pairs, strict=True):
            try:
                outcome = project_round(workspace, request, ref, member, verify_bytes=verify_bytes)
            except PROOF_ERRORS:
                outcome = round_state("repair_required", "received_content_unresolved")
            items.append({**{key: member[key] for key in ("article_id", "resource_version_id", "request_id", "state")},
                          **outcome, "continuation_paused": not member["delivered"]
                          and batch_control_status(workspace, member["request_id"])["paused"]})
            if member["received"] and not verify_bytes:
                from course_auto_queue import request_offer_status

                try:
                    offer = request_offer_status(workspace, member["request_id"], group_id=group_id)
                    if offer:
                        items[-1]["analysis_offer"] = offer
                except PROOF_ERRORS:
                    items[-1]["analysis_offer"] = {"state": "queue_result_unknown"}
        if counts["delivered_count"] == item_count:
            state = "projects_delivered"
        elif any(member["state"] in TRANSFER_STOPS for member in members):
            state = "needs_attention"
        elif counts["received_count"] == item_count:
            state = "projects_received"
        elif counts["transferred_count"] == item_count:
            state = "downloads_pending"
        else:
            state = "transfers_pending"
    round_statuses = {item["processing_round_status"] for item in items}
    if round_statuses == {"finished"}:
        round_status = "finished"
    elif "repair_required" in round_statuses:
        round_status = "repair_required"
    else:
        round_status = "in_progress"
    result = {"group_id": group_id, "observed_at": group["observed_at"], "state": state,
              "item_count": item_count, **counts, "items": items,
              "processing_round_status": round_status, "next_group_eligible": round_status == "finished"
              and not any(item.get("continuation_paused") for item in items)}
    if include_batch and ("analysis_plan" in group or "analysis_plan_ref" in group):
        root, root_ref = analysis_batch_root(workspace, group, group_ref)
        groups = [bound_group(workspace, saved) for saved in group_paths(workspace)]
        tip = analysis_batch_tip(root, root_ref, groups)
        tip_id = tip["record_id"]
        prepared = prepared_in_batch(root, tip)
        planned = len(root["analysis_plan"]["reviews"])
        tip_status = (result if tip_id == group_id else
                      group_status(workspace, tip_id, verify_bytes=verify_bytes, include_batch=False))
        result.update(analysis_batch_id=root["record_id"], analysis_batch_group_id=tip_id,
                      planned_count=planned, prepared_count=prepared,
                      analysis_batch_state="finished" if prepared == planned and tip_status["next_group_eligible"]
                      else "in_progress")
    return result


def group_summaries(workspace):
    items = []
    complete = True
    for group_id in group_paths(workspace):
        try:
            items.append(group_status(workspace, group_id))
        except PROOF_ERRORS:
            complete = False
    items.sort(key=lambda item: (item["observed_at"], item["group_id"]), reverse=True)
    return {"sync_state": "live" if complete else "partial", "items": items}


def allows_group_transfer(workspace, request_id):
    """An owned child may go through the existing transfer actions only in its turn."""
    request, _ = read_record(workspace, REQUESTS, request_id)
    group_id = request.get("acquisition_group_id")
    if group_id is None:
        return True
    try:
        group, group_ref = bound_group(workspace, group_id)
        members = group_progress(workspace, group, group_ref)
        pending = next((member for member in members if not member["transferred"]), None)
        return bool(pending and pending["request_id"] == request_id
                    and not any(member["state"] in TRANSFER_STOPS for member in members))
    except PROOF_ERRORS:
        return False


def assert_group_download_ready(workspace, request_id, transfer_id):
    """Require all independent transfer proofs and the exact first pending download."""
    request, _ = read_record(workspace, REQUESTS, request_id)
    group_id = request.get("acquisition_group_id")
    group, group_ref = bound_group(workspace, group_id)
    members = group_progress(workspace, group, group_ref)
    pending = next((member for member in members if not member["received"]), None)
    require(members and all(member["transferred"] and member["state"] not in TRANSFER_STOPS for member in members)
            and pending and (pending["request_id"], pending["transfer_id"]) == (request_id, transfer_id)
            and not batch_control_status(workspace, request_id)["paused"],
            "须先核实组内实际转存，并按原顺位开始本项下载。")
    return {"group_id": group_id, "group_ref": group_ref}


def assert_group_delivery_ready(workspace, group_id, request_id):
    group, group_ref = bound_group(workspace, group_id)
    members = group_progress(workspace, group, group_ref)
    require(any(member["request_id"] == request_id for member in members)
            and all(member["received"] and member["state"] not in TRANSFER_STOPS for member in members),
            "须先取得组内同版整目录实收，再核定正式交付。")


def recover_group(server, workspace, draft, local, group, group_ref):
    ensure_members(workspace, group, group_ref)
    pairs = effective_members(workspace, group)
    members = group_progress(workspace, group, group_ref, pairs=pairs)
    if not members or any(member["state"] in TRANSFER_STOPS for member in members):
        return False
    if all(member["delivered"] for member in members):
        return False
    dsh = dsh_backend(workspace)
    route = dsh.transfer_policy().execution_route(workspace)
    active_path = (route.get("task_ref") or {}).get("path")
    active = next((member for member in members if TASKS + member["transfer_id"] + ".json" == active_path), None)
    download_route = route.get("purpose") == "grouped_saved_download"
    if active and download_route:
        require(route.get("group_ref") == group_ref, "当前下载归属与原取得组不符。")
    # Release a successful transfer before the next transfer, or a download only after stable original intake.
    if route["mode"] == "dedicated" and active and (active["received"] if download_route else active["transferred"]):
        release_project_folder_route(workspace, active["transfer_id"])
        route = dsh.transfer_policy().execution_route(workspace)
        active = None
    pending_transfer = next((member for member in members if not member["transferred"]), None)
    if pending_transfer:
        if route["mode"] != "paused" and (not active or active != pending_transfer or download_route):
            return False
        started = server.recover_saved_request(workspace, draft, local, pending_transfer["request_id"], phase="transfer")
        return bool(started or active)
    pending_download = next((member for member in members if not member["received"]), None)
    if pending_download:
        request_id, transfer_id = pending_download["request_id"], pending_download["transfer_id"]
        if batch_control_status(workspace, request_id)["paused"]:
            return False
        if route["mode"] == "paused":
            dsh.enable_group_download(request_id, transfer_id)
        elif not (active == pending_download and download_route):
            return False
        server.recover_saved_request(workspace, draft, local, request_id, phase="download")
        return True
    if route["mode"] != "paused":
        return False
    for member, (_, ref) in zip(members, pairs, strict=True):
        if (not member["delivered"] and not batch_control_status(workspace, member["request_id"])["paused"]
                and delivery_helper(workspace)["ranked_delivery_ready"](workspace, ref, 1)):
            server.start_transfer_worker(member["request_id"], "advance_project_folder")
            return True
    return False


def analysis_batch_root(workspace, group, group_ref):
    if "analysis_plan" in group:
        return group, group_ref
    ref = group["analysis_plan_ref"]
    return bound_group(workspace, Path(ref["path"]).stem)


def recover_analysis_group(server, workspace, group, group_ref):
    if not any(key in group for key in ("analysis_plan", "analysis_plan_ref")):
        return False
    root, ref = analysis_batch_root(workspace, group, group_ref)
    plan = root["analysis_plan"]
    start = prepared_in_batch(root, group)
    reviews = plan["reviews"][start:start + GROUP_SIZE]
    if not reviews:
        return False
    items = [review["items"][0] for review in reviews]
    versions = [item["resource_version_id"] for item in items]
    tail = {"prior_group_ref": group_ref, "draft_order_sha256": plan["draft_order_sha256"],
            "draft_adjacent_version_ids": group["resource_version_ids"] + versions,
            "draft_offset": root.get("draft_offset", 0) + start}
    if existing := saved_group(workspace, root["draft_revision"], versions):
        expected = group_identity(root["snapshot_id"], root["draft_revision"], [r["event_id"] for r in reviews],
                                  versions, tail, root["analysis_consumer"], analysis_plan_ref=ref)
        require(existing == expected, "原批量分析的后组出现另一份申请。")
        return False
    if (dsh_backend(workspace).transfer_policy().execution_route(workspace)["mode"] != "paused"
            or not group_status(workspace, group["record_id"], include_batch=False)["next_group_eligible"]):
        return False
    library, _, _, pending = server.snapshot.get()
    if pending:
        return False
    for item in items:
        row = library.by_id.get(item["resource_version_id"], {})
        if (row.get("demo") is True or row.get("action_pending")
                or row.get("requestable", row.get("selectable")) is not True
                or any(field not in row or row[field] != item[field] for field in SOURCE_FIELDS)):
            return False
    # submit_group rechecks the same prior from disk, including its full stable intake bytes.
    submit_group(workspace, reviews, root["snapshot_id"], confirmed_destination=plan["confirmed_destination"],
                 draft_tail=tail, analysis_consumer=root["analysis_consumer"], analysis_plan_ref=ref)
    return True


def recover_groups(server, workspace, draft, local):
    """Use the existing serial dispatcher and durable evidence to resume one action."""
    for group_id in group_paths(workspace):
        try:
            group, ref = bound_group(workspace, group_id)
            if (recover_group(server, workspace, draft, local, group, ref)
                    or recover_analysis_group(server, workspace, group, ref)):
                return True
        except PROOF_ERRORS:
            # The original records and any route ownership remain available for reconciliation.
            continue
    return False
