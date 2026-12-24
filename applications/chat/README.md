# 悬浮对话台后端

本模块使用独立的 `chat_*` 表。新环境按项目原有的 `aerich init-db` 流程，根据当前模型初始化表。临时附件不需要新增表。

新建会话同时使用 MySQL 和 JSONL：MySQL 的 `chat_conversations` 保存会话索引及文件相对路径，`chat_messages` 只保存消息 ID、角色、未读状态和时间；消息正文与上下文摘要只保存于 JSONL。任务、评价和统计数据仍保存在数据库中。JSONL 不包含 SDK 工具执行全过程。默认文件位置为 `applications/chat/chat_history/{user_id}/{conversation_id}.jsonl`，可通过 `CHAT_HISTORY_DIR` 指向共享存储；多进程须共享该目录，文件系统须支持跨进程锁和原子替换。清空后文件更新为新代次，删除后删除文件；旧数据库正文不会自动迁移。JSONL 不提交 Git，必须与 MySQL 一起备份：文件丢失后正文无法从 MySQL 恢复。历史正文搜索需要扫描对应用户的 JSONL 文件。

UAT 同时保留原知识库问答 `/chat/stream`、`/chat/resume-query`、`/chat/get-query-detail` 及其旧会话依赖，与本模块的 `/chat/conversation/*`、`/chat/send` 分开注册。资产与产出物继续使用 `/api/assets/*`、`/assistant/artifacts/*`。完整本地启动入口也复用本模块清理循环，启动不自动建表。

## 历史文件保护与恢复

后台每 5 分钟同步已有文件。数据库查不到对应会话时，保留文件并记录用户和会话 ID。巡检不会凭删除状态移除文件。用户主动删除一条或全部会话后，系统核对已删除状态和清理任务对应的代次，再删除文件。删除失败由后台清理任务重试。清空当前会话会保留新代次，旧清理任务不能删除新代次的文件。

如果多个会话同时显示正文不可用，先核对后端容器的 `/data` 是否挂载到预期的 `PLATFORM_DATA_DIR`，再按 `chat_conversations.history_path` 检查 `/data/chat-history` 下的文件和读取权限。不要创建空文件或清空会话。确认文件确实丢失后，从与数据库匹配的备份恢复原 JSONL，核对所属用户、会话 ID、代次及消息 ID 后重新加载。

## 模型配置

后端为每个新沙箱、会话标题和健康探测读取 `/data/model_route.conf`。文件中的 `direct` 或 `ccr` 优先于 `CHAT_MODEL_ROUTE_PRIORITY`。文件缺失、空白、不可读或内容无效时采用环境配置。任务正常执行时沿用当前链路。自动模式在延迟重试时重新读取优先级。宿主机操作见[部署说明](../../deploy/README.md)。

悬浮对话台与开发者中心在线调试都用 OpenAI Agents SDK。`CHAT_MODEL_ROUTE_PRIORITY=direct` 表示直连优先（默认），`CHAT_MODEL_ROUTE_PRIORITY=ccr` 表示 CCR 优先。直连地址和密钥优先取 `CHAT_DIRECT_BASE_URL`、`CHAT_DIRECT_API_KEY`，缺省时复用 `INTRANET_OPENAI_BASE_URL`、`INTRANET_MODEL_API_KEY`。容器可用 `CHAT_DIRECT_SANDBOX_BASE_URL` 覆盖直连地址。

CCR 使用 `CHAT_CCR_BASE_URL` 和 `CHAT_CCR_API_KEY`。沙箱地址可用 `CHAT_CCR_SANDBOX_BASE_URL` 覆盖。CCR 支持 `bearer`、`api_key`（`x-api-key`）和 `none` 三种鉴权，默认使用 `bearer`。地址均填到 `/v1` 或服务根路径。后台和沙箱容器均需能访问相应地址。

直连先按当前条目的 `direct_model` 顺序尝试，再按清单顺序尝试其他模型，重复的实际模型名只试一次。连接失败、读取超时、部分服务端错误或明确的单模型不可用会触发切换。直连候选用尽或遇到鉴权失败、账户额度不足、未标明模型范围的 429 时，交给尚未尝试过的 CCR。CCR 遇到连接失败、读取超时或 502、503、504 时，切到尚未尝试的直连候选。参数格式类 400 保留原错误。

