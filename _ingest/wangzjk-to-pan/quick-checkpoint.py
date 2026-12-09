"""Fast local transactions for ACTUAL DSH UI observations; no browser/network.
Caller must obtain real observations/real success from authorized browser tools.
JSON is business evidence, not an authentication or permission boundary.
"""
from pathlib import Path
from datetime import datetime,timezone
import argparse,base64,hashlib,json,os,re,stat,sys,uuid
sys.dont_write_bytecode=True
from lib.journal import Journal,V4_OPERATION_DESTINATION,canonical_share,root_name_collision_key
from lib.public_scan import atomic_json
from lib.crawl import CrawlQueue
ROOT=Path(__file__).resolve().parent
STATE=ROOT/'state'
TARGET_INVENTORY_MAX_BYTES=4*1024*1024
TARGET_INVENTORY_REF_PATH=re.compile(r'state/evidence/target-occupancy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json')

def _inventory_ref_identity(info):
    return (info.st_dev,info.st_ino,info.st_mode,info.st_nlink,getattr(info,'st_file_attributes',0))

def _inventory_ref_version(info):
    # Windows lstat/fstat disagree on deprecated st_ctime; birthtime is comparable.
    changed=getattr(info,'st_birthtime_ns',info.st_ctime_ns) if os.name=='nt' else info.st_ctime_ns
    return (_inventory_ref_identity(info),info.st_size,info.st_mtime_ns,changed)

def _inventory_ref_path_stats(path):
    # Inspect lexical ancestors, not just resolve(): junctions/reparse points and
    # symlinks are forbidden even when they happen to resolve inside the branch.
    chain=(*reversed(path.parents),path)
    infos=[]
    for part in chain:
        info=part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400):
            raise ValueError('TARGET_OCCUPANCY_REF_LINK_FORBIDDEN')
        if part==path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:raise ValueError('TARGET_OCCUPANCY_REF_REGULAR_UNLINKED_FILE_REQUIRED')
        elif not stat.S_ISDIR(info.st_mode):raise ValueError('TARGET_OCCUPANCY_REF_DIRECTORY_REQUIRED')
        infos.append(info)
    return infos

def load_target_inventory_ref(reference):
    # A digest binds evidence bytes; it does NOT grant account/directory/claim
    # authorization or certify that an inventory is real, complete or fresh.
    if (not isinstance(reference,dict) or set(reference)!={'path','sha256'}
        or not isinstance(reference.get('path'),str) or not TARGET_INVENTORY_REF_PATH.fullmatch(reference['path'])
        or not isinstance(reference.get('sha256'),str) or not re.fullmatch('[0-9a-f]{64}',reference['sha256'])):
        raise ValueError('TARGET_OCCUPANCY_REF_INVALID')
    path=Path(__file__).absolute().parent/reference['path']
    before=_inventory_ref_path_stats(path)
    if path.resolve(strict=True)!=ROOT/reference['path']:raise ValueError('TARGET_OCCUPANCY_REF_OUTSIDE_BRANCH')
    if before[-1].st_size>TARGET_INVENTORY_MAX_BYTES:raise ValueError('TARGET_OCCUPANCY_REF_TOO_LARGE')
    flags=os.O_RDONLY|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0)
    with os.fdopen(os.open(path,flags),'rb') as stream:
        opened=os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink!=1
            or getattr(opened,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400)):
            raise ValueError('TARGET_OCCUPANCY_REF_REGULAR_UNLINKED_FILE_REQUIRED')
        if _inventory_ref_version(opened)!=_inventory_ref_version(before[-1]):raise ValueError('TARGET_OCCUPANCY_REF_CHANGED')
        if opened.st_size>TARGET_INVENTORY_MAX_BYTES:raise ValueError('TARGET_OCCUPANCY_REF_TOO_LARGE')
        payload=stream.read(TARGET_INVENTORY_MAX_BYTES+1)  # The only content read.
        after=os.fstat(stream.fileno())
        final=_inventory_ref_path_stats(path)
        if len(payload)>TARGET_INVENTORY_MAX_BYTES:raise ValueError('TARGET_OCCUPANCY_REF_TOO_LARGE')
        if (len(payload)!=opened.st_size or _inventory_ref_version(after)!=_inventory_ref_version(opened)
            or _inventory_ref_version(final[-1])!=_inventory_ref_version(opened)
            or any(_inventory_ref_identity(a)!=_inventory_ref_identity(b) for a,b in zip(before,final))
            or path.resolve(strict=True)!=ROOT/reference['path']):raise ValueError('TARGET_OCCUPANCY_REF_CHANGED')
    if hashlib.sha256(payload).hexdigest()!=reference['sha256']:raise ValueError('TARGET_OCCUPANCY_REF_HASH_MISMATCH')
    try: text=payload.decode('utf-8',errors='strict')
    except UnicodeDecodeError:raise ValueError('TARGET_OCCUPANCY_REF_STRICT_UTF8_REQUIRED') from None
    try: return json.loads(text)
    except json.JSONDecodeError:raise ValueError('TARGET_OCCUPANCY_REF_JSON_REQUIRED') from None

