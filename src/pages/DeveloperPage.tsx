import { CreatorBanner } from '@/components/assistant/CreatorDialogs'
import { openSkillCreator, launchCreator, creatorChangedEvent } from '@/api/skillCreator'
import ApplicationSelect from '@/components/developer/ApplicationSelect'
import { useAssistantPageObject } from '@/stores/assistantContextStore'
import { useEffect, useRef, useState } from 'react'
import { ArrowRight, Check, LoaderCircle, Plus, RefreshCw, Sparkles, Upload } from 'lucide-react'
import Dialog from '@/components/developer/Dialog'
import ListPagination from '@/components/common/ListPagination'
import DebugDialog from '@/components/developer/DebugDialog'
import SkillFields from '@/components/developer/SkillFields'
import SkillPolishDialog from '@/components/developer/SkillPolishDialog'
import SkillImportDialog from '@/components/developer/SkillImportDialog'
import SkillUpdateImportDialog from '@/components/developer/SkillUpdateImportDialog'
import SkillClassPanel from '@/components/developer/classes/SkillClassPanel'
import { getSkillClass } from '@/api/skillClasses'
import { useSkillClassStore } from '@/stores/skillClassStore'
import type { SkillClassDetail } from '@/types/skillClass'
import ImplementationSummaryCells, { implementationSummaryHeaders } from '@/components/developer/ImplementationSummaryCells'
import SearchSelect from '@/components/developer/SearchSelect'
import { restoreSkillUploads } from '@/api/skillArchive'
import { canViewKnowledge } from '@/lib/access'
import { useAccessStore } from '@/stores/accessStore'
import { useKnowledgeStore } from '@/stores/knowledgeStore'
import { skillResourceExtensions, validateResourceFiles, validateSkillForm } from '@/lib/skillForm'
import { checkSkillName, ensureSkill, readSkillDefinition, saveSkillDefinition, SkillApiError } from '@/api/skillClient'
import { hasSkillSession, skillAccount, skillBackendEnabled } from '@/api/skillSession'
import { generateSkill } from '@/api/developer'
import { polishKeys, polishText, type SkillPolishText } from '@/api/skillPolish'
import { getDeveloperSkill, persistSkillResources, createDeveloperSkill, deleteDeveloperSkill, offlineDeveloperSkill, publishDeveloperSkill, updateDeveloperSkill, emptyDeveloperFilters, developerSkillStatuses, type DeveloperFilters } from '@/api/developerCenter'
import { useDeveloperStore } from '@/stores/developerStore'
import { readBlob, saveBlobs } from '@/lib/resourceStorage'
import type { Implementation, ImplementationForm, SkillUploads } from '@/types/developer'

const steps = ['新建技能', '自测调试', '上线']
const blankForm = (team: string): ImplementationForm => ({ classId: '', name: '', technicalName: `skill-${crypto.randomUUID()}`, system: '核心系统', team, version: '1.0.0', modelTier: 'standard', description: '', instructions: '', compatibility: '', resourceIds: [], applicationIds: [], resourceUsage: '', knowledgeBases: [], uploadedResources: [] })
const dateText = (value: string) => new Date(value).toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })

