<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import {
  ArrowRight, ChevronRight, CircleAlert, ExternalLink, File, Files, FileText,
  GitPullRequest, MessageSquare, Search, TriangleAlert,
} from '@lucide/vue'
import { discussionLabels, evidenceFor, fileLabel, formatTime, isResult, validatedNumber, taskState, type Task } from '../query'
import OverviewPanel from './OverviewPanel.vue'
import AnswerText from './AnswerText.vue'
import TraceExplorer from './TraceExplorer.vue'
import ExecutionPath from './ExecutionPath.vue'
import ChangelogEditor from './ChangelogEditor.vue'
import CopyText from './CopyText.vue'
import FileDiff from './FileDiff.vue'
import { targetLabel } from '../threads'
import { checksFor, factsFor, taskItems, type Section } from '../taskEvidence'

const props = defineProps<{ task: Task; compact?: boolean; replay?: boolean; newer?: boolean }>()
const evidence = computed(() => evidenceFor(props.task))
const tab = ref<Exclude<Section, 'trace'> | null>(
  evidence.value.overview ? 'overview' : evidence.value.files ? 'files' :
    evidence.value.comments ? 'comments' : null,
)
const active = computed(() => tab.value ? evidence.value[tab.value] : null)
const source = computed(() => active.value ?? evidence.value.overview ?? evidence.value.files ?? evidence.value.comments)
const filter = ref('')
const collapsed = ref(false)
const panel = useTemplateRef('panel')
const path = useTemplateRef('path')
const explorer = useTemplateRef('explorer')
function reveal(step: number) {
  if (!explorer.value?.locate(step)) path.value?.locate(step)
}
const target = computed(() => {
  if (props.task.target) return props.task.target.kind === 'repository' ? props.task.repository : targetLabel(props.task.target)
  const number = validatedNumber(props.task)
  return number ? 'PR #' + number : undefined
})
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

