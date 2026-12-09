/** DSH bounded orchestrator. Pass the declared tools object.
 * Normal browser UI only; no private submit API, cookie or account switching.
 * Local Python uses shell-free execFile, never a fallback around a denial.
 */
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {fileURLToPath} from 'node:url';
import {createTargetOccupancyGuard} from './target-occupancy-guard.mjs';
import {configuredQuickUi, readLegacyBrowserSettings} from './browser-runtime-config.mjs';
const occupancyBootstrap='(()=>{if(window.wzTargetOccupancy){if(window.wzTargetOccupancy.version!=="20261117.3")throw Error("FRESH_TARGET_GUARD_DOCUMENT_REQUIRED");return;}Object.defineProperty(window,"wzTargetOccupancy",{value:('+createTargetOccupancyGuard.toString()+')(),writable:false,configurable:false});})()';
const execute=promisify(execFile);
const ROOT=fileURLToPath(new URL('.',import.meta.url)).replaceAll('\\','/').replace(/\/$/,'');
const WORKSPACE=fileURLToPath(new URL('../../',import.meta.url)).replaceAll('\\','/').replace(/\/$/,'');
const nativeRevision=new URL(import.meta.url).searchParams.get('waNativeEngine');
function projectUi(relativePath) {
  const url=new URL(relativePath,import.meta.url);
  if(nativeRevision!==null)url.searchParams.set('waNativeEngine',nativeRevision);
  return import(url.href);
}
// A native load snapshots both modules up front. Ordinary PTC and fixture imports remain lazy.
const pinnedSourceUi=nativeRevision===null?null:await projectUi('./v4-source-ui.mjs');
export async function loadV4SourceUi(){return pinnedSourceUi??projectUi('./v4-source-ui.mjs');}
const PYTHON=WORKSPACE+'/.runtime/dsh-worldanalysis/runtime/resources/runtime/primary-runtime/dependencies/python/python.exe';
const OPTIONS={cwd:WORKSPACE,encoding:'utf8',timeout:45000,maxBuffer:2*1024*1024,env:{PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'}};
// Forward only the explicitly authorized provider settings, never the entire host
// environment (which can contain unrelated tokens, cookies or proxy credentials).
export function pythonEnvironment(env=process.env){
  const result={PYTHONUTF8:'1',PYTHONDONTWRITEBYTECODE:'1'};
  try{
    if(!env||typeof env!=='object'||Array.isArray(env))throw Error();
    for(const key of ['CAPMONSTER_API_KEY','CAPMONSTER_ENABLED','CAPMONSTER_TIMEOUT_SECONDS']){
      const d=Object.getOwnPropertyDescriptor(env,key);
      if(!d)continue;
      if(!Object.hasOwn(d,'value')||typeof d.value!=='string'||d.value.length>256||d.value.includes('\u0000'))throw Error();
      result[key]=d.value;
    }
  }catch{throw Error('CAPMONSTER_ENVIRONMENT_INVALID')}
  return result;
}
async function python(args){return (await execute(PYTHON,['-B',...args],OPTIONS)).stdout}
// Unrelated journal/discovery commands never receive the provider key.
export async function persistTargetInventoryReference(tools,inventory){
  const {createHash,randomUUID}=await import('node:crypto');
  const content=JSON.stringify(inventory,null,2)+'\n';
  if(Buffer.byteLength(content,'utf8')>4*1024*1024)throw Error('TARGET_INVENTORY_FILE_LIMIT');
  const path='state/evidence/target-occupancy-'+randomUUID()+'.json';
  const sha256=createHash('sha256').update(content,'utf8').digest('hex');
  const result=await tools.ops_write_file({path:ROOT+'/'+path,content,expectedRevision:'absent'});
  if(result.status!=='completed'||result.data?.revision!==sha256){const error=new Error('IMMUTABLE_TARGET_INVENTORY_WRITE_NOT_PROVEN:'+result.status+':'+(result.error?.code||'REVISION_MISMATCH'));error.effectState=result.error?.effectState||'unknown';error.referencePath=path;throw error;}
  return {path,sha256};
}

export function freshSourceDocument(source){
  try{
    const legacy=typeof source==='string';
    const matches=legacy?location.origin+location.pathname===source:window.wzBoundShareDocument?.isCurrent(source)===true;
    const age=performance.now();
    return matches&&['interactive','complete'].includes(document.readyState)&&Number.isFinite(performance.timeOrigin)
      &&performance.timeOrigin>0&&Number.isFinite(age)&&age>=0&&(!legacy||age<=120000);
  }catch{return false;}
}
function adapterRegistration(p){
  const u=p?.ui_adapter;
  return u?.enabled===true&&u.registered===true&&u.kind==='baidu_passmod_spin_v1'&&u.sdk_sha256==='6bf101405ee7f73b1ce289f293d7f1cbca15f6c0931d860705c69812d3f07d49'&&/^state\/evidence\/baidu-spin-live-ui-[0-9a-f-]+\.json$/.test(u.evidence||'')?u:null;
}
async function providerEnvironment(options){
  if(Object.hasOwn(options,'env'))return {env:pythonEnvironment(options.env),source:'explicit_runtime_environment'};
  const configured=await (await import('./capmonster-credentials.mjs')).configuredEnvironment(process.env);
  return {env:pythonEnvironment(configured.env),source:configured.source};
}
export async function capMonsterStatus(options={}){
  try{
    const {runner,policy,timeoutMs}=options;
    if(runner!==undefined){
      if(typeof runner!=='function')throw Error();
      const value=JSON.parse(await runner(['-m','worldanalysis.capmonster','status']));
      if(!value||value.provider!=='capmonster'||typeof value.enabled!=='boolean'||typeof value.key_configured!=='boolean')throw Error();
      return {provider:'capmonster',enabled:value.enabled,key_configured:value.key_configured,
        host_verification_policy:'human_required',automatic_challenge_solving_available:false,
        max_tasks_per_gate_episode:3,original_window_adapter_required:true};
    }
    const p=policy??JSON.parse(await (await import('node:fs/promises')).readFile(ROOT+'/verification-policy.json','utf8'));
    if(!p||p.provider!=='capmonster'||typeof p.enabled!=='boolean'||p.max_tasks_per_gate_episode!==3||p.official_api_origin!=='https://api.capmonster.cloud')throw Error();
    const {createCapMonsterClient}=await import('./capmonster-gateway.mjs');
    const runtime=await providerEnvironment(options);
    const client=createCapMonsterClient({env:runtime.env,enabled:p.enabled,timeoutMs}),ui=adapterRegistration(p);
    let manuallyRecovered=false;if(ui&&options.policy===undefined)try{const fs=await import('node:fs/promises');const state=JSON.parse(await fs.readFile(ROOT+'/state/crawl_state.JSON','utf8'));const b=state.blocks?.['platform:baidu'];manuallyRecovered=b?.resolved===true&&b.resolution?.human_confirmed===true}catch{};
    return {provider:'capmonster',enabled:client.enabled,key_configured:client.keyConfigured,
      host_verification_policy:'human_required',automatic_challenge_solving_available:false,
      max_tasks_per_gate_episode:3,original_window_adapter_required:true,
      configuration_source:'branch_gateway_runtime',credential_source:runtime.source,provider_client_configured:client.configured,
      authentication_status:'not_checked',original_window_status:'not_checked',ui_adapter_status:ui?(manuallyRecovered?'registered_manual_recovered':'registered_live_rejected'):'not_bound',current_gate_recovered_by_human:manuallyRecovered,
      last_ui_validation:ui?(['three_definite_ui_rejections'].includes(ui.last_live_validation)?ui.last_live_validation:'not_verified'):'not_tested',successful_live_captcha_pass:false,
      timeout_ms:client.timeoutMs,
      blockers:[...(!client.enabled?['POLICY_DISABLED']:[]),...(!client.keyConfigured?['ENVIRONMENT_KEY_MISSING_OR_INVALID']:[]),
        ...(client.timeoutMs===null?['PROVIDER_TIMEOUT_INVALID']:[]),...(ui?(manuallyRecovered?[]:['LIVE_CAPTCHA_REJECTED_REQUIRES_HUMAN']):['ORIGINAL_UI_ADAPTER_REQUIRED'])]};
  }catch{throw Error('CAPMONSTER_CONFIGURATION_UNAVAILABLE')}
}
async function command(args){return JSON.parse(await python([ROOT+'/cli.py',...args]))}
async function transaction(mode,data){return JSON.parse(await python([ROOT+'/quick-checkpoint.py',mode,'--data',Buffer.from(JSON.stringify(data),'utf8').toString('base64')]))}
async function source(tools,path){const r=await tools.read({file_path:ROOT+'/'+path});if(r.totalLines!==r.lines.length)throw Error('SOURCE_READ_INCOMPLETE');return r.lines.map(x=>x.text).join('\n')}
async function project(tools,steps,timeoutMs=45000){
  const result=await tools.dsh_browser_do({autoDismiss:false,steps:[...steps,{eval:{script:'String(window.wzQuickPage.size())'}},...Array.from({length:8},(_,i)=>({eval:{script:'window.wzQuickPage.part('+i+')'}}))],timeoutMs});
  if(!result.ok)return {ok:false,result};
  const offset=steps.length,length=Number(result.log[offset].detail);
  if(!Number.isSafeInteger(length)||length<2||length>560)throw Error('EXACT_COMPACT_PROJECTION_REQUIRED');
  const text=result.log.slice(offset+1,offset+1+Math.ceil(length/70)).map(x=>x.detail).join('');
  if(text.length!==length)throw Error('BUSINESS_PROJECTION_TRUNCATED_NO_SUBMIT');
  return {ok:true,value:JSON.parse(text)};
}
async function observedFile(kind,value){
  const script="import sys,json,base64,uuid;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.public_scan import atomic_json;p=Path(sys.argv[1])/'state'/'evidence'/(sys.argv[2]+'-'+uuid.uuid4().hex+'.json');atomic_json(p,json.loads(base64.b64decode(sys.argv[3])));print(str(p))";
  if(!/^[a-z-]+$/.test(kind))throw Error('EVIDENCE_KIND_REQUIRED');
  return (await python(['-c',script,ROOT,kind,Buffer.from(JSON.stringify(value)).toString('base64')])).trim();
}
async function freeze(op,reason,scope){
  const file=await observedFile('unconfirmed',{kind:'transfer_reconciliation',operation_id:op?.operation_id||null,scope,reason,invalid:false,observedAt:new Date().toISOString(),nextAction:'read-only reconciliation; never automatic replay'});
  if(op?.ever_claimed)await command(['ambiguous','--operation',op.operation_id,'--reason',reason]);
  await command(['crawl-defer','--scope',scope,'--reason',reason,'--evidence',file]);
}
async function persistBatchCadence(){
 const script="import sys;from pathlib import Path;from datetime import datetime,timezone;sys.path.insert(0,sys.argv[1]);from lib.public_scan import atomic_json;atomic_json(Path(sys.argv[1])/'state'/'fast-cadence.json',{'schema':'wangzjk-fast-cadence.v1','last_batch_completed_at':datetime.now(timezone.utc).isoformat()})";
 await python(['-c',script,ROOT]);
}
async function panGate(permission=null){
  const script="import sys,json,runpy;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.crawl import CrawlQueue;p=Path(sys.argv[1]);v=CrawlQueue(p/'state').status();permit=json.loads(sys.argv[2]);ignore=runpy.run_path(str(p/'v4-confirmed.py'))['scoped_historical_block'] if permit else lambda a,b:False;print(json.dumps({'blocked':any(d['scope'] in ('site','platform:baidu') and not d['resolved'] and not ignore(d,permit) for d in v['blocks']),'phase':v['phase']}))";
  return JSON.parse(await python(['-c',script,ROOT,JSON.stringify(permission)]));
}
// Keep the existing entrypoint for callers and hand off verification to the operator.
export async function resolveCurrentVerification(){
  return {needs_human:true,reason:'MANUAL_VERIFICATION_REQUIRED',
    platform_gate_cleared:false,cloud_submissions:0};
}
export async function status(){return command(['crawl-status'])}
export async function pendingArticles(limit=4){if(!Number.isInteger(limit)||limit<1||limit>4)throw Error('LIMIT_1_TO_4');return command(['crawl-next','--kind','article','--limit',String(limit)])}
export async function importObservations(facts){
  if(!Array.isArray(facts)||facts.length>4)throw Error('BOUNDED_BROWSER_BATCH_REQUIRED');
  const script="import sys,json,base64,uuid;from pathlib import Path;from types import SimpleNamespace;sys.path.insert(0,sys.argv[1]);import cli;from lib.public_scan import atomic_json;root=Path(sys.argv[1]);items=json.loads(base64.b64decode(sys.argv[2]));out=[]\nfor a in items:\n p=root/'state'/'evidence'/('article-fast-'+uuid.uuid4().hex+'.json');atomic_json(p,a);out.append(cli.import_observation(SimpleNamespace(file=str(p))))\nprint(json.dumps(out,ensure_ascii=False))";
  return JSON.parse(await python(['-c',script,ROOT,Buffer.from(JSON.stringify(facts),'utf8').toString('base64')]));
}
// Recheck the exact claimed root inventory and destination immediately before the
// one trusted save tap. A changed name/type or new same-name occupant is NOT a retry.
export function finalTransferGuard(expected, floor){
  const pinned=expected.source_document;
  if(expected.acquisition_scope==='project_folder'&&(!pinned||window.wzBoundShareDocument?.isRoot?.(pinned)!==true))return false;
  try{const age=performance.now(),source=pinned?window.wzBoundShareDocument?.isCurrent(pinned)===true:location.origin+location.pathname===expected.share_url;
    if(!source||!['interactive','complete'].includes(document.readyState)||!Number.isFinite(performance.timeOrigin)
      ||performance.timeOrigin<=0||!Number.isFinite(age)||age<0||(!pinned&&age>120000))return false;}catch{return false;}
  const w=expected.date_window,d=expected.published_at;
  if(w!=null&&(w.from!=='2026-11-18'||!/^2026-11-2[4-6]$/.test(w.through)||!Number.isSafeInteger(w.candidate_count)||w.candidate_count<1||typeof d!=='string'||!/^2026-11-(?:18|19|2[0-6])$/.test(d)||d<w.from||d>w.through))return false;
  if(!Number.isSafeInteger(floor)||floor<=0)return false;
  const space=expected.capacity,now=Date.now(),at=Date.parse(space?.observed_at);
  if(space?.allow!==true||space.minimum_free_bytes!==floor||!Number.isSafeInteger(space.remaining_bytes)||!Number.isFinite(at)||at>now||now-at>30000)return false;
  const policy=expected.capacity_policy_ref;
  if(policy==null){
    if(space.remaining_bytes<=floor)return false;
  }else{
    const size=expected.package_bytes;
    if(expected.acquisition_scope!=='project_folder'||!/^_exchange[/]control[/]decisions[/]transfer-[a-f0-9]{40}-elastic-capacity[.]json$/.test(policy.path)||
       !/^[a-f0-9]{64}$/.test(policy.sha256)||space.remaining_bytes<=0||
       !(size===null||Number.isSafeInteger(size)&&size>0&&size<=space.remaining_bytes)||space.account_matches!==true||
       space.capacity_region_confirmed!==true||space.evidence_class!=='normal_ui_dom'||space.source_url!=='https://pan.baidu.com/disk/main')return false;
  }
  const c=window.wzPanUI.capture();
  const b=document.querySelector('.wp-modal__panel.share-save-dialog button.wp-base-button--primary');
  if(!b||b.disabled||b.getAttribute('aria-disabled')==='true'||b.textContent.trim()!=='确定')return false;
  const r=b.getBoundingClientRect();
  if(!(r.width>0&&r.height>0)||!b.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)))return false;
  const share=pinned?location.origin+location.pathname.replace(/\/$/,''):expected.share_url;
  if(c.share_url!==share||c.share_root_path!=='/'||c.success_text_visible||
     c.chooser?.selected!==expected.destination||!Array.isArray(c.chooser.child_paths)||
     !Array.isArray(c.roots)||c.roots.length!==expected.roots.length)return false;
  const counts=[...document.querySelectorAll('.share-header-sub-item')].map(x=>x.textContent.trim()).filter(x=>/^共[0-9,]+个文件$/.test(x));
  if(counts.length!==1||Number(counts[0].replace(/[^0-9]/g,''))!==expected.roots.length)return false;
  const canonical=roots=>roots.map(x=>[x.source_id,x.name,x.is_dir,x.size,x.checked]).sort((a,b)=>a[0]<b[0]?-1:a[0]>b[0]?1:0);
  if(JSON.stringify(canonical(c.roots))!==JSON.stringify(canonical(expected.roots.map(x=>({...x,checked:true})))))return false;
  if(c.chooser.loading===true||!window.wzTargetOccupancy?.check(expected.target_inventory,expected.destination,expected.roots)?.allow)return false;
  const nameKey=window.wzTargetOccupancy.key;
  try{if(expected.roots.some(x=>c.chooser.child_paths.some(path=>nameKey(path)===nameKey(expected.destination+'/'+x.name))))return false;}catch{return false;}
  if(expected.current_account)return expected.current_account.target===expected.destination&&window.wzQuickPage?.account?.(expected.current_account)===true;
  return typeof expected.legacy_account_label==='string'&&expected.legacy_account_label.length>0&&document.body.textContent.includes(expected.legacy_account_label);
}
// Read the durable policy on every batch; bad/missing policy cannot start a claim.
export async function configuredCapacityMinimum(){
  const {readFile}=await import('node:fs/promises');
  const p=JSON.parse(await readFile(ROOT+'/state/capacity-policy.json','utf8'));
  if(p?.schema!=='wangzjk-capacity-policy.v1'||!Number.isSafeInteger(p.minimum_free_bytes)||p.minimum_free_bytes<=0||p.maximum_observation_age_ms!==30000)throw Error('DURABLE_CAPACITY_POLICY_INVALID');
  return p.minimum_free_bytes;
}
export async function observeTransferCapacity(inspector,context,policyRef=null){
  const {readCapacityGuard}=await import('./capacity-guard.mjs');
  if(policyRef===null)return readCapacityGuard(inspector,context);
  const {elasticCapacityPolicyRef}=await loadV4SourceUi();
  if(!elasticCapacityPolicyRef(policyRef))throw Error('VERIFIED_ELASTIC_CAPACITY_POLICY_REQUIRED');
  let raw;
  const checked=await readCapacityGuard(async()=>{raw=await inspector(context);return raw;},{...context,minimumFreeBytes:0});
  const capacity={...checked,minimum_free_bytes:context.minimumFreeBytes};
  if(!checked.allow)return capacity;
  return {...capacity,account_matches:raw.account_matches,capacity_region_confirmed:raw.capacity_region_confirmed,
    evidence_class:raw.evidence_class,source_url:raw.source_url};
}
// The Codex control record is a user decision already made in the desktop, not a browser POST.
export async function publishConfirmedSelection(tools,taskRef){
  let val;try{val=JSON.parse(await python([ROOT+'/v4-confirmed.py','stage',JSON.stringify({task_ref:taskRef})]));}catch(e){let why=null;try{why=JSON.parse(e.stdout).blocked}catch{}return {published:false,reason:why??'CONFIRMATION_REFUSED_NO_BUSINESS_WRITE'};}
  const {createHash}=await import('node:crypto'),sha=s=>createHash('sha256').update(s).digest('hex');
  if(!/^_exchange\/dsh\/plans\/[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}\.json$/.test(val.plan_ref.path)||
      val.plan_ref.path!=='_exchange/dsh/plans/'+val.plan.batch_id+'.json'||val.plan.record_id!==val.plan.batch_id||!/^_exchange\/dsh\/authorizations\/v4-[a-f0-9]{40}\.json$/.test(val.authorization_ref.path)||
      sha(val.plan_bytes)!==val.plan_ref.sha256||sha(val.authorization_bytes)!==val.authorization_ref.sha256)throw Error('CONFIRMED_PUBLICATION_BYTES_MISMATCH');
  const publicationFailure=(phase,answer)=>{
    const code=answer?.error?.code;
    const suffix=typeof code==='string'&&/^[A-Z][A-Z0-9_]{0,49}$/.test(code)?code:'FAILED';
    return {published:false,reason:`FORMAL_${phase}_${suffix}`,error:answer?.error};
  };
  const planBefore=await tools.ops_stat({path:val.plan_ref.path});if(planBefore.status!=='completed')return publicationFailure('PLAN_STAT',planBefore);
  const result={published:true,plan_ref:val.plan_ref,authorization_ref:val.authorization_ref,cloud_submissions:0};
  if(planBefore.data.exists){
    if(planBefore.data.revision!==val.plan_ref.sha256)return {published:false,reason:'EXISTING_BATCH_ID_IMMUTABLE_ORDER_REVISION_NOT_ENABLED'};
    const receipt=await tools.ops_stat({path:val.authorization_ref.path});if(receipt.status!=='completed')return publicationFailure('AUTH_STAT',receipt);
    return receipt.data.exists&&receipt.data.revision===val.authorization_ref.sha256?result:{published:false,reason:'EXISTING_BATCH_AUTHORIZATION_NOT_PROVEN_NO_REWRITE'};
  }
  const {readFile}=await import('node:fs/promises'),tabs=val.browser_binding??JSON.parse(await readFile(ROOT+'/state/fast-tabs.json','utf8')),browser=await tools.dsh_browser_session({});
  const {checkBoundShareTab,v4Capacity,elasticCapacityPolicyRef}=await loadV4SourceUi();
  const keepShareOpen=val.ranked_source_sha256!==undefined,policyRef=val.capacity_policy_ref??null;
  if(policyRef!==null&&(!elasticCapacityPolicyRef(policyRef)||val.plan.acquisition_scope!=='project_folder'||
      val.plan.items.length!==1||!keepShareOpen))return {published:false,reason:'VERIFIED_ELASTIC_CAPACITY_POLICY_REQUIRED'};
  if(keepShareOpen){
    try{await checkBoundShareTab(tools,val.browser_binding,val.ranked_source_sha256);}
    catch{return {published:false,reason:'BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED'};}
  }
  if(browser.session!==tabs.browserSession||!browser.tabs.some(x=>x.active&&x.id===tabs.panTab)
      ||(!keepShareOpen&&val.browser_binding&&!browser.tabs.some(x=>x.id===tabs.accountTab&&x.url?.startsWith('https://pan.baidu.com/disk/main')))
      ||(await tools.dsh_browser_challenge({})).blocked)return {published:false,reason:'FRESH_BOUND_ACCOUNT_PAGE_REQUIRED'};
  const floor=await configuredCapacityMinimum();
  const cap=await observeTransferCapacity((await projectUi('./capacity-ui.mjs')).createCapacityInspector(tools,{browserBinding:val.browser_binding,keepShareOpen,currentAccount:val.current_account}),
    {stage:'before_prepare',article_id:val.plan.items[0].article_id,destination:val.plan.items[0].receive_target,minimumFreeBytes:floor,preserve_current:true},policyRef);
  if(!v4Capacity(cap,val.package_bytes,floor,policyRef)||(await panGate(val.current_project_historical_hold)).blocked)return {published:false,reason:'LIVE_EXACT_CONFIRMED_PACKAGE_CAPACITY_REQUIRED'};
  for(const [ref,content] of [[val.authorization_ref,val.authorization_bytes],[val.plan_ref,val.plan_bytes]]){
    const before=await tools.ops_stat({path:ref.path});if(before.status!=='completed')return publicationFailure('RECORD_STAT',before);
    if(before.data.exists){if(before.data.revision!==ref.sha256)throw Error('EXISTING_CONFIRMATION_BYTES_DIFFER');continue;}
    const r=await tools.ops_write_file({path:ref.path,expectedRevision:'absent',content});
    if(r.status!=='completed')return {...publicationFailure('RECORD_WRITE',r),no_retry_without_readback:true};
    const back=await tools.ops_stat({path:ref.path});if(back.status!=='completed'||back.data.revision!==ref.sha256||r.data.revision!==ref.sha256||back.data.bytes!==Buffer.byteLength(content))throw Error('CONFIRMED_PUBLICATION_READBACK_REQUIRED');
  }
  return result;
}
async function planLease(taskRef,planRef){
  const [{spawn},{createInterface}]=await Promise.all([import('node:child_process'),import('node:readline')]);
  const child=spawn(PYTHON,['-B',ROOT+'/v4-confirmed.py','lease',JSON.stringify({task_ref:taskRef,plan_ref:planRef})],{cwd:OPTIONS.cwd,env:OPTIONS.env,stdio:['pipe','pipe','pipe'],windowsHide:true});
  child.stderr.resume();child.stdin.on('error',()=>{});
  const rl=createInterface({input:child.stdout,crlfDelay:Infinity});const iter=rl[Symbol.asyncIterator]();
  const exit=new Promise(resolve=>{child.once('error',()=>resolve(false));child.once('close',code=>resolve(code===0));});
  const next=async()=>{const end=await iter.next();if(end.done)throw Error('ORIGINAL_PLAN_COORDINATOR_UNAVAILABLE');return JSON.parse(end.value);};
  const close=async()=>{if(!child.stdin.destroyed)child.stdin.end();const ended=await exit;rl.close();return ended;};
  let state;try{state=await next();}catch(e){await close();throw e;}
  if(state.blocked){await close();return {blocked:state.blocked};}
  return {state,record:async msg=>{child.stdin.write(JSON.stringify(msg)+'\n');const v=await next();if(v.recorded!==true)throw Error(v.blocked??'HOLD_RECORD_NOT_WRITTEN');},close};
}
/** Bounded entry: never invoked by the browser app or the old automatic loop. */
export async function runConfirmedPlan(tools,{taskRef,planRef}={}){
  if(!/^_exchange\/control\/tasks\/[a-zA-Z0-9_-]+\.json$/.test(taskRef?.path??'')||!/^_exchange\/dsh\/plans\/[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}\.json$/.test(planRef?.path??'')||![taskRef.sha256,planRef.sha256].every(s=>/^[a-f0-9]{64}$/.test(s)))return {blocked:'EXACT_TASK_AND_PLAN_REFS_REQUIRED',verified:[],cloud_submissions:0};
  const lock=await planLease(taskRef,planRef);if(lock.blocked)return {blocked:lock.blocked,verified:[],cloud_submissions:0};
  const submitted=[],verified=[],unresolved=[];let final=null,closed=null,ran=false;
  try{
    const historicalHold=lock.state.current_project_historical_hold,currentAccount=lock.state.current_account;
    const g=await panGate(historicalHold);if(g.blocked||g.phase!=='paused')return {blocked:'EXISTING_PLATFORM_HOLD_OR_LEGACY_QUEUE_NOT_PAUSED',verified:[],cloud_submissions:0};
    const {readFile}=await import('node:fs/promises'),{createTargetOccupancyInspector}=await projectUi('./target-occupancy-ui.mjs');
    const {bindOpenedShareDocument,checkBoundShareTab,observeOpenedProjectFolder,observeOpenedRecursiveShare,
      observeRecursiveShare,matchProjectFolder,matchRecursive,v4Capacity,elasticCapacityPolicyRef}=await loadV4SourceUi();
    const policyRef=lock.state.capacity_policy_ref??null;
    const range=lock.state.entries.length===1?lock.state.entries[0].range:null;
    if(policyRef!==null&&(!elasticCapacityPolicyRef(policyRef)||range?.acquisition_scope!=='project_folder'||
        range.capacity_policy_ref?.path!==policyRef.path||range.capacity_policy_ref?.sha256!==policyRef.sha256))
      return {blocked:'VERIFIED_ELASTIC_CAPACITY_POLICY_REQUIRED',verified:[],cloud_submissions:0};
    const b=lock.state.browser_binding??JSON.parse(await readFile(ROOT+'/state/fast-tabs.json','utf8'));
    const rankedSource=lock.state.ranked_source_sha256;
    const keepShareOpen=rankedSource!==undefined;
    const guardTab=async()=>{
      if(keepShareOpen)return checkBoundShareTab(tools,lock.state.browser_binding,rankedSource);
      const v=await tools.dsh_browser_session({});
      if(v.session!==b.browserSession||!v.tabs.some(t=>t.id===b.panTab&&t.active)||
         !v.tabs.some(t=>t.id===b.accountTab&&t.url.startsWith('https://pan.baidu.com/disk/main')))throw Error('BOUND_PAN_TAB_REQUIRED');
    };
    try{await guardTab();}
    catch(error){if(keepShareOpen)return {blocked:'BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED',verified:[],cloud_submissions:0};throw error;}
    if((await tools.dsh_browser_challenge({})).blocked){
      const reason='manual_verification_required';
      const evidence=await observedFile('verification-stop',{kind:reason,scope:'platform:baidu',observed_at:new Date().toISOString(),cloud_submissions:0});
      await lock.record({scope:'platform:baidu',reason,evidence});
      return {blocked:'ACTUAL_PLATFORM_CHALLENGE_NO_SAVE',human_verification:true,verified:[],cloud_submissions:0};
    }
    let documentPin=null;
    if(keepShareOpen){
      try{documentPin=await bindOpenedShareDocument(tools,rankedSource);}
      catch{return {blocked:'OPENED_SHARE_DOCUMENT_NOT_PROVEN',verified:[],cloud_submissions:0};}
    }
    const inspect=createTargetOccupancyInspector(tools,{sessionId:b.browserSession,panTab:b.panTab,accountTab:b.accountTab,timeoutMs:20000,currentAccount});
    const defer=async(op,reason,scope)=>{const file=await observedFile('unconfirmed',{kind:'transfer_reconciliation',operation_id:op?.operation_id??null,scope,reason,invalid:false,observedAt:new Date().toISOString(),nextAction:'read-only reconciliation; never automatic replay'});if(op?.ever_claimed)await command(['ambiguous','--operation',op.operation_id,'--reason',reason]);await lock.record({scope,reason,evidence:file});};
    const ctx={entries:lock.state.entries,submitted,guardTab,defer,documentPin,historicalHold,currentAccount,policyRef,
      binding:rank=>({task_ref:taskRef,plan_ref:planRef,rank,lease_sha256:lock.state.lease_sha256,prefix_operations:submitted.map(x=>x.operation_id)}),
      async observe(item,share){
        if(item.range.acquisition_scope==='project_folder'){
          if(!documentPin)throw Error('ORIGINAL_PINNED_SHARE_REQUIRED');
          const pinnedAccount=currentAccount ? {...currentAccount,liveProof:capacityInspector.currentAccountProof()} : null;
          return matchProjectFolder(item.range,await observeOpenedProjectFolder(tools,{documentPin,guardTab,scope:item.range,currentAccount:pinnedAccount}),item.confirmed_item);
        }
        const proof=documentPin?await observeOpenedRecursiveShare(tools,{documentPin,guardTab}):
          await observeRecursiveShare(tools,{share:share.url,code:share.code,guardTab});
        return matchRecursive(item.range,proof,item.confirmed_item);
      },
      capacityCheck:(value,budget,floor)=>v4Capacity(value,budget,floor,policyRef),
      beforeTap:async(payload,op)=>{const t=JSON.parse(await python([ROOT+'/v4-confirmed.py','tap',JSON.stringify({task_ref:taskRef,plan_ref:planRef,lease_sha256:lock.state.lease_sha256,operation_id:op.operation_id,rank:payload.v4.rank})]));if(t.ready!==true)throw Error('FROZEN_BINDING_CHANGED_AFTER_CLAIM');}
    };
    const capacityInspector=(await projectUi('./capacity-ui.mjs')).createCapacityInspector(tools,{browserBinding:lock.state.browser_binding,keepShareOpen,currentAccount});
    ran=true;try{final=await transferBatch(tools,ctx.entries.length,{targetOccupancyInspector:inspect,capacityInspector},ctx);}catch(e){final={blocked:/^[A-Z0-9_]+$/.test(e.message??'')?e.message:'PLAN_STOPPED_READ_JOURNAL_NO_REPLAY',run_interrupted:true};}
    if(!final?.platform_blocked&&!final?.human_verification&&!(await tools.dsh_browser_challenge({})).blocked){
      for(const op of submitted){try{
        const inv=await inspect({destination:op.destination,stage:'verify_approved_original_roots'});const own=verifyTargetRows(inv,op);
        const y=await transaction('verify',{operation_id:op.operation_id,destination:op.destination,account_matches:true,rows:own,observed_at:inv.observed_at,v4_readback:{task_ref:taskRef,plan_ref:planRef,lease_sha256:lock.state.lease_sha256}});if(y.verified?.length!==1||y.verified[0].operation_id!==op.operation_id)throw Error();verified.push(y.verified[0]);
      }catch{unresolved.push(op.operation_id);}}
    }else unresolved.push(...submitted.map(o=>o.operation_id));
  }finally{try{if(ran)await persistBatchCadence();}finally{closed=await lock.close();}}
  return {...final,verified,unresolved,coordinator_released:closed,recursive_target_verified:false,old_transfer_remains_paused:true};
}
export function verifyTargetRows(inv,op){
 const age=Date.now()-Date.parse(inv?.observed_at);
 if(inv?.complete!==true||inv?.includes_files!==true||inv?.account_ref!=='pan-current-authorized-account'||inv.destination!==op.destination||inv.children?.length!==inv.total_children||!Number.isFinite(age)||age<0||age>30000)throw Error('COMPLETE_INDEPENDENT_TARGET_READBACK_REQUIRED');
 const key=createTargetOccupancyGuard().key,src=new Set(op.roots.map(r=>r.source_id)),ids=new Set();return op.roots.map(root=>{
  const matches=inv.children.filter(v=>key(v.name)===key(root.name));const t=matches[0];if(matches.length!==1||t.name!==root.name||t.is_dir!==root.is_dir||t.size!==root.size||!t.target_id||ids.has(t.target_id)||src.has(t.target_id))throw Error('EXACT_DISTINCT_TARGET_ROOT_ID_REQUIRED');
  ids.add(t.target_id);return {target_id:t.target_id,name:t.name,is_dir:t.is_dir,size:t.size};});
}
async function transferBatch(tools,limit=4,{reuseCurrentFirst=false,capacityInspector,targetOccupancyInspector}={},confirmed=null){
  if(!Number.isInteger(limit)||limit<1||limit>4)throw Error('LIMIT_1_TO_4');
  if(typeof targetOccupancyInspector!=='function')return {results:[],target_occupancy_required:true,reason:'NORMAL_UI_COMPLETE_TARGET_INVENTORY_ADAPTER_REQUIRED',whole_site_complete:false};
  const hold=confirmed?.defer??freeze;
  const gate=await panGate(confirmed?.historicalHold);if(gate.blocked)return {results:[],needs_human:true,platform_blocked:true,whole_site_complete:false};
  const plan=confirmed?{phase:'active',items:confirmed.entries,date_window:null}:await command(['crawl-next','--kind','transfer','--limit',String(limit)]);
  if(plan.phase!=='active'||!plan.items.length)return {phase:plan.phase,results:[],need_discovery:true,whole_site_complete:false};
  const w=plan.date_window??null;
  if(w!==null&&(w.from!=='2026-11-18'||!/^2026-11-2[4-6]$/.test(w.through)||!Number.isSafeInteger(w.candidate_count)||w.candidate_count<1))throw Error('DURABLE_DATE_WINDOW_REQUIRED');
  const floor=await configuredCapacityMinimum(),spaceOptions={minimumFreeBytes:floor};
  const script="import sys,json;from pathlib import Path;c=json.loads((Path(sys.argv[1])/'state'/'catalog.json').read_text(encoding='utf-8'));items=json.loads(sys.argv[2]);print(json.dumps([{'article':c['articles'][x['article_id']],'share_url':x['share_url']} for x in items],ensure_ascii=False))";
  const items=confirmed?confirmed.entries:JSON.parse(await python(['-c',script,ROOT,JSON.stringify(plan.items)]));
  const legacy=confirmed?.currentAccount?null:await readLegacyBrowserSettings();
  if(!confirmed?.currentAccount&&!legacy)return {results:[],blocked:'LOCAL_BROWSER_SETTINGS_REQUIRED'};
  const targetRoot=confirmed?.currentAccount?.target??legacy?.targetRoot;
  const h=occupancyBootstrap+';'+await source(tools,'browser-pan.js');
  const q=configuredQuickUi(await source(tools,'quick-ui.js'),targetRoot,legacy?.legacyAccountLabel);
  const observer=await source(tools,'pan-receipt-observer.js');
  const cadenceScript="import sys,json;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.public_scan import within;p=within(Path(sys.argv[1])/'state'/'fast-cadence.json');v=json.loads(p.read_text(encoding='utf-8')) if p.exists() else {};assert not v or v.get('schema')=='wangzjk-fast-cadence.v1';print(json.dumps(v))";
  const cadence=JSON.parse(await python(['-c',cadenceScript,ROOT]));
  const stamp=cadence.last_batch_completed_at?Date.parse(cadence.last_batch_completed_at):0;
  if((cadence.last_batch_completed_at&&!Number.isFinite(stamp))||stamp>Date.now()+5000)throw Error('RATE_CHECKPOINT_CLOCK_INVALID');
  const remaining=stamp?Math.max(0,30000-(Date.now()-stamp)):0;
  if(remaining>0&&remaining<=30000)await new Promise(resolve=>setTimeout(resolve,remaining));
  const capacity=capacityInspector||(await projectUi('./capacity-ui.mjs')).createCapacityInspector(tools,{legacySettings:legacy});
  const policyRef=confirmed?.policyRef??null;
  const readCapacity=context=>observeTransferCapacity(capacity,context,policyRef);
  const currentAccount=()=>confirmed?.currentAccount
    ? {...confirmed.currentAccount,liveProof:capacity.currentAccountProof?.()} : null;
  const capacityStop=async(results,id,space)=>{
    await observedFile('capacity-stop',{article_id:id,...space,current_source_cloud_submissions:0,prior_batch_cloud_submissions:results.reduce((n,x)=>n+(x.cloud_submissions||0),0),results,whole_site_complete:false});
    await persistBatchCadence();
    const reached=space.reason==='CAPACITY_AT_OR_BELOW_MINIMUM';
    if(reached&&!confirmed){const script="import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.crawl import CrawlQueue;CrawlQueue(Path(sys.argv[1])/'state').set_phase('paused',sys.argv[2])";await python(['-c',script,ROOT,'capacity_reserve_reached: observed free space at or below configured '+floor+' bytes; no new transfers']);}
    return {results,capacity_stop:true,stop_new_transfers:true,read_only_readback_allowed:true,capacity_limit_reached:reached,control_paused:reached,reason:space.reason,capacity:space,whole_site_complete:false};
  };
  const results=[];
  for(const item of items){
    if(results.length>0)await new Promise(resolve=>setTimeout(resolve,2000));
    const a=item.article,id=a.article_id,share=a.shares.find(x=>x.url===item.share_url);
    if(!share)throw Error('CATALOG_SHARE_BINDING_MISMATCH');
    if(w!==null&&(typeof a.published_at!=='string'||!/^2026-11-(?:18|19|2[0-6])$/.test(a.published_at)||a.published_at<w.from||a.published_at>w.through))throw Error('PUBLICATION_DATE_OUTSIDE_ACTIVE_WINDOW');
    const dest=confirmed?item.range.destination:legacy.targetRoot+'/'+a.classification.folder,start=Date.now();
    const budgets=confirmed?.entries.slice(item.confirmed_item.item_rank-1).map(v=>v.range.bytes)??[];
    const cost=budgets.every(bytes=>Number.isSafeInteger(bytes)&&bytes>0)?budgets.reduce((total,bytes)=>total+bytes,0):null;
    const before=await readCapacity({...spaceOptions,stage:'before_prepare',article_id:id,destination:dest,preserve_current:reuseCurrentFirst&&results.length===0});
    if(!before.allow)return capacityStop(results,id,before);
    if(confirmed&&!confirmed.capacityCheck(before,cost,floor))return {results,blocked:'LIVE_EXACT_BATCH_CAPACITY_REQUIRED'};
    const projectFolder=confirmed&&item.range.acquisition_scope==='project_folder';
    let liveRange=null;
    if(confirmed){try{liveRange=await confirmed.observe(item,share);}catch(e){const question=await tools.dsh_browser_challenge({});if(question.blocked){await hold(null,'V4 share shows real verification; no save','platform:baidu');return {results,platform_blocked:true,human_verification:true};}
      const reason=projectFolder&&/^LIVE_PROJECT_FOLDER_[A-Z_]+$/.test(e?.message??'')?e.message:
        projectFolder?'LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED':'LIVE_RECURSIVE_RANGE_NOT_VERIFIABLE';
      return {results,blocked:reason};}}
    const pinned=confirmed?.documentPin;
    const redact=pinned?'if(window.wzQuickPage.supportsRedactedSource!==true)throw Error("REDACTED_SOURCE_PROJECTION_REQUIRED");':'';
    const rootOnly=projectFolder?'if(window.wzQuickPage.supportsProjectFolderParent!==true)throw Error("PROJECT_FOLDER_PARENT_REQUIRED");':'';
    const prepareOptions=projectFolder?',undefined,true,'+JSON.stringify(pinned)+','+JSON.stringify(currentAccount()):pinned?',undefined,true':'';
    const setup='(async()=>{const h='+h+';const q='+q+';const observer='+observer+';'+redact+rootOnly+'return await window.wzQuickPage.prepare('+JSON.stringify(id)+','+JSON.stringify(dest)+prepareOptions+');})()';
    const parentCheck=projectFolder?'||window.wzBoundShareDocument?.isRoot?.('+JSON.stringify(pinned)+')!==true':'';
    const freshGuard='(()=>{if(!('+freshSourceDocument.toString()+')('+JSON.stringify(pinned??share.url)+')'+parentCheck+')throw Error("FRESH_SOURCE_DOCUMENT_REQUIRED");return true})()';
    const domReady='new Promise(resolve=>{if(document.readyState!=="loading"){resolve(true);return}let timer;const ready=()=>{clearTimeout(timer);document.removeEventListener("DOMContentLoaded",ready);resolve(true)};document.addEventListener("DOMContentLoaded",ready,{once:true});timer=setTimeout(()=>{document.removeEventListener("DOMContentLoaded",ready);resolve(false)},10000)})';
    const reuseGuard=freshGuard+'&&document.querySelectorAll("dd[data-file-key]").length>0';
    const prepareSteps=confirmed||reuseCurrentFirst&&results.length===0?[{eval:{script:domReady}},{check:{js:reuseGuard}},{eval:{script:setup}}]:[{open:{url:share.url+(share.code?'?pwd='+encodeURIComponent(share.code):'')}},{wait_url:{url:share.url}},{eval:{script:domReady}},{check:{js:freshGuard}},{eval:{script:setup}}];
    const prepared=await project(tools,prepareSteps);
    if(!prepared.ok){
      const challenge=await tools.dsh_browser_challenge({});
      if(challenge.blocked){await hold(null,'manual_verification_required','platform:baidu');return {results,needs_human:true,platform_blocked:true,human_verification:true,whole_site_complete:false}}
      results.push({article_id:id,state:'pre_submit_inspection_required',cloud_submissions:0,reason:prepared.result.reason});if(confirmed)return {results,blocked:'FROZEN_ITEM_PREPARATION_FAILED'};continue;
    }
    const v=prepared.value;
    if(pinned&&v[1]!==null)return {results,blocked:'REDACTED_SOURCE_PROJECTION_REQUIRED'};
    const data={article_id:v[0],source:{share_url:pinned?share.url:v[1],roots:v[2].map(x=>({source_id:x[0],name:x[1],is_dir:x[2],size:x[3],checked:x[4]})),observed_at:v[3]},declared_count:v[4],account_matches:v[5],selected_destination:v[6],child_paths:v[7].map(i=>v[6]+'/'+v[2][i][1])};
    const sourceFresh=await tools.dsh_browser_do({autoDismiss:false,steps:[{check:{js:freshGuard}}]});
    if(!sourceFresh.ok){results.push({article_id:id,state:'fresh_source_document_required',cloud_submissions:0,reason:'FRESH_SOURCE_DOCUMENT_REQUIRED'});await persistBatchCadence();return {results,needs_human:true,fresh_source_required:true,whole_site_complete:false}}
    data.target_inventory=typeof targetOccupancyInspector==='function'?await targetOccupancyInspector({stage:'before_claim',article_id:id,destination:dest,source:data.source}):null;
    const inventoryCheck=createTargetOccupancyGuard().check(data.target_inventory,dest,data.source.roots);
    if(!inventoryCheck.allow){
      if(['TARGET_NAME_COLLISION','ROOT_NAME_COLLISION'].includes(inventoryCheck.reason)){
        const script="import sys,json;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.journal import Journal;print(json.dumps({'ever_claimed':any(o['share_url']==sys.argv[2] and o.get('ever_claimed') for o in Journal(Path(sys.argv[1])/'state').operations())})) # pre_submit_claim_refusal_inspect";
        const actual=JSON.parse(await python(['-c',script,ROOT,share.url]));if(actual.ever_claimed!==false)throw Error('ALREADY_CLAIMED_COLLISION_NO_REPLAY');
        const nameKey=createTargetOccupancyGuard().key,keys=new Set(data.source.roots.map(x=>nameKey(x.name)));
        const matches=data.target_inventory.children.filter(x=>keys.has(nameKey(x.name))).map(x=>({target_id:x.target_id,name:x.name,is_dir:x.is_dir,size:x.size}));
        await hold(null,'Complete fresh normal UI target-name collision before claim; target matches '+JSON.stringify(matches)+'; inventory at '+data.target_inventory.observed_at+'; zero claim/save; no rename or resubmit','share:'+share.url);
        results.push({article_id:id,state:'same_name_isolated',reason:inventoryCheck.reason,cloud_submissions:0,invalid:false});if(confirmed)return {results,blocked:'FROZEN_ITEM_TARGET_COLLISION'};continue;
      }
      results.push({article_id:id,state:'target_inventory_required',cloud_submissions:0,reason:inventoryCheck.reason});await persistBatchCadence();return {results,target_occupancy_required:true,whole_site_complete:false};
    }
    if(w!==null&&String(data.article_id)!==id)throw Error('WINDOW_SOURCE_ID_BINDING_MISMATCH');
    const claimData=w===null?{...data}:{...data,date_window:w,published_at:a.published_at};
    if(Buffer.byteLength(JSON.stringify(claimData),'utf8')>16000){claimData.target_inventory_ref=await persistTargetInventoryReference(tools,data.target_inventory);delete claimData.target_inventory;}
    if(await configuredCapacityMinimum()!==floor)throw Error('CAPACITY_POLICY_CHANGED_BEFORE_CLAIM');
    const beforeClaim=await readCapacity({...spaceOptions,stage:'before_claim',article_id:id,destination:dest});
    if(!beforeClaim.allow)return capacityStop(results,id,beforeClaim);
    const claimCost=cost??liveRange?.size_bytes??null;
    if(confirmed){if(!confirmed.capacityCheck(beforeClaim,claimCost,floor))return {results,blocked:'LIVE_EXACT_BATCH_CAPACITY_REQUIRED'};
      await confirmed.guardTab();if((await tools.dsh_browser_challenge({})).blocked){await hold(null,'V4 real challenge before claim','platform:baidu');return {results,human_verification:true,platform_blocked:true};}
      Object.assign(claimData,{v4:confirmed.binding(item.confirmed_item.item_rank),v4_capacity:beforeClaim},
        projectFolder?{v4_project_folder:liveRange}:{v4_recursive:liveRange});}
    const currentSource=await tools.dsh_browser_do({autoDismiss:false,steps:[{check:{js:freshGuard}}]});
    if(!currentSource.ok){results.push({article_id:id,state:'fresh_source_document_required',cloud_submissions:0,reason:'FRESH_SOURCE_DOCUMENT_REQUIRED_AFTER_INVENTORY'});await persistBatchCadence();return {results,needs_human:true,fresh_source_required:true,whole_site_complete:false};}
    if(Buffer.byteLength(JSON.stringify(claimData),'utf8')>16000){results.push({article_id:id,state:'target_inventory_required',cloud_submissions:0,reason:'BOUNDED_IMMUTABLE_INVENTORY_REFERENCE_REQUIRED'});await persistBatchCadence();return {results,target_occupancy_required:true,whole_site_complete:false};}
    const capacityAge=Date.now()-Date.parse(beforeClaim.observed_at);
    if(!Number.isFinite(capacityAge)||capacityAge<0||capacityAge>30000)return capacityStop(results,id,{...beforeClaim,allow:false,reason:'CAPACITY_OBSERVATION_STALE_BEFORE_CLAIM'});
    const finalInventoryCheck=createTargetOccupancyGuard().check(data.target_inventory,dest,data.source.roots);
    if(!finalInventoryCheck.allow){results.push({article_id:id,state:'target_inventory_required',cloud_submissions:0,reason:finalInventoryCheck.reason});await persistBatchCadence();return {results,target_occupancy_required:true,whole_site_complete:false};}
    let op;
    try{op=await transaction('claim',claimData)}catch(error){
      if(projectFolder&&confirmed&&results.length===0&&typeof error?.stderr==='string'&&/^lib\.journal\.JournalError: Destination is outside the confirmed business root\s*$/m.test(error.stderr)){
        return {results,blocked:'JOURNAL_TARGET_REFUSED_BEFORE_CLAIM',cloud_submissions:0};
      }
      const refusal=typeof error?.stderr==='string'?error.stderr.match(/^ValueError: (SAME_NAME_NEEDS_RECONCILIATION|SAME_NAME_TARGET_ALREADY_VISIBLE)\s*$/m):null;
      if(refusal){try{
        const script="import sys,json;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.journal import Journal;print(json.dumps({'ever_claimed':any(o['share_url']==sys.argv[2] and o.get('ever_claimed') for o in Journal(Path(sys.argv[1])/'state').operations())})) # pre_submit_claim_refusal_inspect";
        const actual=JSON.parse(await python(['-c',script,ROOT,share.url]));
        if(actual.ever_claimed===false){await hold(null,'Pre-submit refusal '+refusal[1]+'; no claim or final save; reconcile without renaming','share:'+share.url);results.push({article_id:id,state:'same_name_isolated',reason:refusal[1],cloud_submissions:0,invalid:false});if(confirmed)return {results,blocked:'FROZEN_ITEM_TARGET_COLLISION'};continue}
      }catch(diagnosticError){await persistBatchCadence();throw diagnosticError}}
      await persistBatchCadence();throw error;
    }
    if(op.existing_operation){results.push({article_id:id,state:op.existing_operation.state,skipped:true,cloud_submissions:0});if(confirmed)return {results,blocked:'EXISTING_OPERATION_NO_REPLAY'};continue}
    if(confirmed){
      try{await confirmed.beforeTap(claimData,op);await confirmed.guardTab();}
      catch{await hold(op,'V4 binding or original tab changed after claim; no tap','share:'+op.share_url);
        return {results,blocked:'V4_PRECLICK_CHANGED_NO_TAP',stop_browser:true};}
    }
    const currentInventory=typeof targetOccupancyInspector==='function'?await targetOccupancyInspector({stage:'before_click',article_id:id,destination:dest,source:data.source}):null;
    const inventoryBeforeClick=createTargetOccupancyGuard().check(currentInventory,dest,op.roots);
    if(!inventoryBeforeClick.allow){await hold(op,'Claim persisted but no final save: '+inventoryBeforeClick.reason,'share:'+op.share_url);results.push({article_id:id,state:'target_inventory_required',cloud_submissions:0,reason:inventoryBeforeClick.reason});return {results,target_occupancy_required:true,whole_site_complete:false};}
    const beforeClick=await readCapacity({...spaceOptions,stage:'before_click',article_id:id,destination:dest,target_inventory:currentInventory});
    if(!beforeClick.allow){await hold(op,'Claim persisted but no final save: '+beforeClick.reason,'share:'+op.share_url);return capacityStop(results,id,beforeClick)}
    if(confirmed){try{await confirmed.guardTab();
      if(projectFolder)liveRange=await confirmed.observe(item,share);
      if(!confirmed.capacityCheck(beforeClick,cost??liveRange?.size_bytes??null,floor)||Date.now()-Date.parse(liveRange.observed_at)>120000||
          (await tools.dsh_browser_challenge({})).blocked)throw Error('FROZEN_PRECLICK_GUARD_CHANGED');}
      catch(e){await hold(op,'V4 binding, capacity or page changed after claim; no tap','share:'+op.share_url);if((await tools.dsh_browser_challenge({})).blocked)await hold(null,'V4 actual verification before tap','platform:baidu');return {results,blocked:'V4_PRECLICK_CHANGED_NO_TAP',stop_browser:true};}}
    if(await configuredCapacityMinimum()!==floor){await hold(op,'Claim persisted but no final save: capacity policy changed','share:'+op.share_url);return {results,capacity_stop:true,stop_new_transfers:true,reason:'CAPACITY_POLICY_CHANGED_BEFORE_TAP'};}
    const source=pinned?{source_document:pinned}:{share_url:op.share_url};
    if(projectFolder)source.acquisition_scope='project_folder';
    if(policyRef!==null)Object.assign(source,{capacity_policy_ref:policyRef,package_bytes:cost??liveRange?.size_bytes??null});
    const guard='('+finalTransferGuard.toString()+')('+JSON.stringify({...source,destination:dest,roots:op.roots,capacity:beforeClick,target_inventory:currentInventory,date_window:w,published_at:a.published_at,current_account:currentAccount(),legacy_account_label:legacy?.legacyAccountLabel})+','+JSON.stringify(floor)+')';
    const saveSteps=[{eval:{script:'window.wzPanReceiptObserver.arm('+JSON.stringify(op.operation_id)+')'}},{check:{js:guard}},{tap:{target:{by:'css',value:'.wp-modal__panel.share-save-dialog button.wp-base-button--primary'}}},{eval:{script:'window.wzPanReceiptObserver.failOnKnownError(4000)'}},{wait_text:{text:'保存成功'}}];
    const saved=await tools.dsh_browser_do({autoDismiss:false,steps:saveSteps,timeoutMs:20000});
    const diagnostic=await tools.dsh_browser_execute({script:'window.wzPanReceiptObserver.read()'});
    const responses=diagnostic.ok&&diagnostic.value?JSON.parse(diagnostic.value).filter(x=>x.operation_id===op.operation_id):[];
    // Persist the actual UI receipt before nonessential telemetry; one transaction also retains safe response fields.
    const failures=responses.filter(x=>(x.errno!==null&&x.errno!==0)||(x.http_status!==null&&x.http_status>=400));
    const platformFailure=responses.find(x=>[401,403,429].includes(x.http_status)||x.errno===113||['verification_required','login_required','rate_limited','space_insufficient','payment_required'].includes(x.message));
    if(platformFailure){
      await hold(op,'Actual normal UI business response requires human intervention; never replay','share:'+op.share_url);
      await hold(null,'Pan response '+JSON.stringify(platformFailure),'platform:baidu');
      const reason=platformFailure.message==='space_insufficient'?'OFFICIAL_BAIDU_CLOUD_SPACE_FULL':null;
      const result={article_id:id,state:'needs_human_platform_gate',response:platformFailure,cloud_submissions:1,invalid:false};results.push(result);console.log(result);
      return {results,...(reason?{reason}:{}),needs_human:true,platform_blocked:true,
        human_verification:platformFailure.message==='verification_required',stop_browser:true,whole_site_complete:false};
    }
    if(!saved.ok||failures.length){
      const stoppedBeforeTap=responses.length===0&&saved.ok===false&&saved.total===saveSteps.length&&
        [0,1].includes(saved.completed)&&saved.stoppedAt===saved.completed+1;
      const detail=stoppedBeforeTap?'Final save sequence stopped before the tap; read back before any recovery':
        failures.length?'Actual business failure '+JSON.stringify(failures[0]):
        'Claimed UI submission is unconfirmed; never replay; stopped_step='+String(saved.stoppedAt??'unknown')+
          ' completed='+String(saved.completed??'unknown')+' total='+String(saved.total??'unknown');
      await hold(op,detail,'share:'+op.share_url);
      const challenge=await tools.dsh_browser_challenge({});
      const result={article_id:id,state:stoppedBeforeTap?'stopped_before_submission':'needs_reconcile',
        cloud_submissions:stoppedBeforeTap?0:responses.length?1:null,invalid:false};results.push(result);console.log(result);
      const reason=stoppedBeforeTap?'FINAL_SAVE_GUARD_STOPPED_BEFORE_TAP':'UNKNOWN_ONCE_SUBMISSION_READ_ONLY';
      if(challenge.blocked){await hold(null,'Human verification required; stop this platform','platform:baidu');return {results,reason,human_verification:true,whole_site_complete:false}}
      if(confirmed)return {results,blocked:reason};
      continue;
    }
    await transaction('receipt',{operation_id:op.operation_id,actual_ui_success:true,business_responses:responses});
    if(confirmed)confirmed.submitted.push(op);
    const result={article_id:id,state:'submitted_success_pending_batch_readback',seconds:Math.round((Date.now()-start)/100)/10,destination:dest,cloud_submissions:1};results.push(result);console.log(result);
  }
  /* Derived report refresh is outside the claim/receipt/readback critical path. */
  await observedFile('fast-performance',{kind:'real_browser_save_measurements',observedAt:new Date().toISOString(),results,includesPerSourceReceiptPersistence:true,recursive_verified:false,whole_site_complete:false});
  await persistBatchCadence();
  return {results,whole_site_complete:false};
}
export async function runTransfers(tools,limit=4,options={}){return transferBatch(tools,limit,options);}
export async function deferUnconfirmed(){
  const script="import sys,json;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from lib.journal import Journal;from lib.crawl import CrawlQueue;root=Path(sys.argv[1]);q=CrawlQueue(root/'state');v=q.status();blocked={d['scope'] for d in v['deferred']};print(json.dumps([o for o in Journal(root/'state').operations() if o['state'] in ('submission_unknown','needs_reconcile') and 'share:'+o['share_url'] not in blocked and (not v.get('date_window') or any(q.window_article_allowed(i) for i in o['article_ids']))],ensure_ascii=False))";
  const ops=JSON.parse(await python(['-c',script,ROOT]));
  for(const op of ops)await freeze(op,'Previous actual UI submission remains unconfirmed; read-only reconciliation, never replay','share:'+op.share_url);
  return {deferred_operations:ops.map(x=>x.operation_id),invalid:false};
}
// Serialized into the target page; only ordinary DOM scrolling, never a data source.
async function prepareTargetRows(names,destination,legacyLabel,timeoutMs=12000){
  const account=()=>typeof legacyLabel==='string'&&legacyLabel.length>0&&document.body.textContent.includes(legacyLabel);
  const contains=target=>target&&names.every(name=>target.rows.some(row=>row.name===name&&row.is_dir===true));
  const trusted=()=>{const c=window.wzPanUI.capture();if(c.target?.destination!==destination)throw Error('TARGET_DESTINATION_MISMATCH_NO_RESAVE');if(!account())throw Error('TARGET_ACCOUNT_MISMATCH_NO_RESAVE');return c.target};
  const initial=window.wzPanUI.capture();
  if(initial.target?.destination===destination&&account()&&contains(initial.target))return;
  const until=(test,reason)=>new Promise((resolve,reject)=>{
    let observer,timer;
    const check=()=>{try{const value=test();if(value){observer?.disconnect();clearTimeout(timer);resolve(value);return true}}catch(error){observer?.disconnect();clearTimeout(timer);reject(error);return true}return false};
    if(check())return;
    observer=new MutationObserver(check);observer.observe(document.body,{childList:true,subtree:true,attributes:true,characterData:true});
    timer=setTimeout(()=>{observer.disconnect();reject(Error(reason))},timeoutMs);
  });
  const rows=await until(()=>{const rows=[...document.querySelectorAll('tr[data-id]')].filter(row=>row.getClientRects().length);return rows.length?rows:false},'TARGET_TABLE_NOT_READY_NO_RESAVE');
  if(contains(trusted()))return;
  // Start at the actual last rendered row, not a guessed table/container selector.
  let ancestor=rows[rows.length-1].parentElement;
  while(ancestor){
    const style=getComputedStyle(ancestor),height=ancestor.scrollHeight,client=ancestor.clientHeight;
    if(Number.isFinite(height)&&Number.isFinite(client)&&client>0&&height>client&&/^(auto|scroll|overlay)$/.test(style.overflowY||style.overflow)){
      trusted();ancestor.scrollTop=height;
      await until(()=>{
        if(contains(trusted()))return true;
        const h=ancestor.scrollHeight,c=ancestor.clientHeight,t=ancestor.scrollTop;
        if(Number.isFinite(h)&&Number.isFinite(c)&&Number.isFinite(t)&&c>0&&h>c&&t+1<h-c)ancestor.scrollTop=h;
        return false;
      },'EXPECTED_TARGET_NOT_VISIBLE_NO_RESAVE');
      return;
    }
    ancestor=ancestor.parentElement;
  }
  throw Error('TARGET_LIST_NOT_SCROLLABLE_NO_RESAVE');
}