当前请求已开始输出后发生中断时，转入延迟重试。工具调用必须等流正常结束且参数为有效的 JSON 对象后才会执行。只重发出错的模型请求，保留此前已完成的工具结果、澄清回答和工作目录，撤回中断请求的半截正文。

### 悬浮窗自动重试

任务创建后，选模失败、模型限额、超时、断流、响应为空和工具参数 JSON 无效等错误共用三次重试机会，依次等待 30、60、90 秒。等待时间不占用沙箱执行时限。重试沿用同一任务和回复，状态保持 `running`，不触发未读提醒。用户停止、清空会话、澄清超时和沙箱总执行时限到期时终止。普通问答允许没有交付文件。

发送或手动重新生成时将本次是否自动选模写入请求快照。自动模式每次等待后读取当前健康状态、负载和路由优先级，优先使用本任务尚未失败的模型与链路组合。图片模型只重选支持图片的模型。无可用候选时跳过本次请求。手动模式每次从指定模型的原始配置开始。两种模式都保留单次请求内的故障转移。

`chat_diagnostics/<任务ID>/events.jsonl` 中的 `model_retry` 记录重试原因及等待秒数，`model_reselect` 记录候选模型，`model_fallback` 记录实际切换。只有最终失败才将脱敏详情和重试记录写入 `chat_tasks.error`，页面仅显示最终原因对应的提示。

日常推理读取超时由 `AGENT_MODEL_READ_TIMEOUT_SECONDS` 控制，默认 900 秒。连接超时为 5 秒。

默认从 CCR 的 `/v1/models` 读取模型。动态发现的 CCR 模型在直连时使用去掉供应商前缀的模型名。CCR 不可达时，模型列表使用上次成功获取的内容，并可用 `INTRANET_CHAT_MODEL` 提供冷启动的默认模型。如果模型真实名称与 CCR 别名不同，或者需要在 CCR 冷启动失败时继续使用指定模型，请配置固定映射：

```dotenv
CHAT_MODEL_REGISTRY='[{"id":"bosc-local/qwen","name":"Qwen","ccr_model":"bosc-local/qwen","direct_model":["Qwen3.8-27B","deepseek-flash"]}]'
CHAT_DEFAULT_MODEL=bosc-local/qwen
```

`id` 是平台保存的模型标识，`ccr_model` 是 CCR 接受的模型名。`direct_model` 可填写单个直连模型名，也可填写按尝试顺序排列的模型名数组。数组中的模型可仅供直连使用，平台模型菜单仍以条目的 `id` 为准。固定清单中的条目未填写 `direct_model` 时，与 `INTRANET_CHAT_MODEL` 匹配的 CCR 模型名可以用作直连名。

可用 `CHAT_VISION_MODEL_IDS` 指定能接收图片的模型 id，多项以逗号分隔。选择图片模型时，仅从同样标记为支持图片的条目选取直连候选，请确认这些条目中的每个 `direct_model` 都支持图片输入。

`AGENT_MAX_TURNS` 可覆盖单次 Agent 运行的轮数上限，默认 100 轮，包含工具返回后继续请求模型的轮次。`AGENT_MAX_OUTPUT_TOKENS` 可覆盖单次模型调用的输出上限，代码默认 120000，实际可用上限取决于模型服务和网关。

### 健康检测与自动选模

查询健康状态、悬浮窗自动发送和在线调试都会读取健康缓存。缓存缺失或过期时后台异步刷新，当前请求不等待探测。首次查询返回 `checking`，过期结果带 `stale: true`，前端可在 `refreshing: true` 时稍后重新查询。`checked_at` 是 UTC 检测时间。正常和异常结果默认分别缓存 60 秒和 30 秒，可通过 `CHAT_MODEL_HEALTH_TTL_SECONDS` 和 `CHAT_MODEL_HEALTH_FAILURE_TTL_SECONDS` 调整。

