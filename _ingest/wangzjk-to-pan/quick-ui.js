/* Normal DOM preparation/read-only projection. NEVER clicks final save.
 * Caller must persist actual Journal.claim, then use trusted dsh_browser_do tap.
 * Compact chunks are business data, not authorization or a fake grant.
 */
(() => {
  const VERSION='20261201.occupancy.5';
  const settings=typeof worldanalysisQuickUiSettings==='object' ? worldanalysisQuickUiSettings : {};
  const ROOT=settings.targetRoot;
  if(typeof ROOT!=='string'||(ROOT!=='/Worldanalysis'&&!ROOT.startsWith('/apps/')))throw Error('PINNED_CLOUD_TARGET_REQUIRED');
  if(location.hostname!=='pan.baidu.com')throw Error('PAN_PAGE_REQUIRED');
  if(window.wzQuickPage){if(window.wzQuickPage.version!==VERSION||window.wzQuickPage.targetRoot!==ROOT)throw Error('FRESH_DOCUMENT_REQUIRED');return {reused:true}}
  let data='';
  const until=(fn,ms=12000)=>new Promise((resolve,reject)=>{let observer,timer;const test=()=>{try{const value=fn();if(value){observer?.disconnect();clearTimeout(timer);resolve(value);return true}}catch(e){observer?.disconnect();clearTimeout(timer);reject(e);return true}return false};if(test())return;observer=new MutationObserver(test);observer.observe(document.body,{childList:true,subtree:true,attributes:true,characterData:true});timer=setTimeout(()=>{observer.disconnect();reject(Error('UI_NOT_READY_NO_SUBMIT'))},ms)});
  const pack=value=>{data=JSON.stringify(value);if(data.length>560)throw Error('EXACT_INVENTORY_TOO_LARGE_FOR_QUICK_PATH');return data.length};
  const privateTarget=path=>path==='/Worldanalysis'||(typeof path==='string'&&path.startsWith('/apps/')&&path.length<=768&&!/[%\\:\p{Cc}\p{Cf}\p{Cs}]/u.test(path)&&
    path.slice(6).split('/').every(part=>part&&part.length<=256&&part===part.trim()&&part!=='.'&&part!=='..'&&!part.endsWith('.')));
  const account=(selection=null)=>{
    if(selection===null)return typeof settings.legacyAccountLabel==='string'&&settings.legacyAccountLabel.length>0&&document.body.textContent.includes(settings.legacyAccountLabel);
    const proof=selection?.liveProof,reference=(a,b)=>a?.path===b?.path&&a?.sha256===b?.sha256&&/^[a-f0-9]{64}$/.test(a?.sha256??'');
    const chosen=/^_exchange\/control\/decisions\/(transfer-[a-f0-9]{40})-current-account\.json$/.exec(selection?.selectionRef?.path??'');
    const readback=/^_exchange\/dsh\/receipts\/(transfer-[a-f0-9]{40})-scope(?:-[a-f0-9]{24})?\.json$/.exec(selection?.receiptRef?.path??'');
    const age=Date.now()-Date.parse(proof?.verifiedAt);
    if(location.origin!=='https://pan.baidu.com'||!/^\/s\/1[A-Za-z0-9_-]+\/?$/.test(location.pathname)||
      !chosen||!readback||chosen[1]!==readback[1]||
      !privateTarget(selection?.target)||selection.target!==ROOT||proof?.target!==selection.target||proof.loggedIn!==true||proof.browserSession!==selection.browserSession||
      proof.accountTab!==selection.accountTab||!/^\d+(?:\.\d+)?$/.test(proof.documentId??'')||
      !Number.isFinite(age)||age<0||age>30000||!reference(selection.selectionRef,proof.selectionRef)||
      !reference(selection.receiptRef,proof.receiptRef))return false;
    const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.closest('[hidden],[aria-hidden=true]');
    return !/安全验证|人机验证|访问受限|Access Denied/.test(document.title)&&
      ![...document.querySelectorAll('iframe[src*="captcha"],#vcode-spin,[class*="verify-dialog"],[class*="vcode-dialog"],[role=alert],[role=dialog]')]
        .some(e=>visible(e)&&(e.tagName==='IFRAME'||/安全验证|人机验证|请完成验证|请先登录|登录已过期|扫码登录/.test((e.innerText||'').slice(0,160))));
  };
  const prepare=async(id,dest,checkpoint,redactSource=false,folderOnlyPin=null,currentAccount=null)=>{
    const parent=currentAccount===null?ROOT:currentAccount.target;
    const directRoot=privateTarget(parent)&&dest===parent&&typeof folderOnlyPin==='object'&&folderOnlyPin!==null;
    const category=folderOnlyPin===null&&currentAccount===null&&typeof dest==='string'&&dest.startsWith(ROOT+'/')&&!dest.slice(ROOT.length+1).includes('/');
    if(!/^[0-9]{1,12}$/.test(String(id))||(!directRoot&&!category))throw Error('CATALOG_ARTICLE_AND_CLASSIFICATION_REQUIRED');
    const capture=()=>{
      if(folderOnlyPin&&window.wzBoundShareDocument?.isRoot?.(folderOnlyPin)!==true)throw Error('PROJECT_FOLDER_PARENT_REQUIRED');
      return window.wzPanUI.capture();
    };
    const src=await until(()=>{const c=capture();return c.roots.length&&c.roots.every(x=>x.checked===true&&x.is_dir===true)?c:false});
    if(src.share_root_path!=='/')throw Error('WHOLE_SHARE_ROOT_REQUIRED');
    if(directRoot&&src.roots.length!==1)throw Error('EXACT_PROJECT_FOLDER_ROOT_REQUIRED');
    if(src.success_text_visible)throw Error('SUCCESS_TEXT_PREEXISTS_NO_SUBMIT');
    if(!account(currentAccount))throw Error('ACCOUNT_MISMATCH_NO_UI_ACTION');
    const count=[...document.querySelectorAll('.share-header-sub-item')].map(x=>x.textContent.trim()).filter(x=>/^共[0-9,]+个文件$/.test(x));
    if(count.length!==1)throw Error('DECLARED_ROOT_COUNT_REQUIRED');
    if(Number(count[0].replace(/[^0-9]/g,''))!==src.roots.length||src.roots.some(x=>x.size!==0))throw Error('EXACT_COMPLETE_ROOTS_REQUIRED_BEFORE_UI');
    window.wzPanUI.openChooser();
    const ancestors=parent.split('/').slice(1).map((_,index,parts)=>'/'+parts.slice(0,index+1).join('/'));
    for(const path of ancestors){await until(()=>document.querySelector('.treeview-txt[node-path='+JSON.stringify(path)+']'));window.wzPanUI.selectDestination(path);await until(()=>document.querySelector('.treeview-node-on .treeview-txt')?.getAttribute('node-path')===path)}
    if(directRoot){
      await until(()=>{const c=capture().chooser;return c.visible&&c.selected===dest&&!c.loading;});
    }else{
      await until(()=>capture().chooser.child_paths.length>0);
      if(!document.querySelector('.treeview-txt[node-path='+JSON.stringify(dest)+']')){
        if(!checkpoint||checkpoint.state!=='claimed'||checkpoint.parent_path!==ROOT||ROOT+'/'+checkpoint.name!==dest)throw Error('PERSISTED_MKDIR_CHECKPOINT_REQUIRED');
        const args={parentPath:ROOT,name:checkpoint.name,checkpoint};
        const b=window.wzPanUI.createFolder({...args,phase:'begin'});
        if(b.status!=='reuse'){await until(()=>document.querySelector('.shareFolderInput'));window.wzPanUI.createFolder({...args,phase:'fill'});if(document.querySelector('.shareFolderInput').value!==checkpoint.name)throw Error('EXACT_FOLDER_VALUE_REQUIRED');window.wzPanUI.createFolder({...args,phase:'confirm'})}
        await until(()=>document.querySelector('.treeview-txt[node-path='+JSON.stringify(dest)+']'));
      }
      window.wzPanUI.selectDestination(dest);await until(()=>document.querySelector('.treeview-node-on .treeview-txt')?.getAttribute('node-path')===dest);
    }
    const final=capture();
    if(directRoot&&(!final.chooser.visible||final.chooser.selected!==dest||final.chooser.loading||!account(currentAccount)))throw Error('EXACT_SELECTED_PARENT_REQUIRED');
    if(document.querySelectorAll('.wp-modal__panel.share-save-dialog button.wp-base-button--primary').length!==1)throw Error('UNIQUE_FINAL_BUTTON_REQUIRED');
    const collisions=src.roots.map((x,i)=>final.chooser.child_paths.some(path=>window.wzTargetOccupancy.key(path)===window.wzTargetOccupancy.key(dest+'/'+x.name))?i:-1).filter(i=>i>=0);
    return pack([String(id),redactSource?null:src.share_url,src.roots.map(x=>[x.source_id,x.name,x.is_dir,x.size,x.checked]),src.observed_at,Number(count[0].replace(/[^0-9]/g,'')),account(currentAccount),final.chooser.selected,collisions]);
  };
  const target=async(names)=>{
    if(!Array.isArray(names)||!names.length||names.some(x=>typeof x!=='string'))throw Error('EXACT_PENDING_NAMES_REQUIRED');
    const c=await until(()=>{const c=window.wzPanUI.capture();return account()&&c.target&&names.every(n=>c.target.rows.some(x=>x.name===n&&x.is_dir===true))?c:false});
    const rows=c.target.rows.filter(x=>names.includes(x.name));
    return pack([c.target.destination,rows.map(x=>[x.target_id,x.name,x.is_dir,x.size]),account(),c.observed_at]);
  };
  Object.defineProperty(window,'wzQuickPage',{value:Object.freeze({version:VERSION,targetRoot:ROOT,supportsRedactedSource:true,supportsProjectFolderParent:true,supportsConfiguredProjectFolderParent:true,account,prepare,target,size:()=>data.length,part:i=>{if(!Number.isInteger(i)||i<0||i>7)throw Error('BOUNDED_CHUNK_REQUIRED');return data.slice(i*70,(i+1)*70)||'*'}}),configurable:false});
  return {installed:true,version:VERSION,final_submit:false,credential_reads:false};
})()
