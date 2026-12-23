<script setup lang="ts">
import { nextTick, ref, useTemplateRef, watch } from 'vue'
import { ArrowUp, ChevronRight, GitPullRequest, Plus, Square, X } from '@lucide/vue'
import type { Chats } from '../useChats'
import type { Capabilities, Generation, Thinking } from '../thinking'
import { validatedNumber, type Task } from '../query'
import PullRequestPicker from './PullRequestPicker.vue'
import RepositoryField from './RepositoryField.vue'
import QueryResult from './QueryResult.vue'
import AnswerText from './AnswerText.vue'
import ThinkingPicker from './ThinkingPicker.vue'
import ExecutionDetails from './ExecutionDetails.vue'
import '../chat.css'

const props = defineProps<{
  chat: Chats; model?: string; defaultThinking: Thinking; capabilities: Capabilities; generation: Generation
}>()
const emit = defineEmits<{ configure: [] }>()
const conversation = useTemplateRef('conversation')
const input = useTemplateRef('input')
const menu = useTemplateRef('menu')
const dialog = useTemplateRef('dialog')
const add = useTemplateRef('add')
let focusAfterDialog: HTMLElement | null = null
const repo = ref('octocat/Hello-World')
const number = ref<number | null>(null)

watch(() => props.chat.attachment, async (attachment, previous) => {
  const region = conversation.value
  if (!region || !attachment || previous) return
  if (region.scrollHeight - region.clientHeight - region.scrollTop > 32) return
  await nextTick()
  region.scrollTop = region.scrollHeight
})

watch([() => props.chat.turns, () => props.chat.pending, () => props.chat.error], async ([, pending], [, wasPending]) => {
  const region = conversation.value
  if (!region) return
  // 在 Vue 替换等待提示前判断用户是否已向上翻阅，避免新回答把阅读位置拉回底部。
  const readingHistory = wasPending && !pending &&
    region.scrollHeight - region.clientHeight - region.scrollTop > 32
  await nextTick()
  if (!readingHistory) {
    region.scrollTop = region.scrollHeight
    // 证据列表超过一屏时对齐结果顶部，让用户先读到回答。
    const result = region.querySelector('.message-list > .result:last-child')
    if (wasPending && !pending && result && result.clientHeight > region.clientHeight) {
      result.scrollIntoView({ block: 'start' })
    }
  }
  if (!props.chat.busy && !readingHistory) input.value?.focus({ preventScroll: true })
})

function editAttachment(event: MouseEvent) {
  // 在弹窗内暂存选项，只有确认添加后才替换输入框中的附件。
  focusAfterDialog = menu.value?.contains(event.currentTarget as Node) ? add.value : event.currentTarget as HTMLElement
  menu.value?.hidePopover()
  repo.value = props.chat.attachment?.repository ?? repo.value
  number.value = props.chat.attachment?.number ?? null
  dialog.value?.showModal()
}

function attach() {
  if (!number.value) return
  props.chat.attachment = { repository: repo.value.trim(), number: number.value }
  focusAfterDialog = input.value
  dialog.value?.close()
}

