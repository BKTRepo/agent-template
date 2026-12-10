import test from 'node:test'
import assert from 'node:assert/strict'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ReplyText, { compactReplyText } from '../src/components/assistant/ReplyText.tsx'

test('普通段落合并多余空行，包括仅有空格和制表符的空行', () => {
  assert.equal(compactReplyText('第一段\n\n\n\n第二段\n \n    \n\t\n第三段'), '第一段\n\n第二段\n\n第三段')
  assert.equal(compactReplyText('第一段\r\n\r\n \r\n\r\n第二段'), '第一段\n\n第二段')
})

test('正常单行换行、段落、列表与原有文字不变', () => {
  for (const text of ['', '我来', '第一行\n第二行', '第一段\n\n第二段', '1. 第一项\n2. 第二项', '普通文字  原有空格']) {
    assert.equal(compactReplyText(text), text)
  }
})

test('反引号和波浪号代码块保留全部空行、缩进及原始换行符', () => {
  for (const fence of ['```', '~~~~']) {
    const code = `${fence}python\r\nif ready:\r\n    run()\r\n\r\n \r\n\r\n    finish()\r\n${fence}\r\n`
    assert.equal(compactReplyText(`说明\n\n\n\n${code}结束\n\n\n\n后续`), `说明\n\n${code}结束\n\n后续`)
  }
})

test('流式输出尚未闭合的代码块保留原文，短标记或不同标记不会误关闭', () => {
  const partial = '````python\nif ready:\n\n\n    run()\n```\n~~~\n\n\n    finish()'
  assert.equal(compactReplyText(`说明\n\n\n${partial}`), `说明\n\n${partial}`)
  const closed = partial + '\n````\n后文\n\n\n尾文'
  assert.equal(compactReplyText(closed), partial + '\n````\n后文\n\n尾文')
})

test('多个代码块分别保护，三个空格以内的围栏和更长关闭围栏均可识别', () => {
  const first = '   ```py\n    first()\n\n\n   ````\n'
  const second = '~~~text\nsecond\n\n\n~~~\n'
  assert.equal(compactReplyText(`${first}说明\n\n\n\n${second}后文\n\n\n尾文`), `${first}说明\n\n${second}后文\n\n尾文`)
})

test('缩进代码的空行及缩进保留，后续普通正文仍合并多余空行', () => {
  const code = '    if ready:\n\n\n        run()\n\n\n'
  assert.equal(compactReplyText(`说明\n\n\n${code}后文\n\n\n\n尾文`), `说明\n\n${code}后文\n\n尾文`)
})

test('仅渲染时处理，原消息不变，HTML仍以纯文本安全显示', () => {
  const message = Object.freeze({ text: '第一段\n\n\n\n<script>alert(1)</script>' })
  const html = renderToStaticMarkup(React.createElement(ReplyText, { text: message.text }))
  assert.equal(html, '<p>第一段\n\n&lt;script&gt;alert(1)&lt;/script&gt;</p>')
  assert.equal(message.text, '第一段\n\n\n\n<script>alert(1)</script>')
})
