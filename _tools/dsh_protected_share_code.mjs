/** Dedicated Host code. The public tool receives only project and tab references. */
import { execFile } from 'node:child_process';
import { mkdir, open, realpath } from 'node:fs/promises';
import path from 'node:path';
import { promisify } from 'node:util';

const run = promisify(execFile);
const sourcePattern = /^https:\/\/pan\.baidu\.com\/s\/1([A-Za-z0-9_-]{1,128})$/;
const taskPattern = /^transfer-[a-f0-9]{40}-scope(?:-[A-Za-z0-9_-]{1,24})?$/;
const uuid = '[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}';
const tabPattern = new RegExp(`^tab:${uuid}$`);
const sessionPattern = new RegExp(`^session-${uuid}$`);
const resolverTimeoutMs = 50000;
const toolTimeoutMs = 110000;
const selectionParameters = {
    taskId: { type: 'string', required: true },
    itemRank: { type: 'number', required: true },
};
const providers = new Map();

export function registerProtectedBrowserSession(id, provider) {
    providers.set(id, new WeakRef(provider));
}

export function forgetProtectedBrowserSession(id) {
    providers.delete(id);
}

export function isProtectedShareAddress(value) {
    if (typeof value !== 'string') return false;
    try {
        const url = new URL(value);
        return url.hostname === 'pan.baidu.com' && (/^\/(?:s\/|share\/|wap\/init(?:\/|$))/.test(url.pathname) ||
            url.searchParams.has('pwd'));
    } catch {
        return false;
    }
}

/** The two exact locators for the same share. The catalog normalizes /share/init to /s/1… . */
export function shareIdentity(source) {
    if (typeof source !== 'string') return null;
    const matched = sourcePattern.exec(source);
    if (!matched || matched[0] !== source) return null;
    return [source, `https://pan.baidu.com/share/init?surl=${matched[1]}`];
}

/** Runs atomically in the already-owned top document. No arbitrary navigation or HTML. */
export async function submitOrdinaryShare(pageAddress, code, approvedBackgroundPathSha256) {
    const visible = element => {
        const bounds = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return bounds.width > 0 && bounds.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
    };
    const label = text => String(text || '').replace(/\s+/g, '');
    const ordinaryPage = () => window.top === window && location.href === pageAddress && document.title.includes('百度网盘') &&
        document.body && !/安全验证|验证码|滑块|人机验证|访问过于频繁|登录后继续|请先登录/.test(document.body.innerText) &&
        ![...document.querySelectorAll('[role=dialog]')].some(visible);
    if (!ordinaryPage()) return false;
    const inputs = [...document.querySelectorAll('#accessCode')];
    const controls = [...document.querySelectorAll('#submitBtn')];
    if (inputs.length !== 1 || controls.length !== 1) return false;
    const [field] = inputs;
    const [control] = controls;
    if (field.tagName !== 'INPUT' || field.type !== 'text' || field.maxLength !== 20 || field.disabled ||
        field.readOnly || field.value || !visible(field) || label(field.placeholder) !== '请输入提取码，不区分大小写') return false;
    const form = field.form;
    const verifiedForm = () => form && form.method === 'get' && form.action === pageAddress &&
        field.form === form && control.closest('form') === form && control.tagName === 'DIV' && visible(control) &&
        control.getAttribute('aria-disabled') !== 'true' && label(control.textContent) === '提取文件' &&
        ![...form.querySelectorAll('button:not([type]), button[type=submit], input[type=submit], input[type=image]')].some(visible) &&
        ![...form.querySelectorAll('input:not([type=hidden]), textarea, select')].some(element => element !== field && visible(element)) &&
        !/账号|手机号|验证码|安全验证|登录/.test(form.innerText);
    if (!verifiedForm()) return false;
    const reachable = element => {
        const { left, top, width, height } = element.getBoundingClientRect();
        const hit = document.elementFromPoint(left + width / 2, top + height / 2);
        return hit === element || (hit !== null && element.contains(hit));
    };
    const accessGateMarker = /login|logon|sign.?in|passport|captcha|security|verif|challenge|auth|登录|验证|滑块|账号|手机号/i;
    const background = () => {
        const frames = [...document.querySelectorAll('iframe')].filter(visible);
        if (frames.length === 0) return { frame: null, document: null, href: null };
        if (frames.length !== 1) return null;
        const [frame] = frames;
        const src = frame.getAttribute('src');
        if (!src || frame.hasAttribute('srcdoc') || frame.getAttribute('name') || form.contains(frame) ||
            getComputedStyle(frame).position !== 'fixed' || accessGateMarker.test(`${frame.id} ${frame.title}`)) return null;
        try {
            const address = new URL(src, pageAddress);
            const loaded = frame.contentDocument;
            const body = loaded?.body;
            if (!body || loaded.readyState !== 'complete' || address.protocol !== 'https:' ||
                address.origin !== location.origin || address.username || address.password || address.search || address.hash ||
                address.pathname === location.pathname || accessGateMarker.test(decodeURIComponent(address.pathname)) ||
                address.href !== frame.contentWindow?.location.href || label(body.innerText) ||
                [...new Set([...body.children].map(child => child.tagName))].sort().join(',') !== 'DIV,SCRIPT' ||
                body.querySelector('iframe, object, embed, input, form, button, select, textarea, a, [contenteditable], [tabindex], [role], [aria-live]') ||
                accessGateMarker.test(loaded.title)) return null;
            return { frame, document: loaded, href: address.href };
        } catch {
            return null;
        }
    };
    const initialBackground = background();
    if (!initialBackground || !reachable(field) || !reachable(control)) return false;
    if (initialBackground.frame) {
        if (!/^[a-f0-9]{64}$/.test(approvedBackgroundPathSha256)) return false;
        const pathname = new URL(initialBackground.href).pathname;
        const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(pathname));
        const fingerprint = [...new Uint8Array(bytes)].map(byte => byte.toString(16).padStart(2, '0')).join('');
        if (fingerprint !== approvedBackgroundPathSha256) return false;
    }
    const sameBackground = () => {
        const current = background();
        return current && current.frame === initialBackground.frame && current.document === initialBackground.document &&
            current.href === initialBackground.href;
    };
    if (!field.isConnected || !control.isConnected || field.value || !ordinaryPage() || !verifiedForm() ||
        !sameBackground() || !reachable(field) || !reachable(control)) return false;
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    // Keep the site's extraction click, but never let its GET form serialize the code into a navigation.
    const cancelNativeSubmit = event => event.preventDefault();
    const ownSubmit = Object.getOwnPropertyDescriptor(form, 'submit');
    Object.defineProperty(form, 'submit', {configurable: true, value: () => {}});
    form.addEventListener('submit', cancelNativeSubmit, true);
    try {
        setValue.call(field, code);
        field.dispatchEvent(new Event('input', { bubbles: true }));
        field.dispatchEvent(new Event('change', { bubbles: true }));
        if (!field.isConnected || !control.isConnected || !ordinaryPage() || !verifiedForm() || field.value !== code ||
            !sameBackground() || !reachable(field) || !reachable(control)) return false;
        control.click();
        return true;
    } finally {
        setValue.call(field, '');
        form.removeEventListener('submit', cancelNativeSubmit, true);
        if (ownSubmit) Object.defineProperty(form, 'submit', ownSubmit);
        else delete form.submit;
    }
}

