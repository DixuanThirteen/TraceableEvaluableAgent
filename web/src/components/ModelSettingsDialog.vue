<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useTemplateRef } from 'vue'
import { Bell, Check, Database, GitBranch, HardDrive, Info, Palette, Pencil, Plus, SlidersHorizontal, Trash2, X } from '@lucide/vue'
import NotificationCenter from './NotificationCenter.vue'
import LocalDataSettings from './LocalDataSettings.vue'
import AboutSettings from './AboutSettings.vue'
import AppearanceSettings from './AppearanceSettings.vue'
import { checkSaved, modelCheck, forgetCheck } from '../connections'
import ModelConnection from './ModelConnection.vue'
import GithubSettings from './GithubSettings.vue'
import { endpoint, type ModelSettings, type Profile } from '../useModelSettings'
import ModelProfileEditor from './ModelProfileEditor.vue'

const props = defineProps<{ settings: ModelSettings; activeTask?: boolean }>()
defineEmits<{ close: []; dataChanged: [removed: string[]] }>()
const dataBusy = ref(false)
const dialog = useTemplateRef('dialog')
const tabs = [
  { id: 'models', title: '模型配置', icon: SlidersHorizontal },
  { id: 'appearance', title: '外观', icon: Palette },
  { id: 'github', title: 'GitHub', icon: GitBranch },
  { id: 'vector', title: '向量检索', icon: Database },
  { id: 'notify', title: '通知服务', icon: Bell },
  { id: 'storage', title: '本地数据', icon: HardDrive },
  { id: 'about', title: '关于', icon: Info },
] as const
type Category = typeof tabs[number]['id']
const category = ref<Category>('models')
const openedAbout = ref(false)
const modelPanel = useTemplateRef('modelPanel')
let opener: string | undefined
const data = computed(() => props.settings.data)
const editing = ref(false)
const target = ref<Profile | null>(null)
const action = ref<'clear' | 'remove'>()
const heading = computed(() => {
  if (category.value !== 'models') return tabs.find(tab => tab.id === category.value)?.title
  if (editing.value) return target.value ? '编辑模型配置' : '新增模型配置'
  return '模型配置'
})

function selectCategory(next: Category) {
  if (dataBusy.value) return
  category.value = next
  dialog.value?.querySelector<HTMLButtonElement>('#' + next + '-tab')?.focus()
  if (next === 'about') openedAbout.value = true
}

function navigateTabs(event: KeyboardEvent) {
  if (event.key === 'Home') selectCategory('models')
  else if (event.key === 'End') selectCategory('about')
  else if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
    const index = tabs.findIndex(tab => tab.id === category.value)
    selectCategory(tabs[(index + (event.key === 'ArrowUp' ? -1 : 1) + tabs.length) % tabs.length]!.id)
  } else return
  event.preventDefault()
}

function focusPanel(selector?: string) {
  void nextTick(() => {
    if (category.value !== 'models' || !modelPanel.value) return
    const panel = modelPanel.value
    const element = selector ? panel.querySelector<HTMLElement>(selector) : null
    const control = element ?? panel.querySelector<HTMLElement>('.toolbar .primary')
    control?.focus()
  })
}

function reset() {
  props.settings.error = ''
  editing.value = false
  target.value = null
  action.value = undefined
  focusPanel(opener)
}

function edit(profile: Profile | null) {
  props.settings.error = ''
  opener = profile ? '[data-edit="' + profile.id + '"]' : undefined
  target.value = profile
  editing.value = true
  focusPanel('input')
}

function confirm(profile: Profile, operation: 'clear' | 'remove') {
  props.settings.error = ''
  opener = '[data-' + operation + '="' + profile.id + '"]'
  target.value = profile
  action.value = operation
  focusPanel('footer button')
}

function cancel(event: Event) {
  if (props.settings.busy || dataBusy.value) event.preventDefault()
  else if (category.value === 'models' && (editing.value || action.value)) {
    event.preventDefault()
    reset()
  }
}

