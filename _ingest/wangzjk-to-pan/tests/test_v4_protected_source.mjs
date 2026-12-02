import assert from 'node:assert/strict';
import {webcrypto} from 'node:crypto';
import {copyFile, mkdir, mkdtemp, rmdir, unlink, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import test from 'node:test';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {createContext, runInContext} from 'node:vm';
import {createCapacityInspector} from '../capacity-ui.mjs';
import {finalTransferGuard, freshSourceDocument, observeTransferCapacity} from '../fast-agent.mjs';
import {bindOpenedShareDocument, checkBoundShareTab, matchProjectFolder, observeOpenedProjectFolder,
  projectFolderDOM, sha, v4Capacity} from '../v4-source-ui.mjs';

const share = 'https://pan.baidu.com/s/1WorldanalysisProtectedExample1';
const account = 'https://pan.baidu.com/disk/main';
const elasticPolicy = {path: '_exchange/control/decisions/transfer-'+'e'.repeat(40)+'-elastic-capacity.json',
  sha256: '1'.repeat(64)};
const binding = {browserSession: 'fixture-browser', panTab: 'fixture-share', siteTab: 'fixture-site', accountTab: 'fixture-account'};
const legacySettings = Object.freeze({targetRoot: '/apps/Synthetic/Inbox', legacyAccountLabel: 'synthetic account label'});

async function isolatedRecursiveSource(t) {
  const root = await mkdtemp(fileURLToPath(new URL('./.protected-source-', import.meta.url)));
  const files = ['v4-source-ui.mjs', 'current-account-ui.mjs', 'browser-runtime-config.mjs'];
  const state = join(root, 'state');
  const settingsFile = join(state, 'fast-ui-local.json');
  const removeIfPresent = (remove, path) => remove(path).catch(error => {
    if (error.code !== 'ENOENT') throw error;
  });
  t.after(async () => {
    await Promise.all([...files.map(file => join(root, file)), settingsFile].map(file => removeIfPresent(unlink, file)));
    await removeIfPresent(rmdir, state);
    await rmdir(root);
  });
  await mkdir(state);
  await Promise.all(files.map(file => copyFile(new URL('../' + file, import.meta.url), join(root, file))));
  const source = await import(pathToFileURL(join(root, files[0])).href);
  return {...source, configure: () => writeFile(settingsFile, JSON.stringify(legacySettings))};
}

function tabs(active = binding.panTab) {
  return {session: binding.browserSession, tabs: [
    {id: binding.panTab, url: share, active: active === binding.panTab},
    {id: binding.accountTab, url: account, active: active === binding.accountTab},
    {id: binding.siteTab, url: 'https://www.wangzjk.com/example', active: active === binding.siteTab},
  ]};
}

function protectedArguments(input) {
  const text = JSON.stringify(input);
  assert(!text.includes(share));
  assert(!text.includes('pwd='));
}

test('matches only the pinned live session, active share, canonical digest and personal disk tab', async () => {
  const proof = sha(share);
  let state = tabs();
  const tools = {dsh_browser_session: async () => state};
  await checkBoundShareTab(tools, binding, proof);
  state = tabs(binding.accountTab);
  await assert.rejects(checkBoundShareTab(tools, binding, proof), /BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED/);
  state = tabs();
  state.session += '-changed';
  await assert.rejects(checkBoundShareTab(tools, binding, proof), /BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED/);
  state = tabs();
  state.tabs[0].url += '?pwd=ABCD';
  await assert.rejects(checkBoundShareTab(tools, binding, proof), /BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED/);
  state = tabs();
  await assert.rejects(checkBoundShareTab(tools, binding, sha(share + 'other')), /BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED/);
});

test('missing tab URLs require normal pinned document reads and restore the original share', async () => {
  let active = binding.panTab;
  let accountPage = account;
  const switches = [];
  const window = {};
  window.top = window;
  const tools = {
    async dsh_browser_session() {
      const state = tabs(active);
      return {...state, tabs: state.tabs.map(({url, ...tab}) => tab)};
    },
    async dsh_browser_switch_tab({tabId}) {
      switches.push(tabId);
      active = tabId;
      return {switched: true};
    },
    async dsh_browser_execute(input) {
      protectedArguments(input);
      const location = new URL(active === binding.panTab ? share : accountPage);
      const context = createContext({location, window, URL, TextEncoder, crypto: webcrypto, arguments: input.args});
      return {ok: true, value: JSON.stringify(await runInContext(input.script, context))};
    },
  };
  await checkBoundShareTab(tools, binding, sha(share));
  assert.deepEqual(switches, [binding.accountTab, binding.panTab]);
  accountPage = account + '/different';
  await assert.rejects(checkBoundShareTab(tools, binding, sha(share)), /BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED/);
  assert.equal(active, binding.panTab);
  assert.deepEqual(switches, [binding.accountTab, binding.panTab, binding.accountTab, binding.panTab]);
});

test('pins the opened official document and walks its exact inventory without a source navigation', async t => {
  const window = {};
  window.top = window;
  const location = new URL(share);
  const proof = sha(share);
  let path = '/';
  let age = 1000;
  const context = createContext({window, location, URL, TextEncoder, crypto: webcrypto,
    performance: {timeOrigin: 100000, now: () => age}, document: {title: '百度网盘', readyState: 'complete'}});
  const roots = [{source_id: 'root', name: '资料', is_dir: true, size: 0}];
  const files = [{source_id: 'file', name: '讲义.pdf', is_dir: false, size: 713}];
  const tools = {
    dsh_browser_session: async input => { protectedArguments(input); return tabs(); },
    dsh_browser_challenge: async input => { protectedArguments(input); return {blocked: false}; },
    async dsh_browser_execute(input) {
      protectedArguments(input);
      if (input.script.includes('pinOpenedShareDocument')) {
        context.arguments = input.args;
        return {ok: true, value: await runInContext(input.script, context)};
      }
      assert.equal(input.args[0].sha256, proof);
      assert.equal(input.args[1], path);
      assert.equal(input.args[2], legacySettings.legacyAccountLabel);
      return {ok: true, value: JSON.stringify(path === '/' ? roots : files)};
    },
    dsh_browser_do: async input => { protectedArguments(input); path = '/资料'; return {ok: true}; },
    dsh_browser_back: async input => { protectedArguments(input); path = '/'; return {back: true}; },
    dsh_browser_open: async () => assert.fail('reopened the protected share'),
    dsh_browser_wait: async () => assert.fail('passed an address to a browser wait'),
  };
  const guardTab = () => checkBoundShareTab(tools, binding, proof);
  const documentPin = await bindOpenedShareDocument(tools, proof);
  const {observeOpenedRecursiveShare, configure} = await isolatedRecursiveSource(t);
  await assert.rejects(observeOpenedRecursiveShare(tools, {documentPin, guardTab}), /LOCAL_BROWSER_SETTINGS_REQUIRED/);
  await configure();
  const result = await observeOpenedRecursiveShare(tools, {documentPin, guardTab});
  assert.deepEqual(result.files, [{file: '资料/讲义.pdf', bytes: 713}]);
  assert.deepEqual(result.roots, roots);
  context.pin = documentPin;
  const fresh = () => runInContext(`(${freshSourceDocument.toString()})(pin)`, context);
  assert.equal(fresh(), true);
  const button = {disabled: false, textContent: '确定', getAttribute: () => null,
    getBoundingClientRect: () => ({left: 0, top: 0, width: 10, height: 10}), contains: element => element === button};
  Object.assign(context.document, {querySelector: () => button, elementFromPoint: () => button,
    querySelectorAll: () => [{textContent: '共1个文件'}], body: {textContent: legacySettings.legacyAccountLabel}});
  window.wzPanUI = {capture: () => ({share_url: share, share_root_path: '/', success_text_visible: false,
    roots: [{...roots[0], checked: true}], chooser: {selected: '/test', child_paths: []}})};
  window.wzTargetOccupancy = {check: () => ({allow: true}), key: name => name};
  context.expected = {source_document: documentPin, destination: '/test', roots,
    legacy_account_label: legacySettings.legacyAccountLabel,
    capacity: {allow: true, minimum_free_bytes: 500, remaining_bytes: 1000, observed_at: new Date().toISOString()}};
  protectedArguments(context.expected);
  const finalGuard = () => runInContext(`(${finalTransferGuard.toString()})(expected, 500)`, context);
  assert.equal(finalGuard(), true);
  location.href = share + 'different';
  assert.equal(fresh(), false);
  assert.equal(finalGuard(), false);
  location.href = share;
  age = 120001;
  assert.equal(fresh(), true);
  assert.equal(finalGuard(), true);
  context.legacyShare = share;
  assert.equal(runInContext(`(${freshSourceDocument.toString()})(legacyShare)`, context), false);
  context.expected.capacity.observed_at = new Date(Date.now() - 31_000).toISOString();
  assert.equal(finalGuard(), false);
  const strictCapacity = context.expected.capacity;
  Object.assign(context.expected,{acquisition_scope:'project_folder',capacity_policy_ref:elasticPolicy,package_bytes:null,
    capacity:{...strictCapacity,remaining_bytes:50,observed_at:new Date().toISOString(),account_matches:true,
      capacity_region_confirmed:true,evidence_class:'normal_ui_dom',source_url:account}});
  assert.equal(finalGuard(),true);
  context.expected.package_bytes=51;
  assert.equal(finalGuard(),false);
  context.expected.package_bytes=null;
  context.expected.capacity.remaining_bytes=0;
  assert.equal(finalGuard(),false);
  await assert.rejects(bindOpenedShareDocument(tools, sha(share + 'different')), /OPENED_SHARE_DOCUMENT_NOT_PROVEN/);
});

test('capacity inspection works with only the separated account and share tabs and restores the share', async () => {
  let active = binding.panTab;
  const switches = [];
  const requiredTabs = {browserSession: binding.browserSession, panTab: binding.panTab, accountTab: binding.accountTab};
  const tools = {
    async dsh_browser_session() {
      const observed = tabs(active);
      return {...observed, tabs: observed.tabs.filter(tab => tab.id !== binding.siteTab)};
    },
    async dsh_browser_switch_tab({tabId}) { switches.push(tabId); active = tabId; return {switched: true}; },
    dsh_browser_do: async () => assert.fail('navigated instead of reading the open account page'),
    async dsh_browser_execute(input) {
      protectedArguments(input);
      assert.equal(active, binding.accountTab);
      return {ok: true, value: JSON.stringify({schema: 'wangzjk-capacity-ui.v1', evidence_class: 'normal_ui_dom',
        source_url: account, observed_at: new Date().toISOString(), account_matches: true,
        capacity_region_confirmed: true, capacity_text: '1.0 GB / 200.0 GB'})};
    },
    dsh_browser_back: async () => assert.fail('navigated back into the share'),
    dsh_browser_wait: async () => assert.fail('passed an address to a browser wait'),
  };
  const inspect = createCapacityInspector(tools, {browserBinding: requiredTabs, keepShareOpen: true, legacySettings});
  const result = await inspect({stage: 'before_prepare', article_id: '900001'});
  assert.equal(result.account_matches, true);
  assert(result.total_bytes > result.used_bytes);
  assert.deepEqual(switches, [binding.accountTab, binding.panTab]);
});

test('official mother-folder size and identity are read from the parent only, with no descendant calls', async () => {
  const roots = [{source_id: 'only-root', name: '项目目录', is_dir: true, size: 0}];
  const pin = {sha256: sha(share), epoch: 100000};
  let parent = true;
  let label = '不超过 4,000 字节';
  let domReads = 0;
  const field = {getClientRects: () => [1], innerText: '8个文件',
    getAttribute: key => key === 'title' ? label : null};
  const row = {getClientRects: () => [1], querySelector: () => field, closest: () => null};
  const context = createContext({pin, window: {wzBoundShareDocument: {isRoot: () => parent}},
    inventory: (_, path) => { assert.equal(path, '/'); domReads++; return roots; },
    document: {querySelectorAll: () => [row]}, getComputedStyle: () => ({visibility: 'visible'})});
  const readDOM = () => runInContext(`(${projectFolderDOM.toString()})(pin,inventory)`, context);
  const tools = {
    dsh_browser_session: async () => tabs(),
    dsh_browser_challenge: async () => ({blocked: false}),
    dsh_browser_execute: async input => {
      protectedArguments(input);
      return {ok: true, value: JSON.stringify(readDOM())};
    },
    dsh_browser_do: async () => assert.fail('navigated to a descendant'),
    dsh_browser_back: async () => assert.fail('navigated within the share'),
  };
  const observe = scope => observeOpenedProjectFolder(tools, {documentPin: pin, scope,
    guardTab: () => checkBoundShareTab(tools, binding, pin.sha256)});
  const upper = await observe();
  assert.equal(upper.source_root_id, 'only-root');
  assert.equal(upper.size_bytes, 4000);
  assert.equal(upper.size_kind, 'upper_bound_bytes');
  const scope = {acquisition_scope: 'project_folder', roots, size_evidence: {kind: 'upper_bound_bytes', bytes: 4000}};
  const item = {source_revision: upper.source_revision, range_manifest_ref: {sha256: 'a'.repeat(64)}};
  assert.equal(matchProjectFolder(scope, upper, item).range_manifest_sha256, 'a'.repeat(64));
  assert.equal(matchProjectFolder(scope, {...upper, size_bytes: 3999}, item).size_bytes, 3999);
  assert.throws(() => matchProjectFolder(scope, {...upper, size_bytes: 4001}, item), /SCOPE_MISMATCH/);
  assert.throws(() => matchProjectFolder(scope, {...upper, size_bytes: 0}, item), /SCOPE_MISMATCH/);
  label = '总大小 3,937 B';
  const exact = await observe();
  assert.equal(matchProjectFolder(scope, exact, item).size_bytes, 3937);
  const exactScope = {...scope, size_evidence: {kind: 'exact_bytes', bytes: 3937}};
  assert.equal(matchProjectFolder(exactScope, exact, item).size_bytes, 3937);
  assert.throws(() => matchProjectFolder(exactScope, {...exact, size_bytes: 3936}, item), /SCOPE_MISMATCH/);
  assert.throws(() => matchProjectFolder(exactScope, {...exact, size_kind: 'upper_bound_bytes'}, item), /SCOPE_MISMATCH/);
  const basisRef = {path: '_exchange/dsh/catalog/900001-capacity-fixture.json', sha256: 'c'.repeat(64)};
  const estimate = {...scope, size_evidence: {...scope.size_evidence,
    evidence_class: 'prior_official_listing_estimate', basis_ref: basisRef}};
  label = null;
  await assert.rejects(observe(scope), /SIZE_NOT_VERIFIED/);
  const unknownScope={...scope,capacity_policy_ref:elasticPolicy,size_evidence:{kind:'unknown',
    evidence_class:'normal_ui_official_folder_size_unavailable'}};
  const unknown=await observe(unknownScope);
  assert.equal(unknown.size_bytes,null);
  assert.equal(matchProjectFolder(unknownScope,unknown,item).size_kind,'unknown');
  assert.throws(()=>matchProjectFolder(unknownScope,{...unknown,size_bytes:0},item),/SCOPE_MISMATCH/);
  assert.throws(()=>matchProjectFolder({...unknownScope,capacity_policy_ref:null},unknown,item),/SCOPE_MISMATCH/);
  label='4,001 B';
  assert.equal(matchProjectFolder(unknownScope,await observe(unknownScope),item).size_bytes,4001);
  label=null;
  const carried = await observe(estimate);
  assert.equal(matchProjectFolder(estimate, carried, item).size_bytes, 4000);
  assert.throws(() => matchProjectFolder(estimate, {...carried, basis_ref: {...basisRef, sha256: 'd'.repeat(64)}}, item), /SCOPE_MISMATCH/);
  label = '4,001 B';
  const contradicted = await observe(estimate);
  assert.throws(() => matchProjectFolder(estimate, contradicted, item), /SCOPE_MISMATCH/);
  label = '3.9 KB';
  await assert.rejects(observe(estimate), /ROOT_NOT_VERIFIED/);
  const parentReads = domReads;
  parent = false;
  await assert.rejects(observe(estimate), /ROOT_NOT_VERIFIED/);
  assert.equal(domReads, parentReads);
});

test('elastic transfer uses fresh official free space, respects a known size, and stops when full',async()=>{
 const floor=100_000_000_000;
 const observation={schema:'wangzjk-capacity-ui.v1',evidence_class:'normal_ui_dom',source_url:account,
  observed_at:new Date().toISOString(),account_matches:true,capacity_region_confirmed:true,total_bytes:500,used_bytes:450};
 const read=(fact,policy)=>observeTransferCapacity(async()=>fact,{minimumFreeBytes:floor},policy);
 const room=await read(observation,elasticPolicy);
 assert.equal(room.remaining_bytes,50);
 assert.equal(room.minimum_free_bytes,floor);
 assert(v4Capacity(room,null,floor,elasticPolicy));
 assert(v4Capacity(room,50,floor,elasticPolicy));
 assert(!v4Capacity(room,51,floor,elasticPolicy));
 assert(!v4Capacity(room,0,floor,elasticPolicy));
 assert(!v4Capacity(room,null,floor));
 assert.equal((await read(observation,null)).allow,false);
 assert.equal((await read({...observation,used_bytes:500},elasticPolicy)).allow,false);
 assert.equal((await read({...observation,account_matches:false},elasticPolicy)).allow,false);
 assert.equal((await read({...observation,observed_at:new Date(Date.now()-31000).toISOString()},elasticPolicy)).allow,false);
 await assert.rejects(read(observation,{}),/VERIFIED_ELASTIC_CAPACITY_POLICY_REQUIRED/);
});

test('fresh selected official account proof authorizes only the pinned share mother scope',async()=>{
 const request='transfer-'+'a'.repeat(40);
 const selected={browserSession:'browser:10000000-1000-4000-8000-100000000000',
  accountTab:'tab:10000000-2000-4000-8000-100000000000',target:'/apps/教育分析学习/wangzjk.com',
  selectionRef:{path:`_exchange/control/decisions/${request}-current-account.json`,sha256:'1'.repeat(64)},
  receiptRef:{path:`_exchange/dsh/receipts/${request}-scope-${'2'.repeat(24)}.json`,sha256:'3'.repeat(64)}};
 const currentAccount={...selected,liveProof:{...selected,loggedIn:true,documentId:'100000',verifiedAt:new Date().toISOString()}};
 const pin={sha256:sha(share),epoch:100000};
 const visible={getClientRects:()=>[1],closest:()=>null};
 const size={...visible,innerText:'8个文件',getAttribute:key=>key==='title'?'最多 4,000 字节':null};
 const label={...visible,innerText:'资料',getAttribute:()=>null};
 const row={...visible,getAttribute:()=> 'one-root',querySelector:s=>s==='a.filename'?label:size};
 const context=createContext({location:new URL(share),window:{wzBoundShareDocument:{isRoot:()=>true,isCurrent:()=>true}},
  document:{title:'百度网盘',body:{textContent:'另一个当前选定账号'},querySelectorAll:s=>s==='dd[data-file-key]'?[row]:
    s==='.share-header-sub-item'?[{...visible,innerText:'共1个文件'}]:[]},getComputedStyle:()=>({visibility:'visible'})});
 const tools={dsh_browser_challenge:async()=>({blocked:false}),dsh_browser_execute:async input=>{
  protectedArguments(input);context.arguments=input.args;
  return {ok:true,value:JSON.stringify(runInContext(input.script,context))};
 }};
 const scope={destination:selected.target,acquisition_scope:'project_folder',roots:[{name:'资料',source_id:'one-root',is_dir:true,size:0}]};
 const read=value=>observeOpenedProjectFolder(tools,{documentPin:pin,guardTab:async()=>{},scope,currentAccount:value});
 assert.equal((await read(currentAccount)).size_bytes,4000);
 await assert.rejects(read(null),/ROOT_NOT_VERIFIED/);
 await assert.rejects(read({...currentAccount,liveProof:{...currentAccount.liveProof,verifiedAt:'2020-01-01T00:00:00Z'}}),/ROOT_NOT_VERIFIED/);
 context.document.title='百度网盘 安全验证';
 await assert.rejects(read(currentAccount),/ROOT_NOT_VERIFIED/);
});