def validate_inventory_read_coverage(inventory,destination):
    coverage=inventory.get('coverage')
    if (not isinstance(coverage,dict) or coverage.get('kind')!='normal_ui_list_pagination'
        or type(coverage.get('page_size')) is not int or coverage['page_size']<=0
        or type(coverage.get('page_count')) is not int or coverage['page_count']<=0
        or type(coverage.get('returned_count')) is not int or coverage['returned_count']!=inventory['total_children']
        or coverage.get('terminal') not in ('short_page','explicit_no_more') or coverage.get('all_types') is not True
        or coverage.get('directory')!=destination or not isinstance(coverage.get('document_id'),str) or not coverage['document_id'].strip()
        or not isinstance(coverage.get('pages'),list) or len(coverage['pages'])!=coverage['page_count']):
        raise ValueError('TARGET_OCCUPANCY_READ_COVERAGE_REQUIRED')
    now=datetime.now(timezone.utc)
    def timestamp(value):
        try:
            if not isinstance(value,str):raise ValueError()
            parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
            if not 0<=(now-parsed).total_seconds()<=30:raise ValueError()
            return parsed
        except (TypeError,ValueError):raise ValueError('TARGET_OCCUPANCY_READ_FRESHNESS_REQUIRED') from None
    observed=timestamp(inventory['observed_at'])
    starts=[]; total=0
    for number,page in enumerate(coverage['pages'],1):
        if (not isinstance(page,dict) or type(page.get('page')) is not int or page['page']!=number
            or type(page.get('count')) is not int or not 0<=page['count']<=coverage['page_size']
            or type(page.get('http_status')) is not int or page['http_status']!=200
            or type(page.get('errno')) is not int or page['errno']!=0
            or 'has_more' not in page or (page['has_more'] is not None and type(page['has_more']) is not bool)):
            raise ValueError('TARGET_OCCUPANCY_READ_PAGE_REQUIRED')
        started=timestamp(page.get('request_started_at')); responded=timestamp(page.get('response_observed_at'))
        if started>responded:raise ValueError('TARGET_OCCUPANCY_READ_FRESHNESS_REQUIRED')
        starts.append(started); total+=page['count']
        if number<coverage['page_count']:
            if page['count']!=coverage['page_size'] or page['has_more'] is False:raise ValueError('TARGET_OCCUPANCY_READ_TERMINATION_REQUIRED')
        elif coverage['terminal']=='short_page':
            if page['count']>=coverage['page_size'] or page['has_more'] is True:raise ValueError('TARGET_OCCUPANCY_READ_TERMINATION_REQUIRED')
        elif page['has_more'] is not False:raise ValueError('TARGET_OCCUPANCY_READ_TERMINATION_REQUIRED')
    if total!=inventory['total_children']:raise ValueError('TARGET_OCCUPANCY_READ_COUNT_REQUIRED')
    if min(starts)!=observed:raise ValueError('TARGET_OCCUPANCY_READ_FRESHNESS_REQUIRED')

def save(kind,value):
    p=STATE/'evidence'/f'quick-{kind}-{uuid.uuid4().hex}.json'
    atomic_json(p,value)
    return p

