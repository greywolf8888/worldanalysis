'use strict';

const byId = id => document.getElementById(id);
const number = new Intl.NumberFormat('zh-CN');
const date = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Singapore', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const controls = Object.freeze({
  ready: ['可执行', 'neutral'], running: ['运行中', 'active'], queued: ['排队中', 'active'],
  waiting: ['待处理', 'attention'], pending: ['待处理', 'attention'],
  complete: ['已完成', 'good'], succeeded: ['已完成', 'good'],
  failed: ['失败', 'error'], unknown: ['待核实', 'neutral'],
  blocked: ['需处理', 'error'], paused: ['已暂停', 'attention'],
  skipped: ['已跳过', 'neutral'], interrupted: ['已中断', 'error'],
});
const actionsAllowed = new Set([
  '/', '/courses', '/member-import', '/?panel=transfer', '/?panel=analysis',
  '/?panel=progress', '/?panel=cleanup', '/?panel=confirmation',
]);
const recentActivity = new Set(['running', 'queued', 'pending']);
const visibleStageStates = new Set(['running', 'paused', 'blocked', 'failed', 'interrupted', 'queued', 'waiting']);
const view = {data: null, rendered: '', read: null, reader: null, action: null, fresh: false, timer: null, budget: 0, receivedAt: 0};
const verificationView = {holds: [], rendered: '', request: null, suspended: false, receivedAt: 0};

function element(tag, css, text) {
  const node = document.createElement(tag);
  if (css) node.className = css;
  if (text) node.textContent = text;
  return node;
}

function phrase(value, max = 320) {
  return typeof value === 'string' ? value.trim().slice(0, max) : '';
}

function message(id, text) {
  const node = byId(id);
  node.textContent = text;
  node.hidden = !text;
}

async function readJSON(url, options = {}, timeout = 9000) {
  const parent = options.signal;
  const request = new AbortController();
  const abort = () => request.abort();
  if (parent?.aborted) abort();
  else parent?.addEventListener('abort', abort, {once: true});
  const timer = window.setTimeout(abort, timeout);
  try {
    const response = await fetch(url, {...options, cache: 'no-store', signal: request.signal});
    return {response, data: response.status === 404 ? null : await response.json()};
  } finally {
    window.clearTimeout(timer);
    parent?.removeEventListener('abort', abort);
  }
}

function showVerification(holds, partial = false) {
  if (holds !== null) verificationView.holds = holds;
  const visible = verificationView.holds;
  const stale = holds === null || partial;
  const key = JSON.stringify([visible, stale]);
  if (verificationView.rendered === key) return;
  verificationView.rendered = key;
  const region = byId('control-verification');
  const rows = [];
  for (const hold of visible) {
    const notice = element('p', 'control-notice control-hold');
    if (hold.general) {
      notice.textContent = '留有平台暂停记录，未读到记录时间。';
    } else {
      const at = recordTime(hold.observed_at);
      notice.append(element('strong', '', hold.label + '历史记录'), ' ');
      if (at) notice.append(at, ' · ');
      notice.append(hold.message);
    }
    rows.push(notice);
  }
  if (stale) rows.push(element('p', 'control-notice muted', '平台验证状态暂未读全。'));
  region.replaceChildren(...rows);
  if (view.data) render(view.data);
}

function stopVerificationRead() {
  const request = verificationView.request;
  verificationView.request = null;
  request?.abort();
}

async function readVerification(force = false) {
  if (document.hidden || verificationView.suspended || verificationView.request
      || (!force && Date.now() - verificationView.receivedAt < 8000)) return;
  const request = new AbortController();
  verificationView.request = request;
  try {
    const options = {headers: {'Accept': 'application/json'}, signal: request.signal};
    const {response, data} = await readJSON('/api/verification-status', options, 5000);
    if (response.status === 404) {
      const {response: priorResponse, data: prior} = await readJSON('/api/preconfirmation', options, 5000);
      if (!priorResponse.ok) throw new Error();
      if (typeof prior?.platform_hold_present !== 'boolean') throw new Error();
      const holds = prior.platform_hold_present ? [{general: true}] : [];
      if (verificationView.request === request) showVerification(holds);
      return;
    }
    if (!response.ok || !Array.isArray(data?.holds)) throw new Error();
    const unique = new Map();
    let malformed = false;
    for (const row of data.holds) {
      const label = phrase(row?.label, 50), message = phrase(row?.message, 160);
      if (!label || !message) { malformed = true; continue; }
      const observed_at = validTime(row?.observed_at) ? row.observed_at : null;
      const key = JSON.stringify([label, message]);
      const earlier = unique.get(key);
      if (!earlier || validTime(observed_at) > validTime(earlier.observed_at)) unique.set(key, {label, message, observed_at});
    }
    if (verificationView.request === request) {
      const partial = data.available !== true || malformed;
      const holds = [...unique.values()];
      showVerification(partial && !holds.length ? null : holds, partial);
    }
  } catch {
    if (verificationView.request === request) showVerification(null);
  } finally {
    if (verificationView.request === request) {
      verificationView.request = null;
      verificationView.receivedAt = Date.now();
    }
  }
}

