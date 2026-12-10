import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { ChevronRight, X } from 'lucide-react'
import { fromArtifact } from '@/api/assistantArtifacts'
import { creatorChangedEvent, downloadCreatorPackage, getCreatorFile, getCreatorPackage, getCreatorSheet, readCreatorFile, saveCreatorFile, type CreatorPackage, type CreatorResult } from '@/api/skillCreator'
import type { ArtifactRevision, AssistantArtifact } from '@/types/assistantArtifact'
import Dialog from '@/components/developer/Dialog'
import ArtifactFileDrawer from './ArtifactFileDrawer'
import ArtifactReadOnlyDrawer from './ArtifactReadOnlyDrawer'
import ArtifactWorkbench from './ArtifactWorkbench'
import { CreatorResultCards } from './CreatorDialogs'

type ExtraArtifact = { artifactId: string; fileName: string }
export default function CreatorOutput({ value, answer, actions, metadata, artifacts = [] }: {
  value: CreatorResult; answer: ReactNode; actions: ReactNode; metadata: ReactNode; artifacts?: ExtraArtifact[]
}) {
  const [packages, setPackages] = useState(value.packages)
  const [listOpen, setListOpen] = useState(false)
  const [selected, setSelected] = useState<{ id: string; path: string }>()
  const [extra, setExtra] = useState<ExtraArtifact>()
  const [file, setFile] = useState<AssistantArtifact>()
  const [packageHash, setPackageHash] = useState('')
  const [error, setError] = useState(''), [loading, setLoading] = useState(false)
  const [editState, setEditState] = useState({ dirty: false, saving: false })
  const [exporting, setExporting] = useState(false), [exportTarget, setExportTarget] = useState<CreatorPackage>()
  useEffect(() => { setPackages(value.packages) }, [value])
  useEffect(() => {
    let current = true
    const refresh = () => { void Promise.all(packages.map(row => getCreatorPackage(row.id))).then(rows => {
      if (current) setPackages(rows)
    }).catch(reason => { if (current) setError((reason as Error).message) }) }
    window.addEventListener(creatorChangedEvent, refresh)
    return () => { current = false; window.removeEventListener(creatorChangedEvent, refresh) }
  }, [packages])
  useEffect(() => {
    if (!selected) return
    let current = true
    setLoading(true); setError(''); setFile(undefined)
    void getCreatorFile(selected.id, selected.path).then(detail => {
      if (current) { setFile(fromArtifact(detail)); setPackageHash(detail.package_hash) }
    }).catch(reason => { if (current) setError((reason as Error).message) })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [selected])
  const onEditState = useCallback((dirty: boolean, saving: boolean) => setEditState({ dirty, saving }), [])
  const loadSheet = useCallback((revision: ArtifactRevision, index: number, offset: number, columnOffset: number, signal: AbortSignal) =>
    getCreatorSheet(selected!.id, selected!.path, packageHash, revision, index, offset, columnOffset, signal), [selected, packageHash])
  const loadFile = useCallback((signal: AbortSignal) => readCreatorFile(selected!.id, selected!.path, signal), [selected])
  const closeFile = () => { setSelected(undefined); setFile(undefined); setEditState({ dirty: false, saving: false }); setError('') }
  async function download(row: CreatorPackage) {
    setExporting(true); setError('')
    try { await downloadCreatorPackage(row.id, row.name) } catch (reason) { setError((reason as Error).message) }
    finally { setExporting(false); setExportTarget(undefined) }
  }
  const packageNames = new Set(packages.flatMap(row => row.files.map(item => item.path.split('/').pop())))
  const extras = artifacts.filter(item => !['_creator_validation.json', '_artifacts.json', 'skill.zip'].includes(item.fileName.split('/').pop() || '') && !packageNames.has(item.fileName.split('/').pop()))
  const count = packages.reduce((total, row) => total + row.files.length, 0) + extras.length
  return <div className="creator-output">
    <section className="creator-answer-card">
      {answer}
      <footer className="creator-answer-actions"><button type="button" className="aip-artifact-summary" aria-expanded={listOpen} onClick={() => setListOpen(open => !open)}>查看产出物（{count}）<ChevronRight size={14} /></button><div className="creator-answer-tools">{actions}</div></footer>
      {listOpen && <aside className="creator-output-files" aria-label="产出物列表"><header><strong>产出物（{count}）</strong><button type="button" className="aip-action" aria-label="关闭产出物列表" onClick={() => setListOpen(false)}><X size={14} /></button></header>
        {packages.map(row => <div key={row.id}>{packages.length > 1 && <strong>{row.name}</strong>}{row.files.map(item => <button type="button" key={item.path} onClick={() => { setSelected({ id: row.id, path: item.path }); setListOpen(false) }}>{item.path}</button>)}</div>)}
        {extras.map(item => <button type="button" key={item.artifactId} onClick={() => { setExtra(item); setListOpen(false) }}>{item.fileName}</button>)}
      </aside>}
    </section>
    <CreatorResultCards value={{ packages }} metadata={metadata} exportBusy={exporting || editState.saving} onExport={row => editState.dirty ? setExportTarget(row) : void download(row)} />
    {!selected && error && <p className="error-banner" role="alert">{error}</p>}
    {selected && !file && <Dialog className="assistant-owned-dialog" title={selected.path} onClose={closeFile} footer={<button className="button" onClick={closeFile}>关闭</button>}>
      {loading ? <p role="status">正在读取产出物…</p> : <p role="alert" className="error-banner">{error}<button className="button" onClick={() => setSelected({ ...selected })}>重试</button></p>}
    </Dialog>}
    {selected && file && (file.editor === 'download' ? <ArtifactReadOnlyDrawer artifact={file} onClose={closeFile} toolbar={() => null} actionBusy={exporting} actionError={error} loadFile={loadFile}
      unsupportedMessage="暂不支持预览此格式的文件，可通过“一键导出”下载技能包后查看。" /> : file.editor !== 'cases' && <ArtifactFileDrawer artifact={file} onClose={closeFile} toolbar={() => null} actionBusy={exporting} actionError={error} loadSheet={loadSheet} onEditState={onEditState}
      onSave={async (revision, changes) => {
        const result = await saveCreatorFile(selected.id, selected.path, packageHash, revision, changes)
        if (result.file.editor === 'cases' || result.file.editor === 'download') throw new Error('保存响应与文件格式不匹配')
        setPackageHash(result.packageHash); setPackages(rows => rows.map(row => row.id === result.package.id ? result.package : row))
        return result.file
      }} />)}
    {extra && <ArtifactWorkbench artifactId={extra.artifactId} fileName={extra.fileName} onClose={() => setExtra(undefined)} />}
    {exportTarget && <Dialog className="assistant-owned-dialog" title="导出已保存内容" onClose={() => setExportTarget(undefined)} footer={<><button className="button" onClick={() => setExportTarget(undefined)}>继续编辑</button><button className="button primary" disabled={exporting} onClick={() => void download(exportTarget)}>导出已保存版本</button></>}><p>当前有未保存的修改，导出仅包含已保存的内容。</p></Dialog>}
  </div>
}
