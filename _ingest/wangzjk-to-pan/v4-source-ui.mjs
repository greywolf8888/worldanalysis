/** Strict ordinary share-page inventory: no network calls, no download, no write. */
import {createHash} from 'node:crypto';
const {currentAccountMatches,currentShareHasLiveAccount,isOfficialAccountTab,isOfficialActiveAccountTab,tabUrlUnavailable}=await import(
  new URL('./current-account-ui.mjs'+new URL(import.meta.url).search,import.meta.url));
import {readLegacyBrowserSettings} from './browser-runtime-config.mjs';
const ordered=(a,b)=>{const A=[...a],B=[...b];for(let i=0;i<Math.min(A.length,B.length);i++){const d=A[i].codePointAt(0)-B[i].codePointAt(0);if(d)return d;}return A.length-B.length;};
export const compact=v=>typeof v==='object'&&v!==null?Array.isArray(v)?'['+v.map(compact).join(',')+']':'{'+Object.keys(v).sort(ordered).map(k=>JSON.stringify(k)+':'+compact(v[k])).join(',')+'}':JSON.stringify(v);
export const sha=v=>createHash('sha256').update(v).digest('hex');
const same=(a,b)=>compact(a)===compact(b);
const UNKNOWN_FOLDER_SIZE='normal_ui_official_folder_size_unavailable';
export function elasticCapacityPolicyRef(ref){
 return typeof ref?.path==='string'&&/^_exchange[/]control[/]decisions[/]transfer-[a-f0-9]{40}-elastic-capacity[.]json$/.test(ref.path)
  &&typeof ref.sha256==='string'&&/^[a-f0-9]{64}$/.test(ref.sha256)&&Object.keys(ref).length===2;
}
function unknownFolderBudget(scope){
 const budget=scope?.size_evidence;
 return scope?.acquisition_scope==='project_folder'&&elasticCapacityPolicyRef(scope.capacity_policy_ref)
  &&budget?.kind==='unknown'&&budget.evidence_class===UNKNOWN_FOLDER_SIZE&&!Object.hasOwn(budget,'bytes');
}
export function canonicalOpenedShare(value){
 try{
  const url=new URL(value),key=url.pathname.match(/^\/s\/(1[A-Za-z0-9_-]{1,128})\/?$/);
  if(url.origin!=='https://pan.baidu.com'||url.username||url.password||!key||
     [...url.searchParams.keys()].some(name=>/^(pwd|accesscode|password)$/i.test(name)))return null;
  return url.origin+'/s/'+key[1];
 }catch{return null;}
}

export async function checkBoundShareTab(tools,binding,sourceSha){
 if(!binding?.browserSession||!binding.panTab||!binding.accountTab||binding.panTab===binding.accountTab||
    !/^[a-f0-9]{64}$/.test(sourceSha))throw Error('ORIGINAL_PINNED_SHARE_REQUIRED');
 const fail=()=>{throw Error('BOUND_ACTIVE_SHARE_OR_ACCOUNT_TAB_CHANGED');};
 const tabsFor=async activeId=>{
  const state=await tools.dsh_browser_session({});
  const tabs=Array.isArray(state?.tabs)?state.tabs:[];
  const share=tabs.filter(tab=>tab.id===binding.panTab);
  const account=tabs.filter(tab=>tab.id===binding.accountTab);
  const active=tabs.filter(tab=>tab.active===true);
  if(state?.session!==binding.browserSession||share.length!==1||account.length!==1||
     active.length!==1||active[0].id!==activeId)fail();
  return {share:share[0],account:account[0]};
 };
 const shareMatches=async tab=>{
  if(!tabUrlUnavailable(tab)){
   const share=canonicalOpenedShare(tab.url);
   return share!==null&&sha(share)===sourceSha;
  }
  const script='(async()=>{const share=('+canonicalOpenedShare.toString()+')(location.href);'+
    'if(window.top!==window||!share||!globalThis.crypto?.subtle)return false;'+
    'const digest=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(share));'+
    'return Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,"0")).join("")===arguments[0]})()';
  const result=await tools.dsh_browser_execute({script,args:[sourceSha]});
  return result?.ok===true&&(result.value===true||result.value==='true');
 };
 const state=await tabsFor(binding.panTab);
 if(!await shareMatches(state.share))fail();
 if(!tabUrlUnavailable(state.account)){
  if(!isOfficialAccountTab(state.account))fail();
  return;
 }
 const switched=await tools.dsh_browser_switch_tab({tabId:binding.accountTab});
 if(switched?.switched!==true)fail();
 try{
  const {account}=await tabsFor(binding.accountTab);
  if(!await isOfficialActiveAccountTab(tools,account))fail();
 }finally{
  if((await tools.dsh_browser_switch_tab({tabId:binding.panTab}))?.switched!==true)fail();
 }
 const restored=await tabsFor(binding.panTab);
 if(!await shareMatches(restored.share)||
    (!tabUrlUnavailable(restored.account)&&!isOfficialAccountTab(restored.account)))fail();
}

