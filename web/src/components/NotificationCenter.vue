<script setup lang="ts">
import { onMounted, ref, useTemplateRef } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { Bell, RefreshCw, X } from '@lucide/vue'
import QueryResult from './QueryResult.vue'
import { useQueryHistory } from '../useQueryHistory'

const props = defineProps<{ busy: boolean; embedded?: boolean }>()
interface RecordItem {
  id: string; source_task: string; repository: string; target_id: string; updated: number
  trigger_at?: string; timezone?: string; body?: string; state: string; status: string; receipt: string; evidence: string
}
interface Center {
  targets: { id: string; label: string; verification?: string }[]; records: RecordItem[]; enabled: boolean; catchup: boolean
}
const modal = useTemplateRef('modal')
const center = ref<Center>()
const { selected, load, back, id, error: taskError } = useQueryHistory()
const error = ref('')
const working = ref(false)
const settings = ref(false)
const target = ref('')
const label = ref('')
const hook = ref('')
const secret = ref('')
function clear() {
  target.value = label.value = hook.value = secret.value = ''
  back()
}
function close() {
  // 原生 close 事件异步派发，快速重新打开时不能保留上次输入。
  clear()
  modal.value?.close()
}

async function update(operation = 'list', fields = {}) {
  if (working.value) return
  working.value = true
  error.value = ''
  try {
    center.value = await invoke<Center>('notifications', { request: { operation, ...fields } })
    if (operation === 'save') clear()
  } catch (reason) {
    error.value = String(reason)
  } finally {
    working.value = false
  }
}
onMounted(() => { if (props.embedded) void update() })
function verification(state?: string) {
  if (state === 'delivered') return '已验证本机投递'
  if (state === 'accepted') return '飞书接口已接受，群内实收待核对'
  return '已登记，待验证'
}
function open() {
  settings.value = !!props.embedded
  modal.value?.showModal()
  void update()
}
</script>

<template>
  <section v-if="embedded">
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-for="item in center?.targets" :key="item.id">{{ item.label }} · {{ item.id }} · {{ verification(item.verification) }}</p>
    <button class="secondary" @click="open">管理通知渠道与回执</button>
  </section>
  <button v-else class="icon-button" title="通知中心" aria-label="通知中心" @click="open"><Bell :size="17" /></button>
  <dialog ref="modal" aria-label="通知中心" @cancel="clear">
    <header>
      <strong>通知中心</strong>
      <button v-if="id" class="secondary" @click="back">返回</button>
      <template v-else>
        <button :aria-pressed="!settings" @click="settings = false">投递记录</button>
        <button :aria-pressed="settings" @click="settings = true">通知设置</button>
        <button class="icon-button" aria-label="刷新通知" :disabled="working" @click="update()"><RefreshCw :size="15" /></button>
      </template>
      <button class="icon-button trailing" aria-label="关闭" @click="close"><X :size="17" /></button>
    </header>
    <p v-if="error || taskError" class="error-text" role="alert">{{ error || taskError }}</p>
    <div v-if="id"><QueryResult v-if="selected" :task="selected" replay /></div>
    <template v-else-if="center">
      <fieldset v-if="settings" :disabled="busy || working">
        <h3>后台提醒</h3>
        <p>开启后，仅在有待发送提醒时运行独立的本机执行器。退出应用后仍会投递，关机期间暂停，下次启动应用时恢复。关闭将使待发提醒失效，需要重新审批。</p>
        <label><input type="checkbox" :checked="center.enabled" @change="update('preferences', { enabled: !center.enabled, catchup: center.catchup })" />允许退出后继续执行提醒</label>
        <label><input type="checkbox" :checked="center.catchup" @change="update('preferences', { enabled: center.enabled, catchup: !center.catchup })" />新提醒延误 24 小时内补发（默认延误超过 60 秒标记错过）</label>
        <h3>已登记目标</h3>
        <p v-for="t in center.targets" :key="t.id">{{ t.label }} · <code>{{ t.id }}</code> · {{ verification(t.verification) }}
          <button v-if="t.id !== 'desktop'" class="secondary" @click="update('remove', { target_id: t.id })">移除并停止待发提醒</button>
        </p>
        <form autocomplete="off" @submit.prevent="update('save', { target_id: target, label, hook, key: secret })">
          <h3>登记飞书群机器人</h3>
          <p>仅使用获得授权的群。地址和签名密钥由 Windows 加密保存在本机。更新同名 ID 会使原待发提醒失效。</p>
          <input v-model.trim="target" placeholder="目标 ID，例如 team" aria-label="目标 ID" required maxlength="40" />
          <input v-model.trim="label" placeholder="群名称" aria-label="群名称" required maxlength="60" />
          <input v-model.trim="hook" type="password" autocomplete="new-password" aria-label="飞书地址" placeholder="飞书 Webhook 地址" required />
          <input v-model.trim="secret" type="password" autocomplete="new-password" aria-label="签名密钥" placeholder="签名密钥（可选）" />
          <button class="primary" type="submit">保存目标</button>
        </form>
      </fieldset>
      <section v-else>
        <p>{{ center.enabled ? '已允许退出后执行提醒' : '后台提醒已关闭' }} · 最近 200 条记录</p>
        <p v-if="!center.records.length">还没有通知。绑定仓库，切换至完整模式，输入「发送消息到 desktop，内容为检查测试结果」。核对正文并批准后，可在这里查看。</p>
        <article v-for="r in center.records" :key="r.id">
          <strong>{{ r.status }}</strong> · {{ r.target_id }} · {{ r.repository }}
          <p>{{ new Date(r.updated * 1000).toLocaleString() }} · ID {{ r.id }}</p>
          <p v-if="r.trigger_at">计划时间 {{ r.trigger_at }} · {{ r.timezone }}</p>
          <pre v-if="r.body || r.evidence">{{ r.body || r.evidence }}</pre>
          <p v-if="r.receipt">回执 {{ r.receipt }}</p>
          <p v-if="r.state === 'pending'">在当前仓库输入「取消提醒 {{ r.target_id }} {{ r.id }}」并审批。</p>
          <button class="secondary" @click="load(r.source_task)">查看来源任务与证据</button>
        </article>
      </section>
    </template>
  </dialog>
</template>

<style scoped>
dialog { width: min(650px, 94vw); height: min(680px, 85dvh); color: var(--text); background: var(--dialog); border: 1px solid var(--border); border-radius: 16px; padding: 0 20px 20px; overflow-wrap: anywhere; }
dialog::backdrop { background: var(--scrim); }
header { display: flex; align-items: center; gap: 10px; position: sticky; top: 0; background: var(--dialog); padding: 14px 0; border-bottom: 1px solid var(--border); }
header button { font-size: var(--font-small); }
button[aria-pressed=true] { color: var(--accent); }
fieldset { min-width: 0; padding: 0; border: none; }
label, form input { display: block; margin-block: 10px; }
form input { width: 100%; padding: 9px; background: var(--field); color: var(--text); border: 1px solid var(--control-border); border-radius: 8px; }
h3 { margin-top: 18px; }
p { color: var(--muted); line-height: 1.6; font-size: var(--font-small); margin: 8px 0; }
article { padding: 14px 0; border-top: 1px solid var(--border); }
pre { white-space: pre-wrap; background: var(--field); padding: 12px; border-radius: 8px; }
</style>
