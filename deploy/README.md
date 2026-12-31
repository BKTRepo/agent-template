# 智能测试平台 UAT 离线部署

交付包适用于 Linux amd64。一个 tar 内含八个独立镜像：前后端应用、CCR 3.1.3、MySQL 8.0、Redis 7.4、Milvus 2.6.4、etcd、MinIO 和 Gotenberg/LibreOffice。etcd 和 MinIO 分别提供 Milvus 的元数据和对象存储。

在安装了 Docker Engine 和 Compose v2 的主机上进入交付目录：

```sh
sha256sum -c SHA256SUMS
docker load -i keenrobot-platform-full-uat.tar
test -f .env || cp .env.example .env
chmod 600 .env
```

本机交付的 `.env` 已配置内网模型网关及平台、数据库、CCR 的凭据。按需设置 `VLM_API_BASE`、`VLM_API_KEY` 和 `VLM_MODEL` 以启用图片模型。重新用模板部署时，填写 `INTRANET_MODEL_API_KEY`，并用 `openssl rand -hex 32` 为平台和 CCR 的各个密钥或密码分别生成随机值。正式应用目录启用时，将 `APPLICATION_CATALOG_MODE` 改为 `remote` 并填写地址。

```sh
docker compose config --quiet
docker compose up -d
docker compose ps -a
```

`database-init` 首次启动会在自带的空 MySQL 中创建平台表、字典和初始管理员。它执行完显示退出码 0。默认用 `.env` 中的管理员账号登录，前端访问主机的 3000 端口。数据库和向量服务通过 Compose 内部网络连接。应用文件使用 `PLATFORM_DATA_DIR` 指定的 Docker 宿主机目录。

内网客户端通过部署机的 TCP 3308 连接 MySQL，容器内仍使用 `mysql:3306`。连接账号、密码和库名取自 `.env` 的 `DATABASE_USERNAME`、`DATABASE_PASSWORD` 和 `DATABASE_NAME`。

所有持久化数据默认位于 Docker 宿主机的 `/zdhgj/keenrobo`。应用文件使用 `PLATFORM_DATA_DIR=/zdhgj/keenrobo/app`，数据库和存储使用 `DATABASE_DATA_ROOT=/zdhgj/keenrobo` 下的 `mysql`、`redis`、`milvus`、`etcd`、`minio` 和 `chroma` 子目录。部署时确保 Docker 可以创建和读写这些目录。常规停机使用 `docker compose down`，数据保留在宿主机目录。

已用旧版 Compose 部署的实例，先停机并迁移数据。应用文件的旧默认目录为 `/srv/keenrobot/data`，早期版本的 Chroma 位于该目录下的 `chroma` 子目录。直接切换配置会使用新目录中的数据。

悬浮窗原始产出物和用例分组缓存保存在 `PLATFORM_DATA_DIR` 下的 `chat-results`。旧版后端如果尚未挂载该目录，先停止后端，并在重建前从原容器的 `/app/applications/chat/chat_results` 复制完整目录内容到宿主机的 `chat-results`。

已有数据库升级技能资源上传功能时，先执行 [上传人范围的唯一索引迁移](../docs/migrations/20261117-skill-upload-owner-dedup.sql)，再启动新版后端。迁移保留现有资源编号和技能绑定，可重复执行。

