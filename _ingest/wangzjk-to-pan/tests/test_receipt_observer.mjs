// Offline node:vm fixtures ONLY. No browser, actual fetch/XHR, files/state writes, or network.
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import assert from 'node:assert/strict';

const code = readFileSync(new URL('../pan-receipt-observer.js', import.meta.url), 'utf8');
const OP = 'op-' + 'a'.repeat(64);
const OTHER_OP = 'op-' + 'b'.repeat(64);
const AT = '2026-11-15T16:00:00.000Z';
const KEYS = ['operation_id', 'at', 'http_status', 'errno', 'message', 'original_http_body_bytes_preserved'];
const plain = value => JSON.parse(JSON.stringify(value));
const tick = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

function fixture({hostname = 'pan.baidu.com', pathname = '/s/id', install = true, existing} = {}) {
  const forbiddenReads = [];
  const deny = label => () => { forbiddenReads.push(label); throw new Error('Forbidden fixture read: ' + label); };
  const forbid = (object, names, label) => {
    for (const name of names) Object.defineProperty(object, name, {get: deny(label + '.' + name)});
  };
  const location = {hostname, origin: 'https://' + hostname, pathname};
  forbid(location, ['href', 'search', 'hash', 'username', 'password'], 'location');
  const document = {};
  forbid(document, ['cookie'], 'document');
  const calls = [], xhrs = [], timers = new Map(), settings = {};
  let timerID = 0, requestURLReads = 0;
  const requestURLs = new WeakMap();
  class FakeRequest {
    constructor(url) { requestURLs.set(this, url); }
    get url() {
      if (!requestURLs.has(this)) throw new TypeError('Not a Request');
      requestURLReads++;
      return requestURLs.get(this);
    }
  }
  forbid(FakeRequest.prototype, ['headers', 'credentials', 'body', 'referrer'], 'Request');
  class FakeXHR {
    constructor() {
      xhrs.push(this);
      this.openCalls = []; this.sendCalls = []; this.listeners = new Map();
      this.callbackWrites = []; this.callbacks = Object.create(null);
      this.reads = {status: 0, responseType: 0, responseText: 0, response: 0};
      this.readyState = 0; this._status = 0; this._type = ''; this._text = ''; this._json = null;
      this.openResult = {open: true}; this.sendResult = {send: true};
      for (const name of ['onreadystatechange', 'onload', 'onerror', 'onloadend']) {
        Object.defineProperty(this, name, {
          get: () => this.callbacks[name] ?? null,
          set: value => { this.callbackWrites.push(name); this.callbacks[name] = value; }
        });
      }
      forbid(this, ['responseURL', 'withCredentials'], 'XHR');
    }
    open(...args) {
      this.openCalls.push({self: this, args});
      if (this.openError) throw this.openError;
      this.readyState = 1; this._status = 0; this._text = ''; this._json = null;
      return this.openResult;
    }
    send(...args) {
      this.sendCalls.push({self: this, args});
      if (this.sendError) throw this.sendError;
      if (this.completeOnSend) this.complete(this.completeOnSend);
      return this.sendResult;
    }
    addEventListener(type, callback) {
      const callbacks = this.listeners.get(type) || [];
      callbacks.push(callback); this.listeners.set(type, callbacks);
    }
    removeEventListener(type, callback) {
      this.listeners.set(type, (this.listeners.get(type) || []).filter(value => value !== callback));
    }
    get status() { this.reads.status++; return this._status; }
    get responseType() { this.reads.responseType++; return this._type; }
    set responseType(value) { this._type = value; }
    get responseText() {
      this.reads.responseText++;
      if (this._type !== '' && this._type !== 'text') throw new Error('Wrong responseType');
      return this._text;
    }
    get response() { this.reads.response++; return this._json; }
    getResponseHeader() { return deny('XHR.getResponseHeader')(); }
    getAllResponseHeaders() { return deny('XHR.getAllResponseHeaders')(); }
    dispatch(type) {
      const event = {type, target: this};
      this.callbacks['on' + type]?.call(this, event);
      for (const listener of [...(this.listeners.get(type) || [])]) listener.call(this, event);
    }
    complete({status = 200, text = '{"errno":0}', type = '', json = null} = {}) {
      this.readyState = 4; this._status = status; this._text = text; this._type = type; this._json = json;
      this.dispatch('readystatechange'); this.dispatch('load'); this.dispatch('loadend');
    }
  }
  const originalOpen = FakeXHR.prototype.open, originalSend = FakeXHR.prototype.send;
  function originalFetch(...args) {
    const pending = deferred();
    calls.push({...pending, self: this, args});
    if (settings.fetchThrow) throw settings.fetchThrow;
    if (Object.hasOwn(settings, 'fetchReturn')) return settings.fetchReturn;
    return pending.promise;
  }
  class ClockDate extends Date {
    constructor(...args) { super(...(args.length ? args : [AT])); }
    static now() { return Date.parse(AT); }
  }
  const sandbox = {
    location, document, URL, Request: FakeRequest, XMLHttpRequest: FakeXHR, fetch: originalFetch, Date: ClockDate,
    setTimeout(fn, ms) { const id = ++timerID; timers.set(id, {fn, ms}); return id; },
    clearTimeout(id) { timers.delete(id); }
  };
  forbid(sandbox, ['WebSocket', 'EventSource', 'navigator'], 'window');
  sandbox.window = sandbox;
  if (existing !== undefined) Object.defineProperty(sandbox, 'wzPanReceiptObserver', {value: existing});
  const context = vm.createContext(sandbox);
  const evaluate = () => vm.runInContext('(' + code + '\n)', context, {timeout: 1000});
  const f = {
    context, calls, xhrs, timers, settings, forbiddenReads, originalFetch, originalOpen, originalSend, FakeXHR,
    install: evaluate,
    get api() { return context.wzPanReceiptObserver; },
    get requestURLReads() { return requestURLReads; },
    fireTimers() {
      for (const [id, timer] of [...timers]) { timers.delete(id); timer.fn(); }
    }
  };
  if (install) evaluate();
  return f;
}

