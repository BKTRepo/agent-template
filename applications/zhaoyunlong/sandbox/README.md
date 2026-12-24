# 开发者中心在线调试沙箱

在线调试不使用 Celery：接口先在 MySQL 创建任务记录并返回 `run_id`，同一后端进程中的后台任务再同步执行 Docker 沙箱和模型。前端关闭弹窗不会取消任务；再次打开时可按 `skill_id` 查询最近一条任务。

生成成功后的结果文件保存在：

```text
applications/zhaoyunlong/sandbox_results/
└── runs/
    └── {run_id}/
        ├── metadata.json
        ├── Skill 自主命名的结果文件.xlsx
        ├── Skill 自主命名的结果文件.docx
        └── ...
```

结果内容、数量、文件名和格式均由接口传入的 Skill 决定。当前支持 `.txt`、`.md`、`.json`、`.csv`、`.xlsx`、`.docx`、`.pdf`，最多 20 个文件。容器、上传内容和中间产物会清理。最终文件、`metadata.json` 和诊断文件默认保留 24 小时，可用 `ZHAOYUNLONG_DEBUG_RESULT_RETENTION_SECONDS` 配置为 1 小时至 7 天。每天北京时间凌晨 3 点按 `run_id` 清理过期文件，创建任务和读取结果文档时也会执行兜底清理。`keenrobot_online_debug_runs` 表中的成功和失败记录长期保留，`expires_at` 仅表示文件有效期。

## 产物校验与补救

优先让 Skill 使用绝对路径写入 `/output`。工具的工作目录为 `/tmp`，其中的文件不会自动发布。平台递归收集 `/output` 及其子目录中的非空普通文件，跳过链接、隐藏目录、隐藏文件、Office 临时文件和保留的 `metadata.json`、`_artifacts.json`。归档后按原文件名下载。同名文件依次加 `_2`、`_3` 等后缀，避开已有名称。全部目录合计最多 20 个文件，单个不超过 20 MB，总计不超过 100 MB。

