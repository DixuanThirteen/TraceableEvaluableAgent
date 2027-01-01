<script setup lang="ts">
import { nextTick, ref, useTemplateRef } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { Files, GitPullRequest, History, LoaderCircle, MessageSquare, Wrench, X } from '@lucide/vue'
import QueryHistory from './QueryHistory.vue'

interface Entry {
  name: string; label: string; description: string; example: string
  parameters: Record<string, unknown>; readOnly: boolean; permission?: string; retry?: string
}
interface Module { id: string; module: string; tools: Entry[]; issues: string[] }
const full = defineModel<boolean>('full', { required: true })
defineProps<{ busy: boolean }>()
const emit = defineEmits<{ open: [id: string] }>()
const icons: Record<string, typeof Wrench> = {
  get_pr_overview: GitPullRequest, list_pr_files: Files, list_pr_comments: MessageSquare,
}
const modules = ref<Module[]>([])
const selected = ref('')
const dialog = useTemplateRef('catalog')
const trigger = useTemplateRef('trigger')
const history = ref(false)
const archiveButton = useTemplateRef('archiveButton')
let openedFromArchive = false
function openArchive() {
  openedFromArchive = true
  history.value = true
  dialog.value?.showModal()
  void nextTick(() => dialog.value?.querySelector<HTMLInputElement>('input[type=search]')?.focus())
}
function catalog() {
  history.value = false
  if (!modules.value.length) void open()
}
function changeMode(value: boolean) {
  if (full.value === value) return
  full.value = value
  void open(value)
}
const loading = ref(false)
const error = ref(false)

async function open(mode = full.value) {
  if (!dialog.value?.open) dialog.value?.showModal()
  if (loading.value) return
  loading.value = true
  error.value = false
  try {
    modules.value = await invoke<Module[]>('tool_catalog', { full: mode })
    if (!modules.value.some(m => m.id === selected.value)) selected.value = modules.value[0]?.id ?? ''
  } catch {
    error.value = true
  } finally {
    loading.value = false
  }
}

function close() {
  history.value = false
  // 关闭时立即归还焦点，延迟的 close 事件可能打断用户在聊天区的新操作。
  dialog.value?.close()
  ;(openedFromArchive ? archiveButton : trigger).value?.focus()
  openedFromArchive = false
}
</script>

<template>
  <button ref="archiveButton" class="icon-button" title="本机查询记录" aria-label="本机查询记录" aria-haspopup="dialog" @click="openArchive"><History :size="17" /></button>
  <button ref="trigger" class="secondary trailing catalog-button" title="内置工具与查询记录" aria-label="内置工具与查询记录" aria-haspopup="dialog" @click="open()">
    <Wrench :size="15" /><span>内置工具</span>
  </button>
  <dialog ref="catalog" aria-label="内置工具" @cancel.prevent="close">
    <header>
      <div class="switcher" role="group" aria-label="内置工具和记录">
        <button :aria-pressed="!history" @click="catalog"><Wrench :size="15" />工具清单</button>
        <button :aria-pressed="history" @click="history = true"><History :size="15" />查询记录</button>
      </div>
      <button class="icon-button trailing" aria-label="关闭" @click="close"><X :size="18" /></button>
    </header>
    <QueryHistory v-if="history" @open="id => { close(); emit('open', id) }" />
    <template v-else>
      <div class="controls">
        <div class="switcher" role="group" aria-label="运行模式">
          <button :disabled="busy || loading" :aria-pressed="!full" @click="changeMode(false)">只读模式</button>
          <button :disabled="busy || loading" :aria-pressed="full" @click="changeMode(true)">完整模式</button>
        </div>
        <button class="secondary trailing" :disabled="loading" @click="open()">重新连接</button>
      </div>
      <p>{{ full ? '每项写入都需要你单独批准。' : '仅允许读取，写入工具不会启用。' }}仓库查询最多调用 2 次，文档、通知、依赖、发布和 CI 排查各最多 8 次，包含重跑后的状态查询。</p>
      <p v-if="loading" class="pending" role="status"><LoaderCircle class="spin" :size="16" />正在核对本机 MCP 服务…</p>
      <p v-else-if="error" class="error-text" role="alert">无法读取本机清单。请重新连接或检查 Agent 安装文件。</p>
      <div v-else class="catalog-list" tabindex="0" role="region" aria-label="本机工具清单">
        <nav aria-label="工具模块">
          <button v-for="m in modules" :key="m.id" :aria-pressed="selected === m.id" @click="selected = m.id">
            {{ m.module }} · {{ m.tools.length }}<span v-if="m.issues.length">需检查</span>
          </button>
        </nav>
        <template v-for="m in modules" :key="m.id">
          <div v-if="selected === m.id">
            <p v-for="issue in m.issues" :key="issue" class="warning" role="status">{{ issue }}</p>
            <section v-for="entry in m.tools" :key="entry.name">
              <header>
                <component :is="icons[entry.name] ?? Wrench" :size="16" />
                <strong>{{ entry.label }}</strong>
                <span :class="entry.readOnly ? 'read' : 'warning'">{{ entry.readOnly ? '只读' : '写入 · 逐项审批' }}</span>
                <code class="trailing">{{ entry.name }}</code>
              </header>
              <p>{{ entry.description }}</p>
              <p v-if="entry.permission">{{ entry.permission }} · {{ entry.retry }}</p>
              <q>{{ entry.example }}</q>
              <div class="params">参数示例 <code>{{ JSON.stringify(entry.parameters) }}</code></div>
            </section>
          </div>
        </template>
      </div>
    </template>
  </dialog>
