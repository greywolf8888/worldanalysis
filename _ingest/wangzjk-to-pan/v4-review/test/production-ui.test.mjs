import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const script = readFileSync(new URL('../public/production.js', import.meta.url), 'utf8');
const priorityScript = readFileSync(new URL('../public/priority.js', import.meta.url), 'utf8');
const appScript = readFileSync(new URL('../public/app.js', import.meta.url), 'utf8');
const flatten = node => [node, ...node.children.flatMap(flatten)];

function harness(api, extra = {}) {
  class Element {
    constructor(tag, text = '', className = '') {
      this.tag = tag;
      this.textContent = text ?? '';
      this.className = className;
      this.children = [];
      this.dataset = {};
      this.handlers = {};
      this.isConnected = true;
      const classes = new Set();
      this.classList = {add: key => classes.add(key), remove: key => classes.delete(key), contains: key => classes.has(key)};
    }
    append(...children) { children.forEach(child => { child.parent = this; }); this.children.push(...children); }
    prepend(...children) { children.forEach(child => { child.parent = this; }); this.children.unshift(...children); }
    replaceChildren(...children) { children.forEach(child => { child.parent = this; }); this.children = children; }
    remove() {}
    focus() { for (let node = this; node; node = node.parent) node.handlers.focusin?.({target:this}); }
    querySelectorAll(selector) {
      if (selector === '[id^="textbook-section-"]') return flatten(this).filter(node => node.id?.startsWith('textbook-section-'));
      const name = selector.includes('review-stage') ? 'reviewStage' : 'batchFolders';
      return flatten(this).filter(node => node.open && node.dataset[name]);
    }
    setAttribute(name, value) { this[name] = value; }
    removeAttribute(name) { delete this[name]; }
    addEventListener(event, handler) { this.handlers[event] = handler; }
  }

  const nodes = new Map();
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, new Element('div'));
    return nodes.get(id);
  };
  const el = (tag, text, className) => new Element(tag, text, className);
  const button = (text, className) => el('button', text, className);
  const document = Object.assign(new EventTarget(), {hidden: false, getElementById: id => flatten(get('workspace-body')).find(node => node.id === id) || null});
  const view = runInNewContext(`${script}\n${priorityScript}\n({renderTransferRequest,renderAcquisitionGroup,localPanel,cleanupPanel,acquisitionGroupPanel,preconfirmPanel,projectState,textbook,textbookPanel,webTextbookPanel,projectPageAvailable,drawWebBook,watchProductionVersion})`, {
    $: get, el, button, api, openDialog: id => { get(id).open = true; },
    location: {pathname: '/', search: '', origin:'http://127.0.0.1:8772'}, history: {replaceState(){}}, URL, URLSearchParams, AbortController, setTimeout, clearTimeout, document, window: {addEventListener(){},scrollTo(){},scrollY:0},
    fmt: value => String(value), shortDate: () => '', showSize: bytes => `${bytes} 字节`,
    ...extra,
  });
  return {get, el, view, document};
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

async function readingSession({previous, resume=false, companion=false} = {}) {
  const events = new Map(), storage = new Map();
  const key = 'wa-v4-textbook-position', book = 'a'.repeat(64), edition = 'b'.repeat(64);
  if (previous) storage.set(key, JSON.stringify({book,edition,title:'教材',section:previous}));
  let observer;
  class IntersectionObserver {
    constructor(callback) { this.callback = callback; this.pending = []; observer = this; }
    observe() {}
    takeRecords() { return this.pending.splice(0); }
    disconnect() { this.pending.length = 0; }
  }
  const {get,view} = harness(async () => ({title:'教材',edition_sha256:edition,blocks:[
    {kind:'heading',level:1,parts:[{kind:'text',text:'第一节'}]},
    {kind:'heading',level:2,parts:[{kind:'text',text:'第二节'}]},
    {kind:'heading',level:2,parts:[{kind:'text',text:'第三节'}]},
  ]}), {IntersectionObserver,window:{innerHeight:900,addEventListener:(name,fn)=>events.set(name,fn)},
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)}});
  const params = new URLSearchParams({book});
  if (resume) params.set('resume','1');
  if (companion) { params.set('companion','c'.repeat(64)); params.set('edition',edition); }
  await view.webTextbookPanel(params);
  const headings = get('workspace-body').querySelectorAll('[id^="textbook-section-"]');
  const article = flatten(get('workspace-body')).find(node => node.tag === 'article');
  return {headings,observer,leave:()=>events.get('pagehide')?.(),saved:()=>JSON.parse(storage.get(key)||'null'),
    input:type=>events.get(type)?.(),imageLoaded:()=>article.handlers.load?.({target:{tagName:'IMG'}}),
    read(index) { events.get('wheel')?.(); observer.callback([{target:headings[index],isIntersecting:true}]); }};
}

for (const resume of [false,true]) test(`reading farther after ${resume?'resuming':'choosing an early chapter'} saves the later chapter`, async () => {
  const session = await readingSession(resume?{resume:true,previous:'textbook-section-1'}:{});
  if (!resume) session.headings[0].focus();
  session.read(2);
  session.leave();
  assert.equal(session.saved().section,'textbook-section-2');
});

test('choosing an earlier chapter discards old queued observations and tracks subsequent reading', async () => {
  const session = await readingSession();
  session.observer.callback([{target:session.headings[2],isIntersecting:true}]);
  session.observer.pending.push({target:session.headings[2],isIntersecting:true});
  session.headings[0].focus();
  session.read(1);
  session.leave();
  assert.equal(session.saved().section,'textbook-section-1');
});

test('leaving immediately after reaching a later chapter saves pending observations', async () => {
  const session = await readingSession();
  session.observer.pending.push({target:session.headings[2],isIntersecting:true});
  session.leave();
  assert.equal(session.saved().section,'textbook-section-2');
});

test('reading a companion preserves the main textbook position', async () => {
  const session = await readingSession({previous:'textbook-section-1',companion:true});
  session.leave();
  assert.equal(session.saved().section,'textbook-section-1');
});

test('placeholder layout before any reader input does not advance the restored chapter', async () => {
  const session = await readingSession({resume:true,previous:'textbook-section-1'});
  session.observer.callback([{target:session.headings[2],isIntersecting:true}]);
  session.leave();
  assert.equal(session.saved().section,'textbook-section-1');
});

for (const type of ['wheel','touchstart','pointerdown','keydown']) test(`late images retain the restored chapter until ${type} gives the reader control`, async () => {
  const session = await readingSession({resume:true,previous:'textbook-section-1'});
  let top = 100;
  session.headings[1].getBoundingClientRect = () => ({top,bottom:top+40});
  session.headings[1].scrollIntoView = () => { top = 0; };
  session.imageLoaded();
  assert.equal(top,100,'an already visible chapter should stay in place');
  top = 1200;
  session.imageLoaded();
  assert.equal(top,0,'a delayed image must not leave the restored chapter outside the viewport');
  session.input(type);
  top = -100;
  session.imageLoaded();
  assert.equal(top,-100,'image loading must not fight the reader after input');
});

test('folded source appendices preserve content, initial disclosure state and main reading anchors', () => {
  const {view,el}=harness();
  const text=value=>[{kind:'text',text:value}];
  const box=el('div');
  const lecture=view.drawWebBook(box,{edition_sha256:'b'.repeat(64),blocks:[
    {kind:'heading',level:1,parts:text('正文')},
    {kind:'paragraph',parts:text('学习步骤')},
    {kind:'callout',title:text('原课与配套资料'),collapsed:true,source_block_count:6,blocks:[
      {kind:'heading',level:3,parts:text('原片')},
      {kind:'list',ordered:false,items:[[{kind:'desktop_only',text:'[25]--讲解.mp4'}]]},
      {kind:'code_block',text:'> 字面示例'},
    ]},
    {kind:'heading',level:2,parts:text('后续正文')},
    {kind:'callout',title:text('使用提示'),collapsed:false,blocks:[{kind:'paragraph',parts:text('条件仍可读')}]},
  ]},'a'.repeat(64));
  const all=flatten(lecture),details=all.filter(n=>n.tag==='details');
  assert.equal(details.length,2);
  assert.equal(details[0].open,false);
  assert.equal(details[1].open,true);
  assert.equal(details[0].children[0].tag,'summary');
  assert.ok(texts(details[0]).includes('[25]--讲解.mp4（在 Obsidian 使用）'));
  assert.ok(texts(details[0]).includes('> 字面示例'));
  assert.deepEqual(all.filter(n=>n.id).map(n=>n.id),['textbook-section-0','textbook-section-8']);
  assert.equal(all.find(n=>n.tag==='nav').children.length,2);
});