function fakeResponse(f, options = {}) {
  const stats = {clones: 0, cloneJSON: 0, originalBody: 0};
  const payload = () => Object.hasOwn(options, 'text') ? JSON.parse(options.text)
    : Object.hasOwn(options, 'json') ? options.json : {errno: 0};
  const value = {
    status: options.status ?? 200,
    clone() {
      stats.clones++;
      if (options.cloneError) throw options.cloneError;
      return {json() {
        stats.cloneJSON++;
        if (options.jsonPromise) return options.jsonPromise;
        return Promise.resolve().then(() => {
          if (options.jsonError) throw options.jsonError;
          return payload();
        });
      }};
    },
    json() { stats.originalBody++; return Promise.resolve().then(payload); },
    text() { stats.originalBody++; return Promise.resolve(options.text ?? JSON.stringify(payload())); }
  };
  for (const name of ['headers', 'url', 'statusText', 'body']) Object.defineProperty(value, name, {
    get() { f.forbiddenReads.push('Response.' + name); throw new Error('Forbidden response read'); }
  });
  return {value, stats};
}
async function completeFetch(f, options = {}, input = '/share/transfer', init) {
  const response = fakeResponse(f, options);
  const promise = f.context.fetch(input, init);
  f.calls.at(-1).resolve(response.value);
  await tick();
  return {...response, promise};
}
function receipt(f, expected = {}) {
  const rows = f.api.read();
  assert.ok(Object.isFrozen(rows));
  const row = rows.at(-1);
  assert.ok(row);
  assert.ok(Object.isFrozen(row));
  assert.deepEqual(Object.keys(row), KEYS);
  assert.deepEqual(plain(row), {
    operation_id: OP, at: AT, http_status: 200, errno: 0, message: null,
    original_http_body_bytes_preserved: false, ...expected
  });
  assert.deepEqual(f.forbiddenReads, []);
  return row;
}
async function expectKnownError(f, expected) {
  let error;
  try { await f.api.failOnKnownError(); } catch (caught) { error = caught; }
  assert.ok(error, 'Known HTTP/errno error must reject');
  assert.equal(error.name, 'Error');
  const data = JSON.parse(error.message);
  assert.deepEqual(Object.keys(data), KEYS);
  assert.deepEqual(data, plain(receipt(f, expected)));
  return error;
}

