import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';
import {capacityFact,captureCapacityDOM,createCapacityInspector} from '../capacity-ui.mjs';
import {evaluateCapacity,MIN_FREE_BYTES} from '../capacity-guard.mjs';
import {currentAccountDOM,isPrivateTarget,proveCurrentAccountTab} from '../current-account-ui.mjs';
import {configuredQuickUi,validCloudTarget} from '../browser-runtime-config.mjs';
const NOW=Date.parse('2026-11-17T01:00:00.000Z');
const legacySettings=Object.freeze({targetRoot:'/apps/Synthetic/Inbox',legacyAccountLabel:'synthetic account label'});
const quickUiSource=await readFile(new URL('../quick-ui.js',import.meta.url),'utf8');
test('late capacity reads the bound fresh account document without source navigation or retimestamping',async()=>{
 let clock=NOW,calls=[],currentDoc=String(NOW+30000);const binding={panTab:'p',siteTab:'s',accountTab:'a',browserSession:'owned'};
 const tools={read:async()=>({totalLines:1,lines:[{text:JSON.stringify(binding)}]}),dsh_browser_session:async()=>({session:'owned',tabs:[{id:'p',url:'https://pan.baidu.com/s/test',active:true},{id:'s',url:'https://www.wangzjk.com/page/1'},{id:'a',url:'https://pan.baidu.com/disk/main'}]}),dsh_browser_switch_tab:async({tabId})=>{calls.push(tabId);return {switched:true}},dsh_browser_do:async()=>({ok:true}),dsh_browser_execute:async({script})=>({ok:true,value:JSON.stringify(script.includes('document_started_at')?raw({observed_at:new Date(clock).toISOString(),document_id:currentDoc,document_started_at:new Date(Number(currentDoc)).toISOString(),directory:'/target'}):raw())})};
 const f=createCapacityInspector(tools,{now:()=>clock,legacySettings});await f({stage:'before_prepare',article_id:'x'});clock=NOW+31000;const expected=currentDoc;const context={stage:'before_click',article_id:'x',destination:'/target',target_inventory:{evidence_class:'normal_ui_read_response',coverage:{document_id:expected}}};const fact=await f(context);assert.equal(fact.observed_at,new Date(NOW+30000).toISOString());assert.deepEqual(calls,['a','p']);assert.equal(evaluateCapacity(fact,{now:clock}).allow,true);currentDoc=String(NOW+31000);assert.equal(await f(context),null);assert.equal(calls.at(-1),'p');
});

