<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch, type ObjectDirective } from 'vue'
import { Archive, ArchiveRestore, Pencil, Pin, PinOff, RefreshCw, Search, SlidersHorizontal, Trash2, X } from '@lucide/vue'
import type { Chats } from '../useChats'
import { formatTime, statusLabel } from '../query'
import { matches, type Operation, type Thread } from '../threads'

const props = defineProps<{ chat: Chats; viewing?: string }>()
const emit = defineEmits<{ open: [id: string] }>()

// 只遮罩溢出的文字。实际可用宽度还会随置顶图标、草稿标记和字体大小变化。
function measureTitle(el: HTMLElement) {
  el.classList.toggle('faded', el.scrollWidth > el.clientWidth)
}
let observer: ResizeObserver | undefined
const vFade: ObjectDirective<HTMLElement, string> = {
  mounted(el) {
    observer ??= new ResizeObserver(entries => {
      for (const entry of entries) measureTitle(entry.target as HTMLElement)
    })
    observer.observe(el)
    measureTitle(el)
  },
  updated(el, { value, oldValue }) {
    if (value !== oldValue) measureTitle(el)
  },
  unmounted(el) { observer?.unobserve(el) },
}

const search = ref('')
const filters = ref(false)
const archived = ref(false)
const repository = ref('')
const module = ref('')
const status = ref('')
const menu = useTemplateRef('menu')
const expanded = ref(false)
const modal = useTemplateRef('modal')
const current = ref<Thread>()
const action = ref<'rename' | 'delete'>()
const title = ref('')
const error = ref('')
const repos = computed(() => [...new Set(props.chat.threads.flatMap(row => row.repositories))].sort())
const rows = computed(() => props.chat.threads.filter(row => row.archived === archived.value &&
  matches(row, props.chat.keyword, repository.value, module.value, status.value)))
const filtered = computed(() => !!(module.value || repository.value || status.value))
const unsent = computed(() => archived.value || filtered.value ? [] :
  props.chat.unsent.filter(entry => entry.text.toLowerCase().includes(search.value.trim().toLowerCase())))
watch(search, (value, _, cleanup) => {
  const timer = setTimeout(() => {
    props.chat.keyword = value.trim()
    void props.chat.refresh()
  }, 220)
  cleanup(() => clearTimeout(timer))
})

function details(row: Thread) {
  return [...row.repositories, `${row.turns} 轮`, formatTime(row.updated_at)].join(' · ')
}

function closeMenu() {
  menu.value?.hidePopover()
}

watch(expanded, (open, _, cleanup) => {
  if (!open) return
  const controller = new AbortController()
  for (const event of ['resize', 'blur', 'toggle-sidebar']) {
    window.addEventListener(event, closeMenu, { signal: controller.signal })
  }
  cleanup(() => controller.abort())
})
watch(rows, closeMenu)

async function manage(row: Thread, event: MouseEvent | KeyboardEvent) {
  if (props.chat.busy) return
  const trigger = event.currentTarget as HTMLButtonElement
  const rect = trigger.getBoundingClientRect()
  const pointer = event instanceof MouseEvent && event.button === 2
  const x = pointer ? event.clientX : rect.left + 16
  const y = pointer ? event.clientY : rect.bottom
  closeMenu()
  trigger.focus({ preventScroll: true })
  current.value = row
  error.value = ''
  await nextTick()
  const popup = menu.value
  if (!popup) return
  popup.showPopover()
  popup.style.left = Math.max(8, Math.min(x, innerWidth - popup.offsetWidth - 8)) + 'px'
  const bottomLimit = innerHeight - popup.offsetHeight - 8
  const top = y > bottomLimit ? y - popup.offsetHeight : y
  popup.style.top = Math.max(8, Math.min(top, bottomLimit)) + 'px'
  popup.querySelector('button')?.focus({ preventScroll: true })
}

function navigate(event: KeyboardEvent) {
  const items = Array.from((event.currentTarget as HTMLElement).querySelectorAll('button'))
  const index = items.indexOf(event.target as HTMLButtonElement)
  const positions: Record<string, number> = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: items.length - 1 }
  const next = positions[event.key]
  if (next === undefined) return
  event.preventDefault()
  items[(next + items.length) % items.length]?.focus()
}

