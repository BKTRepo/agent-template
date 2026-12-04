import { useEffect, useState } from 'react'
import Dialog from '@/components/developer/Dialog'
import ApplicationSelect from '@/components/developer/ApplicationSelect'
import SearchSelect from '@/components/developer/SearchSelect'
import { getDeveloperMetadata, type DeveloperMetadata } from '@/api/developerCenter'
import { getSkillClassMetadata } from '@/api/skillClasses'
import type { TestStage } from '@/types/skillClass'
import { creatorChangedEvent, downloadCreatorFile, downloadCreatorPackage, getCreatorPackage, importCreatorPackage, previewCreatorFile, type CreatorPackage, type CreatorResult } from '@/api/skillCreator'
import './skillCreator.css'

export function CreatorBanner({ onCreate, busy = false }: { onCreate: () => void; busy?: boolean }) {
  return <section className="creator-banner"><span aria-hidden="true">✦</span><div><strong>不确定怎么写？让 Skill Creator 帮你</strong><p>按所选大类契约生成骨架、配置与自测样例，生成后可一键导入。</p></div><button type="button" className="button primary" disabled={busy} onClick={onCreate}>用 AI 生成</button></section>
}

export function CreatorPackageDialog({ value, importing, onClose }: { value: CreatorPackage; importing: boolean; onClose: () => void }) {
  const [importMode, setImportMode] = useState(importing)
  const [row, setRow] = useState(value), [metadata, setMetadata] = useState<DeveloperMetadata>(), [stages, setStages] = useState<TestStage[]>([])
  const [name, setName] = useState(value.suggested_context.name || value.name), [application, setApplication] = useState(value.suggested_context.application_paso || ''), [classId, setClassId] = useState(String(value.suggested_context.class_id || ''))
  const [stageSelection, setStageSelection] = useState(String(value.suggested_context.test_stage_id || ''))
  const [file, setFile] = useState(value.files[0]?.path || ''), [contents, setContents] = useState(''), [error, setError] = useState(''), [busy, setBusy] = useState(false), [reading, setReading] = useState(false), [loaded, setLoaded] = useState(false)
  const stageId = metadata?.skill_classes.find(item => String(item.id) === classId)?.test_stage_id
  const effectiveStage = stageId ? String(stageId) : stageSelection
  useEffect(() => {
    let current = true
    if (importMode) void Promise.all([getDeveloperMetadata(), getSkillClassMetadata(), getCreatorPackage(value.id)]).then(([catalog, classes, details]) => {
      if (current) { setMetadata(catalog); setStages(classes.test_stages); setRow(details); setLoaded(true) }
    }).catch(reason => { if (current) setError((reason as Error).message) })
    return () => { current = false }
  }, [value.id, importMode])
  useEffect(() => {
    if (importMode || !file) return
    let current = true; setReading(true); setError('')
    void previewCreatorFile(value.id, file).then(result => { if (current) setContents(result.text ?? result.reason ?? '请下载查看') }).catch(reason => { if (current) setError((reason as Error).message) }).finally(() => { if (current) setReading(false) })
    return () => { current = false }
  }, [value.id, file, importMode])
  async function downloadZip() {
    setBusy(true); setError('')
    try { await downloadCreatorPackage(row.id, row.name) } catch (reason) { setError((reason as Error).message) } finally { setBusy(false) }
  }
  async function confirm() {
    if (!stageId) { setError('所选大类未配置测试阶段，请先完善大类配置'); return }
    setBusy(true); setError('')
    try {
      await importCreatorPackage({ package_id: row.id, name, class_id: Number(classId), application_paso: application, test_stage_id: stageId })
      window.dispatchEvent(new Event(creatorChangedEvent)); onClose()
    } catch (reason) { setError((reason as Error).message) } finally { setBusy(false) }
  }
  return <Dialog className="assistant-owned-dialog creator-dialog" title={importMode ? '导入生成的 Skill' : '生成产出物'} subtitle={importMode ? '导入后进入开发者中心，状态为草稿，可继续调试与发布。' : `${value.name} · ${row.files.length} 个文件`} onClose={onClose} busy={busy} footer={<>
    <span className="creator-footer-note">{importMode ? '同名技能不覆盖，请确认名称和归属。' : '导出完整 ZIP 技能包，也可直接一键导入。'}</span>
    <button className="button" disabled={busy} onClick={onClose}>{importMode ? '取消' : '关闭'}</button>
    {!importMode && <><button className="button" disabled={busy} onClick={() => void downloadZip()}>导出</button><button className="button primary" disabled={busy} onClick={() => setImportMode(true)}>一键导入</button></>}
    {importMode && <button className="button primary" disabled={busy || !loaded || !name.trim() || !application || !classId || !stageId} onClick={() => void confirm()}>{busy ? '正在导入…' : row.imported_skill_id ? '已导入，返回草稿' : '导入为草稿'}</button>}
  </>}>
    {importMode && <p className="creator-source">来源：Skill Creator · 包内文件将一并导入。{row.validation.contract_verified ? '契约校验通过。' : '格式校验通过，业务契约仍需按最终大类校验与调试。'}</p>}
    {importMode && <div className="creator-fields"><label>技能名称 *<input value={name} maxLength={128} disabled={busy} onChange={event => setName(event.target.value)} /></label><label>所属应用 *<ApplicationSelect allowAll label="生成技能所属应用" options={metadata?.applications || []} value={application} disabled={busy} onChange={setApplication} /></label><label>所属技能大类 *<SearchSelect label="生成技能所属大类" options={metadata?.skill_classes || []} value={classId} disabled={busy} onChange={id => { setClassId(id); setError('') }} /></label><label>测试阶段 *<SearchSelect label="生成技能测试阶段" options={stages} value={effectiveStage} disabled={busy} onChange={id => {
      setStageSelection(id); if (id !== String(stageId)) setClassId(''); setError('')
    }} /></label></div>}
    {importMode && <p className="helper-text">测试阶段以所选技能大类的已发布配置为准。导入确认的信息作为最终归属。</p>}
    <div className="creator-file-list" aria-label="包内文件">{row.files.map(item => <button key={item.path} className={!importMode && file === item.path ? 'selected' : ''} disabled={importMode} onClick={() => setFile(item.path)}><span><code>{item.type || item.path.split('.').pop()?.toUpperCase()}</code> <strong>{item.path}</strong><small>{item.usage || '技能包内文件'}</small></span><small>{(item.size / 1024).toFixed(1)} KB</small></button>)}</div>
    {!importMode && <><pre className="creator-preview">{reading ? '正在读取…' : contents}</pre><button className="button small" disabled={!file || reading || busy} onClick={() => void downloadCreatorFile(row.id, file).catch(reason => setError((reason as Error).message))}>下载此文件</button></>}
    <p className="helper-text">包内文件会一并导入；PDF、Excel 等资料沿用平台导入规则确认去向，不会自动写入知识库。</p>
    {error && <p className="error-banner" role="alert">{error}</p>}
  </Dialog>
}

