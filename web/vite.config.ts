import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import desktop from '../crates/desktop/tauri.conf.json' with { type: 'json' }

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
