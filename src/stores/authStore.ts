import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'

export interface AuthSession {
  token: string
  username: string
  alias: string
  userId?: string
  signedInAt?: number
}

interface AuthState {
  session: AuthSession | null
  notice: string
  startSession: (session: AuthSession) => void
  setSession: (session: AuthSession | null) => void
  clearSession: (notice?: string) => void
}

export function sessionIdleKey(session: AuthSession): string {
  // 已持久化的旧会话沿用上一版的空闲时间；新会话从登录起统一使用账号键。
  const account = session.signedInAt === undefined ? session.userId || session.username : session.username
  return `platform-idle:${account}`
}
export const useAuthStore = create<AuthState>()(persist(set => ({
  session: null,
  notice: '',
  startSession: session => {
    const signedInAt = Date.now()
    const current = { ...session, signedInAt }
    localStorage.setItem(sessionIdleKey(current), String(signedInAt))
    set({ session: current, notice: '' })
  },
  setSession: session => set(state => ({ session, notice: session ? '' : state.notice })),
  clearSession: (notice = '') => set({ session: null, notice }),
}), { name: 'znfwdd-session', storage: createJSONStorage(() => sessionStorage), partialize: state => ({ session: state.session }) }))
