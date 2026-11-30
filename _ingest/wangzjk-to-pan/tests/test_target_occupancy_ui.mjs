// Pure synthetic page-issued read response fixtures, no browser/network/state IO.
import test from 'node:test';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import {createTargetListObserver,createTargetOccupancyInspector} from '../target-occupancy-ui.mjs';
import {createTargetOccupancyGuard} from '../target-occupancy-guard.mjs';
import {persistTargetInventoryReference} from '../fast-agent.mjs';
import {createHash} from 'node:crypto';
const DIR='/apps/教育分析学习/wangzjk.com/01_SYNTHETIC',T=Date.parse('2026-11-17T00:00:00Z');
const ctx={origin:'https://pan.baidu.com',pathname:'/disk/main',directory:DIR,category:'all',search:null,document_id:'SYNTHETIC-DOCUMENT'};
const url=(page=1,size=2,extra='')=>'https://pan.baidu.com/api/list?dir='+encodeURIComponent(DIR)+'&page='+page+'&num='+size+'&order=time&desc=1&bdstoken=DO_NOT_EXPORT'+extra;
const row=(name,id=name)=>({fs_id:id,server_filename:name,path:DIR+'/'+name,isdir:1,size:0});
function page(o,n,rows,more=null,at=T+n*100,extra=''){const q=o.begin('GET',url(n,2,extra),ctx,at);o.receive(q,{errno:0,list:rows,...(more===null?{}:{has_more:more})},200,ctx,at+10);}
function fixture(){const o=createTargetListObserver();page(o,1,[row('one'),row('two')]);page(o,2,[row('three')]);return o;}
function inventory(s){return {schema:'wangzjk-target-occupancy.v1',complete:true,includes_files:true,evidence_class:'normal_ui_read_response',page_url:'https://pan.baidu.com/disk/main',account_ref:'pan-current-authorized-account',destination:DIR,observed_at:s.observed_at,total_children:s.total_children,children:s.children,coverage:s.coverage};}
test('only complete contiguous real-response-shaped pages form inventory',()=>{const s=fixture().status(DIR,T+1000);assert.equal(s.complete,true);assert.equal(s.total_children,3);assert.deepEqual(s.coverage.pages.map(p=>p.count),[2,1]);assert.equal(s.coverage.terminal,'short_page');assert.equal(createTargetOccupancyGuard().check(inventory(s),DIR,[{name:'new'}],T+1000).allow,true);});
test('one full page is NOT terminal',()=>{const o=createTargetListObserver();page(o,1,[row('one'),row('two')]);assert.equal(o.status(DIR,T+1000).complete,false);});
test('explicit no-more permits full final page',()=>{const o=createTargetListObserver();page(o,1,[row('one'),row('two')],false);assert.equal(o.status(DIR,T+1000).complete,true);assert.equal(o.status(DIR,T+1000).coverage.terminal,'explicit_no_more');});
test('empty API terminal is distinct from empty DOM',()=>{const o=createTargetListObserver();assert.equal(o.status(DIR,T).complete,false);page(o,1,[]);assert.equal(o.status(DIR,T+1000).complete,true);});
test('a short page claiming more contradicts terminal',()=>{const o=createTargetListObserver();page(o,1,[row('one')],true);assert.equal(o.status(DIR,T+1000).complete,false);});
test('missing middle page cannot imply completeness',()=>{const o=createTargetListObserver();page(o,1,[row('one'),row('two')]);page(o,3,[row('three')]);assert.equal(o.status(DIR,T+1000).complete,false);});
test('duplicate IDs across pages fail closed',()=>{const o=createTargetListObserver();page(o,1,[row('one','same'),row('two')]);page(o,2,[row('three','same')]);assert.equal(o.status(DIR,T+1000).complete,false);});
test('ordinary files and raw NBSP names are preserved',()=>{const o=createTargetListObserver();page(o,1,[{...row('raw\u00a0name'),isdir:0,size:8}]);const s=o.status(DIR,T+1000);assert.equal(s.complete,true);assert.equal(s.children[0].is_dir,false);assert.equal(s.children[0].name,'raw\u00a0name');assert.equal(s.children[0].size,8);});
for(const [label,method,where]of [['write','POST',url()],['other host','GET',url().replace('pan.baidu.com','example.invalid')],['write route','GET',url().replace('/api/list','/api/transfer')],['package descendants','GET',url().replace(encodeURIComponent(DIR),encodeURIComponent(DIR+'/PACKAGE'))]])test('ignores '+label,()=>assert.equal(createTargetListObserver().begin(method,where,ctx,T),null));
for(const extra of ['&folder=1','&isdir=1','&file_type=video','&category=1'])test('filtered view is not all-type coverage '+extra,()=>{const o=createTargetListObserver();page(o,1,[],null,T,extra);assert.equal(o.status(DIR,T+1000).complete,false);});
test('credentials in a real-shaped request never enter captured data',()=>{const o=fixture();assert.equal(JSON.stringify(o.status(DIR,T+1000)).includes('DO_NOT_EXPORT'),false);});
test('late prior generation cannot replace a newer capture',()=>{const o=createTargetListObserver(),old=o.begin('GET',url(),ctx,T),current=o.begin('GET',url(),ctx,T+100);o.receive(old,{errno:0,list:[row('old')]},200,ctx,T+200);o.receive(current,{errno:0,list:[row('new')]},200,ctx,T+300);assert.deepEqual(o.status(DIR,T+1000).children.map(x=>x.name),['new']);});
test('owner document replacement fails closed',()=>{const o=createTargetListObserver(),q=o.begin('GET',url(),ctx,T);o.receive(q,{errno:0,list:[]},200,{...ctx,document_id:'OTHER'},T+10);assert.equal(o.status(DIR,T+1000).complete,false);});
for(const [http,errno]of [[401,0],[403,0],[429,0],[200,113],[500,0]])test('error response cannot prove inventory '+http+'/'+errno,()=>{const o=createTargetListObserver(),q=o.begin('GET',url(),ctx,T);o.receive(q,{errno,list:[]},http,ctx,T+10);assert.equal(o.status(DIR,T+1000).complete,false);});
test('unsafe ID precision or wrong path cannot become metadata',()=>{for(const bad of [{...row('x'),fs_id:9007199254740992},{...row('x'),path:'/OTHER/x'}]){const o=createTargetListObserver();page(o,1,[bad]);assert.equal(o.status(DIR,T+1000).complete,false);}});
test('oldest request bounds snapshot freshness',()=>assert.equal(fixture().status(DIR,T+30101).complete,false));
test('coverage must match rows, directory, timestamps and terminal',()=>{const base=inventory(fixture().status(DIR,T+1000)),g=createTargetOccupancyGuard();for(const mutate of [i=>i.coverage.pages[1].page=3,i=>i.coverage.returned_count=9,i=>i.coverage.directory='/OTHER',i=>i.coverage.all_types=false,i=>i.coverage.pages[1].has_more=true,i=>i.coverage.pages[0].request_started_at=new Date(T+2000).toISOString()]){const i=structuredClone(base);mutate(i);assert.equal(g.check(i,DIR,[{name:'new'}],T+1000).allow,false);}});
test('wrong original session or category refuses before UI actions',async()=>{assert.throws(()=>createTargetOccupancyInspector({},{}),/ORIGINAL_PINNED/);const fn=createTargetOccupancyInspector({dsh_browser_session:async()=>({session:'OTHER',tabs:[]})},{sessionId:'ORIGINAL',panTab:'PAN',accountTab:'ACCOUNT'});await assert.rejects(fn({destination:DIR}),/ORIGINAL_TARGET_SESSION/);await assert.rejects(fn({destination:DIR+'/PACKAGE'}),/EXACT_ARCHIVE_CATEGORY/);});
test('immutable inventory reference uses create-only exact UTF8 JSON hash',async()=>{let saved;const ref=await persistTargetInventoryReference({ops_write_file:async args=>{saved=args;return {status:'completed',data:{revision:createHash('sha256').update(args.content,'utf8').digest('hex')}};}},inventory(fixture().status(DIR,T+1000)));assert.equal(saved.expectedRevision,'absent');assert.ok(ref.path.startsWith('state/evidence/target-occupancy-')&&ref.path.endsWith('.json'));assert.deepEqual(JSON.parse(saved.content),inventory(fixture().status(DIR,T+1000)));assert.equal(ref.sha256,createHash('sha256').update(saved.content,'utf8').digest('hex'));});
test('unknown or partial immutable write never yields reference',async()=>{await assert.rejects(persistTargetInventoryReference({ops_write_file:async()=>({status:'unknown'})},{synthetic:true}),/WRITE_NOT_PROVEN/);});
function transportFixture(){
  class X extends EventTarget {open(method,url){this.responseURL=url;}send(){this.sent=(this.sent||0)+1;}reply(value,url=this.responseURL){this.status=200;this.responseType='json';this.response=value;this.responseURL=url;this.dispatchEvent(new Event('load'));}}
  const location=new URL('https://pan.baidu.com/disk/main#/index?category=all&path='+encodeURIComponent(DIR));
  const window={};const observer=vm.runInNewContext('('+createTargetListObserver.toString()+')()',{URL,URLSearchParams,Date,Map,WeakMap,Object,Number,String,Array,JSON,Reflect,location,performance:{timeOrigin:1},XMLHttpRequest:X,window});observer.install();return {X,observer};
}
test('reused XHR never feeds unrelated response into prior scoped request',()=>{const {X,observer}=transportFixture(),x=new X();x.open('GET',url());x.send();x.reply({errno:0,list:[row('original')]});assert.equal(observer.status(DIR).complete,true);x.open('GET','https://pan.baidu.com/api/OTHER');x.send();x.reply({errno:0,list:[]});assert.equal(observer.status(DIR).total_children,1);assert.equal(x.sent,2);});
test('redirected response URL cannot assert an empty target directory',()=>{const {X,observer}=transportFixture(),x=new X();x.open('GET',url());x.send();x.reply({errno:0,list:[]},url().replace(encodeURIComponent(DIR),encodeURIComponent('/OTHER')));assert.equal(observer.status(DIR).complete,false);assert.equal(observer.status(DIR).error,'LIST_RESPONSE_URL_CHANGED');});
for(const extra of ['&folder=1','&order=name','&desc=0','&page=2'])test('redirected contract cannot change or duplicate '+extra,()=>{const {X,observer}=transportFixture(),x=new X();x.open('GET',url(1,2,'&folder=0'));x.send();x.reply({errno:0,list:[]},url(1,2,'&folder=0')+extra);assert.equal(observer.status(DIR).complete,false);});
for(const extra of ['&dir='+encodeURIComponent(DIR),'&num=2','&folder=0&folder=1','&fileFilter=video'])test('duplicate or unknown filter request ignored '+extra,()=>assert.equal(createTargetListObserver().begin('GET',url(1,2,extra),ctx,T),null));
for(const extra of ['&offset=100','&cursor=hidden','&start=100','&limit=10'])test('unbound pagination coordinate is refused '+extra,()=>assert.equal(createTargetListObserver().begin('GET',url(1,2,extra),ctx,T),null));
function driverFixture({switchReject=false,stale=true,restoreFalse=false,onRestore=()=>{},now=Date.now,directory=DIR,currentAccount=null}={}){
  const sessionId=currentAccount?.browserSession??'S',accountTab=currentAccount?.accountTab??'A',documentId=currentAccount?'42':'DOC';
  const switches=[];let refreshes=0,active='P';const tools={dsh_browser_session:async()=>({session:sessionId,tabs:[
    {id:'P',active:active==='P'},{id:accountTab,url:'https://pan.baidu.com/disk/main',active:active===accountTab}]}),
    dsh_browser_switch_tab:async({tabId})=>{switches.push(tabId);if(tabId===accountTab&&switchReject)throw Error('PARTIAL_SWITCH');if(tabId==='P')onRestore();active=tabId;return {switched:!(tabId==='P'&&restoreFalse)};},
    dsh_browser_hover:async()=>({hovered:true}),dsh_browser_challenge:async()=>({blocked:false}),dsh_browser_refresh:async()=>{refreshes++;return {refreshed:true}},dsh_browser_wait:async()=>({ready:true}),
    dsh_browser_execute:async({script})=>{let value;
      if(script.includes('let displaySha'))value={loggedIn:true,displaySha:null,documentId};
      else if(script.includes('.wp-s-header-user__body-username'))value={personal:true,matches:true,visible_count:1,document_id:documentId};
      else if(script.includes('cached_inventory_probe'))value={context:{directory,category:'all',search:null,document_id:documentId},status:{generation:8,complete:true,pending:0,error:null}};
      else if(script.includes('ordinary_personal_root_route'))value={routed:true};else if(script.includes('FRESH_TARGET_DOCUMENT_REQUIRED'))value={installed:true};
      else if(script==='JSON.stringify(window.wzTargetInventory.context())')value={directory,category:'all',search:null,document_id:documentId};
      else if(script.startsWith('JSON.stringify(window.wzTargetInventory.status'))value={generation:7};
      else if(script.includes('let lastScroll=')){
        const observer=createTargetListObserver(currentAccount?.target??null),at=now()-12;
        const selected={...ctx,directory,document_id:documentId};
        const request=observer.begin('GET',url().replace(encodeURIComponent(DIR),encodeURIComponent(directory)),selected,at);
        observer.receive(request,{errno:0,list:[],has_more:false},200,selected,at+1);
        value={...observer.status(directory,now()),generation:stale?7:8};
      }
      else if(script.includes('const s=window.wzTargetInventory.status'))value={complete:true,generation:8,pending:0,error:null};
      else throw Error('UNEXPECTED_SYNTHETIC_SCRIPT');return {ok:true,value:JSON.stringify(value)};},dsh_browser_click:async()=>({clicked:true})};
  return {switches,refreshes:()=>refreshes,run:createTargetOccupancyInspector(tools,{sessionId,panTab:'P',accountTab,now,currentAccount})};
}
test('timeout cannot return prior complete generation',async()=>{const f=driverFixture();await assert.rejects(f.run({destination:DIR}),/TARGET_LIST_INCOMPLETE/);assert.deepEqual(f.switches,['A','P']);});
test('approved archive root uses the same fresh terminal read and forbids other direct folders',async()=>{
  const frozen={receive_target:'/apps/教育分析学习/wangzjk.com'};
  const f=driverFixture({stale:false,directory:frozen.receive_target});
  const result=await f.run({destination:frozen.receive_target,stage:'before_claim'});
  assert.equal(result.destination,frozen.receive_target);
  assert.equal(result.coverage.directory,frozen.receive_target);
  assert.equal(createTargetOccupancyGuard().check(result,frozen.receive_target,[{name:'待入库母文件夹'}]).allow,true);
  assert.deepEqual(f.switches,['A','P']);
  await assert.rejects(f.run({destination:frozen.receive_target+'/unapproved'}),/EXACT_ARCHIVE_CATEGORY/);
  assert.deepEqual(f.switches,['A','P']);
});
test('selected current account can verify only its exact configured parent and terminal coverage',async()=>{
  const request='transfer-'+'a'.repeat(40),target='/apps/SYNTHETIC/收件';
  const currentAccount={browserSession:'browser:10000000-1000-4000-8000-100000000000',
    accountTab:'tab:10000000-2000-4000-8000-100000000000',target,
    selectionRef:{path:`_exchange/control/decisions/${request}-current-account.json`,sha256:'1'.repeat(64)},
    receiptRef:{path:`_exchange/dsh/receipts/${request}-scope-${'2'.repeat(24)}.json`,sha256:'3'.repeat(64)}};
  const f=driverFixture({stale:false,directory:target,currentAccount});
  const result=await f.run({destination:target,stage:'before_claim'});
  assert.equal(result.complete,true);
  assert.equal(result.coverage.document_id,'42');
  assert.deepEqual(f.switches,[currentAccount.accountTab,'P']);
  await assert.rejects(f.run({destination:DIR}),/APPROVED_CURRENT_ACCOUNT_TARGET_REQUIRED/);
  await assert.rejects(f.run({destination:target+'/01_not_approved'}),/APPROVED_CURRENT_ACCOUNT_TARGET_REQUIRED/);
  assert.deepEqual(f.switches,[currentAccount.accountTab,'P']);
  const child=target+'/01_not_approved';
  assert.equal(createTargetListObserver(target).begin('GET',url().replace(encodeURIComponent(DIR),encodeURIComponent(child)),
    {...ctx,directory:child},T),null);
});
test('partial initial switch rejection still restores original Pan',async()=>{const f=driverFixture({switchReject:true});await assert.rejects(f.run({destination:DIR}),/PARTIAL_SWITCH/);assert.deepEqual(f.switches,['A','P']);});
test('unproven restore cannot return successful inventory',async()=>{const f=driverFixture({stale:false,restoreFalse:true});await assert.rejects(f.run({destination:DIR}),/RESTORE_NOT_PROVEN/);});
test('visible original account proof does not depend on pointer hover',async()=>{const f=driverFixture({stale:false});const v=await f.run({destination:DIR});assert.equal(v.complete,true);assert.ok(f.switches.includes('A'));assert.equal(f.switches.at(-1),'P');});
test('same-source before-click reuses once only with unchanged time/doc/directory/generation',async()=>{const f=driverFixture({stale:false}),source={share_url:'https://pan.baidu.com/s/1SYNTHETIC',observed_at:new Date().toISOString(),roots:[{source_id:'SYNTHETIC',name:'new',is_dir:true,size:0}]};const first=await f.run({destination:DIR,stage:'before_claim',article_id:'SYNTHETIC',source}),second=await f.run({destination:DIR,stage:'before_click',article_id:'SYNTHETIC',source});assert.equal(f.refreshes(),1);assert.equal(second.observed_at,first.observed_at);assert.equal(f.run.metrics().reused_before_click,1);});
test('different source cannot reuse the previous source occupancy',async()=>{const f=driverFixture({stale:false}),source={share_url:'https://pan.baidu.com/s/1SYNTHETIC',observed_at:new Date().toISOString(),roots:[{source_id:'SYNTHETIC',name:'new',is_dir:true,size:0}]};await f.run({destination:DIR,stage:'before_claim',article_id:'A',source});await f.run({destination:DIR,stage:'before_click',article_id:'B',source});assert.equal(f.refreshes(),2);assert.equal(f.run.metrics().reused_before_click,0);});
test('delayed return crossing ten seconds rejects reused snapshot',async()=>{let time=Date.now(),returns=0;const f=driverFixture({stale:false,now:()=>time,onRestore:()=>{if(++returns===2)time+=11000}}),source={share_url:'https://pan.baidu.com/s/1SYNTHETIC',observed_at:new Date(time).toISOString(),roots:[{source_id:'S',name:'new',is_dir:true,size:0}]};await f.run({destination:DIR,stage:'before_claim',article_id:'A',source});time=Date.now();await assert.rejects(f.run({destination:DIR,stage:'before_click',article_id:'A',source}),/EXPIRED_ON_RETURN/);});
test('eight-second eligibility margin chooses fresh read without retimestamping',async()=>{let time=Date.now();const f=driverFixture({stale:false,now:()=>time}),source={share_url:'https://pan.baidu.com/s/1SYNTHETIC',observed_at:new Date(time).toISOString(),roots:[{source_id:'S',name:'new',is_dir:true,size:0}]};await f.run({destination:DIR,stage:'before_claim',article_id:'A',source});time=Date.now()+8500;await f.run({destination:DIR,stage:'before_click',article_id:'A',source});assert.equal(f.refreshes(),2);assert.equal(f.run.metrics().reused_before_click,0);});
test('mandatory guard enforces ten seconds on reused inventory before final tap',()=>{const s=fixture().status(DIR,T+1000),i={...inventory(s),freshness_limit_ms:10000};assert.equal(createTargetOccupancyGuard().check(i,DIR,[{name:'new'}],T+10200).allow,false);});