const raw=(changes={})=>({schema:'wangzjk-capacity-ui.v1',evidence_class:'normal_ui_dom',source_url:'https://pan.baidu.com/disk/main',observed_at:new Date(NOW).toISOString(),account_matches:true,capacity_region_confirmed:true,capacity_text:'2175G/5125G',...changes});
test('observed quota caption uses conservative rounding bounds',()=>{const f=capacityFact(raw());assert.equal(f.used_bytes,2176*1000**3);assert.equal(f.total_bytes,5124*1000**3);assert.equal(f.total_bytes-f.used_bytes,2948*1000**3);assert.equal(evaluateCapacity(f,{now:NOW}).allow,true)});
test('malformed/ambiguous captions are not byte evidence',()=>{for(const text of ['',null,'free 3TB','2175/5125','NaNG/5125G','2175G/5125G or 0G/99999G'])assert.equal(capacityFact(raw({capacity_text:text})),null);assert.equal(capacityFact(raw({capacity_region_confirmed:false})),null)});
test('rounded threshold cannot manufacture spare bytes',()=>{const f=capacityFact(raw({capacity_text:'4123GB/4225GB'}));assert.equal(evaluateCapacity(f,{now:NOW}).allow,false);assert.equal(f.total_bytes-f.used_bytes,MIN_FREE_BYTES)});
test('DOM extraction only trusts the observed sidebar selector and visible unique node',()=>{let selector;const location={origin:'https://pan.baidu.com',pathname:'/disk/main'};const caption={textContent:'2175G/5125G',getClientRects:()=>[{}]};let rows=[caption];const document={body:{textContent:legacySettings.legacyAccountLabel},querySelectorAll:s=>{selector=s;return rows}};const run=()=>vm.runInNewContext('('+captureCapacityDOM.toString()+')(null,null,label)',{document,location,label:legacySettings.legacyAccountLabel});assert.equal(run().capacity_text,'2175G/5125G');assert.equal(selector,'.wp-s-aside-nav__quota-body-text');rows=[caption,caption];assert.equal(run().capacity_region_confirmed,false);rows=[];assert.equal(run().capacity_text,null)});
function fixture(changes={}){const calls=[];const binding={panTab:'pan',siteTab:'site',browserSession:'owned'};const tabs=[{id:'pan',url:'https://pan.baidu.com/s/fixture',active:true},{id:'site',url:'https://www.wangzjk.com/page/40',active:false}];const tools={read:async()=>({totalLines:1,lines:[{text:JSON.stringify(binding)}]}),dsh_browser_session:async()=>({session:changes.session||'owned',tabs:changes.tabs||tabs}),dsh_browser_switch_tab:async()=>{calls.push('switch')},dsh_browser_do:async value=>{calls.push(value);return {ok:changes.navOK!==false}},dsh_browser_execute:async()=>({ok:true,value:JSON.stringify(raw())}),dsh_browser_back:async()=>{calls.push('back')},dsh_browser_wait:async()=>({ready:changes.backReady!==false})};return {calls,inspect:createCapacityInspector(tools,{now:()=>NOW,legacySettings:changes.withoutSettings?null:legacySettings})}}
test('no local legacy settings means no navigation or capacity proof',async()=>{const f=fixture({withoutSettings:true});assert.equal(await f.inspect({stage:'before_prepare',article_id:'a'}),null);assert.equal(f.calls.length,0)});
test('no original binding means no navigation/capacity proof',async()=>{const f=fixture({session:'other'});assert.equal(await f.inspect({stage:'before_prepare',article_id:'a'}),null);assert.equal(f.calls.length,0)});
test('one source snapshot retains its actual observation time and is not reused for another source',async()=>{const f=fixture();const first=await f.inspect({stage:'before_prepare',article_id:'a'});assert.equal(first.observed_at,raw().observed_at);assert.equal((await f.inspect({stage:'before_claim',article_id:'a'})).observed_at,first.observed_at);assert.equal(await f.inspect({stage:'before_claim',article_id:'b'}),null);assert.equal(f.calls.length,1);assert.ok(f.calls[0].steps[0].open.url.includes('pan.baidu.com/disk/main'));assert.ok(!f.calls[0].steps[0].open.url.includes('undefined'))});
test('unready navigation returns no proof',async()=>{const f=fixture({navOK:false});assert.equal(await f.inspect({stage:'before_prepare',article_id:'a'}),null)});
test('explicit reuse restores current source only through real back/readiness',async()=>{const f=fixture();assert.ok(await f.inspect({stage:'before_prepare',article_id:'a',preserve_current:true}));assert.ok(f.calls.includes('back'));const bad=fixture({backReady:false});assert.equal(await bad.inspect({stage:'before_prepare',article_id:'a',preserve_current:true}),null)});
test('SI GB cannot be inflated into GiB at the reserve boundary',()=>{const f=capacityFact(raw({capacity_text:'0GB/102GB'}));assert.equal(f.total_bytes,101e9);assert.equal(evaluateCapacity(f,{now:NOW}).allow,false)});
test('explicit binary and bare captions retain conservative semantics',()=>{const binary=capacityFact(raw({capacity_text:'0GiB/102GiB'}));assert.equal(evaluateCapacity(binary,{now:NOW}).allow,true);const bare=capacityFact(raw({capacity_text:'0G/102G'}));assert.equal(evaluateCapacity(bare,{now:NOW}).allow,false)});

test('real factory waits for nonempty quota text and captures it atomically',async()=>{
 let caption='',callback;const binding={panTab:'pan',siteTab:'site',browserSession:'owned'};
 const document={body:{textContent:legacySettings.legacyAccountLabel},querySelectorAll:s=>{assert.equal(s,'.wp-s-aside-nav__quota-body-text');return [{get textContent(){return caption},getClientRects:()=>[{}]}]}};
 class Observer{constructor(cb){callback=cb}observe(){queueMicrotask(()=>{caption='2175G/5125G';callback()})}disconnect(){}}
 const tools={read:async()=>({totalLines:1,lines:[{text:JSON.stringify(binding)}]}),dsh_browser_session:async()=>({session:'owned',tabs:[{id:'pan',url:'https://pan.baidu.com/disk/main',active:true},{id:'site',url:'https://www.wangzjk.com/page/40'}]}),dsh_browser_do:async()=>({ok:true}),dsh_browser_execute:async({script})=>({ok:true,value:await vm.runInNewContext(script,{document,location:{origin:'https://pan.baidu.com',pathname:'/disk/main'},MutationObserver:Observer,setTimeout,clearTimeout,queueMicrotask})})};
 const fact=await createCapacityInspector(tools,{legacySettings})({stage:'before_prepare',article_id:'a'});assert.equal(fact.total_bytes-fact.used_bytes,2948e9);assert.equal(caption,'2175G/5125G');
});

