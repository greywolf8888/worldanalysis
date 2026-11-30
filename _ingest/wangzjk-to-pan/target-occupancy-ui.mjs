const {currentAccountMatches,proveCurrentAccountTab}=await import(
  new URL('./current-account-ui.mjs'+new URL(import.meta.url).search,import.meta.url));

/** Observe ONLY normal personal-drive UI-issued GET list responses.
 * No direct network calls, credentials, account internals, or cloud writes.
 * Only archive category ROOTS are read, never package descendants.
 */
export function createTargetListObserver(approvedRoot=null) {
  const ROOT='/apps/教育分析学习/wangzjk.com',version='20261117.3',books=new Map();
  const observedRoot=approvedRoot??ROOT;
  let serial=0,installed=false;
  const iso=ms=>new Date(ms).toISOString();
  const critical=['dir','page','num','order','desc','showempty','folder','folder_type','isdir','category','file_type','type','filter','search','keyword','ext','suffix'];
  function parameters(u){if(critical.some(k=>u.searchParams.getAll(k).length>1))return null;for(const k of u.searchParams.keys())if(/^(?:start|offset|cursor|next|next_cursor|limit|page_size|page_no|pageNum|pageToken)$/i.test(k))return null;for(const k of u.searchParams.keys())if(/folder|is.?dir|category|file.?type|typefilter|filter|search|keyword|suffix|(?:^|_)ext|^kind$/i.test(k)&&!critical.includes(k))return null;return Object.fromEntries(critical.map(k=>[k,u.searchParams.get(k)]));}
  function context() {
    try {const q=new URLSearchParams(location.hash.split('?')[1]||'');return {origin:location.origin,pathname:location.pathname,directory:q.get('path')||'/',category:q.get('category'),search:q.get('search'),document_id:String(performance.timeOrigin)};}catch{return null;}
  }
  function begin(method,input,ctx=context(),now=Date.now()) {
    try {
      const u=new URL(typeof input==='string'?input:input.url,'https://pan.baidu.com');
      if(u.username||u.password)return null;const contract=parameters(u);if(!contract)return null;
      const dir=contract.dir;
      if(String(method||'GET').toUpperCase()!=='GET'||u.origin!=='https://pan.baidu.com'||u.pathname!=='/api/list'||!dir||
        !(dir===observedRoot||(approvedRoot===null&&dir.startsWith(ROOT+'/')&&!dir.slice(ROOT.length+1).includes('/'))))return null;
      if(dir!==observedRoot){const name=dir.slice(ROOT.length+1);if(!/^[0-9]{2}_/.test(name)||name.includes('%')||name.includes(String.fromCharCode(92)))return null;}
      if(ctx?.origin!=='https://pan.baidu.com'||ctx?.pathname!=='/disk/main'||typeof ctx?.document_id!=='string'||!ctx.document_id)return null;
      const page=Number(u.searchParams.get('page')),size=Number(u.searchParams.get('num'));
      if(!Number.isSafeInteger(page)||page<1||!Number.isSafeInteger(size)||size<1||size>10000||!ctx)return null;
      const filters={};for(const k of ['folder','folder_type','isdir','category','file_type','type','filter','search','keyword','ext','suffix'])filters[k]=u.searchParams.get(k);
      const allTypes=ctx.origin==='https://pan.baidu.com'&&ctx.pathname==='/disk/main'&&ctx.directory===dir&&ctx.category==='all'&&!ctx.search&&
        (filters.folder===null||filters.folder==='0')&&filters.folder_type===null&&filters.isdir===null&&
        (filters.category===null||filters.category==='all'||filters.category==='0')&&
        Object.entries(filters).filter(([k])=>!['folder','folder_type','isdir','category'].includes(k)).every(([,v])=>v===null);
      const {page:pageParameter,...stableContract}=contract;
      const signature=JSON.stringify({contract:stableContract,document_id:ctx.document_id});
      if(page===1){books.set(dir,{generation:++serial,signature,allTypes,size,pages:new Map(),pending:0,error:null,document_id:ctx.document_id});if(books.size>12)books.delete(books.keys().next().value);}
      const b=books.get(dir);if(!b)return null;if(b.signature!==signature){b.error='REQUEST_SEQUENCE_CHANGED';return null;}
      b.pending++;return {dir,page,size,contract,generation:b.generation,started:now,document_id:ctx.document_id};
    }catch{return null;}
  }
  function receive(req,value,http,ctx=context(),now=Date.now()) {
    const b=req&&books.get(req.dir);if(!b||b.generation!==req.generation)return;
    b.pending=Math.max(0,b.pending-1);
    try {
      if(!ctx||ctx.directory!==req.dir||ctx.document_id!==req.document_id){b.error='DIRECTORY_DOCUMENT_CHANGED';return;}
      if(http!==200||value?.errno!==0){b.error='LIST_ACCESS_OR_SERVICE_ERROR';b.http_status=http;b.errno=typeof value?.errno==='number'?value.errno:null;return;}
      if(!Array.isArray(value.list)||value.list.length>req.size){b.error='UNBOUNDED_LIST_RESPONSE';return;}
      const rows=value.list.map(row=>{
        const id=typeof row.fs_id==='string'?row.fs_id:Number.isSafeInteger(row.fs_id)?String(row.fs_id):null;
        if(!id||typeof row.server_filename!=='string'||!row.server_filename||row.server_filename.includes('/')||row.server_filename.includes(String.fromCharCode(92))||
          row.path!==req.dir+'/'+row.server_filename||![0,1].includes(row.isdir)||!Number.isSafeInteger(row.size)||row.size<0)throw Error('EXACT_CHILD_METADATA_REQUIRED');
        return {target_id:id,name:row.server_filename,is_dir:row.isdir===1,size:row.size};
      });
      const more=value.has_more===false||value.has_more===0?false:value.has_more===true||value.has_more===1?true:null;
      b.pages.set(req.page,{page:req.page,count:rows.length,http_status:http,errno:0,has_more:more,request_started_at:iso(req.started),response_observed_at:iso(now),rows});
    }catch{b.error='INVALID_LIST_METADATA';}
  }
  function status(dir,now=Date.now()) {
    const b=books.get(dir);if(!b)return {available:false,complete:false};
    const pages=[...b.pages.values()].sort((a,b)=>a.page-b.page),meta=pages.map(({rows,...p})=>p);
    const base={available:true,generation:b.generation,complete:false,pending:b.pending,error:b.error,pages:meta,all_types:b.allTypes,document_id:b.document_id};
    if(b.error||!b.allTypes||!pages.length||b.pending)return base;
    if(pages.some(p=>p.count<b.size&&p.has_more===true))return {...base,error:'CONTRADICTORY_TERMINAL_PAGE'};
    const end=pages.findIndex(p=>p.count<b.size||p.has_more===false);if(end<0)return base;
    const used=pages.slice(0,end+1);
    if(used.some((p,i)=>p.page!==i+1||(i<end&&p.count!==b.size)))return {...base,error:'NONCONTIGUOUS_PAGES'};
    if(pages.length!==used.length)return {...base,error:'EXTRA_PAGES_AFTER_TERMINAL'};
    if(used.some(p=>Date.parse(p.request_started_at)>Date.parse(p.response_observed_at)||Date.parse(p.response_observed_at)>now))return {...base,error:'TIMESTAMP_ORDER'};
    const rows=used.flatMap(p=>p.rows);if(new Set(rows.map(r=>r.target_id)).size!==rows.length)return {...base,error:'DUPLICATE_TARGET_IDS'};
    const oldest=Math.min(...used.map(p=>Date.parse(p.request_started_at)));
    if(!Number.isFinite(oldest)||now-oldest<0||now-oldest>30000)return {...base,error:'STALE_PAGES'};
    const last=used.at(-1),terminal=last.count<b.size?'short_page':'explicit_no_more';
    return {...base,complete:true,observed_at:iso(oldest),total_children:rows.length,children:rows,
      coverage:{kind:'normal_ui_list_pagination',page_size:b.size,page_count:used.length,returned_count:rows.length,terminal,all_types:true,directory:dir,document_id:b.document_id,pages:meta}};
  }
  function install() {
    if(installed)return {installed:true,reused:true};
    if(location.origin!=='https://pan.baidu.com'||location.pathname!=='/disk/main')throw Error('PERSONAL_DISK_REQUIRED');
    installed=true;const slots=new WeakMap(),p=XMLHttpRequest.prototype,o=p.open,s=p.send;
    function delivered(req,url){try{const u=new URL(url);return !u.username&&!u.password&&u.origin==='https://pan.baidu.com'&&u.pathname==='/api/list'&&JSON.stringify(parameters(u))===JSON.stringify(req.contract);}catch{return false;}}
    function mismatch(req){const b=req&&books.get(req.dir);if(b&&b.generation===req.generation){b.pending=Math.max(0,b.pending-1);b.error='LIST_RESPONSE_URL_CHANGED';}}
    p.open=function(method,url,...rest){slots.delete(this);const req=begin(method,url);if(req)slots.set(this,req);return Reflect.apply(o,this,[method,url,...rest]);};
    p.send=function(...args){const req=slots.get(this);slots.delete(this);let cleanup=()=>{};
      if(req){let done=false;
        const finish=ok=>{if(done)return;done=true;cleanup();if(!ok){receive(req,null,0);return;}if(!delivered(req,this.responseURL)){mismatch(req);return;}try{receive(req,this.responseType==='json'?this.response:JSON.parse(this.responseText),this.status);}catch{receive(req,null,this.status);}};
        const load=()=>finish(true),error=()=>finish(false);
        cleanup=()=>{this.removeEventListener('load',load);this.removeEventListener('error',error);this.removeEventListener('abort',error);};
        this.addEventListener('load',load,{once:true});this.addEventListener('error',error,{once:true});this.addEventListener('abort',error,{once:true});
      }
      try{return Reflect.apply(s,this,args);}catch(error){cleanup();if(req)receive(req,null,0);throw error;}
    };
    const fetch=window.fetch;
    if(typeof fetch==='function')window.fetch=function(input,init){const req=begin(init?.method||(typeof input==='object'?input.method:'GET'),input);let answer;try{answer=Reflect.apply(fetch,this,arguments);}catch(error){if(req)receive(req,null,0);throw error;}if(req)answer.then(r=>{if(!delivered(req,r.url)){mismatch(req);return;}return r.clone().json().then(v=>receive(req,v,r.status)).catch(()=>receive(req,null,r.status));}).catch(()=>receive(req,null,0));return answer;};
    return {installed:true,observes_only_page_issued_reads:true};
  }
  return Object.freeze({version,approvedRoot,begin,receive,status,install,context});
}

