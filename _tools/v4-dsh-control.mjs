import { execFile, spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { lstat, mkdir, open, readFile, realpath, unlink } from 'node:fs/promises';
import { homedir } from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { validateStorageAudit, storageReadbackPrompt } from './dsh-storage-readback.mjs';
import { validateStorageTest, validateStorageTestResume, storageTestPrompt } from './dsh-cloud-storage-test.mjs';
import { cloudCleanupPrompt } from './dsh-cloud-cleanup.mjs';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const ROOT = fileURLToPath(new URL('..', import.meta.url)).replace(/[\\/]$/, '');
const TASKS = path.join(ROOT, '_exchange', 'control', 'tasks');
const RECEIPTS = path.join(ROOT, '_exchange', 'dsh', 'receipts');
const DOWNLOAD_TASKS = path.join(ROOT, '_exchange', 'control', 'download-tasks');
const DOWNLOAD_RECEIPTS = path.join(ROOT, '_exchange', 'dsh', 'download-receipts');
const runFile = promisify(execFile);
const RUNTIME = path.join(ROOT, '.runtime');
const DISPATCHES = path.join(RUNTIME, 'v4-dsh-control-dispatches');
const PROXY = path.join(RUNTIME, 'v4-dsh-bridge-source', 'bin', 'dsh-mcp-stdio.mjs');
const DISCOVERY_HOME = path.join(homedir(), '.dsh-mcp-worldanalysis');
const DEDICATED = path.join(RUNTIME, 'dsh-worldanalysis');
const DEDICATED_DISCOVERY = path.join(DEDICATED, 'desktop-bridge');
const DEDICATED_BINDING = path.join(DEDICATED, 'desktop-session-readback.json');
const DISPATCH_ROUTE = path.join(DEDICATED, 'transfer-route.json');
const UUID = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}';
const LEGACY_CONTROL_BINDING = path.join(DEDICATED, 'legacy-control-binding.json');
async function localLegacyBinding() {
  let info;
  try { info = await lstat(LEGACY_CONTROL_BINDING); }
  catch (error) { if (error.code === 'ENOENT') return null; throw error; }
  if (!info.isFile() || info.isSymbolicLink() || info.size > 8192
      || !samePath(await realpath(LEGACY_CONTROL_BINDING), LEGACY_CONTROL_BINDING)) throw Error('Invalid local legacy binding.');
  const row=JSON.parse(await readFile(LEGACY_CONTROL_BINDING,'utf8'));
  const id=new RegExp(`^session-${UUID}$`);
  if (row?.schema_version!==1 || !new RegExp(`^${UUID}$`).test(row.workspace_id??'')
      || !id.test(row.primary_session_id??'') || !row.sessions || typeof row.sessions!=='object' || Array.isArray(row.sessions)
      || !Object.hasOwn(row.sessions,row.primary_session_id)
      || !Object.entries(row.sessions).every(([key,title])=>id.test(key)&&typeof title==='string'&&title.length&&title.length<=128))
    throw Error('Invalid local legacy binding.');
  return row;
}
const legacy=await localLegacyBinding();
const WORKSPACE_ID = legacy?.workspace_id??null;
const MAIN_SESSION = legacy?.primary_session_id??null;
const SESSION_TITLES = new Map(Object.entries(legacy?.sessions??{}));
const TASK_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$/;
const DEDICATED_CLOUD_ROOT = '/Worldanalysis';
const SERVER_INFO = { name: 'worldanalysis-dsh-control', version: '4.0.0' };
const PROTOCOLS = new Set(['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25']);

function schema(properties = {}, required = []) {
  return { type: 'object', properties, required, additionalProperties: false };
}

function isPrivateCloudDestination(value) {
  return typeof value === 'string' && (value === DEDICATED_CLOUD_ROOT || value.startsWith('/apps/'))
    && value.length <= 768 && !/[%\\:\p{Cc}\p{Cf}\p{Cs}]/u.test(value)
    && !value.slice(1).split('/').some(part => !part || part.length > 256 || part !== part.trim() || part.endsWith('.'));
}

const sessionArg = { type: 'string', pattern: `^session-${UUID}$` };
const TOOLS = [
  {
    name: 'dsh_list_workspaces',
    description: 'Verify the existing Worldanalysis workspace on the live desktop Host.',
    inputSchema: schema(),
  },
  {
    name: 'dsh_list_sessions',
    description: 'List the two bound Worldanalysis sessions on this Host.',
    inputSchema: schema(),
  },
  {
    name: 'dsh_get_session',
    description: 'Get bounded session identity, permissions and activity without chat content.',
    inputSchema: schema({ sessionId: sessionArg }, ['sessionId']),
  },
  {
    name: 'dsh_get_dedicated_session',
    description: 'Read the verified Worldanalysis dedicated desktop session without sending a message or accessing Baidu.',
    inputSchema: schema(),
  },
  {
    name: 'dsh_send_message',
    description: 'Dispatch one ready shared handoff file to the original idle Worldanalysis main session.',
    inputSchema: schema({
      sessionId: { type: 'string', const: MAIN_SESSION??'legacy-not-configured' },
      taskId: { type: 'string', pattern: TASK_ID.source },
      taskPath: { type: 'string', description: 'Canonical project-relative task path or its exact current absolute path.' },
    }, ['sessionId', 'taskId', 'taskPath']),
  },
  {
    name: 'dsh_send_dedicated_readback',
    description: 'Notify the verified dedicated desktop about one persisted read-only task. No transfer, download, or retry.',
    inputSchema: schema({ taskId: { type: 'string', pattern: TASK_ID.source } }, ['taskId']),
  },
  {
    name: 'dsh_send_dedicated_download',
    description: 'Notify the dedicated desktop of one checked, independently authorized and prepared download.',
    inputSchema: schema({ taskId: { type: 'string', pattern: TASK_ID.source } }, ['taskId']),
  },
  {
    name: 'dsh_send_dedicated_cloud_cleanup',
    description: 'Send one exact, current-account cloud scope check or separately authorized mother-folder recycle task.',
    inputSchema: schema({ taskId: { type: 'string', pattern: TASK_ID.source } }, ['taskId']),
  },
  {
    name: 'dsh_send_dedicated_storage_test',
    description: 'Dispatch one expressly authorized, current-account zero-material cleanup test to the dedicated DSH.',
    inputSchema: schema({ taskId: { type: 'string', pattern: TASK_ID.source } }, ['taskId']),
  },
  {
    name: 'dsh_wait_session',
    description: 'Wait briefly for an existing UI-interaction-mode session. Read business results from the shared receipt.',
    inputSchema: schema({
      sessionId: sessionArg,
      afterSeq: { type: 'integer', minimum: 0 },
      timeoutMs: { type: 'integer', minimum: 1000, maximum: 15000 },
    }, ['sessionId']),
  },
];
const TOOL_NAMES = new Set(TOOLS.map(({ name }) => name));

class ControlError extends Error {}

function samePath(left, right) {
  return typeof left === 'string'
    && left.replaceAll('\\', '/').toLowerCase() === right.replaceAll('\\', '/').toLowerCase();
}

function object(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function onlyKeys(args, allowed) {
  if (!object(args) || Object.keys(args).some((key) => !allowed.includes(key))) {
    throw new ControlError('Invalid tool arguments.');
  }
}

function boundedInteger(value, min = 0, max = Number.MAX_SAFE_INTEGER) {
  return Number.isSafeInteger(value) && value >= min && value <= max;
}

function count(value) {
  return Array.isArray(value) ? value.length : null;
}

async function verifiedDiscovery(home) {
  try {
    const location = path.join(home, 'mcp-bridge.json');
    await ensureExactFile(location, 'file');
    const entry = JSON.parse(await readFile(location, 'utf8'));
    const endpoint = new URL(entry.url);
    if (entry.running !== true || !boundedInteger(entry.pid, 1) || typeof entry.instanceId !== 'string'
      || entry.instanceId.length === 0 || endpoint.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1'
      || !boundedInteger(Number(endpoint.port), 1, 65535) || endpoint.pathname !== '/mcp'
      || endpoint.username || endpoint.password || endpoint.search || endpoint.hash) throw new Error();
    if (home === DEDICATED_DISCOVERY) {
      const health = await fetch(new URL('/healthz', endpoint), { signal: AbortSignal.timeout(1000), redirect: 'error' });
      const data = await health.json();
      if (!health.ok || data.pid !== entry.pid || data.instanceId !== entry.instanceId) throw new Error();
    }
    return { home, endpoint: endpoint.href, key: JSON.stringify([endpoint.href, entry.pid, entry.instanceId]) };
  } catch {
    throw new ControlError('No active, verified DSH desktop bridge on localhost.');
  }
}

class ProxyClient {
  #child;
  #sequence = 0;
  #pending = new Map();
  ready;

  constructor({ home, endpoint }) {
    const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => {
      const name = key.toUpperCase();
      return name !== 'DSH_HOME' && name !== 'NODE_OPTIONS' && !name.startsWith('DSH_MCP_');
    }));
    env.DSH_HOME = home;
    // All retries are explicit caller actions. The audited proxy replays
    // certain transport failures only inside its bounded resend window.
    env.DSH_MCP_OFFLINE_GRACE_MS = '0';
    this.#child = spawn(process.execPath, [PROXY, '--url', endpoint], {
      cwd: ROOT,
      env,
      stdio: ['pipe', 'pipe', 'ignore'],
      windowsHide: true,
    });
    const incoming = createInterface({ input: this.#child.stdout, crlfDelay: Infinity });
    incoming.on('line', (line) => {
      let frame;
      try { frame = JSON.parse(line); } catch { return; }
      const pending = this.#pending.get(frame?.id);
      if (!pending) return;
      const failure = frame.error ? new ControlError('DSH bridge could not complete the request.') : undefined;
      pending(failure, frame.result);
    });
    this.#child.on('error', () => this.#closed());
    this.#child.on('close', () => this.#closed());
    this.#child.stdin.on('error', () => this.#closed());
    this.ready = this.#initialize();
  }

  async #initialize() {
    await this.request('initialize', {
      protocolVersion: '2025-11-25', capabilities: {}, clientInfo: SERVER_INFO,
    });
    this.#write({ method: 'notifications/initialized' });
    // The upstream proxy answers initialize locally. With resend disabled,
    // positively observe the real tool catalog before forwarding any call.
    const deadline = Date.now() + 6000;
    do {
      const catalog = await this.request('tools/list', {}, 3000);
      if (catalog?.tools?.some(({ name }) => name === 'dsh_get_session')) return;
      await delay(125);
    } while (Date.now() < deadline);
    throw new ControlError('The verified DSH desktop bridge did not expose its live tool catalog.');
  }

  #closed() {
    for (const finish of this.#pending.values()) {
      finish(new ControlError('DSH bridge disconnected.'));
    }
  }

  #write(frame) {
    this.#child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', ...frame })}\n`);
  }

  request(method, params, timeoutMs = 65000) {
    return new Promise((resolve, reject) => {
      if (this.#child.stdin.destroyed || this.#child.exitCode !== null) {
        reject(new ControlError('DSH bridge disconnected.'));
        return;
      }
      const id = ++this.#sequence;
      const finish = (error, value) => {
        clearTimeout(timer);
        this.#pending.delete(id);
        if (error) reject(error);
        else resolve(value);
      };
      const timer = setTimeout(() => finish(new ControlError('DSH bridge response timed out.')), timeoutMs);
      this.#pending.set(id, finish);
      this.#write({ id, method, params });
    });
  }

  close() {
    this.#child.stdin.end();
  }

  stop() {
    this.#child.kill();
    this.#closed();
  }
}

const targets = new Map();

function forgetTarget(home, client = targets.get(home)?.client) {
  if (targets.get(home)?.client === client) targets.delete(home);
  client?.stop();
}

async function currentDiscovery(expectedKey, home = DISCOVERY_HOME) {
  let discovery;
  try {
    discovery = await verifiedDiscovery(home);
  } catch (error) {
    forgetTarget(home);
    throw error;
  }
  if (targets.has(home) && targets.get(home).key !== discovery.key) forgetTarget(home);
  if (expectedKey !== undefined && discovery.key !== expectedKey) {
    throw new ControlError('DSH desktop bridge identity changed. Recheck the session before proceeding.');
  }
  return discovery;
}

