# 代码卫士高危报告处理清单（113项）

基线：普通后端 UAT `1da2c3b`。截图中的文件和行号属于旧版本。以下编号是截图定位序号，不是扫描器缺陷ID。

“已有防护/审计依据”不是扫描器审核通过；“已加固”不是复扫零告警。截图缺少部分完整文件路径和源到汇跟踪，同名文件列出候选路径，需正式报告/复扫核对。没有修改测试断言或关闭扫描器来消除告警。

## 实际修改

- 命令工具不启用 Shell，校验进程/端口参数，限制批处理执行；保留正常参数数组执行。
- 初始化口令由 PLATFORM_ADMIN_PASSWORD 配置，至少12字符；已有管理员默认不重置。外部身份首次建号使用随机本地口令。
- VLM、MySQL 和目录数据库 TLS 验证证书及主机名；没有私有CA时使用系统信任，禁止悄悄跳过验证。
- MD5 缓存/指纹改 SHA-256；嵌入请求退避使用系统随机源。
- Office ZIP 统一检查跨平台路径、符号链接、重复条目、数量和解压体积；保留现有技能包50MiB限制。
- Creator 评测技能名不能进入目录片段，临时命令文件独占创建；包写入临时文件后原子替换并限制大小。
- Review HTML 转义嵌入 JSON，限制单文件和反馈大小，拒绝跨源请求及非本地主机名，避免符号链接导出本机文件。
- 调试下载限制任务编号和落盘路径；保留 CLI 用户明确指定文件的本地操作能力。
- 复用独立安全分支中已有的异常响应修复，避免回显请求路径和异常堆栈，另有18项路径反射回归。

## 部署与兼容性

不自动修改数据库、部署环境或密码。首次初始化须配置 PLATFORM_ADMIN_PASSWORD；本地演示须配置 LOCAL_DEMO_PASSWORD。私有 HTTPS/数据库证书需部署正确CA（MySQL用DATABASE_SSL_CA，VLM使用系统信任或SSL_CERT_FILE）。APPLICATION_CATALOG_MODE=remote 时必须配置 APPLICATION_CATALOG_URL。新缓存指纹使旧缓存自然失效，不需要迁移业务数据。

MySQL宿主机映射默认127.0.0.1:3308，需外部访问时显式配置DATABASE_BIND_ADDRESS并设置网络访问控制；CCR管理界面默认回环发布。容器内部0.0.0.0监听和回环健康检查是正常网络配置，不通过编码IP或拼接字符串规避扫描。

## 本地验证结果

隔离安装仓库锁定的 OpenAI Agents SDK 后，回归结果：301 passed、1 skipped、2 deselected，另有158个子测试通过。日志：工作区 output/security-submit-regression.log。

2个排除项是 ChatArtifactMountPermissionTests 的 Linux 权限测试（geteuid/fchown/fchmod），Windows 无对应接口；需要在Linux环境补验，未通过修改断言来伪造结果。语法检查、Compose YAML解析、git diff --check 均通过。对456个跟踪及待提交Python文件的窄范围AST检查未发现 shell=True、HTTP verify=False、hashlib.md5/sha1。

以上结果不替代代码卫士复扫；113项中含必要回环/监听配置、测试数据和CLI显式文件路径，需要结合完整数据流审计和复扫关闭。

部署兼容性及实际 MySQL 驱动验证见 [compatibility.md](compatibility.md)。普通 UAT 不接收本次推送。

## 逐项对应