function validTime(value) {
  const raw = phrase(value, 50);
  const instant = /(?:Z|[+-]\d{2}:\d{2})$/i.test(raw) ? Date.parse(raw) : NaN;
  return Number.isFinite(instant) ? instant : 0;
}

function recordTime(value) {
  const timestamp = validTime(value);
  if (!timestamp) return null;
  const instant = new Date(timestamp);
  const time = element('time', '', date.format(instant));
  time.dateTime = instant.toISOString();
  return time;
}

function stateFor(value) {
  return Object.hasOwn(controls, value) ? controls[value] : controls.unknown;
}

function pill(state) {
  const [label, tone] = stateFor(state);
  const node = element('span', 'control-state', label);
  node.dataset.tone = tone;
  return node;
}

function actionGroup(values, section) {
  const group = element('div', 'control-actions');
  if (!Array.isArray(values)) return group;
  for (const action of values) {
    const label = phrase(action?.label, 50);
    if (!label || action.enabled === false) continue;
    if (action.href !== undefined) {
      if (!actionsAllowed.has(action.href)) continue;
      const link = element('a', '', label);
      link.href = action.href;
      link.dataset.controlKey = `${section}/${action.href}`;
      group.append(link);
      continue;
    }
    const id = action.id;
    if (typeof id !== 'string' || !/^[a-z][a-z0-9_-]{0,39}$/.test(id)) continue;
    const button = element('button', section === 'page' && id === 'collect' ? 'primary' : '', label);
    button.type = 'button';
    button.dataset.controlAction = id;
    button.dataset.controlKey = `${section}/${id}`;
    button.disabled = !!view.action || !view.fresh;
    button.addEventListener('click', () => void perform(id, label));
    group.append(button);
  }
  return group;
}

function renderMetrics(items) {
  const metrics = element('dl', 'control-metrics');
  if (!Array.isArray(items)) return metrics;
  const seen = new Set();
  for (const metric of items) {
    const label = phrase(metric?.label, 65);
    const value = typeof metric?.value === 'number' && Number.isFinite(metric.value)
      ? number.format(metric.value) : phrase(metric?.value, 95);
    if (!label || !value || seen.has(label)) continue;
    seen.add(label);
    const pair = element('div');
    pair.append(element('dt', '', label), element('dd', '', value));
    metrics.append(pair);
  }
  return metrics;
}

function stageRow(stage, actionsShown, platformHold) {
  const label = phrase(stage?.label, 90);
  if (!label) return null;
  const state = stage.state;
  const summary = phrase(stage.status_note);
  const coveredByHold = stage.id === 'transfer' && state === 'paused' && platformHold && !summary;
  const showState = visibleStageStates.has(state) && !coveredByHold
    && (state !== 'waiting' || stage.id === 'collection');
  const row = element('li', 'control-stage');
  row.append(element('h3', '', label));
  if (showState) row.append(pill(state));
  const body = element('div', 'control-stage-body');
  if (summary) body.append(element('p', 'control-summary', summary));
  const values = Array.isArray(stage.metrics) ? stage.metrics : [];
  const metrics = renderMetrics(values.filter(metric => metric?.value !== 0
    && !(stage.id === 'download' && metric?.label === '本地登记项目')));
  if (metrics.childElementCount) body.append(metrics);
  const inputs = Array.isArray(stage.actions) ? stage.actions : [];
  const actions = actionGroup(inputs.filter(action => {
    if (action?.enabled === false || !phrase(action?.label, 50)) return false;
    const key = action?.href || action?.id;
    if (!key || (stage.id === 'download' && key === '/?panel=progress') || actionsShown.has(key)) return false;
    actionsShown.add(key);
    return true;
  }), `stage/${stage.id || label}`);
  const time = ['collection', 'analysis'].includes(stage.id) ? recordTime(stage.observed_at) : null;
  if (time || actions.childElementCount) {
    const footer = element('div', 'control-stage-footer');
    if (actions.childElementCount) footer.append(actions);
    if (time) {
      const observed = element('span', 'muted');
      observed.append(stage.id === 'collection' ? '最近入库 ' : '最近更新 ', time);
      footer.append(observed);
    }
    body.append(footer);
  }
  if (body.childElementCount) row.append(body);
  return body.childElementCount || showState ? row : null;
}

