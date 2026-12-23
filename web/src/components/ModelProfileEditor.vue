<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, useTemplateRef, watch } from 'vue'
import { invoke } from '@tauri-apps/api/core'
import { ChevronRight, Globe, LoaderCircle, RefreshCw } from '@lucide/vue'
import { compatibleThinking, generationControls, thinkingConflict, thinkingLabels, thinkingLevels, type Generation } from '../thinking'
import { endpoint, fieldsFor, prepareDraft, retainsKey, type ModelSettings, type Profile } from '../useModelSettings'

import { checkModel, forgetCheck, modelCheck, newModelCheck } from '../connections'
import ModelConnection from './ModelConnection.vue'

const props = defineProps<{ settings: ModelSettings; profile: Profile | null }>()
const emit = defineEmits<{ back: [] }>()
const fields = reactive(fieldsFor(props.profile))
const password = useTemplateRef('password')
const probe = newModelCheck()
if (props.profile) probe.last = modelCheck(props.profile.id).last
watch(fields, () => { probe.last = undefined }, { flush: 'sync' })

function check() {
  error.value = ''
  props.settings.error = ''
  const draft = prepareDraft(props.profile, fields, password.value?.value ?? '', 'check')
  void checkModel(probe, draft)
}
const ids = ref<string[]>([])
const loading = ref(false)
const error = ref('')
const destination = computed(() => endpoint(fields.baseUrl))
const keepKey = computed(() => retainsKey(props.profile, fields.baseUrl))
const supported = computed(() => thinkingLevels(fields.model))
const levels = computed(() => supported.value.filter(level => fields.capabilities.levels.includes(level)))
const tools = { supported: '支持工具调用', defaultOnly: '仅跟随模型默认时支持', unsupported: '不支持工具调用' }
const controls = computed(() => generationControls(fields.model, fields.thinking, fields.capabilities))
const advanced = useTemplateRef('advanced')
const customCount = computed(() => controls.value.filter(({ key }) => fields.generation[key] != null).length)
const conflict = computed(() => thinkingConflict(fields.model, fields.thinking, fields.capabilities, fields.generation, false))

function readNumber(event: Event, key: keyof Generation) {
  const input = event.target as HTMLInputElement
  fields.generation[key] = input.value === '' ? null : input.valueAsNumber
}

function revealOptions(event: Event) {
  const section = event.currentTarget as HTMLDetailsElement
  if (section.open) section.scrollIntoView({ block: 'nearest' })
}

function resetList() {
  probe.last = undefined
  ids.value = []
  error.value = ''
  props.settings.error = ''
}

function forgetKey() {
  if (password.value) password.value.value = ''
}

watch(() => fields.baseUrl, () => {
  forgetKey()
  resetList()
}, { flush: 'sync' })
watch(supported, available => {
  // 更换模型系列时重新提供其可用档位。编辑同系列的 ID 保留用户收窄的范围。
  fields.capabilities.levels = [...available]
})
watch([levels, () => fields.capabilities.canDisable], () => {
  fields.thinking = compatibleThinking(fields.model, fields.thinking, fields.capabilities)
})
watch(conflict, message => {
  if (message && advanced.value) advanced.value.open = true
}, { flush: 'post' })
onBeforeUnmount(forgetKey)