test('playbook comparison labels follow source identity when chronology reverses the pair', () => {
  const {el} = harness();
  const comparisons = [];
  const render = runInNewContext(appScript.slice(appScript.indexOf('function playbookGroup('),
    appScript.indexOf('async function playbooksPanel(')) + '\nplaybookGroup', {
    el, playbookProfile: source => el('li', source.title), playbookRoute: source => el('button', source.title),
    decisionDifference: (pair, left, right) => {
      comparisons.push([left, right]);
      return el('p', `${left}目录独列 ${pair.comparison.focus_only.count}；${right}目录独列 ${pair.comparison.peer_only.count}`);
    },
  });
  const result = render({theme:'共同方法', entries:[
    {article_key:'earlier', title:'早发布的独立课程', author:'讲师乙'},
    {article_key:'later', title:'晚发布的独立课程', author:'讲师甲'},
  ], comparisons:[{left:'later', right:'earlier', comparison:{focus_only:{count:11},peer_only:{count:15}}}]});
  assert.deepEqual(comparisons, [['讲师甲','讲师乙']]);
  assert.ok(texts(result).includes('讲师甲目录独列 11；讲师乙目录独列 15'));
  assert.doesNotMatch(texts(result).join(' '), /前列项目|后列项目/);
});

function startup({panel='textbooks', production=true, priority=true, recoverScripts=false, fetch} = {}) {
  const {get, el} = harness();
  const reads = [];
  const events = new Map();
  const loadView = title => () => { get('workspace-title').textContent = title; };
  const loaded = {
    textbookPanel:loadView('同版教材'), localPanel:loadView('进行中'), cleanupPanel:loadView('资料与空间'), preconfirmPanel() {},
  };
  const context = {
    location:{search:'?panel='+panel, reload() { reads.push('reload'); }}, URLSearchParams, setTimeout, clearTimeout, fetch,
    catalogFacets:{displayId:row=>row.display_id||row.article_key||row.id,statusText:row=>row.transfer_state||''},
    window:{addEventListener() {}, worldanalysisSelection:{subscribe() {}}},
    document:{getElementById:get, createElement:el, querySelectorAll:()=>[], addEventListener:(name,fn)=>events.set(name,fn),
      head:{append(script) {
        reads.push(script.src);
        queueMicrotask(() => {
          if (!recoverScripts) { script.onerror(); return; }
          if (script.src === '/production.js') Object.assign(context, loaded);
          if (script.src === '/priority.js') context.window.worldanalysisAnalysisPriority = {open() {}};
          script.onload();
        });
      }}},
  };
  if (production) Object.assign(context, loaded);
  if (priority) context.window.worldanalysisAnalysisPriority = {open() {}};
  const catalog = runInNewContext(appScript+`\n({loadCatalogProgress,
    current(result, token) { page = result; querySequence = token; }
  })`, context);
  return {get, reads, catalog, start:events.get('DOMContentLoaded')};
}

test('a loaded page starts directly and missing scripts retry only once in order', async () => {
  const direct = startup();
  await direct.start();
  assert.equal(direct.get('workspace-title').textContent, '同版教材');
  assert.deepEqual(direct.reads, []);

  const recovered = startup({production:false, priority:false, recoverScripts:true});
  await recovered.start();
  assert.deepEqual(recovered.reads, ['/production.js','/priority.js']);
  assert.equal(recovered.get('workspace-title').textContent, '同版教材');
});

test('a failed retry shows an actionable reload in each production view', async () => {
  for (const [panel,title] of [['textbooks','我的教材'],['progress','进行中'],['cleanup','资料与空间']]) {
    const page = startup({panel, production:false});
    await page.start();
    assert.deepEqual(page.reads, ['/production.js']);
    assert.equal(page.get('workspace-view').hidden, false);
    const [status, reload] = page.get('workspace-body').children;
    assert.equal(status.textContent, title+'暂时无法加载。请重新加载页面。');
    assert.equal(reload.textContent, '重新加载页面');
    reload.handlers.click();
    assert.deepEqual(page.reads, ['/production.js','reload']);
  }
});

test('deferred progress enriches the exact current card without changing its checked input', async () => {
  let answer;
  const requests=[];
  const {get,catalog}=startup({fetch:async path=>{requests.push(path);const response=answer;return {ok:true,json:async()=>response};}});
  const row={id:'rv_original',display_id:'card_original',article_key:'source_original'};
  const page={snapshot_id:'current',items:[row]};
  const state={textContent:''},checkbox={checked:true};
  const tail={childElementCount:2,isConnected:true,querySelector:selector=>selector==='.card-state'?state:null};
  const article={dataset:{version:'card_original'},querySelector:selector=>selector==='.card-tail'?tail:null,checkbox};
  get('cards').append(article);
  catalog.current(page,1);
  const params=new URLSearchParams({q:'实收资料',progress:'defer'});
  const controller=new AbortController();
  answer={snapshot_id:'old',items:[{...row,transfer_state:'过期'}]};
  await catalog.loadCatalogProgress(params,page,1,controller);
  answer={snapshot_id:'current',items:[{...row,article_key:'source_other',transfer_state:'同名错误'}]};
  await catalog.loadCatalogProgress(params,page,1,controller);
  answer={snapshot_id:'current',draft_revision:1,items:[{...row,transfer_state:'旧选择'}]};
  await catalog.loadCatalogProgress(new URLSearchParams({...Object.fromEntries(params),selected:'1'}),page,1,controller);
  assert.equal(state.textContent,'');
  answer={snapshot_id:'current',items:[{...row,transfer_state:'曾转存',analysis_state:'awaiting_acceptance'}]};
  await catalog.loadCatalogProgress(params,page,1,controller);
  assert.equal(state.textContent,'曾转存');
  assert.equal(row.analysis_state,'awaiting_acceptance');
  assert.equal(get('cards').children[0],article);
  assert.equal(article.checkbox,checkbox);
  assert.equal(checkbox.checked,true);
  let releaseOld;
  answer=new Promise(resolve=>{releaseOld=resolve;});
  const stale=catalog.loadCatalogProgress(params,page,1,controller);
  const nextRow={...row};
  const nextPage={...page,items:[nextRow]},nextState={textContent:''},nextCheckbox={checked:false};
  const nextTail={...tail,querySelector:selector=>selector==='.card-state'?nextState:null};
  const nextArticle={...article,querySelector:selector=>selector==='.card-tail'?nextTail:null,checkbox:nextCheckbox};
  get('cards').replaceChildren(nextArticle);
  catalog.current(nextPage,2);
  answer={snapshot_id:'current',items:[{...nextRow,transfer_state:'新页进度'}]};
  await catalog.loadCatalogProgress(new URLSearchParams({q:'新搜索'}),nextPage,2,controller);
  releaseOld({snapshot_id:'current',items:[{...row,transfer_state:'旧页面进度'}]});
  await stale;
  assert.equal(nextState.textContent,'新页进度');
  assert.equal(state.textContent,'曾转存');
  assert.equal(get('cards').children[0],nextArticle);
  assert.equal(nextArticle.checkbox,nextCheckbox);
  assert.equal(nextCheckbox.checked,false);
  assert.equal(requests.length,6);
  assert.ok(requests.every(path=>new URL(path,'http://local.test').searchParams.get('progress')==='only'));
});

function followProgressTimers() {
  let nextId = 0;
  const pending = new Map();
  return {pending, setTimeout(run, delay) {const id = ++nextId; pending.set(id, {run, delay}); return id;},
    clearTimeout(id) {pending.delete(id);},
    async advance(delay) {
      assert.equal(pending.size, 1);
      const [id, next] = [...pending][0];
      assert.equal(next.delay, delay);
      pending.delete(id);
      await next.run();
    }};
}

test('signed batch shows verified receipt, scope and reader actions without stale operation notices', () => {
  const {el, view} = harness();
  const container = el('div');
  view.renderTransferRequest(container, delivered());
  const labels = texts(container);
  assert.ok(labels.includes('本轮已处理 2 项。'));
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
  assert.ok(texts(container).includes('原批次已有交付记录，部分文件待核实。'));
  assert.ok(texts(container).includes('交付文件待核实 · 核心待补'));
  assert.ok(!texts(container).includes('用 Obsidian 打开教材'));
  assert.ok(flatten(container).find(node => node.dataset.batchFolders === '2').open);
});

