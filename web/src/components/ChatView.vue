<script setup lang="ts">
import { computed, nextTick, useTemplateRef, watch } from 'vue'
import { ArrowUp, BookMarked, GitPullRequest, Plus, RefreshCw, Square, X } from '@lucide/vue'
import type { Chats } from '../useChats'
import type { Capabilities, Generation, Thinking } from '../thinking'
import { validatedNumber, type Task } from '../query'
import { guidance } from '../taskEvidence'
import TargetPicker from './TargetPicker.vue'
import { hasRecentEvidence, targetLabel, turnMode } from '../threads'
import QueryResult from './QueryResult.vue'
import AnswerText from './AnswerText.vue'
import MessageIndex from './MessageIndex.vue'
import ResumeTask from './ResumeTask.vue'
import TaskProgress from './TaskProgress.vue'
import ThinkingPicker from './ThinkingPicker.vue'
import ExecutionDetails from './ExecutionDetails.vue'
import '../chat.css'

const props = defineProps<{
  chat: Chats; model?: string; defaultThinking: Thinking; capabilities: Capabilities; generation: Generation
  readOnly?: boolean
}>()
const emit = defineEmits<{ configure: [] }>()
const conversation = useTemplateRef('conversation')
const input = useTemplateRef('input')
const picker = useTemplateRef('picker')
const superseded = computed(() => new Set(props.chat.turns.flatMap(({ task }) =>
  task?.parent_id && task.status === 'succeeded' ? [task.parent_id] : [])))

function locate() {
  const region = conversation.value
  const node = region?.querySelector<HTMLElement>('.task-progress, .pending')
    ?? region?.querySelector<HTMLElement>('.message-list > .result:last-child, .message-list > .message--assistant:last-child')
  if (node) {
    const current = node.querySelector('[aria-current="step"]') ?? node
    current.scrollIntoView({ block: 'start' })
    // 矮窗口中整张卡片可能放不下，优先保证补参和确认操作可见。
    const actions = node.querySelector<HTMLElement>('form .line')
    if (region && actions && actions.getBoundingClientRect().bottom > region.getBoundingClientRect().bottom) {
      actions.scrollIntoView({ block: 'end' })
    }
  } else if (region) region.scrollTop = region.scrollHeight
  const focus = node?.matches('.task-progress') ? node : region
  focus?.focus({ preventScroll: true })
}
defineExpose({ locate })

// 步骤展开会增加等待区高度。只有用户已向上滚动时才保留阅读位置。
watch(() => props.chat.progress, async step => {
  const region = conversation.value
  if (!step || !region || !props.chat.running || region.scrollHeight - region.clientHeight - region.scrollTop > 32) return
  await nextTick()
  if (props.chat.running && !step.budget?.ticket) region.scrollTop = region.scrollHeight
})

watch(() => props.chat.progress?.budget?.ticket, ticket => {
  if (ticket != null && props.chat.running && conversation.value?.getClientRects().length) locate()
  else if (ticket == null && props.chat.running && document.activeElement === document.body) {
    conversation.value?.querySelector<HTMLElement>('.task-progress')?.focus({ preventScroll: true })
  }
}, { flush: 'post' })

watch(() => props.chat.attachment, async (attachment, previous) => {
  const region = conversation.value
  if (!region || !attachment || previous || props.chat.positions.has(props.chat.id)) return
  if (region.scrollHeight - region.clientHeight - region.scrollTop > 32) return
  await nextTick()
  region.scrollTop = region.scrollHeight
})

watch([() => props.chat.turns, () => props.chat.pending, () => props.chat.id, () => props.chat.loading],
  async ([, pending, id, loading], [, wasPending, previous, wasLoading]) => {
  const region = conversation.value
  if (!region) return
  // 切换前直接读取旧列表的实际位置，避免最后一帧的 scroll 事件尚未送达。
  if (previous && !wasLoading && (loading || previous !== id) && !(props.chat.changing && !id)) {
    props.chat.positions.set(previous, region.scrollTop)
  }
  if (loading) return
  // 在 Vue 替换等待提示前判断用户是否已向上翻阅，避免新回答把阅读位置拉回底部。
  const readingHistory = wasPending && !pending &&
    region.scrollHeight - region.clientHeight - region.scrollTop > 32
  await nextTick()
  if (id !== props.chat.id || props.chat.loading) return
  if ((wasLoading || previous !== id) && props.chat.positions.has(id) && !wasPending) {
    region.scrollTop = props.chat.positions.get(id)!
  } else if (!readingHistory) {
    region.scrollTop = region.scrollHeight
    // 证据列表超过一屏时对齐结果顶部，让用户先读到回答。
    const result = region.querySelector('.message-list > .result:last-child')
    if (wasPending && !pending && result && result.clientHeight > region.clientHeight) {
      result.scrollIntoView({ block: 'start' })
    }
  }
  if (!props.chat.busy && !readingHistory) input.value?.focus({ preventScroll: true })
})

