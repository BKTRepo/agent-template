import test from 'node:test'
import assert from 'node:assert/strict'
import { modelOption } from '../src/lib/assistantModelHealth.ts'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { getChatTask, listChatMessages, loadChatHistory, listChatTasks, streamChatTask } from '../src/api/assistant.ts'
import { applyTaskReply, mergeConversationHistory, mergePolledTasks } from '../src/lib/assistantReply.ts'
import { ConversationIdentifier, FailureReason, TaskIdentifier } from '../src/components/assistant/ReplyDiagnostics.tsx'

const render = (Component, props) => renderToStaticMarkup(React.createElement(Component, props))
const reason = '测试用例 Excel 无法读取，请核对固定表头。（贷款案例.xlsx）'
const task = { taskId: 166, messageId: 4, status: 'failed', content: 'AI：文件已经生成。', error: reason,
  durationMs: 12000, finishedAt: '2026-12-08T15:30:00+08:00', artifacts: [] }

test('AI已有完成正文时，仍独立显示用户提示，并保留原正文和时间', () => {
  const message = applyTaskReply({ id: '4', role: 'assistant', text: '此前输出', createdAt: 'start' }, task)
  assert.equal(message.text, task.content)
  assert.equal(message.error, reason)
  assert.equal(message.taskId, 166)
  assert.equal(message.finishedAt, task.finishedAt)
  const output = render(FailureReason, { message })
  assert.match(output, /失败原因/)
  assert.ok(output.includes(reason))
  assert.doesNotMatch(output, /AI：文件已经生成/)
})

test('没有模型正文时保留已流出的内容，成功后不残留旧失败原因', () => {
  const original = { id: '4', role: 'assistant', text: '正在生成文件', error: '旧错误' }
  const failed = applyTaskReply(original, { ...task, content: '' })
  assert.equal(failed.text, original.text)
  assert.equal(failed.error, reason)
  const success = applyTaskReply(failed, { ...task, status: 'success', error: null })
  assert.equal(success.error, null)
  assert.equal(render(FailureReason, { message: success }), '')
})

test('同一任务成功后迟到的运行状态保留完成卡片和产出物', () => {
  const original = { id: '4', role: 'assistant', text: '正在生成' }
  const completed = { ...task, status: 'success', error: null, conversationId: 'c1',
    artifacts: [{ artifactId: '21', fileName: '报告.xlsx', artifactType: 'other' }] }
  const stale = { ...completed, status: 'running', content: '旧进度', artifacts: [], finishedAt: null }
  const message = applyTaskReply(original, completed)
  assert.strictEqual(applyTaskReply(message, stale), message)
  assert.deepEqual(mergePolledTasks([completed], [stale]), [completed])
  const oldHistory = applyTaskReply(original, stale)
  assert.deepEqual(mergeConversationHistory([message], [oldHistory]), [message])
  assert.equal(message.status, 'completed')
  assert.equal(message.artifacts[0].fileName, '报告.xlsx')
})

test('完成状态按任务编号隔离，新的任务继续显示运行中', () => {
  const completed = { ...task, status: 'success' }
  const another = { ...task, taskId: task.taskId + 1, messageId: task.messageId + 1,
    status: 'running', error: null, finishedAt: null }
  assert.deepEqual(mergePolledTasks([completed], [completed, another]), [completed, another])
  assert.equal(applyTaskReply({ id: String(another.messageId), role: 'assistant', text: '' }, another).status, 'generating')
})

test('后台未记录错误时显示通用提示，不用AI正文冒充失败原因', () => {
  const html = render(FailureReason, { message: { status: 'failed', error: null } })
  assert.match(html, /生成失败，请稍后重试/)
  assert.equal(render(FailureReason, { message: { status: 'generating', error: reason } }), '')
  assert.equal(render(FailureReason, { message: { status: 'stopped', error: reason } }), '')
})

test('旧接口或缓存中的诊断日志不进入页面和折叠区域', () => {
  for (const error of [reason.repeat(10), '任务ID=166；阶段=model_execution；HTTP 429', 'RuntimeError: private']) {
    const html = render(FailureReason, { message: { status: 'failed', error } })
    assert.match(html, /生成失败，请稍后重试/)
    assert.doesNotMatch(html, /<details|HTTP|RuntimeError|任务ID=|贷款案例/)
  }
  const hint = '大模型调用已达限额，请稍后重试。'
  assert.ok(render(FailureReason, { message: { status: 'failed', error: hint } }).includes(hint))
})