test('pending originals show an independently verified explanation without textbook or delivery credit', async () => {
  const calls = [];
  const {el, view} = harness(async (path, body) => calls.push({path, body: {...body}}));
  const open = {request_id: 'same-request', item_rank: 1};
  const registration = '2026-12-02T02:40:56+08:00';
  const claim = '2026-12-02T02:26:09+08:00';
  const local = {title: '同名项目', analysis_state: 'awaiting_originals', resource_open: open,
    claimed_at: claim, phase_updated_at: registration};
  const row = view.projectState(local);
  assert.ok(texts(row).includes('如取得同版原件，可补充到此项目。'));
  assert.ok(texts(row).some(label => label.startsWith('领取 ')));
  assert.ok(!texts(row).includes('用 Obsidian 打开教材'));
  await flatten(row).find(node => node.textContent === '打开资源说明').handlers.click();
  assert.deepEqual(calls, [{path: '/api/confirm/open-folder', body: {...open, area: 'resource'}}]);
  assert.ok(!texts(view.projectState({...local, resource_open: undefined})).includes('打开资源说明'));

  const container = el('div');
  const result = delivered({request_id: 'same-request', item_count: 1, batch_items: [{
    item_rank: 1, title: '同名项目', phase: 'awaiting_originals', resource_entry: true, download_complete: true,
    claimed_at: claim, phase_updated_at: registration, folders: {source: {path: 'G:/原件', files: 2}},
  }]});
  view.renderTransferRequest(container, result);
  assert.ok(texts(container).includes('待原件'));
  assert.ok(texts(container).includes('打开资源说明'));
  assert.ok(!texts(container).some(label => label?.startsWith('本轮已处理')));
  assert.ok(!texts(container).includes('用 Obsidian 打开教材'));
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
    throw new Error('offline');
  }, followProgressTimers());
  await view.localPanel();
  const labels = texts(get('workspace-body'));
  assert.ok(labels.includes('部分记录暂不可核实。'));
  assert.ok(labels.includes('项目甲'));
  assert.ok(labels.includes('项目乙'));
  assert.ok(labels.includes('维护详情'));
  assert.equal(labels.filter(label => label === '配套待补').length, 1);
});

test('cloud cleanup counts only new candidates and distinguishes unknown from zero', async () => {
  async function readSpace(sync_state, assessment = {}) {
    const {get, view} = harness(async path => path === '/api/cleanup-readiness' ? {
      sync_state, new_delete_candidates: 0, ...assessment, object_groups: {cloud_roots: [
        {title:'待核网盘甲', state:'needs_evidence'}, {title:'待核网盘乙', state:'needs_evidence'},
      ]},
    } : {sync_state:'live'});
    await view.cleanupPanel();
    const workspace = get('workspace-body');
    const row = flatten(workspace).find(node => node.children[0]?.tag === 'dt'
      && node.children[0].textContent === '新增可清理候选');
    return {count:row?.children[1].textContent, checking:texts(workspace).filter(label=>label.endsWith(' · 需先核对'))};
  }
  const checking = ['待核网盘甲 · 需先核对','待核网盘乙 · 需先核对'];
  // A synchronized local index does not prove that cloud qualification ran.
  assert.deepEqual(await readSpace('live'), {count:'待核实',checking});
  assert.deepEqual(await readSpace('live', {candidate_evaluation_complete:false}), {count:'待核实',checking});
  assert.deepEqual(await readSpace('live', {candidate_evaluation_complete:'true'}), {count:'待核实',checking});
  assert.deepEqual(await readSpace('live', {candidate_evaluation_complete:true}), {count:'0',checking});
  assert.deepEqual(await readSpace('live', {candidate_evaluation_complete:true,new_delete_candidates:2}), {count:'2',checking});
  assert.deepEqual(await readSpace('partial', {candidate_evaluation_complete:true}), {count:'待核实',checking});
  assert.deepEqual(await readSpace('live', {candidate_evaluation_complete:true,new_delete_candidates:-1}), {count:'待核实',checking});
  assert.deepEqual(await readSpace('live', {candidate_evaluation_complete:true,new_delete_candidates:'0'}), {count:'待核实',checking});
});

test('the current project shows archive pending only after the edition-bound review and keeps its reader closed', async () => {
  const timers = followProgressTimers();
  let reviewStage;
  const {get, view} = harness(async path => {
    if (path === '/api/local-status') return {sync_state:'live', current_production:{
      title:'同版项目', analysis_state:'awaiting_acceptance', phase:'archive_pending', review_stage:reviewStage,
      receipt_status:'处理中', acceptance_state:'scope_accepted',
      course_completion:{received_analysis:'awaiting_acceptance'}, web_book_id:'3'.repeat(64),
      obsidian_href:'obsidian://open?path=G%3A%2F旧版',
    }};
    if (path === '/api/local-projects?page=1') return {sync_state:'live', count:0, items:[]};
    return {sync_state:'live', items:[]};
  }, timers);
  await view.localPanel();
  const panel = get('workspace-body');
  assert.ok(texts(panel).includes('待验收'));
  assert.ok(!texts(panel).includes('待归档'));
  reviewStage = 'archive_pending';
  await timers.advance(3500);
  const labels = texts(panel);
  assert.ok(labels.includes('待归档'));
  for (const value of ['待验收','已交付','在网页阅读','在 Obsidian 打开教材']) assert.ok(!labels.includes(value));
});

test('visible progress recovers active summaries without resetting the local list and stops on terminal or navigation', async () => {
  const timers = followProgressTimers();
  const groupId = 'acquisition-group-' + 'a'.repeat(40);
  const reads = [];
  let phase = 'active';
  const {get, view, document} = harness(async (path, body, {signal}) => {
    reads.push([path, body, signal]);
    if (path === '/api/local-projects?page=1') return {sync_state: 'live', count: 1, items: [{title: '目录条目'}]};
    if (phase === 'offline') throw new Error('offline');
    const finished = phase === 'finished';
    if (path === '/api/local-status') return {sync_state: 'live', current_production: finished ? null : {
      title:'当前课程', analysis_state:'in_progress', web_book_id:'2'.repeat(64), obsidian_href:'obsidian://open?path=G%3A%2F教材',
    }};
    const group = {group_id:groupId,
      state:finished?'projects_received':'downloads_pending', processing_round_status:finished?'finished':'in_progress',
      items:[{title:'本组课程', state:finished?'received':'transferred', processing_round_status:finished?'finished':'waiting_transport',
        outcome_type:finished?'resource_note':null}]};
    if (path === '/api/acquisition-groups') return {sync_state:'live', items:[group]};
    if (path === '/api/confirm?group_id='+groupId) return group;
    return {sync_state:'live'};
  }, timers);
  await view.localPanel();
  const container = get('workspace-body');
  const directory = flatten(container).find(node => node.textContent === '目录条目');
  const maintenance = flatten(container).find(node => node.className.includes('maintenance-details'));
  assert.ok(texts(container).includes('本组课程'));
  assert.ok(texts(container).includes('在网页阅读'));
  document.hidden = true;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(timers.pending.size, 0);
  document.hidden = false;
  document.dispatchEvent(new Event('visibilitychange'));
  phase = 'offline';
  await timers.advance(0);
  assert.ok(texts(container).some(label => label.startsWith('上次核对时间 ')));
  assert.ok(texts(container).includes('本组课程'));
  assert.ok(!texts(container).includes('在网页阅读'));
  phase = 'finished';
  await timers.advance(3500);
  assert.ok(texts(container).includes('本轮已处理 1 项'));
  assert.ok(!texts(container).some(label => label.startsWith('上次核对时间 ')));
  assert.ok(flatten(container).includes(directory));
  assert.ok(flatten(container).includes(maintenance));
  assert.equal(reads.filter(([path]) => path === '/api/local-projects?page=1').length, 1);
  assert.equal(reads.filter(([path]) => path === '/api/acquisition-groups').length, 1);
  assert.equal(reads.filter(([path]) => path === '/api/confirm?group_id='+groupId).length, 2);
  assert.equal(timers.pending.size, 0);

  phase = 'active';
  await view.localPanel();
  const activeSignal = reads.at(-1)[2];
  assert.equal(timers.pending.size, 1);
  await view.cleanupPanel();
  assert.equal(activeSignal.aborted, true);
  assert.equal(timers.pending.size, 0);
  assert.ok(reads.every(([,body]) => body === undefined));
});

test('original strict request polls known delivery waiting, recovers failed reads and stops once delivered', async () => {
  const timers = followProgressTimers();
  const calls = [];
  const waiting = delivered({state:'execution_response_received', order_mode:'strict', active_item_rank:2,
    download:{state:'verified', verified_files:2}, batch_items:[{item_rank:2,title:'教材乙',phase:'analysis'}]});
  const replies = [waiting, new Error('offline'), delivered()];
  const {get, view} = harness(async (path, body) => {
    calls.push([path, body]);
    const reply = replies.shift();
    if (reply instanceof Error) throw reply;
    return reply;
  }, timers);
  await view.preconfirmPanel('request');
  const body = get('preconfirm-body');
  assert.ok(texts(body).includes('等待本项正式交付。'));
  await timers.advance(3500);
  assert.ok(texts(body).includes('当前状态暂不可读，仍显示上次读回的记录。'));
  await timers.advance(3500);
  assert.ok(texts(body).includes('已交付 · 核心待补'));
  assert.equal(timers.pending.size, 0);
  assert.deepEqual(calls, Array.from({length:3}, () => ['/api/confirm?request_id=request', undefined]));
});

