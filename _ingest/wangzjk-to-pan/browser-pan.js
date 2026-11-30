/* Inject this expression ONLY with dsh_browser_execute in the authorized Pan tab.
 * Normal, currently rendered DOM controls only: no transport, credentials, storage,
 * account internals or private application hooks. No automatic waits or retries.
 *
 * API: window.wzPanUI.{capture,status,openChooser,selectDestination,createFolder,
 *                     commitTransfer}; versioned installation preserves live state.
 *
 * IMPORTANT: THIS IS AN ACCIDENT-PREVENTION HELPER, NOT AN AUTHORIZATION BOUNDARY.
 * It cannot read the local journal, prove a checkpoint exists, authenticate JSON,
 * or authorize a cloud write. The root human/tool must ACTUALLY persist the bound
 * mkdir checkpoint / call the local Journal.claim(operation_id), await its real
 * return, and only THEN pass that returned op to commitTransfer({op}). Never
 * fabricate a grant, wrap an operation-id string as authority, or skip claim.
 *
 * createFolder({phase:'begin'|'fill'|'confirm',parentPath,name,checkpoint}) needs a
 * caller-persisted checkpoint with checkpoint_id,parent_path,name,state:'claimed',
 * persisted_at (ISO time). Its shape is only an additional consistency guard.
 * selectDestination(path) clicks ONE exact, already rendered node, not missing
 * ancestors. After selecting a parent, actual child nodes must exist before
 * mkdir; a selected highlight alone is NOT proof that its listing has loaded.
 *
 * commitTransfer({op}) accepts the structured local Journal.claim result, whose
 * state is submission_unknown and ever_claimed is true. It rechecks the share,
 * checked source set and exact destination immediately before ONE DOM click.
 * If a tool times out, ONLY capture()/status()/normal readback are safe. There
 * is no reset/rearm/retry API. Page-local sets cannot survive navigation; the
 * durable local journal remains the authoritative at-most-once gate. UI success
 * text is normal_ui_dom evidence, NEVER original HTTP response bytes. Directory
 * size 0 denotes selected-root metadata only, never recursive verification. */
