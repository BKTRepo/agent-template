export interface PasswordKey {
  key_id: string
  key: string
  algorithm: 'AES-256-GCM'
  expires_in: number
}

function toBase64(bytes: Uint8Array): string {
  return btoa(String.fromCharCode(...bytes))
}

/** HTTPS supplies a short-lived key. It is never stored in browser storage. */
export async function encryptLoginPassword(username: string, password: string, challenge: PasswordKey) {
  if (!globalThis.crypto?.subtle) throw new Error('当前浏览器无法使用安全登录，请通过 HTTPS 访问并使用新版浏览器。')
  if (challenge?.algorithm !== 'AES-256-GCM' || typeof challenge.key_id !== 'string' ||
      !/^[a-f0-9]{32}$/.test(challenge.key_id) || typeof challenge.key !== 'string' ||
      !/^[A-Za-z0-9+/]{43}=$/.test(challenge.key) ||
      !Number.isSafeInteger(challenge.expires_in) || challenge.expires_in <= 0) {
    throw new Error('登录加密信息无效，请刷新后重试。')
  }
  const rawKey = Uint8Array.from(atob(challenge.key), char => char.charCodeAt(0))
  if (rawKey.length !== 32) throw new Error('登录加密信息无效，请刷新后重试。')
  let key: CryptoKey
  try {
    key = await crypto.subtle.importKey('raw', rawKey, { name: 'AES-GCM' }, false, ['encrypt'])
  } finally {
    rawKey.fill(0)
  }
  const iv = crypto.getRandomValues(new Uint8Array(12))
  const encoder = new TextEncoder()
  const ciphertext = await crypto.subtle.encrypt({
    name: 'AES-GCM', iv, tagLength: 128,
    additionalData: encoder.encode(`login-password:v1:${challenge.key_id}:${username}`),
  }, key, encoder.encode(password))
  return { username, password_encryption: 'AES-256-GCM' as const, key_id: challenge.key_id,
    iv: toBase64(iv), encrypted_password: toBase64(new Uint8Array(ciphertext)) }
}
