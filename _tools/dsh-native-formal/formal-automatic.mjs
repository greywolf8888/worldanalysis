import { createHash, randomUUID } from 'node:crypto';
import { lstat, readFile, realpath } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

export const TASK_PATTERN = /^transfer-[a-f0-9]{40}$/;
const SHA = /^[a-f0-9]{64}$/;
const OPERATION = /^op-[a-f0-9]{64}$/;
const SESSION = /^session-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const DISPATCHES = '.runtime/v4-dsh-control-dispatches';
const DEDICATED = '.runtime/dsh-worldanalysis';
const DESKTOP = `${DEDICATED}/desktop-session-readback.json`;
const RECEIPTS = '_exchange/dsh/receipts';
const FAST_PATH = '_ingest/wangzjk-to-pan/fast-agent.mjs';
const SOURCE_UI_PATH = '_ingest/wangzjk-to-pan/v4-source-ui.mjs';
const ROOT_PREFLIGHT_STOP = 'LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED';
const ORIGINAL_BROWSER_STOP = 'ORIGINAL_BOUND_BROWSER_REQUIRED';
const SCOPE_CONTRACT_STOP = 'PINNED_BATCH_MOTHER_FOLDER_PREFLIGHT_REQUIRED';
const JOURNAL_TARGET_STOP = 'JOURNAL_TARGET_REFUSED_BEFORE_CLAIM';
const EXPIRED_SCOPE_STOP = 'FRESH_SCOPE_EXPIRED_BEFORE_CLAIM';
const NO_REPLAY = 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY';
const ENGINE_FILES = ['browser-pan.js', 'quick-ui.js', 'pan-receipt-observer.js']
  .map(name => `_ingest/wangzjk-to-pan/${name}`);
const METHODS = [
  'ops_read_files', 'ops_stat', 'ops_write_file', 'dsh_browser_session', 'dsh_browser_switch_tab',
  'dsh_browser_challenge', 'dsh_browser_do', 'dsh_browser_execute', 'dsh_browser_click',
  'dsh_browser_hover', 'dsh_browser_refresh', 'dsh_browser_wait',
];
const HASH = bytes => createHash('sha256').update(bytes).digest('hex');
const slash = path => path.replaceAll('\\', '/');
const samePath = (a, b) => typeof a === 'string' && typeof b === 'string'
  && (process.platform === 'win32' ? slash(a).toLowerCase() === slash(b).toLowerCase() : a === b);
const sameRef = (a, b) => a?.path === b?.path && a?.sha256 === b?.sha256;
const object = x => x !== null && typeof x === 'object' && !Array.isArray(x);

class Refusal extends Error {}
function requireFact(ok, reason) {
  if (!ok) throw new Refusal(reason);
}

export function dedicatedWorkspace(profile) {
  if (profile?.name !== 'desktop' || typeof profile.dir !== 'string') return null;
  const root = resolve(profile.dir, '../../../../..');
  return samePath(profile.dir, join(root, DEDICATED, 'home/profiles/desktop')) ? root : null;
}

async function regular(path, expectedKind) {
  const info = await lstat(path);
  requireFact(!info.isSymbolicLink() && (expectedKind === 'file' ? info.isFile() : info.isDirectory())
    && samePath(await realpath(path), path), 'CANONICAL_WORKSPACE_PATH_REQUIRED');
  return info;
}

async function record(root, path, maxBytes = 65536) {
  const disk = join(root, path);
  const info = await regular(disk, 'file');
  requireFact(info.size > 0 && info.size <= maxBytes, 'BOUNDED_WORKSPACE_RECORD_REQUIRED');
  const bytes = await readFile(disk);
  requireFact(bytes.length === info.size, 'WORKSPACE_RECORD_CHANGED');
  return { value: JSON.parse(bytes.toString('utf8')), ref: { path, sha256: HASH(bytes) } };
}

async function absent(path) {
  try {
    await lstat(path);
    return false;
  } catch (error) {
    if (error.code === 'ENOENT') return true;
    throw error;
  }
}

async function scopeContractRefresh(root, task, taskRef, session, browser, routeRef, acceptance, primary, requestId, clock) {
  const inputs = task.inputs;
  const intentRecord = await record(root, `_exchange/control/decisions/${task.task_id}-bootstrap-refresh.json`);
  const intent = intentRecord.value;
  const prefix = '_exchange/control/tasks/';
  const refreshId = /^_exchange\/control\/tasks\/(transfer-[a-f0-9]{40}-scope-[a-f0-9]{24})\.json$/
    .exec(intent.refresh_task_ref?.path ?? '')?.[1];
  requireFact(intent.record_type === 'native_bootstrap_refresh' && intent.reason === SCOPE_CONTRACT_STOP
    && intent.producer === 'codex-control' && intent.execution_allowed === false
    && sameRef(intent.task_ref, taskRef) && sameRef(intent.stop_ref, primary.ref)
    && sameRef(intent.route_ref, routeRef) && sameRef(intent.acceptance_ref, acceptance.ref)
    && sameRef(intent.authorization_ref, task.authorization_ref) && sameRef(intent.scope_ref, inputs.scope_receipt_ref)
    && sameRef(intent.request_ref, inputs.transfer_request_ref) && sameRef(intent.batch_order_ref, inputs.batch_order_ref)
    && refreshId?.startsWith(requestId + '-scope-'), SCOPE_CONTRACT_STOP);
  const [refreshTask, refreshReceipt, refreshAccepted] = await Promise.all([
    record(root, `${prefix}${refreshId}.json`), record(root, `${RECEIPTS}/${refreshId}.json`),
    record(root, `${DISPATCHES}/${refreshId}.accepted.json`),
  ]);
  const receipt = refreshReceipt.value;
  const proof = receipt.result?.dedicated_transfer_readback;
  const item = proof?.item_results?.[0];
  const observed = Date.parse(proof?.observed_at);
  const admitted = Date.parse(refreshAccepted.value.at);
  const stopped = Date.parse(primary.value.result?.confirmed_transfer?.observed_at);
  requireFact(sameRef(refreshTask.ref, intent.refresh_task_ref) && refreshTask.value.task_id === refreshId
    && refreshTask.value.execution_allowed === false && refreshTask.value.target_role === 'dedicated_dsh'
    && refreshAccepted.value.accepted === true && refreshAccepted.value.taskId === refreshId
    && refreshAccepted.value.sessionId === session && refreshAccepted.value.sha256 === refreshTask.ref.sha256
    && receipt.task_id === refreshId && receipt.task_sha256 === refreshTask.ref.sha256
    && receipt.session_id === session && samePath(receipt.cwd, root) && receipt.producer === 'dsh'
    && receipt.record_type === 'dsh_receipt' && receipt.state === 'needs_followup' && receipt.execution_allowed === false
    && stopped <= admitted && admitted <= observed && observed <= clock && clock - observed <= 900000
    && proof.original_share_tab_restored === true && proof.cloud_submissions === 0
    && proof.target === inputs.receive_target && proof.target_readback_verified === true
    && proof.account_matches === true && proof.current_official_challenge_visible === false
    && ['browserSession', 'panTab', 'accountTab'].every(key => proof.browser_binding?.[key] === browser[key])
    && ['transfer_request_ref', 'current_account_ref', 'capacity_policy_ref'].every(
      key => sameRef(refreshTask.value.inputs?.[key], inputs[key]) && sameRef(proof[key], inputs[key]))
    && proof.item_results.length === 1 && item.item_rank === inputs.request_item_rank
    && item.browser_tab_id === browser.panTab && item.site_rejection_visible === false,
  SCOPE_CONTRACT_STOP);
  return refreshReceipt.ref;
}

