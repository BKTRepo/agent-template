import { authFetch } from './authFetch'
import { applicationRequestContext, publishApplicationDirectory, type ApplicationDirectory } from '@/stores/applicationDirectoryStore'
import { useAuthStore } from '@/stores/authStore'
import { hasSkillSession } from './skillSession'
import { restoreSkillUploads } from './skillArchive'
import { hasDuplicateKnowledge, knowledgeIdentity, uniqueKnowledgeSelections } from '@/lib/knowledgeSelection'
import type { Implementation, ImplementationForm, ResourceCategoryOption, SkillUploads } from '@/types/developer'

interface ApiResponse<T> { status: string; message?: string; data: T }
export interface ServerSkill {
  knowledge_update_count?: number
  id: string | number; name: string; class_id: string | number; application_ids?: string[]; application_paso?: string; description: string
  instructions: string; resource_ids: (string | number)[]; resource_usage: string; compatibility: string
  definition_origin?: 'platform' | 'import'; technical_name: string; uploaded_resources: Implementation['uploadedResources']; knowledge_bases: Implementation['knowledgeBases']
  current_revision: number; skill_version_id: number; skill_markdown?: string; version: string | null; status: Implementation['status']; creator_id?: string; creator_login_name?: string; creator_name: string; updated_at: string
  backend_skill_id?: string | number; build_id?: string; build_origin?: 'backend'
  debug?: { id: string; runId: string; buildId?: string; skillVersionId?: number; resultExpired?: boolean; status: 'queued' | 'running' | 'passed' | 'failed' | 'timeout'; output: string; origin: 'backend' }
}
export interface DeveloperCatalogOption { id: string; name: string; test_stage_id?: number | null; test_stage_name?: string | null; test_stage_code?: string | null }
export const developerSkillStatuses: DeveloperCatalogOption[] = [
  { id: 'DRAFT', name: '草稿' }, { id: 'DEBUGGING', name: '调试中' },
  { id: 'DEBUG_SUCCESS', name: '调试成功' }, { id: 'DEBUG_FAILED', name: '调试失败' },
  { id: 'ONLINE', name: '已上线' }, { id: 'OFFLINE', name: '已下线' },
]
export interface DeveloperMetadata extends ApplicationDirectory { skill_classes: DeveloperCatalogOption[]; applications: DeveloperCatalogOption[]; resource_categories?: ResourceCategoryOption[]; filter_skill_classes?: DeveloperCatalogOption[]; statuses?: DeveloperCatalogOption[] }
export interface DeveloperFilters { name: string; classId: string; status: string; application: string }
export const emptyDeveloperFilters: DeveloperFilters = { name: '', classId: '', status: '', application: '' }

export class DeveloperCenterError extends Error {
  constructor(message: string, public statusCode?: number) { super(message) }
}
export interface DeveloperSkillPage {
  items: Implementation[]
  total: number
  page: number
  pageSize: number
  pages: number
}
export interface DeveloperDebugLink {
  run_id: string; skill_id: number; skill_version_id: number; version: string
  build_id: string; is_current_version: boolean; is_latest?: boolean; result_expired?: boolean; task: Record<string, unknown> | null
}

export function toImplementation(row: ServerSkill): Implementation {
  const applicationIds = row.application_ids ?? (row.application_paso ? [row.application_paso] : [])
  return {
    knowledgeUpdateCount: row.knowledge_update_count ?? 0,
    id: String(row.id), revision: row.current_revision, skillVersionId: row.skill_version_id, backendVersion: row.version ?? undefined, name: row.name, classId: String(row.class_id), applicationIds,
    system: applicationIds.includes('*') ? '全应用适用' : applicationIds[0] || '', team: '',
    technicalName: row.technical_name, description: row.description, instructions: row.instructions,
    resourceIds: [...new Set(row.resource_ids.map(knowledgeIdentity))], resourceUsage: row.resource_usage, compatibility: row.compatibility,
    definitionOrigin: row.definition_origin, uploadedResources: row.uploaded_resources ?? [], knowledgeBases: uniqueKnowledgeSelections(row.knowledge_bases ?? []), skillMarkdown: row.skill_markdown,
    version: row.version ?? '', modelTier: 'standard', status: row.status, creatorId: row.creator_id ?? row.creator_login_name,
    creatorName: row.creator_name, updatedAt: row.updated_at,
    backendSkillId: String(row.backend_skill_id ?? row.id), buildId: row.build_id,
    buildOrigin: row.build_origin, debug: row.debug ? { ...row.debug, buildId: row.debug.buildId ?? '', input: '',
      versionRegistered: !!row.debug.buildId, isCurrentVersion: !!row.debug.buildId && row.debug.buildId === row.build_id,
    } : undefined,
  }
}

