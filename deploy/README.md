# 智能测试平台 UAT 离线部署

交付包适用于 Linux amd64。完整离线部署需要前后端应用、CCR、MySQL 8.0、Redis 7.4、Milvus 2.6.4、etcd、MinIO 和 Gotenberg/LibreOffice 镜像。etcd 和 MinIO 分别提供 Milvus 的元数据和对象存储。

在安装了 Docker Engine 和 Compose v2 的主机上进入交付目录：

```sh
sha256sum -c SHA256SUMS
docker load -i keenrobot-platform-full-uat.tar
test -f .env || cp .env.example .env
chmod 600 .env
```

用模板部署时，填写 `INTRANET_MODEL_API_KEY`，并用 `openssl rand -hex 32` 为各服务生成独立密钥和密码，包括 `CHAT_CCR_API_KEY` 和 `CCR_WEB_AUTH_TOKEN`。按需设置 `VLM_API_BASE`、`VLM_API_KEY` 和 `VLM_MODEL` 以启用图片模型。正式应用目录启用时，将 `APPLICATION_CATALOG_MODE` 改为 `remote` 并填写地址。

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

升级 CS 账号白名单功能时，先在 UAT 应用库执行 [建表 SQL](../docs/migrations/20261204-cs-account-allowlist.sql)，按脚本示例加入获准的 CS 工号，再启动新版后端。名单为空时会拒绝所有 `CS` 开头账号的注册、登录和已登录会话请求。账号匹配忽略大小写和首尾空格，名单中的工号按大写保存。

交付包包含新建数据库所需的表结构与基础字典。现有 UAT 业务数据、知识库文件和向量索引若需要迁移，请另行备份和恢复。

Word（DOCX）转 PDF 服务随 Compose 启动，默认地址为 `http://document-preview:3000`，仅后端可从 Compose 内部网络访问。产出物中的 DOCX 段落编辑、XLSX 预览和单元格编辑、文本与代码编辑，以及 PDF.js 预览脚本和资源已随应用镜像提供，浏览器无需访问外部 CDN。

## CCR 模型网关

悬浮对话和在线调试容器都使用 OpenAI Agents SDK，通过 CCR 的 `http://ccr:3456/v1/chat/completions` 调用模型，并从 `/v1/models` 获取模型列表。离线包需包含 `keenrobot-ccr:3.1.3-20261119`。如需使用其他已导入的 CCR 镜像，设置部署 `.env` 中的 `CCR_IMAGE`。

管理页默认地址为 `http://部署机内网IP:3458/?ccr_web_token=<CCR_WEB_AUTH_TOKEN>`。在管理页配置供应商、模型和故障转移，并查看请求日志。应用连接用的 Bearer API 密钥通过 `CHAT_CCR_API_KEY` 配置，需与 CCR 中为平台设置的密钥匹配。

CCR 初次启动时使用 `INTRANET_OPENAI_BASE_URL`、`INTRANET_CHAT_MODEL` 和 `INTRANET_MODEL_API_KEY` 建立默认路由。后续保存在 `${DATABASE_DATA_ROOT}/ccr` 的供应商、路由等配置会继续使用。历史会话的模型 ID 若与 CCR 发布的 ID 不同，可用 `CHAT_MODEL_REGISTRY` 配置映射。配置方法见 [悬浮对话台模型配置](../applications/chat/README.md#模型配置)。

本版技能描述保存取消 1024 字符限制。已有数据库先执行 `docs/migrations/20261119-skill-description-longtext.sql`，将 `keenrobot_skill_forms.description` 扩展为 LONGTEXT。脚本可重复执行，原描述保留。资源使用说明在新建、保存和调试提交时必填。

知识库的文本模型和向量嵌入直接使用 `INTRANET_OPENAI_BASE_URL`，重排使用该地址下的 `/rerank`。默认网关是 `http://10.240.192.142:30003/v1`，默认模型分别为 `deepseek-v4-flash-local-thinkl`、`bge-m3` 和 `bge-rerank-v2-m3`。

仅升级代码时，在打包机使用 `docker save -o keenrobot-platform-code.tar keenrobot-platform:<新标签>` 导出前后端应用镜像。部署机加载该 tar 后，将 `.env` 的 `PLATFORM_IMAGE` 改为新标签，然后在交付目录运行：

```sh
docker compose up -d --no-deps backend web knowledge-parse knowledge-delete scheduler
```

新启动的 Skill 沙箱也使用该应用镜像标签。从其他网关迁回 CCR 时，先更新部署配置、确认平台 API 密钥，再运行 `docker compose up -d ccr`。随后按上面的命令重建应用容器。
