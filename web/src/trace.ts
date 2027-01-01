import type { Task } from './query'

export interface TraceEvent {
  task_id: string; id: string; seq: number; prev: string | null; parent: string | null
  kind: string; node: string; tool?: string; status: string; remaining: number; event_index?: number
  operation_id?: string; elapsed_ms: number | null; attempt_id?: string; request_id?: string; call_id?: string
  candidates?: string[]; ranking?: string[]; proposed?: string[]; delay_ms?: number
}

// 只消费复算通过的事件。树和时间轴使用同一个索引，不按响应先后猜测调用归属。
export function indexTrace(task: Task) {
  const rows = new Map<string, TraceEvent>()
  const children = new Map<string | null, TraceEvent[]>()
  const byStep = new Map<number, TraceEvent>()
  const timeline: TraceEvent[] = []
  if (task.audit?.available && task.trace?.format === 2) {
    for (const row of [...task.trace.events].sort((a, b) => a.seq - b.seq)) {
      if (rows.has(row.id)) {
        if (JSON.stringify(rows.get(row.id)) !== JSON.stringify(row)) return null
        continue
      }
      if (row.task_id !== task.id || row.seq !== timeline.length + 1 || row.id !== task.id + '/' + (timeline.length + 1)
        || row.prev !== (timeline.at(-1)?.id ?? null) || (row.parent ? !rows.has(row.parent) : timeline.length)) {
        return null
      }
      rows.set(row.id, row)
      timeline.push(row)
      if (row.event_index != null) byStep.set(row.event_index, row)
      const group = children.get(row.parent) ?? []
      group.push(row)
      children.set(row.parent, group)
    }
  }
  return { rows, children, byStep, timeline }
}