function runRow(run, compact = false) {
  const label = phrase(run?.label, 90);
  if (!label) return null;
  const row = element('li', 'control-run');
  const heading = element('div', 'control-run-heading');
  heading.append(element('h3', '', label), pill(run.state));
  row.append(heading);
  const completed = ['complete', 'succeeded'].includes(run.state);
  const summary = compact && run.action === 'verify' && completed
    ? '' : phrase(run.summary);
  if (summary) row.append(element('p', '', summary));
  const clock = [[completed ? '完成于' : '结束于', run.finished_at], ['开始于', run.started_at], ['登记于', run.created_at]]
    .map(([name, value]) => [name, recordTime(value)]).find(([, time]) => time);
  if (clock) {
    const times = element('div', 'control-run-dates');
    times.append(clock[0] + ' ', clock[1]);
    row.append(times);
  }
  return row;
}

function renderHistory(runs) {
  const ids = new Set(), types = new Set(), recent = [], others = [];
  for (const run of runs) {
    if (!phrase(run?.label, 90)) continue;
    const id = phrase(run.id, 100) || JSON.stringify([run.action, run.label, run.state, run.created_at, run.started_at, run.finished_at, run.summary]);
    if (ids.has(id)) continue;
    ids.add(id);
    const type = ['catalog_import', 'catalog_export'].includes(run.action) ? 'catalog' : (run.action || run.label);
    if (recentActivity.has(run.state) || (!types.has(type) && recent.length < 4)) recent.push(run);
    else others.push(run);
    types.add(type);
  }
  renderList('control-runs', 'control-run-note', recent, run => runRow(run, true), '暂无运行记录。');
  byId('control-extra-history').hidden = !others.length;
  byId('control-extra-history-label').textContent = `其他运行记录（${number.format(others.length)}）`;
  byId('control-extra-runs').replaceChildren(...others.map(run => runRow(run)).filter(Boolean));
}

function renderBatch(batch) {
  const panel = byId('control-batch');
  if (!/^\/\?batch=transfer-[a-f0-9]{40}$/.test(batch?.href || '')) {
    panel.hidden = true;
    byId('control-batch-record').replaceChildren();
    return;
  }
  const states = {
    projects_delivered: '已交付',
    await_dsh_scope: '待送达专用 DSH',
    scope_submission_incomplete: '待恢复范围核对',
    notification_accepted: '专用 DSH 已收核对任务',
    reconcile_required: '通知结果待核对',
    scope_response_received: '待确认范围',
    scope_response_expired: '范围核对已过期',
    scope_needs_followup: '资料范围待核对',
    authorized_for_dsh: '待派发',
    project_folder_authorized: '待派发',
    execution_notification_accepted: '专用 DSH 已收正式任务',
    execution_blocked_before_save: '转存入口待恢复',
    execution_scope_blocked: '转存前校验未通过',
    execution_response_received: '执行结果已回传',
    execution_reconcile_required: '执行结果待核对',
    authorization_expired: '授权已过期',
  };
  const count = value => Number.isSafeInteger(value) && value >= 0 ? number.format(value) : null;
  const state = Object.hasOwn(states, batch.state) ? states[batch.state] : '进度待核实';
  const facts = [batch.paused === true && batch.state !== 'projects_delivered' ? '接续已暂停' : state];
  if (count(batch.item_count) !== null) facts.push(`${count(batch.item_count)} 项`);
  if (count(batch.received_files) !== null) facts.push(`实收 ${count(batch.received_files)} 件`);
  if (count(batch.delivered_count) && batch.delivered_count > 0) facts.push(`${count(batch.delivered_count)} 份教材`);
  if (count(batch.resource_count) && batch.resource_count > 0) facts.push(`${count(batch.resource_count)} 项资源留档`);
  const time = recordTime(batch.submitted_at);
  const row = element('p', 'control-batch-facts', facts.join(' · '));
  const link = element('a', '', '查看本批结果');
  link.href = batch.href;
  const footer = element('div', 'control-batch-footer');
  if (time) {
    const submitted = element('span', 'muted');
    submitted.append('提交于 ', time);
    footer.append(submitted);
  }
  footer.append(link);
  byId('control-batch-record').replaceChildren(row, footer);
  panel.hidden = false;
}

