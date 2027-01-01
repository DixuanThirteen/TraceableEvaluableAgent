<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, useTemplateRef, watch } from 'vue'
import { ArrowLeft, ChevronRight, RefreshCw } from '@lucide/vue'
import { formatTime, taskState } from '../query'
import { emptyFilters, useQueryHistory } from '../useQueryHistory'
import QueryResult from './QueryResult.vue'

const emit = defineEmits<{ open: [id: string] }>()
const { filters, stats, records, selected, id, loading, error, load, back } = useQueryHistory(true)
const filtered = computed(() => Object.values(filters).some(Boolean))
const pages = computed(() => Math.max(1, Math.ceil(stats.value.total / 50)))
const list = useTemplateRef('list')
let top = 0
let timer: ReturnType<typeof setTimeout>
watch(filters, () => {
  clearTimeout(timer)
  back()
  loading.value = true
  timer = setTimeout(() => load('', 1), 180)
}, { flush: 'sync' })
onUnmounted(() => { clearTimeout(timer); back() })
const returnButton = useTemplateRef('returnButton')
let previous: HTMLButtonElement | null = null

function openRecord(event: MouseEvent, recordId: string) {
  top = list.value?.scrollTop ?? 0
  previous = event.currentTarget as HTMLButtonElement
  void load(recordId)
  void nextTick(() => returnButton.value?.focus())
}

function showList() {
  back()
  void nextTick(() => {
    if (list.value) list.value.scrollTop = top
    previous?.focus({ preventScroll: true })
  })
}
// 仅在打开查询记录页时读取列表，详情按需加载，运行中的记录可手动刷新。
onMounted(() => load())
</script>

<template>
  <div class="archive">
    <div class="archive-toolbar">
      <button v-if="id" ref="returnButton" @click="showList"><ArrowLeft :size="15" />返回列表</button>
      <strong v-else>本机查询记录</strong>
      <button v-if="filtered && !id" class="secondary" @click="Object.assign(filters, emptyFilters())">清空筛选</button>
      <button class="icon-button trailing" aria-label="刷新记录" title="刷新记录" :disabled="loading" @click="load(id)">
        <RefreshCw :size="15" :class="{ spin: loading }" />
      </button>
    </div>
    <div v-show="!id" class="filters">
      <input type="search" v-model="filters.keyword" placeholder="问题或任务 ID" aria-label="问题或任务 ID" />
      <input v-model="filters.repository" placeholder="owner/repo" aria-label="仓库全名" />
      <select v-model="filters.status" aria-label="终态或进度">
        <option value="">全部状态</option>
        <option v-for="(label, value) in { succeeded:'成功', failed:'失败', cancelled:'取消', timeout:'超时', interrupted:'中断', running:'运行中', paused:'已暂停' }" :key="value" :value="value">{{ label }}</option>
      </select>
      <label>从<input v-model="filters.from" aria-label="开始日期" type="date" /></label>
      <label>至<input v-model="filters.to" aria-label="结束日期" type="date" /></label>
      <label><input v-model="filters.receipt" type="checkbox" />待核对回执</label>
    </div>
    <div v-if="!id && !loading && !error" class="totals" aria-live="polite">
      <span>任务 <b>{{ stats.total }}</b></span><span>成功 <b>{{ stats.succeeded }}</b></span>
      <span>{{ stats.known < stats.total ? '已知派发' : '工具派发' }} <b>{{ stats.dispatches }}</b>
        <small v-if="stats.known < stats.total">（覆盖 {{ stats.known }}/{{ stats.total }}，其余未知）</small></span>
      <span class="trailing pages" v-if="pages > 1">
        <button :disabled="stats.page === 1" @click="load('', stats.page - 1)">上一页</button>
        {{ stats.page }} / {{ pages }}
        <button :disabled="stats.page === pages" @click="load('', stats.page + 1)">下一页</button>
      </span>
    </div>
    <p v-if="loading && !selected" class="notice" role="status">正在读取本机记录…请稍候，也可关闭窗口继续聊天。</p>
    <p v-else-if="error" class="error-text" role="alert">{{ error }} 请点击刷新重试。</p>
    <div v-else-if="selected" class="archive-body">
      <button v-if="selected.resume?.thread" class="primary" @click="emit('open', selected.resume.thread)">回到原会话继续或停止</button>
      <p v-else-if="selected.resume">请在命令行使用 resume {{ selected.id }} 继续。</p>
      <QueryResult :key="selected.id" :task="selected" :replay="selected.status !== 'running'"
        :newer="records.some(record => record.parent_id === selected?.id && record.status === 'succeeded')" />
    </div>
    <div ref="list" v-show="!id && !loading && !error" class="archive-body" aria-label="本机查询记录">
      <p v-if="!records.length && filtered" class="notice">没有匹配的任务，请调整或清空筛选。</p>
      <p v-else-if="!records.length" class="notice">还没有查询记录。请在聊天中绑定仓库或添加对象后提问。</p>
      <button v-for="record in records" :key="record.id" class="record" :title="record.id" @click="openRecord($event, record.id)">
        <span class="record-copy">
          <span class="history-question" :title="record.question">{{ record.question }}</span>
          <span class="history-meta">
            <span>{{ record.repository }}</span><span>派发 {{ record.dispatches ?? '未知' }}</span>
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
.filters input[type=checkbox] { width: auto; accent-color: var(--primary); }
.filters { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit, minmax(min(155px, 100%), 1fr)); }
.filters label, .totals { display: flex; align-items: center; gap: 8px; }
.filters input:not([type=checkbox]), .filters select { flex: 1; min-width: 0; background: var(--field); color: var(--text); border: 1px solid var(--border); border-radius: 7px; padding: 7px; }
.totals { padding: 10px; background: var(--hover); border-radius: 8px; margin-block: 10px; flex-wrap: wrap; font-variant-numeric: tabular-nums; }
.pages { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
@media (max-height: 430px) {
  .filters { grid-template-columns: repeat(auto-fit, minmax(min(130px, 100%), 1fr)); gap: 5px; }
  .archive-toolbar, .totals { margin: 4px 0; }
  .filters input:not([type=checkbox]), .filters select, .totals { padding: 3px; }
}
.totals b, .totals button:enabled { color: var(--accent); }
.archive { flex: 1; overflow: auto; display: flex; flex-direction: column; min-height: 0; min-width: 0; }
.archive-toolbar { flex-wrap: wrap; display: flex; align-items: center; gap: 8px; margin: 10px 0; color: var(--muted); font-size: var(--font-small); }
.archive-toolbar button:first-child { color: var(--accent); padding: 4px 0; }
.archive-body { flex: 1 0 min(120px, 36dvh); overflow: auto; scrollbar-gutter: stable; }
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
