import { create } from 'zustand'
import { useAuthStore } from './authStore'
import { setApplicationCatalog } from '@/lib/access'

export interface ApplicationDirectory {
  applications: { id: string; name: string }[]
  applications_status?: 'ready' | 'cached' | 'unavailable'
  applications_message?: string
}
let version = 0
export const applicationRequestContext = () => ({ token: useAuthStore.getState().session?.token, version: ++version })
export const useApplicationDirectoryStore = create<{
  options: ApplicationDirectory['applications']; status?: ApplicationDirectory['applications_status']; busy: boolean; version: number
}>(() => ({ options: [], busy: false, version: 0 }))

export function publishApplicationDirectory(data: ApplicationDirectory, context: ReturnType<typeof applicationRequestContext>) {
  if (context.token !== useAuthStore.getState().session?.token || context.version < useApplicationDirectoryStore.getState().version) return
  const status = data.applications_status ?? 'ready'
  const options = data.applications.map(row => ({ ...row, id: String(row.id) }))
  if (status !== 'unavailable') setApplicationCatalog(options)
  useApplicationDirectoryStore.setState({ options, status, version: context.version })
}

let pending: Promise<void> | undefined
export function refreshApplicationDirectory() {
  if (pending) return pending
  const token = useAuthStore.getState().session?.token
  useApplicationDirectoryStore.setState({ busy: true })
  const work = async () => {
    try {
      const { getApplicationDirectory } = await import('@/api/applicationDirectory')
      await getApplicationDirectory(true)
    } catch {
      if (token === useAuthStore.getState().session?.token) useApplicationDirectoryStore.setState(state => ({
        status: state.options.length ? 'cached' : 'unavailable',
      }))
    } finally {
      if (token === useAuthStore.getState().session?.token) useApplicationDirectoryStore.setState({ busy: false })
    }
  }
  const current = work().finally(() => { if (pending === current) pending = undefined })
  pending = current
  return current
}

useAuthStore.subscribe((state, previous) => {
  if (state.session?.token === previous.session?.token) return
  pending = undefined
  useApplicationDirectoryStore.setState({ options: [], status: undefined, busy: false, version: ++version })
})