async function apply() {
  if (!target.value || !action.value) return
  const id = target.value.id
  if (await props.settings[action.value](id)) {
    forgetCheck(id)
    reset()
  }
}

onMounted(async () => {
  dialog.value?.showModal()
  selectCategory('models')
  // 其他实例或 Windows 凭据管理器可能已更改当前配置。
  if (await props.settings.load() && data.value?.source === 'missing' && !data.value.profiles.length) edit(null)
})
</script>

<template>
  <dialog ref="dialog" aria-label="设置" @close="$emit('close')" @cancel="cancel">
    <div class="settings-rail">
      <h2>设置</h2>
      <div class="categories" role="tablist" aria-label="设置分类" aria-orientation="vertical" @keydown="navigateTabs">
        <button v-for="tab in tabs" :key="tab.id" :id="tab.id + '-tab'" role="tab" :aria-controls="tab.id + '-panel'"
          :aria-selected="category === tab.id" :tabindex="category === tab.id ? 0 : -1" @click="selectCategory(tab.id)">
          <component :is="tab.icon" :size="16" />{{ tab.title }}
        </button>
      </div>
    </div>
    <header>
      <h3>{{ heading }}</h3>
      <button class="icon-button trailing" aria-label="关闭设置" :disabled="settings.busy || dataBusy" @click="dialog?.close()"><X :size="18" /></button>
    </header>
    <!-- 切换时保留未提交的表单。窗口关闭时编辑器随之卸载，并清空密码框。 -->
    <div ref="modelPanel" class="body" id="models-panel" role="tabpanel" aria-labelledby="models-tab" :inert="category !== 'models'">
      <ModelProfileEditor v-if="editing" :profile="target" :settings="settings" @back="reset" />
      <template v-else-if="target && action">
        <p>{{ action === 'clear' ? '清除' : '删除' }}「{{ target.name }}」{{ action === 'clear' ? '的密钥' : '及其密钥' }}？</p>
        <p class="muted">{{ action === 'clear' ? '其他设置会保留，重新填写密钥后才能再次使用此配置。' : '此操作无法撤销，已有会话和查询记录会保留。' }}</p>
        <p v-if="action === 'remove' && target.id === data?.selectedId && data.environment" class="muted">
          后续消息将使用{{ settings.environmentLabel }}中的 {{ data.environment.model }}（{{ endpoint(data.environment.baseUrl)?.host }}）。
        </p>
        <footer>
          <button class="secondary" :disabled="settings.busy" @click="reset">取消</button>
          <button class="secondary danger" :disabled="settings.busy" @click="apply">{{ action === 'clear' ? '确认清除' : '确认删除' }}</button>
        </footer>
      </template>
      <template v-else-if="data">
        <div class="toolbar">
          <p class="muted">聊天和 仓库查询共用设置，切换后从下一条消息生效。</p>
          <button class="primary trailing" :disabled="settings.busy" @click="edit(null)"><Plus :size="15" />新增配置</button>
        </div>
        <section v-for="profile in data.profiles" :key="profile.id" :class="{ chosen: profile.id === data.selectedId }">
          <div class="name">
            <strong>{{ profile.name }}</strong>
            <span v-if="profile.id === data.selectedId" :class="profile.hasKey ? 'active' : 'missing'">
              <Check v-if="profile.hasKey" :size="14" />{{ profile.hasKey ? '使用中' : '已选中 · 暂不可用' }}
            </span>
          </div>
          <p class="model">{{ profile.model }} · {{ endpoint(profile.baseUrl)?.host }}</p>
          <div class="actions">
            <small :class="profile.hasKey ? 'muted' : 'missing'">
              {{ profile.keyError || (!profile.hasKey ? '未设置密钥' : profile.storage === 'local' ? '密钥已存于本机' : '密钥仅本次使用') }}
            </small>
            <button v-if="profile.hasKey" class="clear" :data-clear="profile.id" :disabled="settings.busy" @click="confirm(profile, 'clear')">清除密钥</button>
            <button class="secondary trailing" :data-edit="profile.id" :disabled="settings.busy" @click="edit(profile)">
              <Pencil :size="13" />{{ profile.hasKey || profile.keyError ? '编辑' : '填写密钥' }}
            </button>
            <button v-if="profile.hasKey && profile.id !== data.selectedId" class="secondary"
              :disabled="settings.busy" @click="settings.select(profile.id)">使用</button>
            <button class="icon-button danger" :data-remove="profile.id" :aria-label="'删除配置 ' + profile.name" title="删除配置"
              :disabled="settings.busy" @click="confirm(profile, 'remove')"><Trash2 :size="15" /></button>
          </div>
          <ModelConnection v-if="profile.hasKey" :state="modelCheck(profile.id)" :disabled="settings.busy" @check="checkSaved(profile)" />
        </section>
        <section v-if="data.environment" :class="{ chosen: data.source === 'environment' }">
          <div class="name">
            <strong>{{ settings.environmentLabel }}</strong>
            <span v-if="data.source === 'environment'" class="active"><Check :size="14" />使用中</span>
            <button v-else class="secondary trailing" :disabled="settings.busy" @click="settings.select(null)">使用</button>
          </div>
          <p class="model">{{ data.environment.model }} · {{ endpoint(data.environment.baseUrl)?.host }}</p>
          <small class="muted">未选用其他配置时，使用启动时从{{ settings.environmentLabel }}读取的地址、密钥和模型。</small>
          <ModelConnection :state="modelCheck()" :disabled="settings.busy" @check="checkSaved()" />
        </section>
        <p v-else-if="!data.profiles.length" class="notice">还没有配置。添加模型后即可发送消息。</p>
      </template>
      <p v-else-if="settings.busy" class="muted" role="status">读取模型设置中…</p>
      <p v-if="settings.error && !editing" role="alert" class="error-text">{{ settings.error }}</p>
      <button v-if="!data && !settings.busy" class="secondary" @click="settings.load()">重试</button>
    </div>
    <div class="body" id="appearance-panel" role="tabpanel" aria-labelledby="appearance-tab" :inert="category !== 'appearance'">
      <AppearanceSettings />
    </div>
    <div class="body" id="github-panel" role="tabpanel" aria-labelledby="github-tab" :inert="category !== 'github'">
      <GithubSettings />
    </div>
    <div class="body" id="vector-panel" role="tabpanel" aria-labelledby="vector-tab" :inert="category !== 'vector'" tabindex="0">
      <p class="muted">向量检索尚未接入。模型和索引将独立配置。</p>
      <section>向量模型<p class="model">未配置</p></section>
      <section>索引状态<p class="model">未建立</p></section>
    </div>
    <div class="body" id="notify-panel" role="tabpanel" aria-labelledby="notify-tab" :inert="category !== 'notify'" tabindex="0">
      <p class="muted">发送前须核对正文、来源和目标。飞书接口回执无法证明群内实收。</p>
      <NotificationCenter v-if="category === 'notify'" embedded :busy="!!activeTask" />
    </div>
    <div class="body" id="storage-panel" role="tabpanel" aria-labelledby="storage-tab" :inert="category !== 'storage'">
      <LocalDataSettings v-if="category === 'storage'" :active-task="!!activeTask"
        @busy="dataBusy = $event" @changed="$emit('dataChanged', $event)" />
    </div>
    <div class="body" id="about-panel" role="tabpanel" aria-labelledby="about-tab" :inert="category !== 'about'">
      <AboutSettings v-if="openedAbout" />
    </div>
  </dialog>
