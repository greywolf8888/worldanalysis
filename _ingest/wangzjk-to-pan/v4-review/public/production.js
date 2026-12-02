'use strict';
const progressLabels={
 analysis:{queued:'待分析',in_progress:'分析中',awaiting_acceptance:'待验收',awaiting_originals:'待原件',same_source_reuse:'同源复用',archive_only:'留档',completed:'已分析',completed_received_scope:'已分析实收资料',awaiting_re_review:'待复验'},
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
 const active=['in_progress','awaiting_acceptance','awaiting_re_review'].includes(p.analysis_state)?progressLabels.analysis[p.analysis_state]:'';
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
 const link=textbook(p);if(link)actions.append(link);
 const priority=!p.display_only&&typeof analysisLocalAction==='function'?analysisLocalAction(p):null;
 if(priority)actions.append(priority);
 if(actions.children.length)section.append(actions);
 if(p.analysis_state==='awaiting_originals'){
  section.append(el('p','取得同版原件后继续。','status-note'));
  for(const event of [batchEvent('领取',p.claimed_at),batchEvent('待原件登记',p.phase_updated_at)])if(event)section.append(event);
  const open=p.resource_open;
  if(typeof open?.request_id==='string'&&Number.isSafeInteger(open.item_rank)){
   section.append(locationAction('打开资源说明','资源说明暂时不可用，请刷新后再试。',open,open,'resource'));
  }
 }
 return section;
}
function currentProject(summary){
 const section=progressSection('当前项目');
 if(summary.current_production)section.append(projectState(summary.current_production));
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
function preservationStatus(preservation,cleanup){
 const section=progressSection('保存与清理');
 const localFacts=factTable([
  ['待核对的本地副本',preservation?.cleanup_states?.candidate_present>0?preservation.cleanup_states.candidate_present:null],
  ['已清理的本地副本',preservation?.cleanup_states?.removed>0?preservation.cleanup_states.removed:null],
  ['清理后已确认可读',preservation?.verified_post_cleanup_reopens>0?preservation.verified_post_cleanup_reopens:null]
 ]);
 if(localFacts.children.length){
  const local=el('div',null,'cleanup-group');
  local.append(localFacts);
  section.append(local);
 }
 const cloud=el('div',null,'cleanup-group');
 const cloudFacts=factTable([['待确认的网盘副本',cleanup?.sync_state==='live'&&cleanup.new_delete_candidates>0?cleanup.new_delete_candidates:null]]);
 if(cloudFacts.children.length)cloud.append(cloudFacts);
 if(cleanup?.historic_exact_recycled>0){
  const history=el('details');
  history.append(el('summary','网盘历史回收'),el('p',fmt(cleanup.historic_exact_recycled)+' 个已核实的历史回收记录。','status-note'));
  cloud.append(history);
 }
 if(cloud.children.length)section.append(cloud);
 return section;
}
let productionReader;
function readProductionPanel(title){
 productionReader?.abort();
 const reader=new AbortController();
 productionReader=reader;
 $('local-title').textContent=title;
 $('local-body').replaceChildren(el('p','加载中…','status-note'));
 openDialog('local-status');
 return reader;
}
function canRenderProduction(reader){
 return !reader.signal.aborted&&productionReader===reader&&$('local-status').open;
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
 return projectPageAvailable(page)||(page?.sync_state==='pending_sync'&&page.display_only===true
  &&datedTextbookPage(page)&&Array.isArray(page.items)&&Number.isSafeInteger(page.count)&&page.count>=0);
}
function readonlyTextbookPage(page){
 return textbookPageAvailable(page)&&datedTextbookPage(page)
  ?{...page,sync_state:'pending_sync',display_only:true}:null;
}
function textbookReadNotice(page,retry){
 const time=collectionClock.format(Date.parse(page.observed_at));
 return retryNotice('当前读取失败，显示上次核对的教材记录（'+time+'）。恢复读取后可打开教材。',retry);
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
function watchReviewProgress(area,reader){
 let timer, rendered;
 reader.signal.addEventListener('abort',()=>clearTimeout(timer),{once:true});
 async function refresh(){
  let value;
  try{value=await api('/api/local-status?view=run',undefined,{signal:reader.signal});}catch{}
  if(!canRenderProduction(reader))return;
  const seen=Date.parse(value?.updated_at);
  const live=value?.sync_state==='live'&&Array.isArray(value.stages)&&Number.isFinite(seen)
   &&(!lastReadReviewRun||seen>=Date.parse(lastReadReviewRun.updated_at));
  if(live)lastReadReviewRun=value;
  const version=JSON.stringify([Boolean(live),lastReadReviewRun]);
  if(rendered!==version){
   drawReviewProgress(area,lastReadReviewRun,!live);
   rendered=version;
  }
  timer=setTimeout(refresh,3500);
 }
 return refresh();
}
async function localPanel(){
 const reader=readProductionPanel('处理进度'),box=$('local-body');
 const progress=progressSection('本次开发与验收');
 const results=el('div',null);
 progress.append(results);
 box.replaceChildren(progress,el('p','正在读取其他处理记录…','status-note'));
 const firstRead=watchReviewProgress(results,reader);
 const reads=await Promise.allSettled(['/api/local-status','/api/local-projects?page=1','/api/discovery-readiness','/api/cleanup-readiness']
  .map(path=>api(path,undefined,{signal:reader.signal})));
 if(!canRenderProduction(reader))return;
 const [summary,projects,discovery,cleanup]=reads.map(reply=>reply.status==='fulfilled'?reply.value:null);
 const local=projectPageAvailable(projects);
 const summaryReady=summary&&['live','partial'].includes(summary.sync_state);
 const sections=[];
 if(summaryReady)sections.push(currentProject(summary));
 if(local)sections.push(localProjects(summaryReady?summary:null,projects));
 if(discovery)sections.push(collectionStatus(discovery));
 const preservation=preservationStatus(summaryReady?summary.local_preservation:null,cleanup);
 if(preservation.children.length>1)sections.push(preservation);
 const partial=reads.some(reply=>reply.status==='rejected')||!local||!summaryReady||summary?.sync_state==='partial'||projects?.sync_state==='partial';
 if(partial)sections.unshift(retryNotice(sections.length?'部分记录暂不可核实。':'处理记录暂不可读。',()=>void localPanel()));
 box.replaceChildren(...sections,progress);
 await firstRead;
}
let lastTextbookPage;
function renderTextbookPage(box,data){
 box.replaceChildren();
 if(!textbookPageAvailable(data)){
  box.append(retryNotice('教材记录暂不可读。',()=>void textbookPanel()));
  return;
 }
 lastTextbookPage=data;
 if(data.sync_state==='partial')box.append(retryNotice('部分教材记录待核实。',()=>void textbookPanel()));
 const overviews=el('div',null,'project-actions');
 const sources=Array.isArray(data.overviews)?data.overviews:[];
 for(const overview of sources){
  if(!overview||typeof overview.title!=='string')continue;
  const label=sources.length===1?'在 Obsidian 打开总览':overview.title.replace(/^\d+_/,'')+'总览';
  const link=textbook({...overview,display_only:data.display_only===true},label);
  if(link)overviews.append(link);
 }
 if(overviews.children.length)box.append(overviews);
 if(data.count){
  const list=el('div',null,'local-project-list');box.append(list);
  localPage(list,data,'/api/textbooks',result=>renderTextbookPage(box,result));
 }
 else if(data.display_only)box.append(textbookReadNotice(data,()=>void textbookPanel()));
 else if(data.sync_state==='live')box.append(el('p','暂无可打开的教材。','status-note'));
}
async function textbookPanel(){
 const reader=readProductionPanel('我的教材'),box=$('local-body');
 try{
  const data=await api('/api/textbooks?page=1',undefined,{signal:reader.signal});
  if(!canRenderProduction(reader))return;
  renderTextbookPage(box,textbookPageAvailable(data)?data:readonlyTextbookPage(lastTextbookPage));
 }catch{
  if(canRenderProduction(reader))renderTextbookPage(box,readonlyTextbookPage(lastTextbookPage));
 }
}
function localPage(area,page,endpoint='/api/local-projects',onPage){
 const body=el('div',null),controls=el('div',null,'actions local-project-controls');
 const signal=productionReader?.signal;
 let request=0;
 function draw(p,i){
  const notices=el('div');
  body.replaceChildren(notices,...p.items.filter(Boolean).map(item=>{
   const x=p.display_only?{...item,display_only:true}:item;
   const detail=el('details',null,'local-project'),state=projectStatus(x);
   const heading=el('summary',null);
   heading.append(el('span',x.title||'本地项目','local-project-title'));
   if(state)heading.append(el('span',state,'local-project-state'));
   detail.append(heading,projectState(x,false,state));return detail;
  }));
  const prev=button('上一页'),next=button('下一页');
  prev.disabled=i<=1;next.disabled=i*16>=p.count;
  async function load(j){
   const k=++request;
   notices.replaceChildren();prev.disabled=next.disabled=true;
   try{
    const result=await api(endpoint+'?page='+j,undefined,{signal});
    if(!(endpoint==='/api/textbooks'?textbookPageAvailable(result):projectPageAvailable(result)))throw new Error();
    if(k===request&&area.isConnected&&!signal?.aborted&&$('local-status').open){
     if(onPage)onPage({...result,page:j});else draw(result,j);
    }
   }catch{
    if(k!==request||!area.isConnected||signal?.aborted||!$('local-status').open)return;
    if(endpoint==='/api/textbooks'&&readonlyTextbookPage(p)){
     const previous={...readonlyTextbookPage(p),page:i};
     if(onPage)onPage(previous);else draw(previous,i);
     return;
    }
    prev.disabled=i<=1;next.disabled=i*16>=p.count;
    notices.replaceChildren(retryNotice('这一页暂不可读。',()=>void load(j)));
   }
  }
  if(p.display_only)notices.append(textbookReadNotice(p,()=>void load(i)));
  prev.addEventListener('click',()=>void load(i-1));next.addEventListener('click',()=>void load(i+1));
  if(p.count>16||i>1)controls.replaceChildren(prev,el('span','第 '+i+' 页','muted'),next);
  else controls.replaceChildren();
 }
 area.append(body,controls);draw(page,Number.isSafeInteger(page.page)&&page.page>0?page.page:1);
}
let reviewSeq=0;
let locallyChosenTransferOrder=false;
$('mode').addEventListener('change',()=>{locallyChosenTransferOrder=true;});
function awaitingStrictDelivery(result){
 return result.state==='execution_response_received'&&result.order_mode==='strict'
  &&Number.isInteger(result.active_item_rank)&&result.active_item_rank>=1&&result.active_item_rank<=result.item_count
  &&result.download?.state==='verified';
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
  const details=[phase];
  if(project.scope==='core_missing')details.push('核心待补');
  if(project.scope==='support_missing')details.push('配套待补');
  if(['download','partial','download_review'].includes(project.phase)){
   const facts=downloadFacts(download||project)||downloadFacts({verified_files:project.folders?.source?.files});
   if(facts)details.push(facts);
  }
  item.append(el('p',details.join(' · '),'status-note'));
  const events=[batchEvent('领取',project.claimed_at)];
  if(project.phase==='intake')events.push(batchEvent('实收登记',project.intake_at));
  if(project.phase==='awaiting_originals'){
   events.push(batchEvent('待原件登记',project.phase_updated_at));
   item.append(el('p','取得同版原件后继续。','status-note'));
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
  container.replaceChildren(el('p',verified?'原申请项目均已正式交付。':'原批次已完成交付，部分文件待核实。','status-note'));
  if(verified)container.append(el('p','实收原件 '+fmt(projects.reduce((n,project)=>n+project.folders.source.files,0))+' 件','status-note'));
  renderBatchItems(container,result,expanded);
  return;
 }
 const accessCodes=result.scope_blockers?.access_code_required;
 const unavailableTool=result.scope_blockers?.protected_tool_unavailable;
 const formChecks=result.scope_blockers?.share_form_unverified;
 const scopeProgress=result.scope_progress;
 const states={
  await_dsh_scope:'申请已保存，等待送达专用 DSH。',
  scope_submission_incomplete:'申请已保存，核对任务待恢复。',
  notification_accepted:'核对任务已送达专用 DSH，等待结果回传。',
  reconcile_required:'通知结果待对账。请核对专用 DSH 的原任务。',
  scope_response_received:'已收到 DSH 核对结果，请在本机核对并确认。',
  scope_response_expired:'本次范围核对已过期。',
  scope_needs_followup:unavailableTool?'专用 DSH 暂时无法使用提取码工具。重开专用 DSH 后继续核对原申请。':
   formChecks?formChecks+' 项分享已打开，提取码表单待核对。':
   scopeProgress?.target_listing_unconfirmed?'接收目录的同名情况待完整核对，可沿原申请继续。':
   scopeProgress?.cloud_capacity_elastic&&scopeProgress?.cloud_capacity_ready!==true?'等待核实官方网盘当前可用空间。网盘已满时，保留已完成项目并暂停后续转存。':
   scopeProgress?.whole_folder_size_missing&&!scopeProgress?.cloud_capacity_elastic?'已核对项目母文件夹，等待同版整项容量依据。':
   result.scope_project_folder_refresh?'母文件夹的容量核对已过期，可沿原申请更新。':
   scopeProgress?.project_folder_verified?'母文件夹已核对，请查看整项转存条件。':
   scopeProgress?.project_folder_only?'分享已打开，可按原申请核对项目母文件夹。':
   accessCodes?accessCodes+' 项分享需要提取码，等待 DSH 核对。':'资料范围尚未核实，请查看 DSH 的核对结果。',
  authorized_for_dsh:'已确认，等待正式任务派发。',
  project_folder_authorized:'已确认母文件夹，等待正式任务派发。',
  execution_notification_accepted:'正式任务已送达专用 DSH，等待实际转存结果。',
  execution_blocked_before_save:'专用 DSH 的正式执行入口待恢复，本项未发起转存。',
  execution_scope_blocked:'本项在转存前校验时停止，未发起转存。请沿原任务核对。',
  execution_reconcile_required:'正式任务结果待对账，请沿原操作核实。',
  authorization_expired:'本次确认已过期，请核对原任务的执行结果和授权。',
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
 const next=result.scope_reconcile_available?['reconcile_readback','核对原任务回执']:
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
  container.append(copy);
 }
 container.append(actionError);
}
const acquisitionGroupId=/^acquisition-group-[a-f0-9]{40}$/;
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
 const section=progressSection(downloadPaused?'本组下载已暂停':Object.hasOwn(acquisitionGroupStates,report.state)?acquisitionGroupStates[report.state]:'本组待核实');
 const counts=factTable([['已转存',report.transferred_count],['已实收',report.received_count],['已交付',report.delivered_count]]);
 if(counts.children.length)section.append(counts);
 const list=el('ol',null,'queued-review');
 for(const [index,entry] of report.items.entries()){
  const row=el('li');
  const status=entry.continuation_paused===true?'接续已暂停':Object.hasOwn(acquisitionItemStates,entry.state)?acquisitionItemStates[entry.state]:'待核实';
  row.append(el('strong',entry.title||'第 '+(index+1)+' 项'),el('p',status,'status-note'));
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
 let timer,last=initial;
 const controller=new AbortController();
 $('preconfirmation').addEventListener('close',()=>{clearTimeout(timer);controller.abort();},{once:true});
 if(last)display.replaceChildren(renderAcquisitionGroup(last));
 else note.textContent='正在读取本组进度…';
 function current(){return k===reviewSeq&&!controller.signal.aborted&&$('preconfirmation').open;}
 async function read(){
  clearTimeout(timer);
  if(!current())return;
  refresh.disabled=true;
  try{
   const report=await api('/api/confirm?group_id='+groupId,undefined,{signal:controller.signal});
   if(!current())return;
   if(report.group_id!==groupId||!Array.isArray(report.items))throw new Error('Unexpected group');
   last=report;
   note.textContent='';
   display.replaceChildren(renderAcquisitionGroup(report));
  }catch{
   if(!current())return;
   note.textContent=last?'本组进度暂不可读，仍显示上次读回的记录。':'本组进度暂不可读，请重试。';
  }finally{
   if(current()){
    refresh.disabled=false;
    if(last?.state!=='projects_delivered')timer=setTimeout(read,4000);
   }
  }
 }
 refresh.addEventListener('click',read);
 await read();
}
async function preconfirmPanel(savedRequest){
 const k=++reviewSeq,box=$('preconfirm-body');
 $('preconfirmation-title').textContent=savedRequest?'批次进度':'核对转存';
 box.replaceChildren(el('p','加载中…','status-note'));openDialog('preconfirmation');
 try{
  const status=savedRequest?{ordered_items:[],recovery_available:true}:await api('/api/preconfirmation');
  if(k!==reviewSeq||!$('preconfirmation').open)return;
  box.replaceChildren();
  if(!savedRequest&&!status.ordered_items.length){box.append(el('p','先选择要转存的资料。','status-note'));return;}

  const order=progressSection('转存顺序'),items=el('ol',null,'queued-review');
  for(const p of status.ordered_items){
   const item=el('li',null);
   item.append(el('span',p.title||'待核对的资料'));
   const reason=p.reasons?.includes('STALE_VERSION')?'资料已变更，请重新选择':
    p.reasons?.includes('SOURCE_SCOPE_AND_TOTAL_BYTES_UNVERIFIED')?'资料范围待核实':'';
   if(reason)item.append(el('p',reason,'queued-review-note'));
   items.append(item);
  }
  order.append(items);

  const checks=el('section',null,'progress-section');
  if(!savedRequest&&counted(status.actual_remaining_bytes)){
   checks.append(factTable([['网盘可用空间',showSize(status.actual_remaining_bytes)]]));
  }
  const state=el('div');
  const readNotice=el('p',null,'status-note notice');readNotice.setAttribute('role','status');readNotice.hidden=true;
  let checkedMode=$('mode').value;
  let recoverOrder=!savedRequest&&!locallyChosenTransferOrder;
  const selectable=p=>!p.reasons?.includes('STALE_VERSION')&&!p.reasons?.includes('NOT_ELIGIBLE_OR_PRIOR_RESERVATION');
  const available=status.request_available&&status.ordered_items.length<=status.maximum_request_items
    &&status.ordered_items.every(selectable);
  const savedGroup=acquisitionGroupId.test(status.saved_group_id||'')?status.saved_group_id:null;
  const groupItems=status.maximum_group_items===2?status.ordered_items.slice(0,2):[];
  const groupAvailable=savedGroup||status.request_available&&groupItems.length>0&&groupItems.every(selectable);
  const confirm=el('button','保存并制作教材','primary');confirm.type='button';confirm.disabled=!available;
  confirm.hidden=Boolean(savedRequest);
  const group=button(savedGroup?'查看本组进度':'先转存本组，再下载','quiet-button');
  group.disabled=!groupAvailable;
  group.hidden=Boolean(savedRequest)||!groupItems.length;
  const refresh=el('button','刷新核对状态','quiet-button');
  refresh.type='button';refresh.hidden=!savedRequest;
  let statusTimer,statusRead=0,requestId=savedRequest,shownStatus,deliveryRank,deliveryDeadline;
  const controller=new AbortController();
  $('preconfirmation').addEventListener('close',()=>{clearTimeout(statusTimer);controller.abort();},{once:true});
  function showReadError(){
   if(k!==reviewSeq||!$('preconfirmation').open)return;
   if(shownStatus===undefined)state.replaceChildren();
   readNotice.textContent=shownStatus===undefined?'暂时无法读取批次状态，请重试。':'当前状态暂不可读，仍显示上次读回的记录。';
   readNotice.hidden=false;
   state.classList.add('batch-stale');
   refresh.hidden=false;
  }
  async function refreshStatus(){
   clearTimeout(statusTimer);
   if(k!==reviewSeq||!$('preconfirmation').open)return;
   const read=++statusRead;
   const query=requestId?'request_id='+encodeURIComponent(requestId):
    'order_mode='+encodeURIComponent(recoverOrder?'recover':checkedMode);
   let reply;
   try{
    reply=await api('/api/confirm?'+query,undefined,{signal:controller.signal});
   }catch(error){
    if(read!==statusRead||k!==reviewSeq||!$('preconfirmation').open)return;
    throw error;
   }
   if(read!==statusRead||k!==reviewSeq||!$('preconfirmation').open)return;
   if(!reply||typeof reply!=='object'||(requestId&&reply.request_id!==requestId))throw new Error('Unexpected batch');
   readNotice.hidden=true;
   state.classList.remove('batch-stale');
   if(reply.request_id){
    if(!savedRequest&&reply.draft_revision!==status.draft_revision){
     confirm.hidden=true;
     state.replaceChildren(el('p','清单已变更，请重新打开转存页面。','status-note'));
     return reply;
    }
    if(recoverOrder&&['strict','ready_ordered'].includes(reply.order_mode)){
     checkedMode=reply.order_mode;$('mode').value=checkedMode;recoverOrder=false;
    }
    requestId=reply.request_id;
    const current=JSON.stringify(reply,(key,value)=>key==='free_bytes'?undefined:value);
    if(current!==shownStatus){
     renderTransferRequest(state,reply,refreshStatus);
     shownStatus=current;
    }
    confirm.hidden=Boolean(savedRequest)||reply.state!=='scope_submission_incomplete';
    refresh.hidden=false;
    const waiting=awaitingStrictDelivery(reply);
    if(waiting&&deliveryRank!==reply.active_item_rank){
     deliveryRank=reply.active_item_rank;
     deliveryDeadline=Date.now()+20*60*1000;
    }else if(!waiting){
     deliveryRank=undefined;
    }
    const active=reply.desktop_busy||['scope_submission_incomplete','await_dsh_scope','notification_accepted','execution_notification_accepted'].includes(reply.state);
    const delay=active?4000:waiting&&Date.now()<deliveryDeadline?20000:0;
    if(delay){
     statusTimer=setTimeout(()=>void refreshStatus().catch(showReadError),delay);
    }
   }
   return reply;
  }
  refresh.addEventListener('click',async()=>{
   refresh.disabled=true;
   try{await refreshStatus();}
   catch{showReadError();}
   finally{refresh.disabled=false;}
  });
  if(!savedRequest&&status.ordered_items.length>status.maximum_request_items){
   state.append(el('p','每次最多核对 '+fmt(status.maximum_request_items)+' 项。','status-note'));
  }
  confirm.addEventListener('click',async()=>{
   confirm.disabled=true;group.disabled=true;
   try{
    recoverOrder=false;
    const saved=await api('/api/confirm',{
     revision:status.draft_revision,snapshot_id:status.snapshot_id,order_mode:'strict',transport_first:true
    });
    if(!saved?.request_id)throw new Error('Missing batch');
    requestId=saved.request_id;
    confirm.hidden=true;
    refresh.hidden=false;
    if(k===reviewSeq&&$('preconfirmation').open)await refreshStatus().catch(showReadError);
   }catch(error){
    if(k===reviewSeq&&$('preconfirmation').open){
     readNotice.textContent=selectionFailure(error);readNotice.hidden=false;
    }
   }finally{confirm.disabled=!available;group.disabled=!groupAvailable;}
  });
  group.addEventListener('click',async()=>{
   if(savedGroup){await acquisitionGroupPanel(savedGroup);return;}
   confirm.disabled=true;group.disabled=true;
   try{
    const saved=await api('/api/confirm',{
     revision:status.draft_revision,snapshot_id:status.snapshot_id,order_mode:'strict',transport_first:true,grouped:true
    });
    if(!acquisitionGroupId.test(saved?.group_id||'')||!Array.isArray(saved.items))throw new Error('Missing group');
    if(k===reviewSeq&&$('preconfirmation').open)await acquisitionGroupPanel(saved.group_id,saved);
   }catch(error){
    if(k===reviewSeq&&$('preconfirmation').open){
     readNotice.textContent=selectionFailure(error);readNotice.hidden=false;
    }
   }finally{
    confirm.disabled=!available;group.disabled=!groupAvailable;
   }
  });
  checks.append(readNotice,state,confirm,refresh);
  if(!group.hidden){
   const groupSelection=el('p',
    '本组办理清单前 '+groupItems.length+' 项。'+(status.ordered_items.length>groupItems.length?'其他资料留在清单。':''),
    'status-note');
   checks.append(groupSelection,group);
  }
  if(!savedRequest)box.append(order);
  box.append(checks);
  if(status.recovery_available)await refreshStatus().catch(showReadError);
 }catch{if(k===reviewSeq&&$('preconfirmation').open)box.replaceChildren(el('p','未能加载转存信息，请重试。','status-note notice'));}
}
$('local-open').addEventListener('click',()=>void localPanel());$('local-close').addEventListener('click',()=>closeDialog($('local-status')));
$('local-status').addEventListener('close',()=>{if(!$('local-status').open)productionReader?.abort();});
$('local-library-open').addEventListener('click',()=>void textbookPanel());
$('preconfirm-open').addEventListener('click',()=>void preconfirmPanel());$('preconfirm-close').addEventListener('click',()=>closeDialog($('preconfirmation')));
const savedAcquisition=new URLSearchParams(location.search);
const savedBatchRequest=savedAcquisition.get('batch'),savedGroupRequest=savedAcquisition.get('group');
if(acquisitionGroupId.test(savedGroupRequest||''))void acquisitionGroupPanel(savedGroupRequest);
else if(/^transfer-[a-f0-9]{40}$/.test(savedBatchRequest||''))void preconfirmPanel(savedBatchRequest);
