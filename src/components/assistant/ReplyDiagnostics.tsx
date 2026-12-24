import type { AssistantMessage } from '@/api/assistant'

export function TaskIdentifier({ taskId }: { taskId?: number }) {
  if (taskId === undefined || !Number.isSafeInteger(taskId) || taskId <= 0) return null
  return <span className="aip-task-id">任务 ID：{taskId}</span>
}

export function ConversationIdentifier({ conversationId }: { conversationId?: string }) {
  if (!conversationId) return null
  return <span className="aip-conversation-id">会话 ID：<code>{conversationId}</code></span>
}

// 正常情况下服务端只返回简短提示。兼容旧接口和已缓存的任务，避免展开诊断日志。
export function taskFailureHint(error?: string | null) {
  const text = error?.trim()
  if (!text || text.length > 120 || /[\r\n]|任务ID=|阶段=|链路=|沙箱执行失败|退出码|Traceback|Exception|\w+Error|HTTP\s*\d{3}|request_id|\/app\//i.test(text)) {
    return '生成失败，请稍后重试。如多次失败，请联系管理员。'
  }
  return text
}

export function FailureReason({ message }: { message: Pick<AssistantMessage, 'status' | 'taskStatus' | 'error'> }) {
  const failed = message.status === 'failed' || (!message.status && message.taskStatus === 'failed')
  if (!failed) return null
  return <section className="aip-task-failure" role="alert"><strong>失败原因</strong><p>{taskFailureHint(message.error)}</p></section>
}
