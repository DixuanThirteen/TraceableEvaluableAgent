<script setup lang="ts">
import { AlignJustify, Check, List, ListMinus, Minus, Plus, RotateCcw } from '@lucide/vue'
import { appearance, effectiveTheme, maxFont, minFont, resetAppearance, storageError } from '../appearance'

const themes = [
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'system', label: '跟随系统' },
] as const
const densities = [
  { value: 'compact', label: '紧凑', icon: AlignJustify },
  { value: 'standard', label: '标准', icon: List },
  { value: 'relaxed', label: '宽松', icon: ListMinus },
] as const
</script>

<template>
  <div class="appearance">
    <fieldset>
      <legend>主题</legend>
      <div class="choices">
        <label v-for="theme in themes" :key="theme.value">
          <input v-model="appearance.theme" type="radio" name="theme" :value="theme.value" />
          <span class="card" :class="theme.value">
            <span class="preview" aria-hidden="true">
              <i></i><i></i>
            </span>
            <span class="caption">{{ theme.label }}<Check v-if="appearance.theme === theme.value" :size="15" /></span>
          </span>
        </label>
      </div>
      <p v-if="appearance.theme === 'system'">当前系统为{{ effectiveTheme === 'dark' ? '深色' : '浅色' }}，系统切换时自动更新。</p>
    </fieldset>
    <div class="size">
      <label for="font-size">界面字号</label>
      <output for="font-size">{{ appearance.fontSize }} px</output>
      <div class="slider">
        <button class="icon-button" aria-label="减小字号" :disabled="appearance.fontSize <= minFont"
          @click="appearance.fontSize--"><Minus :size="16" /></button>
        <input id="font-size" type="range" v-model.number="appearance.fontSize" :min="minFont" :max="maxFont" step="1"
          :aria-valuetext="appearance.fontSize + ' 像素'" />
        <button class="icon-button" aria-label="增大字号" :disabled="appearance.fontSize >= maxFont"
          @click="appearance.fontSize++"><Plus :size="16" /></button>
      </div>
    </div>
    <fieldset>
      <legend>内容密度</legend>
      <div class="choices density">
        <label v-for="option in densities" :key="option.value">
          <input v-model="appearance.density" type="radio" name="density" :value="option.value" />
          <span class="card">
            <component :is="appearance.density === option.value ? Check : option.icon" :size="16" />{{ option.label }}
          </span>
        </label>
      </div>
      <p>调整聊天消息、列表和表格的间距。</p>
    </fieldset>
    <footer>
      <span v-if="storageError" role="alert" class="error-text">无法保存外观设置，本次更改仅在当前窗口生效。</span>
      <span v-else>更改即时生效并自动保存</span>
      <button class="secondary" @click="resetAppearance"><RotateCcw :size="14" />恢复默认</button>
    </footer>
  </div>
</template>

<style scoped>
.appearance { container-type: inline-size; }
fieldset { min-width: 0; margin: 0; padding: 0; border: none; }
legend, .size label { font-weight: 600; padding: 0; }
.choices { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-top: 12px; }
.choices label { position: relative; cursor: pointer; }
input[type=radio] { position: absolute; width: 1px; height: 1px; opacity: 0; }
.card {
  display: grid; height: 100%; border-radius: 11px; border: 1px solid var(--border);
  background: var(--card); padding: 6px; gap: 6px; font-size: var(--font-small); color: var(--secondary-text);
}
.card:hover { border-color: var(--control-border); }
input:checked + .card {
  border-color: var(--focus); box-shadow: inset 0 0 0 1px var(--focus);
  color: var(--accent); background: var(--tint); font-weight: 600;
}
input:focus-visible + .card { outline: 2px solid var(--focus); outline-offset: 3px; }
.caption, .density .card { display: flex; align-items: center; justify-content: center; gap: 6px; }
.caption { min-height: 1.9em; }
.preview { display: grid; border-radius: 6px; overflow: hidden; border: 1px solid var(--border); height: 76px; }
.preview i {
  grid-area: 1 / 1; background:
    linear-gradient(var(--primary) 0 0) 8% 19% / 14% 8%,
    linear-gradient(var(--lines) 0 0) 8% 40% / 14% 5%,
    linear-gradient(var(--lines) 0 0) 8% 56% / 14% 5%,
    linear-gradient(var(--lines) 0 0) 58% 25% / 48% 7%,
    linear-gradient(var(--lines) 0 0) 43% 44% / 30% 5%,
    linear-gradient(var(--rail-fill) 0 0) 74% 82% / 60% 22%,
    linear-gradient(90deg, var(--rail-fill) 24%, var(--paper) 24%);
  background-repeat: no-repeat;
}
.preview i:first-child { --paper: var(--preview-light); --rail-fill: var(--preview-light-rail); --lines: var(--preview-light-line); }
.preview i:last-child { --paper: var(--preview-dark); --rail-fill: var(--preview-dark-rail); --lines: var(--preview-dark-line); }
.light i:last-child { display: none; }
.system i:last-child { clip-path: inset(0 0 0 50%); }
.size { display: grid; grid-template-columns: 1fr auto; gap: 10px; margin: 0 0 var(--space); }
output { color: var(--accent); font-variant-numeric: tabular-nums; }
.slider { display: flex; align-items: center; gap: 10px; grid-column: 1 / -1; }
.slider button { flex: none; background: var(--button); color: var(--text); border: 1px solid var(--border); }
.slider button:hover:enabled { background: var(--button-hover); }
input[type=range] { cursor: pointer; height: 24px; accent-color: var(--primary); }
.density .card { min-height: 40px; border-radius: 8px; }
p, footer { margin-top: 10px; font-size: var(--font-small); color: var(--muted); }
.size, footer { border-top: 1px solid var(--border); padding-top: var(--space); margin-top: var(--space); }
footer { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
@container (max-width: 420px) {
  .choices { gap: 6px; }
  .preview { height: 52px; }
  .card { padding: 4px; }
  .density input:not(:checked) + .card svg { display: none; }
  .density .card { gap: 3px; }
}
@container (max-width: 19rem) {
  .choices:not(.density) { grid-template-columns: 1fr; }
  .preview { width: 64px; height: 40px; }
  .card { display: flex; align-items: center; }
  .caption { justify-content: flex-start; }
}
@container (max-width: calc(6rem + 102px)) {
  .density { grid-template-columns: 1fr; }
}
</style>
