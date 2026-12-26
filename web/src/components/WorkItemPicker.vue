<script setup lang="ts">
import { computed, toRef } from 'vue'
import { validRepository } from '../query'
import { useWorkItems } from '../useWorkItems'
import { kinds } from '../threads'
import PickerDropdown from './PickerDropdown.vue'

const props = defineProps<{ repository: string; kind: 'pr' | 'issue'; number: number | null; disabled: boolean }>()
const label = kinds[props.kind]
const emit = defineEmits<{ pick: [number: number] }>()
const { items, loading, hasMore, error, load, lookup } = useWorkItems(toRef(props, 'repository'), props.kind)
const available = computed(() => validRepository(props.repository.trim()))
const options = computed(() => items.value.map(item => ({
  value: String(item.number), label: item.title, state: item.state,
})))
</script>

<template>
  <PickerDropdown :key="repository" :kind="kind" :name="label" :label="label + ' 编号'"
    :selected="number ? String(number) : ''" :display="number ? '#' + number : ''"
    :disabled="disabled || !available" :reason="available ? '' : '请先填写 owner/repo'"
    :items="options" :loading="loading" :has-more="hasMore" :error="error" :lookup="lookup"
    @load="load" @pick="emit('pick', Number($event))" />
</template>