async function locate(section: Section) {
  if (section === 'trace') return
  tab.value = section
  filter.value = ''
  await nextTick()
  panel.value?.scrollIntoView({ block: 'start' })
  panel.value?.focus({ preventScroll: true })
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
      <CopyText :text="copy" label="复制结果" />
      <button class="expand" :aria-expanded="!collapsed" @click="collapsed = !collapsed">{{ collapsed ? '展开结果' : '折叠结果' }}</button>
    </div>

    <div v-show="!collapsed" class="result-content">
      <div v-if="task.needs_receipt" class="checks" role="status">
        <b>结果待核对 · 请勿重复提交</b>
        <p v-for="op in task.events.filter(e => e.kind === 'write_dispatched')" :key="String(op.payload.id)">
          {{ op.payload.name }} · 操作 ID {{ op.payload.id }}
        </p>
      </div>
      <ExecutionPath ref="path" :key="task.id" :task="task" :target="target" />
      <TraceExplorer ref="explorer" :task="task" @evidence="path?.locate($event)" />
      <details v-if="task.audit" class="audit">
        <summary>执行统计</summary>
        <template v-if="task.audit.available">
          <p>工具尝试 {{ task.audit.attempts ?? '未知' }} · 派发 {{ task.audit.dispatches }} · 剩余 {{ task.audit.remaining }}</p>
          <p>已知 HTTP 请求 {{ task.audit.http }} · 派发覆盖 {{ task.audit.dispatches ? task.audit.http_coverage.join('/') : '不适用' }}</p>
          <p>总经过 {{ task.audit.wall_ms ?? '未知' }} · 运行 {{ task.audit.active_ms ?? '未知' }} · 等待 {{ task.audit.wait_ms ?? '未知' }} 毫秒</p>
          <p>模型请求 {{ task.audit.usage.requests }} · 已知 token {{ task.audit.usage.known.total ?? '未知' }}
            · 用量覆盖 {{ task.audit.usage.coverage.total?.join('/') ?? '不适用' }}
            · 费用覆盖 {{ task.audit.usage.coverage.cost?.join('/') ?? '不适用' }}</p>
          <p>工具耗时（并行合并） {{ task.audit.tool_ms ?? '未知' }} ms · 退避 {{ task.audit.backoff_ms ?? '未知' }} ms</p>
          <p v-for="(call, i) in task.audit.usage.details" :key="i">请求 {{ i+1 }} · 缓存 {{ call.cached ?? '未知' }} · 推理 {{ call.reasoning ?? '未知' }}
            · 费用 {{ call.bill ? call.bill.amount + ' ' + call.bill.currency : call.estimate != null ? '估算 ' + call.estimate + ' ' + call.currency : '未知' }}</p>
          <p>首次偏好 {{ task.audit.ranking_status === 'reported' ? task.audit.ranking?.join(' → ') : '无可核实排名' }}</p>
        </template>
        <p v-else>{{ task.audit.reason }}</p>
      </details>
      <div tabindex="-1" class="summary" :class="task.status" aria-live="polite">
        <b v-if="task.status === 'succeeded'">回答摘要</b>
        <CircleAlert v-else :size="17" />
        <AnswerText v-if="task.status === 'succeeded' && task.detail" :text="task.detail" />
        <p v-else>{{ task.detail || (task.status === 'running' ? '任务尚未结束。' : '未记录说明，请展开查询过程查看步骤。') }}</p>
      </div>
      <div v-if="facts.length" class="facts">
        <b>已核对事实</b>
        <div v-for="fact in facts" :key="fact.step">
          <button @click="locate(fact.section)">{{ fact.label }}</button><span>{{ fact.text }}</span>
          <button @click="reveal(fact.step)">来源 · 第 {{ fact.step + 1 }} 步</button>
        </div>
      </div>
      <details v-for="item in items" :key="item.step + item.label" class="extra" open>
        <summary><ChevronRight :size="14" />{{ item.label }}</summary>
        <ChangelogEditor v-if="item.label === '发布说明草稿'" :key="task.id + item.step"
          :initial="String(task.events[item.step]?.payload.markdown ?? '')" />
        <pre tabindex="0">{{ item.text }}</pre>
        <button @click="reveal(item.step)">定位第 {{ item.step + 1 }} 步</button>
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
        <TriangleAlert :size="16" />已隐藏无法核对数据或来源的工具结果，请展开工具调用核对。
      </p>

      <div v-if="tab" ref="panel" class="tabs" role="group" tabindex="-1" aria-label="查询详情">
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
        <label v-if="tab !== 'overview'" class="filter trailing">
          <Search :size="14" />
          <input v-model="filter" type="search" aria-label="筛选当前证据"
            :placeholder="tab === 'files' ? '筛选文件' : '作者或评论内容'" />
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
    </div>
  </article>
</template>

<style scoped>
/* 同一组件也用于历史弹窗，按结果区的实际宽度调整布局。 */
.result { container-type: inline-size; min-width: 0; overflow-wrap: anywhere; }
.metadata { margin-bottom: 6px; }
.facts, .checks, .extra { margin-top: 10px; font-size: var(--font-small); line-height: 1.75; }
.facts > div { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 10px; }
.facts span { min-width: 0; }
.facts button, .extra button, .expand { padding: 0; color: var(--accent); }
.facts button:hover, .extra button:hover, .expand:hover { text-decoration: underline; }
.checks { color: var(--warning); }
.file-table .file-row { row-gap: 5px; }
.file-table { overflow: auto; }
.file-table .file-row { min-width: 22rem; grid-template-columns: minmax(0, 1fr) 6rem; padding-block: var(--row-space); }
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
}
@container (max-width: 410px) {
  .summary { flex-wrap: wrap; gap: 4px; padding: 12px; }
  .filter { width: 100%; }
  .file-row { gap: 9px; padding-inline: 12px; }
  .comment { padding: 12px; }
}
</style>

<style scoped>
.audit { font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.audit summary { cursor: pointer; padding: 6px 0; }
.audit p { margin: 3px 0; }
</style>
