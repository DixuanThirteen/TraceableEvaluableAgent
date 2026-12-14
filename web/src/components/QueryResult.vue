<script setup lang="ts">
import { computed, ref } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import {
  ArrowRight, ChevronRight, CircleAlert, Clock3, ExternalLink, File, Files,
  GitPullRequest, ListTree, Search, TriangleAlert,
} from '@lucide/vue'
import { duration, eventLabel, evidenceFor, fileLabel, formatTime, statusLabel, type Task } from '../query'

const props = defineProps<{ task: Task }>()
const evidence = computed(() => evidenceFor(props.task))
const trace = ref(!evidence.value)
const filter = ref('')
const openError = ref('')
const files = computed(() => {
  const needle = filter.value.trim().toLowerCase()
  return evidence.value?.files.filter(file =>
    file.filename.toLowerCase().includes(needle) || file.previous_filename?.toLowerCase().includes(needle),
  ) ?? []
})

async function openSource() {
  if (!evidence.value) return
  openError.value = ''
  try {
    await invoke('open_pr', { repository: evidence.value.repository, number: evidence.value.pr_number })
  } catch (reason) {
    openError.value = String(reason)
  }
}
</script>

<template>
  <article class="result">
    <div class="result-heading">
      <h2><GitPullRequest :size="19" />{{ task.question }}</h2>
      <span :class="['status', task.status]"><i :class="['dot', task.status]"></i>{{ statusLabel[task.status] }}</span>
    </div>
    <div class="metadata">
      <span>{{ task.repository }}</span><span>{{ formatTime(task.started_at, true) }}</span>
      <span><Clock3 :size="13" />{{ duration(task.elapsed_ms) }}</span>
    </div>

    <div class="summary" :class="task.status" aria-live="polite">
      <b v-if="task.status === 'succeeded'">模型摘要</b>
      <CircleAlert v-else :size="17" />
      <p>{{ task.detail || '此任务正在其他进程中运行，请稍后刷新历史。' }}</p>
    </div>
    <div v-if="evidence" class="source">
      <a :href="evidence.source_url" :title="evidence.source_url" @click.prevent="openSource"
        @auxclick.prevent @dragstart.prevent>
        github.com/{{ evidence.repository }}/pull/{{ evidence.pr_number }} <ExternalLink :size="14" />
      </a>
      <span v-if="openError" class="error-text" role="alert">{{ openError }}</span>
    </div>
    <p v-if="evidence?.incomplete" role="alert" class="warning">
      <TriangleAlert :size="16" />结果不完整，仅显示前 {{ evidence.files.length }} 个文件。请打开 GitHub 查看全部变更。
    </p>
    <p v-else-if="!evidence && task.events.some(event => event.kind === 'tool_result')" class="warning">
      文件数据或来源无法核对，请查看执行记录。
    </p>

    <div class="tabs">
      <button v-if="evidence" :aria-pressed="!trace" @click="trace = false">
        <Files :size="16" />变更文件 <small>{{ evidence.files.length }}</small>
      </button>
      <button :aria-pressed="trace" @click="trace = true">
        <ListTree :size="16" />执行记录 <small>{{ task.events.length }}</small>
      </button>
      <label v-if="!trace && evidence && evidence.files.length > 5" class="filter trailing">
        <Search :size="14" />
        <input v-model="filter" type="search" aria-label="筛选文件" placeholder="筛选文件" />
      </label>
    </div>
    <div v-if="!trace && evidence" class="surface file-table">
      <div class="file-row table-head"><span>文件路径</span><span>变更类型</span></div>
      <div v-for="file in files" :key="file.filename" class="file-row">
        <div class="path">
          <File :size="16" />
          <span v-if="file.previous_filename" class="old-path">{{ file.previous_filename }}</span>
          <ArrowRight v-if="file.previous_filename" :size="14" />
          <span>{{ file.filename }}</span>
        </div>
        <span :class="['file-status', file.status]" :title="file.status">{{ fileLabel[file.status] ?? file.status }}</span>
      </div>
      <p v-if="!files.length" class="notice">{{ filter ? '没有匹配的文件' : '此 PR 没有变更文件' }}</p>
    </div>
    <div v-else class="events">
      <p class="task-id">任务 ID <code>{{ task.id }}</code></p>
      <div class="surface">
        <details v-for="(event, index) in task.events" :key="index">
          <summary>
            <ChevronRight :size="14" /><code>{{ String(index + 1).padStart(2, '0') }}</code>
            {{ eventLabel[event.kind] ?? event.kind }}
            <span v-if="event.kind === 'tool_request'" class="event-tag">{{ event.payload.name }}</span>
            <span class="trailing">{{ duration(event.elapsed_ms) }}</span>
          </summary>
          <pre>{{ JSON.stringify(event.payload, null, 2) }}</pre>
        </details>
        <p v-if="!task.events.length" class="notice">未记录执行步骤</p>
      </div>
    </div>
  </article>
</template>