(() => {
  'use strict';
  const VERSION = '20261117.occupancy.1';
  const ROOT = '/apps/教育分析学习/wangzjk.com';
  const PAN = 'https://pan.baidu.com';
  const fail = code => { throw Error(code); };
  const pageGuard = () => {
    if (location.origin !== PAN) fail('AUTHORIZED_PAN_TAB_REQUIRED');
  };
  pageGuard();
  if (window.wzPanUI) {
    if (window.wzPanUI.version !== VERSION) fail('PAN_HELPER_VERSION_MISMATCH_KEEP_EXISTING_STATE');
    if (typeof window.wzPanUI.status !== 'function') fail('PAN_HELPER_EXISTING_API_INVALID');
    return {installed:true, reused:true, version:VERSION, state:window.wzPanUI.status()};
  }

  const all = (scope, selector) => {
    const nodes = Array.from(scope.querySelectorAll(selector));
    if (nodes.length > 5000) fail('DOM_BUDGET_EXCEEDED_READ_ONLY');
    return nodes;
  };
  const text = el => (el?.innerText ?? el?.textContent ?? '').trim();
  const label = el => (el?.value && el.tagName === 'INPUT' ? el.value : text(el)).replace(/\s+/g, '');
  const visible = el => {
    if (!el || !(el.offsetWidth || el.offsetHeight || el.getClientRects().length)) return false;
    for (let node=el; node; node=node.parentElement) {
      if (node.hidden || node.getAttribute('aria-hidden') === 'true') return false;
      const style = getComputedStyle(node);
      if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return false;
    }
    return true;
  };
  const enabled = el => {
    for (let node=el; node; node=node.parentElement) {
      if (node.disabled || node.getAttribute('aria-disabled') === 'true'
          || node.classList.contains('disabled') || node.classList.contains('g-disabled')) return false;
    }
    return true;
  };
  const controls = (scope, wanted) => {
    const matches = all(scope, 'button,a,span,[role="button"],input[type="button"],input[type="submit"]')
      .filter(el => visible(el) && enabled(el) && label(el) === wanted);
    // Click the deepest label: its normal event bubbles to the actual control.
    // Ancestor+label are ONE button, not two independent confirmations.
    return matches.filter(el => !matches.some(other => other !== el && el.contains(other)));
  };
  const uniqueControl = (scope, wanted) => {
    const matches = controls(scope, wanted);
    if (matches.length !== 1) fail('EXACT_VISIBLE_CONTROL_REQUIRED_' + wanted);
    return matches[0];
  };
  const cleanText = (value, max=4096) => typeof value === 'string' && value.length > 0
    && value.length <= max && value === value.trim() && !/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/u.test(value);
  const component = value => {
    if (!cleanText(value, 256) || /[\/\\]/.test(value) || value === '.' || value === '..') fail('UNSAFE_PATH_COMPONENT');
    let decoded;
    try { decoded = decodeURIComponent(value); } catch { fail('UNSAFE_PATH_COMPONENT'); }
    if (!cleanText(decoded, 256) || /[\/\\]/.test(decoded) || decoded === '.' || decoded === '..') fail('UNSAFE_PATH_COMPONENT');
    return value;
  };
  const cloudPath = value => {
    if (!cleanText(value) || !value.startsWith('/') || value.includes('//') || value.includes('\\')
        || (value !== '/' && value.endsWith('/'))) fail('CANONICAL_CLOUD_PATH_REQUIRED');
    if (value !== '/') value.slice(1).split('/').forEach(component);
    return value;
  };
  const scopedPath = value => {
    cloudPath(value);
    if (value !== ROOT && !value.startsWith(ROOT + '/')) fail('DESTINATION_OUTSIDE_BUSINESS_ROOT');
    return value;
  };
  const time = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(value) && Number.isFinite(Date.parse(value));
  const opaque = value => cleanText(value, 128) && /^[A-Za-z0-9][A-Za-z0-9_.:-]*$/.test(value);
  const shareToken = () => {
    const match = location.pathname.match(/^\/s\/(1[A-Za-z0-9_-]{1,128})\/?$/);
    return match ? match[1] : null;
  };
  const shareRootPath = () => {
    const hash = location.hash || '';
    if (!hash || hash === '#' || hash === '#/' || hash === '#list') return '/';
    const match = hash.match(/(?:^|[?&#/])path=([^&]*)/);
    if (!match) return null;
    try { return cloudPath(decodeURIComponent(match[1])); } catch { return null; }
  };
  const requireShareRoot = () => {
    pageGuard();
    const token = shareToken();
    if (!token) fail('NORMAL_SHARE_PAGE_REQUIRED');
    if (shareRootPath() !== '/') fail('SHARE_ROOT_LISTING_REQUIRED');
    return token;
  };
  const noBlockingUI = () => {
    pageGuard();
    const blocked = all(document, '#challenge-form,[class*="cf-chl-"],[class*="geetest"],[class*="captcha"]')
      .some(visible);
    if (blocked || /人机验证|安全验证|访问过于频繁|操作过于频繁|访问受限|Access Denied|Just a moment/i.test(text(document.body)))
      fail('PLATFORM_GATE_STOP_NO_RETRY');
  };

  const state = {openerAttempted:false, attemptedOps:new Set(), attemptedShares:new Set(),
    transfers:[], mkdirAttempts:new Map(), activeMkdir:null};
  const treeEntries = scope => all(scope, 'span.treeview-txt[node-path]').filter(visible);
  const chooser = () => {
    const entries = treeEntries(document);
    if (!entries.length) return null;
    // Observed modern UI nests a role=dialog content region inside this panel.
    // The footer is its sibling, so the nearest role=dialog alone omits 确定.
    // Prefer ONLY this real share-save panel common ancestor, never document or
    // an arbitrary modal wrapper. Missing/ambiguous controls still fail closed.
    const scopes = [...new Set(entries.map(el =>
      el.closest('.wp-modal__panel.share-save-dialog[role="dialog"]') || el.closest(
        '.dialog,[role="dialog"],.module-dialog,.nd-dialog,.dialog-file-tree,.share-save-dialog')).filter(visible))];
    if (scopes.length !== 1 || entries.some(el => !scopes[0]?.contains(el))) fail('UNAMBIGUOUS_CHOOSER_SCOPE_REQUIRED');
    return scopes[0];
  };
  const selectedPaths = scope => all(scope, '.treeview-node-on .treeview-txt[node-path]')
    .filter(visible).map(el => el.getAttribute('node-path'));
  const directChild = (parent, path) => {
    const prefix = parent === '/' ? '/' : parent + '/';
    return path.startsWith(prefix) && path.length > prefix.length && !path.slice(prefix.length).includes('/');
  };
  const chooserSnapshot = scope => {
    if (!scope) return {visible:false, selected:null, selected_paths:[], loading:false, child_paths:[], available_paths:[]};
    const selected = selectedPaths(scope);
    const paths = treeEntries(scope).map(el => el.getAttribute('node-path'));
    const children = selected.length === 1 ? paths.filter(path => directChild(selected[0], path)) : [];
    const busy = all(scope, '.treeview-loading,.treeview-node-loading,[aria-busy="true"]')
      .some(visible);
    return {visible:true, selected:selected.length === 1 ? selected[0] : null, selected_paths:selected,
      loading:busy || selected.length !== 1, // Empty is not completeness; independent inventory remains required.
      child_paths:children, available_paths:paths,
      folder_editor_visible:all(scope, 'input.shareFolderInput').some(visible)};
  };
  const requireChooser = () => {
    const scope = chooser();
    if (!scope) fail('CHOOSER_NOT_VISIBLE');
    return scope;
  };
  const checked = row => {
    const evidence = [];
    const native = all(row, 'input[type="checkbox"]');
    native.forEach(el => evidence.push({value:el.checked === true, source:'native_checkbox'}));
    const aria = [row, ...all(row, '[aria-checked],[aria-selected]')];
    aria.forEach(el => {
      for (const attr of ['aria-checked', 'aria-selected']) {
        const value = el.getAttribute(attr);
        if (value === 'true' || value === 'false') evidence.push({value:value === 'true', source:attr});
      }
    });
    if (row.classList.contains('check') || row.classList.contains('checked')) evidence.push({value:true, source:'row_checked_class'});
    const boxes = all(row, '.checkbox,.icon-checkbox,.icon-check');
    if (!evidence.length && boxes.length) evidence.push({value:boxes.some(el =>
      el.classList.contains('checked') || el.classList.contains('check') || el.classList.contains('icon-checkbox-checked')), source:'checkbox_class'});
    const values = [...new Set(evidence.map(item => item.value))];
    return {checked:values.length === 1 ? values[0] : null, checked_evidence:evidence.map(item => item.source)};
  };
  const countEvidence = (row, filename) => {
    const chunks = [];
    const walk = node => {
      if (node === filename) return;
      if (node.nodeType === 3) { chunks.push(node.textContent); return; }
      if (node.nodeType !== 1 || !visible(node) || /^(SCRIPT|STYLE|NOSCRIPT)$/.test(node.tagName)) return;
      Array.from(node.childNodes).forEach(walk);
    };
    walk(row);
    return chunks.find(value => /^\s*[0-9][0-9,]*\s*个文件\s*$/.test(value))?.trim() || null;
  };
  const shareRows = () => all(document, 'dd[data-file-key]').filter(visible).map(row => {
    const anchor = row.querySelector('a.filename');
    const evidence = countEvidence(row, anchor);
    return {source_id:row.getAttribute('data-file-key'), name:anchor?.getAttribute('title')?.trim() || text(anchor) || null,
      ...checked(row), is_dir:evidence ? true : null, size:evidence ? 0 : null,
      type_evidence:evidence ? 'normal_ui_child_count' : 'needs_exact_metadata', child_count_text:evidence};
  });
  const ownlist = () => {
    if (location.pathname !== '/disk/main') return null;
    const query = (location.hash || '').split('?')[1];
    let destination = query ? new URLSearchParams(query).get('path') : null;
    try { destination = destination === null ? null : cloudPath(destination); } catch { destination = null; }
    return {destination, rows:all(document, 'tr[data-id]').filter(visible).map(row => {
      const directory = all(row, 'section').some(el => visible(el) && text(el) === '文件夹');
      const nameNode = row.querySelector('.list-name-text');
      const titled = nameNode?.closest('[data-title]');
      // The UI renders ASCII spaces as NBSP. Preserve the actual raw name, not
      // a guessed whitespace normalization; never borrow metadata outside row.
      const rawName = titled && row.contains(titled) ? titled.getAttribute('data-title') : null;
      const name = rawName || nameNode?.getAttribute('title') || nameNode?.textContent || null;
      return {target_id:row.getAttribute('data-id'), name,
        is_dir:directory ? true : null, size:directory ? 0 : null,
        type_evidence:directory ? 'normal_ui_folder_section' : 'needs_exact_metadata'};
    }), verification_scope:'selected_roots_only', recursive_verified:false};
  };
  const status = () => ({version:VERSION, opener_attempted:state.openerAttempted,
    attempted_operation_ids:[...state.attemptedOps], transfers:state.transfers.map(item => ({...item,source_ids:[...item.source_ids]})),
    mkdir_attempts:[...state.mkdirAttempts.values()].map(item => ({...item})),
    authorization_boundary:false, local_journal_read:false, requires_real_caller_checkpoint:true});
  const capture = () => {
    pageGuard();
    const token = shareToken();
    const success = all(document, 'span,div,p,[role="status"],[role="alert"]')
      .some(el => visible(el) && text(el) === '保存成功' && !el.closest('dd[data-file-key],tr[data-id]'));
    return {schema:'wangzjk-pan-dom.v1', version:VERSION, observed_at:new Date().toISOString(),
      shareToken:token, share_url:token ? PAN + '/s/' + token : null, share_root_path:token ? shareRootPath() : null,
      roots:token ? shareRows() : [], chooser:chooserSnapshot(chooser()), target:ownlist(),
      success_text_visible:success, success_text:success ? '保存成功' : null,
      evidence_class:'normal_ui_dom', original_http_body_bytes_preserved:false, recursive_verified:false, state:status()};
  };
  const openChooser = () => {
    requireShareRoot(); noBlockingUI();
    const existing = chooser();
    if (existing) return {clicked:false, ...chooserSnapshot(existing)};
    if (state.openerAttempted) return {clicked:false, awaiting_chooser:true, read_only_next:true};
    const buttons = controls(document, '保存至网盘');
    if (!buttons.length) fail('VISIBLE_SAVE_TO_CHOOSER_BUTTON_REQUIRED');
    // Deliberately NOT 保存到网盘: that bottom button may save to a default path.
    state.openerAttempted = true;
    buttons[0].click();
    return {clicked:true, ...chooserSnapshot(chooser()), read_only_next:true};
  };
  const selectDestination = path => {
    requireShareRoot(); noBlockingUI(); cloudPath(path);
    if (state.activeMkdir) fail('FOLDER_EDITOR_PENDING_DO_NOT_SWITCH');
    const scope = requireChooser();
    const nodes = treeEntries(scope).filter(el => el.getAttribute('node-path') === path);
    if (nodes.length !== 1) return {found:false, clicked:false, requested:path, ...chooserSnapshot(scope)};
    if (!enabled(nodes[0])) fail('TREE_NODE_DISABLED');
    const selected = selectedPaths(scope), clicked = selected.length !== 1 || selected[0] !== path;
    if (clicked) nodes[0].click();
    return {found:true, clicked, requested:path, ...chooserSnapshot(scope)};
  };

  const mkdirBinding = args => {
    if (!args || typeof args !== 'object' || Array.isArray(args)) fail('MKDIR_ARGUMENT_OBJECT_REQUIRED');
    const {parentPath, name, checkpoint} = args;
    scopedPath(parentPath); component(name);
    if (!checkpoint || typeof checkpoint !== 'object' || Array.isArray(checkpoint)
        || !opaque(checkpoint.checkpoint_id) || checkpoint.state !== 'claimed'
        || checkpoint.parent_path !== parentPath || checkpoint.name !== name || !time(checkpoint.persisted_at))
      fail('REAL_CALLER_PERSISTED_MKDIR_CHECKPOINT_REQUIRED');
    return {checkpoint_id:checkpoint.checkpoint_id, parent_path:parentPath, name, path:parentPath + '/' + name,
      persisted_at:checkpoint.persisted_at};
  };
  const folderGuard = binding => {
    requireShareRoot(); noBlockingUI();
    const scope = requireChooser(), snapshot = chooserSnapshot(scope);
    if (snapshot.selected_paths.length !== 1 || snapshot.selected !== binding.parent_path) fail('EXACT_SELECTED_PARENT_REQUIRED');
    if (snapshot.loading || snapshot.child_paths.length === 0) fail('PARENT_CHILDREN_NOT_YET_OBSERVED_READ_ONLY_WAIT');
    const matches = treeEntries(scope).filter(el => el.getAttribute('node-path') === binding.path);
    if (matches.length > 1) fail('SAME_NAME_FOLDER_CONFLICT_NO_CREATE');
    return {scope, exists:matches.length === 1};
  };
  const createFolder = args => {
    const binding = mkdirBinding(args);
    if (!['begin','fill','confirm'].includes(args.phase)) fail('MKDIR_PHASE_REQUIRED');
    const previous = state.mkdirAttempts.get(binding.checkpoint_id);
    if (previous && (previous.parent_path !== binding.parent_path || previous.name !== binding.name
        || previous.persisted_at !== binding.persisted_at)) fail('MKDIR_CHECKPOINT_BINDING_CHANGED');
    const {scope, exists} = folderGuard(binding);
    const otherAttempt = [...state.mkdirAttempts.values()].find(item => item.path === binding.path
      && item.checkpoint_id !== binding.checkpoint_id);
    if (exists) return {status:'reuse', path:binding.path, created:false, editor_pending:!!state.activeMkdir};
    if (otherAttempt || previous?.confirm_attempted) fail('MKDIR_ALREADY_ATTEMPTED_RECONCILE_READ_ONLY');
    if (args.phase === 'begin') {
      if (state.activeMkdir) {
        if (state.activeMkdir !== binding.checkpoint_id) fail('ANOTHER_FOLDER_EDITOR_PENDING');
        return {status:'awaiting_fill', path:binding.path, clicked:false};
      }
      if (previous) fail('MKDIR_ALREADY_ATTEMPTED_RECONCILE_READ_ONLY');
      if (all(scope, 'input.shareFolderInput').some(visible)) fail('UNOWNED_FOLDER_EDITOR_NO_CREATE');
      const button = uniqueControl(scope, '新建文件夹');
      state.mkdirAttempts.set(binding.checkpoint_id, {...binding,phase:'begin_attempted',confirm_attempted:false});
      state.activeMkdir = binding.checkpoint_id;
      button.click();
      return {status:'awaiting_fill', path:binding.path, clicked:true};
    }
    if (!previous || state.activeMkdir !== binding.checkpoint_id) fail('MKDIR_BEGIN_REQUIRED');
    const inputs = all(scope, 'input.shareFolderInput').filter(visible);
    if (inputs.length !== 1) fail('EXACT_FOLDER_INPUT_NOT_READY_READ_ONLY_WAIT');
    const input = inputs[0];
    if (!enabled(input)) fail('FOLDER_INPUT_DISABLED');
    if (args.phase === 'fill') {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
      if (!setter) fail('NATIVE_FOLDER_INPUT_SETTER_REQUIRED');
      input.focus(); setter.call(input, binding.name);
      input.dispatchEvent(new Event('input', {bubbles:true}));
      input.dispatchEvent(new Event('change', {bubbles:true}));
      if (input.value !== binding.name) fail('FOLDER_INPUT_DID_NOT_ACCEPT_NAME');
      previous.phase = 'filled';
      return {status:'filled', path:binding.path, value:input.value};
    }
    if (previous.phase !== 'filled' || input.value !== binding.name) fail('EXACT_FILLED_FOLDER_NAME_REQUIRED');
    const confirms = all(scope, 'span.shareFolderConfirm').filter(el => visible(el) && enabled(el));
    if (confirms.length !== 1) fail('EXACT_FOLDER_CONFIRM_REQUIRED');
    // Mark BEFORE click: exceptions/timeouts may have occurred after a UI write.
    previous.confirm_attempted = true; previous.phase = 'submission_unknown';
    state.activeMkdir = null;
    confirms[0].click();
    return {status:'submission_unknown', path:binding.path, clicked:true, read_only_next:true};
  };

  const claimBinding = op => {
    if (!op || typeof op !== 'object' || Array.isArray(op)) fail('REAL_JOURNAL_CLAIM_RESULT_OBJECT_REQUIRED');
    if (!/^op-[a-f0-9]{64}$/.test(op.operation_id || '') || op.state !== 'submission_unknown'
        || op.ever_claimed !== true || !time(op.claimed_at) || !opaque(op.account_ref))
      fail('REAL_JOURNAL_CLAIM_RESULT_REQUIRED_NOT_AN_ID_OR_GRANT');
    scopedPath(op.destination);
    let url;
    try { url = new URL(op.share_url); } catch { fail('CANONICAL_CLAIM_SHARE_REQUIRED'); }
    const match = url.pathname.match(/^\/s\/(1[A-Za-z0-9_-]{1,128})$/);
    if (url.origin !== PAN || url.username || url.password || url.port || url.search || url.hash
        || !match || op.share_url !== PAN + url.pathname) fail('CANONICAL_CLAIM_SHARE_REQUIRED');
    if (!Array.isArray(op.roots) || !op.roots.length || op.roots.length > 1000) fail('CLAIM_EXACT_ROOTS_REQUIRED');
    const ids = [], names = [];
    for (const root of op.roots) {
      if (!root || !opaque(root.source_id) || typeof root.is_dir !== 'boolean'
          || !Number.isSafeInteger(root.size) || root.size < 0) fail('CLAIM_ROOT_METADATA_REQUIRED');
      component(root.name); ids.push(root.source_id); names.push(root.name);
    }
    if (new Set(ids).size !== ids.length || new Set(names).size !== names.length) fail('DUPLICATE_CLAIM_ROOTS');
    return {operation_id:op.operation_id, shareToken:match[1], source_ids:ids.sort(),
      destination:op.destination, account_ref:op.account_ref};
  };
  const commitTransfer = args => {
    const op = args && typeof args === 'object' && !Array.isArray(args) ? args.op : null;
    const binding = claimBinding(op);
    requireShareRoot(); noBlockingUI();
    if (state.attemptedOps.has(binding.operation_id) || state.attemptedShares.has(binding.shareToken))
      fail('TRANSFER_ALREADY_ATTEMPTED_CAPTURE_READBACK_ONLY');
    if (state.activeMkdir) fail('FOLDER_EDITOR_PENDING_NO_TRANSFER');
    if (shareToken() !== binding.shareToken) fail('CLAIM_SHARE_TOKEN_MISMATCH');
    const rows = shareRows();
    if (!rows.length || rows.some(row => !opaque(row.source_id) || row.checked === null)
        || new Set(rows.map(row => row.source_id)).size !== rows.length) fail('UNAMBIGUOUS_SHARE_SELECTION_REQUIRED');
    const ids = rows.filter(row => row.checked).map(row => row.source_id).sort();
    if (JSON.stringify(ids) !== JSON.stringify(binding.source_ids)) fail('EXACT_CHECKED_SOURCE_IDS_MISMATCH');
    for (const root of op.roots) {
      const observed = rows.find(row => row.source_id === root.source_id);
      if (observed.name !== root.name || (observed.is_dir !== null && observed.is_dir !== root.is_dir)
          || (observed.size !== null && observed.size !== root.size)) fail('CLAIM_ROOT_NAME_OR_TYPE_CHANGED');
    }
    const scope = requireChooser(), snapshot = chooserSnapshot(scope);
    if (snapshot.selected_paths.length !== 1 || snapshot.selected !== binding.destination) fail('EXACT_SELECTED_DESTINATION_MISMATCH');
    scopedPath(snapshot.selected);
    if (all(scope, 'input.shareFolderInput').some(visible)) fail('FOLDER_EDITOR_PENDING_NO_TRANSFER');
    if (all(scope, '.treeview-loading,.treeview-node-loading,[aria-busy="true"]').some(visible)) fail('DESTINATION_STILL_LOADING');
    if (snapshot.loading || !window.wzTargetOccupancy?.check(op.target_inventory,binding.destination,op.roots)?.allow) fail('TARGET_OCCUPANCY_PROOF_REQUIRED');
    const key=window.wzTargetOccupancy.key;
    if (op.roots.some(root=>snapshot.child_paths.some(path=>key(path)===key(binding.destination+'/'+root.name)))) fail('SAME_NAME_TARGET_ALREADY_VISIBLE');
    const confirm = uniqueControl(scope, '确定');
    state.attemptedOps.add(binding.operation_id); state.attemptedShares.add(binding.shareToken);
    state.transfers.push({...binding,phase:'submission_unknown',attempted_at:new Date().toISOString()});
    confirm.click();
    return {operation_id:binding.operation_id, clicked:true, phase:'submission_unknown', read_only_next:true,
      evidence_class:'normal_ui_dom', original_http_body_bytes_preserved:false};
  };
  Object.defineProperty(window, 'wzPanUI', {value:Object.freeze({version:VERSION, root:ROOT, capture, status,
    openChooser, selectDestination, createFolder, commitTransfer}), writable:false, configurable:false});
  return {installed:true, reused:false, version:VERSION, authorization_boundary:false,
    requires_real_caller_checkpoint:true, normal_dom_only:true};
})()