def approved_operation_destination(module,binding,aid,share,dest,roots,account_ref):
    task_ref,plan_ref=binding['task_ref'],binding['plan_ref']
    task,_=module.pin(task_ref,module.TASKS,65_536)
    plan,_=module.pin(plan_ref,module.PLANS,65_536)
    inputs=task['inputs']
    request_ref=inputs['transfer_request_ref']
    account_choice=inputs['current_account_ref']
    account,_=module.pin(account_choice,module.DECISIONS,65_536)
    rank=binding['item_rank']
    if (dest!=V4_OPERATION_DESTINATION or binding.get('acquisition_scope')!='project_folder'
            or task.get('execution_allowed') is not True or inputs.get('acquisition_scope')!='project_folder'
            or inputs.get('receive_target')!=dest or plan.get('confirmation_task_ref')!=task_ref
            or plan['items'][rank-1].get('receive_target')!=dest or plan['items'][rank-1].get('article_id')!=aid
            or account.get('record_type')!='user_current_dsh_account' or account.get('request_ref')!=request_ref
            or account.get('target')!=dest or account.get('desktop_session_id')!=task.get('target_session_id')):
        raise ValueError('EXACT_V4_OPERATION_DESTINATION_REQUIRED')
    return save('v4-operation-destination',{'kind':'v4_operation_destination','acquisition_scope':'project_folder',
        'operation_id':Journal._key(share,account_ref),'article_id':aid,'destination':dest,'account_ref':account_ref,
        'source_sha256':hashlib.sha256(share.encode()).hexdigest(),
        'roots':[{key:row[key] for key in ('source_id','name','is_dir','size')} for row in roots],
        'task_ref':task_ref,'plan_ref':plan_ref,'transfer_request_ref':request_ref,'current_account_ref':account_choice})

