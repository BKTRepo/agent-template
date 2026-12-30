import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { getSkillUpdateHistory } from '../src/api/skillUpdateHistory.ts'
import SkillHistoryButton, { SkillUpdateHistoryContent } from '../src/components/developer/SkillUpdateHistory.tsx'
import SkillFields from '../src/components/developer/SkillFields.tsx'

const history = changes => ({ skill_id: 1, name: '已发布名称', class_name: '用例生成', latest_published_version: '1.0.2',
  items: [], total: 0, page: 1, page_size: 20, pages: 1, ...changes })
const entry = changes => ({ publication_id: 1, event_type: 'import_update', from_version: '1.0.1', to_version: '1.0.2',
  published_at: '2026-12-08T02:30:00Z', source: 'skill_creator', source_label: 'Skill Creator 生成导入', file_count: 5, ...changes })
const render = data => renderToStaticMarkup(React.createElement(SkillUpdateHistoryContent, { data }))

test('历史API通过共享只读GET入口传递查询参数、认证和取消信号', async () => {
  const original = globalThis.fetch
  const controller = new AbortController()
  useAuthStore.getState().setSession({ token: 'test-token', username: 'viewer', alias: '查看者' })
  globalThis.fetch = async (input, options) => {
    const url = new URL(input, 'http://local')
    assert.equal(url.pathname, '/skills/catalog/list-update-history')
    assert.equal(url.searchParams.get('skill_id'), '123')
    assert.equal(url.searchParams.get('page'), '2')
    assert.equal(url.searchParams.get('page_size'), '20')
    assert.equal(options.method ?? 'GET', 'GET')
    assert.equal(options.headers.token, 'test-token')
    assert.equal(options.signal, controller.signal)
    assert.equal(options.cache, 'no-store')
    return Response.json({ status: 'success', data: history({ page: 2 }) })
  }
  try { assert.equal((await getSkillUpdateHistory('123', 2, controller.signal)).page, 2) }
  finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
})

test('历史接口失败抛出异常，不转换成空记录', async () => {
  const original = globalThis.fetch
  useAuthStore.getState().setSession({ token: 'test-token', username: 'viewer', alias: '查看者' })
  globalThis.fetch = async () => Response.json({ status: 'failure', message: '历史服务暂不可用' }, { status: 503 })
  try { await assert.rejects(getSkillUpdateHistory('1'), /历史服务暂不可用/) }
  finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
})

test('没有上线记录显示产品约定的空文案', () => {
  const output = render(history())
  assert.match(output, /暂无更新记录/)
  assert.doesNotMatch(output, /首次上线|导入更新|已上线/)
})

test('上线时间统一展示北京时间，版本箭头、文件数和来源与接口一致', () => {
  const output = render(history({ total: 1, items: [entry()] }))
  for (const text of ['导入更新', 'v1.0.1 → v1.0.2', '2026-12-08 10:30', '5 个文件', 'Skill Creator 生成导入', '已上线']) assert.ok(output.includes(text), text)
  assert.doesNotMatch(output, /优化导入|回滚|下载/)
})

test('首次上线与后续手动修改区分，缺失文件数不冒充0个文件', () => {
  const output = render(history({ total: 2, items: [entry({ event_type: 'version_update', source: 'platform', source_label: '手动修改', file_count: null }),
    entry({ publication_id: 2, event_type: 'publish', to_version: '1.0.0', from_version: null })] }))
  assert.match(output, /版本更新/)
  assert.match(output, /手动修改/)
  assert.match(output, /文件数未记录/)
  assert.match(output, /首次上线/)
  assert.doesNotMatch(output, /0 个文件/)
  assert.equal((output.match(/首次上线/g) ?? []).length, 1)
})

test('历史导入和嵌套版本入口保留原型文案', () => {
  assert.match(render(history({ total: 1, items: [entry({ source: 'local_import', source_label: '本地导入' })] })), /本地导入/)
  assert.match(renderToStaticMarkup(React.createElement(SkillHistoryButton, { skillId: '1' })), /更新历史/)
})

test('只读详情仍允许打开更新历史，表单输入保持禁用', () => {
  const form = { classId: '1', name: '技能', applicationIds: [], resourceIds: [], description: '描述', instructions: '指令', version: '1.0.0' }
  const output = renderToStaticMarkup(React.createElement(SkillFields, { skillId: '1', form, disabled: true, editing: true, update() {} }))
  assert.match(output, /<input[^>]*disabled/)
  assert.match(output, /<textarea[^>]*disabled/)
  assert.doesNotMatch(output, /<fieldset[^>]*disabled/)
  const button = output.match(/<button[^>]*class="skill-history-button"[^>]*>/)?.[0]
  assert.ok(button)
  assert.ok(!button.includes('disabled'))
  const compatibility = output.match(/<textarea[^>]*maxlength="5000"[^>]*>/i)?.[0]
  assert.ok(compatibility, '运行环境要求输入框应允许5000字符')
})
