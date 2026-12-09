"""Exact V4 plan, provenance and original-lease policy. No browser or HTTP code."""
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
from pathlib import Path
import re
import sys
from unicodedata import normalize

BRANCH=Path(__file__).resolve().parent
WORKSPACE=BRANCH.parents[1]
sys.path.insert(0,str(BRANCH/'v4-review'))
from catalog_model import compact, digest, ORIGIN, SITE, TARGET, source_key
from v4_exchange import validate_confirmed_shape, validate_manifest, selection_sha256, relative_file
from confirm_gate import ordered_items_sha256, receipt_binds, fresh, stamp, valid_browser_binding
from lib.journal import Journal, root_name_collision_key
from lib.crawl import CrawlQueue

LEGACY_BINDING='.runtime/dsh-worldanalysis/legacy-control-binding.json'
UUID=r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
SESSION_ID=re.compile(r'session-'+UUID)
EXECUTOR_ROUTE='.runtime/dsh-worldanalysis/transfer-route.json'
GROUP_DOWNLOAD_PURPOSE = 'grouped_saved_download'
DEDICATED_BINDING='.runtime/dsh-worldanalysis/desktop-session-readback.json'
TASKS='_exchange/control/tasks/'
DECISIONS='_exchange/control/decisions/'
TRANSFER_REQUESTS='_exchange/control/transfer-requests/'
RECEIPTS='_exchange/dsh/receipts/'
AUTH='_exchange/dsh/authorizations/'
PLANS='_exchange/dsh/plans/'
RANGES='_exchange/dsh/catalog/'
HEX=re.compile(r'[0-9a-f]{64}\Z')
KEY=re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}\Z')
ORDER_KEYS=('batch_rank','global_order_locked')
TYPES=('article_id','site_id','resource_version_id','source_id','source_revision')
FLOOR=100_000_000_000
ESTIMATE_MARGIN=100_000_000_000
ESTIMATE_EVIDENCE='prior_official_listing_estimate'
UNKNOWN_SIZE_EVIDENCE='normal_ui_official_folder_size_unavailable'
HISTORICAL_BAIDU_CHECKPOINT={'path':'_ingest/wangzjk-to-pan/state/evidence/20261126-100gb-baidu-platform-gate-cleared-page-only.json',
                             'sha256':'a6942be3e57a0059fc290432d5df93bebb8d53af5716b59ec72b516305e089ec'}


def require(test,reason):
    if not test:raise ValueError(reason)


def receive_target(root=WORKSPACE):
    from workspace_paths import cloud_destination
    return cloud_destination(root)


def execution_route(root=WORKSPACE):
    path=root/EXECUTOR_ROUTE
    require(path.resolve()==path and not path.is_symlink(),'EXECUTOR_ROUTE_INVALID')
    try:
        with path.open('rb') as stream:
            raw=stream.read(4097)
    except FileNotFoundError:
        return {'schema_version':1,'mode':'legacy','revision':0}
    require(len(raw)<=4096,'EXECUTOR_ROUTE_INVALID')
    route=json.loads(raw)
    require(type(route) is dict and route.get('schema_version')==1
            and type(route.get('revision')) is int and route['revision']>0
            and route.get('mode') in ('legacy','paused','dedicated')
            and ('purpose' not in route or (route['mode']=='dedicated' and route['purpose']==GROUP_DOWNLOAD_PURPOSE)),
            'EXECUTOR_ROUTE_INVALID')
    return route


def legacy_control_binding(root=WORKSPACE):
    path = root / LEGACY_BINDING
    if not path.exists() and not path.is_symlink():
        return None
    require(path.is_file() and not path.is_symlink() and path.resolve() == path
            and path.stat().st_size <= 8192, 'INVALID_LOCAL_LEGACY_BINDING')
    row = json.loads(path.read_bytes())
    sessions = row.get('sessions') if isinstance(row, dict) else None
    require(isinstance(sessions, dict) and type(row.get('schema_version')) is int and row['schema_version'] == 1
            and isinstance(row.get('workspace_id'), str) and re.fullmatch(UUID, row['workspace_id'])
            and isinstance(row.get('primary_session_id'), str) and row['primary_session_id'] in sessions
            and all(SESSION_ID.fullmatch(key) and isinstance(title, str) and 1 <= len(title) <= 128
                    for key, title in sessions.items()), 'INVALID_LOCAL_LEGACY_BINDING')
    return row


def execution_target(task_ref,root=WORKSPACE):
    route=execution_route(root)
    require(route['mode']!='paused','FORMAL_EXECUTOR_PAUSED')
    require('purpose' not in route,'DEDICATED_ROUTE_IS_DOWNLOAD_ONLY')
    if route['mode']=='legacy':
        local_legacy=legacy_control_binding(root)
        legacy_session=local_legacy['primary_session_id'] if local_legacy else None
        require(legacy_session is not None,'LOCAL_LEGACY_BINDING_REQUIRED')
        return legacy_session,None
    return dedicated_execution_binding(task_ref,route,root)


def dedicated_execution_binding(task_ref,route,root):
    require(route.get('mode')=='dedicated' and route.get('task_ref')==task_ref,'DEDICATED_EXECUTOR_ONLY_FOR_BOUND_TASK')
    local_legacy=legacy_control_binding(root)
    legacy_session=local_legacy['primary_session_id'] if local_legacy else None
    binding,_=pin(route.get('desktop_binding_ref'),'.runtime/dsh-worldanalysis/',8192,root)
    binding_version = binding.get('schema_version', 1)
    root_bound = ((binding_version == 1 and Path(binding.get('project_path','')) == root)
                  or (binding_version == 2 and binding.get('project_path') == '.'))
    require(route['desktop_binding_ref']['path']==DEDICATED_BINDING
            and binding.get('purpose')=='read_only_preflight' and root_bound
            and route.get('session_id')==binding.get('session_id') and route['session_id']!=legacy_session
            and re.fullmatch(r'session-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',route['session_id']),
            'DEDICATED_DESKTOP_BINDING_CHANGED')
    readback,_=pin(route.get('readback_ref'),'_exchange/dsh/receipts/',65_536,root)
    require(readback.get('session_id')==route['session_id'] and readback.get('producer')=='dsh'
            and readback.get('execution_allowed') is False,'DEDICATED_READBACK_CHANGED')
    browser=route.get('browser_binding')
    require(valid_browser_binding(browser),'DEDICATED_BROWSER_BINDING_INVALID')
    return route['session_id'],browser


def pin(ref,prefix,limit=2_000_000,root=WORKSPACE):
    require(type(ref) is dict and set(ref)=={'path','sha256'},'EXACT_REFERENCE_REQUIRED')
    p,k=ref['path'],ref['sha256']; require(isinstance(p,str) and p.startswith(prefix) and relative_file(p)
        and isinstance(k,str) and HEX.fullmatch(k) and re.fullmatch(r'[a-zA-Z0-9_-]{1,160}\.json',p[len(prefix):]),'REFERENCE_OUTSIDE_PROTOCOL')
    f=root/p; require(f.resolve(strict=True)==f and f.is_file(),'REFERENCE_IS_NOT_REGULAR_FILE')
    with f.open('rb') as fd: raw=fd.read(limit+1)
    require(len(raw)<=limit and hmac.compare_digest(sha256(raw).hexdigest(),k),'REFERENCE_BYTES_CHANGED')
    d=json.loads(raw);require(type(d) is dict,'REFERENCE_JSON_OBJECT_REQUIRED');return d,raw


def bytes_for(o):return compact(o)+b'\n'


def reference(p,d):return {'path':p,'sha256':sha256(bytes_for(d)).hexdigest()}


def roots(rows):
    require(isinstance(rows,list) and 1<=len(rows)<=20,'COMPLETE_ORIGINAL_ROOTS_REQUIRED')
    seen=set(); names=set(); clean=[]
    for x in rows:
        i,n,k,b=(x.get(z) for z in ('source_id','name','is_dir','size'))
        require(isinstance(i,str) and re.fullmatch(r'[a-zA-Z0-9_:-]{1,96}',i) and i not in seen and isinstance(n,str)
                and 1<=len(n)<=260 and relative_file(n) and '/' not in n and type(k) is bool and k and type(b) is int and b==0,'ORIGINAL_DIRECTORY_ROOT_REQUIRED')
        nk=root_name_collision_key(n); require(nk not in names,'AMBIGUOUS_ORIGINAL_ROOT_NAME');seen.add(i);names.add(nk)
        clean.append({'name':n,'source_id':i,'is_dir':k,'size':b})
    return sorted(clean,key=lambda x:x['source_id'])