async function resolveReference(workspace, python, purpose, args, sessionId, signal) {
    const resolver = path.join(workspace, '_tools', 'dsh_protected_share_code.py');
    if (await realpath(resolver) !== resolver) throw new Error();
    const { stdout } = await run(python, ['-B', '-E', '-X', 'utf8', resolver, purpose, args.taskId, String(args.itemRank), sessionId],
        { cwd: workspace, windowsHide: true, signal, timeout: resolverTimeoutMs, maxBuffer: 2048 });
    return JSON.parse(stdout);
}

function verifiedActiveTab(tabs, addresses) {
    const active = tabs.filter(tab => tab.active === true);
    return active.length === 1 && tabPattern.test(active[0].id) && addresses.includes(active[0].url) ? active[0] : null;
}

function validReference(args, expectedKeys) {
    return args && Object.keys(args).sort().join(',') === expectedKeys && taskPattern.test(args.taskId) &&
        Number.isInteger(args.itemRank) && args.itemRank >= 1 && args.itemRank <= 4;
}

export function protectedShareOpenTool({ browser, state, taskKey, assertAllowed, ensureSession, agentOf, workspace, python,
    resolve = resolveReference }) {
    return {
        name: 'dsh_worldanalysis_open_share',
        description: 'Worldanalysis 专用 DSH。仅用已通知的项目只读任务在本任务浏览器打开匹配的分享页，返回标签引用。',
        parameters: selectionParameters,
        output: {
            schema: { type: 'object', additionalProperties: false, properties: {
                state: { type: 'string', required: true }, tabId: { type: 'string' },
            } },
            render: (_args, result) => [{ type: 'text', text: result.tabId ? `${result.state} ${result.tabId}` : result.state }],
        },
        isConcurrencySafe: () => false,
        timeoutMs: toolTimeoutMs,
        async execute(args, exec) {
            if (!validReference(args, 'itemRank,taskId')) return { state: 'protected_share_invalid_reference' };
            const sessionId = taskKey(exec);
            if (!sessionPattern.test(sessionId)) return { state: 'protected_share_role_unverified' };
            try {
                assertAllowed(state, 'dsh_worldanalysis_open_share', sessionId);
                assertAllowed(state, 'dsh_browser_open', sessionId);
                const reference = await resolve(workspace, python, 'open', args, sessionId, exec.signal);
                const addresses = shareIdentity(reference.source);
                if (!addresses || !/^[a-f0-9]{64}$/.test(reference.taskSha256)) {
                    return { state: 'protected_share_scope_changed' };
                }
                const carrier = browser();
                if (!carrier) return { state: 'protected_share_browser_unavailable' };
                const browserId = await ensureSession(carrier, state, sessionId, agentOf(exec));
                const tabs = await carrier.listTabs(browserId);
                let target = verifiedActiveTab(tabs, addresses);
                if (!target) {
                    exec.signal.throwIfAborted();
                    await carrier.openUrl(browserId, { url: reference.source, newTab: true }, exec.signal);
                    target = verifiedActiveTab(await carrier.listTabs(browserId), addresses);
                }
                const check = await carrier.detectChallenge(browserId, exec.signal);
                if (check.blocked !== false) return { state: 'protected_share_human_verification_required' };
                return target ? { state: 'protected_share_opened', tabId: target.id } : { state: 'protected_share_page_unverified' };
            } catch {
                return { state: 'protected_share_browser_unavailable' };
            }
        },
    };
}