function renderList(id, note, rows, render, empty) {
  const target = byId(id);
  const items = rows.map(render).filter(Boolean);
  target.replaceChildren(...items);
  target.hidden = !items.length;
  message(note, items.length ? '' : empty);
}

function render(data) {
  const time = recordTime(data.observed_at);
  const readback = byId('control-readback');
  readback.replaceChildren();
  if (time) readback.append('状态读取于 ', time);
  readback.hidden = !time;

  const knownHold = verificationView.holds.some(hold => hold.label === '百度网盘' || hold.general === true);
  const key = JSON.stringify([data.stages, data.runs, data.actions, data.latest_batch, data.legacy_queue, knownHold]);
  if (key === view.rendered) return;
  const focused = document.activeElement?.dataset.controlKey;
  byId('control-actions').replaceChildren(...actionGroup(data.actions, 'page').children);
  message('control-legacy-queue', data.legacy_queue === 'paused' ? '旧队列已暂停。'
    : data.legacy_queue === 'active' ? '旧队列已启用。'
    : data.legacy_queue === 'unknown' ? '旧队列状态待核实。' : '');
  renderBatch(data.latest_batch);
  const actionsShown = new Set();
  renderList('control-stages', 'control-stage-note', data.stages, row => stageRow(row, actionsShown, knownHold), '暂无业务状态。');
  renderHistory(data.runs);
  view.rendered = key;
  if (focused) {
    const next = Array.from(document.querySelectorAll('[data-control-key]'))
      .find(node => node.dataset.controlKey === focused && !node.disabled);
    next?.focus({preventScroll: true});
  }
}

function controlsState() {
  byId('control-refresh').disabled = !!view.read || !!view.action;
  byId('control-content').setAttribute('aria-busy', String(!!view.read));
  for (const button of document.querySelectorAll('button[data-control-action]')) {
    button.disabled = !!view.action || !view.fresh;
  }
}

function clearPoll() {
  if (view.timer === null) return;
  window.clearTimeout(view.timer);
  view.timer = null;
}

function hasActiveRun() {
  return view.data?.runs?.some(run => recentActivity.has(run?.state));
}

function nextPoll() {
  clearPoll();
  if (document.hidden || view.action || !view.fresh || !view.budget || !hasActiveRun()) return;
  view.timer = window.setTimeout(() => {
    view.timer = null;
    view.budget -= 1;
    void refresh(false);
  }, 4500);
}

async function readStatus(request) {
  try {
    const {response, data} = await readJSON('/api/control', {headers: {'Accept': 'application/json'}, signal: request.signal});
    if (request.signal.aborted || view.reader !== request) return false;
    if (!response.ok || !Array.isArray(data?.stages) || !Array.isArray(data?.runs)) throw new Error();
    view.fresh = true;
    render(data);
    view.data = data;
    view.receivedAt = Date.now();
    message('control-error', '');
    return true;
  } catch {
    if (request.signal.aborted || view.reader !== request) return false;
    view.fresh = false;
    if (!view.data) {
      message('control-stage-note', '');
      message('control-run-note', '');
    }
    message('control-error', view.data
      ? '未能刷新。下方为上次读取的状态，请重试。' : '未能读取控制台，请刷新状态。');
    return false;
  }
}

function refresh(follow = true) {
  if (follow) view.budget = 28;
  if (view.read) return view.read;
  clearPoll();
  const request = new AbortController();
  view.reader = request;
  view.read = readStatus(request).finally(() => {
    if (view.reader !== request) return;
    view.reader = null;
    view.read = null;
    controlsState();
    nextPoll();
  });
  controlsState();
  return view.read;
}