test('the original group follows only while open and stops on the reported round outcome', async () => {
  const timers = followProgressTimers();
  const groupId = 'acquisition-group-' + 'a'.repeat(40);
  const calls = [];
  let finished = false;
  const {get, view} = harness(async (path, body, {signal}) => {
    calls.push([path,body,signal]);
    return {group_id:groupId, state: finished ? 'projects_received' : 'downloads_pending',
      processing_round_status: finished ? 'finished' : 'in_progress', items:[{title:'同一原项目',
        state:finished?'received':'transferred', processing_round_status:finished?'finished':'waiting_transport',
        outcome_type:finished?'resource_note':null}]};
  }, timers);
  await view.acquisitionGroupPanel(groupId);
  finished = true;
  await timers.advance(3500);
  const body = get('preconfirm-body');
  assert.ok(texts(body).includes('资料说明'));
  assert.equal(timers.pending.size, 0);
  finished = false;
  await view.acquisitionGroupPanel(groupId);
  assert.equal(timers.pending.size, 1);
  get('preconfirmation').open = false;
  get('preconfirmation').handlers.close();
  assert.equal(timers.pending.size, 0);
  assert.equal(calls.at(-1)[2].aborted,true);
  assert.deepEqual(calls.map(call=>call.slice(0,2)),Array.from({length:3},()=>['/api/confirm?group_id='+groupId,undefined]));
});

test('review progress keeps the last result read-only across failure and rejects an older response', async () => {
  const report = (time, state, result) => ({sync_state: 'live', updated_at: time, scope: '冻结稿', stages: [
    {id: 'regression', label: '成稿复查', state, method: 'executed', result, owner: '开发',
      observed_at: time, next: '交独立验收'}
  ]});
  const initial = '2026-04-05T13:09:17+08:00', current = '2026-04-05T13:09:23+08:00';
  const responses = [
    {sync_state: 'unavailable'}, report(initial, 'running', '初稿正在复查'), null,
    report('2026-04-05T13:09:10+08:00', 'failed', '过期结果'), report(current, 'done', '本版复查完成'),
  ];
  let queued;
  const calls = [];
  const {get, view} = harness(async (path, body) => {
    calls.push([path, body]);
    if (path === '/api/local-status?view=run') {
      const response = responses.shift();
      if (!response) throw new Error('offline');
      return response;
    }
    return {sync_state: 'live', count: 0, items: []};
  }, {setTimeout(run, delay) { assert.equal(delay, 3500); queued = run; return 1; }, clearTimeout() { queued = null; }});
  await view.localPanel();
  const container = get('workspace-body');
  const labels = () => texts(container);
  const stage = () => flatten(container).find(node => node.dataset.reviewStage === 'regression');
  const maintenance = flatten(container).find(node => node.className.includes('maintenance-details'));
  assert.ok(calls.every(([path])=>path!=='/api/local-status?view=run'));
  maintenance.open = true;
  maintenance.handlers.toggle();
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(labels().includes('本次进度待核实。'));
  assert.equal(stage(), undefined);
  await queued();
  assert.ok(labels().includes('初稿正在复查'));
  stage().open = true;
  await queued();
  assert.ok(labels().some(label => label?.includes('仅供查看') && label.includes('13:09:17')));
  assert.ok(labels().includes('初稿正在复查'));
  assert.equal(stage().open, true);
  await queued();
  assert.ok(!labels().includes('过期结果'));
  await queued();
  assert.ok(labels().includes('本版复查完成'));
  assert.ok(labels().includes('已完成'));
  assert.ok(labels().every(label => !label?.includes('仅供查看')));
  assert.equal(stage().open, true);
  maintenance.open = false;
  maintenance.handlers.toggle();
  const count=calls.length;
  await queued();
  assert.equal(calls.length,count);
  assert.ok(calls.every(([, body]) => body === undefined));
});

const transferDestination = {cloud_parent:'/apps/confirmed',local_root:'G:/收件',proof:'0'.repeat(64)};
const analysisSetup = {engine:'codex',model:'gpt-6.2-sol',reasoning_effort:'ultra',proof:'a'.repeat(64)};
const setupLabel = '指定 Codex · Sol 6.2 · Ultra';
const analysisBatchStatus = {
  draft_revision:36,snapshot_id:'b'.repeat(64),maximum_group_items:2,destination:transferDestination,analysis_setup:analysisSetup,
  platform_hold_present:true,
  ordered_items:[{title:'已有项目'},{title:'余项甲'},{title:'余项乙'},{title:'余项丙'}],
  group_window:{proof:'c'.repeat(64)},
  analysis_batch:{proof:'d'.repeat(64),maximum_items:6,item_count:3,can_submit:true,
    ordered_items:[{title:'余项甲'},{title:'余项乙'},{title:'余项丙'}]},
};

test('batch analysis confirms the full preview once and keeps current-group progress distinct', async () => {
  const calls=[];
  const groupId='acquisition-group-'+'a'.repeat(40);
  const lastGroup='acquisition-group-'+'e'.repeat(40);
  const timers=followProgressTimers();
  let groupReads=0;
  const report={group_id:groupId,analysis_batch_id:groupId,planned_count:3,state:'projects_received',
    analysis_batch_state:'in_progress',analysis_batch_group_id:groupId,prepared_count:2,
    processing_round_status:'finished',next_group_eligible:true,items:[{title:'余项甲'},{title:'余项乙'}]};
  const {get,view}=harness(async (path,body)=>{
    calls.push([path,body]);
    if(path==='/api/preconfirmation?view=analysis')return analysisBatchStatus;
    if(path==='/api/confirm')return report;
    if(path==='/api/confirm?group_id='+groupId)return groupReads++===0?report:
      {...report,analysis_batch_state:'finished',analysis_batch_group_id:lastGroup,prepared_count:3};
    throw new Error('Unexpected request');
  },timers);
  await view.preconfirmPanel(undefined,{analysisBatch:true});
  const area=get('preconfirm-body');
  assert.deepEqual(calls,[['/api/preconfirmation?view=analysis',undefined]]);
  assert.ok(texts(area).includes('3 项，分 2 组按顺序处理。'));
  assert.ok(texts(area).includes('网盘已暂停。可以先保存安排，恢复后继续办理。'));
  assert.ok(texts(area).includes(setupLabel));
  assert.deepEqual(texts(area).filter(label=>label.startsWith('余项')),['余项甲','余项乙','余项丙']);
  assert.ok(!texts(area).includes('已有项目'));
  const action=flatten(area).find(node=>node.textContent==='确认安排 3 项');
  await Promise.all([action.handlers.click(),action.handlers.click()]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[
    ['/api/preconfirmation?view=analysis',null],['/api/confirm',{analysis_batch:true,expected_batch:'d'.repeat(64),grouped:true,
      order_mode:'strict',transport_first:true,revision:36,snapshot_id:'b'.repeat(64),expected_destination:transferDestination.proof,
      expected_analysis:analysisSetup.proof,expected_group:'c'.repeat(64)}],['/api/confirm?group_id='+groupId,null],
  ]);
  assert.ok(texts(area).includes('本次计划')&&texts(area).includes('本组项目'));
  assert.ok(!texts(area).includes('下一组可继续，从转存清单查看'));
  assert.ok(texts(area).includes('本次安排仍在处理中。'));
  await timers.advance(3500);
  assert.ok(texts(area).includes('本次安排已处理。'));
  assert.ok(flatten(area).some(node=>node.textContent==='查看最新一组'&&node.href==='/?group='+lastGroup));
  assert.equal(timers.pending.size,0);
});

test('an unknown batch write recovers only the same frozen batch and does not submit again', async () => {
  const calls=[];
  const original='acquisition-group-'+'a'.repeat(40),other='acquisition-group-'+'b'.repeat(40);
  const originalPreview=analysisBatchStatus.analysis_batch;
  const previews=[{...originalPreview},{...originalPreview,proof:'e'.repeat(64),existing_group_id:other},
    {...originalPreview,existing_group_id:original}];
  const {get,view}=harness(async (path,body)=>{
    calls.push([path,body]);
    if(path==='/api/preconfirmation?view=analysis')return {...analysisBatchStatus,analysis_batch:previews.shift()};
    if(path==='/api/confirm?group_id='+original)return {group_id:original,state:'projects_delivered',items:[]};
    throw new Error('Response lost');
  });
  await view.preconfirmPanel(undefined,{analysisBatch:true});
  const area=get('preconfirm-body');
  const action=flatten(area).find(node=>node.textContent==='确认安排 3 项');
  await action.handlers.click();
  assert.equal(action.disabled,true);
  const recover=flatten(area).find(node=>node.textContent==='核对安排结果');
  await recover.handlers.click();
  assert.ok(texts(area).includes('尚未查到本次安排，请继续核对原结果。'));
  await action.handlers.click();
  await recover.handlers.click();
  assert.deepEqual(calls.map(([path])=>path),['/api/preconfirmation?view=analysis','/api/confirm',
    '/api/preconfirmation?view=analysis','/api/preconfirmation?view=analysis','/api/confirm?group_id='+original]);
});

