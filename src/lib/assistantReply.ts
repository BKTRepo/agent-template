import { taskDisplayStatus, type AssistantMessage, type ChatTask } from '@/api/assistant'

/** Keep model text and the database task error separate, including partial replies. */
export function applyTaskReply(message: AssistantMessage, task: ChatTask): AssistantMessage {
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
