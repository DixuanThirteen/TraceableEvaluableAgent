<script setup lang="ts">
import { computed, ref, useTemplateRef, watch } from 'vue'
import { BookMarked, LoaderCircle, X } from '@lucide/vue'
import { validRepository } from '../query'
import { kinds, type Kind, type Revision } from '../threads'
import type { Chats } from '../useChats'
import RepositoryField from './RepositoryField.vue'
import WorkItemPicker from './WorkItemPicker.vue'
import ObjectField from './ObjectField.vue'

const props = defineProps<{ chat: Chats }>()
const emit = defineEmits<{ selected: [] }>()
const dialog = useTemplateRef('dialog')
const session = ref(0)
const repo = ref('')
const number = ref<number | null>(null)
const kind = ref<Kind>('pr')
const value = ref('')
const base = ref('')
const baseKind = ref<Revision>('branch')
const valueKind = ref<Revision>('branch')
const error = ref('')
const hints = {
  repository: '', pr: '', issue: '', run: '运行 ID', commit: '提交 SHA',
  tag: '标签名称', branch: '分支名称', file: '文件路径', range: '终点版本',
}
const pair = computed(() => kind.value === 'file' || kind.value === 'range')
const numbered = computed(() => kind.value === 'pr' || kind.value === 'issue' ? kind.value : null)
const fork = computed(() => validRepository(repo.value.trim()) && props.chat.willFork(repo.value))
const valid = computed(() => validRepository(repo.value.trim()) && (!pair.value || base.value.trim()) &&
  (kind.value === 'repository' || (numbered.value ? number.value : value.value.trim())))
watch([repo, kind, value, base, number, baseKind, valueKind], () => { error.value = '' })

function selectKind(next: Kind) {
  if (kind.value === next) return
  kind.value = next
  number.value = null
  value.value = base.value = ''
  baseKind.value = valueKind.value = 'branch'
}

function changeRepository(next: string) {
  repo.value = next
  number.value = null
  base.value = value.value = ''
}

function selectBase(next: string, type: Revision) {
  if (kind.value === 'file' && (next !== base.value || type !== baseKind.value)) value.value = ''
  base.value = next
  baseKind.value = type
}

function show() {
  session.value++
  const { attachment, target, repository } = props.chat
  repo.value = attachment?.repository || target?.repository || repository || 'octocat/Hello-World'
  kind.value = target?.kind ?? 'pr'
  number.value = target?.kind === 'issue' ? Number(target.value) : attachment?.number ?? null
  base.value = target?.base ?? ''
  baseKind.value = target?.baseKind ?? 'branch'
  valueKind.value = target?.valueKind ?? 'branch'
  value.value = target?.value ?? ''
  error.value = ''
  dialog.value?.showModal()
}

async function submit() {
  if (!valid.value || props.chat.busy) return
  error.value = ''
  try {
    const saved = await props.chat.bind({
      repository: repo.value.trim(), kind: kind.value,
      value: numbered.value ? String(number.value) : kind.value === 'repository' ? '' : value.value.trim(),
      ...(pair.value ? { base: base.value.trim(), baseKind: baseKind.value } : {}),
      ...(kind.value === 'range' ? { valueKind: valueKind.value } : {}),
    })
    if (saved) {
      dialog.value?.close()
      emit('selected')
    }
  } catch (e) { error.value = String(e) }
}
defineExpose({ show })
</script>

<template>
  <dialog ref="dialog" class="pr-dialog" aria-label="选择仓库与对象" @cancel="chat.changing && $event.preventDefault()">
    <header><BookMarked :size="18" />选择仓库与对象
      <button class="icon-button trailing" aria-label="关闭" :disabled="chat.changing" @click="dialog?.close()"><X :size="17" /></button>
    </header>
    <p class="muted">每个会话绑定一个公开仓库。可在仓库栏粘贴 GitHub PR 链接。</p>
    <div class="kinds" role="group" aria-label="任务对象">
      <button v-for="(label, key) in kinds" :key="key" :aria-pressed="kind === key" :disabled="chat.changing"
        @click="selectKind(key)">{{ label }}</button>
    </div>
    <div :key="session" class="attachment-fields" :class="{ single: kind === 'repository', paired: pair }">
      <RepositoryField :repository="repo" :disabled="chat.changing" @change="changeRepository"
        @pick="kind = 'pr'; number = $event" />
      <WorkItemPicker v-if="numbered" :key="numbered" :kind="numbered"
        :repository="repo" :number="number" :disabled="chat.changing" @pick="number = $event" />
      <ObjectField v-if="pair" :key="'base-' + kind + repo" :model-value="base" :category="baseKind"
        @update:model-value="selectBase($event, baseKind)" @update:category="selectBase(base, $event)"
        kind="range" :repo="repo" :label="kind === 'file' ? '文件版本' : '起点版本'" :disabled="chat.changing" />
      <ObjectField v-if="hints[kind]" :key="kind + repo" v-model="value" v-model:category="valueKind" :kind="kind" :repo="repo" :label="hints[kind]"
        :base-kind="kind === 'file' ? baseKind : undefined"
        :base="kind === 'file' ? base : undefined" :disabled="chat.changing" />
    </div>
    <p v-if="kind === 'run'" class="muted">模型可查询作业、步骤和脱敏日志。重跑失败作业须启用完整模式并单独批准。</p>
    <p v-else-if="kind === 'range'" class="muted">可查询区间内的合并 PR、生成发布说明，或指定清单路径比较依赖变化。</p>
    <p v-else-if="kind === 'repository'" class="muted">直接提问即可搜索 Issue 和 PR，也可以指定编号、提交 SHA 或版本和路径。查询结果会发送给模型。</p>
    <p v-else-if="kind === 'file'" class="muted">可查询文件历史和贡献者。询问依赖时会读取对应清单及锁文件。查询结果会发送给模型。</p>
    <p v-else class="muted">模型将按问题调用只读工具。查询结果可能包含正文、评论和变更信息。</p>
    <p v-if="fork" class="fork">将为 {{ repo.trim() }} 新建聊天，当前草稿和证据留在原会话。</p>
    <p v-if="error" class="error-text" role="alert">{{ error }}</p>
    <footer>
      <button class="secondary" :disabled="chat.changing" @click="dialog?.close()">取消</button>
      <button class="primary" :disabled="!valid || chat.busy" @click="submit">
        <LoaderCircle v-if="chat.changing" class="spin" :size="15" />
        {{ chat.changing ? '正在核验…' : fork ? '新建聊天并绑定' : kind === 'repository' ? '绑定仓库' : '添加到聊天' }}
      </button>
    </footer>
  </dialog>
</template>

<style scoped>
.kinds { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 16px; }
.kinds button { font-size: var(--font-small); padding: 5px 10px; color: var(--secondary-text); background: var(--button); }
.kinds button:hover { background: var(--button-hover); }
.kinds button[aria-pressed=true] { background: var(--selected); color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
.single { grid-template-columns: minmax(0, 1fr); }
.paired > :deep(label) { grid-column: 1 / -1; }
@media (min-width: 481px) {
  .paired { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
.fork { color: var(--warning); }
</style>