function reuse(task: Task) {
  const pr = validatedNumber(task)
  if (!pr || props.chat.busy) return
  props.chat.target = null
  props.chat.attachment = { repository: task.repository, number: pr }
  input.value?.focus({ preventScroll: true })
}

function submit() {
  // 等用户完成设置后自行重试，保留当前问题和 PR 附件。
  if (!props.model) emit('configure')
  else void props.chat.send()
}

function selectThinking(value: Thinking) {
  props.chat.thinking = value === props.defaultThinking ? undefined : value
}

function handleEnter(event: KeyboardEvent) {
  // 中文输入法也用回车确认候选词，部分 WebView 此时只报告键码 229。
  if (event.repeat) { event.preventDefault(); return }
  if (event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  submit()
}
</script>

<template>
  <div class="chat-view">
    <div ref="conversation" class="conversation" role="log" aria-label="对话消息" tabindex="0">
      <div v-if="chat.loading" class="empty-state">正在读取会话…</div>
      <div v-else-if="!chat.turns.length && !chat.pending" class="empty-state">
        <slot name="empty"><p>今天想聊点什么？</p></slot>
      </div>
      <div v-else class="message-list">
        <template v-for="(turn, index) in chat.turns" :key="chat.id + index">
          <article class="message message--user">
            <small>{{ turnMode(chat.turns, index) }}</small>
            <small v-if="turn.task?.target" :title="targetLabel(turn.task.target, true)">{{ targetLabel(turn.task.target) }}</small>
            <small v-else-if="turn.target" :title="targetLabel(turn.target, true)">{{ targetLabel(turn.target, true) }}</small>
            <small v-if="turn.task && turn.task.target?.kind !== 'repository'"><GitPullRequest :size="14" />{{ turn.task.repository }}<span v-if="validatedNumber(turn.task)">#{{ validatedNumber(turn.task) }}</span></small>
            <p>{{ turn.prompt }}</p>
          </article>
          <QueryResult v-if="turn.task" :task="turn.task" :key="turn.task.id" :replay="index < chat.replayCount"
            :newer="superseded.has(turn.task.id)" compact>
            <button v-if="!readOnly && turn.task.needs_receipt" class="secondary" :disabled="chat.busy"
              @click="chat.reconcile(turn.task)">核对回执</button>
            <template v-if="!readOnly && !turn.task.resume && !turn.task.needs_receipt && !turn.task.events.some(e => e.kind === 'write_dispatched') && (turn.task.target || validatedNumber(turn.task)) && !chat.mixed">
              <button v-if="validatedNumber(turn.task)" class="secondary trailing reuse-pr" :disabled="chat.busy" title="将此 PR 添加到输入框，换个问题" @click="reuse(turn.task)">
                <Plus :size="14" />再查此 PR
              </button>
              <button class="secondary reuse-pr" :disabled="chat.busy" title="使用原问题发起新任务，保留原结论"
                @click="model ? chat.requery(turn) : emit('configure')"><RefreshCw :size="13" />重新查询</button>
            </template>
          </QueryResult>
          <article v-else class="message message--assistant"><AnswerText :text="turn.answer" /></article>
          <ResumeTask v-if="!readOnly && turn.task?.resume" :key="turn.task.id + ':' + turn.task.resume.version"
            :task="turn.task" :chat="chat" />
          <ExecutionDetails v-if="!turn.task && turn.execution" :execution="turn.execution" />
        </template>
        <template v-if="chat.pending">
          <article class="message message--user">
            <small v-if="chat.attachment">{{ chat.attachment.repository }}#{{ chat.attachment.number }}</small>
            <small v-if="chat.target">{{ targetLabel(chat.target) }}</small>
            <p>{{ chat.pending }}</p>
          </article>
          <TaskProgress v-if="chat.running" :chat="chat" />
          <p v-else class="pending" role="status"><span />{{ chat.phase }}</p>
        </template>
      </div>
    </div>
    <MessageIndex v-if="!chat.loading && (chat.turns.length || chat.pending)" :key="chat.id"
      :conversation="conversation" :turns="chat.turns" :pending="chat.pending" />
    <div v-if="readOnly" class="composer-area"><slot name="return" /></div>
    <div v-else class="composer-area">
      <button v-if="chat.running" class="locate-task" type="button" aria-keyshortcuts="Alt+End" @click="locate">
        {{ chat.phase }} · 定位当前步骤 <kbd>Alt + End</kbd>
      </button>
      <div v-if="chat.preflight || chat.error" role="alert" class="error-text composer-alert">
        <span>{{ chat.preflight || chat.error }} {{ !chat.preflight ? guidance(chat.error) : '' }}</span>
        <template v-if="chat.preflight || chat.retryable">
          <button v-if="chat.canUseDefault" class="secondary" :disabled="chat.busy" @click="chat.useDefault()">
            {{ chat.retryable ? '使用模型默认重试' : '切换到模型默认' }}
          </button>
          <button class="secondary" @click="emit('configure')">模型配置</button>
        </template>
      </div>
      <form class="composer" @submit.prevent="submit()">
        <div v-if="chat.mixed" class="context">旧会话含多个仓库，仅供回看。请选择仓库新建聊天。</div>
        <button v-else-if="chat.repository && !chat.running" class="context" type="button" :disabled="chat.busy" title="选择仓库与对象"
          @click="picker?.show()"><BookMarked :size="14" />{{ chat.repository }}</button>
        <div v-if="chat.target" class="attachment">
          <button type="button" :disabled="chat.busy" :title="targetLabel(chat.target, true)" @click="picker?.show()">{{ targetLabel(chat.target) }}</button>
          <button v-if="!chat.busy" type="button" aria-label="移除对象" @click="chat.target = null"><X :size="14" /></button>
        </div>
        <div v-if="chat.attachment" class="attachment">
          <button type="button" :disabled="chat.busy" @click="picker?.show()" title="更换 PR">
            <GitPullRequest :size="15" />{{ chat.attachment.repository }}#{{ chat.attachment.number }}
          </button>
          <button v-if="!chat.busy" type="button" aria-label="移除 PR" @click="chat.attachment = null"><X :size="14" /></button>
        </div>
        <div v-if="chat.withTools && !chat.running" class="task-access">
          <label><input v-model="chat.confirmTools" type="checkbox" :disabled="chat.busy" />逐次确认工具调用</label>
        </div>
        <textarea v-show="!chat.running" ref="input" :value="chat.pending ? '' : chat.draft" :disabled="chat.busy || chat.mixed"
          @input="chat.editDraft(($event.target as HTMLTextAreaElement).value)"
          aria-label="你的问题" rows="2" @keydown.enter="handleEnter"
          :placeholder="chat.attachment ? '询问 PR 概况、变更文件或主讨论区…' : chat.target?.kind === 'repository' ? '例如，最近有哪些未关闭的 Issue？' : chat.target ? '围绕所选对象提问…' : hasRecentEvidence(chat.turns) ? '继续追问，或通过 + 发起新查询…' : '输入问题，或通过 + 添加 PR 等对象…'" />
        <div class="composer-actions">
          <button type="button" class="plus-button" title="选择仓库与对象" aria-label="添加 PR 或其他对象" :disabled="chat.busy" @click="picker?.show()">
            <Plus :size="19" />
          </button>
          <span class="access" :title="chat.full ? '每项写入均需单独批准' : '仅可读取公开仓库，不允许外部写入'">{{ chat.full ? '完整' : '只读' }}</span>
          <span class="keyboard-hint">{{ chat.withTools ? '查询仓库' : hasRecentEvidence(chat.turns) ? '基于证据追问' : '普通问答' }}</span>
          <ThinkingPicker v-if="model" :model="model" :value="chat.thinking ?? defaultThinking"
            :capabilities="capabilities" :generation="generation" :with-tools="chat.withTools"
            :disabled="chat.loading" @select="selectThinking" @configure="emit('configure')"
            @confirm="input?.focus({ preventScroll: true })" />
          <button v-else type="button" class="configure-model trailing" @click="emit('configure')">设置模型</button>
          <button v-if="chat.running" type="button" class="send-button" title="取消查询 (Ctrl + Shift + X)" aria-label="取消查询" aria-keyshortcuts="Control+Shift+X"
            :disabled="chat.cancelling" @click="chat.cancel()"><Square :size="14" fill="currentColor" /></button>
          <button v-else class="send-button" type="submit" aria-label="发送" :title="chat.preflight || (model ? '发送' : '请先设置模型')"
            :disabled="chat.busy || chat.mixed || !!chat.preflight || !chat.draft.trim()">
            <span v-if="chat.pending" class="spinner" /><ArrowUp v-else :size="18" />
          </button>
        </div>
      </form>
    </div>
    <TargetPicker ref="picker" :chat="chat" @selected="nextTick(() => input?.focus({ preventScroll: true }))" />
  </div>
</template>
