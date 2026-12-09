import type { ComponentProps } from 'react'
import { RefreshCw } from 'lucide-react'
import SearchSelect from './SearchSelect'
import { applicationText } from '@/lib/access'
import { refreshApplicationDirectory, useApplicationDirectoryStore } from '@/stores/applicationDirectoryStore'
import './applicationDirectory.css'

export function ApplicationDirectoryNotice({ busy, disabled, onRetry }: { busy: boolean; disabled?: boolean; onRetry: () => void }) {
  return <span className="application-directory-notice" role="status">
    <span>应用列表暂不可用</span>
    <button type="button" className="application-directory-retry" disabled={disabled || busy}
      aria-label="重新查询应用列表" aria-busy={busy} onClick={onRetry}>
      <RefreshCw size={14} className={busy ? 'spin' : undefined} aria-hidden="true" />
      {busy ? '重试中…' : '重试'}
    </button>
  </span>
}

export default function ApplicationSelect({ options, allowAll = false, layout = 'inline', disabled, value, ...props }:
  ComponentProps<typeof SearchSelect> & { allowAll?: boolean; layout?: 'inline' | 'stacked' }) {
  const directory = useApplicationDirectoryStore()
  const source = directory.status ? directory.options : options
  const choices = source.filter(row => allowAll || row.id !== '*')
  // Keep the current association visible even when the directory is unavailable or changed.
  if (value && !choices.some(row => row.id === value)) choices.push({ id: value,
    name: options.find(row => row.id === value)?.name || applicationText({ applicationIds: [value] }) })
  const unavailable = directory.status === 'unavailable'
  const warning = unavailable || directory.status === 'cached'
  return <div className={`application-directory-control ${layout === 'stacked' ? 'is-stacked' : ''}`}>
    <SearchSelect {...props} value={value} options={choices} disabled={disabled || unavailable} />
    {warning && <ApplicationDirectoryNotice busy={directory.busy} disabled={disabled} onRetry={() => void refreshApplicationDirectory()} />}
  </div>
}
