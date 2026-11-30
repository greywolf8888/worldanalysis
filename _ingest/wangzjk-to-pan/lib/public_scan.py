"""Bounded, cookie-free public discovery. Never submits a cloud operation."""
from __future__ import annotations
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
import json
import os
import re
import sys
import time

BRANCH = Path(__file__).resolve().parents[1]
HOSTS = {'www.wangzjk.com', 'wangzjk.com'}
MAX_BYTES = 2 * 1024 * 1024

class Stop(RuntimeError):
    pass

def now():
    return datetime.now(timezone.utc).isoformat()

def within(path):
    raw=Path(path).absolute()
    if not raw.is_relative_to(BRANCH):
        raise ValueError('STATE_MUST_STAY_INSIDE_ISOLATED_BRANCH')
    for p in (raw,*raw.parents):
        if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()):
            raise ValueError('LOCAL_LINKS_NOT_ALLOWED')
        if p==BRANCH:break
    p=raw.resolve()
    if not p.is_relative_to(BRANCH):
        raise ValueError('STATE_MUST_STAY_INSIDE_ISOLATED_BRANCH')
    return p

def site_url(url):
    p = urlsplit(url)
    if (p.scheme != 'https' or p.hostname not in HOSTS or p.username or p.password
            or p.port not in (None, 443) or p.query or p.fragment or '%' in p.path
            or any(x in ('.', '..') for x in p.path.split('/')) or chr(92) in p.path):
        raise ValueError('PUBLIC_URL_NOT_ALLOWED')
    if not (p.path in ('', '/') or re.fullmatch(r'/[0-9]+\.html', p.path)
            or re.fullmatch(r'/[a-z0-9-]+(?:/page/[0-9]+)?/?', p.path)
            or re.fullmatch(r'/page/[0-9]+/?', p.path)):
        raise ValueError('PUBLIC_PATH_NOT_ALLOWED')
    return urlunsplit(('https', 'www.wangzjk.com', p.path or '/', '', ''))

def atomic_json(path, value):
    path = within(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + chr(10)).encode()
    if path.exists() and path.read_bytes() == raw:
        return False
    temp = path.with_name(path.name + '.part-' + str(os.getpid()))
    try:
        with temp.open('xb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()
    return True

@contextmanager
def scan_lock(state):
    state = within(state)
    state.mkdir(parents=True, exist_ok=True)
    p = state / 'scan.lock'
    try:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise Stop('SCANNER_ALREADY_RUNNING_OR_INTERRUPTED: inspect scan.lock; never auto-expire') from None
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump({'pid': os.getpid(), 'at': now()}, f); f.flush(); os.fsync(f.fileno())
        yield
    finally:
        p.unlink()

class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, site_url(newurl))

class PublicScanner:
    def __init__(self, state, *, interval=2.6, transport=None, sleeper=time.sleep, clock=time.monotonic):
        if interval < 2.5:
            raise ValueError('MINIMUM_INTERVAL_2_5_SECONDS')
        self.state = within(state)
        self.interval, self.sleeper, self.clock = interval, sleeper, clock
        self.transport = transport or self._network
        self.last_request = None
        self.requests = self.cache_hits = 0

    def _network(self, url):
        req = Request(url, headers={'Accept': 'text/html'})
        try:
            with build_opener(Redirect()).open(req, timeout=25) as r:
                if r.status != 200 or 'html' not in r.headers.get('Content-Type', '').lower():
                    raise Stop('UNEXPECTED_HTTP_RESPONSE')
                site_url(r.url)
                chunks, count = [], 0
                while count < MAX_BYTES:
                    chunk = r.read(min(65536, MAX_BYTES - count))
                    if not chunk:
                        break
                    chunks.append(chunk); count += len(chunk)
                else:
                    raise Stop('RESPONSE_BUDGET_EXHAUSTED')
                return b''.join(chunks).decode(r.headers.get_content_charset() or 'utf-8', errors='strict')
        except HTTPError as e:
            raise Stop('HTTP_' + str(e.code) + ': no retry or alternate credential channel') from None
        except (URLError, TimeoutError, ConnectionError):
            raise Stop('PUBLIC_NETWORK_FAILURE: checkpoint and stop; no automatic retry') from None

    def fetch(self, url, kind, parser, *, refresh=False):
        url = site_url(url)
        if kind not in ('listing', 'article'):
            raise ValueError('INVALID_CACHE_KIND')
        parser_version=sha256(within(Path(sys.modules[parser.__module__].__file__)).read_bytes()).hexdigest()
        key = sha256((kind + ':' + url + ':' + parser_version).encode()).hexdigest()
        path = within(self.state / 'cache' / (key + '.json'))
        if path.exists() and not refresh:
            if path.stat().st_size > MAX_BYTES:raise Stop('CACHE_BUDGET_EXHAUSTED')
            c = json.loads(path.read_text(encoding='utf-8'))
            if c.get('schema')!='public-facts.v2' or c.get('parser_version')!=parser_version or c['url'] != url or c['kind'] != kind:
                raise Stop('CACHE_BINDING_MISMATCH')
            self.cache_hits += 1
            return c['facts']
        if self.last_request is not None:
            self.sleeper(max(0, self.interval - (self.clock() - self.last_request)))
        self.last_request = self.clock()
        self.requests += 1
        html = self.transport(url)
        if not isinstance(html, str) or len(html.encode()) > MAX_BYTES:
            raise Stop('INVALID_RESPONSE_BUDGET')
        # Explicit challenge markers, not an ordinary site's marketing text.
        if re.search(r'<title[^>]*>[^<]*(Just a moment|Access Denied|人机验证|安全验证)', html, re.I) or re.search(r"(cf-chl-|hcaptcha[.]com/1/api|challenge-form)", html, re.I):
            raise Stop('HUMAN_VERIFICATION_REQUIRED')
        facts = parser(html, url)
        if facts.get('access_state') == 'blocked':
            raise Stop('PAGE_RESTRICTION_REPORTED')
        atomic_json(path, {'schema': 'public-facts.v2', 'parser_version':parser_version, 'url': url, 'kind': kind,
                          'observed_at': now(), 'body_sha256': sha256(html.encode()).hexdigest(),
                          'facts': facts, 'credentials_used': False})
        return facts
