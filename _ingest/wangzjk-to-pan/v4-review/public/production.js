'use strict';
const progressLabels={
 analysis:{queued:'待分析',in_progress:'分析中',awaiting_acceptance:'待验收',archive_pending:'待归档',awaiting_originals:'待原件',same_source_reuse:'同源复用',archive_only:'留档',completed:'已分析',completed_received_scope:'已分析实收资料',awaiting_re_review:'待复验'},
 acceptance:{historical_same_edition:'已验收',scope_accepted:'实收资料已验收',same_source_reuse:'同源复用'},
 cleanup:{candidate_present:'指定副本待清理',candidate_identity_unverified:'待核对副本',candidate_missing_unverified:'副本待核实',cleanup_pending_reconciliation:'清理结果待核实',removed:'指定副本已清理'},
 reopened:{verified:'已确认可读',awaiting_reopen:'待检查'},
 receipt:{'已验收':'已验收','已验收（配套待补）':'配套待补','已分析（核心待补）':'核心待补','同源复用':'同源复用','待补原件':'待原件','待处理':'待处理','留档':'留档','处理中':'分析中'}
};
function factTable(entries){
 const dl=el('dl',null,'fact-list');
 for(const [name,value] of entries){
  if(value==null||value===''||(typeof value==='number'&&!Number.isFinite(value)))continue;
  const row=el('div',null,'fact-row');
  row.append(el('dt',name),el('dd',typeof value==='number'?fmt(value):value));
  dl.append(row);
 }
 return dl;
}
function progressSection(title){
 const section=el('section',null,'progress-section');
 section.append(el('h3',title));
 return section;
}
const collectionClock=new Intl.DateTimeFormat('zh-CN',{
 year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
});
function collectionStatus(discovery){
 const section=progressSection('资料采集');
 const run=discovery.public_checkpoint;
 if(run){
  const timestamp=Date.parse(run.observed_at);
  const time=Number.isFinite(timestamp)?collectionClock.format(timestamp):'';
  const failed=Boolean(run.stop_reason);
  const facts=factTable([
   [failed?'最近尝试':'最近采集',time],
   ['公开目录已核对',run.collector==='codex'&&Number.isInteger(run.history_observed)&&Number.isInteger(run.publisher_total)?fmt(run.history_observed)+' / '+fmt(run.publisher_total)+' 项':null],
   ['本次新增',run.new_this_run>0?run.new_this_run:null],
   ['本次补采图文',run.collector==='codex'&&run.details_added>0?run.details_added:null],
   ['待补图文',!failed&&run.pending_detail_count>0?run.pending_detail_count:null]
  ]);
  if(facts.children.length)section.append(facts);
  if(failed){
   const state=run.stop_reason==='official_publisher_gate'?'来源访问受限。':'本次采集未完成。';
   section.append(el('p',state,'status-note'));
  }
 }
 if(discovery.public_checkpoint_pending_sync||!run)section.append(el('p','采集记录待核实。','status-note'));
 return section;
}
function textbook(p,label='在 Obsidian 打开教材'){
 if(p?.display_only||typeof p?.obsidian_href!=='string'||!p.obsidian_href.startsWith('obsidian://open?path=')
   ||p.course_completion?.textbook==='companions_unavailable')return null;
 return textbookLaunch(label,{href:p.obsidian_href});
}
const webBookId=/^[a-f0-9]{64}$/;
function bookLink(id,label='在网页阅读'){
 if(!webBookId.test(id||''))return null;
 const link=el('a',label,'detail-link');
 link.href='/?panel=textbooks&book='+id;
 return link;
}
function textbookLaunch(label, request){
 const action=el('span',null,'reader-launch');
 const open=button(label,'quiet-button');
 const status=el('span',null,'status-note');
 status.setAttribute('role','status');
 const locationHint=request.request_id?'也可从「查看文件位置」打开教材目录。':'';
 open.addEventListener('click',async()=>{
  open.disabled=true;
  status.textContent='正在打开 Obsidian…';
  try{
   const result=await api('/api/textbook/open',request);
   status.textContent=result.state==='window_seen'?'Obsidian 已显示教材标题。'
    :'已向 Obsidian 发送打开请求。请查看 Obsidian 窗口。'+locationHint;
  }catch(error){
   status.textContent=(error.userMessage||'未能打开 Obsidian，请刷新后重试。')+locationHint;
  }finally{open.disabled=false;}
 });
 action.append(open,status);
 return action;
}
const completionLabels = {
 originals: ['原始资料', {core_missing:'核心待补',support_missing:'配套待补',awaiting_originals:'待原件'}],
 received_analysis: ['实收内容', {accepted_for_edition:'本版实收内容已核完',queued:'待分析',in_progress:'分析中',awaiting_acceptance:'待验收',received_coverage_missing:'已收资料有遗漏',received_unreadable:'有已收资料无法读取',received_unresolved:'实收内容待核对',received_reported_missing:'请核对已收到的资料'}],
 textbook: ['教材', {legacy_entry_pending:'旧版入口待复核',companions_unavailable:'配套资料无法打开'}],
 cleanup: ['本地原件', {one_copy_needs_authorization_check:'一个副本待确认清理',one_copy_removed:'一个副本已清理'}]
};
function courseCompletionRows(record, displayedState){
 const facts = record?.course_completion || {};
 const represented = new Set(displayedState ? [displayedState] : []);
 return Object.entries(completionLabels).flatMap(([key,[name,labels]]) => {
  const label = labels[facts[key]];
  if(!label||represented.has(label))return [];
  represented.add(label);
  return [[name,label]];
 });
}
function projectStatus(p){
 const active=['in_progress','awaiting_acceptance','archive_pending','awaiting_re_review'].includes(p.analysis_state)?progressLabels.analysis[p.analysis_state]:'';
 return active||progressLabels.receipt[p.receipt_status]||progressLabels.analysis[p.analysis_state]||
  (p.course_completion?.textbook==='historical_readable'?'历史教材':'');
}
function projectState(p,showTitle=true,displayedState){
 const section=el('div',null,'project-facts');
 if(showTitle&&p.title)section.append(el('h4',p.title,'project-title'));
 const category=p.category_label||(typeof p.category==='string'?p.category.replace(/^\d+_/,''):'');
 const scope=['核心待补','配套待补'].includes(p.analysis_scope)?p.analysis_scope:'';
 const completion=courseCompletionRows(p,displayedState);
 const analysisDay=shortDate(p.analysis_date?.date||p.analysis_date);
 const productionDay=shortDate(p.production_date?.date||p.production_date);
 const productionQualifier={estimated:'（约，已知最早）',known_earliest:'（已知最早）'}[p.production_date?.certainty]||'';
 const seen=new Set([displayedState,...completion.map(([,value])=>value)]);
 const status=projectStatus(p);
 const acceptance=progressLabels.acceptance[p.acceptance_state];
 const facts=factTable([
  ['分类',category],['状态',seen.has(status)?null:status],...completion,
  ['实收范围',seen.has(scope)||status===scope?null:scope],
  ['验收',seen.has(acceptance)||status===acceptance?null:acceptance],
  ['本地资料',p.download_complete===false?'尚未收齐':null],
  ['待补资料',p.scope_gaps>0?fmt(p.scope_gaps)+' 项':''],
  ...(!p.course_completion?.cleanup?[
   ['本地清理',progressLabels.cleanup[p.local_cleanup_state]],['清理后阅读',progressLabels.reopened[p.local_cleanup_reader_state]]
  ]:[]),
  ['分析日期',analysisDay],['制作日期',productionDay&&productionDay!==analysisDay?productionDay+productionQualifier:''],
  ['历史验收日期',shortDate(p.historical_readback_date)]
 ]);
 if(facts.children.length)section.append(facts);
 const actions=el('div',null,'project-actions');
 const browser=!p.display_only&&bookLink(p.web_book_id);
 if(browser)actions.append(browser);
 const link=textbook(p);if(link)actions.append(link);
 const priority=!p.display_only&&typeof analysisLocalAction==='function'?analysisLocalAction(p):null;
 if(priority)actions.append(priority);
 if(actions.children.length)section.append(actions);
 if(p.analysis_state==='awaiting_originals'){
  section.append(el('p','如取得同版原件，可补充到此项目。','status-note'));
  for(const event of [batchEvent('领取',p.claimed_at),batchEvent('待原件登记',p.phase_updated_at)])if(event)section.append(event);
  const open=p.resource_open;
  if(!p.display_only&&typeof open?.request_id==='string'&&Number.isSafeInteger(open.item_rank)){
   section.append(locationAction('打开资源说明','资源说明暂时不可用，请刷新后再试。',open,open,'resource'));
  }
 }
 return section;
}
function currentProject(summary){
 const section=progressSection('当前项目');
 const project=summary.current_production;
 if(project?.analysis_state==='awaiting_acceptance'&&project.review_stage==='archive_pending'){
  section.append(projectState({...project,analysis_state:'archive_pending',acceptance_state:null,display_only:true,
   course_completion:{...project.course_completion,received_analysis:null}}));
 }else if(project)section.append(projectState(project));
 else section.append(el('p',summary.sync_state==='live'?'暂无已核实的在办项目。':'当前项目待核实。','status-note'));
 return section;
}
function localProjects(summary,projects){
 const section=progressSection('本地项目');
 const facts=factTable([['已登记项目',projects.count],['独立教材',summary?.counts?.own_textbook_entries]]);
 if(facts.children.length)section.append(facts);
 if(projects.count>0){
  const grouped=el('details',null,'local-projects'),list=el('div',null,'local-project-list');
  grouped.append(el('summary','浏览本地项目'),list);section.append(grouped);
  localPage(list,projects);
 }
 return section;
}
function cloudCleanupProgress(cleanup){
 const result=cleanup?.cloud_cleanup,workflow=result?.workflow;
 if(cleanup?.sync_state!=='live'||cleanup.cloud_basis_current===false||!result||!workflow||!Array.isArray(workflow.entries)||typeof workflow.state!=='string'
   ||!counted(result.evaluated_mothers)||!counted(result.local_candidate_count)||!counted(result.needs_identity_count)
   ||typeof result.account_readback?.path!=='string'||!webBookId.test(result.account_readback?.sha256||'')
   ||typeof workflow.candidate_evaluation_complete!=='boolean')return null;
 const states={not_calculated:'尚未计算',needs_identity:'身份待核',retain:'保留',awaiting_dsh:'待网盘核对',
  awaiting_dsh_scope:'待核对网盘范围',awaiting_fresh_scope:'待更新网盘核对',awaiting_authorization:'待授权',executable:'可执行',
  result_unknown:'结果待核',needs_reconcile:'结果待核',dispatch_rejected:'执行受限',recycled:'已回收',
  no_qualified_objects:'当前无合格对象'};
 const explanations={
  needs_identity:'需要核对当前账号、项目及资料版本。',retain:'当前资料继续保留。',
  awaiting_dsh:'等待网盘助手核对当前账号与具体对象。',
  awaiting_dsh_scope:'等待核对当前母目录范围与保全依据。',
  awaiting_fresh_scope:'上次范围核对已过期，等待当前账号的新读回后接续。',
  awaiting_authorization:'确切对象已核对，等待适用于本次清理的授权。',
  executable:'已核对本次范围与有效授权，等待执行结果。',
  result_unknown:'先核对原操作和网盘结果，再决定后续处理。',
  needs_reconcile:'先核对原操作和网盘结果，再决定后续处理。',
  dispatch_rejected:'当前任务未获接收，需核对执行限制。',recycled:'已核实同一对象的回收结果。'
 };
 const view=el('section',null,'cloud-cleanup-progress');view.append(el('h4','云端清理进度'));
 const state=el('p',states[workflow.state]||'待核实','status-note');state.setAttribute('role','status');view.append(state);
 const count=value=>counted(value)?fmt(value):'待核实';
 const deletable=cleanup.sync_state==='live'&&workflow.candidate_evaluation_complete===true?workflow.new_delete_candidates:null;
 view.append(factTable([['本次检查对象',count(result.evaluated_mothers)],['本地可移交',count(result.local_candidate_count)],
  ['身份待核',count(result.needs_identity_count)],['当前可清理项目',count(deletable)],
  ['已具备执行条件',count(workflow.executable_count)],['本轮已回收项目',count(workflow.recycled_count)]]));
 for(const entry of workflow.entries){
  if(!entry||typeof entry!=='object')continue;
  const title=typeof entry.title==='string'&&entry.title.trim()&&entry.title.trim()!==String(entry.cloud_root_id||'')&&!/[a-f0-9]{32,}/i.test(entry.title)
   ?entry.title.trim().slice(0,500):'网盘项目';
  const item=el('details',null,'local-project');item.append(el('summary',title+' · '+(states[entry.state]||'待核实')));
  const explanation=explanations[entry.state];if(explanation)item.append(el('p',explanation,'status-note'));
  view.append(item);
 }
 return view;
}
function preservationStatus(preservation,cleanup){
 const known=value=>counted(value)?fmt(value):'待核实';
 const bytes=value=>counted(value)?showSize(value):'待核实';
 const groups=cleanup?.object_groups;
 const objectStates={
  retain:'保留',needs_identity:'用途待确认',needs_evidence:'需先核对',needs_authorization:'需确认范围',
  candidate:'可核对清理条件',recycled:'已回收',staged:'已暂存',reconcile:'结果待核对'
 };
 function drawObjects(section,items){
  for(const item of items){
   const detail=el('details',null,'local-project');
   detail.append(el('summary',item.title+' · '+objectStates[item.state]));
   if(typeof item.reason==='string')detail.append(el('p',item.reason,'status-note'));
   const facts=factTable([
    ['对象位置',item.object],['登记大小',bytes(item.logical_bytes)],
    ['已核实占用',bytes(item.allocated_bytes)],
    ['恢复',item.restore_available===true?'已记录恢复方式':item.restore_available===false?'当前无法恢复':null]
   ]);
   if(facts.children.length)detail.append(facts);
   if(Array.isArray(item.retained)&&item.retained.length){
    const kept=el('ul',null,'round-gaps');
    const places=new Set();
    for(const location of item.retained)if(typeof location==='string'){
     const path=location.replaceAll('\\','/');
     const internal=path.split('/').some(part=>part==='.runtime'||part==='.course-dispatch');
     places.add(internal?(path.endsWith('/原始资料')?'原片与配套资料保留库':'资料保留库'):location);
    }
    for(const place of places)kept.append(el('li',place));
    if(kept.children.length)detail.append(el('p','保留的位置','status-note'),kept);
   }
   section.append(detail);
  }
 }
 function appendObjects(section,key){
  if(!Array.isArray(groups?.[key]))return false;
  const items=groups[key].filter(item=>typeof item?.title==='string'&&Object.hasOwn(objectStates,item.state));
  drawObjects(section,items.filter(item=>item.state!=='retain'));
  const retained=items.filter(item=>item.state==='retain');
  if(retained.length){
   const closed=el('details',null,'local-project');
   closed.append(el('summary','已保留 '+fmt(retained.length)+' 项'));
   closed.addEventListener('toggle',()=>{
    if(closed.open&&closed.children.length===1)drawObjects(closed,retained);
   });
   section.append(closed);
  }
  return items.length>0;
 }
 const usage=progressSection('本地保存空间');
 const volume=cleanup?.local_volume;
 const maintenance=cleanup?.maintenance;
 const delta=maintenance&&counted(volume?.free_bytes)?volume.free_bytes-maintenance.baseline_free_bytes:cleanup?.actual_local_release_bytes;
 const deltaLabel=Number.isSafeInteger(delta)?(delta<0?'减少 '+bytes(-delta):delta?'增加 '+bytes(delta):bytes(0)):'待核实';
 const deltaTime=batchEvent('实测时间',volume?.observed_at||maintenance?.observed_at||cleanup?.actual_local_release_observed_at);
 usage.append(factTable([['保存位置',volume?.root],['已用',bytes(volume?.used_bytes)],['可用',bytes(volume?.free_bytes)],
  ['本轮磁盘净变化',deltaLabel]]));
 if(deltaTime)usage.append(deltaTime);
 if(maintenance){
  for(const operation of maintenance.operations||[])usage.append(factTable([
   [operation.title,fmt(operation.files)+' 件 · 实测变化 '+showSize(operation.observed_volume_delta_bytes)]
  ]));
  if(counted(volume?.free_bytes)&&counted(volume?.total_bytes)&&volume.free_bytes<volume.total_bytes/10)
   usage.append(el('p','可用空间低于 10%。安排下载或大型取材前，请先核对本项峰值预算。','status-note'));
 }
 const originals=progressSection('本地课程原件');
 const reopenedIds=new Set((maintenance?.completed_retirement_readers||[]).map(item=>item.project_id));
 if(cleanup?.objects_available&&groups)for(const item of [...(groups.local_originals||[]),...(groups.redundant_copies||[])])
  if(item.state==='recycled'&&item.project_id)reopenedIds.add(item.project_id);
 const reopened=reopenedIds.size?reopenedIds.size:cleanup?.objects_available?0:
  cleanup?.sync_state==='live'?preservation?.verified_post_cleanup_reopens:undefined;
 originals.append(factTable([['清理后已确认可读',known(reopened)]]));
 appendObjects(originals,'local_originals');
 const copies=progressSection('冗余副本');
 copies.append(factTable([
  ['待核对的副本',known(preservation?.cleanup_states?.candidate_present)],
  ['已清理的副本',known(preservation?.cleanup_states?.removed)]
 ]));
 appendObjects(copies,'redundant_copies');
 const cloud=progressSection('百度网盘');
 const workflowView=cloudCleanupProgress(cleanup);
 const currentCloud=cleanup?.cloud_basis_current===false?null:maintenance?.current_cloud;
 if(currentCloud){
  cloud.append(factTable([
   ['本次核对目录',currentCloud.target],
   ['官网已用 / 总容量',currentCloud.capacity?.raw_display],
   ['直属项目',counted(currentCloud.direct_child_count)?fmt(currentCloud.direct_child_count):null],
   ['课程资料',!workflowView&&currentCloud.cloud_submissions===0?'本轮未清理':null]
  ]));
  if(maintenance.cloud_empty_test?.completed)cloud.append(factTable([
   ['专门空目录验证','删除、恢复和再次回收均已确认'],['测试目录现状','已移入回收站']
  ]));
 }
 if(!currentCloud&&maintenance?.cloud_empty_test?.completed)cloud.append(factTable([
  ['专门空目录历史验证','已有删除、恢复及再次回收记录']
 ]));
 if(workflowView)cloud.append(workflowView);
 cloud.append(factTable([
  ...(!workflowView?[
   ['新增可清理候选',cleanup?.cloud_basis_current===false?'待核实':cleanup?.cloud_candidate_state==='not_calculated'?'尚未计算':known(cleanup?.sync_state==='live'&&cleanup.candidate_evaluation_complete===true?cleanup.new_delete_candidates:null)],
   ['本轮课程资料回收',currentCloud?.cloud_submissions===0?'未执行':bytes(cleanup?.actual_cloud_recycle_bytes)]
  ]:[]),
  ['历史账号回收记录',known(cleanup?.historic_exact_recycled)]
 ]));
 if(!workflowView&&cleanup?.cloud_basis_current!==false)appendObjects(cloud,'cloud_roots');
 const settings=el('a','保存位置','detail-link');
 settings.href='/control#control-paths';
 const hasCopies=Boolean(groups?.redundant_copies?.length||preservation?.cleanup_states?.candidate_present>0
  ||preservation?.cleanup_states?.removed>0);
 return [usage,originals,...(hasCopies?[copies]:[]),cloud,settings];
}
let productionReader;
function readProductionPanel(title){
 productionReader?.abort();
 const reader=new AbortController();
 productionReader=reader;
 $('workspace-title').textContent=title;
 $('workspace-body').replaceChildren(el('p','加载中…','status-note'));
 $('workspace-view').hidden=false;
 return reader;
}
function canRenderProduction(reader){
 return !reader.signal.aborted&&productionReader===reader&&!$('workspace-view').hidden;
}
const progressRefreshMs=3500;
function visibleProgressPoll(signal,isActive,refresh){
 let timer;
 const cancel=()=>clearTimeout(timer);
 function schedule(delay=progressRefreshMs){
  cancel();
  if(!signal.aborted&&!document.hidden&&isActive())timer=setTimeout(()=>{
   if(!signal.aborted&&!document.hidden&&isActive())return refresh();
  },delay);
 }
 signal.addEventListener('abort',cancel,{once:true});
 document.addEventListener('visibilitychange',()=>schedule(0),{signal});
 return {cancel,schedule};
}
function watchProductionVersion(reader,refresh){
 if(typeof fetch!=='function')return {ready:Promise.resolve(),start(){}};
 let timer,request,version,reading=false,started=false,stopped=false,failures=0;
 const cancel=()=>clearTimeout(timer);
 function schedule(delay=1500*Math.pow(2,Math.min(failures,4))){
  cancel();
  if(started&&!stopped&&!reader.signal.aborted&&!document.hidden)timer=setTimeout(read,delay);
 }
 async function read(){
  cancel();
  if(stopped||reading||reader.signal.aborted||document.hidden)return;
  reading=true;request=new AbortController();
  const timeout=setTimeout(()=>request?.abort(),1500);
  try{
   const response=await fetch('/api/production-version',{cache:'no-store',credentials:'omit',signal:request.signal});
   if(response.status===404||response.status===405){stopped=true;return;}
   if(!response.ok)throw new Error('Version unavailable');
   const data=await response.json();
   if(data?.state!=='observed'||!webBookId.test(data.version||'')||!Number.isFinite(Date.parse(data.observed_at)))throw new Error('Version unavailable');
   if(reader.signal.aborted||document.hidden)return;
   if(started&&data.version!==version){
    if(await refresh()===false)throw new Error('View unavailable');
   }
   version=data.version;failures=0;
  }catch{failures+=1;}
  finally{clearTimeout(timeout);request=null;reading=false;schedule();}
 }
 reader.signal.addEventListener('abort',()=>{stopped=true;cancel();request?.abort();},{once:true});
 document.addEventListener('visibilitychange',()=>{cancel();if(!document.hidden)schedule(0);},{signal:reader.signal});
 return {ready:read(),start(initialReady=true){started=true;if(initialReady===false)version=undefined;schedule();}};
}
function retryNotice(text,retry){
 const notice=el('div',null,'panel-notice');
 const content=el('p',text,'status-note notice');
 content.setAttribute('role','status');
 const action=button('重试','quiet-button');
 action.addEventListener('click',retry);
 notice.append(content,action);
 return notice;
}
function projectPageAvailable(page){
 return Array.isArray(page?.items)&&Number.isSafeInteger(page.count)&&page.count>=0
  &&['live','partial'].includes(page.sync_state);
}
function datedTextbookPage(page){
 return typeof page?.observed_at==='string'&&Number.isFinite(Date.parse(page.observed_at));
}
function textbookPageAvailable(page){
 return Array.isArray(page?.items)&&counted(page.count??page.visible_count)&&
  (['live','partial'].includes(page.sync_state)
   ||(page.sync_state==='pending_sync'&&page.display_only===true&&datedTextbookPage(page)));
}
function readonlyTextbookPage(page){
 return textbookPageAvailable(page)&&datedTextbookPage(page)
  ?{...page,sync_state:'pending_sync',display_only:true}:null;
}
function textbookReadNotice(page,retry){
 const time=collectionClock.format(Date.parse(page.observed_at));
 return retryNotice('暂时无法更新。以下是上次核对的教材记录（'+time+'），恢复后可打开教材。',retry);
}
const reviewStageStatus={
 not_run:'未执行',pending:'待处理',running:'进行中',done:'已完成',blocked:'受阻',
 failed:'未通过',review:'待核对',unknown:'待核实',not_applicable:'不适用'
};
const reviewStageMethod={executed:'本次执行',reused:'同版复用',read_only:'只读核对',unverified:'未验证'};
const reviewProgressClock=new Intl.DateTimeFormat('zh-CN',{
 timeZone:'Asia/Singapore',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'
});
let lastReadReviewRun;
function drawReviewProgress(area,run,stale){
 const expanded=new Set(Array.from(area.querySelectorAll('details[data-review-stage][open]'),node=>node.dataset.reviewStage));
 const state=el('p',null,'status-note');
 state.setAttribute('role','status');
 if(!run){
  state.textContent='本次进度待核实。';
  area.replaceChildren(state);
  return;
 }
 const updated=reviewProgressClock.format(Date.parse(run.updated_at));
 state.textContent=stale?'当前进度暂不可读，显示上次可靠记录，仅供查看。记录更新 '+updated:'记录更新 '+updated;
 const name=run.title&&run.title!=='本次开发与验收'?el('h4',run.title,'project-title'):null;
 const scope=run.scope?el('p',run.scope,'status-note'):null;
 const list=el('div',null,'local-projects');
 for(const stage of run.stages){
  const details=el('details',null,'local-project');
  details.dataset.reviewStage=stage.id;
  details.open=expanded.has(stage.id);
  const summary=el('summary');
  summary.append(el('span',stage.label,'local-project-title'),
   el('span',reviewStageStatus[stage.state],'local-project-state'));
  const observed=Date.parse(stage.observed_at);
  const facts=factTable([
   ['负责',stage.owner],['范围',stage.scope],['方式',reviewStageMethod[stage.method]],['结果',stage.result],
   ['下一步',stage.next],['核对时间',Number.isFinite(observed)?reviewProgressClock.format(observed):null]
  ]);
  details.append(summary,facts);
  list.append(details);
 }
 area.replaceChildren(...[name,state,scope,list].filter(Boolean));
}
function watchReviewProgress(area,reader,isOpen){
 let timer, rendered;
 reader.signal.addEventListener('abort',()=>clearTimeout(timer),{once:true});
 async function refresh(){
  if(!isOpen())return;
  let value;
  try{value=await api('/api/local-status?view=run',undefined,{signal:reader.signal});}catch{}
  if(!canRenderProduction(reader)||!isOpen())return;
  const seen=Date.parse(value?.updated_at);
  const live=value?.sync_state==='live'&&Array.isArray(value.stages)&&Number.isFinite(seen)
   &&(!lastReadReviewRun||seen>=Date.parse(lastReadReviewRun.updated_at));
  if(live)lastReadReviewRun=value;
  const version=JSON.stringify([Boolean(live),lastReadReviewRun]);
  if(rendered!==version){
   drawReviewProgress(area,lastReadReviewRun,!live);
   rendered=version;
  }
  timer=setTimeout(refresh,progressRefreshMs);
 }
 return refresh();
}
function maintenancePanel(reader){
 const section=el('details',null,'progress-section maintenance-details');
 const heading=el('summary','维护详情');
 const consoleLink=el('a','运行与历史记录','detail-link');
 consoleLink.href='/control';
 const results=el('div',null);
 let generation=0;
 section.append(heading,consoleLink,results);
 section.addEventListener('toggle',()=>{
  const token=++generation;
  if(section.open&&canRenderProduction(reader))void watchReviewProgress(results,reader,()=>section.open&&token===generation);
 });
 return section;
}
let lastProgressRead,lastGroupRead;
function groupInProgress(report){
 if(report?.group_id&&report.group_id===report.analysis_batch_id&&report.analysis_batch_state){
  return report.analysis_batch_state!=='finished';
 }
 return Boolean(report&&(report.processing_round_status?report.processing_round_status!=='finished':report.state!=='projects_delivered'));
}
async function localPanel(){
 const reader=readProductionPanel('进行中');
 const notice=el('div'),current=el('div'),batches=el('div'),directory=el('div');
 notice.append(el('p','加载中…','status-note'));
 $('workspace-body').replaceChildren(notice,current,batches,directory,maintenancePanel(reader));
 let reading=false,localReady,summaryKey,groupKey,finishedGroups;
 const poll=visibleProgressPoll(reader.signal,()=>{
  const active=lastProgressRead?.summary.current_production?.analysis_state;
  return !reading&&canRenderProduction(reader)&&(['queued','in_progress','awaiting_acceptance','awaiting_re_review'].includes(active)
   ||lastGroupRead?.groups.items.some(groupInProgress));
 },refresh);
 function drawCurrent(ready){
  if(!lastProgressRead)return;
  const {summary,observedAt}=lastProgressRead;
  const key=JSON.stringify([summary.sync_state,summary.current_production,ready?null:observedAt]);
  if(summaryKey===key)return;
  summaryKey=key;
  const section=ready?currentProject(summary):currentProject({...summary,current_production:summary.current_production&&{
   ...summary.current_production,display_only:true,resource_open:null
  }});
  if(!ready)section.append(el('p','上次核对时间 '+collectionClock.format(observedAt),'status-note'));
  current.replaceChildren(section);
 }
 function drawGroups(ready){
  if(!lastGroupRead)return;
  const {groups,observedAt}=lastGroupRead;
  const key=JSON.stringify([groups,ready?null:observedAt]);
  if(groupKey===key)return;
  groupKey=key;
  const section=progressSection('本地资料批次');
  if(!ready)section.append(el('p','上次核对时间 '+collectionClock.format(observedAt),'status-note'));
  const finished=el('details',null,'progress-section');
  finished.append(el('summary','已处理的批次'));
  for(const report of groups.items){
   if(acquisitionGroupId.test(report?.group_id||'')&&Array.isArray(report.items)){
    const group=renderAcquisitionGroup(ready?report:{...report,next_group_eligible:false});
    (groupInProgress(report)?section:finished).append(group);
   }
  }
  if(section.children.length===1&&ready&&groups.sync_state==='live')section.append(el('p','暂无已登记的在办批次。','status-note'));
  finished.open=Boolean(finishedGroups?.open);
  if(finished.children.length>1)section.append(finished);
  finishedGroups=finished;
  batches.replaceChildren(section);
 }
 async function readGroups(reload){
  const previous=lastGroupRead?.groups;
  if(reload||previous?.sync_state!=='live')return api('/api/acquisition-groups',undefined,{signal:reader.signal});
  const active=previous.items.filter(report=>acquisitionGroupId.test(report?.group_id||'')&&groupInProgress(report));
  const updates=new Map(await Promise.all(active.map(async ({group_id:id})=>{
   const report=await api('/api/confirm?group_id='+id,undefined,{signal:reader.signal});
   if(report?.group_id!==id||!Array.isArray(report.items))throw new Error('Unexpected acquisition group');
   return [id,report];
  })));
  return {...previous,items:previous.items.map(report=>updates.get(report?.group_id)||report)};
 }
 async function refresh(includeDirectory=false,reloadGroups=includeDirectory){
  if(reading||!canRenderProduction(reader))return false;
  poll.cancel();
  reading=true;
  const requests=[api('/api/local-status',undefined,{signal:reader.signal}),readGroups(reloadGroups)];
  if(includeDirectory)requests.push(api('/api/local-projects?page=1',undefined,{signal:reader.signal}));
  const reads=await Promise.allSettled(requests);
  reading=false;
  if(!canRenderProduction(reader))return;
  const [summary,groups,projects]=reads.map(reply=>reply.status==='fulfilled'?reply.value:null);
  const summaryReady=Boolean(summary&&['live','partial'].includes(summary.sync_state));
  const groupsReady=Array.isArray(groups?.items)&&['live','partial'].includes(groups.sync_state);
  if(summaryReady)lastProgressRead={summary,observedAt:Date.now()};
  if(groupsReady)lastGroupRead={groups,observedAt:Date.now()};
  drawCurrent(summaryReady);
  drawGroups(groupsReady);
  if(includeDirectory){
   localReady=projectPageAvailable(projects)?projects.sync_state:null;
   if(localReady)directory.replaceChildren(localProjects(summaryReady?summary:null,projects));
  }
  const partial=summary?.sync_state!=='live'||groups?.sync_state!=='live'||localReady!=='live';
  const anyVisible=current.children.length||batches.children.length||directory.children.length;
  notice.replaceChildren(...(partial?[retryNotice(anyVisible?'部分记录暂不可核实。':'处理记录暂不可读。',
   ()=>void refresh(localReady!=='live',true))]:[]));
  poll.schedule();
  return summaryReady&&groupsReady;
 }
 const changes=watchProductionVersion(reader,()=>refresh(false,true));
 await changes.ready;
 const ready=await refresh(true);
 changes.start(ready);
 return ready;
}
async function cleanupPanel(){
 const reader=readProductionPanel('资料与空间'),box=$('workspace-body');
 let lastSummary,lastCleanup;
 async function refresh(){
  const reads=await Promise.allSettled(['/api/local-status','/api/cleanup-readiness']
   .map(path=>api(path,undefined,{signal:reader.signal})));
  if(!canRenderProduction(reader))return false;
  const [summary,cleanup]=reads.map(reply=>reply.status==='fulfilled'?reply.value:null);
  if(['live','partial'].includes(summary?.sync_state))lastSummary=summary;
  if(['live','partial'].includes(cleanup?.sync_state))lastCleanup=cleanup;
  const ready=summary?.sync_state==='live'&&cleanup?.sync_state==='live'&&cleanup.cloud_basis_current!==false;
  const notices=ready?[]:[retryNotice('部分空间记录暂无法核实。',()=>void refresh())];
  const scroll=window.scrollY;
  const expanded=new Set(Array.from(box.querySelectorAll('details[open]'),node=>node.querySelector('summary')?.textContent));
  const displayCleanup=cleanup?.sync_state==='live'&&cleanup.cloud_basis_current!==false?cleanup:lastCleanup&&{
   ...lastCleanup,sync_state:cleanup?.sync_state==='live'?'live':'pending_sync',cloud_basis_current:false,cloud_cleanup:null,cloud_candidate_state:'refresh_pending',
   candidate_evaluation_complete:false,new_delete_candidates:null,actual_cloud_recycle_bytes:null,
   object_groups:{...lastCleanup.object_groups,cloud_roots:[]},
   maintenance:{...lastCleanup.maintenance,current_cloud:null}
  };
  box.replaceChildren(...notices,...preservationStatus(lastSummary?.local_preservation,displayCleanup));
  for(const node of box.querySelectorAll('details'))if(expanded.has(node.querySelector('summary')?.textContent))node.open=true;
  if(Number.isFinite(scroll))window.scrollTo({top:scroll});
  return ready;
 }
 const changes=watchProductionVersion(reader,refresh);
 await changes.ready;
 const ready=await refresh();
 changes.start(ready);
 return ready;
}
let lastTextbookPage;
const textbookScopes=[
 ['','所有可读范围'],['complete','完整课程'],['support_missing','配套待补'],
 ['core_missing','核心待补'],['historical_readable','历史教材']
];
const readingPositionKey='wa-v4-textbook-position';
function lastBookPosition(){
 try{
  const saved=JSON.parse(localStorage.getItem(readingPositionKey));
  return webBookId.test(saved?.book||'')&&webBookId.test(saved.edition||'')&&
   /^textbook-section-\d+$/.test(saved.section||'')&&typeof saved.title==='string'?saved:null;
 }catch{return null;}
}
function textbookInline(parent,parts,book,edition){
 for(const part of parts||[]){
  if(!part||typeof part.text!=='string')continue;
  let node;
  if(part.kind==='strong'||part.kind==='code')node=el(part.kind,part.text);
  else if(part.kind==='image'&&/^\/api\/textbook\/asset\?book=[a-f0-9]{64}&edition=[a-f0-9]{64}&asset=[a-f0-9]{64}$/.test(part.target||'')){
   node=el('img',null);
   node.alt=part.text;
   node.src=part.target;
   node.loading='lazy';
  }else if(part.kind==='companion'&&webBookId.test(part.target||'')){
   node=bookLink(book,part.text);
   node.href+='&edition='+edition+'&companion='+part.target;
  }else if(['link','download'].includes(part.kind)&&typeof part.target==='string'){
   const local=/^\/api\/textbook\/asset\?book=[a-f0-9]{64}&edition=[a-f0-9]{64}&asset=[a-f0-9]{64}$/.test(part.target);
   let external=null;
   try{external=new URL(part.target);}catch{}
   if(local||external?.protocol==='https:'&&!external.username&&!external.password){
    node=el('a',part.text);
    node.href=part.target;
    if(part.kind==='download')node.download=part.text;
    else if(!local){node.target='_blank';node.rel='noopener noreferrer';}
   }
  }
  parent.append(node||el('span',part.text+(part.kind==='desktop_only'?'（在 Obsidian 使用）':'')));
 }
}
function drawWebBook(container,report,book){
 const edition=report.edition_sha256;
 const lecture=el('article',null,'reading textbook-reader');
 const outline=el('nav',null,'article-outline');
 outline.setAttribute('aria-label','教材目录');
 const fill=(node,parts)=>{textbookInline(node,parts,book,edition);return node;};
 let rootBlockIndex=0;
 const appendBlocks=(parent,blocks,depth=0)=>{for(const block of blocks){
  if(!block||typeof block!=='object')continue;
  let node;
  if(block.kind==='heading'){
   const level=Math.max(2,Math.min(6,Number(block.level)+1||2));
   node=fill(el('h'+level,null),block.parts);
   if(depth===0){node.id='textbook-section-'+rootBlockIndex;node.tabIndex=-1;}
   if(level<=4&&depth===0){
    const anchor=el('a',null);fill(anchor,(block.parts||[]).map(part=>({...part,kind:'text'})));
    anchor.href='#'+node.id;
    anchor.addEventListener('click',event=>{event.preventDefault();node.focus();});
    outline.append(anchor);
   }
  }else if(block.kind==='image'){
   node=fill(el('figure',null),[block]);
  }else if(block.kind==='list'&&Array.isArray(block.items)){
   node=el(block.ordered?'ol':'ul',null);
   for(const row of block.items)node.append(fill(el('li',null),row));
  }else if(block.kind==='code_block'&&typeof block.text==='string'){
   node=el('pre',null);node.append(el('code',block.text));
  }else if(block.kind==='table'&&Array.isArray(block.head)&&Array.isArray(block.rows)){
   node=el('div',null,'textbook-table');
   const table=el('table',null),head=el('thead',null),body=el('tbody',null),row=el('tr',null);
   for(const cell of block.head){
    const heading=fill(el('th',null),cell);heading.scope='col';row.append(heading);
   }
   head.append(row);
   for(const values of block.rows){
    const line=el('tr',null);
    for(const cell of values)line.append(fill(el('td',null),cell));
    body.append(line);
   }
   table.append(head,body);node.append(table);
   node.tabIndex=0;node.setAttribute('aria-label','可横向滚动的教材表格');
  }else if(block.kind==='callout'&&Array.isArray(block.blocks)&&depth<8){
   node=el('details',null,'textbook-callout');
   node.open=block.collapsed!==true;
   node.append(fill(el('summary',null),block.title));
   appendBlocks(node,block.blocks,depth+1);
  }else if(['paragraph','quote'].includes(block.kind)){
   node=fill(el(block.kind==='quote'?'blockquote':'p',null),block.parts);
  }
  if(node){
   parent.append(node);
   if(depth===0)rootBlockIndex+=block.kind==='callout'&&Number.isSafeInteger(block.source_block_count)&&block.source_block_count>0?block.source_block_count:1;
  }
 }};
 appendBlocks(lecture,report.blocks);
 if(outline.children.length)lecture.prepend(outline);
 container.append(lecture);
 return lecture;
}
async function webTextbookPanel(params){
 const reader=readProductionPanel('我的教材'),box=$('workspace-body'),book=params.get('book');
 const companion=params.get('companion'),edition=params.get('edition');
 const thisBook=new URLSearchParams({book});
 if(companion){thisBook.set('companion',companion);thisBook.set('edition',edition);}
  const back=el('a','返回教材库','detail-link');back.href=textbookBrowseURL();
 try{
  const data=await api('/api/textbook/content?'+thisBook,undefined,{signal:reader.signal});
  if(!canRenderProduction(reader))return;
  if(!webBookId.test(data?.edition_sha256||'')||typeof data.title!=='string'||!Array.isArray(data.blocks))throw new Error('Invalid textbook');
  $('workspace-title').textContent=data.title;
  document.title='Worldanalysis · '+data.title;
  const actions=el('div',null,'project-actions');
  actions.append(back);
  if(companion)actions.append(bookLink(book,'返回'+data.textbook_title));
  const native=textbook({obsidian_href:data.obsidian_href});
  if(native)actions.append(native);
  box.replaceChildren(actions);
  const lecture=drawWebBook(box,data,book);
  if(!companion){
   const headings=[...lecture.querySelectorAll('[id^="textbook-section-"]')];
   let furthest=0,anchored;
   const recordReach=entries=>{
    if(anchored)return;
    for(const entry of entries)if(entry.isIntersecting)furthest=Math.max(furthest,headings.indexOf(entry.target));
   };
   const reach=new IntersectionObserver(recordReach,{rootMargin:'0px 0px -55% 0px'});
   lecture.addEventListener('focusin',event=>{
    const index=headings.indexOf(event.target);
    if(index>=0){reach.takeRecords();furthest=index;anchored=event.target;}
   });
   lecture.addEventListener('load',event=>{
    if(!anchored||event.target.tagName!=='IMG')return;
    const bounds=anchored.getBoundingClientRect();
    if(bounds.top<0||bounds.bottom>window.innerHeight)anchored.scrollIntoView({block:'start'});
   },{capture:true,signal:reader.signal});
   for(const name of ['wheel','touchstart','pointerdown','keydown'])window.addEventListener(name,()=>{
    if(anchored){reach.takeRecords();anchored=null;}
   },{capture:true,passive:true,signal:reader.signal});
   headings.forEach(heading=>reach.observe(heading));
   const previous=lastBookPosition();
   if(params.get('resume')==='1'&&previous?.book===book&&previous.edition===data.edition_sha256){
    document.getElementById(previous.section)?.focus();
   }
   window.addEventListener('pagehide',()=>{
    recordReach(reach.takeRecords());
    reach.disconnect();
    anchored=null;
    const section=headings[furthest];
    if(section)try{
     localStorage.setItem(readingPositionKey,JSON.stringify({
      book,edition:data.edition_sha256,title:data.title,section:section.id
     }));
    }catch{}
   },{once:true});
  }
 }catch{
  if(canRenderProduction(reader))box.replaceChildren(back,retryNotice('同版教材或配套资料暂不可读。',()=>void webTextbookPanel(params)));
 }
}
function textbookPath(page,filters){
 const values=new URLSearchParams({page,page_size:32});
 for(const [key,value] of Object.entries(filters))if(value)values.set(key,value);
 return '/api/textbooks?'+values;
}
const textbookBrowseKey='wa-v4-textbook-browse';
const textbookBrowsePositionKey='wa-v4-textbook-browse-position';
function textbookBrowseURL(){
 try{
  const saved=new URL(localStorage.getItem(textbookBrowseKey)||'/?panel=textbooks',location.origin);
  if(saved.origin===location.origin&&saved.pathname==='/'&&saved.searchParams.get('panel')==='textbooks'
    &&!saved.searchParams.has('book'))return saved.pathname+saved.search;
 }catch{}
 return '/?panel=textbooks';
}
function textbookCard(item){
 const card=el('article',null,'textbook-card');
 const title=el('h2',null),link=!item.display_only&&bookLink(item.web_book_id,item.title||'教材');
 title.append(link||el('span',item.title||'教材'));card.append(title);
 const status=projectStatus(item);
 if(status)card.append(el('span',status,'textbook-badge'));
 const dates=el('p',null,'textbook-dates');
 const analysis=shortDate(item.analysis_date?.date||item.analysis_date);
 const production=shortDate(item.production_date?.date||item.production_date);
 if(analysis)dates.append(el('span','分析完成 '+analysis));
 if(production)dates.append(el('span','原件制作 '+production+
  (item.production_date?.certainty==='estimated'?'（约，已知最早）':item.production_date?.certainty==='known_earliest'?'（已知最早）':'')));
 if(!dates.children.length)dates.append(el('span','日期待核实'));
 card.append(dates);
 if(item.topic_label)card.append(el('p',item.topic_label,'textbook-topic'));
 const actions=el('div',null,'project-actions'),native=textbook(item,'用 Obsidian 阅读');
 if(native)actions.append(native);
 if(actions.children.length)card.append(actions);
 return card;
}
function renderTextbookPage(box,data,{filters,retry,onPage,view}){
 box.replaceChildren();
 if(!textbookPageAvailable(data)){
  box.append(retryNotice('教材记录暂不可读。',retry));
  return;
 }
 if(data.sync_state==='partial'){
  const date=Date.parse(data.history_observed_at);
  box.append(retryNotice(Number.isFinite(date)?'部分历史教材显示上次核对的记录（'+collectionClock.format(date)+'）。':
   '部分教材记录待核实。',retry));
 }
 const overviews=el('div',null,'project-actions');
 const overviewHrefs=new Set();
 const sources=(Array.isArray(data.overviews)?data.overviews:[]).filter(item=>{
  if(!item?.obsidian_href||overviewHrefs.has(item.obsidian_href))return false;
  overviewHrefs.add(item.obsidian_href);return true;
 });
 for(const overview of sources){
  if(!overview||typeof overview.title!=='string')continue;
  const label=sources.length===1?'在 Obsidian 打开总览':overview.title.replace(/^\d+_/,'')+'总览';
  const link=textbook({...overview,display_only:data.display_only===true},label);
  if(link)overviews.append(link);
 }
 if(overviews.children.length)box.append(overviews);
 if(data.items.length||data.display_only){
  const list=el('div',null,'local-project-list');box.append(list);
  localPage(list,data,page=>textbookPath(page,filters),onPage,{view,order:filters.order});
 }
 else if(data.sync_state==='live')box.append(el('p',['q','scope','topic'].some(key=>Boolean(filters[key]))?
  '没有符合条件的教材。':'暂无可打开的教材。','status-note'));
}
async function textbookPanel(){
 const params=new URLSearchParams(location.search);
 if(webBookId.test(params.get('book')||''))return webTextbookPanel(params);
 const reader=readProductionPanel('我的教材'),box=$('workspace-body');
 const browseParams=new URLSearchParams(location.search);
 if(![...browseParams.keys()].some(key=>key.startsWith('book_'))){
  for(const [key,value] of new URL(textbookBrowseURL(),location.origin).searchParams)
   if(key.startsWith('book_'))browseParams.set(key,value);
 }
 const fields=el('form',null,'textbook-filters');
 fields.setAttribute('role','search');
 function withLabel(label,input,id){
  const field=el('div',null,'textbook-filter');
  input.id=id;
  const name=el('label',label);name.htmlFor=id;
  field.append(name,input);
  return field;
 }
 const query=el('input');query.type='search';query.maxLength=200;query.value=browseParams.get('book_q')||'';
 const scope=el('select');
 for(const [value,label] of textbookScopes){const choice=el('option',label);choice.value=value;scope.append(choice);}
 scope.value=browseParams.get('book_scope')||'';
 const topic=el('select');
 const topicDefault=el('option','全部主题');topicDefault.value='';topic.append(topicDefault);topic.value='';
 const submit=button('搜索教材','primary');submit.type='submit';
 const order=el('select');
 for(const [value,label] of [['analysis','分析完成 · 最近在前'],['production','原件制作 · 最早在前'],['name','教材名称']]){
  const option=el('option',label);option.value=value;order.append(option);
 }
 order.value=['analysis','production','name'].includes(browseParams.get('book_order'))?browseParams.get('book_order'):'analysis';
 fields.append(withLabel('教材标题',query,'textbook-search'),withLabel('可读范围',scope,'textbook-scope'),
  withLabel('主题',topic,'textbook-topic'),withLabel('排序',order,'textbook-order'),submit);
 let view=browseParams.get('book_view')==='timeline'?'timeline':'cards';
 const views=el('div',null,'textbook-views');views.setAttribute('role','group');views.setAttribute('aria-label','教材浏览方式');
 const cardsView=button('教材库'),timelineView=button('每日总览');
 function chooseView(next){
  view=next;if(view==='timeline'&&order.value==='name')order.value='analysis';
  cardsView.setAttribute('aria-pressed',String(view==='cards'));timelineView.setAttribute('aria-pressed',String(view==='timeline'));
 }
 chooseView(view);views.append(cardsView,timelineView);
 const results=el('div');
 const previous=lastBookPosition();
 const resume=previous?bookLink(previous.book,'继续阅读 · '+previous.title):null;
 if(resume)resume.href+='&resume=1';
 box.replaceChildren(...[resume,views,fields,results].filter(Boolean));
 let sequence=0,request,filterKey,visiblePage=1,browseURL,initialRender=true,appliedFilters,searching=false;
 const saveBrowsePosition=()=>{
  if(!browseURL||!Number.isFinite(window.scrollY)||window.scrollY<0)return;
  try{localStorage.setItem(textbookBrowsePositionKey,JSON.stringify({url:browseURL,scroll:window.scrollY}));}catch{}
 };
 window.addEventListener('pagehide',saveBrowsePosition,{once:true,signal:reader.signal});
 reader.signal.addEventListener('abort',saveBrowsePosition,{once:true});
 async function search(page=1,refreshOnly=false){
  if(refreshOnly&&searching)return false;
  searching=true;
  request?.abort();
  request=new AbortController();
  const resultSignal=request.signal,token=++sequence;
  const filters=refreshOnly&&appliedFilters?appliedFilters:{q:query.value.trim(),scope:scope.value,topic:topic.value||browseParams.get('book_topic')||'',order:order.value};
  const path=textbookPath(page,filters);
  const filterSignature=textbookPath(1,filters);
  if(filterSignature!==filterKey){
   results.replaceChildren(el('p','正在搜索教材…','status-note'));
   filterKey=filterSignature;
  }
  function render(data){
   if(!canRenderProduction(reader)||token!==sequence)return;
   if(textbookPageAvailable(data)){
    visiblePage=Number.isSafeInteger(data.page)?data.page:page;
    lastTextbookPage={filterKey,data};
    appliedFilters=filters;
    const locationState=new URLSearchParams({panel:'textbooks',book_page:visiblePage,book_order:filters.order,book_view:view});
    for(const [key,value] of Object.entries(filters))if(value&&key!=='order')locationState.set('book_'+key,value);
    const saved='/?'+locationState;
    browseURL=saved;
    history.replaceState(history.state,'',saved);try{localStorage.setItem(textbookBrowseKey,saved);}catch{}
   }
   const scroll=window.scrollY;
   renderTextbookPage(results,data,{
    filters,retry:()=>void search(visiblePage),onPage:render,view
   });
   if(refreshOnly&&Number.isFinite(scroll))window.scrollTo({top:scroll});
   if(initialRender&&textbookPageAvailable(data)){
    initialRender=false;
    try{
     const position=JSON.parse(localStorage.getItem(textbookBrowsePositionKey));
     if(position?.url===browseURL&&Number.isFinite(position.scroll)&&position.scroll>=0)window.scrollTo({top:position.scroll});
    }catch{}
   }
   return textbookPageAvailable(data)&&data.sync_state!=='pending_sync';
  }
  const fallback=()=>filterKey===lastTextbookPage?.filterKey?readonlyTextbookPage(lastTextbookPage.data):null;
  try{
   const data=await api(path,undefined,{signal:resultSignal});
   if(!canRenderProduction(reader)||token!==sequence)return;
   if(!refreshOnly&&Array.isArray(data?.topics)){
    const options=data.topics.filter(row=>typeof row?.value==='string'&&typeof row.label==='string').map(row=>{
     const item=el('option',row.label);item.value=row.value;return item;
    });
    topic.replaceChildren(topicDefault,...options);
    topic.value=filters.topic;
    browseParams.delete('book_topic');
   }
   return render(textbookPageAvailable(data)?data:fallback());
  }catch{
   if(canRenderProduction(reader)&&token===sequence)render(fallback());
   return false;
  }finally{if(token===sequence)searching=false;}
 }
 reader.signal.addEventListener('abort',()=>request?.abort(),{once:true});
 fields.addEventListener('submit',event=>{event.preventDefault();void search();});
 cardsView.addEventListener('click',()=>{chooseView('cards');void search(visiblePage);});
 timelineView.addEventListener('click',()=>{chooseView('timeline');void search(1);});
 const changes=watchProductionVersion(reader,()=>search(visiblePage,true));
 await changes.ready;
 const ready=await search(Math.max(1,Number.parseInt(browseParams.get('book_page')||'1',10)||1));
 changes.start(ready);
}
function localPage(area,page,pathForPage=page=>'/api/local-projects?page='+page,onPage,options={}){
 const body=el('div',null),controls=el('div',null,'actions local-project-controls');
 const reader=productionReader,signal=reader?.signal;
 let request=0;
 function draw(p,i){
  const notices=el('div');
  const pageSize=p.page_size||16;
  if(onPage){
   body.className=options.view==='timeline'?'textbook-timeline':'textbook-grid';
   const contents=[];let lastDay;
   for(const item of p.items.filter(Boolean)){
    const x=p.display_only?{...item,display_only:true}:item;
    if(options.view==='timeline'){
     const dateField=options.order==='production'?x.production_date:x.analysis_date;
     const day=shortDate(dateField?.date||dateField)||'日期待核实';
     if(day!==lastDay){contents.push(el('h2',day,'textbook-day'));lastDay=day;}
    }
    contents.push(textbookCard(x));
   }
   body.replaceChildren(notices,...contents);
  }else{
  body.replaceChildren(notices,...p.items.filter(Boolean).map(item=>{
   const x=p.display_only?{...item,display_only:true}:item;
   const detail=el('details',null,'local-project'),state=projectStatus(x);
   const heading=el('summary',null);
   heading.append(el('span',x.title||'本地项目','local-project-title'));
   if(x.display_only&&!p.display_only)heading.append(el('span','上次核对','local-project-state'));
   if(state)heading.append(el('span',state,'local-project-state'));
   detail.append(heading,projectState(x,false,state));return detail;
  }));
  }
  const prev=button('上一页'),next=button('下一页');
  const count=p.count??p.visible_count;
  prev.disabled=i<=1;next.disabled=!counted(count)||i*pageSize>=count;
  async function load(j){
   const k=++request;
   notices.replaceChildren();prev.disabled=next.disabled=true;
   try{
    const result=await api(pathForPage(j),undefined,{signal});
    if(!(onPage?textbookPageAvailable(result):projectPageAvailable(result)))throw new Error();
    if(k===request&&area.isConnected&&canRenderProduction(reader)){
     if(onPage)onPage(result);else draw(result,result.page||j);
    }
   }catch{
    if(k!==request||!area.isConnected||!canRenderProduction(reader))return;
    if(onPage&&readonlyTextbookPage(p)){
     const previous={...readonlyTextbookPage(p),page:i};
     if(onPage)onPage(previous);else draw(previous,i);
     return;
    }
    prev.disabled=i<=1;next.disabled=!counted(count)||i*pageSize>=count;
    notices.replaceChildren(retryNotice('这一页暂不可读。',()=>void load(j)));
   }
  }
  if(p.display_only)notices.append(textbookReadNotice(p,()=>void load(i)));
  prev.addEventListener('click',()=>void load(i-1));next.addEventListener('click',()=>void load(i+1));
  if(count>pageSize||i>1)controls.replaceChildren(prev,el('span','第 '+i+' 页 · 共 '+fmt(count)+' 项','muted'),next);
  else controls.replaceChildren();
 }
 area.append(body,controls);draw(page,Number.isSafeInteger(page.page)&&page.page>0?page.page:1);
}
let reviewSeq=0;
function rememberAcquisition(kind,id){
 const query=new URLSearchParams(location.search);
 for(const key of ['panel','batch','group'])query.delete(key);
 query.set(kind,id);
 history.replaceState(history.state,'',location.pathname+'?'+query);
}
function awaitingStrictDelivery(result){
 return result.state==='execution_response_received'&&result.order_mode==='strict'
  &&Number.isInteger(result.active_item_rank)&&result.active_item_rank>=1&&result.active_item_rank<=result.item_count
  &&result.download?.state==='verified';
}
function transferInProgress(result){
 if(result.state==='projects_delivered'||(result.group_id&&result.batch_items?.length===1&&
  result.batch_items[0]?.processing_round_status==='finished'))return false;
 return result.desktop_busy===true
  ||['scope_submission_incomplete','await_dsh_scope','notification_accepted','execution_notification_accepted'].includes(result.state)
  ||(result.state==='execution_response_received'&&['pending','partial','verified'].includes(result.download?.state));
}
function counted(value){
 return Number.isSafeInteger(value)&&value>=0;
}
function batchReader(project){
 return typeof project?.reader_href==='string'&&project.reader_href.startsWith('obsidian://open?path=');
}
function downloadFacts(progress){
 const count=progress?.verified_files;
 const expected=progress?.expected_files;
 if(counted(count)&&(count>0||progress.state==='verified')){
  const total=counted(expected)&&expected>count?' / '+fmt(expected):'';
  return '已核对实收 '+fmt(count)+total+' 件';
 }
 if(counted(progress?.progress_percent)&&progress.progress_percent<=100)return '下载 '+progress.progress_percent+'%';
 return '';
}
function locationAction(label,errorMessage,result,project,area){
 const actions=el('div',null,'project-actions');
 const open=button(label,'quiet-button');
 const status=el('span',null,'status-note');status.setAttribute('role','status');
 open.addEventListener('click',async()=>{
  open.disabled=true;
  status.textContent='';
  try{await api('/api/confirm/open-folder',{request_id:result.request_id,item_rank:project.item_rank,area});}
  catch{status.textContent=errorMessage;}
  finally{open.disabled=false;}
 });
 actions.append(open,status);
 return actions;
}
function batchEvent(label,value){
 if(typeof value!=='string'||!Number.isFinite(Date.parse(value)))return null;
 const time=el('time',label+' '+reviewProgressClock.format(Date.parse(value)),'status-note');
 time.setAttribute('datetime',value);
 return time;
}
const roundOutcomeLabels={
 complete_textbook:'完整教材',received_scope_textbook:'收到范围教材',
 resource_note:'资料说明',resource_archive:'资源留档'
};
const roundGapLabels={
 transport_incomplete:'资料尚未完整实收',
 received_content_unresolved:'已收到的资料仍需修复或复验',
 source_insufficient:'原资料未提供全部课程内容'
};
const analysisOfferLabels={
 reserved:'分析接续等待确认',
 queued:'已安排分析，等待领取',
 failed_known_no_effect:'本次安排未送达，等待恢复',
 queue_result_unknown:'上次安排结果待核对，保留原记录',
 consumer_ack:'已收到安排，等待正式领取',
 model_mismatch:'分析设置待核对',
 claimed:'分析已领取',
 work_started:'分析已开始',
 work_needs_review:'分析中断，等待核对',
 first_artifact:'已生成首份分析材料'
};
const analysisOfferEvents={
 queued_at:'排队',queue_failed_at:'安排未送达',consumed_at:'接收安排',claimed_at:'领取分析',
 work_started_at:'开始分析',first_artifact_at:'生成首份分析材料',work_failed_at:'分析中断'
};
const analysisMilestones={claimed:'claimed_at',work_started:'work_started_at',first_artifact:'first_artifact_at'};
function appendRoundStatus(item,project){
 if(Object.hasOwn(roundGapLabels,project.gap_reason)){
  item.append(el('p',roundGapLabels[project.gap_reason],'status-note'));
 }
 const offer=project.analysis_offer;
 if(offer){
  const events=Object.entries(analysisOfferEvents).flatMap(([field,label])=>{
   const time=batchEvent(label,offer[field]);
   return time?[[field,time]]:[];
  });
  if(project.processing_round_status!=='finished'&&Object.hasOwn(analysisOfferLabels,offer.state)
     &&!events.some(([field])=>field===analysisMilestones[offer.state])){
   item.append(el('p',analysisOfferLabels[offer.state],'status-note'));
  }
  if(events.length){
   const list=el('ul',null,'source-list');
   list.setAttribute('aria-label','分析进度记录');
   for(const [,time] of events){
    const row=el('li');row.append(time);list.append(row);
   }
   item.append(list);
  }
  if(typeof offer.actual_model==='string'&&typeof offer.actual_reasoning_effort==='string'){
   const model=offer.actual_model==='gpt-6.2-sol'?'Sol 6.2':offer.actual_model;
   item.append(el('p','实际使用 '+model+' · '+offer.actual_reasoning_effort,'status-note'));
  }
 }
 if(Array.isArray(project.gaps)&&project.gaps.length){
  const gaps=el('ul',null,'round-gaps');
  for(const gap of project.gaps){
   if(!gap||typeof gap.item!=='string'||!gap.item.trim())continue;
   const row=el('li',gap.item);
   for(const key of ['learning_impact','next_step'])if(typeof gap[key]==='string'&&gap[key].trim()){
    row.append(el('p',gap[key],'status-note'));
   }
   gaps.append(row);
  }
  if(gaps.children.length)item.append(gaps);
 }
}
function renderBatchItems(container,result,expanded){
 if(!Array.isArray(result.batch_items)||!result.batch_items.length)return;
 const phases={
  waiting:'等待处理',checking:'待核对',transfer:'待转存结果',transfer_review:'转存待核对',
  download:'待下载实收',partial:'部分实收',download_review:'下载待核实',files_review:'实收文件待核实',
  intake:'已实收，待领取',analysis:'处理中',review:'待验收',archive_pending:'待归档',
  reader_review:'交付文件待核实',delivered:'已交付',resource_archived:'已归档资源',awaiting_originals:'待原件'
 };
 const labels={source:'原件',work:'工作稿',reader:'教材'};
 const list=el('ol',null,'queued-review');
 for(const project of result.batch_items){
  if(!project||typeof project!=='object')continue;
  const item=el('li');
  item.append(el('strong',project.title));
  const active=project.item_rank===result.active_item_rank;
  const download=active&&(result.item_count===1||result.active_task_id)?result.download:undefined;
  const phase=active&&project.phase==='checking'&&result.state==='scope_response_received'?'已核对，待确认':
   project.phase==='download'&&download?.state==='pending'?'已转存，待下载':
   project.phase==='delivered'&&!batchReader(project)?phases.reader_review:
   project.phase==='analysis'&&project.claimed_at?'已领取':
   Object.hasOwn(phases,project.phase)?phases[project.phase]:'待核实';
  const finished=project.processing_round_status==='finished';
  const details=[finished?roundOutcomeLabels[project.outcome_type]||'本轮已处理':phase];
  if(project.scope==='core_missing')details.push('核心待补');
  if(project.scope==='support_missing')details.push('配套待补');
  if(['download','partial','download_review'].includes(project.phase)){
   const facts=downloadFacts(download||project)||downloadFacts({verified_files:project.folders?.source?.files});
   if(facts)details.push(facts);
  }
  item.append(el('p',details.join(' · '),'status-note'));
  appendRoundStatus(item,project);
  const events=project.analysis_offer?.claimed_at?[]:[batchEvent('领取',project.claimed_at)];
  if(project.phase==='intake')events.push(batchEvent('实收登记',project.intake_at));
  if(project.phase==='awaiting_originals'&&!finished){
   events.push(batchEvent('待原件登记',project.phase_updated_at));
   item.append(el('p','如取得同版原件，可补充到此项目。','status-note'));
  }
  for(const event of events)if(event)item.append(event);
  if(project.phase==='waiting'&&project.source_preflight){
   const observation=project.source_preflight;
   const label=observation.state==='probe_complete'?
    (observation.project_folder_visible?'母文件夹已核对':'母文件夹待核实'):
    observation.state==='reconcile_required'?'来源核对结果待核实':'';
   if(label)item.append(el('p',label,'status-note'));
  }
  if(project.files_needing_review&&project.phase!=='files_review'){
   item.append(el('p','原件待核实','status-note'));
  }
  if(project.phase==='delivered'&&batchReader(project)){
   const browser=bookLink(project.web_book_id);
   if(browser)item.append(browser);
   item.append(textbookLaunch('用 Obsidian 打开教材',{request_id:result.request_id,item_rank:project.item_rank}));
  }
  if(project.resource_entry===true&&['resource_archived','awaiting_originals'].includes(project.phase)&&result.open_folder_available===true){
   item.append(locationAction('打开资源说明','资源说明暂时不可用，请刷新后再试。',result,project,'resource'));
  }
  const folders=Object.entries(project.folders||{}).filter(([area,folder])=>
   Object.hasOwn(labels,area)&&typeof folder?.path==='string'&&folder.path.trim());
  if(folders.length){
   const detail=el('details',null,'batch-folders');
   detail.dataset.batchFolders=String(project.item_rank);
   detail.open=expanded.has(detail.dataset.batchFolders);
   detail.append(el('summary','查看文件位置'));
   for(const [area,folder] of folders){
    const section=el('div',null,'batch-folder');
    section.append(el('p',labels[area]+' · '+folder.path,'status-note'));
    const usage=[];
    if(counted(folder.files))usage.push(fmt(folder.files)+' 项');
    if(counted(folder.bytes))usage.push(showSize(folder.bytes));
    if(counted(folder.images)&&folder.images>0)usage.push('图片 '+fmt(folder.images)+' 张');
    if(counted(folder.companions)&&folder.companions>0)usage.push('配套资料 '+fmt(folder.companions)+' 项');
    if(usage.some(Boolean))section.append(el('p',usage.filter(Boolean).join(' · '),'status-note'));
    if(result.open_folder_available===true)section.append(locationAction('打开'+labels[area]+'位置','文件位置暂时无法打开，请刷新后再试。',result,project,area));
    detail.append(section);
   }
   item.append(detail);
  }
  list.append(item);
 }
 container.append(list);
}
function renderTransferRequest(container, result, reload){
 const expanded=new Set(Array.from(container.querySelectorAll('[data-batch-folders][open]'),x=>x.dataset.batchFolders));
 const projects=Array.isArray(result.batch_items)?result.batch_items:[];
 if(result.state==='projects_delivered'){
  const verified=projects.length===result.item_count&&projects.length>0&&projects.every(project=>{
   const readable=project?.phase==='delivered'&&batchReader(project);
   const resource=project?.phase==='resource_archived'&&project.resource_entry===true;
   return (readable||resource)&&project.download_complete===true&&!project.files_needing_review&&counted(project.folders?.source?.files);
  });
  container.replaceChildren(el('p',verified?'本轮已处理 '+fmt(projects.length)+' 项。':'原批次已有交付记录，部分文件待核实。','status-note'));
  if(verified){
   const full=projects.filter(project=>project.phase==='delivered'&&project.scope==='complete').length;
   const scoped=projects.filter(project=>project.phase==='delivered'&&['core_missing','support_missing'].includes(project.scope)).length;
   const archives=projects.filter(project=>project.phase==='resource_archived').length;
   container.append(factTable([['完整教材',fmt(full)],['收到范围教材',fmt(scoped)],['资源说明或留档',fmt(archives)]]));
   container.append(el('p','实收原件 '+fmt(projects.reduce((n,project)=>n+project.folders.source.files,0))+' 件','status-note'));
  }
  renderBatchItems(container,result,expanded);
  return;
 }
 const accessCodes=result.scope_blockers?.access_code_required;
 const unavailableTool=result.scope_blockers?.protected_tool_unavailable;
 const formChecks=result.scope_blockers?.share_form_unverified;
 const scopeProgress=result.scope_progress;
 const states={
  await_dsh_scope:'已保存，等待检查网盘。',
  scope_submission_incomplete:'已保存，等待接续网盘检查。',
  notification_accepted:'正在检查网盘。',
  reconcile_required:'上次操作结果待确认，请查看原申请。',
  scope_response_received:'可以转存，请在本机确认。',
  scope_response_expired:'请重新检查网盘。',
  scope_needs_followup:unavailableTool?'专用 DSH 暂时无法使用提取码工具。重开专用 DSH 后继续核对原申请。':
   formChecks?formChecks+' 项分享已打开，提取码表单待核对。':
   result.scope_blockers?.target_name_occupied?'接收目录已有同名项目，等待核对。':
   scopeProgress?.target_listing_unconfirmed?'接收目录的同名情况待完整核对，可沿原申请继续。':
   scopeProgress?.cloud_capacity_elastic&&scopeProgress?.cloud_capacity_ready!==true?'等待核实官方网盘当前可用空间。网盘已满时，保留已完成项目并暂停后续转存。':
   scopeProgress?.whole_folder_size_missing&&!scopeProgress?.cloud_capacity_elastic?'这笔旧申请需要整套大小或按网盘余量办理的确认。':
   result.scope_project_folder_refresh?'请重新检查网盘可用空间。':
   scopeProgress?.project_folder_verified?'已找到项目文件夹，请查看转存条件。':
   scopeProgress?.project_folder_only?'已打开分享，等待核对项目文件夹。':
   accessCodes?accessCodes+' 项分享需要提取码，等待 DSH 核对。':'资料范围尚未核实，请查看 DSH 的核对结果。',
  authorized_for_dsh:'已确认，等待正式任务派发。',
  project_folder_authorized:'已确认整目录转存，等待开始。',
  execution_notification_accepted:'已开始办理，等待转存结果。',
  execution_blocked_before_save:'转存未提交，等待恢复。',
  execution_scope_blocked:'转存未提交，请查看停止原因。',
  execution_reconcile_required:'网盘结果待核实，后续操作已暂停。',
  authorization_expired:'确认已过期，请先查看网盘结果。',
  execution_response_received:awaitingStrictDelivery(result)?
   (result.active_item_rank<result.item_count?'本项交付后继续下一项。':'等待本项正式交付。'):
   projects.length?'':'执行结果已回传。'
 };
 const blockers={
  updating:'资料目录正在更新，请稍后刷新。',
  selection_changed:'转存清单、资料版本或接收位置已变化，请重新核对。',
  paused:'当前操作已暂停。'
 };
 const status=result.batch_control?.paused?'本批接续已暂停，已启动的任务仍可回传。':
  (Object.hasOwn(blockers,result.desktop_block)?blockers[result.desktop_block]:'')||
  (result.scope_dispatch_held?'原回执已核验，派发仍待本机对账。':'')||
  (Object.hasOwn(states,result.state)?states[result.state]:'请求待核对。');
 container.replaceChildren();
 if(status)container.append(el('p',status,'status-note'));
 if(scopeProgress?.cloud_capacity_warning&&!result.batch_control?.paused)container.append(el('p','网盘可用空间不足 100 GB。','status-note'));
 if(counted(result.active_item_rank)&&result.active_item_rank>0&&counted(result.item_count)&&result.item_count>1){
  container.append(el('p',`当前第 ${fmt(result.active_item_rank)} 项，共 ${fmt(result.item_count)} 项`,'status-note'));
 }
 if(result.download){
  const progress=result.download;
  const label=progress.state==='needs_review'?'请核对原下载记录。':
   progress.state==='stalled'?'下载进度暂未变化，请查看原传输记录。':
   progress.state==='paused'?'下载已暂停。请在原传输记录核对续传条件。':
   progress.state==='awaiting_project_folder_provider'?'整项下载入口待核实。':'';
  if(label)container.append(el('p',label,'status-note'));
  const project=projects.find(item=>item?.item_rank===result.active_item_rank);
  if(!((result.item_count===1||result.active_task_id)&&['download','partial','download_review'].includes(project?.phase))){
   const facts=downloadFacts(progress);
   if(facts)container.append(el('p',facts,'status-note'));
  }
 }
 renderBatchItems(container,result,expanded);
 const actionError=el('p',null,'status-note notice');actionError.setAttribute('role','status');actionError.hidden=true;
 function showActionError(error){actionError.textContent=selectionFailure(error);actionError.hidden=false;}
 if(result.batch_control){
  const control=result.batch_control;
  const continuation=button(control.paused?'继续本批接续':'暂停本批接续','quiet-button');
  continuation.classList.add('batch-mutation');
  continuation.addEventListener('click',async()=>{
   continuation.disabled=true;
   actionError.hidden=true;
   try{
    await api('/api/confirm/continuation',{
     request_id:result.request_id,action:control.paused?'resume':'pause',expected:control.expected
    });
    await reload();
   }catch(error){
    showActionError(error);
    continuation.disabled=false;
   }
  });
  container.append(continuation);
 }
 const localSteps={
  await_dsh_scope:['readback','通知 DSH 核对'],
  scope_response_received:['approve','打开本机确认窗口'],
  authorized_for_dsh:['dispatch','交给专用 DSH'],
  project_folder_authorized:['project_folder_dispatch','交给专用 DSH']
 };
 const next=result.scope_reconcile_available?['reconcile_readback','检查上次操作结果']:
  result.scope_project_folder_reviewable?['project_folder_approve','打开本机确认窗口']:
 result.scope_project_folder_available?['project_folder_readback',scopeProgress?.target_listing_unconfirmed?'继续核对接收目录':result.scope_project_folder_refresh?'更新母文件夹核对':'核对项目母文件夹']:
  result.scope_can_continue?['continue_readback','继续核对原申请']:localSteps[result.state];
 const operation=next&&!['readback','continue_readback','project_folder_readback'].includes(next[0])&&result.desktop_actions?.[next[0]];
 if(result.desktop_busy&&!result.batch_control?.paused)container.append(el('p','本机操作处理中。','status-note'));
 else if(operation==='notified'&&!['notification_accepted','execution_notification_accepted'].includes(result.state))container.append(el('p','通知已送达，执行结果待回传。','status-note'));
 else if(operation==='needs_review')container.append(el('p','未完成操作，请核对专用 DSH 的当前结果。','status-note'));
 else if(operation==='cancelled')container.append(el('p','本机确认已取消。','status-note'));
 if(next&&result.desktop_available&&!['finished','notified'].includes(operation)){
  const [action,label]=next,button=el('button',label,'primary');
  button.classList.add('batch-mutation');
  button.type='button';button.disabled=Boolean(result.desktop_busy);
  button.addEventListener('click',async()=>{
   button.disabled=true;
   actionError.hidden=true;
   try{
    const payload={request_id:result.request_id,action};
    if(['readback','continue_readback','project_folder_readback','reconcile_readback'].includes(action))payload.scope_id=result.scope_id;
    await api('/api/confirm/desktop',payload);
    await reload();
   }catch(error){
    showActionError(error);
    button.disabled=false;
   }
  });
  container.append(button);
 }else if(result.state==='scope_response_received'&&!Object.hasOwn(result,'desktop_available')){
  const copy=el('button','复制本机确认命令','quiet-button');
  copy.classList.add('batch-mutation');
  copy.type='button';
  copy.addEventListener('click',async()=>{
   try{
    await navigator.clipboard.writeText('python -X utf8 -B transfer_requests.py approve '+result.request_id);
    copy.textContent='已复制确认命令';
   }catch{copy.textContent='未能复制，请从本机查看待确认交接';}
  });
  const maintenance=el('details',null,'maintenance-details');
  maintenance.append(el('summary','需要在本机完成确认'),copy);
  container.append(maintenance);
 }
 container.append(actionError);
}
const acquisitionGroupId=/^acquisition-group-[a-f0-9]{40}$/;
const confirmationProof=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
function usableTransferDestination(destination){
 return confirmationProof(destination?.proof)&&typeof destination.local_root==='string'&&destination.local_root.length>0
  &&typeof destination.cloud_parent==='string'&&destination.cloud_parent.length>0;
}
const acquisitionGroupStates={
 prepare_pending:'本组申请待登记',transfers_pending:'本组待完成转存',downloads_pending:'本组待完成下载',
 projects_received:'本组资料已实收',projects_delivered:'本组已交付',needs_attention:'本组待核对'
};
const acquisitionItemStates={
 prepare_pending:'待登记',scope_submission_incomplete:'待核对',await_dsh_scope:'待核对',
 scope_needs_followup:'待核对母文件夹',notification_accepted:'待核对结果',project_folder_authorized:'待转存',
 execution_notification_accepted:'待转存结果',execution_response_received:'待核对转存回执',
 execution_reconcile_required:'待对账',transferred:'已转存',received:'已实收',delivered:'已交付'
};
function renderAcquisitionGroup(report){
 const downloadPaused=report.state==='downloads_pending'&&report.items.some(item=>item.state==='transferred'&&item.continuation_paused===true);
 const finished=report.processing_round_status==='finished';
 const finishedCount=report.items.filter(item=>item.processing_round_status==='finished').length;
 const planned=acquisitionGroupId.test(report.analysis_batch_id||'')&&counted(report.planned_count)?report.planned_count:null;
 const title=finished?(planned===null?'本轮已处理 ':'本组已处理 ')+fmt(finishedCount)+' 项':report.processing_round_status==='repair_required'?
  '本组需要修复':downloadPaused?'本组下载已暂停':acquisitionGroupStates[report.state]||'本组待核实';
 const section=progressSection(title);
 const prepared=planned!==null&&counted(report.prepared_count)&&report.prepared_count<=planned?report.prepared_count:null;
 const counts=factTable([['本次计划',planned],['已登记',prepared],['本组项目',planned===null?null:report.items.length],
  ['已转存',report.transferred_count],['已实收',report.received_count],
  ['正式交付',report.delivered_count]]);
 if(counts.children.length)section.append(counts);
 if(planned!==null){
  if(report.analysis_batch_state==='finished')section.append(el('p','本次安排已处理。','status-note'));
  if(report.analysis_batch_state==='in_progress')section.append(el('p','本次安排仍在处理中。','status-note'));
  const latest=report.analysis_batch_group_id;
  if(latest!==report.group_id&&acquisitionGroupId.test(latest||'')){
   const link=el('a','查看最新一组','detail-link');
   link.href='/?group='+latest;
   section.append(link);
  }
 }
 if(report.next_group_eligible===true&&planned===null){
  const next=el('a','下一组可继续，从转存清单查看','detail-link');
  next.href='/?panel=transfer';
  section.append(next);
 }
 const list=el('ol',null,'queued-review');
 for(const [index,entry] of report.items.entries()){
  const row=el('li');
  const status=entry.continuation_paused===true?'接续已暂停':entry.processing_round_status==='finished'?
   roundOutcomeLabels[entry.outcome_type]||'本轮已处理':entry.processing_round_status==='repair_required'?
    '需要修复':entry.processing_round_status==='in_progress'?
     (entry.analysis_offer?.work_failed_at?'分析中断，等待核对':
      ['work_started','first_artifact'].includes(entry.analysis_offer?.state)?'分析中':'已领取'):
     acquisitionItemStates[entry.state]||'待核实';
  row.append(el('strong',entry.title||'第 '+(index+1)+' 项'),el('p',status,'status-note'));
  appendRoundStatus(row,entry);
  if(/^transfer-[a-f0-9]{40}$/.test(entry.request_id||'')){
   const link=el('a','查看此项进度','detail-link');
   link.href='/?batch='+entry.request_id;
   row.append(link);
  }
  list.append(row);
 }
 section.append(list);
 return section;
}
async function acquisitionGroupPanel(groupId, initial){
 const k=++reviewSeq,box=$('preconfirm-body'),display=el('div');
 const note=el('p',null,'status-note');
 note.setAttribute('role','status');
 const link=el('a','本组进度链接','detail-link');
 link.href='/?group='+groupId;
 const refresh=button('刷新本组进度','quiet-button');
 const operations=el('div',null,'project-actions');
 operations.append(refresh,link);
 $('preconfirmation-title').textContent='本组进度';
 box.replaceChildren(note,display,operations);
 openDialog('preconfirmation');
 let reading=false,last=initial,observedAt=initial?Date.now():null;
 const controller=new AbortController();
 const poll=visibleProgressPoll(controller.signal,()=>current()&&!reading&&(!last||groupInProgress(last)),read);
 $('preconfirmation').addEventListener('close',()=>controller.abort(),{once:true});
 if(last)display.replaceChildren(renderAcquisitionGroup(last));
 else note.textContent='正在读取本组进度…';
 function current(){return k===reviewSeq&&!controller.signal.aborted&&$('preconfirmation').open;}
 async function read(){
  if(!current()||reading)return;
  poll.cancel();
  reading=true;
  refresh.disabled=true;
  try{
   const report=await api('/api/confirm?group_id='+groupId,undefined,{signal:controller.signal});
   if(!current())return;
   if(report.group_id!==groupId||!Array.isArray(report.items))throw new Error('Unexpected group');
   last=report;
   observedAt=Date.now();
   note.textContent='';
   display.replaceChildren(renderAcquisitionGroup(report));
  }catch{
   if(!current())return;
   note.textContent=last?'本组进度暂不可读。以下是 '+collectionClock.format(observedAt)+' 的记录。':
    '本组进度暂不可读，请重试。';
  }finally{
   reading=false;
   if(current()){
    refresh.disabled=false;
    poll.schedule();
   }
  }
 }
 refresh.addEventListener('click',read);
 await read();
}
const analysisBatchPreviewPath='/api/preconfirmation?view=analysis';
async function preconfirmAnalysisBatch(){
 const k=++reviewSeq,box=$('preconfirm-body'),dialog=$('preconfirmation');
 $('preconfirmation-title').textContent='批量安排分析';
 box.replaceChildren(el('p','正在读取安排范围…','status-note'));
 openDialog('preconfirmation');
 const reader=new AbortController();
 dialog.addEventListener('close',()=>reader.abort(),{once:true});
 const current=()=>k===reviewSeq&&dialog.open&&!reader.signal.aborted;
 const read=()=>api(analysisBatchPreviewPath,undefined,{signal:reader.signal});
 const reopen=()=>{reader.abort();return preconfirmAnalysisBatch();};
 async function openGroup(id,result){
  if(!current())return;
  reader.abort();
  rememberAcquisition('group',id);
  await acquisitionGroupPanel(id,result);
 }
 try{
  const status=await read();
  if(!current())return;
  const batch=status.analysis_batch;
  const proof=confirmationProof(batch?.proof)?batch.proof:null;
  if(proof&&acquisitionGroupId.test(batch.existing_group_id||'')){
   await openGroup(batch.existing_group_id);
   return;
  }
  const rows=batch?.ordered_items,perGroup=status.maximum_group_items;
  const planned=Array.isArray(rows)&&Number.isSafeInteger(batch?.maximum_items)&&batch.maximum_items>0
   &&rows.length===batch.item_count&&rows.length<=batch.maximum_items&&Number.isSafeInteger(perGroup)&&perGroup>0;
  const ordered=progressSection('本次安排');
  if(planned&&rows.length){
   ordered.append(el('p',fmt(rows.length)+' 项，分 '+fmt(Math.ceil(rows.length/perGroup))+' 组按顺序处理。','status-note'));
   const groups=el('div',null,'analysis-batch-groups');
   for(let start=0;start<rows.length;start+=perGroup){
    const section=el('section');
    const list=el('ol',null,'queued-review');
    list.start=start+1;
    for(const item of rows.slice(start,start+perGroup))list.append(el('li',item?.title||'待核对的资料'));
    section.append(el('h4','第 '+fmt(start/perGroup+1)+' 组'),list);
    groups.append(section);
   }
   ordered.append(groups);
  }
  const destination=status.destination,groupProof=status.group_window?.proof;
  const setup=window.worldanalysisAnalysisPriority?.verifiedSetup?.(status.analysis_setup);
  const destinationReady=usableTransferDestination(destination);
  const settings=progressSection('保存位置与分析设置');
  settings.append(factTable([
   ['百度网盘文件夹',destinationReady?destination.cloud_parent:null],['本机收件目录',destinationReady?destination.local_root:null],
   ['保存位置',destinationReady?null:'待核对'],['分析设置',setup?.label||'待核对']
  ]));
  const valid=planned&&rows.length>0&&proof&&confirmationProof(groupProof)&&destinationReady&&setup
   &&Number.isSafeInteger(status.draft_revision)&&confirmationProof(status.snapshot_id);
  const info=el('p',null,'status-note notice');
  info.setAttribute('role','status');
  const actions=el('div',null,'queue-actions');
  const submit=button(planned&&rows.length?'确认安排 '+fmt(rows.length)+' 项':'确认安排分析','primary');
  const retry=button('重新核对','quiet-button');
  submit.disabled=!valid||batch?.can_submit!==true;
  info.textContent=!submit.disabled&&status.platform_hold_present===true?'网盘已暂停。可以先保存安排，恢复后继续办理。':
   typeof batch?.message==='string'&&batch.message.trim()?batch.message:submit.disabled?'本次安排暂不能提交，请重新核对。':'';
  retry.hidden=!submit.disabled;
  let uncertain=false;
  retry.addEventListener('click',async()=>{
   if(!current()||retry.disabled)return;
   if(!uncertain){await reopen();return;}
   retry.disabled=true;
   try{
    const result=await read();
    const known=result.analysis_batch;
    if(known?.proof===proof&&acquisitionGroupId.test(known.existing_group_id||'')){
     await openGroup(known.existing_group_id);
     return;
    }
    if(current())info.textContent='尚未查到本次安排，请继续核对原结果。';
   }catch{
    if(current())info.textContent='本次安排结果暂不可读，请继续核对。';
   }finally{if(current())retry.disabled=false;}
  });
  submit.addEventListener('click',async()=>{
   if(!current()||submit.disabled)return;
   submit.disabled=true;
   try{
    const saved=await api('/api/confirm',{analysis_batch:true,expected_batch:proof,grouped:true,order_mode:'strict',
     transport_first:true,revision:status.draft_revision,snapshot_id:status.snapshot_id,expected_destination:destination.proof,
     expected_analysis:setup.proof,expected_group:groupProof});
    if(!acquisitionGroupId.test(saved?.group_id||'')||!Array.isArray(saved.items))throw new Error('Missing group');
    await openGroup(saved.group_id,saved);
   }catch(error){
    if(!current())return;
    uncertain=!Number.isInteger(error.status)||error.status>=500;
    retry.textContent=uncertain?'核对安排结果':'重新核对';
    retry.hidden=false;
    info.textContent=uncertain?'本次安排结果尚未确认。请核对原结果。':
     typeof error.userMessage==='string'&&error.userMessage?error.userMessage:'安排条件已变化，请重新核对。';
   }
  });
  actions.append(submit,retry);
  box.replaceChildren(ordered,settings,info,actions);
 }catch{
  if(!current())return;
  const retry=button('重新核对','quiet-button');
  retry.addEventListener('click',()=>void reopen());
  box.replaceChildren(el('p','暂时无法读取批量安排。','status-note notice'),retry);
 }
}
async function preconfirmPanel(savedRequest,{analysisBatch=false}={}){
 if(analysisBatch)return preconfirmAnalysisBatch();
 const k=++reviewSeq,box=$('preconfirm-body');
 $('preconfirmation-title').textContent=savedRequest?'批次进度':'核对转存';
 box.replaceChildren(el('p','加载中…','status-note'));openDialog('preconfirmation');
 try{
  const status=savedRequest?{ordered_items:[],recovery_available:true}:await api('/api/preconfirmation');
  if(k!==reviewSeq||!$('preconfirmation').open)return;
  box.replaceChildren();
  if(!savedRequest&&!status.ordered_items.length){box.append(el('p','先选择要转存的资料。','status-note'));return;}

  const order=progressSection('本次按清单顺序办理'),items=el('ol',null,'queued-review');
  const orderedRows=[];
  for(const p of status.ordered_items){
   const item=el('li',null);
   item.append(el('span',p.title||'待核对的资料'));
   const reason=p.reasons?.includes('STALE_VERSION')?'资料已变更，请重新选择':
    p.reasons?.includes('SOURCE_SCOPE_AND_TOTAL_BYTES_UNVERIFIED')?'资料范围待核实':'';
   if(reason)item.append(el('p',reason,'queued-review-note'));
   items.append(item);
   orderedRows.push(item);
  }
  order.append(items);

  const checks=el('section',null,'progress-section');
  const destination=status.destination;
  const destinationReady=usableTransferDestination(destination);
  const locations=progressSection('保存位置');
  if(destinationReady){
   locations.append(factTable([['百度网盘文件夹',destination.cloud_parent],['本机收件目录',destination.local_root]]));
  }else{
   const settings=el('a','查看保存位置设置','detail-link');settings.href='/control#control-paths';
   locations.append(el('p','请先核对保存位置。','status-note'),settings);
  }
  if(!savedRequest&&counted(status.actual_remaining_bytes)){
   checks.append(factTable([['网盘可用空间',showSize(status.actual_remaining_bytes)]]));
  }
  const state=el('div');
  const readNotice=el('p',null,'status-note notice');readNotice.setAttribute('role','status');readNotice.hidden=true;
  const selectable=p=>!p.reasons?.includes('STALE_VERSION')&&!p.reasons?.includes('NOT_ELIGIBLE_OR_PRIOR_RESERVATION');
  const groupWindow=status.group_window;
  const groupOffset=Number.isSafeInteger(groupWindow?.offset)&&groupWindow.offset>0?groupWindow.offset:0;
  const groupProof=confirmationProof(groupWindow?.proof)?groupWindow.proof:null;
  const hasAnalysisSetup=Object.hasOwn(status,'analysis_setup');
  const analysisSetup=window.worldanalysisAnalysisPriority?.verifiedSetup?.(status.analysis_setup);
  const analysis=progressSection('分析设置');
  analysis.append(el('p',analysisSetup?.label||'分析设置暂不可核对。','status-note'));
  let savedGroup=acquisitionGroupId.test(status.saved_group_id||'')?status.saved_group_id:null;
  const groupItems=Array.isArray(groupWindow?.resource_version_ids)
   ?status.ordered_items.slice(groupOffset,groupOffset+groupWindow.resource_version_ids.length)
   :Number.isSafeInteger(status.maximum_group_items)&&status.maximum_group_items>0
    ?status.ordered_items.slice(0,status.maximum_group_items):[];
  const available=!groupOffset&&destinationReady&&status.request_available&&status.ordered_items.length<=status.maximum_request_items
    &&status.ordered_items.every(selectable);
  const groupMatches=!groupWindow||(groupProof&&groupItems.length===groupWindow.resource_version_ids?.length
   &&groupItems.every((item,index)=>item.resource_version_id===groupWindow.resource_version_ids[index]));
  const groupAvailable=destinationReady&&status.request_available&&groupItems.length>0&&groupMatches&&groupItems.every(selectable);
  const strategyRow=el('div',null,'queue-actions');
  const strategy=el('select');
  strategy.id='acquisition-strategy';
  const strategyLabel=el('label','办理范围');
  strategyLabel.htmlFor=strategy.id;
  const groupedOption=el('option','先办理本组 '+groupItems.length+' 项');
  groupedOption.value='grouped';groupedOption.disabled=!groupAvailable;
  const allOption=el('option','办理清单全部 '+status.ordered_items.length+' 项');
  allOption.value='all';allOption.disabled=!available;
  strategy.append(groupedOption,allOption);
  strategy.value=groupAvailable||groupOffset?'grouped':'all';
  strategyRow.append(strategyLabel,strategy);
  strategyRow.hidden=Boolean(savedRequest||savedGroup)||!groupAvailable||!available||groupItems.length===status.ordered_items.length;
  const plan=el('p',null,'status-note');
  const confirm=el('button','保存并制作教材','primary');confirm.type='button';confirm.disabled=!available;
  confirm.hidden=Boolean(savedRequest);
  const refresh=el('button','刷新核对状态','quiet-button');
  refresh.type='button';refresh.hidden=!savedRequest;
  let statusRead=0,requestId=savedRequest,shownStatus;
  let readFailed=false,reading=false,followsStatus=false;
  let submitting=false,outcomeUnknown=false,resumable=false,previewChanged=false,submittedGroupProof=null;
  let recoveryChecked=!status.recovery_available||Boolean(savedGroup||savedRequest);
  const usesGroupAnalysisSetup=()=>hasAnalysisSetup&&strategy.value==='grouped'&&!savedGroup&&!requestId;
  function updatePlan(){
   const grouped=Boolean(savedGroup)||strategy.value==='grouped';
   const analysisUnavailable=usesGroupAnalysisSetup()&&!analysisSetup;
   const leave=grouped?status.ordered_items.length-groupOffset-groupItems.length:0;
   for(const [index,item] of orderedRows.entries())item.hidden=grouped&&(index<groupOffset||index>=groupOffset+groupItems.length);
   plan.textContent=grouped?(groupOffset?'本组继续办理 ':'本组办理清单前 ')+groupItems.length+' 项。'+(leave?'其他资料留在清单。':''):
    '本次办理清单全部 '+status.ordered_items.length+' 项。';
   plan.hidden=Boolean(savedRequest||requestId);
   locations.hidden=Boolean(savedRequest||requestId||savedGroup);
   analysis.hidden=!usesGroupAnalysisSetup()||!recoveryChecked;
   if(!previewChanged&&!outcomeUnknown&&!readFailed&&!requestId){
    refresh.hidden=!analysisUnavailable||!recoveryChecked;
    if(analysisUnavailable)refresh.textContent='重新核对分析设置';
   }
   strategy.disabled=submitting||outcomeUnknown||previewChanged||Boolean(savedGroup||requestId)||!recoveryChecked;
   confirm.textContent=resumable?'恢复原申请':savedGroup?'查看本组进度':'保存并制作教材';
   confirm.disabled=submitting||outcomeUnknown||previewChanged||readFailed||analysisUnavailable||!recoveryChecked
    ||(!resumable&&!savedGroup&&(grouped?!groupAvailable:!available));
  }
  strategy.addEventListener('change',updatePlan);
  updatePlan();
  const controller=new AbortController();
  const current=()=>k===reviewSeq&&!controller.signal.aborted&&$('preconfirmation').open;
  const poll=visibleProgressPoll(controller.signal,()=>current()&&!reading&&followsStatus,()=>refreshStatus().catch(showReadError));
  $('preconfirmation').addEventListener('close',()=>controller.abort(),{once:true});
  function showReadError(){
   if(!current())return;
   if(shownStatus===undefined)state.replaceChildren();
   readNotice.textContent=shownStatus===undefined?'暂时无法读取批次状态，请重试。':'当前状态暂不可读，仍显示上次读回的记录。';
   readNotice.hidden=false;
   state.classList.add('batch-stale');
   refresh.hidden=false;
   readFailed=true;
   updatePlan();
  }
  async function refreshStatus(){
   if(!current())return;
   poll.cancel();
   const read=++statusRead;
   reading=true;
   try{return await readStatus(read);}
   finally{
    if(read===statusRead){
     reading=false;
     poll.schedule();
    }
   }
  }
  async function readStatus(read){
   if(outcomeUnknown){
    const fresh=await api('/api/preconfirmation',undefined,{signal:controller.signal});
    if(read!==statusRead||k!==reviewSeq||!$('preconfirmation').open)return;
    if(fresh.draft_revision!==status.draft_revision||fresh.snapshot_id!==status.snapshot_id)throw new Error('Draft changed');
    const matching=Array.isArray(fresh.group_window?.saved)
     ?fresh.group_window.saved.find(group=>group.proof===submittedGroupProof):null;
    const recoveredGroup=submittedGroupProof?matching?.group_id:fresh.saved_group_id;
    if(acquisitionGroupId.test(recoveredGroup||'')){
     savedGroup=recoveredGroup;
     rememberAcquisition('group',savedGroup);
     return acquisitionGroupPanel(savedGroup);
    }
    if(submittedGroupProof){
     readNotice.textContent='尚未查到此次提交结果。请继续检查原申请。';
     readNotice.hidden=false;
     return;
    }
   }
   const query=requestId?'request_id='+encodeURIComponent(requestId):'order_mode=recover';
   let reply;
   try{
    reply=await api('/api/confirm?'+query,undefined,{signal:controller.signal});
   }catch(error){
    if(read!==statusRead||k!==reviewSeq||!$('preconfirmation').open)return;
    throw error;
   }
   if(read!==statusRead||k!==reviewSeq||!$('preconfirmation').open)return;
   if(!reply||typeof reply!=='object'||(requestId&&reply.request_id!==requestId))throw new Error('Unexpected batch');
   readFailed=false;
   followsStatus=false;
   recoveryChecked=true;
   readNotice.hidden=true;
   state.classList.remove('batch-stale');
   if(reply.request_id){
    if(!savedRequest&&reply.draft_revision!==status.draft_revision){
     confirm.hidden=true;
     state.replaceChildren(el('p','清单已变更，请重新打开转存页面。','status-note'));
     return reply;
    }
    requestId=reply.request_id;
    if(outcomeUnknown)rememberAcquisition('batch',requestId);
    outcomeUnknown=false;
    const current=JSON.stringify(reply,(key,value)=>key==='free_bytes'?undefined:value);
    if(current!==shownStatus){
     renderTransferRequest(state,reply,refreshStatus);
     shownStatus=current;
    }
    resumable=!savedRequest&&reply.order_mode==='strict'&&reply.state==='scope_submission_incomplete';
    confirm.hidden=!resumable;
    strategyRow.hidden=true;
    refresh.hidden=false;
    followsStatus=transferInProgress(reply);
   }
   if(outcomeUnknown&&!reply.request_id){
    readNotice.textContent='尚未查到此次提交结果。请继续检查原申请。';
    readNotice.hidden=false;
   }
   updatePlan();
   return reply;
  }
  refresh.addEventListener('click',async()=>{
   if(previewChanged||(usesGroupAnalysisSetup()&&!analysisSetup)){
    controller.abort();
    await preconfirmPanel();
    return;
   }
   refresh.disabled=true;
   try{await refreshStatus();}
   catch{showReadError();}
   finally{refresh.disabled=false;}
  });
  if(!savedRequest&&!groupAvailable&&!savedGroup&&status.ordered_items.length>status.maximum_request_items){
   state.append(el('p','每次最多核对 '+fmt(status.maximum_request_items)+' 项。','status-note'));
  }
  confirm.addEventListener('click',async()=>{
   if(confirm.disabled)return;
   if(savedGroup){rememberAcquisition('group',savedGroup);await acquisitionGroupPanel(savedGroup);return;}
   const grouped=!resumable&&strategy.value==='grouped';
   const analysisProof=grouped&&usesGroupAnalysisSetup()?analysisSetup?.proof:null;
   submittedGroupProof=grouped?groupProof:null;
   submitting=true;
   updatePlan();
   try{
    const saved=await api('/api/confirm',{
     revision:status.draft_revision,snapshot_id:status.snapshot_id,order_mode:'strict',transport_first:true,
     ...(resumable?{}:{expected_destination:destination.proof}),
     ...(analysisProof?{expected_analysis:analysisProof}:{}),
     ...(grouped?{grouped:true,...(groupProof?{expected_group:groupProof}:{})}:{})
    });
    if(grouped){
     if(!acquisitionGroupId.test(saved?.group_id||'')||!Array.isArray(saved.items))throw new Error('Missing group');
     if(k===reviewSeq&&$('preconfirmation').open){
      rememberAcquisition('group',saved.group_id);
      await acquisitionGroupPanel(saved.group_id,saved);
     }
     return;
    }
    if(!saved?.request_id)throw new Error('Missing batch');
    if(resumable&&requestId!==saved.request_id)throw new Error('Unexpected batch');
    requestId=saved.request_id;
    confirm.hidden=true;
    refresh.hidden=false;
    if(k===reviewSeq&&$('preconfirmation').open){
     rememberAcquisition('batch',requestId);
     await refreshStatus().catch(showReadError);
    }
   }catch(error){
    if(k===reviewSeq&&$('preconfirmation').open){
     const reasons={
      destination_changed:['保存位置已变化或暂不可用，请重新核对。','重新核对保存位置'],
      group_window_changed:['本组办理范围已变化，请重新核对。','重新核对本组'],
      analysis_setup_changed:['分析设置已变化或暂不可用，请重新核对。','重新核对分析设置']
     };
     const change=Object.hasOwn(reasons,error.reason)?reasons[error.reason]:null;
     previewChanged=Boolean(change);
     outcomeUnknown=!Number.isInteger(error.status)||error.status>=500;
     readNotice.textContent=change?.[0]||
      (outcomeUnknown?'上次提交结果还未确认，请检查原申请。':selectionFailure(error));
     readNotice.hidden=false;
     refresh.hidden=!(outcomeUnknown||previewChanged);
     if(change)refresh.textContent=change[1];
    }
   }finally{
    submitting=false;
    updatePlan();
   }
  });
  checks.append(readNotice,state,confirm,refresh);
  if(!savedRequest)box.append(strategyRow,plan,order,locations,analysis);
  box.append(checks);
  if(status.recovery_available&&!savedGroup)await refreshStatus().catch(showReadError);
 }catch{if(k===reviewSeq&&$('preconfirmation').open)box.replaceChildren(el('p','未能加载转存信息，请重试。','status-note notice'));}
}
$('preconfirm-open').addEventListener('click',()=>void preconfirmPanel());$('preconfirm-close').addEventListener('click',()=>closeDialog($('preconfirmation')));
const savedAcquisition=new URLSearchParams(location.search);
const savedBatchRequest=savedAcquisition.get('batch'),savedGroupRequest=savedAcquisition.get('group');
if(acquisitionGroupId.test(savedGroupRequest||''))void acquisitionGroupPanel(savedGroupRequest);
else if(/^transfer-[a-f0-9]{40}$/.test(savedBatchRequest||''))void preconfirmPanel(savedBatchRequest);
