import type { AssistantMessage } from '@/api/assistant'

export function TaskIdentifier({ taskId }: { taskId?: number }) {
  if (taskId === undefined || !Number.isSafeInteger(taskId) || taskId <= 0) return null
  return <span className="aip-task-id">任务 ID：{taskId}</span>
}

export function ConversationIdentifier({ conversationId }: { conversationId?: string }) {
  if (!conversationId) return null
  return <span className="aip-conversation-id">会话 ID：<code>{conversationId}</code></span>
}

export function FailureReason({ message }: { message: Pick<AssistantMessage, 'status' | 'taskStatus' | 'error'> }) {
  const failed = message.status === 'failed' || (!message.status && message.taskStatus === 'failed')
  if (!failed) return null
  const reason = message.error?.trim() || '后台未记录具体失败原因，请联系维护人员并提供任务 ID。'
  if (reason.length > 160) {
    return <details className="aip-task-failure" role="alert">
      <summary><strong>失败原因</strong><span>{reason.slice(0, 120)}…</span></summary>
      <p>{reason}</p>
    </details>
  }
  return <section className="aip-task-failure" role="alert"><strong>失败原因</strong><p>{reason}</p></section>
}