test('one grouped confirmation uses the existing draft and follows the group by a read-only link', async () => {
  const groupId = 'acquisition-group-' + 'a'.repeat(40);
  const report = {group_id:groupId,state:'projects_received',item_count:2,transferred_count:2,received_count:2,delivered_count:0,
    items:[{title:'项目甲',state:'received',request_id:'transfer-'+'b'.repeat(40)},
      {title:'项目乙',state:'received',request_id:'transfer-'+'c'.repeat(40)}]};
  const input = {revision:42,snapshot_id:'d'.repeat(64),order_mode:'strict',transport_first:true,
    expected_destination:transferDestination.proof,grouped:true,expected_analysis:analysisSetup.proof};
  const calls = [];
  const timers = {setTimeout() { return 1; }, clearTimeout() {}};
  const {get,view} = harness(async (path,body) => {
    calls.push([path,body]);
    if (path === '/api/preconfirmation') return {draft_revision:42,snapshot_id:input.snapshot_id,
      request_available:true,maximum_request_items:4,maximum_group_items:2,destination:transferDestination,analysis_setup:analysisSetup,
      ordered_items:[{title:'项目甲'},{title:'项目乙'},{title:'项目丙'}]};
    if (path === '/api/confirm' || path === '/api/confirm?group_id=' + groupId) return report;
    throw new Error('unexpected request');
  }, timers);
  await view.preconfirmPanel();
  const area = get('preconfirm-body');
  assert.ok(texts(area).includes('本组办理清单前 2 项。其他资料留在清单。'));
  assert.ok(texts(area).includes(setupLabel));
  assert.ok(!texts(area).includes(analysisSetup.proof));
  const action = flatten(area).find(node => node.textContent === '保存并制作教材');
  assert.equal(action.disabled,false);
  await action.handlers.click();
  assert.equal(get('preconfirmation-title').textContent,'本组进度');
  assert.ok(texts(area).includes('本组资料已实收'));
  assert.ok(texts(area).includes('项目甲'));
  assert.ok(!texts(area).includes('项目丙'));
  assert.ok(flatten(area).some(node => node.href === '/?group=' + groupId));
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[
    ['/api/preconfirmation',null],['/api/confirm',input],['/api/confirm?group_id=' + groupId,null]]);
});

test('next group confirms only the original tail and recovers its own saved group', async () => {
  const priorId='acquisition-group-'+'a'.repeat(40), tailId='acquisition-group-'+'b'.repeat(40);
  const firstProof='c'.repeat(64), tailProof='d'.repeat(64), snapshot='e'.repeat(64);
  const status={draft_revision:36,snapshot_id:snapshot,request_available:true,recovery_available:true,
    maximum_request_items:4,maximum_group_items:2,destination:transferDestination,analysis_setup:analysisSetup,
    ordered_items:[{resource_version_id:'first',title:'首项'},{resource_version_id:'second',title:'第二项'},
      {resource_version_id:'tail',title:'尾项'}]};
  const tailWindow={offset:2,proof:tailProof,resource_version_ids:['tail'],saved:[{proof:firstProof,group_id:priorId}]};
  const report={group_id:tailId,state:'transfers_pending',items:[{title:'尾项',state:'await_dsh_scope'}]};
  let refreshes=0;
  const calls=[];
  const timers={setTimeout(){return 1;},clearTimeout(){}};
  const {get,view}=harness(async (path,body)=>{
    calls.push([path,body]);
    if(path==='/api/preconfirmation'){
      const saved=refreshes++>0;
      return {...status,group_window:saved?{...tailWindow,saved:[...tailWindow.saved,{proof:tailProof,group_id:tailId}]}:tailWindow,
        ...(saved?{saved_group_id:priorId}:{})};
    }
    if(path==='/api/confirm?order_mode=recover')return {request_id:null};
    if(path==='/api/confirm?group_id='+tailId)return report;
    if(path==='/api/confirm')throw new Error('response lost');
    throw new Error('unexpected request');
  },timers);
  await view.preconfirmPanel();
  const area=get('preconfirm-body');
  assert.ok(texts(area).includes('本组继续办理 1 项。'));
  for(const [title,hidden] of [['首项',true],['第二项',true],['尾项',false]]){
    const row=flatten(area).find(node=>node.tag==='li'&&node.children.some(child=>child.textContent===title));
    assert.equal(row.hidden,hidden);
  }
  const submit=flatten(area).find(node=>node.textContent==='保存并制作教材');
  await submit.handlers.click();
  assert.equal(submit.disabled,true);
  await flatten(area).find(node=>node.textContent==='刷新核对状态').handlers.click();
  assert.equal(get('preconfirmation-title').textContent,'本组进度');
  assert.ok(texts(area).includes('尾项'));
  assert.ok(!texts(area).includes(setupLabel));
  assert.deepEqual(JSON.parse(JSON.stringify(calls.filter(([,body])=>body))),[['/api/confirm',{
    revision:36,snapshot_id:snapshot,order_mode:'strict',transport_first:true,expected_destination:transferDestination.proof,
    grouped:true,expected_group:tailProof,expected_analysis:analysisSetup.proof}]]);
  assert.ok(!calls.some(([path])=>path==='/api/confirm?group_id='+priorId));
});

test('the selected full scope matches the saved POST and the original request is recovered', async () => {
  const snapshot = 'e'.repeat(64);
  const requestId = 'transfer-'+'b'.repeat(40);
  const calls = [];
  const {get,view} = harness(async (path,body) => {
    calls.push([path,body]);
    if (path === '/api/preconfirmation') return {draft_revision:9,snapshot_id:snapshot,request_available:true,
      recovery_available:true,maximum_request_items:4,maximum_group_items:2,destination:transferDestination,analysis_setup:analysisSetup,
      ordered_items:[{title:'项目甲'},{title:'项目乙'},{title:'项目丙'}]};
    if (path === '/api/confirm?order_mode=recover') return {request_id:null};
    if (path === '/api/confirm') return {request_id:requestId};
    if (path === '/api/confirm?request_id='+requestId) return delivered({request_id:requestId,draft_revision:9});
    throw new Error('unexpected request');
  });
  await view.preconfirmPanel();
  const area = get('preconfirm-body');
  const strategy = flatten(area).find(node => node.id==='acquisition-strategy');
  strategy.value = 'all';
  strategy.handlers.change();
  assert.ok(texts(area).includes('本次办理清单全部 3 项。'));
  assert.equal(flatten(area).find(node=>node.children[0]?.textContent==='分析设置')?.hidden,true);
  await flatten(area).find(node => node.textContent==='保存并制作教材').handlers.click();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[
    ['/api/preconfirmation',null],['/api/confirm?order_mode=recover',null],
    ['/api/confirm',{revision:9,snapshot_id:snapshot,order_mode:'strict',transport_first:true,
      expected_destination:transferDestination.proof}],
    ['/api/confirm?request_id='+requestId,null],
  ]);
});

test('unknown confirmation result exposes a read-only check and never replays the POST', async () => {
  const calls = [];
  const {get,view} = harness(async (path,body) => {
    calls.push([path,body]);
    if(path==='/api/preconfirmation')return {draft_revision:1,snapshot_id:'a'.repeat(64),
      ordered_items:[{title:'项目甲'}],maximum_request_items:4,maximum_group_items:2,request_available:true,
      destination:transferDestination};
    if(path==='/api/confirm?order_mode=recover')return {request_id:null};
    throw new Error('unknown write outcome');
  });
  await view.preconfirmPanel();
  const area=get('preconfirm-body');
  const action=flatten(area).find(node=>node.textContent==='保存并制作教材');
  await action.handlers.click();
  assert.equal(action.disabled,true);
  assert.ok(texts(area).includes('上次提交结果还未确认，请检查原申请。'));
  await flatten(area).find(node=>node.textContent==='刷新核对状态').handlers.click();
  assert.ok(texts(area).includes('尚未查到此次提交结果。请继续检查原申请。'));
  await action.handlers.click();
  assert.equal(calls.filter(([,body])=>body!==undefined).length,1);
});

test('the destination conflict requires an explicit fresh check and leaves the old form disabled', async () => {
  const requests=[];
  let reads=0;
  const nextDestination={...transferDestination, local_root:'G:/新收件',proof:'1'.repeat(64)};
  const {get,view}=harness(async (path,body)=>{
    requests.push([path,body]);
    if(path==='/api/preconfirmation')return {draft_revision:1,snapshot_id:'b'.repeat(64),
      ordered_items:[{title:'项目甲'}],maximum_request_items:4,maximum_group_items:2,request_available:true,
      destination:reads++===0?transferDestination:nextDestination};
    throw Object.assign(new Error('changed'),{status:409,reason:'destination_changed'});
  });
  await view.preconfirmPanel();
  const area=get('preconfirm-body');
  assert.ok(texts(area).includes('G:/收件'));
  const submit=flatten(area).find(node=>node.textContent==='保存并制作教材');
  await submit.handlers.click();
  assert.equal(submit.disabled,true);
  assert.ok(texts(area).includes('保存位置已变化或暂不可用，请重新核对。'));
  await flatten(area).find(node=>node.textContent==='重新核对保存位置').handlers.click();
  assert.ok(texts(area).includes('G:/新收件'));
  assert.equal(requests.filter(([,body])=>body!==undefined).length,1);
  assert.equal(requests[1][1].expected_destination,transferDestination.proof);
});