</template>

<style scoped>
dialog { width: min(790px, 94vw); height: min(590px, 85dvh); border: 1px solid var(--border); padding: 20px 24px; border-radius: 16px; color: var(--text); background: var(--dialog); }
dialog::backdrop { background: var(--scrim); }
dialog[open] { overflow: auto; display: flex; flex-direction: column; }
.catalog-list { overflow-y: auto; overflow-wrap: anywhere; padding-right: 4px; }
.catalog-list:focus-visible { outline-offset: -2px; }
.switcher { display: flex; gap: 4px; background: var(--field); border-radius: 9px; padding: 3px; }
.switcher button { color: var(--muted); padding: 6px 10px; font-size: var(--font-small); }
.switcher button[aria-pressed="true"] {
  color: var(--text); background: var(--tint-strong); box-shadow: inset 0 -2px var(--focus);
}
header, .controls { display: flex; align-items: center; gap: 8px; }
header svg, q { color: var(--accent); }
p, .params, q { font-size: var(--font-small); line-height: 1.7; }
p { margin: 6px 0; color: var(--secondary-text); }
section { padding: var(--space) 0; border-top: 1px solid var(--border); }
code { color: var(--accent); background: var(--tint); border-radius: 4px; padding: 1px 6px; font-size: var(--font-caption); }
nav, .controls { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
nav { margin: 8px 0 12px; }
nav button { padding: 6px 10px; border-radius: 8px; background: var(--field); }
nav button[aria-pressed="true"] { background: var(--tint); color: var(--accent); }
.read, .warning, nav span { font-size: var(--font-caption); color: var(--warning); }
.read { color: var(--green); }
nav span { margin-left: 6px; }
.params { color: var(--muted); margin-top: 6px; overflow-wrap: anywhere; }
.params code { background: var(--field); color: var(--secondary-text); }
@media (max-width: 730px) {
  .catalog-button span { display: none; }
  header, .controls { flex-wrap: wrap; }
  dialog { padding: 14px; }
}
@media (max-height: 420px), (max-width: 480px) {
  dialog { height: 96dvh; padding: 8px; width: 97vw; }
  .switcher { flex-wrap: wrap; }
}
@media (max-width: 480px) {
  .switcher button { padding: 6px; }
  .switcher svg { display: none; }
  section code { margin-left: 0; }
}
</style>
