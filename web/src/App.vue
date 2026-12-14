<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useTemplateRef } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import {
  BookMarked, Check, ChevronRight, CircleAlert, Clock3, GitPullRequest,
  History, Info, LoaderCircle, MessageSquare, PanelLeft, Plus, RefreshCw, Search, Square,
} from '@lucide/vue'
import ChatView from './components/ChatView.vue'
import QueryResult from './components/QueryResult.vue'
import PullRequestPicker from './components/PullRequestPicker.vue'
import { eventLabel, formatTime, statusLabel } from './query'
import { useQueries } from './useQueries'

const {
  repository, question, records, selected, selectedId, refreshing, loadingId,
  running, cancelling, progress, error, historyError, canQuery,
  submit, cancel, reset, inspect, refresh, prNumber, changeRepository, pickPullRequest,
} = useQueries()

const chat = ref(false)
const collapsed = ref(window.innerWidth <= 730)
const showInfo = ref(false)
const appInfo = ref('')
const questionInput = useTemplateRef('questionInput')
const phase = computed(() => {
  if (cancelling.value) return '正在取消查询'
  const last = progress.value.at(-1)?.kind
  if (!last) return '正在启动查询'
  if (last === 'tool_request') return '正在从 GitHub 获取文件'
  if (progress.value.some(p => p.kind === 'tool_result')) return '正在生成摘要'
  if (last === 'model_request') return '正在等待模型选择工具'
  return eventLabel[last] ?? '正在处理'
})

onMounted(() => {
  void refresh()
  void invoke<{ name: string; version: string }>('get_app_info')
    .then(info => { appInfo.value = info.name + ' · v' + info.version })
    .catch(reason => { appInfo.value = String(reason) })
})

function selectPr(number: number) {
  pickPullRequest(number)
  void nextTick(() => questionInput.value?.focus())
}

function openHistory(id: string) {
  chat.value = false
  if (window.innerWidth <= 730) collapsed.value = true
  void inspect(id)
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
        <button :class="{ active: !chat }" title="PR 查询" @click="chat = false">
          <GitPullRequest /> <span>PR 查询</span>
          <LoaderCircle v-if="running" class="spin trailing" />
        </button>
        <button :class="{ active: chat }" title="模型问答" @click="chat = true">
          <MessageSquare /> <span>模型问答</span>
        </button>
      </nav>
      <section class="recent">
        <header>
          <History :size="15" /> 最近查询
          <button class="icon-button trailing" title="刷新历史" aria-label="刷新历史"
            :disabled="refreshing || running" @click="refresh()">
            <RefreshCw :size="14" :class="{ spin: refreshing }" />
          </button>
        </header>
        <p v-if="historyError" role="alert" class="error-text">{{ historyError }}</p>
        <p v-else-if="!records.length" class="muted">{{ refreshing ? '读取中…' : '还没有查询记录' }}</p>
        <div class="history-list">
          <button v-for="row in records" :key="row.id" :disabled="running"
            :class="{ chosen: !chat && row.id === selectedId }"
            :title="row.repository + ' · ' + row.question + ' · ' + statusLabel[row.status] + ' · ' + row.id"
            @click="openHistory(row.id)">
            <span class="history-question"><i :class="['dot', row.status]"></i>{{ row.question }}</span>
            <span class="history-meta">
              <span>{{ row.repository }}</span>
              <time>{{ formatTime(row.started_at) }}</time>
            </span>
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
        <h1>{{ chat ? '模型问答' : 'PR 变更文件' }}</h1>
        <button v-if="!chat" class="secondary trailing" :disabled="running" @click="reset">
          <Plus :size="16" />新查询
        </button>
      </header>
      <ChatView v-show="chat" />
      <div v-show="!chat" class="work-area">
        <form class="query-form" @submit.prevent="submit">
          <label>
            GitHub 公开仓库
            <span class="field">
              <BookMarked :size="16" />
              <input :value="repository" placeholder="owner/repo" autocomplete="off"
                @input="changeRepository(($event.target as HTMLInputElement).value)"
                :disabled="running || !!loadingId" spellcheck="false" required />
            </span>
          </label>
          <PullRequestPicker :repository="repository" :number="prNumber"
            :disabled="running || !!loadingId || chat" @pick="selectPr" />
          <label>
            查询问题
            <span class="field">
              <input ref="questionInput" v-model="question" placeholder="请输入问题"
                :disabled="running || !!loadingId" autocomplete="off" required />
            </span>
          </label>
          <button v-if="running" type="button" class="secondary" :disabled="cancelling" @click="cancel">
            <Square :size="14" />{{ cancelling ? '取消中' : '取消' }}
          </button>
          <button v-else class="primary" type="submit" :disabled="!canQuery">
            <Search :size="16" />查询
          </button>
        </form>
        <p v-if="error" role="alert" class="error-text"><CircleAlert :size="16" />{{ error }}</p>
        <section v-if="running" class="progress surface" role="status">
          <h2><LoaderCircle class="spin" :size="19" />{{ phase }}</h2>
          <div class="steps">
            <template v-for="(step, index) in progress" :key="index">
              <ChevronRight v-if="index" :size="13" />
              <span><Check :size="14" />{{ eventLabel[step.kind] ?? step.kind }}</span>
            </template>
          </div>
        </section>
        <div v-else-if="loadingId || (refreshing && !records.length && !selected)" class="placeholder">
          <LoaderCircle class="spin" />正在读取记录…
        </div>
        <QueryResult v-else-if="selected" :key="selected.id" :task="selected" />
        <div v-else-if="!error" class="placeholder">
          <span class="empty-icon"><GitPullRequest :size="30" /></span>
          <h2>{{ prNumber ? 'PR #' + prNumber : '查询一个 PR 的变更文件' }}</h2>
          <p v-if="prNumber">输入问题后，点击“查询”或按回车。无需再写 PR 编号。</p>
          <p v-else>填写仓库，选择 PR 编号，然后输入你的问题。</p>
          <span class="hint"><Clock3 :size="13" />查询记录保存在本机</span>
        </div>
      </div>
    </main>
  </div>
</template>
