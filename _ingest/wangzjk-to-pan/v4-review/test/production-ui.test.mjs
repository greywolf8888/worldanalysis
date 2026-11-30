import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const script = readFileSync(new URL('../public/production.js', import.meta.url), 'utf8');
const flatten = node => [node, ...node.children.flatMap(flatten)];

function harness(api) {
  class Element {
    constructor(tag, text = '', className = '') {
      this.tag = tag;
      this.textContent = text ?? '';
      this.className = className;
      this.children = [];
      this.dataset = {};
      this.handlers = {};
      const classes = new Set();
      this.classList = {add: key => classes.add(key), remove: key => classes.delete(key), contains: key => classes.has(key)};
    }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    querySelectorAll() { return flatten(this).filter(node => node.open && node.dataset.batchFolders); }
    setAttribute() {}
    addEventListener(event, handler) { this.handlers[event] = handler; }
  }

  const nodes = new Map();
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, new Element('div'));
    return nodes.get(id);
  };
  const el = (tag, text, className) => new Element(tag, text, className);
  const button = (text, className) => el('button', text, className);
  const view = runInNewContext(`${script}\n({renderTransferRequest,localPanel,preconfirmPanel,projectState,textbook})`, {
    $: get, el, button, api, openDialog: id => { get(id).open = true; },
    location: {search: ''}, URLSearchParams, AbortController, setTimeout, clearTimeout,
    fmt: value => String(value), shortDate: () => '', showSize: bytes => `${bytes} 字节`,
  });
  return {get, el, view};
}

const delivered = (overrides = {}) => ({
  request_id: 'request', item_count: 2, state: 'projects_delivered', open_folder_available: true,
  desktop_actions: {project_folder_dispatch: 'notified'},
  batch_items: [
    {item_rank: 1, title: '资源甲', phase: 'resource_archived', resource_entry: true, download_complete: true,
      folders: {source: {path: 'G:/原件/甲', files: 2, bytes: 53, free_bytes: 1000}}},
    {item_rank: 2, title: '教材乙', phase: 'delivered', reader_href: 'obsidian://open?path=G%3A%2F教材',
      scope: 'core_missing', download_complete: true, folders: {source: {path: 'G:/原件/乙', files: 5, free_bytes: 1000},
        work: {path: 'G:/工作稿/乙'}, reader: {path: 'G:/教材/乙', companions: 3}}},
  ], ...overrides,
});

function texts(node) { return flatten(node).map(item => item.textContent); }

test('signed batch shows verified receipt, scope and reader actions without stale operation notices', () => {
  const {el, view} = harness();
  const container = el('div');
  view.renderTransferRequest(container, delivered());
  const labels = texts(container);
  assert.ok(labels.includes('原申请项目均已正式交付。'));
  assert.ok(labels.includes('实收原件 7 件'));
  assert.ok(labels.includes('已交付 · 核心待补'));
  for (const label of ['打开资源说明', '用 Obsidian 打开教材', '原件 · G:/原件/乙', '工作稿 · G:/工作稿/乙', '教材 · G:/教材/乙']) {
    assert.ok(labels.includes(label));
  }
  assert.doesNotMatch(labels.join(' '), /所在卷可用|已收到通知|沿已保存的顺序/);

  const existing = flatten(container).find(node => node.dataset.batchFolders === '2');
  existing.open = true;
  const changed = delivered();
  changed.batch_items[1].phase = 'reader_review';
  view.renderTransferRequest(container, changed);
  assert.ok(texts(container).includes('原批次已完成交付，部分文件待核实。'));
  assert.ok(texts(container).includes('交付文件待核实 · 核心待补'));
  assert.ok(!texts(container).includes('用 Obsidian 打开教材'));
  assert.ok(flatten(container).find(node => node.dataset.batchFolders === '2').open);
});

test('failed batch refresh retains last receipt and neither submits new work nor hides refresh', async () => {
  let attempts = 0;
  const calls = [];
  const {get, view} = harness(async (path, body) => {
    calls.push([path, body]);
    if (attempts++ === 1) throw new Error('offline');
    return delivered();
  });
  await view.preconfirmPanel('request');
  const body = get('preconfirm-body');
  const refresh = flatten(body).find(node => node.textContent === '刷新核对状态');
  await refresh.handlers.click();
  assert.ok(texts(body).includes('当前状态暂不可读，仍显示上次读回的记录。'));
  assert.ok(texts(body).includes('实收原件 7 件'));
  assert.equal(refresh.hidden, false);
  await refresh.handlers.click();
  assert.ok(flatten(body).find(node => node.textContent.includes('上次读回')).hidden);
  assert.deepEqual(calls, Array.from({length: 3}, () => ['/api/confirm?request_id=request', undefined]));
});

test('a saved or notified application shows that checking is pending', () => {
  const {el, view} = harness();
  const container = el('div');
  for (const state of ['await_dsh_scope', 'notification_accepted']) {
    view.renderTransferRequest(container, {state, item_count: 1, active_item_rank: 1,
      batch_items: [{item_rank: 1, title: '资源甲', phase: 'checking'}]});
    assert.ok(texts(container).includes('待核对'));
    assert.doesNotMatch(texts(container).join(' '), /核对中|当前第/);
  }
});

test('one unavailable progress projection leaves current and local results visible', async () => {
  const {get, view} = harness(async path => {
    if (path === '/api/local-status') return {sync_state: 'live', current_production: {title: '项目甲', analysis_state: 'awaiting_acceptance'}, counts: {own_textbook_entries: 1}};
    if (path === '/api/local-projects?page=1') return {sync_state: 'live', count: 1, items: [{title: '项目乙', receipt_status: '已验收（配套待补）', course_completion: {originals: 'support_missing'}}]};
    if (path === '/api/cleanup-readiness') return {sync_state: 'live', historic_exact_recycled: 3};
    throw new Error('offline');
  });
  await view.localPanel();
  const labels = texts(get('local-body'));
  assert.ok(labels.includes('部分记录暂不可核实。'));
  assert.ok(labels.includes('项目甲'));
  assert.ok(labels.includes('项目乙'));
  assert.ok(labels.includes('网盘历史回收'));
  assert.equal(labels.filter(label => label === '配套待补').length, 1);
});