function body(form: ImplementationForm) {
  if (hasDuplicateKnowledge(form.resourceIds) || hasDuplicateKnowledge((form.knowledgeBases ?? []).map(row => row.id))) {
    throw new DeveloperCenterError('同一个技能不能重复挂载同一个知识库', 400)
  }
  return { expected_revision: form.revision, name: form.name, class_id: Number(form.classId), application_ids: form.applicationIds ?? [], description: form.description,
    instructions: form.instructions, resource_ids: form.resourceIds.map(knowledgeIdentity), resource_usage: form.resourceUsage ?? '',
    compatibility: form.compatibility ?? '', technical_name: form.technicalName, uploaded_resources: (form.uploadedResources ?? []).map(row => ({ ...row, fileId: row.fileId ?? row.sourceId })),
    knowledge_bases: form.knowledgeBases ?? [], skill_markdown: form.skillMarkdown }
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const token = useAuthStore.getState().session?.token
  if (!hasSkillSession()) throw new DeveloperCenterError('平台认证未配置，请检查接口代理的token配置。')
  let response: Response
  try { response = await authFetch(path, { ...options, cache: options.cache ?? 'no-store', headers: { ...(options.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }), ...(token ? { token } : {}), ...options.headers } }) }
  catch (error) { if (options.signal?.aborted) throw error; throw new DeveloperCenterError('请求未完成，请检查网络连接后重试。', 0) }
  if (response.status === 401) {
    throw new DeveloperCenterError('平台凭证已失效，请重新登录。')
  }
  let result: ApiResponse<T>
  try { result = await response.json() } catch { throw new DeveloperCenterError('后端返回格式异常。') }
  if (!response.ok || result.status !== 'success') throw new DeveloperCenterError(result.message || '操作失败，请稍后重试。', response.status)
  return result.data
}

