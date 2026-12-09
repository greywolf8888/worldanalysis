import test from 'node:test';
import assert from 'node:assert/strict';
import { validateStorageAudit, STORAGE_OPERATIONS, storageReadbackPrompt } from '../_tools/dsh-storage-readback.mjs';

const scope = () => ({schema_version:1,record_type:'cloud_storage_audit_request',target:'/Worldanalysis',
  execution_allowed:false,allowed_operations:[...STORAGE_OPERATIONS],cleanup_candidates:[],
  authorized_test_object_ref:null,human_message_ref:'explicit current user request'});
const receipt = () => ({session_id:'current',execution_allowed:false,state:'ready_for_review',
  result:{dedicated_cloud_destination_readback:{target:'/Worldanalysis',target_readback_verified:true,
    account_logged_in:true,current_official_challenge_visible:false,cloud_submissions:0}}});

test('storage detection accepts only its current dedicated account context and grants no mutation',()=>{
  assert.equal(validateStorageAudit(scope(),receipt(),'current').execution_allowed,false);
  assert.throws(()=>validateStorageAudit(scope(),receipt(),'old-account-session'));
  const s=scope();s.allowed_operations.push('delete');assert.throws(()=>validateStorageAudit(s,receipt(),'current'));
  const old=receipt();old.result.dedicated_cloud_destination_readback.target='/old';
  assert.throws(()=>validateStorageAudit(scope(),old,'current'));
  const candidates=scope();candidates.cleanup_candidates.push({id:'unrelated'});
  assert.throws(()=>validateStorageAudit(candidates,receipt(),'current'));
});
test('normal interface inspection is explicitly separated from actual deletion',()=>{
  const text=storageReadbackPrompt({path:'scope',sha256:'digest'},'task','current').join('\n');
  assert.match(text,/控件可见不能写成删除能力实测通过/);
  assert.match(text,/零云端写入/);
  assert.match(text,/不打开云端子层/);
});