async function pinOpenedShareDocument(expectedSha,canonical){
 const share=canonical(location.href),doc=performance.timeOrigin;
 if(!share||window.top!==window||!document.title.includes('百度网盘')||!Number.isFinite(doc)||doc<=0||!globalThis.crypto?.subtle)return null;
 const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(share));
 const actual=[...new Uint8Array(digest)].map(byte=>byte.toString(16).padStart(2,'0')).join('');
 if(actual!==expectedSha||canonical(location.href)!==share||performance.timeOrigin!==doc)return null;
 const pin={sha256:actual,epoch:doc};
 const isCurrent=expected=>expected?.sha256===actual&&expected.epoch===doc&&
  performance.timeOrigin===doc&&canonical(location.href)===share&&document.title.includes('百度网盘');
 const isRoot=expected=>{
  if(!isCurrent(expected))return false;
  const hash=location.hash||'';
  if(['','#','#/','#list'].includes(hash))return true;
  try{return decodeURIComponent(hash.match(/(?:^|[?&#/])path=([^&]*)/)?.[1]??'')==='/';}catch{return false;}
 };
 if(!window.wzBoundShareDocument){
  Object.defineProperty(window,'wzBoundShareDocument',{value:Object.freeze({isCurrent,isRoot})});
 }
 return window.wzBoundShareDocument.isCurrent?.(pin)===true?JSON.stringify(pin):null;
}

export async function bindOpenedShareDocument(tools,sourceSha){
 if(!/^[a-f0-9]{64}$/.test(sourceSha))throw Error('ORIGINAL_PINNED_SHARE_REQUIRED');
 const script='('+pinOpenedShareDocument.toString()+')(arguments[0],'+canonicalOpenedShare.toString()+')';
 const result=await tools.dsh_browser_execute({script,args:[sourceSha]});
 const pin=result.ok&&result.value?JSON.parse(result.value):null;
 if(pin?.sha256!==sourceSha||!Number.isFinite(pin.epoch)||pin.epoch<=0)throw Error('OPENED_SHARE_DOCUMENT_NOT_PROVEN');
 return pin;
}

export function inventoryDOM(share,path,currentAccount=null,readAccount=null,legacyLabel=null){
 const visible=e=>!!(e&&e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.closest('[hidden],[aria-hidden=true]'));
 const h=location.hash||'',m=h.match(/(?:^|[?&#/])path=([^&]*)/);let actual=null;
 try{actual=!h||['#','#/','#list'].includes(h)?'/':m?decodeURIComponent(m[1]):null;}catch{}
 const shareMatches=typeof share==='string'?location.origin+location.pathname===share:
  window.wzBoundShareDocument?.isCurrent(share)===true;
 const accountMatches=currentAccount===null?typeof legacyLabel==='string'&&legacyLabel.length>0&&document.body.textContent.includes(legacyLabel):
  path==='/'&&typeof share!=='string'&&typeof readAccount==='function'&&readAccount(currentAccount);
 if(!shareMatches||actual!==path||!accountMatches)return null;
 const rs=[...document.querySelectorAll('dd[data-file-key]')].filter(visible);
 const labels=[...document.querySelectorAll('.share-header-sub-item')].filter(visible).map(e=>e.innerText.trim()).filter(t=>/^共[0-9,]+个文件$/.test(t));
 if(labels.length!==1||Number(labels[0].replace(/\D/g,''))!==rs.length||rs.length>200||[...document.querySelectorAll('button,a')].filter(visible).some(e=>/^下一页$|^加载更多$/.test(e.innerText.trim())&&!e.disabled))return null;
 const out=[];for(const r of rs){
  const a=r.querySelector('a.filename'),size=r.querySelector('.file-size'),nm=a?.getAttribute('title')||a?.innerText.trim(),id=r.getAttribute('data-file-key');
  if(!visible(a)||!visible(size)||!id||!/^[A-Za-z0-9_:-]{1,96}$/.test(id)||!nm||nm==='.'||nm==='..'||/[\x00-\x1f/\\]/.test(nm))return null;
  const label=size.innerText.trim(),k=/^[0-9,]+个文件$/.test(label),exact=[...new Set([label,size.getAttribute('title'),size.getAttribute('aria-label')].filter(x=>typeof x==='string'&&/^\s*\d[\d,]*\s*(?:B|字节)\s*$/i.test(x)).map(x=>Number(x.replace(/[^0-9]/g,''))))];
  if(!k&&(exact.length!==1||!Number.isSafeInteger(exact[0])))return null;
  out.push({source_id:id,name:nm,is_dir:k,size:k?0:exact[0]});
 }
 return new Set(out.map(x=>x.source_id)).size===out.length&&new Set(out.map(x=>x.name)).size===out.length?out:null;
}
const sortRoots=rows=>[...rows].sort((a,b)=>ordered(a.source_id,b.source_id));
async function read(tools,share,path,legacyLabel){
 const r=await tools.dsh_browser_execute({script:'('+inventoryDOM.toString()+')(arguments[0],arguments[1],null,null,arguments[2])',args:[share,path,legacyLabel]});
 if(!r.ok||r.value==null)return null;return JSON.parse(r.value);
}

export function projectFolderDOM(documentPin,inventory,currentAccount=null,readAccount=null,legacyLabel=null){
 if(window.wzBoundShareDocument?.isRoot?.(documentPin)!==true)return null;
 const roots=inventory(documentPin,'/',currentAccount,readAccount,legacyLabel);
 if(roots?.length!==1||!roots[0].is_dir)return null;
 const rows=[...document.querySelectorAll('dd[data-file-key]')].filter(row=>row.getClientRects().length&&
  getComputedStyle(row).visibility==='visible'&&!row.closest('[hidden],[aria-hidden=true]'));
 if(rows.length!==1)return null;
 const field=rows[0].querySelector('.file-size');
 if(!field?.getClientRects().length)return null;
 const caption=field.innerText.trim();
 const countsOnly=/^[0-9,]+\s*个文件$/.test(caption);
 const exact=new Set(),upper=new Set();
 let unsupportedSize=false;
 for(const label of [caption,field.getAttribute('title'),field.getAttribute('aria-label')]){
  if(typeof label!=='string')continue;
  const match=label.trim().match(/^(?:(总大小[：:]?\s*|不超过\s*|最多\s*))?(\d[\d,]*)\s*(?:B|字节)$/i);
  if(!match||!/^\d+$|^\d{1,3}(,\d{3})+$/.test(match[2])){
   if(/\d\s*(?:[KMGT](?:i?B)?\b|B\b|字节)/i.test(label))unsupportedSize=true;
   continue;
  }
  const bytes=Number(match[2].replaceAll(',',''));
  if(!Number.isSafeInteger(bytes)||bytes<=0){unsupportedSize=true;continue;}
  if(/^(不超过|最多)/.test(match[1]??''))upper.add(bytes);else exact.add(bytes);
 }
 if(unsupportedSize||exact.size>1||upper.size>1)return null;
 const [amount]=exact,[bound]=upper;
 if(amount!==undefined&&bound!==undefined&&amount>bound)return null;
 if(amount!==undefined)return {roots,size_kind:'exact_bytes',size_bytes:amount};
 if(bound!==undefined)return {roots,size_kind:'upper_bound_bytes',size_bytes:bound};
 return countsOnly?{roots,size_missing:true}:null;
}

export async function observeOpenedProjectFolder(tools,{documentPin,guardTab,scope,currentAccount=null}){
 if(!/^[a-f0-9]{64}$/.test(documentPin?.sha256)||typeof guardTab!=='function')throw Error('ORIGINAL_PINNED_SHARE_REQUIRED');
 if(currentAccount!==null&&(!currentAccountMatches(currentAccount,{...currentAccount,target:scope?.destination})||
    currentAccount.liveProof?.loggedIn!==true))throw Error('CURRENT_ACCOUNT_AUTHORIZATION_REQUIRED');
 await guardTab();
 if((await tools.dsh_browser_challenge({})).blocked)throw Error('ACTUAL_PLATFORM_CHALLENGE_NO_SAVE');
 // Native dsh_browser_execute accepts string arguments. Decode the two fixed payloads in the page context.
 const legacy=currentAccount===null?await readLegacyBrowserSettings():null;
 const script='JSON.stringify(('+projectFolderDOM.toString()+')(JSON.parse(arguments[0]),'+inventoryDOM.toString()+',JSON.parse(arguments[1]),'+currentShareHasLiveAccount.toString()+','+JSON.stringify(legacy?.legacyAccountLabel??null)+'))';
 const result=await tools.dsh_browser_execute({script,args:[JSON.stringify(documentPin),JSON.stringify(currentAccount)]});
 if(!result?.ok)throw Error('LIVE_PROJECT_FOLDER_PAGE_READ_FAILED');
 let proof=result.value;
 try{for(let depth=0;depth<2&&typeof proof==='string';depth++)proof=JSON.parse(proof);}
 catch{throw Error('LIVE_PROJECT_FOLDER_PAGE_READ_FAILED');}
 if(proof?.roots?.length!==1||!proof.roots[0].is_dir||typeof proof.roots[0].source_id!=='string'||
    (scope&&!same(scope.roots,proof.roots)))throw Error('LIVE_PROJECT_FOLDER_ROOT_NOT_VERIFIED');
 const budget=scope?.size_evidence;
 const pinnedEstimate=proof.size_missing===true&&scope?.acquisition_scope==='project_folder'&&
  budget?.evidence_class==='prior_official_listing_estimate'&&budget.kind==='upper_bound_bytes'&&
  Number.isSafeInteger(budget.bytes)&&budget.bytes>0&&typeof budget.basis_ref?.path==='string'&&
  /^_exchange\/dsh\/catalog\/[A-Za-z0-9_-]+-capacity-[A-Za-z0-9_-]+\.json$/.test(budget.basis_ref.path)&&
  /^[a-f0-9]{64}$/.test(budget.basis_ref.sha256);
 const unknown=proof.size_missing===true&&unknownFolderBudget(scope);
 if(!pinnedEstimate&&!unknown&&(!['exact_bytes','upper_bound_bytes'].includes(proof.size_kind)||!Number.isSafeInteger(proof.size_bytes)||
    proof.size_bytes<=0))throw Error('LIVE_PROJECT_FOLDER_SIZE_NOT_VERIFIED');
 const liveSize=unknown?{evidence_class:UNKNOWN_FOLDER_SIZE,size_kind:'unknown',size_bytes:null}:
  pinnedEstimate?{evidence_class:budget.evidence_class,size_kind:budget.kind,size_bytes:budget.bytes,basis_ref:budget.basis_ref}:
  {evidence_class:'normal_ui_official_folder_size',size_kind:proof.size_kind,size_bytes:proof.size_bytes};
 return {acquisition_scope:'project_folder',scope:'selected_roots_only',whole_share:true,...liveSize,
  source_revision:'sr_'+sha(compact(['project_folder',proof.roots])),
  roots:proof.roots,source_root_id:proof.roots[0].source_id,observed_at:new Date().toISOString()};
}

export function matchProjectFolder(scope,proof,item){
 const budget=scope?.size_evidence;
 const size=proof?.size_bytes;
 const evidenceMatches=proof?.evidence_class==='normal_ui_official_folder_size'&&!Object.hasOwn(proof,'basis_ref')||
  (proof?.evidence_class==='prior_official_listing_estimate'&&budget?.evidence_class===proof.evidence_class&&
   budget.kind==='upper_bound_bytes'&&proof.size_kind===budget.kind&&size===budget.bytes&&same(proof.basis_ref,budget.basis_ref));
 const sizeMatches=Number.isSafeInteger(size)&&size>0&&Number.isSafeInteger(budget?.bytes)&&budget.bytes>0&&
  (budget.kind==='exact_bytes'&&proof.size_kind==='exact_bytes'&&size===budget.bytes||
   budget.kind==='upper_bound_bytes'&&['exact_bytes','upper_bound_bytes'].includes(proof.size_kind)&&size<=budget.bytes);
 const unknownMatches=unknownFolderBudget(scope)&&(
  proof?.size_kind==='unknown'&&size===null&&proof.evidence_class===UNKNOWN_FOLDER_SIZE&&!Object.hasOwn(proof,'basis_ref')||
  proof?.evidence_class==='normal_ui_official_folder_size'&&!Object.hasOwn(proof,'basis_ref')&&
   ['exact_bytes','upper_bound_bytes'].includes(proof.size_kind)&&Number.isSafeInteger(size)&&size>0);
 if(scope?.acquisition_scope!=='project_folder'||proof?.acquisition_scope!=='project_folder'||
    proof.source_revision!==item.source_revision||!same(scope.roots,proof.roots)||!(unknownMatches||evidenceMatches&&sizeMatches))
  throw Error('LIVE_PROJECT_FOLDER_SCOPE_MISMATCH');
 return {...proof,range_manifest_sha256:item.range_manifest_ref.sha256};
}
/** Same ordinary directory walk for a public share or the already authorized document. */
async function observeShareTree(tools,{share,guardTab,open}){
 const legacy=await readLegacyBrowserSettings();
 if(!legacy)throw Error('LOCAL_BROWSER_SETTINGS_REQUIRED');
 const begin=Date.now();
 const check=async()=>{if(Date.now()-begin>85000)throw Error('BOUNDED_RECURSIVE_READ_LIMIT');await guardTab();if((await tools.dsh_browser_challenge({})).blocked)throw Error('ACTUAL_PLATFORM_CHALLENGE_NO_SAVE');};
 const load=async path=>{for(let i=0;i<5;i++){await check();const rows=await read(tools,share,path,legacy.legacyAccountLabel);if(Array.isArray(rows))return rows;await new Promise(r=>setTimeout(r,170));}throw Error('DIRECTORY_COMPLETENESS_OR_EXACT_BYTE_LABEL_MISSING');};
 await check();if(open)await open();
 const original=sortRoots(await load('/'));if(!original.length||!original.every(x=>x.is_dir))throw Error('WHOLE_ORIGINAL_DIRECTORY_ROOTS_REQUIRED');
 const dirs=[],files=[];const walk=async(path,rows,depth)=>{if(depth>18)throw Error('BOUNDED_DEPTH_LIMIT');for(const x of rows){
  const next=(path==='/'?'':path)+'/'+x.name;
  if(x.is_dir){if(dirs.length>=120)throw Error('BOUNDED_FOLDERS_LIMIT');dirs.push(next.slice(1));await check();
   const pinned=typeof share==='string'?'true':'window.wzBoundShareDocument?.isCurrent('+JSON.stringify(share)+')===true';
   const selected=await tools.dsh_browser_do({autoDismiss:false,timeoutMs:6500,steps:[{check:{js:'(()=>{const s='+JSON.stringify('dd[data-file-key="'+x.source_id+'"] a.filename')+';const a=document.querySelector(s);return '+pinned+'&&document.querySelectorAll(s).length===1&&(a.getAttribute("title")||a.innerText.trim())==='+JSON.stringify(x.name)+'})()'}},{tap:{target:{by:'css',value:'dd[data-file-key="'+x.source_id+'"] a.filename'}}}]});
   if(!selected.ok)throw Error('NORMAL_DIRECTORY_CONTROL_UNAVAILABLE');const child=await load(next);await walk(next,child,depth+1);await check();if(!(await tools.dsh_browser_back({})).back)throw Error('ORIGINAL_DIRECTORY_BACK_UNAVAILABLE');const again=await load(path);if(!same(sortRoots(rows),sortRoots(again)))throw Error('LIVE_DIRECTORY_CHANGED');}
  else {if(files.length>=4000)throw Error('BOUNDED_FILES_LIMIT');files.push({file:next.slice(1),bytes:x.size});}
 }};
 await walk('/',original,0);await check();const again=sortRoots(await load('/'));if(!same(again,original))throw Error('LIVE_ORIGINAL_ROOT_CHANGED');
 dirs.sort(ordered);files.sort((a,b)=>ordered(a.file,b.file));return {scope:'recursive',evidence_class:'normal_ui_exact_directory_listing',whole_share:true,source_revision:'sr_'+sha(compact([original,dirs,files])),observed_at:new Date(begin).toISOString(),roots:original,directories:dirs,files};
}

export async function observeOpenedRecursiveShare(tools,{documentPin,guardTab}){
 if(!/^[a-f0-9]{64}$/.test(documentPin?.sha256)||!Number.isFinite(documentPin.epoch)||documentPin.epoch<=0||
    typeof guardTab!=='function')throw Error('ORIGINAL_PINNED_SHARE_REQUIRED');
 return observeShareTree(tools,{share:documentPin,guardTab});
}

export async function observeRecursiveShare(tools,{share,code,guardTab}){
 if(!/^https:\/\/pan\.baidu\.com\/s\/1[A-Za-z0-9_-]{1,128}$/.test(share)||code&&!/^[A-Za-z0-9]{4}$/.test(code)||typeof guardTab!=='function')throw Error('NORMAL_SOURCE_REQUIRED');
 const open=async()=>{
  const initial=await tools.dsh_browser_open({url:share+(code?'?pwd='+encodeURIComponent(code):'')});
  if(initial.challenge?.blocked)throw Error('ACTUAL_PLATFORM_CHALLENGE_NO_SAVE');
  if(!(await tools.dsh_browser_wait({url:share,selector:'dd[data-file-key] a.filename',timeoutMs:8500})).ready)throw Error('ORIGINAL_SHARE_NOT_READY');
 };
 return observeShareTree(tools,{share,guardTab,open});
}
export function matchRecursive(scope,proof,item){
 if(!proof||proof.source_revision!==item.source_revision||proof.scope!=='recursive'||!same(scope.roots,proof.roots)||!same(scope.directories,proof.directories)||!same(scope.files,proof.files))throw Error('FROZEN_RECURSIVE_RANGE_DIFFERS');
 return {evidence_class:proof.evidence_class,scope:proof.scope,whole_share:proof.whole_share,source_revision:proof.source_revision,observed_at:proof.observed_at,range_manifest_sha256:item.range_manifest_ref.sha256};
}
export function v4Capacity(cap,bytes,floor,policyRef=null){
 const age=Date.now()-Date.parse(cap?.observed_at);
 if(cap?.allow!==true||cap.minimum_free_bytes!==floor||!Number.isSafeInteger(cap.remaining_bytes)||
    !Number.isFinite(age)||age<0||age>30000)return false;
 const known=Number.isSafeInteger(bytes)&&bytes>0;
 if(policyRef===null)return known&&cap.remaining_bytes-bytes>floor;
 return elasticCapacityPolicyRef(policyRef)&&cap.remaining_bytes>0&&
  (bytes===null||known&&bytes<=cap.remaining_bytes)&&cap.account_matches===true&&cap.capacity_region_confirmed===true&&
  cap.evidence_class==='normal_ui_dom'&&cap.source_url==='https://pan.baidu.com/disk/main';
}