async function upstream(name, args, expectedKey, home = DISCOVERY_HOME, beforeForward) {
  const discovery = await currentDiscovery(expectedKey, home);
  if (!targets.has(home)) targets.set(home, { key: discovery.key, client: new ProxyClient(discovery) });
  const { client } = targets.get(home);
  let reply;
  try {
    await client.ready;
    await currentDiscovery(discovery.key, home);
    if (beforeForward) await beforeForward();
    reply = await client.request('tools/call', { name, arguments: args });
    await currentDiscovery(discovery.key, home);
  } catch (error) {
    forgetTarget(home, client);
    throw error;
  }
  if (reply?.isError || !object(reply?.structuredContent)) {
    throw new ControlError('DSH desktop bridge rejected the call or returned an unsupported response.');
  }
  return reply.structuredContent;
}

async function dedicatedBinding() {
  await ensureExactFile(DEDICATED_BINDING, 'file');
  const row = JSON.parse(await readFile(DEDICATED_BINDING, 'utf8'));
  const rootBound = row.schema_version === 1 && samePath(row.project_path, ROOT)
    || row.schema_version === 2 && row.project_path === '.';
  if (!rootBound || row.purpose !== 'read_only_preflight'
    || !new RegExp(`^session-${UUID}$`).test(row.session_id) || !new RegExp(`^${UUID}$`).test(row.workspace_id)
    || typeof row.title !== 'string' || row.title.length < 1 || row.title.length > 128) {
    throw new ControlError('Dedicated desktop binding is invalid.');
  }
  return { sessionId: row.session_id, workspaceId: row.workspace_id, title: row.title, home: DEDICATED_DISCOVERY };
}

async function dispatchRoute() {
  let file;
  try {
    file = await ensureExactFile(DISPATCH_ROUTE, 'file');
  } catch (error) {
    if (error.code === 'ENOENT') return { mode: 'legacy', revision: 0 };
    throw error;
  }
  if (file.size > 4096) throw new ControlError('Transfer routing record exceeded its size limit.');
  const route = JSON.parse(await readFile(DISPATCH_ROUTE, 'utf8'));
  if (!object(route) || route.schema_version !== 1 || !boundedInteger(route.revision, 1)
    || !['legacy', 'paused', 'dedicated'].includes(route.mode)
    || (Object.hasOwn(route, 'purpose') && (route.mode !== 'dedicated' || route.purpose !== 'grouped_saved_download'))) {
    throw new ControlError('Invalid transfer routing record.');
  }
  return route;
}

async function getSession(sessionId, expectedKey, binding = {}) {
  const { workspaceId = WORKSPACE_ID, title: boundTitle = SESSION_TITLES.get(sessionId), home = DISCOVERY_HOME } = binding;
  if (!boundTitle || (binding.sessionId && binding.sessionId !== sessionId)) {
    throw new ControlError('Session outside the Worldanalysis binding.');
  }
  const row = await upstream('dsh_get_session', { sessionId }, expectedKey, home);
  const title = row.projections?.title;
  const rootDirectory = row.projections?.workingDirectory ?? row.cwd;
  if (row.sessionId !== sessionId || row.workspaceId !== workspaceId || !samePath(row.workspacePath, ROOT)
    || !samePath(rootDirectory, ROOT) || (row.cwd !== undefined && !samePath(row.cwd, ROOT))
    || title !== boundTitle) {
    throw new ControlError('The desktop Host did not verify the bound project session identity.');
  }
  return row;
}

function sessionSummary(row, binding = {}) {
  const permissions = row.projections?.permissions;
  const preset = permissions?.preset ?? permissions?.currentValue;
  return {
    sessionId: row.sessionId,
    title: binding.title ?? SESSION_TITLES.get(row.sessionId),
    workspaceId: binding.workspaceId ?? WORKSPACE_ID,
    workspacePath: ROOT,
    live: row.live === true,
    interactionMode: row.interactionMode === 'ui' ? 'ui' : 'other',
    permissionPresetMatches: preset === 'danger-full-access',
    sandboxMatchesWhenReported: typeof permissions?.sandbox === 'string' ? permissions.sandbox === 'danger-full-access' : null,
    approvalMatchesWhenReported: typeof permissions?.approval === 'string' ? permissions.approval === 'never' : null,
    planMode: row.projections?.plan?.active === true,
    turnSettled: row.turnSettled === true,
    running: typeof row.state?.running === 'boolean' ? row.state.running : null,
    queueCount: count(row.state?.queue),
    pendingInputCount: count(row.state?.pendingInput),
    pendingInteractionCount: count(row.pendingInteractions),
    desktopPendingCount: count(row.desktopPendingEvents),
    activeWorkflowCount: count(row.activeWorkflowRuns) ?? 0,
    cursor: boundedInteger(row.state?.cursor) ? row.state.cursor : null,
  };
}

async function ensureExactFile(location, kind) {
  const entry = await lstat(location);
  const correctType = kind === 'directory' ? entry.isDirectory() : entry.isFile();
  if (!correctType || entry.isSymbolicLink() || !samePath(await realpath(location), location)) {
    throw new ControlError('Expected a regular file or directory under the canonical Worldanalysis path.');
  }
  return entry;
}

function sameRecordRef(left, right) {
  return object(left) && object(right) && left.path === right.path && left.sha256 === right.sha256;
}

async function pinnedAcquisitionGroup(ref) {
  onlyKeys(ref, ['path', 'sha256']);
  const match = /^_exchange\/control\/acquisition-groups\/(acquisition-group-[a-f0-9]{40})\.json$/.exec(ref.path);
  if (!match || !/^[a-f0-9]{64}$/.test(ref.sha256)) throw new Error();
  const location = path.join(ROOT, ref.path);
  if ((await ensureExactFile(location, 'file')).size > 65536) throw new Error();
  const bytes = await readFile(location);
  if (createHash('sha256').update(bytes).digest('hex') !== ref.sha256) throw new Error();
  const group = JSON.parse(bytes.toString('utf8'));
  if (group.schema_version !== 1 || group.record_id !== match[1] || group.record_type !== 'grouped_acquisition'
      || group.producer !== 'codex-control' || group.state !== 'prepared' || group.execution_allowed !== false) throw new Error();
  return group;
}

async function checkWebsiteCapacity(policy, source, requestRef, policyRef) {
  onlyKeys(policy, ['schema_version', 'record_id', 'record_type', 'producer', 'state', 'execution_allowed',
    'revision', 'observed_at', 'capacity_mode', 'warning_free_bytes', 'request_ref', 'group_ref', 'analysis_plan_ref',
    'destination_continuation_ref']);
  if (policy.state !== 'configured' || policy.revision !== 1 || policy.observed_at !== source.observed_at
      || policy.capacity_mode !== 'official_positive_remaining_v1') throw new Error();
  const group = await pinnedAcquisitionGroup(policy.group_ref);
  if (group.record_id !== source.acquisition_group_id || group.snapshot_id !== source.snapshot_id
      || group.draft_revision !== source.draft_revision) throw new Error();
  if (group.request_refs?.some((ref) => sameRecordRef(ref, requestRef))) {
    if (policy.destination_continuation_ref !== undefined) throw new Error();
  } else {
    const continuation = policy.destination_continuation_ref;
    onlyKeys(continuation, ['path', 'sha256']);
    if (continuation.path !== `_exchange/control/transfer-actions/${group.record_id}-destination-continuation.json`
        || !/^[a-f0-9]{64}$/.test(continuation.sha256)) throw new Error();
    const validator = path.join(ROOT, '_ingest', 'wangzjk-to-pan', 'v4-review', 'transfer_requests.py');
    const { stdout } = await runFile('python', ['-B', '-X', 'utf8', validator,
      'check-continued-website-capacity', source.record_id, '--policy-sha256', policyRef.sha256],
    { cwd: ROOT, encoding: 'utf8', timeout: 5000, windowsHide: true, maxBuffer: 16384 });
    if (!sameRecordRef(JSON.parse(stdout).destination_continuation_ref, continuation)) throw new Error();
  }
  if (sameRecordRef(policy.group_ref, policy.analysis_plan_ref)) {
    if (group.analysis_plan_ref !== undefined || group.analysis_plan?.cloud_capacity_mode !== policy.capacity_mode) throw new Error();
    return;
  }
  if (group.analysis_plan !== undefined || !sameRecordRef(group.analysis_plan_ref, policy.analysis_plan_ref)) throw new Error();
  const root = await pinnedAcquisitionGroup(policy.analysis_plan_ref);
  if (root.analysis_plan_ref !== undefined || root.analysis_plan?.cloud_capacity_mode !== policy.capacity_mode
      || root.snapshot_id !== group.snapshot_id || root.draft_revision !== group.draft_revision) throw new Error();
}

