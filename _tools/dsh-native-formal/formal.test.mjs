import { createHash } from 'node:crypto';
import { copyFile, lstat, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { basename, dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';
import test from 'node:test';
import { dedicatedWorkspace, loadProjectEngine, runFormal } from './formal.mjs';
import { observeOpenedProjectFolder } from '../../_ingest/wangzjk-to-pan/v4-source-ui.mjs';

const taskId = `transfer-${'1'.repeat(40)}`;
const sessionId = 'session-11111111-1111-4111-8111-111111111111';
const operationId = `op-${'a'.repeat(64)}`;
const browser = { browserSession: 'browser-original', panTab: 'share-parent', accountTab: 'account-current' };
const dispatch = `.runtime/v4-dsh-control-dispatches/${taskId}`;
const dedicated = '.runtime/dsh-worldanalysis';
const beforePath = `_exchange/dsh/receipts/${taskId}.json`;
const afterPath = `_exchange/dsh/receipts/${taskId}-native-run.json`;
const followupPath = `_exchange/dsh/receipts/${taskId}-native-followup-run.json`;
const correctivePath = `_exchange/dsh/receipts/${taskId}-native-corrective-run.json`;
const primaryMarker = `${dispatch}.native-attempt.json`;
const followupMarker = `${dispatch}.native-followup-attempt.json`;
const correctiveMarker = `${dispatch}.native-corrective-attempt.json`;
const sourcePath = '_ingest/wangzjk-to-pan/v4-source-ui.mjs';
const rootPreflightStop = 'LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED';
const browserGuardStop = 'ORIGINAL_BOUND_BROWSER_REQUIRED';
const officialShare = 'https://pan.baidu.com/s/1SyntheticFixture';
const officialAccount = 'https://pan.baidu.com/disk/main';
const hash = bytes => createHash('sha256').update(bytes).digest('hex');

async function fixture(t, { changedBrowser = false, missingTool = '', uncertain = false, unsafeStep = false,
  stopAtRoot = false, rootStops = stopAtRoot ? 1 : 0, refuseFollowupWithJournal = false, engineResult, automatic,
  browserOptions = {}, journalRootStop = false, renewedScopeStop = false } = {}) {
  const storage = resolve('.runtime');
  await mkdir(storage, { recursive: true });
  const parent = await realpath(storage);
  const root = await mkdtemp(join(parent, 'native-formal-test-'));
  t.after(async () => {
    const resolved = await realpath(root);
    if (dirname(resolved) === parent && basename(resolved).startsWith('native-formal-test-')) {
      await rm(resolved, { recursive: true });
    }
  });
  async function put(path, value) {
    const disk = join(root, path);
    await mkdir(dirname(disk), { recursive: true });
    const text = JSON.stringify(value);
    await writeFile(disk, text);
    return { path, sha256: hash(text) };
  }
  const proof = path => ({ path, sha256: 'a'.repeat(64) });
  const authorization_ref = proof('user-confirmation');
  const frozen_selection_ref = proof('selection');
  let scope_receipt_ref = proof('same-root-readback');
  let transfer_request_ref = proof('request');
  let automaticBindings = {};
  const contractStop = ['contract-repair', 'contract-rejected'].includes(automatic);
  const acceptedAt = journalRootStop || renewedScopeStop ? new Date().toISOString() : '2026-11-30T13:23:25.715Z';
  const target = '/apps/fixture';
  if (automatic) {
    const requestId = 'transfer-' + '2'.repeat(40);
    const scopeId = requestId + '-scope-' + 'd'.repeat(24);
    const article = { item_rank: 1, site_id: 'wangzjk.com', article_id: '123', article_revision: 'rev', resource_version_id: 'version' };
    transfer_request_ref = await put('_exchange/control/transfer-requests/' + requestId + '.json', {
      record_id: requestId, record_type: 'transfer_request', producer: 'codex-control', transport_first: true,
      order_mode: 'strict', execution_allowed: false, receive_target: target, items: [article],
    });
    const current_account_ref = proof('_exchange/control/decisions/' + requestId + '-current-account.json');
    const capacity_policy_ref = proof('_exchange/control/decisions/' + requestId + '-elastic-capacity.json');
    const scoped = { transfer_request_ref, current_account_ref, capacity_policy_ref };
    automaticBindings = { current_account_ref, capacity_policy_ref, receive_target: target,
      batch_order_ref: proof('_exchange/control/decisions/' + requestId + '-user-work-order.json') };
    const scopeTask = await put('_exchange/control/tasks/' + scopeId + '.json', {
      task_id: scopeId, target_role: 'dedicated_dsh', execution_allowed: false, authorization_ref: null,
      inputs: { ...scoped, kind: 'dedicated_transfer_readback', acquisition_scope: 'project_folder', item_rank: 1 },
    });
    scope_receipt_ref = await put('_exchange/dsh/receipts/' + scopeId + '.json', {
      schema_version: 1, plan_version: 'V4', record_type: 'dsh_receipt', producer: 'dsh',
      execution_allowed: false, state: 'needs_followup', task_id: scopeId, task_sha256: scopeTask.sha256, session_id: sessionId, cwd: root,
      result: { dedicated_transfer_readback: { ...scoped, acquisition_scope: 'project_folder',
        evidence_class: 'normal_dsh_browser_readback', cloud_submissions: 0, account_matches: true, account_logged_in: true,
        current_official_challenge_visible: false, target_readback_verified: true, target, browser_binding: browser,
        cloud_children_accessed: false, cloud_subdirectories_entered_or_listed: false, original_share_tab_restored: contractStop ? undefined : true,
        legacy_queue_changed: false, item_results: [{ ...article, browser_tab_id: browser.panTab, project_folder_visible: true,
          root_count: 1, canonical_share_sha256: hash(officialShare), security_verification_visible: false,
          login_required: false, site_rejection_visible: contractStop ? undefined : false }],
      } },
    });
  }
  const bindings = { authorization_ref, frozen_selection_ref, scope_receipt_ref, transfer_request_ref };
  const taskRef = await put(`_exchange/control/tasks/${taskId}.json`, {
    schema_version: 1, plan_version: 'V4', record_type: 'control_task', producer: 'codex-control',
    state: 'ready', execution_allowed: true, target_role: 'dedicated_dsh', target_session_id: sessionId,
    task_id: taskId, authorization_ref, inputs: { ...bindings, ...automaticBindings, kind: 'confirmed_transfer', request_item_rank: 1,
      acquisition_scope: 'project_folder' },
  });
  const desktop = await put(`${dedicated}/desktop-session-readback.json`, {
    schema_version: 2, purpose: 'read_only_preflight', project_path: '.', session_id: sessionId,
  });
  const routeRef = await put(`${dedicated}/transfer-route.json`, { mode: 'dedicated', schema_version: 1, revision: 1,
    session_id: sessionId, task_ref: taskRef, browser_binding: browser, desktop_binding_ref: desktop, readback_ref: scope_receipt_ref });
  const attempt = { taskId, sha256: taskRef.sha256, sessionId, cursorBefore: 4912 };
  await put(`${dispatch}.attempt.json`, { ...attempt, owner: { protocol: 2, pid: 10 } });
  const acceptance_ref = await put(`${dispatch}.accepted.json`,
    { ...attempt, at: acceptedAt, accepted: true, requestId: '11111111-1111-4111-8111-111111111111' });
  const originalBrowserStop = automatic?.startsWith('browser-guard');
  if (automatic === 'prior-stop' || automatic === 'unknown-effect' || originalBrowserStop || contractStop) {
    const native_tool_return = { state: 'stopped', reason: originalBrowserStop ? browserGuardStop : contractStop ? 'PINNED_BATCH_MOTHER_FOLDER_PREFLIGHT_REQUIRED' : 'NATIVE_COMPONENT_UNAVAILABLE',
      cloud_submissions: null, plan_published: false,
      ...(originalBrowserStop ? { runner_version: automatic === 'browser-guard-wrong-version' ? '1.0.4' : '1.0.5' } : contractStop ? { runner_version: '1.0.6' } : {}) };
    const stopRef = await put(beforePath, { schema_version: 1, plan_version: 'V4', record_type: 'dsh_receipt', producer: 'dsh',
      task_id: taskId, task_sha256: taskRef.sha256, session_id: sessionId, cwd: root, execution_allowed: false, state: 'needs_followup',
      ...(originalBrowserStop ? { authorization_ref } : {}),
      result: { confirmed_transfer: { ...native_tool_return, state: 'native_tool_stopped', acquisition_scope: 'project_folder',
        item_rank: 1, authorization_ref, acceptance_ref, native_tool_return, native_tool_call_count: 1, observed_at: acceptedAt,
        postcondition_files: { formal_plan_present: false, native_attempt_marker_present: false, native_run_receipt_present: false },
        saved_target_object_id: null, saved_target_readback_verified: false, download_started: false,
        prior_claim_or_journal_effect_verified: false, alternate_ui_submission_attempted: automatic === 'unknown-effect',
        cloud_children_accessed_by_operator: false, legacy_queue_changed_by_operator: false,
        ...(originalBrowserStop ? { human_verification: null, scope_receipt_ref: automatic === 'browser-guard-wrong-scope'
          ? { ...scope_receipt_ref, sha256: 'e'.repeat(64) } : scope_receipt_ref } : {}),
      } },
    });
    if (contractStop) {
      const requestId = 'transfer-' + '2'.repeat(40);
      const refreshId = requestId + '-scope-' + '3'.repeat(24);
      const observed_at = new Date().toISOString();
      const pins = { transfer_request_ref, current_account_ref: automaticBindings.current_account_ref,
        capacity_policy_ref: automaticBindings.capacity_policy_ref };
      const refreshRef = await put(`_exchange/control/tasks/${refreshId}.json`, {
        task_id: refreshId, target_role: 'dedicated_dsh', execution_allowed: false, inputs: pins,
      });
      await put(`_exchange/control/decisions/${taskId}-bootstrap-refresh.json`, {
        record_type: 'native_bootstrap_refresh', reason: native_tool_return.reason, producer: 'codex-control',
        execution_allowed: false, task_ref: taskRef, stop_ref: stopRef, route_ref: routeRef,
        acceptance_ref, authorization_ref, scope_ref: scope_receipt_ref, request_ref: transfer_request_ref,
        batch_order_ref: automaticBindings.batch_order_ref, refresh_task_ref: refreshRef,
      });
      await put(`.runtime/v4-dsh-control-dispatches/${refreshId}.accepted.json`, {
        taskId: refreshId, sessionId, sha256: refreshRef.sha256, accepted: true, at: observed_at,
      });
      await put(`_exchange/dsh/receipts/${refreshId}.json`, {
        task_id: refreshId, task_sha256: refreshRef.sha256, session_id: sessionId, cwd: root, producer: 'dsh',
        record_type: 'dsh_receipt', state: 'needs_followup', execution_allowed: false,
        result: { dedicated_transfer_readback: { ...pins, observed_at, original_share_tab_restored: true,
          cloud_submissions: 0, target, target_readback_verified: true, account_matches: true,
          current_official_challenge_visible: false, browser_binding: browser,
          item_results: [{ item_rank: 1, browser_tab_id: browser.panTab,
            site_rejection_visible: automatic === 'contract-rejected' }],
        } },
      });
    }
  }
  if (automatic === 'browser-guard-existing-plan') await put(`_exchange/dsh/plans/${taskId}.json`, { taskId });
  if (!automatic) await put(beforePath, { schema_version: 1, plan_version: 'V4', record_type: 'dsh_receipt', producer: 'dsh', task_id: taskId,
    task_sha256: taskRef.sha256, session_id: sessionId, cwd: root, state: 'needs_followup', execution_allowed: false,
    result: { confirmed_transfer: { ...bindings, state: 'blocked_before_plan_publication', acquisition_scope: 'project_folder',
      item_rank: 1, read_only_stage_passed: true, prior_journal_check: { matching_operation_count: 0, published_plan_present: false },
      required_run_code_available: false, publish_confirmed_selection_called: false, run_confirmed_plan_called: false,
      plan_published_this_attempt: false, browser_actions_taken: false, pause_or_queue_changed: false, operation_id: null,
      saved_target_object_id: null, cloud_submissions: 0, transfers: 0, downloads: 0 } } });
  const exec = { agent: { id: sessionId }, toolSet: {}, signal: new AbortController().signal };
  const calls = [];
  const switches = [];
  let activeTab = browserOptions.activeTab ?? browser.panTab;
  const executor = { setExecutor() {},
    get(name, viewedAgent, toolSet) {
      assert.equal(viewedAgent, exec.agent);
      assert.equal(toolSet, exec.toolSet);
      return name === missingTool ? undefined : {};
    },
    async execute({ calls: submitted, agent, toolSet, signal }) {
      assert.equal(agent, exec.agent);
      assert.equal(toolSet, exec.toolSet);
      assert.equal(signal, exec.signal);
      assert.equal(submitted.length, 1);
      const { id, name, arguments: raw } = submitted[0];
      calls.push(name);
      const args = JSON.parse(raw);
      let value;
      if (name === 'dsh_browser_session') {
        value = { session: changedBrowser ? 'browser-replaced' : browser.browserSession, tabs: [
          { id: browser.panTab, active: activeTab === browser.panTab,
            url: browserOptions.initialShareUrl ?? (browserOptions.changedRestoredShare && switches.at(-1) === browser.panTab
              ? 'https://pan.baidu.com/s/1DifferentFixture' : officialShare) },
          ...(!browserOptions.missingAccount ? [{ id: browser.accountTab, active: activeTab === browser.accountTab,
            url: browserOptions.accountUrl ?? (browserOptions.hideAccountUrl
              || browserOptions.hideInactiveAccountUrl && activeTab !== browser.accountTab ? undefined : officialAccount) }] : []),
        ] };
      } else if (name === 'dsh_browser_switch_tab') {
        assert.ok([browser.panTab, browser.accountTab].includes(args.tabId));
        switches.push(args.tabId);
        activeTab = args.tabId;
        value = { switched: true };
      } else if (name === 'dsh_browser_execute') {
        assert.equal(activeTab, browser.accountTab);
        assert.equal(args.script, 'window.top === window && location.origin === "https://pan.baidu.com" && location.pathname === "/disk/main"');
        value = { ok: true, value: browserOptions.accountDomProof === false ? 'false' : 'true' };
      } else if (name === 'ops_write_file') {
        assert.equal(args.expectedRevision, 'absent');
        assert.ok([primaryMarker, afterPath, followupMarker, followupPath, correctiveMarker, correctivePath]
          .map(path => join(root, path)).includes(args.path));
        await writeFile(args.path, args.content, { flag: 'wx' });
        value = { status: 'completed', data: { revision: hash(args.content) } };
      } else if (name === 'ops_stat') {
        const bytes = await readFile(args.path);
        value = { status: 'completed', data: { revision: hash(bytes), bytes: bytes.length } };
      } else if (name === 'ops_read_files') {
        assert.deepEqual(args, { files: [{ path: join(root, '_ingest/wangzjk-to-pan/quick-ui.js'), offset: 1, limit: 1000 }] });
        value = { status: 'completed', data: { complete: true, items: [{ complete: true, lineCount: 1,
          items: [{ line: 1, text: '// fixture' }] }] } };
      } else {
        assert.fail(`Unexpected tool: ${name}`);
      }
      return { results: [{ callId: id, result: { isError: false, value } }] };
    },
  };
  let planRef = proof('_exchange/dsh/plans/fixture.json');
  const attempts = [];
  const loadFast = async () => ({
    async publishConfirmedSelection(tools, incoming) {
      assert.deepEqual(incoming, taskRef);
      if (unsafeStep) await tools.dsh_browser_do({ steps: [{ open: { url: 'https://example.invalid' } }] });
      if (refuseFollowupWithJournal && attempts.length > 0) {
        return { published: false, reason: 'HISTORICAL_OR_UNKNOWN_OPERATION_NO_REPLAY' };
      }
      if (automatic) planRef = await put('_exchange/dsh/plans/' + taskId + '.json', { taskId });
      return { published: true, plan_ref: planRef };
    },
    async runConfirmedPlan(tools, incoming) {
      assert.deepEqual(incoming, { taskRef, planRef });
      await lstat(join(root, [primaryMarker, followupMarker, correctiveMarker][attempts.length]));
      attempts.push(incoming);
      const source = await tools.read({ file_path: join(root, '_ingest/wangzjk-to-pan/quick-ui.js') });
      assert.equal(source.lines[0].text, '// fixture');
      if (uncertain) throw new Error('internal protected data');
      if (journalRootStop && attempts.length === 1 || renewedScopeStop && attempts.length <= 2) {
        return { cloud_submissions: null, run_interrupted: true, blocked: 'PLAN_STOPPED_READ_JOURNAL_NO_REPLAY' };
      }
      if (engineResult) return engineResult;
      if (attempts.length <= rootStops) {
        return { results: [], unresolved: [], verified: [], blocked: rootPreflightStop };
      }
      return { results: [{ cloud_submissions: 1 }], unresolved: [],
        verified: [{ operation_id: operationId, state: 'saved_root_verified', target_ids: ['789'], internal: 'protected' }] };
    },
  });
  const pin = async path => ({ path, sha256: hash(await readFile(join(root, path))) });
  const controlAdmission = async () => ({ schema_version: 1, producer: 'codex-control',
      reason: rootPreflightStop, taskRef, priorAttemptRef: await pin(primaryMarker), priorReceiptRef: await pin(afterPath),
      observed_at: new Date().toISOString() });
  const admitFollowup = async () => put(`${dispatch}.native-followup-admission.json`, await controlAdmission());
  const admitCorrection = async () => {
    const src = join(root, sourcePath);
    await mkdir(dirname(src), { recursive: true });
    await writeFile(src, '// pinned repaired fixture');
    return put(`${dispatch}.native-corrective-admission.json`, { ...await controlAdmission(),
      followupAttemptRef: await pin(followupMarker), followupReceiptRef: await pin(followupPath), repairedSourceRef: await pin(sourcePath) });
  };
  const admitJournal = async () => {
    const files = {
      officialReadbackRef: `_exchange/dsh/receipts/${taskId}-claim-stop-readback.json`,
      journalRef: '_ingest/wangzjk-to-pan/state/journal.json',
      repairedJournalRef: '_ingest/wangzjk-to-pan/lib/journal.py',
      repairedCheckpointRef: '_ingest/wangzjk-to-pan/quick-checkpoint.py',
      repairedFastRef: '_ingest/wangzjk-to-pan/fast-agent.mjs',
      sourcePreclaimRef: `_ingest/wangzjk-to-pan/state/evidence/quick-source-${'1'.repeat(32)}.json`,
      targetPreclaimRef: `_ingest/wangzjk-to-pan/state/evidence/quick-target-occupancy-${'2'.repeat(32)}.json`,
    };
    const pins = Object.fromEntries(await Promise.all(Object.entries(files).map(async ([key, path]) => [key, await put(path, { key })])));
    await put(`${dispatch}.native-followup-admission.json`, { ...await controlAdmission(), ...pins,
      reason: 'JOURNAL_TARGET_REFUSED_BEFORE_CLAIM', routeRef, planRef });
  };
  const renewScope = async ({ rejected = false } = {}) => {
    const requestId = 'transfer-' + '2'.repeat(40);
    const refreshId = requestId + '-scope-' + '4'.repeat(24);
    const pins = { transfer_request_ref, current_account_ref: automaticBindings.current_account_ref,
      capacity_policy_ref: automaticBindings.capacity_policy_ref };
    const refreshTaskRef = await put(`_exchange/control/tasks/${refreshId}.json`, {
      task_id: refreshId, execution_allowed: false, inputs: pins,
    });
    const observed_at = new Date().toISOString();
    const refreshReceiptRef = await put(`_exchange/dsh/receipts/${refreshId}.json`, {
      producer: 'dsh', execution_allowed: false, task_sha256: refreshTaskRef.sha256, session_id: sessionId,
      result: { dedicated_transfer_readback: { ...pins, observed_at, original_share_tab_restored: true,
        cloud_submissions: 0, target, target_readback_verified: true, account_matches: true,
        current_official_challenge_visible: false, browser_binding: browser,
        item_results: [{ site_rejection_visible: rejected }],
      } },
    });
    await put(`.runtime/v4-dsh-control-dispatches/${refreshId}.accepted.json`, {
      taskId: refreshId, sessionId, sha256: refreshTaskRef.sha256, accepted: true, at: observed_at,
    });
    const officialReadbackRef = await put(`_exchange/dsh/receipts/${taskId}-followup-stop-readback.json`, { taskId });
    const older = JSON.parse(await readFile(join(root, `${dispatch}.native-followup-admission.json`), 'utf8'));
    await put(`${dispatch}.native-corrective-admission.json`, { ...older, observed_at,
      reason: 'FRESH_SCOPE_EXPIRED_BEFORE_CLAIM', userEvent: { confirmed_at: observed_at },
      followupAdmissionRef: await pin(`${dispatch}.native-followup-admission.json`),
      followupAttemptRef: await pin(followupMarker), followupReceiptRef: await pin(followupPath),
      officialReadbackRef, refreshTaskRef, refreshReceiptRef });
  };
  return { root, exec, executor, loadFast, calls, switches, attempts, admitFollowup, admitCorrection, admitJournal, renewScope, args: { taskId } };
}

test('uses the pinned batch scope for a first native run and preserves a prior pre-plan stop', async t => {
  for (const mode of ['fresh', 'prior-stop', 'unknown-effect', 'contract-repair', 'contract-rejected']) await t.test(mode, async sub => {
    const setup = await fixture(sub, { automatic: mode });
    const primary = join(setup.root, beforePath);
    const before = mode === 'fresh' ? null : await readFile(primary, 'utf-8');
    const result = await runFormal(setup);
    if (['unknown-effect', 'contract-rejected'].includes(mode)) {
      assert.equal(result.reason, mode === 'unknown-effect' ? 'PROVEN_BEFORE_EFFECT_PREFLIGHT_REQUIRED'
        : 'PINNED_BATCH_MOTHER_FOLDER_PREFLIGHT_REQUIRED');
      assert.equal(result.plan_published, false);
      assert.equal(setup.attempts.length, 0);
    } else {
      assert.equal(result.state, 'transferred');
      assert.equal(setup.attempts.length, 1);
      const marker = JSON.parse(await readFile(join(setup.root, primaryMarker), 'utf-8'));
      assert.match(marker.preflightRef.path, /-scope-[a-f0-9]{24}[.]json$/);
      if (mode === 'contract-repair') assert.match(marker.contractRefreshRef.path, /-scope-3{24}[.]json$/);
      const repeat = await runFormal(setup);
      assert.equal(repeat.reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
      assert.equal(setup.attempts.length, 1);
    }
    if (before === null) await assert.rejects(lstat(primary), { code: 'ENOENT' });
    else assert.equal(await readFile(primary, 'utf-8'), before);
  });
});

test('proves a concealed account page by focusing only pinned tabs, then restores the exact share', async t => {
  for (const [label, browserOptions, expectedSwitches, expectedExecute] of [
    ['inactive account has no URL', { hideInactiveAccountUrl: true }, [browser.accountTab, browser.panTab], false],
    ['active account also has no URL', { hideAccountUrl: true }, [browser.accountTab, browser.panTab], true],
    ['only the exact original share needs focus', { activeTab: browser.accountTab }, [browser.panTab], false],
  ]) await t.test(label, async sub => {
    const setup = await fixture(sub, { automatic: 'fresh', browserOptions });
    assert.equal((await runFormal(setup)).state, 'transferred');
    assert.deepEqual(setup.switches, expectedSwitches);
    assert.equal(setup.calls.includes('dsh_browser_execute'), expectedExecute);
    assert.equal(setup.attempts.length, 1);
  });
});

test('refuses changed identities and does not substitute a nonempty wrong account URL', async t => {
  const cases = [
    ['wrong explicit account', { accountUrl: officialAccount + '/wrong' }, []],
    ['missing account tab', { missingAccount: true }, []],
    ['private URL replaced by another official share', { initialShareUrl: 'https://pan.baidu.com/s/1SyntheticShareCase' }, []],
    ['wrong origin in active account', { hideAccountUrl: true, accountDomProof: false }, [browser.accountTab, browser.panTab]],
    ['share changes during account witness', { hideInactiveAccountUrl: true, changedRestoredShare: true },
      [browser.accountTab, browser.panTab]],
  ];
  for (const [label, browserOptions, expectedSwitches] of cases) await t.test(label, async sub => {
    const setup = await fixture(sub, { automatic: 'fresh', browserOptions });
    const result = await runFormal(setup);
    assert.equal(result.reason, browserGuardStop);
    assert.equal(result.plan_published, false);
    assert.deepEqual(setup.switches, expectedSwitches);
    assert.equal(setup.attempts.length, 0);
    await assert.rejects(lstat(join(setup.root, primaryMarker)), { code: 'ENOENT' });
  });
});

test('only a pinned 1.0.5 original-browser stop can be recovered from the immutable wrapper', async t => {
  for (const [mode, rejection] of [
    ['browser-guard', null],
    ['browser-guard-wrong-version', 'PROVEN_BEFORE_EFFECT_PREFLIGHT_REQUIRED'],
    ['browser-guard-wrong-scope', 'PROVEN_BEFORE_EFFECT_PREFLIGHT_REQUIRED'],
    ['browser-guard-existing-plan', 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY'],
  ]) await t.test(mode, async sub => {
    const setup = await fixture(sub, { automatic: mode, browserOptions: { hideAccountUrl: true } });
    const path = join(setup.root, beforePath);
    const wrapper = await readFile(path, 'utf8');
    const result = await runFormal(setup);
    if (rejection) {
      assert.equal(result.reason, rejection);
      assert.deepEqual(setup.calls, []);
      assert.equal(setup.attempts.length, 0);
    } else {
      assert.equal(result.state, 'transferred');
      assert.deepEqual(setup.switches, [browser.accountTab, browser.panTab]);
      assert.equal((await runFormal(setup)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
      assert.equal(setup.attempts.length, 1);
    }
    assert.equal(await readFile(path, 'utf8'), wrapper);
  });
  await t.test('same active share is insufficient if the browser ID changed', async sub => {
    const setup = await fixture(sub, { automatic: 'browser-guard', changedBrowser: true });
    assert.equal((await runFormal(setup)).reason, browserGuardStop);
    assert.deepEqual(setup.calls, ['dsh_browser_session']);
    assert.equal(setup.attempts.length, 0);
  });
});

test('persists a proven quota refusal, a pre-tap stop and an unknown outcome separately', async t => {
  const results = [
    [{ results: [{ cloud_submissions: 1 }], reason: 'OFFICIAL_BAIDU_CLOUD_SPACE_FULL' }, 1, 'readback_required'],
    [{ results: [{ cloud_submissions: 0 }], reason: 'CAPACITY_AT_OR_BELOW_MINIMUM' }, 0, 'stopped_before_submission'],
    [{ results: [], cloud_submissions: null, reason: 'UNKNOWN_ONCE_SUBMISSION_READ_ONLY' }, null, 'readback_required'],
  ];
  for (const [engineResult, count, state] of results) await t.test(engineResult.reason, async sub => {
    const setup = await fixture(sub, { engineResult });
    const result = await runFormal(setup);
    assert.equal(result.cloud_submissions, count);
    assert.equal(result.state, state);
    const saved = JSON.parse(await readFile(join(setup.root, afterPath), 'utf-8'));
    assert.equal(saved.result.confirmed_transfer.reason, engineResult.reason);
    assert.equal(saved.result.confirmed_transfer.cloud_submissions, count);
    assert.equal(setup.attempts.length, 1);
  });
});

test('registers only for a canonical dedicated Desktop profile path', () => {
  const root = resolve('.');
  assert.equal(dedicatedWorkspace({ name: 'desktop', dir: join(root, dedicated, 'home/profiles/desktop') }), root);
  assert.equal(dedicatedWorkspace({ name: 'desktop', dir: join(root, 'general/home/profiles/desktop') }), null);
});

test('the same host loads revised engine and share parser while an old plan keeps its parser', async t => {
  const route = await fixture(t);
  const source = new URL('../../_ingest/wangzjk-to-pan/', import.meta.url);
  const branch = join(route.root, '_ingest/wangzjk-to-pan');
  await mkdir(branch, { recursive: true });
  for (const name of ['fast-agent.mjs', 'target-occupancy-guard.mjs', 'browser-runtime-config.mjs',
    'current-account-ui.mjs', 'capacity-ui.mjs']) {
    await copyFile(new URL(name, source), join(branch, name));
  }
  const parserPath = join(branch, 'v4-source-ui.mjs');
  await writeFile(parserPath, 'export const version = "before";');
  const plain = await import(pathToFileURL(join(branch, 'fast-agent.mjs')).href);
  assert.equal((await plain.loadV4SourceUi()).version, 'before');
  const original = await loadProjectEngine(route.root);
  assert.equal((await original.loadV4SourceUi()).version, 'before');
  await writeFile(parserPath, 'export const version = "after";');
  const revised = await loadProjectEngine(route.root);
  assert.equal((await revised.loadV4SourceUi()).version, 'after');
  assert.equal((await plain.loadV4SourceUi()).version, 'before');
  assert.equal((await original.loadV4SourceUi()).version, 'before');
  assert.notEqual(revised, original);
  assert.equal(await loadProjectEngine(route.root), revised);
  await writeFile(join(branch, 'current-account-ui.mjs'), '// revised account helper fixture');
  const accountRevised = await loadProjectEngine(route.root);
  assert.notEqual(accountRevised, revised);
  await writeFile(join(branch, 'capacity-ui.mjs'), '// revised capacity helper fixture');
  assert.notEqual(await loadProjectEngine(route.root), accountRevised);
});

test('continues the exact accepted attempt once and preserves the earlier receipt', async t => {
  const route = await fixture(t);
  const earlier = await readFile(join(route.root, beforePath));
  const result = await runFormal(route);
  assert.deepEqual(result, { state: 'transferred', cloud_submissions: 1, receipt: afterPath });
  assert.deepEqual(await readFile(join(route.root, beforePath)), earlier);
  const receipt = JSON.parse(await readFile(join(route.root, afterPath), 'utf8'));
  assert.deepEqual(receipt.result.confirmed_transfer.verified, [
    { operation_id: operationId, state: 'saved_root_verified', target_ids: ['789'] },
  ]);
  assert.equal(receipt.producer, 'dsh');
  const before = [...route.calls];
  assert.equal((await runFormal(route)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  assert.deepEqual(route.calls, before);
  assert.equal(route.attempts.length, 1);
});

test('missing scope admission and changed browser are stopped before the runner', async t => {
  const unavailable = await fixture(t, { missingTool: 'ops_read_files' });
  assert.equal((await runFormal(unavailable)).reason, 'REQUIRED_NATIVE_COMPONENTS_NOT_PUBLISHED');
  assert.deepEqual(unavailable.calls, []);
  const wrong = await fixture(t, { changedBrowser: true });
  assert.equal((await runFormal(wrong)).reason, 'ORIGINAL_BOUND_BROWSER_REQUIRED');
  assert.deepEqual(wrong.calls, ['dsh_browser_session']);
});

test('scoped browser tooling refuses escape paths and malformed outer parameters', async t => {
  const route = await fixture(t, { unsafeStep: true });
  assert.equal((await runFormal({ ...route, args: { taskId, script: 'this cannot be supplied' } })).reason,
    'EXACT_FORMAL_TASK_ID_REQUIRED');
  assert.equal((await runFormal(route)).reason, 'SHARE_NAVIGATION_NOT_ALLOWED');
  assert.deepEqual(route.calls, ['dsh_browser_session']);
});

test('a lost outcome keeps the native attempt fenced and emits no protected exception', async t => {
  const route = await fixture(t, { uncertain: true });
  const result = await runFormal(route);
  assert.deepEqual(result, { state: 'readback_required', cloud_submissions: null, receipt: afterPath });
  const receipt = await readFile(join(route.root, afterPath), 'utf8');
  assert.ok(!receipt.includes('protected data'));
  assert.equal((await runFormal(route)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  assert.equal(route.attempts.length, 1);
});

test('an exact admitted pre-claim root stop can continue once without rewriting the first attempt', async t => {
  const route = await fixture(t, { stopAtRoot: true });
  const first = await runFormal(route);
  assert.equal(first.state, 'stopped_before_submission');
  assert.equal(first.cloud_submissions, 0);
  const earlier = await readFile(join(route.root, afterPath));
  const earlierMarker = await readFile(join(route.root, primaryMarker));
  assert.equal((await runFormal(route)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  const admission = await route.admitFollowup();
  assert.deepEqual(await runFormal(route), { state: 'transferred', cloud_submissions: 1, receipt: followupPath });
  assert.deepEqual(await readFile(join(route.root, afterPath)), earlier);
  assert.deepEqual(await readFile(join(route.root, primaryMarker)), earlierMarker);
  const followup = JSON.parse(await readFile(join(route.root, followupPath), 'utf8')).result.confirmed_transfer;
  assert.deepEqual(followup.followup.admissionRef, admission);
  assert.equal(followup.followup.priorReceiptRef.sha256, hash(earlier));
  assert.equal((await runFormal(route)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  assert.equal(route.attempts.length, 2);
});

test('an admitted unknown outcome or newly discovered journal operation remains fenced', async t => {
  const unknown = await fixture(t, { uncertain: true });
  await runFormal(unknown);
  await unknown.admitFollowup();
  assert.equal((await runFormal(unknown)).reason, 'ONLY_PROVEN_ROOT_PREFLIGHT_ZERO_EFFECT_MAY_CONTINUE');
  assert.equal(unknown.attempts.length, 1);
  const claim = await fixture(t, { stopAtRoot: true, refuseFollowupWithJournal: true });
  await runFormal(claim);
  await claim.admitFollowup();
  assert.deepEqual(await runFormal(claim), { state: 'plan_not_published', cloud_submissions: 0,
    reason: 'HISTORICAL_OR_UNKNOWN_OPERATION_NO_REPLAY' });
  assert.equal(claim.attempts.length, 1);
  await assert.rejects(lstat(join(claim.root, followupMarker)), { code: 'ENOENT' });
});

test('corrected mother-folder projection uses the deployed browser tool string argument contract', async () => {
  const documentPin = { sha256: 'a'.repeat(64), epoch: 123456 };
  const roots = [{ source_id: '123', name: 'fixture folder', is_dir: true, size: 0 }];
  const tools = { async dsh_browser_challenge() { return { blocked: false }; }, async dsh_browser_execute({script, args}) {
    // The deployed dsh_browser_execute schema accepts only an array of strings.
    assert.ok(args.every(value => typeof value === 'string'));
    assert.deepEqual(args.map(JSON.parse), [documentPin, null]);
    assert.match(script, /JSON\.parse\(arguments\[0\]\)/);
    assert.match(script, /JSON\.parse\(arguments\[1\]\)/);
    return { ok: true, value: JSON.stringify({ roots, size_kind: 'exact_bytes', size_bytes: 42 }) };
  } };
  const actual = await observeOpenedProjectFolder(tools, { documentPin, guardTab: async () => {}, scope: { roots } });
  assert.deepEqual(actual.roots, roots);
  assert.equal(actual.size_bytes, 42);
});

test('a verified corrective scope requires two exact safe stops and pinned repaired bytes', async t => {
  const route = await fixture(t, { rootStops: 2 });
  await runFormal(route);
  await route.admitFollowup();
  await runFormal(route);
  assert.equal((await runFormal(route)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  const originalReceipts = await Promise.all([afterPath, followupPath].map(path => readFile(join(route.root, path))));
  const admission = await route.admitCorrection();
  const repaired = await readFile(join(route.root, sourcePath));
  await writeFile(join(route.root, sourcePath), '// unexpected source bytes');
  assert.equal((await runFormal(route)).reason, 'NATIVE_CORRECTIVE_SCOPE_OR_SOURCE_UNPROVEN');
  assert.equal(route.attempts.length, 2);
  await writeFile(join(route.root, sourcePath), repaired);
  assert.deepEqual(await runFormal(route), { state: 'transferred', cloud_submissions: 1, receipt: correctivePath });
  const receipt = JSON.parse(await readFile(join(route.root, correctivePath), 'utf8')).result.confirmed_transfer;
  assert.deepEqual(receipt.corrective.admissionRef, admission);
  assert.equal(receipt.corrective.followupReceiptRef.sha256, hash(originalReceipts[1]));
  assert.deepEqual(await Promise.all([afterPath, followupPath].map(path => readFile(join(route.root, path)))), originalReceipts);
  assert.equal((await runFormal(route)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  assert.equal(route.attempts.length, 3);
});

test('resumes a formally reconciled journal target once using the pinned admission', async t => {
  const setup = await fixture(t, { automatic: 'contract-repair', journalRootStop: true });
  assert.equal((await runFormal(setup)).state, 'readback_required');
  const first = await readFile(join(setup.root, afterPath), 'utf8');
  assert.equal((await runFormal(setup)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  await setup.admitJournal();
  assert.equal((await runFormal(setup)).state, 'transferred');
  assert.equal(await readFile(join(setup.root, afterPath), 'utf8'), first);
  assert.equal((await runFormal(setup)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  assert.equal(setup.attempts.length, 2);
});


test('a new approved observation renews the original formal folder without reusing either slot', async t => {
  const setup = await fixture(t, { automatic: 'contract-repair', renewedScopeStop: true });
  assert.equal((await runFormal(setup)).state, 'readback_required');
  await setup.admitJournal();
  assert.equal((await runFormal(setup)).state, 'readback_required');
  const original = await readFile(join(setup.root, afterPath), 'utf8');
  const followup = await readFile(join(setup.root, followupPath), 'utf8');
  await setup.renewScope({ rejected: true });
  assert.equal((await runFormal(setup)).reason, 'CURRENT_FORMAL_SCOPE_RENEWAL_REQUIRED');
  await setup.renewScope();
  assert.equal((await runFormal(setup)).state, 'transferred');
  assert.equal(await readFile(join(setup.root, afterPath), 'utf8'), original);
  assert.equal(await readFile(join(setup.root, followupPath), 'utf8'), followup);
  assert.equal((await runFormal(setup)).reason, 'NATIVE_ATTEMPT_EXISTS_RECONCILE_WITHOUT_REPLAY');
  assert.equal(setup.attempts.length, 3);
});