async function reserve(workspace, args, taskSha256, sessionId) {
    const runtime = path.join(workspace, '.runtime');
    if (await realpath(runtime) !== runtime) throw new Error();
    const folder = path.join(runtime, 'dsh-worldanalysis', 'protected-share-attempts');
    if (await realpath(path.dirname(folder)) !== path.dirname(folder)) throw new Error();
    await mkdir(folder, { recursive: true });
    if (await realpath(folder) !== folder) throw new Error();
    const file = await open(path.join(folder, `${args.taskId}-${args.itemRank}.json`), 'wx');
    try {
        await file.writeFile(JSON.stringify({ taskId: args.taskId, itemRank: args.itemRank, tabId: args.tabId,
            taskSha256, sessionId, state: 'reserved', observedAt: new Date().toISOString() }) + '\n');
        await file.sync();
    } finally {
        await file.close();
    }
}

export function protectedShareTool({ browser, state, taskKey, assertAllowed, workspace, python,
    resolve = resolveReference, reserveAttempt = reserve, lookupProvider = id => providers.get(id)?.deref() }) {
    return {
        name: 'dsh_worldanalysis_submit_share_code',
        description: 'Worldanalysis 专用 DSH。仅用已通知的项目只读任务和现有标签提交一次普通分享提取码。账号登录和安全验证需用户办理。',
        parameters: {
            ...selectionParameters,
            tabId: { type: 'string', required: true },
        },
        output: {
            schema: { type: 'object', additionalProperties: false, properties: { state: { type: 'string', required: true } } },
            render: (_args, result) => [{ type: 'text', text: result.state }],
        },
        isConcurrencySafe: () => false,
        timeoutMs: toolTimeoutMs,
        async execute(args, exec) {
            if (!validReference(args, 'itemRank,tabId,taskId') || !tabPattern.test(args.tabId)) {
                return { state: 'protected_share_invalid_reference' };
            }
            const sessionId = taskKey(exec);
            if (!sessionPattern.test(sessionId)) return { state: 'protected_share_role_unverified' };
            let dispatched = false;
            try {
                assertAllowed(state, 'dsh_worldanalysis_submit_share_code', sessionId);
                assertAllowed(state, 'dsh_browser_fill', sessionId);
                const carrier = browser();
                const activeSession = state.sessionsByTask.get(sessionId);
                const provider = activeSession && lookupProvider(activeSession);
                if (!activeSession || !carrier?.exists(activeSession) || !provider?.exists(activeSession)) {
                    return { state: 'protected_share_browser_unavailable' };
                }
                const check = await carrier.detectChallenge(activeSession, exec.signal);
                if (check.blocked !== false) return { state: 'protected_share_human_verification_required' };
                const reference = await resolve(workspace, python, 'submit', args, sessionId, exec.signal);
                const addresses = shareIdentity(reference.source);
                const target = addresses && verifiedActiveTab(await carrier.listTabs(activeSession), addresses);
                if (!target || target.id !== args.tabId || !/^[A-Za-z0-9]{4}$/.test(reference.code) ||
                    !/^[a-f0-9]{64}$/.test(reference.taskSha256)) {
                    return { state: 'protected_share_scope_changed' };
                }
                exec.signal.throwIfAborted();
                await reserveAttempt(workspace, args, reference.taskSha256, sessionId);
                dispatched = true;
                const saved = await provider.worldanalysisSubmitOrdinaryShare(activeSession, args.tabId,
                    target.url, reference.code, exec.signal);
                return { state: saved === true ? 'protected_share_submitted_readback_required' : 'protected_share_form_unverified' };
            } catch (error) {
                if (dispatched) return { state: 'protected_share_outcome_unknown_no_retry' };
                if (error?.code === 'EEXIST') return { state: 'protected_share_already_attempted_no_retry' };
                return { state: 'protected_share_blocked' };
            }
        },
    };
}
