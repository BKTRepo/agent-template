import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ChevronRight, FileText, X } from 'lucide-react'
import { fromArtifact } from '@/api/assistantArtifacts'
import { creatorChangedEvent, downloadCreatorPackage, getCreatorFile, getCreatorPackage, getCreatorSheet, readCreatorFile, saveCreatorFile, type CreatorPackage, type CreatorResult } from '@/api/skillCreator'
import type { ArtifactRevision, AssistantArtifact } from '@/types/assistantArtifact'
import Dialog from '@/components/developer/Dialog'
import ArtifactFileDrawer from './ArtifactFileDrawer'
import ArtifactReadOnlyDrawer from './ArtifactReadOnlyDrawer'
import ArtifactWorkbench from './ArtifactWorkbench'
import { CreatorResultCards } from './CreatorDialogs'

type ExtraArtifact = { artifactId: string; fileName: string }
type PackageFile = { id: string; path: string }

export function CreatorFileList({ id, packages, extras, onSelect, onExtra, onClose }: {
  id: string; packages: CreatorPackage[]; extras: ExtraArtifact[]
  onSelect: (file: PackageFile) => void; onExtra: (file: ExtraArtifact) => void; onClose: () => void
}) {
  const close = useRef<HTMLButtonElement>(null)
  useEffect(() => { close.current?.focus() }, [])
  const count = packages.reduce((total, row) => total + row.files.length, 0) + extras.length
  return <aside className="aip-artifact-list" id={id} aria-label="产物列表"
    onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onClose() } }}>
    <header><h3>产物（{count}）</h3><button ref={close} type="button" className="aip-action ghost" aria-label="关闭产物列表" onClick={onClose}><X size={15} /></button></header>
    <ul>{packages.flatMap(row => row.files.map(item => <li key={`${row.id}:${item.path}`}>
      <button type="button" title={packages.length > 1 ? `${row.name} / ${item.path}` : item.path} onClick={() => onSelect({ id: row.id, path: item.path })}>
        <FileText size={15} /><span>{item.path.split('/').pop()}</span>
      </button>
    </li>))}{extras.map(item => <li key={`artifact:${item.artifactId}`}>
      <button type="button" title={item.fileName} onClick={() => onExtra(item)}><FileText size={15} /><span>{item.fileName.split('/').pop()}</span></button>
    </li>)}</ul>
  </aside>
}

export default function CreatorOutput({ value, answer, actions, metadata, artifacts = [], listOpen, onListOpenChange, listContainer }: {
  value: CreatorResult; answer: ReactNode; actions: ReactNode; metadata: ReactNode; artifacts?: ExtraArtifact[]
  listOpen: boolean; onListOpenChange: (open: boolean) => void; listContainer: HTMLElement | null
}) {
  const [packages, setPackages] = useState(value.packages)
  const listId = useId()
  const listTrigger = useRef<HTMLButtonElement>(null)
  const closeList = () => { onListOpenChange(false); listTrigger.current?.focus() }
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
      <footer className="creator-answer-actions"><button ref={listTrigger} type="button" className="aip-artifact-summary" aria-expanded={listOpen} aria-controls={listOpen ? listId : undefined} onClick={() => onListOpenChange(!listOpen)}>查看产出物（{count}）<ChevronRight size={14} /></button><div className="creator-answer-tools">{actions}</div></footer>
    </section>
    {listOpen && listContainer && createPortal(<CreatorFileList id={listId} packages={packages} extras={extras} onClose={closeList}
      onSelect={file => { setSelected(file); closeList() }} onExtra={item => { setExtra(item); closeList() }} />, listContainer)}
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
