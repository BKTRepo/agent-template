import { useEffect, useState, type ReactNode } from 'react'
import Dialog from '@/components/developer/Dialog'
import ApplicationSelect from '@/components/developer/ApplicationSelect'
import SearchSelect from '@/components/developer/SearchSelect'
import { getDeveloperMetadata, type DeveloperMetadata } from '@/api/developerCenter'
import { getSkillClassMetadata } from '@/api/skillClasses'
import type { TestStage } from '@/types/skillClass'
import { creatorPackageImportValues } from '@/lib/creatorContext'
import { creatorChangedEvent, downloadCreatorPackage, getCreatorPackage, importCreatorPackage, type CreatorPackage, type CreatorResult } from '@/api/skillCreator'
import { taskFailureHint } from './ReplyDiagnostics'
import './skillCreator.css'

export function CreatorBanner({ onCreate, busy = false }: { onCreate: () => void; busy?: boolean }) {
  return <section className="creator-banner"><span aria-hidden="true">✦</span><div><strong>不确定怎么写？让 Skill Creator 帮你</strong><p>按所选大类契约生成骨架、配置与自测样例，生成后可一键导入。</p></div><button type="button" className="button primary" disabled={busy} onClick={onCreate}>用 AI 生成</button></section>
}

export function CreatorImportErrorDialog({ message, onClose }: { message: string; onClose: () => void }) {
  return <Dialog className="assistant-owned-dialog creator-import-error" title="导入失败" onClose={onClose} footer={<button className="button primary" onClick={onClose}>知道了</button>}>
    <p role="alert">{message.replace(/^\d{3}:\s*/, '')}</p>
  </Dialog>
}