每次探测仅向目标发送一次非流式 `Hi`，输出上限 32 token，读取超时 6 秒，总时限 15 秒。直连优先且已配置直连时只测该条目的首个直连映射，缺少映射时标为未配置。CCR 优先时只向 CCR 请求该条目。平台探测不重试、不换模型、不切链路。CCR 内部的上游路由仍由网关管理。正式任务保留故障转移。

自动选模优先选择健康缓存有效且在途任务最少的模型，任务数相同时选择探测耗时最短的模型。没有有效健康结果时，在待检测或过期的候选中按任务数选择，同负载时优先默认模型，再按清单顺序选择。没有候选时返回不可用。手动指定模型时跳过自动选模。重新生成读取当前会话已保存的模型设置，选择“自动”时重新选模，原任务的模型记录保持不变。

悬浮窗与在线调试通过 Redis 共享健康结果和任务数。按当前选定的平台模型 ID 计数。自动重选时转移占位，单轮故障转移不改变占位。自动选择时即占位，执行期间每 30 秒续期，结束时释放，异常退出后最长约 90 秒自动过期。Redis 不可用时退回进程内缓存和计数。

要求部署环境具备 Docker、包含 OpenAI Agents SDK 的沙箱镜像和可访问的模型网关。本地默认使用 `test-case-sandbox:openai-agents-local`，可通过 `ZHAOYUNLONG_SANDBOX_IMAGE` 指定其他镜像。知识库检索使用现有 Milvus 与 embedding 配置，并要求安装项目的 `pymilvus` 依赖。容器目录、产物目录必须在运行本任务的机器上可访问；多机器部署应配置共享产物存储。当前异常任务回收由同一机器上的后台循环处理，并非跨机器调度器。

生成的产物保存到 `applications/chat/chat_results/conversations/{conversation_id}/{generation}/{task_id}/`，服务进程需要对该目录有写入权限。产物文件不提交到 Git。

同一会话继续修改历史产物时，旧文件从 `/input/previous-artifacts/` 只读挂载。在共享目录部署下，后端确认两条路径指向同一份已归档文件后，会为本来不可读的 root 归档文件授予沙箱组 `65534` 的读取权限。新文件仍写入本轮的 `/output`。

## 运行中任务查询

已有数据库先执行[任务模型链路迁移](../../docs/migrations/20261217-task-model-routing.sql)。悬浮窗和在线调试在准备沙箱时写入首选链路，每次 SDK 切换时更新，任务结束后保留最后一次记录。

```sql
SELECT id, status, model, model_route, actual_model, fallback_count, fallback_reason
FROM chat_tasks
WHERE status IN ('running', 'waiting_input') ORDER BY id DESC;

SELECT run_id, status, model, model_route, actual_model, fallback_count, fallback_reason
FROM keenrobot_online_debug_runs
WHERE status = 'running' ORDER BY id DESC;
```

- `model` 保存平台最初选中的模型 ID。切换后仍保留原值。
- `model_route` 为 `direct`（直连）或 `ccr`（网关）。`actual_model` 是 SDK 向这条链路发送的模型名。CCR 内部最终选择的上游模型需查看 CCR 日志。
- `fallback_count` 从 0 开始，直连模型间切换、直连与 CCR 互切都计数。未切换的失败请求、CCR 内部重试和健康探测不计数。`fallback_reason` 只保留最近一次切换的脱敏原因。
- 历史任务和未进入模型路由阶段的任务，新增字段可为空。查询已结束的任务时改用 `id` 或 `run_id` 筛选。

## 技能执行与依赖源

每次对话执行使用一次性 Docker 容器。运行用户为 `65534`，根文件系统、会话输入和已发布技能资源为只读，容器使用独立的临时工作目录 `/work`，将最终交付文件写入本次任务专用的 `/output`。容器受 CPU、内存、进程数和执行时限约束。`CHAT_SANDBOX_TIMEOUT_SECONDS` 默认为 7200 秒（2 小时）。任务结束后清理容器和临时文件。

悬浮窗可通过 `AskUserQuestion` 询问澄清问题。当前问题及回答在数据库中维护，可在页面刷新后恢复，等待期间暂停任务执行计时。模型及网关都需支持工具调用。

