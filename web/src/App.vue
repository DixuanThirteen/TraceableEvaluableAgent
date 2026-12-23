<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { invoke, isTauri } from '@tauri-apps/api/core'
import { GitPullRequest, History, MessageSquare, PanelLeft, Plus, RefreshCw, Settings, X } from '@lucide/vue'
import { effectiveTheme } from './appearance'
import ChatView from './components/ChatView.vue'
import ModelSettingsDialog from './components/ModelSettingsDialog.vue'
import PrToolCatalog from './components/PrToolCatalog.vue'
import { formatTime } from './query'
import { useChats } from './useChats'
import { useModelSettings } from './useModelSettings'

const models = useModelSettings()
const chats = useChats(models)
const showSettings = ref(false)
const media = window.matchMedia('(max-width: 730px)')
const narrow = ref(media.matches)
const collapsed = ref(narrow.value)
const drawer = computed(() => narrow.value && !collapsed.value)
const toggle = useTemplateRef('toggle')
const closeDrawer = useTemplateRef('closeDrawer')
const settingsButton = useTemplateRef('settingsButton')
const nativeToggle = ref(false)

async function syncCaption() {
  if (!isTauri()) return
  const sidebar = getComputedStyle(document.documentElement).getPropertyValue('--sidebar').trim()
  nativeToggle.value = await invoke<boolean>('sidebar_button', {
    dark: effectiveTheme.value === 'dark', background: Number.parseInt(sidebar.slice(1), 16),
  })
    .catch(() => false)
}

function toggleFromCaption() {
  if (!document.querySelector('dialog[open]')) toggleSidebar()
}

function resize() {
  narrow.value = media.matches
  collapsed.value = narrow.value
}

function toggleSidebar() {
  collapsed.value = !collapsed.value
  void nextTick(() => (drawer.value ? closeDrawer : toggle).value?.focus())
}

function closeSettings() {
  showSettings.value = false
  // 保存首个模型后，原来的引导按钮可能已经被卸载。
  if (document.activeElement === document.body) {
    const target = settingsButton.value?.getClientRects().length ? settingsButton.value : toggle.value
    target?.focus()
  }
}

// 刷新设置时仅在实际配置变化后清除会话覆盖，避免旧档位与新参数冲突。
watch([
  () => models.selected?.id, () => models.activeModel?.baseUrl,
  () => models.activeModel?.model, () => models.defaultThinking,
  () => JSON.stringify([models.capabilities, models.generation]),
], chats.resetThinking)

onMounted(() => {
  window.addEventListener('toggle-sidebar', toggleFromCaption)
  window.addEventListener('sidebar-placement', syncCaption)
  void syncCaption()
  media.addEventListener('change', resize)
  // 启动时只取侧栏摘要，用户选中会话后再读取每轮回答和 PR 证据。
  void chats.refresh()
  void models.load()
})
watch(effectiveTheme, syncCaption)
onBeforeUnmount(() => {
  window.removeEventListener('toggle-sidebar', toggleFromCaption)
  window.removeEventListener('sidebar-placement', syncCaption)
  media.removeEventListener('change', resize)
})

function openChat(id = '') {
  if (drawer.value) toggleSidebar()
  void chats.open(id)
}
</script>

