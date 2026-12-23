<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { Check, ChevronDown, ChevronRight, RotateCcw } from '@lucide/vue'
import {
  defaultCapabilities, thinkingConflict, thinkingLabels, thinkingScale,
  type Capabilities, type Generation, type Thinking,
} from '../thinking'

const props = defineProps<{
  model: string; value: Thinking; disabled: boolean
  capabilities?: Capabilities; generation?: Generation; withTools?: boolean
}>()
const emit = defineEmits<{ select: [value: Thinking]; configure: []; confirm: [] }>()
const trigger = useTemplateRef('trigger')
const slider = useTemplateRef('slider')
const menu = useTemplateRef('menu')
const expanded = ref(false)
const capabilities = computed(() => props.capabilities ?? defaultCapabilities(props.model))
function blocked(value: Thinking) {
  return thinkingConflict(props.model, value, capabilities.value, props.generation ?? {}, !!props.withTools)
}
const levels = computed(() => capabilities.value.levels.filter(level => !blocked(level)))
const scale = computed(() => thinkingScale(props.model, props.value, levels.value))
const label = computed(() => props.value === 'default' || props.value === 'off' ? scale.value.label : thinkingLabels[props.value])
const defaultBlocked = computed(() => blocked('default'))
const offBlocked = computed(() => blocked('off'))
const limitation = computed(() => {
  if (props.withTools && capabilities.value.tools !== 'supported') return blocked('high')
  if (defaultBlocked.value) return defaultBlocked.value
  if (capabilities.value.canDisable && offBlocked.value) return offBlocked.value
  return !levels.value.length && !capabilities.value.canDisable ? '模型配置仅允许使用默认模式。' : ''
})
const description = computed(() => props.value === 'default' ? '跟随模型默认' : label.value)
let original = props.value
let previous: HTMLElement | null = null

function toggle() {
  expanded.value = !!menu.value?.matches(':popover-open')
  if (expanded.value) {
    previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    original = props.value
    focusControl()
  }
}

function focusControl() {
  const active = slider.value ?? menu.value?.querySelector<HTMLButtonElement>('.modes button')
    ?? menu.value?.querySelector<HTMLButtonElement>('.model')
  active?.focus({ preventScroll: true })
}

function slide() {
  if (!slider.value) return
  const level = scale.value.levels[slider.value.valueAsNumber]
  if (level !== props.value) emit('select', level)
}

function choose(value: Thinking) {
  emit('select', value)
  focusControl()
}

function configure() {
  menu.value?.hidePopover()
  trigger.value?.focus()
  emit('configure')
}

function cancel() {
  emit('select', original)
  menu.value?.hidePopover()
  const target = previous?.isConnected && previous !== document.body ? previous : trigger.value
  target?.focus({ preventScroll: true })
}

function confirm() {
  menu.value?.hidePopover()
  emit('confirm')
}

function shortcut(event: KeyboardEvent) {
  if ((event.code !== 'KeyM' && event.key.toLowerCase() !== 'm') ||
      !event.ctrlKey || !event.shiftKey || event.altKey || event.metaKey ||
      event.isComposing || event.repeat || props.disabled || trigger.value?.closest('[inert]') ||
      document.querySelector(':modal')) return
  event.preventDefault()
  menu.value?.togglePopover()
}

onMounted(() => window.addEventListener('keydown', shortcut, true))
onBeforeUnmount(() => window.removeEventListener('keydown', shortcut, true))
watch(() => [props.model, props.disabled], () => menu.value?.hidePopover())
</script>

<template>
  <div class="picker">
    <button ref="trigger" type="button" class="trigger" :disabled="disabled"
      aria-haspopup="dialog" :aria-expanded="expanded" aria-keyshortcuts="Control+Shift+M"
      :aria-label="model + '，思考强度 ' + description + '，选择思考强度'"
      popovertarget="thinking-menu" @keydown.down.prevent="menu?.showPopover()"
      @keydown.up.prevent="menu?.showPopover()">
      <span class="model-name">{{ model }}</span>
      <span class="level" :data-level="value">{{ label }}</span>
      <ChevronDown :size="14" />
    </button>
    <div class="hint" aria-hidden="true">选择思考强度 <kbd>Ctrl+Shift+M</kbd></div>
    <div ref="menu" id="thinking-menu" popover="auto" role="dialog" aria-label="当前会话的思考强度"
      @toggle="toggle" @keydown.esc.stop.prevent="cancel">
      <header>
        <strong class="level" :data-level="value" :title="description">{{ label }}</strong>
        <button class="reset" type="button" :title="defaultBlocked || '跟随模型默认'" aria-label="跟随模型默认"
          :disabled="value === 'default' || !!defaultBlocked" @click="choose('default')"><RotateCcw :size="14" /></button>
      </header>
      <button class="model" type="button" :title="'打开模型配置 · ' + model" @click="configure">
        <span class="model-name">{{ model }}</span><ChevronRight :size="12" />
      </button>
      <div v-if="scale.levels.length > 1" class="range" :class="{ off: value === 'off' }"
        :style="{ '--progress': scale.position / (scale.levels.length - 1) }">
        <div class="track" aria-hidden="true">
          <span class="fill"></span>
          <span class="stops"><i v-for="level in scale.levels" :key="level" /></span>
        </div>
        <input ref="slider" type="range" min="0" :max="scale.levels.length - 1" step="1"
          :value="scale.position" aria-label="思考强度" :aria-valuetext="description"
          @input="slide" @click="slide" @keydown.enter.prevent="confirm" />
      </div>
      <div v-if="!offBlocked || scale.levels.length === 1" class="modes">
        <button v-if="scale.levels.length === 1" type="button" :aria-pressed="value === scale.levels[0]"
          @click="choose(scale.levels[0])">{{ thinkingLabels[scale.levels[0]] }}
          <Check v-if="value === scale.levels[0]" :size="14" />
        </button>
        <button v-if="!offBlocked" type="button" :aria-pressed="value === 'off'" @click="choose('off')">
          关闭思考<Check v-if="value === 'off'" :size="14" />
        </button>
      </div>
      <p v-if="limitation" class="limitation">{{ limitation }}</p>
    </div>
  </div>
