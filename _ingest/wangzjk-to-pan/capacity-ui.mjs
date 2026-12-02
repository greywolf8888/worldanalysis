import { fileURLToPath } from 'node:url';
import { readLegacyBrowserSettings, validCloudTarget } from './browser-runtime-config.mjs';
const {currentAccountDOM,currentAccountMatches,isOfficialAccountTab,isOfficialActiveAccountTab,proveCurrentAccountTab,tabUrlUnavailable}=await import(
  new URL('./current-account-ui.mjs'+new URL(import.meta.url).search,import.meta.url));

/** Observed live Baidu disk sidebar only; never reads private application state. */
export function captureCapacityDOM(account=null,inspect=null,legacyLabel=null){
 const rows=[...document.querySelectorAll('.wp-s-aside-nav__quota-body-text')].filter(e=>e.getClientRects().length);
 const observed=account&&inspect?inspect():null;
 return {schema:'wangzjk-capacity-ui.v1',evidence_class:'normal_ui_dom',source_url:location.origin+location.pathname,
  observed_at:new Date().toISOString(),account_matches:account?observed?.loggedIn===true&&observed.documentId===account.documentId:
   typeof legacyLabel==='string'&&legacyLabel.length>0&&document.body.textContent.includes(legacyLabel),
  capacity_region_confirmed:rows.length===1,capacity_text:rows.length===1?rows[0].textContent.trim():null};
}
export function capacityFact(raw,{mixedBareBounds=false}={}){
 if(!raw||raw.capacity_region_confirmed!==true||typeof raw.capacity_text!=='string')return null;
 const m=/^(\d+(?:\.\d+)?)\s*([KMGT](?:iB|B)?)\s*\/\s*(\d+(?:\.\d+)?)\s*([KMGT](?:iB|B)?)$/.exec(raw.capacity_text);if(!m)return null;
 const bases=u=>u.endsWith('iB')?[1024]:u.endsWith('B')?[1000]:[1000,1024];
 const part=(value,unit,base,upper)=>{const power={K:1,M:2,G:3,T:4}[unit[0]],digits=(value.split('.')[1]||'').length,step=10**-digits;
  const bytes=(Number(value)+(upper?step:-step))*base**power;return upper?Math.ceil(bytes):Math.floor(bytes)};
 // Explicit SI/binary labels retain their meaning. The current-account path
 // uses the worst combination even when the two bare labels use different bases.
 const bare= m[2].length===1&&m[4].length===1;
 const candidates=bare&&!mixedBareBounds?[1000,1024].map(base=>({used:part(m[1],m[2],base,true),total:part(m[3],m[4],base,false)})):
  bases(m[2]).flatMap(usedBase=>bases(m[4]).map(totalBase=>({used:part(m[1],m[2],usedBase,true),total:part(m[3],m[4],totalBase,false)})));
 const bytes=candidates.sort((a,b)=>(a.total-a.used)-(b.total-b.used))[0];
 return {schema:raw.schema,evidence_class:raw.evidence_class,source_url:raw.source_url,observed_at:raw.observed_at,
  account_matches:raw.account_matches,capacity_region_confirmed:true,used_bytes:bytes.used,total_bytes:bytes.total};
}
export function createCapacityInspector(tools,{now=Date.now,browserBinding=null,keepShareOpen=false,currentAccount=null,legacySettings=undefined}={}){
 let latest=null,article=null,binding=null,currentProof=null,legacy=null;
 const capture=()=>`(${captureCapacityDOM.toString()})(${JSON.stringify(currentProof)},(${currentAccountDOM.toString()}),${JSON.stringify(legacy?.legacyAccountLabel??null)})`;
 const run=async context=>{
  if(context.stage==='before_prepare'){
   latest=null;article=null;currentProof=null;
   binding=browserBinding;
   legacy=currentAccount?null:(legacySettings===undefined?await readLegacyBrowserSettings():legacySettings);
   if(!currentAccount&&(!legacy||!validCloudTarget(legacy.targetRoot)))return null;
   if(!binding){
    const r=await tools.read({file_path:fileURLToPath(new URL('./state/fast-tabs.json',import.meta.url)),limit:100});
    if(r.lines.length!==r.totalLines)return null;binding=JSON.parse(r.lines.map(x=>x.text).join('\n'));
   }
   if(currentAccount!==null&&(!keepShareOpen||!currentAccountMatches(currentAccount,{...binding,target:context.destination})))return null;
   const s=await tools.dsh_browser_session({});const pan=s.tabs.find(t=>t.id===binding.panTab),site=s.tabs.find(t=>t.id===binding.siteTab);
   if(!pan||((!keepShareOpen||!tabUrlUnavailable(pan))&&!pan.url?.startsWith('https://pan.baidu.com/'))||
    (!keepShareOpen&&(!site||pan.id===site.id||!site.url.startsWith('https://www.wangzjk.com/')))||
    (binding.browserSession&&binding.browserSession!==s.session))return null;
   if(keepShareOpen){
    const account=s.tabs.find(t=>t.id===binding.accountTab);
    if(!pan.active||!account||account.id===pan.id||(!tabUrlUnavailable(account)&&!isOfficialAccountTab(account)))return null;
    const switched=await tools.dsh_browser_switch_tab({tabId:account.id});
    if(switched.switched!==true)return null;
   }else if(!pan.active)await tools.dsh_browser_switch_tab({tabId:pan.id});
   const previous=pan.url,back=!keepShareOpen&&context.preserve_current===true&&previous.startsWith('https://pan.baidu.com/s/');
   try{
    if(keepShareOpen){
     const active=await tools.dsh_browser_session({});
     const activeTabs=active.tabs?.filter(tab=>tab.active===true)??[];
     if(active.session!==binding.browserSession||activeTabs.length!==1||activeTabs[0].id!==binding.accountTab||
        !await isOfficialActiveAccountTab(tools,activeTabs[0]))return null;
    }
    if(!keepShareOpen){
     const nav=await tools.dsh_browser_do({autoDismiss:false,steps:[{open:{url:'https://pan.baidu.com/disk/main#/index?category=all&path='+encodeURIComponent(legacy.targetRoot)}},{wait_url:{url:'https://pan.baidu.com/disk/main'}}],timeoutMs:20000});
     if(!nav.ok)return null;
    }
    if(currentAccount)currentProof=await proveCurrentAccountTab(tools,currentAccount,{now});
    const observe='new Promise((resolve,reject)=>{const capture=()=>'+capture()+';const parse='+capacityFact.toString()+';let observer,timer;const check=()=>{const raw=capture(),fact=parse(raw,{mixedBareBounds:'+!!currentAccount+'});if(location.pathname==="/disk/main"&&raw.account_matches===true&&fact&&Number.isSafeInteger(fact.used_bytes)&&Number.isSafeInteger(fact.total_bytes)&&fact.used_bytes>=0&&fact.total_bytes>0&&fact.used_bytes<=fact.total_bytes){observer?.disconnect();clearTimeout(timer);resolve(JSON.stringify(raw));return true}return false};if(check())return;observer=new MutationObserver(check);observer.observe(document.body,{childList:true,subtree:true,characterData:true,attributes:true});timer=setTimeout(()=>{observer.disconnect();reject(Error("CAPACITY_UI_NOT_READY"))},12000)})';
    const started=now(),data=await tools.dsh_browser_execute({script:observe}),received=now();
    if(!data.ok||!data.value||!Number.isSafeInteger(started)||!Number.isSafeInteger(received)||received<started)return null;
    const raw=JSON.parse(data.value),browserAt=Date.parse(raw.observed_at);
    if(!Number.isFinite(browserAt)||browserAt<started-1000||browserAt>received+1000)return null;
    // Retain native observation time and bound its clock skew to this read interval.
    const fact=capacityFact(raw,{mixedBareBounds:!!currentAccount});if(!fact)return null;
    latest=Object.freeze({...fact,browser_observed_at:raw.observed_at,observed_at:new Date(received).toISOString()});article=context.article_id;
    if(back){await tools.dsh_browser_back({});const waited=await tools.dsh_browser_wait({url:previous.split('?')[0].split('#')[0],timeoutMs:15000});if(!waited.ready){latest=null;return null}}
   }finally{
    if(keepShareOpen){
     const restored=await tools.dsh_browser_switch_tab({tabId:pan.id});
     if(restored.switched!==true){latest=null;currentProof=null;throw Error('CAPACITY_ORIGINAL_PAN_RESTORE_REQUIRED');}
    }
   }
  }
  if(context.stage==='before_click'&&context.target_inventory?.evidence_class==='normal_ui_read_response'){
   const inv=context.target_inventory;if(article!==context.article_id||!binding?.accountTab||!inv.coverage?.document_id)return null;
   if(currentAccount!==null&&!currentAccountMatches(currentAccount,{...binding,target:context.destination}))return null;
   const session=await tools.dsh_browser_session({});if(session.session!==binding.browserSession||!session.tabs.some(t=>t.id===binding.accountTab)||!session.tabs.some(t=>t.id===binding.panTab))return null;
   try{
    const switched=await tools.dsh_browser_switch_tab({tabId:binding.accountTab});if(switched.switched!==true)return null;
    if(currentAccount){
     currentProof=null;
     currentProof=await proveCurrentAccountTab(tools,currentAccount,{now,expected:{documentId:inv.coverage.document_id}});
    }
    const script='(()=>{const raw='+capture()+';const q=new URLSearchParams((location.hash.split("?")[1]||""));return JSON.stringify({...raw,document_id:String(performance.timeOrigin),document_started_at:new Date(performance.timeOrigin).toISOString(),directory:q.get("path")})})()';
    const data=await tools.dsh_browser_execute({script});if(!data.ok||!data.value)return null;const raw=JSON.parse(data.value),doc=Date.parse(raw.document_started_at),at=now();
    if(raw.document_id!==inv.coverage.document_id||raw.directory!==context.destination||raw.source_url!=='https://pan.baidu.com/disk/main'||raw.account_matches!==true||!Number.isFinite(doc)||at-doc<0||at-doc>30000)return null;
    const fact=capacityFact({...raw,observed_at:raw.document_started_at},{mixedBareBounds:!!currentAccount});if(!fact)return null;
    latest=Object.freeze({...fact,document_id:raw.document_id,browser_observed_at:raw.observed_at});
   }finally{const restored=await tools.dsh_browser_switch_tab({tabId:binding.panTab});if(restored.switched!==true){latest=null;currentProof=null;throw Error('CAPACITY_ORIGINAL_PAN_RESTORE_REQUIRED')}}
  }
  return article===context.article_id?latest:null;
 };
 run.currentAccountProof=()=>currentProof?structuredClone(currentProof):null;
 return run;
}