export function CreatorResultCards({ value }: { value?: CreatorResult | null }) {
  const [selected, setSelected] = useState<{ row: CreatorPackage; importing: boolean }>()
  if (!value?.packages?.length) return null
  return <div className="creator-results">{value.packages.map(row => <section className="creator-result" key={row.id}>
    <strong>Skill 包已生成</strong><h3>{row.name}</h3><p>{row.suggested_context.class_name || '所属大类待确认'} · {row.suggested_context.test_stage_name || '测试阶段待确认'} · 未发布</p><p>{row.files.length} 个文件 · {row.validation.contract_verified ? '契约校验通过' : row.validation.format_valid ? '格式校验通过' : '等待校验'}</p>
    <div>{row.files.slice(0, 3).map(file => <code className="creator-file-tag" key={file.path}>{file.path}</code>)}{row.files.length > 3 && <code className="creator-file-tag">+{row.files.length - 3}</code>}</div>
    <button className="button small" onClick={() => setSelected({ row, importing: false })}>查看产出物</button><button className="button primary small" onClick={() => setSelected({ row, importing: true })}>{row.imported_skill_id ? '查看导入信息' : '一键导入'}</button>
  </section>)}{selected && <CreatorPackageDialog key={`${selected.row.id}-${selected.importing}`} value={selected.row} importing={selected.importing} onClose={() => setSelected(undefined)} />}</div>
}
