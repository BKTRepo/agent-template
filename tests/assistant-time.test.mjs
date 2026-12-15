import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { getChatTask, keepLatestConversationActivity, listChatConversations, listChatTasks, listChatMessages, sendChatMessage, streamChatTask } from '../src/api/assistant.ts'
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

test('历史会话使用服务端的消息活动时间，收藏和改标题不会重新排序', async () => {
  const original = globalThis.fetch
  useAuthStore.getState().setSession({ token: 'activity-test', username: 'tester', alias: '测试用户' })
  const recent = { id: 'c2', title: '较新会话', created_time: finishedAt, updated_time: finishedAt }
  const previous = { id: 'c1', title: '历史会话', created_time: createdAt, activity_time: createdAt }
  let data
  const activity = '2026-12-10T09:00:00+08:00'
  globalThis.fetch = async (input, options) => {
    if (input === '/chat/send') {
      assert.equal(JSON.parse(options.body).content, '你好')
      return Response.json({ status: 'success', data: { task_id: 5, message_id: 2, status: 'pending', activity_time: activity } })
    }
    return Response.json({ status: 'success', data })
  }
  try {
    for (const [favorite, title] of [[true, '历史会话'], [false, '历史会话'], [false, '修改标题']]) {
      data = [{ ...previous, title, favorite, updated_time: '2026-12-09T11:00:00+08:00' }, recent]
      const { items } = await listChatConversations()
      const markup = renderToStaticMarkup(React.createElement(AssistantSessions, { sessions: items, activeId: 'c1' }))
      assert.deepEqual([...markup.matchAll(/datetime="([^"]*)"/gi)].map(match => match[1]), [finishedAt, createdAt])
    }
    data = [recent, previous]
    const { items: [newer, oldSession] } = await listChatConversations()
    const sent = await sendChatMessage(oldSession.id, '你好', null, [])
    assert.equal(sent.activityAt, activity)
    const sentSession = keepLatestConversationActivity(oldSession, { generation: oldSession.generation, activityAt: sent.activityAt })
    const { items: staleRows } = await listChatConversations()
    const delayed = keepLatestConversationActivity(staleRows[1], sentSession)
    const markup = renderToStaticMarkup(React.createElement(AssistantSessions, { sessions: [newer, delayed], activeId: 'c1' }))
    assert.deepEqual([...markup.matchAll(/datetime="([^"]*)"/gi)].map(match => match[1]), [activity, finishedAt])
    const cleared = keepLatestConversationActivity({ ...oldSession, generation: oldSession.generation + 1 }, sentSession)
    assert.equal(cleared.activityAt, createdAt)
  } finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
})
