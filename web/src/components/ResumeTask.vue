<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, useTemplateRef } from 'vue'
import { toolLabels } from '../executionPath'
import type { Task } from '../query'
import type { Chats } from '../useChats'
import ChangelogEditor from './ChangelogEditor.vue'

const props = defineProps<{ task: Task; chat: Chats }>()
const info = computed(() => props.task.resume!)
const number = ref('')
const draft = ref(props.task.draft ?? '')
const section = useTemplateRef('section')
const modal = useTemplateRef('modal')
const now = ref(Date.now())
const timer = setInterval(() => { now.value = Date.now() }, 500)
onUnmounted(() => clearInterval(timer))
const seconds = computed(() => Math.max(0, Math.ceil(info.value.deadline - now.value / 1000)))
const needsMode = computed(() => info.value.full && !props.chat.full)
const ready = computed(() => {
  if (props.chat.busy || needsMode.value || !seconds.value) return false
  if (info.value.choices) return info.value.choices.some(c => String(c.run_id) === number.value)
  if (info.value.kind === 'needs_number') return number.value.trim() === String(info.value.number)
  return !info.value.field || !!draft.value.trim()
})
const changed = computed(() => props.task.preview?.editable && props.task.draft !== draft.value)
async function act(decision: string) {
  if (props.chat.busy || (!['cancel', 'decline'].includes(decision) && !ready.value)) return
  const view = section.value?.closest('.conversation')
  modal.value?.close()
  await props.chat.resume(props.task, decision, number.value ? Number(number.value) : undefined, draft.value)
  await nextTick()
  if (document.activeElement === document.body && view instanceof HTMLElement) {
    const next = view.querySelector<HTMLElement>('.resume button:enabled, .resume input:enabled')
    ;(next ?? view).focus({ preventScroll: true })
  }
}
function proceed() {
  if (!ready.value) return
  if (props.task.preview) modal.value?.showModal()
  else void act(info.value.kind === 'write' ? 'preview' : 'continue')
}
</script>

<template>
  <section ref="section" class="resume" aria-label="继续原任务">
    <strong>{{ info.tool ? toolLabels[info.tool] ?? info.tool : '可继续' }} · 剩余 {{ info.remaining }}/{{ info.initial }} 次</strong>
    <span>原任务 {{ task.id }} · 截止 {{ new Date(info.deadline * 1000).toLocaleString() }}</span>
    <span>{{ seconds ? seconds + ' 秒后失效' : '已过期，请刷新会话' }}</span>
    <p v-if="needsMode">此任务需要完整模式，请先在内置工具中切换。</p>
    <form @submit.prevent="proceed" @keydown.esc.prevent="act('decline')">
      <fieldset v-if="info.choices" :disabled="chat.busy">
        <legend>请选择同一提交下的 CI 运行</legend>
        <label v-for="row in info.choices" :key="row.run_id">
          <input v-model="number" type="radio" :name="task.id" :value="String(row.run_id)" @keydown.enter.prevent="proceed" />
          {{ row.workflow }} · #{{ row.run_id }} · {{ row.branch }} · {{ row.updated_at }} · {{ row.conclusion || row.status }}
        </label>
      </fieldset>
      <label v-if="info.kind === 'needs_number'">核对 PR #{{ info.number }}，请输入编号
        <input v-model="number" class="field" inputmode="numeric" maxlength="10" />
      </label>
      <label v-if="info.field && !task.preview">上次预览已失效，请重新提供正文并核对
        <textarea v-model="draft" class="field" rows="3" maxlength="32000" />
      </label>
      <div class="actions">
        <button type="button" class="secondary" :disabled="chat.busy" @click="act('cancel')">停止任务</button>
        <button v-if="info.kind !== 'continue'" type="button" class="secondary" :disabled="chat.busy" @click="act('decline')">拒绝</button>
        <button class="primary" :disabled="!ready">{{ info.kind === 'write' ? '核对写入预览' : '确认继续' }}</button>
      </div>
    </form>
    <dialog v-if="task.preview" ref="modal" aria-label="确认本次写入" @cancel.prevent="act('decline')"
      @keydown="$event.repeat && $event.key === 'Enter' && $event.preventDefault()">
      <button class="secondary close" aria-label="关闭并拒绝" :disabled="chat.busy" @click="act('decline')">关闭并拒绝</button>
      <h3>确认本次写入 · {{ task.preview.target }}</h3>
      <p>{{ task.preview.reason }}</p>
      <ChangelogEditor v-if="task.preview.editable" :initial="task.preview.content" @change="draft = $event" />
      <pre v-else tabindex="0">{{ task.preview.content }}</pre>
      <p>{{ task.preview.impact }}</p>
      <div class="actions approval-actions">
        <button autofocus class="secondary" :disabled="chat.busy" @click="act('decline')">拒绝</button>
        <button class="primary" :disabled="!ready" @click="act(changed ? 'preview' : 'approve')">{{ changed ? '更新预览，暂不发布' : '允许本次' }}</button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.resume { padding: 12px; border: 1px solid var(--border); border-radius: 12px; font-size: var(--font-small); overflow-wrap: anywhere; }
span { display: block; color: var(--muted); margin-top: 4px; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
fieldset { margin: 10px 0; min-width: 0; border: 1px solid var(--border); }
label { display: block; padding: 6px 0; }
fieldset label { display: flex; align-items: baseline; gap: 8px; cursor: pointer; }
input[type="radio"] { width: auto; flex: none; margin: 0; accent-color: var(--accent); }
textarea { display: block; width: 100%; }
dialog { width: min(520px, 94vw); max-height: 90dvh; padding: 18px; border: 1px solid var(--border); border-radius: 16px; background: var(--dialog); color: var(--text); }
.approval-actions { position: sticky; bottom: -18px; margin-inline: -18px; padding: 10px 18px; background: var(--dialog); border-top: 1px solid var(--border); }
.approval-actions button { white-space: normal; min-height: 32px; height: auto; }
.close { float: right; margin: 0 0 6px 8px; }
dialog { overflow-wrap: anywhere; overflow: auto; }
dialog::backdrop { background: var(--scrim); }
pre, p { white-space: pre-wrap; margin: 12px 0; }
pre { padding: 10px; background: var(--field); }
</style>