async function submit(action: 'list' | 'save') {
  if (loading.value || props.settings.busy || probe.running) return
  error.value = ''
  props.settings.error = ''
  const draft = prepareDraft(props.profile, fields, password.value?.value ?? '', action)
  if (typeof draft === 'string') {
    error.value = draft
    return
  }
  if (action === 'save') {
    if (await props.settings.save(draft)) {
      const id = props.settings.selected?.id
      if (id) {
        forgetCheck(id)
        modelCheck(id).last = probe.last
      }
      emit('back')
    }
    return
  }
  loading.value = true
  try {
    ids.value = await invoke<string[]>('list_model_ids', { draft })
    if (!ids.value.length) error.value = '服务没有返回可选模型，请手动输入 ID。'
  } catch (reason) {
    error.value = typeof reason === 'string' ? reason : '无法读取模型列表，请手动输入 ID。'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <form autocomplete="off" @submit.prevent="submit('save')">
    <fieldset :disabled="settings.busy || loading || probe.running">
      <label>显示名
        <input v-model="fields.name" maxlength="80" placeholder="例如，日常开发" />
      </label>
      <label>接口类型
        <select v-model="fields.apiType"><option value="chat_completions">Chat Completions 兼容接口</option></select>
      </label>
      <label class="wide">服务地址 · Base URL
        <input v-model="fields.baseUrl" maxlength="2048" spellcheck="false" placeholder="https://api.example.com/v1" />
        <small v-if="destination" class="destination"><Globe :size="13" />连接到 {{ destination.host }}</small>
        <small v-else-if="fields.baseUrl" class="error-text">请使用 HTTPS 或本机 HTTP 地址，去掉账号、密码、查询参数和片段。</small>
        <small v-else>请包含服务要求的版本路径，例如 /v1。</small>
      </label>
      <label class="wide">API Key
        <input ref="password" type="password" maxlength="2560" autocomplete="off" spellcheck="false"
          :placeholder="keepKey ? '••••••••   已设置，留空保留原密钥' : '输入此服务的 API Key'" @input="resetList" />
        <small v-if="profile?.hasKey && !keepKey" class="rebind">服务地址已更改，需重新填写密钥。</small>
      </label>
      <div class="wide">
        <label for="model-id">模型 ID</label>
        <div class="model">
          <input id="model-id" v-model="fields.model" maxlength="256" spellcheck="false" placeholder="手动输入，或从服务获取" />
          <button type="button" class="secondary" @click="submit('list')">
            <LoaderCircle v-if="loading" class="spin" :size="14" /><RefreshCw v-else :size="14" />
            {{ loading ? '获取中…' : '获取列表' }}
          </button>
        </div>
        <select v-if="ids.length" v-model="fields.model" class="options" aria-label="从服务返回的模型中选择">
          <option v-if="!ids.includes(fields.model)" :value="fields.model" disabled>从 {{ ids.length }} 个模型中选择</option>
          <option v-for="id in ids" :key="id" :value="id">{{ id }}</option>
        </select>
      </div>
      <label>默认思考强度
        <select v-model="fields.thinking">
          <option value="default">跟随模型默认</option>
          <option v-if="fields.capabilities.canDisable" value="off">关闭思考</option>
          <option v-for="level in levels" :key="level" :value="level">{{ thinkingLabels[level] }}</option>
        </select>
        <small>可在输入框中为当前会话临时调整。</small>
      </label>
      <label>密钥保存方式
        <select v-model="fields.storage">
          <option value="session">仅本次使用</option>
          <option value="local">在本机保存</option>
        </select>
        <small>{{ fields.storage === 'session' ? '退出应用后需重新填写密钥。' : '交由 Windows 凭据管理器保管。' }}</small>
      </label>
      <div class="wide options-group">
        <details @toggle="revealOptions">
          <summary>
            <ChevronRight :size="15" />模型能力
            <small class="trailing">{{ levels.length }} 档 · {{ tools[fields.capabilities.tools] }}</small>
          </summary>
          <div class="section">
            <small class="wide">按服务商文档勾选此模型支持的选项。未勾选的档位会从默认设置和聊天滑杆中隐藏。</small>
            <div class="wide choices" role="group" aria-label="可用思考方式">
              <label class="check"><input type="checkbox" v-model="fields.capabilities.canDisable" />关闭思考</label>
              <label class="check" v-for="level in supported" :key="level">
                <input type="checkbox" v-model="fields.capabilities.levels" :value="level" />{{ thinkingLabels[level] }}
              </label>
            </div>
            <label>工具调用
              <select v-model="fields.capabilities.tools">
                <option v-for="(label, value) in tools" :key="value" :value="value">{{ label }}</option>
              </select>
              <small v-if="fields.capabilities.tools === 'unsupported'" class="rebind">此配置只能用于普通聊天。</small>
              <small v-else-if="fields.capabilities.tools === 'defaultOnly'">查询 PR 前需要切回「跟随模型默认」。</small>
            </label>
            <label class="check sampling">
              <input type="checkbox" v-model="fields.capabilities.sampling" />支持采样参数
            </label>
          </div>
        </details>
        <details ref="advanced" @toggle="revealOptions">
          <summary>
            <ChevronRight :size="15" />高级选项
            <small class="trailing" :class="{ rebind: conflict }">{{ conflict ? '请检查参数' : customCount ? customCount + ' 项已设置' : '使用默认值' }}</small>
          </summary>
          <div class="section">
            <div v-for="control in controls" :key="control.key" class="parameter" :class="{ wide: control.key === 'contextLength' }">
              <label :for="'generation-' + control.key">{{ control.label }}</label>
              <div class="number-input">
                <input :id="'generation-' + control.key" type="number"
                  :min="control.min" :max="control.max" :step="control.integer ? 1 : 'any'"
                  :value="fields.generation[control.key]" :disabled="!!control.blocked"
                  :placeholder="control.blocked ? '不可用' : control.key === 'timeoutSeconds' ? '默认 45' : '留空使用默认值'"
                  :aria-describedby="'hint-' + control.key" @input="readNumber($event, control.key)" />
                <button v-if="control.blocked && fields.generation[control.key] != null"
                  type="button" class="secondary" :aria-label="'清空' + control.label"
                  @click="fields.generation[control.key] = null">清空</button>
              </div>
              <small :id="'hint-' + control.key">
                {{ control.blocked || control.min + ' – ' + control.max }}
                <template v-if="control.key === 'contextLength'">。本地按 UTF-8 字节保守估算，超限时只移除完整的旧对话轮次。</template>
              </small>
            </div>
          </div>
        </details>
      </div>
      <ModelConnection class="wide" :state="probe" :disabled="!!conflict" @check="check" />
    </fieldset>
    <footer>
      <p v-if="conflict || error || settings.error" role="alert" class="error-text">{{ conflict || error || settings.error }}</p>
      <button type="button" class="secondary" :disabled="settings.busy" @click="emit('back')">取消</button>
      <button type="submit" class="primary" :disabled="settings.busy || loading || probe.running || !!conflict">保存并使用</button>
    </footer>
  </form>
</template>

<style scoped>
fieldset, .section { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 14px; padding: 0; border: 0; margin: 0; min-width: 0; }
label, .parameter { display: grid; align-content: start; font-size: var(--font-small); gap: 5px; min-width: 0; color: var(--secondary-text); }
.wide { grid-column: 1 / -1; }
input, select {
  font: inherit; font-size: var(--font-body); color: var(--strong); background: var(--field); border: 1px solid var(--control-border);
  border-radius: 8px; height: 36px; padding: 0 10px; width: 100%; min-width: 0;
}
input:focus, select:focus { outline: none; border-color: var(--focus); box-shadow: 0 0 0 3px var(--focus-halo); }
small { color: var(--muted); font-size: var(--font-caption); overflow-wrap: anywhere; }
.destination { display: flex; align-items: center; gap: 6px; color: var(--accent); }
.rebind { color: var(--warning); }
.model, .number-input { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.model input, .number-input input { flex: 1 1 8em; }
.model { margin-top: 5px; }
.model button { height: 36px; }
.options { margin-top: 8px; }
.options-group { border: 1px solid var(--border); border-radius: 10px; background: var(--panel); }
details, fieldset :is(input, select, button, summary) { scroll-margin-bottom: 75px; }
details + details { border-top: 1px solid var(--border); }
summary { display: flex; gap: 6px; align-items: center; padding: 8px 12px; font-size: var(--font-small); font-weight: 500; }
summary:hover { color: var(--accent); }
summary:focus-visible { outline-offset: -2px; }
summary svg { color: var(--muted); }
details[open] summary svg { transform: rotate(90deg); }
.section { padding: 4px 14px 14px; }
.choices { display: flex; flex-wrap: wrap; gap: 8px 16px; }
.check { display: flex; gap: 6px; align-items: center; cursor: pointer; min-height: 24px; }
.check input { width: 15px; height: 15px; margin: 0; accent-color: var(--primary); cursor: pointer; }
.sampling { align-self: start; margin-top: 32px; }
.parameter input:disabled { background: var(--panel); color: var(--muted); }
footer {
  position: sticky; bottom: -22px; display: flex; flex-wrap: wrap; align-items: center;
  gap: 10px; justify-content: end; padding: 10px 0 14px; margin-bottom: -14px; background: var(--dialog);
}
footer p { margin: 0 auto 0 0; flex: 1 1 230px; }
@media (max-width: 730px) {
  footer { bottom: -16px; }
}
@media (max-width: 700px) {
  fieldset, .section { grid-template-columns: minmax(0, 1fr); }
  .sampling { margin: 0; }
  summary .trailing { display: none; }
}
@media (max-height: 480px), (max-width: 420px) {
  footer { position: static; }
}
</style>
