import { request } from './developerCenter'
import { applicationRequestContext, publishApplicationDirectory, type ApplicationDirectory } from '@/stores/applicationDirectoryStore'

export async function getApplicationDirectory(refresh = false, signal?: AbortSignal) {
  const context = applicationRequestContext()
  try {
    const result = await request<ApplicationDirectory>(`/skills/catalog/get-applications?${new URLSearchParams({ refresh: String(refresh) })}`, { signal })
    if (!signal?.aborted) publishApplicationDirectory(result, context)
    return result
  } catch (error) {
    if (!signal?.aborted) publishApplicationDirectory({ applications: [], applications_status: 'unavailable' }, context)
    throw error
  }
}
