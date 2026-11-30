"""Independent wangzjk discovery/planning CLI. Cloud writes are normal UI only."""
from __future__ import annotations
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit, parse_qs

sys.dont_write_bytecode = True
from lib.public_scan import BRANCH, PublicScanner, Stop, atomic_json, now, scan_lock, site_url, within
from lib.discovery import parse_listing, parse_article, classify
from lib.journal import Journal, canonical_share
from lib.crawl import CrawlQueue
from lib.manual_verification import hold_id, verification_blocks

STATE = BRANCH / 'state'
CATALOG = STATE / 'catalog.json'
# Evidence only, not a claim that all these old article/share mappings are verified.
HISTORICAL_IDS = {'163578','163545','163576','163574','163568','163572','163570','163547','163566','163555','163553','163378'}

def load(path, default=None):
    p = within(path)
    return json.loads(p.read_text(encoding='utf-8')) if p.exists() else default

def read_catalog():
    return load(CATALOG, {'schema':'wangzjk-intake-catalog.v1','articles':{},'listings':{},'coverage':{}})

def merge_article(catalog, facts, source):
    aid = facts['article_id']
    url = site_url(facts['url'])
    if not re.fullmatch(r'[0-9]+', aid) or url != 'https://www.wangzjk.com/' + aid + '.html':
        raise ValueError('ARTICLE_ID_BINDING_MISMATCH')
    old = catalog['articles'].get(aid, {})
    if old.get('observation_source') in ('normal_ui_dom','normal_browser_http') and source == 'public_http':
        return
    record = dict(facts)
    for field in ('published_at','updated_at'):
        if field not in record and field in old:record[field]=old[field]
    # Direct user instruction: classify new intake by title only; retain site tags as metadata.
    record['classification'] = classify(record['title'], [])
    record['observation_source'] = source
    if aid in HISTORICAL_IDS:
        record['legacy_state'] = 'historical_needs_reconcile_do_not_resave'
    record['transfer_status'] = old.get('transfer_status', 'not_submitted')
    catalog['articles'][aid] = record

def write_catalog(catalog):
    atomic_json(CATALOG, catalog)
    rows = []
    operations=Journal(STATE).operations()
    for aid, a in catalog['articles'].items():
        share_urls={canonical_share(x['url']) for x in a.get('shares',[])}
        related=[o for o in operations if aid in o['article_ids'] or o['share_url'] in share_urls]
        rows.append({'article_id': aid, 'url': a['url'], 'title': a['title'],
                     'category': a['classification']['folder'], 'classification_reason': a['classification']['reason'],
                     'access_state': a.get('access_state','unknown'), 'share_count': len(a.get('shares',[])),
                     'legacy_state': a.get('legacy_state'), 'transfer_status':'see_resource_operations' if related else 'not_submitted',
                     'resource_operations':[{'operation_id':o['operation_id'],'account_ref':o['account_ref'],'state':o['state'],'destination':o['destination'],'verification_scope':o['verification_scope']} for o in related],
                     'unsubmitted_known_share_count':sum(not any(o['share_url']==url for o in related) for url in share_urls)})
    summary = {'schema':'wangzjk-intake-report.v1','journal_revision':Journal(STATE).status()['revision'],'coverage':catalog['coverage'],'articles':rows,
               'classified_counts':dict(Counter(x['category'] for x in rows)),
               'cloud_completion_claim':False,'note':'Discovery is not transfer; consult journal and UI readback.'}
    atomic_json(STATE / 'catalog-report.json', summary)
    return summary

