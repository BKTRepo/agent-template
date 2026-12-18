import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Components } from 'react-markdown'

/** 仅供正文展示使用；不要将处理后的文本写回消息或用于复制、保存。 */
export function compactReplyText(text: string): string {
  const output: string[] = []
  let prose = ''
  let fence: string | undefined
  let indented = false
  const flushProse = () => {
    output.push(prose.replace(/\r\n?|\n/g, '\n').replace(/\n(?:[ \t]*\n){2,}/g, '\n\n'))
    prose = ''
  }
  for (const line of text.match(/[^\r\n]*(?:\r\n|\n|\r|$)/g) ?? []) {
    const content = line.replace(/[\r\n]+$/, '')
    if (fence) {
      output.push(line)
      const closing = content.match(/^ {0,3}(`{3,}|~{3,})[ \t]*$/)?.[1]
      if (closing && closing[0] === fence[0] && closing.length >= fence.length) fence = undefined
      continue
    }
    // 缩进代码及其内部空行也原样保留。
    if ((/^(?: {4}|\t)/.test(content) && content.trim() !== '') || (indented && /^[ \t]*$/.test(content))) {
      flushProse()
      output.push(line)
      indented = true
      continue
    }
    indented = false
    const opening = content.match(/^ {0,3}(`{3,}|~{3,})(.*)$/)
    if (opening && (opening[1][0] !== '`' || !opening[2].includes('`'))) {
      flushProse()
      fence = opening[1]
      output.push(line)
    } else {
      prose += line
    }
  }
  flushProse()
  return output.join('')
}

const markdownComponents: Components = {
  table: ({ children }) => <div className="aip-markdown-table" role="region" aria-label="回答表格" tabIndex={0}><table>{children}</table></div>,
  a: ({ href, children, title }) => <a href={href} title={title} target="_blank" rel="noopener noreferrer">{children}</a>,
  // 回复中的图片只显示说明，避免模型生成的地址自动发起外部请求。
  img: ({ alt }) => <span className="aip-markdown-image">{alt ? `[图片：${alt}]` : '[图片]'}</span>,
}

export default function ReplyText({ text }: { text: string }) {
  return <div className="aip-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>{compactReplyText(text)}</ReactMarkdown></div>
}
