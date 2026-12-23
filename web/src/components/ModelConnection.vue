<script setup lang="ts">
import { LoaderCircle, PlugZap } from '@lucide/vue'
import { messages, type ModelCheck } from '../connections'

defineProps<{ state: ModelCheck; disabled?: boolean }>()
defineEmits<{ check: [] }>()
const labels = { service: '服务可达', reply: '模型回复', tools: '工具调用' }
</script>

<template>
  <div class="probe">
    <div class="intro">
      <button class="secondary" type="button" :disabled="disabled || state.running" @click="$emit('check')">
        <LoaderCircle v-if="state.running" class="spin" :size="14" /><PlugZap v-else :size="14" />
        {{ state.running ? '检测中…' : '检查连接' }}
      </button>
      <small>最多两次模型请求，可能产生费用。不会访问仓库。</small>
    </div>
    <div role="status" aria-live="polite">
      <small v-if="state.running">正在验证服务、模型回复和临时工具调用…</small>
      <template v-else-if="state.last">
        <small>上次检测 · {{ state.last.at }} · {{ state.last.elapsed }} ms</small>
        <div v-if="state.last.error" class="error-text">{{ state.last.error }}</div>
        <div v-else-if="state.last.value" class="steps">
          <div v-for="(label, key) in labels" :key="key" class="step" :class="state.last.value[key]">
            {{ label }}<b>{{ messages[state.last.value[key]] }}</b>
          </div>
        </div>
      </template>
      <small v-else>尚未检测</small>
    </div>
  </div>
</template>

<style scoped>
.probe { margin-top: 10px; border-top: 1px solid var(--hover); padding-top: 12px; font-size: var(--font-small); }
.intro, .steps { display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; }
small { font-size: var(--font-caption); color: var(--muted); }
.secondary { height: 30px; padding: 0 12px; }
[role=status] { margin-top: 6px; }
.steps { margin-top: 8px; align-items: stretch; gap: 6px; }
.step { background: var(--hover); border-radius: 8px; flex: 1 1 120px; padding: 8px 10px; }
b { display: block; font-weight: 500; color: var(--danger); }
.ok b { color: var(--green); }
.pending b { color: var(--muted); }
</style>
