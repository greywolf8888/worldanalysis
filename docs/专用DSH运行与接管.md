# Worldanalysis 专用 DSH

操作沿[专用 DSH Skill](../.agents/skills/worldanalysis-dsh-operations/SKILL.md)和[教材归档规则](收尾实施与教材归档规则.md)。部署时单独配置会话、账号授权、接收目录与确认范围。控制台只按实际记录显示转存和下载状态。

## Windows 桌面启动

先安装官方 DeepSeek Harness 和 Python 3.11 或以上版本。双击项目根目录的 `启动 Worldanalysis DSH.cmd` 即可打开桌面程序。也可以在项目根目录运行以下命令，生成无控制台窗口的 `Worldanalysis 专用 DSH.lnk`，以后双击该快捷方式打开。

```powershell
& .\_tools\New-WorldanalysisDshShortcut.ps1
```

在 DSH 欢迎页选择「添加 API Key」→「稍后配置」，即可免登录进入本地工作区，无需填写凭据。完全退出后重新启动时，当前官方桌面版会再次显示欢迎页。调用模型时需要配置该模型，百度网盘操作仍使用原有授权。 [官方首次启动说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/apps/desktop/README.md#startup-onboarding)

桌面启动器使用已登记且签名有效的官方安装。若项目已准备官方发行副本，则优先使用与该副本的程序及应用包一致的安装，以兼容本机项目内副本在窗口显示前退出的情况。会话、桌面数据和启动记录都保存在项目的 `.runtime/dsh-worldanalysis`。

## 专用 Web 与桥接

桌面启动无需配置桥接。准备 Web 与桥接时，先将指定版本的插件包保存在项目运行目录。准备步骤核对插件包指纹和官方程序签名，安装文件、配置、插件缓存和验证回执均保存在项目的 `.runtime/dsh-worldanalysis`。

```powershell
New-Item -ItemType Directory -Force .runtime/v4-dsh-bridge-install | Out-Null
npm pack dsh-mcp-bridge-server@1.1.0 --pack-destination .runtime/v4-dsh-bridge-install
```

```powershell
python -B -X utf8 _tools/dsh_dedicated.py prepare '<已安装的官方发行目录>'
python -B -X utf8 _tools/dsh_dedicated.py verify
python -B -X utf8 _tools/dsh_dedicated.py status
python -B -X utf8 _tools/dsh_dedicated.py preflight
python -B -X utf8 _tools/dsh_dedicated.py preflight --task-id <已有的任务编号>
python -B -X utf8 _tools/dsh_dedicated.py serve --open
python -B -X utf8 _tools/dsh_dedicated.py desktop
```

`verify` 使用专用 `DSH_HOME` 启动本机 Web Profile。Web 和 MCP 各自使用系统分配的本机端口。核对发现记录、运行进程和健康端点，再检查无凭据请求被拒绝、初始化协议、工具菜单、专用会话和官方 Web 页面的读回。验证结束后关闭本次启动的 Host 进程。Web 的一次性登录凭据只在读回时保留在内存中。MCP 本地凭据由插件生成，存于专用服务发现文件。临时工作文件使用项目目录内的 `spill`。

`serve --open` 在本机打开官方界面，可按正常流程登录专用 Profile。关闭时在启动终端按 Ctrl+C。正式切换前可使用该入口验证本机访问和人工登录。

## 派发前检查

`preflight` 输出版本为 `1` 的 JSON。`bridge.connected` 来自专用发现记录与本机健康端点一致的当前读回。`bridge.last_verified_at` 记录完整握手的最近成功时间。带任务编号时，检查共享任务和既有回执是否匹配任务、原执行会话及文件指纹。`handoff.authorization` 只报告授权引用是否存在，正式授权由现有 V4 门禁核验。检查过程只读取记录并访问本机健康端点。

正式执行初始暂停。使用正常授权入口核对当前专用会话、实际工作区、账户、容量、任务接收和回执。正式任务须绑定当前专用会话。平台验证、旧队列暂停与任务授权分别检查。遇到宿主工具发布不可用，保留已提交尝试和原回执位置，从专用宿主的授权界面恢复所需能力。

V4 转存以 `_exchange/control/tasks/<任务>.json` 的指纹绑定任务。该任务引用可信用户授权及原顺序。母文件夹模式只核对当次母项、当前账户、目标父层和适用容量条件。旧逐件范围继续按其原契约处理。正式操作由对应计划与授权触发。下载交接绑定真实转存结果、同版官方操作和本地稳定实收，清理沿独立授权处理。

旧 DSH 回证使用部署环境的 `.runtime/dsh-worldanalysis/legacy-control-binding.json`，字段为 `schema_version`、`workspace_id`、`primary_session_id` 和 `sessions`。旧浏览器入口所需目标和账号显示名由站点本机 `state/fast-ui-local.json` 中的 `targetRoot` 与 `legacyAccountLabel` 配置。只存已核实的绑定。缺少本机记录时保留旧交接待核，继续可独立运行的当前任务。

## 网页申请和正式派发

1. 在网页选择确切资料版本和顺序，提交原申请。程序将原申请、可信用户选择及只读任务各自持久登记。
2. 启用正式桌面派发时，服务沿原任务提交只读核对。网页区分派发、接收、实际回执和阻塞。需要人工对账时带原任务编号调用 `preflight`。结果不明的操作先核对原尝试和实际结果。
3. 母文件夹核对完成且本次授权、账号、目标与容量条件满足后，正式入口接续同一申请。只有另行确认的历史逐件入口才沿其原范围与独立路由处理。
4. 实际转存后，正式服务接续同项签名客户端预检与下载。单次预留后只在官网母层提交一次。在签名客户端「设置下载路径」窗读回本次 G 盘版本目录，确认「设为默认路径」未勾选。客户端默认位置仍为统一收件根，发现偏移且客户端空闲时沿官方设置恢复。监督同一传输记录，稳定实收后交生产，部件或结果待核时保留原尝试。

签名客户端下载读回优先用 `observe-download-folder <原下载任务> --completed-row --background-only`，也可观察同一传输行的 `--visible-row --background-only`。后台未读到当前精确行时，保留原尝试和既有进度。取得实际前台控制后才可对同一行进行一次可见读回。保持原人工暂停、锁屏和单次操作证据。

项目相对路径保存只读任务、回执和新任务的收件位置。跨目录部署时重新登记宿主与实际工作区，再核当前会话与账号。换专用会话前对账已尝试的任务，随后用 `rebind-desktop <会话编号>` 读回并登记新会话。

公共仓库提供桌面入口、专用派发、官方母文件夹执行适配和下载实收核验。用原宿主插件入口部署项目 Native 组件，实际探测已加载版本。宿主签名发行件、授权账号和本机角色绑定在部署端配置。日常执行及恢复顺序见[教材归档规则](收尾实施与教材归档规则.md#业务链路与恢复对照)。

## 插件与浏览器

专用 `package.json` 的 `dsh.profile.bundles` 使用官方 `@deepseek-ai/dsh-base`、`@deepseek-ai/dsh-web-app` 和项目内 `dsh-mcp-bridge-server`。可通过官方插件管理加载专属插件。签名发行件随 Web 组合包提供创造预设 `cordis`。项目专用 Profile 已启用官方内置的自定义插件索引，官方配置读回确认插件市场、发现页面和创造预设均已纳入配置。打开专用界面后在「插件 → 发现」管理索引。新增索引及安装其中的插件按实际授权执行。

专用实例停止时可运行 `python -B -X utf8 _tools/dsh_dedicated.py market enable` 启用，或用 `market disable` 关闭。两条命令只修改专用 Profile 的内置组合包选择，并通过官方配置组合检查结果。检查失败会恢复原选择。

该发行件默认只在 `desktop` Profile 启用内置浏览器侧栏。官方桌面壳另用 Electron `userData` 保存数据，并持有单实例锁。正式接管前需核对受支持的专用浏览器入口、独立浏览器数据及实际授权会话。

浏览器运行文件沿本机已核定的选择记录加载。`verified_location=original_installed` 时，启动器使用原装路径，不依赖项目内复制目录存在；`project_copy` 只用于已经实际启动核验通过的项目运行文件。失败复制版的原指纹与启动记录继续保留，无实际依赖且有同字节保留件的冗余复制版，沿既有空间治理门禁、具名资格和有效授权清理。专用配置、浏览器数据和下载目录仍留在项目内。原装应用能独立退出与脱离原装运行文件是两项能力，跨机器运行须另行实核。


## 当前账号空间检测与空对象验证

空间检测以独立只读任务绑定当前专用会话、官方账号页面、批准的接收母层及容量显示；旧账号的清单和删除权限不继承。官网舍入容量与精确字节区别记录，未显示精确值就留空。检测不打开课程子层，不恢复旧队列，不下载课程。

另有明确授权的空对象验证使用 `dedicated_storage_test`：先确认具名对象不存在，再仅新建一个零资料目录，冻结稳定对象ID、官方明确账号引用、原父路径及核空证据，才能移入回收站。官方唯一“用户名”与浏览器绑定只能作为本次限定测试的账号引用，不宣称是不可变UID。当前账号及对象每步读回；不同账号或对象不接续旧权限。

首次回收后若回收站不显示原路径，冻结创建证据和同一稳定ID的回收记录可组成原路径依据；续作须验签原检查点和回执、重新核当前账号及同一精确回收行，仅恢复原对象，核原父层和空目录后再回收。不重新创建、不重复已知成功的动作、不清空回收站或永久删除。任何身份不符、已出现额外资料或动作结果未知，都先对账并保存原尝试。测试完成只证明本次限定能力，不授予课程清理资格。

本地候选准备使用 `python -B _ingest/wangzjk-to-pan/v4-review/cloud_cleanup_candidates.py <工作区>`，读取现有 8772 正式保全投影与当前 DSH 只读回证，按账号分别保存到 `_exchange/codex/cleanup/cloud-candidates/<账号命名空间>/current.json`。只用唯一版本、官方母项 ID 和实收绑定，不按名称关联；历史运输账号没有可比身份时保持待核，运输或本地清理授权不继承为云端删除授权。本工具不操作网盘、不提交任务，不将本地保全候选冒称云端可删；课程全母项的当前账号、实际范围、独立云端授权和执行后读回仍由专用 DSH 核实。此准备工具可直接运行，尚未宣称未来课程自动回收全链已启用。


## 课程母项云回收的协调器接线

`cloud_cleanup_candidates.py` 的R3计算保持只读。现有服务协调器通过 `cloud_cleanup_dispatch.advance_cloud_cleanup(workspace, result)` 消费计算结果；普通GET只读已完成的投影，不能发起候选重算或云操作。协调器固定保存小型保全投影到原账号候选根的 `local-<SHA>.json`，附 `local_projection_ref` 和实际字节SHA；完整媒体不会因此再复制或全量哈希。

有唯一同账号、同母项、同来源版本的本地保全候选，才生成原 `_exchange/control/tasks` 下的 `cloud-cleanup-<身份>-review` 只读任务。任务核心绑定该项目自身的保全版本，其他项目更新不会生成同对象的新操作。程序复用现有整母目录保全校验器，核当前批次、同版正文、保留件物理身份、清理后阅读和原授权；无合格对象不创建任务。历史账号不明仍是待核，不能改成确认零。

DSH仅在批准父层核确切母项，禁止进入或列读云子层。无法证明当前全母项与保全版本相同、没有新未保全内容，返回 `needs_followup`，同样输入不重复唤醒。只读任务不带云删除授权。范围证据须绑定任务和实际原始官方读回，Agent自述、同名、大小、计数或空对象测试不能替代完整范围证明。

具名范围合格后，沿原 `_exchange/control/decisions/cloud-cleanup-<身份>.json` 读取 `course_cloud_cleanup_authorization`：actor=user、decision=approve、operation=recycle_one_exact_course_mother、确切 candidate_identity、原授权人类消息引用以及当前专用会话；permanent_delete和empty_recycle_bin均为false。相同对象、账号、版本、保全范围及目的已有有效授权就直接复用，不因后继回执重复索要。运输和本地清理授权均不充当云删除授权。

正常通知入口为 `python -B -X utf8 _tools/dsh_dedicated.py notify-cloud-cleanup <原任务编号>`；只读前核为同入口的 `check-cloud-cleanup-dispatch`。桥在既有专用会话/权限检查、空闲检查和独占派发锁内再次读回确切任务、当前账号及保全，使用 `dsh_send_dedicated_cloud_cleanup`。执行任务与只读候选的execution_allowed分开；不能把R3的false改成true。当前范围读回超过15分钟、账号或保全变化时不执行旧范围。

一次回收后必须同时读回原父层同ID不在、官方回收站同ID存在，保留原DSH回执。协调器消费同任务、同会话、同版回执，写入原账号候选目录下的永久 `processed-<身份>.json`，保留项目/版本和真实处理依据。新父层清单先移除母项也不能吞掉原执行结果；其他账号不继承该结果。发送未知先查attempt/accepted和原回执，不重发回收；明确或原因不明的通知拒绝按原返回冻结，不改命令或换执行端。明确的发送前会话忙只等待原会话。

代码、隔离协议验证、当前无合格对象检查与真实课程回收分别验收。没有合格课程时不制造对象、不下载课程或放松范围条件；没有真实回收样本不得宣称已完成课程云回收实盘全链。


范围读回过期时，后来到达的有效同对象授权不要求用户重说一次。协调器沿原core，按“授权引用＋当前真实账号读回引用”生成唯一 `review-<依据>` 只读后继；旧通过及时间不改，相同授权和依据重复到达保持安静。后继也过期时显示等待新的真实账号读回，新依据到达才产生对应一次只读接续，回收操作ID仍保持原值。已有执行尝试、单次预留或回执优先对账，不能因范围过期另开回收操作。

永久回收结果也参与读取：协调器同core重复先返回原结果，不再唤醒资格核对；`processed_cloud_identity(workspace, account_namespace=..., target=..., cloud_root_id=..., resource_version_id=..., project_id=...)` 为已有取得/身份去重提供唯一确切处理结果。它仅核小型原任务、通知、授权、预留与回收读回，不读媒体；账号、母项、版本不符或结果歧义就返回空，不能按名称跳过。永久记录不是第二套业务状态机，原真实回执仍是事实依据。