test('changed or unavailable analysis setup prevents replay and requires the new proof on a fresh submit', async () => {
  const requests=[];
  const newSetup={...analysisSetup,proof:'b'.repeat(64)};
  const groupId='acquisition-group-'+'d'.repeat(40);
  const previews=[analysisSetup,null,newSetup];
  const {get,view}=harness(async (path,body)=>{
    requests.push([path,body]);
    if(path==='/api/preconfirmation')return {draft_revision:1,snapshot_id:'c'.repeat(64), ordered_items:[{title:'项目甲'}],
      maximum_request_items:4,maximum_group_items:2,request_available:true,destination:transferDestination,analysis_setup:previews.shift()};
    if(path==='/api/confirm'&&body.expected_analysis===analysisSetup.proof){
      throw Object.assign(new Error('changed'),{status:409,reason:'analysis_setup_changed'});
    }
    if(path==='/api/confirm'||path==='/api/confirm?group_id='+groupId)return {group_id:groupId,state:'projects_delivered',items:[]};
    throw new Error('unexpected request');
  });
  await view.preconfirmPanel();
  const area=get('preconfirm-body');
  const find=label=>flatten(area).find(node=>node.textContent===label);
  const submit=find('保存并制作教材');
  await submit.handlers.click();
  assert.equal(submit.disabled,true);
  assert.ok(find('分析设置已变化或暂不可用，请重新核对。'));
  await submit.handlers.click();
  await find('重新核对分析设置').handlers.click();
  assert.ok(find('分析设置暂不可核对。'));
  assert.ok(!find(setupLabel));
  assert.equal(find('保存并制作教材').disabled,true);
  await find('重新核对分析设置').handlers.click();
  assert.ok(find(setupLabel));
  assert.deepEqual(requests.filter(([,body])=>body).map(([,body])=>body.expected_analysis),[analysisSetup.proof]);
  await find('保存并制作教材').handlers.click();
  assert.deepEqual(requests.filter(([,body])=>body).map(([,body])=>body.expected_analysis),[analysisSetup.proof,newSetup.proof]);
});

test('an existing saved group is opened without showing or resubmitting current analysis settings', async () => {
  const groupId='acquisition-group-'+'f'.repeat(40);
  const calls=[];
  const {get,view}=harness(async (path,body)=>{
    calls.push([path,body]);
    if(path==='/api/preconfirmation')return {draft_revision:3,snapshot_id:'c'.repeat(64), ordered_items:[{title:'原项目'}],
      maximum_request_items:4,maximum_group_items:2,request_available:true,saved_group_id:groupId,analysis_setup:analysisSetup};
    if(path==='/api/confirm?group_id='+groupId)return {group_id:groupId,state:'projects_delivered',items:[]};
    throw new Error('unexpected request');
  });
  await view.preconfirmPanel();
  const area=get('preconfirm-body');
  assert.equal(flatten(area).find(node=>node.children[0]?.textContent==='分析设置').hidden,true);
  await flatten(area).find(node=>node.textContent==='查看本组进度').handlers.click();
  assert.deepEqual(calls,[['/api/preconfirmation',undefined],['/api/confirm?group_id='+groupId,undefined]]);
});

test('group page distinguishes processing outcome, source limits and authoritative eligibility', () => {
  const {view}=harness();
  const report={state:'projects_received',processing_round_status:'finished',next_group_eligible:true,
    transferred_count:2,received_count:2,delivered_count:1,items:[
      {title:'入口项目',processing_round_status:'finished',gap_reason:'source_insufficient',outcome_type:'resource_note'},
      {title:'部分教材',processing_round_status:'finished',gap_reason:'source_insufficient',outcome_type:'received_scope_textbook'},
    ]};
  let labels=texts(view.renderAcquisitionGroup(report));
  assert.ok(labels.includes('本轮已处理 2 项'));
  assert.ok(labels.includes('资料说明'));
  assert.ok(labels.includes('收到范围教材'));
  assert.ok(labels.includes('下一组可继续，从转存清单查看'));
  assert.ok(!labels.includes('完整教材'));
  report.processing_round_status='repair_required';
  report.next_group_eligible=false;
  report.items[0].processing_round_status='waiting_transport';
  report.items[0].gap_reason='transport_incomplete';
  report.items[1].processing_round_status='repair_required';
  report.items[1].gap_reason='received_content_unresolved';
  labels=texts(view.renderAcquisitionGroup(report));
  assert.ok(labels.includes('资料尚未完整实收'));
  assert.ok(labels.includes('已收到的资料仍需修复或复验'));
  assert.ok(!labels.includes('下一组可继续，从转存清单查看'));
});

test('group progress distinguishes a queued offer from actual analysis and holds unknown sends', () => {
  const {view}=harness();
  const report={state:'projects_received',items:[
    {title:'等待认领',state:'received',analysis_offer:{state:'queued',queued_at:'2026-12-02T14:47:36+08:00'}},
    {title:'已开工',state:'received',analysis_offer:{state:'work_started'}},
    {title:'等待核对',state:'received',analysis_offer:{state:'queue_result_unknown'}},
  ]};
  const labels=texts(view.renderAcquisitionGroup(report));
  assert.ok(labels.some(label=>label?.startsWith('已安排分析，等待领取')));
  assert.ok(labels.includes('分析已开始'));
  assert.ok(labels.includes('上次安排结果待核对，保留原记录'));
  assert.ok(!labels.some(label=>/重新提交|重新开始/.test(label||'')));
});

test('original group progress keeps each timed analysis receipt when the project is finished', () => {
  const {view}=harness();
  const offer={state:'first_artifact',actual_model:'gpt-6.2-sol',actual_reasoning_effort:'ultra'};
  const milestones=[['排队', 'queued_at'], ['接收安排', 'consumed_at'], ['领取分析', 'claimed_at'],
    ['开始分析','work_started_at'], ['生成首份分析材料', 'first_artifact_at']];
  milestones.forEach(([,key], index)=>offer[key]=`2026-12-02T14:47:${35+index}+08:00`);
  for(const processing_round_status of ['waiting_review','finished']){
    const rendered=view.renderAcquisitionGroup({state:'projects_received',items:[
      {title:'原项目',state:'received',processing_round_status,outcome_type:'received_scope_textbook',analysis_offer:offer},
      {title:'人工恢复',state:'delivered',processing_round_status:'finished',outcome_type:'received_scope_textbook'},
    ]});
    assert.deepEqual(flatten(rendered).filter(node=>node.tag==='time').map(node=>node.datetime),
      milestones.map(([,key])=>offer[key]));
    for(const [label] of milestones)assert.ok(texts(rendered).some(text=>text?.startsWith(label+' ')),label);
    assert.equal(texts(rendered).filter(text=>text==='实际使用 Sol 6.2 · ultra').length,1);
    if(processing_round_status==='finished')assert.ok(texts(rendered).includes('收到范围教材'));
  }
});

const books = (overrides = {}) => ({
  sync_state: 'live', observed_at: '2026-12-01T11:00:00+08:00', display_only: false,
  count: 1, page: 1, page_size:32,
  items: [{title: '课程甲', project_id: 'local-course', analysis_state: 'queued',
    course_completion: {textbook: 'historical_readable'}, obsidian_href: 'obsidian://open?path=G%3A%2Fcourse'}],
  overviews: [{title: '课程总览', obsidian_href: 'obsidian://open?path=G%3A%2Foverview'}],
  ...overrides,
});

test('a dated cached textbook page remains visible without reader or priority actions', async () => {
  let priorityCalls = 0;
  const cached = books({sync_state: 'pending_sync', display_only: true});
  const {get, view} = harness(async () => cached, {analysisLocalAction: () => { priorityCalls++; return null; }});
  await view.textbookPanel();
  const labels = texts(get('workspace-body'));
  assert.ok(labels.includes('课程甲'));
  assert.match(labels.join(' '), /上次核对/);
  assert.doesNotMatch(labels.join(' '), /暂无可打开|在 Obsidian 打开|用 Obsidian 阅读/);
  assert.equal(priorityCalls, 0);
  assert.equal(view.projectPageAvailable(cached), false, 'operational pages must still reject cached observations');
});

test('a stale historical item preserves the title and disables the reader while the live formal item keeps it', async () => {
  const {get,view}=harness(async path => {
    assert.equal(path,'/api/textbooks?page=1&page_size=32&order=analysis');
    return books({sync_state:'partial',history_observed_at:'2026-12-01T10:59:59+08:00',
      count:null,visible_count:2,items:[
        {...books().items[0],web_book_id:'a'.repeat(64)},
        {...books().items[0],title:'历史教材甲',display_only:true,web_book_id:'b'.repeat(64)},
      ]});
  });
  await view.textbookPanel();
  const nodes=flatten(get('workspace-body'));
  assert.ok(nodes.some(item=>item.textContent==='历史教材甲'));
  assert.ok(nodes.some(item=>item.href?.includes('book='+'a'.repeat(64))));
  assert.ok(!nodes.some(item=>item.href?.includes('book='+'b'.repeat(64))));
});

