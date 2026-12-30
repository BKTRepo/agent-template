import { request } from './developerCenter'
import type { ImportLimits, ImportUpload } from './skillImport'

export interface UpdateCandidate {
  update_token: string
  target: { skill_id: number; revision: number; name: string; class_id: number; application_paso: string }
  version: string | null
  expires_at: string
  files: { path: string; size: number }[]
  warnings?: string[]
}
export async function prepareSkillUpdate(skillId: string, revision: number, files: ImportUpload[], limits: ImportLimits) {
  if (!files.length) throw new Error('请选择完整技能文件、文件夹或 ZIP。')
  if (files.length > limits.max_files || files.reduce((sum, item) => sum + item.file.size, 0) > limits.max_batch_bytes || files.some(item => item.file.size > limits.max_file_bytes)) {
    throw new Error('文件数量或大小超过导入限制，请重新选择。')
  }
  const paths = files.map(item => item.path.normalize('NFKC').toLowerCase())
  if (new Set(paths).size !== paths.length) throw new Error('文件相对路径重复，请重新选择完整技能目录。')
  for (const row of files) await row.file.slice(0, 1).arrayBuffer()
  const mode = files.length === 1 && !files[0].path.includes('/') ? files[0].file.name.toLowerCase().endsWith('.zip') ? 'zip' : 'file' : 'directory'
  const body = new FormData()
  body.append('target_skill_id', skillId); body.append('expected_revision', String(revision))
  body.append('manifest', JSON.stringify({ upload_mode: mode, files: files.map((row, index) => ({ index, path: row.path })) }))
  files.forEach(row => body.append('files', row.file, row.file.name))
  return request<UpdateCandidate>('/skills/developer/import/update-prepare', { method: 'POST', body })
}
export function confirmSkillUpdate(candidate: UpdateCandidate, clientRequestId: string) {
  return request<{ skill_id: number; revision: number; status: 'DRAFT'; version: string | null }>('/skills/developer/import/update-confirm', {
    method: 'POST', body: JSON.stringify({ update_token: candidate.update_token, target_skill_id: candidate.target.skill_id,
      expected_revision: candidate.target.revision, client_request_id: clientRequestId }),
  })
}
