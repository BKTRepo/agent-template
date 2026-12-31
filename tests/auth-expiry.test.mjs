import test from 'node:test'
import assert from 'node:assert/strict'
import { authFetch } from '../src/api/authFetch.ts'
import { useAuthStore } from '../src/stores/authStore.ts'

test('令牌失效时清除当前会话并跳转上行认证', async () => {
  const originalFetch = globalThis.fetch
  const redirects = []
  window.location = { replace: url => redirects.push(url) }
  useAuthStore.getState().setSession({token:'current', username:'user', alias:'user'})
  globalThis.fetch = async () => Response.json({status:'failure', code:'400401'})
  try {
    const response = await authFetch('/test')
    assert.equal(response.status, 401)
    assert.equal(useAuthStore.getState().session, null)
    assert.deepEqual(redirects, ['http://iam.bosc/iamgate/login.jsp'])
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('旧请求的失效响应不影响新会话', async () => {
  const originalFetch = globalThis.fetch
  const redirects = []
  window.location = { replace: url => redirects.push(url) }
  useAuthStore.getState().setSession({token:'old', username:'user', alias:'user'})
  globalThis.fetch = async () => {
    useAuthStore.getState().setSession({token:'new', username:'user', alias:'user'})
    return new Response('', {status:401})
  }
  try {
    await authFetch('/test')
    assert.equal(useAuthStore.getState().session?.token, 'new')
    assert.deepEqual(redirects, [])
  } finally {
    globalThis.fetch = originalFetch
    useAuthStore.getState().setSession(null)
  }
})
