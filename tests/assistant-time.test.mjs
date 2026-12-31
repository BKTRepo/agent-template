import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { getChatTask, keepLatestConversationActivity, listChatConversations, listChatTasks, listChatMessages, sendChatMessage, streamChatTask } from '../src/api/assistant.ts'
import { lastConversation, restoreConversation } from '../src/lib/assistantConversation.ts'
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

test('最后可用会话跨标签页共享，账号隔离，删除或只读记录不覆盖另一页的新选择', () => {
  const first = lastConversation('user:1')
  const other = lastConversation('user:2')
  try {
    first.save('c1')
    assert.equal(lastConversation('user:1').read(), 'c1')
    assert.equal(other.read(), '')
    other.save('c2')
    lastConversation('user:1').save('c3')
    first.forget('c1')
    assert.equal(first.read(), 'c3')
    first.forget('c3')
    assert.equal(first.read(), '')
    assert.equal(other.read(), 'c2')
    other.forget()
    assert.equal(other.read(), '')
  } finally { first.forget(); other.forget() }
})

function conversationFixture(t, respond) {
  const original = globalThis.fetch
  const calls = []
  useAuthStore.getState().setSession({ token: 'restore-test', username: 'tester', alias: '测试用户' })
  t.after(() => { globalThis.fetch = original; useAuthStore.getState().setSession(null) })
  globalThis.fetch = async input => {
    const url = new URL(input, 'http://local')
    const id = url.searchParams.get('conversation_id')
    calls.push(id)
    return respond(id, url)
  }
  return calls
}
const page = (...ids) => ({ items: ids.map(id => ({ id })), total: ids.length })
const messages = (unavailable = false) => Response.json({ status: 'success', history_unavailable: unavailable, data: [] })

test('从外部重新打开时优先恢复上次选择，空会话也可正常使用', async t => {
  const calls = conversationFixture(t, () => messages())
  const result = await restoreConversation(page('newest', 'chosen'), 'chosen', () => true)
  assert.equal(result.conversation.id, 'chosen')
  assert.deepEqual(calls, ['chosen'])
})

test('自动恢复按最近活动顺序跳过正文不可用和已删除记录，保留原列表', async t => {
  const calls = conversationFixture(t, id => {
    if (id === 'deleted') return Response.json({ status: 'failure', code: '400404' })
    if (id === 'gone') return Response.json({}, { status: 404 })
    return messages(id === 'missing')
  })
  const history = page('deleted', 'missing', 'gone', 'ok', 'older')
  const result = await restoreConversation(history, 'missing', () => true)
  assert.equal(result.conversation.id, 'ok')
  assert.deepEqual(calls, ['missing', 'deleted', 'gone', 'ok'])
  assert.equal(history.items.length, 5)
})

test('历史全部不可用时返回空白会话，不调用创建或删除接口', async t => {
  const calls = conversationFixture(t, () => messages(true))
  assert.equal(await restoreConversation(page('bad1', 'bad2'), 'removed', () => true), undefined)
  assert.deepEqual(calls, ['bad1', 'bad2'])
})

test('有新选择时停止自动恢复，不继续请求其他会话', async t => {
  let current = true
  const calls = conversationFixture(t, () => { current = false; return messages() })
  assert.equal(await restoreConversation(page('first', 'second'), '', () => current), undefined)
  assert.deepEqual(calls, ['first'])
})

test('临时服务异常保留错误，不误判成会话丢失', async t => {
  const calls = conversationFixture(t, () => Response.json({ message: '服务异常' }, { status: 503 }))
  await assert.rejects(restoreConversation(page('first', 'second'), '', () => true), /服务异常/)
  assert.deepEqual(calls, ['first'])
})

test('首页全部失效后按需加载后续历史', async t => {
  const calls = conversationFixture(t, (id, url) => {
    if (url.pathname === '/chat/conversation/list') {
      assert.equal(url.searchParams.get('offset'), '1')
      return Response.json({ status: 'success', data: [{ id: 'ok' }], total: 2 })
    }
    return messages(id === 'missing')
  })
  const result = await restoreConversation({ ...page('missing'), total: 2 }, '', () => true)
  assert.equal(result.conversation.id, 'ok')
  assert.deepEqual(calls, ['missing', null, 'ok'])
})
