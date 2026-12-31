import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'
import MainLayout from '@/layouts/MainLayout.vue'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: MainLayout,
    redirect: '/dashboard',
    children: [
      {
        path: 'dashboard',
        name: 'Dashboard',
        component: () => import('@/views/Dashboard.vue'),
        meta: { title: '运营数据大盘', icon: 'DataAnalysis' },
      },
      {
        path: 'content',
        name: 'ContentFactory',
        component: () => import('@/views/ContentFactory.vue'),
        meta: { title: 'AI 海报工厂', icon: 'MagicStick' },
      },
      {
        path: 'service',
        name: 'CustomerService',
        component: () => import('@/views/CustomerService.vue'),
        meta: { title: '运营助手与舆情', icon: 'ChatDotRound' },
      },
      {
        path: 'agent-monitor',
        name: 'AgentMonitor',
        component: () => import('@/views/AgentMonitor.vue'),
        meta: { title: 'Agent 观测看板', icon: 'Monitor' },
      },
      {
        path: 'products',
        name: 'Products',
        component: () => import('@/views/Products.vue'),
        meta: { title: '商品与库存', icon: 'Goods' },
      },
      {
        path: 'inventory',
        name: 'Inventory',
        component: () => import('@/views/Inventory.vue'),
        meta: { title: '库存预警与促销', icon: 'TrendCharts' },
      },
      {
        path: 'knowledge',
        name: 'Knowledge',
        component: () => import('@/views/Knowledge.vue'),
        meta: { title: '爆款知识库', icon: 'Collection' },
      },
      {
        path: 'orders',
        name: 'Orders',
        component: () => import('@/views/Orders.vue'),
        meta: { title: '订单与售后', icon: 'List' },
      },
      {
        path: 'storyboard/:id?',
        name: 'StoryboardEditor',
        component: () => import('@/views/StoryboardEditor.vue'),
        meta: { title: 'AI 视频工厂', icon: 'VideoCamera' },
      },
      {
        path: 'acquisition',
        name: 'AutoAcquisition',
        component: () => import('@/views/AutoAcquisition.vue'),
        meta: { title: '多平台自动获客', icon: 'Promotion' },
      },
    ],
  },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

router.afterEach((to) => {
  document.title = `${to.meta.title ?? 'AI 运营平台'} · 云库存优选`
})

export default router
