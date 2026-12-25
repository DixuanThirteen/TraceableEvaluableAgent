<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import {
  ArrowRight, ChevronRight, CircleAlert, Clock3, ExternalLink, File, Files, FileText,
  GitPullRequest, ListTree, MessageSquare, Search, TriangleAlert,
} from '@lucide/vue'
import { discussionLabels, duration, eventLabel, evidenceFor, fileLabel, formatTime, isResult, taskState, type Task } from '../query'
import OverviewPanel from './OverviewPanel.vue'
import AnswerText from './AnswerText.vue'
import ExecutionDetails from './ExecutionDetails.vue'
import CopyText from './CopyText.vue'
import FileDiff from './FileDiff.vue'
import { targetLabel } from '../threads'
import { checksFor, factsFor, taskItems, type Section } from '../taskEvidence'

const props = defineProps<{ task: Task; compact?: boolean; replay?: boolean; newer?: boolean }>()
// 标签页只使用已核验的证据。没有可展示的结果时，默认打开执行记录供排查。
const evidence = computed(() => evidenceFor(props.task))
const tab = ref<Section>(
  evidence.value.overview ? 'overview' : evidence.value.files ? 'files' :
    evidence.value.comments ? 'comments' : 'trace',
)
const active = computed(() => tab.value === 'trace' ? null : evidence.value[tab.value])
const source = computed(() => active.value ?? evidence.value.overview ?? evidence.value.files ?? evidence.value.comments)
const filter = ref('')
const collapsed = ref(false)
const panel = useTemplateRef('panel')
const trace = useTemplateRef('trace')
const facts = computed(() => factsFor(props.task, evidence.value))
const items = computed(() => [...(evidence.value.repositoryItems ?? []), ...taskItems(props.task)])
const hasEvidence = computed(() => !!facts.value.length || items.value.some(item =>
  item.label !== '最后执行步骤' && isResult(props.task.events[item.step], props.task)))
const notes = computed(() => checksFor(props.task, evidence.value, hasEvidence.value, !!props.newer))
const state = computed(() => taskState(props.task, hasEvidence.value, evidence.value.invalid))
const copy = computed(() => [
  props.task.detail, ...facts.value.map(f => f.label + ' · ' + f.text),
  ...items.value.map(item => item.label + ' · ' + item.text),
  source.value?.source_url, ...notes.value,
].filter(Boolean).join('\n'))
watch(tab, () => { filter.value = '' })
const needle = computed(() => filter.value.trim().toLowerCase())
const discussionLabel = computed(() => {
  const result = evidence.value.comments
  return result?.groups
    ? [...new Set(result.groups.map(group => discussionLabels[group.scope]))].join('、')
    : discussionLabels[result?.scope ?? 'discussion']
})
const comments = computed(() => evidence.value.comments?.data.filter(c =>
  (c.author + ' ' + c.body).toLowerCase().includes(needle.value)) ?? [])
const events = computed(() => props.task.events.map((event, index) => ({ event, index })).filter(({ event }) =>
  !needle.value || [eventLabel[event.kind], event.kind, event.payload?.name, event.payload?.message]
    .join(' ').toLowerCase().includes(needle.value)))

async function locate(section: Section, step?: number) {
  tab.value = section
  filter.value = ''
  await nextTick()
  const target = step === undefined ? panel.value : trace.value?.querySelector<HTMLDetailsElement>(`[data-step="${step}"]`)
  if (target instanceof HTMLDetailsElement) target.open = true
  target?.scrollIntoView({ block: 'start' })
  target?.focus({ preventScroll: true })
}
const openError = ref('')
const files = computed(() => {
  return evidence.value.files?.data.filter(file =>
    file.filename.toLowerCase().includes(needle.value) || file.previous_filename?.toLowerCase().includes(needle.value),
  ) ?? []
})

