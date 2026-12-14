import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import desktop from '../crates/desktop/tauri.conf.json' with { type: 'json' }

// 与 Tauri 共用地址。端口冲突时直接报错，避免 Vite 自动换端口后桌面仍访问旧地址。
const devUrl = new URL(desktop.build.devUrl)

export default defineConfig({
  plugins: [vue()],
  clearScreen: false,
  server: {
    host: devUrl.hostname,
    port: Number(devUrl.port),
    strictPort: true,
  },
})
