import { Channel, invoke } from '@tauri-apps/api/core'
import { ref, shallowRef } from 'vue'
import { validPrNumber, validRepository, type Progress, type Task } from './query'
import type { Selection } from './threads'
import type { Thinking } from './thinking'

export interface Attachment { repository: string; number: number; parentId?: string }

export function useQueries() {
  const running = ref(false)
  const cancelling = ref(false)
  const progress = shallowRef<Progress | null>(null)
  const steps = shallowRef<Progress[]>([])
  const deadline = ref(0)
  const confirmTools = ref(false)
  const full = ref(false)
  const responding = ref(false)
  let revision = 0

  async function submit(threadId: string, attachment: Attachment | { repository: string; target: Selection; parentId?: string }, prompt: string, thinking?: Thinking, modelRevision?: string): Promise<Task> {
    if (running.value) throw new Error('已有仓库查询正在执行。')
    const repository = attachment.repository.trim()
    const question = prompt.trim()
    if (!threadId.trim() || !question) throw new Error('请在会话中输入查询问题。')
    if (!validRepository(repository) || ('number' in attachment && !validPrNumber(attachment.number))) {
      throw new Error('请检查附件中的 GitHub 仓库和 PR 编号。')
    }

    const version = ++revision
    running.value = true
    progress.value = null
    steps.value = []
    deadline.value = 0
    try {
      // 上一轮的通道可能在新查询启动后才送达消息，单看 running 无法区分。
      const onProgress = new Channel<Progress>(message => {
        if (version !== revision || !running.value) return
        if (progress.value && (message.task_id !== progress.value.task_id ||
          (message.budget && progress.value.budget && message.budget.step <= progress.value.budget.step))) return
        progress.value = message
        if (message.kind !== 'started') {
          // 进度回看只需步骤和预算。一次性标识和写入正文仅留在当前交互。
          const step = message.budget?.ticket == null ? message : {
            ...message, budget: { ...message.budget, ticket: null, write: undefined },
          }
          steps.value = [...steps.value, step]
        }
        if (message.budget) deadline.value = performance.now() + message.budget.milliseconds
        responding.value = false
      })
      return await invoke<Task>('query_pr', {
        threadId, repository, question, thinking, modelRevision, onProgress,
        ...('number' in attachment ? { prNumber: attachment.number } : { target: attachment.target }),
        ...(attachment.parentId ? { parentId: attachment.parentId } : {}),
        ...(full.value && ('number' in attachment || (['run', 'repository', 'range', 'tag', 'branch', 'commit'].includes(attachment.target.kind) && !attachment.parentId)) ? { full: true } : {}),
        ...(confirmTools.value ? { confirmTools: true } : {}),
      })
    } finally {
      if (['needs_run', 'needs_number', 'awaiting_confirmation'].includes(steps.value.at(-1)?.kind ?? '')) progress.value = null
      running.value = cancelling.value = responding.value = false
    }
  }

  async function resume(task: Task, decision: string, number?: number, draft?: string, thinking?: Thinking, modelRevision?: string) {
    const info = task.resume
    if (running.value || !info?.thread || task.status !== 'paused') throw new Error('任务状态已变化。')
    if (decision !== 'cancel' && decision !== 'decline' && info.full && !full.value) throw new Error('请先恢复完整模式。')
    const version = ++revision
    running.value = true
    progress.value = null
    steps.value = []
    deadline.value = 0
    const onProgress = new Channel<Progress>(msg => {
      if (version !== revision || !running.value || msg.task_id !== task.id) return
      if (progress.value?.budget && msg.budget && msg.budget.step <= progress.value.budget.step) return
      progress.value = msg
      if (msg.kind !== 'started') steps.value = [...steps.value, msg]
      if (msg.budget) deadline.value = performance.now() + msg.budget.milliseconds
    })
    try {
      return await invoke<Task>('resume_query', {
        threadId: info.thread, full: full.value, thinking, modelRevision, onProgress,
        resume: { id: task.id, version: info.version, interaction: info.interaction, decision, number, draft },
      })
    } finally {
      running.value = cancelling.value = responding.value = false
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

  async function decide(approve: boolean, number?: number, edit?: string) {
    const step = progress.value
    const ticket = step?.budget?.ticket
    if (!running.value || cancelling.value || responding.value || ticket == null) return
    const choices = step?.budget?.choices
    if (approve && choices && !choices.some(row => row.run_id === number)) return
    const write = step?.budget?.write
    if (edit !== undefined && (!write?.editable || approve || !edit.trim() || edit.length > 32000)) return
    if (write && (approve || edit !== undefined) && (!full.value || performance.now() >= deadline.value)) return
    responding.value = true
    try {
      await invoke('decide_query', { ticket, approve, number, ...(edit !== undefined ? { edit } : {}) })
    } catch (reason) {
      if (!running.value || progress.value !== step) return
      responding.value = false
      throw reason
    }
  }

  return { running, cancelling, progress, steps, deadline, full, confirmTools, responding, submit, resume, cancel, decide }
}