升级悬浮窗和在线调试的模型链路记录时，先在已有 MySQL 应用库执行 [任务模型链路迁移](../docs/migrations/20261217-task-model-routing.sql)，再启动新版后端。脚本可重复执行，最后应列出两张表各 5 个字段。新库按当前模型初始化即可。参见[运行中任务查询](../applications/chat/README.md#运行中任务查询)。

升级 CS 账号白名单功能时，先在 UAT 应用库执行 [建表 SQL](../docs/migrations/20261204-cs-account-allowlist.sql)，按脚本示例加入获准的 CS 工号，再启动新版后端。名单为空时会拒绝所有 `CS` 开头账号的注册、登录和已登录会话请求。账号匹配忽略大小写和首尾空格，名单中的工号按大写保存。

交付包包含新建数据库所需的表结构与基础字典。现有 UAT 业务数据、知识库文件和向量索引若需要迁移，请另行备份和恢复。

Word（DOCX）转 PDF 服务随 Compose 启动，默认地址为 `http://document-preview:3000`，仅后端可从 Compose 内部网络访问。产出物中的 DOCX 段落编辑、XLSX 预览和单元格编辑、文本与代码编辑，以及 PDF.js 预览脚本和资源已随应用镜像提供，浏览器无需访问外部 CDN。

悬浮对话和在线调试使用 OpenAI Agents SDK。部署支持动态切换的版本后，可在宿主机写入 `${PLATFORM_DATA_DIR}/model_route.conf`，后端通过现有挂载读取 `/data/model_route.conf`。以下命令使用默认部署目录，按需选择其中一条。

```bash
# CCR 优先
echo ccr > /zdhgj/keenrobo/app/model_route.conf
# 直连优先
echo direct > /zdhgj/keenrobo/app/model_route.conf
# 恢复环境配置
echo > /zdhgj/keenrobo/app/model_route.conf
```

修改文件后，新任务按新顺序调用。在线调试和自动选模的悬浮窗任务在延迟重试时也会重新读取优先级，无需重启后端。文件缺失、空白、不可读或内容无效时使用后端容器启动时的 `CHAT_MODEL_ROUTE_PRIORITY`，默认值为 `direct`。切换条件见[模型配置](../applications/chat/README.md#模型配置)。

浏览器访问 `http://部署机内网IP:3458/?ccr_web_token=<CCR_WEB_AUTH_TOKEN>` 打开 CCR 管理页。3456 仅在容器网络内提供服务。CCR 的配置和界面修改保存在 `/zdhgj/keenrobo/ccr`。首次启动会从 `.env` 初始化模型源及凭据。已有部署变更上游时需同时更新 CCR 管理页面和 `.env`，使知识库和 CCR 使用同一配置。

CCR 使用 `keenrobot-ccr:3.1.3-20261119`，通过 `CCR_REQUEST_LOGS_ENABLED=true` 开启请求日志。SQLite 请求日志、正文和跟踪文件位于容器 `/data/.claude-code-router/app-data`，映射到宿主机 `${DATABASE_DATA_ROOT:-/zdhgj/keenrobo}/ccr/.claude-code-router/app-data`。已有 `/data` 根挂载也覆盖这个目录。入口会为已有配置启用请求日志，保留管理页面配置的上游模型和路由。容器重建后继续读取相同宿主机目录。

本版技能描述保存取消 1024 字符限制。已有数据库先执行 `docs/migrations/20261119-skill-description-longtext.sql`，将 `keenrobot_skill_forms.description` 扩展为 LONGTEXT。脚本可重复执行，原描述保留。资源使用说明在新建、保存和调试提交时必填。

知识库的文本模型和向量嵌入直接使用 `INTRANET_OPENAI_BASE_URL`，重排使用该地址下的 `/rerank`。默认网关是 `http://10.240.192.142:30003/v1`，默认模型分别为 `deepseek-v4-flash-local-thinkl`、`bge-m3` 和 `bge-rerank-v2-m3`。

仅升级代码时，在打包机使用 `docker save -o keenrobot-platform-code.tar keenrobot-platform:<新标签>` 导出前后端应用镜像。部署机加载该 tar 后，将 `.env` 的 `PLATFORM_IMAGE` 改为新标签，然后在交付目录运行：

```sh
docker compose up -d --no-deps backend web knowledge-parse knowledge-delete scheduler
```

新启动的 Skill 沙箱也使用该应用镜像标签。数据库、文档转换和 CCR 沿用原有镜像及数据目录。


## 发版时保留运行中的沙箱

首次部署支持接管的版本前，建议等旧版任务结束。新版创建的悬浮窗和在线调试任务可在同一台 Docker 宿主机上跨后端重启继续执行。更换镜像后保留 Compose 项目名、后端 hostname、数据目录挂载、沙箱网络和数据库。只更新应用服务，例如在更新 `PLATFORM_IMAGE` 后执行以下命令。

```bash
docker compose up -d --no-deps backend web
```

已经启动的沙箱继续使用原镜像。新后端启动后立即扫描，每 5 秒再检查一次，按原任务编号接管运行中的容器，或读取已退出容器的结果。多进程通过共享目录的排他文件锁协调，挂载需要支持文件锁和原子重命名。前端会自动重连，短暂断开时无需重复提交。

接管依赖 Docker 保留的容器及日志、`/data/output/datagram/chat_work`、`/data/output/datagram/chat_diagnostics`、`/data/debug/.jobs` 和 `/data/debug/.work`。发版时请保留这些目录和 `floating-chat-*`、`online-debug-*` 容器，包括尚未归档的已退出容器。可在宿主机查看待接管容器。

```bash
docker ps -a --filter label=keenrobot.session --format '{{.Names}} {{.Status}}'
```

接管仅覆盖应用进程替换。宿主机重启、Docker 清理、切换数据卷或上游服务中断仍可能影响执行。任务原有超时和知识库授权期限继续生效。
