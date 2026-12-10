/** Instructions for an already validated, exact dedicated cloud-cleanup task. */
export function cloudCleanupPrompt(task, taskId, sessionId) {
  const execute = task.kind === 'dedicated_cloud_cleanup_recycle';
  return [
    `Worldanalysis 专用DSH ${execute ? '确切课程母项回收' : '课程母项只读资格核对'} ${taskId}。`,
    `先读取 ${task.relative} 并核SHA-256 ${task.sha256}、同一session_id=${sessionId}，不得改任务或旧回执。`,
    '复用当前已授权官网正常会话，只核当前官方账号和批准父层的确切母项。严格按candidate_identity核账号命名空间、母项ID、来源版本、项目和本地保全版本；同名、同浏览器、单独母项ID、文件计数或旧空对象测试均不能证明全部内容已保全。',
    '禁止进入、列读或递归云端子层，不下载、不取得新课程、不执行课程软件。若母项的当前全部内容无法与已保全版本可靠对应，或不能证明没有新增未保全内容，写needs_followup及具体依据，停止该对象。不得仅按标题、大小、修改时间或自行判断填通过。',
    execute
      ? '这是独立云授权对应的一次回收。先再次核当前官方账号、确切母项、无安全验证、同版完整范围及具体授权仍适用；任何变化先停。只有全部符合才在官网普通父层选择该母项并正常移入回收站一次。禁止永久删除、清空回收站、改其他资料或再次提交未知结果操作。'
      : '本任务严格零云写入，只核账号、母项和可证完整范围。不转存、下载、改名、创建或删除。没有可靠完整范围依据就如实待核，保留已读局部结果。',
    ...(execute && task.current_review_receipt_ref ? [`此次执行前核使用当前同版范围 ${task.current_review_receipt_ref.path}、SHA-256 ${task.current_review_receipt_ref.sha256}；原任务里的旧范围引用仍按历史保留，不改旧回执时间。`] : []),
    ...(execute ? [`实际点击前调用 _tools/dsh_dedicated.py reserve-cloud-cleanup-operation ${taskId}。仅返回start_once才允许对该确切母项提交一次；reconcile_existing_only只读回原操作和平台结果，禁止再删。将返回的operation_reservation_ref原样保留。`] : []),
    execute
      ? '操作后读回原父层同ID已不在、官方回收站同一ID确实存在。超时或结果未知时仅对账原操作和平台结果，不再次删除。result.dedicated_cloud_cleanup_recycle保存candidate_identity、operation_reservation_ref、实际observed_at、evidence_class=normal_dsh_browser_readback、operation_state（确证才为recycled_verified_exact_id）、cloud_submissions真实次数、parent_same_id_present、recycle_bin_same_id_present、cloud_subdirectories_entered_or_listed=false、permanent_delete_attempted=false、recycle_bin_emptied=false、recycle_readback_ref。'
      : 'result.dedicated_cloud_cleanup_review保存candidate_identity、实际observed_at、evidence_class=normal_dsh_browser_readback、cloud_submissions=0、direct_parent_only=true、cloud_subdirectories_entered_or_listed=false、account_matches、target_verified、current_official_challenge_visible、mother_is_same_preserved_version、no_unpreserved_changes_proven、scope_evidence_ref。仅按实际所见填布尔；无法证明的完整性必须false或未知，不通过。',
    `原始范围或回收读回资料首次写入 _exchange/dsh/cloud-cleanup/${taskId}/。scope_evidence_ref对应JSON必须绑定candidate_identity、evidence_class=normal_dsh_browser_readback及真实unchanged_scope_basis；recycle_readback_ref绑定同一candidate_identity、实际父层与回收站同ID事实。保留正常官方原证，不用Agent自述或空字段替代。`,
    `检查既有 _exchange/dsh/receipts/${taskId}.json，存在就只读。首次回执沿schema_version=1、record_type=dsh_receipt、producer=dsh、plan_version=V4、task_id=${taskId}、session_id=${sessionId}、当前cwd、task_sha256=${task.sha256}、task实际authorization_ref和execution_allowed。实际全部符合才ready_for_review，否则needs_followup。`,
    '只办理这个项目和操作身份。账号、验证、工具权限或范围受阻就留断点，不换身份或执行端重试，不调整运输队列或暂停状态。',
  ];
}