test('a first unavailable textbook read does not claim an empty library', async () => {
  const {get, view} = harness(async () => books({sync_state: 'pending_sync', display_only: false,
    observed_at: null, count: null, items: [], overviews: []}));
  await view.textbookPanel();
  const labels = texts(get('workspace-body'));
  assert.ok(labels.includes('教材记录暂不可读。'));
  assert.doesNotMatch(labels.join(' '), /暂无可打开|在 Obsidian 打开|用 Obsidian 阅读/);
});

test('network refresh failure preserves last textbooks as read-only until recovery', async () => {
  let phase = 'live';
  const {get, view} = harness(async () => {
    if(phase === 'failed') throw new Error('offline');
    return books({items: [{...books().items[0], title: phase === 'recovered' ? '课程乙' : '课程甲'}]});
  });
  await view.textbookPanel();
  assert.ok(texts(get('workspace-body')).includes('用 Obsidian 阅读'));
  phase = 'failed';
  await view.textbookPanel();
  let labels = texts(get('workspace-body'));
  assert.ok(labels.includes('课程甲'));
  assert.match(labels.join(' '), /上次核对/);
  assert.doesNotMatch(labels.join(' '), /在 Obsidian 打开|用 Obsidian 阅读/);
  phase = 'recovered';
  await view.textbookPanel();
  labels = texts(get('workspace-body'));
  assert.ok(labels.includes('课程乙'));
  assert.ok(labels.includes('用 Obsidian 阅读'));
  assert.doesNotMatch(labels.join(' '), /上次核对|课程甲/);
});

test('an explicitly verified empty library replaces an older cached page', async () => {
  let result = books();
  const {get, view} = harness(async () => result);
  await view.textbookPanel();
  result = books({count: 0, items: [], overviews: []});
  await view.textbookPanel();
  assert.ok(texts(get('workspace-body')).includes('暂无可打开的教材。'));
  result = books({sync_state: 'pending_sync', display_only: false, count: null, items: [], overviews: []});
  await view.textbookPanel();
  const labels = texts(get('workspace-body'));
  assert.doesNotMatch(labels.join(' '), /课程甲|暂无可打开/);
  assert.match(labels.join(' '), /上次核对/);
});

test('pagination failure and recovery update the overview and every action with the visible page', async () => {
  let failNext = true;
  const {get, view} = harness(async path => {
    if(new URL(path,'http://local').searchParams.get('page')==='2'&&failNext)throw new Error('offline');
    return books({count: 33, page: new URL(path,'http://local').searchParams.get('page')==='2' ? 2 : 1,
      overviews: [{title: '课程总览', obsidian_href: 'obsidian://open?path=G%3A%2F'+(failNext?'old':'current')}]});
  });
  await view.textbookPanel();
  const body = get('workspace-body');
  await flatten(body).find(node => node.textContent === '下一页').handlers.click();
  await new Promise(resolve => setImmediate(resolve));
  let labels = texts(body);
  assert.ok(labels.includes('课程甲'));
  assert.match(labels.join(' '), /上次核对/);
  assert.doesNotMatch(labels.join(' '), /在 Obsidian 打开|用 Obsidian 阅读/);
  failNext = false;
  await flatten(body).find(node => node.textContent === '重试').handlers.click();
  await new Promise(resolve => setImmediate(resolve));
  labels = texts(body);
  assert.ok(labels.includes('在 Obsidian 打开总览'));
  assert.ok(labels.includes('用 Obsidian 阅读'));
  assert.doesNotMatch(labels.join(' '), /上次核对/);
});

test('group shows verified work in progress and preserves repair, interruption and delivery states', () => {
  const {view} = harness();
  const item = {title: '课程甲', state: 'received', processing_round_status: 'in_progress',
    analysis_offer: {state: 'first_artifact'}};
  const projectLabels = changes => texts(view.renderAcquisitionGroup({
    state: 'projects_received', processing_round_status: 'in_progress', items: [{...item, ...changes}],
    transferred_count: 1, received_count: 1, delivered_count: 0,
  }));
  const active = projectLabels({});
  assert.ok(active.includes('分析中'));
  assert.ok(!active.includes('需要修复'));
  assert.ok(projectLabels({analysis_offer: {state: 'claimed'}}).includes('已领取'));
  assert.ok(projectLabels({analysis_offer: {...item.analysis_offer, work_failed_at: '2026-12-09T05:05:00+08:00'}})
    .includes('分析中断，等待核对'));
  assert.ok(projectLabels({processing_round_status: 'repair_required'}).includes('需要修复'));
  assert.ok(projectLabels({processing_round_status: 'finished', outcome_type: 'complete_textbook'}).includes('完整教材'));
});


test('textbook list restores the same filters and page scroll and saves the next position', async () => {
  const url='/?panel=textbooks&book_page=2&book_order=analysis&book_view=timeline&book_q=demo';
  const storage=new Map([['wa-v4-textbook-browse-position',JSON.stringify({url,scroll:732})]]);
  const events=new Map(),positions=[];
  const win={scrollY:0,addEventListener:(name,handler)=>events.set(name,handler),scrollTo:position=>positions.push(position.top)};
  const {view}=harness(async ()=>books({page:2}),{
    location:{search:url.slice(1),origin:'http://127.0.0.1:8772'},window:win,
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)},
  });
  await view.textbookPanel();
  assert.deepEqual(positions,[732]);
  win.scrollY=1084;events.get('pagehide')();
  assert.deepEqual(JSON.parse(storage.get('wa-v4-textbook-browse-position')),{url,scroll:1084});
});

test('textbook list scroll never restores a different query or page', async () => {
  const storage=new Map([['wa-v4-textbook-browse-position',JSON.stringify({url:'/?panel=textbooks&book_page=2&book_order=analysis&book_view=cards&book_q=other',scroll:732})]]);
  const positions=[];
  const {view}=harness(async ()=>books(),{
    window:{scrollY:0,addEventListener(){},scrollTo:position=>positions.push(position.top)},
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)},
  });
  await view.textbookPanel();
  assert.deepEqual(positions,[]);
});


function versionHarness(fetch, extra={}) {
  const timers=new Map();let timerId=0;
  const base=harness(async ()=>books(),{fetch,...extra,
    setTimeout:(fn,delay)=>{timers.set(++timerId,{fn,delay});return timerId;},
    clearTimeout:id=>timers.delete(id),
  });
  return {...base,timers,async tick(){
    const next=[...timers.entries()].sort((a,b)=>a[1].delay-b[1].delay)[0];
    assert.ok(next,'a lightweight version probe must be scheduled');
    timers.delete(next[0]);await next[1].fn();
  }};
}
const observedVersion = version => ({ok:true,status:200,json:async()=>({
  state:'observed',version:version.repeat(64),observed_at:'2026-12-10T22:00:00+08:00',
})});

test('production version changes refresh once; unchanged versions keep heavy business reads quiet', async () => {
  let version='a',reads=0,refreshes=0;
  const h=versionHarness(async path=>{assert.equal(path,'/api/production-version');reads++;return observedVersion(version);});
  const reader=new AbortController();
  const watch=h.view.watchProductionVersion(reader,async()=>{refreshes++;});
  await watch.ready;watch.start();
  assert.equal(refreshes,0);
  await h.tick();assert.equal(refreshes,0);
  version='b';await h.tick();assert.equal(refreshes,1);
  await h.tick();assert.equal(refreshes,1);assert.equal(reads,4);
  reader.abort();assert.equal(h.timers.size,0);
});

test('production version compatibility stops after one missing endpoint and never retries business writes', async () => {
  let reads=0,refreshes=0;
  const h=versionHarness(async()=>{reads++;return {ok:false,status:404};});
  const reader=new AbortController();const watch=h.view.watchProductionVersion(reader,()=>{refreshes++;});
  await watch.ready;watch.start();
  assert.equal(reads,1);assert.equal(refreshes,0);assert.equal(h.timers.size,0);
});

test('production version probes stop while hidden and retry only metadata after a network failure', async () => {
  let version='a',offline=false,reads=0,refreshes=0;
  const h=versionHarness(async()=>{reads++;if(offline)throw new Error('offline');return observedVersion(version);});
  const reader=new AbortController();const watch=h.view.watchProductionVersion(reader,async()=>{refreshes++;});
  await watch.ready;watch.start();
  offline=true;await h.tick();assert.equal(refreshes,0);
  assert.equal([...h.timers.values()][0].delay,3000);
  h.document.hidden=true;h.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(h.timers.size,0);const stoppedAt=reads;
  offline=false;version='b';h.document.hidden=false;h.document.dispatchEvent(new Event('visibilitychange'));
  await h.tick();assert.equal(reads,stoppedAt+1);assert.equal(refreshes,1);
  reader.abort();assert.equal(h.timers.size,0);
});

