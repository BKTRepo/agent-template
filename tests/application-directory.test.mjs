import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { useAuthStore } from '../src/stores/authStore.ts'
import { getApplicationDirectory } from '../src/api/applicationDirectory.ts'
import { applicationRequestContext, publishApplicationDirectory, refreshApplicationDirectory, useApplicationDirectoryStore } from '../src/stores/applicationDirectoryStore.ts'
import { ApplicationDirectoryNotice } from '../src/components/developer/ApplicationSelect.tsx'

const login = token => useAuthStore.getState().setSession({ token, username: token, alias: token })
const data = (id, status = 'ready') => ({ applications: id ? [{ id, name: id }] : [], applications_status: status })
const success = value => Response.json({ status: 'success', data: value })

test('提示仅显示确认的文案，重试不是提交操作，重试期间禁用重复点击', () => {
  const html = renderToStaticMarkup(React.createElement(ApplicationDirectoryNotice, {busy:false,onRetry:()=>{}}))
  assert.match(html, /应用列表暂不可用/)
  assert.match(html, /type="button"/)
  assert.match(html, /application-directory-retry/)
  assert.doesNotMatch(html, /请稍后|缓存|<b>|<strong>|primary/)
  const busy = renderToStaticMarkup(React.createElement(ApplicationDirectoryNotice, {busy:true,onRetry:()=>{}}))
  assert.match(busy, /disabled/)
  assert.match(busy, /重试中/)
})

test('主动重试携带refresh=true，共享更新选项，不依赖重新加载业务列表', async () => {
  login('directory-user')
  const original = globalThis.fetch
  try {
    publishApplicationDirectory(data('', 'unavailable'), applicationRequestContext())
    let calls = 0
    globalThis.fetch = async url => {
      calls++
      assert.equal(url, '/skills/catalog/get-applications?refresh=true')
      return success(data('new-app'))
    }
    await Promise.all([refreshApplicationDirectory(), refreshApplicationDirectory()])
    assert.equal(calls, 1)
    assert.equal(useApplicationDirectoryStore.getState().status, 'ready')
    assert.equal(useApplicationDirectoryStore.getState().options[0].id, 'new-app')
    assert.equal(useApplicationDirectoryStore.getState().busy, false)
  } finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
})

test('旧请求及切换账号后的响应不能覆盖新目录或新账号', async () => {
  login('first-account')
  const old = applicationRequestContext()
  publishApplicationDirectory(data('current'), applicationRequestContext())
  publishApplicationDirectory(data('', 'unavailable'), old)
  assert.equal(useApplicationDirectoryStore.getState().options[0].id, 'current')
  login('second-account')
  publishApplicationDirectory(data('old-account'), old)
  assert.deepEqual(useApplicationDirectoryStore.getState().options, [])
  useAuthStore.getState().setSession(null)
})

test('目录网络失败只改变目录状态，后续成功查询可以恢复', async () => {
  login('network-user')
  const original = globalThis.fetch
  try {
    globalThis.fetch = async () => { throw new TypeError('network offline') }
    await assert.rejects(getApplicationDirectory())
    assert.equal(useApplicationDirectoryStore.getState().status, 'unavailable')
    globalThis.fetch = async () => success(data('recovered'))
    await getApplicationDirectory()
    assert.equal(useApplicationDirectoryStore.getState().options[0].id, 'recovered')
  } finally { globalThis.fetch = original; useAuthStore.getState().setSession(null) }
})
