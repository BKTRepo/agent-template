import { useState } from 'react'
import { logout } from '@/api/auth'
import { LogOut } from 'lucide-react'
import { useAuthStore } from '@/stores/authStore'

export default function PlatformAccount() {
  const session = useAuthStore(state => state.session)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  async function signOut() {
    if (!session || pending) return
    setPending(true)
    setError('')
    try {
      await logout(session.token)
      if (useAuthStore.getState().session?.token === session.token) useAuthStore.getState().clearSession()
    } catch {
      setError('退出未完成，请重试。')
    } finally {
      setPending(false)
    }
  }
  const name = session?.alias || session?.username || '未登录'
  return <div className="platform-account">
    <span className="platform-avatar" aria-label="用户头像">{Array.from(name)[0]}</span>
    <div className="platform-account-name"><strong>{name}</strong><span>{session?.username}</span></div>
    <button type="button" className="button small account-logout" disabled={pending} onClick={() => void signOut()}><LogOut size={16} />{pending ? '正在退出' : '退出登录'}</button>
    {error && <span role="alert">{error}</span>}
  </div>
}
