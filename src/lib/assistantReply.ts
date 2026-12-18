import { taskDisplayStatus, type AssistantMessage, type ChatTask } from '@/api/assistant'

export function wouldReopenSuccessfulTask(previous?: ChatTask['status'], incoming?: ChatTask['status']): boolean {
  return previous === 'success' && incoming !== 'success'
}

export function mergePolledTasks<T extends ChatTask>(previous: T[], incoming: T[]): T[] {
  const byId = new Map(previous.map(task => [task.taskId, task]))
  return incoming.map(task => {
    const current = byId.get(task.taskId)
    return current && wouldReopenSuccessfulTask(current.status, task.status) ? current : task
  })
}

export function mergeConversationHistory(current: AssistantMessage[], incoming: AssistantMessage[]): AssistantMessage[] {
  const byId = new Map(current.map(message => [message.id, message]))
  return incoming.map(message => {
    const previous = byId.get(message.id)
    if (previous && message.role === 'assistant' && previous.taskId === message.taskId &&
        wouldReopenSuccessfulTask(previous.taskStatus, message.taskStatus)) {
      return previous
    }
    return message
  })
}

/** Keep model text and the database task error separate, including partial replies. */
export function applyTaskReply(message: AssistantMessage, task: ChatTask): AssistantMessage {
  if (message.taskId === task.taskId && wouldReopenSuccessfulTask(message.taskStatus, task.status)) return message
  return {
    ...message,
    text: task.content || message.text || (task.status === 'failed' ? '本次生成未完成。' : ''),
    error: task.status === 'failed' ? task.error : null,
    status: taskDisplayStatus(task.status),
    taskStatus: task.status,
    questions: task.questions,
    creatorResult: task.creatorResult,
    artifacts: task.artifacts,
    taskId: task.taskId,
    serverId: task.messageId,
    finishedAt: task.finishedAt ?? message.finishedAt,
    durationMs: task.durationMs ?? message.durationMs,
  }
}