|编号|类型|旧文件/候选路径|旧行号|处理状态|依据/修改|
|---|---|---|---|---|---|
|1|命令注入|applications/chat/builtin_skills/skill-creator/eval-viewer/generate_review.py|292|已修复|评测查看器不再执行 lsof 或终止端口占用进程，端口冲突时使用空闲端口。|
|2|命令注入|applications/chat/builtin_skills/skill-creator/scripts/improve_description.py|36|已有防护/审计依据，需复扫确认|当前子进程使用参数数组、未启用 shell；提示词经 stdin 传入。通用 shell_utils 的 shell=True 已移除。|
|3|命令注入|applications/chat/builtin_skills/skill-creator/scripts/improve_description.py|36|已有防护/审计依据，需复扫确认|当前子进程使用参数数组、未启用 shell；提示词经 stdin 传入。通用 shell_utils 的 shell=True 已移除。|
|4|风险SQL|examples/local_knowledge_migration.py|14|已修复|列迁移改为固定 SQL 白名单；值和标识符不接收外部字符串拼接。|
|5|硬编码IP|applications/knowledge_base/migrations/plan_integer_schema.py|12|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|6|硬编码IP|applications/zhaoyunlong/sandbox/call_online_debug.py|97|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|7|硬编码IP|common/shell_utils.py|48|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|8|硬编码IP|configure/project_config.py|123|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|9|硬编码IP|configure/project_config.py|184|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|10|硬编码IP|configure/project_config.py|205|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|11|硬编码IP|configure/project_config.py|274|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|12|硬编码IP|configure/project_config.py|591|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|13|硬编码IP|core/middlewares/app_middleware.py|164|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|14|硬编码IP|deploy/compose.document-preview.yaml|7|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|15|硬编码IP|deploy/docker-compose.yml|15|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|16|硬编码IP|deploy/docker-compose.yml|90|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|17|硬编码IP|deploy/docker-compose.yml|150|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|18|硬编码IP|deploy/docker-compose.yml|171|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|19|硬编码IP|examples/knowledge_queue_environment.py|14|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|20|硬编码IP|examples/knowledge_queue_environment.py|15|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|21|硬编码IP|examples/knowledge_queue_server.py|38|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|22|硬编码IP|examples/platform_backend_server.py|15|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|23|硬编码IP|examples/platform_backend_server.py|67|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|24|硬编码IP|examples/skill_integration_server.py|15|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|25|硬编码IP|examples/skill_integration_server.py|59|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|26|硬编码IP|scripts/test-asset-stages.py|13|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|27|硬编码IP|scripts/test-asset-stages.py|14|已有防护/审计依据，需复扫确认|区分监听地址、回环健康检查、隔离测试和真实服务地址；业务目录固定内网地址已取消，缺失客户端不再伪造IP，管理端/数据库默认只映射回环。保留必要的容器监听和回环检查，不混淆为公网地址。|
|28|硬编码手机号|applications/user/services/init_data.py|21|已修复|默认管理员不再写入虚构手机号，字段留空。|
|29|硬编码手机号|services/scripts/init_admin.py|44|已修复|默认管理员不再写入虚构手机号，字段留空。|
|30|硬编码邮箱|applications/user/services/init_data.py|20|已修复|初始化和本地演示用户的固定邮箱已移除。|
|31|硬编码邮箱|examples/knowledge_queue_server.py|19|已修复|初始化和本地演示用户的固定邮箱已移除。|
|32|硬编码邮箱|examples/platform_backend_server.py|45|已修复|初始化和本地演示用户的固定邮箱已移除。|
|33|硬编码邮箱|examples/skill_integration_server.py|39|已修复|初始化和本地演示用户的固定邮箱已移除。|
|34|硬编码邮箱|services/scripts/init_admin.py|43|已修复|初始化和本地演示用户的固定邮箱已移除。|
|35|硬编码邮箱|tests/test_cs_account_allowlist.py|85|已有防护/审计依据，需复扫确认|白名单单元测试中的虚构邮箱，不作为真实联系地址或生产凭据。|
|36|不安全哈希|applications/knowledge_base/rag/milvus_store.py / applications/wrq/knowledge_base/rag/milvus_store.py|919|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|37|不安全哈希|applications/knowledge_base/services/rag_pipeline.py|313|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|38|不安全哈希|applications/wrq/knowledge_base/rag/doc_recall.py|48|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|39|不安全哈希|applications/wrq/knowledge_base/rag/query.py|506|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|40|不安全哈希|applications/wrq/knowledge_base/rag/query_rewriter.py|290|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|41|不安全哈希|applications/wrq/knowledge_base/rag/query_rewriter.py|378|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|42|不安全哈希|applications/wrq/knowledge_base/rag/subquery.py|55|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|43|不安全哈希|applications/wrq/migrations/seed_developer_e2e_20261028.py|155|已修复|MD5 指纹/缓存键已改为 SHA-256；种子构建编号保留32字符长度，不修改已有业务记录。|
|44|不安全随机数|applications/knowledge_base/rag/embedding.py / applications/wrq/knowledge_base/rag/embedding.py|165|已修复|退避抖动使用 SystemRandom，去除这些 random.uniform 调用。|
|45|不安全随机数|applications/knowledge_base/rag/embedding.py / applications/wrq/knowledge_base/rag/embedding.py|167|已修复|退避抖动使用 SystemRandom，去除这些 random.uniform 调用。|
|46|不安全随机数|applications/knowledge_base/rag/embedding.py / applications/wrq/knowledge_base/rag/embedding.py|168|已修复|退避抖动使用 SystemRandom，去除这些 random.uniform 调用。|
|47|硬编码密码|applications/knowledge_base/migrations/plan_integer_schema.py|12|已修复|离线元数据生成器使用随机不可用占位凭据，不存在固定口令。|
|48|硬编码密码|applications/wrq/docs/build_final_reference_20261026.py|108|已有防护/审计依据，需复扫确认|此处为用户字段字典/字段含义说明，不是登录口令赋值；旧行号已漂移，需用报告跟踪路径确认。|
|49|硬编码密码|core/middlewares/app_middleware.py|173|已有防护/审计依据，需复扫确认|登录审计将口令替换为 [REDACTED]，不是硬编码可用口令；初始化固定口令已另外修复。|
|50|硬编码密码|tests/test_cs_account_allowlist.py|24|已有防护/审计依据，需复扫确认|测试专用账号口令仅用于内存 SQLite 回归，不作为生产默认密码。|
|51|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/aggregate_benchmark.py|377|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|52|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/generate_report.py|314|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|53|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/generate_report.py|319|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|54|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/improve_description.py|203|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|55|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/improve_description.py|208|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|56|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/improve_description.py|211|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|57|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/normalize_bank_evals.py|50|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|58|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/normalize_bank_evals.py|74|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|59|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/package_skill.py|57|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|60|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/package_skill.py|79|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|61|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/platform_validation.py|167|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|62|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/platform_validation.py|214|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|63|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/platform_validation.py|214|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|64|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/run_eval.py|272|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|65|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/run_eval.py|273|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|66|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/run_loop.py|261|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|67|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/run_loop.py|262|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|68|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/run_loop.py|276|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|69|路径遍历|applications/chat/builtin_skills/skill-creator/scripts/run_loop.py|286|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|70|路径遍历|applications/chat/services/creator_service.py|226|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|71|路径遍历|applications/chat/services/execution.py|171|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|72|路径遍历|applications/conversation/services/artifact_ooxml.py|15|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|73|路径遍历|applications/conversation/services/artifact_ooxml.py|15|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|74|路径遍历|applications/conversation/services/artifact_ooxml.py|15|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|75|路径遍历|applications/conversation/services/artifact_ooxml.py|35|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|76|路径遍历|applications/conversation/services/artifact_spreadsheet.py|171|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|77|路径遍历|applications/conversation/services/artifact_workbook.py|154|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|78|路径遍历|applications/conversation/services/artifact_workbook.py|154|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|79|路径遍历|applications/conversation/services/artifact_workbook.py|154|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|80|路径遍历|applications/conversation/services/artifact_workbook.py|154|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|81|路径遍历|applications/conversation/services/asset_quantity.py|48|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|82|路径遍历|applications/knowledge_base/processing/markdown_conversion.py|26|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|83|路径遍历|applications/wrq/agent/services/skill_import_temp.py|94|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|84|路径遍历|applications/wrq/agent/services/skill_import_temp.py|100|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|85|路径遍历|applications/wrq/agent/services/skill_import_temp.py|105|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|86|路径遍历|applications/wrq/agent/services/skill_import_temp.py|105|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|87|路径遍历|applications/wrq/agent/services/skill_import_temp.py|105|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|88|路径遍历|applications/wrq/agent/services/skill_import_temp.py|149|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|89|路径遍历|applications/wrq/agent/services/skill_import_temp.py|211|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|90|路径遍历|applications/zhaoyunlong/sandbox/call_online_debug.py|79|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|91|路径遍历|applications/zhaoyunlong/sandbox/call_online_debug.py|159|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|92|路径遍历|applications/zhaoyunlong/sandbox/call_online_debug.py|160|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|93|路径遍历|applications/zhaoyunlong/sandbox/call_online_debug.py|253|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|94|路径遍历|applications/chat/sandbox/run.py / applications/zhaoyunlong/sandbox/online-debug-skill/run.py|78|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|95|路径遍历|applications/zhaoyunlong/services/online_debug_service.py|96|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|96|路径遍历|examples/migrate_knowledge_names.py|12|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|97|路径遍历|examples/migrate_skill_names.py|13|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|98|路径遍历|services/convert_to_md.py|135|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|99|路径遍历|services/convert_to_md.py|136|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|100|路径遍历|services/docker_paths.py|11|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|101|路径遍历|tests/test_skill_creator_workflow.py|146|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|102|路径遍历|tests/test_skill_creator_workflow.py|181|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|103|路径遍历|tests/test_skill_creator_workflow.py|330|已加固/已有边界，需复扫逐条确认|按入口核实：Creator 使用受限相对路径、权限和哈希；Office ZIP 新增统一路径/符号链接/数量/解压上限；评测技能名和临时命令目录新增约束；CLI 显式选择输入输出不等于远程任意路径；导入临时目录有ID、根目录和所有者校验；完整复扫前不宣称该类别全部消警。|
|104|agent应用配置|README.md / applications/chat/README.md / applications/wrq/README.md / applications/wrq/knowledge_base/README.md / applications/zhaoyunlong/sandbox/README.md / deploy/README.md|14|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|105|agent应用配置|applications/knowledge_base/rag/vlm.py|70|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|106|agent应用配置|applications/knowledge_base/rag/vlm.py|99|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|107|agent应用配置|.env.example / deploy/.env.example|50|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|108|agent应用配置|README.md / applications/chat/README.md / applications/wrq/README.md / applications/wrq/knowledge_base/README.md / applications/zhaoyunlong/sandbox/README.md / deploy/README.md|46|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|109|agent应用配置|deploy/ccr/entrypoint.cjs|30|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|110|agent应用配置|deploy/docker-compose.yml|34|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|111|agent应用配置|deploy/docker-compose.yml|37|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|112|agent应用配置|deploy/docker-compose.yml|41|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
|113|agent应用配置|deploy/docker-compose.yml|57|已加固/版本已变化，需复扫逐条确认|VLM 和数据库 TLS 已恢复证书/主机名校验；模型网关密钥来自部署环境；管理端默认仅回环发布；Agent 仅在资源受限容器执行。文档/环境模板命中需复扫跟踪数据流，不能仅按行号删除功能。|