async function journalTargetFollowup(root, task, taskRef, routeRef, acceptance, session, plan = null) {
  const taskId = task.task_id;
  const first = nativeSlot(taskId);
  const next = nativeSlot(taskId, '-followup');
  if (await absent(join(root, next.admissionPath))) return null;
  const [admission, priorAttempt, priorReceipt] = await Promise.all([
    record(root, next.admissionPath), record(root, first.markerPath), record(root, first.receiptPath),
  ]);
  const authority = admission.value;
  const attempt = priorAttempt.value;
  const receipt = priorReceipt.value;
  const facts = receipt.result?.confirmed_transfer;
  const acceptedAt = Date.parse(acceptance.value.at);
  const beganAt = Date.parse(attempt.observed_at);
  const stoppedAt = Date.parse(facts?.observed_at);
  const admittedAt = Date.parse(authority.observed_at);
  requireFact(authority.schema_version === 1 && authority.producer === 'codex-control' && authority.reason === JOURNAL_TARGET_STOP
    && sameRef(authority.taskRef, taskRef) && sameRef(authority.routeRef, routeRef)
    && sameRef(authority.priorAttemptRef, priorAttempt.ref) && sameRef(authority.priorReceiptRef, priorReceipt.ref)
    && sameRef(authority.planRef, attempt.planRef) && sameRef(attempt.planRef, facts?.plan_ref)
    && /^[a-f0-9]{64}$/.test(authority.planRef?.sha256 ?? '')
    && (plan === null || sameRef(plan, authority.planRef))
    && attempt.taskId === taskId && attempt.sessionId === session && sameRef(attempt.taskRef, taskRef)
    && sameRef(attempt.acceptanceRef, acceptance.ref)
    && receipt.task_id === taskId && receipt.task_sha256 === taskRef.sha256 && receipt.session_id === session
    && samePath(receipt.cwd, root) && receipt.producer === 'dsh' && receipt.execution_allowed === true
    && receipt.state === 'needs_followup' && facts?.state === 'readback_required'
    && facts.reason === 'PLAN_STOPPED_READ_JOURNAL_NO_REPLAY' && facts.cloud_submissions === null
    && facts.human_verification === false && facts.verified?.length === 0 && facts.unresolved?.length === 0
    && acceptedAt <= beganAt && beganAt <= stoppedAt && stoppedAt <= admittedAt && admittedAt <= Date.now()
    && Date.now() - admittedAt <= 300000 && Date.now() - acceptedAt <= 1800000,
  'PINNED_PRECLAIM_JOURNAL_STOP_REQUIRED');
  const expectedPaths = {
    officialReadbackRef: `${RECEIPTS}/${taskId}-claim-stop-readback.json`,
    journalRef: '_ingest/wangzjk-to-pan/state/journal.json',
    repairedJournalRef: '_ingest/wangzjk-to-pan/lib/journal.py',
    repairedCheckpointRef: '_ingest/wangzjk-to-pan/quick-checkpoint.py', repairedFastRef: FAST_PATH,
  };
  const proofRefs = Object.entries(expectedPaths).map(([key, path]) => {
    requireFact(authority[key]?.path === path && SHA.test(authority[key].sha256 ?? ''), 'PINNED_PRECLAIM_JOURNAL_STOP_REQUIRED');
    return authority[key];
  });
  for (const [key, prefix] of [['sourcePreclaimRef', 'quick-source-'], ['targetPreclaimRef', 'quick-target-occupancy-']]) {
    const ref = authority[key];
    const directory = `_ingest/wangzjk-to-pan/state/evidence/${prefix}`;
    requireFact(typeof ref?.path === 'string' && ref.path.startsWith(directory)
      && /^[a-f0-9]{32}\.json$/.test(ref.path.slice(directory.length)) && SHA.test(ref.sha256 ?? ''), 'PINNED_PRECLAIM_JOURNAL_STOP_REQUIRED');
    proofRefs.push(ref);
  }
  await Promise.all(proofRefs.map(async ref => {
    const maxBytes = ref.path === expectedPaths.journalRef ? 16 * 1024 * 1024 : undefined;
    requireFact(await sourceDigest(root, ref.path, maxBytes) === ref.sha256, 'PINNED_PRECLAIM_JOURNAL_STOP_CHANGED');
  }));
  return { acceptedAt: beganAt, existingPlan: authority.planRef, followup: { admissionRef: admission.ref,
    priorAttemptRef: priorAttempt.ref, priorReceiptRef: priorReceipt.ref } };
}

