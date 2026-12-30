<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { invoke, isTauri } from '@tauri-apps/api/core'
import { GitPullRequest, PanelLeft, Plus, Settings, X } from '@lucide/vue'
import { effectiveTheme } from './appearance'
import ChatView from './components/ChatView.vue'
import ModelSettingsDialog from './components/ModelSettingsDialog.vue'
import NotificationCenter from './components/NotificationCenter.vue'
import ToolCatalog from './components/ToolCatalog.vue'
import WriteApproval from './components/WriteApproval.vue'
import ThreadList from './components/ThreadList.vue'
import { useChats } from './useChats'
import { useModelSettings } from './useModelSettings'

const models = useModelSettings()
const chats = useChats(models)
// 执行中的会话保持挂载。浏览其他会话只读历史，不替换活动任务、草稿或控制通道。
const historyView = useChats()
const viewing = ref('')
const activeChat = useTemplateRef('activeChat')
const visibleTitle = computed(() => viewing.value
  ? chats.threads.find(row => row.id === viewing.value)?.title || '浏览历史'
  : chats.selectedThread?.title || chats.turns[0]?.prompt || '模型问答')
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
  window.addEventListener('keydown', taskShortcut)
  window.addEventListener('toggle-sidebar', toggleFromCaption)
  window.addEventListener('sidebar-placement', syncCaption)
  void syncCaption()
  media.addEventListener('change', resize)
  // 启动时只取侧栏摘要，用户选中会话后再读取每轮回答和 仓库证据。
  void chats.refresh()
  void models.load()
})
watch(effectiveTheme, syncCaption)
onBeforeUnmount(() => {
  window.removeEventListener('keydown', taskShortcut)
  window.removeEventListener('toggle-sidebar', toggleFromCaption)
  window.removeEventListener('sidebar-placement', syncCaption)
  media.removeEventListener('change', resize)
})

function openChat(id = '') {
  if (drawer.value) toggleSidebar()
  if (chats.pending || (viewing.value && id === chats.id)) {
    if (id === chats.id) return returnToTask()
    if (!id || id.startsWith('draft:')) return
    viewing.value = id
    historyView.turns = []
    void historyView.open(id)
    return
  }
  viewing.value = ''
  void chats.open(id)
}

function dataChanged(removed: string[]) {
  chats.forget(removed)
  historyView.forget(removed)
  if (removed.includes(viewing.value)) viewing.value = ''
  void chats.refresh()
}

function returnToTask() {
  viewing.value = ''
  void nextTick(() => activeChat.value?.locate())
}

function taskShortcut(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing || event.repeat ||
      document.querySelector('dialog[open], :popover-open')) return
  if (event.ctrlKey && event.shiftKey && event.code === 'KeyX' && chats.running) {
    event.preventDefault()
    void chats.cancel()
  } else if (event.altKey && event.key === 'End' && (chats.pending || viewing.value)) {
    event.preventDefault()
    if (drawer.value) toggleSidebar()
    returnToTask()
  } else if (event.altKey && ['ArrowUp', 'ArrowDown'].includes(event.key)) {
    const rows = Array.from(document.querySelectorAll<HTMLButtonElement>('#sidebar .thread:enabled'))
    const current = rows.findIndex(row => row.getAttribute('aria-current') === 'true')
    const next = current < 0 ? 0 : current + (event.key === 'ArrowUp' ? -1 : 1)
    if (!rows[next]) return
    event.preventDefault()
    rows[next].click()
  }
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
        <button :class="{ active: !viewing && !chats.id }" title="新聊天" aria-label="新聊天" :disabled="chats.busy" @click="openChat()">
          <Plus /> <span>新聊天</span>
        </button>
      </nav>
      <ThreadList :chat="chats" :viewing="viewing" @open="openChat" />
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
        <h1>{{ visibleTitle }}</h1>
        <NotificationCenter :busy="chats.busy" />
        <ToolCatalog v-model:full="chats.full" :busy="chats.busy" @open="openChat" />
      </header>
      <ChatView v-if="viewing" :chat="historyView" read-only :default-thinking="models.defaultThinking"
        :capabilities="models.capabilities" :generation="models.generation">
        <template #empty>{{ historyView.error || '该会话还没有消息。' }}</template>
        <template #return>
          <div class="return-task">
            <button class="secondary" aria-keyshortcuts="Alt+End" @click="returnToTask">
              {{ chats.pending ? chats.phase : '本轮已结束' }} · 返回当前任务 (Alt + End)
            </button>
            <button v-if="chats.running" class="secondary" :disabled="chats.cancelling" @click="chats.cancel()">停止</button>
          </div>
        </template>
      </ChatView>
      <ChatView v-show="!viewing" ref="activeChat" :inert="!!viewing" :chat="chats" :model="models.activeModel?.model" :default-thinking="models.defaultThinking"
        :capabilities="models.capabilities" :generation="models.generation" @configure="showSettings = true">
        <template v-if="!models.ready && !models.busy" #empty>
          <section class="welcome">
            <p>{{ models.data ? '设置模型，开始对话' : '暂时无法读取模型设置' }}</p>
            <div>配置后即可聊天和查询仓库。现在仍可浏览历史会话、工具清单和查询记录。</div>
            <button class="primary" @click="showSettings = true"><Settings :size="15" />设置模型</button>
          </section>
        </template>
      </ChatView>
    </main>
    <WriteApproval v-if="chats.running && chats.progress?.budget?.write"
      :key="chats.progress.budget.ticket ?? ''" :chat="chats" :preview="chats.progress.budget.write" />
    <ModelSettingsDialog v-if="showSettings" :settings="models" :active-task="chats.busy || historyView.busy"
      @data-changed="dataChanged" @close="closeSettings" />
  </div>
</template>

<style scoped>
.return-task { display: flex; justify-content: center; gap: 8px; flex-wrap: wrap; }
.return-task button { white-space: normal; height: auto; padding-block: 6px; }
.keyboard-toggle:not(:focus-visible) { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.settings-button .trailing { overflow: hidden; text-overflow: ellipsis; color: var(--muted); font-size: var(--font-caption); }
.settings-button .missing { color: var(--warning); }
.welcome { display: grid; justify-items: center; text-align: center; gap: 12px; max-width: 350px; color: var(--muted); }
.welcome button { margin-top: 8px; }
.sidebar { min-width: 0; overflow: auto; }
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