export function CreatorPackageDialog({ value, importing, onClose }: { value: CreatorPackage; importing: boolean; onClose: () => void }) {
  const [importMode, setImportMode] = useState(importing && (value.validation.format_valid || !!value.imported_skill_id))
  const [row, setRow] = useState(value), [metadata, setMetadata] = useState<DeveloperMetadata>(), [stages, setStages] = useState<TestStage[]>([])
  const initial = creatorPackageImportValues(value)
  const [name, setName] = useState(initial.name), [application, setApplication] = useState(initial.application), [classId, setClassId] = useState(initial.classId)
  const [stageSelection, setStageSelection] = useState(initial.stageId)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [loaded, setLoaded] = useState(false)
  const [importError, setImportError] = useState('')
  const readOnly = !!row.imported_skill_id
  const stageId = readOnly ? (stageSelection ? Number(stageSelection) : undefined) : metadata?.skill_classes.find(item => String(item.id) === classId)?.test_stage_id
  const effectiveStage = readOnly ? stageSelection : stageId ? String(stageId) : stageSelection
  const fieldDisabled = readOnly || busy || !loaded
  const placeholder = readOnly ? loaded ? '未记录' : '正在加载…' : '请选择'
  const actualOption = (options: { id: string; name: string }[], id: string, label?: string | null) => id ? [{ id, name: label || options.find(item => String(item.id) === id)?.name || id }] : []
  const applicationOptions = actualOption(metadata?.applications || [], application, row.imported_context?.application_name || (application === '*' ? '全应用适用' : undefined))
  const classOptions = readOnly ? actualOption(metadata?.skill_classes || [], classId, row.imported_context?.class_name)
    : (metadata?.skill_classes || []).filter(item => !effectiveStage || !stageSelection || String(item.test_stage_id) === effectiveStage)
  const stageOptions = readOnly ? actualOption(stages, effectiveStage, row.imported_context?.test_stage_name) : stages
  useEffect(() => {
    let current = true
    if (importMode) void Promise.allSettled([getDeveloperMetadata(), getSkillClassMetadata(), getCreatorPackage(value.id)]).then(([catalogResult, classesResult, detailResult]) => {
      if (current) {
        if (detailResult.status === 'rejected') throw detailResult.reason
        const details = detailResult.value
        if (!details.imported_skill_id) {
          if (catalogResult.status === 'rejected') throw catalogResult.reason
          if (classesResult.status === 'rejected') throw classesResult.reason
        }
        const catalog = catalogResult.status === 'fulfilled' ? catalogResult.value : undefined
        const testStages = classesResult.status === 'fulfilled' ? classesResult.value.test_stages : []
        const defaults = creatorPackageImportValues(details, catalog?.skill_classes || [], testStages)
        setMetadata(catalog); setStages(testStages); setRow(details)
        setName(defaults.name); setApplication(defaults.application); setClassId(defaults.classId); setStageSelection(defaults.stageId); setLoaded(true)
      }
    }).catch(reason => { if (current) setImportError((reason as Error).message) })
    return () => { current = false }
  }, [value.id, importMode])
  async function downloadZip() {
    setBusy(true); setError('')
    try { await downloadCreatorPackage(row.id, row.name) } catch (reason) { setError((reason as Error).message) } finally { setBusy(false) }
  }
  async function confirm() {
    if (readOnly) return
    if (!stageId) { setImportError('所选大类未配置测试阶段，请先完善大类配置'); return }
    setBusy(true); setError('')
    try {
      await importCreatorPackage({ package_id: row.id, name, class_id: Number(classId), application_paso: application, test_stage_id: stageId })
      window.dispatchEvent(new Event(creatorChangedEvent)); onClose()
    } catch (reason) { setImportError((reason as Error).message) } finally { setBusy(false) }
  }
  return <><Dialog className="assistant-owned-dialog creator-dialog" title={importMode ? readOnly ? '查看导入信息' : '导入生成的 Skill' : '生成产出物'} subtitle={importMode ? readOnly ? '已成功导入，以下为导入时确认的信息，仅供查看。' : '导入后进入开发者中心，状态为草稿，可继续调试与发布。' : `${value.name} · ${row.files.length} 个文件`} onClose={onClose} busy={busy} footer={<>
    <span className="creator-footer-note">{importMode ? readOnly ? '导入信息仅供查看，不可修改。' : '同名技能不覆盖，请确认名称和归属。' : '导出完整 ZIP 技能包，也可直接一键导入。'}</span>
    <button className="button" disabled={busy} onClick={onClose}>{importMode && !readOnly ? '取消' : '关闭'}</button>
    {!importMode && <><button className="button" disabled={busy} onClick={() => void downloadZip()}>导出</button><button className="button primary" disabled={busy || (!readOnly && !row.validation.format_valid)} onClick={() => setImportMode(true)}>{readOnly ? '查看导入信息' : '一键导入'}</button></>}
    {importMode && <button className="button primary" disabled={fieldDisabled || !name.trim() || !application || !classId || !stageId} onClick={() => void confirm()}>{readOnly ? '已导入' : busy ? '正在导入…' : '导入为草稿'}</button>}
  </>}>
    {!row.validation.format_valid && <div className="error-banner" role="alert"><strong>已生成，需修正格式</strong><ul>{(row.validation.errors?.length ? row.validation.errors : ['技能包尚未通过格式校验']).map((message, index) => <li key={index}>{message}</li>)}</ul><p>文件已保留，可导出后修改，或在当前对话中继续让 AI 修正。通过校验后才能导入。</p></div>}
    {row.validation.runtime_error && <p className="error-banner" role="alert">{taskFailureHint(row.validation.runtime_error)} 已保留现有文件。</p>}
    {importMode && <p className="creator-source">来源：Skill Creator · {readOnly ? '归属以实际导入记录为准。' : <>包内文件将一并导入。{row.validation.contract_verified ? '契约校验通过。' : '格式校验通过，业务契约仍需按最终大类校验与调试。'}</>}</p>}
    {importMode && <div className="creator-fields"><label>技能名称 *<input value={name} maxLength={128} disabled={fieldDisabled} placeholder={readOnly ? placeholder : undefined} onChange={event => setName(event.target.value)} /></label><label>所属应用 *{readOnly ? <SearchSelect label="生成技能所属应用" options={applicationOptions} value={application} disabled placeholder={placeholder} onChange={setApplication} /> : <ApplicationSelect allowAll label="生成技能所属应用" options={metadata?.applications || []} value={application} disabled={fieldDisabled} onChange={setApplication} />}</label><label>所属技能大类 *<SearchSelect label="生成技能所属大类" options={classOptions} value={classId} placeholder={placeholder} disabled={fieldDisabled} onChange={id => { setClassId(id); setError('') }} /></label><label>测试阶段 *<SearchSelect label="生成技能测试阶段" options={stageOptions} value={effectiveStage} placeholder={placeholder} disabled={fieldDisabled} onChange={id => {
      setStageSelection(id); if (id !== String(stageId)) setClassId(''); setError('')
    }} /></label></div>}
    {importMode && <p className="helper-text">{readOnly ? '展示导入时确认的所属应用、技能大类和测试阶段，不可修改。' : <>{(row.suggested_context.class_name || row.suggested_context.test_stage_name) && '已按 AI 建议预填可匹配的大类与测试阶段，可调整。'}测试阶段以大类已发布配置为准，最终归属以本次确认为准。</>}</p>}
    <div className="creator-file-list" aria-label="包内文件">{row.files.map(item => <div key={item.path}><span><code>{item.type || item.path.split('.').pop()?.toUpperCase()}</code> <strong>{item.path}</strong><small>{item.usage || '技能包内文件'}</small></span><small>{(item.size / 1024).toFixed(1)} KB</small></div>)}</div>
    <p className="helper-text">包内文件会一并导入；PDF、Excel 等资料沿用平台导入规则确认去向，不会自动写入知识库。</p>
    {error && <p className="error-banner" role="alert">{error}</p>}
  </Dialog>{importError && <CreatorImportErrorDialog message={importError} onClose={() => setImportError('')} />}</>
}

