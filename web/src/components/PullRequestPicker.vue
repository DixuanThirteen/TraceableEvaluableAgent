<script setup lang="ts">
import { computed, nextTick, ref, toRef, useId, useTemplateRef, watch } from 'vue'
import { Check, ChevronDown, GitMerge, GitPullRequest, GitPullRequestClosed, LoaderCircle, RefreshCw, Search } from '@lucide/vue'
import { validPrNumber, validRepository } from '../query'
import { usePullRequests, type PullRequest } from '../usePullRequests'

const props = defineProps<{ repository: string; number: number | null; disabled: boolean }>()
const id = useId()
const emit = defineEmits<{ pick: [number: number] }>()
const { items, loading, hasMore, error, load, lookup } = usePullRequests(toRef(props, 'repository'))
const available = computed(() => validRepository(props.repository.trim()))
const expanded = ref(false)
const search = ref('')
const active = ref(-1)
const trigger = useTemplateRef('trigger')
const searchInput = useTemplateRef('searchInput')
const list = useTemplateRef('list')
const states = {
  open: { label: '开放', icon: GitPullRequest },
  closed: { label: '已关闭', icon: GitPullRequestClosed },
  merged: { label: '已合并', icon: GitMerge },
}

const term = computed(() => search.value.trim().toLowerCase())
// 标题和编号片段只筛选已加载的项目，完整编号可在确认时单独查询。
const exact = computed(() => {
  if (!/^#?[1-9]\d{0,9}$/.test(term.value)) return null
  const value = Number(term.value.replace('#', ''))
  return validPrNumber(value) ? value : null
})
const matches = computed(() => {
  if (!term.value) return items.value
  const digits = term.value.replace(/^#/, '')
  return items.value.filter(item => (digits && String(item.number).includes(digits)) ||
    item.title.toLowerCase().includes(term.value))
})
const needsLookup = computed(() => exact.value !== null &&
  !items.value.some(item => item.number === exact.value))

watch(() => [props.repository, props.disabled], () => { expanded.value = false })
watch(search, () => {
  error.value = ''
  active.value = -1
  if (list.value) list.value.scrollTop = 0
})

function open() {
  if (props.disabled || !available.value) return
  search.value = ''
  active.value = -1
  expanded.value = true
  void load()
  void nextTick(() => searchInput.value?.focus())
}

function close() {
  expanded.value = false
  trigger.value?.focus()
}

function escape(event: KeyboardEvent) {
  // 仅在候选列表展开时拦截 Esc，第二次 Esc 交给外层弹窗。
  if (!expanded.value) return
  event.preventDefault()
  event.stopPropagation()
  close()
}

function onBlur(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) {
    expanded.value = false
  }
}

function choose(item: PullRequest) {
  if (!expanded.value || props.disabled) return
  emit('pick', item.number)
  close()
}

async function chooseExact() {
  const number = exact.value
  if (!number || loading.value) return
  searchInput.value?.focus()
  const item = await lookup(number)
  // 查询期间用户仍能编辑搜索词，旧编号的响应不能替用户确认新选择。
  if (item && item.number === exact.value) choose(item)
}

function fetchPage(mode: 'refresh' | 'more') {
  // 加载时翻页按钮会消失，先把焦点移回搜索框，避免失焦关闭列表。
  searchInput.value?.focus()
  active.value = -1
  void load(mode)
}

function move(offset: number) {
  const count = matches.value.length
  if (!count) return
  active.value = active.value < 0 ? (offset > 0 ? 0 : count - 1) : (active.value + offset + count) % count
  list.value?.children[active.value]?.scrollIntoView({ block: 'nearest' })
}

function confirm(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (active.value < 0 && exact.value) return void chooseExact()
  const item = matches.value[Math.max(active.value, 0)]
  if (item) choose(item)
}
</script>

<template>
  <div class="pr-picker" @focusout="onBlur" @keydown.esc="escape">
    <span :id="id + '-label'">PR 编号</span>
    <button ref="trigger" type="button" class="field pr-trigger"
      :aria-labelledby="id + '-label ' + id + '-value'" :aria-expanded="expanded" aria-haspopup="listbox"
      :disabled="disabled || !available" :title="available ? '选择仓库中的 PR' : '请先填写 owner/repo'"
      @click="expanded ? close() : open()" @keydown.down.prevent="open">
      <span :id="id + '-value'">{{ number ? '#' + number : '选择 PR' }}</span>
      <ChevronDown :size="15" />
    </button>

    <section v-if="expanded" class="pr-menu" aria-label="仓库 PR 列表">
      <div class="pr-search">
        <Search :size="15" />
        <input ref="searchInput" v-model="search" autocomplete="off" spellcheck="false"
          placeholder="输入编号，或筛选已加载的标题" aria-label="搜索 PR 编号或标题"
          role="combobox" aria-expanded="true" :aria-controls="id + '-options'" aria-autocomplete="list"
          :aria-activedescendant="active >= 0 ? id + '-option-' + active : undefined"
          @keydown.enter.prevent="confirm" @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)" />
        <button type="button" class="icon-button" title="刷新 PR 列表" aria-label="刷新 PR 列表"
          :disabled="loading" @click="fetchPage('refresh')">
          <RefreshCw :size="15" :class="{ spin: loading }" />
        </button>
      </div>
      <button v-if="needsLookup" type="button" class="lookup" :disabled="loading" @click="chooseExact">
        <Search :size="14" />从仓库查找并选择 #{{ exact }}
      </button>
      <p v-if="error" role="alert" class="error-text">{{ error }}</p>
      <p v-if="loading && !items.length" role="status" class="notice">正在读取 PR…</p>
      <p v-else-if="!matches.length && !error && !needsLookup && !loading" class="notice">
        {{ items.length ? '已加载的 PR 中没有匹配项' : '此仓库还没有 PR' }}
      </p>
      <div :id="id + '-options'" ref="list" role="listbox" aria-label="选择 PR" :aria-busy="loading">
        <button v-for="(item, index) in matches" :id="id + '-option-' + index" :key="item.number"
          type="button" role="option" tabindex="-1" :aria-selected="item.number === number"
          :class="{ highlighted: index === active }" :title="item.title"
          @mousedown.prevent @click="choose(item)">
          <component :is="states[item.state].icon" :size="16" :class="item.state" />
          <strong>#{{ item.number }}</strong>
          <span class="pr-title">{{ item.title }}</span>
          <span :class="item.state">{{ states[item.state].label }}</span>
          <Check v-if="item.number === number" :size="15" />
        </button>
      </div>
      <footer>
        <span>已加载 {{ items.length }} 条</span>
        <LoaderCircle v-if="loading" class="spin" :size="15" />
        <button v-else-if="hasMore" type="button" @click="fetchPage('more')">加载更多</button>
        <button v-else-if="error && !items.length" type="button" @click="fetchPage('refresh')">重试</button>
        <span v-else>按创建时间倒序</span>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.pr-picker { display: grid; gap: 8px; min-width: 0; font-size: var(--font-small); color: var(--secondary-text); }
