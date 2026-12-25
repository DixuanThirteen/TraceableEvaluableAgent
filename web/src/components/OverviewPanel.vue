<script setup lang="ts">
import {
  ArrowRight, Files, GitBranch, GitCommitHorizontal, GitMerge, GitPullRequest,
  GitPullRequestClosed, MessageSquare,
} from '@lucide/vue'
import { formatTime, type PullOverview } from '../query'

defineProps<{ pr: PullOverview }>()
// 草稿标记独立于合并状态，开放中的草稿需要同时显示两个标记。
const states = {
  open: { label: '开放', icon: GitPullRequest },
  merged: { label: '已合并', icon: GitMerge },
  closed: { label: '已关闭', icon: GitPullRequestClosed },
}
</script>

<template>
  <section class="surface overview" aria-label="PR 概况">
    <header>
      <span :class="['status', pr.state]">
        <component :is="states[pr.state].icon" :size="14" />{{ states[pr.state].label }}
      </span>
      <span v-if="pr.draft" class="status">草稿</span>
      <h3>{{ pr.title }}</h3>
    </header>
    <div class="byline">
      <span>作者 <bdi>@{{ pr.author }}</bdi></span>
      <span>创建于 <time :datetime="pr.created_at">{{ formatTime(pr.created_at, true) }}</time></span>
      <span>更新于 <time :datetime="pr.updated_at">{{ formatTime(pr.updated_at, true) }}</time></span>
    </div>

    <div class="branches">
      <div>
        <span><GitBranch :size="14" />来源分支</span>
        <code>{{ pr.head_ref }}</code>
        <bdi v-if="pr.head_sha">{{ pr.head_sha }}</bdi>
        <bdi>{{ pr.head_repo ?? '来源仓库不可用' }}</bdi>
      </div>
      <ArrowRight :size="19" aria-hidden="true" />
      <div>
        <span><GitBranch :size="14" />目标分支</span>
        <code>{{ pr.base_ref }}</code>
        <bdi v-if="pr.base_sha">{{ pr.base_sha }}</bdi>
        <bdi>{{ pr.base_repo }}</bdi>
      </div>
    </div>
    <p v-if="pr.state === 'merged' && (pr.merged_at || pr.merged_by)" class="merge">
      <GitMerge :size="14" />
      <span v-if="pr.merged_by">合并者 @{{ pr.merged_by }}</span>
      <time v-if="pr.merged_at" :datetime="pr.merged_at">合并于 {{ formatTime(pr.merged_at, true) }}</time>
    </p>
    <div class="stats">
      <span><GitCommitHorizontal :size="16" />{{ pr.commits }} 次提交</span>
      <span><Files :size="15" />{{ pr.changed_files }} 个文件</span>
      <span class="lines">
        <b class="added" title="新增行数">+{{ pr.additions }}</b>
        <b class="removed" title="删除行数">−{{ pr.deletions }}</b>
      </span>
      <span><MessageSquare :size="15" />{{ pr.comments }} 条评论</span>
    </div>
    <div class="description">
      <h4>PR 描述</h4>
      <p dir="auto" tabindex="0">{{ pr.body || '作者未填写描述。' }}</p>
    </div>
  </section>
</template>

<style scoped>
.overview { overflow-wrap: anywhere; padding: var(--space) 18px; }
header, .byline, .merge, .stats, .stats span, .branches span {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px;
}
header { gap: 9px; }
h3 { margin: 0; flex: 1 1 200px; font-size: var(--font-heading); font-weight: 600; }
.merged { color: var(--purple); }
.open, .added { color: var(--green); }
.closed, .removed { color: var(--danger); }
.byline, .merge { color: var(--muted); font-size: var(--font-caption); gap: 4px 14px; margin-top: 10px; }
.byline bdi { color: var(--secondary-text); }
.branches {
  display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
  align-items: center; gap: 13px; margin-top: 16px; color: var(--muted); font-size: var(--font-caption);
}
.branches div { display: grid; gap: 3px; padding: 12px 14px; border-radius: 8px; background: var(--tint); align-self: stretch; }
.branches code { color: var(--accent); font-size: var(--font-label); font-weight: 600; }
.merge svg { color: var(--purple); margin-right: -8px; }
.stats { margin: 16px 0; gap: 7px 18px; font-size: var(--font-small); color: var(--secondary-text); font-variant-numeric: tabular-nums; }
.stats svg { color: var(--muted); }
.stats .lines { gap: 9px; }
.description { border-top: 1px solid var(--border); padding-top: 14px; }
h4 { margin: 0 0 7px; font-size: var(--font-small); color: var(--muted); font-weight: 500; }
.description p { max-height: 19em; overflow: auto; white-space: pre-wrap; line-height: 1.7; }
@container (max-width: 460px) {
  .overview { padding: 13px; }
  .branches { grid-template-columns: minmax(0, 1fr); gap: 4px; }
  .branches > svg { justify-self: center; transform: rotate(90deg); }
}
</style>
