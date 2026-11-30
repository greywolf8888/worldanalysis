(() => {
  'use strict';
  // Diagnostic projection only: neither a UI-success decision nor an action API.
  const VERSION = '20261115.2';
  if (window.location.hostname !== 'pan.baidu.com') throw new Error('PAN_TAB_REQUIRED');
  const installed = Object.getOwnPropertyDescriptor(window, 'wzPanReceiptObserver');
  if (installed) {
    const previous = installed.value;
    if (previous && Object.isFrozen(previous) &&
        Object.getOwnPropertyDescriptor(previous, 'version')?.value === VERSION) return previous;
    throw new Error('PAN_RECEIPT_VERSION_MISMATCH_NEW_DOCUMENT_REQUIRED');
  }

  const origin = window.location.origin;
  const NativeURL = window.URL;
  const pathnameOf = Object.getOwnPropertyDescriptor(NativeURL.prototype, 'pathname').get;
  const originOf = Object.getOwnPropertyDescriptor(NativeURL.prototype, 'origin').get;
  const requestURL = window.Request &&
    Object.getOwnPropertyDescriptor(window.Request.prototype, 'url')?.get;
  const then = Promise.prototype.then;
  const receipts = [];
  const waiters = new Set();
  let operation = null;

  function isTransfer(input) {
    try {
      let url;
      // Resolve relative input against the actual document path, never the origin root.
      if (typeof input === 'string') url = new NativeURL(input, origin + window.location.pathname);
      else {
        // Native getters do not invoke arbitrary input.toString()/input.url getters.
        try {
          return originOf.call(input) === origin && pathnameOf.call(input) === '/share/transfer';
        } catch (_) { /* A Request has a native URL getter, but no pathname getter. */ }
        if (!requestURL) return false;
        url = new NativeURL(requestURL.call(input));
      }
      // Never inspect search, hash, headers, or any query/credential field.
      return url.origin === origin && url.pathname === '/share/transfer';
    } catch (_) { return false; }
  }

  function ownValue(object, key) {
    if (!object || typeof object !== 'object') return undefined;
    return Object.getOwnPropertyDescriptor(object, key)?.value;
  }

  function safeErrno(value) {
    if (typeof value === 'string' && /^-?(0|[1-9][0-9]{0,15})$/.test(value)) value = Number(value);
    return typeof value === 'number' && Number.isSafeInteger(value) ? value : null;
  }

  function safeMessage(value) {
    if (typeof value !== 'string') return null;
    const text = value.normalize('NFKC')
      .replace(/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/g, '').trim();
    // Fixed diagnostic categories retain gates, never their codes, values or URLs.
    if (/验证码|人机|安全(?:验证|校验)|captcha|human[\s_-]*(?:verification|check)|security[\s_-]*(?:verification|check)/i.test(text))
      return 'verification_required';
    if (/(?:登录|登陆|授权)(?:状态|凭证)?(?:已)?(?:失效|过期)|未(?:登录|登陆)|请(?:先|重新)?(?:登录|登陆)|(?:session|login|authorization)(?:[\s_-]+has)?[\s_-]+(?:expired|invalid|required)|not[\s_-]+logged[\s_-]+in/i.test(text))
      return 'login_required';
    if (/频繁|次数(?:已)?(?:超限|超出|超过|过多|达到?上限)|频率(?:受限|限制|过高)|rate[\s_-]*limit|too[\s_-]+many[\s_-]+requests/i.test(text))
      return 'rate_limited';
    if (/空间(?:已)?(?:不足|不够)|(?:存储|容量)(?:空间)?(?:已)?(?:不足|不够)|quota[\s_-]*(?:exceeded|full)|(?:insufficient|not[\s_-]+enough)[\s_-]+(?:storage|space)/i.test(text))
      return 'space_insufficient';
    if (/付费(?:要求|才能)|(?:需要|需|请|必须|仅限)(?:先)?(?:付费|支付|购买|开通(?:超级)?会员)|payment[\s_-]*required|paid[\s_-]+(?:plan|membership)[\s_-]+required/i.test(text))
      return 'payment_required';
    // Fail closed on the WHOLE remaining message, not a partial secret value.
    const credential = /cookie|auth|token|secret|password|passwd|pwd|credential|bearer|bduss|randsk|sign|csrf|xsrf|ticket|session|api[_ -]?key|client[_ -]?key|(?:^|[\s"'({,;])key\s*[:=]|密码|口令|令牌|提取码|验证码|认证|授权/i;
    const urlOrOpaque = /[:/\\@%?&=#<>{}\[\]]|\.[a-z]{2,}(?:\b|$)|[a-z0-9_-]{24,}/i;
    if (credential.test(text) || urlOrOpaque.test(text)) return '[REDACTED]';
    // At most 250 UTF-16 units, without splitting a surrogate pair.
    return text.slice(0, 250).replace(/[\uD800-\uDBFF]$/, '');
  }

  function snapshot() { return Object.freeze(receipts.slice()); }

  function publish(op, at, status, body) {
    let message = ownValue(body, 'message');
    if (typeof message !== 'string') message = ownValue(body, 'errmsg');
    if (typeof message !== 'string') message = ownValue(body, 'show_msg');
    receipts.push(Object.freeze({
      operation_id: op,
      at,
      http_status: typeof status === 'number' && Number.isSafeInteger(status) && status >= 0 ? status : null,
      errno: safeErrno(ownValue(body, 'errno')),
      message: safeMessage(message),
      // Original bytes are NOT retained as evidence; the page's body is untouched.
      original_http_body_bytes_preserved: false
    }));
    for (const finish of Array.from(waiters)) finish();
  }

  function observeFetch(response, op) {
    let status = null;
    const at = new Date().toISOString();
    try { status = response.status; } catch (_) { /* Unknown is not HTTP 0 or success. */ }
    try {
      const body = response.clone().json();
      then.call(body,
        value => { try { publish(op, at, status, value); } catch (_) {} },
        () => { try { publish(op, at, status, null); } catch (_) {} });
    } catch (_) { try { publish(op, at, status, null); } catch (_) {} }
  }

  function wait(timeoutMs = 4000) {
    if (receipts.length) return Promise.resolve(snapshot());
    const ms = typeof timeoutMs === 'number' && Number.isFinite(timeoutMs)
      ? Math.min(60000, Math.max(0, timeoutMs)) : 4000;
    return new Promise(resolve => {
      let timer;
      const finish = () => {
        waiters.delete(finish);
        clearTimeout(timer);
        resolve(snapshot());
      };
      waiters.add(finish);
      timer = setTimeout(finish, ms);
    });
  }

  const api = Object.freeze({
    version: VERSION,
    arm(operation_id) {
      if (operation !== null) throw new Error('PAN_RECEIPT_ALREADY_ARMED_NEW_DOCUMENT_REQUIRED');
      if (typeof operation_id !== 'string' || !/^op-[0-9a-f]{64}$/.test(operation_id))
        throw new Error('PAN_RECEIPT_OPERATION_ID_REQUIRED');
      // Business correlation only. This string grants no permission to do anything.
      operation = operation_id;
      return operation;
    },
    read: snapshot,
    wait,
    failOnKnownError(timeoutMs = 4000) {
      return wait(timeoutMs).then(rows => {
        const known = rows.find(row => (row.errno !== null && row.errno !== 0) || row.http_status >= 400);
        if (known) throw new Error(JSON.stringify(known));
        return rows;
      });
    }
  });

  const originalFetch = window.fetch;
  if (typeof originalFetch === 'function') {
    window.fetch = function fetch(input) {
      const op = operation;
      const observe = op !== null && isTransfer(input);
      const originalPromise = Reflect.apply(originalFetch, this, arguments);
      if (observe) {
        try {
          then.call(originalPromise, response => {
            try { observeFetch(response, op); } catch (_) {}
          }, () => {});
        } catch (_) { /* A non-native thenable is passed through, never assimilated. */ }
      }
      // Do NOT return a chained promise or make this wrapper async.
      return originalPromise;
    };
  }

  const proto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
  if (proto && typeof proto.open === 'function' && typeof proto.send === 'function' &&
      typeof proto.addEventListener === 'function' && typeof proto.removeEventListener === 'function') {
    const originalOpen = proto.open;
    const originalSend = proto.send;
    const add = proto.addEventListener;
    const remove = proto.removeEventListener;
    const targets = new WeakMap();
    proto.open = function open(method, url) {
      const target = isTransfer(url);
      const result = Reflect.apply(originalOpen, this, arguments);
      targets.set(this, {transfer: target});
      return result;
    };
    proto.send = function send() {
      const op = operation; // Bind at SEND, not at open or response arrival.
      const xhr = this;
      const target = targets.get(xhr);
      let listener;
      const cleanup = () => {
        if (listener) { try { remove.call(xhr, 'loadend', listener, false); } catch (_) {} }
      };
      if (op !== null && target?.transfer) {
        let done = false;
        listener = () => {
          if (done) return;
          if (targets.get(xhr) !== target) { cleanup(); return; }
          // A page callback can re-open/send this XHR before an older loadend.
          try { if (xhr.readyState !== 4) return; } catch (_) { cleanup(); return; }
          done = true;
          cleanup();
          let status = null;
          const at = new Date().toISOString();
          try { status = xhr.status; } catch (_) {}
          let body = null;
          try {
            const type = xhr.responseType;
            if (type === 'json') body = xhr.response;
            else if (type === '' || type === 'text') body = JSON.parse(xhr.responseText);
          } catch (_) { /* Even invalid JSON must retain the actual HTTP status. */ }
          try { publish(op, at, status, body); } catch (_) {}
        };
        try { add.call(xhr, 'loadend', listener, false); } catch (_) { listener = null; }
      }
      try { return Reflect.apply(originalSend, this, arguments); }
      catch (error) { cleanup(); throw error; }
    };
  }

  Object.defineProperty(window, 'wzPanReceiptObserver', {value: api});
  return api;
})()
