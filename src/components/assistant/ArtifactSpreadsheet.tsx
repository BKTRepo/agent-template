import { useEffect, useState } from 'react'
import { getArtifactSheet } from '@/api/assistantArtifacts'
import type { CellEdit, EditableCellType, SheetArtifact, SheetCell, SheetPage } from '@/types/assistantArtifact'

const ROW_LIMIT = 25
const COLUMN_LIMIT = 20
const cellTypes: { id: EditableCellType; label: string }[] = [
  { id: 'text', label: '文本' }, { id: 'number', label: '数字' }, { id: 'boolean', label: '布尔值' },
  { id: 'formula', label: '公式' }, { id: 'blank', label: '清空单元格' },
]

type CellDraft = { original: SheetCell; type: EditableCellType; value: string }

export function SpreadsheetCellEditor({ sheetName, cell, invalid, onChange, onCancel, onConfirm }: {
  sheetName: string; cell: CellDraft; invalid: boolean
  onChange: (draft: CellDraft) => void; onCancel: () => void; onConfirm: () => void
}) {
  return <aside className="artifact-sheet-cell-editor" aria-label={`编辑单元格 ${cell.original.address}`}>
    <header><strong>编辑单元格</strong><span>{sheetName} · {cell.original.address}</span></header>
    <form className="artifact-case-editor" onSubmit={event => { event.preventDefault(); if (!invalid) onConfirm() }}>
      <label>数据类型<select aria-label="单元格数据类型" value={cell.type} onChange={event => {
        const type = event.target.value as EditableCellType
        onChange({ ...cell, type, value: type === 'boolean' ? 'true' : cell.value })
      }}>{cellTypes.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
      {cell.type === 'boolean' ? <label>单元格内容<select aria-label="单元格内容" value={cell.value} onChange={event => onChange({ ...cell, value: event.target.value })}>
        <option value="true">TRUE</option><option value="false">FALSE</option></select></label>
        : cell.type !== 'blank' && <label>单元格内容<textarea aria-label="单元格内容" autoFocus value={cell.value}
          onChange={event => onChange({ ...cell, value: event.target.value })} /></label>}
      {invalid && <p className="platform-field-error" role="alert">{cell.type === 'formula' ? '公式须以等号开头。' : '请输入有效数字。'}</p>}
      <footer><button type="button" className="button" onClick={onCancel}>取消</button>
        <button type="submit" className="button primary" disabled={invalid}>确认单元格</button></footer>
      <p className="helper-text">确认单元格后，点击抽屉底部“保存修改”保存文件。</p>
    </form>
  </aside>
}

export default function ArtifactSpreadsheet({ artifact, editing, changes, onChange, loadSheet = getArtifactSheet }: {
  artifact: SheetArtifact; editing: boolean; changes: Partial<Record<string, CellEdit>>; onChange: (edit: CellEdit, original: SheetCell) => void
  loadSheet?: typeof getArtifactSheet
}) {
  const [index, setIndex] = useState(artifact.sheets[0]?.index ?? 0)
  const [offset, setOffset] = useState(0)
  const [columnOffset, setColumnOffset] = useState(0)
  const [page, setPage] = useState<SheetPage>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [retry, setRetry] = useState(0)
  const [cell, setCell] = useState<CellDraft>()
  const sheet = artifact.sheets.find(row => row.index === index)
  const { artifactId, baseHash } = artifact
  const hasSheet = !!sheet

  useEffect(() => { if (!editing) setCell(undefined) }, [editing])

  useEffect(() => {
    const controller = new AbortController()
    if (offset === 0) setPage(undefined)
    setError('')
    setLoading(true)
    if (hasSheet) void loadSheet({ artifactId, baseHash }, index, offset, columnOffset, controller.signal)
      .then(result => {
        if (!controller.signal.aborted) setPage(previous => offset > 0 && previous
          ? { ...result, offset: 0, rows: [...previous.rows, ...result.rows] } : result)
      })
      .catch(reason => { if (!controller.signal.aborted) setError((reason as Error).message) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [artifactId, baseHash, hasSheet, index, offset, columnOffset, retry, loadSheet])

  const invalid = cell?.type === 'number' && (!cell.value.trim() || !Number.isFinite(Number(cell.value))) ||
    cell?.type === 'formula' && (!cell.value.startsWith('=') || cell.value.length < 2)

  function confirmCell() {
    if (!cell || invalid) return
    const value = cell.type === 'blank' ? null : cell.type === 'boolean' ? cell.value === 'true' :
      cell.type === 'number' ? Number(cell.value) : cell.value
    onChange({ sheet_index: index, address: cell.original.address, type: cell.type, value }, cell.original)
    setCell(undefined)
  }

  if (!sheet) return <p className="empty-table">没有可预览的工作表</p>
  return <div className="artifact-sheet">
    <div className="artifact-sheet-controls">
      <label>工作表 <select aria-label="选择工作表" value={index} onChange={event => {
        setIndex(Number(event.target.value)); setOffset(0); setColumnOffset(0); setCell(undefined)
      }}>{artifact.sheets.map(row => <option key={row.index} value={row.index}>{row.name}</option>)}</select></label>
      <button className="button small" type="button" disabled={loading || !columnOffset} onClick={() => {
        setColumnOffset(Math.max(0, columnOffset - COLUMN_LIMIT)); setOffset(0); setPage(undefined)
      }}>上一组列</button>
      <button className="button small" type="button" disabled={loading || columnOffset + COLUMN_LIMIT >= Math.min(sheet.columns + 1, 16384)} onClick={() => {
        setColumnOffset(columnOffset + COLUMN_LIMIT); setOffset(0); setPage(undefined)
      }}>下一组列</button>
      <span className="helper-text">{editing ? '点击单元格修改内容或数据类型。' : `${sheet.rows} 行 · ${sheet.columns} 列`}</span>
    </div>
    {error && <div className="error-banner" role="alert">{error} <button className="button small" disabled={loading} onClick={() => setRetry(value => value + 1)}>重试</button></div>}
    {!page && loading && <p className="empty-table" role="status">正在读取工作表…</p>}
    <div className="artifact-sheet-body">
    {page && <div className="artifact-sheet-scroll" tabIndex={0} aria-label={`${sheet.name} 表格滚动区域`} onScroll={event => {
      const element = event.currentTarget
      if (!loading && !error && page.rows.length < sheet.rows && element.scrollHeight - element.scrollTop - element.clientHeight < 120) {
        setOffset(offset + ROW_LIMIT)
      }
    }}><table aria-label={sheet.name}><thead><tr><th scope="col">#</th>{page.columns.map(column => <th scope="col" key={column}>{column}</th>)}</tr></thead>
          <tbody>{page.rows.map((row, rowIndex) => <tr key={rowIndex}><th scope="row">{page.offset + rowIndex + 1}</th>
            {row.map(original => {
              const draft = changes[`${index}:${original.address}`]
              const current = draft ?? original
              const content = current.value === null ? '' : String(current.value)
              return <td key={original.address} data-changed={!!draft} style={{ fontWeight: original.bold ? 'bold' : undefined }}>
                {editing && original.editable ? <button type="button" aria-label={`编辑单元格 ${original.address}`} onClick={() => setCell({
                  original, type: current.type === 'blank' || current.type === 'read_only' ? 'text' : current.type, value: content,
                })}>{content || ' '}</button> : content}
              </td>
            })}
          </tr>)}</tbody></table>
          {loading && <p className="helper-text" role="status">正在读取更多行…</p>}
          {!loading && !error && page.rows.length < sheet.rows && <button className="button small" onClick={() => setOffset(offset + ROW_LIMIT)}>加载更多行</button>}
        </div>}
    {cell && editing && <SpreadsheetCellEditor sheetName={sheet.name} cell={cell} invalid={!!invalid}
      onChange={setCell} onCancel={() => setCell(undefined)} onConfirm={confirmCell} />}
    </div>
  </div>
}
