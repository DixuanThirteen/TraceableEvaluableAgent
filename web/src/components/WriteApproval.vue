<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, useTemplateRef } from 'vue'
import { ShieldCheck, X } from '@lucide/vue'
import type { Chats } from '../useChats'
import type { Progress } from '../query'

const props = defineProps<{
  chat: Chats
  preview: NonNullable<NonNullable<Progress['budget']>['write']>
}>()
const dialog = useTemplateRef('approval')
const now = ref(performance.now())
const seconds = computed(() => Math.max(0, Math.ceil((props.chat.deadline - now.value) / 1000)))
const blocked = computed(() => props.chat.responding || props.chat.cancelling || seconds.value === 0)
const timer = setInterval(() => { now.value = performance.now() }, 250)
onMounted(() => dialog.value?.showModal())
onUnmounted(() => clearInterval(timer))

async function decide(approve: boolean) {
  if (blocked.value) return
  try {
    await props.chat.decide(approve)
  } catch {
    // 控制管道异常时停止任务，不重发批准。
    await props.chat.cancel()
  }
}
</script>

<template>
  <dialog ref="approval" aria-labelledby="write-title" @cancel.prevent="decide(false)" @close="decide(false)">
    <header>
      <ShieldCheck :size="19" /><h2 id="write-title">确认本次写入</h2>
      <button class="icon-button trailing" aria-label="关闭并拒绝" :disabled="blocked" @click="decide(false)"><X :size="18" /></button>
    </header>
    <div class="body" tabindex="0">
      <h3>目标</h3><strong>{{ preview.target }}</strong>
      <h3>原因</h3><p>{{ preview.reason }}</p>
      <h3>最终内容</h3><pre>{{ preview.content }}</pre>
      <h3>影响</h3><p class="impact">{{ preview.impact }}</p>
    </div>
    <footer>
      <span>{{ seconds ? seconds + ' 秒后失效' : '已过期' }}</span>
      <button class="secondary trailing" autofocus :disabled="blocked" @click="decide(false)">拒绝</button>
      <button class="primary" :disabled="blocked || !chat.full" @click="decide(true)">允许本次</button>
    </footer>
  </dialog>
</template>

<style scoped>
dialog { width: min(520px, 94vw); max-height: 90dvh; padding: 0; border: 1px solid var(--border); border-radius: 16px; color: var(--text); background: var(--dialog); }
dialog[open] { display: flex; flex-direction: column; }
dialog::backdrop { background: var(--scrim); }
header, footer { display: flex; align-items: center; gap: 10px; padding: 12px 18px; flex-wrap: wrap; }
header { border-bottom: 1px solid var(--border); }
header svg { color: var(--accent); }
h2 { font-size: var(--font-heading); }
.body { padding: 0 20px 18px; overflow: auto; line-height: 1.6; overflow-wrap: anywhere; }
h3, footer span { color: var(--muted); font-size: var(--font-small); }
h3 { margin: 14px 0 4px; }
pre { white-space: pre-wrap; background: var(--field); border-radius: 8px; padding: 12px; }
.impact { color: var(--warning); }
footer { border-top: 1px solid var(--border); }
</style>
