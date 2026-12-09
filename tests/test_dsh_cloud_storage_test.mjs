import test from 'node:test';
import assert from 'node:assert/strict';
import {validateStorageTest, validateStorageTestResume, STORAGE_TEST_OPERATIONS, storageTestPrompt} from '../_tools/dsh-cloud-storage-test.mjs';

function fixture() {
  const browser_binding={browserSession:'current',accountTab:'official'};
  return [{schema_version:1,record_type:'cloud_storage_test_authorization',actor:'user',decision:'approve',
    execution_allowed:true,session_id:'dedicated',target:'/Worldanalysis',folder_name:'Worldanalysis_清理验证_20261209',
    require_stable_account_identity:true,require_initial_name_absent:true,zero_material_only:true,
    delete_existing_material:false,operations:[...STORAGE_TEST_OPERATIONS],human_message_ref:'current user approval',browser_binding,
    account_reference_policy:'official_username_or_uid_bound_to_current_browser'},
  {session_id:'dedicated',result:{dedicated_storage_readback:{target:'/Worldanalysis',target_verified:true,
    account_logged_in:true,current_official_challenge_visible:false,browser_binding}}}];
}
test('test authorization is confined to the current account and an absent zero-material object',()=>{
  const [scope,audit]=fixture();
  assert.equal(validateStorageTest(scope,audit,'dedicated'),scope);
  for(const change of [{target:'/other'},{folder_name:'existing-course'},{delete_existing_material:true},
    {require_stable_account_identity:false},{zero_material_only:false},{operations:['delete_anything']}]) {
    assert.throws(()=>validateStorageTest({...scope,...change},audit,'dedicated'));
  }
  assert.throws(()=>validateStorageTest(scope,audit,'old-session'));
  assert.throws(()=>validateStorageTest(scope,{...audit,session_id:'old'},'dedicated'));
});
test('the test cannot substitute a name or a submission for exact observed identity and readback',()=>{
  const prompt=storageTestPrompt({path:'auth',sha256:'digest'},'task','dedicated').join('\n');
  assert.match(prompt,/无法取得明确的官方账号标识就停/);
  assert.match(prompt,/不把用户名宣称为不可变 UID/);
  assert.match(prompt,/首次写入此任务的 checkpoint/);
  assert.match(prompt,/不清空回收站/);
  assert.match(prompt,/不能重复创建/);
});

test('recovery cannot substitute a new object or repeat a completed mutation',()=>{
  const [record]=fixture(), checkpointRef={path:'checkpoint',sha256:'p'}, recycleRef={path:'recycle',sha256:'r'};
  Object.assign(record,{resume_stage:'restore_from_recycle',resume_object_id:'123',resume_account_sha256:'account',
    resume_checkpoint_ref:checkpointRef,resume_recycle_ref:recycleRef});
  const result={cloud_submissions:2,test_completed:false,other_material_changed:false,permanent_delete_attempted:false,
    recycle_bin_emptied:false,created_object_id:'123',empty_verified:true,target:record.target,folder_name:record.folder_name,
    browser_binding:record.browser_binding,checkpoint_ref:checkpointRef,first_recycle_readback_ref:recycleRef,
    account_reference:{sha256:'account'},final_parent_state:{frozen_id_present:false},
    final_recycle_bin_state:{same_frozen_id_visible:true,restoration_attempted:false,second_move_attempted:false}};
  const previous={session_id:'dedicated',state:'needs_followup',task_id:'original',result:{dedicated_storage_test:result}};
  const checkpoint={session_id:'dedicated',task_id:'original',created_object_id:'123',empty_verified:true,
    target:record.target,folder_name:record.folder_name,account_reference:{sha256:'account'}};
  const recycle={task_id:'original',object:{id:'123',name:record.folder_name,frozen_original_parent:record.target},
    parent_readback:{identifier_present:false},recycle_bin_readback:{row_count_for_frozen_id:1,exact_frozen_id_visible_in_row_metadata:true}};
  assert.equal(validateStorageTestResume(record,previous,checkpoint,recycle,'dedicated'),record);
  for(const change of [{resume_object_id:'124'},{resume_account_sha256:'other'},{target:'/elsewhere'}])
    assert.throws(()=>validateStorageTestResume({...record,...change},previous,checkpoint,recycle,'dedicated'));
  assert.throws(()=>validateStorageTestResume(record,previous,checkpoint,{...recycle,object:{...recycle.object,id:'124'}},'dedicated'));
  assert.throws(()=>validateStorageTestResume(record,{...previous,result:{dedicated_storage_test:{...result,cloud_submissions:3}}},checkpoint,recycle,'dedicated'));
  const prompt=storageTestPrompt({path:'auth',sha256:'hash'},'resume','dedicated',true).join('\n');
  assert.match(prompt,/禁止创建新对象/);
  assert.match(prompt,/不构成要求另建对象的理由/);
});