async function folderScopeRenewal(root, task, taskRef, routeRef, session, browser, plan = null) {
  const taskId = task.task_id;
  const first = nativeSlot(taskId);
  const followup = nativeSlot(taskId, '-followup');
  const last = nativeSlot(taskId, '-corrective');
  if (await absent(join(root, last.admissionPath))) return null;
  const admission = await record(root, last.admissionPath);
  const authority = admission.value;
  if (authority.reason !== EXPIRED_SCOPE_STOP) return null;
  const [firstAttempt, firstReceipt, followupAdmission, followupAttempt, followupReceipt] = await Promise.all([
    record(root, first.markerPath), record(root, first.receiptPath),
    record(root, followup.admissionPath), record(root, followup.markerPath), record(root, followup.receiptPath),
  ]);
  const inputs = task.inputs;
  const requestId = /^_exchange\/control\/transfer-requests\/(transfer-[a-f0-9]{40})\.json$/
    .exec(inputs.transfer_request_ref?.path ?? '')?.[1];
  const refreshId = /^_exchange\/control\/tasks\/(transfer-[a-f0-9]{40}-scope-[a-f0-9]{24})\.json$/
    .exec(authority.refreshTaskRef?.path ?? '')?.[1];
  const followupFacts = followupReceipt.value.result?.confirmed_transfer;
  const stoppedAt = Date.parse(followupFacts?.observed_at);
  const userAt = Date.parse(authority.userEvent?.confirmed_at);
  const admittedAt = Date.parse(authority.observed_at);
  const now = Date.now();
  requireFact(authority.schema_version === 1 && authority.producer === 'codex-control'
    && sameRef(authority.taskRef, taskRef) && sameRef(authority.routeRef, routeRef)
    && sameRef(authority.priorAttemptRef, firstAttempt.ref) && sameRef(authority.priorReceiptRef, firstReceipt.ref)
    && sameRef(authority.followupAdmissionRef, followupAdmission.ref)
    && sameRef(authority.followupAttemptRef, followupAttempt.ref) && sameRef(authority.followupReceiptRef, followupReceipt.ref)
    && [firstAttempt.value, followupAttempt.value].every(attempt => attempt.taskId === taskId
      && attempt.sessionId === session && sameRef(attempt.taskRef, taskRef) && sameRef(authority.planRef, attempt.planRef))
    && sameRef(authority.planRef, followupFacts?.plan_ref) && (plan === null || sameRef(plan, authority.planRef))
    && followupFacts?.state === 'readback_required' && followupFacts.reason === 'PLAN_STOPPED_READ_JOURNAL_NO_REPLAY'
    && followupFacts.cloud_submissions === null && followupFacts.verified?.length === 0 && followupFacts.unresolved?.length === 0
    && stoppedAt < userAt && userAt <= admittedAt && admittedAt <= now && now - admittedAt <= 900000
    && requestId && refreshId?.startsWith(requestId + '-scope-'), 'CURRENT_FORMAL_SCOPE_RENEWAL_REQUIRED');
  const [refreshTask, refreshReceipt, refreshAccepted, official] = await Promise.all([
    record(root, authority.refreshTaskRef.path), record(root, `${RECEIPTS}/${refreshId}.json`),
    record(root, `${DISPATCHES}/${refreshId}.accepted.json`), record(root, `${RECEIPTS}/${taskId}-followup-stop-readback.json`),
  ]);
  const proof = refreshReceipt.value.result?.dedicated_transfer_readback;
  const item = proof?.item_results?.[0];
  const observed = Date.parse(proof?.observed_at);
  requireFact(sameRef(authority.refreshTaskRef, refreshTask.ref) && sameRef(authority.refreshReceiptRef, refreshReceipt.ref)
    && sameRef(authority.officialReadbackRef, official.ref)
    && refreshTask.value.task_id === refreshId && refreshTask.value.execution_allowed === false
    && refreshAccepted.value.accepted === true && refreshAccepted.value.taskId === refreshId
    && refreshAccepted.value.sessionId === session && refreshAccepted.value.sha256 === refreshTask.ref.sha256
    && refreshReceipt.value.task_sha256 === refreshTask.ref.sha256 && refreshReceipt.value.session_id === session
    && refreshReceipt.value.execution_allowed === false && refreshReceipt.value.producer === 'dsh'
    && userAt <= Date.parse(refreshAccepted.value.at) && Date.parse(refreshAccepted.value.at) <= observed
    && observed <= admittedAt && now - observed <= 900000
    && proof.cloud_submissions === 0 && proof.account_matches === true && proof.target_readback_verified === true
    && proof.original_share_tab_restored === true && proof.current_official_challenge_visible === false
    && proof.target === inputs.receive_target && item?.site_rejection_visible === false
    && ['browserSession', 'panTab', 'accountTab'].every(key => proof.browser_binding?.[key] === browser[key])
    && ['transfer_request_ref', 'current_account_ref', 'capacity_policy_ref'].every(
      key => sameRef(refreshTask.value.inputs?.[key], inputs[key]) && sameRef(proof[key], inputs[key])),
  'CURRENT_FORMAL_SCOPE_RENEWAL_REQUIRED');
  for (const [key, path] of Object.entries({ repairedJournalRef: '_ingest/wangzjk-to-pan/lib/journal.py',
    repairedCheckpointRef: '_ingest/wangzjk-to-pan/quick-checkpoint.py', repairedFastRef: FAST_PATH })) {
    requireFact(authority[key]?.path === path && await sourceDigest(root, path) === authority[key].sha256,
      'PINNED_PRECLAIM_JOURNAL_STOP_CHANGED');
  }
  return { acceptedAt: Date.parse(firstAttempt.value.observed_at), existingPlan: authority.planRef,
    corrective: { admissionRef: admission.ref, priorAttemptRef: firstAttempt.ref, priorReceiptRef: firstReceipt.ref,
      followupAttemptRef: followupAttempt.ref, followupReceiptRef: followupReceipt.ref,
      refreshReceiptRef: refreshReceipt.ref } };
}