在线调试按 `run_id` 最多自动重试三次，每次分别等待 30、60、90 秒。首次执行不等待。直连和 CCR 保持原有的路由及故障转移规则。模型限额、超时、意外断流、工具参数 JSON 无效、文件未生成、文件超限和知识检索失败等共用这三次机会。悬浮窗的模型调用也采用相同重试间隔，详见[悬浮窗自动重试](../../chat/README.md#悬浮窗自动重试)。

等待结束后，沙箱通过 stdout 通知后端重新选模。后端读取当前路由优先级和模型健康缓存，过滤繁忙、不可用及未配置的模型，同一健康等级优先选择本任务未失败过的组合，再按负载、延迟选模。后端通过只读挂载的 `/input/retry-route-N.json` 下发模型名和优先级，地址和密钥仍用沙箱启动时的配置。没有可用模型时跳过本次请求，剩余轮次继续等待。若后端未能返回选模结果，沙箱用最近一次的候选列表重建故障转移链。重选只影响当前任务。

模型请求失败时只重发当前一步。平台检查流式结束标记与工具参数，丢弃不完整的响应。缺少合格文件或检索证据时在原沙箱内补救。容器退出或超时后重建沙箱，沿用原任务编号和剩余重试次数。设置容器执行时限时，后台重试的等待时间单独计算。已归档的结果只重试后续校验或保存。

等待期间任务保持 `running`，前端继续查询原任务。重试耗尽后，`keenrobot_online_debug_runs.error_message` 记录脱敏后的最终错误和重试摘要。任务查询、技能详情及版本关联接口只返回按最终原因生成的中文提示。Compose 将宿主机的 `${PLATFORM_DATA_DIR}` 挂载到后端的 `/data`。宿主机的 `debug/runs` 保存成功产物，`debug/diagnostics` 在首次写入失败诊断时创建。使用默认部署路径时，在宿主机上将示例编号替换为新任务的运行 ID 即可查看。

```bash
cat /zdhgj/keenrobo/app/debug/diagnostics/0123456789abcdef0123456789abcdef.json
```

诊断包括可用的模型、链路、工具调用标记、文件补救次数、最终回复片段（最多 512 字符）、输出路径、字节数及过滤原因（最多列出 20 个过滤项）。密钥会脱敏，回复及文件名仍可能包含业务信息，仅限授权人员查看。诊断不作为产物下载，按调试结果保留期清理。临时文件和上传原件仍随工作目录清除。

模型执行默认不设时长上限，容器会等待模型自然结束。若生产运维需要兜底保护，可设置 `ZHAOYUNLONG_SANDBOX_TIMEOUT_SECONDS` 为正数秒数；设置为 `0` 或不设置时表示无限等待。

## 模型网关

在线调试沙箱使用 OpenAI Agents SDK，与悬浮对话共用模型路由配置。调用顺序、地址、密钥和模型映射见[悬浮对话台模型配置](../../chat/README.md#模型配置)。在线调试只运行执行工具。升级 SDK 后需要重新构建沙箱镜像。

## 接口

所有接口都需要在请求头传入登录令牌：`token: <access_token>`。

### 1. 创建在线调试任务

`POST /realtime-test-case-gen/runs`

请求类型为 `multipart/form-data`：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `skill_id` | 文本 | 是 | 当前被调试技能的业务标识。 |
| `skill_definition` | 文本 | 是 | Markdown 格式的 Skill 定义。 |
| `conversation_input` | 文本 | 否 | 本次自然语言调试诉求。 |
| `documents` | 文件数组 | 否 | 需求文档，最多 10 个。 |
| `mounted_resources` | 文件数组 | 否 | 只读挂载资源，最多 50 个。 |

文件字段仅支持 PDF、DOCX、Markdown、TXT、XLSX、JSON。接口立即返回 `202` 和任务编号：

```json
{
  "run_id": "e2b8b90227cb4cd4a45112a8d5261c5f",
  "skill_id": "test-case-generator",
  "debugger": "当前登录用户的姓名",
  "status": "queued"
}
```

### 2. 查询一次调试任务

`GET /realtime-test-case-gen/runs/get?run_id=...`

前端在 `queued` 或 `running` 时每两秒调用一次。成功时返回 `result_expired` 和文件数组 `documents`，每个下载地址都使用同一个下载接口，通过 `filename` 区分文件。文件过期后仍返回 `completed`，此时 `result_expired` 为 `true`，文件数组为空。失败时返回 `error_message`。

### 3. 查询技能最近一次调试任务

`GET /realtime-test-case-gen/skills/latest-run?skill_id=26&skill_version_id=72&build_id=...`

调试弹窗传入技能、版本和构建编号，只恢复对应的最新任务。没有匹配的任务时返回 HTTP 404。单独联调沙箱时可以只传 `skill_id` 查询该技能下有权访问的最新任务。

### 4. 下载调试结果文件

`GET /realtime-test-case-gen/runs/document?run_id=...`

仅 `completed` 状态可下载。未传 `filename` 时返回结果数组中的第一个文件；任务未完成、结果过期、文件不存在或无权访问时不会返回文件。

当 Skill 生成多个结果时，前端遍历 `documents` 数组，并使用每条记录的 `download_url` 下载对应文件。例如：

```text
GET /realtime-test-case-gen/runs/document?run_id=...&filename=登录功能.xlsx
```

## 本地联调

1. 在 `.env` 中配置可访问的 MySQL 和模型参数。使用一个全新的空数据库时，先初始化全部模型对应的基础表：

   ```bash
   cd /Users/superxiaozhao/PythonProject/agent-template
   PYTHONPATH=. /Users/superxiaozhao/miniconda3/envs/py3.12/bin/python -m aerich init-db
   ```

2. 构建一次沙箱镜像：

   ```bash
   docker build -t test-case-sandbox:openai-agents-local applications/zhaoyunlong/sandbox
   ```

3. 安装依赖：

   ```bash
   /Users/superxiaozhao/miniconda3/envs/py3.12/bin/python -m pip install -r requirements.txt
   ```

4. 启动后端：

   ```bash
   /Users/superxiaozhao/miniconda3/envs/py3.12/bin/python backend_main.py
   ```

5. 使用示例脚本创建任务、等待完成并下载全部 Skill 结果文件：

   ```bash
   /Users/superxiaozhao/miniconda3/envs/py3.12/bin/python \
     applications/zhaoyunlong/sandbox/call_online_debug.py \
     --token '登录接口返回的access_token' \
     --skill-id 'test-case-generator' \
     --output-dir ./downloads
   ```
