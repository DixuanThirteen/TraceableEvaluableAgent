import { readFileSync } from 'node:fs'
import { mockIPC, mockWindows } from '@tauri-apps/api/mocks'
import { afterEach, expect, it, vi } from 'vitest'
import { h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { appearance, defaults, effectiveTheme, initAppearance, readAppearance, resetAppearance, storageError } from '../src/appearance'
import AppearanceSettings from '../src/components/AppearanceSettings.vue'
import ModelSettingsDialog from '../src/components/ModelSettingsDialog.vue'
import { useModelSettings } from '../src/useModelSettings'

// 校验基础实色组合。透明叠层和实际布局仍需在桌面窗口核对。
function luminance(hex: string) {
  const rgb = hex.length === 3 ? hex.replace(/./g, c => c + c) : hex
  const channel = (offset: number) => {
    const value = parseInt(rgb.slice(offset, offset + 2), 16) / 255
    return value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4
  }
  return .2126 * channel(0) + .7152 * channel(2) + .0722 * channel(4)
}

it.each(['light', 'dark'])('keeps essential text readable in the %s palette', mode => {
  const themeCss = readFileSync(new URL('../src/theme.css', import.meta.url), 'utf8')
  const base = themeCss.split('}')[0]!
  const palette = themeCss.split('[data-theme="' + mode + '"]')[1]!.split('}')[0]!
  const colors = new Map(Array.from((base + palette).matchAll(/--([\w-]+):\s*#([a-f0-9]+);/gi),
    match => [match[1]!, luminance(match[2]!)] as const))
  function contrast(text: string, background: string) {
    const a = colors.get(text)!
    const b = colors.get(background)!
    const ratio = (Math.max(a, b) + .05) / (Math.min(a, b) + .05)
    expect(ratio, text + ' on ' + background).toBeGreaterThanOrEqual(4.5)
  }
  for (const bg of ['canvas', 'panel', 'dialog', 'tint', 'card', 'composer']) {
    for (const text of ['text', 'secondary-text', 'muted', 'accent', 'green', 'warning', 'danger']) contrast(text, bg)
  }
  contrast('user-text', 'user-bg')
  contrast('code-text', 'code-bg')
  contrast('on-primary', 'primary')
})

let cleanup: (() => void) | undefined
afterEach(() => {
  cleanup?.()
  vi.unstubAllGlobals()
  resetAppearance()
})

function start(saved = '', unavailable = false) {
  const events = new EventTarget()
  const media = Object.assign(events, { matches: false })
  const store = {
    getItem: () => {
      if (unavailable) throw new Error()
      return saved
    },
    setItem: vi.fn((_key: string, v: string) => {
      if (unavailable) throw new Error()
      saved = v
    }),
  }
  const host = { localStorage: store, matchMedia: () => media } as unknown as Window
  const root = { style: {}, dataset: {} } as HTMLElement
  cleanup = initAppearance(root, host)
  function change(dark: boolean) {
    media.matches = dark
    media.dispatchEvent(new Event('change'))
  }
  return { root, store, change, saved: () => saved }
}

it('applies stored preferences before mount, persists changes and restores defaults', () => {
  const first = start('{"theme":"dark","density":"relaxed","fontSize":19}')
  expect(first.root.dataset).toEqual({ theme: 'dark', density: 'relaxed' })
  expect(first.root.style.fontSize).toBe('19px')
  appearance.fontSize = 20
  appearance.density = 'compact'
  appearance.theme = 'light'
  expect(first.root.dataset).toEqual({ theme: 'light', density: 'compact' })
  expect(first.root.style.fontSize).toBe('20px')
  const stored = first.saved()
  expect(JSON.parse(stored)).toEqual({ fontSize: 20, theme: 'light', density: 'compact' })
  cleanup!()
  resetAppearance()
  const next = start(stored)
  expect(next.root.dataset).toEqual(first.root.dataset)
  expect(next.root.style.fontSize).toBe('20px')
  resetAppearance()
  expect(JSON.parse(next.saved())).toEqual(defaults)
})

it('syncs the native title bar on startup and releases explicit overrides in system mode', () => {
  vi.stubGlobal('window', {})
  vi.stubGlobal('isTauri', true)
  mockWindows('main')
  const invoke = vi.fn()
  mockIPC(invoke)
  const { change } = start('{"theme":"dark"}')
  appearance.fontSize = 16
  appearance.density = 'compact'
  appearance.theme = 'light'
  // 模拟系统也是浅色。恢复默认仍须把 null 传给 Tauri。
  resetAppearance()
  change(true)
  expect(effectiveTheme.value).toBe('dark')
  appearance.theme = 'dark'
  cleanup!()
  appearance.theme = 'light'
  expect(invoke.mock.calls).toEqual(['dark', 'light', null, 'dark'].map(value =>
    ['plugin:window|set_theme', { label: 'main', value }]))
})

it('follows live changes only in system mode and removes its listener on dispose', () => {
  const { root, store, change } = start()
  change(true)
  expect(root.dataset.theme).toBe('dark')
  expect(store.setItem).not.toHaveBeenCalled()
  appearance.theme = 'light'
  change(false)
  change(true)
  expect(effectiveTheme.value).toBe('light')
  appearance.theme = 'system'
  expect(root.dataset.theme).toBe('dark')
  cleanup!()
  change(false)
  expect(root.dataset.theme).toBe('dark')
})

it.each(['null', 'invalid', '[]', '{"theme":"blue","fontSize":300,"density":"tiny"}', '{"fontSize":12.5}', '{"fontSize":"16"}'])(
  'ignores damaged or out-of-range preferences %s', value => {
    expect(readAppearance(value)).toEqual(defaults)
  },
)

it('keeps the interface usable with blocked storage', () => {
  const { root } = start('', true)
  appearance.theme = 'dark'
  appearance.fontSize = 16
  expect(root.dataset.theme).toBe('dark')
  expect(root.style.fontSize).toBe('16px')
  expect(storageError.value).toBe(true)
})

it('provides keyboard-operable appearance controls and separate settings tabs', async () => {
  const html = await renderToString(h(AppearanceSettings))
  expect(html.match(/type="radio"/g)).toHaveLength(6)
  expect(html).toContain('type="range"')
  for (const label of ['浅色', '深色', '跟随系统', '界面字号', '紧凑', '标准', '宽松', '恢复默认']) expect(html).toContain(label)
  const dialog = await renderToString(h(ModelSettingsDialog, { settings: useModelSettings() }))
  for (const tab of ['models', 'appearance', 'github', 'vector', 'notify', 'about']) {
    expect(dialog).toContain('aria-controls="' + tab + '-panel"')
    expect(dialog).toContain('aria-labelledby="' + tab + '-tab"')
  }
})