平台会收集 `/output` 及其子目录中的普通文件，整次任务最多 20 个文件，单个文件不超过 20 MB。交付清单 `/output/_artifacts.json` 的 `file_name` 使用相对于 `/output` 的路径，例如 `项目名/测试用例.xlsx`。中间文件保存在 `/work`。

在部署的 `.env` 中填写 `CHAT_PIP_INDEX_URL` 和 `CHAT_NPM_REGISTRY`。两者分别传入对话容器作为 `PIP_INDEX_URL` 和 `NPM_CONFIG_REGISTRY`。pip 源应使用 PyPI Simple API 地址，例如 `https://pypi.intranet.example/simple`。npm 源使用仓库地址，例如 `https://npm.intranet.example/`。省略时使用包管理器默认配置。使用经批准的 HTTP pip 源时，可以另外通过 `CHAT_PIP_TRUSTED_HOST` 填写该源的主机名或 `主机名:端口`。请使用 Docker 对话网络可访问且无需在 URL 中保存密码的地址。

更新应用镜像并重建后端后，新任务可以直接在 `/work` 执行 `pip install 包名` 或 `npm install 包名`。Python 用户安装目录为 `/work/python-user`，npm 包默认安装到 `/work/node_modules`，全局 npm 包位于 `/work/npm-global`。安装内容随本次容器清理。复用自定义对话容器镜像时，该镜像也需要包含 Python、pip、Node.js 和 npm。

## 接口

所有接口都要求 `token` 请求头，GET 业务参数在查询字符串，POST 业务参数在 JSON 请求体。

| 方法和路径 | 参数 | 用途 |
| --- | --- | --- |
| POST `/chat/conversation/create` | `title`，可选 | 创建会话。 |
| GET `/chat/conversation/list` | `search`、`favorite`、`offset`、`limit` | 查询历史和收藏，搜索标题或当前代次消息。会话文件缺失或损坏时仍可按标题找到该会话，其他会话的正文搜索不受影响。 |
| GET `/chat/conversation/detail` | `conversation_id` | 查询会话及已加载资源。 |
| GET `/chat/message/list` | `conversation_id`、`before_id`、`limit` | 分页查询消息。正文不可读时返回 HTTP 200 和顶层 `history_unavailable: true`，保留当前代次的消息索引、任务状态及产物引用。 |
| POST `/chat/conversation/rename` | `conversation_id`、`title` | 修改名称。 |
| POST `/chat/conversation/favorite` | `conversation_id`、`favorite` | 收藏或取消收藏。 |
| POST `/chat/conversation/resources` | `conversation_id`、`skills`、`knowledge_bases`、`model` | 保存当前会话资源选择。 |
| POST `/chat/conversation/read` | `conversation_id` | 将本会话 AI 消息标记已读。 |
| POST `/chat/conversation/clear` | `conversation_id` | 清空当前代次并异步清理。 |
| POST `/chat/conversation/delete` | `conversation_id` | 删除一条会话。 |
| POST `/chat/conversation/delete-all` | 无 | 删除当前用户全部会话。 |
| GET `/chat/models` | 无 | 获取模型标识 `name` 和展示名 `display_name`。 |
| GET `/chat/models/health` | 无 | 读取健康缓存；首次或过期时后台探测并返回检测中或标记过期的上次结果。 |
| POST `/chat/send` | JSON：`conversation_id`、`content`、可选 `model` | 发送纯文本消息。 |
| POST `/chat/send-with-files` | multipart：`conversation_id`、`content`、可选 `model`、`files`（多文件） | 发送消息和本次任务临时附件，允许只发附件。 |
| GET `/chat/task` | `task_id` | 查询任务状态、当前回复和完成耗时。 |
| GET `/chat/events` | `task_id` | SSE 返回任务状态及目前完整回复；前端按返回内容替换，不要拼接。 |
| POST `/chat/clarification` | `task_id`、`request_id`、`answers` | 回答当前用户任务的澄清问题；问题内容由任务状态的 `clarification` 返回。 |
| POST `/chat/stop` | `task_id` | 停止生成。 |
| POST `/chat/retry` | `task_id` | 按会话当前模型设置重新生成，保留旧回复并复用有效期内的原附件。 |
| POST `/chat/retry-with-files` | multipart：`task_id`、`files`（多文件） | 补传附件后按会话当前模型设置重新生成。 |
| POST `/chat/feedback` | `message_id`、`rating`、可选 `reason` | 点赞或点踩。 |
| POST `/chat/artifact/count-retry` | `artifact_id` | 对仍保留的文件重新发起统计。 |
| GET `/chat/statistics` | 可选 `skill_id` | 查询悬浮窗技能调用和全局产物数量。 |
| GET `/chat/statistics/count-failures` | 可选 `limit` | 管理员查看产物计数失败原因。 |