async function perform(action, label) {
  if (view.action || !view.fresh) return;
  clearPoll();
  view.action = action;
  controlsState();
  message('control-error', '');
  message('control-feedback', `正在提交${label}…`);
  try {
    if (view.read && !await view.read) {
      message('control-feedback', '');
      return;
    }
    const {response, data: result} = await readJSON('/api/control', {
      method: 'POST', headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
      body: JSON.stringify({action}),
    });
    if (!response.ok) {
      const reason = phrase(result?.error, 200);
      if (response.status === 409) await refresh();
      message('control-feedback', '');
      message('control-error', reason || '未能提交，请刷新状态后重试。');
      return;
    }
    message('control-feedback', phrase(result?.message, 200) || '已提交，正在读取运行状态。');
    await refresh();
  } catch {
    await refresh();
    message('control-feedback', '');
    message('control-error', '操作结果未返回，请先核对近期运行。');
  } finally {
    view.action = null;
    controlsState();
    nextPoll();
  }
}

byId('control-refresh').addEventListener('click', () => {
  message('control-feedback', '');
  void readVerification(true);
  void refresh();
  if (pathPanel.open && !pathBusy) void readPaths();
});

const pathPanel = byId('control-paths');
const pathForm = byId('control-path-form');
const pathVersion = byId('control-path-version');
const pathSave = byId('control-path-save');
const pathActivate = byId('control-path-activate');
const pathRollback = byId('control-path-rollback');
const verifyCloud = byId('control-cloud-verify');
const pathPreviewList = byId('control-path-preview');
let pathData = null;
let pathPreview = null;
let pathBusy = false;
let pathRequest = 0;
let pathReader = null;
let pathDraft = {};

function pathInputs() {
  return Object.fromEntries([...pathForm.querySelectorAll('input[name]')].map(input => [input.name, input.value]));
}

function pathRows(list, values) {
  list.replaceChildren(...values.flatMap(item => {
    const label = phrase(item.label);
    const path = phrase(item.path, 520);
    return label && path ? [element('dt', '', label), element('dd', '', path)] : [];
  }));
  return list.childElementCount > 0;
}

function cloudState(check) {
  const at = recordTime(check?.observed_at)?.textContent;
  if (check?.state === 'verified') return at ? '最近经专用 DSH 核对 · ' + at : '已由专用 DSH 核对';
  if (['pending', 'dispatched', 'checking'].includes(check?.state)) return '等待专用 DSH 只读核对。可再次查看核对结果。';
  if (check?.state === 'awaiting_notification') return '已登记核对，等待专用 DSH 接收。再次核对将接续原任务。';
  if (check?.state === 'needs_review') return '原核对结果待确认。请在专用 DSH 中查看该任务。';
  return at ? '上次核对未确认该目录。请核对目录和当前账号，再次发起核对。' : '网盘目录待专用 DSH 核对。';
}

function rolePath(data, key, version) {
  if (key === 'cloud_destination') return (version ? version.cloud_destination : data.cloud_destination)?.path;
  return (version ?? data.path_config)?.paths?.[key];
}

function pathVersions(config) {
  return Array.isArray(config?.versions) ? config.versions.filter(item => phrase(item?.version_id, 100)) : [];
}

function pathRoles(data) {
  return Array.isArray(data?.proposal_roles) ? data.proposal_roles.filter(item =>
    /^[a-z_]{1,40}$/.test(item?.key || '') && phrase(item?.label)) : [];
}

function showPathCandidate() {
  const config = pathData?.path_config;
  const candidate = pathVersions(config).find(item => item.version_id === pathVersion.value);
  const blockers = [...new Set(Object.values(candidate?.blocked_roles || {}).map(value => phrase(value, 300)).filter(Boolean))];
  const isCurrent = candidate?.version_id === config?.active_version_id;
  const isStale = candidate && !isCurrent && candidate.base_version_id !== config.active_version_id;
  pathActivate.disabled = pathBusy || !candidate || isCurrent || isStale || blockers.length > 0;
  message('control-path-blocker', blockers.join(' ') || (isStale ? '请根据目前使用的位置重新核对并保存。' : ''));
  const differing = pathRoles(pathData).flatMap(({key, label}) => {
    if (!candidate) return [];
    const value = rolePath(pathData, key, candidate);
    return value && value !== rolePath(pathData, key) ? [{label, path:value}] : [];
  });
  const list = byId('control-path-candidate');
  list.hidden = !pathRows(list, differing);
}