function reuse(task: Task) {
  const pr = validatedNumber(task)
  if (!pr || props.chat.busy) return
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
            <small v-if="turn.task"><GitPullRequest :size="14" />{{ turn.task.repository }}<span v-if="validatedNumber(turn.task)">#{{ validatedNumber(turn.task) }}</span></small>
            <p>{{ turn.prompt }}</p>
          </article>
          <QueryResult v-if="turn.task" :task="turn.task" :key="turn.task.id" :replay="index < chat.replayCount" compact>
            <button v-if="validatedNumber(turn.task)" class="secondary trailing reuse-pr"
              :disabled="chat.busy" title="将此 PR 重新添加到输入框，发送后实时查询" @click="reuse(turn.task)">
              <Plus :size="14" />再查此 PR
            </button>
          </QueryResult>
          <article v-else class="message message--assistant"><AnswerText :text="turn.answer" /></article>
          <ExecutionDetails v-if="!turn.task && turn.execution" :execution="turn.execution" />
        </template>
        <template v-if="chat.pending">
          <article class="message message--user">
            <small v-if="chat.attachment">{{ chat.attachment.repository }}#{{ chat.attachment.number }}</small>
            <p>{{ chat.pending }}</p>
          </article>
          <p class="pending" role="status"><span />{{ chat.phase }}</p>
        </template>
      </div>
    </div>
    <div class="composer-area">
      <div v-if="chat.preflight || chat.error" role="alert" class="error-text composer-alert">
        <span>{{ chat.preflight || chat.error }}</span>
        <template v-if="chat.preflight || chat.retryable">
          <button v-if="chat.canUseDefault" class="secondary" :disabled="chat.busy" @click="chat.useDefault()">
            {{ chat.retryable ? '使用模型默认重试' : '切换到模型默认' }}
          </button>
          <button class="secondary" @click="emit('configure')">模型配置</button>
        </template>
      </div>
      <form class="composer" @submit.prevent="submit()">
        <div v-if="chat.attachment && !chat.pending" class="attachment">
          <button type="button" @click="editAttachment" title="更换 PR">
            <GitPullRequest :size="15" />{{ chat.attachment.repository }}#{{ chat.attachment.number }}
          </button>
          <button type="button" aria-label="移除 PR" @click="chat.attachment = null"><X :size="14" /></button>
        </div>
        <textarea ref="input" :value="chat.pending ? '' : chat.draft" :disabled="chat.busy"
          @input="chat.draft = ($event.target as HTMLTextAreaElement).value"
          aria-label="你的问题" rows="2" @keydown.enter="handleEnter"
          :placeholder="chat.attachment ? '询问 PR 概况、变更文件或主讨论区…' : '输入问题，或通过 + 添加 PR…'" />
        <div class="composer-actions">
          <button ref="add" type="button" class="plus-button" popovertarget="add-menu" title="添加" aria-label="添加" :disabled="chat.busy">
            <Plus :size="19" />
          </button>
          <div ref="menu" id="add-menu" popover="auto">
            <span>添加</span>
            <button type="button" autofocus @click="editAttachment">
              <GitPullRequest :size="17" />{{ chat.attachment ? '更换 PR' : '添加 PR' }}<ChevronRight class="trailing" :size="15" />
            </button>
          </div>
          <span class="keyboard-hint">Shift + Enter 换行</span>
          <ThinkingPicker v-if="model" :model="model" :value="chat.thinking ?? defaultThinking"
            :capabilities="capabilities" :generation="generation" :with-tools="!!chat.attachment"
            :disabled="chat.loading" @select="selectThinking" @configure="emit('configure')"
            @confirm="input?.focus({ preventScroll: true })" />
          <button v-else type="button" class="configure-model trailing" @click="emit('configure')">设置模型</button>
          <button v-if="chat.running" type="button" class="send-button" title="取消查询" aria-label="取消查询"
            :disabled="chat.cancelling" @click="chat.cancel()"><Square :size="14" fill="currentColor" /></button>
          <button v-else class="send-button" type="submit" aria-label="发送" :title="chat.preflight || (model ? '发送' : '请先设置模型')"
            :disabled="chat.busy || !!chat.preflight || !chat.draft.trim()">
            <span v-if="chat.pending" class="spinner" /><ArrowUp v-else :size="18" />
          </button>
        </div>
      </form>
    </div>
    <dialog ref="dialog" class="pr-dialog" aria-label="添加 PR" @close="focusAfterDialog?.focus()">
      <header><GitPullRequest :size="18" />添加 PR
        <button class="icon-button trailing" aria-label="关闭" @click="dialog?.close()"><X :size="17" /></button>
      </header>
      <p class="muted">选择 PR 编号，或在仓库栏粘贴 GitHub PR 链接。</p>
      <div class="attachment-fields">
        <RepositoryField :repository="repo" @change="repo = $event; number = null" @pick="number = $event" />
        <PullRequestPicker :repository="repo" :number="number" :disabled="false" @pick="number = $event" />
      </div>
      <footer><button class="secondary" @click="dialog?.close()">取消</button>
        <button class="primary" :disabled="!number" @click="attach">添加到聊天</button>
      </footer>
    </dialog>
  </div>
</template>
