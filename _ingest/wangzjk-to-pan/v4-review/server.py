"""Loopback resource library, review and fixed operator jobs."""
from __future__ import annotations
import argparse
from collections import OrderedDict
from contextlib import closing
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from threading import Event, Lock, RLock, Thread
from time import monotonic
from time import perf_counter
from urllib.parse import parse_qs, urlsplit
from catalog_model import CATEGORIES, FILES, STATUS, ROOT, catalog_input_stamp, compact, digest, now, open_index

from production_bridge import LocalProjection, TEXTBOOK_SCOPE, TEXTBOOK_TOPIC
from catalog_decisions import analysis_decision, cross_author_playbooks
from catalog_progress import CatalogProgress, transfer_fields
from operator_status import latest_batch, review_progress
from confirm_gate import readiness
from course_followups import related_followups
from collect_public import collector_lock
from analysis_priority import AnalysisPriority, AnalysisPriorityError
from member_queue import MAX_LIMIT, DEFAULT_NON_PROJECTS, DEFAULT_OBSERVATIONS, build_worklist, read_backfill, read_non_projects, read_observations
from share_locations import MAX_BROWSER_IMPORT_BYTES, import_browser_share_locations, protected_owner_exports
from course_calendar import PARAMETERS as CALENDAR_PARAMETERS, CalendarRequestError, course_calendar
from pipeline_control import DEFAULT_PORT, JOBS, PipelineControl, RunBusy
from catalog_semantics import CATEGORY_ALIASES, PLATFORMS as PLATFORM_LABELS, KEY as ARTICLE_KEY
from catalog_semantics import CatalogStore, article_key
from catalog_topics import valid_browse_topic
from intro_inputs import intro_revision
from catalog_model import SEMANTIC_DB
from workspace_paths import BASE
from production_events import ProductionVersion
from cloud_cleanup_bridge import CloudCleanupCoordinator
from transfer_requests import (DECISIONS, DESKTOP_ACTIONS, MAX_BATCH, MAX_LOCAL_INTAKE_BYTES, ORDER_MODES,
                               READBACK_ACTIONS, REQUEST_ID, REQUESTS,
                               SCOPE_ID, SOURCE_FIELDS,
                               batch_control_status, change_batch_control,
                               current_scope, delivery_helper, desktop_paused, desktop_status, desktop_step, download_status,
                               project_folder_advance_ready, ranked_task_id, read_record, saved_request,
                               request_status as transfer_status,
                               scoped_project_folder_available, source_preflight_status,
                               submit_request as submit_transfer, transfer_destination_snapshot, verified_previous_step)

sys.path.append(str(ROOT.parent))
from lib.manual_verification import read_status as read_verification_status

INDEX={"/":("index.html","text/html"),"/style.css":("style.css","text/css"),"/app.js":("app.js","text/javascript"),"/catalog-facets.js":("catalog-facets.js","text/javascript"),"/production.js":("production.js","text/javascript"),
       "/priority.js":("priority.js","text/javascript"),"/priority.css":("priority.css","text/css"),
       "/selection.js":("selection.js","text/javascript"),
       "/member-import":("member-import.html","text/html"),"/member-import.js":("member-import.js","text/javascript"),
       "/courses":("courses.html","text/html"),"/courses.css":("courses.css","text/css"),"/courses.js":("courses.js","text/javascript"),
       "/control":("control.html","text/html"),"/control.css":("control.css","text/css"),"/control.js":("control.js","text/javascript")}
ID=re.compile(r'rv_[0-9a-f]{64}\Z')
DEFAULT={'q':'','category':'','subcategory':'','platform':'','status':'','site':'','from':'','to':'','order':'newest','view':'grid','selected':'0','baidu':'0','versions':'latest','page':1,'scroll':0}
MAX_ID=5000
DRAFT_ENTRY_LIMIT=60
MAX_MULTI_REMOVE_BODY=(len('rv_')+64+3) * MAX_ID + 256
CATALOG_PAGE_LIMITS=(16,20,24,28,32)
PRODUCTION_INTEGRATION = 'v4-unified-intake-20261203-036'
RESOURCE_FILTERS=('q','category','subcategory','platform','status','site','from','to','order','baidu','versions')
RESOURCE_CACHE_SIZE=12
RESOURCE_CACHE_ROWS=48_000

class RequestError(Exception):
    def __init__(self, code, msg, *, reason=None): self.code=code; self.msg=msg; self.reason=reason


def analysis_setup(consumer):
    if consumer is None:
        return None
    return {'engine': 'codex', 'model': consumer['model'], 'reasoning_effort': consumer['reasoning_effort'],
            'proof': digest(consumer)}


def planned_analysis(workspace, window):
    from course_auto_queue import planned_group_consumer

    tail = window.get('draft_tail') if window and not window['saved_group_id'] else None
    return planned_group_consumer(workspace, Path(tail['prior_group_ref']['path']).stem) if tail else None


def approved_analysis_setup(workspace):
    from course_auto_queue import approved_consumer

    try:
        return analysis_setup(approved_consumer(workspace))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        return None


def analysis_batch_order(choice):
    return digest([choice['revision'], choice['ids'], choice['bindings']])


def analysis_batch_proof(snapshot, order):
    return digest(['analysis_batch_v1', snapshot, order])


def pending_batch_ids(choice, window):
    return choice['ids'][window['offset']:] if window and not window['saved_group_id'] else []


def filters(a, library):
    if type(a) is not dict or a.keys()-DEFAULT.keys()-{'limit'}:raise RequestError(400,'未知筛选参数')
    f={**DEFAULT,**a}
    for k in ('q','category','subcategory','platform','status','site','from','to','order','view','selected','baidu','versions'):
        if not isinstance(f[k],str) or len(f[k])>250 or '\x00' in f[k]:raise RequestError(400,'筛选参数无效')
    category= CATEGORY_ALIASES.get(f['category'],f['category'])
    if (not valid_browse_topic(category, f['subcategory'])
            or f['platform'] and f['platform'] not in PLATFORM_LABELS
            or f['status'] and f['status'] not in STATUS
            or f['site'] and f['site'] not in {x['id'] for x in library.sites}
            or f['order'] not in ('title','oldest','newest') or f['view'] not in ('grid','list')
            or f['versions'] not in ('latest','all')
            or f['selected'] not in ('0','1') or f['baidu'] not in ('0','1')):
        raise RequestError(400,'筛选范围无效')
    try:
        for k in ('from','to'):
            if f[k] and (len(f[k])!=10 or date.fromisoformat(f[k]).isoformat()!=f[k]):raise ValueError()
        if f['from'] and f['to'] and f['from']>f['to']:raise ValueError()
        for k,L,H in [('page',1,100000),('scroll',0,2**24)]:
            if type(f[k]) is str and f[k].isascii() and len(f[k])<=9 and f[k].isdigit():f[k]=int(f[k])
            if type(f[k]) is not int or not L<=f[k]<=H:raise ValueError()
    except (ValueError,TypeError):raise RequestError(400,'页码、滚动或日期无效') from None
    if 'limit' in f:
        limit=f['limit']
        if isinstance(limit,str) and limit.isascii() and len(limit)==2 and limit.isdigit():limit=int(limit)
        if type(limit) is not int or limit not in CATALOG_PAGE_LIMITS:
            raise RequestError(400,'每页数量无效')
        f['limit']=limit
    return f


