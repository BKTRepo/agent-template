import { AssistantApiError, getChatConversation, listChatConversations, loadChatHistory, type ChatConversation } from '@/api/assistant'

// 只跨标签页保存当前账号的会话 ID，不写入消息正文和登录令牌。
export function lastConversation(account: string) {
  const key = `assistant.last-conversation.${account}`
  return {
    read() {
      try { return account ? localStorage.getItem(key) || '' : '' } catch { return '' }
    },
    save(id: string) {
      try { if (account && id) localStorage.setItem(key, id) } catch { /* 存储不可用时仍可正常对话 */ }
    },
    forget(id?: string) {
      try {
        if (account && (id === undefined || localStorage.getItem(key) === id)) localStorage.removeItem(key)
      } catch { /* 其他标签页可能已切换会话 */ }
    },
  }
}

type Page = Awaited<ReturnType<typeof listChatConversations>>

// 自动恢复时只跳过明确失效的记录。手动打开仍由原流程展示只读历史和产物。
export async function restoreConversation(first: Page, preferred: string, isCurrent: () => boolean) {
  const checked = new Set<string>()
  async function tryLoad(id: string, row?: ChatConversation) {
    checked.add(id)
    try {
      const conversation = row ?? await getChatConversation(id)
      if (!isCurrent()) return
      const history = await loadChatHistory(id)
      if (isCurrent() && !history.unavailable) return { conversation, history }
    } catch (error) {
      if (!(error instanceof AssistantApiError && error.statusCode === 404)) throw error
    }
  }

  if (preferred && isCurrent()) {
    const row = first.items.find(item => item.id === preferred)
    if (row || first.total > first.items.length) {
      const found = await tryLoad(preferred, row)
      if (found) return found
    }
  }

  let page = first
  let offset = 0
  while (page.items.length && isCurrent()) {
    for (const row of page.items) {
      if (!isCurrent()) return
      if (checked.has(row.id)) continue
      const found = await tryLoad(row.id, row)
      if (found) return found
    }
    offset += page.items.length
    if (!isCurrent() || offset >= page.total) return
    page = await listChatConversations('', undefined, offset)
  }
}