for(const [label,offset,allowed]of [['bounded renderer skew',1,true],['unbounded future',1001,false],['stale cached result',-1001,false]])test('factory reconciles only same-read clock '+label,async()=>{
 const binding={panTab:'p',siteTab:'s',browserSession:'owned'};
 const tools={read:async()=>({totalLines:1,lines:[{text:JSON.stringify(binding)}]}),dsh_browser_session:async()=>({session:'owned',tabs:[{id:'p',url:'https://pan.baidu.com/disk/main',active:true},{id:'s',url:'https://www.wangzjk.com/page/40'}]}),dsh_browser_do:async()=>({ok:true}),dsh_browser_execute:async()=>({ok:true,value:JSON.stringify(raw({observed_at:new Date(NOW+offset).toISOString()}))})};
 const f=await createCapacityInspector(tools,{now:()=>NOW,legacySettings})({stage:'before_prepare',article_id:'a'});assert.equal(!!f,allowed);if(allowed){assert.equal(f.observed_at,new Date(NOW).toISOString());assert.equal(f.browser_observed_at,new Date(NOW+offset).toISOString());assert.equal(evaluateCapacity(f,{now:NOW}).allow,true)}
});

for(const target of ['/apps/SYNTHETIC/收件','/Worldanalysis'])test('selected current account requires its bound official tab and conservative quota at '+target,async()=>{
 const request='transfer-'+'c'.repeat(40);
 const binding={browserSession:'browser:10000000-1000-4000-8000-100000000000',accountTab:'tab:10000000-2000-4000-8000-100000000000',panTab:'pan'};
 const selection={browserSession:binding.browserSession,accountTab:binding.accountTab,target,
  selectionRef:{path:`_exchange/control/decisions/${request}-current-account.json`,sha256:'1'.repeat(64)},
  receiptRef:{path:`_exchange/dsh/receipts/${request}-scope-${'2'.repeat(24)}.json`,sha256:'3'.repeat(64)}};
 let active=binding.panTab;
 const tools={
  dsh_browser_session:async()=>({session:binding.browserSession,tabs:[
    {id:binding.panTab,url:'https://pan.baidu.com/s/1fixture',active:active===binding.panTab},
    {id:binding.accountTab,url:'https://pan.baidu.com/disk/main',active:active===binding.accountTab}]}),
  dsh_browser_switch_tab:async({tabId})=>{active=tabId;return {switched:true}},
  dsh_browser_challenge:async()=>({blocked:false}),
  dsh_browser_execute:async({script})=>({ok:true,value:JSON.stringify(script.includes('let displaySha')?
    {loggedIn:true,displaySha:null,documentId:String(NOW)}:raw({capacity_text:'4067G/5125G'}))})};
 await assert.rejects(proveCurrentAccountTab(tools,selection),/BOUND_CURRENT_ACCOUNT_TAB/);
 const read=createCapacityInspector(tools,{now:()=>NOW,browserBinding:binding,keepShareOpen:true,currentAccount:selection});
 const fact=await read({stage:'before_prepare',article_id:'166295',destination:target});
 assert.equal(fact.used_bytes,4068*1024**3);
 assert.equal(fact.total_bytes,5124*1000**3);
 assert.ok(fact.total_bytes-fact.used_bytes>200_060_846_066);
 assert.equal(read.currentAccountProof().loggedIn,true);
 assert.equal(active,binding.panTab);
 assert.equal(await read({stage:'before_prepare',article_id:'166295',destination:target+'/different'}),null);
 const search={getClientRects:()=>[{}],closest:()=>null};
 const location={origin:'https://pan.baidu.com',pathname:'/disk/main'};
 const accountDOM=(title)=>vm.runInNewContext('('+currentAccountDOM.toString()+')()',{
  location,document:{title,querySelectorAll:s=>s==='input[placeholder="搜索我的文件"]'?[search]:[]},
  performance:{timeOrigin:NOW},getComputedStyle:()=>({visibility:'visible'})});
 assert.equal(accountDOM('我的网盘').loggedIn,true);
 assert.equal(accountDOM('安全验证').loggedIn,false);
});

test('the exact current root works without widening legacy configuration or accepting lookalike destinations',()=>{
 assert.equal(isPrivateTarget('/Worldanalysis'),true);
 assert.equal(validCloudTarget('/Worldanalysis'),false);
 const window={};
 const installed=vm.runInNewContext(configuredQuickUi(quickUiSource,'/Worldanalysis'),{window,location:{hostname:'pan.baidu.com'}});
 assert.equal(installed.installed,true);assert.equal(installed.final_submit,false);
 assert.equal(window.wzQuickPage.targetRoot,'/Worldanalysis');assert.equal(window.wzQuickPage.account(),false);
 for(const value of ['/Worldanalysis/child','/Worldanalysis/','/worldanalysis',' /Worldanalysis','/Worldanalysis%2fchild','/Worldanalysis\\child',null]){
  assert.equal(isPrivateTarget(value),false);
  assert.throws(()=>configuredQuickUi('({})',value),/PINNED_CLOUD_TARGET_REQUIRED/);
 }
});
