<script setup lang="ts">
import { ref, useTemplateRef } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { Files, GitPullRequest, History, LoaderCircle, MessageSquare, Wrench, X } from '@lucide/vue'
import QueryHistory from './QueryHistory.vue'

// 本地仅补充展示名称、图标和提问示例，工具清单和说明由 MCP 服务提供。
const tools = {
  get_pr_overview: { label: 'PR 概况', icon: GitPullRequest, example: '来源分支和目标分支分别是什么？已经合并了吗？' },
  list_pr_files: { label: '变更文件', icon: Files, example: '改了哪些文件？有没有重命名？' },
  list_pr_comments: { label: '主讨论区', icon: MessageSquare, example: '谁参与了讨论？主要意见有哪些？' },
}
interface Entry { name: keyof typeof tools; description: string }
const dialog = useTemplateRef('catalog')
const trigger = useTemplateRef('trigger')
const history = ref(false)
const entries = ref<Entry[]>([])
const loading = ref(false)
const error = ref(false)

async function open() {
  if (!dialog.value?.open) dialog.value?.showModal()
  if (loading.value) return
  loading.value = true
  error.value = false
  try {
    entries.value = await invoke<Entry[]>('pr_tools')
  } catch {
    error.value = true
  } finally {
    loading.value = false
  }
}

function close() {
  history.value = false
  trigger.value?.focus()
}
</script>

<template>
  <button ref="trigger" class="secondary trailing catalog-button" title="PR 工具与查询记录" aria-label="PR 工具与查询记录" aria-haspopup="dialog" @click="open">
    <Wrench :size="15" /><span>PR 工具</span>
  </button>
  <dialog ref="catalog" aria-label="PR 工具" @close="close">
    <header>
      <div class="switcher" role="group" aria-label="PR 工具和记录">
        <button :aria-pressed="!history" @click="history = false"><Wrench :size="15" />工具清单</button>
        <button :aria-pressed="history" @click="history = true"><History :size="15" />查询记录</button>
      </div>
      <button class="icon-button trailing" aria-label="关闭" @click="dialog?.close()"><X :size="18" /></button>
    </header>
    <QueryHistory v-if="history" />
    <p v-else-if="loading" class="pending" role="status"><LoaderCircle class="spin" :size="16" />正在读取本机 MCP 服务…</p>
    <div v-else-if="error" class="error-text" role="alert">
      无法读取本机工具清单。请重试，若仍失败，请检查 Agent 和 MCP 服务文件是否完整。
      <button class="secondary" @click="open">重试</button>
    </div>
    <div v-else class="catalog-list" tabindex="0" role="region" aria-label="本机工具清单">
      <p>模型按问题选择只读工具，每次查询最多调用两次。选好 PR 后，直接输入问题即可。</p>
      <section v-for="entry in entries" :key="entry.name">
        <header>
          <component :is="tools[entry.name].icon" :size="16" />
          <strong>{{ tools[entry.name].label }}</strong>
          <code class="trailing">{{ entry.name }}</code>
        </header>
        <p>{{ entry.description }}</p>
        <q>{{ tools[entry.name].example }}</q>
      </section>
      <footer>
        <div><code>repository</code>当前绑定的公开仓库，如 octocat/Hello-World</div>
        <div><code>pr_number</code>所选 PR 的正整数编号，调用前由应用核对</div>
      </footer>
    </div>
  </dialog>
</template>

<style scoped>
dialog { width: min(790px, 94vw); height: min(590px, 85dvh); border: 1px solid var(--border); padding: 20px 24px; border-radius: 16px; color: var(--text); background: var(--dialog); }
dialog::backdrop { background: var(--scrim); }
dialog[open] { display: flex; flex-direction: column; }
.catalog-list { overflow-y: auto; overflow-wrap: anywhere; padding-right: 4px; }
.catalog-list:focus-visible { outline-offset: -2px; }
.switcher { display: flex; gap: 4px; background: var(--field); border-radius: 9px; padding: 3px; }
.switcher button { color: var(--muted); padding: 6px 10px; font-size: var(--font-small); }
.switcher button[aria-pressed="true"] {
  color: var(--text); background: var(--tint-strong); box-shadow: inset 0 -2px var(--focus);
}
header, footer div { display: flex; align-items: center; gap: 8px; }
header svg, q { color: var(--accent); }
p, footer, q { font-size: var(--font-small); line-height: 1.7; }
p { margin: 6px 0; color: var(--secondary-text); }
.catalog-list > p { margin: 10px 0 16px; }
section { padding: var(--space) 0; border-top: 1px solid var(--border); }
code { color: var(--accent); background: var(--tint); border-radius: 4px; padding: 1px 6px; font-size: var(--font-caption); }
footer { color: var(--muted); margin-top: auto; padding-top: 10px; border-top: 1px solid var(--border); }
footer div { margin-top: 5px; }
footer code { min-width: 90px; text-align: center; }
@media (max-width: 730px) {
  .catalog-button span { display: none; }
  header, footer div { flex-wrap: wrap; }
  dialog { padding: 14px; }
}
@media (max-width: 480px) {
  .switcher button { padding: 6px; }
  .switcher svg { display: none; }
  section code { margin-left: 0; }
}
</style>