async function confirmAction(operation: 'rename' | 'delete') {
  if (!current.value) return
  closeMenu()
  action.value = operation
  title.value = current.value.title
  await nextTick()
  modal.value?.showModal()
  modal.value?.querySelector('input')?.select()
}

async function change(operation: Operation, value: boolean | string) {
  if (!current.value || props.chat.busy) return
  closeMenu()
  error.value = ''
  try {
    if (await props.chat.change(current.value, operation, value)) modal.value?.close()
  } catch (e) {
    if (modal.value?.open) error.value = String(e)
    else props.chat.listError = String(e)
  }
}
</script>

<template>
  <section class="recent" aria-label="会话管理">
    <header>
      {{ archived ? '已归档' : '历史会话' }}
      <button class="icon-button trailing" :aria-pressed="archived" :title="archived ? '返回历史会话' : '查看归档'"
        :aria-label="archived ? '返回历史会话' : '查看归档'" @click="archived = !archived"><Archive :size="15" /></button>
      <button class="icon-button" aria-label="刷新会话" title="刷新会话" @click="chat.refresh()"><RefreshCw :size="14" /></button>
    </header>
    <div class="field search">
      <Search :size="14" />
      <input v-model="search" type="search" aria-label="搜索会话" placeholder="搜索会话" />
      <button class="icon-button" :class="{ active: filtered }" :aria-expanded="filters" title="筛选会话" aria-label="筛选会话"
        @click="filters = !filters"><SlidersHorizontal :size="15" /></button>
    </div>
    <div v-if="filters" class="filters">
      <select v-model="repository" aria-label="按仓库筛选"><option value="">全部仓库</option>
        <option v-for="name in repos" :key="name">{{ name }}</option></select>
      <select v-model="module" aria-label="按模块筛选"><option value="">全部模块</option>
        <option value="chat">普通问答</option><option value="repo">代码仓库</option><option value="ci">CI/CD</option><option value="deps">依赖与漏洞</option><option value="release">版本发布</option><option value="docs">文档与代码</option><option value="notify">通知</option></select>
      <select v-model="status" aria-label="按状态筛选"><option value="">全部状态</option>
        <option v-for="(label, key) in statusLabel" :key="key" :value="key">{{ label }}</option></select>
    </div>
    <button v-if="filtered" class="clear" @click="repository = module = status = ''">清除筛选 <X :size="13" /></button>
    <p v-if="chat.listError" class="error-text" role="alert">{{ chat.listError }}</p>
    <p v-else-if="!rows.length && !unsent.length" class="muted">{{ search || filtered ? '没有匹配的会话' : archived ? '暂无归档' : '还没有历史会话' }}</p>
    <div class="history-list" @scroll="closeMenu">
      <button v-for="entry in unsent" :key="entry.id" class="open-thread" :disabled="chat.busy" @click="emit('open', entry.id)">
        <span class="draft">草稿</span><span v-fade="entry.text" class="history-question">{{ entry.text }}</span>
      </button>
      <button v-for="row in rows" :key="row.id" class="thread open-thread" :disabled="chat.loading || chat.changing"
        :aria-current="(viewing || chat.id) === row.id" aria-haspopup="menu" :aria-expanded="expanded && current?.id === row.id"
        :title="row.title + '\n' + details(row)" @click="emit('open', row.id)"
        @contextmenu.prevent="manage(row, $event)" @keydown.shift.f10.prevent="manage(row, $event)">
        <Pin v-if="row.pinned" :size="13" aria-label="已置顶" class="muted" />
        <span v-if="chat.drafts.has(row.id)" class="draft">草稿</span>
        <span v-fade="row.title" class="history-question">{{ row.title }}</span>
      </button>
    </div>
    <div ref="menu" popover="auto" class="actions" role="menu" aria-label="管理会话"
      @toggle="expanded = !!menu?.matches(':popover-open')" @keydown="navigate"
      @keydown.esc.stop.prevent="closeMenu" @keydown.tab="closeMenu" @contextmenu.prevent>
      <template v-if="current">
        <button role="menuitem" tabindex="-1" @click="change('pinned', !current.pinned)">
          <PinOff v-if="current.pinned" /><Pin v-else />{{ current.pinned ? '取消置顶' : '置顶' }}
        </button>
        <button role="menuitem" tabindex="-1" @click="confirmAction('rename')"><Pencil />重命名</button>
        <button role="menuitem" tabindex="-1" @click="change('archived', !current.archived)">
          <ArchiveRestore v-if="current.archived" /><Archive v-else />{{ current.archived ? '取消归档' : '归档' }}
        </button>
        <hr />
        <button role="menuitem" tabindex="-1" class="danger" @click="confirmAction('delete')"><Trash2 />删除会话</button>
      </template>
    </div>
    <dialog ref="modal" class="pr-dialog management" aria-labelledby="thread-action" @keydown.esc.stop @cancel="chat.changing && $event.preventDefault()">
      <template v-if="current">
        <header><span id="thread-action">{{ action === 'delete' ? '确认删除会话？' : '重命名会话' }}</span>
          <button class="icon-button trailing" aria-label="关闭" :disabled="chat.changing" @click="modal?.close()"><X :size="16" /></button>
        </header>
        <template v-if="action === 'delete'">
          <p class="muted">{{ current.title }}</p>
          <p>会话消息、草稿和普通问答用量将永久删除。PR 任务的原问题、结论、执行记录与证据仍保留在查询记录中。关联实验和待办提醒不会删除或取消。</p>
          <footer><button class="secondary" :disabled="chat.changing" @click="modal?.close()">取消</button>
            <button class="secondary danger" :disabled="chat.busy" @click="change('delete', true)">确认删除</button></footer>
        </template>
        <template v-else-if="action === 'rename'">
          <input v-model="title" class="field" maxlength="80" aria-label="会话名称"
            @keydown.enter="!$event.isComposing && title.trim() && change('rename', title.trim())" />
          <footer><button class="secondary" :disabled="chat.changing" @click="modal?.close()">取消</button>
            <button class="primary" :disabled="chat.busy || !title.trim()" @click="change('rename', title.trim())">保存</button></footer>
        </template>
        <p v-if="error" class="error-text" role="alert">{{ error }}</p>
      </template>
    </dialog>
  </section>
