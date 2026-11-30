'use strict';
const progressLabels={
 analysis:{queued:'待分析',in_progress:'分析中',awaiting_originals:'待原件',same_source_reuse:'同源复用',archive_only:'留档',completed:'已分析',completed_received_scope:'已分析实收资料',awaiting_re_review:'待复验'},
 acceptance:{historical_same_edition:'已验收',scope_accepted:'实收资料已验收',same_source_reuse:'同源复用',unrecorded:'待验收'},
 textbook:{registered_edition_matches:'可阅读',registered_independent_derivative_matches:'可独立阅读'},
 preservation:{installed_verified:'已独立保存'},
 cleanup:{candidate_present:'指定副本待清理',candidate_identity_unverified:'待核对副本',candidate_missing_unverified:'副本待核实',cleanup_pending_reconciliation:'清理结果待核实',removed:'指定副本已清理'},
 reopened:{verified:'已确认可读',awaiting_reopen:'待检查'},
 receipt:{'已验收':'已验收','已验收（配套待补）':'配套待补','已分析（核心待补）':'核心待补','同源复用':'同源复用','待补原件':'待原件','待处理':'待处理','留档':'留档','处理中':'分析中'}
};
function factTable(entries){
 const dl=el('dl',null,'fact-list');
 for(const [name,value] of entries){
  if(value==null||value==='')continue;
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
 timeZone:'Asia/Singapore',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'
});
function collectionStatus(discovery){
 const section=progressSection('资料采集');
 const run=discovery.public_checkpoint;
 if(run){
  const timestamp=Date.parse(run.observed_at);
  const time=Number.isFinite(timestamp)?collectionClock.format(timestamp):'';
  const failed=Boolean(run.stop_reason);
  section.append(factTable([
   [failed?'最近尝试':'最近采集',time],['累计新增收录',run.new_articles],
   ['公开目录已核对',run.collector==='codex'&&Number.isInteger(run.history_observed)&&Number.isInteger(run.publisher_total)?fmt(run.history_observed)+' / '+fmt(run.publisher_total)+' 项':null],
   ['本次补采图文',run.collector==='codex'?run.details_added:null],
   ['待补图文',!failed&&Number.isInteger(run.day_count)?run.pending_detail_count:null]
  ]));
  if(failed){
   const state=run.stop_reason==='official_publisher_gate'?'来源访问受限。':'本次采集未完成。';
   section.append(el('p',state,'status-note'));
  }
 }
 if(discovery.public_checkpoint_pending_sync||!run)section.append(el('p','采集记录待更新。','status-note'));
 return section;
}
function textbook(p,label='在 Obsidian 打开教材'){
 if(!p||typeof p.obsidian_href!=='string')return null;
 try{
  const u=new URL(p.obsidian_href),path=u.searchParams.get('path')??'';
  if(u.protocol!=='obsidian:'||u.hostname!=='open'||u.pathname!==''||u.hash||[...u.searchParams.keys()].join()!=='path'||!/^G:\/(?:[\s\S]+)\.md$/i.test(path)||path.includes('..'))return null;
  const a=el('a',label,'detail-link');a.href=u.href;a.rel='noreferrer noopener';return a;
 }catch{return null;}
}
const completionLabels = {
 originals: ['原始资料', {core_missing:'核心资料待补',support_missing:'配套资料待补',documented_scope_received:'已核明的资料已收到',awaiting_originals:'待原件'}],
 received_analysis: ['实收内容', {accepted_for_edition:'本版实收内容已核完',queued:'待分析',in_progress:'分析中',awaiting_acceptance:'待验收',received_coverage_missing:'已收资料有遗漏',received_unreadable:'有已收资料无法读取',received_unresolved:'实收内容待核对',received_reported_missing:'请核对已收到的资料'}],
 textbook: ['教材', {received_scope_usable:'可学习已收部分',core_usable:'核心内容可学习',documented_scope_usable:'已核范围可完整学习',historical_readable:'已有同版教材',legacy_entry_pending:'旧版入口，待复核',companions_unavailable:'配套资料无法打开'}],
 cleanup: ['本地原件', {retain_for_core_gap:'有核心资料待补，继续保留',one_copy_needs_authorization_check:'一个副本待确认清理',one_copy_removed:'一个副本已清理'}]
};
function courseCompletionRows(record){
 const facts = record?.course_completion || {};
 return Object.entries(completionLabels).flatMap(([key,[name,labels]]) => {
  const label = labels[facts[key]];
  return typeof label === 'string' ? [[name,label]] : [];
 });
}
function projectState(p,showTitle=true){
 const section=el('div',null,'project-facts');
 if(showTitle&&p.title)section.append(el('h4',p.title,'project-title'));
 const isReuse=p.analysis_state==='same_source_reuse';
 const download=p.download_complete===true?'已下载完整':p.download_complete===false?'尚未下载完整':'';
 const category=typeof p.category==='string'?p.category.replace(/^\d+_/,''):'';
 const scope=['核心待补','配套待补'].includes(p.analysis_scope)?p.analysis_scope:'';
 const acceptance=p.acceptance_state==='unrecorded'&&p.analysis_state!=='in_progress'?'':progressLabels.acceptance[p.acceptance_state];
 const completion=courseCompletionRows(p);
 const productionDay=shortDate(p.production_date?.date||p.production_date);
 const productionQualifier={estimated:'（约，已知最早）',known_earliest:'（已知最早）'}[p.production_date?.certainty]||'';
 section.append(factTable([
  ['分类',category],['本地下载',download],...completion,
  ...(!completion.length?[
   ['分析',progressLabels.analysis[p.analysis_state]],['实收范围',scope],['验收',acceptance],
   ['教材',isReuse?'复用同源教材':progressLabels.textbook[p.textbook_state]]
  ]:[]),
  ['待补资料',p.scope_gaps>0?fmt(p.scope_gaps)+' 项':''],['教材保存',progressLabels.preservation[p.preservation_state]],
  ...(!p.course_completion?.cleanup?[
   ['本地清理',progressLabels.cleanup[p.local_cleanup_state]],['清理后阅读',progressLabels.reopened[p.local_cleanup_reader_state]]
  ]:[]),
  ['分析日期',shortDate(p.analysis_date?.date||p.analysis_date)],['制作日期',productionDay?productionDay+productionQualifier:''],
  ['历史阅读日期',shortDate(p.historical_readback_date)]
 ]));
 const actions=el('div',null,'project-actions');
 const link=textbook(p);if(link)actions.append(link);
 const priority=typeof analysisLocalAction==='function'?analysisLocalAction(p):null;
 if(priority)actions.append(priority);
 if(actions.children.length)section.append(actions);
 return section;
}
function currentProject(summary){
 const section=progressSection('当前项目');
 if(summary.current_production)section.append(projectState(summary.current_production));
 else section.append(el('p',summary.sync_state==='live'?'暂无已核对的在办项目。':'项目进度待更新。','status-note'));
 return section;
}
function localProjects(summary,projects){
 const section=progressSection('本地项目');
 section.append(factTable([['已登记项目',summary.counts.registered_projects],['独立教材',summary.counts.own_textbook_entries]]));
 if(projects.count>0){
  const grouped=el('details',null,'local-projects'),list=el('div',null,'local-project-list');
  grouped.append(el('summary','浏览本地项目'),list);section.append(grouped);
  localPage(list,projects);
 }
 return section;
}
function preservationStatus(preservation,cleanup){
 const section=progressSection('保存与清理');
 if(preservation){
  const local=el('div',null,'cleanup-group');
  local.append(el('h4','本地'),factTable([
   ['独立保存的教材',preservation.installed_verified],
   ['待清理副本',preservation.cleanup_states?(preservation.cleanup_states.candidate_present??0):null],
   ['已清理副本',preservation.cleanup_states?(preservation.cleanup_states.removed??0):null],
   ['清理后已确认可读',preservation.verified_post_cleanup_reopens]
  ]));
  section.append(local);
 }
 const cloud=el('div',null,'cleanup-group');
 cloud.append(el('h4','网盘'),factTable([
  ['曾回收的副本',cleanup.historic_exact_recycled],['可确认清理的副本',cleanup.new_delete_candidates]
 ]));
 section.append(cloud);
 return section;
}
let productionSeq=0;
async function localPanel(){
 $('local-title').textContent='处理进度';
 const k=++productionSeq,box=$('local-body');box.replaceChildren(el('p','加载中…','status-note'));openDialog('local-status');
 try{
  const [summary,cleanup,discovery,projects]=await Promise.all(['/api/local-status','/api/cleanup-readiness','/api/discovery-readiness','/api/local-projects?page=1'].map(path=>api(path)));
  if(k!==productionSeq||!$('local-status').open)return;
  box.replaceChildren(
   collectionStatus(discovery),currentProject(summary),localProjects(summary,projects),
   preservationStatus(summary.local_preservation,cleanup)
  );
  if(summary.sync_state==='partial')box.prepend(el('p','部分本地进度待更新。','status-note'));
  if(summary.sync_state==='pending_sync')box.prepend(el('p','本地进度待同步。','status-note'));
 }catch{if(k===productionSeq&&$('local-status').open)box.replaceChildren(el('p','未能加载处理进度，请重试。','status-note notice'));}
}
async function textbookPanel(){
 const k=++productionSeq,box=$('local-body');
 $('local-title').textContent='我的教材';
 box.replaceChildren(el('p','加载中…','status-note'));openDialog('local-status');
 try{
  const data=await api('/api/textbooks?page=1');
  if(k!==productionSeq||!$('local-status').open)return;
  box.replaceChildren();
  if(data.sync_state==='pending_sync'){box.append(el('p','教材暂时无法读取，请稍后重试。','status-note'));return;}
  const overviews=el('div',null,'project-actions');
  for(const overview of data.overviews){
   const label=data.overviews.length===1?'在 Obsidian 打开总览':overview.title.replace(/^\d+_/,'')+'总览';
   const link=textbook(overview,label);
   if(link)overviews.append(link);
  }
  if(overviews.children.length)box.append(overviews);
  if(data.count){const list=el('div',null,'local-project-list');box.append(list);localPage(list,data,'/api/textbooks');}
  else box.append(el('p','暂无可打开的教材。','status-note'));
 }catch{if(k===productionSeq&&$('local-status').open)box.replaceChildren(el('p','未能加载教材，请重试。','status-note notice'));}
}
function localPage(area,page,endpoint='/api/local-projects'){
 const body=el('div',null),controls=el('div',null,'actions local-project-controls');
 let request=0;
 function draw(p,i){
  body.replaceChildren(...p.items.map(x=>{
   const detail=el('details',null,'local-project'),state=progressLabels.receipt[x.receipt_status]||progressLabels.analysis[x.analysis_state];
   const heading=el('summary',null);
   heading.append(el('span',x.title||'本地项目','local-project-title'));
   if(state)heading.append(el('span',state,'local-project-state'));
   detail.append(heading,projectState(x,false));return detail;
  }));
  const prev=el('button','上一页'),next=el('button','下一页');
  prev.disabled=i<=1;next.disabled=i*16>=p.count;
  async function load(j){
   const k=++request;
   try{const result=await api(endpoint+'?page='+j);if(k===request&&area.isConnected&&$('local-status').open)draw(result,j);}
   catch{if(k===request&&area.isConnected&&!body.querySelector('.notice'))body.prepend(el('p','未能加载这一页，请重试。','status-note notice'));}
  }
  prev.addEventListener('click',()=>void load(i-1));next.addEventListener('click',()=>void load(i+1));
  controls.replaceChildren(prev,el('span','第 '+i+' 页','muted'),next);
 }
 area.append(body,controls);draw(page,1);
}
let reviewSeq=0;
let locallyChosenTransferOrder=false;
$('mode').addEventListener('change',()=>{locallyChosenTransferOrder=true;});
function awaitingStrictDelivery(result){
 return result.state==='execution_response_received'&&result.order_mode==='strict'
  &&Number.isInteger(result.active_item_rank)&&result.active_item_rank>=1&&result.active_item_rank<=result.item_count
  &&result.download?.state==='verified';
}
function renderBatchItems(container,result){
 if(!Array.isArray(result.batch_items)||!result.batch_items.length)return;
 const phases={
  waiting:['等待处理','','沿已保存的顺序接续。'],
  checking:['核对资料','专用 DSH','核对当前资料和保存位置。'],
  transfer:['办理转存','专用 DSH','等待保存结果核实。'],
  transfer_review:['转存待核对','专用 DSH','核对原操作，确认结果后继续。'],
  download:['下载','专用 DSH','确认同版文件实际收到。'],
  partial:['部分实收','专用 DSH','继续核对尚未收到的范围。'],
  download_review:['下载待核实','专用 DSH','核对原下载及已收到的文件。'],
  files_review:['实收文件待核实','制作方','核对现存原件与收件记录。'],
  intake:['已实收','制作方','等待领取并制作教材。'],
  analysis:['制作中','制作方','按已收到的原件制作教材。'],
  review:['待验收','独立验收方','核对同版教材、原件和附件。'],
  archive_pending:['待正式归档','制作方','归档并回读同版教材。'],
  reader_review:['交付文件待核实','制作方','核对正式位置的本版文件。'],
  delivered:['已交付','','可打开正式教材。'],
  resource_archived:['已归档资源','','可查看资源说明。']
 };
 const labels={source:'原件',work:'工作稿',reader:'教材'};
 const list=el('ol',null,'queued-review');
 for(const project of result.batch_items){
  const item=el('li');
  const preparing=project.phase==='download'&&project.item_rank===result.active_item_rank&&result.download?.state==='pending';
  const phase=preparing?['已转存，待下载','专用 DSH','确认官方客户端下载条件。']:phases[project.phase]||phases.waiting;
  item.append(el('strong',project.title));
  item.append(el('p',[phase[0],phase[1],phase[2]].filter(Boolean).join(' · '),'status-note'));
  if(project.source_preflight){
   const observation=project.source_preflight;
   const label=observation.state==='probe_complete'?
    (observation.project_folder_visible?'已提前核对母文件夹。':'已核对来源，母文件夹待确认。'):
    observation.state==='reconcile_required'?'提前核对结果待对账。':
    observation.state==='notification_accepted'?'专用 DSH 正在提前核对来源。':'等待专用 DSH 提前核对。';
   item.append(el('p',label,'status-note'));
  }
  if(Number.isInteger(project.progress_percent)&&['download','partial','download_review'].includes(project.phase)){
   item.append(el('p','客户端下载进度 '+project.progress_percent+'%。','status-note'));
  }
  if(project.download_complete===false && !['partial','download_review','files_review'].includes(project.phase)){
   item.append(el('p','整项资料尚未收齐。','status-note'));
  }
  if(project.files_needing_review&&project.phase!=='files_review'){
   item.append(el('p','现存原件与实收记录待核对。','status-note'));
  }
  if(project.scope==='support_missing'||project.scope==='core_missing'){
   item.append(el('p',project.scope==='core_missing'?'核心待补':'配套待补','status-note'));
  }
  if(typeof project.reader_href==='string'&&project.reader_href.startsWith('obsidian://open?path=')){
   const reader=el('a','用 Obsidian 打开教材');
   reader.href=project.reader_href;
   item.append(reader);
  }
  if(project.resource_entry===true&&result.open_folder_available){
   const openResource=button('打开资源说明','quiet-button');
   const status=el('span',null,'status-note');
   openResource.addEventListener('click',async()=>{
    openResource.disabled=true;
    status.textContent='';
    try{await api('/api/confirm/open-folder',{request_id:result.request_id,item_rank:project.item_rank,area:'resource'});}
    catch{status.textContent='资源说明暂时不可用，请刷新后再试。';}
    finally{openResource.disabled=false;}
   });
   item.append(openResource,status);
  }
  const folders=Object.entries(project.folders||{});
  if(folders.length){
   const detail=el('details');
   detail.append(el('summary','查看文件位置'));
   for(const [area,folder] of folders){
    if(!Object.hasOwn(labels,area))continue;
    const section=el('div');
    section.append(el('p',labels[area]+' · '+folder.path,'status-note'));
    if(Number.isInteger(folder.files)){
     const usage=[fmt(folder.files)+' 项',showSize(folder.bytes)];
     if(folder.images>0)usage.push('图片 '+fmt(folder.images)+' 张');
     if(folder.companions>0)usage.push('配套资料 '+fmt(folder.companions)+' 项');
     if(Number.isInteger(folder.free_bytes))usage.push('所在卷可用 '+showSize(folder.free_bytes));
     section.append(el('p',usage.filter(Boolean).join(' · '),'status-note'));
    }
    if(result.open_folder_available){
     const open=button('打开'+labels[area]+'位置','quiet-button');
     const status=el('span',null,'status-note');
     open.addEventListener('click',async()=>{
      open.disabled=true;
      status.textContent='';
      try{
       await api('/api/confirm/open-folder',{request_id:result.request_id,item_rank:project.item_rank,area});
      }catch{
       status.textContent='文件位置暂时无法打开，请刷新后再试。';
      }finally{
       open.disabled=false;
      }
     });
     section.append(open,status);
    }
    detail.append(section);
   }
   item.append(detail);
  }
  list.append(item);
 }
 container.append(list);
}
function renderTransferRequest(container, result, reload){
 const accessCodes=result.scope_blockers?.access_code_required;
 const unavailableTool=result.scope_blockers?.protected_tool_unavailable;
 const formChecks=result.scope_blockers?.share_form_unverified;
 const scopeProgress=result.scope_progress;
 const states={
  await_dsh_scope:'申请已保存，等待送达专用 DSH。',
  scope_submission_incomplete:'申请已保存，范围核对任务正在恢复。',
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
  execution_response_received:awaitingStrictDelivery(result)?'等待本项课程正式交付。':'已收到 DSH 回执，请查看处理进度。',
  projects_delivered:'原申请项目均已正式交付。'
 };
 container.replaceChildren(el('p',states[result.state]||'请求待核对。','status-note'));
 if(scopeProgress?.cloud_capacity_warning)container.append(el('p','网盘可用空间不足 100 GB，仍按官网实际余量办理。','status-note'));
 if(result.active_item_rank&&result.state!=='projects_delivered')container.append(el('p',`原申请第 ${result.active_item_rank} 项，共 ${result.item_count} 项。`,'status-note'));
 const blockers={
  updating:'资料目录正在更新，请稍后刷新。',
  selection_changed:'转存清单、资料版本或接收位置已变化，请重新核对。',
  paused:'当前操作已暂停。'
 };
 if(blockers[result.desktop_block])container.append(el('p',blockers[result.desktop_block],'status-note'));
 if(result.scope_dispatch_held)container.append(el('p','原回执已核验，派发仍待本机对账。','status-note'));
 if(result.download){
  const progress=result.download;
  const files=progress.expected_files===null?progress.verified_files:progress.verified_files+' / '+progress.expected_files;
  const label=progress.state==='verified'?'下载实收已核对 '+files+' 件。':
   progress.state==='partial'?'已核对下载实收 '+files+' 件，资料仍在处理。':
   progress.state==='needs_review'?'下载结果待核对，请查看原传输记录。':
   progress.state==='stalled'?'下载进度暂未变化，请查看原传输记录。':
   progress.state==='paused'?'下载已暂停，可以在原传输记录核对续传条件。':
   progress.state==='awaiting_project_folder_provider'?'等待可核验的整项下载入口。':
   Number.isInteger(progress.progress_percent)?'客户端下载进度 '+progress.progress_percent+'%。':'等待专用 DSH 确认下载条件。';
  container.append(el('p',label,'status-note'));
  if(progress.verified_files>0&&['needs_review','stalled','paused'].includes(progress.state)){
   container.append(el('p','已核对稳定实收 '+files+' 件。','status-note'));
  }
 }
 renderBatchItems(container,result);
 if(result.batch_control){
  const control=result.batch_control;
  if(control.paused)container.append(el('p','本批接续已暂停。已经开始的步骤可以回传结果。','status-note'));
  const continuation=button(control.paused?'继续本批接续':'暂停本批接续','quiet-button');
  continuation.addEventListener('click',async()=>{
   continuation.disabled=true;
   try{
    await api('/api/confirm/continuation',{
     request_id:result.request_id,action:control.paused?'resume':'pause',expected:control.expected
    });
    await reload();
   }catch(error){
    container.append(el('p',selectionFailure(error),'status-note notice'));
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
 if(result.desktop_busy)container.append(el('p','本机操作处理中。','status-note'));
 else if(operation==='notified')container.append(el('p','专用 DSH 已收到通知。结果未回传时，先在专用 DSH 核对原任务。','status-note'));
 else if(operation==='needs_review')container.append(el('p','未完成操作，请核对专用 DSH 的当前结果。','status-note'));
 else if(operation==='cancelled')container.append(el('p','本机确认已取消。','status-note'));
 if(next&&result.desktop_available&&!['finished','notified'].includes(operation)){
  const [action,label]=next,button=el('button',label,'primary');
  button.type='button';button.disabled=Boolean(result.desktop_busy);
  button.addEventListener('click',async()=>{
   button.disabled=true;
   try{
    const payload={request_id:result.request_id,action};
    if(['readback','continue_readback','project_folder_readback','reconcile_readback'].includes(action))payload.scope_id=result.scope_id;
    await api('/api/confirm/desktop',payload);
    await reload();
   }catch(error){
    container.append(el('p',selectionFailure(error),'status-note notice'));
    button.disabled=false;
   }
  });
  container.append(button);
 }else if(result.state==='scope_response_received'&&!Object.hasOwn(result,'desktop_available')){
  const copy=el('button','复制本机确认命令','quiet-button');
  copy.type='button';
  copy.addEventListener('click',async()=>{
   try{
    await navigator.clipboard.writeText('python -X utf8 -B transfer_requests.py approve '+result.request_id);
    copy.textContent='已复制确认命令';
   }catch{copy.textContent='未能复制，请从本机查看待确认交接';}
  });
  container.append(copy);
 }
}
async function preconfirmPanel(savedRequest){
 const k=++reviewSeq,box=$('preconfirm-body');box.replaceChildren(el('p','加载中…','status-note'));openDialog('preconfirmation');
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

  const checks=progressSection(savedRequest?'批次进度':'转存条件');
  if(!savedRequest)checks.append(factTable([
   ['网盘可用空间',showSize(status.actual_remaining_bytes)||'待核实'],['至少保留',showSize(status.minimum_free_bytes)]
  ]));
  if(status.platform_hold_present)checks.append(el('p','网盘转存已暂停。','status-note'));
  const state=el('div');state.setAttribute('role','status');
  let checkedMode=$('mode').value;
  let recoverOrder=!savedRequest&&!locallyChosenTransferOrder;
  const available=status.request_available&&status.ordered_items.length<=status.maximum_request_items
    &&status.ordered_items.every(p=>!p.reasons?.includes('STALE_VERSION')&&!p.reasons?.includes('NOT_ELIGIBLE_OR_PRIOR_RESERVATION'));
  const confirm=el('button','保存并制作教材','primary');confirm.type='button';confirm.disabled=!available;
  confirm.hidden=Boolean(savedRequest);
  const refresh=el('button','刷新核对状态','quiet-button');
  refresh.type='button';refresh.hidden=true;
  let statusTimer,statusRead=0,requestId=savedRequest,shownStatus,deliveryRank,deliveryDeadline;
  $('preconfirmation').addEventListener('close',()=>clearTimeout(statusTimer),{once:true});
  async function refreshStatus(){
   clearTimeout(statusTimer);
   if(k!==reviewSeq||!$('preconfirmation').open)return;
   const read=++statusRead;
   const query=requestId?'request_id='+encodeURIComponent(requestId):
    'order_mode='+encodeURIComponent(recoverOrder?'recover':checkedMode);
   const reply=await api('/api/confirm?'+query);
   if(read!==statusRead||k!==reviewSeq||!$('preconfirmation').open)return;
   if(reply.request_id){
    if(requestId&&reply.request_id!==requestId)return;
    if(!savedRequest&&reply.draft_revision!==status.draft_revision){
     confirm.hidden=true;
     state.replaceChildren(el('p','清单已变更，请重新打开转存页面。','status-note'));
     return reply;
    }
    if(recoverOrder&&['strict','ready_ordered'].includes(reply.order_mode)){
     checkedMode=reply.order_mode;$('mode').value=checkedMode;recoverOrder=false;
    }
    requestId=reply.request_id;
    const current=JSON.stringify(reply);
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
     statusTimer=setTimeout(()=>void refreshStatus().catch(()=>{
      if(read+1===statusRead&&k===reviewSeq&&$('preconfirmation').open){
       state.append(el('p','暂时未能读回结果，请刷新核对状态。','status-note notice'));
       shownStatus=undefined;
      }
     }),delay);
    }
   }
   return reply;
  }
  refresh.addEventListener('click',async()=>{
   refresh.disabled=true;
   try{await refreshStatus();}
   catch{if(k===reviewSeq&&$('preconfirmation').open){
    shownStatus=undefined;
    state.replaceChildren(el('p','未能读回核对结果，请再次刷新。','status-note notice'));
   }}
   finally{refresh.disabled=false;}
  });
  const record=status.recovery_available?await refreshStatus():null;
  if(k!==reviewSeq||!$('preconfirmation').open)return;
  if(!record?.request_id&&available)state.append(el('p','按清单顺序核对和取得资料。合格实收后进入教材制作。','status-note'));
  else if(status.ordered_items.length>status.maximum_request_items)state.append(el('p','每次最多核对 4 项。','status-note'));
  confirm.addEventListener('click',async()=>{
   confirm.disabled=true;
   try{
    recoverOrder=false;
    const saved=await api('/api/confirm',{
     revision:status.draft_revision,snapshot_id:status.snapshot_id,order_mode:'strict',transport_first:true
    });
    requestId=saved.request_id;
    if(k===reviewSeq&&$('preconfirmation').open)await refreshStatus();
   }catch(error){
    if(k===reviewSeq&&$('preconfirmation').open)state.replaceChildren(el('p',selectionFailure(error),'status-note notice'));
   }finally{confirm.disabled=!available;}
  });
  checks.append(state,confirm,refresh);
  if(!savedRequest)box.append(order);
  box.append(checks);
 }catch{if(k===reviewSeq&&$('preconfirmation').open)box.replaceChildren(el('p','未能加载转存信息，请重试。','status-note notice'));}
}
$('local-open').addEventListener('click',()=>void localPanel());$('local-close').addEventListener('click',()=>closeDialog($('local-status')));
$('local-library-open').addEventListener('click',()=>void textbookPanel());
$('preconfirm-open').addEventListener('click',()=>void preconfirmPanel());$('preconfirm-close').addEventListener('click',()=>closeDialog($('preconfirmation')));
const savedBatchRequest=new URLSearchParams(location.search).get('batch');
if(/^transfer-[a-f0-9]{40}$/.test(savedBatchRequest||''))void preconfirmPanel(savedBatchRequest);