function showPaths(data, selectedVersion, inputValues = {}) {
  pathData = data;
  pathPreview = null;
  pathSave.hidden = true;
  pathPreviewList.hidden = true;
  const config = data.path_config;
  const roles = pathRoles(data);
  const values = config ? roles.map(({key, label}) => ({
    label:phrase(label).replace(/^未来/, ''), path:rolePath(data, key) || '未设置',
  })) : (Array.isArray(data.paths) ? [...data.paths] : []);
  if (data.cloud_destination?.path && !roles.some(role => role.key === 'cloud_destination')) {
    values.push({label:'当前网盘目标', path:data.cloud_destination.path});
  }
  const visible = pathRows(byId('control-path-list'), values);
  const versioned = data.activation === 'versioned' && config;
  byId('control-path-fields').replaceChildren(...roles.map(({key, label, kind}) => {
    const field = element('label', '', phrase(label));
    const input = element('input');
    input.name = key;
    input.maxLength = 520;
    input.placeholder = kind === 'cloud' ? '/apps/…' : '项目内目录';
    input.value = inputValues[key] || '';
    field.append(input);
    return field;
  }));
  verifyCloud.hidden = !roles.some(role => role.key === 'cloud_destination');
  const cloudCheck = data.cloud_verification || data.cloud_destination;
  const cloudPrefix = cloudCheck?.path && cloudCheck.path !== data.cloud_destination?.path ? cloudCheck.path + ' · ' : '';
  message('control-cloud-status', verifyCloud.hidden || !cloudCheck?.path ? '' : cloudPrefix + cloudState(cloudCheck));
  pathForm.hidden = !versioned || !roles.length || !data.revision;
  const versions = pathVersions(config);
  pathVersion.replaceChildren(...versions.map(version => {
    const time = recordTime(version.created_at)?.textContent || '保存的位置';
    const active = version.version_id === config.active_version_id;
    const option = element('option', '', active ? time + ' · 使用中' : time);
    option.value = version.version_id;
    return option;
  }));
  const selected = selectedVersion || config?.active_version_id;
  if (versions.some(version => version.version_id === selected)) pathVersion.value = selected;
  byId('control-path-versions').hidden = !versions.length;
  pathRollback.hidden = !config?.previous_version_id;
  const catalogPending = config?.paths?.catalog_data && data.catalog_in_use
    && config.paths.catalog_data !== data.catalog_in_use;
  message('control-path-status', catalogPending ? '采集位置已切换。请重新启动资源库以读取新目录。'
    : visible ? '' : '暂时无法核对当前保存位置。');
  showPathCandidate();
}

async function readPaths() {
  const sequence = ++pathRequest;
  pathReader?.abort();
  pathReader = null;
  if (!pathPanel.open || pathBusy) return;
  const selected = pathVersion.value;
  const request = new AbortController();
  pathReader = request;
  pathData = null;
  pathForm.hidden = true;
  pathPreviewList.hidden = true;
  byId('control-path-versions').hidden = true;
  byId('control-path-candidate').hidden = true;
  message('control-path-blocker', '');
  message('control-path-status', '正在读取保存位置…');
  try {
    const {response, data} = await readJSON('/api/workspace-paths', {signal: request.signal});
    if (!pathPanel.open || sequence !== pathRequest) return;
    if (!response.ok || typeof data?.activation !== 'string') throw new Error();
    showPaths(data, selected, pathDraft);
  } catch {
    if (sequence === pathRequest) {
      const prior = byId('control-path-list').childElementCount;
      message('control-path-status', prior ? '保存位置未能刷新。下方为上次读到的目录。'
        : '未能读取保存位置，请刷新状态。');
    }
  } finally {
    if (pathReader === request) pathReader = null;
  }
}

pathPanel.addEventListener('toggle', () => {
  if (pathPanel.open) {
    if (!pathBusy) message('control-path-feedback', '');
    void readPaths();
  } else {
    pathDraft = pathInputs();
    pathRequest += 1;
    pathReader?.abort();
    pathReader = null;
  }
});