export function scrollNormalTargetList() {
  const rows=[...document.querySelectorAll('tr[data-id]')].filter(e=>e.getBoundingClientRect().height>0);
  const last=rows.at(-1);if(!last)return {moved:false,reason:'ROWS_NOT_RENDERED'};
  for(let node=last.parentElement;node;node=node.parentElement){const style=getComputedStyle(node),h=node.scrollHeight,c=node.clientHeight,t=node.scrollTop;
    if(/auto|scroll/.test(style.overflowY)&&Number.isFinite(h)&&Number.isFinite(c)&&Number.isFinite(t)&&c>0&&h>c&&t+1<h-c){node.scrollTop=h;return {moved:true};}}
  return {moved:false,reason:'NO_NEW_SCROLL_POSITION'};
}

function expectedDirectory(path) {
  const root='/apps/教育分析学习/wangzjk.com';
  if(path===root)return true;
  if(typeof path!=='string'||!path.startsWith(root+'/'))return false;
  const name=path.slice(root.length+1);
  return /^[0-9]{2}_/.test(name)&&!name.includes('/')&&!name.includes('%')&&!name.includes(String.fromCharCode(92));
}
export function createTargetOccupancyInspector(tools,{sessionId,panTab,accountTab,timeoutMs=10000,now=Date.now,currentAccount=null}={}) {
  if(!sessionId||!panTab||!accountTab||panTab===accountTab)throw Error('ORIGINAL_PINNED_TABS_REQUIRED');
  let cached=null;const measurements={full_reads:0,reused_before_click:0};
  const evaluate=async script=>{const r=await tools.dsh_browser_execute({script});if(!r.ok||r.value===undefined)throw Error('TARGET_UI_OBSERVATION_FAILED');return JSON.parse(r.value);};
  async function accountProof(expected=null){
    if(currentAccount!==null){
      const proof=await proveCurrentAccountTab(tools,currentAccount,{now,expected});
      return {document_id:proof.documentId,displaySha:proof.displaySha};
    }
    const observe=wait=>'(async()=>{const end=Date.now()+'+wait+';do{const visible=[...document.querySelectorAll(".wp-s-header-user__body-username")].filter(e=>{if(e.getBoundingClientRect().width<=0||e.getBoundingClientRect().height<=0)return false;for(let p=e;p;p=p.parentElement){const s=getComputedStyle(p);if(s.display==="none"||s.visibility==="hidden"||s.visibility==="collapse"||Number(s.opacity)===0)return false}return true});const p={personal:location.origin==="https://pan.baidu.com"&&location.pathname==="/disk/main",matches:visible.some(e=>e.textContent.trim()==="转身丶以离去6"),visible_count:visible.length,document_id:String(performance.timeOrigin)};if(!p.personal||p.matches||visible.length||Date.now()>=end)return JSON.stringify(p);await new Promise(r=>setTimeout(r,80));}while(true)})()';
    let p=await evaluate(observe(0));
    if(p.personal&&!p.matches&&p.visible_count===0){await evaluate('(async()=>{const end=Date.now()+4000;while(Date.now()<end){const e=document.querySelector(".nd-user-info .wp-s-header-user.u-popover__reference"),id=e?.getAttribute("aria-describedby");if(e&&id&&document.getElementById(id)&&e.getBoundingClientRect().width>0){e.dispatchEvent(new MouseEvent("mouseenter",{bubbles:false,view:window}));e.dispatchEvent(new MouseEvent("mouseover",{bubbles:true,view:window}));return JSON.stringify({reveal_visible_account_control:true})}await new Promise(r=>setTimeout(r,80))}return JSON.stringify({reveal_visible_account_control:false})})()');p=await evaluate(observe(4000));}
    if(!p.personal||!p.matches)throw Error(p.visible_count?'TARGET_ACCOUNT_MISMATCH':'TARGET_ACCOUNT_NOT_PROVEN');return p;
  }
  const inspect=async ({destination,stage,article_id,source})=>{
    const key=typeof article_id==='string'&&typeof source?.share_url==='string'&&Array.isArray(source.roots)?JSON.stringify([article_id,destination,source.share_url,source.observed_at,source.roots.map(r=>[r.source_id,r.name,r.is_dir,r.size])]):null;
    const reuse=stage==='before_click'&&key&&cached?.key===key&&now()-Date.parse(cached.inventory.observed_at)>=0&&now()-Date.parse(cached.inventory.observed_at)<=8000?cached:null;
    cached=null;let reusedReturn=null;
    if(currentAccount===null&&!expectedDirectory(destination))throw Error('EXACT_ARCHIVE_CATEGORY_REQUIRED');
    if(currentAccount!==null&&!currentAccountMatches(currentAccount,{browserSession:sessionId,accountTab,target:destination}))
      throw Error('APPROVED_CURRENT_ACCOUNT_TARGET_REQUIRED');
    const session=await tools.dsh_browser_session({});if(session.session!==sessionId||!session.tabs.some(x=>x.id===panTab)||!session.tabs.some(x=>x.id===accountTab))throw Error('ORIGINAL_TARGET_SESSION_REQUIRED');
    try {
      const switched=await tools.dsh_browser_switch_tab({tabId:accountTab});if(switched.switched!==true)throw Error('TARGET_ACCOUNT_TAB_SWITCH_NOT_PROVEN');
      const currentOwner=await accountProof();
      if(reuse){
        const live=await evaluate('(()=>{const c=window.wzTargetInventory?.context(),s=window.wzTargetInventory?.status('+JSON.stringify(destination)+');return JSON.stringify({cached_inventory_probe:true,context:c,status:s?{generation:s.generation,complete:s.complete,pending:s.pending,error:s.error}:null})})()');
        if(now()-Date.parse(reuse.inventory.observed_at)>=0&&now()-Date.parse(reuse.inventory.observed_at)<=8000&&currentOwner.document_id===reuse.document_id&&live.context?.document_id===reuse.document_id&&live.context.directory===destination&&live.context.category==='all'&&!live.context.search&&live.status?.generation===reuse.generation&&live.status.complete===true&&live.status.pending===0&&!live.status.error){reusedReturn={...JSON.parse(JSON.stringify(reuse.inventory)),freshness_limit_ms:10000};return reusedReturn;}
      }
      const challenge=await tools.dsh_browser_challenge({});if(challenge.blocked)throw Error('TARGET_ACCOUNT_VERIFICATION_REQUIRED');
      await evaluate('(()=>{location.hash="/index?category=all";return JSON.stringify({ordinary_personal_root_route:true})})()');
      await tools.dsh_browser_refresh({});
      const selector=currentAccount?'input[placeholder="搜索我的文件"]':'.nd-user-info';
      const ready=await tools.dsh_browser_wait({url:'https://pan.baidu.com/disk/main',selector,timeoutMs:15000});if(!ready.ready)throw Error('TARGET_PERSONAL_PAGE_NOT_READY');
      const before=await accountProof();
      if(currentAccount&&currentOwner.displaySha&&before.displaySha&&currentOwner.displaySha!==before.displaySha)
        throw Error('CURRENT_OFFICIAL_ACCOUNT_CHANGED');
      await tools.dsh_browser_hover({target:{by:'css',value:'.wp-s-aside-nav__quota-body-text'},settleMs:150});
      const approvedRoot=JSON.stringify(currentAccount?.target??null);
      await evaluate('(()=>{const approvedRoot='+approvedRoot+';if(!window.wzTargetInventory){Object.defineProperty(window,"wzTargetInventory",{value:('+createTargetListObserver.toString()+')(approvedRoot),writable:false,configurable:false});window.wzTargetInventory.install();}if(window.wzTargetInventory.version!=="20261117.3"||(window.wzTargetInventory.approvedRoot??null)!==approvedRoot)throw Error("FRESH_TARGET_DOCUMENT_REQUIRED");return JSON.stringify({installed:true})})()');
      // Ordinary SPA address routing only: the real page issues its own GET.
      const current=await evaluate('JSON.stringify(window.wzTargetInventory.context())');
      const previous=await evaluate('JSON.stringify(window.wzTargetInventory.status('+JSON.stringify(destination)+'))');
      const generation=previous.generation||0;
      if(current.directory===destination){
        await tools.dsh_browser_click({target:{by:'text',value:'修改时间'}});
      }else await evaluate('(()=>{location.hash="/index?category=all&path="+encodeURIComponent('+JSON.stringify(destination)+');return JSON.stringify({routed:true})})()');
      const status=await evaluate('(async()=>{const dir='+JSON.stringify(destination)+',until=Date.now()+'+Math.min(20000,Math.max(1000,timeoutMs))+';let lastScroll=0;while(Date.now()<until){const s=window.wzTargetInventory.status(dir);if(s.error&&s.generation>'+generation+')return JSON.stringify(s);if(s.complete&&s.generation>'+generation+')return JSON.stringify(s);if(s.available&&s.generation>'+generation+'&&s.pages?.length&&!s.pending&&Date.now()-lastScroll>300){('+scrollNormalTargetList.toString()+')();lastScroll=Date.now();}await new Promise(r=>setTimeout(r,100));}return JSON.stringify(window.wzTargetInventory.status(dir));})()');
      if(!status.complete||!Number.isSafeInteger(status.generation)||status.generation<=generation||status.error||status.pending!==0)throw Error('TARGET_LIST_INCOMPLETE_'+(status.error||'NO_TERMINAL_PAGE'));
      const after=await accountProof({documentId:before.document_id,displaySha:before.displaySha});if(before.document_id!==after.document_id||after.document_id!==status.document_id)throw Error('TARGET_DOCUMENT_CHANGED');
      const latest=await evaluate('(()=>{const s=window.wzTargetInventory.status('+JSON.stringify(destination)+');return JSON.stringify({generation:s.generation,complete:s.complete,pending:s.pending,error:s.error})})()');
      if(latest.generation!==status.generation||!latest.complete||latest.pending!==0||latest.error)throw Error('TARGET_GENERATION_CHANGED');
      const context=await evaluate('JSON.stringify(window.wzTargetInventory.context())');if(context.directory!==destination||context.category!=='all'||context.search)throw Error('TARGET_DIRECTORY_CHANGED');
      const inventory={schema:'wangzjk-target-occupancy.v1',complete:true,includes_files:true,evidence_class:'normal_ui_read_response',page_url:'https://pan.baidu.com/disk/main',account_ref:'pan-current-authorized-account',destination,observed_at:status.observed_at,total_children:status.total_children,children:status.children,coverage:status.coverage};
      measurements.full_reads++;if(stage==='before_claim'&&key)cached={key,inventory:JSON.parse(JSON.stringify(inventory)),document_id:status.document_id,generation:status.generation};
      return inventory;
    }finally{const restored=await tools.dsh_browser_switch_tab({tabId:panTab});if(restored.switched!==true){cached=null;throw Error('ORIGINAL_PAN_RESTORE_NOT_PROVEN');}if(reusedReturn){const age=now()-Date.parse(reusedReturn.observed_at);if(age<0||age>10000)throw Error('REUSED_TARGET_SNAPSHOT_EXPIRED_ON_RETURN');measurements.reused_before_click++;}}
  };
  inspect.metrics=()=>({...measurements});return inspect;
}
