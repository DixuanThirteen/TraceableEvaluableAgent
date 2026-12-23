<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef, watch, watchPostEffect } from 'vue'
import type { Turn } from '../threads'

const props = defineProps<{ conversation: HTMLElement | null; turns: Turn[]; pending: string }>()
const prompts = computed(() => {
  const items = props.turns.map(turn => turn.prompt)
  if (props.pending) items.push(props.pending)
  return items
})
const rail = useTemplateRef('rail')
const preview = useTemplateRef('preview')
const active = ref(0)
const hovering = ref(-1)
const top = ref(0)
let messages: HTMLElement[] = []
let destination = -1

function reveal(index: number) {
  const list = rail.value
  const tick = list?.children[index] as HTMLElement | undefined
  if (!list || !tick) return
  if (tick.offsetTop < list.scrollTop || tick.offsetTop + tick.offsetHeight > list.scrollTop + list.clientHeight) {
    list.scrollTop = tick.offsetTop - (list.clientHeight - tick.offsetHeight) / 2
  }
}

// 消息和回复的高度各不相同，按实际位置查找阅读区顶部对应的提问。
function sync() {
  const region = props.conversation
  if (!region || !messages.length) return
  const line = region.getBoundingClientRect().top + parseFloat(getComputedStyle(region).scrollPaddingTop) + 2
  let first = 0
  let end = messages.length
  while (first + 1 < end) {
    const mid = Math.floor((first + end) / 2)
    if (messages[mid]!.getBoundingClientRect().top <= line) first = mid
    else end = mid
  }
  // 末尾几条可能无法滚到顶端，保留用户点中的那条。
  const bottom = region.scrollHeight - region.clientHeight - region.scrollTop <= 1
  if (!bottom) destination = -1
  active.value = bottom ? (destination >= first ? destination : messages.length - 1) : first
  if (!rail.value?.matches(':hover, :has(:focus-visible)')) reveal(active.value)
}

watchPostEffect(cleanup => {
  const region = props.conversation
  if (!region || !prompts.value.length) return
  messages = Array.from(region.querySelectorAll<HTMLElement>('.message-list > .message--user'))
  destination = -1
  const observer = new ResizeObserver(() => {
    sync()
    positionPreview()
  })
  observer.observe(region)
  const list = region.querySelector('.message-list')
  if (list) observer.observe(list)
  region.addEventListener('scroll', sync)
  // ChatView 在 DOM 更新后恢复滚动位置，首帧就要标出对应刻度。
  void nextTick(sync)
  cleanup(() => {
    observer.disconnect()
    region.removeEventListener('scroll', sync)
  })
})

function positionPreview() {
  const card = preview.value
  const tick = rail.value?.children[hovering.value]
  if (!card || !tick || !card.parentElement) return
  const bounds = card.parentElement.getBoundingClientRect()
  const rect = tick.getBoundingClientRect()
  const center = rect.top - bounds.top + rect.height / 2
  top.value = Math.max(0, Math.min(center - card.offsetHeight / 2, bounds.height - card.offsetHeight))
}

watch(prompts, () => { hovering.value = -1 })
watch(hovering, positionPreview, { flush: 'post' })

function jump(index: number) {
  const message = messages[index]
  if (!message) return
  hovering.value = -1
  destination = index
  message.scrollIntoView({ block: 'start', inline: 'nearest' })
  sync()
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    message.animate([{ boxShadow: '0 0 0 2px var(--accent)' }, { boxShadow: '0 0 0 2px transparent' }], 900)
  }
}

function move(index: number) {
  const next = Math.max(0, Math.min(index, prompts.value.length - 1))
  reveal(next)
  rail.value?.querySelectorAll('button')[next]?.focus({ preventScroll: true })
}
</script>

<template>
  <div class="message-index" role="navigation" aria-label="我的消息索引">
    <div ref="rail" class="ticks" @scroll="positionPreview" @mouseleave="hovering = -1" @focusout="hovering = -1"
      @keydown.esc="hovering = -1" @keydown.home.prevent="move(0)" @keydown.end.prevent="move(prompts.length - 1)">
      <button v-for="(prompt, index) in prompts" :key="index" type="button"
        :aria-label="'第 ' + (index + 1) + ' 条消息，' + prompt.slice(0, 80)"
        :aria-current="index === active" :tabindex="index === active ? 0 : -1"
        :class="{ highlighted: index === hovering }" @mouseenter="hovering = index" @focus="hovering = index"
        @keydown.up.prevent="move(index - 1)" @keydown.down.prevent="move(index + 1)" @click="jump(index)" />
    </div>
    <div v-if="hovering >= 0" ref="preview" class="preview" aria-hidden="true" :style="{ top: top + 'px' }">
      <strong>{{ prompts[hovering] }}</strong>
      <p>{{ turns[hovering]?.answer.slice(0, 500) ?? '等待回复…' }}</p>
    </div>
  </div>
</template>

<style scoped>
.message-index {
  position: absolute; grid-area: 1 / 1 / 2 / 2; inset: 10px auto 10px 0; z-index: 2;
  display: flex; align-items: center; width: min(36px, var(--gutter) + 5px); pointer-events: none;
}
.ticks {
  position: relative; width: 100%; max-height: 100%; overflow-y: auto; scrollbar-width: none;
  pointer-events: auto; overscroll-behavior: contain;
}
.ticks button {
  width: 100%; height: 11px; justify-content: start; padding: 0 2px 0 min(9px, 25%);
  border-radius: 4px; outline-offset: -1px;
}
.ticks button::before {
  content: ''; height: 2px; width: 24%; border-radius: 2px; background: var(--muted); opacity: .42;
  transition: width .13s ease-out, opacity .13s ease-out;
}
button:has(+ button + .highlighted)::before, .highlighted + button + button::before { width: 42%; opacity: .55; }
button:has(+ .highlighted)::before, .highlighted + button::before { width: 65%; opacity: .75; }
.ticks button[aria-current=true]::before { width: 72%; background: var(--text); opacity: .92; }
.ticks button.highlighted::before { width: 100%; background: var(--strong); opacity: 1; }
.preview {
  position: absolute; left: calc(100% + 8px); width: min(320px, 100vw - 90px); max-height: 100%;
  overflow: hidden; padding: 10px 12px; border: 1px solid var(--border); border-radius: 14px;
  background: var(--popover); color: var(--strong); box-shadow: 0 6px 20px var(--shadow-soft);
  font-size: var(--font-small); overflow-wrap: anywhere;
}
.preview strong { display: block; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.preview p {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden;
  white-space: pre-line; margin-top: 4px; color: var(--muted);
}
@media (prefers-reduced-motion: reduce) {
  .ticks button::before { transition: none; }
}
</style>
