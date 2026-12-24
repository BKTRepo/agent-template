# 悬浮对话、产出物、资产和总览接入（2026-11-11）

所有接口使用平台登录 token；GET 参数在查询字符串，POST 参数在 JSON 或 form-data 请求体。

## 历史正文暂时不可用

`GET /chat/message/list?conversation_id=...` 校验会话归属后按当前代次分页。文件缺失、损坏或无法读取时返回 HTTP 200，顶层 `history_unavailable` 为 `true`，`data` 仍是数组。每条消息的 `content` 留空，保留时间、任务状态与产物引用。悬浮窗只展示可查的任务和产物，提供重新加载与新建入口，不标记已读。文件恢复后重新加载即可，正常响应省略该标志。缺少历史时发送和重新生成会返回 HTTP 409，不创建任务。访问他人或已删除的会话仍返回 HTTP 404。

## 部署前迁移

`python -m applications.wrq.migrations.assistant_integration` 仅输出增量 SQL 计划；审核目标连接后，通过 `--apply` 显式执行。服务启动不自动执行本迁移。

新增 `keenrobot_overview_events`，仅记录原来没有持久事实源的登录、智能对话请求、新增知识库挂载。`event_key` 唯一，挂载随技能保存事务提交，仅新关联计数，复制版本不重复计数。

为 `chat_skill_calls` 增加调用人工号、技能名称快照；为 `chat_artifact_counts` 增加真实生成时间及明细 JSON；为 `keenrobot_online_debug_runs` 增加实际任务发起人 `owner_id`。复用原有调用和产物计数表，不增加 `chat_artifacts` 字段。

远端迁移需要单独授权，本次联调只在隔离测试库执行。

## 真实产出物

`/chat/task`、`/chat/events` 和 `/chat/message/list` 的回复包含 `artifacts`：`artifact_id`（字符串）、`file_name`、`artifact_type`。复用 `ChatArtifact` 与其所属任务/会话，只有本人当前有效会话的成功任务原件可预览、编辑和归档。清空会话使原件失效；已归档文件是独立副本。

复用 `/assistant/artifacts/detail`、`/sheet`、`/save-content`、`/download`，真实编号直接进入相同编辑链路。样例只在显式配置 mock 目录及前端开关后可用。

测试案例复用工作簿编辑器：支持原双工作表格式，也支持常见单表格式（案例/用例编号、案例名称、前置条件、操作步骤、预期结果）。保持额外工作表、列和格式。案例生成落盘后调用现有模型客户端归纳测试要点并分类；分组按文件哈希缓存，不改案例正文。节点显示案例名称，支持编辑字段、删除案例和删减步骤；保存按原格式原子覆盖 Excel，并刷新对应产物数量及派生导图。模型失败明确返回 `grouping_error`，保留文件，重新打开可重试。

## 助手上下文和任务

发送接口支持 `context={module, object_type?, object_id?}`，由服务器验证业务对象权限并读取数据，随原请求存入会话 JSONL 的 `request_snapshot`。客户端不能提交可信业务对象正文。模型读取发起时快照；页面切换不会覆盖它。`source_task_id` 用于修改原请求后重发；历史请求缺少快照时明确拒绝冒充原上下文。

资源选择复用技能目录 `online_only=true` 和知识库列表 `ready_only=true`，服务端过滤后分页，每页最多10条。应用展示名称，筛选传 identify；技能类来自真实目录。知识库权限及转换完成状态在服务端检查。

`GET /chat/tasks` 返回本人有效会话的近期任务状态和结果。不同会话可并行，同一会话仍只允许一个活动任务。用户点击重新生成时创建新任务并保留原回复，替换附件继续使用 `/chat/retry-with-files`。历史消息返回任务、反馈、原因及请求快照。反馈复用 `/chat/feedback` 的 `reason`。

## 悬浮窗与在线调试的模型健康状态

打开模型菜单时读取 `GET /chat/models` 和 `GET /chat/models/health`。菜单展开期间，前端每 30 秒更新健康状态。后台正在探测时，每 1.6 秒读取一次结果，最多连续追踪 10 次。关闭菜单后停止轮询。读取有效缓存不会再次调用模型。

自动选模优先使用健康缓存有效的模型，按在途任务数和响应时间选择。没有这类模型时，可使用首次检测中或上次健康、正在复检的模型。上次结果为不可用或繁忙时，过期只触发复检，保留该记录期间需检测恢复才能入选。未配置的模型也不参与选模。

`POST /chat/send`、`/chat/send-with-files`、`/chat/retry`、`/chat/retry-with-files` 均检查手动指定或会话保存的模型。所选模型不可用、繁忙、未配置，或自动选择没有候选时，返回 HTTP 503，不创建任务。用户可更换模型或稍后重试。

悬浮窗、会话标题和在线调试在构建调用配置时过滤直连候选。保留已选模型优先，其他候选健康优先，同组按注册顺序。悬浮窗手动选模时每轮从用户指定模型开始。悬浮窗自动选模和在线调试在每次延迟重试时重新读取路由优先级和健康缓存，按在途任务数和响应时间选模，优先尝试本任务未失败过的链路与模型组合。每轮都重新构建可用的故障转移列表。CCR 内部转发仍由网关控制。

## 调试权限

查询和下载统一校验实际任务发起人，管理员沿用原下载管理权限。历史任务使用可信元数据或精确任务登记关系确认归属，不依据显示姓名猜测。

