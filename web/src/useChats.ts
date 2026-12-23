import { invoke } from '@tauri-apps/api/core'
import { computed, reactive, ref, shallowRef, watch } from 'vue'
import { eventLabel, type Execution, type Task } from './query'
import { useQueries, type Attachment } from './useQueries'
import { thinkingConflict, type Thinking } from './thinking'
import type { ModelSettings } from './useModelSettings'

interface Thread { id: string; title: string; updated_at: string; turns: number }
interface Turn { prompt: string; answer: string; task: Task | null; execution?: Execution }

export function useChats(settings?: ModelSettings) {
  const threads = shallowRef<Thread[]>([])
  const id = ref('')
  // 临时选择只在本次运行的当前模型下保留。尚未发出首条消息时用空 ID。
  const overrides = reactive(new Map<string, Thinking>())
  const thinking = computed({
    get: () => overrides.get(id.value),
    set(value: Thinking | undefined) {
      if (value === undefined) overrides.delete(id.value)
      else overrides.set(id.value, value)
    },
  })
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
  const selected = computed(() => thinking.value ?? settings?.defaultThinking ?? 'default')
  function conflict(value: Thinking) {
    if (!settings?.activeModel) return ''
    return thinkingConflict(settings.activeModel.model, value, settings.capabilities, settings.generation, !!attachment.value)
  }
  const preflight = computed(() => conflict(selected.value))
  const canUseDefault = computed(() => selected.value !== 'default' && !conflict('default'))
  const retryable = computed(() => error.value.includes('跟随模型默认'))
  // 重试只能重发被拒绝的那一轮。请求期间切换服务或档位，也要作废迟到的重试提示。
  let inputRevision = 0
  watch([
    draft, () => attachment.value?.repository, () => attachment.value?.number,
    selected, () => settings?.data?.revision, () => settings?.data?.source, () => settings?.data?.selectedId,
  ], () => {
    inputRevision++
    if (retryable.value) error.value = ''
  }, { flush: 'sync' })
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
      overrides.delete('')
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
    if (busy.value || !prompt || preflight.value) return
    const threadId = id.value || crypto.randomUUID()
    pending.value = prompt
    error.value = ''
    const attached = attachment.value
    const submitted = inputRevision
    const modelRevision = settings?.data?.revision
    function reportFailure(detail: string) {
      error.value = submitted !== inputRevision && detail.includes('跟随模型默认')
        ? '上一次请求被拒绝。当前配置或问题已更改，请确认后重新发送。'
        : detail
    }
    try {
      let task: Task | null = null
      let answer: string
      let execution: Execution | undefined
      // 只有本轮附带 PR 才发起查询，普通追问沿用同一会话。
      if (attached) {
        task = await pr.submit(threadId, attached, prompt, thinking.value, modelRevision)
        answer = task.detail
      } else {
        const reply = await invoke<{ answer: string; execution?: Execution }>('ask_llm', { threadId, prompt, thinking: thinking.value, modelRevision })
        answer = reply.answer
        execution = reply.execution
      }
      if (!id.value && thinking.value) overrides.set(threadId, thinking.value)
      id.value = threadId
      overrides.delete('')
      error.value = ''
      turns.value = [...turns.value, { prompt, answer, task, execution }]
      void refresh()
      // PR 服务拒绝参数时保留失败记录和原附件。只在用户确认后使用默认模式重试。
      if (task?.status === 'failed' && task.detail.includes('跟随模型默认')) {
        reportFailure(task.detail)
        return
      }
      // 等桌面端返回本轮记录再清空输入，通信失败时保留原问题和附件供重试。
      draft.value = ''
      attachment.value = null
    } catch (reason) {
      if (reason === 'MODEL_CHANGED' && settings) {
        error.value = await settings.load()
          ? '模型配置已更改，本次未发送。请确认当前模型和服务地址后重新发送。'
          : '模型配置已更改，本次未发送。请重新打开设置确认配置。'
      } else {
        reportFailure(String(reason))
      }
    } finally {
      pending.value = ''
    }
  }

  async function useDefault() {
    if (busy.value || !canUseDefault.value) return
    const retry = retryable.value
    thinking.value = settings?.defaultThinking === 'default' ? undefined : 'default'
    if (retry) await send()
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
    thinking, resetThinking: () => overrides.clear(), preflight, canUseDefault, retryable, useDefault,
    running: pr.running, cancelling: pr.cancelling, cancel, refresh, open, send,
  })
}
export type Chats = ReturnType<typeof useChats>
