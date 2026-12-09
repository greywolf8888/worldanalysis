/** Read the account the operator selected for this live registered session. */
const decision=/^_exchange\/control\/decisions\/(transfer-[a-f0-9]{40})-current-account\.json$/;
const receipt=/^_exchange\/dsh\/receipts\/(transfer-[a-f0-9]{40})-scope(?:-[a-f0-9]{24})?\.json$/;
const hash=/^[a-f0-9]{64}$/;
const uuid='[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}';
const browserId=new RegExp('^browser:'+uuid+'$');
const tabId=new RegExp('^tab:'+uuid+'$');

export function isPrivateTarget(path) {
  return path==='/Worldanalysis'||(typeof path==='string'&&path.startsWith('/apps/')&&path.length<=768&&!/[%\\:\p{Cc}\p{Cf}]/u.test(path)&&
    path.slice(6).split('/').every(part=>part&&part.length<=256&&part===part.trim()&&part!=='.'&&part!=='..'&&!part.endsWith('.')));
}

export function currentAccountMatches(selection,{browserSession,accountTab,target}={}) {
  if(!selection||typeof selection!=='object')return false;
  const source=decision.exec(selection.selectionRef?.path??''),scope=receipt.exec(selection.receiptRef?.path??'');
  return !!source&&!!scope&&source[1]===scope[1]&&hash.test(selection.selectionRef?.sha256??'')&&hash.test(selection.receiptRef?.sha256??'')&&
    browserId.test(selection.browserSession??'')&&tabId.test(selection.accountTab??'')&&
    selection.browserSession===browserSession&&selection.accountTab===accountTab&&isPrivateTarget(selection.target)&&
    (target===undefined||target===selection.target)&&
    (selection.accountDisplaySha256===undefined||hash.test(selection.accountDisplaySha256));
}

export function isOfficialAccountTab(tab) {
  if(!tab||typeof tab.url!=='string')return false;
  try{const u=new URL(tab.url);return u.origin==='https://pan.baidu.com'&&u.pathname==='/disk/main'&&!u.username&&!u.password;}catch{return false;}
}

export function tabUrlUnavailable(tab) {
  return tab?.url === undefined || tab.url === null || tab.url === '';
}

export async function isOfficialActiveAccountTab(tools, tab) {
  if (tab?.active !== true) return false;
  if (!tabUrlUnavailable(tab)) return isOfficialAccountTab(tab);
  const result = await tools.dsh_browser_execute({
    script: 'window.top === window && location.origin === "https://pan.baidu.com" && location.pathname === "/disk/main"',
  });
  return result?.ok === true && (result.value === true || result.value === 'true');
}

export function currentAccountDOM() {
  const visible=e=>!!(e&&e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.closest('[hidden],[aria-hidden=true]'));
  const find=selector=>[...document.querySelectorAll(selector)].filter(visible);
  const personal=location.origin==='https://pan.baidu.com'&&location.pathname==='/disk/main';
  const blocked=/安全验证|人机验证|访问受限|Access Denied/.test(document.title)||
    find('iframe[src*="captcha"],#vcode-spin,[class*="verify-dialog"],[class*="vcode-dialog"],[role=alert],[role=dialog]')
      .some(e=>e.tagName==='IFRAME'||/安全验证|人机验证|请完成验证|请先登录|登录已过期|扫码登录/.test((e.innerText||'').slice(0,160)));
  const onePersonalSearch=find('input[placeholder="搜索我的文件"]').length===1;
  const documentId=String(performance.timeOrigin);
  return {loggedIn:personal&&!blocked&&onePersonalSearch,documentId};
}

export function currentShareHasLiveAccount(selection) {
  const proof=selection?.liveProof;
  const sameRef=(a,b)=>a?.path===b?.path&&a?.sha256===b?.sha256&&/^[a-f0-9]{64}$/.test(a?.sha256??'');
  const age=Date.now()-Date.parse(proof?.verifiedAt);
  if(location.origin!=='https://pan.baidu.com'||!/^\/s\/1[A-Za-z0-9_-]+\/?$/.test(location.pathname)||
    proof?.loggedIn!==true||proof.browserSession!==selection.browserSession||proof.accountTab!==selection.accountTab||
    proof.target!==selection.target||!/^\d+(?:\.\d+)?$/.test(proof.documentId??'')||
    !Number.isFinite(age)||age<0||age>30000||!sameRef(selection.selectionRef,proof.selectionRef)||!sameRef(selection.receiptRef,proof.receiptRef))
    return false;
  const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.closest('[hidden],[aria-hidden=true]');
  return !/安全验证|人机验证|访问受限|Access Denied/.test(document.title)&&
    ![...document.querySelectorAll('iframe[src*="captcha"],#vcode-spin,[class*="verify-dialog"],[class*="vcode-dialog"],[role=alert],[role=dialog]')]
      .some(e=>visible(e)&&(e.tagName==='IFRAME'||/安全验证|人机验证|请完成验证|请先登录|登录已过期|扫码登录/.test((e.innerText||'').slice(0,160))));
}

export async function proveCurrentAccountTab(tools,selection,{now=Date.now,expected=null}={}) {
  if(!currentAccountMatches(selection,selection))throw Error('CURRENT_ACCOUNT_AUTHORIZATION_REQUIRED');
  const requireTab=async()=>{
    const state=await tools.dsh_browser_session({});
    const tabs=Array.isArray(state?.tabs)?state.tabs.filter(tab=>tab.active):[];
    if(state?.session!==selection.browserSession||tabs.length!==1||tabs[0].id!==selection.accountTab||!await isOfficialActiveAccountTab(tools,tabs[0]))
      throw Error('BOUND_CURRENT_ACCOUNT_TAB_REQUIRED');
  };
  await requireTab();
  if((await tools.dsh_browser_challenge({})).blocked)throw Error('TARGET_ACCOUNT_VERIFICATION_REQUIRED');
  const script=`(async()=>{
    const read=(${currentAccountDOM.toString()})();
    let displaySha=null;
    const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.closest('[hidden],[aria-hidden=true]');
    const user=[...document.querySelectorAll('.wp-s-header-user__body-username')].filter(visible);
    const display=user.length===1?(user[0].textContent||'').trim().normalize('NFC'):'';
    if(display&&display.length<=256&&typeof crypto?.subtle?.digest==='function'){
      const value=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(display));
      displaySha=[...new Uint8Array(value)].map(n=>n.toString(16).padStart(2,'0')).join('');
    }
    return JSON.stringify({...read,displaySha});
  })()`;
  const response=await tools.dsh_browser_execute({script});
  await requireTab();
  const read=response?.ok&&response.value?JSON.parse(response.value):null;
  if(read?.loggedIn!==true||!/^\d+(?:\.\d+)?$/.test(read.documentId??'')||
     (expected&&read.documentId!==expected.documentId)||
     (expected?.displaySha&&read.displaySha&&expected.displaySha!==read.displaySha)||
     (selection.accountDisplaySha256&&read.displaySha!==selection.accountDisplaySha256))throw Error('CURRENT_OFFICIAL_ACCOUNT_NOT_PROVEN');
  return {browserSession:selection.browserSession,accountTab:selection.accountTab,selectionRef:selection.selectionRef,
    receiptRef:selection.receiptRef,target:selection.target,documentId:read.documentId,displaySha:read.displaySha,
    verifiedAt:new Date(now()).toISOString(),loggedIn:true};
}