export async function listDeveloperSkillsPage(page = 1, pageSize = 10, filters: Partial<DeveloperFilters> = {}): Promise<DeveloperSkillPage> {
  const params = new URLSearchParams({ page: String(Math.max(1, page)), page_size: String(Math.max(1, pageSize)) })
  for (const [field, parameter] of [['name', 'name'], ['classId', 'class_id'], ['status', 'status'], ['application', 'application']] as const) {
    if (filters[field]?.trim()) params.set(parameter, filters[field]!.trim())
  }
  const result = await request<ServerSkill[] | { items: ServerSkill[]; total: number; page: number; page_size: number; pages: number }>(`/skills/developer/list-skills?${params.toString()}`)
  if (Array.isArray(result)) {
    const items = result.map(toImplementation)
    return { items, total: items.length, page: 1, pageSize: items.length || pageSize, pages: 1 }
  }
  return { items: result.items.map(toImplementation), total: result.total, page: result.page, pageSize: result.page_size, pages: result.pages }
}
// 保留数组返回形态，兼容旧的调试脚本与调用方；需要分页信息时使用 listDeveloperSkillsPage。
export async function listDeveloperSkills(page = 1, pageSize = 10) {
  return (await listDeveloperSkillsPage(page, pageSize)).items
}
export async function getDeveloperSkill(id: string) {
  return toImplementation(await request<ServerSkill>(`/skills/developer/get-skill?${new URLSearchParams({ skill_id: id })}`))
}
export async function getDeveloperMetadata() {
  const context = applicationRequestContext()
  const metadata = await request<DeveloperMetadata>('/skills/developer/get-form-metadata')
  publishApplicationDirectory(metadata, context)
  return { ...metadata, skill_classes: metadata.skill_classes.map(row => ({ ...row, id: String(row.id) })),
    statuses: metadata.statuses?.length ? metadata.statuses : developerSkillStatuses,
    filter_skill_classes: (metadata.filter_skill_classes ?? metadata.skill_classes).map(row => ({ ...row, id: String(row.id) })) }
}
export async function createDeveloperSkill(form: ImplementationForm) { return toImplementation(await request<ServerSkill>('/skills/developer/create-skill-draft', { method: 'POST', body: JSON.stringify(body(form)) })) }
export async function updateDeveloperSkill(id: string, form: ImplementationForm) { return toImplementation(await request<ServerSkill>('/skills/developer/save-skill', { method: 'POST', body: JSON.stringify({ ...body(form), skill_id: Number(id) }) })) }
export async function deleteDeveloperSkill(id: string) { await request<unknown>('/skills/developer/delete-skill-draft', { method: 'POST', body: JSON.stringify({ skill_id: Number(id) }) }) }
export async function offlineDeveloperSkill(id: string, reasonCode = 'ABILITY_DEFECT', reasonText?: string) {
  return toImplementation(await request<ServerSkill>('/skills/developer/offline-skill', { method: 'POST', body: JSON.stringify({ skill_id: Number(id), reason_code: reasonCode, reason_text: reasonText || null }) }))
}
export async function publishDeveloperSkill(id: string) { return toImplementation(await request<ServerSkill>('/skills/developer/publish-skill', { method: 'POST', body: JSON.stringify({ skill_id: Number(id) }) })) }
export async function recordDeveloperDebugResult(id: string, debug: NonNullable<Implementation['debug']>) {
  if (!debug.runId || debug.status === 'idle') return
  if (!debug.buildId && !debug.skillVersionId) throw new DeveloperCenterError('缺少本次任务实际使用的技能版本，不能登记。')
  const conversation = typeof debug.input === 'string' ? debug.input : debug.input.conversation
  const documents = typeof debug.input === 'string' ? [] : debug.input.documents
  return toImplementation(await request<ServerSkill>('/skills/developer/register-debug-run', {
    method: 'POST', body: JSON.stringify({ skill_id: Number(id), run_id: debug.runId, build_id: debug.buildId || null,
      skill_version_id: debug.skillVersionId, conversation_input: debug.conversationInput ?? conversation,
      request_document_count: debug.requestDocumentCount ?? documents.length })
  }))
}
export function getDeveloperDebugLink(id: string, runId: string, signal?: AbortSignal) {
  const params = new URLSearchParams({ skill_id: id, run_id: runId })
  return request<DeveloperDebugLink>(`/skills/developer/get-debug-run?${params}`, { signal })
}

export function getPlatformContext() { return request<{ id: string; name: string }>('/skills/developer/get-current-user') }
export async function persistSkillResources(form: ImplementationForm, uploads: SkillUploads): Promise<ImplementationForm> {
  const rows = form.uploadedResources ?? []
  if (!rows.some(row => !row.fileId || row.savedCategory !== row.category)) return form
  const restored = await restoreSkillUploads(form, uploads)
  const files = [...restored.references, ...restored.scripts]
  const saved = []
  for (const row of rows) {
    if (row.fileId && row.savedCategory === row.category) { saved.push(row); continue }
    const file = files.find(upload => upload.id === row.id)?.file
    if (!file || !row.category) throw new DeveloperCenterError('请补充资源文件及用途分类。')
    const data = new FormData(); data.append('files', file, row.name); data.append('categories', JSON.stringify([row.category]))
    const path = '/skills/developer/upload-resource-files'
    const result = await request<NonNullable<ImplementationForm['uploadedResources']>>(path, { method: 'POST', body: data })
    saved.push({ ...row, ...result[0], id: row.id, relativePath: row.relativePath, savedCategory: result[0].category, fileId: result[0].fileId })
  }
  return { ...form, uploadedResources: saved }
}