</template>

<style scoped>
dialog {
  --heading-height: 64px;
  width: min(810px, 94vw); height: min(630px, 90dvh); border: 1px solid var(--border); padding: 0; border-radius: 16px;
  overflow: hidden;
  color: var(--text); background: var(--dialog); box-shadow: 0 24px 64px var(--shadow); overflow-wrap: anywhere;
}
dialog[open] {
  display: grid;
  grid-template: var(--heading-height) minmax(0, 1fr) / clamp(146px, 23vw, 184px) minmax(0, 1fr);
}
dialog::backdrop { background: var(--scrim); }
header, footer, .toolbar, .name, .actions, span { display: flex; align-items: center; gap: 10px; }
.settings-rail {
  grid-area: 1 / 1 / -1 / 2; overflow-y: auto; padding: 0 12px 12px;
  background: var(--rail); border-right: 1px solid var(--border);
}
h2 { display: flex; align-items: center; height: var(--heading-height); padding: 0 10px; font-size: var(--font-heading); }
.categories { display: grid; gap: 4px; }
.categories button {
  justify-content: flex-start; gap: 8px; min-height: max(38px, calc(20px + 2 * var(--row-space))); border-radius: 8px; padding: 0 10px; white-space: normal;
  font-size: var(--font-body); color: var(--secondary-text);
}
.categories button:hover { background: var(--button-hover); color: var(--strong); }
.categories button[aria-selected="true"] { color: var(--strong); background: var(--selected); font-weight: 500; }
header { grid-area: 1 / 2; padding: 0 20px 0 26px; border-bottom: 1px solid var(--border); }
h3 { margin: 0; font-size: var(--font-heading); font-weight: 600; }
.body { grid-area: 2 / 2; overflow-y: auto; min-width: 0; padding: 22px 26px; }
.body[inert] { display: none; }
.name, .toolbar, footer { flex-wrap: wrap; }
.settings-rail button[aria-selected=true] { box-shadow: inset 3px 0 var(--focus); }
.muted, .model { font-size: var(--font-small); line-height: 1.65; }
p + p, .error-text { margin-block: 10px; }
section { padding: var(--space); margin-top: var(--row-space); background: var(--card); border: 1px solid var(--border); border-radius: 11px; }
.chosen { border-color: var(--tint-border); background: var(--tint); }
span, small.muted, small.missing, .clear { font-size: var(--font-caption); }
span { gap: 4px; white-space: nowrap; }
.active { color: var(--green); }
.missing { color: var(--warning); }
.model { margin: 5px 0 8px; color: var(--secondary-text); }
.actions { gap: 8px; flex-wrap: wrap; }
.clear { color: var(--accent); padding: 4px; }
.clear:hover { text-decoration: underline; }
section .secondary { height: 29px; padding: 0 10px; }
footer { justify-content: end; margin-top: 22px; }
.secondary.danger, .icon-button.danger:hover { color: var(--danger); }
@media (max-width: 730px) {
  .body { padding: 16px; }
  header { padding: 0 12px 0 16px; }
}
@media (max-width: 560px) {
  dialog { --heading-height: 56px; }
  dialog[open] { grid-template-columns: clamp(74px, 4.5rem, 94px) minmax(0, 1fr); }
  .body { padding: 12px; }
  .name span { white-space: normal; }
  section { padding: 10px; }
  .actions .trailing { margin-left: 0; }
  .settings-rail { padding-inline: 6px; }
  h2 { justify-content: center; padding: 0; }
  .categories button { flex-direction: column; padding: 8px 0; gap: 4px; font-size: var(--font-caption); }
}
@media (max-width: 420px) {
  h3 { font-size: var(--font-body); }
  .body { padding: 8px; }
  .toolbar .primary { margin-left: 0; }
  .actions button { white-space: normal; height: auto; min-height: 30px; }
  .settings-rail { padding-inline: 3px; }
  .name span { flex-wrap: wrap; }
  section { padding: 7px; }
}
</style>
