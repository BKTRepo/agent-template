import { taskDisplayStatus, type AssistantMessage } from '@/api/assistant'

type TimestampMessage = Pick<AssistantMessage, 'role' | 'createdAt' | 'finishedAt' | 'status' | 'taskStatus'>

export default function MessageTime({ message }: { message: TimestampMessage }) {
  const status = message.status ?? (message.taskStatus ? taskDisplayStatus(message.taskStatus) : undefined)
  // A terminal assistant reply uses the persisted task end, never its creation
  // time or the browser's polling time. User messages retain their send time.
  const value = message.role === 'assistant' && status !== 'generating' ? message.finishedAt : message.createdAt
  if (!value) return null
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return null
  const timezone = 'Asia/Shanghai'
  const dateParts = (value: Date) => Object.fromEntries(new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, year: 'numeric', month: 'numeric', day: 'numeric' }).formatToParts(value).filter(part => part.type !== 'literal').map(part => [part.type, part.value]))
  const current = dateParts(new Date()), sent = dateParts(date)
  const time = new Intl.DateTimeFormat('zh-CN', { timeZone: timezone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(date)
  const display = current.year === sent.year && current.month === sent.month && current.day === sent.day ? time
    : current.year === sent.year ? `${sent.month}月${sent.day}日 ${time}` : `${sent.year}年${sent.month}月${sent.day}日 ${time}`
  return <time className="aip-message-time" dateTime={value}>{display}</time>
}