p=argparse.ArgumentParser();p.add_argument('mode',choices=['claim','receipt','verify']);p.add_argument('--data',required=True)
a=p.parse_args();o=json.loads(base64.b64decode(a.data,validate=True).decode('utf-8'));j=Journal(STATE)
if a.mode=='claim':
    if 'target_inventory' in o and 'target_inventory_ref' in o:raise ValueError('TARGET_OCCUPANCY_INPUTS_MUTUALLY_EXCLUSIVE')
    queue=CrawlQueue(STATE);view=queue.status()
    v4_mode="v4" in o
    if not v4_mode and (view['phase']!='active' or view['lease']['held']):raise ValueError('CRAWL_NOT_ACTIVE_OR_OTHER_COORDINATOR')
    aid=str(o['article_id'])
    if not re.fullmatch('[0-9]{1,12}',aid):raise ValueError('ARTICLE_ID_REQUIRED')
    window=view.get('date_window')
    v4_binding=None
    if v4_mode:
        from importlib.util import spec_from_file_location,module_from_spec
        spec=spec_from_file_location('v4_confirmed',ROOT/'v4-confirmed.py'); module=module_from_spec(spec); spec.loader.exec_module(module)
        v4_binding,article,dest=module.claim_guard(o,queue,j)
        category=article.get('classification',{}).get('folder') or '统一收件'
    else:
        catalog=json.loads((STATE/'catalog.json').read_text(encoding='utf-8'));article=catalog['articles'][aid]
        category=article['classification']['folder']
        dest='/apps/教育分析学习/wangzjk.com/'+category
        if window is not None:
            if (o.get('date_window')!=window or not queue.window_article_allowed(aid)
                or o.get('published_at')!=article.get('published_at')):raise ValueError('SOURCE_NOT_IN_DURABLE_DATE_WINDOW')
        elif 'date_window' in o or 'published_at' in o:
            raise ValueError('DATE_WINDOW_NOT_ACTIVE_IN_ORIGINAL_QUEUE')
    shares={canonical_share(s['url']) for s in article.get('shares',[])}
    share=canonical_share(o['source']['share_url'])
    scopes={'site','platform:baidu','share:'+share,'article:'+aid}
    historical=(v4_binding or {}).get('current_project_historical_hold')
    for deferred in view['deferred']:
        if deferred.get('scope') not in scopes:
            continue
        blocks=deferred.get('blocks')
        if (historical and deferred.get('reason')=='scope_blocked' and isinstance(blocks,list)
                and blocks and all(module.scoped_historical_block(block,historical) for block in blocks)):
            continue
        raise ValueError('SOURCE_OR_PLATFORM_DEFERRED_DO_NOT_RETRY')
    if any(d.get('scope') in scopes for d in view['invalid']):raise ValueError('EXPLICITLY_INVALID_SOURCE_DO_NOT_CLAIM')
    planned=[x for x in view['pending'] if x.get('kind')=='transfer'][:4]
    if not v4_mode and not any(x.get('share_url')==share and aid in x.get('article_ids',[]) for x in planned):raise ValueError('SOURCE_NOT_IN_CURRENT_TRANSFER_BATCH')
    if share not in shares or o['account_matches'] is not True:raise ValueError('SOURCE_ACCOUNT_BINDING_MISMATCH')
    roots=o['source']['roots']
    if type(o['declared_count']) is not int or o['declared_count']!=len(roots) or not roots or any(x.get('checked') is not True or x.get('is_dir') is not True or x.get('size')!=0 for x in roots):raise ValueError('EXACT_COMPLETE_ROOTS_REQUIRED')
    if o['selected_destination']!=dest:raise ValueError('EXACT_TARGET_REQUIRED')
    for old in j.operations():
        if old['share_url']==share and old['account_ref']=='pan-current-authorized-account':
            print(json.dumps({'existing_operation':old},ensure_ascii=False));sys.exit(0)
        if old['destination']==dest and any(root_name_collision_key(x['name'])==root_name_collision_key(y['name']) for x in old['roots'] for y in roots):raise ValueError('SAME_NAME_NEEDS_RECONCILIATION')
    if any(root_name_collision_key(dest+'/'+x['name']) in {root_name_collision_key(p) for p in o.get('child_paths',[])} for x in roots):raise ValueError('SAME_NAME_TARGET_ALREADY_VISIBLE')
    inventory=load_target_inventory_ref(o['target_inventory_ref']) if 'target_inventory_ref' in o else o.get('target_inventory')
    if (not isinstance(inventory,dict) or inventory.get('schema')!='wangzjk-target-occupancy.v1'
        or inventory.get('complete') is not True or inventory.get('includes_files') is not True
        or inventory.get('evidence_class') not in ('normal_ui_dom','normal_ui_read_response') or inventory.get('page_url')!='https://pan.baidu.com/disk/main'
        or inventory.get('account_ref')!='pan-current-authorized-account' or inventory.get('destination')!=dest
        or type(inventory.get('total_children')) is not int or not 0<=inventory['total_children']<=100000
        or not isinstance(inventory.get('children'),list) or len(inventory['children'])!=inventory['total_children']):raise ValueError('TARGET_OCCUPANCY_PROOF_REQUIRED')
    try: age=(datetime.now(timezone.utc)-datetime.fromisoformat(inventory['observed_at'].replace('Z','+00:00'))).total_seconds()
    except (KeyError,TypeError,ValueError):raise ValueError('TARGET_OCCUPANCY_FRESHNESS_REQUIRED') from None
    if not 0<=age<=30:raise ValueError('TARGET_OCCUPANCY_FRESHNESS_REQUIRED')
    if inventory['evidence_class']=='normal_ui_read_response':validate_inventory_read_coverage(inventory,dest)
    ids=set(); occupied=set()
    for row in inventory['children']:
        if (not isinstance(row,dict) or not isinstance(row.get('target_id'),str) or not row['target_id'] or row['target_id'] in ids
            or not isinstance(row.get('name'),str) or not row['name'] or '/' in row['name'] or chr(92) in row['name']
            or type(row.get('is_dir')) is not bool or type(row.get('size')) is not int or row['size']<0):raise ValueError('EXACT_TARGET_OCCUPANCY_REQUIRED')
        ids.add(row['target_id']); occupied.add(root_name_collision_key(row['name']))
    if any(root_name_collision_key(x['name']) in occupied for x in roots):raise ValueError('SAME_NAME_TARGET_ALREADY_VISIBLE')
    save('target-occupancy',{'kind':'normal_target_occupancy','article_id':aid,'source_share':share,'inventory':inventory})
    source=save('source',{'kind':'share_root_observation','articleId':aid,'articleUrl':article['url'],'title':article['title'],'shareUrl':share,'roots':[{k:x[k] for k in ('source_id','name','is_dir','size')} for x in roots],'rootListingComplete':True,'totalRoots':len(roots),'evidenceClass':'normal_ui_dom','observedAt':o['source']['observed_at']})
    account_ref='pan-current-authorized-account'
    destination_ref=(approved_operation_destination(module,v4_binding,aid,share,dest,roots,account_ref)
                     if v4_binding is not None and dest==V4_OPERATION_DESTINATION else None)
    op=j.prepare(aid,share,dest,roots,category,account_ref,v4_destination_evidence_ref=destination_ref)
    if v4_binding is not None:
        save('v4-claim-scope',{'kind':'immutable_order_and_scope_preclaim','operation_id':op['operation_id'],'source_evidence':source.relative_to(ROOT).as_posix(),'binding':v4_binding})
    print(json.dumps(j.claim(op['operation_id']),ensure_ascii=False))
