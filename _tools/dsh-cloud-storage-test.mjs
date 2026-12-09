export const STORAGE_TEST_OPERATIONS = Object.freeze([
  'read_current_account', 'create_empty_folder', 'delete_exact_test_folder',
  'read_recycle_bin', 'restore_exact_test_folder', 'delete_exact_test_folder',
]);

export function validateStorageTest(record, auditReceipt, sessionId) {
  const current = auditReceipt?.result?.dedicated_storage_readback;
  if (record?.schema_version !== 1 || record.record_type !== 'cloud_storage_test_authorization'
      || record.actor !== 'user' || record.decision !== 'approve' || record.execution_allowed !== true
      || record.session_id !== sessionId || auditReceipt.session_id !== sessionId
      || record.target !== '/Worldanalysis'
      || !/^Worldanalysis_清理验证_\d{8}$/.test(record.folder_name || '')
      || record.require_stable_account_identity !== true || record.require_initial_name_absent !== true
      || record.zero_material_only !== true || record.delete_existing_material !== false
      || record.account_reference_policy !== 'official_username_or_uid_bound_to_current_browser'
      || JSON.stringify(record.operations) !== JSON.stringify(STORAGE_TEST_OPERATIONS)
      || typeof record.human_message_ref !== 'string' || !record.human_message_ref.trim()
      || current?.target !== record.target || current.target_verified !== true
      || current.account_logged_in !== true || current.current_official_challenge_visible !== false
      || JSON.stringify(current.browser_binding) !== JSON.stringify(record.browser_binding)) {
    throw new Error('The zero-material test lacks its current-account authorization');
  }
  return record;
}

export function validateStorageTestResume(record, previous, checkpoint, recycle, sessionId) {
  const result = previous?.result?.dedicated_storage_test;
  const objectId = record?.resume_object_id;
  if (record?.resume_stage !== 'restore_from_recycle' || !/^\d+$/.test(objectId || '')
      || previous?.session_id !== sessionId || previous.state !== 'needs_followup'
      || result?.cloud_submissions !== 2 || result.test_completed !== false
      || result.other_material_changed !== false || result.permanent_delete_attempted !== false
      || result.recycle_bin_emptied !== false || result.created_object_id !== objectId
      || result.empty_verified !== true || result.target !== record.target || result.folder_name !== record.folder_name
      || JSON.stringify(result.browser_binding) !== JSON.stringify(record.browser_binding)
      || JSON.stringify(result.checkpoint_ref) !== JSON.stringify(record.resume_checkpoint_ref)
      || JSON.stringify(result.first_recycle_readback_ref) !== JSON.stringify(record.resume_recycle_ref)
      || checkpoint?.session_id !== sessionId || checkpoint.task_id !== previous.task_id
      || checkpoint.created_object_id !== objectId || checkpoint.empty_verified !== true
      || checkpoint.target !== record.target || checkpoint.folder_name !== record.folder_name
      || checkpoint.account_reference?.sha256 !== result.account_reference?.sha256
      || result.account_reference?.sha256 !== record.resume_account_sha256
      || result.final_parent_state?.frozen_id_present !== false
      || result.final_recycle_bin_state?.same_frozen_id_visible !== true
      || result.final_recycle_bin_state?.restoration_attempted !== false
      || result.final_recycle_bin_state?.second_move_attempted !== false
      || recycle?.task_id !== previous.task_id
      || recycle.object?.id !== objectId || recycle.object?.name !== record.folder_name
      || recycle.object?.frozen_original_parent !== record.target
      || recycle.parent_readback?.identifier_present !== false
      || recycle.recycle_bin_readback?.row_count_for_frozen_id !== 1
      || recycle.recycle_bin_readback?.exact_frozen_id_visible_in_row_metadata !== true) {
    throw new Error('The recovery is not bound to the original empty object and its verified first deletion');
  }
  return record;
}