async function automaticBatchPreflight(root, task, taskRef, session, browser, routeRef, acceptance, primary, publishedPlan) {
  const inputs = task.inputs;
  const rank = inputs.request_item_rank;
  const requestId = /^_exchange[/]control[/]transfer-requests[/](transfer-[a-f0-9]{40})[.]json$/
    .exec(inputs.transfer_request_ref?.path ?? '')?.[1];
  const scopeId = /^_exchange[/]dsh[/]receipts[/](transfer-[a-f0-9]{40}-scope(?:-[a-f0-9]{24})?)[.]json$/
    .exec(inputs.scope_receipt_ref?.path ?? '')?.[1];
  requireFact(requestId && scopeId?.startsWith(requestId + '-scope') && inputs.current_account_ref
    && inputs.batch_order_ref?.path === '_exchange/control/decisions/' + requestId + '-user-work-order.json'
    && inputs.capacity_policy_ref?.path === '_exchange/control/decisions/' + requestId + '-elastic-capacity.json'
    && [inputs.transfer_request_ref, inputs.scope_receipt_ref, inputs.current_account_ref, inputs.batch_order_ref,
      inputs.capacity_policy_ref].every(ref => SHA.test(ref?.sha256 ?? '')), 'PROVEN_BEFORE_EFFECT_PREFLIGHT_REQUIRED');

  let browserStopRef;
  let needsContractRefresh = false;
  if (primary) {
    const receipt = primary.value;
    const facts = receipt.result?.confirmed_transfer;
    const outcome = facts?.native_tool_return;
    const browserGuardStop = outcome?.reason === ORIGINAL_BROWSER_STOP && outcome.runner_version === '1.0.5'
      && sameRef(receipt.authorization_ref, task.authorization_ref)
      && sameRef(facts?.scope_receipt_ref, inputs.scope_receipt_ref)
      && (facts?.human_verification === null || facts?.human_verification === false);
    requireFact(receipt.schema_version === 1 && receipt.plan_version === 'V4' && receipt.record_type === 'dsh_receipt'
      && receipt.producer === 'dsh' && receipt.task_id === task.task_id && receipt.task_sha256 === taskRef.sha256
      && receipt.session_id === session && samePath(receipt.cwd, root)
      && receipt.state === 'needs_followup' && receipt.execution_allowed === false
      && facts?.state === 'native_tool_stopped' && facts.acquisition_scope === 'project_folder' && facts.item_rank === rank
      && sameRef(facts.authorization_ref, task.authorization_ref) && sameRef(facts.acceptance_ref, acceptance.ref)
      && facts.native_tool_call_count === 1 && Date.parse(facts.observed_at) >= Date.parse(acceptance.value.at)
      && outcome?.state === 'stopped' && (outcome.reason === 'NATIVE_COMPONENT_UNAVAILABLE' || browserGuardStop
        || (outcome.reason === SCOPE_CONTRACT_STOP && outcome.runner_version === '1.0.6'))
      && outcome.cloud_submissions === null && outcome.plan_published === false && outcome.receipt === undefined
      && facts.reason === outcome.reason && facts.cloud_submissions === null && facts.plan_published === false
      && ['formal_plan_present', 'native_attempt_marker_present', 'native_run_receipt_present']
        .every(key => facts.postcondition_files?.[key] === false)
      && facts.saved_target_object_id === null && facts.saved_target_readback_verified === false
      && facts.download_started === false && facts.prior_claim_or_journal_effect_verified === false
      && facts.alternate_ui_submission_attempted === false && facts.cloud_children_accessed_by_operator === false
      && facts.legacy_queue_changed_by_operator === false, 'PROVEN_BEFORE_EFFECT_PREFLIGHT_REQUIRED');
    if (browserGuardStop) browserStopRef = primary.ref;
    needsContractRefresh = outcome.reason === SCOPE_CONTRACT_STOP;
  }

  const scopeRenewal = await folderScopeRenewal(root, task, taskRef, routeRef, session, browser, publishedPlan);
  const journalFollowup = scopeRenewal ? null
    : await journalTargetFollowup(root, task, taskRef, routeRef, acceptance, session, publishedPlan);
  const effectivePlan = publishedPlan ?? scopeRenewal?.existingPlan ?? journalFollowup?.existingPlan;
  const planPath = '_exchange/dsh/plans/' + task.task_id + '.json';
  requireFact(effectivePlan ? effectivePlan.path === planPath && sameRef(effectivePlan, (await record(root, planPath)).ref)
    : await absent(join(root, planPath)), NO_REPLAY);
  for (const suffix of ['', '-followup', '-corrective']) {
    const expected = (scopeRenewal && suffix !== '-corrective' || journalFollowup && !suffix) ? 'recorded' : 'unused';
    requireFact(await nativeSlotState(root, nativeSlot(task.task_id, suffix)) === expected, NO_REPLAY);
  }

  const [request, scope, scopeTask] = await Promise.all([
    record(root, inputs.transfer_request_ref.path), record(root, inputs.scope_receipt_ref.path),
    record(root, '_exchange/control/tasks/' + scopeId + '.json'),
  ]);
  const selected = request.value.items?.[rank - 1];
  const receipt = scope.value;
  const proof = receipt.result?.dedicated_transfer_readback;
  const observed = proof?.item_results?.[0];
  const contractRefreshRef = needsContractRefresh
    ? await scopeContractRefresh(root, task, taskRef, session, browser, routeRef, acceptance, primary, requestId,
      scopeRenewal?.acceptedAt ?? journalFollowup?.acceptedAt ?? Date.now()) : null;
  requireFact(sameRef(inputs.transfer_request_ref, request.ref) && request.value.record_id === requestId
    && request.value.record_type === 'transfer_request' && request.value.producer === 'codex-control'
    && request.value.transport_first === true && request.value.order_mode === 'strict'
    && request.value.execution_allowed === false && request.value.receive_target === inputs.receive_target
    && selected?.item_rank === rank && sameRef(inputs.scope_receipt_ref, scope.ref)
    && receipt.task_id === scopeId && receipt.task_sha256 === scopeTask.ref.sha256 && receipt.session_id === session
    && receipt.schema_version === 1 && receipt.plan_version === 'V4' && receipt.record_type === 'dsh_receipt'
    && receipt.producer === 'dsh' && receipt.execution_allowed === false && receipt.state === 'needs_followup'
    && samePath(receipt.cwd, root) && scopeTask.value.task_id === scopeId
    && scopeTask.value.target_role === 'dedicated_dsh' && scopeTask.value.execution_allowed === false
    && scopeTask.value.authorization_ref === null && scopeTask.value.inputs?.kind === 'dedicated_transfer_readback'
    && scopeTask.value.inputs.acquisition_scope === 'project_folder' && scopeTask.value.inputs.item_rank === rank
    && ['transfer_request_ref', 'current_account_ref', 'capacity_policy_ref'].every(
      key => sameRef(scopeTask.value.inputs[key], inputs[key]) && sameRef(proof?.[key], inputs[key]))
    && proof?.acquisition_scope === 'project_folder' && proof.evidence_class === 'normal_dsh_browser_readback'
    && proof.cloud_submissions === 0 && proof.account_matches === true && proof.account_logged_in === true
    && proof.current_official_challenge_visible === false && proof.target_readback_verified === true
    && proof.target === inputs.receive_target && ['browserSession', 'panTab', 'accountTab'].every(key => proof.browser_binding?.[key] === browser[key])
    && proof.cloud_children_accessed === false && proof.cloud_subdirectories_entered_or_listed === false
    && (proof.original_share_tab_restored === true || contractRefreshRef) && proof.legacy_queue_changed === false
    && proof.item_results.length === 1 && observed?.item_rank === rank
    && ['site_id', 'article_id', 'article_revision', 'resource_version_id'].every(key => observed[key] === selected[key])
    && observed.browser_tab_id === browser.panTab && observed.project_folder_visible === true && observed.root_count === 1
    && observed.security_verification_visible === false && observed.login_required === false
    && (observed.site_rejection_visible === false || (observed.site_rejection_visible === undefined && contractRefreshRef)),
  SCOPE_CONTRACT_STOP);
  const shareSha = observed.canonical_share_sha256;
  requireFact(!browserStopRef || SHA.test(shareSha ?? ''), 'PINNED_BATCH_MOTHER_FOLDER_PREFLIGHT_REQUIRED');
  return { preflightRef: scope.ref, shareSha, browserStopRef, contractRefreshRef, journalFollowup, scopeRenewal };
}

