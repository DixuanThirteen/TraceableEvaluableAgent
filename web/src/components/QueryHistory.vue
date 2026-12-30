<script setup lang="ts">
import { nextTick, onMounted, useTemplateRef } from 'vue'
import { ArrowLeft, ChevronRight, RefreshCw } from '@lucide/vue'
import { formatTime, taskState } from '../query'
import { useQueryHistory } from '../useQueryHistory'
import QueryResult from './QueryResult.vue'

const emit = defineEmits<{ open: [id: string] }>()
const { records, selected, id, loading, error, load, back } = useQueryHistory()
const returnButton = useTemplateRef('returnButton')
let previous: HTMLButtonElement | null = null

function openRecord(event: MouseEvent, recordId: string) {
  previous = event.currentTarget as HTMLButtonElement
  void load(recordId)
  void nextTick(() => returnButton.value?.focus())
}

function showList() {
  back()
  void nextTick(() => previous?.focus())
}
// 仅在打开查询记录页时读取列表，详情按需加载，运行中的记录可手动刷新。
onMounted(() => load())
</script>

<template>
  <div class="archive">
    <div class="archive-toolbar">
      <button v-if="id" ref="returnButton" @click="showList"><ArrowLeft :size="15" />返回列表</button>
      <span v-else>最近 50 条本机记录，包含聊天、旧版和命令行查询</span>
      <button class="icon-button trailing" aria-label="刷新记录" title="刷新记录" :disabled="loading" @click="load(id)">
        <RefreshCw :size="15" :class="{ spin: loading }" />
      </button>
    </div>
    <p v-if="loading" class="notice" role="status">正在读取本机记录…请稍候，也可关闭窗口继续聊天。</p>
    <p v-else-if="error" class="error-text" role="alert">{{ error }} 请点击刷新重试。</p>
    <div v-else-if="selected" class="archive-body">
      <button v-if="selected.resume?.thread" class="primary" @click="emit('open', selected.resume.thread)">回到原会话继续或停止</button>
      <p v-else-if="selected.resume">请在命令行使用 resume {{ selected.id }} 继续。</p>
      <QueryResult :key="selected.id" :task="selected" :replay="selected.status !== 'running'"
        :newer="records.some(record => record.parent_id === selected?.id && record.status === 'succeeded')" />
    </div>
    <div v-show="!id && !loading && !error" class="archive-body" aria-label="本机查询记录">
      <p v-if="!records.length" class="notice">还没有查询记录。请在聊天中绑定仓库或添加对象后提问。</p>
      <button v-for="record in records" :key="record.id" class="record" @click="openRecord($event, record.id)">
        <span class="record-copy">
          <span class="history-question" :title="record.question">{{ record.question }}</span>
          <span class="history-meta">
            <span>{{ record.repository }}</span>
            <time :datetime="record.started_at">{{ formatTime(record.started_at, true) }}</time>
          </span>
        </span>
        <span class="record-state">
          <span :class="['status', record.status]">{{ taskState(record).label }}</span>
          <span v-if="taskState(record).partial" class="status partial">部分成功</span>
        </span>
        <ChevronRight :size="15" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.archive { display: flex; flex-direction: column; min-height: 0; min-width: 0; }
.archive-toolbar { display: flex; align-items: center; gap: 8px; margin: 10px 0; color: var(--muted); font-size: var(--font-small); }
.archive-toolbar button:first-child { color: var(--accent); padding: 4px 0; }
.archive-body { overflow: auto; scrollbar-gutter: stable; }
.record { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; width: 100%; gap: 12px; padding: var(--row-space) 12px; text-align: left; }
.record:focus-visible { outline-offset: -2px; }
.record:hover { background: var(--hover); }
.record-copy { min-width: 0; }
.record-state { display: grid; justify-items: end; gap: 3px; }
.record-state .partial { color: var(--warning); }
.record .history-question { display: block; overflow: hidden; text-overflow: ellipsis; }
.record .history-meta { display: flex; }
.record svg { color: var(--muted); }
.record .history-question { font-size: var(--font-body); }
.record .history-meta { justify-content: start; flex-wrap: wrap; gap: 2px 14px; margin: 4px 0 0; font-size: var(--font-caption); }
.record time { white-space: normal; }
.archive-body > .result { padding: 18px 4px; }
@media (max-width: 480px) {
  .record { gap: 5px; padding-inline: 4px; }
}
</style>