<template>
  <div class="desktop" :class="{ collapsed }">
    <div v-if="drawer" class="shade" aria-hidden="true" @click="toggleSidebar" />
    <aside id="sidebar" class="sidebar" aria-label="会话侧栏" @keydown.esc="drawer && toggleSidebar()">
      <div class="brand">
        <span class="brand-icon"><GitPullRequest :size="20" /></span>
        <strong>Trace Agent</strong>
        <button v-if="drawer" ref="closeDrawer" class="icon-button trailing" aria-label="收起侧栏" @click="toggleSidebar">
          <X :size="17" />
        </button>
      </div>
      <nav aria-label="工作区">
        <button :class="{ active: !chats.id }" title="新聊天" aria-label="新聊天" :disabled="!!chats.pending" @click="openChat()">
          <Plus /> <span>新聊天</span>
        </button>
      </nav>
      <section class="recent">
        <header>
          <History :size="15" />历史会话
          <button class="icon-button trailing" aria-label="刷新会话" title="刷新会话" @click="chats.refresh()">
            <RefreshCw :size="14" />
          </button>
        </header>
        <p v-if="chats.listError" class="error-text">{{ chats.listError }}</p>
        <p v-else-if="!chats.threads.length" class="muted">还没有历史会话</p>
        <div class="history-list">
          <button v-for="row in chats.threads" :key="row.id" :disabled="!!chats.pending"
            :class="{ chosen: chats.id === row.id }" :aria-current="chats.id === row.id" :title="row.title" @click="openChat(row.id)">
            <span class="history-question"><MessageSquare :size="13" />{{ row.title }}</span>
            <span class="history-meta"><span>{{ row.turns }} 轮对话</span><time>{{ formatTime(row.updated_at) }}</time></span>
          </button>
        </div>
      </section>
      <button ref="settingsButton" class="settings-button" :title="'设置 · ' + models.label" aria-label="设置" @click="showSettings = true">
        <Settings :size="16" /><span>设置</span>
        <span class="trailing" :class="{ missing: !models.ready }">{{ models.label }}</span>
      </button>
    </aside>

    <main class="workspace" :inert="drawer">
      <header class="workspace-header">
        <button ref="toggle" class="icon-button" :class="{ 'keyboard-toggle': nativeToggle }" :title="collapsed ? '展开侧栏' : '收起侧栏'"
          aria-label="切换侧栏" aria-controls="sidebar" :aria-expanded="!collapsed" @click="toggleSidebar"><PanelLeft :size="17" /></button>
        <div v-if="!nativeToggle" class="divider"></div>
        <h1>{{ chats.turns[0]?.prompt || '模型问答' }}</h1>
        <PrToolCatalog />
      </header>
      <ChatView :chat="chats" :model="models.activeModel?.model" :default-thinking="models.defaultThinking"
        :capabilities="models.capabilities" :generation="models.generation" @configure="showSettings = true">
        <template v-if="!models.ready && !models.busy" #empty>
          <section class="welcome">
            <p>{{ models.data ? '设置模型，开始对话' : '暂时无法读取模型设置' }}</p>
            <div>配置后即可聊天和查询 PR。现在仍可浏览历史会话、工具清单和查询记录。</div>
            <button class="primary" @click="showSettings = true"><Settings :size="15" />设置模型</button>
          </section>
        </template>
      </ChatView>
    </main>
    <ModelSettingsDialog v-if="showSettings" :settings="models" @close="closeSettings" />
  </div>
</template>

<style scoped>
.keyboard-toggle:not(:focus-visible) { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.settings-button .trailing { overflow: hidden; text-overflow: ellipsis; color: var(--muted); font-size: var(--font-caption); }
.settings-button .missing { color: var(--warning); }
.welcome { display: grid; justify-items: center; text-align: center; gap: 12px; max-width: 350px; color: var(--muted); }
.welcome button { margin-top: 8px; }
.sidebar { min-width: 0; overflow: auto; }
.history-list button:focus-visible { outline-offset: -2px; }
.history-list [aria-current=true] { box-shadow: inset 3px 0 var(--accent); font-weight: 600; }
.shade { position: fixed; inset: 0; z-index: 2; background: var(--scrim); }
@media (max-width: 730px) {
  .desktop:not(.collapsed) .sidebar {
    position: fixed; inset: 0 auto 0 0; width: min(90vw, 21rem); z-index: 3; box-shadow: 12px 0 40px var(--shadow);
  }
  .desktop:not(.collapsed) .workspace { grid-column: 1 / -1; padding-left: 62px; }
  .brand { height: 56px; }
}
@media (max-width: 480px) {
  .desktop, .desktop.collapsed { grid-template-columns: minmax(0, 1fr); }
  .collapsed .sidebar { display: none; }
  .desktop:not(.collapsed) .workspace { padding-left: 0; }
}
</style>
