# Skill Creator 创建技能与全量导入更新

## 本期范围

仅提供 Skill Creator 新建技能、生成包文件清单和 ZIP 导出、导入新草稿，以及已有技能详情中的全量导入更新。不包含独立评测、优化接口及其预留表，旧评测/优化会话不能继续执行。

## 创建与澄清

产品资源位于 builtin_skills/skill-creator，保留原包与许可。后端按目录 SHA256 固定版本，任务中挂载为 /input/system_skills/skill-creator；前端不内置全文。仅启用创建说明，平台指令限定本期范围，不主动加载 grader 或启动评分闭环。

新建弹窗的用 AI 生成仅创建 create 会话、加载标签和全选固定文案，不自动发送。初始名称、应用、大类和测试阶段可空，最终归属由导入表单确认。固定可见文案：

> 用skill-creator帮我生成一个Skill：它的作用是把（填写输入）变成（填写产物），面向（填写应用/测试阶段）

SDK AskUserQuestion 通过 can_use_tool 等待；SQL 保存问题及答案，Redis 只辅助通知。用户有效提交后由原执行进程将答案传回 SDK，不能以打字或仅选中选项作为继续条件。支持单选、多选、文字和附件；刷新可恢复已登记问题。等待上限 CHAT_QUESTION_WAIT_SECONDS=3600，等待时间不计模型执行超时。进程退出仍需重试，不承诺无损恢复现场。

生成 /output/skill.zip，包含一个技能目录、SKILL.md 及真实所需资源。静态检查与自测结果不得编造；文件数不固定。只有实际验证的层次显示通过。若提供 schema_input.json / schema_output.json，按所选大类的已发布 JSON Schema 核对，不一致阻止导入；没有机器可验证契约时只显示格式通过，不冒充业务验证。

任务上下文提供平台真实可用的大类（已发布快照）和测试阶段候选。Agent 结合用户填写的默认提示词、后续对话及澄清回答推荐归属，在 SKILL.md 的 metadata 中记录 skill_class_id、skill_class_name、test_stage_id、test_stage_name。平台还会提取用户对话中明确提及的候选名称，以最新明确表述为准；不能唯一匹配时不擅自选择。生成时将结果保存为建议快照，刷新卡片无需重复扫描对话。历史包兼容读取包内元数据及对应任务之前的用户输入，不使用后续消息改写历史包的归属。

结果卡片显示建议大类、阶段及全部文件；查看产出物只展示文件清单，保留整包 ZIP 导出及一键导入，不再提供文件点击预览区和单文件下载按钮。导入表单刷新详情后按真实候选预填大类与阶段，可由用户调整并最终确认；同名等导入失败使用独立提示弹窗，不依赖滚动到清单底部。

## 统一格式校验和自动修正

格式规则唯一来源为 `builtin_skills/skill-creator/scripts/platform_validation.py`；平台通过 `common.skill_validation` 引用，`quick_validate.py` 和沙箱程序使用同一模块。`sync_platform_rules.py` 从代码生成 SKILL.md 中的字段要求、空值写法和标准模板；`--check` 用于检查规则说明是否过期。name、description、正文必填，compatibility 可省略或为空字符串，但不能为 null，最长500字符。

AI 生成 `/output/skill.zip` 后，沙箱程序实际执行校验，将具体错误反馈给同一个 SDK 会话，最多修正两轮，每轮重新读取 ZIP 校验。讨论轮没有 ZIP 时不伪造产物。重试共享原任务超时和权限；修正中发生异常时保留原 ZIP 和已有部分产物。平台按原始字节独立复核，不信任模型输出或 `_creator_validation.json` 中的“通过”声明。

格式未通过仍登记为 `invalid` 产物，文件清单、ZIP 下载和具体错误可见；一键导入禁用，服务端也再次校验。沙箱运行异常时，原用户可以查看保留包并下载脱敏运行日志。失败任务不计入成功用例统计。下一轮创作只挂载本用户当前会话本代最近一份未导入的产物，支持继续修正。

正式导入重新读取并验证持久包哈希及格式，再使用最终所选大类已发布契约，沿用既有应用、权限、名称、修订与幂等规则。生成阶段的大类建议不代替导入确认，不提前声称业务契约已验证。

