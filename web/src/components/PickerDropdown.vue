<script setup lang="ts">
import { computed, nextTick, ref, useId, useTemplateRef, watch } from 'vue'
import {
  Check, ChevronDown, CircleDot, Folder, GitMerge, GitPullRequest, GitPullRequestClosed,
  LoaderCircle, RefreshCw, Search,
} from '@lucide/vue'
import { validPrNumber } from '../query'
import type { Kind } from '../threads'
import type { WorkItem } from '../useWorkItems'

interface Option { value: string; label: string; directory?: boolean; state?: WorkItem['state'] }
const props = defineProps<{
  kind: Kind; name: string; label: string; selected: string; display?: string
  disabled: boolean; reason?: string; items: Option[]; loading: boolean; error: string; hasMore: boolean
  lookup?: (number: number) => Promise<WorkItem | null>
}>()
const emit = defineEmits<{
  load: [mode: 'first' | 'refresh' | 'more']; close: []; pick: [value: string]; navigate: [directory: string]
}>()
const numbered = computed(() => props.kind === 'pr' || props.kind === 'issue')
const id = useId()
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

const term = computed(() => search.value.trim())
const matches = computed(() => {
  const text = term.value.toLowerCase()
  if (!text) return props.items
  const key = numbered.value ? text.replace(/^#/, '') : text
  return props.items.filter(item => (key && item.value.toLowerCase().includes(key)) ||
    item.label.toLowerCase().includes(text))
})
// 未加载的编号、版本和路径仍可手动选择，绑定时由桌面端核验。
const manual = computed(() => {
  let text = term.value
  if (!text) return ''
  if (numbered.value) {
    text = text.replace(/^#/, '')
    if (!/^[1-9]\d{0,9}$/.test(text) || !validPrNumber(Number(text))) return ''
  }
  if (props.kind === 'run' && !/^[1-9]\d*$/.test(text)) return ''
  if (props.kind === 'commit' && !/^[0-9a-f]{7,40}$/i.test(text)) return ''
  return props.items.some(item => item.value === text) ? '' : text
})
const placeholder = computed(() => {
  if (numbered.value) return '输入编号，或筛选已加载的标题'
  if (props.kind === 'commit') return '输入提交 SHA，或筛选提交说明'
  if (props.kind === 'run') return '输入运行 ID，或筛选运行名称'
  if (props.kind === 'file') return '筛选当前目录，或输入仓库内完整路径'
  return '输入或筛选' + (props.kind === 'branch' ? '分支' : '标签') + '名称'
})

watch(() => props.disabled, () => close(false))
watch(search, () => {
  active.value = -1
  if (list.value) list.value.scrollTop = 0
})

function resetSearch() {
  active.value = -1
  search.value = ''
  if (list.value) list.value.scrollTop = 0
  void nextTick(() => searchInput.value?.focus())
}
function open() {
  if (props.disabled || expanded.value) return
  expanded.value = true
  emit('load', 'first')
  resetSearch()
}
function close(restoreFocus = true) {
  if (!expanded.value) return
  expanded.value = false
  emit('close')
  if (restoreFocus) trigger.value?.focus()
}
function escape(event: KeyboardEvent) {
  if (!expanded.value) return
  event.preventDefault()
  event.stopPropagation()
  close()
}
function onBlur(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) close(false)
}
function choose(item: Option) {
  if (!expanded.value || props.disabled) return
  if (item.directory) {
    resetSearch()
    emit('navigate', item.value)
    return
  }
  emit('pick', item.value)
  close()
}
async function chooseManual() {
  const value = manual.value
  if (!value) return
  if (props.lookup) {
    if (props.loading) return
    searchInput.value?.focus()
    const item = await props.lookup(Number(value))
    if (!item || String(item.number) !== manual.value) return
  }
  choose({ value, label: '' })
}
function fetchPage(mode: 'refresh' | 'more') {
  searchInput.value?.focus()
  active.value = -1
  emit('load', mode)
}
function move(offset: number) {
  const count = matches.value.length
  if (!count) return
  active.value = active.value < 0 ? (offset > 0 ? 0 : count - 1) : (active.value + offset + count) % count
  list.value?.children[active.value]?.scrollIntoView({ block: 'nearest' })
}

function confirm(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  const selected = matches.value[active.value]
  if (selected) return choose(selected)
  const exact = numbered.value ? term.value.replace(/^#/, '') : term.value
  const match = matches.value.find(item => item.value === exact)
  if (match) return choose(match)
  if (manual.value && (numbered.value || props.kind === 'run' || !matches.value.length)) return void chooseManual()
  if (matches.value[0]) choose(matches.value[0])
}

function optionText(value: string) {
  if (numbered.value) return '#' + value
  if (props.kind === 'file') return value.split('/').at(-1)
  if (props.kind === 'commit') return value.slice(0, 8)
  return value
}
</script>

<template>
  <div class="pr-picker" @focusout="onBlur" @keydown.esc="escape">
    <div class="picker-field">
      <span :id="id + '-label'">{{ label }}</span>
      <button ref="trigger" type="button" class="field pr-trigger"
        :aria-labelledby="id + '-label ' + id + '-value'" :aria-expanded="expanded" aria-haspopup="listbox"
        :disabled="disabled" :title="reason || display || selected || '选择' + name"
        @click="expanded ? close() : open()" @keydown.down.prevent="open">
        <span :id="id + '-value'">{{ display || selected || (numbered || kind === 'run' ? '选择 ' : '选择') + name }}</span>
        <ChevronDown :size="15" />
      </button>
    </div>
    <section v-if="expanded" class="pr-menu" :aria-label="'仓库 ' + name + ' 列表'">
      <slot :reset-search="resetSearch" />
      <div class="pr-search">
        <Search :size="15" />
        <input ref="searchInput" v-model="search" autocomplete="off" spellcheck="false"
          :placeholder="placeholder" :aria-label="numbered ? '搜索 ' + name + ' 编号或标题' : '搜索' + label"
          role="combobox" aria-expanded="true" :aria-controls="id + '-options'" aria-autocomplete="list"
          :aria-activedescendant="active >= 0 ? id + '-option-' + active : undefined"
          @keydown.enter.prevent="confirm" @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)" />
        <button type="button" class="icon-button" :title="'刷新 ' + name + ' 列表'" :aria-label="'刷新 ' + name + ' 列表'"
          :disabled="loading" @click="fetchPage('refresh')">
          <RefreshCw :size="15" :class="{ spin: loading }" />
        </button>
      </div>
      <button v-if="manual" type="button" class="lookup" :disabled="!!lookup && loading" @click="chooseManual">
        <Search :size="14" />{{ kind === 'pr' ? '从仓库查找并选择' : '选择 ' + name }} {{ numbered ? '#' : '' }}{{ manual }}
      </button>
      <p v-if="error" role="alert" class="error-text">{{ error }}</p>
      <p v-if="loading && !items.length" role="status" class="notice">正在读取 {{ name }}…</p>
      <p v-else-if="!matches.length && !error && !manual && !loading" class="notice">
        {{ items.length ? '已加载的 ' + name + ' 中没有匹配项' : hasMore ? '本页没有可选项，可加载更多' : '没有可选的 ' + name }}
      </p>
      <div :id="id + '-options'" ref="list" role="listbox" :aria-label="'选择 ' + name" :aria-busy="loading">
        <button v-for="(item, index) in matches" :id="id + '-option-' + index" :key="item.value"
          type="button" role="option" tabindex="-1" :aria-selected="item.value === selected"
          :class="{ highlighted: index === active }" :title="item.label || item.value"
          @mousedown.prevent @click="choose(item)">
          <component v-if="item.state" :is="states[item.state].icon" :size="16" :class="item.state" />
          <CircleDot v-else-if="kind === 'issue'" :size="16" />
          <Folder v-else-if="item.directory" :size="16" />
          <strong>{{ optionText(item.value) }}</strong>
          <span v-if="item.label" class="pr-title">{{ item.label }}</span>
          <span v-if="item.state" :class="item.state">{{ states[item.state].label }}</span>
          <Check v-if="item.value === selected" :size="15" />
        </button>
      </div>
      <footer>
        <span>已加载 {{ items.length }} 条</span>
        <LoaderCircle v-if="loading" class="spin" :size="15" />
        <button v-else-if="hasMore" type="button" @click="fetchPage('more')">加载更多</button>
        <button v-else-if="error && !items.length" type="button" @click="fetchPage('refresh')">重试</button>
        <span v-else-if="numbered">按创建时间倒序</span>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.pr-picker { display: contents; }
.picker-field { display: grid; gap: 8px; min-width: 0; font-size: var(--font-small); color: var(--secondary-text); }
.pr-trigger { min-width: 0; width: 100%; justify-content: space-between; font-size: var(--font-body); color: var(--strong); font-variant-numeric: tabular-nums; }
.pr-trigger span { overflow: hidden; text-overflow: ellipsis; }
.pr-trigger:hover:not(:disabled), .pr-trigger[aria-expanded="true"] { border-color: var(--focus); }
.pr-trigger svg { color: var(--muted); }
.pr-menu {
  grid-column: 1 / -1;
  order: 1;
  min-width: 0;
  color: var(--secondary-text);
  font-size: var(--font-small);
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
[role=listbox] { max-height: clamp(100px, 100dvh - 390px, 280px); overflow: auto; overscroll-behavior: contain; }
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
.lookup, strong { overflow-wrap: anywhere; white-space: normal; text-align: left; }
@media (max-width: 480px) {
  .pr-menu { order: 0; }
  footer { flex-wrap: wrap; }
  [role=option] { flex-wrap: wrap; }
  .pr-title { order: 1; flex-basis: 100%; white-space: normal; overflow-wrap: anywhere; }
}
</style>
