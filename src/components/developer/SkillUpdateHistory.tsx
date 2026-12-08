import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronRight } from 'lucide-react'
import Dialog from './Dialog'
import { getSkillUpdateHistory, type SkillUpdateHistory as History } from '@/api/skillUpdateHistory'

function publishedTime(value: string) {
  // Naive server timestamps are already Asia/Shanghai. Explicit offsets are
  // converted to the same zone, regardless of the browser's local timezone.
  if (!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)) return value.replace('T', ' ').slice(0, 16)
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '时间未记录'
  const parts = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(date)
  const part = (key: string) => parts.find(row => row.type === key)?.value ?? ''
  return `${part('year')}-${part('month')}-${part('day')} ${part('hour')}:${part('minute')}`
}

export function SkillUpdateHistoryContent({ data }: { data: History }) {
  if (!data.total) return <p className="skill-history-empty" role="status">暂无更新记录</p>
  return <ol className="skill-history-timeline">{data.items.map(row => {
    const first = row.event_type === 'publish'
    const title = first ? '上线' : row.event_type === 'import_update' ? '导入更新' : '版本更新'
    return <li className={first ? 'first-publication' : ''} key={row.publication_id}>
      <div className="skill-history-main"><strong>{title}</strong><span className="skill-history-version">{!first && row.from_version ? `v${row.from_version} → ` : ''}{row.to_version ? `v${row.to_version}` : '版本未记录'}</span><span className="status-tag green" title="该版本曾成功上线">已上线</span></div>
      <p className="skill-history-meta">{publishedTime(row.published_at)} · {first ? '首次上线' : `${row.file_count == null ? '文件数未记录' : `${row.file_count} 个文件`} · ${row.source_label}`}</p>
    </li>
  })}</ol>
}

function HistoryDialog({ skillId, onClose }: { skillId: string; onClose: () => void }) {
  const [page, setPage] = useState(1)
  const [retry, setRetry] = useState(0)
  const [data, setData] = useState<History>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    void getSkillUpdateHistory(skillId, page, controller.signal).then(result => {
      if (!controller.signal.aborted) setData(result)
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '更新历史加载失败，请重试')
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [skillId, page, retry])
  return <Dialog className="skill-update-history-dialog" title="更新历史" onClose={onClose}
    subtitle={data && <><strong>{data.name}</strong>{data.class_name && ` · ${data.class_name}`} · {data.latest_published_version ? `当前版本 v${data.latest_published_version}` : '尚未上线'}</>}
    footer={<><span className="helper-text">记录随技能保留，不可修改</span><button type="button" className="button" onClick={onClose}>关闭</button></>}>
    <div aria-busy={loading}>
      {loading ? <p role="status" className="skill-history-empty">正在加载更新历史…</p>
        : error ? <div role="alert" className="skill-history-error"><p>更新历史加载失败：{error}</p><button type="button" className="button small" onClick={() => setRetry(value => value + 1)}>重试</button></div>
          : data && <><SkillUpdateHistoryContent data={data} />{data.pages > 1 && <nav className="skill-history-pagination" aria-label="更新历史分页"><button type="button" className="button small" disabled={data.page <= 1} onClick={() => setPage(data.page - 1)}>上一页</button><span>{data.page} / {data.pages}</span><button type="button" className="button small" disabled={data.page >= data.pages} onClick={() => setPage(data.page + 1)}>下一页</button></nav>}</>}
    </div>
  </Dialog>
}

export default function SkillHistoryButton({ skillId }: { skillId: string }) {
  const [open, setOpen] = useState(false)
  return <><button type="button" className="skill-history-button" onClick={() => setOpen(true)}>更新历史<ChevronRight size={14} aria-hidden="true" /></button>{open && createPortal(<HistoryDialog key={skillId} skillId={skillId} onClose={() => setOpen(false)} />, document.body)}</>
}