def scan(args):
    if not 1 <= args.pages <= 20 or not 0 <= args.articles <= 50:
        raise ValueError('BOUNDED_BATCH_REQUIRED: pages1..20, articles0..50')
    scanner = PublicScanner(STATE)
    queue, seen, ids = [site_url(args.start)], set(), []
    with scan_lock(STATE):
        catalog = read_catalog()
        while queue and len(seen) < args.pages:
            url = queue.pop(0)
            if url in seen:
                continue
            facts = scanner.fetch(url, 'listing', parse_listing, refresh=args.refresh)
            seen.add(url); catalog['listings'][url] = facts
            for a in facts['articles']:
                if a['article_id'] not in ids:
                    ids.append(a['article_id'])
                if a['article_id'] not in catalog['articles']:
                    merge_article(catalog, {**a,'pay_entries':[],'shares':[],
                        'access_state':'not_checked','reason':'Listing only'}, 'public_http')
            for nxt in facts['next_pages']:
                try:
                    nxt = site_url(nxt)
                except ValueError:
                    continue
                if nxt not in seen and nxt not in queue:
                    queue.append(nxt)
            catalog['coverage'] = {'list_pages':len(catalog['listings']), 'pending_observed_pages':queue,
                'whole_site_complete':False,'max_article_fetches_this_run':args.articles}
            write_catalog(catalog)
        checked = 0
        for aid in ids:
            if aid in HISTORICAL_IDS or checked >= args.articles:
                continue
            a = catalog['articles'][aid]
            if a.get('observation_source') in ('normal_ui_dom','normal_browser_http') or (not args.refresh and a.get('access_state') != 'not_checked'):
                continue
            facts = scanner.fetch(a['url'], 'article', parse_article, refresh=args.refresh)
            merge_article(catalog, facts, 'public_http')
            checked += 1
            write_catalog(catalog)
        summary = write_catalog(catalog)
    return {'articles_catalogued':len(summary['articles']),'network_requests':scanner.requests,
            'cache_hits':scanner.cache_hits,'coverage':catalog['coverage'],
            'report':'state/catalog-report.json','cloud_submissions':0}

def import_observation(args):
    obj = load(BRANCH / args.file)
    if not obj or obj.get('schema') != 'wangzjk-article-dom.v1':
        raise ValueError('NORMAL_UI_ARTICLE_PROJECTION_REQUIRED')
    allowed = {'schema','article_id','url','title','categories','shares','observed_at','evidence_class','access_state','reason'}
    if set(obj) - allowed or obj.get('evidence_class') not in ('normal_ui_dom','normal_browser_http'):
        raise ValueError('ONLY_REDACTED_BUSINESS_FIELDS_ALLOWED')
    if not isinstance(obj['title'],str) or not 1 <= len(obj['title']) <= 1000:
        raise ValueError('INVALID_TITLE')
    unique_shares = {}
    for share in obj['shares']:
        if set(share) - {'url','code'}:
            raise ValueError('INVALID_SHARE_FIELDS')
        item = {'url':canonical_share(share['url'])}
        if share.get('code'):
            if not re.fullmatch(r'[a-zA-Z0-9]{4}',share['code']):
                raise ValueError('INVALID_PUBLIC_EXTRACTION_CODE')
            item['code'] = share['code']
        previous=unique_shares.get(item['url'])
        if previous and previous.get('code') and item.get('code') and previous['code']!=item['code']:
            raise ValueError('AMBIGUOUS_EXTRACTION_CODE_NO_TRIAL')
        unique_shares[item['url']]=previous if previous and previous.get('code') else item
    shares=list(unique_shares.values())
    if obj.get('access_state') in ('needs_login','needs_access','blocked') and shares:
        raise ValueError('ACCESS_GATE_WITH_LINKS_REJECTED')
    facts = {'article_id':obj['article_id'],'url':obj['url'],'title':obj['title'],
             'categories':obj['categories'],'shares':shares,'pay_entries':[],
             'access_state':obj.get('access_state','public' if shares else 'unknown'),
             'reason':obj.get('reason','Actual authorized '+obj['evidence_class']+' projection; no login tokens exported')}
    with scan_lock(STATE):
        catalog = read_catalog()
        merge_article(catalog, facts, obj['evidence_class'])
        write_catalog(catalog)
    return {'imported':obj['article_id'],'share_count':len(shares),'cloud_submissions':0}