// Everything is a single embeddable expression; installation and diagnostic APIs create no traffic.
test('expression-only frozen API, no traffic and no private reads', async () => {
  const f = fixture();
  assert.equal(f.api.version, '20261115.2');
  assert.ok(Object.isFrozen(f.api));
  assert.deepEqual(Object.keys(f.api), ['version', 'arm', 'read', 'wait', 'failOnKnownError']);
  assert.equal(f.context.XMLHttpRequest, f.FakeXHR);
  assert.deepEqual(plain(f.api.read()), []);
  f.api.arm(OP);
  const waited = f.api.wait(), checked = f.api.failOnKnownError();
  assert.deepEqual([...f.timers.values()].map(timer => timer.ms), [4000, 4000]);
  f.fireTimers();
  assert.deepEqual(plain(await waited), []);
  assert.deepEqual(plain(await checked), []);
  assert.equal(f.calls.length, 0); assert.equal(f.xhrs.length, 0);
  assert.deepEqual(f.forbiddenReads, []);
  const descriptor = Object.getOwnPropertyDescriptor(f.context, 'wzPanReceiptObserver');
  assert.equal(descriptor.writable, false); assert.equal(descriptor.configurable, false);
  assert.doesNotMatch(code, /onreadystatechange\s*=|\.cookie\b|\.search(?:Params)?\b|getAllResponseHeaders\s*\(|getResponseHeader\s*\(|dsh_browser_|https:\/\//);
});

test('wrong host rejected BEFORE transport mutation, including lookalike host', () => {
  for (const hostname of ['example.invalid', 'pan.baidu.com.evil.invalid', 'baidu.com']) {
    const f = fixture({hostname, install: false});
    assert.throws(f.install, /PAN_TAB_REQUIRED/);
    assert.equal(f.context.fetch, f.originalFetch);
    assert.equal(f.FakeXHR.prototype.open, f.originalOpen);
    assert.equal(f.FakeXHR.prototype.send, f.originalSend);
    assert.equal(f.api, undefined); assert.equal(f.calls.length, 0);
    assert.deepEqual(f.forbiddenReads, []);
  }
});

test('different version requires new document without overwriting any existing observer', () => {
  const old = Object.freeze({version: '20261115.1', read: () => ['existing']});
  const f = fixture({install: false, existing: old});
  assert.throws(f.install, /VERSION_MISMATCH_NEW_DOCUMENT_REQUIRED/);
  assert.equal(f.api, old); assert.equal(f.context.fetch, f.originalFetch);
  assert.equal(f.FakeXHR.prototype.open, f.originalOpen);
  assert.equal(f.FakeXHR.prototype.send, f.originalSend);
});

test('same-version reinstall reuses API, wrappers, pending wait and state', async () => {
  const f = fixture(), api = f.api, fetch = f.context.fetch;
  const open = f.FakeXHR.prototype.open, send = f.FakeXHR.prototype.send;
  api.arm(OP);
  const waiting = api.wait();
  assert.equal(f.install(), api);
  assert.equal(f.context.fetch, fetch); assert.equal(f.FakeXHR.prototype.open, open);
  assert.equal(f.FakeXHR.prototype.send, send); assert.equal(f.timers.size, 1);
  await completeFetch(f);
  assert.equal((await waiting).length, 1); assert.equal(f.timers.size, 0);
  assert.equal(f.install(), api); receipt(f);
  assert.throws(() => f.api.arm(OTHER_OP), /ALREADY_ARMED_NEW_DOCUMENT_REQUIRED/);
});

test('op-64hex validation, invalid arm is not consumed, valid arm only once', () => {
  const f = fixture();
  for (const op of [null, undefined, 0, {}, 'op-', 'op-' + 'a'.repeat(63), 'op-' + 'g'.repeat(64), OP + 'x'])
    assert.throws(() => f.api.arm(op), /OPERATION_ID_REQUIRED/);
  assert.equal(f.api.arm(OP), OP);
  assert.throws(() => f.api.arm(OP), /ALREADY_ARMED/);
  assert.throws(() => f.api.arm(OTHER_OP), /ALREADY_ARMED/);
  assert.equal(f.calls.length, 0); assert.equal(f.xhrs.length, 0);
});

test('fetch preserves ORIGINAL Promise identity, response, original body, this and exact arguments', async () => {
  const f = fixture(); f.api.arm(OP);
  const init = new Proxy({}, {get() { throw new Error('Do not inspect request options/headers/body'); }, ownKeys() { throw new Error('Do not enumerate options'); }});
  const receiver = {synthetic: true};
  const source = {errno: 0, nested: {untouched: true}, success: false};
  const response = fakeResponse(f, {json: source});
  const promise = f.context.fetch.call(receiver, '/share/transfer?token=FAKE_ONLY_QUERY&sign=FAKE_ONLY_SIGN', init, 'extra');
  const call = f.calls[0];
  assert.equal(promise, call.promise); assert.equal(call.self, receiver);
  assert.equal(call.args[1], init); assert.equal(call.args[2], 'extra');
  call.resolve(response.value);
  assert.equal(await promise, response.value);
  await tick();
  receipt(f);
  assert.equal(response.stats.clones, 1); assert.equal(response.stats.cloneJSON, 1);
  assert.equal(response.stats.originalBody, 0);
  assert.equal(await response.value.json(), source);
  assert.deepEqual(source, {errno: 0, nested: {untouched: true}, success: false});
  assert.equal(f.calls.length, 1);
  assert.doesNotMatch(JSON.stringify(f.api.read()), /FAKE_ONLY|nested|success|transfer|query/i);
  assert.deepEqual(plain(await f.api.failOnKnownError()), plain(f.api.read()));
});

test('fetch preserves synchronous throws and rejection reason; no invented HTTP/errno', async () => {
  const f = fixture(); f.api.arm(OP);
  const syncError = new Error('synthetic synchronous failure'); f.settings.fetchThrow = syncError;
  assert.throws(() => f.context.fetch('/share/transfer'), error => error === syncError);
  delete f.settings.fetchThrow;
  const promise = f.context.fetch('/share/transfer'), pending = f.calls.at(-1);
  assert.equal(promise, pending.promise);
  const rejection = new Error('synthetic rejected fetch');
  const caught = promise.catch(error => error);
  pending.reject(rejection);
  assert.equal(await caught, rejection); await tick();
  const waiting = f.api.failOnKnownError(); f.fireTimers();
  assert.deepEqual(plain(await waiting), []); assert.deepEqual(plain(f.api.read()), []);
});

test('non-native thenable is not assimilated or modified', async () => {
  const f = fixture(); f.api.arm(OP);
  let thenReads = 0;
  const thenable = Object.defineProperty({}, 'then', {get() { thenReads++; throw new Error('Do not assimilate'); }});
  f.settings.fetchReturn = thenable;
  assert.equal(f.context.fetch('/share/transfer'), thenable);
  assert.equal(thenReads, 0);
  const waiting = f.api.wait(1); f.fireTimers(); assert.deepEqual(plain(await waiting), []);
});

test('late pre-arm fetch response never binds to new op, even if the old response is an error', async () => {
  const f = fixture();
  f.context.fetch('/share/transfer'); const old = f.calls[0];
  f.api.arm(OP);
  await completeFetch(f);
  const late = fakeResponse(f, {status: 403, json: {errno: 113}});
  old.resolve(late.value); await tick();
  assert.equal(late.stats.clones, 0); assert.equal(f.api.read().length, 1); receipt(f);
  assert.equal((await f.api.failOnKnownError()).length, 1);
});

test('only exact observed same-origin /share/transfer is inspected', async () => {
  const f = fixture(); f.api.arm(OP);
  for (const input of ['/api/transfer', '/share/transfer/', '/share/transfers', '/share/transferx', '/share/transfer%2f',
    'https://other.invalid/share/transfer', 'http://pan.baidu.com/share/transfer', 'data:text/plain,/share/transfer']) {
    const response = await completeFetch(f, {}, input);
    assert.equal(response.stats.clones, 0);
  }
  assert.deepEqual(plain(f.api.read()), []); assert.deepEqual(f.forbiddenReads, []);
});

test('relative fetch resolves against current document pathname, not the origin root', async () => {
  const f = fixture({pathname: '/s/id'}); f.api.arm(OP);
  for (const input of ['share/transfer', './share/transfer', 'transfer', '../share/transfer/', '//other.invalid/share/transfer']) {
    const response = await completeFetch(f, {}, input);
    assert.equal(response.stats.clones, 0);
  }
  assert.deepEqual(plain(f.api.read()), []);
  const target = await completeFetch(f, {}, '../share/transfer?sign=INPUTVALUE');
  assert.equal(target.stats.clones, 1); receipt(f);
  f.context.location.pathname = '/nested/deep/view';
  const ignored = await completeFetch(f, {}, '../share/transfer');
  assert.equal(ignored.stats.clones, 0);
  await completeFetch(f, {}, '../../share/transfer');
  assert.equal(f.api.read().length, 2);
  assert.deepEqual(f.forbiddenReads, []);
  assert.doesNotMatch(JSON.stringify(f.api.read()), /INPUTVALUE|nested|https|sign/);
  const trailing = fixture({pathname: '/s/id/'}); trailing.api.arm(OP);
  assert.equal((await completeFetch(trailing, {}, '../share/transfer')).stats.clones, 0);
  await completeFetch(trailing, {}, '../../share/transfer'); receipt(trailing);
});

test('relative XHR open uses document pathname and retains exact original arguments', () => {
  const f = fixture({pathname: '/s/id'}); f.api.arm(OP);
  for (const input of ['share/transfer', './share/transfer', '../share/transfer/']) {
    const xhr = new f.FakeXHR(); xhr.open('POST', input); xhr.send(); xhr.complete();
    assert.equal(xhr.openCalls[0].args[1], input); assert.equal(xhr.reads.status, 0);
  }
  assert.deepEqual(plain(f.api.read()), []);
  const xhr = new f.FakeXHR(), input = '../share/transfer?token=INPUTVALUE';
  xhr.open('POST', input); xhr.send(); xhr.complete(); receipt(f);
  assert.equal(xhr.openCalls[0].args[1], input); assert.equal(xhr.sendCalls.length, 1);
  assert.doesNotMatch(JSON.stringify(f.api.read()), /INPUTVALUE|token|share/);
});

test('URL and branded Request inputs project pathname only; no arbitrary url/toString getters', async () => {
  const f = fixture(); f.api.arm(OP);
  const url = new URL('https://pan.baidu.com/share/transfer?token=FAKE_URL_QUERY#FAKE_FRAGMENT');
  for (const name of ['href', 'search', 'hash', 'username', 'password', 'pathname', 'origin'])
    Object.defineProperty(url, name, {get() { f.forbiddenReads.push('input.' + name); throw new Error('Do not read override'); }});
  await completeFetch(f, {}, url);
  const request = new f.context.Request('https://pan.baidu.com/share/transfer?randsk=FAKE_REQUEST_QUERY');
  await completeFetch(f, {}, request);
  assert.equal(f.requestURLReads, 1); assert.equal(f.api.read().length, 2); receipt(f);
  const arbitrary = {};
  for (const name of ['url', 'toString', 'headers', 'token']) Object.defineProperty(arbitrary, name, {
    get() { f.forbiddenReads.push('arbitrary.' + name); throw new Error('Do not coerce arbitrary input'); }
  });
  const ignored = await completeFetch(f, {}, arbitrary);
  assert.equal(ignored.stats.clones, 0); assert.equal(f.api.read().length, 2);
  assert.deepEqual(f.forbiddenReads, []);
  assert.doesNotMatch(JSON.stringify(f.api.read()), /FAKE_|https|transfer/);
});

test('known nonzero errno throws ONLY white-listed JSON, even with HTTP 200', async () => {
  const f = fixture(); f.api.arm(OP);
  await completeFetch(f, {json: {errno: 113, errmsg: '请稍后重试', request_id: 'FAKE_PRIVATE_FIELD'}});
  const error = await expectKnownError(f, {errno: 113, message: '请稍后重试'});
  assert.doesNotMatch(error.message, /FAKE_PRIVATE_FIELD|request_id/);
});

test('non-JSON / clone / JSON failures retain ACTUAL HTTP error status without errno zero', async t => {
  for (const [name, options] of [
    ['non-JSON', {status: 503, text: '<html>FAKE_RAW_PRIVATE_TEXT</html>'}],
    ['clone throws', {status: 401, cloneError: new Error('FAKE_PRIVATE_CLONE_ERROR')}],
    ['JSON rejects', {status: 429, jsonError: new Error('FAKE_PRIVATE_JSON_ERROR')}]
  ]) await t.test(name, async () => {
    const f = fixture(); f.api.arm(OP); await completeFetch(f, options);
    const error = await expectKnownError(f, {http_status: options.status, errno: null});
    assert.doesNotMatch(error.message, /FAKE_|html|Error/);
  });
});

test('HTTP error is still known when response errno is zero', async () => {
  const f = fixture(); f.api.arm(OP); await completeFetch(f, {status: 403, json: {errno: 0}});
  await expectKnownError(f, {http_status: 403});
});

test('JSON parse failure and unsupported errno values at HTTP200 remain unknown, not success/error', async () => {
  for (const options of [{text: 'not JSON'}, {json: null}, {json: []}, {json: {errno: 'bad'}},
    {json: {errno: false}}, {json: {errno: {token: 'FAKE'}}}, {json: {errno: Infinity}}, {json: {errno: 1.5}}]) {
    const f = fixture(); f.api.arm(OP); await completeFetch(f, options);
    receipt(f, {errno: null});
    assert.equal((await f.api.failOnKnownError()).length, 1);
  }
  const f = fixture(); f.api.arm(OP); await completeFetch(f, {json: {errno: '-9', message: '保存失败'}});
  await expectKnownError(f, {errno: -9, message: '保存失败'});
});

test('no non-whitelist fields are accessed, getters are not invoked, original object unchanged', async () => {
  const f = fixture(); f.api.arm(OP);
  const payload = {errno: 0, errmsg: '普通诊断', nested: {raw: 'FAKE_NESTED_SECRET'}};
  for (const field of ['message', 'cookie', 'headers', 'token', 'sign', 'randsk', 'url', 'toJSON'])
    Object.defineProperty(payload, field, {enumerable: true, get() { f.forbiddenReads.push('body.' + field); throw new Error('Do not read private/accessor field'); }});
  const response = await completeFetch(f, {json: payload});
  receipt(f, {message: '普通诊断'});
  assert.equal(response.stats.originalBody, 0);
  assert.equal(payload.nested.raw, 'FAKE_NESTED_SECRET');
  assert.deepEqual(f.forbiddenReads, []);
  assert.doesNotMatch(JSON.stringify(f.api.read()), /FAKE_|nested|headers|cookie|token|randsk|url/);
});

test('messages containing URLs, credentials, encoded disguises or opaque secrets redact as a whole', async () => {
  const messages = [
    'failed https://pan.baidu.com/s/DIAGVALUE?pwd=abcd', '//pan.baidu.com/DIAGVALUE', 'pan.baidu.com',
    '/share/transfer?token=DIAGVALUE', 'user@host.invalid', 'token DIAGVALUE', 'accessToken DIAGVALUE',
    'Cookie BDUSS=DIAGVALUE', 'Authorization Bearer DIAGVALUE', 'randsk DIAGVALUE', 'sign DIAGVALUE',
    'session_id DIAGVALUE', 'client_key DIAGVALUE', 'password DIAGVALUE', 'key=DIAGVALUE',
    '提取码 abcd', 'ｈｔｔｐｓ：／／pan.baidu.com/DIAGVALUE', '{"access_token":"DIAGVALUE"}',
    'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789', 'https%3A%2F%2Fexample.invalid%2FDIAGVALUE'
  ];
  for (const hidden of [0, 0x200b, 0xfeff])
    messages.push('to' + String.fromCharCode(hidden) + 'ken DIAGVALUE');
  messages.push('to' + String.fromCharCode(92) + 'u006ben=DIAGVALUE');
  for (const message of messages) {
    const f = fixture(); f.api.arm(OP); await completeFetch(f, {json: {errno: 113, message}});
    const error = await expectKnownError(f, {errno: 113, message: '[REDACTED]'});
    assert.doesNotMatch(error.message, /DIAGVALUE|pan\.baidu|abcd|1234|Bearer|access_token/i);
  }
});

test('explicit gates become fixed safe enums before credential/URL redaction', async () => {
  const cases = [
    ['验证码 482731，请验证 https://pan.baidu.com/s/DIAGVALUE?token=DIAGVALUE', 'verification_required'],
    ['请完成人机验证 randsk=DIAGVALUE', 'verification_required'],
    ['安全验证 code=482731', 'verification_required'],
    ['captcha required value=482731', 'verification_required'],
    ['登录状态已失效 session=DIAGVALUE', 'login_required'],
    ['未登录 Cookie BDUSS=DIAGVALUE', 'login_required'],
    ['授权凭证已过期 token=DIAGVALUE', 'login_required'],
    ['session has expired token=DIAGVALUE', 'login_required'],
    ['not logged in cookie=DIAGVALUE', 'login_required'],
    ['操作频繁 sign=DIAGVALUE', 'rate_limited'],
    ['转存次数已达上限 token=DIAGVALUE', 'rate_limited'],
    ['次数超过限制 value=482731', 'rate_limited'],
    ['too many requests auth=DIAGVALUE', 'rate_limited'],
    ['空间不足 https://pan.baidu.com/s/DIAGVALUE', 'space_insufficient'],
    ['存储空间已不足 value=482731', 'space_insufficient'],
    ['quota exceeded session=DIAGVALUE', 'space_insufficient'],
    ['此功能需要付费 token=DIAGVALUE', 'payment_required'],
    ['付费要求，请支付482731元 url=https://pan.baidu.com/DIAGVALUE', 'payment_required'],
    ['请开通超级会员 token=DIAGVALUE', 'payment_required'],
    ['payment required access_token=DIAGVALUE', 'payment_required']
  ];
  for (const [message, expected] of cases) {
    const f = fixture(); f.api.arm(OP);
    await completeFetch(f, {json: {errno: 113, message}});
    const error = await expectKnownError(f, {errno: 113, message: expected});
    assert.doesNotMatch(error.message, /DIAGVALUE|482731|https|token|session|randsk|pan\.baidu/i);
    assert.equal(f.calls.length, 1); assert.equal(f.xhrs.length, 0);
  }
});

test('gate category alone never throws or turns errno zero into a UI-success claim', async () => {
  for (const [message, expected] of [
    ['验证码 482731 token=DIAGVALUE', 'verification_required'],
    ['未登录 session=DIAGVALUE', 'login_required'],
    ['操作频繁 sign=DIAGVALUE', 'rate_limited'],
    ['空间不足 token=DIAGVALUE', 'space_insufficient'],
    ['需要付费 randsk=DIAGVALUE', 'payment_required']
  ]) {
    const f = fixture(); f.api.arm(OP); await completeFetch(f, {json: {errno: 0, message}});
    receipt(f, {message: expected});
    assert.equal((await f.api.failOnKnownError()).length, 1);
    assert.doesNotMatch(JSON.stringify(f.api.read()), /DIAGVALUE|482731|success|complete|saved/);
  }
});

test('XHR gate message exports only safe enum, never verification digits or credential values', async () => {
  const f = fixture(); f.api.arm(OP); const xhr = new f.FakeXHR();
  xhr.open('POST', '/share/transfer'); xhr.send();
  xhr.complete({type: 'json', json: {errno: 113, errmsg: '验证码 482731，请到https://pan.baidu.com/DIAGVALUE?sign=DIAGVALUE完成安全验证'}});
  const error = await expectKnownError(f, {errno: 113, message: 'verification_required'});
  assert.doesNotMatch(error.message, /482731|DIAGVALUE|https|sign|验证码/);
});

test('safe Unicode messages are capped at 250 UTF-16 units without broken surrogate pairs', async () => {
  for (const [message, expected] of [['保存失败', '保存失败'], ['存'.repeat(300), '存'.repeat(250)],
    ['存'.repeat(249) + '😀尾', '存'.repeat(249)], ['保存\n失败', '保存失败']]) {
    const f = fixture(); f.api.arm(OP);
    await completeFetch(f, {json: {errno: 0, show_msg: message}});
    const actual = receipt(f, {message: expected}).message;
    assert.ok(actual.length <= 250); assert.doesNotMatch(actual, /[\uD800-\uDBFF]$/);
  }
});

test('XHR constructor/callbacks/events/this/arguments and native open/send returns are preserved', () => {
  const f = fixture({install: false}), xhr = new f.FakeXHR(), seen = [];
  const onReady = function (event) { seen.push([this, event.type]); };
  const onLoad = function (event) { seen.push([this, event.type]); };
  const onEnd = function (event) { seen.push([this, event.type]); };
  xhr.onreadystatechange = onReady; xhr.onload = onLoad; xhr.onloadend = onEnd;
  let pageListener = 0; xhr.addEventListener('loadend', () => pageListener++);
  const callbackWrites = [...xhr.callbackWrites];
  f.install(); f.api.arm(OP);
  const body = new Proxy({}, {get() { throw new Error('Do not inspect XHR body'); }});
  const openArgs = ['POST', '/share/transfer?sign=FAKE_QUERY', false, 'FAKE_USERNAME', 'FAKE_PASSWORD'];
  assert.equal(xhr.open(...openArgs), xhr.openResult);
  assert.equal(xhr.send(body, 'extra'), xhr.sendResult);
  assert.deepEqual(xhr.openCalls[0].args, openArgs); assert.equal(xhr.openCalls[0].self, xhr);
  assert.equal(xhr.sendCalls[0].args[0], body); assert.equal(xhr.sendCalls[0].args[1], 'extra');
  assert.equal(xhr.sendCalls[0].self, xhr);
  xhr.complete(); receipt(f);
  assert.equal(xhr.onreadystatechange, onReady); assert.equal(xhr.onload, onLoad); assert.equal(xhr.onloadend, onEnd);
  assert.deepEqual(xhr.callbackWrites, callbackWrites);
  assert.deepEqual(seen, [[xhr, 'readystatechange'], [xhr, 'load'], [xhr, 'loadend']]);
  assert.equal(pageListener, 1); assert.equal(xhr.listeners.get('loadend').length, 1);
  assert.equal(xhr.openCalls.length, 1); assert.equal(xhr.sendCalls.length, 1); assert.equal(f.calls.length, 0);
});

test('XHR binds at send: open-before-arm/send-after-arm binds; send-before-arm late loadend does not', async () => {
  const f = fixture(), old = new f.FakeXHR(), opened = new f.FakeXHR();
  old.open('POST', '/share/transfer'); old.send();
  opened.open('POST', '/share/transfer');
  f.api.arm(OP); opened.send();
  old.complete({status: 403, text: '{"errno":113}'});
  assert.deepEqual(plain(f.api.read()), []); assert.equal(old.reads.status, 0);
  opened.complete(); receipt(f);
  assert.equal((await f.api.failOnKnownError()).length, 1);
  const later = new f.FakeXHR(); later.open('POST', '/share/transfer'); later.send();
  later.complete({text: '{"errno":113}'});
  assert.equal(f.api.read().length, 2); await expectKnownError(f, {errno: 113});
});

test('late pre-arm loadend cannot bind to an armed resend on the SAME XHR', async () => {
  const f = fixture(), xhr = new f.FakeXHR();
  xhr.open('POST', '/share/transfer'); xhr.send();
  let callbacks = 0;
  const originalCallback = () => {
    if (++callbacks === 1) {
      f.api.arm(OP); xhr.open('POST', '/share/transfer'); xhr.send();
    }
  };
  xhr.onreadystatechange = originalCallback;
  xhr.complete({text: '{"errno":113}'});
  assert.equal(xhr.readyState, 1); assert.deepEqual(plain(f.api.read()), []);
  xhr.complete(); receipt(f);
  assert.equal((await f.api.failOnKnownError()).length, 1);
  assert.equal(callbacks, 2); assert.equal(xhr.onreadystatechange, originalCallback);
  assert.equal(xhr.sendCalls.length, 2); assert.equal(xhr.openCalls.length, 2);
});

test('reopening inside an armed XHR callback discards stale listener instead of duplicating the next receipt', () => {
  const f = fixture(); f.api.arm(OP); const xhr = new f.FakeXHR();
  let callbacks = 0;
  xhr.onreadystatechange = () => {
    if (++callbacks === 1) { xhr.open('POST', '/share/transfer'); xhr.send(); }
  };
  xhr.open('POST', '/share/transfer'); xhr.send(); xhr.complete({text: '{"errno":113}'});
  assert.deepEqual(plain(f.api.read()), []);
  xhr.complete(); receipt(f); assert.equal(f.api.read().length, 1);
});

test('unrelated XHR paths and cross-origin URLs do not read response or change callbacks', () => {
  const f = fixture(); f.api.arm(OP);
  for (const path of ['/share/transfer/', '/share/list', '/api/transfer', 'https://other.invalid/share/transfer']) {
    const xhr = new f.FakeXHR(); let callbacks = 0; xhr.onreadystatechange = () => callbacks++;
    xhr.open('POST', path); xhr.send(); xhr.complete();
    assert.equal(callbacks, 1); assert.deepEqual(xhr.reads, {status: 0, responseType: 0, responseText: 0, response: 0});
    assert.equal(xhr.listeners.get('loadend'), undefined);
  }
  assert.deepEqual(plain(f.api.read()), []); assert.deepEqual(f.forbiddenReads, []);
});

test('XHR JSON, non-JSON HTTP errors, and unsupported bodies keep real status and no raw body', async t => {
  for (const [name, completion, expected, reads] of [
    ['json responseType', {type: 'json', json: {errno: 113, message: '稍后重试', token: 'FAKE_PRIVATE'}}, {errno: 113, message: '稍后重试'}, {text: 0, json: 1}],
    ['non-JSON error', {status: 503, text: '<html>FAKE_PRIVATE</html>'}, {http_status: 503, errno: null}, {text: 1, json: 0}],
    ['HTTP429 with errno0', {status: 429, text: '{"errno":0}'}, {http_status: 429}, {text: 1, json: 0}],
    ['unsupported responseType', {status: 401, type: 'arraybuffer', json: {token: 'FAKE_PRIVATE'}}, {http_status: 401, errno: null}, {text: 0, json: 0}]
  ]) await t.test(name, async () => {
    const f = fixture(); f.api.arm(OP); const xhr = new f.FakeXHR();
    xhr.open('POST', '/share/transfer'); xhr.send(); xhr.complete(completion);
    const error = await expectKnownError(f, expected);
    assert.equal(xhr.reads.responseText, reads.text); assert.equal(xhr.reads.response, reads.json);
    assert.doesNotMatch(error.message, /FAKE_|html|token/);
  });
});

test('synchronous XHR completion is observed, callback return and send return remain original', () => {
  const f = fixture(); f.api.arm(OP); const xhr = new f.FakeXHR();
  let callbackCalls = 0;
  const callback = () => { callbackCalls++; return 'original callback result'; };
  xhr.onreadystatechange = callback; xhr.completeOnSend = {text: '{"errno":0}'};
  xhr.open('POST', '/share/transfer', false);
  assert.equal(xhr.send(), xhr.sendResult);
  receipt(f); assert.equal(callbackCalls, 1); assert.equal(xhr.onreadystatechange, callback);
  xhr.dispatch('loadend'); assert.equal(f.api.read().length, 1);
});

test('XHR original open/send errors propagate unchanged and observer listener is cleaned up', () => {
  const f = fixture(); f.api.arm(OP); const xhr = new f.FakeXHR();
  const openError = new Error('synthetic open error'); xhr.openError = openError;
  assert.throws(() => xhr.open('POST', '/share/transfer'), error => error === openError);
  delete xhr.openError;
  xhr.open('POST', '/share/transfer'); const sendError = new Error('synthetic send error'); xhr.sendError = sendError;
  assert.throws(() => xhr.send(), error => error === sendError);
  assert.equal(xhr.listeners.get('loadend').length, 0);
  xhr.dispatch('loadend'); assert.deepEqual(plain(f.api.read()), []);
});

test('XHR reuse classifies each open without stale paths or callbacks', () => {
  const f = fixture(); f.api.arm(OP); const xhr = new f.FakeXHR();
  let calls = 0; const callback = () => calls++; xhr.onreadystatechange = callback;
  xhr.open('POST', '/share/transfer'); xhr.send(); xhr.complete(); receipt(f);
  xhr.open('GET', '/share/list'); xhr.send(); xhr.complete({text: '{"errno":113}'});
  assert.equal(f.api.read().length, 1); assert.equal(calls, 2); assert.equal(xhr.onreadystatechange, callback);
  assert.equal(xhr.reads.status, 1); assert.equal(xhr.sendCalls.length, 2);
});

test('timeout is an empty observation, never an errno/HTTP/UI-success result or an action', async () => {
  const f = fixture(); f.api.arm(OP);
  f.context.fetch('/share/transfer'); const pending = f.calls[0];
  const waited = f.api.wait(0), checked = f.api.failOnKnownError(7);
  assert.deepEqual([...f.timers.values()].map(timer => timer.ms), [0, 7]);
  f.fireTimers();
  assert.deepEqual(plain(await waited), []); assert.deepEqual(plain(await checked), []);
  assert.deepEqual(plain(f.api.read()), []); assert.equal(f.calls.length, 1); assert.equal(f.xhrs.length, 0);
  const response = fakeResponse(f); pending.resolve(response.value); await tick(); receipt(f);
  assert.equal(f.calls.length, 1); assert.deepEqual(f.forbiddenReads, []);
});

test('pending waiters resolve only actual observations, snapshots cannot mutate retained state', async () => {
  const f = fixture(); f.api.arm(OP);
  const first = f.api.wait(), second = f.api.failOnKnownError();
  const oldSnapshot = f.api.read();
  await completeFetch(f);
  const [a, b] = await Promise.all([first, second]);
  assert.equal(a.length, 1); assert.equal(b.length, 1); assert.equal(oldSnapshot.length, 0);
  assert.equal(f.timers.size, 0);
  assert.throws(() => a.push({errno: 0}), error => error.name === 'TypeError');
  assert.throws(() => { a[0].errno = 113; }, TypeError);
  assert.notEqual(f.api.read(), f.api.read()); receipt(f);
});