</template>

<style scoped>
.picker { margin-left: auto; position: relative; min-width: 0; max-width: 65%; }
.trigger {
  height: 30px; width: 100%; padding: 0 7px 0 10px; gap: 7px; background: var(--hover);
  color: var(--text); font-size: var(--font-small); border-radius: 8px; anchor-name: --thinking;
}
.model-name { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.level { color: var(--purple); font-weight: 600; }
.level[data-level="low"], .level[data-level="medium"] { color: var(--accent); }
.level[data-level="max"], .level[data-level="ultra"] { color: var(--violet); }
.level[data-level="default"], .trigger svg { color: var(--muted); }
.trigger:hover, .trigger[aria-expanded="true"] { background: var(--hover); }
.trigger[aria-expanded="true"] svg { transform: rotate(180deg); }
.hint {
  position: absolute; right: 0; bottom: calc(100% + 8px); pointer-events: none;
  display: flex; align-items: center; gap: 8px; padding: 5px 8px; white-space: nowrap;
  font-size: var(--font-caption); color: var(--strong); border: 1px solid var(--control-border); border-radius: 8px;
  box-shadow: 0 4px 12px var(--shadow-soft); background: var(--button-hover); visibility: hidden;
}
kbd { font: inherit; background: var(--hover); padding: 0 5px; border-radius: 4px; }
.trigger[aria-expanded="false"]:enabled:is(:hover, :focus-visible) + .hint {
  visibility: visible; transition: visibility 0s .38s;
}
#thinking-menu {
  position: fixed; position-anchor: --thinking; inset: auto; margin: 0;
  right: anchor(right); bottom: calc(anchor(top) + 8px);
  width: min(220px, 100vw - 72px); max-height: calc(100dvh - 90px); overflow: auto;
  background: var(--popover); border: 1px solid var(--border); border-radius: 16px;
  padding: 5px 12px 12px; color: var(--text); box-shadow: 0 8px 28px var(--shadow);
}
header { position: relative; display: flex; align-items: center; justify-content: center; min-height: max(22px, 1.5rem); }
header .level { font-size: var(--font-small); }
.reset { position: absolute; right: -7px; width: 26px; height: 26px; color: var(--muted); border-radius: 50%; }
.model {
  margin: 0 auto; gap: 1px; min-height: 1.5em; max-width: 90%; padding-inline: 6px;
  font-size: var(--font-caption); color: var(--secondary-text); font-weight: 500;
}
.model svg { opacity: .6; }
.reset:enabled:hover, .model:hover { color: var(--strong); background: var(--hover); }
.range { position: relative; margin-top: 10px; height: 28px; }
.range.off .track { opacity: .65; }
.range.off .fill { display: none; }
.range.off input:not(:focus-visible)::-webkit-slider-thumb { opacity: .45; }
.modes { display: flex; gap: 4px; margin: 9px -4px -5px; }
.modes button { flex: 1; height: 28px; color: var(--secondary-text); font-size: var(--font-caption); gap: 5px; background: var(--hover); }
.modes button:hover { background: var(--hover); }
.modes button[aria-pressed="true"] { color: var(--accent); background: var(--tint); }
.limitation { margin-top: 9px; font-size: var(--font-caption); color: var(--secondary-text); }
.track { position: absolute; inset: 2px 0; background: var(--track); border-radius: 12px; overflow: hidden; }
.fill {
  position: absolute; inset: 0 auto 0 0; width: calc(14px + (100% - 28px) * var(--progress));
  background: var(--slider);
}
.stops { position: absolute; inset: 0 12px; display: flex; justify-content: space-between; align-items: center; }
.stops i { width: 4px; height: 4px; background: var(--slider-stop); border-radius: 50%; }
.range input {
  position: relative; appearance: none; margin: 0; height: 100%; border-radius: 14px; cursor: pointer;
}
.range input::-webkit-slider-thumb {
  appearance: none; width: 28px; height: 28px; background: var(--on-primary); border-radius: 50%;
  box-shadow: 0 1px 4px var(--shadow-soft); cursor: grab;
}
.range input:active::-webkit-slider-thumb { cursor: grabbing; }
.range input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
@media (max-height: 480px) {
  #thinking-menu { bottom: 50px; max-height: calc(100dvh - 60px); }
}
@container (max-width: 225px) {
  .trigger .model-name { display: none; }
}
</style>