- `GET /realtime-test-case-gen/runs/get?run_id=...`
- `GET /realtime-test-case-gen/skills/latest-run?skill_id=26&skill_version_id=72&build_id=...`
- `GET /realtime-test-case-gen/runs/document?run_id=...&filename=...`

最近任务接口对普通用户只返回本人任务；技能中心在线测试同样记录实际发起人。登记调试结果也校验任务权限。

开发者中心传当前编辑版本，技能中心传发布版本。后端按提供的版本和构建筛选已登记的任务，再按任务编号降序取一条。没有匹配时返回 HTTP 404，弹窗清空结果。仅传 `skill_id` 的旧调用保留原有查询行为。

在线调试成功和失败记录均长期保留，包括运行编号、模型调用信息、时间和失败原因。每天北京时间凌晨 3 点只清理过期结果目录及诊断文件。文件保留期由 `ZHAOYUNLONG_DEBUG_RESULT_RETENTION_SECONDS` 控制，默认 24 小时。没有 `expires_at` 的失败任务按结束时间计算，缺失时用开始时间，两者都缺失时按结果元数据或诊断文件修改时间清理。

文件过期后，任务查询和最近任务接口仍返回 `status: "completed"`，同时返回 `result_expired: true` 和 `documents: []`。前端跳过下载，文件过期不影响调试通过结论。

在线调试在首次失败后分别等待 30、60、90 秒，最多自动重试三次。等待期间状态为 `running`，继续查询原 `run_id`。最终失败时，接口的 `error_message` 仅返回中文提示，脱敏后的错误详情和重试摘要保留在 `keenrobot_online_debug_runs.error_message`。悬浮窗的 `error` 使用相同的模型错误提示，详细报错仍保存在 `chat_tasks.error`。悬浮窗按同样的间隔和次数重试失败的模型请求，沿用原任务 ID 和消息 ID，等待期间保持生成中。

## 资产和总览口径

资产 `content_quantity` 从当前归档文件读取：测试案例按案例条数；技能大类3的 Excel 按每个工作表去掉首行表头后的非空行数求和；其他文件按份。`POST /api/assets/export` 返回 ZIP 原文件，不再导出 CSV 清单；先验证全部资产权限，保留格式和文件字节，响应完成清理临时 ZIP。

总览八项指标、趋势、Top5 和明细复用事实源。累计指标不受日期筛选影响；期间按 Asia/Shanghai 的开始日00:00（含）到结束日次日00:00（不含）。趋势按日/双日/周展示。Skill 累计调用及最近调用时间来自真实模型工具调用事件，与技能中心在线测试计数分开。AI 产出只计成功最终文件及其真实内容数量；Top5 产出关联同一任务实际调用技能，用于并列排序。

登录、挂载缺失的历史明细不估算；旧产物缺生成时间/来源时不混入期间。新事件和已有事实由唯一业务编号去重。用户接入累计以已登录记录为准。F06、A01、A04 的既有行为本次保持原样。

## 用户接入明细的部门目录（2026-11-12）

仅补充 `GET /overview/metric-detail?metric=connected_users` 当前页的部门，平台登录、用户接入数量、首次接入时间和登录次数仍使用平台数据源。

关联方式：平台 `keenrobot_user.username` → 独立目录 `user.login_name` → `user.department_id=department.department_id` → 显示 `department.department_name`。两个库的用户主键不做相等假设，不读取外部密码、盐、电话等字段。

`USER_DEPARTMENT_MODE` 支持 `disabled`（默认关闭）、`mock`、`mysql`。当前本机配置为 mock，只读取仓库内 `applications/wrq/data/mock_user_departments.json`；admin/test 的部门带“模拟”字样。可用 `USER_DEPARTMENT_MOCK_FILE` 指定其他模拟文件。即使已配置内网地址和凭据，mock/disabled 分支也不创建该数据库连接。

后续启用真实目录时，配置独立的 `USER_DEPARTMENT_DB_HOST/PORT/NAME/USERNAME/PASSWORD` 后显式改为 `mysql` 并重启。SSL 默认启用，CA 可通过 `USER_DEPARTMENT_DB_SSL_CA` 设置；内网实际连接和SSL能力本轮未验证。只读、参数化查询当前页登录名，每次查询结束关闭独立连接，不加入平台 ORM/迁移，也不改内网表。缺失用户、无部门、数据源异常或超过 `USER_DEPARTMENT_TIMEOUT_SECONDS`（默认5秒）时部门留空，不阻断其他统计，不退回模拟值。

## 首次接入及累计登录（2026-11-12 确认口径）

用户确认从现存真实登录记录起算。明细按平台用户ID聚合 `keenrobot_overview_events` 的登录事件，首次时间取最早事件，累计次数取事件条数。旧事件的 `history_unknown` 不再使这两个字段整体留空。

旧账号若没有登录事件，但有 `keenrobot_user.last_login`，该时间只证明一次实际登录，明细据此显示首次已知时间和1次；其下次成功登录时，将这个已知时间幂等保存为起始事件，再追加本次事件。账号首次真实登录则只记录本次1次。登录事件和最近登录时间在同一事务中更新，按用户行锁序列化并发登录；密码错误、页面查询、token校验不会新增登录事件。事件按稳定用户ID关联，外部目录的账号创建时间不参与登录统计。不新增表或字段，不补造未记录的历史次数。