def import_listing(args):
    obj=load(BRANCH / args.file)
    allowed={'schema','url','articles','next_pages','observed_at','evidence_class'}
    if not obj or obj.get('schema')!='wangzjk-listing-dom.v1' or obj.get('evidence_class')!='normal_ui_dom' or set(obj)-allowed:
        raise ValueError('NORMAL_UI_LISTING_PROJECTION_REQUIRED')
    url=site_url(obj['url'])
    with scan_lock(STATE):
        catalog=read_catalog()
        for article in obj['articles']:
            if set(article)-{'article_id','url','title','categories','published_at','updated_at'}:
                raise ValueError('LISTING_FIELDS_NOT_ALLOWED')
            aid=article['article_id']
            if aid not in catalog['articles']:
                merge_article(catalog,{**article,'pay_entries':[],'shares':[],
                    'access_state':'not_checked','reason':'Actual normal UI listing only'},'normal_ui_listing')
            else:
                for field in ('published_at','updated_at'):
                    if field in article:catalog['articles'][aid][field]=article[field]
        next_pages=[site_url(x) for x in obj['next_pages']]
        catalog['listings'][url]={'articles':obj['articles'],'next_pages':next_pages,'evidence_class':'normal_ui_dom'}
        catalog['coverage']={'list_pages':len(catalog['listings']),'pending_observed_pages':next_pages,'whole_site_complete':False}
        report=write_catalog(catalog)
    return {'article_count':len(report['articles']),'cloud_submissions':0,'report':'state/catalog-report.json'}