test('production version refresh retains the submitted textbook query, draft input and current list scroll', async () => {
  let version='a';const reads=[],storage=new Map(),positions=[];
  const win={scrollY:0,addEventListener(){},scrollTo:position=>positions.push(position.top)};
  const h=versionHarness(async()=>observedVersion(version),{
    api:async path=>{reads.push(path);return books();},window:win,
    location:{search:'?panel=textbooks&book_q=demo',origin:'http://127.0.0.1:8772'},
    localStorage:{getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value)},
  });
  await h.view.textbookPanel();
  const input=flatten(h.get('workspace-body')).find(node=>node.id==='textbook-search');
  input.value='unfinished input';win.scrollY=628;version='b';
  await h.tick();
  assert.equal(reads.length,2);assert.equal(reads[1],reads[0]);
  assert.match(reads[1],/q=demo/);assert.equal(input.value,'unfinished input');
  assert.equal(positions.at(-1),628);
  await h.tick();assert.equal(reads.length,2);
});


const cloudFlowResult = (workflow={},result={}) => ({
  evaluated_mothers:1,local_candidate_count:0,needs_identity_count:1,
  account_readback:{path:'_exchange/dsh/receipts/current.json',sha256:'a'.repeat(64)},
  workflow:{state:'needs_identity',entries:[{cloud_root_id:'123456789',project_id:'b'.repeat(64),
    resource_version_id:'rv_'+'c'.repeat(64),state:'needs_identity',local_candidate:false,
    reason:'private G:/Worldanalysis/.runtime/secret '+ 'd'.repeat(64)}],
    new_delete_candidates:null,candidate_evaluation_complete:false,executable_count:0,recycled_count:0,
    ...workflow},...result,
});
async function cloudFlowSpace(cloud_cleanup,extra={}) {
  const {get,view}=harness(async path=>path==='/api/cleanup-readiness'?{
    sync_state:'live',new_delete_candidates:0,candidate_evaluation_complete:false,cloud_cleanup,...extra,
  }:{sync_state:'live'});
  await view.cleanupPanel();return get('workspace-body');
}
function factValue(node,label) {
  return flatten(node).find(row=>row.children[0]?.tag==='dt'&&row.children[0].textContent===label)?.children[1].textContent;
}

test('cloud workflow shows account-scoped identity and local handoff counts while deletion stays unknown', async () => {
  const box=await cloudFlowSpace(cloudFlowResult());
  assert.ok(texts(box).includes('云端清理进度'));
  assert.equal(factValue(box,'本次检查对象'),'1');
  assert.equal(factValue(box,'本地可移交'),'0');
  assert.equal(factValue(box,'身份待核'),'1');
  assert.equal(factValue(box,'当前可清理项目'),'待核实');
  assert.ok(texts(box).some(value=>value==='网盘项目 · 身份待核'));
  assert.ok(!texts(box).includes('新增可清理候选'));
  assert.doesNotMatch(texts(box).join(' '),/123456789|rv_|[a-f0-9]{64}|\.runtime|private/);
  assert.equal(flatten(box).filter(node=>node.tag==='button').length,0);
});

test('cloud workflow separates retained, reviewing, authorization, unknown, executable and recycled states', async () => {
  const labels={retain:'保留',awaiting_dsh:'待网盘核对',awaiting_dsh_scope:'待核对网盘范围',
    awaiting_authorization:'待授权',result_unknown:'结果待核',needs_reconcile:'结果待核',
    dispatch_rejected:'执行受限',executable:'可执行',recycled:'已回收'};
  const entries=Object.keys(labels).map((state,index)=>({cloud_root_id:String(index+1),state,local_candidate:true}));
  const box=await cloudFlowSpace(cloudFlowResult({state:'awaiting_dsh',entries}));
  for(const label of Object.values(labels))assert.ok(texts(box).includes('网盘项目 · '+label),label);
  assert.equal(factValue(box,'当前可清理项目'),'待核实');
  const empty=await cloudFlowSpace(cloudFlowResult({state:'no_qualified_objects',entries:[],
    candidate_evaluation_complete:true,new_delete_candidates:0},{needs_identity_count:0}));
  assert.ok(texts(empty).includes('当前无合格对象'));
  assert.equal(factValue(empty,'当前可清理项目'),'0');
});

test('cloud workflow recycled result replaces older no-cleanup copy without hiding historical totals', async () => {
  const box=await cloudFlowSpace(cloudFlowResult({state:'recycled',entries:[{state:'recycled'}],
    recycled_count:1,candidate_evaluation_complete:true,new_delete_candidates:0},{needs_identity_count:0}),{
    historic_exact_recycled:163,maintenance:{current_cloud:{cloud_submissions:0}},
  });
  assert.equal(factValue(box,'本轮已回收项目'),'1');
  assert.equal(factValue(box,'历史账号回收记录'),'163');
  assert.ok(!texts(box).includes('本轮未清理'));
  assert.ok(!texts(box).includes('本轮课程资料回收'));
});

test('incomplete cloud workflow keeps the existing unknown display without duplicate pending blocks', async () => {
  const box=await cloudFlowSpace(cloudFlowResult({}, {account_readback:null}));
  assert.ok(!texts(box).includes('云端清理进度'));
  assert.equal(factValue(box,'新增可清理候选'),'待核实');
});


for (const failMode of ['network','partial']) test(`cloud candidate is withdrawn when a newer version cannot verify it (${failMode})`, async () => {
  let version='a',failed=false;
  const cloud=cloudFlowResult({state:'executable',entries:[{title:'旧账号候选',state:'executable'}],
    candidate_evaluation_complete:true,new_delete_candidates:1,executable_count:1},{needs_identity_count:0});
  const h=versionHarness(async()=>observedVersion(version),{api:async path=>{
    if(path==='/api/local-status')return {sync_state:'live'};
    if(failed&&failMode==='network')throw new Error('offline');
    return {sync_state:failed?'partial':'live',cloud_cleanup:cloud,
      local_volume:{root:'G:/Worldanalysis',free_bytes:12345,observed_at:'2026-12-10T22:00:00+08:00'},
      maintenance:{current_cloud:{target:'/old-account',capacity:{raw_display:'旧账号空间'}}},
      object_groups:{cloud_roots:[{title:'旧云对象',state:'candidate'}]}};
  }});
  await h.view.cleanupPanel();
  assert.equal(factValue(h.get('workspace-body'),'当前可清理项目'),'1');
  failed=true;version='b';await h.tick();
  const result=h.get('workspace-body');
  assert.doesNotMatch(texts(result).join(' '),/旧账号候选|旧云对象|旧账号空间|可执行/);
  assert.equal(factValue(result,'当前可清理项目'),undefined);
  assert.equal(factValue(result,'新增可清理候选'),'待核实');
  assert.ok(texts(result).includes('部分空间记录暂无法核实。'));
  assert.equal(factValue(result,'保存位置'),'G:/Worldanalysis');
});


test('explicit stale cloud basis withdraws prior account facts even when the local endpoint stays live', async () => {
  let version='a',stale=false;
  const cloud=cloudFlowResult({state:'executable',entries:[{title:'旧账号候选',state:'executable'}],
    candidate_evaluation_complete:true,new_delete_candidates:1,executable_count:1},{needs_identity_count:0});
  const h=versionHarness(async()=>observedVersion(version),{api:async path=>{
    if(path==='/api/local-status')return {sync_state:'live'};
    return {sync_state:'live',cloud_basis_current:!stale,cloud_cleanup:stale?null:cloud,
      new_delete_candidates:1,candidate_evaluation_complete:true,historic_exact_recycled:163,
      local_volume:{root:'G:/Worldanalysis',free_bytes:stale?45678:12345,observed_at:'2026-12-10T22:00:00+08:00'},
      maintenance:{current_cloud:{target:'/old-account',capacity:{raw_display:'旧账号空间'}},cloud_empty_test:{completed:true}},
      object_groups:{cloud_roots:[{title:'旧云对象',state:'candidate'}]}};
  }});
  await h.view.cleanupPanel();
  assert.equal(factValue(h.get('workspace-body'),'当前可清理项目'),'1');
  stale=true;version='b';await h.tick();
  const result=h.get('workspace-body');
  assert.doesNotMatch(texts(result).join(' '),/旧账号候选|旧云对象|旧账号空间|old-account|可执行/);
  assert.equal(factValue(result,'新增可清理候选'),'待核实');
  assert.equal(factValue(result,'可用'),'45678 字节');
  assert.equal(factValue(result,'保存位置'),'G:/Worldanalysis');
  assert.equal(factValue(result,'历史账号回收记录'),'163');
  assert.ok(texts(result).includes('专门空目录历史验证'));
});
