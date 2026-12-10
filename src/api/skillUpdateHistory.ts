import { request } from './developerCenter'

export interface SkillUpdateHistoryItem {
  publication_id: number
  event_type: 'publish' | 'import_update' | 'version_update'
  from_version: string | null
  to_version: string | null
  published_at: string
  source: 'platform' | 'local_import' | 'skill_creator' | null
  source_label: string
  file_count: number | null
}

export interface SkillUpdateHistory {
  skill_id: number
  name: string
  class_name: string
  latest_published_version: string | null
  items: SkillUpdateHistoryItem[]
  total: number
  page: number
  page_size: number
  pages: number
}

export function getSkillUpdateHistory(skillId: string, page = 1, signal?: AbortSignal) {
  const params = new URLSearchParams({ skill_id: skillId, page: String(page), page_size: '20' })
  return request<SkillUpdateHistory>(`/skills/catalog/list-update-history?${params}`, { signal })
}