def displayed_size_upper(label):
    match=re.fullmatch(r'([0-9]{1,12})(?:\.([0-9]{1,6}))?(B|K|KB|M|MB|G|GB|T|TB)',label) if isinstance(label,str) else None
    require(match is not None,'PRIOR_FOLDER_SIZE_LABEL_INVALID')
    whole,fraction,unit=match.groups()
    if unit=='B':
        require(fraction is None,'PRIOR_FOLDER_SIZE_LABEL_INVALID')
        return int(whole)
    digits=fraction or ''
    scale=10**len(digits)
    amount=int(whole)*scale+int(digits or '0')
    unit_bytes=1024**('KMGT'.index(unit[0])+1)
    # Allow either displayed rounding or truncation by advancing one displayed increment.
    return ((amount+1)*unit_bytes+scale-1)//scale


def capacity_readback(scope_ref,receipt_ref,request_ref,request_id,identity,scope,root):
    from transfer_requests import current_scope, scope_dispatch

    task,_=pin(scope_ref,TASKS,65_536,root)
    receipt,_=pin(receipt_ref,RECEIPTS,65_536,root)
    task_id=task.get('task_id')
    require(isinstance(task_id,str) and re.fullmatch(r'transfer-[0-9a-f]{40}-scope(?:-[0-9a-f]{24})?',task_id)
            and scope_ref['path']==TASKS+task_id+'.json' and receipt_ref['path']==RECEIPTS+task_id+'.json'
            and current_scope(root,request_id,request_ref,stop_at_scope_id=task_id)[2]==scope_ref,
            'PRIOR_FOLDER_CAPACITY_SCOPE_CHANGED')
    inputs=task.get('inputs') or {}
    session=receipt.get('session_id')
    proof=(receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
    observed=proof.get('item_results')
    require(keys_match(task,schema_version=1,plan_version='V4',state='ready',record_type='control_task',producer='codex-control',
                       target_role='dedicated_dsh',execution_allowed=False,authorization_ref=None)
            and keys_match(inputs,kind='dedicated_transfer_readback',item_rank=identity['item_rank'],transfer_request_ref=request_ref)
            and inputs.get('acquisition_scope')==scope
            and isinstance(session,str) and scope_dispatch(root,task_id,scope_ref)==('notification_accepted',session)
            and keys_match(receipt,schema_version=1,plan_version='V4',record_type='dsh_receipt',producer='dsh',execution_allowed=False,
                           task_id=task_id,task_sha256=scope_ref['sha256'])
            and keys_match(proof,evidence_class='normal_dsh_browser_readback',cloud_submissions=0,transfer_request_ref=request_ref)
            and proof.get('acquisition_scope')==scope and isinstance(observed,list) and len(observed)==1
            and keys_match(observed[0],article_id=identity['article_id'],resource_version_id=identity['resource_version_id'],
                           item_rank=identity['item_rank'],root_count=1,canonical_share_sha256=identity['share_sha256'])
            and observed[0].get('security_verification_visible') is False,
            'PRIOR_FOLDER_CAPACITY_READBACK_NOT_AUTHENTICATED')
    return observed[0],stamp(proof.get('observed_at'))


def verify_project_folder_estimate(item,manifest,size,folder,root):
    basis_ref=size['basis_ref']
    basis,_=pin(basis_ref,RANGES,65_536,root)
    require(re.fullmatch(re.escape(item['article_id'])+r'-capacity-[A-Za-z0-9_-]+\.json',Path(basis_ref['path']).name)
            and keys_match(basis,schema_version=1,record_type='prior_official_listing_capacity_estimate',producer='codex-control',
                           **{k:item[k] for k in ('article_id','site_id','resource_version_id','article_revision','source_id')},
                           share_sha256=manifest['share_sha256'],source_root_id=folder['source_id']),
            'PRIOR_FOLDER_CAPACITY_ESTIMATE_BINDING_CHANGED')
    request_ref=basis.get('transfer_request_ref')
    request,_=pin(request_ref,TRANSFER_REQUESTS,65_536,root)
    request_id=request.get('record_id')
    identities=request.get('items')
    require(isinstance(identities,list),'PRIOR_FOLDER_CAPACITY_REQUEST_CHANGED')
    matching=[row for row in identities if keys_match(row,**{k:item[k] for k in ('article_id','site_id','resource_version_id','article_revision')})]
    require(isinstance(request_id,str) and request_ref['path']==TRANSFER_REQUESTS+request_id+'.json'
            and keys_match(request,record_type='transfer_request',producer='codex-control',execution_allowed=False,
                           order_mode='strict',receive_target=manifest['destination'])
            and len(matching)==1 and type(matching[0].get('item_rank')) is int,
            'PRIOR_FOLDER_CAPACITY_REQUEST_CHANGED')
    identity={**matching[0],'share_sha256':manifest['share_sha256']}
    prior,prior_at=capacity_readback(basis.get('prior_scope_ref'),basis.get('prior_receipt_ref'),request_ref,request_id,identity,None,root)
    mother,mother_at=capacity_readback(basis.get('mother_scope_ref'),basis.get('mother_receipt_ref'),request_ref,request_id,identity,'project_folder',root)
    basis_at=stamp(basis.get('observed_at'))
    size_at=stamp(size['observed_at'])
    require(prior_at and mother_at and size_at and basis_at==prior_at and prior_at<=mother_at<=size_at<=datetime.now(timezone.utc)
            and prior.get('share_file_list_visible') is True and prior.get('ordinary_access_code_succeeded_by_readback') is True
            and prior.get('root_name_comparison_sha256')==sha256(normalize('NFKC',folder['name'].strip()).lower().encode()).hexdigest()
            and keys_match(mother,project_folder_visible=True,share_parent_layer_verified=True,
                           root_name_matches_prior_digest=True,source_root_id=folder['source_id']),
            'PRIOR_FOLDER_CAPACITY_SOURCE_CHANGED')
    snapshots=prior.get('directory_readback'); pages=basis.get('listing_pages')
    require(isinstance(snapshots,list) and isinstance(pages,list) and 1<=len(snapshots)==len(pages)<=256
            and keys_match(prior,recursive_directory_count_including_root=len(snapshots)),
            'PRIOR_FOLDER_CAPACITY_LIST_INCOMPLETE')
    labels=[]; previous_seq=0
    for index,(snapshot,page) in enumerate(zip(snapshots,pages,strict=True),1):
        sizes=snapshot.get('displayed_file_sizes') if isinstance(snapshot,dict) else None
        seq=page.get('event_seq') if isinstance(page,dict) else None
        require(isinstance(sizes,list) and type(seq) is int and seq>previous_seq
                and keys_match(page,complete=True,labels=sizes)
                and keys_match(snapshot,level=index,files=len(sizes),folders=int(index<len(snapshots)),more_control_seen=False),
                'PRIOR_FOLDER_CAPACITY_LIST_INCOMPLETE')
        labels.extend(sizes); previous_seq=seq
    require(0<len(labels)<=10_000 and keys_match(prior,recursive_file_count=len(labels))
            and size['bytes']==sum(map(displayed_size_upper,labels))+ESTIMATE_MARGIN,
            'PRIOR_FOLDER_CAPACITY_BUDGET_CHANGED')


def project_folder_facts(item,manifest,*,root=WORKSPACE):
    require(validate_manifest(manifest) and manifest.get('demo') is not True
            and manifest.get('scope')=='selected_roots_only' and manifest.get('acquisition_scope')=='project_folder'
            and manifest.get('files')==[] and manifest.get('directories') in (None,[])
            and manifest.get('complete_recursive') in (None,False) and 'recursive_evidence' not in manifest
            and all(item.get(k)==manifest.get(k) for k in (*TYPES,'article_revision')),
            'PROJECT_FOLDER_RANGE_BINDING_REQUIRED')
    rs=roots(manifest.get('roots'))
    require(len(rs)==1 and type(manifest.get('root_count')) is int and manifest['root_count']==1
            and manifest.get('source_revision')=='sr_'+digest(['project_folder',rs]),'EXACT_PROJECT_FOLDER_ROOT_REQUIRED')
    size=manifest.get('size_evidence')
    sh,ar=manifest.get('share_sha256'),manifest.get('article_revision')
    require(isinstance(sh,str) and HEX.fullmatch(sh) and isinstance(ar,str) and re.fullmatch(r'arv_[a-f0-9]{64}',ar),
            'STRICT_SOURCE_BINDING_REQUIRED')
    capacity_ref=manifest.get('capacity_policy_ref')
    if capacity_ref is not None:
        from transfer_requests import validate_elastic_capacity

        rule,_=pin(capacity_ref,DECISIONS,65_536,root)
        request_ref=rule.get('request_ref')
        validate_elastic_capacity(root,request_ref,capacity_ref)
        request,_=pin(request_ref,TRANSFER_REQUESTS,65_536,root)
        wanted={key:item[key] for key in ('site_id','article_id','article_revision','resource_version_id')}
        require(sum(keys_match(row,**wanted) for row in request.get('items',[]))==1,
                'PROJECT_FOLDER_CAPACITY_POLICY_SOURCE_CHANGED')
    require(type(size) is dict and stamp(size.get('observed_at')),'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED')
    unknown=size.get('kind')=='unknown'
    if unknown:
        require(capacity_ref is not None and set(size)=={'kind','evidence_class','observed_at'}
                and size['evidence_class']==UNKNOWN_SIZE_EVIDENCE,'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED')
    else:
        require(size.get('kind') in ('exact_bytes','upper_bound_bytes')
                and type(size.get('bytes')) is int and 0<size['bytes']<2**53,
                'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED')
    if not unknown and size.get('evidence_class')==ESTIMATE_EVIDENCE:
        require(set(size)=={'kind','bytes','evidence_class','observed_at','basis_ref'} and size['kind']=='upper_bound_bytes',
                'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED')
        verify_project_folder_estimate(item,manifest,size,rs[0],root)
    elif not unknown:
        require(set(size)=={'kind','bytes','evidence_class','observed_at'} and size['evidence_class']=='normal_ui_official_folder_size',
                'PROJECT_FOLDER_CAPACITY_BOUND_REQUIRED')
    return {'acquisition_scope':'project_folder','roots':rs,'files':[],'directories':[],'bytes':size.get('bytes'),
            'size_evidence':size,'destination':manifest.get('destination'),'source_sha256':sh,'article_revision':ar,
            **({'capacity_policy_ref':capacity_ref} if capacity_ref is not None else {})}


def range_facts(item,manifest,*,acquisition_scope=None,root=WORKSPACE):
    if acquisition_scope=='project_folder':
        return project_folder_facts(item,manifest,root=root)
    require(acquisition_scope is None and 'acquisition_scope' not in manifest,'EXACT_ACQUISITION_SCOPE_REQUIRED')
    require(validate_manifest(manifest) and manifest.get('demo') is not True and manifest.get('scope')=='recursive'
            and manifest.get('recursive_evidence')=='normal_ui_exact_directory_listing'
            and all(item[k]==manifest.get(k) for k in TYPES),'RECURSIVE_RANGE_BINDING_REQUIRED')
    require(isinstance(item.get('article_revision'),str) and item['article_revision']==manifest.get('article_revision'), 'FROZEN_ARTICLE_REVISION_MISMATCH')
    rs=roots(manifest.get('roots'));require(type(manifest.get('root_count')) is int and len(rs)==manifest['root_count'],'ROOT_COUNT_NOT_LOCKED')
    require(len(manifest['files'])<=10000,'FILE_RANGE_TOO_LARGE')
    files=sorted(manifest['files'],key=lambda f:f['file']); potential={r['name'] for r in rs}; path_keys=set()
    for f in files:
        path=f['file']; canonical=normalize('NFKC',path).casefold()
        require('/' in path and path.split('/',1)[0] in potential and canonical not in path_keys,'FILE_SCOPE_OVERLAPS_OR_ESCAPES_ROOT');path_keys.add(canonical)
    dirs=manifest.get('directories')
    require(isinstance(dirs,list) and len(rs)<=len(dirs)<=1200 and all(isinstance(x,str) and relative_file(x) for x in dirs),'EXACT_RECURSIVE_DIRECTORY_SET_REQUIRED')
    dirs=sorted(dirs);dset=set(dirs); require(len(dset)==len(dirs) and len({normalize('NFKC',x).casefold() for x in dirs})==len(dirs) and potential<=dset
            and all((x.rsplit('/',1)[0] in dset if '/' in x else x in potential) for x in dirs)
            and all(x['file'].rsplit('/',1)[0] in dset for x in files)
            and not path_keys&{normalize('NFKC',x).casefold() for x in dirs},'RECURSIVE_DIRECTORY_ORIGIN_MISMATCH')
    require(manifest.get('source_revision')=='sr_'+digest([rs,dirs,files]),'CHANGED_SOURCE_REVISION')
    amount=sum(f['bytes'] for f in files); require(0<amount<2**53,'EXACT_PAYLOAD_BYTES_REQUIRED')
    sh=manifest.get('share_sha256'); ar=manifest.get('article_revision')
    require(isinstance(sh,str) and HEX.fullmatch(sh) and isinstance(ar,str) and re.fullmatch(r'arv_[a-f0-9]{64}',ar), 'STRICT_SOURCE_BINDING_REQUIRED')
    return {'roots':rs,'files':files,'directories':dirs,'bytes':amount,'destination':manifest.get('destination'),'source_sha256':sh,'article_revision':ar}


def web_intent_binds(task, decision, items, root):
    inputs=task.get('inputs') or {}
    acquisition=inputs.get('acquisition_scope')
    require(acquisition in (None,'project_folder') and acquisition==decision.get('acquisition_scope')
            and ('acquisition_scope' in inputs)==('acquisition_scope' in decision), 'EXACT_ACQUISITION_SCOPE_REQUIRED')
    if inputs.get('kind')!='confirmed_transfer':
        require(acquisition is None,'FROZEN_BROWSER_REQUEST_REQUIRED')
        require(not any('receive_target' in item for item in items),'FROZEN_BROWSER_REQUEST_REQUIRED')
        return
    request_ref=inputs.get('transfer_request_ref')
    receipt_ref=inputs.get('scope_receipt_ref')
    require(request_ref==decision.get('transfer_request_ref') and receipt_ref==decision.get('scope_receipt_ref'),
            'FROZEN_BROWSER_REQUEST_REQUIRED')
    request,_=pin(request_ref,TRANSFER_REQUESTS,65_536,root)
    receipt,_=pin(receipt_ref,RECEIPTS,65_536,root)
    from transfer_requests import (REQUEST_ID, SCOPE_ID, current_scope, previous_step_key, ranked_task_id, scope_dispatch,
                                   validate_elastic_capacity, valid_scope_inputs, verified_previous_step)
    request_id=request.get('record_id')
    rank=inputs.get('request_item_rank')
    ordered=request.get('items')
    ranked='request_item_rank' in inputs or 'request_item_rank' in decision
    local_user_references={'local_operator_console:'+task['task_id']}
    if acquisition=='project_folder':
        local_user_references.add('local_operator_dialog:'+task['task_id'])
    direct_reply=decision.get('direct_reply')
    batch_order=inputs.get('batch_order_ref')
    require(batch_order==decision.get('batch_order_ref') and (batch_order is None or direct_reply is None),
            'FROZEN_BATCH_WORK_ORDER_CHANGED')
    if direct_reply is not None:
        from transfer_requests import direct_scope_reply

        require(isinstance(direct_reply,dict) and ranked and acquisition=='project_folder' and inputs.get('current_account_ref')
                and decision.get('confirmed_at')==direct_reply.get('account_reply_at'), 'FROZEN_DIRECT_USER_REPLY_CHANGED')
        local_user_references={direct_scope_reply(root,inputs['current_account_ref'],request_ref,direct_reply,
                                                 session=task['target_session_id'])}
    if batch_order is not None:
        from batch_work_order import validate_user_batch_order

        order,_=pin(batch_order,DECISIONS,65_536,root)
        require(ranked and acquisition=='project_folder' and decision.get('confirmed_at')==order.get('confirmed_at'),
                'FROZEN_BATCH_WORK_ORDER_CHANGED')
        local_user_references={validate_user_batch_order(root,request_ref,batch_order,rank)}
    require(acquisition is None or ranked,'FROZEN_BROWSER_ORDER_CHANGED')
    if ranked:
        require(type(rank) is int and (rank==1 or acquisition=='project_folder') and keys_match(decision,request_item_rank=rank)
                and isinstance(request_id,str) and REQUEST_ID.fullmatch(request_id)
                and task['task_id']==ranked_task_id(request_id,rank)==decision.get('batch_id')
                and task.get('execution_allowed') is True
                and decision.get('user_message_reference') in local_user_references
                and request.get('order_mode')=='strict' and isinstance(ordered,list) and 1<=len(ordered)<=4
                and (len(ordered)>1 or request.get('transport_first') is True)
                and 1<=rank<=len(ordered) and ordered[rank-1].get('item_rank')==rank
                and len(items)==1 and items[0].get('item_rank')==1
                and items[0].get('transfer_task_id')==request_id+'-'+str(rank), 'FROZEN_BROWSER_ORDER_CHANGED')
        ordered=ordered[rank-1:rank]
    else:
        require(request_id==task['task_id'],'FROZEN_BROWSER_REQUEST_REQUIRED')
    scope_id=receipt.get('task_id')
    require(keys_match(request,record_type='transfer_request',record_id=request_id,execution_allowed=False)
            and request_ref['path']==TRANSFER_REQUESTS+request_id+'.json'
            and isinstance(scope_id,str) and SCOPE_ID.fullmatch(scope_id)
            and keys_match(receipt,record_type='dsh_receipt',producer='dsh',
                           session_id=task['target_session_id'],state='needs_followup' if ranked else 'ready_for_review',
                           execution_allowed=False)
            and receipt_ref['path']==RECEIPTS+scope_id+'.json',
            'FROZEN_BROWSER_SCOPE_RECEIPT_REQUIRED')
    try:
        _,scope_task,scope_ref=current_scope(root,request_id,request_ref,stop_at_scope_id=scope_id)
    except (OSError, ValueError) as error:
        raise ValueError('FROZEN_BROWSER_SCOPE_TASK_REQUIRED') from error
    require(scope_ref is not None and scope_ref['sha256']==receipt.get('task_sha256')
            and keys_match(scope_task,record_type='control_task',producer='codex-control',target_role='dedicated_dsh',
                           execution_allowed=False,authorization_ref=None,task_id=scope_id),
            'FROZEN_BROWSER_SCOPE_TASK_REQUIRED')
    scope_inputs=scope_task.get('inputs')
    require(valid_scope_inputs(scope_inputs,request_ref) and acquisition==scope_inputs.get('acquisition_scope'),
            'FROZEN_BROWSER_SCOPE_TASK_REQUIRED')
    dispatch,session=scope_dispatch(root,scope_id,scope_ref)
    require((dispatch=='notification_accepted' and session==task['target_session_id'])
            or (not ranked and scope_id==request_id+'-scope' and dispatch=='awaiting_notification'),
            'FROZEN_BROWSER_SCOPE_DISPATCH_REQUIRED')
    require((ranked and keys_match(scope_inputs,item_rank=rank)) or (not ranked and 'item_rank' not in scope_inputs),
            'FROZEN_BROWSER_ORDER_CHANGED')
    prior_key=previous_step_key(request)
    require(scope_inputs.get(prior_key)==inputs.get(prior_key)==decision.get(prior_key)
            and (not ranked or (verified_previous_step(root,request,request_ref,rank,scope_inputs)
                                and verified_previous_step(root,request,request_ref,rank,inputs)
                                and verified_previous_step(root,request,request_ref,rank,decision))),
            'EXACT_PREVIOUS_RANK_DELIVERY_REQUIRED')
    proof=(receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
    if direct_reply is not None or batch_order is not None:
        activated=stamp(decision.get('scope_activation_at')); replied=stamp(decision.get('confirmed_at'))
        require(activated and replied and activated>=replied and decision.get('scope_activation_at')==proof.get('observed_at'),
                'FROZEN_DIRECT_SCOPE_ACTIVATION_CHANGED')
    account=inputs.get('current_account_ref')
    require(account==scope_inputs.get('current_account_ref')==decision.get('current_account_ref')==proof.get('current_account_ref')
            and (account is None or ranked and acquisition=='project_folder'),'FROZEN_CURRENT_ACCOUNT_CHOICE_CHANGED')
    capacity=inputs.get('capacity_policy_ref')
    require(capacity==scope_inputs.get('capacity_policy_ref')==decision.get('capacity_policy_ref')==proof.get('capacity_policy_ref'),
            'FROZEN_CAPACITY_POLICY_CHANGED')
    if capacity is not None:
        require(ranked and acquisition=='project_folder','FROZEN_CAPACITY_POLICY_CHANGED')
        validate_elastic_capacity(root,request_ref,capacity)
    require(proof.get('transfer_request_ref')==request_ref
            and acquisition==proof.get('acquisition_scope')
            and proof.get('range_manifests')==[item['range_manifest_ref'] for item in items]
            and request.get('receive_target')==inputs.get('receive_target')==decision.get('receive_target')==proof.get('target')
            and all(item.get('receive_target')==request.get('receive_target') for item in items),
            'FROZEN_BROWSER_SCOPE_CHANGED')
    if ranked:
        require(keys_match(proof,cloud_submissions=0,account_matches=True,target_readback_verified=True),
                'FROZEN_BROWSER_SCOPE_RECEIPT_REQUIRED')
    bound=('resource_version_id','site_id','article_id','article_revision','queue_item_id')
    if not ranked:
        bound=(*bound,'item_rank')
    require(isinstance(ordered,list) and len(ordered)==len(items) and request.get('order_mode')==decision.get('order_mode')
            and all(type(before) is dict and all(before.get(key)==after.get(key) for key in bound)
                    for before,after in zip(ordered,items,strict=True)),
            'FROZEN_BROWSER_ORDER_CHANGED')


def keys_match(record, **expected):
    return isinstance(record,dict) and all(key in record and type(record[key]) is type(value) and record[key]==value
               for key,value in expected.items())


def historical_hold_for_scope(view, *, request_ref, scope_ref, receipt_ref, account_ref, item, fact, root=WORKSPACE, admission_clock=None):
    """Permit this selected mother folder past the exact obsolete local stop after a fresh official readback."""
    from lib.manual_verification import hold_id
    from transfer_requests import (CURRENT_ACCOUNT_SCOPE_MAX_SECONDS, DIRECT_USER_MESSAGE_ID, REQUEST_ID,
                                   current_account_selection, current_scope, no_target_name_collision)

    request,_=pin(request_ref,TRANSFER_REQUESTS,65_536,root)
    choice,_=pin(account_ref,DECISIONS,65_536,root)
    request_id=request.get('record_id')
    continuous=choice.get('record_type')=='dsh_account_continuity'
    require(isinstance(request_id,str) and REQUEST_ID.fullmatch(request_id)
            and request_ref['path']==TRANSFER_REQUESTS+request_id+'.json'
            and account_ref['path']==DECISIONS+request_id+'-current-account.json'
            and (request.get('transport_first') is True if continuous else (
                keys_match(choice,schema_version=1,record_type='user_current_dsh_account',producer='codex-control',
                           record_id=request_id+'-current-account',confirmation_actor='user',confirmation_channel='codex_direct_user_choice',
                           execution_allowed=False,request_ref=request_ref,origin='https://pan.baidu.com',target=fact['destination'])
                and isinstance(choice.get('user_message_reference'),str)
                and re.fullmatch(rf'(?:call_[a-f0-9]{{16,64}}|{DIRECT_USER_MESSAGE_ID})',choice['user_message_reference']))),
            'CURRENT_ACCOUNT_CHOICE_REQUIRED')
    scope_id,task,actual_ref=current_scope(root,request_id,request_ref)
    inputs=task.get('inputs') or {}; rank=inputs.get('item_rank'); ordered=request.get('items')
    identity={key:item[key] for key in ('article_id','resource_version_id','site_id','article_revision')}
    require(scope_ref==actual_ref and inputs.get('current_account_ref')==account_ref
            and isinstance(ordered,list) and type(rank) is int and 1<=rank<=len(ordered)
            and keys_match(ordered[rank-1],item_rank=rank,**identity)
            and fact['acquisition_scope']=='project_folder' and len(fact['roots'])==1,
            'CURRENT_ACCOUNT_SCOPE_CHANGED')
    receipt,_=pin(receipt_ref,RECEIPTS,65_536,root)
    proof=(receipt.get('result') or {}).get('dedicated_transfer_readback') or {}
    browser=proof.get('browser_binding'); receipt_at=stamp(proof.get('observed_at'))
    if continuous:
        preflight,_=pin(choice['source_preflight_ref'],RANGES,65_536,root)
        selected_at=stamp((preflight.get('account_continuity') or {}).get('observed_at'))
        prior_context=bool(selected_at and receipt_at and selected_at<=receipt_at)
    else:
        selection,_=pin(choice['official_receipt_ref'],RECEIPTS,65_536,root)
        original=(selection.get('result') or {}).get('dedicated_transfer_readback') or {}
        chosen_at=stamp(choice.get('confirmed_at')); selected_at=stamp(original.get('observed_at'))
        prior_context=(receipt.get('session_id')==selection.get('session_id')==choice.get('desktop_session_id')
            and keys_match(original,account_logged_in=True,cloud_submissions=0,transfer_request_ref=request_ref,
                           target=fact['destination'],target_readback_verified=True)
            and selected_at and chosen_at and receipt_at and selected_at<=chosen_at<=receipt_at)
    observed,_=capacity_readback(scope_ref,receipt_ref,request_ref,request_id,
                                 {**identity,'item_rank':rank,'share_sha256':fact['source_sha256']},'project_folder',root)
    occupancy=proof.get('target_occupancy') or {}
    require(valid_browser_binding(browser) and receipt.get('task_id')==scope_id
            and current_account_selection(root,account_ref,request_ref,browser,receipt.get('session_id'),readback_ref=receipt_ref)
            and prior_context
            and fresh(proof,CURRENT_ACCOUNT_SCOPE_MAX_SECONDS,admission_clock or datetime.now(timezone.utc))
            and keys_match(proof,current_account_ref=account_ref,account_matches=True,target_readback_verified=True,
                           current_official_challenge_visible=False,target=fact['destination'])
            and keys_match(observed,project_folder_visible=True,source_root_id=fact['roots'][0]['source_id'],
                           browser_tab_id=browser['panTab'],size_evidence=fact['size_evidence'])
            and no_target_name_collision(occupancy,fact['destination'],elastic=fact.get('capacity_policy_ref') is not None),
            'CURRENT_OFFICIAL_READBACK_INCOMPLETE')
    revalidate_capacity(proof.get('capacity'),fact['bytes'],clock=receipt_at,
                        capacity_policy_ref=fact.get('capacity_policy_ref'))
    frozen,_=pin(HISTORICAL_BAIDU_CHECKPOINT,'_ingest/wangzjk-to-pan/state/evidence/',65_536,root)
    old=frozen.get('existing_persisted_platform_gate')
    actual=[row for row in view.get('blocks',[]) if row.get('scope')=='platform:baidu' and row.get('resolved') is False]
    if not actual:
        return None
    require(view.get('control_phase')=='paused' and keys_match(frozen,current_work_item='165905',no_claim_for_share=True,
                                                              no_scope_change_or_cloud_write=True)
            and isinstance(old,list) and len(old)==1 and old==actual,'CURRENT_ACTUAL_PLATFORM_HOLD_UNCHANGED')
    return {**identity,'hold_id':hold_id(old[0]),'source_sha256':fact['source_sha256'],
            'target':fact['destination'],'receipt_ref':receipt_ref}


def scoped_historical_block(block,permission):
    from lib.manual_verification import hold_id

    return bool(permission and block.get('scope')=='platform:baidu' and block.get('resolved') is False
                and hold_id(block)==permission.get('hold_id'))


def item_block_scopes(view, items, facts, permission=None):
    if permission:
        require(len(items)==len(facts)==1
                and all(items[0].get(key)==permission[key] for key in ('article_id','resource_version_id','site_id','article_revision'))
                and facts[0]['source_sha256']==permission['source_sha256'] and facts[0]['destination']==permission['target'],
                'CURRENT_ACCOUNT_SCOPE_CHANGED')
    return ({row['scope'] for row in view.get('blocks',[]) if not row.get('resolved') and not scoped_historical_block(row,permission)}
            |{row['scope'] for row in view.get('invalid',[])})


def build_artifacts(task_ref,*,root=WORKSPACE,clock=None,expected_session=None,reconstruct_saved=False):
    """Only consumes the actual request handed to the session with a bound hash."""
    clock=clock or datetime.now(timezone.utc)
    task,_=pin(task_ref,TASKS,65_536,root); task_id=task_ref['path'][len(TASKS):-5]
    target,browser=(expected_session,None) if expected_session is not None else execution_target(task_ref,root)
    require(task.get('record_type')=='control_task' and task.get('target_session_id')==target and task.get('schema_version')==1
            and task.get('producer')=='codex-control' and task.get('state')=='ready' and task.get('plan_version')=='V4'
            and task_id==task.get('task_id') and task.get('demo') is not True,'EXACT_BOUND_TASK_REQUIRED')
    if browser is not None:
        route=execution_route(root)
        require((task.get('inputs') or {}).get('intake_binding')==route.get('intake_binding'),
                'FROZEN_TASK_INTAKE_CHANGED')
        require((task.get('inputs') or {}).get('kind')!='confirmed_transfer'
                or (task.get('inputs') or {}).get('scope_receipt_ref')==route.get('readback_ref'),
                'FROZEN_TASK_READBACK_CHANGED')
    require(task.get('authorization_ref') is not None,'NO_AUTHORIZED_LIVE_TRANSFER_TASK')
    decision,db=pin(task['authorization_ref'],DECISIONS,65_536,root)
    direct=decision.get('direct_reply') is not None
    earlier_user_decision=direct or decision.get('batch_order_ref') is not None
    activation=decision.get('scope_activation_at') if earlier_user_decision else decision.get('confirmed_at')
    admission_clock=None
    if browser is not None and (task.get('inputs') or {}).get('current_account_ref'):
        from transfer_requests import DISPATCHES, read_record

        attempt,_=read_record(root,DISPATCHES,task_id,missing=True,suffix='.attempt.json')
        accepted,_=read_record(root,DISPATCHES,task_id,missing=True,suffix='.accepted.json')
        identity={'taskId':task_id,'sha256':task_ref['sha256'],'sessionId':task['target_session_id']}
        if keys_match(attempt,**identity) and keys_match(accepted,accepted=True,**identity):
            start=stamp(attempt.get('at')); admitted=stamp(accepted.get('at'))
            if start and admitted and start<=admitted<=clock and fresh({'observed_at':activation},1800,admitted):
                admission_clock=admitted
    # A directly authorized task admitted on time keeps that original admission during its bounded execution.
    effective_at=admission_clock.isoformat() if earlier_user_decision and admission_clock is not None else activation
    if direct and admission_clock is not None:
        from transfer_requests import native_followup_time

        followup=native_followup_time(root,task_id,task_ref,task['target_session_id'],clock)
        if followup is not None:
            effective_at=followup.isoformat()
    renewed=None
    if decision.get('batch_order_ref') is not None and admission_clock is not None and not reconstruct_saved:
        renewed,renewed_ref=read_record(root,DISPATCHES,task_id,missing=True,suffix='.native-corrective-admission.json')
        if (renewed or {}).get('reason')=='FRESH_SCOPE_EXPIRED_BEFORE_CLAIM':
            from formal_folder_renewal import verify_renewal

            active,_=read_record(root,DISPATCHES,task_id,missing=True,suffix='.native-corrective-attempt.json')
            if active is not None:
                require(active.get('taskRef')==task_ref and active.get('planRef')==renewed.get('planRef')
                        and (active.get('corrective') or {}).get('admissionRef')==renewed_ref,
                        'CURRENT_FORMAL_SCOPE_RENEWAL_REQUIRED')
            require(verify_renewal(root,task_id,renewed,clock=clock,
                                 phase='execution' if active is not None else 'before_start'),
                    'CURRENT_FORMAL_SCOPE_RENEWAL_REQUIRED')
            effective_at=renewed['observed_at']
        else:
            renewed=None
    if decision.get('batch_order_ref') is not None and admission_clock is not None and not reconstruct_saved and renewed is None:
        from transfer_requests import NATIVE_SCOPE_CONTRACT_STOP

        first_receipt,_=read_record(root,RECEIPTS,task_id,missing=True)
        stop=((first_receipt or {}).get('result') or {}).get('confirmed_transfer') or {}
        if stop.get('reason')==NATIVE_SCOPE_CONTRACT_STOP and fresh({'observed_at':effective_at},1800,clock):
            from bootstrap_refresh import preflight_contract_refresh

            require(preflight_contract_refresh(root,task_id,task_ref,task,task['inputs']['scope_receipt_ref'],clock),
                    'CURRENT_PINNED_MOTHER_FOLDER_PREFLIGHT_REQUIRED')
    if (decision.get('batch_order_ref') is not None and admission_clock is not None
            and not reconstruct_saved and renewed is None and not fresh({'observed_at':effective_at},1800,clock)):
        from bootstrap_refresh import bootstrap_refresh_time

        # The frozen scope keeps its original admission clock. A new actual
        # readback can reopen only the unused first slot of this exact task.
        refreshed=bootstrap_refresh_time(root,task_id,task_ref,task,task['inputs']['scope_receipt_ref'],clock)
        if refreshed is not None:
            effective_at=refreshed.isoformat()
    require(decision.get('schema_version')==1 and decision.get('record_type')=='user_confirmation' and decision.get('producer')=='codex-control'
            and decision.get('state')=='confirmed' and decision.get('execution_allowed') is True and decision.get('confirmation_actor')=='user'
            and decision.get('demo') is not True and decision.get('authorized_task_id')==task_id
            and decision.get('operation')=='one_bounded_normal_baidu_ui_transfer_batch'
            and isinstance(decision.get('user_message_reference'),str) and 1<=len(decision['user_message_reference'])<=250
            and fresh({'observed_at':effective_at},1800,clock),'EXPLICIT_CODEX_RECORDED_USER_AUTHORIZATION_REQUIRED')
    sel,_=pin(task.get('inputs',{}).get('frozen_selection_ref'),DECISIONS,65_536,root)
    require(sel.get('schema_version')==1 and sel.get('record_type')=='frozen_transfer_selection' and sel.get('state')=='frozen'
            and sel.get('demo') is not True and decision.get('frozen_selection_ref')==task['inputs']['frozen_selection_ref'],'NO_FIXED_FROZEN_SELECTION')
    acquisition=task['inputs'].get('acquisition_scope')
    require(acquisition==sel.get('acquisition_scope')
            and ('acquisition_scope' in task['inputs'])==('acquisition_scope' in sel), 'EXACT_ACQUISITION_SCOPE_REQUIRED')
    require(task['inputs'].get('capacity_policy_ref')==sel.get('capacity_policy_ref'),'FROZEN_CAPACITY_POLICY_CHANGED')
    items=sel.get('items'); batch=sel.get('batch_id')
    require(isinstance(items,list) and 1<=len(items)<=4 and all(type(x) is dict for x in items)
            and isinstance(batch,str) and KEY.fullmatch(batch)
            and not re.fullmatch(r'CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]',batch,re.I),'BOUNDED_FROZEN_BATCH_REQUIRED')
    web_intent_binds(task,decision,items,root)
    revision=decision.get('order_revision')
    require(type(revision) is int and revision>=1,'INVALID_ORDER_REVISION')
    require(revision==1 and not any(k in sel or k in decision for k in ('previous_plan_ref','initial_confirmation_ref')),
            'BATCH_ORDER_REVISION_NOT_ENABLED_NO_REPLAY')
    auth_id='v4-'+digest([task_ref,batch,revision])[:40]
    plan={k:decision.get(k) for k in ('batch_id','confirmation_seq','confirmed_at','order_mode','order_revision','selection_sha256')}
    require(batch==plan['batch_id'] and all(sel.get(k)==decision.get(k) for k in ('order_revision','order_mode','selection_sha256','ordered_items_sha256'))
            and type(decision.get('revision')) is int and decision['revision']==plan['order_revision'],'CONFIRMED_SELECTION_REVISION_OR_ORDER_CHANGED')
    plan.update(schema_version=1,record_type='confirmed_plan',producer='dsh',state='confirmed',execution_allowed=True,revision=plan['order_revision'],items=items,
                record_id=batch,event_id=auth_id,observed_at=plan['confirmed_at'],confirmation_task_ref=task_ref)
    locked={k:sel[k] for k in ORDER_KEYS if k in sel}
    require(locked=={k:decision[k] for k in ORDER_KEYS if k in decision}
            and (not locked or type(locked.get('global_order_locked')) is bool
                 and locked['global_order_locked']==('batch_rank' in locked)), 'GLOBAL_ORDER_NOT_USER_BOUND')
    plan.update(locked)
    if acquisition is not None:
        plan['acquisition_scope']=acquisition
    user={k:plan[k] for k in ('batch_id','confirmation_seq','confirmed_at','order_mode','order_revision','selection_sha256','revision')}
    user.update(locked)
    if acquisition is not None:
        user['acquisition_scope']=acquisition
    user.update(schema_version=1,record_type='user_confirmation',producer='dsh-ui',record_id=auth_id,event_id=auth_id,state='confirmed',execution_allowed=True,
                observed_at=plan['confirmed_at'],confirmation_actor='user',ordered_items_sha256=decision.get('ordered_items_sha256'),
                confirmation_channel='codex_control_record_of_actual_user_reply',control_decision_ref=task['authorization_ref'])
    plan['authorization_ref']=reference(AUTH+auth_id+'.json',user)
    require(validate_confirmed_shape(plan) and receipt_binds(plan,bytes_for(user)) and user['ordered_items_sha256']==ordered_items_sha256(items), 'FROZEN_ORDER_OR_SCOPE_DIGEST_FAILED')
    require(len({x['article_id'] for x in items})==len(items) and len({x['source_id'] for x in items})==len(items),'DUPLICATE_FROZEN_ITEM')
    checked=[]
    for item in items:
        r,_=pin(item['range_manifest_ref'],RANGES,2_000_000,root);checked.append(range_facts(item,r,acquisition_scope=acquisition,root=root))
    if 'request_item_rank' in task['inputs']:
        receipt,_=pin(task['inputs']['scope_receipt_ref'],RECEIPTS,65_536,root)
        proof=receipt['result']['dedicated_transfer_readback']
        observations=proof.get('item_results')
        binding=proof.get('browser_binding')
        require(isinstance(binding,dict) and isinstance(binding.get('panTab'),str) and binding['panTab']
                and (browser is None or binding==browser) and isinstance(observations,list) and len(observations)==1
                and isinstance(observations[0],dict) and observations[0].get('browser_tab_id')==binding['panTab']
                and observations[0].get('canonical_share_sha256')==checked[0]['source_sha256'],
                'FROZEN_OPENED_SHARE_BINDING_CHANGED')
        if acquisition=='project_folder':
            fact=checked[0]; observed=observations[0]; size=fact['size_evidence']
            require(fact.get('capacity_policy_ref')==task['inputs'].get('capacity_policy_ref'),'FROZEN_CAPACITY_POLICY_CHANGED')
            scope_time=stamp(proof.get('observed_at')); size_time=stamp(size['observed_at'])
            require(observed.get('project_folder_visible') is True and keys_match(observed,root_count=1)
                    and observed.get('source_root_id')==fact['roots'][0]['source_id']
                    and observed.get('size_evidence')==size and scope_time and size_time
                    and 0<=(scope_time-size_time).total_seconds()<=300,
                    'FROZEN_PROJECT_FOLDER_EVIDENCE_CHANGED')
            if fact.get('capacity_policy_ref') is not None:
                revalidate_capacity(proof.get('capacity'),fact['bytes'],clock=scope_time,
                                    capacity_policy_ref=fact['capacity_policy_ref'])
            account_ref=task['inputs'].get('current_account_ref')
            if account_ref is not None and not reconstruct_saved:
                from transfer_requests import current_scope

                request_ref=task['inputs']['transfer_request_ref']
                request_id=Path(request_ref['path']).stem
                _,_,scope_ref=current_scope(root,request_id,request_ref)
                view=CrawlQueue(root/'_ingest/wangzjk-to-pan/state').status()
                # Admission binds the existing readback. Quota, occupancy and challenge are re-read by DSH before any write.
                fact['current_project_historical_hold']=historical_hold_for_scope(
                    view,request_ref=request_ref,scope_ref=scope_ref,receipt_ref=task['inputs']['scope_receipt_ref'],
                    account_ref=account_ref,item=items[0],fact=fact,root=root,admission_clock=admission_clock)
    return plan,user,reference(PLANS+batch+'.json',plan),checked


def load_for_execution(task_ref,plan_ref,*,root=WORKSPACE,clock=None):
    p,u,ref,facts=build_artifacts(task_ref,root=root,clock=clock)
    require(plan_ref==ref,'PLAN_NOT_FROM_THIS_USER_DECISION')
    current,pb=pin(plan_ref,PLANS,65_536,root); auth,ab=pin(p['authorization_ref'],AUTH,65_536,root)
    require(pb==bytes_for(p) and ab==bytes_for(u) and receipt_binds(current,ab),'FROZEN_PLAN_OR_AUTHORIZATION_CHANGED')
    return current,facts


def current_article(catalog, share_locations, item):
    aid=item['article_id']
    article=catalog.get(aid,{})
    require(item['site_id']==SITE and article.get('url')==ORIGIN+'/'+aid+'.html',
            'EXACT_AUTHORIZED_PUBLISHER_ENTRY_REQUIRED')
    if len(article.get('shares',[]))==1 and article.get('access_state')=='public':
        return article
    locations=share_locations.get((SITE,aid),())
    require('receive_target' in item and article.get('access_state') in ('unknown','public')
            and not article.get('shares') and len(locations)==1 and 'owner_export' in locations[0].origins,
            'EXACT_AUTHORIZED_PUBLISHER_ENTRY_REQUIRED')
    location=locations[0]
    return {**article,'shares':[{'url':location.url,'code':location.extraction_code}]}


def confirmed_entries(plan,facts,view,catalog,versions,ops,markers,*,owned=False,root=WORKSPACE,share_locations=None,current_hold=None):
    require(view['control_phase']=='paused' and (owned or not view['lease']['held']),'ORIGINAL_QUEUE_MUST_REMAIN_PAUSED_AND_EXCLUSIVE')
    permission=current_hold or (facts[0].get('current_project_historical_hold') if len(facts)==1 else None)
    block=item_block_scopes(view,plan['items'],facts,permission)
    require(not block&{'site','platform:baidu','platform:wangzjk'},'EXISTING_PLATFORM_HOLD_UNCHANGED')
    result=[]; used=set(); seen_share=set(); names=set()
    for x,scope in zip(plan['items'],facts,strict=True):
        aid=x['article_id']; a=current_article(catalog,share_locations or {},x); shares=a['shares']
        key=shares[0].get('url'); sk=source_key(key); ver=versions.get(x['resource_version_id'],{})
        linked=[o for o in ops if aid in o.get('article_ids',[]) or key==o.get('share_url')]
        require(not linked,'HISTORICAL_OR_UNKNOWN_OPERATION_NO_REPLAY')
        eligible=ver.get('selectable') is True or ('receive_target' in x and ver.get('requestable') is True
                                                  and not ver.get('action_pending'))
        require(sk and ver.get('article_id')==aid and ver.get('article_revision')==scope['article_revision'] and eligible
            and x['source_id']=='src_'+sk and sha256(key.encode()).hexdigest()==scope['source_sha256'] and key not in seen_share,'FROZEN_ARTICLE_VERSION_OR_SHARE_CHANGED')
        if 'receive_target' in x:
            from workspace_paths import validate_cloud_destination

            dest=validate_cloud_destination(x['receive_target'])
            require(dest==scope['destination'],'EXACT_RECEIVE_TARGET_CHANGED')
        else:
            folder=a.get('classification',{}).get('folder',''); dest=TARGET+'/'+folder
            require(folder and '/' not in folder and chr(92) not in folder and dest==scope['destination'],'EXACT_CLASSIFIED_DESTINATION_CHANGED')
        require(not block&{'article:'+aid,'share:'+key},'ARTICLE_OR_SHARE_HOLD_UNCHANGED')
        require(not any(m.get('article_id')==aid or m.get('share_sha256')==scope['source_sha256'] for m in markers),'DOWNLOADED_OR_CLEANED_OBJECT_NO_AUTOMATIC_REACQUIRE')
        kn={(dest,root_name_collision_key(z['name'])) for z in scope['roots']}
        require(not kn&names and not any((o.get('destination'),root_name_collision_key(r['name'])) in kn for o in ops for r in o.get('roots',[])), 'SAME_NAME_NEEDS_RECONCILIATION')
        require(x['item_rank'] not in used,'FROZEN_RANK_REUSED');used.add(x['item_rank']);names.update(kn);seen_share.add(key)
        result.append({'article':a,'share_url':key,'confirmed_item':x,'range':scope})
    return result


def review_selection(library,items,facts,*,root=WORKSPACE,owned=False,permission=None):
    state=root/'_ingest/wangzjk-to-pan/state'
    queue=CrawlQueue(state)
    marks=json.loads((state/'downloaded-project-markers.json').read_bytes())['entries']
    return confirmed_entries({'items':items}, facts, queue.status(), library.adapters[SITE].articles,
                             library.by_id, Journal(state).operations(), marks, root=root, owned=owned,
                             share_locations=library.share_locations,current_hold=permission)


def revalidate_capacity(fact,budget,*,floor=FLOOR,clock=None,capacity_policy_ref=None):
    if capacity_policy_ref is not None:
        from transfer_requests import elastic_capacity_observation

        require(floor==FLOOR and elastic_capacity_observation(fact,budget,clock=clock),'LIVE_OFFICIAL_CLOUD_CAPACITY_UNAVAILABLE')
        return
    require(type(fact) is dict and fact.get('allow') is True and fresh(fact,30,clock or datetime.now(timezone.utc))
        and type(fact.get('remaining_bytes')) is int and type(budget) is int and budget>0
        and fact.get('minimum_free_bytes')==floor and fact['remaining_bytes']-budget>floor,'LIVE_EXACT_PACKAGE_CAPACITY_RESERVE')


def exact_claim_input(entry,o):
    source=o.get('source') or {}; scope=entry['range']; now=datetime.now(timezone.utc)
    require(str(o.get('article_id'))==entry['article']['article_id'] and source.get('share_url')==entry['share_url']
        and o.get('selected_destination')==scope['destination'] and roots(source.get('roots'))==scope['roots']
        and type(o.get('declared_count')) is int and o['declared_count']==len(scope['roots']) and fresh(source,30,now), 'UNAPPROVED_SCOPE_OR_SELECTION')
    project_folder=scope.get('acquisition_scope')=='project_folder'
    live_budget=scope['bytes']
    if project_folder:
        observed=o.get('v4_project_folder') or {}; budget=scope['size_evidence']
        size=observed.get('size_bytes'); kind=observed.get('size_kind')
        same_exact=budget['kind']=='exact_bytes' and kind=='exact_bytes' and size==budget['bytes']
        within_upper=(budget['kind']=='upper_bound_bytes' and kind in ('exact_bytes','upper_bound_bytes')
                      and type(size) is int and size<=budget['bytes'])
        evidence=observed.get('evidence_class')
        direct=evidence=='normal_ui_official_folder_size' and 'basis_ref' not in observed
        carried=(evidence==ESTIMATE_EVIDENCE and budget.get('evidence_class')==ESTIMATE_EVIDENCE
                 and kind=='upper_bound_bytes' and size==budget['bytes']
                 and observed.get('basis_ref')==budget['basis_ref'])
        valid_number=type(size) is int and 0<size<2**53
        size_bound=(same_exact or within_upper) and (direct or carried) and valid_number
        if budget['kind']=='unknown':
            require(scope.get('capacity_policy_ref') is not None,'LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED')
            size_bound=((kind=='unknown' and size is None and evidence==UNKNOWN_SIZE_EVIDENCE and 'basis_ref' not in observed)
                        or (kind in ('exact_bytes','upper_bound_bytes') and valid_number and direct))
            live_budget=size if valid_number else None
        require('v4_recursive' not in o and keys_match(observed,acquisition_scope='project_folder', scope='selected_roots_only',
                    source_root_id=scope['roots'][0]['source_id'])
                and size_bound,
                'LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED')
    else:
        observed=o.get('v4_recursive') or {}
        require('v4_project_folder' not in o and observed.get('scope')=='recursive'
                and observed.get('evidence_class')=='normal_ui_exact_directory_listing', 'LIVE_RECURSIVE_RANGE_DRIFT_OR_EXPIRED')
    require(observed.get('range_manifest_sha256')==entry['confirmed_item']['range_manifest_ref']['sha256']
            and observed.get('source_revision')==entry['confirmed_item']['source_revision']
            and observed.get('whole_share') is True and fresh(observed,120,now),
            'LIVE_PROJECT_FOLDER_CAPACITY_OR_ROOT_CHANGED' if project_folder else 'LIVE_RECURSIVE_RANGE_DRIFT_OR_EXPIRED')
    revalidate_capacity(o.get('v4_capacity'),live_budget,capacity_policy_ref=scope.get('capacity_policy_ref'))


def queue_guard(view,ref,lock_sha,state_path):
    p=state_path/'.crawl-coordinator.lease'
    require(isinstance(lock_sha,str) and HEX.fullmatch(lock_sha) and p.resolve()==p and p.is_file(),'ACTUAL_ORIGINAL_COORDINATOR_LEASE_REQUIRED')
    raw=p.read_bytes();o=json.loads(raw)
    require(sha256(raw).hexdigest()==lock_sha and o.get('owner')=='v4:'+ref['sha256'][:24]
            and view.get('control_phase')=='paused' and view['lease']['held'],'ACTUAL_ORIGINAL_COORDINATOR_LEASE_CHANGED')


def claim_guard(o,queue,journal,*,clock=None):
    """Verify the current selected version before native occupancy and Journal claim."""
    v=o['v4']; task,ref,rank=(v[k] for k in ('task_ref','plan_ref','rank')); q=queue.status();queue_guard(q,ref,v.get('lease_sha256'),queue.state_dir)
    plan,facts=load_for_execution(task,ref,clock=clock)
    require(type(rank) is int and 1<=rank<=len(plan['items']),'NEXT_FROZEN_RANK_REQUIRED')
    # The exact verified success prefix of this uninterrupted invocation only.
    ops=journal.operations(); byshare={x['share_url']:x for x in ops}; done=v.get('prefix_operations',[])
    require(isinstance(done,list) and len(done)==rank-1 and len(set(done))==len(done),'INVALID_SUCCESS_PREFIX')
    from catalog_model import open_index
    lib=open_index(include_semantic_catalog=False)
    cat=lib.adapters[SITE].articles
    for n,k in enumerate(done):
        a=current_article(cat,lib.share_locations,plan['items'][n]); old=byshare.get(a['shares'][0]['url'])
        require(old and old['operation_id']==k and old['state']=='submitted' and old.get('receipt_success') is True,'FROZEN_PREFIX_NOT_ACTUALLY_SUBMITTED')
    # Own previous submitted rows cannot enter this call as new work.
    marks=json.loads((queue.state_dir/'downloaded-project-markers.json').read_bytes())['entries']
    current={**plan,'items':plan['items'][rank-1:]}; entries=confirmed_entries(current,facts[rank-1:],q,cat,lib.by_id,ops,marks,
                                                                           owned=True,share_locations=lib.share_locations)
    exact_claim_input(entries[0],o)
    fp=json.loads((queue.state_dir/'capacity-policy.json').read_bytes())
    require(fp.get('minimum_free_bytes')==FLOOR,'PERSISTED_CAPACITY_POLICY_CHANGED')
    binding={'plan_ref':ref,'task_ref':task,'queue_item_id':entries[0]['confirmed_item']['queue_item_id'],'item_rank':rank,
             'range_manifest_ref':entries[0]['confirmed_item']['range_manifest_ref'],'capacity_observation':o['v4_capacity']}
    if plan.get('acquisition_scope')=='project_folder':
        binding['acquisition_scope']='project_folder'
    historical=facts[rank-1].get('current_project_historical_hold')
    if historical:
        binding['current_project_historical_hold']=historical
    return binding, entries[0]['article'], facts[rank-1]['destination']


def main():
    mode=sys.argv[1]; body=json.loads(sys.argv[2]); task=body['task_ref']
    def emit(x):print(compact(x).decode(),flush=True)
    def opened_share(scopes):
        record,_=pin(task,TASKS,65_536)
        if 'request_item_rank' not in record['inputs']:
            return {}
        result={'ranked_source_sha256':scopes[0]['source_sha256']}
        if scopes[0].get('capacity_policy_ref') is not None:
            result['capacity_policy_ref']=scopes[0]['capacity_policy_ref']
        if scopes[0].get('current_project_historical_hold'):
            result['current_project_historical_hold']=scopes[0]['current_project_historical_hold']
        account_ref=record['inputs'].get('current_account_ref')
        if account_ref is not None:
            from transfer_requests import current_account_selection

            receipt,_=pin(record['inputs']['scope_receipt_ref'],RECEIPTS,65_536)
            proof=receipt['result']['dedicated_transfer_readback']
            result['current_account']=current_account_selection(WORKSPACE,account_ref,record['inputs']['transfer_request_ref'],
                                                                 proof['browser_binding'],record['target_session_id'],
                                                                 readback_ref=record['inputs']['scope_receipt_ref'])
        return result
    if mode=='stage':
        p,a,f,scopes=build_artifacts(task); from catalog_model import open_index
        permission=scopes[0].get('current_project_historical_hold') if len(scopes)==1 else None
        review_selection(open_index(include_semantic_catalog=False),p['items'],scopes,permission=permission)
        package_bytes=sum(v['bytes'] for v in scopes) if all(v['bytes'] is not None for v in scopes) else None
        emit({'plan':p,'authorization':a,'plan_ref':f,'authorization_ref':p['authorization_ref'],'plan_bytes':bytes_for(p).decode(),'authorization_bytes':bytes_for(a).decode(),'package_bytes':package_bytes,'browser_binding':execution_target(task)[1],**opened_share(scopes)});return
    if mode=='tap':
        ref=body['plan_ref']; q=CrawlQueue(BRANCH/'state'); view=q.status(); queue_guard(view,ref,body['lease_sha256'],q.state_dir)
        plan,scopes=load_for_execution(task,ref); rank=body['rank']; require(type(rank) is int and 1<=rank<=len(scopes),'NEXT_FROZEN_RANK_REQUIRED')
        opid=body['operation_id']; j=Journal(q.state_dir); pending=j.get(opid); require(pending['state']=='submission_unknown' and pending['ever_claimed'] is True,'DURABLY_CLAIMED_OPERATION_REQUIRED')
        cur=plan['items'][rank-1]; exact=scopes[rank-1]; from catalog_model import open_index
        lib=open_index(include_semantic_catalog=False); cat=lib.adapters[SITE].articles; marks=json.loads((q.state_dir/'downloaded-project-markers.json').read_bytes())['entries']
        a=current_article(cat,lib.share_locations,cur); v=lib.by_id.get(cur['resource_version_id'],{}); cal=sha256(pending['share_url'].encode()).hexdigest()
        blocks=item_block_scopes(view,[cur],[exact],exact.get('current_project_historical_hold'))
        require(not blocks&{'site','platform:baidu','platform:wangzjk','article:'+cur['article_id'],'share:'+pending['share_url']}
              and not any(m.get('article_id')==cur['article_id'] or m.get('share_sha256')==cal for m in marks)
              and a['shares'][0]['url']==pending['share_url'] and v.get('article_revision')==exact['article_revision']
              and pending['article_ids']==[cur['article_id']] and pending['destination']==exact['destination'] and roots(pending['roots'])==exact['roots'] and cal==exact['source_sha256'], 'FROZEN_BINDING_CHANGED_AFTER_CLAIM')
        emit({'ready':True});return
    require(mode=='lease','WRONG_ENTRY')
    ref=body['plan_ref']; q=CrawlQueue(BRANCH/'state')
    with q.lease('v4:'+ref['sha256'][:24]):
        p,s=load_for_execution(task,ref); from catalog_model import open_index
        permission=s[0].get('current_project_historical_hold') if len(s)==1 else None
        entries=review_selection(open_index(include_semantic_catalog=False),p['items'],s,owned=True,permission=permission)
        emit({'entries':entries,'lease_sha256':sha256(q.lock_path.read_bytes()).hexdigest(),'selection_sha256':p['selection_sha256'],'browser_binding':execution_target(task)[1],**opened_share(s)})
        for line in sys.stdin:
            msg=json.loads(line)
            if msg=={'close':True}:break
            require(msg.get('scope') in {'platform:baidu',*['share:'+x['share_url'] for x in entries]} and isinstance(msg.get('reason'),str),'HOLD_SCOPE_OUTSIDE_SELECTED_PLAN')
            scope=msg['scope']
            if scope=='platform:baidu' and s[0].get('current_project_historical_hold'):
                # A fresh challenge blocks this share even though the older platform stop remains immutable.
                scope='share:'+entries[0]['share_url']
            q.block_scope(scope,msg['reason'],evidence_ref=msg['evidence']);emit({'recorded':True})

if __name__=='__main__':
    try:main()
    except (OSError,ValueError,TypeError,KeyError,UnicodeError) as e:
        msg=str(e);print(compact({'blocked':msg if re.fullmatch(r'[A-Z0-9_]+',msg) else 'BOUND_INPUT_MISSING_OR_INVALID'}).decode(),flush=True)
        sys.exit(2)