.pr-trigger { justify-content: space-between; font-size: var(--font-body); color: var(--strong); font-variant-numeric: tabular-nums; }
.pr-trigger:hover:not(:disabled), .pr-trigger[aria-expanded="true"] { border-color: var(--focus); }
.pr-trigger svg { color: var(--muted); }
.pr-menu {
  position: absolute;
  z-index: 2;
  top: calc(100% + 7px);
  left: calc(30% + 14px);
  width: min(480px, 66%);
  border: 1px solid var(--control-border);
  border-radius: 11px;
  background: var(--dialog);
  box-shadow: 0 15px 36px var(--shadow);
  overflow: hidden;
}
.pr-search, footer { display: flex; align-items: center; padding: 9px 12px; gap: 10px; color: var(--muted); }
.pr-search { border-bottom: 1px solid var(--border); }
.pr-search input { color: var(--text); }
.pr-search:focus-within, .highlighted { outline: 2px solid var(--focus); outline-offset: -2px; }
.pr-menu p { padding: 15px 12px; }
[role=listbox] { overflow: auto; max-height: clamp(120px, 39vh, 360px); overscroll-behavior: contain; }
[role=option], .lookup { border-radius: 0; width: 100%; justify-content: start; padding: 11px 13px; }
[role=option]:hover, .highlighted, .lookup:hover { background: var(--button-hover); }
[aria-selected=true] { background: var(--tint-strong); }
strong { color: var(--text); font-size: var(--font-small); font-weight: 600; }
.pr-title { flex: 1; min-width: 0; text-overflow: ellipsis; overflow: hidden; text-align: left; }
.open { color: var(--green); }
.merged { color: var(--purple); }
.closed { color: var(--danger); }
footer { border-top: 1px solid var(--border); font-size: var(--font-caption); justify-content: space-between; }
footer button, .lookup { color: var(--accent); }
footer button:hover { text-decoration: underline; }
@media (max-width: 1050px) {
  .pr-menu { top: calc(50% - 1px); left: auto; right: 0; width: min(480px, 100%); }
}
.attachment-fields .pr-menu { position: static; width: 100%; grid-column: 1 / -1; }
.attachment-fields .pr-picker:has(.pr-menu) { display: contents; }
.attachment-fields .pr-picker:has(.pr-menu) > span { grid-row: 1; grid-column: 2; }
.attachment-fields .pr-picker:has(.pr-menu) > .pr-trigger { grid-row: 1; grid-column: 2; align-self: end; }
.attachment-fields [role=listbox] { max-height: clamp(100px, 100dvh - 390px, 280px); }
@media (max-width: 480px) {
  .attachment-fields .pr-picker:has(.pr-menu) { display: grid; }
  .attachment-fields .pr-picker:has(.pr-menu) > :is(span, .pr-trigger) { grid-area: auto; }
  footer { flex-wrap: wrap; }
  .lookup { white-space: normal; }
  [role=option] { flex-wrap: wrap; }
  .pr-title { order: 1; flex-basis: 100%; white-space: normal; overflow-wrap: anywhere; }
}
</style>
