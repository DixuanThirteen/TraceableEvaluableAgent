<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { GitPullRequest, History, Info, MessageSquare, PanelLeft, Plus, RefreshCw } from '@lucide/vue'
import ChatView from './components/ChatView.vue'
import PrToolCatalog from './components/PrToolCatalog.vue'
import { formatTime } from './query'
import { useChats } from './useChats'

const chats = useChats()
const collapsed = ref(window.innerWidth <= 730)
const showInfo = ref(false)
const appInfo = ref('')

onMounted(() => {
  // 启动时只取侧栏摘要，用户选中会话后再读取每轮回答和 PR 证据。
  void chats.refresh()
  void invoke<{ name: string; version: string }>('get_app_info')
    .then(info => { appInfo.value = info.name + ' · v' + info.version })
    .catch(reason => { appInfo.value = String(reason) })
})

function openChat(id = '') {
  if (window.innerWidth <= 730) collapsed.value = true
  void chats.open(id)
}
</script>

<template>
  <div class="desktop" :class="{ collapsed }">
    <aside class="sidebar">
      <div class="brand">
        <span class="brand-icon"><GitPullRequest :size="20" /></span>
        <strong>Trace Agent</strong>
      </div>
      <nav aria-label="工作区">
        <button :class="{ active: !chats.id }" title="新聊天" :disabled="!!chats.pending" @click="openChat()">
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
            :class="{ chosen: chats.id === row.id }" :title="row.title" @click="openChat(row.id)">
            <span class="history-question"><MessageSquare :size="13" />{{ row.title }}</span>
            <span class="history-meta"><span>{{ row.turns }} 轮对话</span><time>{{ formatTime(row.updated_at) }}</time></span>
          </button>
        </div>
      </section>
      <div class="about">
        <button title="应用信息" :aria-expanded="showInfo" @click="showInfo = !showInfo">
          <Info :size="16" /> <span>应用信息</span>
        </button>
        <p v-if="showInfo">{{ appInfo }}</p>
      </div>
    </aside>

    <main class="workspace">
      <header class="workspace-header">
        <button class="icon-button" :title="collapsed ? '展开侧栏' : '收起侧栏'"
          aria-label="切换侧栏" @click="collapsed = !collapsed"><PanelLeft :size="17" /></button>
        <div class="divider"></div>
        <h1>{{ chats.turns[0]?.prompt || '模型问答' }}</h1>
        <PrToolCatalog />
      </header>
      <ChatView :chat="chats" />
    </main>
  </div>
</template>
