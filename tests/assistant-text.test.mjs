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
  assert.match(html, /<p>第一段<\/p>/)
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/)
  assert.doesNotMatch(html, /<script>/)
  assert.equal(message.text, '第一段\n\n\n\n<script>alert(1)</script>')
})

const render = text => renderToStaticMarkup(React.createElement(ReplyText, { text }))

test('对话回复渲染 Markdown 标题、加粗、列表、引用和行内代码', () => {
  const html = render('## CCR 对比\n\n**优点**\n\n- 统一入口\n- 模型切换\n\n1. 选择模型\n2. 提交需求\n\n> 需要核实\n\n调用 `model`。')
  assert.match(html, /<h2>CCR 对比<\/h2>/)
  assert.match(html, /<strong>优点<\/strong>/)
  assert.match(html, /<ul>\s*<li>统一入口<\/li>/)
  assert.match(html, /<ol>\s*<li>选择模型<\/li>/)
  assert.match(html, /<blockquote>/)
  assert.match(html, /<code>model<\/code>/)
})

test('截图中的 GFM 表格渲染为表头和单元格，并支持横向滚动容器', () => {
  const html = render('**优点**\n\n| 维度 | 说明 |\n| --- | --- |\n| 统一入口 | 对接一个端点 |\n| 模型切换 | **自动路由** |')
  assert.match(html, /class="aip-markdown-table"[^>]*tabindex="0"/)
  assert.match(html, /<table><thead><tr><th>维度<\/th><th>说明<\/th>/)
  assert.match(html, /<tbody><tr><td>统一入口<\/td><td>对接一个端点<\/td>/)
  assert.match(html, /<td><strong>自动路由<\/strong><\/td>/)
})

test('Markdown 围栏代码保持代码缩进与空行，不将代码内 Markdown 或 HTML 当作格式执行', () => {
  const code = 'if ready:\n\n\n    print("**原文**")\n    <script>alert(1)</script>\n'
  const html = render('```python\n' + code + '```')
  assert.match(html, /<pre><code class="language-python">/)
  assert.match(html, /if ready:\n\n\n    print\(&quot;\*\*原文\*\*&quot;\)/)
  assert.match(html, /&lt;script&gt;/)
  assert.doesNotMatch(html, /<strong>|<script>/)
})

test('每个流式增量都可以渲染，表格和未闭合代码块在内容到齐后正确显示', () => {
  const text = '## 对比\n\n| 维度 | 说明 |\n| --- | --- |\n| 统一入口 | 便于管理 |\n\n```js\n  const ready = true;\n\n\n'
  for (let i = 0; i <= text.length; i++) assert.doesNotThrow(() => render(text.slice(0, i)))
  assert.match(render(text), /<table>/)
  assert.match(render(text), /<pre><code class="language-js">  const ready = true;\n\n\n<\/code><\/pre>/)
  assert.match(render(text + '```\n\n**完成**'), /<strong>完成<\/strong>/)
})

test('链接过滤危险协议，外链安全打开，图片只展示说明', () => {
  const html = render('[文档](https://example.com/docs)\n\n[危险](javascript:alert%281%29)\n\n![示例图片](https://example.com/image.png)\n\n<img src=x onerror=alert(1)>')
  assert.match(html, /href="https:\/\/example.com\/docs"[^>]*target="_blank"[^>]*rel="noopener noreferrer"/)
  assert.doesNotMatch(html, /href="javascript:|<img\b|<script\b/)
  assert.match(html, /\[图片：示例图片\]/)
  assert.match(html, /&lt;img/)
})

test('GFM 删除线和任务列表正常渲染', () => {
  const html = render('~~旧版本~~\n\n- [x] 已完成\n- [ ] 待处理')
  assert.match(html, /<del>旧版本<\/del>/)
  assert.match(html, /type="checkbox" disabled="" checked=""/)
  assert.match(html, /待处理/)
})

test('流式、完成和历史回答共用渲染组件，复制保留服务端原文', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync('src/components/assistant/FloatingAssistant.tsx', 'utf8')
  assert.ok((source.match(/<ReplyText text=\{message.text\}/g) ?? []).length >= 3)
  assert.match(source, /copy\(message.text\)/)
})