def select_page(rows,f):
    limit=f.get('limit',12 if f['view']=='grid' else 16)
    pages=max(1,(len(rows)+limit-1)//limit); page=min(f['page'],pages)
    return rows[(page-1)*limit:page*limit],page,pages,limit


def requestable(row):
    return not row.get('action_pending') and row.get('requestable',row.get('selectable')) is True


class Draft:
    """Single fixed DB in data/ or a test's private directory. Revision CAS is transactional."""
    def __init__(self, path, lib):
        self.path=Path(path).absolute(); self.lib=lib
        if self.path.parent.resolve(strict=True)!=self.path.parent or self.path.resolve()!=self.path or self.path.is_symlink():
            raise ValueError('unsafe draft path')
    def connect(self):
        if self.path.resolve()!=self.path or self.path.is_symlink():raise ValueError('unsafe draft path')
        c=sqlite3.connect(self.path,timeout=3)
        c.execute('CREATE TABLE IF NOT EXISTS draft (single INTEGER PRIMARY KEY CHECK(single=1), body TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS review (identity TEXT PRIMARY KEY, body TEXT NOT NULL)')
        return c
    @staticmethod
    def blank():return {'revision':0,'ids':[],'prefs':dict(DEFAULT),'bindings':{},'updated_at':None}
    @classmethod
    def load(cls,c):
        row=c.execute('SELECT body FROM draft WHERE single=1').fetchone()
        return json.loads(row[0]) if row else cls.blank()
    def read(self):
        if not self.path.exists():return self.blank()
        c=self.connect()
        try:return self.load(c)
        finally:c.close()
    def entry(self,key,d):
        row=self.lib.by_id.get(key)
        if not row:return {'id':key,'title':'资料待重新核对','selectable':False,'requestable':False,'scope':'unknown','blocked_reason':'需要重新核对已选资料。'}
        s=self.lib.summary(row); stale=d['bindings'].get(key)!=self.bind(row)
        if stale:s={**s,'stale':True,'selectable':False,'requestable':False,'blocked_reason':'文章或证据版本改变，须取消后重新人工确认。'}
        return s
    @staticmethod
    def bind(r):return {k:r[k] for k in ('article_revision','source_id','source_revision','site_id','article_id','scope')}
    def show(self,d,entries=True):
        r={k:v for k,v in d.items() if k!='bindings'}
        if entries:r['entries']=[self.entry(i,d) for i in d['ids']]
        return r

    def show_page(self, d, page):
        ids = d['ids']
        pages = max(1, (len(ids)+DRAFT_ENTRY_LIMIT-1)//DRAFT_ENTRY_LIMIT)
        page = min(page, pages)
        offset = (page-1)*DRAFT_ENTRY_LIMIT
        return {**self.show(d, False), 'entry_page': page, 'entry_page_limit': DRAFT_ENTRY_LIMIT,
                'entries': [self.entry(key,d) for key in ids[offset:offset+DRAFT_ENTRY_LIMIT]],
                'can_review': bool(ids) and all(requestable(row := self.lib.by_id.get(key,{}))
                    and d['bindings'].get(key)==self.bind(row) for key in ids)}

    def mutate(self,body):
        allowed={'revision','action','id','selected','scope','filter','position','prefs','expected_count','snapshot_id','article_key','compact','ids'}
        if type(body) is not dict or body.keys()-allowed or type(body.get('revision')) is not int:raise RequestError(400,'缺草稿版本或含未知字段')
        if 'compact' in body and type(body['compact']) is not bool:
            raise RequestError(400,'草稿显示方式无效')
        action = body.get('action')
        if action == 'remove_many':
            removed = body.get('ids')
            if (body.keys()-{'revision','action','ids','compact'} or not isinstance(removed,list)
                    or not 1<=len(removed)<=MAX_ID
                    or any(not isinstance(key,str) or not ID.fullmatch(key) for key in removed)):
                raise RequestError(400,'请选择要取消的资料')
        elif 'ids' in body:
            raise RequestError(400,'无效的草稿范围')
        c=self.connect()
        try:
            c.execute('BEGIN IMMEDIATE'); d=self.load(c); ids=d['ids']
            if body['revision']!=d['revision']:raise RequestError(409,'草稿已被另一页更新，请重读，不会自动重试')
            if 'snapshot_id' in body and body['snapshot_id']!=self.lib.snapshot_id:raise RequestError(409,'目录版本已更新，请重新核对范围')
            def append(keys):
                valid=[k for k in keys if isinstance(k,str) and requestable(self.lib.by_id.get(k,{}))]
                if len(valid)!=len(keys):raise RequestError(422,'已有存档或受限项目不能加入转存清单')
                seen=set(ids)
                for k in valid:
                    if k not in seen:
                        ids.append(k); seen.add(k); d['bindings'][k]=self.bind(self.lib.by_id[k])
            k=body.get('id')
            if action in ('toggle','remove','move') and (not isinstance(k,str) or not ID.fullmatch(k)):raise RequestError(400,'无效的资料版本 ID')
            if action=='toggle':
                if type(body.get('selected')) is not bool:raise RequestError(400,'需要明确勾选状态')
                if body['selected']:
                    token=body.get('article_key')
                    if token is not None:
                        row=self.lib.exact_article(k,token) if isinstance(token,str) and ARTICLE_KEY.fullmatch(token) else None
                        if not row or not requestable(row):
                            raise RequestError(422,'当前资料归属待核实，未加入清单。')
                    elif hasattr(self.lib,'semantic_rows') and len(self.lib.by_id.get(k,{}).get('sources',[]))!=1:
                        raise RequestError(422,'请选择明确的来源资料。')
                    append([k])
                elif k in ids:ids.remove(k); d['bindings'].pop(k,None)
            elif action=='remove':
                if k in ids:ids.remove(k); d['bindings'].pop(k,None)
            elif action=='remove_many':
                discard=set(removed)
                ids[:]=[item for item in ids if item not in discard]
                for item in discard:
                    d['bindings'].pop(item,None)
            elif action=='clear':ids.clear();d['bindings'].clear()
            elif action=='move':
                n=body.get('position')
                if k not in ids or type(n) is not int or not 1<=n<=len(ids):raise RequestError(400,'无效的草稿位置')
                ids.remove(k); ids.insert(n-1,k)
            elif action=='prefs':d['prefs']=filters(body.get('prefs'),self.lib)
            elif action=='bulk':
                if body.get('scope') not in ('page','filtered','site_all') or body.get('snapshot_id')!=self.lib.snapshot_id or type(body.get('expected_count')) is not int:
                    raise RequestError(409,'必须先核对该目录快照的全选范围及精确数量')
                f=filters(body.get('filter',{}),self.lib)
                if body['scope']=='site_all':f={**DEFAULT,'order':f['order']}
                candidates=self.lib.match(f,set(ids))
                if body['scope']=='page':candidates=select_page(candidates,f)[0]
                keys=[r['id'] for r in candidates if requestable(r)]
                if len(keys)!=body['expected_count']:raise RequestError(409,'全选的可选数量已变化，请重新核对')
                append(keys)
            else:raise RequestError(400,'不支持的草稿动作')
            if len(ids)>MAX_ID:raise RequestError(422,'草稿规模超出安全上限')
            d['revision']+=1;d['updated_at']=now()
            c.execute('INSERT OR REPLACE INTO draft(single,body) VALUES(1,?)',(compact(d).decode(),));c.commit()
            return self.show(d, not body.get('compact'))
        finally:c.close()
    def freeze(self,b, *, single_resource=None):
        if type(b) is not dict or set(b)!={'revision','order_mode'} or type(b['revision']) is not int or b['order_mode'] not in ('ready_ordered','strict'):
            raise RequestError(400,'复核需要当前草稿版本和明确顺序模式')
        c=self.connect()
        try:
            c.execute('BEGIN IMMEDIATE');d=self.load(c)
            if b['revision']!=d['revision']:raise RequestError(409,'草稿版本改变，未冻结')
            if single_resource is not None and single_resource not in d['ids']:
                raise RequestError(409, '本组资料已从清单移除，请重新核对。')
            ids = d['ids'] if single_resource is None else [single_resource]
            bindings = d['bindings'] if single_resource is None else {single_resource: d['bindings'][single_resource]}
            if not ids:raise RequestError(422,'没有已勾选资料')
            if any(not requestable(self.entry(k,d)) for k in ids):raise RequestError(409,'有过期或不可选资料，未保存顺序')
            key=digest([getattr(self.lib,'operations_snapshot_id',self.lib.snapshot_id),d['revision'],ids,bindings,b['order_mode']]); old=c.execute('SELECT body FROM review WHERE identity=?',(key,)).fetchone()
            if old:return json.loads(old[0])
            items=[]
            for n,k in enumerate(ids,1):
                r=self.lib.by_id[k]; items.append({'queue_item_id':'draft_'+digest([key,k]),'resource_version_id':k,
                    **{x:r[x] for x in ('article_revision','site_id','article_id','source_id','source_revision')},
                    'range_manifest_ref':None,'item_rank':n,'transfer_task_id':None})
            from v4_exchange import selection_sha256
            v={'schema_version':1,'record_type':'draft_review','producer':'dsh','event_id':'draft_'+key,'revision':d['revision'],
                'observed_at':now(),'created_at':now(),'state':'draft_review','execution_allowed':False,'authorization_ref':None,
                'order_mode':b['order_mode'],'items':items,'selection_sha256':selection_sha256(items),'scope':'local_review_not_authority',
                'verified_remaining_bytes':None,'blocked_reason':'资料范围、实际余量和用户明确授权未核；本记录不是 confirmed_plan，不能执行。'}
            c.execute('INSERT INTO review VALUES(?,?)',(key,compact(v).decode()));c.commit();return v
        finally:c.close()

    def saved_review(self, request, workspace, *, include_received=False):
        event_id = request.get('review_id', '')
        if not re.fullmatch(r'draft_[a-f0-9]{64}', event_id) or not self.path.is_file():
            return None
        with closing(self.connect()) as connection:
            found = connection.execute('SELECT body FROM review WHERE identity=?', (event_id[6:],)).fetchone()
        if not found:
            return None
        review = json.loads(found[0])
        items = request['items']
        fields = ('resource_version_id', *SOURCE_FIELDS, 'queue_item_id', 'item_rank')
        if (review['selection_sha256'] != request['selection_sha256'] or review['order_mode'] != request['order_mode']
                or review['revision'] != request['draft_revision'] or review['event_id'] != event_id
                or len(review['items']) != len(items)):
            return None
        unavailable = set()
        for item, original in zip(items, review['items'], strict=True):
            key = item['resource_version_id']
            row = self.lib.by_id.get(key, {})
            if (any(item[field] != original[field] for field in fields)
                    or any(item[field] != row.get(field) for field in SOURCE_FIELDS)):
                return None
            if not requestable(row):
                unavailable.add(item['item_rank'])
        if unavailable and not unavailable <= self.completed_ranks(workspace, request, include_received):
            return None
        return review

    @staticmethod
    def completed_ranks(workspace, request, include_received):
        if request['order_mode'] != 'strict':
            return set()
        request_id = request['record_id']
        persisted, ref = read_record(workspace, REQUESTS, request_id, missing=True)
        if persisted != request:
            return set()
        _, scope, _ = current_scope(workspace, request_id, ref)
        inputs = (scope or {}).get('inputs') or {}
        rank = inputs.get('item_rank')
        if inputs.get('acquisition_scope') != 'project_folder' or type(rank) is not int or not 1 <= rank <= len(request['items']):
            return set()
        if rank > 1 and not verified_previous_step(workspace, request, ref, rank, inputs):
            return set()
        done = set(range(1, rank))
        if not include_received:
            return done
        # Only the projection and proof-sealing worker may consume the active
        # item's completed intake. A new external action still needs eligibility.
        report = transfer_status(workspace, request_id)
        child = ranked_task_id(request_id, rank)
        if report.get('active_task_id') != child or report.get('active_item_rank') != rank:
            return done
        if report['state'] == 'projects_delivered':
            return done | {rank}
        if report['state'] != 'execution_response_received':
            return done
        item = request['items'][rank - 1]
        item_id = item['queue_item_id']
        intake, _ = read_record(workspace, '_exchange/codex/intake/', item_id, missing=True,
                                max_bytes=MAX_LOCAL_INTAKE_BYTES)
        if (intake and intake.get('record_type') == 'local_intake' and intake.get('producer') == 'codex-course'
                and intake.get('state') == 'matched' and intake.get('record_id') == intake.get('queue_item_id') == item_id
                and intake.get('batch_id') == child and intake.get('resource_version_id') == item['resource_version_id']
                and intake.get('download_complete') is True and intake.get('analysis_ready') is True
                and intake.get('download_authorization_ref') and intake.get('download_receipt_ref')):
            done.add(rank)
        return done


class LiveSnapshot:
    """Serve an accepted view; the existing coordinator refreshes changed local inputs."""
    def __init__(self, library, draft, local, watch=None, catalog_db=None):
        self.catalog_db=catalog_db
        self.watch=(watch,) if isinstance(watch,Path) else tuple(watch or ());self.lock=RLock();self.current=(library,draft,local)
        self.refresh_guard=Lock()
        self.last_attempt=self.version() if self.watch else None;self.pending=False
        if self.watch and hasattr(library, 'catalog_inputs_stamp') and (
            library.catalog_inputs_stamp != catalog_input_stamp()
            or catalog_db is not None and library.catalog_revision != CatalogStore(catalog_db).revision()
        ):
            # A collector can publish between building the index and starting the server.
            self.last_attempt = None
        self.progress = None
        self.resource_cache = OrderedDict()

    def resource_matches(self, library, filters, selected):
        selected_only = filters['selected']=='1'
        key = tuple(filters.get(field,'') for field in RESOURCE_FILTERS)
        with self.lock:
            if not selected_only and self.current[0] is library and key in self.resource_cache:
                self.resource_cache.move_to_end(key)
                return self.resource_cache[key]
        all_resources = getattr(library,'catalog_all',None)
        use_all = all_resources is not None and not selected_only and all(
            filters.get(field) == DEFAULT[field] for field in RESOURCE_FILTERS)
        rows = all_resources if use_all else library.match(filters,selected)
        sources, versions = set(), set()
        count, pending = 0, 0
        for row in rows:
            sources.update(row.get('_matched_sources',(row.get('article_key',row['id']),)))
            versions.update(row.get('_matched_versions',(row.get('display_id',row['id']),)))
            count += requestable(row)
            pending += bool(row.get('action_pending'))
        sources.discard(None)
        versions.discard(None)
        result = rows, len(sources), len(versions), count, pending
        with self.lock:
            if not selected_only and self.current[0] is library:
                self.resource_cache[key]=result
                self.resource_cache.move_to_end(key)
                while len(self.resource_cache)>1 and (len(self.resource_cache)>RESOURCE_CACHE_SIZE
                        or sum(len(entry[0]) for entry in self.resource_cache.values())>RESOURCE_CACHE_ROWS):
                    self.resource_cache.popitem(last=False)
        return result

    def resource_progress(self, library, local):
        with self.lock:
            if self.progress is None or self.progress.library is not library:
                self.progress = CatalogProgress(library, local)
            return self.progress

    def version(self):
        versions = []
        paths = self.watch + protected_owner_exports()
        for position,path in enumerate(paths):
            try:
                if path.resolve(strict=True)!=path or not path.is_file():raise ValueError('unbound checkpoint')
                stat=path.stat();versions.append((path,stat.st_mtime_ns,stat.st_size,stat.st_ino))
            except FileNotFoundError:
                if position==0:raise
                versions.append(None)
        if self.catalog_db is not None:
            versions.append((CatalogStore(self.catalog_db).revision(),intro_revision(self.catalog_db)))
        return tuple(versions)

    def get(self):
        with self.lock:
            if not self.watch:return (*self.current,False)
            try:
                self.pending=self.version()!=self.last_attempt
            except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):self.pending=True
            return (*self.current,self.pending)

    def refresh(self):
        if not self.watch or not self.refresh_guard.acquire(blocking=False):return
        try:
            key=self.version()
            with self.lock:
                if key==self.last_attempt:return
                self.pending=True
                cur,draft,local=self.current
            # A bulk producer owns this existing lock. Keep serving the last accepted view until it commits.
            for source in self.watch:
                if source.name == 'codex-public.json':
                    with collector_lock(source):
                        pass
            lib=open_index()
            if self.version()!=key:raise ValueError('checkpoint moved')
            public_changed=lib.snapshot_id!=cur.snapshot_id
            operations_changed=getattr(lib,'operations_snapshot_id',lib.snapshot_id)!=getattr(cur,'operations_snapshot_id',cur.snapshot_id)
            replacement=(lib,Draft(draft.path,lib),LocalProjection(lib) if operations_changed else local)
            with self.lock:
                if self.current[0] is not cur or self.version()!=key:raise ValueError('checkpoint moved')
                if public_changed or lib.share_locations!=cur.share_locations:
                    self.current=replacement
                    self.resource_cache.clear()
                self.last_attempt=key
                self.pending=False
        except (OSError,ValueError,TypeError,KeyError,sqlite3.Error):
            with self.lock:self.pending=True
        finally:self.refresh_guard.release()


class Handler(BaseHTTPRequestHandler):
    server_version='WAReview/4'
    def setup(self):
        super().setup(); self.connection.settimeout(8)
    def log_message(self,*args):pass
    def send(self,code,body,content='application/json'):
        if not isinstance(body,bytes):body=compact(body)
        self.send_response(code);self.send_header('Content-Type',content+'; charset=UTF-8'); self.send_header('Content-Length',str(len(body)))
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' https://www.wangzjk.com; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; form-action 'none'")
        self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','DENY')
        self.send_header('Cache-Control','no-store')
        try:
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # A navigation can cancel an in-flight progress read after its response is ready.
            self.close_connection = True
    def member_worklist(self, query):
        origins = self.headers.get_all('Origin', [])
        if self.headers.get_all('Sec-Fetch-Site', []) != ['same-origin'] or origins not in ([], ['http://'+self.server.authority]):
            raise RequestError(403, '请从本机的链接导入页读取')
        try:
            params = parse_qs(query, keep_blank_values=True, max_num_fields=2)
            if set(params) - {'limit', 'resume'} or any(len(values) != 1 for values in params.values()):
                raise ValueError()
            amount = params.get('limit', ['72'])[0]
            resume = params.get('resume', ['1'])[0]
            if not re.fullmatch(r'[1-9][0-9]{0,2}', amount) or not 1 <= int(amount) <= MAX_LIMIT or resume not in ('0', '1'):
                raise ValueError()
        except ValueError:
            raise RequestError(400, '本次读取数量或方式无效') from None
        with self.server.snapshot.lock:
            library, _, _, pending = self.server.snapshot.get()
            if pending:
                raise RequestError(503, '资料目录正在更新，请稍后再读取')
            before_id = read_backfill()['before_id'] if resume == '1' else None
            worklist = build_worklist(library, read_observations(DEFAULT_OBSERVATIONS),
                                      non_projects=read_non_projects(DEFAULT_NON_PROJECTS),
                                      limit=int(amount), before_id=before_id)
        return self.send(200, worklist)
    def save_member_progress(self):
        if (self.headers.get_all('Origin', []) != ['http://'+self.server.authority]
                or self.headers.get_all('Sec-Fetch-Site', []) != ['same-origin']
                or self.headers.get_content_type() != 'application/json' or self.headers.get_all('Transfer-Encoding')):
            raise RequestError(403, '请从本机的链接导入页保存')
        from member_progress import REPORT_BYTES, record_batch

        length = self.headers.get_all('Content-Length', [])
        if len(length) != 1 or not re.fullmatch(r'[0-9]{1,5}', length[0]) or not 1 <= int(length[0]) <= REPORT_BYTES:
            raise RequestError(413, '本批结果为空或超出长度，请分批保存')
        try:
            raw = self.rfile.read(int(length[0]))
            if len(raw) != int(length[0]):
                raise ValueError()
            body = json.loads(raw.decode('utf-8'))
            if type(body) is not dict or set(body) != {'advance', 'report'} or type(body['advance']) is not bool:
                raise ValueError()
        except (UnicodeError, ValueError, RecursionError):
            raise RequestError(400, '请检查本批核对结果的格式') from None
        try:
            with self.server.snapshot.lock:
                result = record_batch(body['report'], advance=body['advance'])
        except ValueError:
            return self.send(409, {'error': '请重新读取待采清单，核对本批项目和采集位置后再保存。'})
        except OSError:
            return self.send(503, {'error': '暂时无法保存。请保留本批结果，稍后重试。'})
        return self.send(200, result)
    def start_control_run(self):
        if (self.headers.get_all('Origin', []) != ['http://' + self.server.authority]
                or self.headers.get_all('Sec-Fetch-Site', []) != ['same-origin']
                or self.headers.get_content_type() != 'application/json' or self.headers.get_all('Transfer-Encoding')):
            raise RequestError(403, '请从本机控制台启动操作')
        size = self.headers.get_all('Content-Length', [])
        if len(size) != 1 or not re.fullmatch(r'[0-9]{1,3}', size[0]) or not 1 <= int(size[0]) <= 160:
            raise RequestError(413, '操作请求长度无效')
        try:
            raw = self.rfile.read(int(size[0]))
            if len(raw) != int(size[0]):
                raise ValueError()
            body = json.loads(raw.decode('utf-8'))
            if type(body) is not dict or set(body) != {'action'} or type(body['action']) is not str or body['action'] not in JOBS:
                raise ValueError()
        except (ValueError, UnicodeError, RecursionError):
            raise RequestError(400, '该控制台操作不可用') from None
        try:
            return self.send(202, self.server.control.start(body['action']))
        except RunBusy as error:
            return self.send(409, {'error': str(error)})
    def change_workspace_paths(self):
        from workspace_paths import activate_version, preflight, rollback_version, save_version, verify_cloud_destination

        if (self.headers.get_all('Origin', []) != ['http://' + self.server.authority]
                or self.headers.get_all('Sec-Fetch-Site', []) != ['same-origin']
                or self.headers.get_content_type() != 'application/json' or self.headers.get_all('Transfer-Encoding')):
            raise RequestError(403, '请从本机控制台管理保存位置')
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,4}', lengths[0]) or not 1 <= int(lengths[0]) <= 8000:
            raise RequestError(413, '路径请求长度无效')
        try:
            raw = self.rfile.read(int(lengths[0]))
            if len(raw) != int(lengths[0]):
                raise ValueError('路径请求不完整')
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError('请重新打开路径设置')
            action = body.pop('action', 'preview')
            operations = {
                'preview': (preflight, {'proposal', 'revision'}),
                'save': (save_version, {'proposal', 'revision', 'proposal_id'}),
                'activate': (activate_version, {'version_id', 'revision'}),
                'rollback': (rollback_version, {'revision'}),
                'verify_cloud': (verify_cloud_destination, {'path', 'revision'}),
            }
            choice = operations.get(action) if isinstance(action, str) else None
            if not choice or set(body) != choice[1]:
                raise ValueError('请重新打开路径设置')
            result = choice[0](**body, workspace=self.server.path_workspace)
            if 'path_config' in result:
                result['catalog_in_use'] = self.server.catalog_directory
            return self.send(200, result)
        except (OSError, ValueError, TypeError, RecursionError) as error:
            raise RequestError(422, str(error) if isinstance(error, ValueError) else '无法核对该路径') from None
    def transfer_body(self, *, maximum=2048, action='转存'):
        if not self.server.confirmation_enabled:
            raise RequestError(403, f'当前服务未连接本机{action}入口。')
        if (self.headers.get_all('Origin') != ['http://' + self.server.authority]
                or self.headers.get_content_type() != 'application/json'
                or self.headers.get('Sec-Fetch-Site') != 'same-origin'
                or self.headers.get('Transfer-Encoding')):
            raise RequestError(403, f'请从本机页面操作{action}。')
        sizes = self.headers.get_all('Content-Length', [])
        if len(sizes) != 1 or not re.fullmatch(r'[1-9][0-9]{0,4}', sizes[0]) or int(sizes[0]) > maximum:
            raise RequestError(413, '请求长度无效。')
        raw = self.rfile.read(int(sizes[0]))
        try:
            body = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeError):
            raise RequestError(400, '请求数据不可解析。') from None
        if len(raw) != int(sizes[0]) or type(body) is not dict:
            raise RequestError(400, '请求数据不可解析。')
        return body

    def analysis_batch_preview(self, lib, draft, local, pending):
        from grouped_acquisition import (GROUP_SIZE, MAX_ANALYSIS_BATCH, draft_group_window,
                                         find_analysis_batch, groups_allow_submission)

        workspace = self.server.path_workspace
        choice = draft.read()
        order = analysis_batch_order(choice)
        batch = {'proof': analysis_batch_proof(lib.snapshot_id, order), 'maximum_items': MAX_ANALYSIS_BATCH,
                 'item_count': len(choice['ids']), 'ordered_items': [], 'can_submit': False}
        window, destination, setup = None, None, None
        if self.server.confirmation_enabled and choice['ids']:
            try:
                saved = find_analysis_batch(workspace, choice['revision'], choice['ids'], draft_order_sha256=order)
                if saved:
                    root, _ = saved
                    batch.update(proof=analysis_batch_proof(root['snapshot_id'], order),
                                 existing_group_id=root['record_id'], item_count=len(root['analysis_plan']['reviews']))
                else:
                    window = draft_group_window(workspace, choice, lib.by_id, lib.snapshot_id, verify_bytes=False)
                    ids = pending_batch_ids(choice, window)
                    batch['item_count'] = len(ids)
                    if window['saved_group_id']:
                        batch['message'] = '原组仍在办理，请先从进行中查看。'
                    elif not 1 <= len(ids) <= MAX_ANALYSIS_BATCH:
                        batch['message'] = f'每次请选择 1 至 {MAX_ANALYSIS_BATCH} 个待办项目。'
                    else:
                        selected = {**choice, 'ids': ids}
                        batch['ordered_items'] = readiness(lib, local, selected, include_examples=False)['ordered_items']
                        invalid = any(not requestable(draft.entry(key, choice)) or lib.by_id[key].get('demo') for key in ids)
                        if pending or invalid:
                            batch['message'] = '有资料正在更新或暂不能办理，请重新核对选择。'
                        elif not groups_allow_submission(
                                workspace, verify_bytes=False,
                                preview_finished_ref=(window['draft_tail'] or {}).get('prior_group_ref')):
                            batch['message'] = '请先完成正在办理的一批资料。'
                        else:
                            destination, _ = transfer_destination_snapshot(workspace)
                            setup = approved_analysis_setup(workspace)
                            batch['can_submit'] = setup is not None
                            if setup is None:
                                batch['message'] = '暂未核实指定分析设置，请稍后重新核对。'
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                batch['message'] = '暂时无法核对原清单、保存位置或分析设置，请重试。'
        else:
            batch['message'] = '请先勾选要分析的项目。' if not choice['ids'] else '当前入口暂不能安排分析。'
        return {'draft_revision': choice['revision'], 'snapshot_id': lib.snapshot_id,
                'request_available': self.server.confirmation_enabled and not pending,
                'recovery_available': self.server.confirmation_enabled, 'maximum_group_items': GROUP_SIZE,
                'maximum_request_items': MAX_ANALYSIS_BATCH, 'ordered_items': batch['ordered_items'],
                'group_window': {key: value for key, value in window.items() if key != 'draft_tail'} if window else None,
                'platform_hold_present': bool(local.crawl.get('global_holds')), 'destination': destination,
                'analysis_setup': setup, 'analysis_batch': batch}

    def save_analysis_batch(self, body, lib, draft, choice, pending, destination):
        from course_auto_queue import approved_consumer
        from grouped_acquisition import (MAX_ANALYSIS_BATCH, draft_group_window, find_analysis_batch,
                                         group_status, groups_allow_submission, submit_analysis_batch)

        workspace = self.server.path_workspace
        order = analysis_batch_order(choice)
        saved = find_analysis_batch(workspace, choice['revision'], choice['ids'], draft_order_sha256=order)
        if saved:
            root, _ = saved
            if body['expected_batch'] == analysis_batch_proof(root['snapshot_id'], order):
                return group_status(workspace, root['record_id'])
        if pending or body['expected_batch'] != analysis_batch_proof(lib.snapshot_id, order) or lib.snapshot_id != body['snapshot_id']:
            raise RequestError(409, '本次选择已变化，请重新核对。', reason='analysis_batch_changed')
        try:
            window = draft_group_window(workspace, choice, lib.by_id, lib.snapshot_id)
        except (OSError, ValueError, KeyError, TypeError):
            raise RequestError(409, '暂时无法核对原办理范围，请重试。', reason='group_window_changed') from None
        if body.get('expected_group') != window['proof'] or window['saved_group_id']:
            raise RequestError(409, '本组办理范围已变化，请重新核对。', reason='group_window_changed')
        ids = pending_batch_ids(choice, window)
        if (not 1 <= len(ids) <= MAX_ANALYSIS_BATCH or any(not requestable(draft.entry(key, choice))
                or lib.by_id[key].get('demo') for key in ids)):
            raise RequestError(422, f'请选择 1 至 {MAX_ANALYSIS_BATCH} 个可以办理的项目。')
        if not groups_allow_submission(workspace):
            raise RequestError(409, '请先完成正在办理的一批资料。', reason='analysis_batch_changed')
        try:
            consumer = approved_consumer(workspace)
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            consumer = None
        if consumer is None or digest(consumer) != body['expected_analysis']:
            raise RequestError(409, '分析设置已变化或暂不可用，请重新核对。', reason='analysis_setup_changed')
        frozen = destination(workspace)
        self.check_processed_versions(ids)
        selection = {'revision': body['revision'], 'order_mode': 'strict'}
        reviews = [draft.freeze(selection, single_resource=key) for key in ids]
        try:
            return submit_analysis_batch(workspace, reviews, lib.snapshot_id, confirmed_destination=frozen,
                                         draft_tail=window['draft_tail'], draft_order_sha256=order,
                                         analysis_consumer=consumer, website_submission=True)
        except ValueError as error:
            raise RequestError(422, str(error)) from None

    def check_processed_versions(self, ids):
        try:
            local = self.server.snapshot.get()[2]
            blocked = self.server.cloud_cleanup.blocked_reacquisitions(ids, local)
        except (OSError, ValueError, KeyError, TypeError):
            raise RequestError(409, '保全状态暂不可核对，请保留清单并稍后重试。', reason='preservation_refresh_pending') from None
        if blocked:
            raise RequestError(409, '所选版本已有保全教材并完成回收，请从“我的教材”阅读，无需重复取得。',
                               reason='already_preserved')

    def request_transfer_confirmation(self):
        body = self.transfer_body()
        expected_destination, expected_group = body.get('expected_destination'), body.get('expected_group')
        expected_analysis = body.get('expected_analysis')
        if (set(body) - {'revision', 'snapshot_id', 'order_mode', 'transport_first', 'grouped',
                         'expected_destination', 'expected_group', 'expected_analysis', 'analysis_batch', 'expected_batch'}
                or type(body.get('transport_first', False)) is not bool
                or type(body.get('grouped', False)) is not bool
                or type(body.get('analysis_batch', False)) is not bool
                or type(body.get('revision')) is not int
                or not isinstance(body.get('snapshot_id'), str)
                or body.get('order_mode') not in ORDER_MODES):
            raise RequestError(400, '请重新核对当前资料和顺序。')
        if 'expected_destination' in body and (
                body.get('transport_first') is not True or not isinstance(expected_destination, str)
                or not re.fullmatch(r'[a-f0-9]{64}', expected_destination)):
            raise RequestError(400, '请重新核对保存位置。')
        grouped = body.get('grouped', False)
        if grouped and (body['order_mode'] != 'strict' or body.get('transport_first') is not True):
            raise RequestError(400, '本组资料需要按转存清单的顺位办理。')
        if 'expected_group' in body and (not grouped or not isinstance(expected_group, str)
                                         or not re.fullmatch(r'[a-f0-9]{64}', expected_group)):
            raise RequestError(400, '请重新核对本组办理范围。')
        if 'expected_analysis' in body and (not grouped or not isinstance(expected_analysis, str)
                                            or not re.fullmatch(r'[a-f0-9]{64}', expected_analysis)):
            raise RequestError(400, '请重新核对本组分析设置。')
        batch_mode = body.get('analysis_batch', False)
        if (batch_mode and (not grouped or not {'expected_group', 'expected_destination', 'expected_analysis', 'expected_batch'} <= body.keys()
                           or not isinstance(body['expected_batch'], str) or not re.fullmatch(r'[a-f0-9]{64}', body['expected_batch']))
                or not batch_mode and 'expected_batch' in body):
            raise RequestError(400, '请先核对这批项目、保存位置和分析设置。')
        from grouped_acquisition import active_group_for, draft_group_window, group_status, submit_group

        def current_destination(workspace):
            if expected_destination is None:
                return None
            try:
                preview, frozen = transfer_destination_snapshot(workspace)
                if preview['proof'] == expected_destination:
                    return frozen
            except (OSError, ValueError, KeyError, TypeError):
                pass
            raise RequestError(409, '保存位置已变化或暂不可用，请重新核对。', reason='destination_changed')

        with self.server.snapshot.lock:
            lib, draft, _, pending = self.server.snapshot.get()
            if not batch_mode and (pending or body['snapshot_id'] != lib.snapshot_id):
                raise RequestError(409, '资料目录已更新，请重新核对。')
            choice = draft.read()
            if choice['revision'] != body['revision']:
                raise RequestError(409, '清单已变化，请重新核对。', reason='analysis_batch_changed' if batch_mode else None)
            if batch_mode:
                result = self.save_analysis_batch(body, lib, draft, choice, pending, current_destination)
                return self.send(202, self.group_view(lib, result))
            ids = choice['ids']
            workspace = self.server.path_workspace
            if grouped:
                try:
                    window = draft_group_window(workspace, choice, lib.by_id, lib.snapshot_id)
                except (OSError, ValueError, KeyError, TypeError):
                    raise RequestError(409, '本组范围暂不可核，请保留原申请。', reason='group_window_changed') from None
                ids = window['resource_version_ids']
                if ((expected_group is not None or window['offset']) and expected_group != window['proof']):
                    raise RequestError(409, '本组办理范围已变化，请重新核对。', reason='group_window_changed')
            if not 1 <= len(ids) <= MAX_BATCH:
                raise RequestError(422, '请选择 1 至 4 项资料。')
            if any(lib.by_id.get(key, {}).get('demo') is True for key in ids):
                raise RequestError(422, '请使用实际来源的资料。')
            try:
                transport_first = body.get('transport_first', False)
                selection = {'revision': body['revision'], 'order_mode': body['order_mode']}
                if grouped:
                    group_id = window['saved_group_id']
                    if group_id is not None:
                        result = group_status(workspace, group_id)
                    else:
                        if window['offset'] and expected_destination is None:
                            raise RequestError(409, '请重新核对本组保存位置。', reason='destination_changed')
                        destination = current_destination(workspace)
                        try:
                            consumer = planned_analysis(workspace, window)
                            preview = analysis_setup(consumer)
                        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                            raise RequestError(409, '分析设置暂不可核，请重新打开确认页。',
                                               reason='analysis_setup_changed') from None
                        if expected_analysis != (preview['proof'] if preview else None):
                            raise RequestError(409, '分析设置已变化，请重新打开确认页。',
                                               reason='analysis_setup_changed')
                        self.check_processed_versions(ids)
                        reviews = [draft.freeze(selection, single_resource=key) for key in ids]
                        result = submit_group(workspace, reviews, lib.snapshot_id, confirmed_destination=destination,
                                              draft_tail=window['draft_tail'], analysis_consumer=consumer)
                    return self.send(202, self.group_view(lib, result))
                existing = saved_request(workspace, choice['revision'], body['order_mode'], ids,
                                         transport_first=transport_first)
                if existing:
                    result = transfer_status(workspace, existing)
                    if result['state'] == 'scope_submission_incomplete':
                        request, _ = read_record(workspace, REQUESTS, existing)
                        frozen = draft.saved_review(request, workspace)
                        if frozen is None:
                            raise RequestError(409, '资料或草稿已变更，请重新核对。')
                        result = submit_transfer(workspace, frozen, request['snapshot_id'], transport_first=transport_first)
                else:
                    window = draft_group_window(workspace, choice, lib.by_id, lib.snapshot_id)
                    if window['saved'] or active_group_for(workspace, ids) is not None:
                        raise RequestError(409, '清单中有资料正在按组办理，请先查看原组进度。')
                    destination = current_destination(workspace)
                    self.check_processed_versions(ids)
                    frozen = draft.freeze(selection)
                    result = submit_transfer(workspace, frozen, lib.snapshot_id, transport_first=transport_first,
                                             confirmed_destination=destination)
            except ValueError as error:
                raise RequestError(422, str(error)) from None
            return self.send(202, result)
    @staticmethod
    def group_view(lib, report):
        return {**report, 'items': [
            {**item, 'title': lib.by_id.get(item['resource_version_id'], {}).get('title')}
            for item in report['items']
        ]}
    def transfer_desktop_action(self):
        body = self.transfer_body()
        if not self.server.transfer_desktop_enabled:
            raise RequestError(403, '当前服务未连接本机操作窗口。')
        request_id, action = body.get('request_id'), body.get('action')
        scope_id = body.get('scope_id')
        if (body.keys() - {'request_id', 'action', 'scope_id'} or not isinstance(request_id, str)
                or REQUEST_ID.fullmatch(request_id) is None or not isinstance(action, str)
                or action not in DESKTOP_ACTIONS
                or ('scope_id' in body and (action not in READBACK_ACTIONS
                    or not isinstance(scope_id, str) or SCOPE_ID.fullmatch(scope_id) is None))
                or (action in READBACK_ACTIONS and action != 'readback' and scope_id is None)):
            raise RequestError(400, '请选择当前申请的操作。')
        with self.server.snapshot.lock:
            _, draft, local, pending = self.server.snapshot.get()
            if pending:
                raise RequestError(409, '平台暂停或目录更新中，请保留申请。')
            if self.server.transfer_worker is not None and self.server.transfer_worker.poll() is None:
                raise RequestError(409, '本机已有转存操作，请先查看结果。')
            try:
                workspace = self.server.path_workspace
                status = transfer_status(workspace, request_id)
                request, _ = read_record(workspace, REQUESTS, request_id)
            except ValueError as error:
                raise RequestError(404, str(error)) from None
            if request.get('acquisition_group_id') and action in (
                    'approve', 'dispatch', 'project_folder_approve', 'project_folder_dispatch'):
                from grouped_acquisition import allows_group_transfer

                if not allows_group_transfer(workspace, request_id):
                    raise RequestError(409, '本项需等待同组前序作业，请查看本组进度。')
            if action != 'reconcile_readback' and batch_control_status(workspace, request_id)['paused']:
                raise RequestError(409, '本批接续已暂停，请先恢复本批。')
            if not scoped_project_folder_available(workspace, request_id, action, local.crawl.get('global_holds')):
                raise RequestError(409, '平台暂停或当前所选账号的正式核对未完成，请保留申请。')
            if (desktop_step(status) != action
                    or (action in ('approve', 'dispatch', 'project_folder_approve', 'project_folder_dispatch')
                        and desktop_status(workspace, request_id, item_rank=status.get('active_item_rank', 1)).get(action)
                        in ('finished', 'notified'))):
                raise RequestError(409, '申请状态已变化，请刷新。')
            if action in READBACK_ACTIONS and status.get('scope_id') != (scope_id or request_id + '-scope'):
                raise RequestError(409, '核对任务已变化，请刷新。')
            if draft.saved_review(request, workspace) is None:
                raise RequestError(409, '资料或草稿已变更，请重新核对。')
            self.server.start_transfer_worker(request_id, action, scope_id)
        return self.send(202, {'request_id': request_id, 'action': action, 'state': 'starting'})
    def control_batch_continuation(self):
        body = self.transfer_body()
        request_id, action, expected = body.get('request_id'), body.get('action'), body.get('expected')
        if not self.server.transfer_desktop_enabled:
            raise RequestError(403, '当前服务未连接本机调度。')
        if (set(body) != {'request_id', 'action', 'expected'} or not isinstance(request_id, str)
                or REQUEST_ID.fullmatch(request_id) is None or action not in ('pause', 'resume')
                or not isinstance(expected, str) or re.fullmatch(r'[a-f0-9]{64}', expected) is None):
            raise RequestError(400, '请选择当前申请的接续操作。')
        workspace = self.server.path_workspace
        with self.server.snapshot.lock:
            try:
                report = transfer_status(workspace, request_id)
                control = change_batch_control(workspace, request_id, action, expected, report)
            except (OSError, ValueError, KeyError, TypeError):
                raise RequestError(409, '申请状态已变化或接续记录待核对，请刷新。') from None
        return self.send(200, {'request_id': request_id, 'batch_control': control})
    def open_batch_folder(self):
        body = self.transfer_body()
        request_id, rank, area = body.get('request_id'), body.get('item_rank'), body.get('area')
        if (set(body) != {'request_id', 'item_rank', 'area'} or not isinstance(request_id, str)
                or REQUEST_ID.fullmatch(request_id) is None or type(rank) is not int or not 1 <= rank <= MAX_BATCH
                or area not in ('source', 'work', 'reader', 'resource')):
            raise RequestError(400, '请选择当前资料的文件位置。')
        workspace = self.server.path_workspace
        if os.name != 'nt' or workspace != BASE:
            raise RequestError(403, '只能在正式本机入口打开文件夹。')
        try:
            request, _ = read_record(workspace, REQUESTS, request_id)
            _, _, local, _ = self.server.snapshot.get()
            if area == 'resource':
                os.startfile(str(local.batch_resource(workspace, request, rank)))
            else:
                folder = local.batch_folder(workspace, request, rank, area)
                os.startfile(str(folder), 'explore')
        except (OSError, ValueError, KeyError, TypeError):
            raise RequestError(422, '文件位置尚未核实或已经变化，请刷新。') from None
        return self.send(200, {'opened': True})
    def open_textbook(self):
        body = self.transfer_body(maximum=16_384, action='教材打开')
        workspace = self.server.path_workspace
        if os.name != 'nt' or workspace != BASE:
            raise RequestError(403, '请在运行资源库的电脑上打开 Obsidian。')
        _, _, local, _ = self.server.snapshot.get()
        try:
            if set(body) == {'href'} and isinstance(body['href'], str):
                reader = local.textbook_reader(workspace, body['href'])
            elif (set(body) == {'request_id', 'item_rank'} and isinstance(body['request_id'], str)
                  and REQUEST_ID.fullmatch(body['request_id']) is not None and type(body['item_rank']) is int
                  and 1 <= body['item_rank'] <= MAX_BATCH):
                request, _ = read_record(workspace, REQUESTS, body['request_id'])
                reader = local.batch_reader(workspace, request, body['item_rank'])
            else:
                raise RequestError(400, '请选择已经交付的正式教材。')
        except (OSError, ValueError, KeyError, TypeError):
            raise RequestError(422, '教材位置尚未核实或已变化。请刷新页面，也可以从文件位置核对。') from None
        from native_reader import ReaderLaunchError, open_obsidian

        try:
            state = open_obsidian(reader)
        except ReaderLaunchError as error:
            raise RequestError(422, str(error)) from None
        return self.send(202, {'state': state})
    def route(self,method):
        if self.headers.get_all('Host')!=[self.server.authority]:raise RequestError(403,'仅支持本机绑定地址')
        if len(self.path)>4096 or not self.path.startswith('/') or self.path.startswith('//'):raise RequestError(400,'请求路径无效')
        u=urlsplit(self.path);p=u.path
        if p in INDEX and method=='GET' and (not u.query or p in ('/', '/courses')):
            name,m=INDEX[p]; f=ROOT/'public'/name
            if f.resolve(strict=True)!=f or not f.is_file():raise RequestError(404,'界面文件不可用')
            return self.send(200,f.read_bytes(),m)
        if p == '/api/member-worklist' and method == 'GET':
            return self.member_worklist(u.query)
        if p == '/api/member-progress' and method == 'POST' and not u.query:
            return self.save_member_progress()
        if p == '/api/control' and method == 'POST' and not u.query and self.server.control is not None:
            return self.start_control_run()
        if p == '/api/verification-status' and method == 'GET' and not u.query and self.server.control is not None:
            return self.send(200, read_verification_status(
                ROOT.parent/'state'/'crawl_state.JSON', Path(self.server.catalog_directory)/'codex-public.json'))
        if p == '/api/workspace-paths' and not u.query:
            if method == 'POST':
                return self.change_workspace_paths()
            if method == 'GET':
                from workspace_paths import snapshot
                return self.send(200, {**snapshot(self.server.path_workspace),
                                       'catalog_in_use': self.server.catalog_directory})
        if p == '/api/local-status' and method == 'GET' and u.query == 'view=run':
            return self.send(200, review_progress(self.server.path_workspace))
        lib,draft,local,pending=self.server.snapshot.get()
        analysis=AnalysisPriority(draft.path.with_name('analysis-priority.sqlite3'))
        if method=='GET':
            if p == '/api/playbooks' and not u.query:
                progress = None
                pulse = None

                def playbook_history(row):
                    nonlocal progress, pulse
                    if progress is None:
                        progress = self.server.snapshot.resource_progress(lib, local)
                        pulse = progress.read()
                    return progress.fields(row, pulse, include_book=True)

                return self.send(200, {'items': cross_author_playbooks(lib, progress_for=playbook_history)})
            if p == '/api/course-calendar':
                try:
                    progress = self.server.snapshot.resource_progress(lib, local)
                    selecting = parse_qs(u.query, max_num_fields=len(CALENDAR_PARAMETERS)).get('selected') == ['1']
                    choice = draft.read() if selecting else {'ids': (), 'revision': 0}
                    return self.send(200, course_calendar(lib, u.query, progress=progress,
                                     selected_ids=choice['ids'], selection_revision=choice['revision']))
                except CalendarRequestError as error:
                    return self.send(error.status, {'error': str(error)})
                except ValueError:
                    return self.send(400, {'error': '课程筛选或日期无效。'})
            if p == '/api/control' and not u.query and self.server.control is not None:
                recent_batch = latest_batch(self.server.path_workspace, local)
                return self.send(200, self.server.control.overview(
                    lib, local, pending, analysis.read(lib, local), latest_batch=recent_batch))
            if p=='/api/meta':
                initial = {'initial_draft': draft.show(draft.read(), False)} if u.query == 'view=selection' else {}
                return self.send(200, {**lib.meta, 'catalog_page_limits': CATALOG_PAGE_LIMITS, 'catalog_version_filter': True,
                                       'playbooks': True, 'production_integration': PRODUCTION_INTEGRATION,
                                       'public_checkpoint_pending_sync': pending, **initial})
            if p=='/api/draft':
                selection = draft.read()
                if u.query=='view=selection':
                    return self.send(200,draft.show(selection, False))
                if pair := re.fullmatch(r'entry_page=([1-9][0-9]{0,3})',u.query):
                    return self.send(200,draft.show_page(selection,int(pair[1])))
                if not u.query:
                    return self.send(200,draft.show(selection))
                raise RequestError(400,'清单页码无效')
            if p=='/api/analysis-priority' and not u.query:
                return self.send(200, {**analysis.read(lib, local),
                                       'analysis_setup': approved_analysis_setup(self.server.path_workspace)})
            if p=='/api/production-version' and not u.query:
                return self.send(200,self.server.production_version.read(getattr(local,'last_good',None),
                                  extra=self.server.cloud_cleanup.result_ref))
            if p=='/api/runtime-version' and not u.query:
                return self.send(200,self.server.runtime_version)
            if p=='/api/local-status' and not u.query:return self.send(200,local.overview())
            if p in ('/api/textbook/content', '/api/textbook/asset'):
                if self.headers.get('Sec-Fetch-Site', 'same-origin') not in ('same-origin', 'none'):
                    raise RequestError(403, '请从本机教材页读取。')
                from web_reader import web_read

                try:
                    body, mime = web_read(local, self.server.path_workspace, p.rsplit('/', 1)[1], u.query)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
                    raise RequestError(422, '同版教材或配套资料暂不可读，请刷新后重试。') from None
                return self.send(200, body, mime)
            if p in ('/api/local-projects', '/api/textbooks'):
                books = p == '/api/textbooks'
                names = {'page', 'q', 'scope', 'topic', 'order', 'page_size'} if books else {'page'}
                try:
                    pr = parse_qs(u.query, keep_blank_values=True, max_num_fields=len(names))
                except ValueError as error:
                    raise RequestError(400, '分页或筛选条件无效') from error
                if set(pr) - names or any(len(values) != 1 for values in pr.values()):
                    raise RequestError(400, '分页或筛选条件无效')
                fields = {key: values[0] for key, values in pr.items()}
                page = filters({'page': fields.pop('page', '1')}, lib)['page']
                if not books:
                    return self.send(200, local.local_rows(page))
                q, scope, topic = (fields.get(name, '') for name in ('q', 'scope', 'topic'))
                order, page_size = fields.get('order', 'analysis'), fields.get('page_size', '16')
                if (len(q) > 250 or '\x00' in q or scope and scope not in TEXTBOOK_SCOPE.values()
                        or topic and topic not in TEXTBOOK_TOPIC.values()
                        or order not in ('analysis', 'production', 'name') or page_size not in ('16', '32', '64')):
                    raise RequestError(400, '教材筛选条件无效')
                return self.send(200, local.textbooks(page, q=q, scope=scope, topic=topic,
                                                      order=order, page_size=int(page_size)))
            if p=='/api/preconfirmation' and u.query=='view=analysis':
                return self.send(200, self.analysis_batch_preview(lib, draft, local, pending))
            if p=='/api/preconfirmation' and not u.query:
                from grouped_acquisition import GROUP_SIZE, draft_group_window

                choice = draft.read()
                window = None
                if self.server.confirmation_enabled:
                    try:
                        window = draft_group_window(self.server.path_workspace, choice, lib.by_id, lib.snapshot_id, verify_bytes=False)
                    except (OSError, ValueError, KeyError, TypeError):
                        raise RequestError(409, '本组范围暂不可核，请从原组进度查看。', reason='group_window_changed') from None
                group_id = window['saved_group_id'] if window else None
                destination = None
                analysis_fields = {}
                if window and window['resource_version_ids'] and group_id is None:
                    try:
                        destination, _ = transfer_destination_snapshot(self.server.path_workspace)
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
                    try:
                        setup = analysis_setup(planned_analysis(self.server.path_workspace, window))
                        if setup is not None:
                            analysis_fields['analysis_setup'] = setup
                    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                        analysis_fields['analysis_setup'] = None
                return self.send(200, {**readiness(lib, local, choice),
                                       'request_available': self.server.confirmation_enabled and not pending,
                                       'recovery_available': self.server.confirmation_enabled,
                                       'maximum_group_items': GROUP_SIZE,
                                       **({'group_window': {key: value for key, value in window.items()
                                                            if key != 'draft_tail'}} if window else {}),
                                       'destination': destination, **analysis_fields,
                                       **({'saved_group_id': group_id} if group_id else {}),
                                       'maximum_request_items': MAX_BATCH})
            if p == '/api/acquisition-groups' and not u.query and self.server.confirmation_enabled:
                from grouped_acquisition import group_summaries

                summaries = group_summaries(self.server.path_workspace)
                return self.send(200, {**summaries, 'items': [
                    self.group_view(lib, row) for row in summaries['items']
                ]})
            if p == '/api/confirm' and self.server.confirmation_enabled:
                if u.query.startswith('group_id='):
                    from grouped_acquisition import GROUP_ID, group_status

                    group_id = u.query.removeprefix('group_id=')
                    if not GROUP_ID.fullmatch(group_id):
                        raise RequestError(400, '本组编号无效。')
                    try:
                        result = group_status(self.server.path_workspace, group_id)
                    except (OSError, ValueError, KeyError, TypeError):
                        raise RequestError(404, '本组进度暂不可读。') from None
                    return self.send(200, self.group_view(lib, result))
                match = re.fullmatch(r'request_id=(transfer-[a-f0-9]{40})', u.query)
                order_mode = u.query.removeprefix('order_mode=') if u.query.startswith('order_mode=') else None
                if not match and order_mode not in {*ORDER_MODES, 'recover'}:
                    raise RequestError(400, '转存请求编号无效。')
                try:
                    workspace = self.server.path_workspace
                    if match:
                        request_id = match[1]
                    else:
                        choice = draft.read()
                        request_id = saved_request(workspace, choice['revision'],
                                                   None if order_mode == 'recover' else order_mode, choice['ids'])
                        if request_id is None:
                            return self.send(200, {'request_id': None})
                    report = transfer_status(workspace, request_id)
                    request, _ = read_record(workspace, REQUESTS, request_id)
                    if self.server.transfer_desktop_enabled:
                        worker = self.server.transfer_worker
                        next_action = desktop_step(report)
                        control = batch_control_status(workspace, request_id, report=report)
                        if report['state'] != 'projects_delivered':
                            report['batch_control'] = control
                        batch_paused = control['paused'] and next_action != 'reconcile_readback'
                        current = draft.saved_review(request, workspace, include_received=True) is not None
                        paused = bool(next_action and not scoped_project_folder_available(
                            workspace, request_id, next_action, local.crawl.get('global_holds')))
                        if request.get('acquisition_group_id') and next_action in (
                                'approve', 'dispatch', 'project_folder_approve', 'project_folder_dispatch'):
                            from grouped_acquisition import allows_group_transfer

                            paused = paused or not allows_group_transfer(workspace, request_id)
                        report.update(desktop_available=bool(next_action and current and not pending and not paused and not batch_paused),
                                      desktop_busy=bool(worker is not None and worker.poll() is None),
                                      desktop_actions=desktop_status(workspace, request_id, item_rank=report.get('active_item_rank', 1)),
                                      desktop_block=('updating' if pending else 'selection_changed' if not current
                                                     else 'paused' if paused else None))
                    if report['state'] == 'execution_response_received':
                        report['download'] = download_status(workspace, report.get('active_task_id', request_id))
                    report['batch_items'] = local.batch_items(workspace, request, report)
                    if request.get('transport_first') is True:
                        for project in report['batch_items']:
                            rank = project['item_rank']
                            if (rank > report.get('active_item_rank', 1) and project.get('phase') == 'waiting'
                                    and request['items'][rank-1].get('site_id') == 'wangzjk.com'):
                                observed = source_preflight_status(workspace, request_id, rank)
                                if observed['state'] != 'not_prepared':
                                    project['source_preflight'] = {key: observed[key] for key in
                                                                   ('state', 'project_folder_visible') if key in observed}
                    report['open_folder_available'] = os.name == 'nt' and workspace == BASE
                    if request.get('acquisition_group_id'):
                        from grouped_acquisition import group_status

                        report['group_id'] = request['acquisition_group_id']
                        try:
                            group = group_status(workspace, report['group_id'])
                            member = next((row for row in group['items'] if row['request_id'] == request_id), None)
                            if member and len(report['batch_items']) == 1:
                                report['batch_items'][0].update({key: member[key] for key in (
                                    'processing_round_status', 'gap_reason', 'outcome_type', 'analysis_offer')
                                    if key in member})
                            report['next_group_eligible'] = group['next_group_eligible']
                        except (OSError, ValueError, KeyError, TypeError):
                            report['next_group_eligible'] = False
                    return self.send(200, report)
                except ValueError as error:
                    raise RequestError(404, str(error)) from None
            if p=='/api/cleanup-readiness' and not u.query:
                return self.send(200,{**local.cleanup_preparation(self.server.path_workspace),
                                     **self.server.cloud_cleanup.view(local)})
            if p=='/api/discovery-readiness' and not u.query:return self.send(200,{**local.discovery(),'public_checkpoint_pending_sync':pending})
            if p.startswith('/api/resource/') and ID.fullmatch(x:=p[len('/api/resource/'):]) and x in lib.by_id:
                query=parse_qs(u.query,keep_blank_values=True,max_num_fields=1)
                if query and (set(query)!={'article'} or len(query['article'])!=1 or not ARTICLE_KEY.fullmatch(query['article'][0])):
                    raise RequestError(400,'来源资料标识无效')
                token=query['article'][0] if query else None
                row=lib.exact_article(x,token) if token else lib.by_id[x]
                if not row:
                    raise RequestError(404,'此来源资料已更新，请重新打开。')
                progress = self.server.snapshot.resource_progress(lib, local)
                source_row = lib.exact_article(x, article_key(row['site_id'], row['article_id'])) or row
                detail = lib.display_detail(source_row)
                detail={k:v for k,v in detail.items() if not k.startswith('_') and k not in ('input_hash','analysis','paragraphs','coverage','roots')}
                pulse = progress.read() if not row.get('demo') else None
                live = progress.fields(source_row, pulse, include_book=True) if pulse is not None else {}
                if (live.get('course_completion') or {}).get('originals') in {
                        'core_missing', 'support_missing', 'awaiting_originals'}:
                    if related := related_followups(detail):
                        live['related_followups'] = related
                if pulse is not None:
                    def evidence(peer):
                        return live if peer is source_row else progress.fields(peer, pulse, include_book=True)
                    if decision := analysis_decision(lib, source_row, detail, evidence):
                        live['analysis_decision'] = decision
                return self.send(200,{**detail,**live,
                                      'baidu_share_links':lib.baidu_links(row),'project_entries':lib.project_entries(row)})
            if p=='/api/resources':
                t=perf_counter(); raw=parse_qs(u.query,keep_blank_values=True,max_num_fields=len(DEFAULT)+3)
                if any(len(v)!=1 for v in raw.values()):raise RequestError(400,'筛选参数重复')
                requested_revision=raw.pop('draft_revision',[''])[0]
                progress_mode = raw.pop('progress', [''])[0]
                if progress_mode not in ('', 'defer', 'only'):
                    raise RequestError(400, '进度查看方式无效')
                if requested_revision and not re.fullmatch(r'[0-9]{1,18}',requested_revision):
                    raise RequestError(400,'清单版本无效')
                f=filters({k:v[0] for k,v in raw.items()},lib);d=draft.read();selected=set(d['ids'])
                rows,source_count,version_count,eligible_count,pending_count=self.server.snapshot.resource_matches(lib,f,selected)
                page,cur,pages,limit=select_page(rows,f)
                real_results = any(not row.get('demo') for row in page)
                statuses = [transfer_fields(row) for row in page]
                if real_results and progress_mode != 'defer':
                    progress = self.server.snapshot.resource_progress(lib, local)
                    pulse = progress.read()
                    statuses = [progress.fields(row, pulse) for row in page]
                if progress_mode == 'only':
                    return self.send(200, {'snapshot_id':lib.snapshot_id, 'draft_revision':d['revision'], 'items': [
                        {**{key: row[key] for key in ('id', 'display_id', 'article_key') if key in row}, **fields}
                        for row, fields in zip(page, statuses, strict=True)]})
                visible={r['id'] for r in page if not r.get('action_pending')}
                all_rows=getattr(lib,'catalog_all',())
                index_pending = (self.server.snapshot.resource_matches(lib,DEFAULT,set())[4] if all_rows else 0)
                return self.send(200,{'items':[{**lib.summary(row), **fields} for row, fields in zip(page, statuses, strict=True)],'total':len(rows),'eligible':eligible_count,
                    'source_total':source_count,'version_total':version_count,
                    'selection_pending':pending_count,
                    'page_selection_pending':sum(bool(r.get('action_pending')) for r in page),
                    'index_selection_pending':index_pending,'index_total':len(all_rows) if all_rows else len(lib.by_id),
                    'page':cur,'pages':pages,'limit':limit,'index_selectable':lib.requestable_count,'page_selectable':sum(requestable(r) for r in page),'max_draft_items':MAX_ID,
                    'draft':None if requested_revision==str(d['revision']) else draft.show(d,False),
                    'hidden_selected':len(selected-visible),'query_ms':round((perf_counter()-t)*1000,3),'snapshot_id':lib.snapshot_id,
                    **({'progress_deferred': real_results} if progress_mode == 'defer' else {})})
        elif method=='POST' and p=='/api/confirm' and not u.query:
            return self.request_transfer_confirmation()
        elif method=='POST' and p=='/api/confirm/desktop' and not u.query:
            return self.transfer_desktop_action()
        elif method=='POST' and p=='/api/confirm/continuation' and not u.query:
            return self.control_batch_continuation()
        elif method=='POST' and p=='/api/confirm/open-folder' and not u.query:
            return self.open_batch_folder()
        elif method=='POST' and p=='/api/textbook/open' and not u.query:
            return self.open_textbook()
        elif method=='POST' and p=='/api/member-share-import' and not u.query:
            if (self.headers.get_all('Origin')!=['http://'+self.server.authority] or self.headers.get_content_type()!='application/json'
                    or self.headers.get('Sec-Fetch-Site')!='same-origin' or self.headers.get('Transfer-Encoding')):
                raise RequestError(403,'请从本机的链接导入页提交')
            try:
                length = int(self.headers.get('Content-Length','0'))
            except ValueError:
                raise RequestError(400,'导入文件长度无效') from None
            if len(self.headers.get_all('Content-Length',[]))!=1 or not 1<=length<=MAX_BROWSER_IMPORT_BYTES:
                raise RequestError(413,'批次为空或超过大小上限，请分批导入')
            payload = self.rfile.read(length)
            with self.server.snapshot.lock:
                library,_,_,pending = self.server.snapshot.get()
                if pending:
                    raise RequestError(409,'资料目录正在更新，请稍后导入')
                articles = {ref['article_id']:ref for row in library.by_id.values() for ref in row['sources']
                            if ref['site_id']=='wangzjk.com'}
                try:
                    result = import_browser_share_locations(payload, articles)
                except ValueError:
                    raise RequestError(422,'有项目无法匹配到资源库，或百度网盘链接格式无效') from None
                return self.send(200,result)
        elif method=='POST' and p in ('/api/draft','/api/review','/api/analysis-priority') and not u.query:
            if (self.headers.get_all('Origin')!=['http://'+self.server.authority] or self.headers.get_content_type()!='application/json'
                    or self.headers.get('Sec-Fetch-Site','same-origin')!='same-origin' or self.headers.get('Transfer-Encoding')):raise RequestError(403,'只接受本站页面的本地草稿请求')
            try:n=int(self.headers.get('Content-Length','0'))
            except ValueError:raise RequestError(400,'请求长度无效') from None
            max_body = MAX_MULTI_REMOVE_BODY if p=='/api/draft' else 4096
            if len(self.headers.get_all('Content-Length',[]))!=1 or not 1<=n<=max_body:raise RequestError(413,'草稿参数过长或为空')
            try:o=json.loads(self.rfile.read(n).decode('utf-8'))
            except (ValueError,UnicodeError):raise RequestError(400,'草稿数据不可解析') from None
            action = o.get('action') if isinstance(o,dict) else None
            if n>4096 and action!='remove_many':raise RequestError(413,'草稿参数过长')
            self.compact_draft_response = p=='/api/draft' and isinstance(o,dict) and o.get('compact') is True
            removing = p=='/api/draft' and (action in ('remove','remove_many','clear')
                         or action=='toggle' and o.get('selected') is False)
            with self.server.snapshot.lock:
                lib,draft,local,pending=self.server.snapshot.get()
                if pending and not removing:raise RequestError(409,'公开快照正在重新校验，未写草稿')
                if p=='/api/analysis-priority':
                    return self.send(200, {**analysis.mutate(o, lib, local),
                                           'analysis_setup': approved_analysis_setup(self.server.path_workspace)})
                return self.send(200,draft.mutate(o) if p=='/api/draft' else draft.freeze(o))
        raise RequestError(404,'找不到此操作')
    def serve(self,method):
        try:self.route(method)
        except (RequestError,AnalysisPriorityError) as e:
            detail={'error':e.msg};
            if getattr(e, 'reason', None):
                detail['reason'] = e.reason
            if e.code==409 and urlsplit(self.path).path in ('/api/draft','/api/review'):
                _,draft,_,_=self.server.snapshot.get()
                detail['draft']=draft.show(draft.read(),not getattr(self,'compact_draft_response',False))
            self.send(e.code,detail)
        except (sqlite3.Error,ValueError,OSError,TypeError):self.send(503,{'error':'本地数据读写未完成，原草稿保留。请读取当前版本，不要重复提交。'})
    def do_GET(self):self.serve('GET')
    def do_POST(self):self.serve('POST')


