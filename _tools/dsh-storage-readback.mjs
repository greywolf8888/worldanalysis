// Read-only storage audit contract. It never authorizes a cloud mutation.
export const STORAGE_OPERATIONS = Object.freeze([
  'read_current_account', 'read_capacity', 'list_direct_children', 'inspect_cleanup_controls',
]);

export function validateStorageAudit(record, destination, sessionId) {
  const observed = destination?.result?.dedicated_cloud_destination_readback;
  if (record?.schema_version !== 1 || record.record_type !== 'cloud_storage_audit_request'
      || record.target !== '/Worldanalysis' || record.execution_allowed !== false
      || JSON.stringify(record.allowed_operations) !== JSON.stringify(STORAGE_OPERATIONS)
      || !Array.isArray(record.cleanup_candidates) || record.cleanup_candidates.length !== 0
      || record.authorized_test_object_ref !== null
      || typeof record.human_message_ref !== 'string' || !record.human_message_ref.trim()
      || destination?.session_id !== sessionId || destination.execution_allowed !== false
      || destination.state !== 'ready_for_review' || observed?.target !== record.target
      || observed.target_readback_verified !== true || observed.account_logged_in !== true
      || observed.current_official_challenge_visible !== false || observed.cloud_submissions !== 0) {
    throw new Error('Current-account read-only storage scope is not established');
  }
  return record;
}

export function storageReadbackPrompt(reference, taskId, sessionId) {
  return [
    `本次为用户要求的当前账号存储检测。先读取 ${reference.path}，核对 SHA-256 ${reference.sha256}，再核其当前目标回证引用。只在原专用 DSH 正常官方界面执行。`,
    '沿已实核的 /Worldanalysis 官方列表只读核实当前账号，优先取得官方可见稳定身份的 SHA-256（不公开原标识、昵称或凭据）。旧账号的对象、空间、清理资格和删除授权不可继承。无法取得稳定身份时，记录具体限制，不用昵称冒充。',
    '读取当前官网总容量、已用和可用空间及实际显示单位；未显示的值保持空，未知不是零。容量记录绑定本次账号、浏览器和实际时间，不沿用历史数值。',
    '仅列 /Worldanalysis 的直属母项，按正常列表分页至终页，记录母项标识、项目名、类型、页码和列表终止依据；只在受保护的本机回执保存细项。普通对话只报数量、空间和状态。不打开云端子层，不悬停、读详情或递归，不取得新的课程。',
    '检测当前官方正常界面是否提供母项删除及回收站入口。可观察控件及其可用状态，不点击删除、创建、恢复、转存、下载、确认或清空回收站。本任务没有清理候选和当前账号的专门测试对象授权，不能把任何现有资料当成测试对象。',
    '区分账号/目录/容量检测、控件可见、真实删除和结果读回；控件可见不能写成删除能力实测通过。若没有合格且获授权的对象，写明需要冻结当前账号的专用零资料测试对象，保持零云端写入。',
    `首次写回 _exchange/dsh/receipts/${taskId}.json 并核其实际指纹。使用常规 dsh_receipt，schema_version=1、plan_version=V4、producer=dsh、session_id=${sessionId}、实际 cwd、任务 SHA-256、execution_allowed=false、authorization_ref=null。`,
    'result.dedicated_storage_readback 保存 audit_ref、observed_at、evidence_class=normal_dsh_browser_readback、browser_binding、account_id_sha256、account_evidence、target、target_verified、capacity（原显示值与单位及可核字节）、direct_children、listing_complete、cleanup_controls、eligible_candidate_count、authorized_test_object、cloud_submissions=0、cloud_subdirectories_entered_or_listed=false。遇登录、账号不符或安全验证保留现场并写 needs_followup，不改变旧任务或暂停。',
  ];
}
