import { createApp } from 'vue'
// 先加载共享样式，聊天区和历史弹窗可在各自组件中覆盖布局。
import './theme.css'
import './style.css'
import { initAppearance } from './appearance'
import App from './App.vue'

const disposeAppearance = initAppearance(document.documentElement, window)
if (import.meta.hot) import.meta.hot.dispose(disposeAppearance)
createApp(App).mount('#app')
