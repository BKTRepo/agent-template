import test from 'node:test'
import assert from 'node:assert/strict'
import { encryptLoginPassword } from '../src/lib/loginEncryption.ts'

const challenge = () => ({ key_id: 'a'.repeat(32), key: Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString('base64'), algorithm: 'AES-256-GCM', expires_in: 120 })

test('AES-GCM envelope carries ciphertext and binds the account', async () => {
  const value = challenge()
  const result = await encryptLoginPassword('测试用户', 'TestPassword123!😃', value)
  assert.equal(result.password, undefined)
  assert.equal(result.password_encryption, 'AES-256-GCM')
  const key = await crypto.subtle.importKey('raw', Buffer.from(value.key, 'base64'), 'AES-GCM', false, ['decrypt'])
  const plaintext = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: Buffer.from(result.iv, 'base64'),
    additionalData: new TextEncoder().encode(`login-password:v1:${value.key_id}:测试用户`) }, key, Buffer.from(result.encrypted_password, 'base64'))
  assert.equal(new TextDecoder().decode(plaintext), 'TestPassword123!😃')
})

test('invalid or missing key information fails without a plaintext fallback', async () => {
  for (const invalid of [null, {}, { ...challenge(), key: 'bad' }, { ...challenge(), expires_in: 0 }]) {
    await assert.rejects(encryptLoginPassword('308648', 'TestPassword123!', invalid), /登录加密信息无效/)
  }
})
