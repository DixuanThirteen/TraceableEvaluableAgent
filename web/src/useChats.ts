import { invoke } from '@tauri-apps/api/core'
import { computed, reactive, ref, shallowRef, watch } from 'vue'
import { eventLabel, validatedNumber, type Execution, type Task } from './query'
import { useQueries, type Attachment } from './useQueries'
import { thinkingConflict, type Thinking } from './thinking'
import type { ModelSettings } from './useModelSettings'
import type { Operation, Selection, Snapshot, Thread, Turn } from './threads'

const releases = /发布|远端草稿|远程草稿|更新日志|变更日志|版本说明|changelog|releases?(?![a-z0-9_.\-/]| *分支)|版本之间|两个版本|版本变更/i
const dependencies = /依赖|引入链|谁引入|由谁引入|哪些包|包版本|漏洞|安全公告|锁文件|锁定版本|lockfile|package-lock|uv\.lock|Cargo\.lock|dependencies|dependency|vulnerabilit|\bOSV\b/i

function wantsRepositoryQuery(text: string) {
  if (/刚才|上次|已有证据|上面|之前的|不要联网|不联网|不要查询|无需查询/.test(text)) return false
  const reference = /#\s*\d+|(?:issue|pr|pull request)\s*\d+|\b[a-f0-9]{7,40}\b|\/(?:issues|pull)\/\d+/i
  const history = /提交历史|修改历史|路径历史|贡献者|评审候选人|谁.{0,5}(?:改过|修改了).*(?:\.|\/|README)|commit history|contributors/i
  const search = /搜|找|查|列|有哪|最近|最新|多少|未关闭|开放|待处理|open|closed|list|search|find/i
  const items = /issue|pr\b|pull request|工单|工作项|缺陷|待办|合并请求|bug|问题单/i
  const actions = /\b(?:ci|actions|workflows?|rerun|jobs?)\b|工作流|流水线|重跑|持续集成|(?:检查|构建|测试|作业).{0,6}(?:失败|不通过|没通过|未通过|没过)|失败的?(?:检查|构建|测试|作业)|failed checks?|checks? (?:have )?fail(?:ed|ing)?/i
  const onboarding = /上手|启动|跑测试|运行测试|测试命令|运行项目|怎么运行|如何运行|项目入口|入口文件|定位入口|程序入口|搜(?:索)?代码|源码|文档检索|查文档|贡献指南|README|CONTRIBUTING|读取.{0,80}(?:行|文件)|search_docs|search_code|read_repo_file|getting started|run (?:the )?tests|entry point/i
  const notice = /发给|发到|发送消息|发送到|通知到|提醒|send (?:a )?message|remind/i
  return onboarding.test(text) || notice.test(text) || releases.test(text) || dependencies.test(text) || actions.test(text) || reference.test(text) || history.test(text) || (search.test(text) && items.test(text))
}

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
  const target = ref<Snapshot | null>(null)
  const bound = ref('')
  const selectedThread = computed(() => threads.value.find(row => row.id === id.value))
  const repository = computed(() => selectedThread.value?.repositories?.[0] || bound.value)
  const mixed = computed(() => (selectedThread.value?.repositories?.length ?? 0) > 1)
  const keyword = ref('')
  const changing = ref(false)
  // 未发送的输入只在当前窗口保留，切换会话不会把草稿写进聊天记录。
  const drafts = reactive(new Map<string, { text: string; pr: Attachment | null; target: Snapshot | null }>())
  const positions = new Map<string, number>()
  const unsent = computed(() => [...drafts.entries()].filter(([key]) => key.startsWith('draft:'))
    .map(([key, value]) => ({ id: key, text: value.text || '未发送' })))
  function remember() {
    if (draft.value || attachment.value || target.value) {
      drafts.set(id.value || 'draft:' + crypto.randomUUID(), { text: draft.value, pr: attachment.value, target: target.value })
    } else drafts.delete(id.value)
  }
  const pending = ref('')
  const submittedModel = ref('')
  const loading = ref(false)
  const error = ref('')
  const listError = ref('')
  const pr = useQueries()
  const busy = computed(() => loading.value || changing.value || !!pending.value)
  // 显式附件优先。已经绑定仓库后，含新对象或搜索条件的问题也可发起查询。
  const queryTarget = computed<Selection | null>(() => {
    const item = target.value
    if (item) {
      if (item.kind === 'range' && !dependencies.test(draft.value) && !releases.test(draft.value) && !/变更|变化|提交|合并|PR|Issue|比较|改动/i.test(draft.value)) return null
      const { repository, kind, value, base, baseKind } = item
      return { repository, kind, value, ...(base ? { base, baseKind } : {}), ...(kind === 'range' ? { valueKind: item.valueKind } : {}) }
    }
    if (!repository.value || attachment.value || mixed.value) return null
    return wantsRepositoryQuery(draft.value) ? { repository: repository.value, kind: 'repository', value: '' } : null
  })
  // 只有同一会话中唯一、核验过的 PR 才能用作实时追问的附件。
  const liveFollowup = computed(() => {
    if (attachment.value || target.value || mixed.value ||
      !/^(?:这个\s*PR\s*)?(?:现在|目前|最新|刚刚)(?:已经|是否|有)?合并(?:了吗|了么|吗|没|了|没有)?[?？。!！]*$/i.test(draft.value.trim())) return null
    const numbers = new Set<number>()
    for (const { task } of turns.value) {
      if (!task || task.invalidEvidence || task.repository.toLowerCase() !== repository.value.toLowerCase()) continue
      const number = validatedNumber(task)
      if (number && task.events.some(e => e.kind === 'tool_result')) numbers.add(number)
    }
    return numbers.size === 1 ? { repository: repository.value, number: [...numbers][0]! } : null
  })
  const withTools = computed(() => !!attachment.value || !!liveFollowup.value || !!queryTarget.value)
  const selected = computed(() => thinking.value ?? settings?.defaultThinking ?? 'default')
  function conflict(value: Thinking) {
    if (!settings?.activeModel) return ''
    return thinkingConflict(settings.activeModel.model, value, settings.capabilities, settings.generation, withTools.value)
  }
  const preflight = computed(() => conflict(selected.value))
  const canUseDefault = computed(() => selected.value !== 'default' && !conflict('default'))
  const retryable = computed(() => !error.value.startsWith('重新查询未完成。') && error.value.includes('跟随模型默认'))
  // 重试只能重发被拒绝的那一轮。请求期间切换服务或档位，也要作废迟到的重试提示。
  let inputRevision = 0
  watch([
    draft, target, () => attachment.value?.repository, () => attachment.value?.number,
    selected, () => settings?.data?.revision, () => settings?.data?.source, () => settings?.data?.selectedId,
  ], () => {
    inputRevision++
    if (retryable.value) error.value = ''
  }, { flush: 'sync' })
  const phase = computed(() => {
    if (!withTools.value) return '正在等待模型回复'
    if (pr.cancelling.value) return '正在取消查询'
    const last = pr.progress.value
    return last ? eventLabel[last.kind] ?? '正在处理' : '正在启动仓库查询'
  })
  // 侧栏刷新和切换会话可以并发，各自只接受最后一次请求的结果。
  let revision = 0
  let listRevision = 0

  async function refresh() {
    const version = ++listRevision
    listError.value = ''
    try {
      const rows = await invoke<Thread[]>('chat_threads', { keyword: keyword.value })
      if (version === listRevision) threads.value = rows
    } catch (reason) {
      if (version === listRevision) listError.value = String(reason)
    }
  }

  async function open(next = '') {
    if (pending.value || changing.value) return
    const version = ++revision
    error.value = ''
    loading.value = !!next
    try {
      const local = next.startsWith('draft:')
      const rows = next && !local ? await invoke<Turn[]>('chat_detail', { id: next }) : []
      if (revision !== version) return
      remember()
      overrides.delete('')
      id.value = local ? '' : next
      bound.value = rows.find(row => row.task?.repository)?.task?.repository ?? ''
      turns.value = rows
      // 只把打开会话时读到的轮次标为回放，之后追加的查询属于实时执行。
      replayCount.value = rows.length
      const saved = drafts.get(next)
      draft.value = saved?.text ?? ''
      attachment.value = saved?.pr ?? null
      target.value = saved?.target ?? null
      drafts.delete(next)
    } catch (reason) {
      if (revision === version) error.value = String(reason)
    } finally {
      if (revision === version) loading.value = false
    }
  }

  function willFork(name: string) {
    return mixed.value || (!!repository.value && name.trim().toLowerCase() !== repository.value.toLowerCase())
  }

  async function bind(selection: Selection) {
    if (busy.value) return false
    changing.value = true
    const fork = willFork(selection.repository)
    const next = fork || !id.value ? crypto.randomUUID() : id.value
    try {
      const snapshot = await invoke<Snapshot>('bind_repository', { id: next, target: selection })
      if (fork) {
        remember()
        turns.value = []
        replayCount.value = 0
        draft.value = ''
      } else if (!id.value && thinking.value) overrides.set(next, thinking.value)
      overrides.delete('')
      id.value = next
      bound.value = snapshot.repository
      attachment.value = snapshot.kind === 'pr' ? { repository: snapshot.repository, number: Number(snapshot.value) } : null
      target.value = snapshot.kind === 'pr' ? null : snapshot
      error.value = ''
      await refresh()
      return true
    } finally {
      changing.value = false
    }
  }

  function forget(removed: string[]) {
    for (const key of removed) {
      drafts.delete(key)
      overrides.delete(key)
      positions.delete(key)
      if (id.value === key) {
        draft.value = ''
        attachment.value = null
        target.value = null
        bound.value = id.value = error.value = ''
        turns.value = []
        replayCount.value = 0
      }
    }
  }

  async function change(row: Thread, operation: Operation, value: string | boolean) {
    if (busy.value) return false
    changing.value = true
    try {
      await invoke('change_thread', { id: row.id, operation, value })
      if (operation === 'delete') forget([row.id])
      await refresh()
      return true
    } finally {
      changing.value = false
    }
  }

  async function requery(turn: Turn) {
    const task = turn.task
    const number = task && validatedNumber(task)
    if (!task || task.needs_receipt || (!number && !task.target) || busy.value || willFork(task.repository)) return
    const saved = { draft: draft.value, attachment: attachment.value, target: target.value }
    draft.value = task.target?.kind === 'run' && task.events.some(e => e.kind === 'write_dispatched')
      ? '只查询本次运行的最新尝试和最终状态。' : turn.prompt
    attachment.value = number ? { repository: task.repository, number, parentId: task.id } : null
    target.value = task.target ?? null
    const blocked = preflight.value
    await send(task.id)
    if (saved.draft || saved.attachment || saved.target) {
      const failure = blocked || error.value
      draft.value = saved.draft
      attachment.value = saved.attachment
      target.value = saved.target
      if (failure) error.value = '重新查询未完成。' + failure
    }
  }

  function editDraft(text: string) {
    // 修改失败重查的原问题后，下一次发送属于独立查询。
    if (attachment.value?.parentId && draft.value !== text) {
      const { repository, number } = attachment.value
      attachment.value = { repository, number }
    }
    draft.value = text
  }

  async function send(parentId?: string) {
    const prompt = draft.value.trim()
    if (busy.value || !prompt || preflight.value || mixed.value) return
    const threadId = id.value || crypto.randomUUID()
    submittedModel.value = settings?.activeModel?.model ?? ''
    pending.value = prompt
    error.value = ''
    if (liveFollowup.value) attachment.value = liveFollowup.value
    const attached = attachment.value ?? (queryTarget.value ? { repository: queryTarget.value.repository, target: queryTarget.value, parentId } : null)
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
      let snapshot: Snapshot | undefined
      // 普通追问沿用同一会话，查询附件由桌面壳重新核验。
      if (attached) {
        task = await pr.submit(threadId, attached, prompt, thinking.value, modelRevision)
        answer = task.detail
      } else {
        const selection = target.value
        const reply = await invoke<{ answer: string; execution?: Execution; target?: Snapshot }>('ask_llm', {
          threadId, prompt, thinking: thinking.value, modelRevision,
          ...(selection ? { target: {
            repository: selection.repository, kind: selection.kind, value: selection.value, base: selection.base,
            baseKind: selection.baseKind, valueKind: selection.valueKind,
          } } : {}),
        })
        answer = reply.answer
        execution = reply.execution
        snapshot = reply.target
      }
      if (!id.value && thinking.value) overrides.set(threadId, thinking.value)
      id.value = threadId
      overrides.delete('')
      error.value = ''
      if (attached) bound.value = attached.repository
      turns.value = [...turns.value, { prompt, answer, task, execution, target: snapshot }]
      void refresh()
      // PR 服务拒绝参数时保留失败记录和原附件。只在用户确认后使用默认模式重试。
      if (task?.status === 'failed' && task.detail.includes('跟随模型默认')) {
        reportFailure(task.detail)
        return
      }
      // 等桌面端返回本轮记录再清空输入，通信失败时保留原问题和附件供重试。
      draft.value = ''
      attachment.value = null
      target.value = null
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

  async function resume(task: Task, decision: string, number?: number, body?: string) {
    if (busy.value || task.resume?.thread !== id.value || !turns.value.some(t => t.task?.id === task.id && t.task.resume?.version === task.resume?.version)) return
    pending.value = '继续原任务'
    error.value = ''
    try {
      const next = await pr.resume(task, decision, number, body, thinking.value, settings?.data?.revision)
      if (next.id !== task.id) throw new Error('返回的任务与原任务不一致。')
      turns.value = turns.value.map(t => t.task?.id === task.id ? { ...t, task: next, answer: next.detail } : t)
      void refresh()
    } catch (reason) {
      error.value = String(reason)
      // 竞争失败或通信中断后只读取最新状态，不再次提交答复。
      try {
        const next = await invoke<Task>('query_detail', { id: task.id })
        if (next.id === task.id) turns.value = turns.value.map(t => t.task?.id === task.id ? { ...t, task: next, answer: next.detail } : t)
      } catch { /* 保留原错误 */ }
    } finally {
      pending.value = ''
    }
  }

  async function reconcile(task: Task) {
    if (busy.value || !task.needs_receipt) return
    changing.value = true
    error.value = ''
    try {
      const next = await invoke<Task>('reconcile_receipt', { id: task.id })
      if (next.id === task.id) turns.value = turns.value.map(t => t.task?.id === task.id ? { ...t, task: next } : t)
    } catch (reason) {
      error.value = String(reason)
    } finally {
      changing.value = false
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
    repository, withTools, selectedThread, mixed, willFork, bind, change, changing, requery, editDraft, target, keyword, drafts, positions, unsent,
    id, threads, turns, replayCount, draft, attachment, pending, busy, loading, error, listError, phase,
    thinking, resetThinking: () => overrides.clear(), preflight, canUseDefault, retryable, useDefault,
    running: pr.running, cancelling: pr.cancelling, cancel, refresh, open, send, resume, reconcile, forget,
    progress: pr.progress, steps: pr.steps, deadline: pr.deadline, full: pr.full, confirmTools: pr.confirmTools, submittedModel,
    responding: pr.responding, decide: pr.decide,
  })
}
export type Chats = ReturnType<typeof useChats>