流式接口需要能设置 `token` 请求头的客户端，例如使用 `fetch` 读取流；浏览器原生 `EventSource` 无法自定义这个请求头。

会话响应中的 `activity_time` 取当前代次最后一条消息的创建时间。当前代次没有消息时使用会话的 `created_time`。历史会话、收藏和搜索列表按 `activity_time` 由新到旧排列，收藏、取消收藏、改标题和调整资源均不改变该时间。发送和重试接口在新消息入库后返回 `activity_time`，客户端可立即更新该会话的显示时间和位置。

附件支持 PDF、DOCX、XLSX、TXT、Markdown、JSON、CSV、Python、JavaScript、SQL、Shell、PNG 和 JPEG。单文件最多 20 MB，每次消息最多 10 个附件、合计最多 100 MB。临时附件在任务结束后最多保留 24 小时，清空或删除会话时随旧会话数据清理。临时附件保存在接收请求的机器上，对应任务也由该机器执行。

同一会话继续追问或修改产物时，按任务由新到旧检查最近 50 个历史附件。当前服务节点上仍有效的原件只读挂载到沙箱，由模型按需读取，无需复制文件或续期。模型需要失效的原件时会提示重新上传。历史附件以会话当前代次为边界。

单独重试任务时，若原附件过期、缺失或不在当前服务节点，返回“附件已失效，请重新上传”；也可通过 `/chat/retry-with-files` 重新上传。每次重新生成产生独立附件副本，并在该次任务结束后重新计算保留时间。实际图片理解能力取决于模型及网关。

临时附件目录为 `applications/chat/chat_uploads/`，部署容器将其映射到宿主机 `${PLATFORM_DATA_DIR}/chat-uploads/`。旧目录的临时附件不会自动迁移。

## 流式正文刷新

悬浮窗正文按约 250 毫秒批量写入会话文件，即使没有后续模型文字，也会定时刷新尾段。普通对话与 Skill Creator 共用该机制；发布两种澄清问题之前先刷新已收到的正文，用户回答后继续原任务。结束、异常时保留有效尾段；停止或会话代次改变后不补写旧内容。流式接口仍按原约 500 毫秒检测变化，不新增接口、数据库字段或模型配置。

刷新专项回归：`python -m unittest tests.test_chat_stream_flush`。测试使用隔离 SQLite、临时会话文件与模拟流，覆盖普通澄清、Creator 持久化问题及回答确认、无新文字时的尾段刷新、结束/异常、取消和清空代次，不连接模型或生产数据库。

## 统计和清理

容器调用技能工具时，服务端先持久化调用记录再确认派发。测试用例 Excel 继续按可识别工作表中的案例数统计，跨表重复编号各自计数，标准表的案例 ID 为空时沿用序号。其他 Excel 每张表跳过第一个非空行作为表头，汇总剩余非空行。支持 `.xlsx`、`.xls`、`.xlsm`、`.xlsb`、`.xltx` 和 `.xltm`，其余文件按份计数。任务和文件保存成功后才入统计。失败会重试并记录原因。

历史 Excel 可执行 `python -m applications.wrq.migrations.recount_test_case_artifacts` 预览重算，添加 `--apply` 按产物唯一编号更新总览和趋势使用的统计值。原文件已清理的记录保留原统计值。

清空后旧代次立即不可见。运行中的容器退出后，后台清理旧文件；任务退出或文件清理失败时保留清理状态供重试。会话内容不会重复写入悬浮窗接口的审计请求及响应正文。

较早历史在容器内分批压缩，最近消息保持原文；当前预算按字符数控制，实际模型窗口由行内网关配置决定，尚不是精确的模型 tokenizer 预算。
