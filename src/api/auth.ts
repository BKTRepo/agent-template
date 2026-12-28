import { encryptLoginPassword } from '@/lib/loginEncryption'
import { authFetch } from './authFetch'
import type { AuthSession } from '@/stores/authStore'

interface UserProfile { id?: string | number; username: string; alias?: string; is_active?: boolean; state?: number }

export function formatAuthErrorMessage(message: string): string {
  return message === '该 CS 账号未加入白名单，请联系管理员' ? '该账号暂未开通访问权限' : message
}

export async function login(username: string, password: string, signal?: AbortSignal): Promise<AuthSession> {
  let response: Response
  try {
    const account = username.trim()
    const keyResponse = await fetch('/base/auth/password-key', { method: 'POST', signal,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ username: account }) })
    const keyBody = await keyResponse.json().catch(() => null)
    if (!keyResponse.ok || keyBody?.status !== 'success' || !keyBody.data) {
      throw new Error('无法获取登录加密信息，请稍后重试。')
    }
    const credentials = encryptLoginPassword(account, password, keyBody.data)
    response = await fetch('/base/auth/access_token', { method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(credentials) })
  } catch (error) {
    if (signal?.aborted) throw error
    throw new Error('无法连接登录服务，请稍后重试。')
  }
  const body = await response.json().catch(() => null)
  if (!response.ok || body?.status !== 'success') {
    throw new Error(formatAuthErrorMessage(body?.message || body?.detail || '登录失败，请检查账号和密码。'))
  }
  const user = body.data
  if (!user || typeof user.access_token !== 'string' || !user.access_token || typeof user.username !== 'string' || !user.username) {
    throw new Error('登录服务返回的数据不完整，请联系管理员。')
  }
  return { token: user.access_token, username: user.username, alias: user.alias || user.username }
}

export async function currentUser(signal?: AbortSignal): Promise<UserProfile> {
  const response = await authFetch('/base/auth/userinfo', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json' }, body: '{}' })
  const body = await response.json().catch(() => null)
  if (!response.ok || body?.status !== 'success') {
    throw new Error(formatAuthErrorMessage(body?.message || body?.detail || '无法获取用户信息，请重试。'))
  }
  if (!body.data?.username || body.data.is_active === false || body.data.state === 1) throw new Error('账号状态不可用，请联系管理员。')
  return body.data
}

export async function logout(token: string): Promise<void> {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 10000)
  try {
    const response = await fetch('/base/auth/logout', {
      method: 'POST', headers: { token }, signal: controller.signal,
    })
    const body = await response.json().catch(() => null)
    if (response.status === 401 || body?.code === '400401') return
    if (!response.ok || body?.status !== 'success') throw new Error('退出未完成，请重试。')
  } finally {
    clearTimeout(timeout)
  }
}
