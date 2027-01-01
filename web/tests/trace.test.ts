import { expect, it } from 'vitest'
import type { Task } from '../src/query'
import { indexTrace } from '../src/trace'

function node(seq: number, parent: number | null) {
  return { task_id: 't', id: 't/' + seq, seq, prev: seq > 1 ? 't/' + (seq - 1) : null,
    parent: parent ? 't/' + parent : null, kind: 'tool_result', event_index: seq - 1 }
}
function trace(...events: ReturnType<typeof node>[]) {
  return indexTrace({ id: 't', audit: { available: true }, trace: { format: 2, events } } as unknown as Task)
}

it('shares a chronological index with the tree without chaining concurrent results', () => {
  const a = node(1, null), b = node(2, 1), c = node(3, 1)
  const model = trace(c, b, a, { ...c })
  expect(model?.timeline).toEqual([a, b, c])
  expect(model?.children.get(a.id)).toEqual([b, c])
  expect(model?.byStep.get(2)).toBe(model?.rows.get(c.id))
})

it('refuses cross-task, missing, conflicting and broken event relationships', () => {
  const a = node(1, null), b = node(2, 1)
  for (const change of [{ task_id: 'u' }, { id: 'u/2' }, { seq: 4 }, { prev: null }, { parent: 't/9' }])
    expect(trace(a, { ...b, ...change })).toBeNull()
  expect(trace(a, b, { ...b, event_index: 9 })).toBeNull()
  expect(indexTrace({ id: 'old' } as Task)?.timeline).toEqual([])
})
