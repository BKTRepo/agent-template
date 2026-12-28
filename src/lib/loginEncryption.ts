import { gcm } from '@noble/ciphers/aes'

interface PasswordKey {
  key_id: string
  key: string
  algorithm: string
}

function toBase64(bytes: Uint8Array): string {
  return btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))
}

export function encryptLoginPassword(username: string, password: string, challenge: PasswordKey) {
  if (challenge.algorithm !== 'AES-256-GCM' || !globalThis.crypto?.getRandomValues) {
    throw new Error('当前浏览器不支持登录加密，请更换浏览器。')
  }
  const key = Uint8Array.from(atob(challenge.key), char => char.charCodeAt(0))
  if (key.length !== 32) throw new Error('登录加密信息无效，请重试。')
  const iv = globalThis.crypto.getRandomValues(new Uint8Array(12))
  const encoder = new TextEncoder()
  const aad = encoder.encode(`login-password:v1:${challenge.key_id}:${username}`)
  const encrypted = gcm(key, iv, aad).encrypt(encoder.encode(password))
  return { username, password_encryption: 'AES-256-GCM', key_id: challenge.key_id,
    iv: toBase64(iv), encrypted_password: toBase64(encrypted) }
}