async function acceptedHandoff(root, taskId, session, publishedPlan = null) {
  const taskPath = `_exchange/control/tasks/${taskId}.json`;
  const attemptBase = `${DISPATCHES}/${taskId}`;
  const [taskRecord, routeRecord, desktop, attempt, acceptance] = await Promise.all([
    record(root, taskPath), record(root, `${DEDICATED}/transfer-route.json`, 4096), record(root, DESKTOP),
    record(root, `${attemptBase}.attempt.json`), record(root, `${attemptBase}.accepted.json`),
  ]);
  const primaryPath = `${RECEIPTS}/${taskId}.json`;
  const preflightRecord = await absent(join(root, primaryPath)) ? null : await record(root, primaryPath);
  const task = taskRecord.value;
  const route = routeRecord.value;
  const binding = desktop.value;
  const earlier = preflightRecord?.value;
  const facts = earlier?.result?.confirmed_transfer;
  const inputs = task.inputs;
  const browser = route.browser_binding;
  const previousOwner = attempt.value.owner;
  requireFact(SESSION.test(session) && binding.session_id === session && route.session_id === session
    && task.target_session_id === session
    && binding.purpose === 'read_only_preflight'
    && (binding.schema_version === 1 && samePath(binding.project_path, root)
      || binding.schema_version === 2 && binding.project_path === '.'), 'ORIGINAL_DEDICATED_SESSION_REQUIRED');
  requireFact(task.schema_version === 1 && task.plan_version === 'V4' && task.task_id === taskId
    && task.record_type === 'control_task' && task.producer === 'codex-control' && task.state === 'ready'
    && task.target_role === 'dedicated_dsh' && task.execution_allowed === true && task.demo !== true
    && inputs?.kind === 'confirmed_transfer' && inputs.acquisition_scope === 'project_folder'
    && Number.isSafeInteger(inputs.request_item_rank) && inputs.request_item_rank > 0
    && SHA.test(task.authorization_ref?.sha256 ?? ''), 'EXACT_FORMAL_MOTHER_FOLDER_TASK_REQUIRED');
  requireFact(route.mode === 'dedicated' && route.schema_version === 1 && Number.isSafeInteger(route.revision)
    && sameRef(route.task_ref, taskRecord.ref) && sameRef(route.desktop_binding_ref, desktop.ref)
    && sameRef(route.readback_ref, inputs.scope_receipt_ref)
    && [browser?.browserSession, browser?.panTab, browser?.accountTab].every(x => typeof x === 'string' && x.length > 0)
    && browser.panTab !== browser.accountTab, 'PINNED_DEDICATED_ROUTE_REQUIRED');
  requireFact([attempt.value, acceptance.value].every(row => row.taskId === taskId
    && row.sessionId === session && row.sha256 === taskRecord.ref.sha256 && Number.isSafeInteger(row.cursorBefore))
    && previousOwner?.protocol === 2 && Number.isSafeInteger(previousOwner.pid)
    && acceptance.value.accepted === true && /^[0-9a-f-]{36}$/i.test(acceptance.value.requestId ?? '')
    && acceptance.value.cursorBefore === attempt.value.cursorBefore, 'ACCEPTED_DISPATCH_ATTEMPT_REQUIRED');
  let preflight;
  if (facts?.state === 'blocked_before_plan_publication') {
    requireFact(earlier.schema_version === 1 && earlier.plan_version === 'V4' && earlier.record_type === 'dsh_receipt'
    && earlier.producer === 'dsh' && earlier.task_id === taskId && earlier.task_sha256 === taskRecord.ref.sha256 && earlier.session_id === session
    && samePath(earlier.cwd, root) && earlier.state === 'needs_followup' && earlier.execution_allowed === false
    && facts?.state === 'blocked_before_plan_publication' && facts.acquisition_scope === 'project_folder'
    && facts.item_rank === inputs.request_item_rank && sameRef(facts.authorization_ref, task.authorization_ref)
    && sameRef(facts.frozen_selection_ref, inputs.frozen_selection_ref) && sameRef(facts.scope_receipt_ref, inputs.scope_receipt_ref)
    && sameRef(facts.transfer_request_ref, inputs.transfer_request_ref) && facts.read_only_stage_passed === true
    && facts.prior_journal_check?.matching_operation_count === 0 && facts.prior_journal_check.published_plan_present === false
    && facts.required_run_code_available === false && facts.publish_confirmed_selection_called === false
    && facts.run_confirmed_plan_called === false && facts.plan_published_this_attempt === false
    && facts.browser_actions_taken === false && facts.pause_or_queue_changed === false
    && facts.operation_id === null && facts.saved_target_object_id === null
    && facts.cloud_submissions === 0 && facts.transfers === 0 && facts.downloads === 0, 'PROVEN_BEFORE_EFFECT_PREFLIGHT_REQUIRED');
    preflight = { preflightRef: preflightRecord.ref };
  } else {
    preflight = await automaticBatchPreflight(root, task, taskRecord.ref, session, browser, routeRecord.ref, acceptance, preflightRecord, publishedPlan);
  }
  return { taskRef: taskRecord.ref, routeRef: routeRecord.ref, ...preflight, browser,
    itemRank: inputs.request_item_rank, attemptRef: attempt.ref, acceptanceRef: acceptance.ref };
}

function nativeSlot(taskId, suffix = '') {
  const base = `${DISPATCHES}/${taskId}.native${suffix}`;
  return { markerPath: `${base}-attempt.json`, receiptPath: `${RECEIPTS}/${taskId}-native${suffix}-run.json`,
    admissionPath: `${base}-admission.json` };
}

async function nativeSlotState(root, slot) {
  const [noAttempt, noReceipt] = await Promise.all([slot.markerPath, slot.receiptPath].map(path => absent(join(root, path))));
  requireFact(noAttempt === noReceipt, NO_REPLAY);
  return noAttempt ? 'unused' : 'recorded';
}

async function priorSafeStop(root, slot, taskId, session, handoff) {
  const [previous, earlier] = await Promise.all([record(root, slot.markerPath), record(root, slot.receiptPath)]);
  const marker = previous.value;
  const receipt = earlier.value;
  const proof = receipt.result?.confirmed_transfer;
  const previousAt = Date.parse(proof?.observed_at);
  const attemptedAt = Date.parse(marker.observed_at);
  requireFact(marker.schema_version === 1 && marker.taskId === taskId && marker.sessionId === session
    && sameRef(marker.taskRef, handoff.taskRef) && sameRef(marker.attemptRef, handoff.attemptRef)
    && sameRef(marker.acceptanceRef, handoff.acceptanceRef) && sameRef(marker.preflightRef, handoff.preflightRef)
    && receipt.schema_version === 1 && receipt.plan_version === 'V4' && receipt.record_type === 'dsh_receipt'
    && receipt.producer === 'dsh' && receipt.task_id === taskId && receipt.task_sha256 === handoff.taskRef.sha256
    && receipt.session_id === session && samePath(receipt.cwd, root) && receipt.execution_allowed === true
    && receipt.state === 'needs_followup' && proof?.state === 'stopped_before_submission'
    && proof.reason === ROOT_PREFLIGHT_STOP && proof.cloud_submissions === 0 && proof.human_verification === false
    && Array.isArray(proof.verified) && proof.verified.length === 0 && Array.isArray(proof.unresolved) && proof.unresolved.length === 0
    && proof.acquisition_scope === 'project_folder' && proof.item_rank === handoff.itemRank
    && /^_exchange\/dsh\/plans\/[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}\.json$/.test(proof.plan_ref?.path ?? '')
    && SHA.test(proof.plan_ref?.sha256 ?? '') && sameRef(proof.plan_ref, marker.planRef)
    && Number.isFinite(attemptedAt) && Number.isFinite(previousAt) && attemptedAt <= previousAt,
  'ONLY_PROVEN_ROOT_PREFLIGHT_ZERO_EFFECT_MAY_CONTINUE');
  return { marker, proof, attemptRef: previous.ref, receiptRef: earlier.ref, previousAt, attemptedAt };
}

