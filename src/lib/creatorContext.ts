import type { CreatorPackage } from '@/api/skillCreator'
import type { DeveloperCatalogOption } from '@/api/developerCenter'
import type { TestStage } from '@/types/skillClass'

const normalize = (value: string) => value.normalize('NFKC').trim().toLocaleLowerCase()

export function creatorPackageImportValues(row: CreatorPackage, classes: DeveloperCatalogOption[] = [], stages: TestStage[] = []) {
  if (row.imported_skill_id) {
    const actual = row.imported_context
    return { name: actual?.name || '', application: actual?.application_paso || '',
      classId: actual?.class_id != null ? String(actual.class_id) : '',
      stageId: actual?.test_stage_id != null ? String(actual.test_stage_id) : '' }
  }
  const defaults = creatorImportDefaults(row.suggested_context, classes, stages)
  return { name: row.suggested_context.name || row.name, application: row.suggested_context.application_paso || '', ...defaults }
}

export function creatorImportDefaults(suggested: CreatorPackage['suggested_context'], classes: DeveloperCatalogOption[], stages: TestStage[]) {
  const byName = classes.filter(row => suggested.class_name && normalize(row.name) === normalize(suggested.class_name))
  const selected = classes.find(row => String(row.id) === String(suggested.class_id)) || (byName.length === 1 ? byName[0] : undefined)
  const stageId = selected ? selected.test_stage_id : suggested.test_stage_id
  const stageNames = stages.filter(row => suggested.test_stage_name && [row.name, row.code].some(name => normalize(name) === normalize(suggested.test_stage_name!)))
  const stage = stages.find(row => String(row.id) === String(stageId)) || (!selected && stageNames.length === 1 ? stageNames[0] : undefined)
  return { classId: selected ? String(selected.id) : '', stageId: stage ? String(stage.id) : '' }
}