export function CreatorResultCards({ value, metadata, onExport, exportBusy = false }: { value?: CreatorResult | null; metadata?: ReactNode; onExport?: (row: CreatorPackage) => void; exportBusy?: boolean }) {
  const [selected, setSelected] = useState<{ row: CreatorPackage; importing: boolean }>()
  const [exportError, setExportError] = useState(''), [downloading, setDownloading] = useState(false)
  async function download(row: CreatorPackage) {
    setDownloading(true); setExportError('')
    try { await downloadCreatorPackage(row.id, row.name) } catch (reason) { setExportError((reason as Error).message) } finally { setDownloading(false) }
  }
  if (!value?.packages?.length) return null
  return <div className="creator-results">{value.packages.map(row => <section className="creator-result" key={row.id}>
    <strong>{row.validation.runtime_error ? '运行异常，已保留产物' : row.validation.format_valid ? 'Skill 包已生成' : '已生成，需修正格式'}</strong><h3>{row.name}</h3><p>AI 建议：{row.suggested_context.class_name || '所属大类待确认'} · {row.suggested_context.test_stage_name || '测试阶段待确认'} · 未发布</p><p>{row.files.length} 个文件 · {row.validation.contract_verified ? '契约校验通过' : row.validation.format_valid ? '格式校验通过' : '格式校验未通过'}</p>
    {!row.validation.format_valid && <ul role="alert">{row.validation.errors?.map((message, index) => <li key={index}>{message}</li>)}</ul>}
    <div>{row.files.map(file => <code className="creator-file-tag" key={file.path}>{file.path}</code>)}</div>
    <div className="creator-package-actions"><button className="button small" disabled={exportBusy || downloading} onClick={() => onExport ? onExport(row) : void download(row)}>一键导出</button><button className="button primary small" disabled={exportBusy || downloading || (!row.imported_skill_id && !row.validation.format_valid)} onClick={() => setSelected({ row, importing: true })}>{row.imported_skill_id ? '查看导入信息' : '一键导入'}</button></div>
    {exportError && <p className="error-banner" role="alert">{exportError}</p>}
    {metadata && <footer className="creator-package-meta">{metadata}</footer>}
  </section>)}{selected && <CreatorPackageDialog key={`${selected.row.id}-${selected.importing}`} value={selected.row} importing={selected.importing} onClose={() => setSelected(undefined)} />}</div>
}