运行时只读挂载平台当前 PyYAML、markdown-it-py 和 mdurl 的纯 Python 文件到 `/input/validator_runtime`，无需更改现有沙箱基础镜像或内网下载依赖。独立使用 Skill Creator 时可安装 `scripts/requirements-platform.in`。无数据库结构变更。

## 全量覆盖

POST /skills/developer/import/update-prepare，multipart target_skill_id、expected_revision、manifest（原导入清单 JSON）、files。绑定本人目标技能与修订，只接受一个完整技能候选；普通导入确认接口不能消费该候选。返回 update_token、target、version、files、expires_at。

POST /skills/developer/import/update-confirm，JSON update_token、target_skill_id、expected_revision、client_request_id。目标与归属由准备阶段冻结，不能通过请求修改；同一请求幂等，当前修订改变或正在调试时拒绝。名称、应用、大类按详情中的当前归属保存；业务内容和包内资源全替换，不隐式保留旧资源或知识库挂载。没有附件时使用明确的无额外挂载资源说明，不继承旧说明。

调用既有 save_in_transaction 保存完整表单、资源和知识库绑定。原版本、文件与发布指针保留；新修订回到 DRAFT，内部 revision 增加，对外 version 在上线时才更新。旧文件不在当前清单中即不挂载，但不物理删除历史文件或共享知识库。本期不提供回滚。新资源使用独立路径，SQL 失败补偿本次未提交文件。

更新元数据复用导入明细 payload/selection，保存 operation、update_target、client_request_id、applied_revision、applied_version_id，不新增表或字段。保留原批量导入与草稿补传语义。

## 生成包接口

- GET /skills/creator/config，返回开关与产品资源版本。
- POST /skills/creator/open，JSON mode=create、suggested_context（可空），返回 conversation、prompt。
- GET /skills/creator/package/detail?package_id=...，返回清单、用途、校验及导入状态。
- GET /skills/creator/package/file?package_id=...&file_key=...，预览；download=true 单文件下载。
- GET /skills/creator/package/download?package_id=...，鉴权下载原始完整 ZIP。
- POST /skills/creator/package/import，JSON package_id、name、class_id、application_paso、test_stage_id，复用原导入事务创建草稿，同名拦截。
- GET /chat/question/list?task_id=...；POST /chat/question/answer；POST /chat/question/answer-with-files，沿用问题归属校验。

所有新接口仅 GET/POST，业务编号按项目约定传递，token 在请求头。当前 Creator 包持久目录为 OUTPUT_DATAGRAM_DIR/skill_creator；多主机须共享持久目录或保证补充文件可路由到执行主机。

## 数据库与部署

本期仅新增 chat_user_questions、skill_creator_packages 两张表；chat_conversations 新增 2 个字段，chat_tasks 新增 7 个字段。全量更新复用现有技能和导入表，不新增 DDL。新环境先显式执行 Creator 基础迁移；服务启动不自动迁移或初始化用户。已部署过旧版预留表的环境，由部署人员确认备份、停止依赖旧表的旧后端进程后，手动执行 [旧表清理 SQL](../wrq/migrations/remove_retired_creator_tables.sql)，再启动新后端。基础迁移不自动删除已有表。

行内手动部署可直接执行 [完整两表及九字段迁移 SQL](../wrq/migrations/skill_creator_release_20261204.sql)。该脚本按当前数据库结构补充缺少的字段，已存在的新增字段会跳过；不包含旧预留表的建表语句。

复用现有 Docker 聊天沙箱与模型网关，固定 SDK 版本及 CLI，需支持工具调用。产品脚本依赖离线环境应预置。未更改同事沙箱模块或 /realtime-test-case-gen 外部接口。

## 验证

专项：python -m unittest discover -s tests -p test_skill_creator_workflow.py
导入回归：python -m unittest discover -s tests -p test_skill_import.py
前端：npm test；npm run build。

专项测试使用独立 SQLite 与临时目录，覆盖 SDK 双向问题协议、完整 ZIP、本人权限、延期入口关闭、全量替换、幂等、修订冲突及失败回滚。真实模型流程仍需具备 Docker 的环境验收。

## 运行诊断与失败输出留存

悬浮窗普通任务和 Skill Creator 共用执行器，诊断独立保存在服务器 `OUTPUT_DATAGRAM_DIR/chat_diagnostics/<task_id>/`，不新增数据库表，不依赖任务事务提交。默认 Compose 后端路径是 `/data/output/datagram/chat_diagnostics/<task_id>/`；宿主机路径是 `${PLATFORM_DATA_DIR}/output/datagram/chat_diagnostics/<task_id>/`。