function checkAdmission(record, handoff, prior, clock, reason) {
  const a = record.value;
  const at = Date.parse(a.observed_at);
  const age = clock - at;
  requireFact(a.schema_version === 1 && a.producer === 'codex-control' && a.reason === ROOT_PREFLIGHT_STOP
    && sameRef(a.taskRef, handoff.taskRef) && sameRef(a.priorAttemptRef, prior.attemptRef)
    && sameRef(a.priorReceiptRef, prior.receiptRef) && Number.isFinite(age) && age >= 0 && age <= 1800000
    && prior.previousAt <= at, reason);
  return { admissionRef: record.ref, priorAttemptRef: prior.attemptRef, priorReceiptRef: prior.receiptRef };
}

async function attemptSlot(root, taskId, session, handoff) {
  const first = nativeSlot(taskId);
  const second = nativeSlot(taskId, '-followup');
  const third = nativeSlot(taskId, '-corrective');
  const [firstState, secondState, thirdState] = await Promise.all([first, second, third].map(slot => nativeSlotState(root, slot)));
  if (handoff.scopeRenewal) {
    requireFact(firstState === 'recorded' && secondState === 'recorded' && thirdState === 'unused', NO_REPLAY);
    return { ...third, existingPlan: handoff.scopeRenewal.existingPlan, corrective: handoff.scopeRenewal.corrective };
  }
  if (handoff.journalFollowup) {
    requireFact(firstState === 'recorded' && secondState === 'unused' && thirdState === 'unused', NO_REPLAY);
    return { ...second, existingPlan: handoff.journalFollowup.existingPlan, followup: handoff.journalFollowup.followup };
  }
  if (firstState === 'unused') {
    requireFact(secondState === 'unused' && thirdState === 'unused', NO_REPLAY);
    return first;
  }
  requireFact(thirdState === 'unused' && (secondState === 'unused' ? !await absent(join(root, second.admissionPath))
    : !await absent(join(root, third.admissionPath))), NO_REPLAY);
  const [prior, followupAdmission] = await Promise.all([
    priorSafeStop(root, first, taskId, session, handoff), record(root, second.admissionPath),
  ]);
  if (secondState === 'unused') {
    return { ...second, existingPlan: prior.marker.planRef,
      followup: checkAdmission(followupAdmission, handoff, prior, Date.now(), 'FRESH_NATIVE_FOLLOWUP_ADMISSION_REQUIRED') };
  }
  const [followup, correction, repairedSha] = await Promise.all([
    priorSafeStop(root, second, taskId, session, handoff), record(root, third.admissionPath), sourceDigest(root, SOURCE_UI_PATH),
  ]);
  const followupChain = checkAdmission(followupAdmission, handoff, prior, followup.attemptedAt, 'NATIVE_FOLLOWUP_CHAIN_UNPROVEN');
  const corrective = checkAdmission(correction, handoff, prior, Date.now(), 'FRESH_NATIVE_CORRECTIVE_ADMISSION_REQUIRED');
  const repairedSourceRef = { path: SOURCE_UI_PATH, sha256: repairedSha };
  requireFact(Object.keys(followupChain).every(key => sameRef(followupChain[key], followup.marker.followup?.[key])
    && sameRef(followupChain[key], followup.proof.followup?.[key]))
    && sameRef(followup.marker.planRef, prior.marker.planRef) && sameRef(correction.value.followupAttemptRef, followup.attemptRef)
    && sameRef(correction.value.followupReceiptRef, followup.receiptRef) && sameRef(correction.value.repairedSourceRef, repairedSourceRef)
    && followup.previousAt <= Date.parse(correction.value.observed_at), 'NATIVE_CORRECTIVE_SCOPE_OR_SOURCE_UNPROVEN');
  return { ...third, existingPlan: prior.marker.planRef, corrective: { ...corrective,
    followupAttemptRef: followup.attemptRef, followupReceiptRef: followup.receiptRef, repairedSourceRef } };
}

function nativeTools(executor, exec, browser, root) {
  requireFact(typeof executor?.setExecutor === 'function' && typeof executor.execute === 'function' && typeof executor.get === 'function'
    && exec?.toolSet && exec?.signal && typeof exec.signal.throwIfAborted === 'function', 'CURRENT_NATIVE_TOOLSET_REQUIRED');
  requireFact(METHODS.every(name => executor.get(name, exec.agent, exec.toolSet) !== undefined), 'REQUIRED_NATIVE_COMPONENTS_NOT_PUBLISHED');
  let concluded = false;
  const tools = Object.fromEntries(METHODS.map(name => [name, async args => {
    exec.signal.throwIfAborted();
    requireFact(!concluded, 'HOST_TURN_CONCLUDED');
    if (name === 'dsh_browser_switch_tab') {
      requireFact([browser.panTab, browser.accountTab].includes(args.tabId), 'OUT_OF_SCOPE_BROWSER_TAB');
    }
    if (name === 'dsh_browser_do') {
      requireFact(Array.isArray(args.steps) && !args.steps.some(step => step.open || step.wait_url), 'SHARE_NAVIGATION_NOT_ALLOWED');
    }
    if (name === 'dsh_browser_execute' && args.args !== undefined) {
      requireFact(Array.isArray(args.args) && args.args.every(value => typeof value === 'string'), 'NATIVE_BROWSER_ARGS_MUST_BE_STRINGS');
    }
    const callId = `wa-native-${randomUUID()}`;
    const answer = await executor.execute({ calls: [{ type: 'tool-call', id: callId, name, arguments: JSON.stringify(args) }],
      agent: exec.agent, toolSet: exec.toolSet, signal: exec.signal });
    const result = answer?.results?.[0];
    requireFact(answer?.results?.length === 1 && result?.callId === callId, 'EXACT_NATIVE_TOOL_RESULT_REQUIRED');
    for (const context of answer.additionalContexts ?? []) exec.deferContext(context);
    if (answer.concluded === true) {
      concluded = true;
      exec.concludeTurn();
    }
    requireFact(result.result?.isError === false && Object.hasOwn(result.result, 'value'), 'NATIVE_COMPONENT_UNAVAILABLE');
    return result.result.value;
  }]));
  // The Native preset may hide the generic read tool when dsh-ops is active.
  // Use its scoped canonical results for only the three project-owned input scripts.
  const { ops_read_files: readFiles, ...surface } = tools;
  return Object.freeze({ ...surface, async read({ file_path }) {
    requireFact(ENGINE_FILES.some(path => samePath(join(root, path), file_path)), 'FIXED_ENGINE_SOURCE_REQUIRED');
    const result = await readFiles({ files: [{ path: file_path, offset: 1, limit: 1000 }] });
    const row = result?.data?.items?.[0];
    const lines = row?.items;
    requireFact(result?.status === 'completed' && result.data.complete === true && result.data.items.length === 1
      && row.complete === true && Number.isSafeInteger(row.lineCount) && Array.isArray(lines) && lines.length === row.lineCount
      && lines.every((line, i) => line.line === i + 1 && typeof line.text === 'string' && line.truncatedInLine !== true),
    'COMPLETE_NATIVE_ENGINE_SOURCE_REQUIRED');
    return { totalLines: row.lineCount, lines };
  } });
}

