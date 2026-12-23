import { Channel, invoke } from '@tauri-apps/api/core'
import { ref, shallowRef } from 'vue'
import { validPrNumber, validRepository, type Progress, type Task } from './query'
import type { Thinking } from './thinking'

export interface Attachment { repository: string; number: number }

export function useQueries() {
  const running = ref(false)
  const cancelling = ref(false)
  const progress = shallowRef<Progress | null>(null)
  let revision = 0

  async function submit(threadId: string, attachment: Attachment, prompt: string, thinking?: Thinking, modelRevision?: string): Promise<Task> {
    if (running.value) throw new Error('已有 PR 查询正在执行。')
    const repository = attachment.repository.trim()
    const question = prompt.trim()
    if (!threadId.trim() || !question) throw new Error('请在会话中输入查询问题。')
    if (!validRepository(repository) || !validPrNumber(attachment.number)) {
      throw new Error('请检查附件中的 GitHub 仓库和 PR 编号。')
    }

    const version = ++revision
    running.value = true
    progress.value = null
    try {
      // 上一轮的通道可能在新查询启动后才送达消息，单看 running 无法区分。
      const onProgress = new Channel<Progress>(message => {
        if (version === revision && running.value) progress.value = message
      })
      return await invoke<Task>('query_pr', {
        threadId, repository, prNumber: attachment.number, question, thinking, modelRevision, onProgress,
      })
    } finally {
      running.value = cancelling.value = false
    }
  }

  async function cancel() {
    if (!running.value || cancelling.value) return
    cancelling.value = true
    const version = revision
    try {
      // 取消命令只负责发出请求，最终状态仍由 query_pr 返回。
      await invoke('cancel_query')
    } catch (reason) {
      // 查询可能已经结束，迟到的取消错误不应影响下一轮。
      if (version !== revision || !running.value) return
      cancelling.value = false
      throw reason
    }
  }

  return { running, cancelling, progress, submit, cancel }
}
