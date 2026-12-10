# 悬浮窗回答结束时间

AI 回答结束后，卡片左下角使用 `chat_tasks.finished_at`，不再使用消息创建时间。任务成功、失败、取消均使用实际记录的结束时间；用户消息仍展示发送时间，运行中的卡片沿用创建时间。

没有结束时间的旧回答或仅前端网络中断的消息，不拿开始时间、读取时间或浏览器当前时间冒充结束时间。

接口通过现有平台认证和所有权校验，新增可空响应字段 `finished_at`，不增加数据库字段：

- `GET /chat/task?task_id=...`：任务结束时间。
- `GET /chat/tasks`：每个后台任务的结束时间。
- `GET /chat/events?task_id=...`：SSE 任务快照带相同结束时间。
- `POST /chat/stop`：沿用任务快照，停止真正完成后才有结束时间。
- `GET /chat/message/list?conversation_id=...`：AI 历史消息关联任务结束时间；用户消息该字段为空，`created_time` 不变。

前端保留 `createdAt`，独立映射 `finishedAt`，实时更新与刷新后的历史读取使用同一数据源。时间仍按原有北京时区及跨日、跨年格式展示。不修改任务耗时、执行流程、消息排序和会话创建时间。

验证：后端 `tests/test_chat_message_times.py` 使用 SQLite 内存库和临时历史文件；前端 `tests/assistant-time.test.mjs` 覆盖时间展示及历史、SSE、轮询、后台恢复的字段映射。