async function pathOperation(action, fields, onSuccess, messageOnSuccess) {
  if (!pathData?.revision || pathBusy || pathReader) return;
  const sequence = pathRequest;
  let reread = false;
  pathBusy = true;
  for (const input of pathPanel.querySelectorAll('input, select, button')) input.disabled = true;
  message('control-path-feedback', '正在处理保存位置…');
  try {
    const {response, data} = await readJSON('/api/workspace-paths', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action, ...fields, revision: pathData.revision}),
    });
    if (sequence !== pathRequest) return;
    if (response.ok) onSuccess(data);
    const error = phrase(data?.error, 200);
    reread = !response.ok && error.includes('登记已变化');
    message('control-path-feedback', response.ok ? (phrase(data?.message, 200) || messageOnSuccess)
      : (error || '路径未通过核对，请检查后重试。'));
  } catch {
    if (sequence === pathRequest) message('control-path-feedback', '操作结果未返回，正在重新读取保存位置。');
    reread = true;
  } finally {
    pathBusy = false;
    for (const input of pathPanel.querySelectorAll('input, select, button')) input.disabled = false;
    showPathCandidate();
    if (pathPanel.open && (reread || sequence !== pathRequest)) void readPaths();
  }
}

pathForm.addEventListener('input', () => {
  pathDraft = pathInputs();
  pathPreview = null;
  pathSave.hidden = true;
  pathPreviewList.hidden = true;
});
verifyCloud.addEventListener('click', () => {
  const values = pathInputs();
  const selected = pathVersions(pathData?.path_config).find(version => version.version_id === pathVersion.value);
  const path = values.cloud_destination?.trim() || selected?.cloud_destination?.path || pathData?.cloud_destination?.path;
  if (!path) {
    message('control-path-feedback', '请先填写要核对的网盘目标。');
    return;
  }
  void pathOperation('verify_cloud', {path}, data => showPaths(data, pathVersion.value, values), '已读取网盘核对状态。');
});
pathForm.addEventListener('submit', event => {
  event.preventDefault();
  const proposal = Object.fromEntries([...new FormData(pathForm)].map(([key, value]) => [key, value.trim()])
    .filter(([, value]) => value));
  if (!Object.keys(proposal).length) {
    message('control-path-feedback', '请填写需要调整的路径。');
    return;
  }
  void pathOperation('preview', {proposal}, data => {
    pathPreview = {proposal, proposal_id:data.proposal_id};
    const labels = {observed:'已核对', missing:'目录尚未建立'};
    pathPreviewList.hidden = !pathRows(pathPreviewList, (data.paths || []).map(row => ({
      label: row.label, path: [row.path, row.kind === 'cloud' ? cloudState(row) : labels[row.state], Number.isFinite(row.free_bytes)
        ? '可用 ' + (row.free_bytes / 2 ** 30).toFixed(1) + ' GiB' : ''].filter(Boolean).join(' · '),
    })));
    pathSave.hidden = !data.proposal_id;
  }, '路径已核对，可以保存。');
});
pathVersion.addEventListener('change', showPathCandidate);
pathSave.addEventListener('click', () => {
  if (pathPreview) void pathOperation('save', pathPreview, data => {
    pathDraft = {};
    showPaths(data, data.saved_version_id);
  },
    '位置已保存，切换后供新任务使用。');
});
pathActivate.addEventListener('click', () => {
  void pathOperation('activate', {version_id:pathVersion.value}, data => showPaths(data, data.path_config.active_version_id),
    '已切换保存位置。');
});
pathRollback.addEventListener('click', () => {
  void pathOperation('rollback', {}, data => showPaths(data, data.path_config.active_version_id), '已恢复上一次保存位置。');
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    clearPoll();
    stopVerificationRead();
  } else {
    void readVerification();
    if (!view.action && (hasActiveRun() || Date.now() - view.receivedAt > 15000)) void refresh();
  }
});
window.addEventListener('focus', () => void readVerification());
window.addEventListener('pagehide', () => {
  clearPoll();
  verificationView.suspended = true;
  stopVerificationRead();
  const request = view.reader;
  view.reader = null;
  view.read = null;
  request?.abort();
  pathRequest += 1;
  pathReader?.abort();
  pathReader = null;
});
window.addEventListener('pageshow', event => {
  verificationView.suspended = false;
  if (!event.persisted) return;
  void readVerification();
  if (!view.action) void refresh();
  if (pathPanel.open) void readPaths();
});
if (location.hash === '#control-paths') pathPanel.open = true;
void readVerification();
void refresh();
