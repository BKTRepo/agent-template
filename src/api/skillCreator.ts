import { request } from './developerCenter'
import { authFetch } from './authFetch'
import { downloadBlob } from '@/lib/resourceStorage'
import { useAuthStore } from '@/stores/authStore'

export interface UserQuestion {
  id: string; status: 'pending' | 'submitted' | 'delivered' | 'cancelled' | 'expired'
  questions: { question: string; header?: string; multiSelect?: boolean; options?: { label: string; description?: string }[] }[]
  answers?: Record<string, string>; expires_at: string
}
export interface CreatorPackage {
  id: string; name: string; description: string; status: string; imported_skill_id?: number
  files: { path: string; size: number; sha256: string; type?: string; usage?: string }[]
  validation: { format_valid: boolean; contract_verified: boolean; errors?: string[]; repair_attempts?: number; runtime_error?: string }
  suggested_context: { name?: string; class_id?: string | number; application_paso?: string; test_stage_id?: number; class_name?: string; test_stage_name?: string }
}
export interface CreatorResult { packages: CreatorPackage[] }
export const creatorLaunchEvent = 'skill-creator:open'
export const creatorChangedEvent = 'skill-creator:changed'
export interface CreatorLaunch { conversationId: string; prompt?: string }
export function launchCreator(detail: CreatorLaunch) { window.dispatchEvent(new CustomEvent(creatorLaunchEvent, { detail })) }
export async function openSkillCreator(mode: 'create', skillId?: string, suggestedContext: CreatorPackage['suggested_context'] = {}) {
  const token = useAuthStore.getState().session?.token
  const result = await request<{ conversation: { id: string }; prompt: string }>('/skills/creator/open', { method: 'POST', body: JSON.stringify({ mode, skill_id: skillId ? Number(skillId) : undefined, suggested_context: suggestedContext }) })
  if (token !== useAuthStore.getState().session?.token) throw new Error('登录账号已改变，请重新操作')
  return { conversationId: result.conversation.id, prompt: result.prompt }
}
export async function answerQuestion(questionId: string, answers: Record<string, string | string[]>, response = '', files: File[] = []) {
  const answer = { question_id: questionId, answers, response }
  if (!files.length) return request('/chat/question/answer', { method: 'POST', body: JSON.stringify(answer) })
  const body = new FormData(); body.append('answer', JSON.stringify(answer)); files.forEach(file => body.append('files', file, file.name))
  return request('/chat/question/answer-with-files', { method: 'POST', body })
}
export const getCreatorPackage = (id: string) => request<CreatorPackage>(`/skills/creator/package/detail?package_id=${encodeURIComponent(id)}`)
export const previewCreatorFile = (id: string, key: string) => request<{ text: string | null; reason?: string }>(`/skills/creator/package/file?package_id=${encodeURIComponent(id)}&file_key=${encodeURIComponent(key)}`)
export const importCreatorPackage = (body: { package_id: string; name: string; class_id: number; application_paso: string; test_stage_id: number }) => request<{ skill_id: number }>('/skills/creator/package/import', { method: 'POST', body: JSON.stringify(body) })
async function download(path: string, filename: string) {
  const token = useAuthStore.getState().session?.token
  const response = await authFetch(path, { cache: 'no-store' })
  if (!response.ok || response.headers.get('content-type')?.includes('application/json')) {
    const failure = await response.json().catch(() => null)
    throw new Error(failure?.message || failure?.detail || '文件下载失败，请刷新后重试')
  }
  const blob = await response.blob()
  if (token !== useAuthStore.getState().session?.token) throw new Error('登录账号已改变，请重新操作')
  downloadBlob(blob, filename)
}
export const downloadCreatorFile = (id: string, key: string) => download(`/skills/creator/package/file?package_id=${encodeURIComponent(id)}&file_key=${encodeURIComponent(key)}&download=true`, key.split('/').pop() || 'skill-file')
export const downloadCreatorPackage = (id: string, name: string) => download(`/skills/creator/package/download?${new URLSearchParams({ package_id: id })}`, `Skill包_${name}.zip`)
