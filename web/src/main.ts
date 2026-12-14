import { createApp } from 'vue'
// 先加载共享样式，聊天区和历史弹窗可在各自组件中覆盖布局。
import './style.css'
import App from './App.vue'

createApp(App).mount('#app')
