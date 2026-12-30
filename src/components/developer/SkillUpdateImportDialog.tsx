import { useEffect, useRef, useState } from 'react'
import Dialog from './Dialog'
import { getDeveloperSkill } from '@/api/developerCenter'
import { discardSkillImport, getImportLimits, type ImportLimits, type ImportUpload } from '@/api/skillImport'
import { confirmSkillUpdate, prepareSkillUpdate, type UpdateCandidate } from '@/api/skillUpdateImport'
import type { Implementation } from '@/types/developer'
import { applicationText } from '@/lib/access'
import { useDeveloperStore } from '@/stores/developerStore'
import ImportWarnings from './ImportWarnings'

const sizeText = (size: number) => size < 1024 ? `${size} B` : `${(size / 1024).toFixed(1)} KB`
export default function SkillUpdateImportDialog({ value, onClose, onUpdated }: { value: Implementation; onClose: () => void; onUpdated: (name: string) => Promise<void> }) {
  const classes = useDeveloperStore(state => state.filterSkillClasses)
  const [skill, setSkill] = useState(value), [limits, setLimits] = useState<ImportLimits>(), [files, setFiles] = useState<ImportUpload[]>([])
  const [candidate, setCandidate] = useState<UpdateCandidate>(), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const fileInput = useRef<HTMLInputElement>(null), folderInput = useRef<HTMLInputElement>(null)
  const requestId = useRef(crypto.randomUUID()), receipt = useRef<string | undefined>(undefined), alive = useRef(true)
  useEffect(() => {
    alive.current = true
    void Promise.all([getImportLimits(), getDeveloperSkill(value.id)]).then(([config, row]) => { if (alive.current) { setLimits(config); setSkill(row) } }).catch(reason => { if (alive.current) setError((reason as Error).message) })
    return () => { alive.current = false; if (receipt.current) void discardSkillImport(receipt.current).catch(() => {}) }
  }, [value.id])
  async function choose(rows: ImportUpload[]) {
    if (!limits || !skill.revision || busy) return
    const selected = rows.filter(row => !/(^|\/)\.git\//.test(row.path) && !/(^|\/)(\.DS_Store|Thumbs\.db|desktop\.ini)$/i.test(row.path))
    setFiles(selected); setCandidate(undefined); setError(''); requestId.current = crypto.randomUUID()
    if (receipt.current) { void discardSkillImport(receipt.current).catch(() => {}); receipt.current = undefined }
    if (!selected.length) { setError('未选择可用文件。'); return }
    setBusy(true)
    try {
      const result = await prepareSkillUpdate(skill.id, skill.revision, selected, limits)
      if (!alive.current) { void discardSkillImport(result.update_token).catch(() => {}); return }
      receipt.current = result.update_token; setCandidate(result)
    } catch (reason) { if (alive.current) setError((reason as Error).message) } finally { if (alive.current) setBusy(false) }
  }
  async function confirm() {
    if (!candidate) return
    setBusy(true); setError('')
    try { await confirmSkillUpdate(candidate, requestId.current); receipt.current = undefined; await onUpdated(candidate.target.name) }
    catch (reason) { if (alive.current) setError((reason as Error).message) } finally { if (alive.current) setBusy(false) }
  }
  const directories = new Set(files.filter(row => row.path.includes('/')).map(row => row.path.split('/')[0]))
  return <Dialog title="导入更新" subtitle="完整替换当前技能内容，确认后保存为草稿。" busy={busy} onClose={onClose} footer={<>
    <button className="button" disabled={busy} onClick={onClose}>取消</button><button className="button primary" disabled={busy || !candidate} onClick={() => void confirm()}>{busy ? '正在处理…' : '确认覆盖更新'}</button>
  </>}>
    <section className="creator-report-heading"><div><strong>{skill.name}</strong><small>{classes.find(row => String(row.id) === String(skill.classId))?.name || skill.classId} · {applicationText(skill)} · {skill.version ? `当前 v${skill.version}` : '尚未发布'}</small></div></section>
    <p className="creator-update-warning">当前技能内容和资源将按新包全量替换；旧包中未包含的文件不再挂载。原内容保留在版本历史，本期不支持回滚。导入后转为草稿，当前对外版本不变，上线时才更新。</p>
    <input ref={fileInput} type="file" multiple hidden disabled={busy} onChange={event => { const rows = Array.from(event.target.files || []); event.target.value = ''; void choose(rows.map(file => ({ file, path: file.name }))) }} />
    <input ref={folderInput} type="file" multiple hidden disabled={busy} {...{ webkitdirectory: '' }} onChange={event => { const rows = Array.from(event.target.files || []); event.target.value = ''; void choose(rows.map(file => ({ file, path: file.webkitRelativePath || file.name }))) }} />
    <div className="skill-import-drop" onDragOver={event => event.preventDefault()} onDrop={event => {
      event.preventDefault(); if (busy) return
      if (Array.from(event.dataTransfer.items).some(item => item.webkitGetAsEntry()?.isDirectory)) { setError('拖拽仅支持文件，请使用“选择文件夹”上传目录。'); return }
      void choose(Array.from(event.dataTransfer.files).map(file => ({ file, path: file.name })))
    }}><strong>拖入完整技能文件，或选择文件／文件夹</strong><p>支持 SKILL.md、ZIP 技能包及完整技能目录，保留包内相对路径。</p><div className="section-actions"><button className="button" disabled={busy || !limits || !skill.revision} onClick={() => fileInput.current?.click()}>选择文件</button><button className="button" disabled={busy || !limits || !skill.revision} onClick={() => folderInput.current?.click()}>选择文件夹</button></div></div>
    {!!files.length && <section><p>已选 {files.length} 个文件 · 来自 {directories.size} 个目录</p><div className="creator-file-list">{files.map(row => <div key={row.path}><code>{row.file.name.split('.').pop()?.toUpperCase()}</code><span>{row.file.name}<small>{row.path.includes('/') ? row.path.slice(0, row.path.lastIndexOf('/')) : '根目录'}</small></span><small>{sizeText(row.file.size)}</small></div>)}</div></section>}
    {candidate && <p className="helper-text">校验通过，识别到 {candidate.files.length} 个包内文件；将覆盖当前技能，不新建其他技能。</p>}
    <ImportWarnings warnings={candidate?.warnings}/>
    {error && <p className="error-banner" role="alert">{error}</p>}
  </Dialog>
}
