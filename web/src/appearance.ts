import { isTauri } from '@tauri-apps/api/core'
import { getCurrentWindow } from '@tauri-apps/api/window'
import { reactive, ref, watch } from 'vue'

export type Theme = 'system' | 'light' | 'dark'
export type Density = 'compact' | 'standard' | 'relaxed'
export interface Appearance {
  theme: Theme
  fontSize: number
  density: Density
}

const key = 'trace-agent.appearance.v1'
export const defaults: Readonly<Appearance> = { theme: 'system', fontSize: 14, density: 'standard' }
export const minFont = 12
export const maxFont = 20
export const appearance = reactive<Appearance>({ ...defaults })
export const effectiveTheme = ref<'light' | 'dark'>('dark')
export const storageError = ref(false)

export function readAppearance(raw: string | null): Appearance {
  try {
    const value = JSON.parse(raw ?? '{}')
    return {
      theme: value.theme === 'dark' || value.theme === 'light' ? value.theme : defaults.theme,
      density: value.density === 'compact' || value.density === 'relaxed' ? value.density : defaults.density,
      fontSize: Number.isInteger(value.fontSize) && value.fontSize >= minFont && value.fontSize <= maxFont
        ? value.fontSize : defaults.fontSize,
    }
  } catch {
    return { ...defaults }
  }
}

export function resetAppearance() {
  Object.assign(appearance, defaults)
}

// 在挂载工作台之前恢复选项。系统配色变化只刷新有效主题，不覆盖用户选择。
export function initAppearance(root: HTMLElement, host: Window) {
  const media = host.matchMedia('(prefers-color-scheme: dark)')
  const render = () => {
    effectiveTheme.value = appearance.theme === 'system' ? (media.matches ? 'dark' : 'light') : appearance.theme
    root.dataset.theme = effectiveTheme.value
    root.dataset.density = appearance.density
    root.style.fontSize = appearance.fontSize + 'px'
  }
  try {
    Object.assign(appearance, readAppearance(host.localStorage.getItem(key)))
    storageError.value = false
  } catch {
    storageError.value = true
  }
  render()
  // 监听用户选项而非当前色值。即使颜色相同，切回系统也要解除窗口的主题覆盖。
  const stopWindowTheme = watch(() => appearance.theme, theme => {
    if (!isTauri()) return
    void getCurrentWindow().setTheme(theme === 'system' ? null : theme).catch(() => {
      console.warn('无法同步窗口标题栏主题。')
    })
  }, { immediate: true, flush: 'sync' })
  const stop = watch(appearance, ({ theme, fontSize, density }) => {
    render()
    try {
      host.localStorage.setItem(key, JSON.stringify({ theme, fontSize, density }))
      storageError.value = false
    } catch {
      storageError.value = true
    }
  }, { flush: 'sync' })
  media.addEventListener('change', render)
  return () => {
    stopWindowTheme()
    stop()
    media.removeEventListener('change', render)
  }
}