export function storageTestPrompt(reference, taskId, sessionId, resume = false) {
  if (resume) return [
    `Worldanalysis 专用 DSH 原空目录恢复续作 ${taskId}。先读 ${reference.path} 并核 SHA-256 ${reference.sha256}，逐一核原回执、创建检查点与首次回收站读回的固定引用。用户原授权仍有效，只完成原对象的剩余恢复和再次移入回收站。`,
    '这是断点续作，禁止创建新对象、重命名、再次提交首次删除或改写旧证据。原检查点已经证明对象 ID、原父路径 /Worldanalysis、精确名称、空目录和官方账号；首次删除后父层无该 ID，回收站同 ID 和同名已读回。回收站不显示原路径不构成要求另建对象的理由，原路径以冻结的创建及删除链为准。',
    '在原专用浏览器正常官网菜单实读当前明确“用户名”摘要，必须等于 resume_account_sha256，浏览器绑定必须相同。再只读核对 /Worldanalysis 无该精确 ID，回收站只有一个匹配 resume_object_id 和授权名的对象。ID、账号、名称或当前状态不一致即停止；不靠标题或昵称替代身份，不使用隐藏应用状态、私有接口或验证码服务。',
    '仅通过官方“还原/恢复”控件恢复这个精确对象。读回 /Worldanalysis 中同一个 ID、名称和空目录事实；若恢复到了其它目录或结果未知，先核对原尝试，不再提交。不进入任何课程，不改其它资料。恢复读回合格后仅把同一空对象再次移入回收站，再实读父层精确 ID 不在、回收站同 ID 存在。不得永久删除或清空回收站，原运输队列及暂停状态不改。',
    `新阶段证据首次写入 _exchange/dsh/storage-tests/${taskId}/，最终首次写 _exchange/dsh/receipts/${taskId}.json；保留原检查点不改。回执为 schema_version=1、record_type=dsh_receipt、producer=dsh、plan_version=V4、session_id=${sessionId}、实际 cwd、task_sha256、authorization_ref=本次任务引用、execution_allowed=true。实际完成 ready_for_review，否则 needs_followup。`,
    'result.dedicated_storage_test 保存原对象、账号引用、浏览器、原检查点和前次回执引用、各次真实操作与官方读回、最终父层及回收站状态、cloud_submissions（仅本次）、total_cloud_submissions（合计）、test_completed、other_material_changed=false、permanent_delete_attempted=false、recycle_bin_emptied=false、具体阻塞。不要在普通输出写账号原值或私有链接。',
  ];
  return [
    `Worldanalysis 专用 DSH 当前账号零资料清理能力验证 ${taskId}`,
    `先读取任务引用的 ${reference.path} 并核 SHA-256 ${reference.sha256}。用户已经明确授权其中当前账号、/Worldanalysis 和具名空文件夹的范围；无需再问同一许可。旧账号权限和课程清理资格不适用。`,
    '只在原专用浏览器和原官网登录账号操作，先从正常可见账号菜单或官方个人资料只读页取得明确官方账号标识。官网明确标注的唯一“用户名”可与本次浏览器绑定组成此次操作的账号引用，必须区别昵称，逐步前后实读一致；记录 account_reference={kind:official_username,sha256:用户名摘要,browser_binding,observed_at,source}，不可变 UID 未显示时 account_id_sha256 留空，不把用户名宣称为不可变 UID。无法取得明确的官方账号标识就停在此阶段。不得通过隐藏应用状态、拼接私有接口或昵称推断身份；不得换号、处理登录或安全验证。该操作账号引用只用于本次专门空目录测试，不向任何课程或旧账号继承清理权。',
    '回到已实核的 /Worldanalysis 直属母层，读完正常列表确认授权精确名称不存在。名称冲突即停止，不碰同名现有对象。创建授权名的一个空文件夹，不上传资料、不下载课程、不进入任何课程。先读回该新目录的官方稳定对象 ID、父路径、空目录事实及账号 SHA-256，首次写入此任务的 checkpoint.json 并读回指纹，完成冻结后才能删除。',
    '每次变更前核同一官方账号引用 SHA-256、精确对象 ID、授权名和父路径；官方用户名引用发生任何变化就停。只把这个刚创建且已冻结的空文件夹移入回收站；读回目标父目录中精确 ID 已不在，并在官方回收站确认同一 ID 和原路径。仅恢复这一个对象，读回恢复 ID、父路径和空目录。再将同一测试空文件夹移入回收站并读回，保持 /Worldanalysis 无测试残留。不清空回收站、不永久删除、不选中其它对象、不更改原采集、转存、下载或平台暂停状态。',
    '一次动作结果未知，先核对原对象与原尝试，不能重复创建、重命名或换对象。实际账号、对象或控件无法可靠核对时停止并保留 checkpoint。记录每次实际开始、结果和读回，区分“控件可见”与实际删除/恢复成功，不以请求发出代替结果。',
    `任务检查点为 _exchange/dsh/storage-tests/${taskId}/checkpoint.json；最终首次写入 _exchange/dsh/receipts/${taskId}.json，并实际读回指纹。回执 schema_version=1、record_type=dsh_receipt、producer=dsh、plan_version=V4、session_id=${sessionId}、实际 cwd、task_sha256、authorization_ref=任务原引用、execution_allowed=true。实际完成写 ready_for_review，阻塞写 needs_followup。`,
    'result.dedicated_storage_test 保存实际 account_reference、account_id_sha256（未见不可变 UID 就空）、授权引用、浏览器绑定、target、folder_name、created_object_id、empty_verified、按时间排列的 operations 与官方读回证据引用、最终父层和回收站状态、other_material_changed=false、测试是否真正完成及具体阻塞。账号原标识、昵称、会员链接、凭据不得进入普通对话或外部输出。',
  ];
}