export default function DeveloperPage() {
  const { implementations, skillClasses, applications, resourceCategories, filterSkillClasses, statuses, filters: appliedFilters, load, refresh, replace, patch, remove, loading, page, pages, total } = useDeveloperStore()
  const [filters, setFilters] = useState<DeveloperFilters>({ ...appliedFilters })
  const [tab, setTab] = useState<'classes' | 'skills'>('classes')
  const classCatalogVersion = useSkillClassStore(state => state.version)
  const actor = useAccessStore(state => state.actor)
  const team = ''
  const [preview, setPreview] = useState<Partial<Implementation>>({})
  const [updateTarget, setUpdateTarget] = useState<Implementation>()
  const [creatorBusy, setCreatorBusy] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [panel, setPanel] = useState<'form' | 'debug' | null>(null)
  const [uploads, setUploads] = useState<SkillUploads>({ references: [], scripts: [] })
  const [selectedId, setSelectedId] = useState<string>()
  const [openingSkillId, setOpeningSkillId] = useState<string>()
  const [form, setForm] = useState<ImplementationForm>(() => blankForm(team))
  const [polishOriginal, setPolishOriginal] = useState<SkillPolishText>()
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState<'build' | 'debug' | 'read' | 'save' | 'offline' | 'delete' | null>(null)
  const [message, setMessage] = useState('')
  const [notice, setNotice] = useState('')
  const nameCheckSequence = useRef(0)
  const formRoot = useRef<HTMLDivElement>(null)
  const [offlinePrompt, setOfflinePrompt] = useState(false)
  const [offlineReasonCode, setOfflineReasonCode] = useState('')
  const [offlineReasonText, setOfflineReasonText] = useState('')
  const [draftDeletePrompt, setDraftDeletePrompt] = useState(false)
  const [debugSavePrompt, setDebugSavePrompt] = useState(false)
  const formDirty = useRef(false)
  useAssistantPageObject('developer', 'skill', panel ? selectedId : undefined)
  const record = implementations.find(item => item.id === selectedId)
  const selected = record ? { ...record, ...preview } : undefined
  const formSkillClasses = selected && !skillClasses.some(row => row.id === selected.classId)
    ? [...skillClasses, ...filterSkillClasses.filter(row => row.id === selected.classId)] : skillClasses
  // 列表接口已按当前登录人过滤，服务端负责最终的本人编辑权限校验。
  const readonly = false
  const online = selected?.status === '已上线'
  const mine = implementations
  const activeUploads = [...uploads.references, ...uploads.scripts]
  const validationErrors = Object.entries(errors).filter(([, value]) => !!value)

  useEffect(() => {
    const refreshCreator = () => { void refresh(1).catch(reason => setMessage((reason as Error).message)) }
    window.addEventListener(creatorChangedEvent, refreshCreator)
    return () => window.removeEventListener(creatorChangedEvent, refreshCreator)
  }, [refresh])
  async function createWithAI() {
    setCreatorBusy(true); setMessage('')
    try {
      const launch = await openSkillCreator('create', undefined, { name: form.name || undefined, class_id: form.classId || undefined, application_paso: form.applicationIds?.[0] })
      closePanel(); launchCreator(launch)
    } catch (reason) { setMessage((reason as Error).message) } finally { setCreatorBusy(false) }
  }
  function focusField(key: string) {
    window.requestAnimationFrame(() => {
      const field = Array.from(formRoot.current?.querySelectorAll<HTMLElement>('[data-skill-field]') ?? []).find(row => row.dataset.skillField === key)
      if (!field) return
      const control = field.querySelector<HTMLElement>('[aria-invalid="true"]') || field.querySelector<HTMLElement>('input:not([type="file"]),textarea,select') || field
      control.scrollIntoView({ block: 'center', behavior: 'smooth' })
      control.focus({ preventScroll: true })
    })
  }
  function showFormErrors(issues: Record<string, string>) {
    setErrors(issues); setMessage('')
    const first = Object.keys(issues).find(key => !!issues[key])
    if (first) focusField(first)
    return !!first
  }

  useEffect(() => { if (!notice) return; const timer = window.setTimeout(() => setNotice(''), 4000); return () => window.clearTimeout(timer) }, [notice])
  useEffect(() => { void load().catch(error => setMessage((error as Error).message)) }, [load])
  useEffect(() => {
    const refreshMetadata = () => { void useDeveloperStore.getState().refreshMetadata().catch(error => setMessage((error as Error).message)) }
    refreshMetadata()
    window.addEventListener('focus', refreshMetadata)
    return () => window.removeEventListener('focus', refreshMetadata)
  }, [classCatalogVersion, actor.id])
  useEffect(() => {
    if (panel || busy) return
    const revalidate = () => {
      if (document.visibilityState === 'visible') void refresh().catch(() => {})
    }
    revalidate()
    const timer = window.setInterval(revalidate, 5000)
    window.addEventListener('focus', revalidate)
    return () => { window.clearInterval(timer); window.removeEventListener('focus', revalidate) }
  }, [panel, busy, actor.id, refresh])
  function update<K extends keyof ImplementationForm>(key: K, value: ImplementationForm[K]) {
    formDirty.current = true
    setForm(previous => ({ ...previous, [key]: value }))
    setErrors(previous => ({ ...previous, [key]: '', ...(key === 'resourceIds' || key === 'uploadedResources' ? { resourceUsage: '' } : {}) })); setMessage('')
  }
  async function openForm(item?: Implementation, detailsLoaded = false) {
    const account = skillAccount()
    if (item?.backendSkillId && !detailsLoaded) {
      setOpeningSkillId(item.id)
      setBusy('read'); setMessage('')
      try {
        const current = await getDeveloperSkill(item.backendSkillId)
        if (skillAccount() !== account) return
        replace(current); item = current
      } catch (error) {
        if (skillAccount() === account) setMessage((error as Error).message)
        return
      } finally { if (skillAccount() === account) { setBusy(null); setOpeningSkillId(undefined) } }
    }
    formDirty.current = false
    setDebugSavePrompt(false)
    nameCheckSequence.current++
    setUploads({ references: [], scripts: [] })
    setPreview({})
    const editable = item?.pendingChanges ?? item
    const sequence = nameCheckSequence.current
    if (editable?.uploadedResources?.length) void restoreSkillUploads(editable).then(found => {
      if (sequence === nameCheckSequence.current) setUploads(found)
    }).catch(error => { if (sequence === nameCheckSequence.current) setMessage((error as Error).message) })
    const knowledgeBases = editable?.knowledgeBases ?? []
    setSelectedId(item?.id); setForm(editable ? { ...editable, applicationIds: editable.applicationIds ?? [editable.system], technicalName: editable.technicalName || `skill-${crypto.randomUUID()}`, version: editable.version ?? '', resourceIds: knowledgeBases.map(row => row.id), knowledgeBases, resourceUsage: editable.resourceUsage ?? '', uploadedResources: editable.uploadedResources ?? [] } : blankForm(team)); setErrors({}); setMessage(''); setOfflinePrompt(false); setDraftDeletePrompt(false); setPanel('form')
  }
  async function newClassImplementation(row: SkillClassDetail) {
    const account = skillAccount()
    const current = await getSkillClass(row.id)
    await useDeveloperStore.getState().refreshMetadata()
    if (account !== skillAccount()) return
    if (!current.can_create_implementation) throw new Error('该技能大类尚未发布或已停用，请重新选择')
    await openForm()
    setForm(previous => ({ ...previous, classId: current.id }))
  }
  function addFiles(files: File[]) {
    // 已存草稿中的同名文件重新选择时恢复实际文件，不重复添加记录。
    const descriptors = form.uploadedResources ?? []
    const missing = descriptors.filter(row => !activeUploads.some(upload => upload.id === row.id))
    const restoring = files.filter(file => missing.some(row => row.name === file.name && row.size === file.size && row.lastModified === file.lastModified))
    // 重新选择的草稿资源也要过类型/大小校验，仅从已有清单中暂扣，避免重复计数。
    const result = validateResourceFiles(files, descriptors.filter(row => !restoring.some(file => row.name === file.name && row.size === file.size && row.lastModified === file.lastModified)), skillResourceExtensions)
    const additions = result.accepted.map(file => ({ id: restoring.includes(file) ? missing.find(row => row.name === file.name)!.id : crypto.randomUUID(), file, usage: '' }))
    setUploads(previous => ({ references: [...previous.references, ...additions.filter(row => !/\.(py|js|sh|bash|ps1)$/i.test(row.file.name))], scripts: [...previous.scripts, ...additions.filter(row => /\.(py|js|sh|bash|ps1)$/i.test(row.file.name))] }))
    update('uploadedResources', [...descriptors, ...additions.filter(row => !descriptors.some(saved => saved.id === row.id)).map(row => ({ id: row.id, name: row.file.name, size: row.file.size, lastModified: row.file.lastModified }))])
    setErrors(previous => ({ ...previous, uploadedResources: result.errors.join('；') }))
  }
  function removeFile(id: string) {
    setUploads(previous => ({ references: previous.references.filter(row => row.id !== id), scripts: previous.scripts.filter(row => row.id !== id) }))
    update('uploadedResources', form.uploadedResources?.filter(row => row.id !== id) ?? [])
  }
  function closePanel() { if (!busy) { nameCheckSequence.current++; setPanel(null); setPolishOriginal(undefined); setMessage(''); setOfflinePrompt(false); setDraftDeletePrompt(false) } }
  async function checkName() {
    const sequence = ++nameCheckSequence.current
    const localError = validateSkillForm(form, implementations, selectedId, true, resourceCategories).name ?? ''
    setErrors(previous => ({ ...previous, name: localError }))
    if (localError || !hasSkillSession() || !skillBackendEnabled) return
    try {
      const excludeId = selected?.backendSkillId
      const result = await checkSkillName(form.name.trim(), excludeId)
      if (sequence === nameCheckSequence.current) setErrors(previous => ({ ...previous, name: result.available ? '' : '技能名称已存在，请使用其他名称' }))
    } catch (error) {
      if (sequence === nameCheckSequence.current) setMessage((error as Error).message)
    }
  }
  async function openDebug(item: Implementation) {
    const account = skillAccount()
    setPreview({}); setSelectedId(item.id); setMessage('')
    if (item.buildOrigin !== 'backend') { setPanel('debug'); return }
    setBusy('read')
    try {
      item = await getDeveloperSkill(item.backendSkillId || item.id)
      if (skillAccount() !== account) return
      replace(item)
      const definition = await readSkillDefinition(item)
      if (skillAccount() !== account) return
      if (definition.build.build_id !== item.buildId) throw new Error('后端技能已更新，请重新查询当前构建后再调试。')
      const details = { revision: definition.build.current_revision, skillVersionId: definition.build.skill_version_id, build: definition.build, skillMarkdown: definition.markdown, version: definition.version ?? '', backendVersion: definition.version ?? undefined }
      patch(item.id, details); setPanel('debug')
    } catch (error) { if (skillAccount() === account) { setMessage((error as Error).message); setPanel(null) } }
    finally { if (skillAccount() === account) setBusy(null) }
  }
  function acceptSavedSkill(saved: Implementation) {
    formDirty.current = false
    replace(saved)
    setSelectedId(saved.id)
    // 保存后留在当前窗口时，后续操作使用服务端返回的新修订号。
    setForm(previous => ({ ...previous, revision: saved.revision, skillVersionId: saved.skillVersionId, version: saved.version }))
  }
  async function saveDraft() {
    const issues = validateSkillForm(form, implementations, selectedId, true, resourceCategories)
    if (showFormErrors(issues)) return
    setBusy('save')
    try {
      const ready = await persistSkillResources(form, uploads)
      setForm(ready)
      const saved = selectedId ? await updateDeveloperSkill(selectedId, ready) : await createDeveloperSkill(ready)
      acceptSavedSkill(saved)
      setNotice(selectedId ? '修改已保存到后端数据库。' : '草稿已保存到后端数据库。')
      if (!selectedId) {
        await refresh(1).catch(error => setMessage(`草稿已保存，列表刷新失败：${(error as Error).message}`))
      }
    } catch (error) { setMessage((error as Error).message) } finally { setBusy(null) }
  }
  async function savePublished() {
    if (!selected || busy) return
    const issues = validateSkillForm(form, implementations, selected.id, false, resourceCategories)
    if (showFormErrors(issues)) return
    setBusy('save'); setMessage('')
    try {
      const ready = await persistSkillResources(form, uploads)
      setForm(ready)
      const saved = await updateDeveloperSkill(selected.id, ready)
      acceptSavedSkill(saved)
      setNotice('修改已保存为新草稿，需重新调试后再上线。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy(null) }
  }
  async function offline() {
    if (!selected || busy) return
    setBusy('offline'); setMessage('')
    try {
      const saved = await offlineDeveloperSkill(selected.id, offlineReasonCode, offlineReasonCode === 'OTHER' ? offlineReasonText : undefined)
      replace(saved); setPanel(null); setOfflinePrompt(false)
      useSkillClassStore.getState().invalidate()
      setNotice('技能已下线。')
    } catch (error) { setMessage((error as Error).message) } finally { setBusy(null) }
  }
  async function removeDraft() {
    if (!selected || !['草稿', '已下线'].includes(selected.status) || busy) return
    setBusy('delete'); setMessage('')
    try {
      await deleteDeveloperSkill(selected.id)
      remove(selected.id)
      setPanel(null); setDraftDeletePrompt(false)
      useSkillClassStore.getState().invalidate()
      setNotice('技能已删除。')
      await refresh(page).catch(error => setMessage(`技能已删除，列表刷新失败：${(error as Error).message}`))
    } catch (error) { setMessage((error as Error).message) } finally { setBusy(null) }
  }
  async function build(saveChanges = false) {
    const issues = validateSkillForm(form, implementations, selectedId, false, resourceCategories)
    if (form.resourceIds.some(id => { const kb = useKnowledgeStore.getState().knowledgeBases.find(row => row.id === id); return kb && !canViewKnowledge(kb, actor) })) issues.resourceIds = '所选知识库已不在当前用户的可见范围，请重新选择。'

    if (showFormErrors(issues)) return
    setBusy('build'); setMessage('')
    try {
      const ready = await persistSkillResources(form, uploads)
      setForm(ready)
      const item = selectedId && selected && !saveChanges ? selected : selectedId ? await updateDeveloperSkill(selectedId, ready) : await createDeveloperSkill(ready)
      acceptSavedSkill(item)
      if (!selectedId) await refresh(1).catch(() => {})
      if (!skillBackendEnabled) throw new SkillApiError('后端生成服务尚未启用，不能使用前端模拟生成。')
      if (!hasSkillSession()) throw new SkillApiError('本地后端尚未配置有效会话，请检查联调服务与认证配置。')
      if (item.knowledgeBases?.some(row => row.source === 'mock')) throw new SkillApiError('真实生成不能使用示例知识库，请重新选择真实知识库或改用资源上传。', { resourceIds: '请使用真实知识库，或取消示例挂载。' })
      const backendSkillId = item.id
      const backendAccount = skillAccount()
      patch(item.id, { backendSkillId, backendAccount })
      const readyUploads = await restoreSkillUploads(item, uploads)
      const result = await generateSkill({ ...item, backendSkillId, backendAccount }, readyUploads)
      const next = patchForDebug(item, { ...result, backendSkillId, backendAccount })
      setNotice('技能定义已生成，可以运行调试。'); await openDebug(next)
    } catch (error) { if (error instanceof SkillApiError) showFormErrors(error.fields); setMessage((error as Error).message) } finally { setBusy(null) }
  }
  function requestBuild() {
    if (selectedId && formDirty.current) { setDebugSavePrompt(true); return }
    void build()
  }
  function patchForDebug(item: Implementation, changes: Partial<Implementation>) {
    const next: Implementation = { ...item, ...changes, status: '调试中', debug: undefined, publication: undefined }
    patch(item.id, next); return next
  }
  async function publish() {
    const item = useDeveloperStore.getState().implementations.find(row => row.id === selectedId)
    if (!item) throw new Error('该技能不存在，请刷新后重试。')
    const saved = await publishDeveloperSkill(item.id)
    replace(saved)
    useSkillClassStore.getState().invalidate()
    setPanel(null); setNotice('技能已上线。')
  }
  function saveDebugResult(id: string, debug: Implementation['debug']) {
    const current = useDeveloperStore.getState().implementations.find(row => row.id === id)
    if (!current) return
    // 弹窗切换、关闭或任务执行期间保存新版时，旧任务回调不能覆盖新版本/其他技能。
    if (debug && (debug.isCurrentVersion === false || debug.buildId !== current.buildId
      || (debug.skillVersionId && debug.skillVersionId !== current.skillVersionId))) return
    const terminalStatus = debug?.status === 'passed' ? '调试成功'
      : debug?.status === 'failed' || debug?.status === 'timeout' ? '调试失败'
        : debug?.status === 'queued' || debug?.status === 'running' ? '调试中' : undefined
    const status = terminalStatus && !['已上线', '已下线'].includes(current.status) ? terminalStatus : undefined
    patch(id, { debug, ...(status ? { status: status as Implementation['status'] } : {}) })
  }
  async function saveDefinition(markdown: string) {
    if (!selected) return
    const built = await saveSkillDefinition(selected, markdown)
    await load()
    const current = useDeveloperStore.getState().implementations.find(row => row.id === selected.id)
    if (!current) throw new Error('技能已不存在，请刷新后重试。')
    const definition = await readSkillDefinition(current)
    patch(current.id, { build: definition.build, buildId: built.build_id, buildOrigin: 'backend',
      skillMarkdown: definition.markdown, revision: definition.build.current_revision,
      skillVersionId: definition.build.skill_version_id, backendVersion: definition.version ?? undefined, version: definition.version ?? '' })
    setPreview({})
  }
  async function refreshList() {
    if (loading || busy) return
    setMessage('')
    try { await load(page); setNotice('技能列表已刷新。') }
    catch (error) { setMessage((error as Error).message) }
  }
  async function searchSkills(next = filters) {
    if (busy) return
    setMessage(''); setNotice('')
    try { await load(1, next) }
    catch (error) { setMessage((error as Error).message) }
  }
  function goToPage(nextPage: number) {
    if (loading || nextPage < 1 || nextPage > pages || nextPage === page) return
    setMessage('')
    void load(nextPage).catch(error => setMessage((error as Error).message))
  }
  const primaryBusy = <><LoaderCircle className="spin" size={16} />处理中…</>

  return <>
    <div className="developer-center-tabs" role="tablist" aria-label="开发者中心功能"><button role="tab" aria-selected={tab==='classes'} onClick={()=>setTab('classes')}>技能大类</button><button role="tab" aria-selected={tab==='skills'} onClick={()=>setTab('skills')}>我的技能 <small>{total}</small></button></div>
    {tab==='classes' && <SkillClassPanel onNewImplementation={newClassImplementation}/>}
    <div hidden={tab!=='skills'}>
    <div className="developer-flow surface" aria-label="技能开发流程">{steps.map((step, index) => <div className="flow-step" key={step}><span className={`flow-node ${index === 0 ? 'done' : index === 1 ? 'current' : ''}`}><span>{['①', '②', '③'][index]}</span> {step}</span>{index < steps.length - 1 && <ArrowRight size={20} aria-hidden="true" />}</div>)}</div>
    <section className="surface implementation-section" aria-labelledby="implementation-title">
      <div className="section-heading"><h2 id="implementation-title">我创建的技能</h2><div className="section-actions"><button className="button" disabled={loading || !!busy} onClick={() => void refreshList()}><RefreshCw size={14} className={loading ? 'spin' : undefined} />刷新</button><button className="button" disabled={loading || !!busy} onClick={() => setImportOpen(true)}>一键导入</button><button className="button primary" disabled={loading || !!busy} onClick={() => openForm()}><Plus size={16} />新建技能</button></div></div>
      <form className="management-filters developer-list-filters" role="search" aria-label="本人技能筛选" onSubmit={event => { event.preventDefault(); void searchSkills() }}>
        <input aria-label="实现名称模糊搜索" placeholder="实现名称模糊搜索" maxLength={128} value={filters.name} onChange={event => setFilters(previous => ({ ...previous, name: event.target.value }))} />
        <SearchSelect label="筛选技能类" value={filters.classId} options={filterSkillClasses} placeholder="全部技能类" onChange={value => setFilters(previous => ({ ...previous, classId: value }))} />
        <SearchSelect label="筛选状态" value={filters.status} options={statuses.length ? statuses : developerSkillStatuses} placeholder="全部状态" onChange={value => setFilters(previous => ({ ...previous, status: value }))} />
        <ApplicationSelect allowAll label="筛选所属应用" value={filters.application} options={applications} placeholder="全部应用" onChange={value => setFilters(previous => ({ ...previous, application: value }))} />
        <button className="button primary" disabled={loading || !!busy}>搜索</button>
        <button type="button" className="button" disabled={loading || !!busy} onClick={() => { setFilters({ ...emptyDeveloperFilters }); void searchSkills({ ...emptyDeveloperFilters }) }}>重置</button>
      </form>
      {!panel && message && <p className="error-banner" role="alert">{message}</p>}
      {openingSkillId && <p className="helper-text" role="status">正在加载技能详情…</p>}
      <div className="implementation-table-wrap"><table className="implementation-table"><thead><tr>{[...implementationSummaryHeaders, '更新时间', '操作'].map(label => <th key={label} scope="col">{label}</th>)}</tr></thead><tbody>
        {mine.map(item => <tr key={item.id}><ImplementationSummaryCells item={item} skillClasses={filterSkillClasses} knowledgeUpdates /><td>{dateText(item.updatedAt)}</td><td><button className="button small" disabled={!!busy || loading} onClick={() => { if (['调试中', '调试成功', '调试失败'].includes(item.status)) openDebug(item); else openForm(item) }}>{openingSkillId === item.id ? '加载中…' : ['调试中', '调试成功', '调试失败'].includes(item.status) ? '调试' : '详情'}</button></td></tr>)}
          {!mine.length && <tr><td colSpan={7} className="empty-table">{loading ? '正在加载技能…' : Object.values(appliedFilters).some(Boolean) ? '暂无符合筛选条件的实现类，请调整条件或重置。' : '暂无实现类，点击“新建技能”开始创建。'}</td></tr>}
      </tbody></table></div>
      <ListPagination total={total} page={page} pages={pages} label="技能列表分页" busy={loading} onPageChange={goToPage} />
    </section>

    </div>
    {updateTarget && <SkillUpdateImportDialog value={updateTarget} onClose={() => setUpdateTarget(undefined)} onUpdated={async name => { setUpdateTarget(undefined); await refresh(1); setNotice(`已覆盖更新“${name}”，状态转为草稿。`) }} />}
    {importOpen && <SkillImportDialog onClose={() => setImportOpen(false)} onImported={async () => { await refresh(1) }} onOpen={async id => {
      const item = await getDeveloperSkill(String(id))
      replace(item)
      setImportOpen(false)
      await openForm(item, true)
    }} />}
    {panel === 'form' && <Dialog key="form" wide title={selected ? <>{readonly ? '实现类详情' : '编辑实现类'} · {selected.name}</> : '新建技能类'} onClose={closePanel} busy={!!busy}
      headerActions={!selectedId && <button type="button" className="button small" disabled={!!busy || !polishKeys.some(key => form[key]?.trim())}
        title="填写至少一个待润色字段后使用" onClick={() => setPolishOriginal(polishText(form))}><Sparkles size={14} />润色</button>} footer={<>
      {!!validationErrors.length && <div className="form-validation-summary" role="alert"><b>还有 {validationErrors.length} 项需要补充或修正：</b>{validationErrors.map(([key, value]) => <button key={key} type="button" onClick={() => focusField(key)}>{value}</button>)}</div>}
      {message && <p className="form-submit-error" role="alert">{message}</p>}
        <>
        <button className="button" disabled={!!busy} onClick={closePanel}>取消</button>
        {readonly ? <button className="button primary" disabled={!!busy || !selected?.buildId} onClick={() => selected && openDebug(selected)}>在线调试</button> : online ? <>
          <button className="button primary" disabled={!!busy} onClick={savePublished}>{busy === 'save' ? primaryBusy : '保存修改'}</button>
          <button className="button danger" disabled={!!busy} onClick={() => { setMessage(''); setOfflineReasonCode(''); setOfflineReasonText(''); setOfflinePrompt(true) }}>下线</button>
        </> : <>
          {selected && selected.status !== '已下线' && <button className="button" disabled={!!busy} onClick={requestBuild}>{busy === 'build' ? primaryBusy : '在线调试'}</button>}
          <button className={selected ? 'button primary' : 'button'} disabled={!!busy} onClick={saveDraft}>{selected ? '保存修改' : '保存草稿'}</button>
          {selected && ['草稿', '已下线'].includes(selected.status) && <button className="button danger" disabled={!!busy} onClick={() => { setMessage(''); setDraftDeletePrompt(true) }}>删除</button>}
          {!selected && <button className="button primary" disabled={!!busy} onClick={requestBuild}>{busy === 'build' ? primaryBusy : '调试'}</button>}
        </>}
        {selectedId && record && <button type="button" className="button" disabled={!!busy} onClick={() => {
          if (formDirty.current) { setMessage('请先保存或取消当前表单修改，再导入更新。'); return }
          closePanel(); setUpdateTarget(record)
        }}><Upload size={16} aria-hidden="true" />一键导入更新</button>}
      </>
    </>}>
      {readonly && <p className="form-hint">创建者：{selected?.creatorName || '历史创建者'}。仅创建者本人可编辑此实现类。</p>}
      {online && !readonly && <p className="helper-text">保存修改后回到草稿状态，重新调试通过并上线时生成新版本。{selected?.pendingChangedAt && `编辑稿保存于 ${dateText(selected.pendingChangedAt)}。`}</p>}
      {selected?.status === '已下线' && <p className="helper-text">该技能已下线。可继续编辑，重新调试通过后重新上线。</p>}
      {!selectedId && <CreatorBanner busy={creatorBusy} onCreate={() => void createWithAI()} />}
      <div ref={formRoot}><SkillFields skillId={selected?.id} form={form} update={update} skillClasses={formSkillClasses} applications={applications} resourceCategories={resourceCategories} errors={errors} disabled={!!busy || readonly} editing={!!selected} activeIds={activeUploads.map(row => row.id)} onAdd={addFiles} onRemove={removeFile} /></div>
    </Dialog>}

    {panel === 'form' && !selectedId && polishOriginal && <SkillPolishDialog original={polishOriginal}
      onClose={() => setPolishOriginal(undefined)} onApply={suggestion => {
        setPolishOriginal(undefined)
        const current = polishText(form)
        if (polishKeys.some(key => current[key] !== polishOriginal[key])) {
          setMessage('表单内容已变更，请重新润色。')
          return
        }
        for (const key of polishKeys) {
          if (current[key].trim() && suggestion[key] !== current[key]) update(key, suggestion[key])
        }
      }} />}

    {debugSavePrompt && <Dialog title="保存修改后调试" onClose={() => setDebugSavePrompt(false)} busy={!!busy} footer={<><button className="button" disabled={!!busy} onClick={() => setDebugSavePrompt(false)}>取消</button><button className="button primary" disabled={!!busy} onClick={() => { setDebugSavePrompt(false); void build(true) }}>保存并调试</button></>}>
      <p>当前内容有未保存的修改，是否保存修改后进入调试？</p>
    </Dialog>}

    {draftDeletePrompt && selected && <Dialog title="确认删除技能" busy={!!busy} onClose={() => setDraftDeletePrompt(false)} footer={<><button className="button" disabled={!!busy} onClick={() => setDraftDeletePrompt(false)}>取消</button><button className="button danger" disabled={!!busy} onClick={removeDraft}>{busy === 'delete' ? primaryBusy : '确认删除'}</button></>}>
      <p className="delete-confirm">确认删除技能“{selected.name}”吗？</p><p className="helper-text">删除后，该技能将从列表中移除，无法继续编辑或重新上线；历史调用与产出记录保留。</p>
      {message && <p className="error-banner" role="alert">{message}</p>}
    </Dialog>}

    {offlinePrompt && selected && <Dialog className="skill-offline-dialog" title={<>确认下线 · {selected.name}</>} onClose={() => setOfflinePrompt(false)} busy={!!busy} footer={<><button className="button" disabled={!!busy} onClick={() => setOfflinePrompt(false)}>取消下线</button><button className="button danger" disabled={!!busy || !offlineReasonCode || (offlineReasonCode === 'OTHER' && !offlineReasonText.trim())} onClick={offline}>{busy === 'offline' ? primaryBusy : '确认下线'}</button></>}>
      <p className="delete-confirm" role="alert">下线技能立即从技能中心移除，对话台已加载入口变为不可用；影响历史调用与产出记录保留，重新验证通过后可再次上线。</p>
      <label className="form-field"><span>下线原因 <em>*</em></span><select aria-label="下线原因" value={offlineReasonCode} onChange={event => setOfflineReasonCode(event.target.value)}><option value="">请选择下线原因</option><option value="ABILITY_DEFECT">能力缺陷</option><option value="COMPLIANCE_RISK">合规风险</option><option value="STOP_MAINTENANCE">停止维护</option><option value="OTHER">其他</option></select></label>
      {offlineReasonCode === 'OTHER' && <label className="form-field"><span>具体原因 <em>*</em></span><textarea aria-label="具体下线原因" rows={4} maxLength={500} disabled={!!busy} value={offlineReasonText} onChange={event => setOfflineReasonText(event.target.value)} placeholder="请说明下线原因，例如当前存在的问题、影响范围或停止维护的原因" /><small className="helper-text">{offlineReasonText.length}/500</small></label>}
      {message && <p className="error-banner" role="alert">{message}</p>}
    </Dialog>}

    {panel === 'debug' && selected && <DebugDialog key={selected.id} item={selected} onClose={closePanel} onEdit={!readonly && !['已上线', '已下线'].includes(selected.status) ? () => openForm(selected) : undefined} onPublish={!readonly && !['已上线', '已下线'].includes(selected.status) ? publish : undefined} onSaveDefinition={!readonly ? saveDefinition : undefined} onResult={debug => saveDebugResult(selected.id, debug)} />}
    {notice && <div className="platform-toast" role="status"><Check size={18} /><span>{notice}</span></div>}
  </>
}
