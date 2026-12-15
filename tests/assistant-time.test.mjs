import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { getChatTask, listChatTasks, listChatMessages, streamChatTask } from '../src/api/assistant.ts'
import MessageTime from '../src/components/assistant/MessageTime.tsx'
import AssistantSessions from '../src/components/assistant/AssistantSessions.tsx'

const createdAt = '2026-12-08T10:00:00+08:00'
const finishedAt = '2026-12-08T10:08:00+08:00'
const render = message => renderToStaticMarkup(React.createElement(MessageTime, { message }))

test('回答成功、失败或停止后，左下角显示数据库结束时间，不显示创建时间', () => {
  for (const status of ['completed', 'failed', 'stopped']) {
    const output = render({ role: 'assistant', status, createdAt, finishedAt })
    assert.match(output, /10:08/)
    assert.equal(output.match(/datetime="([^"]*)"/i)?.[1], finishedAt)
    assert.doesNotMatch(output, /10:00/)
  }
})

test('用户消息保持发送时间，运行中的回答保持原有时间展示', () => {
  for (const message of [{ role: 'user', status: 'completed' }, { role: 'assistant', status: 'generating' }]) {
    const output = render({ ...message, createdAt, finishedAt: null })
    assert.match(output, /10:00/)
    assert.equal(output.match(/datetime="([^"]*)"/i)?.[1], createdAt)
  }
})

test('历史回答及任务终态都选择结束时间，缺失结束时间不冒充开始时间', () => {
  for (const taskStatus of ['success', 'failed', 'cancelled', undefined]) {
    assert.match(render({ role: 'assistant', taskStatus, createdAt, finishedAt }), /10:08/)
    assert.equal(render({ role: 'assistant', taskStatus, createdAt, finishedAt: null }), '')
  }
  assert.equal(render({ role: 'assistant', status: 'failed', taskStatus: 'running', createdAt }), '')
})

test('实时、后台恢复和历史消息均保留服务端finished_at，用户createdAt不变', async () => {
  const original = globalThis.fetch
  useAuthStore.getState().setSession({ token: 'time-test', username: 'tester', alias: '测试用户' })
  const row = { task_id: 5, message_id: 2, status: 'success', content: '完成', model: 'test', error: null,
    duration_ms: 480000, finished_at: finishedAt }
  globalThis.fetch = async (input, options) => {
    const url = new URL(input, 'http://local')
    assert.equal(options.headers.token, 'time-test')
    if (url.pathname === '/chat/task') return Response.json({ status: 'success', data: row })
    if (url.pathname === '/chat/tasks') return Response.json({ status: 'success', data: [{ ...row, conversation_id: 'c1' }] })
    if (url.pathname === '/chat/events') return new Response(`data: ${JSON.stringify(row)}\n\n`, { headers: { 'Content-Type': 'text/event-stream' } })
    assert.equal(url.pathname, '/chat/message/list')
    return Response.json({ status: 'success', data: [
      { id: 1, role: 'user', content: '需求', created_time: createdAt, finished_at: null },
      { id: 2, role: 'assistant', content: '完成', created_time: createdAt, task_status: 'success', finished_at: finishedAt },
    ] })
  }
  try {
    assert.equal((await getChatTask(5)).finishedAt, finishedAt)
    assert.equal((await listChatTasks())[0].finishedAt, finishedAt)
    const messages = await listChatMessages('c1')
    assert.equal(messages[0].createdAt, createdAt)
    assert.equal(messages[1].createdAt, createdAt)
    assert.equal(messages[1].finishedAt, finishedAt)
    assert.match(render(messages[1]), /10:08/)
    const updates = []
    await streamChatTask(5, value => updates.push(value), new AbortController().signal)
    assert.equal(updates[0].finishedAt, finishedAt)
  } finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
})

test('历史会话始终显示创建时间，收藏、取消收藏和重命名不会改变日期', () => {
  const conversation = { id: 'c1', title: '对话', favorite: false, createdAt, updatedAt: createdAt }
  const afterFavorite = { ...conversation, favorite: true, updatedAt: finishedAt }
  const afterUnfavorite = { ...afterFavorite, favorite: false, updatedAt: '2026-12-08T11:00:00+08:00' }
  const afterRename = { ...afterUnfavorite, title: '新标题', updatedAt: '2026-12-09T11:00:00+08:00' }
  for (const session of [conversation, afterFavorite, afterUnfavorite, afterRename]) {
    const output = renderToStaticMarkup(React.createElement(AssistantSessions, { sessions: [session], activeId: session.id }))
    assert.equal(output.match(/datetime="([^"]*)"/i)?.[1], createdAt)
    assert.ok(output.includes(new Date(createdAt).toLocaleString('zh-CN')))
  }
})