- `summary.json`：任务、所属用户/会话、工作目录、模型、失败阶段、首个错误及其堆栈、Docker 客户端退出码和容器状态。首个错误堆栈独立于日志轮转保留，不被后续清理错误覆盖。
- `events.jsonl`：异常堆栈、用户停止/清空会话、心跳重试/恢复、恢复扫描、容器清理结果和文件留存记录。
- `stdout.log` / `stderr.log`：实时保存的沙箱输出；SDK 异常会输出堆栈，不再只留下通用错误文案。
- `container-state.log` / `container.log` / `docker-probe.log`：清理前的 `.State`、容器日志尾部、诊断命令错误。仅读取 `.State`，不导出 Docker 环境变量。诊断命令超时也会记录。
- `request.json`：本轮指令、资源说明及附件路径等请求上下文。原始附件不额外复制到诊断目录。
- `output/`：失败、超时、取消或恢复任务的原始输出，包括未通过校验、未完成甚至损坏的 ZIP/XLSX；多份现场用 `output-<编号>/` 避免覆盖。文件留存不代表格式校验通过，Creator 的 ZIP 会登记为可查看、下载的产物；只有通过统一格式校验的包才允许导入。

日志记录前隐藏 API Key、Bearer Token 等凭据，完整诊断目录供服务器运维读取；Creator 所属用户仅可下载脱敏的运行日志副本及自己的保留产物。流日志按约 8 MiB 轮转，保留当前及两个历史分卷；诊断元数据和原始失败输出不被会话清空或普通任务恢复自动删除，需纳入服务器磁盘监控及人工归档管理。

### 临时清理影响范围

| 对象 | 清理影响及当前处理 |
| --- | --- |
| `chat_work/task-*/input` 内附件、技能资源和上下文副本 | 正常清理；不删除原始技能或平台已上传附件。附件仍执行既有保留期限，`request.json` 保留本轮上下文和引用。 |
| `chat_work/task-*/output` 内已生成文件 | 成功时沿用既有持久化；失败时先停止容器，再将整个输出目录在同一数据卷内重命名至诊断目录，避免复制正在写入的 ZIP。 |
| 格式不合法或仅完成一部分的文件 | 原样保留、标记未校验；不会被统计为已成功生成的测试案例，也不会绕过技能导入校验。 |
| 容器 `/work`、`/tmp`、依赖和缓存 | 容器删除后仍会释放；不完整保留这两处文件系统。标准输出、错误堆栈、请求上下文和生成输出在容器删除前后独立持久化。 |
| 容器退出/OOM状态 | 不再由 `--rm` 自动抢先删除容器；执行器清理前记录状态后主动删除。恢复扫描清理中断任务；已完成但尚未清理的本机容器另有有界重试，避免崩溃后残留。 |
| 数据库断连、持久化失败或容器无法确认停止 | 先记录服务器日志；不删除唯一工作目录，不移动仍在写入的输出，恢复后再留存。恢复扫描保留已有原始错误，不用通用中断文案覆盖。 |
| 清空/删除会话 | 既有消息、普通产物和附件清理行为保留；独立诊断目录及失败输出保留，即使任务行被清理仍可按任务 ID 查看。 |
| 已成功生成的技能包及历史版本 | 原有 `skill_creator` 与技能版本持久目录不属于本次临时工作目录清理，不受影响。 |
| “在线调试”入口 | 使用 `applications/zhaoyunlong/services/online_debug_service.py` 的独立目录与清理流程，不调用悬浮窗执行器；本次没有替换该模块的留存策略。 |

若诊断写入或输出重命名失败，保留 `chat_tasks.workspace_key` 对应的原目录；不能仅因数据库状态为失败就直接清理。已经在旧版本中被删除且没有备份的文件，不能通过本次改动恢复。

回归测试：`python -m unittest tests.test_chat_diagnostics tests.test_chat_heartbeat tests.test_chat_artifact_collection tests.test_skill_creator_workflow`。覆盖无效包原字节保留、保留失败回退、容器恢复、会话清理隔离、停止审计、stderr 连续读取、凭据隐藏和首因保留；使用 SQLite、模拟子进程和临时目录，不调用模型或生产数据库。