def status(args):
    j = Journal(STATE)
    c = read_catalog()
    index = {}
    for aid, a in c['articles'].items():
        for s in a.get('shares',[]):
            key = sha256(canonical_share(s['url']).encode()).hexdigest()
            index.setdefault(key, []).append(aid)
    return {'journal':j.status(),'article_count':len(c['articles']),
            'unique_shares_observed':len(index),'duplicate_article_groups':[x for x in index.values() if len(x)>1],
            'coverage':c['coverage'],'cloud_ui_automatic':False,
            'legacy_project_files_modified':False}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command',required=True)
    s = sub.add_parser('scan'); s.add_argument('--start',default='https://www.wangzjk.com/')
    s.add_argument('--pages',type=int,default=1); s.add_argument('--articles',type=int,default=20)
    s.add_argument('--refresh',action='store_true',help='Explicitly refresh cached pages (still rate-limited).')
    s = sub.add_parser('import-observation'); s.add_argument('--file',required=True)
    s = sub.add_parser('import-listing'); s.add_argument('--file',required=True)
    sub.add_parser('status')
    sub.add_parser('report')
    sub.add_parser('reclassify')
    s=sub.add_parser('share-status'); s.add_argument('--url',required=True); s.add_argument('--account-ref',default='pan-current-authorized-account')
    s=sub.add_parser('ambiguous'); s.add_argument('--operation',required=True); s.add_argument('--reason',required=True)
    s=sub.add_parser('crawl-defer'); s.add_argument('--scope',required=True); s.add_argument('--reason',required=True); s.add_argument('--evidence',required=True)
    sub.add_parser('crawl-status')
    sub.add_parser('verification-status')
    s=sub.add_parser('verification-resume')
    s.add_argument('--scope', choices=('platform:baidu', 'platform:wangzjk', 'site'), required=True)
    s.add_argument('--episode', required=True)
    s.add_argument('--evidence', required=True)
    s.add_argument('--human-confirmed', action='store_true')
    s=sub.add_parser('crawl-next'); s.add_argument('--limit',type=int,default=4); s.add_argument('--kind',action='append',choices=['listing','article','transfer','reconcile'])
    s=sub.add_parser('crawl-record-listing'); s.add_argument('--file',required=True)
    s = sub.add_parser('set-target'); s.add_argument('--path',required=True); s.add_argument('--evidence',required=True)
    s = sub.add_parser('prepare'); s.add_argument('--source',required=True); s.add_argument('--destination',required=True)
    s.add_argument('--category',required=True); s.add_argument('--account-ref',required=True)
    s = sub.add_parser('claim'); s.add_argument('--operation',required=True)
    s = sub.add_parser('receipt'); s.add_argument('--operation',required=True); s.add_argument('--evidence',required=True)
    s = sub.add_parser('verify'); s.add_argument('--operation',required=True); s.add_argument('--evidence',required=True)
    args = p.parse_args()
    j = Journal(STATE)
    if args.command == 'scan':
        result = scan(args)
    elif args.command == 'status':
        result = status(args)
    elif args.command == 'ambiguous':
        result=j.ambiguous(args.operation,args.reason)
    elif args.command == 'crawl-defer':
        v=CrawlQueue(STATE).block_scope(args.scope,args.reason,evidence_ref=args.evidence,phase='needs_human')
        result={'scope':args.scope,'revision':v.get('revision'),'deferred':True,'invalid':False,'cloud_submissions':0}
    elif args.command == 'verification-status':
        state=load(STATE/'crawl_state.JSON', {'blocks':{}})
        result={'holds':[{'scope': block['scope'], 'episode': hold_id(block),
                          'observed_at': block['recorded_at']} for block in verification_blocks(state)]}
    elif args.command == 'verification-resume':
        result=CrawlQueue(STATE).recover_manual_verification(
            args.scope, args.episode, args.evidence, human_confirmed=args.human_confirmed)
    elif args.command == 'share-status':
        share=canonical_share(args.url)
        result={'share_url':share,'operations':[o for o in j.operations() if o['share_url']==share and o['account_ref']==args.account_ref],'cloud_submissions':0}
    elif args.command == 'reclassify':
        with scan_lock(STATE):
            catalog=read_catalog()
            for a in catalog['articles'].values():a['classification']=classify(a['title'],a.get('categories',[]))
            report=write_catalog(catalog)
        result={'classified_count':len(report['articles']),'cloud_submissions':0,'saved_destinations_changed':False}
    elif args.command == 'crawl-status':
        v=CrawlQueue(STATE).status()
        result={k:v[k] for k in ('revision','phase','control_phase','pending_by_kind','article_count','unique_share_count','continuation','source_revisions','lease')}
        if v.get('date_window') is not None:result['date_window']=v['date_window']
        result['saved_operation_count']=len(v['saved_operations']); result['open_operation_count']=len(v['open_operations']); result['deferred_count']=len(v['deferred']); result['invalid_count']=len(v['invalid'])
    elif args.command == 'crawl-next':
        result=CrawlQueue(STATE).next_batch(args.limit,kinds=args.kind)
    elif args.command == 'crawl-record-listing':
        obj=load(BRANCH / args.file)
        v=CrawlQueue(STATE).record_listing(obj,evidence_ref=args.file)
        result={'listing_recorded':obj['url'],'revision':v.get('revision'),'cloud_submissions':0}
    elif args.command == 'report':
        with scan_lock(STATE):
            report=write_catalog(read_catalog())
        result={'report':'state/catalog-report.json','journal_revision':report['journal_revision'],'cloud_submissions':0}
    elif args.command == 'import-observation':
        result = import_observation(args)
    elif args.command == 'import-listing':
        result = import_listing(args)
    elif args.command == 'set-target':
        result = j.set_target(args.path,args.evidence)
    elif args.command == 'prepare':
        obj = load(BRANCH / args.source)
        if not obj or obj.get('kind') != 'share_root_observation' or obj.get('rootListingComplete') is not True:
            raise ValueError('ACTUAL_COMPLETE_SHARE_ROOT_OBSERVATION_REQUIRED')
        result = j.prepare(obj['articleId'],obj['shareUrl'],args.destination,obj['roots'],args.category,args.account_ref)
    elif args.command == 'claim':
        result = j.claim(args.operation)
    elif args.command == 'receipt':
        result = j.receipt(args.operation,args.evidence)
    elif args.command == 'verify':
        obj = load(BRANCH / args.evidence)
        result = j.verify(args.operation,args.evidence,obj['rows'],obj['destination'],obj['account_matches'])
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Never echo raw request URLs, query strings or response bodies.
        print(json.dumps({'stopped':True,'error_type':type(exc).__name__,
                          'reason':str(exc)[:220] if isinstance(exc,(ValueError,Stop)) else 'CHECK_LOCAL_EVIDENCE_NO_RETRY'},ensure_ascii=False))
        sys.exit(2)