elif a.mode=='receipt':
    op=j.get(o['operation_id'])
    if o.get('actual_ui_success') is not True:raise ValueError('ACTUAL_UI_SUCCESS_REQUIRED')
    responses=[]
    raw=o.get('business_responses',[])
    if not isinstance(raw,list) or len(raw)>20:raise ValueError('BOUNDED_BUSINESS_RESPONSE_REQUIRED')
    for row in raw:
        if (not isinstance(row,dict) or set(row)-{'operation_id','at','http_status','errno','message','original_http_body_bytes_preserved'}
            or row.get('operation_id')!=op['operation_id'] or not isinstance(row.get('at'),str)
            or row.get('original_http_body_bytes_preserved',False) is not False
            or (row.get('http_status') is not None and (type(row['http_status']) is not int or not 100<=row['http_status']<400))
            or (row.get('errno') is not None and (type(row['errno']) is not int or row['errno']!=0))):raise ValueError('EXACT_SUCCESS_BUSINESS_RESPONSE_REQUIRED')
        try:datetime.fromisoformat(row['at'].replace('Z','+00:00'))
        except ValueError:raise ValueError('BUSINESS_RESPONSE_TIME_REQUIRED') from None
        responses.append({key:row.get(key) for key in ('operation_id','at','http_status','errno')})
    evidence=save('receipt',{'business_responses':responses,'kind':'transfer_receipt','operation_id':op['operation_id'],'destination':op['destination'],'account_ref':op['account_ref'],'source_ids':[x['source_id'] for x in op['roots']],'success':True,'evidenceClass':'normal_ui_dom','observed_ui_text':'保存成功','observedAt':datetime.now(timezone.utc).isoformat(),'originalHttpBodyBytesPreserved':False})
    print(json.dumps(j.receipt(op['operation_id'],evidence),ensure_ascii=False))
else:
    if o.get('account_matches') is not True:raise ValueError('EXACT_ACCOUNT_REQUIRED')
    done=[]
    queue=CrawlQueue(STATE)
    for op in j.operations():
        if op['destination']!=o['destination'] or op['state']!='submitted':continue
        exact=o.get('operation_id')
        if exact is not None and op['operation_id']!=exact:continue
        if not all(queue.window_article_allowed(aid) for aid in op['article_ids']):
            if exact is None:continue
            # An exact readback outside the old date window requires the original live plan lease.
            v=o.get('v4_readback') or {}
            from importlib.util import spec_from_file_location,module_from_spec
            spec=spec_from_file_location('v4_confirmed',ROOT/'v4-confirmed.py'); module=module_from_spec(spec); spec.loader.exec_module(module)
            module.queue_guard(queue.status(),v['plan_ref'],v['lease_sha256'],STATE)
            p,f=module.load_for_execution(v['task_ref'],v['plan_ref'])
            if not any(op['article_ids']==[i['article_id']] and sc['destination']==op['destination']
                       and sc['source_sha256']==hashlib.sha256(op['share_url'].encode()).hexdigest() and sc['roots']==module.roots(op['roots'])
                       for i,sc in zip(p['items'],f,strict=True)):continue
        names={x['name'] for x in op['roots']};rows=[x for x in o['rows'] if x['name'] in names]
        if len(rows)!=len(names):continue
        ev=save('readback',{'kind':'root_readback','operation_id':op['operation_id'],'destination':o['destination'],'account_matches':True,'rows':rows,'evidenceClass':'normal_ui_dom','recursive_verified':False,'observedAt':o['observed_at']})
        result=j.verify(op['operation_id'],ev,rows,o['destination'],True)
        done.append({'operation_id':op['operation_id'],'article_ids':op['article_ids'],'state':result['state'],'target_ids':[x['target_id'] for x in result['verified_rows']]})
    print(json.dumps({'verified':done,'recursive_verified':False},ensure_ascii=False))
