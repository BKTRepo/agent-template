# Skill Creator 创建技能与全量导入更新

## 本期范围

仅提供 Skill Creator 新建技能、生成包预览和 ZIP 导出、导入新草稿，以及已有技能详情中的全量导入更新。不包含独立评测、优化接口及其预留表，旧评测/优化会话不能继续执行。

## 创建与澄清

产品资源位于 builtin_skills/skill-creator，保留原包与许可。后端按目录 SHA256 固定版本，任务中挂载为 /input/system_skills/skill-creator；前端不内置全文。仅启用创建说明，平台指令限定本期范围，不主动加载 grader 或启动评分闭环。

新建弹窗的用 AI 生成仅创建 create 会话、加载标签和全选固定文案，不自动发送。初始名称、应用、大类和测试阶段可空，最终归属由导入表单确认。固定可见文案：

> 用skill-creator帮我生成一个Skill：它的作用是把（填写输入）变成（填写产物），面向（填写应用/测试阶段）

SDK AskUserQuestion 通过 can_use_tool 等待；SQL 保存问题及答案，Redis 只辅助通知。用户有效提交后由原执行进程将答案传回 SDK，不能以打字或仅选中选项作为继续条件。支持单选、多选、文字和附件；刷新可恢复已登记问题。等待上限 CHAT_QUESTION_WAIT_SECONDS=3600，等待时间不计模型执行超时。进程退出仍需重试，不承诺无损恢复现场。

生成 /output/skill.zip，包含一个技能目录、SKILL.md 及真实所需资源。静态检查与自测结果不得编造；文件数不固定。只有实际验证的层次显示通过。若提供 schema_input.json / schema_output.json，按所选大类的已发布 JSON Schema 核对，不一致阻止导入；没有机器可验证契约时只显示格式通过，不冒充业务验证。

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