const missingTabUrl = value => value === undefined || value === null || value === '';

function currentBrowser(state, expected, observedAccountUrl) {
  return state?.session === expected.browserSession && Array.isArray(state.tabs)
    && state.tabs.some(x => x.active === true && x.id === expected.panTab)
    && state.tabs.some(x => {
      const url = missingTabUrl(x.url) ? observedAccountUrl : x.url;
      return x.id === expected.accountTab && typeof url === 'string'
        && /^https:\/\/pan\.baidu\.com\/disk\/main(?:[#/?]|$)/.test(url);
    });
}

function boundTabs(state, expected) {
  if (state?.session !== expected.browserSession || !Array.isArray(state.tabs)
      || state.tabs.filter(tab => tab.active === true).length !== 1) return null;
  const account = state.tabs.filter(tab => tab.id === expected.accountTab);
  const share = state.tabs.filter(tab => tab.id === expected.panTab);
  return account.length === 1 && share.length === 1 ? { account: account[0], share: share[0] } : null;
}

function officialTabUrl(value) {
  if (typeof value !== 'string' || /[\x00-\x20\x7f]/.test(value)) return null;
  try {
    const url = new URL(value);
    return url.origin === 'https://pan.baidu.com' && !url.username && !url.password ? url : null;
  } catch {
    return null;
  }
}

function officialAccount(value) {
  return officialTabUrl(value)?.pathname === '/disk/main';
}

function pinnedShare(value, expectedSha) {
  const url = officialTabUrl(value);
  const share = url?.pathname.match(/^\/s\/(1[A-Za-z0-9_-]{1,128})\/?$/);
  return Boolean(share && ![...url.searchParams.keys()].some(name => /^(pwd|accesscode|password)$/i.test(name))
    && HASH(url.origin + '/s/' + share[1]) === expectedSha);
}

async function verifyBoundBrowser(tools, handoff) {
  const expected = handoff.browser;
  let state = await tools.dsh_browser_session({});
  const hasSharePin = SHA.test(handoff.shareSha ?? '');
  if (currentBrowser(state, expected) && !handoff.browserStopRef && !hasSharePin) {
    requireFact(state.tabs.some(tab => tab.id === expected.accountTab && officialAccount(tab.url)), ORIGINAL_BROWSER_STOP);
    return;
  }
  const initial = boundTabs(state, expected);
  requireFact(initial && hasSharePin && pinnedShare(initial.share.url, handoff.shareSha), ORIGINAL_BROWSER_STOP);

  let observedAccountUrl = initial.account.url;
  const switchTo = async tabId => {
    const result = await tools.dsh_browser_switch_tab({ tabId });
    requireFact(result?.switched === true, ORIGINAL_BROWSER_STOP);
    return tools.dsh_browser_session({});
  };
  if (missingTabUrl(observedAccountUrl)) {
    const accountView = initial.account.active === true ? initial : boundTabs(await switchTo(expected.accountTab), expected);
    requireFact(accountView?.account.active === true, ORIGINAL_BROWSER_STOP);
    observedAccountUrl = accountView.account.url;
    if (missingTabUrl(observedAccountUrl)) {
      const proof = await tools.dsh_browser_execute({ script:
        'window.top === window && location.origin === "https://pan.baidu.com" && location.pathname === "/disk/main"' });
      const checked = boundTabs(await tools.dsh_browser_session({}), expected);
      requireFact(checked?.account.active === true, ORIGINAL_BROWSER_STOP);
      if (proof?.ok === true && proof.value === 'true'
          && (missingTabUrl(checked.account.url) || officialAccount(checked.account.url))) {
        observedAccountUrl = 'https://pan.baidu.com/disk/main';
      }
    }
    state = await switchTo(expected.panTab);
  } else {
    requireFact(officialAccount(observedAccountUrl), ORIGINAL_BROWSER_STOP);
    if (initial.share.active !== true) state = await switchTo(expected.panTab);
  }
  const restored = boundTabs(state, expected);
  requireFact(restored && officialAccount(observedAccountUrl)
    && (missingTabUrl(restored.account.url) || officialAccount(restored.account.url))
    && restored.share.active === true && pinnedShare(restored.share.url, handoff.shareSha)
    && currentBrowser(state, expected, observedAccountUrl), ORIGINAL_BROWSER_STOP);
}

async function append(tools, path, payload) {
  const content = JSON.stringify(payload, null, 2) + '\n';
  const revision = HASH(content);
  const written = await tools.ops_write_file({ path, content, expectedRevision: 'absent' });
  requireFact(written?.status === 'completed' && written.data?.revision === revision, 'NATIVE_RECORD_WRITE_UNPROVEN');
  const back = await tools.ops_stat({ path });
  requireFact(back?.status === 'completed' && back.data?.revision === revision
    && back.data.bytes === Buffer.byteLength(content), 'NATIVE_RECORD_READBACK_UNPROVEN');
}

async function sourceDigest(root, file, maxBytes = 1024 * 1024) {
  const path = join(root, file);
  const info = await regular(path, 'file');
  requireFact(info.size > 0 && info.size < maxBytes, 'BOUNDED_ENGINE_SOURCE_REQUIRED');
  const bytes = await readFile(path);
  requireFact(bytes.length === info.size, 'ENGINE_SOURCE_CHANGED_DURING_LOAD');
  return HASH(bytes);
}

async function engineRevision(root) {
  const files = [FAST_PATH, SOURCE_UI_PATH,
    '_ingest/wangzjk-to-pan/current-account-ui.mjs', '_ingest/wangzjk-to-pan/capacity-ui.mjs'];
  const digests = await Promise.all(files.map(file => sourceDigest(root, file)));
  return HASH(digests.join(':'));
}

export async function loadProjectEngine(root) {
  const revision = await engineRevision(root);
  const url = pathToFileURL(join(root, FAST_PATH));
  url.searchParams.set('waNativeEngine', revision);
  const engine = await import(url.href);
  requireFact(await engineRevision(root) === revision, 'ENGINE_SOURCE_CHANGED_DURING_LOAD');
  return engine;
}

function resultProjection(value) {
  const verified = (value?.verified ?? []).filter(row => OPERATION.test(row?.operation_id ?? '')
    && row.state === 'saved_root_verified' && Array.isArray(row.target_ids) && row.target_ids.length === 1
    && /^[0-9]{1,32}$/.test(row.target_ids[0])).map(row => ({ operation_id: row.operation_id,
    state: row.state, target_ids: row.target_ids }));
  const knownResults = Array.isArray(value?.results) && value.results.every(row => [0, 1].includes(row?.cloud_submissions));
  const count = value?.cloud_submissions === null ? null
    : knownResults ? value.results.reduce((total, row) => total + row.cloud_submissions, 0) : value?.cloud_submissions;
  const cloudSubmissions = verified.length === 1 ? 1 : (count === 0 || count === 1) && value?.run_interrupted !== true ? count : null;
  const unresolved = (value?.unresolved ?? []).filter(id => OPERATION.test(id));
  const transferred = verified.length === 1 && unresolved.length === 0;
  const reason = [value?.blocked, value?.reason].find(code => typeof code === 'string' && /^[A-Z0-9_]{1,110}$/.test(code));
  return { state: transferred ? 'transferred' : cloudSubmissions === 0 ? 'stopped_before_submission' : 'readback_required',
    cloud_submissions: cloudSubmissions, verified, unresolved, human_verification: value?.human_verification === true,
    ...(reason ? { reason } : {}) };
}

export async function runFormal({ root, args, exec, executor, loadFast = loadProjectEngine }) {
  let markerCreated = false;
  let planPublished = false;
  let cloudCount;
  try {
    requireFact(object(args) && Object.keys(args).length === 1 && typeof args.taskId === 'string'
      && TASK_PATTERN.test(args.taskId), 'EXACT_FORMAL_TASK_ID_REQUIRED');
    const taskId = args.taskId;
    const session = exec?.agent?.id;
    requireFact(typeof session === 'string' && SESSION.test(session), 'ORIGINAL_DEDICATED_SESSION_REQUIRED');
    await Promise.all([root, join(root, DISPATCHES), join(root, RECEIPTS)].map(path => regular(path, 'directory')));
    const handoff = await acceptedHandoff(root, taskId, session);
    const slot = await attemptSlot(root, taskId, session, handoff);
    const tools = nativeTools(executor, exec, handoff.browser, root);
    await verifyBoundBrowser(tools, handoff);
    const fast = await loadFast(root);
    // This calls the current Python stage and checks the actual Journal even when the plan is already published.
    const result = await fast.publishConfirmedSelection(tools, handoff.taskRef);
    if (result?.published !== true || !result.plan_ref) {
      const reason = /^[A-Z0-9_]{1,110}$/.test(result?.reason ?? '') ? result.reason : 'FORMAL_PLAN_PUBLICATION_NOT_PROVEN';
      return { state: 'plan_not_published', reason, cloud_submissions: 0 };
    }
    planPublished = true;
    const current = await acceptedHandoff(root, taskId, session, result.plan_ref);
    requireFact(['taskRef', 'routeRef', 'preflightRef', 'browserStopRef', 'contractRefreshRef', 'attemptRef', 'acceptanceRef']
      .every(key => sameRef(handoff[key], current[key])), 'ACCEPTED_HANDOFF_CHANGED_BEFORE_EXECUTION');
    const rechecked = await attemptSlot(root, taskId, session, current);
    requireFact(rechecked.markerPath === slot.markerPath
      && sameRef(rechecked.followup?.admissionRef, slot.followup?.admissionRef)
      && sameRef(rechecked.corrective?.admissionRef, slot.corrective?.admissionRef)
      && (!slot.existingPlan || sameRef(slot.existingPlan, result.plan_ref)), 'NATIVE_FOLLOWUP_HANDOFF_OR_PLAN_CHANGED');
    const history = { ...(slot.followup ? { followup: slot.followup } : {}),
      ...(slot.corrective ? { corrective: slot.corrective } : {}) };
    const markerPayload = { schema_version: 1, taskId, sessionId: session, taskRef: handoff.taskRef,
      planRef: result.plan_ref, attemptRef: handoff.attemptRef, acceptanceRef: handoff.acceptanceRef,
      preflightRef: handoff.preflightRef, observed_at: new Date().toISOString(), ...history,
      ...(handoff.contractRefreshRef ? { contractRefreshRef: handoff.contractRefreshRef } : {}) };
    // The compare-and-create file remains even if the host's result is lost after submission.
    // Existing claims, platform/account gates and fresh authorizations are checked again inside fast-agent.
    await append(tools, join(root, slot.markerPath), markerPayload);
    markerCreated = true;
    let resultBody;
    try {
      resultBody = resultProjection(await fast.runConfirmedPlan(tools, { taskRef: handoff.taskRef, planRef: result.plan_ref }));
    } catch {
      resultBody = { state: 'readback_required', cloud_submissions: null, verified: [], unresolved: [],
        reason: 'NATIVE_EXECUTION_INTERRUPTED_READ_JOURNAL' };
    }
    cloudCount = resultBody.cloud_submissions;
    const receipt = { schema_version: 1, plan_version: 'V4', record_type: 'dsh_receipt', producer: 'dsh',
      task_id: taskId, task_sha256: handoff.taskRef.sha256, session_id: session, cwd: slash(root),
      state: resultBody.state === 'transferred' ? 'completed' : 'needs_followup', execution_allowed: true,
      result: { confirmed_transfer: { ...resultBody, observed_at: new Date().toISOString(), plan_ref: result.plan_ref,
        acquisition_scope: 'project_folder', item_rank: handoff.itemRank, ...history } } };
    await append(tools, join(root, slot.receiptPath), receipt);
    return { state: resultBody.state, cloud_submissions: cloudCount, receipt: slot.receiptPath };
  } catch (error) {
    return { state: markerCreated ? 'reconcile_attempt' : 'stopped',
      reason: error instanceof Refusal ? error.message : 'NATIVE_COMPONENT_UNAVAILABLE',
      cloud_submissions: markerCreated ? cloudCount ?? null : null, plan_published: planPublished };
  }
}
