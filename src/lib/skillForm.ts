import type { DebugInput, ImplementationForm, ResourceCategoryOption, UploadedResource } from '@/types/developer'
import { hasDuplicateKnowledge } from './knowledgeSelection'

export function hasDebugInput(input: DebugInput | string) {
  if (typeof input === 'string') return !!input.trim()
  return !!input.conversation.trim() || input.documents.length > 0
}

const normalizedName = (value: string) => value.trim().normalize('NFKC').trim().toLowerCase()
export const resourceExtensions = ['.py', '.js', '.sh', '.bash', '.ps1', '.zip', '.whl', '.gz', '.tgz', '.tar', '.md', '.txt', '.json', '.csv', '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.webp']
// 定稿中“资源上传”明确允许的 Skill 附件格式。
export const skillResourceExtensions = ['.py', '.js', '.md', '.xlsx', '.docx', '.png', '.jpg', '.jpeg', '.yaml', '.yml', '.jar', '.class', '.pyc', '.json', '.csv', '.txt']
// 在线调试仅接收当前 Office 格式，避免旧版 .doc/.xls 文档解析不稳定。
export const documentExtensions = ['.pdf', '.docx', '.md', '.txt', '.xlsx', '.json']
export interface ResourceFileLimits { maxFileBytes?: number; maxFiles?: number; maxTotalBytes?: number }
export const mountedResourceLimit = 50
export const skillResourceLimits: ResourceFileLimits = { maxFiles: mountedResourceLimit, maxFileBytes: 50 * 1024 * 1024, maxTotalBytes: 50 * 1024 * 1024 }
// 调试文档的格式独立于资源上传，但沿用 50MB 单文件、总量限制；最多 10 份。
export const debugDocumentLimits: ResourceFileLimits = { ...skillResourceLimits, maxFiles: 10 }
// 知识库所有文件合计最多 200 MB，不限制文件数量。
export const knowledgeFileLimits: ResourceFileLimits = { maxFileBytes: 200 * 1024 * 1024, maxTotalBytes: 200 * 1024 * 1024 }
export const knowledgeExtensions = ['.pdf', '.docx', '.md', '.txt', '.xlsx']
export function validateSkillForm(form: ImplementationForm, existing: { id: string; name: string; pendingChanges?: { name: string } }[], id?: string, draft = false, categories?: ResourceCategoryOption[]) {
  const errors: Record<string, string> = {}
  void draft
  if (!form.classId) errors.classId = '请选择所属技能大类'
  if (!form.name.trim()) errors.name = '技能名称不能为空'
  else if (existing.some(item => item.id !== id && (normalizedName(item.name) === normalizedName(form.name) || (item.pendingChanges && normalizedName(item.pendingChanges.name) === normalizedName(form.name))))) errors.name = '该技能名称已存在，请更换'
  if (form.name.trim().length > 128) errors.name = '技能名称最长 128 个字符'
  if (!form.description?.trim()) errors.description = '请填写描述'
  // 草稿可保存未填写完的指令和使用说明；进入调试前执行完整校验。
  if (!form.instructions.trim()) errors.instructions = '请填写执行指令'
  if (form.instructions.length > 100000) errors.instructions = '执行指令最长 100000 个字符'
  if (!form.resourceUsage?.trim()) errors.resourceUsage = '请填写资源使用说明'
  if (hasDuplicateKnowledge(form.resourceIds) || hasDuplicateKnowledge((form.knowledgeBases ?? []).map(row => row.id))) errors.resourceIds = '同一个技能不能重复挂载同一个知识库'
  if (form.uploadedResources?.some(file => !file.category?.trim() || (categories && !categories.some(option => option.name === file.category)))) errors.uploadedResources = '请为每份上传资源选择已启用的用途分类'
  if (form.uploadedResources?.some(file => file.size > skillResourceLimits.maxFileBytes!) || (form.uploadedResources ?? []).reduce((sum, file) => sum + file.size, 0) > skillResourceLimits.maxTotalBytes!) errors.uploadedResources = '单个资源文件及资源总大小均不能超过 50 MB'
  if ((form.uploadedResources?.length ?? 0) > mountedResourceLimit) errors.uploadedResources = `每个技能最多挂载 ${mountedResourceLimit} 个资源文件`
  if (!id && !(form.applicationIds?.[0] || '').trim()) errors.applicationIds = '请选择所属应用'
  if ((form.applicationIds?.length ?? 0) > 1) errors.applicationIds = '请选择一个所属应用'
  if ((form.resourceUsage?.length ?? 0) > 10000) errors.resourceUsage = '资源使用说明最长 10000 个字符'
  if ((form.compatibility?.length ?? 0) > 5000) errors.compatibility = '运行环境要求最长 5000 个字符'
  return errors
}
export function validateResourceFiles(files: File[], existing: UploadedResource[], extensions = resourceExtensions, limits = skillResourceLimits) {
  const accepted: File[] = []
  const errors: string[] = []
  const names = new Set(existing.map(file => normalizedName(file.name)))
  let total = existing.reduce((sum, file) => sum + file.size, 0)
  for (const file of files) {
    if (!extensions.some(extension => file.name.toLowerCase().endsWith(extension))) { errors.push(`${file.name}：不支持此文件类型`); continue }
    if (/[\\/<>:"|?*\x00-\x1f\x7f]/.test(file.name) || /[. ]$/.test(file.name) || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])\./i.test(file.name)) { errors.push(`${file.name}：文件名无效`); continue }
    if (file.size === 0) { errors.push(`${file.name}：资源文件为空`); continue }
    if (names.has(normalizedName(file.name))) { errors.push(`${file.name}：同名资源已存在，请先移除旧文件`); continue }
    if (limits.maxFileBytes !== undefined && file.size > limits.maxFileBytes) { errors.push(`${file.name}：单个文件不能超过 ${limits.maxFileBytes / 1024 / 1024} MB`); continue }
    if (limits.maxFiles !== undefined && existing.length + accepted.length >= limits.maxFiles) { errors.push(`最多上传 ${limits.maxFiles} 个文件`); continue }
    if (limits.maxTotalBytes !== undefined && total + file.size > limits.maxTotalBytes) { errors.push(`总大小不能超过 ${limits.maxTotalBytes / 1024 / 1024} MB`); continue }
    accepted.push(file); names.add(normalizedName(file.name)); total += file.size
  }
  return { accepted, errors }
}
