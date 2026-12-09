import type { CreatorPackage } from '@/api/skillCreator'
import type { DeveloperCatalogOption } from '@/api/developerCenter'
import type { TestStage } from '@/types/skillClass'

const normalize = (value: string) => value.normalize('NFKC').trim().toLocaleLowerCase()

export function creatorImportDefaults(suggested: CreatorPackage['suggested_context'], classes: DeveloperCatalogOption[], stages: TestStage[]) {
  const byName = classes.filter(row => suggested.class_name && normalize(row.name) === normalize(suggested.class_name))
  const selected = classes.find(row => String(row.id) === String(suggested.class_id)) || (byName.length === 1 ? byName[0] : undefined)
  const stageId = selected ? selected.test_stage_id : suggested.test_stage_id
  const stageNames = stages.filter(row => suggested.test_stage_name && [row.name, row.code].some(name => normalize(name) === normalize(suggested.test_stage_name!)))
  const stage = stages.find(row => String(row.id) === String(stageId)) || (!selected && stageNames.length === 1 ? stageNames[0] : undefined)
  return { classId: selected ? String(selected.id) : '', stageId: stage ? String(stage.id) : '' }
}