class LocalServer(ThreadingHTTPServer):
    # Keep a normal page's parallel loopback asset connections pending between accepts.
    request_queue_size = 16

    def start_transfer_worker(self, request_id, action, scope_id=None):
        command = {'advance_project_folder': 'advance-project-folder',
                   'approve_user_order': 'approve-user-order'}.get(action, 'desktop-' + action)
        args = [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'transfer_requests.py'), command, request_id]
        if scope_id:
            args.append(scope_id)
        self.start_local_worker(args, ROOT)

    def start_local_worker(self, args, directory):
        self.transfer_worker = subprocess.Popen(
            args, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        Thread(target=self.transfer_worker.wait, daemon=True).start()

    def start_course_worker(self, args, directory):
        if self.course_worker is not None:
            return False
        self.course_worker = subprocess.Popen(
            args, cwd=directory, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.course_queue_inflight = None
        return True

    def refresh_course_intake(self):
        from workspace_paths import dispatch_paths

        paths = dispatch_paths(self.path_workspace)
        command = Path(paths['entry'])
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell or not command.is_file():
            return False
        return self.start_course_worker([shell, "-NoProfile", "-NonInteractive", "-File", str(command),
                                         "batch", "dispatch", paths["input"], "--registry", paths["registry"], "--refresh"],
                                        command.parent.parent.parent)

    def start_pending_source_preflight(self, workspace, request, report):
        request_id = request['record_id']
        active = report.get('active_item_rank', 1)
        for rank in range(max(2, active + 1), report['item_count'] + 1):
            if request['items'][rank-1].get('site_id') != 'wangzjk.com':
                continue
            observed = source_preflight_status(workspace, request_id, rank)['state']
            if observed == 'probe_complete':
                continue
            if observed in ('not_prepared', 'awaiting_notification'):
                self.start_local_worker([sys.executable, '-B', '-X', 'utf8', str(ROOT / 'transfer_requests.py'),
                                         'source-preflight', request_id, '--item-rank', str(rank)], ROOT)
                return True
            return False
        return False

    def start_pending_download_readback(self, workspace, child):
        from workspace_paths import BASE

        if workspace != BASE:
            return False
        tools = workspace / "_tools"
        if str(tools) not in sys.path:
            sys.path.append(str(tools))
        from dsh_dedicated import saved_download_readback_pending

        if not saved_download_readback_pending(child):
            return False
        self.start_local_worker([sys.executable, "-B", "-X", "utf8", str(tools / "dsh_dedicated.py"),
                                 "ensure-saved-download-readback", child], workspace)
        return True

    def start_confirmed_batch_approval(self, workspace, request, request_ref, status, holds):
        if not status.get('scope_project_folder_reviewable'):
            return False
        request_id = request['record_id']
        from batch_work_order import validate_user_batch_order

        _, order = read_record(workspace, DECISIONS, request_id + '-user-work-order', missing=True)
        if order is None:
            return False
        try:
            validate_user_batch_order(workspace, request_ref, order, status['active_item_rank'])
        except (OSError, ValueError, TypeError, KeyError):
            return False
        if not scoped_project_folder_available(workspace, request_id, 'project_folder_approve', holds):
            return False
        self.start_transfer_worker(request_id, 'approve_user_order')
        return True

    def start_pending_batch_download(self, workspace, request_id, child):
        from workspace_paths import BASE

        if workspace != BASE:
            return False
        tools = workspace / '_tools'
        if str(tools) not in sys.path:
            sys.path.append(str(tools))
        from dsh_download_authorize import batch_download_dispatch_pending

        if not batch_download_dispatch_pending(request_id, child):
            return False
        self.start_local_worker([sys.executable, '-B', '-X', 'utf8', str(tools / 'dsh_download_authorize.py'),
                                 'ensure-current-batch-download', request_id], workspace)
        return True

    def recover_saved_request(self, workspace, draft, local, request_id, *, phase=None):
        request, request_ref = read_record(workspace, REQUESTS, request_id)
        if phase not in (None, 'transfer', 'download') or bool(request.get('acquisition_group_id')) != (phase is not None):
            return False
        if batch_control_status(workspace, request_id)['paused']:
            return False
        status = transfer_status(workspace, request_id)
        state = status['state']
        if state not in ('scope_submission_incomplete', 'await_dsh_scope', 'scope_needs_followup',
                         'project_folder_authorized', 'execution_response_received'):
            return False
        if phase == 'transfer' and state in ('scope_submission_incomplete', 'execution_response_received'):
            # The group owns the frozen child scope and the transition to its download phase.
            return False
        if phase == 'download' and state != 'execution_response_received':
            return False
        if state == 'scope_needs_followup':
            if request.get('transport_first') is not True or not draft.saved_review(request, workspace):
                return False
            if self.start_confirmed_batch_approval(workspace, request, request_ref, status, local.crawl.get('global_holds')):
                return True
            return ((status.get('scope_progress') or {}).get('whole_folder_size_missing') is True
                    and self.start_pending_source_preflight(workspace, request, status))
        read_only = state == 'execution_response_received'
        review = draft.saved_review(request, workspace, include_received=read_only)
        if read_only and request.get('transport_first') is True:
            rank = status.get('active_item_rank')
            child = status.get('active_task_id')
            if rank and child:
                item = request['items'][rank-1]['queue_item_id']
                intake, _ = read_record(workspace, '_exchange/codex/intake/', item, missing=True,
                                        max_bytes=MAX_LOCAL_INTAKE_BYTES)
                if not intake or intake.get('download_complete') is not True:
                    if download_status(workspace, child).get('state') == 'verified':
                        return self.refresh_course_intake()
                    if self.start_pending_download_readback(workspace, child):
                        return True
                    if self.start_pending_batch_download(workspace, request_id, child):
                        return True
        if phase == 'download' or review is None:
            return False
        if status['state'] == 'scope_submission_incomplete':
            status = submit_transfer(workspace, review, request['snapshot_id'],
                                     transport_first=request.get('transport_first') is True)
        if status['state'] == 'await_dsh_scope':
            self.start_transfer_worker(request_id, 'readback', status['scope_id'])
            return True
        if status['state'] == 'project_folder_authorized' and scoped_project_folder_available(
                workspace, request_id, 'project_folder_dispatch', local.crawl.get('global_holds')):
            self.start_transfer_worker(request_id, 'project_folder_dispatch')
            return True
        if (status['state'] == 'execution_response_received' and status.get('active_task_id')
                and (project_folder_advance_ready(workspace, request, request_ref, status)
                     if request.get('transport_first') is True else
                     delivery_helper(workspace)['ranked_delivery_ready'](workspace, request_ref, status['active_item_rank']))):
            self.start_transfer_worker(request_id, 'advance_project_folder')
            return True
        return False

    def recover_transfer_dispatch(self):
        """Advance untouched handoffs. Recorded attempts are resolved by their original evidence."""
        from course_auto_queue import start_due, start_review_due
        from grouped_acquisition import recover_groups

        if self.course_local_enabled:
            start_due(self)
            start_review_due(self)
        with self.snapshot.lock:
            if not self.transfer_desktop_enabled or (self.transfer_worker and self.transfer_worker.poll() is None):
                return
            _, draft, local, pending = self.snapshot.get()
            if pending or desktop_paused(local.crawl.get('global_holds'), 'readback'):
                return
            workspace = self.path_workspace
            if recover_groups(self, workspace, draft, local):
                return
            choice = draft.read()
            selected = saved_request(workspace, choice['revision'], None, choice['ids']) if choice['ids'] else None
            other = sorted(path.stem for path in (workspace / REQUESTS).glob("transfer-*.json")
                           if REQUEST_ID.fullmatch(path.stem) and path.stem != selected)
            for request_id in ([selected] if selected else []) + other:
                request, _ = read_record(workspace, REQUESTS, request_id)
                if request.get('acquisition_group_id'):
                    continue
                if self.recover_saved_request(workspace, draft, local, request_id):
                    return

    def run_transfer_dispatch(self, stop):
        while not stop.is_set():
            try:
                self.snapshot.refresh()
                # Capacity sampling shares this existing coordinator, independent of AI availability.
                if monotonic() - getattr(self, 'storage_sample_at', -float('inf')) >= 60:
                    storage_tool = self.path_workspace / '_tools/workspace_storage.py'
                    if storage_tool.is_file():
                        if not hasattr(self, 'storage_sampler'):
                            from runpy import run_path
                            self.storage_sampler = run_path(str(storage_tool))['sample_pressure']
                        self.storage_sampler(self.path_workspace)
                    self.storage_sample_at = monotonic()
                if monotonic() - getattr(self, 'transfer_dispatch_at', -float('inf')) >= 20:
                    self.recover_transfer_dispatch()
                    self.transfer_dispatch_at = monotonic()
                elif self.course_local_enabled:
                    from course_auto_queue import start_review_due
                    start_review_due(self)
                if self.course_local_enabled:
                    self.cloud_cleanup.schedule(self.snapshot.get()[2])
            except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
                # No side effect is inferred from a failed tick. The next tick reads the persisted attempt first.
                pass
            stop.wait(1)


def make_server(library,db_path,port,*,local=None,watch=None,enable_control=False,catalog_db=None,path_workspace=None,
                enable_confirmation=False):
    draft=Draft(db_path,library); state=local if local is not None else LocalProjection(library)
    http=LocalServer(('127.0.0.1',port),Handler)
    http.snapshot=LiveSnapshot(library,draft,state,watch,catalog_db);http.authority='127.0.0.1:'+str(http.server_port)
    http.path_workspace = BASE if path_workspace is None else path_workspace
    http.production_version = ProductionVersion(http.path_workspace)
    http.cloud_cleanup = CloudCleanupCoordinator(http.path_workspace)
    from runtime_version import capture
    import production_bridge, web_reader, catalog_decisions, course_auto_queue, cloud_cleanup_dispatch, processing_round
    http.runtime_version = capture([
        (globals(), ('LocalServer.run_transfer_dispatch',)),
        (vars(production_bridge), ('LocalProjection.get', 'LocalProjection.project_view', 'LocalProjection.cleanup_preparation', 'LocalProjection.verified_historical_items')),
        (vars(web_reader), ('publication_assets', 'resolve_edition', 'historical_edition')),
        (vars(catalog_decisions), ('condition_lines',)),
        (vars(course_auto_queue), ('start_review_due', 'review_ready_candidate', 'completed_offer')),
        (vars(cloud_cleanup_dispatch), ('advance_cloud_cleanup',)),
        (vars(processing_round), ('project_round', 'retired_project_round')),
        (vars(sys.modules[CloudCleanupCoordinator.__module__]), ('CloudCleanupCoordinator.refresh', 'CloudCleanupCoordinator.blocked_reacquisitions')),
        (vars(sys.modules[ProductionVersion.__module__]), ('ProductionVersion.read',)),
        (vars(sys.modules['runtime_version']), ('capture',)),
    ])
    http.confirmation_enabled = enable_confirmation
    http.transfer_desktop_enabled = bool(enable_control and enable_confirmation and os.name == 'nt' and http.path_workspace == BASE)
    http.course_local_enabled = bool(enable_control and http.path_workspace == BASE)
    http.transfer_worker = None
    http.course_worker = None
    http.catalog_directory = Path(catalog_db or SEMANTIC_DB).parent.as_posix()
    http.control = PipelineControl(http.server_port) if enable_control else None
    return http

if __name__=='__main__':
    p=argparse.ArgumentParser(description='Worldanalysis local resource library');p.add_argument('--port',type=int,default=DEFAULT_PORT)
    args=p.parse_args(); lib=open_index()
    watch = (*(SEMANTIC_DB.parent/name for name in ('discovery-head.json', 'codex-public.json', 'public-details.json')),
             *(ROOT.parent/'state'/name for name in FILES))
    with make_server(lib,ROOT/'data'/'draft.sqlite3',args.port,watch=watch,enable_control=True,
                     catalog_db=SEMANTIC_DB,enable_confirmation=True) as h:
        print('Worldanalysis: http://'+h.authority+'/',flush=True)
        stop = Event()
        dispatch = Thread(target=h.run_transfer_dispatch, args=(stop,), daemon=True)
        dispatch.start()
        try:
            h.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            dispatch.join(timeout=2)
