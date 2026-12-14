import { invoke } from '@tauri-apps/api/core'
import { computed, reactive, ref, shallowRef } from 'vue'
import { eventLabel, type Task } from './query'
import { useQueries, type Attachment } from './useQueries'

interface Thread { id: string; title: string; updated_at: string; turns: number }
interface Turn { prompt: string; answer: string; task: Task | null }

export function useChats() {
  const threads = shallowRef<Thread[]>([])
  const id = ref('')
  const turns = shallowRef<Turn[]>([])
  const replayCount = ref(0)
  const draft = ref('')
  const attachment = ref<Attachment | null>(null)
  const pending = ref('')
  const loading = ref(false)
  const error = ref('')
  const listError = ref('')
  const pr = useQueries()
  const busy = computed(() => loading.value || !!pending.value)
  const phase = computed(() => {
    if (!attachment.value) return '正在等待模型回复'
    if (pr.cancelling.value) return '正在取消查询'
    const last = pr.progress.value
    return last ? eventLabel[last.kind] ?? '正在处理' : '正在启动 PR 查询'
  })
  // 侧栏刷新和切换会话可以并发，各自只接受最后一次请求的结果。
  let revision = 0
  let listRevision = 0

  async function refresh() {
    const version = ++listRevision
    listError.value = ''
    try {
      const rows = await invoke<Thread[]>('chat_threads')
      if (version === listRevision) threads.value = rows
    } catch (reason) {
      if (version === listRevision) listError.value = String(reason)
    }
  }

  async function open(next = '') {
    if (pending.value) return
    const version = ++revision
    error.value = ''
    loading.value = !!next
    try {
      const rows = next ? await invoke<Turn[]>('chat_detail', { id: next }) : []
      if (revision !== version) return
      id.value = next
      turns.value = rows
      // 只把打开会话时读到的轮次标为回放，之后追加的查询属于实时执行。
      replayCount.value = rows.length
      draft.value = ''
      attachment.value = null
    } catch (reason) {
      if (revision === version) error.value = String(reason)
    } finally {
      if (revision === version) loading.value = false
    }
  }

  async function send() {
    const prompt = draft.value.trim()
    if (busy.value || !prompt) return
    const threadId = id.value || crypto.randomUUID()
    pending.value = prompt
    error.value = ''
    const attached = attachment.value
    try {
      let task: Task | null = null
      let answer: string
      // 只有本轮附带 PR 才发起查询，普通追问沿用同一会话。
      if (attached) {
        task = await pr.submit(threadId, attached, prompt)
        answer = task.detail
      } else {
        const reply = await invoke<{ answer: string }>('ask_llm', { threadId, prompt })
        answer = reply.answer
      }
      id.value = threadId
      error.value = ''
      turns.value = [...turns.value, { prompt, answer, task }]
      // 等桌面端返回本轮记录再清空输入，通信失败时保留原问题和附件供重试。
      draft.value = ''
      attachment.value = null
      void refresh()
    } catch (reason) {
      error.value = String(reason)
    } finally {
      pending.value = ''
    }
  }

  async function cancel() {
    if (!pr.running.value || pr.cancelling.value) return
    error.value = ''
    try {
      await pr.cancel()
    } catch (reason) {
      error.value = '取消查询失败，仍在等待查询结果。' + String(reason)
    }
  }

  return reactive({
    id, threads, turns, replayCount, draft, attachment, pending, busy, loading, error, listError, phase,
    running: pr.running, cancelling: pr.cancelling, cancel, refresh, open, send,
  })
}
export type Chats = ReturnType<typeof useChats>