</template>

<style scoped>
.search { margin: 0 3px 8px; padding: 0 4px 0 10px; height: 34px; flex-shrink: 0; background: transparent; }
.search input, .management, .actions button { font-size: var(--font-small); }
.filters { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; margin: 0 3px 8px; }
select { font: inherit; font-size: var(--font-caption); color: var(--text); background: var(--panel); border: 1px solid var(--control-border); border-radius: 6px; padding: 5px 2px; }
select:first-child { grid-column: 1 / -1; }
.active, .clear, [aria-pressed=true] { color: var(--accent); }
.clear { font-size: var(--font-caption); margin-bottom: 6px; }
.history-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 2px; overflow: auto; padding-bottom: 6px; }
.open-thread {
  min-width: 0; justify-content: start; padding: calc(8px * var(--density)) 15px;
  font-size: var(--font-small);
  /* 圆角随行高缩放，左右各保留一段直边。 */
  border-radius: calc(.5lh + 4px * var(--density));
  corner-shape: superellipse(1.5);
}
.history-question { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: clip; }
.history-question.faded { mask-image: linear-gradient(to right, #000 max(0px, 100% - 3em), transparent); }
.draft { color: var(--accent); font-size: var(--font-caption); }
.open-thread:hover, .thread[aria-expanded=true] { background: var(--hover); }
.thread[aria-current=true] { background: var(--selected); color: var(--strong); }
.management { width: min(360px, 92vw); }
.management input { margin-top: 14px; }
.actions {
  position: fixed; inset: auto; margin: 0; padding: 5px; width: min(12rem, 100vw - 16px);
  max-height: calc(100dvh - 16px); overflow: auto; border-radius: 16px;
  color: var(--text); background: color-mix(in srgb, var(--popover) 92%, transparent);
  backdrop-filter: blur(20px); border: 1px solid var(--border); box-shadow: 0 8px 28px var(--shadow);
}
.actions button { width: 100%; justify-content: start; padding: 8px 11px; gap: 10px; border-radius: 11px; }
.actions button:is(:hover, :focus-visible) { background: var(--hover); }
.actions hr { margin: 4px 8px; border: 0; border-top: 1px solid var(--border); }
.actions svg { width: 16px; height: 16px; }
.danger { color: var(--danger); }
</style>