function commentPreview(body: string) {
  // 仅在预览中省略隐藏标记和行首格式，展开后仍可核对保存的原文。
  const text = body.replace(/<!--[\s\S]*?(?:-->|$)/g, '')
    .replace(/^[ \t>#-]*(?:\[!\w+\])?[ \t]*/gm, '')
    .replace(/\s+/g, ' ').trim()
  return text.length > 130 ? text.slice(0, 130) + '…' : text || '查看已保存的评论正文'
}

async function openSource(commentId?: number, scope?: string) {
  if (!source.value) return
  openError.value = ''
  try {
    // 只向桌面端传递已核验的标识，由 Rust 重新构造 GitHub 链接。
    await invoke('open_pr', {
      repository: source.value.repository, number: source.value.pr_number,
      ...(commentId === undefined ? {} : { commentId, scope }),
    })
  } catch (reason) {
    openError.value = String(reason)
  }
}
</script>

<template>
  <article class="result" :class="{ compact }">
    <div class="result-heading">
      <h2><GitPullRequest :size="19" />{{ compact ? (task.target ? targetLabel(task.target) : source ? 'PR #' + source.pr_number : 'PR 查询') : task.question }}</h2>
      <span :class="['status', task.status]"><i :class="['dot', task.status]"></i>{{ state.label }}</span>
      <span v-if="state.partial" class="status warning">部分成功</span>
      <slot />
    </div>
    <div class="metadata">
      <span v-if="replay" class="replay" title="读取本机保存的结果，未重新请求模型或 GitHub">历史回放</span>
      <span>{{ task.repository }}</span><span>{{ formatTime(task.started_at, true) }}</span>
      <span v-if="task.parent_id" :title="task.parent_id">重新查询自 {{ task.parent_id.slice(0, 8) }}</span>
      <span><Clock3 :size="13" />{{ duration(task.elapsed_ms) }}</span>
      <CopyText :text="copy" label="复制结果" />
      <button class="expand" :aria-expanded="!collapsed" @click="collapsed = !collapsed">{{ collapsed ? '展开结果' : '折叠结果' }}</button>
    </div>

    <div v-show="!collapsed" class="result-content">
      <div class="summary" :class="task.status" aria-live="polite">
        <b v-if="task.status === 'succeeded'">回答摘要</b>
        <CircleAlert v-else :size="17" />
        <AnswerText v-if="task.status === 'succeeded' && task.detail" :text="task.detail" />
        <p v-else>{{ task.detail || (task.status === 'running' ? '任务尚未结束。' : '未记录说明，请查看执行步骤。') }}</p>
      </div>
      <div v-if="facts.length" class="facts">
        <b>已核对事实</b>
        <div v-for="fact in facts" :key="fact.step">
          <button @click="locate(fact.section)">{{ fact.label }}</button><span>{{ fact.text }}</span>
          <button @click="locate('trace', fact.step)">来源 · 第 {{ fact.step + 1 }} 步</button>
        </div>
      </div>
      <details v-for="item in items" :key="item.step + item.label" class="extra" open>
        <summary><ChevronRight :size="14" />{{ item.label }}</summary>
        <pre tabindex="0">{{ item.text }}</pre>
        <button @click="locate('trace', item.step)">定位第 {{ item.step + 1 }} 步</button>
      </details>
      <div v-if="notes.length" class="checks">
        <b>{{ task.status === 'running' ? '当前进度' : '待核对项' }}</b>
        <p v-for="note in notes" :key="note">{{ note }}</p>
      </div>
      <div v-if="source" class="source">
        <a :href="source.source_url" :title="source.source_url" @click.prevent="openSource()"
          @auxclick.prevent @dragstart.prevent>
          github.com/{{ source.repository }}/pull/{{ source.pr_number }} <ExternalLink :size="14" />
        </a>
        <span v-if="openError" class="error-text" role="alert">{{ openError }}</span>
      </div>
      <p v-if="evidence.invalid" role="alert" class="warning">
        <TriangleAlert :size="16" />已隐藏无法核对数据或来源的工具结果，请查看执行记录。
      </p>

      <div ref="panel" class="tabs" role="group" tabindex="-1" aria-label="查询详情">
        <button v-if="evidence.overview" :aria-pressed="tab === 'overview'" @click="tab = 'overview'">
          <FileText :size="16" />概况
          <TriangleAlert v-if="evidence.overview.incomplete" :size="14" aria-label="结果不完整" />
        </button>
        <button v-if="evidence.files" :aria-pressed="tab === 'files'" @click="tab = 'files'">
          <Files :size="16" />变更文件 <small>{{ evidence.files.data.length }}</small>
          <TriangleAlert v-if="evidence.files.incomplete" :size="14" aria-label="结果不完整" />
        </button>
        <button v-if="evidence.comments" :aria-pressed="tab === 'comments'" @click="tab = 'comments'">
          <MessageSquare :size="16" />{{ discussionLabel }} <small>{{ evidence.comments.data.length }}</small>
          <TriangleAlert v-if="evidence.comments.incomplete" :size="14" aria-label="结果不完整" />
        </button>
        <button :aria-pressed="tab === 'trace'" @click="tab = 'trace'">
          <ListTree :size="16" />执行记录 <small>{{ task.events.length }}</small>
        </button>
        <label v-if="tab !== 'overview'" class="filter trailing">
          <Search :size="14" />
          <input v-model="filter" type="search" aria-label="筛选当前证据"
            :placeholder="tab === 'files' ? '筛选文件' : tab === 'comments' ? '作者或评论内容' : '步骤、工具或错误'" />
        </label>
      </div>
      <p v-if="active?.incomplete" role="status" class="warning partial">
        <TriangleAlert :size="16" />
        <span v-if="tab === 'files'">结果不完整，当前页有 {{ evidence.files?.data.length }} 个文件，部分文件或差异可能已省略。请打开 GitHub 查看全部变更。</span>
        <span v-else-if="tab === 'comments'">{{ discussionLabel }}内容不完整，部分评论或正文已省略。请打开 GitHub 查看全文。</span>
        <span v-else>PR 描述不完整，请打开 GitHub 查看全文。</span>
      </p>
      <OverviewPanel v-if="tab === 'overview' && evidence.overview" :pr="evidence.overview.data" />
      <div v-else-if="tab === 'files' && evidence.files" class="surface file-table" tabindex="0" role="region" aria-label="变更文件表格">
        <div class="file-row table-head"><span>文件路径</span><span>变更类型</span></div>
        <div v-for="file in files" :key="file.filename" class="file-row">
          <div class="path">
            <File :size="16" />
            <span v-if="file.previous_filename" class="old-path">{{ file.previous_filename }}</span>
            <ArrowRight v-if="file.previous_filename" :size="14" />
            <span>{{ file.filename }}</span>
            <small v-if="file.additions !== undefined">+{{ file.additions }} −{{ file.deletions }}</small>
          </div>
          <span :class="['file-status', file.status]" :title="file.status">{{ fileLabel[file.status] ?? file.status }}</span>
          <details v-if="file.patch" style="grid-column: 1 / -1; min-width: 0">
            <summary>查询时的差异片段{{ file.patch_truncated ? '（已截断）' : '' }}</summary>
            <pre>{{ file.patch }}</pre>
          </details>
          <FileDiff :repository="evidence.files.repository" :number="evidence.files.pr_number" :filename="file.filename" />
        </div>
        <p v-if="!files.length" class="notice">{{ filter ? '没有匹配的文件，请更换关键词。' : '没有返回变更文件，请打开 PR 核对。' }}</p>
      </div>
      <section v-else-if="tab === 'comments' && evidence.comments" class="surface comments" :aria-label="discussionLabel">
        <article v-for="comment in comments" :key="comment.source_url" class="comment">
          <header>
            <span v-if="evidence.comments.groups">{{ discussionLabels[comment.scope ?? 'discussion'] }}</span>
            <bdi>@{{ comment.author }}</bdi>
            <span v-if="comment.scope === 'reviews'">{{ comment.state }}</span>
            <span v-if="comment.scope === 'inline'">{{ comment.path }} · {{ comment.line ?? (comment.original_line ? '原行 ' + comment.original_line : '文件级') }}</span>
            <time :datetime="comment.created_at">{{ formatTime(comment.created_at, true) }}</time>
            <time v-if="comment.updated_at !== comment.created_at" :datetime="comment.updated_at"
              :title="formatTime(comment.updated_at, true)">已编辑</time>
            <a :href="comment.source_url" :title="comment.source_url" class="trailing"
              @click.prevent="openSource(comment.id, comment.scope)" @auxclick.prevent @dragstart.prevent>
              评论原文 <ExternalLink :size="13" />
            </a>
          </header>
          <details v-if="comment.body.length > 240 || comment.body.includes('<!--')" class="long-comment">
            <summary>
              <ChevronRight :size="15" />
              <span dir="auto">{{ commentPreview(comment.body) }}</span>
              <span class="trailing">展开正文</span>
            </summary>
            <p dir="auto">{{ comment.body }}</p>
          </details>
          <p v-else-if="comment.body || !comment.body_truncated" dir="auto">{{ comment.body || '该评论没有正文。' }}</p>
          <p v-if="comment.body_truncated" class="warning">正文已截断，请查看评论原文。</p>
        </article>
        <p v-if="!comments.length" class="notice">{{ filter ? '没有匹配的评论，请更换关键词。' : discussionLabel + '暂无记录' }}</p>
      </section>
      <div v-else class="events">
        <ExecutionDetails v-if="task.execution" :execution="task.execution" />
        <p class="task-id">任务 ID <code>{{ task.id }}</code></p>
        <div ref="trace" class="surface">
          <details v-for="{ event, index } in events" :key="index" :data-step="index" tabindex="-1">
            <summary>
              <ChevronRight :size="14" /><code>{{ String(index + 1).padStart(2, '0') }}</code>
              {{ eventLabel[event.kind] ?? event.kind }}
              <span v-if="event.kind === 'tool_request'" class="event-tag">{{ event.payload.name }}</span>
              <span class="trailing">{{ duration(event.elapsed_ms) }}</span>
            </summary>
            <pre tabindex="0">{{ JSON.stringify(event.payload, null, 2) }}</pre>
          </details>
          <p v-if="!events.length" class="notice">{{ filter ? '没有匹配的步骤，请更换关键词。' : '未记录执行步骤' }}</p>
        </div>
      </div>
    </div>
  </article>
</template>

<style scoped>
/* 同一组件也用于历史弹窗，按结果区的实际宽度调整布局。 */
.result { container-type: inline-size; min-width: 0; overflow-wrap: anywhere; }
.facts, .checks, .extra { margin-top: 10px; font-size: var(--font-small); line-height: 1.75; }
.facts > div { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 10px; }
.facts span { min-width: 0; }
.facts button, .extra button, .expand { padding: 0; color: var(--accent); }
.facts button:hover, .extra button:hover, .expand:hover { text-decoration: underline; }
.checks { color: var(--warning); }
.events details:focus { outline: 2px solid var(--focus); outline-offset: -2px; }
.file-table .file-row { row-gap: 5px; }
.file-table { overflow: auto; }
.file-table .file-row { min-width: 22rem; grid-template-columns: minmax(0, 1fr) 6rem; padding-block: var(--row-space); }
.events summary { flex-wrap: wrap; padding-block: var(--row-space); }
.events summary:focus-visible, .events pre:focus-visible { outline-offset: -3px; }
.replay { color: var(--accent); background: var(--tint); padding: 2px 7px; border-radius: 5px; }
.tabs { flex-wrap: wrap; height: auto; gap: 0 18px; }
.tabs button { height: 46px; gap: 6px; }
.tabs button:hover { color: var(--text); }
.tabs svg[aria-label] { color: var(--warning); }
.filter { margin-block: 8px; }
.partial { margin: 0 0 14px; }
.comment { padding: var(--space) 18px; overflow-wrap: anywhere; }
.comment + .comment { border-top: 1px solid var(--border); }
.comment header, .comment a { display: flex; gap: 5px 10px; align-items: center; flex-wrap: wrap; }
.comment header { color: var(--muted); font-size: var(--font-caption); }
.comment bdi { font-size: var(--font-body); font-weight: 600; color: var(--text); }
.comment a { gap: 5px; color: var(--accent); text-decoration: none; }
.comment a:hover { text-decoration: underline; }
.comment p { margin-top: 9px; line-height: 1.7; white-space: pre-wrap; }
.long-comment summary { padding: 8px 0 0; align-items: baseline; }
.long-comment summary svg { align-self: flex-start; margin-top: 3px; }
.long-comment summary .trailing { flex: none; font-size: var(--font-caption); color: var(--accent); }
.long-comment[open] summary span { display: none; }
.long-comment[open] summary::after { content: '收起正文'; color: var(--accent); }
.compact .tabs { margin: 12px 0; }
.compact :is(.comments, .file-table) { max-height: min(46vh, 390px); overflow: auto; }
.compact .table-head { position: sticky; top: 0; }
@container (max-width: 580px) {
  .tabs { gap: 0 12px; }
  .tabs button { font-size: var(--font-small); }
  .tabs button > svg:first-child { display: none; }
  .filter { width: min(100%, 148px); }
  .event-tag { display: none; }
}
@container (max-width: 410px) {
  .summary { flex-wrap: wrap; gap: 4px; padding: 12px; }
  .filter { width: 100%; }
  .file-row { gap: 9px; padding-inline: 12px; }
  .comment { padding: 12px; }
}
</style>
