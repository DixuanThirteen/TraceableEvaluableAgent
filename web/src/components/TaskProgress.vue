<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useTemplateRef, watch } from 'vue'
import { Clock3, LoaderCircle } from '@lucide/vue'
import { eventLabel } from '../query'
import { targetLabel } from '../threads'
import type { Chats } from '../useChats'
import { toolLabels } from '../executionPath'
import ExecutionPath from './ExecutionPath.vue'

const props = defineProps<{ chat: Chats }>()
const now = ref(performance.now())
const timer = setInterval(() => { now.value = performance.now() }, 250)
onUnmounted(() => clearInterval(timer))
const seconds = computed(() => Math.max(0, Math.ceil((props.chat.deadline - now.value) / 1000)))
const budget = computed(() => props.chat.progress?.budget)
const rerun = computed(() => props.chat.steps.filter(step => step.kind.startsWith('rerun_')).at(-1))
const needsNumber = computed(() => props.chat.progress?.kind === 'needs_number')
const target = computed(() => {
  const { attachment, target, repository } = props.chat
  if (attachment) return 'PR #' + attachment.number
  return target && target.kind !== 'repository' ? targetLabel(target) : repository
})
const choices = computed(() => budget.value?.choices)
const options = useTemplateRef('options')
const number = ref('')
const error = ref('')
const matches = computed(() => choices.value
  ? choices.value.some(item => item.run_id === Number(number.value))
  : !needsNumber.value || number.value.trim() === String(props.chat.attachment?.number))
const blocked = computed(() => props.chat.cancelling || props.chat.responding || !seconds.value)
watch(() => budget.value?.ticket, () => {
  number.value = error.value = ''
  now.value = performance.now()
  if (choices.value) void nextTick(() => options.value?.querySelector('input')?.focus())
}, { immediate: true })
async function respond(approve: boolean) {
  const attachment = props.chat.attachment
  if ((!attachment && !props.chat.repository) || blocked.value || (approve && !matches.value)) return
  error.value = ''
  try {
    await props.chat.decide(approve, choices.value || needsNumber.value ? (approve ? Number(number.value) : undefined) : attachment?.number)
  } catch {
    error.value = '未能发送操作决定，请重试或停止任务。'
  }
}
</script>

<template>
  <section class="task-progress" aria-label="当前任务" tabindex="-1">
    <ExecutionPath :steps="chat.steps" :target="target" />
    <p v-if="rerun" role="status">{{ eventLabel[rerun.kind] }}</p>
    <div class="line" :aria-current="chat.steps.length ? 'step' : undefined">
      <b role="status">
        <LoaderCircle class="spin" :size="13" />
        <template v-if="chat.steps.length">第 {{ budget?.step ?? chat.steps.length }} 步</template>
        <template v-if="!chat.steps.length || chat.cancelling || budget?.ticket">{{ chat.phase }}</template>
      </b>
      <span v-if="budget?.ticket && budget.tool">{{ toolLabels[budget.tool] ?? budget.tool }}</span>
      <span v-if="budget" class="trailing">剩余 {{ budget.remaining }}/{{ budget.limit }} 次工具调用</span>
      <span v-if="budget" class="clock"><Clock3 :size="13" />{{ seconds ? seconds + ' 秒' : '等待终态' }}</span>
    </div>
    <form v-if="budget?.ticket != null && !budget.write" @submit.prevent="respond(true)">
      <p>{{ chat.attachment?.repository || chat.repository }}<template v-if="chat.attachment"> #{{ chat.attachment.number }}</template><template v-else-if="chat.target && chat.target.kind !== 'repository'"> · {{ targetLabel(chat.target) }}</template> · 确认后只读查询，结果交给 {{ chat.submittedModel || '本轮模型' }}。等待计入时限。</p>
      <fieldset v-if="choices" ref="options" :disabled="blocked">
        <legend>同一提交有多个 CI 运行，请选择要检查的一次</legend>
        <label v-for="row in choices" :key="row.run_id">
          <input v-model="number" type="radio" name="ci-run" :value="String(row.run_id)" @keydown.enter.prevent="respond(true)" @keydown.esc.prevent="respond(false)" />
          <span>{{ row.workflow }} · #{{ row.run_id }} · {{ row.branch || '未知分支' }}<br />
            {{ row.updated_at || '时间未知' }} · {{ row.status }} · {{ row.conclusion || '尚无结论' }}</span>
        </label>
      </fieldset>
      <label v-if="needsNumber">请补充已选 PR 编号
        <input v-model="number" class="field" inputmode="numeric" maxlength="10" placeholder="PR 编号" />
      </label>
      <p v-if="needsNumber && number && !matches" role="alert">编号不一致。若要更换 PR，请拒绝后重新选择附件。</p>
      <p v-if="error" class="error-text" role="alert">{{ error }}</p>
      <div class="line">
        <button type="button" class="secondary" :disabled="blocked" @click="respond(false)">{{ choices ? '取消选择' : '拒绝' }}</button>
        <button class="primary" :disabled="blocked || !matches">{{ chat.responding ? '已发送决定' : '确认执行' }}</button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.task-progress { min-width: 0; font-size: var(--font-small); }
.line, .clock { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; }
.clock { gap: 4px; font-variant-numeric: tabular-nums; }
.line { color: var(--muted); }
b { display: flex; gap: 6px; align-items: center; color: var(--secondary-text); font-weight: 500; }
form { display: grid; gap: 10px; margin-top: 12px; overflow-wrap: anywhere; }
label { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
fieldset { min-width: 0; max-height: 32vh; overflow: auto; margin: 0; padding: 6px; border: 1px solid var(--border); }
fieldset label { flex-wrap: nowrap; padding: 6px; cursor: pointer; }
fieldset input { flex: none; }
input { max-width: 10rem; }
@media (max-height: 400px) {
  .task-progress > .line { gap: 2px 8px; line-height: 1.35; }
  form { margin-top: 4px; gap: 4px; line-height: 1.4; }
  form input { height: max(32px, 2em); padding-block: 4px; }
}
</style>
