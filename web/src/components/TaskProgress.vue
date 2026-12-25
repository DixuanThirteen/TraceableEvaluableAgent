<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ChevronRight, Clock3 } from '@lucide/vue'
import { targetLabel } from '../threads'
import type { Chats } from '../useChats'
import { eventLabel } from '../query'

const props = defineProps<{ chat: Chats }>()
const now = ref(performance.now())
const timer = setInterval(() => { now.value = performance.now() }, 250)
onUnmounted(() => clearInterval(timer))
const seconds = computed(() => Math.max(0, Math.ceil((props.chat.deadline - now.value) / 1000)))
const budget = computed(() => props.chat.progress?.budget)
const needsNumber = computed(() => props.chat.progress?.kind === 'needs_number')
const previous = computed(() => props.chat.steps.slice(0, -1).reverse())
const number = ref('')
const error = ref('')
const tools: Record<string, string> = {
  search_work_items: '搜索 Issue 和 PR', get_issue: '读取 Issue 详情', get_commit: '读取提交详情', list_path_commits: '查询路径提交历史',
  get_pr_overview: '读取 PR 概况', list_pr_files: '列出变更文件', list_pr_comments: '读取 PR 讨论与评审',
}
const matches = computed(() => !needsNumber.value || number.value.trim() === String(props.chat.attachment?.number))
const blocked = computed(() => props.chat.cancelling || props.chat.responding || !seconds.value)
watch(() => budget.value?.ticket, () => {
  number.value = error.value = ''
  now.value = performance.now()
})
async function respond(approve: boolean) {
  const attachment = props.chat.attachment
  if ((!attachment && !props.chat.repository) || blocked.value || (approve && !matches.value)) return
  error.value = ''
  try {
    await props.chat.decide(approve, needsNumber.value && approve ? Number(number.value) : attachment?.number)
  } catch {
    error.value = '未能发送操作决定，请重试或停止任务。'
  }
}
</script>

<template>
  <section class="task-progress" aria-label="当前任务" tabindex="-1">
    <div class="line" :aria-current="chat.steps.length ? 'step' : undefined">
      <b role="status"><template v-if="chat.steps.length">第 {{ budget?.step ?? chat.steps.length }} 步 · </template>{{ chat.phase }}</b>
      <span v-if="budget?.tool">{{ tools[budget.tool] ?? budget.tool }}</span>
      <span v-if="budget" class="trailing">剩余 {{ budget.remaining }}/{{ budget.limit }} 次工具调用</span>
      <span v-if="budget" class="clock"><Clock3 :size="13" />{{ seconds ? seconds + ' 秒' : '等待终态' }}</span>
    </div>
    <form v-if="budget?.ticket != null && !budget.write" @submit.prevent="respond(true)">
      <p>{{ chat.attachment?.repository || chat.repository }}<template v-if="chat.attachment"> #{{ chat.attachment.number }}</template><template v-else-if="chat.target && chat.target.kind !== 'repository'"> · {{ targetLabel(chat.target) }}</template> · 确认后只读查询，结果交给 {{ chat.submittedModel || '本轮模型' }}。等待计入时限。</p>
      <label v-if="needsNumber">请补充已选 PR 编号
        <input v-model="number" class="field" inputmode="numeric" maxlength="10" placeholder="PR 编号" />
      </label>
      <p v-if="needsNumber && number && !matches" role="alert">编号不一致。若要更换 PR，请拒绝后重新选择附件。</p>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>
      <div class="line">
        <button type="button" class="secondary" :disabled="blocked" @click="respond(false)">拒绝</button>
        <button class="primary" :disabled="blocked || !matches">{{ chat.responding ? '已发送决定' : '确认执行' }}</button>
      </div>
    </form>
    <details v-if="previous.length">
      <summary><ChevronRight :size="14" />查看之前的 {{ previous.length }} 步</summary>
      <ol reversed tabindex="0" aria-label="之前的执行步骤">
        <li v-for="(step, i) in previous" :key="previous.length - i">
          {{ eventLabel[step.kind] ?? step.kind }} {{ step.budget?.tool ? tools[step.budget.tool] : '' }}
        </li>
      </ol>
    </details>
  </section>
</template>

<style scoped>
.task-progress { padding: 12px 15px; background: var(--panel); border: 1px solid var(--border); border-radius: 14px; font-size: var(--font-small); }
.line, .clock { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; }
.clock { gap: 4px; font-variant-numeric: tabular-nums; }
.line, ol { color: var(--muted); }
b { color: var(--accent); }
summary { padding: 7px 0 0; }
ol { margin: 6px 0; padding-left: 28px; max-height: min(24dvh, 10rem); overflow: auto; }
form { display: grid; gap: 10px; margin-top: 12px; overflow-wrap: anywhere; }
label { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
input { max-width: 10rem; }
@media (max-height: 400px) {
  .task-progress { padding: 6px 10px; }
  .task-progress > .line {
    position: sticky;
    top: 6px;
    z-index: 1;
    background: var(--panel);
    gap: 2px 8px;
    line-height: 1.35;
  }
  form { margin-top: 4px; gap: 4px; line-height: 1.4; }
  form input { height: max(32px, 2em); padding-block: 4px; }
}
</style>