export async function verifyConfirmed(tools){
  const gate=await panGate();if(gate.blocked)return {verified:[],needs_human:true,platform_blocked:true,whole_site_complete:false};
  const script="import sys,json;sys.path.insert(0,sys.argv[1]);from lib.journal import Journal;from lib.crawl import CrawlQueue;from pathlib import Path;q=CrawlQueue(Path(sys.argv[1])/'state');v=q.status();frozen={d['scope'] for d in v['deferred']};print(json.dumps([{'operation_id':o['operation_id'],'article_ids':o['article_ids'],'destination':o['destination'],'names':[r['name'] for r in o['roots']]} for o in Journal(Path(sys.argv[1])/'state').operations() if o['state']=='submitted' and 'share:'+o['share_url'] not in frozen and (not v.get('date_window') or any(q.window_article_allowed(i) for i in o['article_ids']))],ensure_ascii=False))";
  const pending=JSON.parse(await python(['-c',script,ROOT]));if(!pending.length)return {verified:[]};
  const legacy=await readLegacyBrowserSettings();
  if(!legacy)return {verified:[],blocked:'LOCAL_BROWSER_SETTINGS_REQUIRED'};
  const h=occupancyBootstrap+';'+await source(tools,'browser-pan.js'),q=configuredQuickUi(await source(tools,'quick-ui.js'),legacy.targetRoot,legacy.legacyAccountLabel),verified=[],unresolved=[];
  for(const dest of [...new Set(pending.map(x=>x.destination))]){
    // Never split a single operation's roots into independently verified chunks.
    // The real Journal validator requires its complete root set in one readback.
    const operations=pending.filter(x=>x.destination===dest);
    for(let i=0;i<operations.length;i++){
      const op=operations[i],expected=op.names,setup='(async()=>{const h='+h+';const q='+q+';await ('+prepareTargetRows.toString()+')('+JSON.stringify(expected)+','+JSON.stringify(dest)+','+JSON.stringify(legacy.legacyAccountLabel)+');return await window.wzQuickPage.target('+JSON.stringify(expected)+');})()';
      const steps=i===0?[{open:{url:'https://pan.baidu.com/disk/main#/index?category=all&path='+encodeURIComponent(dest)}},{wait_url:{url:'https://pan.baidu.com/disk/main'}},{eval:{script:setup}}]:[{eval:{script:setup}}];
      const r=await project(tools,steps);
      if(!r.ok){unresolved.push({operation_id:op.operation_id,destination:dest,names:expected,no_resave:true,reason:r.result.reason});continue}
      const v=r.value,result=await transaction('verify',{destination:v[0],rows:v[1].map(x=>({target_id:x[0],name:x[1],is_dir:x[2],size:x[3]})),account_matches:v[2],observed_at:v[3]});
      const own=result.verified.filter(x=>x.operation_id===op.operation_id&&x.state==='saved_root_verified');
      if(!own.length)unresolved.push({operation_id:op.operation_id,destination:dest,names:expected,no_resave:true,reason:'COMPLETE_OPERATION_NOT_VERIFIED_NO_RESAVE'});
      verified.push(...own);console.log(result);
    }
  }
  /* Derived report refresh is outside the claim/receipt/readback critical path. */return {verified,unresolved,recursive_verified:false,whole_site_complete:false};
}
