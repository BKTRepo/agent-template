import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { SpreadsheetCellEditor } from '../src/components/assistant/ArtifactSpreadsheet.tsx'

const original = { address: 'B3', type: 'text', value: '原文', editable: true, bold: false }
function editor(type = 'text', value = '原文', invalid = false) {
  const events = []
  const props = { sheetName: '案例模板', cell: { original, type, value }, invalid,
    onChange: draft => events.push(['change', draft]), onCancel: () => events.push(['cancel']), onConfirm: () => events.push(['confirm']) }
  const tree = SpreadsheetCellEditor(props)
  const nodes = []
  function visit(node) {
    if (Array.isArray(node)) { node.forEach(visit); return }
    if (!node?.props) return
    nodes.push(node); visit(node.props.children)
  }
  visit(tree)
  return { events, props, nodes, html: renderToStaticMarkup(React.createElement(SpreadsheetCellEditor, props)) }
}

test('单元格编辑保留在侧边栏，不创建会导致助手重新挂载的嵌套弹窗', () => {
  const { html } = editor()
  assert.match(html, /^<aside[^>]+aria-label="编辑单元格 B3"/)
  assert.match(html, /案例模板 · B3/)
  assert.match(html, /确认单元格后，点击抽屉底部/)
  assert.doesNotMatch(html, /<dialog|role="dialog"/)
})

test('侧边栏修改文本及类型时保留单元格地址，确认与取消分别派发', () => {
  const view = editor()
  view.nodes.find(node => node.type === 'textarea').props.onChange({ target: { value: '修改后的\n多行内容' } })
  assert.deepEqual(view.events.pop(), ['change', { original, type: 'text', value: '修改后的\n多行内容' }])
  view.nodes.find(node => node.type === 'select').props.onChange({ target: { value: 'boolean' } })
  assert.deepEqual(view.events.pop(), ['change', { original, type: 'boolean', value: 'true' }])
  let prevented = false
  view.nodes.find(node => node.type === 'form').props.onSubmit({ preventDefault() { prevented = true } })
  assert.equal(prevented, true)
  view.nodes.find(node => node.type === 'button' && node.props.type === 'button').props.onClick()
  assert.deepEqual(view.events, [['confirm'], ['cancel']])
})

test('无效数字或公式不能提交，并在侧边栏显示对应提示', () => {
  for (const [type, value, error] of [['number', 'abc', '请输入有效数字'], ['formula', 'SUM(A1)', '公式须以等号开头']]) {
    const view = editor(type, value, true)
    assert.match(view.html, new RegExp(error))
    assert.equal(view.nodes.find(node => node.type === 'button' && node.props.type === 'submit').props.disabled, true)
    view.nodes.find(node => node.type === 'form').props.onSubmit({ preventDefault() {} })
    assert.deepEqual(view.events, [])
  }
})

test('布尔值与清空仍保留原有编辑方式，文件内容按纯文本显示', () => {
  assert.match(editor('boolean', 'false').html, /<option value="false" selected="">FALSE<\/option>/)
  assert.doesNotMatch(editor('blank', '').html, /textarea|aria-label="单元格内容"/)
  assert.match(editor('text', '<script>alert(1)</script>').html, /&lt;script&gt;/)
})