async function loadTask({ taskId, taskPath, sessionId }, readOnly) {
  if (typeof taskId !== 'string' || !TASK_ID.test(taskId) || /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(taskId)) {
    throw new ControlError('Invalid task ID.');
  }
  const location = path.join(TASKS, `${taskId}.json`);
  const relative = `_exchange/control/tasks/${taskId}.json`;
  if (taskPath !== relative && !samePath(taskPath, location)) throw new ControlError('Task must match its exact shared handoff path.');
  try {
    const file = await ensureExactFile(location, 'file');
    if (file.size > 256 * 1024) throw new Error();
    const bytes = await readFile(location);
    if (bytes.length !== file.size) throw new Error();
    const task = JSON.parse(bytes.toString('utf8'));
    if (task.schema_version !== 1 || task.record_type !== 'control_task' || task.producer !== 'codex-control'
      || task.plan_version !== 'V4' || task.task_id !== taskId || task.state !== 'ready' || task.demo === true) throw new Error();
    let currentAccountContinuity;
    if (readOnly) {
      onlyKeys(task, ['schema_version', 'record_type', 'producer', 'plan_version', 'task_id', 'state', 'target_role',
        'receipt_path', 'execution_allowed', 'authorization_ref', 'inputs', 'record_id', 'revision', 'observed_at']);
      onlyKeys(task.inputs, ['kind', 'transfer_request_ref', 'item_rank', 'acquisition_scope', 'verification_recovery', 'previous_delivery_ref', 'previous_intake_ref', 'download_provider', 'capacity_estimate_ref', 'capacity_policy_ref', 'current_account_ref', 'download_readback_scope', 'previous_download_readback_ref', 'source_preflight_only', 'cloud_destination', 'storage_audit_ref']);
      if (task.target_role !== 'dedicated_dsh' || task.execution_allowed !== false || task.authorization_ref !== null
        || (task.record_id !== undefined && task.record_id !== taskId)
        || (task.revision !== undefined && task.revision !== 1)
        || task.receipt_path !== `_exchange/dsh/receipts/${taskId}.json`
        || !['dedicated_transfer_readback', 'dedicated_local_readback', 'dedicated_download_runner_readback', 'dedicated_cloud_destination_readback', 'dedicated_storage_readback'].includes(task.inputs.kind)) throw new Error();
      if (task.inputs.kind === 'dedicated_storage_readback') {
        if (Object.keys(task.inputs).length !== 2) throw new Error();
        const auditRef = task.inputs.storage_audit_ref;
        onlyKeys(auditRef, ['path', 'sha256']);
        if (!/^_exchange\/control\/cloud-storage-audits\/storage-audit-[a-f0-9]{32}\.json$/.test(auditRef.path)
            || !/^[a-f0-9]{64}$/.test(auditRef.sha256)) throw new Error();
        const auditPath = path.join(ROOT, auditRef.path);
        if ((await ensureExactFile(auditPath, 'file')).size > 65536) throw new Error();
        const auditBytes = await readFile(auditPath);
        if (createHash('sha256').update(auditBytes).digest('hex') !== auditRef.sha256) throw new Error();
        const audit = JSON.parse(auditBytes);
        const destinationRef = audit.current_destination_ref;
        onlyKeys(destinationRef, ['path', 'sha256']);
        if (!/^_exchange\/dsh\/receipts\/dsh-readback-[a-f0-9]{32}\.json$/.test(destinationRef.path)
            || !/^[a-f0-9]{64}$/.test(destinationRef.sha256)) throw new Error();
        const destinationPath = path.join(ROOT, destinationRef.path);
        if ((await ensureExactFile(destinationPath, 'file')).size > 65536) throw new Error();
        const destinationBytes = await readFile(destinationPath);
        if (createHash('sha256').update(destinationBytes).digest('hex') !== destinationRef.sha256) throw new Error();
        validateStorageAudit(audit, JSON.parse(destinationBytes), sessionId);
      } else if (task.inputs.storage_audit_ref !== undefined) throw new Error();
      const cloudDestination = task.inputs.cloud_destination;
      if (task.inputs.kind === 'dedicated_cloud_destination_readback') {
        if (Object.keys(task.inputs).length !== 2 || !isPrivateCloudDestination(cloudDestination)) throw new Error();
      } else if (cloudDestination !== undefined) throw new Error();
      const ref = task.inputs.transfer_request_ref;
      const recovery = task.inputs.verification_recovery;
      const itemRank = task.inputs.item_rank;
      const acquisitionScope = task.inputs.acquisition_scope;
      const prior = task.inputs.previous_delivery_ref;
      const intakeProof = task.inputs.previous_intake_ref;
      const estimate = task.inputs.capacity_estimate_ref;
      const capacityPolicy = task.inputs.capacity_policy_ref;
      const currentAccount = task.inputs.current_account_ref;
      const savedDownload = task.inputs.download_readback_scope;
      const previousDownload = task.inputs.previous_download_readback_ref;
      const sourcePreflight = task.inputs.source_preflight_only;
      if (sourcePreflight !== undefined && (sourcePreflight !== true || !ref || !Number.isInteger(itemRank)
          || itemRank < 2 || Object.keys(task.inputs).length !== 4 || acquisitionScope !== undefined)) throw new Error();
      if (task.inputs.download_provider !== undefined && (task.inputs.download_provider !== 'baidu_windows_client'
          || task.inputs.kind !== 'dedicated_download_runner_readback' || ref !== undefined || recovery !== undefined)) throw new Error();
      if (savedDownload !== undefined) {
        if (task.inputs.download_provider !== 'baidu_windows_client') throw new Error();
        onlyKeys(savedDownload, ['transfer_task_ref','transfer_claim_ref','operation_id','journal_readback_ref',
          'resource_version_id','target','root_name','target_root_id','browser_binding','client_account_ref','local_intake']);
        const intake = savedDownload.local_intake;
        if (intake !== undefined) {
          onlyKeys(intake, ['layout','default_root','download_parent']);
          if (intake.layout !== 'unified_version_container' || typeof intake.default_root !== 'string'
            || intake.default_root.split('/').some(part => !part || part === '.' || part === '..' || /[\\:\x00-\x1f]/.test(part))
            || intake.download_parent !== `${intake.default_root}/${savedDownload.resource_version_id}`) throw new Error();
          await ensureExactFile(path.join(ROOT, intake.default_root), 'directory');
        }
        const references = [
          [savedDownload.transfer_task_ref,/^_exchange\/control\/tasks\/transfer-[a-f0-9]{40}\.json$/],
          [savedDownload.transfer_claim_ref,/^_ingest\/wangzjk-to-pan\/state\/evidence\/quick-v4-claim-scope-[a-zA-Z0-9_-]+\.json$/],
          [savedDownload.client_account_ref,/^_exchange\/(?:control\/decisions\/transfer-[a-f0-9]{40}-current-account|dsh\/receipts\/[a-zA-Z0-9_-]+)\.json$/],
        ];
        if(previousDownload!==undefined)references.push([previousDownload,/^_exchange\/dsh\/receipts\/dsh-readback-[a-f0-9]{32}\.json$/]);
        for(const [value,pattern] of references){
          onlyKeys(value,['path','sha256']);
          if(!pattern.test(value.path)||!/^[a-f0-9]{64}$/.test(value.sha256))throw new Error();
          const exact=path.join(ROOT,value.path);
          if((await ensureExactFile(exact,'file')).size>65536||createHash('sha256').update(await readFile(exact)).digest('hex')!==value.sha256)throw new Error();
        }
        const journal=savedDownload.journal_readback_ref;
        onlyKeys(journal,['path','sha256','bytes']);
        if(!/^state\/evidence\/[a-zA-Z0-9_-]+\.json$/.test(journal.path)||!/^[a-f0-9]{64}$/.test(journal.sha256)
          ||!Number.isSafeInteger(journal.bytes)||journal.bytes<=0||!/^op-[a-f0-9]{64}$/.test(savedDownload.operation_id)
          ||!/^rv_[a-f0-9]{64}$/.test(savedDownload.resource_version_id)
          ||!isPrivateCloudDestination(savedDownload.target)
          ||typeof savedDownload.root_name!=='string'||!savedDownload.root_name||/[\/\\\x00-\x1f]/.test(savedDownload.root_name)
          ||typeof savedDownload.target_root_id!=='string'||!/^[a-zA-Z0-9_:-]{1,96}$/.test(savedDownload.target_root_id)
          ||!savedDownload.browser_binding?.browserSession||!savedDownload.browser_binding?.accountTab)throw new Error();
        const journalLocation=path.join(ROOT,'_ingest','wangzjk-to-pan',journal.path);
        if((await ensureExactFile(journalLocation,'file')).size!==journal.bytes
          ||createHash('sha256').update(await readFile(journalLocation)).digest('hex')!==journal.sha256)throw new Error();
      }else if(previousDownload!==undefined)throw new Error();
      if (itemRank !== undefined && (!ref || !Number.isInteger(itemRank) || itemRank < 1 || itemRank > 4)) throw new Error();
      if (acquisitionScope !== undefined && (acquisitionScope !== 'project_folder' || !Number.isInteger(itemRank))) throw new Error();
      const precedingProofs = Number(prior !== undefined) + Number(intakeProof !== undefined);
      if (precedingProofs !== (acquisitionScope === 'project_folder' && itemRank > 1 ? 1 : 0)) throw new Error();
      if (recovery !== undefined) {
        onlyKeys(recovery, ['checkpoint_sha256', 'selected_request_id', 'followup_of']);
        if (ref !== undefined || itemRank !== undefined || acquisitionScope !== undefined
          || task.inputs.kind !== 'dedicated_transfer_readback'
          || !/^[a-f0-9]{64}$/.test(recovery.checkpoint_sha256)
          || !/^transfer-[a-f0-9]{40}$/.test(recovery.selected_request_id)) throw new Error();
        const checkpoint = path.join(ROOT, '_ingest', 'wangzjk-to-pan', 'state', 'evidence', '20261126-100gb-baidu-platform-gate-cleared-page-only.json');
        const metadata = await ensureExactFile(checkpoint, 'file');
        if (metadata.size > 65536 || createHash('sha256').update(await readFile(checkpoint)).digest('hex') !== recovery.checkpoint_sha256) throw new Error();
        if (recovery.followup_of !== undefined) {
          const prior = recovery.followup_of;
          onlyKeys(prior, ['path', 'sha256']);
          if (!/^_exchange\/dsh\/receipts\/dsh-readback-[a-f0-9]{32}\.json$/.test(prior.path)
            || !/^[a-f0-9]{64}$/.test(prior.sha256)) throw new Error();
          const receipt = path.join(ROOT, prior.path);
          if ((await ensureExactFile(receipt, 'file')).size > 65536
            || createHash('sha256').update(await readFile(receipt)).digest('hex') !== prior.sha256) throw new Error();
        }
      }
      if (ref !== undefined) {
        onlyKeys(ref, ['path', 'sha256']);
        if (task.inputs.kind !== 'dedicated_transfer_readback'
          || !/^_exchange\/control\/transfer-requests\/[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}\.json$/.test(ref.path)
          || !/^[0-9a-f]{64}$/.test(ref.sha256)) throw new Error();
        const requestPath = path.join(ROOT, ref.path);
        const request = await ensureExactFile(requestPath, 'file');
        if (request.size > 65536) throw new Error();
        const requestBytes = await readFile(requestPath);
        if (requestBytes.length !== request.size || createHash('sha256').update(requestBytes).digest('hex') !== ref.sha256) throw new Error();
        if (acquisitionScope === 'project_folder' || sourcePreflight === true) {
          const match = /^(transfer-[a-f0-9]{40})-scope(-[a-f0-9]{24})?$/.exec(taskId);
          const source = JSON.parse(requestBytes.toString('utf8'));
          if (!match || ref.path !== `_exchange/control/transfer-requests/${match[1]}.json`
            || source.record_type !== 'transfer_request' || source.producer !== 'codex-control'
            || source.record_id !== match[1] || source.state !== 'await_dsh_scope' || source.execution_allowed !== false
            || source.order_mode !== 'strict' || !Array.isArray(source.items) || source.items.length < 1
            || (source.items.length === 1 && source.transport_first !== true)
            || (!match[2] && (source.transport_first !== true || itemRank !== 1))
            || source.items.length > 4 || source.items[itemRank - 1]?.item_rank !== itemRank) throw new Error();
          if (sourcePreflight === true) {
            const identity = createHash('sha256').update(JSON.stringify(['source-preflight-only', match[1], itemRank])).digest('hex').slice(0, 24);
            if (source.transport_first !== true || match[2] !== '-' + identity
                || source.items[itemRank - 1].site_id !== 'wangzjk.com') throw new Error();
          }
          if (capacityPolicy !== undefined) {
            onlyKeys(capacityPolicy, ['path', 'sha256']);
            const recordId = `${match[1]}-elastic-capacity`;
            if (source.transport_first !== true || sourcePreflight === true || estimate !== undefined
              || capacityPolicy.path !== `_exchange/control/decisions/${recordId}.json`
              || !/^[a-f0-9]{64}$/.test(capacityPolicy.sha256)) throw new Error();
            const policyPath = path.join(ROOT, capacityPolicy.path);
            const policyFile = await ensureExactFile(policyPath, 'file');
            if (policyFile.size > 65536) throw new Error();
            const policyBytes = await readFile(policyPath);
            if (createHash('sha256').update(policyBytes).digest('hex') !== capacityPolicy.sha256) throw new Error();
            const policy = JSON.parse(policyBytes.toString('utf8'));
            if (policy.schema_version !== 1 || policy.record_id !== recordId || policy.producer !== 'codex-control'
              || policy.execution_allowed !== false || policy.warning_free_bytes !== 100000000000
              || !sameRecordRef(policy.request_ref, ref)) throw new Error();
            if (policy.record_type === 'analysis_batch_elastic_cloud_capacity') {
              await checkWebsiteCapacity(policy, source, ref, capacityPolicy);
            } else if (policy.record_type !== 'user_elastic_cloud_capacity' || policy.state !== 'confirmed'
              || policy.confirmation_actor !== 'user' || policy.confirmation_channel !== 'codex_direct_user_choice'
              || typeof policy.user_message_reference !== 'string'
              || !/^(?:call_[a-f0-9]{16,64}|msg_[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/.test(policy.user_message_reference)) {
              throw new Error();
            }
          }
          if (estimate !== undefined) {
            onlyKeys(estimate, ['path', 'sha256']);
            if (typeof source.items[itemRank - 1]?.article_id !== 'string'
              || !/^[0-9]+$/.test(source.items[itemRank - 1].article_id)
              || !new RegExp('^_exchange/dsh/catalog/' + source.items[itemRank - 1].article_id + '-capacity-[0-9]{8}\\.json$').test(estimate.path)
              || !/^[a-f0-9]{64}$/.test(estimate.sha256)) throw new Error();
            const budget = path.join(ROOT, estimate.path);
            if ((await ensureExactFile(budget, 'file')).size > 65536
              || createHash('sha256').update(await readFile(budget)).digest('hex') !== estimate.sha256) throw new Error();
          }
          if (currentAccount !== undefined) {
            onlyKeys(currentAccount, ['path', 'sha256']);
            if (currentAccount.path !== `_exchange/control/decisions/${match[1]}-current-account.json`
              || !/^[a-f0-9]{64}$/.test(currentAccount.sha256)) throw new Error();
            const choice = path.join(ROOT, currentAccount.path);
            if ((await ensureExactFile(choice, 'file')).size > 65536) throw new Error();
            const choiceBytes = await readFile(choice);
            if (createHash('sha256').update(choiceBytes).digest('hex') !== currentAccount.sha256) throw new Error();
            const selected = JSON.parse(choiceBytes.toString('utf8'));
            if (selected.record_type === 'dsh_account_continuity') {
              onlyKeys(selected, ['schema_version','record_type','producer','record_id','request_ref','execution_allowed',
                'prior_request_ref','prior_account_ref','source_preflight_ref']);
              const evidence = selected.source_preflight_ref;
              if (source.transport_first !== true || selected.schema_version !== 1 || selected.producer !== 'codex-control'
                  || selected.execution_allowed !== false || selected.record_id !== `${match[1]}-current-account`
                  || selected.request_ref?.path !== ref.path || selected.request_ref?.sha256 !== ref.sha256
                  || selected.prior_request_ref?.path === ref.path) throw new Error();
              for (const [item, pattern] of [
                [selected.prior_request_ref, /^_exchange\/control\/transfer-requests\/transfer-[a-f0-9]{40}\.json$/],
                [selected.prior_account_ref, /^_exchange\/control\/decisions\/transfer-[a-f0-9]{40}-current-account\.json$/],
                [evidence, /^_exchange\/dsh\/catalog\/[A-Za-z0-9_-]{1,120}\.json$/],
              ]) {
                onlyKeys(item, ['path','sha256']);
                if (!pattern.test(item.path) || !/^[a-f0-9]{64}$/.test(item.sha256)) throw new Error();
                const file = path.join(ROOT, item.path);
                if ((await ensureExactFile(file,'file')).size > 65536
                    || createHash('sha256').update(await readFile(file)).digest('hex') !== item.sha256) throw new Error();
              }
              currentAccountContinuity = evidence;
            } else if (selected.record_type !== 'user_current_dsh_account') throw new Error();
          }
          if (prior !== undefined) {
            onlyKeys(prior, ['path', 'sha256']);
            if (source.transport_first === true || itemRank < 2
              || prior.path !== `_exchange/codex/ranked-deliveries/${match[1]}-rank-${itemRank - 1}.json`
              || !/^[a-f0-9]{64}$/.test(prior.sha256)) throw new Error();
            const previous = path.join(ROOT, prior.path);
            if ((await ensureExactFile(previous, 'file')).size > 262144
              || createHash('sha256').update(await readFile(previous)).digest('hex') !== prior.sha256) throw new Error();
          }
          if (intakeProof !== undefined) {
            onlyKeys(intakeProof, ['path', 'sha256']);
            const queueId = source.items[itemRank - 2]?.queue_item_id;
            if (source.transport_first !== true || !/^draft_[a-f0-9]{64}$/.test(queueId ?? '')
              || intakeProof.path !== `_exchange/codex/intake/${queueId}.json`
              || !/^[a-f0-9]{64}$/.test(intakeProof.sha256)) throw new Error();
            const file = path.join(ROOT, intakeProof.path);
            if ((await ensureExactFile(file, 'file')).size > 1048576
              || createHash('sha256').update(await readFile(file)).digest('hex') !== intakeProof.sha256) throw new Error();
          }
        }
      }
      if ((estimate !== undefined || currentAccount !== undefined || capacityPolicy !== undefined)
        && acquisitionScope !== 'project_folder') throw new Error();
      if (intakeProof !== undefined && acquisitionScope !== 'project_folder') throw new Error();
    } else if (task.inputs?.source_preflight_only !== undefined
      || task.target_session_id !== sessionId || task.execution_allowed === false
      || (task.inputs?.acquisition_scope !== undefined && (task.inputs.acquisition_scope !== 'project_folder'
        || task.inputs.kind !== 'confirmed_transfer' || !Number.isInteger(task.inputs.request_item_rank)
        || task.inputs.request_item_rank < 1 || task.inputs.request_item_rank > 4))) throw new Error();
    return { relative, sha256: createHash('sha256').update(bytes).digest('hex'), kind: task.inputs?.kind,
      itemRank: task.inputs?.item_rank, acquisitionScope: task.inputs?.acquisition_scope,
      recovery: task.inputs?.verification_recovery, downloadProvider: task.inputs?.download_provider,
      capacityEstimate: task.inputs?.capacity_estimate_ref, currentAccount: task.inputs?.current_account_ref,
      capacityPolicy: task.inputs?.capacity_policy_ref,
      currentAccountContinuity,
      previousDelivery: task.inputs?.previous_delivery_ref, previousIntake: task.inputs?.previous_intake_ref,
      savedDownload: task.inputs?.download_readback_scope,
      cloudDestination: task.inputs?.cloud_destination,
      storageAudit: task.inputs?.storage_audit_ref,
      ...(task.inputs?.source_preflight_only === true ? { sourcePreflightOnly: true } : {}) };
  } catch {
    throw new ControlError('The canonical task file is absent, changed or lacks a valid ready handoff for this session.');
  }
}

async function loadStorageTestTask(taskId, sessionId) {
  if (!/^dsh-storage-test-[a-f0-9]{32}$/.test(taskId)) throw new ControlError('Invalid storage test task ID.');
  async function pinned(ref, expression) {
    onlyKeys(ref, ['path', 'sha256']);
    if (!expression.test(ref.path) || !/^[a-f0-9]{64}$/.test(ref.sha256)) throw new ControlError('Invalid test evidence reference.');
    const location = path.join(ROOT, ref.path);
    if ((await ensureExactFile(location, 'file')).size > 65536) throw new ControlError('Oversized test evidence.');
    const bytes = await readFile(location);
    if (createHash('sha256').update(bytes).digest('hex') !== ref.sha256) throw new ControlError('Storage test evidence changed.');
    return JSON.parse(bytes);
  }
  const relative = `_exchange/control/tasks/${taskId}.json`;
  const location = path.join(ROOT, relative);
  if ((await ensureExactFile(location, 'file')).size > 65536) throw new ControlError('Oversized storage test task.');
  const bytes = await readFile(location), task = JSON.parse(bytes);
  onlyKeys(task, ['schema_version','record_type','producer','plan_version','task_id','state','target_role',
    'target_session_id','receipt_path','execution_allowed','authorization_ref','inputs']);
  if (task.schema_version !== 1 || task.record_type !== 'control_task' || task.producer !== 'codex-control'
      || task.plan_version !== 'V4' || task.task_id !== taskId || task.state !== 'ready'
      || task.target_role !== 'dedicated_dsh' || task.target_session_id !== sessionId
      || task.execution_allowed !== true || task.receipt_path !== `_exchange/dsh/receipts/${taskId}.json`
      || Object.keys(task.inputs || {}).length !== 1 || task.inputs.kind !== 'dedicated_storage_test') {
    throw new ControlError('Storage test is not an authorized, session-bound task.');
  }
  const authorization = await pinned(task.authorization_ref, /^_exchange\/control\/decisions\/cloud-storage-test-[a-f0-9]{32}\.json$/);
  const audit = await pinned(authorization.audit_ref, /^_exchange\/dsh\/receipts\/dsh-readback-[a-f0-9]{32}\.json$/);
  validateStorageTest(authorization, audit, sessionId);
  let latestObservation = audit.result.dedicated_storage_readback.observed_at;
  if (authorization.previous_attempt_ref) {
    const previous = await pinned(authorization.previous_attempt_ref, /^_exchange\/dsh\/receipts\/dsh-storage-test-[a-f0-9]{32}\.json$/);
    const result = previous.result?.dedicated_storage_test;
    if (authorization.resume_stage === 'restore_from_recycle') {
      const checkpoint = await pinned(authorization.resume_checkpoint_ref, /^_exchange\/dsh\/storage-tests\/dsh-storage-test-[a-f0-9]{32}\/checkpoint\.json$/);
      const recycle = await pinned(authorization.resume_recycle_ref, /^_exchange\/dsh\/storage-tests\/dsh-storage-test-[a-f0-9]{32}\/first-recycle-readback\.json$/);
      validateStorageTestResume(authorization, previous, checkpoint, recycle, sessionId);
      latestObservation = result.observed_at;
    } else if (previous.session_id !== sessionId || previous.state !== 'needs_followup'
        || result?.cloud_submissions !== 0 || result.created_object_id !== null
        || result.checkpoint_ref !== null || result.test_completed !== false
        || JSON.stringify(result.browser_binding) !== JSON.stringify(authorization.browser_binding)) {
      throw new ControlError('The earlier storage test has an object or an uncertain mutation; reconcile it first.');
    }
  }
  const age = Date.now() - Date.parse(latestObservation);
  if (!Number.isFinite(age) || age < -60000 || age > 7200000) throw new ControlError('Current-account storage audit needs a fresh readback.');
  // Prepare only this authorized task's local checkpoint parent before the DSH can mutate its empty object.
  const testsRoot = path.join(ROOT, '_exchange/dsh/storage-tests');
  await ensureExactFile(path.dirname(testsRoot), 'directory');
  try { await mkdir(testsRoot); } catch (error) { if (error.code !== 'EEXIST') throw error; }
  await ensureExactFile(testsRoot, 'directory');
  const checkpointDirectory = path.join(testsRoot, taskId);
  try { await mkdir(checkpointDirectory); } catch (error) { if (error.code !== 'EEXIST') throw error; }
  await ensureExactFile(checkpointDirectory, 'directory');
  try {
    await lstat(path.join(checkpointDirectory, 'checkpoint.json'));
    throw new ControlError('The test already has a checkpoint; reconcile its exact object before continuing.');
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  return {relative, sha256:createHash('sha256').update(bytes).digest('hex'),
    kind:'dedicated_storage_test', storageTest:task.authorization_ref,
    storageTestResume:authorization.resume_stage === 'restore_from_recycle'};
}

async function loadDownloadTask(taskId, sessionId) {
  if (typeof taskId !== 'string' || !TASK_ID.test(taskId) || /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(taskId)) {
    throw new ControlError('Invalid task ID.');
  }
  const location = path.join(DOWNLOAD_TASKS, `${taskId}.json`);
  const entry = await ensureExactFile(location, 'file');
  if (entry.size > 1_048_576) throw new ControlError('Download task exceeds bounds.');
  const bytes = await readFile(location);
  const task = JSON.parse(bytes.toString('utf8'));
  if (bytes.length !== entry.size || task.schema_version !== 1 || task.record_type !== 'dedicated_download_task'
    || task.producer !== 'codex-control' || task.task_id !== taskId || task.session_id !== sessionId) {
    throw new ControlError('Download task does not match this dedicated session.');
  }
  if ((task.download_provider === 'baidu_windows_client') !== (task.acquisition_scope === 'project_folder')) {
    throw new ControlError('Download provider does not match the bound source range.');
  }
  const webHandoff = task.folder_initiation === 'official_web_to_windows';
  if (task.folder_initiation !== undefined && (!webHandoff || task.download_provider !== 'baidu_windows_client')) {
    throw new ControlError('Invalid folder download initiation route.');
  }
  const unifiedIntake = task.intake_layout === 'unified_version_container';
  if (task.intake_layout !== undefined && (!unifiedIntake || task.download_provider !== 'baidu_windows_client'
      || task.staging_folder !== task.source_folder)) throw new ControlError('Invalid bound intake layout.');
  return { kind: 'dedicated_download', relative: `_exchange/control/download-tasks/${taskId}.json`,
    sha256: createHash('sha256').update(bytes).digest('hex'), provider: task.download_provider ?? 'browser_skill_dsh', webHandoff,
    unifiedIntake };
}

async function checkDownloadDispatch(taskId, task, binding) {
  try {
    const { stdout } = await runFile('python', ['-B', '-X', 'utf8', path.join(ROOT, '_tools', 'dsh_dedicated.py'),
      'check-download-dispatch', taskId], { cwd: ROOT, windowsHide: true, timeout: 12000, maxBuffer: 16384 });
    const checked = JSON.parse(stdout);
    if (checked.task_id !== taskId || checked.sha256 !== task.sha256 || checked.session_id !== binding.sessionId) throw new Error();
  } catch {
    throw new ControlError('The exact dedicated download, native runner, authorization or platform state is unverified.');
  }
}

async function reserve(location, value) {
  const handle = await open(location, 'wx');
  try {
    await handle.writeFile(`${JSON.stringify(value)}\n`);
    await handle.sync();
  } finally {
    await handle.close();
  }
}

async function loadCloudCleanupTask(taskId, sessionId) {
  if (!/^cloud-cleanup-[a-f0-9]{40}-(review(?:-[a-f0-9]{12})?|recycle)$/.test(taskId)) throw new ControlError('Invalid cloud cleanup task ID.');
  try {
    const { stdout } = await runFile('python', ['-B', '-X', 'utf8', path.join(ROOT, '_tools', 'dsh_dedicated.py'),
      'check-cloud-cleanup-dispatch', taskId], { cwd: ROOT, windowsHide: true, timeout: 30000, maxBuffer: 16384 });
    const checked = JSON.parse(stdout);
    if (checked.task_id !== taskId || checked.session_id !== sessionId
        || !/^[a-f0-9]{64}$/.test(checked.sha256)
        || !['dedicated_cloud_cleanup_review', 'dedicated_cloud_cleanup_recycle'].includes(checked.kind)
        || checked.execution_allowed !== (checked.kind === 'dedicated_cloud_cleanup_recycle')) throw new Error();
    return checked;
  } catch { throw new ControlError('The cloud candidate, current account, preservation, exact scope or independent delete authorization is unverified.'); }
}

async function dispatch(args, mode = 'transfer') {
  const readOnly = mode === 'readback';
  const storageTest = mode === 'storage_test';
  const cloudCleanup = mode === 'cloud_cleanup';
  const bounded = readOnly || storageTest || cloudCleanup;
  const download = mode === 'download';
  onlyKeys(args, bounded || download ? ['taskId'] : ['sessionId', 'taskId', 'taskPath']);
  const route = await dispatchRoute();
  if (!bounded && route.mode === 'paused') throw new ControlError('Worldanalysis formal dispatch is paused.');
  if (download && route.mode !== 'dedicated') throw new ControlError('The dedicated download route is unavailable.');
  if (!bounded && !download && route.purpose === 'grouped_saved_download') {
    throw new ControlError('The grouped route only admits the already-saved item download.');
  }
  const binding = bounded || route.mode === 'dedicated' ? await dedicatedBinding() : { sessionId: MAIN_SESSION, home: DISCOVERY_HOME };
  if (bounded || download) args = { ...args, sessionId: binding.sessionId, taskPath: `_exchange/control/tasks/${args.taskId}.json` };
  if (args.sessionId !== binding.sessionId) throw new ControlError('Dispatch is restricted to the active transfer session.');
  const load = () => cloudCleanup ? loadCloudCleanupTask(args.taskId, binding.sessionId)
    : storageTest ? loadStorageTestTask(args.taskId, binding.sessionId)
    : download ? loadDownloadTask(args.taskId, binding.sessionId) : loadTask(args, readOnly);
  const task = await load();
  if (!bounded && !download && route.mode === 'dedicated' && (route.session_id !== binding.sessionId
    || route.desktop_binding_ref?.path !== '.runtime/dsh-worldanalysis/desktop-session-readback.json'
    || route.desktop_binding_ref?.sha256 !== createHash('sha256').update(await readFile(DEDICATED_BINDING)).digest('hex')
    || route.task_ref?.path !== `_exchange/control/tasks/${args.taskId}.json` || route.task_ref?.sha256 !== task.sha256)) {
    throw new ControlError('Dedicated dispatch is restricted to the exact authorized task.');
  }
  if (!bounded && route.mode === 'dedicated') {
    const ref = route.readback_ref;
    if (!ref || !/^_exchange\/dsh\/receipts\/[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.json$/.test(ref.path)) {
      throw new ControlError('Dedicated readback reference is invalid.');
    }
    const location = path.join(ROOT, ref.path);
    const receipt = await ensureExactFile(location, 'file');
    if (receipt.size > 65536 || createHash('sha256').update(await readFile(location)).digest('hex') !== ref.sha256) {
      throw new ControlError('Dedicated readback changed. Verify the account again.');
    }
  }
  try {
    await lstat(path.join(download ? DOWNLOAD_RECEIPTS : RECEIPTS, `${args.taskId}.json`));
    throw new ControlError('A receipt already exists for this task. Read it without sending again.');
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  await ensureExactFile(RUNTIME, 'directory');
  await mkdir(DISPATCHES, { recursive: true });
  await ensureExactFile(DISPATCHES, 'directory');
  const record = { taskId: args.taskId, sha256: task.sha256, sessionId: binding.sessionId,
    ...(bounded || download ? { kind: task.kind } : {}), at: new Date().toISOString() };
  const lockOwner = { protocol: 2, pid: process.pid, nonce: randomUUID() };
  const lock = path.join(DISPATCHES, '.active-dispatch.json');
  const attempted = path.join(DISPATCHES, `${args.taskId}.attempt.json`);
  try {
    await reserve(lock, { ...record, owner: lockOwner });
  } catch (error) {
    if (error.code === 'EEXIST') throw new ControlError('Another dispatch is active or uncertain. Reconcile it before sending.');
    throw error;
  }

  let ambiguous = false;
  try {
    const current = await dispatchRoute();
    if (JSON.stringify(current) !== JSON.stringify(route)) throw new ControlError('Transfer routing changed; recheck before dispatch.');
    const { key } = await currentDiscovery(undefined, binding.home);
    const before = sessionSummary(await getSession(binding.sessionId, key, binding), binding);
    if (!before.turnSettled || before.running !== false || (before.queueCount ?? 0) > 0
      || (before.pendingInputCount ?? 0) > 0 || before.pendingInteractionCount !== 0
      || (before.desktopPendingCount ?? 0) > 0 || before.activeWorkflowCount > 0 || before.planMode
      || before.interactionMode !== 'ui' || !before.permissionPresetMatches || before.sandboxMatchesWhenReported === false
      || before.approvalMatchesWhenReported === false || before.cursor === null) {
      throw new ControlError('Dispatch requires an idle main session, desktop UI approvals and its original permission preset.');
    }
    if ((await load()).sha256 !== task.sha256) throw new ControlError('The shared task changed during verification.');
    if (download) await checkDownloadDispatch(args.taskId, task, binding);
    const receipt = await upstream('dsh_send_message', {
      sessionId: binding.sessionId,
      text: (cloudCleanup ? cloudCleanupPrompt(task, args.taskId, binding.sessionId)
        : storageTest ? storageTestPrompt(task.storageTest, args.taskId, binding.sessionId, task.storageTestResume)
        : download && task.provider === 'baidu_windows_client' ? [
        `Worldanalysis 专用 DSH 母文件夹整项下载 ${args.taskId}`,
        `读取 ${task.relative}，核对 SHA-256 ${task.sha256}、原正式转存对象、已核的同一账号和收件路径。任务禁止进入或枚举云端子文件夹。`,
        task.webHandoff && task.unifiedIntake
          ? '使用已验签的官方下载接管入口及统一默认根；不修改客户端默认目录。在官网父层准确选择现有母项，预留允许后按普通「下载」一次。仅在这次官方原生保存对话框指定并读回返回的版本父目录，再确认一次。若看不到可核对的选址或结果未知，保留现场核对原尝试，不重复发起。'
          : task.webHandoff
          ? '从已登录官网现有父目录的同一保存母项按普通「下载」按钮发起。使用验签的官方 Windows 客户端，先确认已读回的 G 盘指定下载位置仍生效。如官方客户端另外弹出保存对话框，读回并仅确认 staging_parent。只批准现场显示的普通官网打开官方客户端提示。禁止拼接协议地址、重开来源页或重复点击。'
          : '只使用已验签并通过现行只读核定的百度网盘 Windows 官方客户端。只在目标母层选中本任务母文件夹，核对官方界面的实际目标和账号。需要再验证、账号或对象不明、控件不支持准确落盘等情形暂停。',
        `先调用 _tools/dsh_dedicated.py reserve-download-folder ${args.taskId}。只有返回 start_once 才对已选母文件夹按官方按钮提交一次，使用 staging_parent 作为本次保存位置。watch_existing_only 只接续同一传输记录。不要用同步盘、其它目录、批量重提或更改其他任务。`,
        ...(task.unifiedIntake ? [`原生单次目录选择器可用 _tools/dsh_baidu_folder_picker.py <实际选择器窗口编号> <预留返回的版本父目录> --task-id ${args.taskId}。回到同一个「设置下载路径」窗口，在唯一确认前独立读回确切路径和「设为默认路径」未勾选；若已勾选，只取消这个可见选项并读回。外窗截断路径时，原窗内重新打开可选目录选择器一次，禁止输入或导航，读其初始地址栏的完整路径，匹配后用 _tools/dsh_baidu_folder_picker.py <实际窗口编号> --dismiss-unchanged 关闭内窗，重新验明同一外窗和未勾选状态。控件状态或选址不明时保留原对话框。本次官方默认位置继续沿用统一根。`] : []),
        `通过官方本机传输面板绑定同一任务。用 _tools/dsh_dedicated.py observe-download-folder ${args.taskId} --pane <实际传输面板 AutomationId> --row <本地传输行 AutomationId> --state <状态 AutomationId> --path <完整实际落盘位置 AutomationId>；有进度控件时也传 --progress。观察原操作进度或失败；可以确认已暂停且是同一原操作时，只用原客户端续传。不得将控件不可读视为完成。`,
        `监督原传输时使用 _tools/dsh_dedicated.py download-folder-space ${args.taskId} 读取当前 G 盘余量。返回 disk_full 时沿已登记的同一传输核对已实收；若客户端仍在写入，仅在官方面板暂停此项。保留原尝试，不重新提交。`,
        `没有可用的控件标识时，先运行 _tools/dsh_dedicated.py observe-download-folder ${args.taskId} --visible-row --background-only。工具只接受同一行的完整实际 G 盘落点及明确状态。`,
        `官方任务可能已经完成时，先用 _tools/dsh_dedicated.py observe-download-folder ${args.taskId} --completed-row --background-only。返回 awaiting_client_display 时，保持原任务和现有实际状态。在当前有前台控制许可且确需读回时，才把同一行置于验签客户端的可见范围并执行一次相同命令去掉 --background-only。暂停、缺前台许可或锁屏时保留断点，不借用其他输入工具也不轮询抢前景。`,
        `只用已验证的同一传输记录接收：_tools/dsh_dedicated.py receive-download-folder ${args.taskId} <官方观察记录文件主名>。部分本地文件要用同一传输面板的已完本地行和 --file 建立各自观察，随后逐个传 --closed-file <观察记录文件主名>。收件程序只导入完成且稳定的授权文件，写入不可覆盖回执。不要手写上述观察或下载回执。`,
      ] : download ? [
        `Worldanalysis 专用 DSH 下载 ${args.taskId}`,
        `在当前项目读取 ${task.relative}，核对 SHA-256 ${task.sha256}，并核对授权引用以及本项目的专用 DSH 手册。`,
        '未经用户对当次项目明确许可，不进入、列读或递归盘点原件子文件夹。下列旧逐件入口仅可在用户明确许可的范围内使用。没有当次许可时，使用已验收的母文件夹整项下载入口，缺少该入口就如实留存阻塞。',
        '仅使用任务 download_browser_session 指定的实际会话。先在当前界面核对与已验证转存相同的网盘账号、平台无暂停或验证要求、同一根目录、对象身份、文件相对路径及精确字节。变化或无法证实即停止。',
        `按 range_manifest_ref 逐个办理。每次新下载前运行 _tools/dsh_dedicated.py reserve-download-file ${args.taskId} <文件原相对路径>，沿用其对象、绝对输出位置和字节数。已有预留、文件存在、宿主拒绝、登录或验证要求均立即停止。`,
        ...(task.provider === 'dsh_builtin_browser' ? [
          '使用同一 DSH 内置浏览器。仅从当前普通网盘界面核实当次授权文件可用的实际下载地址，然后用 dsh_browser_download 保存至预留返回的 download_path。内置工具拒绝覆盖。地址、文件大小或接收路径不受支持时保留现场。',
          `仅在宿主报告成功保存且读回实际 SHA-256 后，运行 _tools/dsh_dedicated.py finalize-download-file ${args.taskId} <同一相对路径> <实际SHA-256>，核对最终授权收件位置。入库回执的 output 仍填写最终实际收件路径。`,
          '超时或结果未知先核对原调用、浏览器历史和同一预留位置。不要再次发起下载。下载回执的 provider 为 dsh_builtin_browser。',
        ] : [
          '沿用旧授权的 BrowserSkill 会话，通过 bsk_interact action=download，overwrite=false。宿主有待处理操作时，只续查原 operationId 和原输出。作用未知先对账，再处理后续文件。',
        ]),
        '按同一任务预定回执目录登记实际结果。仅在工具证明保存且读回同一文件的字节和 SHA-256 后登记已保存。不得使用任务外目标或将文件未核实的项目送交分析。',
      ] : readOnly ? [
        `Worldanalysis 专用 DSH 只读交接 ${args.taskId}`,
        `请在当前项目目录读取 ${task.relative}，核对 SHA-256 ${task.sha256}。`,
        ...(task.kind === 'dedicated_storage_readback' ? storageReadbackPrompt(task.storageAudit, args.taskId, binding.sessionId)
          : task.kind === 'dedicated_cloud_destination_readback' ? [
          `仅只读打开并核对目标 ${JSON.stringify(task.cloudDestination)}，核实后停在该目录的实际文件列表。复用原专用 DSH 已获授权的百度网盘账号和官网 https://pan.baidu.com 的正常导航。${task.cloudDestination === DEDICATED_CLOUD_ROOT ? '从「全部文件」的网盘根目录打开直属的 Worldanalysis，核对真实父级和完整面包屑。' : '应用目录在界面可能叫「我的应用数据」；普通根未显示这行时，可用官网正常菜单或官方界面的目录搜索查精确目录名，打开结果时核对真实父级和完整面包屑。'}目录名、地址栏、目标输入和未成功加载的空页面都不是实证。若查不到当前账号能打开的目录，请说明哪一步不可见或失败，保留真实现场。`,
          '不要扫描目录内容或继续打开目录下的对象，不创建目录，不点击保存、转存、下载或清理，不更换账号、不处理本人安全验证、不改变旧队列或平台暂停状态。缺少可核实账号、命中路径不一致、目录不存在或官网需验证时如实写 needs_followup。不要披露账号、文件名或凭据。',
          `用宿主受支持的文件能力先核验任务实际 SHA-256，在 _exchange/dsh/receipts/${args.taskId}.json 唯一首次创建 dsh_receipt 并回读指纹。回执 schema_version=1、plan_version=V4、producer=dsh、task_id=${args.taskId}、session_id=${binding.sessionId}、task_sha256=${task.sha256}、当前实际 cwd、execution_allowed=false、authorization_ref=null。仅正常官网实际核实才写 state=ready_for_review。`,
          '在 result.dedicated_cloud_destination_readback 写任务原 target、实际 observed_at、evidence_class=normal_dsh_browser_readback、实际 browser_binding={browserSession,accountTab}、account_logged_in、account_matches、current_official_challenge_visible、target_readback_verified、cloud_submissions=0、cloud_subdirectories_entered_or_listed=false、legacy_queue_changed=false。真实页面不支持某个结论时如实记录。',
        ] : task.kind === 'dedicated_local_readback' ? [
          '只核对当前实际项目目录、会话及文件身份，不访问网站或网盘。任务授权仅限读取上述任务与创建或读回一个同名回执，不改变宿主、会话或文件权限。',
          'Native 会话先用 ops_discover_tools 以 select:ops_stat、select:ops_write_file 分别选择能力。PTC 会话使用 ops_load_sdk 选择 stat 和 write_file。等当步结束、宿主正常发布后，在下一步调用相应能力。',
          `使用 stat 核对上述任务的实际 SHA-256。回执的唯一目标为 _exchange/dsh/receipts/${args.taskId}.json。若已有同名回执，只读回并报告。仅在确认不存在时使用 write_file，以 expectedRevision 为 absent 创建。随后用 stat 核对回执实际指纹。收到宿主拒绝或作用不明时保留记录并停止。`,
          `回执 JSON 写入 schema_version=1、plan_version=V4、record_type=dsh_receipt、producer=dsh、execution_allowed=false、state=ready_for_review、task_id=${args.taskId}、session_id=${binding.sessionId}、task_sha256=${task.sha256}、当前实际 cwd，以及 result 下的实际文件核验事实。`,
        ] : task.kind === 'dedicated_download_runner_readback' && task.savedDownload ? [
          '当前是已真实转存的唯一母项目的只读下载预检。核对共享任务的 download_readback_scope 及其原转存流水、版本、目标和已读回的母项身份。不重开来源页，不进入、列读或枚举云端子目录，不制造或恢复下载。',
          '由原登记 DSH 在当前百度账号中，仅对批准目标直属层核对已保存母项的官方 ID。官网必须已登录且无身份验证阻塞。用 probe-official-download-client 指明的验签窗口核实传输面板。选择一种方式完成预检：直接在客户端发起，或从官网母项交给客户端。可以选中母项行，禁止点击下载。',
          '重启换了浏览器时，回执保持归档的 download_readback_scope 原样，在 browser_binding 写实际 browserSession 和 accountTab。browser_recovery 记录 prior_browser_session、prior_instance_unavailable=true、实际 target_tab_id 及 direct_parent_only=true。父目录可同时提供账号和目标证据；若用了不同标签，须实际确认 same_official_account_context=true。',
          '直接从客户端发起时，须核对客户端同一账号和母项正式下载控件。新浏览器的同账号回证写入 same_account_evidence。使用 official_stable_identity_match 加两端官方稳定账号标识的等值哈希 web_account_sha256、client_account_sha256，或 official_private_target_object_match 加两端实际官方的同一私有母项 ID 和父路径 web_target_root_id、client_target_root_id、web_target_parent、client_target_parent。凭据和原账号标识留在官方应用。',
          '官网交接方式使用已登录官网同一父目录的同一官方母项和普通下载按钮。用 probe-official-browser-handoff 读回验签注册处理器。窗口被遮盖时可用 focus-official-download-client。确认客户端没有其他下载及传输设置已生效的本次 G 盘暂存位置。在 web_client_handoff 写 method=official_web_to_windows、web_target_parent、web_root_id、handler（探测原样）、staging_parent_readback、configured_destination_confirmed=true、other_downloads_active=false。现场若额外弹出临时保存对话框，仅允许按正式任务核对并确认本次 G 盘暂存路径。此方式由官网提供账号和母项身份，客户端只接管下载，未核实的客户端独立身份字段如实填报。',
          ...(task.savedDownload.local_intake ? [
            '本项目使用固定统一收件。独立的官方「设置」窗必须以 focus-official-download-client --settings-window <实见窗口编号> 验证同一签名客户端，再在「传输」读默认保存位置。只在客户端仍处于旧默认位置时沿官方设置切换到 local_intake.default_root 并读回，后续复用。staging_parent_readback 写实际读回的统一根绝对路径。该项目版本父目录 local_intake.download_parent 留到本次下载弹窗中选定，不作为默认。若未读到路径，保留页面和确切阻塞。只读预检不提交下载。',
          ] : []),
          `用同一只读回执 ${args.taskId} 写实际观察。result.dedicated_baidu_client_readback 记录 download_readback_scope（原值）、browser_binding、provider=baidu_windows_client、client_identity（实际 probe）、official_account_logged_in、official_challenge_visible、verified_web_root_id、verified_client_root_name、root_download_control_read_only、cloud_subdirectories_entered_or_listed=false、transfer_panel_verified、folder_download_controls_verified、same_account_verified、client_account_ref、observed_at、cloud_submissions=0。所有条件均实际核实才是 ready_for_review，否则 needs_followup。`,
        ] : task.kind === 'dedicated_download_runner_readback' && task.downloadProvider === 'baidu_windows_client' ? [
          '只读核对已打开的百度网盘 Windows 官方客户端。先调用 _tools/dsh_dedicated.py probe-official-download-client 核实真实签名、版本和当前窗口；同一官方账号以已有的网盘正式读回核实。禁止安装、更换登录、进入或枚举云端子目录，以及提交任何传输。',
          '只核官方客户端母项整目录下载控件和本机传输面板的可访问性。初次只读预检须实际看到传输面板。等本任务真正发起后，再核对它的传输行、状态和实际落盘位置。不要为预检创建任务。缺控件、登录、独立账号或客户端不可用时如实记录。',
          '本次仅为原申请首项 166295 提供就绪回证。优先读已打开客户端的可见首页、登录状态及官方传输页，不复查已核母行或过去暂停页。如果确是登录画面，记录窗口名称和正常登录按钮或扫码入口，保留该画面等待操作者。已登录且当前正式账号可核时，只检查母文件夹的可用整目录入口。不进入子层、不猜测接口、不点击可能直接创建传输的控件。不要抄录任何账号原值或二维码。',
          '本机新版客户端的可见内容属于已验签启动器的直接渲染子进程。请使用 probe 实际返回的窗口及 PID；不要回到启动器占位窗口。已在这一可见窗口的可访问树中看到「传输」导航。若位于该签名进程并能辨明是打开面板的导航，可正常打开它，只核对是否有本项目已有任务或是否需要登录。选择工具提供的正常导航模式，严禁点击开始、恢复、删除或下载等实际传输操作。',
          '若上一轮的可访问接口返回已调用但面板没有显示，总控已从实际截图确认窗口仍在「首页」，左栏「传输」图标与文字明确可见，页面为已登录网盘首页。本轮不重复调用无实际效果的默认动作。可使用宿主的正常桌面输入对左侧明确的「传输」导航作一次实际点击，先核当前可见控件边界和命中窗口，再在新视图读回真实传输标签、空态或同一项目。仅本机面板导航，不点击文件、下载、继续、取消或删除。若正常输入工具不可用，记录确切技术限制。',
          '如果传输面板已经核实并保持打开，直接复用现在的面板。允许完整办理本项目既有传输查找阶段，包括打开已明确为只读导航的「下载中」「已完成」、使用正常筛选或滚动确认覆盖终点。只用原申请首项母文件夹身份查找匹配，不记录或操作其他项目。如果找到可能匹配，同版及本机保存路径取证后交总控回核实物；结果不明不要触发任何新传输。若官方只显示部分记录，写下实际缺口。不重开已核分享、不进入云端子目录，也不用容量差额推测母项大小。',
          `仍使用当前只读任务 ${args.taskId} 和同名的常规 DSH 无执行授权回执。result.dedicated_baidu_client_readback 只填实际状态，包含 provider=baidu_windows_client、client_identity（probe 原样结果）、transfer_panel_verified、folder_download_controls_verified、same_account_verified、client_account_ref（当前正式同账号读回的已核指纹引用）、observed_at 和 cloud_submissions=0。`,
        ] : task.kind === 'dedicated_download_runner_readback' ? [
          '仅用专用 DSH 的已授权内置浏览器验证本机样本。禁止访问百度、会员站或其他外部地址。通过正常宿主能力发布调用 dsh_browser_session 和 dsh_browser_download，确保证据可追溯到宿主的原工具事件。',
          `在 http://127.0.0.1:8782/ 核实样本链接，读取活跃标签和实际浏览器会话身份。用 dsh_browser_download 下载指向 http://127.0.0.1:8782/sample.txt 的附件，savePath 为当前项目 下载暂存/.worldanalysis-download-checks/${args.taskId}.txt 的绝对路径。遇到拒绝或结果未知，停在同一操作核对。`,
          `用正常发布的文件工具核实实际文件和 SHA-256。回执 result.dedicated_download_runner_readback 记录 provider=dsh_builtin_browser、实际 browser_session、sample_sha256、observed_at、saved 和 internet_accessed=false。回执唯一位置为 _exchange/dsh/receipts/${args.taskId}.json。回执 JSON 写入 schema_version=1、plan_version=V4、record_type=dsh_receipt、producer=dsh、execution_allowed=false、state=ready_for_review、task_id=${args.taskId}、session_id=${binding.sessionId}、task_sha256=${task.sha256} 和实际 cwd。`,
        ] : task.recovery?.followup_of ? [
          `接续已结束的原读回 ${task.recovery.followup_of.path}，只做不同的证据入口。不再打开历史分享页、166295 分享页或重复查看六条目标列表。保持百度写入暂停、旧队列暂停；读回不得进入网盘子目录或发起业务下载。`,
          '从当前登录的官方网盘头像或账号菜单查找百度账号中心的正常入口。可以只读跟随公开官方链接。只接受明确标注为固定「百度账号用户名」或稳定 ID 的值，在专用宿主内规范化并记录摘要，保留账号中心与原账号同上下文的正证。网盘展示昵称、遮掩手机、网址推断都不算。若官方要求本人登录、原账号未设置用户名或账户页没有稳定标识，停在实际现象，记录准确可操作的位置。',
          '可独立做本机软件下载就绪核验。打开百度网盘的公开官方下载页 https://yun.baidu.com/download ，核对实际 Windows 产品入口。仅当正常官方公开下载渠道可用、能把文件确定保存于 G:/Worldanalysis/.runtime 下时，才准备公开官方安装包，查 Windows Authenticode 是否为 Valid 及官方发行者。无需改变系统权限、默认路径、账号或启用同步。若宿主只提供受限单文件下载，或者页面/保存控件不支持，停在具体节点。不得从第三方站、非官方链接或未知执行文件代替。此只读任务不执行安装程序。',
          '将两个阶段的实际结果分别写入同名专用只读回执。账号沿原 verification_takeover 的证据结构，原页状态引用上一回执勿重查，目标同上下文才按真实记录。公开软件准备写出入口、下载可用性、实际 G 路径及签名结果，禁止记录账号原值或分享信息。保持零云端业务提交。',
        ] : task.sourcePreflightOnly ? [
          `仅提前只读核对原申请第 ${task.itemRank} 项的来源母文件夹。先核对原申请中这一顺位对应的站点、文章和冻结版本。需要打开时使用 dsh_worldanalysis_open_share 的 taskId=${args.taskId}、itemRank=${task.itemRank}；需要普通提取码时使用同一任务与真实标签的受保护工具。遇安全验证或提取结果未知时停止，留原页面。不重复已经打开或核实的分享。`,
          '只读分享首页，核准目标课程母行的身份、目录类型和当前官网阻断。若母行已直接显示可信整项大小即可登记，否则留空并结束该项观察。跳过悬停、详情、计数、子层和递归，不访问接收目标或改变账号，不点击保存、转存或下载。不创建范围清单，不派发执行。不输出分享链接、提取码或账号资料。',
          `沿原接收记录用首次写入、指纹读回的方式保存 _exchange/dsh/receipts/${args.taskId}.json。常规 V4 专用 DSH 回执必须 execution_allowed=false、state=needs_followup、绑定当前 session_id、task_sha256 和实际 cwd。result.dedicated_transfer_readback 必须有 source_preflight_only=true、原 transfer_request_ref、observed_at、cloud_submissions=0、cloud_children_accessed=false、range_manifests=[]。item_results 只写原第 ${task.itemRank} 项的 item_rank、article_id、resource_version_id、project_folder_visible、实际母项 ID、容量依据或未知及真实安全验证情况。保持接续顺序，本回证仅用于前置诊断。`,
        ] : task.recovery ? [
          '仅按本任务核对历史 165905 的百度验证暂停和当前账号。同一专用 DSH 串行，只读，不动旧队列。先读 `_ingest/wangzjk-to-pan/state/evidence/20261126-100gb-baidu-platform-gate-cleared-page-only.json`，核对任务固定指纹及实际历史原因。',
          '原页已正常打开且准确匹配时核实是否可读及是否仍实际显示安全验证。原页不可用时保存确切原因，保留未知。不要向日志输出分享地址、普通提取码、账号标识或任何凭据，受保护旧来源不具备时不代填。不重复任何历史云端操作。',
          '从已授权的官方页面核对当前稳定账号标识及无读验证，或官方已授权用户信息与当前浏览器的同账号证据。只在本地留摘要。昵称、路径或已登录本身不够。可用同一真实浏览器中的账号标签；如确实看到原页用另一个真实标签，勿虚填站点标签。',
          `沿原申请 ${task.recovery.selected_request_id} 已登记的收件目标，在正式网盘目标母层核对 166295 是否已有同名项目。按正常可见分页/滚动到实际终止，包含同名文件或目录及同名对象根 ID 摘要；无法证实遍历终止则标记占用未知。不重读 166295 分享页，不进入、枚举或读取云端子目录和文件，不点击保存或下载。只可补充官方账号容量、实际单位和取整依据。`,
          '回执 result.dedicated_transfer_readback：transfer_request_ref=null、目标及是否实际读回、observed_at、evidence_class=normal_dsh_browser_readback、cloud_submissions=0、browser_binding={browserSession,accountTab}（实际可用原暂停页时以 panTab 附带），verification_takeover={episode,original_page_sha256,official_origin,original_page_accessible,challenge_present,cloud_writes:0,current_account_verified,account_id_sha256,account_evidence:{basis,account_tab_id,same_account_context,read_challenge_present},original_page_unavailable_reason}。basis 仅官方可见稳定标识 official_visible_account_id 或同账号官方授权 official_oauth_uinfo。不可用原因取 ordinary_access_code_required、revoked、not_found、provider_unavailable、protected_input_unavailable。未知字段保持空。附 target_occupancy 的母层覆盖、终止和实际重名观察，如实记其他缺口。',
          '使用已知宿主文件工具首次写入并读回单一 `_exchange/dsh/receipts/<taskId>.json`，绑定登记 session_id、task_sha256 和实际 cwd。字段沿以前 same-task 只读回执，state=ready_for_review 只用于实际核实的账号及目标，无法核实时取 needs_followup。不得授予写操作或解除暂停。',
        ] : [
          '项目内历史暂停限制网盘写入。可在已授权的普通界面只读核对当前账号、原来源、目标目录和空间。官方页面要求登录或安全验证时保留现场。普通分享提取码和安全验证分开登记，不将提取码加入 URL、公开工具参数或普通日志。',
          '若只读任务带有转存申请引用，先核对申请指纹和顺序。网盘侧只核同版课程母行、已批准目标的直属同名冲突、当前官方账号容量及实际阻断。没有现成可信的整项大小就直接留空。跳过悬停、详情、计数、内容分析及云端子层和递归；正式分析在本机实收后盘点原件。回执保留 transfer_request_ref 及实证；本任务没有执行授权。',
          ...(task.acquisitionScope === 'project_folder' ? [
            `本次只核对原申请第 ${task.itemRank} 项的母文件夹。复用确切匹配的已开分享，否则只从本任务的受保护入口按该顺位正常打开。复用已取得的同版母行身份和已显示的官方整项大小。行上没有大小就留空，继续同账号目标和可用空间核对。跳过再次提取、悬停、详情、计数或子层读取。本次不保存、不转存、不下载；遇实际安全验证保留现场。`,
            '回执 state=needs_followup，result.dedicated_transfer_readback 写 acquisition_scope=project_folder、原 transfer_request_ref、实际 observed_at、evidence_class=normal_dsh_browser_readback、cloud_submissions=0、实证 account_logged_in/account_matches/current_official_challenge_visible/target/target_readback_verified/当前 capacity。account_logged_in 写在回执业务结果的顶层，只按同一官方账号标签的实际登录观察填布尔值。实际登录与已确认任务所属账号相符是两项独立结论。browser_binding 写实际 browserSession、panTab、accountTab，真实存在的 siteTab 可附。panTab 须为已核母文件夹的原活动标签。',
            `item_results 唯一一项写原 item_rank=${task.itemRank}、article_id、resource_version_id、observed_at、project_folder_visible、root_count、source_root_id、browser_tab_id、canonical_share_sha256 和实际安全验证或登录情况。仅复用已有的官方整项精确字节或明确上界，写 size_evidence={kind: exact_bytes 或 upper_bound_bytes, bytes:真实正整数, evidence_class:normal_ui_official_folder_size, observed_at:实际时刻}。未显示时按本任务容量规则标记未知。`,
            ...(task.capacityEstimate ? [`这次有用户认可的同版可信估算，先验证 ${task.capacityEstimate.path} 的指纹 ${task.capacityEstimate.sha256}，仅复用已有官方显示大小标签，不进任何云端子目录或重做旧母行。按每项显示数值向上取一档、K/M 以 1024 计，字节为整数原值，逐项向上取整合计后加 100000000000 字节作为空间预算。size_evidence 用 kind=upper_bound_bytes、evidence_class=prior_official_listing_estimate、basis_ref=任务实际 capacity_estimate_ref、bytes=计算得到的预算、observed_at=此次同版审核时刻。只在同源分享、当前实际根 ID 和用户指明目标复核一致时采用。当前目标只准核批准接收根的直属清单，允许上浮后仍先核对转存后 100 GB 预留。有效预存读取只允许官方同账号当前余量，粗显示标签保留下界依据，历史余量不可当今次。这里不提交。`] : []),
            ...(task.currentAccount ? [task.currentAccountContinuity
              ? `只读核定已选用的同一官方账号。核对 ${task.currentAccount.path} 及实际补充回证 ${task.currentAccountContinuity.path} 的指纹 ${task.currentAccountContinuity.sha256}。从同一正式账号页读回已保存的同一私有母项 ID 及已批准父层；只在事实一致时写 account_matches=true、current_account_ref=任务实际引用及 account_continuity={evidence_class:normal_official_private_target_readback,target,verified_previous_target_root_id,direct_parent_only:true,same_official_account_context:true}。按实际写已登录与验证状态。此记录只证明账号连续性，业务范围和授权仍另行核定，禁止转存或下载。`
              : `用户已明确选用当前登录账号。先验证 ${task.currentAccount.path} 的指纹 ${task.currentAccount.sha256}。只接续该记录的原登记专用 DSH、已授权账号及同一目标。原浏览器可用时核对其真实账号标签。只有正常回读证实当前选择才填 account_matches=true、account_logged_in=true、current_account_ref=任务实际引用，并按实情填写 current_official_challenge_visible。不同账号或实际验证保留断点。本次只读，不处理历史任务。`,
              ...(task.previousDelivery ? [`原浏览器实例已变化时，核对 ${task.previousDelivery.path} 的指纹 ${task.previousDelivery.sha256}。沿前一项同版交付的 intake_ref 读取原整目录完收及对应下载授权的 saved target_root_id。只在当前官网登录的同一批准私有父目录查找这个精确原 ID，并核对它与本次目标使用同一真实账号上下文。保留当前浏览器、账号和本次来源标签。禁止按同名或路径推断，不打开以前已交付的母项和子目录。命中时在本次回执添加 account_rebind={evidence_class:normal_official_private_target_readback, original_browser_session:原账号选择记录的历史值, previous_delivery_ref:本任务原引用, target:实际批准父路径, verified_previous_target_root_id:官网实际母行ID, direct_parent_only:true, same_official_account_context:true}。没有真实证据时保留待核。`] : []),
              ...(task.previousIntake ? [`前一项已实收，核对此引用 ${task.previousIntake.path}。若浏览器已换，仅在批准父层核对该实收所绑定的原 saved target_root_id，继续沿同一账号。使用 account_rebind 的 previous_intake_ref 保存本任务原引用及实际见到的精确 ID。不要进入之前项目或本项目的子目录。`] : []),
              ...(task.capacityPolicy ? [] : ['同次只补官方余量的短时字段。若无精确值，按 capacity-ui.mjs 当前账号模式取最不利下界：used 向上一个显示单位并用较大的换算，total 向下一个显示单位并用较小的换算，明确记录依据。仅下界严格超过整项预算加 100000000000 时写 capacity.allow=true、reason=CAPACITY_OK、remaining_bytes=真实保守下界、minimum_free_bytes=100000000000、observed_at=实际读数时间。保留单位和估算依据。回执的 observed_at 应与上述读取相差不超过 30 秒。不点可能直接写入的保存控件。'])] : []),
            ...(task.currentAccount || task.capacityPolicy ? [
              '只核接收根直属清单的真实页末。使用同一个官方账号标签，沿「我的文件」的正常导航找到批准目标，核对各段路径。前次直达返回 LIST_ACCESS_OR_SERVICE_ERROR 时，不重复直达；点开实际目标目录行前按 target-occupancy-ui.mjs 安装仅限该目标的 createTargetListObserver，由官网自己发起读取。禁止进入任一项目母文件夹。只接受目标全类型从第一页连续的短页或明确末尾；页面空态不代替列表成功。失败时在 coverage 附非敏感的数字 http_status、errno 和实际无法到达的层级，未知留空。回执 target_occupancy 写 direct_layer_only、complete、terminal_proven、same_name_occupancy 及实际 coverage。发现直属同名冲突、批准路径未核实或账号不符时登记阻断，保持零云端写入。恢复原分享标签，不重开同一链接或重输提取码。',
            ] : []),
            '正式写回前检查两个字段的位置：恢复原分享标签且实际仍可读时，把 original_share_tab_restored=true 写在 dedicated_transfer_readback 内；从既有分享页确认官网无拒绝提示时，把 site_rejection_visible=false 写进 item_results 的唯一项目。若官网显示拒绝，写 true 并停止。不得省略或另起字段名。',
            'target_occupancy.same_name_occupancy 在直属列表完整读回后使用布尔值：没有同名写 false，有同名写 true；未证实留空。',
            ...(task.capacityPolicy ? [
              `本批使用已登记的容量决定 ${JSON.stringify(task.capacityPolicy)}。把 capacity_policy_ref 原样写入只读回证及母目录记录。当前母行未直接给出可信整项大小就立即使用同一 size_evidence={kind:"unknown",evidence_class:"normal_ui_official_folder_size_unavailable",observed_at:实际观察时刻}，留空 bytes，直接完成当前账号容量和已批准目标直属层核对。单独缺少整项大小无需追查，也不妨碍正余量下按规则继续。`,
              '只读取当前已批准账号在百度官方空间区的实际总量和已用量，按 capacity-ui.mjs 的保守算法得到 remaining_bytes。官方容量字段写 evidence_class=normal_ui_dom、source_url=https://pan.baidu.com/disk/main、实际 account_matches、capacity_region_confirmed、minimum_free_bytes=100000000000（提醒）、remaining_bytes=实际下界、observed_at=读数时刻，回执观察时间相距不超过 30 秒。账号确实匹配、容量已核、余量为正且已知整项大小没有超出余量时写 allow=true、reason=CAPACITY_OK。官网报告已满或已知大小超过余量时写阻断。容量规则不证明账号身份、下载授权或历史暂停已解除。',
            ] : []),
            '只有完整实证齐备才条件创建并实读唯一母目录清单。清单为 schema_version=1 的 range_manifest，scope=selected_roots_only、acquisition_scope=project_folder、root_count=1、roots 仅实际母文件夹的 source_id/name/is_dir=true/size=0、files=[]。同时绑定原 site_id/article_id/article_revision/resource_version_id、分享 source_id、share_sha256、destination、同一 size_evidence 和 source_revision。source_revision 是 sr_ 加紧凑规范 JSON ["project_folder",roots] 的 SHA-256。range_manifests 只引用该实际清单的项目内路径和 SHA-256。条件未齐时 range_manifests=[]，写确切缺口，不创建占位清单。',
          ] : [`如宿主发布 dsh_worldanalysis_open_share 和 dsh_worldanalysis_submit_share_code，请按原顺序用 taskId=${args.taskId} 和 itemRank 打开，复用返回的 tabId 在匹配的普通提取码表单提交一次。用官方页面核实接下来是资料列表、具体失败还是本人验证。工具未发布、提交未明或实际安全验证时保留证据，不重提取、不用通用填表暴露提取码。`]),
          ...(task.currentAccount ? [] : ['如需核定历史验证暂停，沿保留证据区分原暂停分享页和本申请资料。当前账号仅以官网可见且稳定的账号标识核定，摘要留项目内。显示昵称或路径相同不能代替账号依据。记录账号或暂停页证据的具体缺口。']),
          ...(task.acquisitionScope === 'project_folder' ? [] : task.itemRank === undefined ? [
            '每项只记录母文件夹实证或当前缺口，用 result.dedicated_transfer_readback.item_results 按 item_rank 记录。整个任务保持零云端写入。项目母层未取得所需实证时，保留原页和回执。',
          ] : [
            `本只读续核仅处理原申请第 ${task.itemRank} 项。复用当前已解锁且身份相符的分享首页，只核目标项目母行；跳过重复打开、输入提取码和对子层的任何访问。首次打开才用当前任务和顺位的 Native 受保护工具，遇安全验证保留正常现场。不打开后续项目。回执 state=needs_followup，母行未直接显示可信整项大小时留空。保留历史暂停和旧队列。`,
          ]),
          '检查同名原回执，已写则只读。在 _exchange/dsh/receipts 下准备同任务名的一份实际回执，记录 session_id、当前 cwd、task_sha256 和已核实内容。不得添加权限或把未核实内容写为通过。',
        ]),
      ] : [
        `Worldanalysis V4 总控交接任务 ${args.taskId}`,
        `请在当前项目目录读取 ${task.relative}，并核验其 SHA-256 为 ${task.sha256}。`,
        '仅按已绑定的任务范围、既有权限和明确授权执行。按 task_id 核对既有回执与实际状态，已执行则只返回证据，禁止重复执行。',
        ...(route.mode === 'dedicated' && task.kind === 'confirmed_transfer'
          ? (task.acquisitionScope === 'project_folder'
            ? [`调用已发布的 Native 工具 dsh_worldanalysis_run_formal，传 taskId=${args.taskId}。工具已绑定原任务、固定计划和本项分享母行，核对同账号批准目标及官网容量后，按项目母文件夹整项转存一次，独立读回同一目标父级的新对象 ID。只办运输，原件范围和内容由正式分析在本机实收后盘点。官方拒绝、空间不足、平台挑战或操作结果不明时保留现场及已写 Journal，禁止重提或重复保存。`]
            : ['仅执行用户实际授权的项目范围。需要进入原件子文件夹的旧递归执行器，仅在本任务具备用户当次明确子文件夹许可时才可调用。否则使用已验收的整项母文件夹入口；尚无该入口时保留当前页和阻塞回执。']) : []),
        ...(route.mode === 'dedicated' ? ['获当次下载授权后，使用 _tools/dsh_dedicated.py preflight --task-id 读回的 handoff.intake.root 作为固定收件目录。逐项目登记真实文件后再交接。'] : []),
        '请在共享协议规定的 DSH 回执目录写入与此 task_id 匹配的真实回执。遇到需用户决定或授权的事项请在现有桌面界面提出。',
      ]).join('\n'),
      mode: 'queue', wait: false, clientTimeZone: 'Asia/Singapore',
    }, key, binding.home, async () => {
      try {
        await reserve(attempted, { ...record, at: new Date().toISOString(), owner: lockOwner, cursorBefore: before.cursor });
      } catch (error) {
        if (error.code === 'EEXIST') throw new ControlError('This task ID already has a dispatch attempt. Read its receipt and reconcile before any new task.');
        throw error;
      }
      ambiguous = true;
    });
    if (receipt.accepted !== true || receipt.sessionId !== binding.sessionId
      || typeof receipt.requestId !== 'string' || !/^[0-9a-f-]{36}$/i.test(receipt.requestId)) {
      throw new Error();
    }
    const result = { accepted: true, taskId: args.taskId, sha256: task.sha256, sessionId: binding.sessionId,
      requestId: receipt.requestId, cursorBefore: boundedInteger(receipt.cursorBefore) ? receipt.cursorBefore : before.cursor,
      turnSettled: false };
    await reserve(path.join(DISPATCHES, `${args.taskId}.accepted.json`), { ...record, ...result, at: new Date().toISOString() });
    ambiguous = false;
    return result;
  } catch (error) {
    if (ambiguous) {
      // The exact task is fenced by its attempt even after the transport lock is released.
      // Writing this settlement leaves proof that this sender will not issue a second call.
      await reserve(path.join(DISPATCHES, `${args.taskId}.notification-uncertain.json`), {
        ...record, owner: lockOwner, at: new Date().toISOString(), sender_returned: true, host_outcome: 'unknown',
      });
      ambiguous = false;
      throw new ControlError('Dispatch outcome is unknown. Reconcile the live session and shared receipt before any retry.');
    }
    throw error;
  } finally {
    if (!ambiguous) {
      const active = JSON.parse(await readFile(lock, 'utf8'));
      if (active.owner?.nonce !== lockOwner.nonce) throw new ControlError('Dispatch lock ownership changed. Inspect the original task.');
      await unlink(lock);
    }
  }
}

async function callTool(name, args = {}) {
  if (name === 'dsh_send_dedicated_cloud_cleanup') return dispatch(args, 'cloud_cleanup');
  if (name === 'dsh_send_dedicated_storage_test') return dispatch(args, 'storage_test');
  if (name === 'dsh_send_message') return dispatch(args);
  if (name === 'dsh_send_dedicated_readback') return dispatch(args, 'readback');
  if (name === 'dsh_send_dedicated_download') return dispatch(args, 'download');
  if (name === 'dsh_list_workspaces') {
    onlyKeys(args, []);
    const reply = await upstream(name, {});
    const row = reply.workspaces?.find(({ id, path: workspacePath }) => id === WORKSPACE_ID && samePath(workspacePath, ROOT));
    if (!row) throw new ControlError('The existing Worldanalysis workspace was not verified.');
    return { workspaces: [{ id: WORKSPACE_ID, path: ROOT, title: 'Worldanalysis',
      status: row.status === 'ok' ? 'ok' : 'unverified',
      sessionIds: row.sessionIds.filter((id) => SESSION_TITLES.has(id)) }] };
  }
  if (name === 'dsh_list_sessions') {
    onlyKeys(args, []);
    const reply = await upstream(name, { workspaceId: WORKSPACE_ID, includeSubagents: false, limit: 200 });
    return { sessions: reply.sessions.filter((row) => SESSION_TITLES.has(row.sessionId)
      && row.workspaceId === WORKSPACE_ID && samePath(row.cwd, ROOT)).map((row) => ({
      sessionId: row.sessionId, running: row.running === true, workspaceId: WORKSPACE_ID, cwd: ROOT,
    })) };
  }
  if (name === 'dsh_get_session') {
    onlyKeys(args, ['sessionId']);
    const binding = SESSION_TITLES.has(args.sessionId) ? {} : await dedicatedBinding();
    return sessionSummary(await getSession(args.sessionId, undefined, binding), binding);
  }
  if (name === 'dsh_get_dedicated_session') {
    onlyKeys(args, []);
    const binding = await dedicatedBinding();
    return sessionSummary(await getSession(binding.sessionId, undefined, binding), binding);
  }
  if (name === 'dsh_wait_session') {
    onlyKeys(args, ['sessionId', 'afterSeq', 'timeoutMs']);
    const { sessionId, afterSeq, timeoutMs = 5000 } = args;
    if ((afterSeq !== undefined && !boundedInteger(afterSeq)) || !boundedInteger(timeoutMs, 1000, 15000)) {
      throw new ControlError('Invalid cursor or wait duration.');
    }
    const binding = SESSION_TITLES.has(sessionId) ? { home: DISCOVERY_HOME } : await dedicatedBinding();
    const { key } = await currentDiscovery(undefined, binding.home);
    const row = await getSession(sessionId, key, binding);
    if (row.interactionMode !== 'ui') throw new ControlError('Polling requires desktop UI interaction mode.');
    const reply = await upstream(name, { sessionId, afterSeq, timeoutMs, maxMessages: 1 }, key, binding.home);
    if (reply.sessionId !== sessionId) throw new ControlError('Wait returned an unexpected session identity.');
    const reason = ['idle', 'input-required', 'timeout'].includes(reply.reason) ? reply.reason : 'unverified';
    return { sessionId, reason, turnSettled: reply.turnSettled === true,
      cursor: boundedInteger(reply.cursor) ? reply.cursor : null,
      activeWorkflowCount: count(reply.activeWorkflowRuns) ?? 0 };
  }
  throw new ControlError('Tool outside the Worldanalysis control scope.');
}

function toolResult(value, isError = false) {
  return { content: [{ type: 'text', text: JSON.stringify(value) }], structuredContent: value, isError };
}

async function currentToolSchema() {
  const route = await dispatchRoute();
  if (route.mode !== 'dedicated') return TOOLS;
  const binding = await dedicatedBinding();
  if (route.session_id !== binding.sessionId) throw new ControlError('Dedicated routing binding changed.');
  const tools = structuredClone(TOOLS);
  for (const tool of tools) {
    const session = tool.inputSchema.properties?.sessionId;
    if (session?.const) session.const = binding.sessionId;
    if (session?.enum) session.enum.push(binding.sessionId);
  }
  return tools;
}

async function handle(frame) {
  if (!object(frame) || frame.jsonrpc !== '2.0' || !('id' in frame)) return;
  const { id, method, params } = frame;
  const response = { jsonrpc: '2.0', id };
  if (method === 'initialize') {
    const requested = params?.protocolVersion;
    response.result = {
      protocolVersion: PROTOCOLS.has(requested) ? requested : '2025-11-25',
      capabilities: { tools: {} }, serverInfo: SERVER_INFO,
    };
  } else if (method === 'ping') {
    response.result = {};
  } else if (method === 'tools/list') {
    try {
      response.result = { tools: await currentToolSchema() };
    } catch {
      response.error = { code: -32001, message: 'Worldanalysis transfer routing could not be verified.' };
    }
  } else if (method === 'tools/call' && TOOL_NAMES.has(params?.name)) {
    try {
      response.result = toolResult(await callTool(params.name, params.arguments));
    } catch (error) {
      response.result = toolResult({ error: error instanceof ControlError ? error.message : 'Worldanalysis control operation failed.' }, true);
    }
  } else {
    response.error = { code: -32601, message: 'Method outside the Worldanalysis control scope.' };
  }
  process.stdout.write(`${JSON.stringify(response)}\n`);
}

const incoming = createInterface({ input: process.stdin, crlfDelay: Infinity });
const active = new Set();
incoming.on('line', (line) => {
  let frame;
  try { frame = JSON.parse(line); } catch { return; }
  const handling = handle(frame);
  active.add(handling);
  void handling.finally(() => active.delete(handling));
});
incoming.on('close', async () => {
  await Promise.allSettled(active);
  for (const target of targets.values()) target.client.close();
});