test('任务ID与会话ID为纯文本，无复制按钮，缺失ID不显示占位编号', () => {
  const taskHtml = render(TaskIdentifier, { taskId: 166 })
  assert.match(taskHtml, /任务 ID：166/)
  assert.doesNotMatch(taskHtml, /button|onclick|copy|复制/i)
  assert.equal(render(TaskIdentifier, {}), '')
  assert.equal(render(TaskIdentifier, { taskId: -1 }), '')
  const conversation = render(ConversationIdentifier, { conversationId: 'c8a13b70e4d2498ca56e3b902d7f614a' })
  assert.match(conversation, /会话 ID/)
  assert.match(conversation, /c8a13b70e4d2498ca56e3b902d7f614a/)
  assert.doesNotMatch(conversation, /button|复制/)
  assert.equal(render(ConversationIdentifier, {}), '')
})

test('历史、轮询、后台恢复和SSE均保留后端error，不被已完成的AI内容覆盖', async () => {
  const original = globalThis.fetch
  useAuthStore.getState().setSession({ token: 'diagnostic-token', username: 'tester', alias: 'Tester' })
  const wire = { task_id: 166, message_id: 4, status: 'failed', content: task.content, error: reason,
    model: 'test', duration_ms: 12000, artifacts: [], finished_at: task.finishedAt }
  globalThis.fetch = async (input, options) => {
    assert.equal(options.headers.token, 'diagnostic-token')
    const url = new URL(input, 'http://local')
    if (url.pathname === '/chat/task') return Response.json({ status: 'success', data: wire })
    if (url.pathname === '/chat/tasks') return Response.json({ status: 'success', data: [{ ...wire, conversation_id: 'c1' }] })
    if (url.pathname === '/chat/events') return new Response('data: ' + JSON.stringify(wire) + '\n\n', { headers: { 'Content-Type': 'text/event-stream' } })
    assert.equal(url.pathname, '/chat/message/list')
    return Response.json({ status: 'success', data: [{ id: 4, role: 'assistant', content: task.content,
      created_time: '2026-12-08T15:29:00+08:00', finished_at: task.finishedAt, error: reason, task_id: 166, task_status: 'failed' }] })
  }
  try {
    const history = (await listChatMessages('c1'))[0]
    assert.equal(history.error, reason)
    assert.equal(history.taskId, 166)
    assert.match(render(FailureReason, { message: history }), /贷款案例/)
    const updates = [await getChatTask(166), (await listChatTasks())[0]]
    await streamChatTask(166, value => updates.push(value), new AbortController().signal)
    for (const update of updates) {
      assert.equal(update.error, reason)
      assert.ok(render(FailureReason, { message: applyTaskReply(history, update) }).includes(reason))
    }
  } finally {
    globalThis.fetch = original
    useAuthStore.getState().setSession(null)
  }
})

test('模型上次检测失败或繁忙时，重新探测期间仍不可选，恢复后可选', () => {
  for (const status of ['unavailable', 'busy', 'unconfigured']) {
    assert.equal(modelOption({ status }).disabled, true)
    assert.equal(modelOption({ status, stale: true, refreshing: true }).disabled, true)
  }
  const retrying = modelOption({ status: 'unavailable', stale: true, refreshing: true })
  assert.equal(retrying.label, '不可用')
  assert.match(retrying.description, /重新检测/)
  assert.equal(modelOption({ status: 'healthy', latencyMs: 500 }).disabled, false)
  assert.equal(modelOption().disabled, true)
  assert.equal(modelOption({ status: 'checking', stale: true }).disabled, false)
})


test('会话正文不可用时保留任务和产物，重新加载后退出只读状态', async () => {
  const original = globalThis.fetch
  useAuthStore.getState().setSession({ token: 'history-token', username: 'tester', alias: 'Tester' })
  let unavailable = true
  globalThis.fetch = async (input, options) => {
    const url = new URL(input, 'http://local')
    assert.equal(url.pathname, '/chat/message/list')
    assert.equal(url.searchParams.get('conversation_id'), 'c1')
    assert.equal(options.headers.token, 'history-token')
    return Response.json({ status: 'success', history_unavailable: unavailable || undefined,
      data: [{ id: 4, role: 'assistant', content: unavailable ? '' : '已恢复', task_id: 166, task_status: 'success',
        created_time: '2026-12-08T15:29:00+08:00', artifacts: [{artifact_id: '42', file_name: '用例.xlsx', artifact_type: 'test_case'}] }] })
  }
  try {
    const page = await loadChatHistory('c1')
    assert.equal(page.unavailable, true)
    assert.equal(page.messages[0].taskId, 166)
    assert.equal(page.messages[0].artifacts[0].fileName, '用例.xlsx')
    unavailable = false
    const restored = await loadChatHistory('c1')
    assert.equal(restored.unavailable, false)
    assert.equal(restored.messages[0].text, '已恢复')
  } finally {
    globalThis.fetch = original
    useAuthStore.getState().setSession(null)
  }
})
