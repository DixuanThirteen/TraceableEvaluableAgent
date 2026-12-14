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
const history = ref(false)
const entries = ref<Entry[]>([])
const loading = ref(false)
const error = ref(false)

async function open() {
  dialog.value?.showModal()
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
</script>

<template>
  <button class="secondary trailing catalog-button" title="PR 工具与查询记录" aria-label="PR 工具与查询记录" @click="open">
    <Wrench :size="15" /><span>PR 工具</span>
  </button>
  <dialog ref="catalog" aria-label="PR 工具" @close="history = false">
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
      无法读取工具清单。请检查 Python 环境并重新构建 traceable-mcp-server。
      <button class="secondary" @click="open">重试</button>
    </div>
    <template v-else>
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
    </template>
  </dialog>
</template>

<style scoped>
dialog { width: min(790px, 94vw); height: min(590px, 85dvh); border: 1px solid #383e4b; padding: 20px 24px; border-radius: 16px; color: #e7eaf0; background: #1b1e26; }
dialog::backdrop { background: #070910a8; }
dialog[open] { display: flex; flex-direction: column; }
.switcher { display: flex; gap: 4px; background: #13161c; border-radius: 9px; padding: 3px; }
.switcher button { color: #adb5c4; padding: 6px 10px; font-size: 13px; }
.switcher button[aria-pressed="true"] { color: #ecf2ff; background: #2b3549; }
header, footer div { display: flex; align-items: center; gap: 8px; }
header svg, q { color: var(--accent); }
p, footer, q { font-size: 13px; line-height: 1.7; }
p { margin: 6px 0; color: #b6bdcc; }
dialog > p { margin: 10px 0 16px; }
section { padding: 14px 0; border-top: 1px solid var(--border); }
code { color: #abc5ff; background: #263248; border-radius: 4px; padding: 1px 6px; font-size: 12px; }
footer { color: var(--muted); margin-top: auto; padding-top: 10px; border-top: 1px solid var(--border); }
footer div { margin-top: 5px; }
footer code { min-width: 90px; text-align: center; }
@media (max-width: 730px) {
  .catalog-button span { display: none; }
  header { flex-wrap: wrap; }
}
</style>
