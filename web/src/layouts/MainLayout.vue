<template>
  <el-container class="layout">
    <el-aside width="232px" class="aside">
      <div class="brand">
        <div class="brand-logo">云</div>
        <div class="brand-text">
          <div class="brand-name">云库存优选</div>
          <div class="brand-sub">AI 电商运营中台</div>
        </div>
      </div>

      <el-scrollbar class="nav-scroll">
        <div v-for="group in groups" :key="group.name" class="nav-group">
          <div class="nav-group-title">{{ group.name }}</div>
          <router-link
            v-for="item in group.items"
            :key="item.path"
            :to="item.path"
            class="nav-item"
            :class="{ active: route.path === item.path || (item.path === '/storyboard' && route.path.startsWith('/storyboard')) }"
          >
            <el-icon class="nav-icon"><component :is="item.icon" /></el-icon>
            <span class="nav-text">{{ item.title }}</span>
          </router-link>
        </div>
      </el-scrollbar>

      <div class="aside-foot">
        <span class="dot" :class="{ off: !online }" />
        <span>{{ online ? '后端服务正常' : '后端连接异常' }}</span>
      </div>
    </el-aside>

    <el-container class="main">
      <el-header class="header">
        <div class="crumb">
          <span class="crumb-root">运营中心</span>
          <span class="crumb-sep">/</span>
          <span class="crumb-cur">{{ route.meta.title }}</span>
        </div>
        <div class="header-right">
          <span class="today">{{ todayText }}</span>
          <button
            type="button"
            class="glass-theme-btn"
            :title="glassTheme === 'dark' ? '切换极光浅色玻璃' : '切换深空液态玻璃'"
            @click="toggleGlassTheme"
          >
            <span class="theme-orb" :class="glassTheme" />
            <span>{{ glassTheme === 'dark' ? '深空液态玻璃' : '极光磨砂玻璃' }}</span>
          </button>
          <span class="env-tag">
            <span class="env-dot" :class="{ off: !online }" />
            {{ online ? '云库存 AI 引擎在线' : '后端离线' }}
          </span>
          <div class="user">
            <div class="avatar">运</div>
            <div class="user-meta">
              <div class="user-name">运营管理员</div>
              <div class="user-role">超级管理员</div>
            </div>
          </div>
        </div>
      </el-header>
      <el-main class="content">
        <router-view v-slot="{ Component }">
          <transition name="glass-route" mode="out-in">
            <keep-alive :max="6">
              <component :is="Component" :key="route.path" />
            </keep-alive>
          </transition>
        </router-view>
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import router from '@/router'
import { api, IS_MOCK } from '@/api/client'

const route = useRoute()
const online = ref(true)
const glassTheme = ref<'light' | 'dark'>(
  (localStorage.getItem('yunji_glass_theme') as 'light' | 'dark') === 'dark' ? 'dark' : 'light',
)

function applyGlassTheme(mode: 'light' | 'dark') {
  document.documentElement.setAttribute('data-theme', mode)
  localStorage.setItem('yunji_glass_theme', mode)
}

function toggleGlassTheme() {
  glassTheme.value = glassTheme.value === 'dark' ? 'light' : 'dark'
  applyGlassTheme(glassTheme.value)
}

const allRoutes = computed(() =>
  router
    .getRoutes()
    .find((r) => r.path === '/')!
    .children!.filter((r) => r.meta && !r.meta.hidden)
    .map((r) => ({
      path: `/${r.path.replace(/\/:.*$/, '')}`,
      title: r.meta!.title as string,
      icon: r.meta!.icon as string,
    })),
)

// 菜单分组：按运营动线排，把 AI 海报工厂与 AI 视频工厂、多平台自动获客独立并列
const GROUP_MAP: { name: string; paths: string[] }[] = [
  { name: '经营概览', paths: ['/dashboard', '/inventory'] },
  { name: '商品与订单', paths: ['/products', '/orders'] },
  { name: 'AI 增长', paths: ['/content', '/storyboard', '/acquisition', '/knowledge', '/service', '/agent-monitor'] },
]

const groups = computed(() =>
  GROUP_MAP.map((g) => ({
    name: g.name,
    items: allRoutes.value.filter((r) => g.paths.includes(r.path)),
  })).filter((g) => g.items.length),
)

const todayText = computed(() => {
  const now = new Date()
  const week = ['日', '一', '二', '三', '四', '五', '六'][now.getDay()]
  return `${now.getMonth() + 1}月${now.getDate()}日 周${week}`
})

onMounted(async () => {
  applyGlassTheme(glassTheme.value)
  if (IS_MOCK) {
    online.value = false
    return
  }
  try {
    await api('/health')
    online.value = true
  } catch {
    online.value = false
  }
})
</script>

<style scoped>
.layout {
  position: relative;
  height: 100vh;
  background: var(--glass-canvas);
  overflow: hidden;
}

/* 柔和极光环境光源，为磨砂玻璃提供真实通透的折射层次 */
.layout::before,
.layout::after {
  content: '';
  position: fixed;
  pointer-events: none;
  z-index: 0;
  border-radius: 50%;
  filter: blur(84px);
  opacity: var(--orb-opacity);
  animation: orbFloat 18s ease-in-out infinite alternate;
}

.layout::before {
  width: 520px;
  height: 520px;
  top: -140px;
  left: 140px;
  background: radial-gradient(circle, rgba(59, 130, 246, 0.34), rgba(99, 102, 241, 0.08) 65%, transparent);
}

.layout::after {
  width: 480px;
  height: 480px;
  right: -90px;
  bottom: -140px;
  background: radial-gradient(circle, rgba(14, 165, 233, 0.28), rgba(168, 85, 247, 0.12) 65%, transparent);
  animation-delay: -9s;
}

@keyframes orbFloat {
  0% { transform: translate3d(0, 0, 0) scale(1); }
  100% { transform: translate3d(28px, 18px, 0) scale(1.07); }
}

/* ---------------- 侧栏：液态磨砂玻璃 ---------------- */
.aside {
  position: relative;
  z-index: 2;
  background: var(--glass-aside);
  backdrop-filter: blur(24px) saturate(185%);
  -webkit-backdrop-filter: blur(24px) saturate(185%);
  border-right: 1px solid var(--glass-border);
  box-shadow: inset -1px 0 0 var(--glass-highlight);
  display: flex;
  flex-direction: column;
}

.brand { display: flex; align-items: center; gap: 11px; padding: 20px 18px 14px; }

.brand-logo {
  width: 38px;
  height: 38px;
  border-radius: 12px;
  background: linear-gradient(135deg, #3b82f6, #1d4ed8);
  display: grid;
  place-items: center;
  color: #fff;
  font-weight: 700;
  font-size: 17px;
  box-shadow: 0 8px 20px -4px rgba(37, 99, 235, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.42);
  flex: none;
  transition: transform 0.25s cubic-bezier(0.16, 1, 0.3, 1);
}

.brand:hover .brand-logo { transform: scale(1.05) rotate(-2deg); }

.brand-name { font-weight: 720; font-size: 15.5px; color: var(--text); letter-spacing: -0.2px; }
.brand-sub { color: var(--muted); font-size: 11.5px; margin-top: 3px; }

.nav-scroll { flex: 1; overflow: hidden; }

.nav-group { padding: 6px 12px 2px; }

.nav-group-title {
  font-size: 11px;
  color: var(--muted);
  font-weight: 600;
  letter-spacing: 0.7px;
  padding: 10px 10px 6px;
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  height: 42px;
  padding: 0 12px;
  border-radius: 12px;
  border: 1px solid transparent;
  color: var(--text-2);
  text-decoration: none;
  font-size: 13.5px;
  margin-bottom: 4px;
  transition:
    background 0.2s cubic-bezier(0.16, 1, 0.3, 1),
    border-color 0.2s cubic-bezier(0.16, 1, 0.3, 1),
    color 0.2s ease,
    transform 0.2s cubic-bezier(0.16, 1, 0.3, 1),
    box-shadow 0.2s ease;
}

.nav-item:hover {
  background: var(--glass-hover);
  border-color: var(--glass-border);
  color: var(--brand);
  transform: translateX(2px);
}

.nav-item.active {
  background: var(--glass-active-bg);
  border-color: var(--glass-active-border);
  color: var(--brand);
  font-weight: 630;
  box-shadow: 0 6px 16px -8px rgba(37, 99, 235, 0.28), inset 0 1px 0 var(--glass-highlight);
}

.nav-item.active .nav-icon { color: var(--brand); }

.nav-icon { font-size: 17px; color: var(--muted); flex: none; transition: color 0.2s ease; }

.nav-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.nav-badge {
  margin-left: auto;
  background: var(--danger);
  color: #fff;
  font-size: 11px;
  min-width: 18px;
  height: 18px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  padding: 0 5px;
}

.aside-foot {
  padding: 12px 18px;
  color: var(--muted);
  font-size: 12px;
  border-top: 1px solid var(--glass-border);
  display: flex;
  align-items: center;
  gap: 7px;
}

.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--success);
  box-shadow: 0 0 0 3px rgba(18, 183, 106, 0.2);
}

.dot.off { background: var(--danger); box-shadow: 0 0 0 3px rgba(240, 68, 56, 0.2); }

/* ---------------- 主区与顶栏：悬浮磨砂 ---------------- */
.main { position: relative; z-index: 1; background: transparent; }

.header {
  height: 64px;
  background: var(--glass-header);
  backdrop-filter: saturate(185%) blur(20px);
  -webkit-backdrop-filter: saturate(185%) blur(20px);
  border-bottom: 1px solid var(--glass-border);
  box-shadow: inset 0 -1px 0 var(--glass-highlight);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 26px;
}

.crumb { font-size: 13.5px; display: flex; align-items: center; gap: 8px; }
.crumb-root { color: var(--muted); }
.crumb-sep { color: var(--border-strong); }
.crumb-cur { font-weight: 650; color: var(--text); }

.header-right { display: flex; align-items: center; gap: 12px; font-size: 13px; }

.today { color: var(--muted); }

.glass-theme-btn {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 13px;
  border-radius: 999px;
  border: 1px solid var(--glass-border-strong);
  background: var(--glass-pill);
  backdrop-filter: blur(12px);
  color: var(--text-2);
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
  transition: transform 0.18s cubic-bezier(0.16, 1, 0.3, 1), border-color 0.18s ease, box-shadow 0.18s ease;
}

.glass-theme-btn:hover {
  transform: translateY(-1px);
  border-color: var(--brand);
  box-shadow: 0 6px 16px -6px rgba(37, 99, 235, 0.25);
}

.theme-orb {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: linear-gradient(135deg, #38bdf8, #3b82f6);
}

.theme-orb.dark {
  background: linear-gradient(135deg, #a78bfa, #38bdf8);
}

.env-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--glass-border-strong);
  border-radius: 20px;
  padding: 4px 12px;
  color: var(--text-2);
  font-size: 12px;
  background: var(--glass-pill);
  backdrop-filter: blur(10px);
  font-weight: 500;
}

.env-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--success);
}

.env-dot.off { background: var(--danger); }

.user { display: flex; align-items: center; gap: 9px; }

.avatar {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  background: linear-gradient(135deg, #60a5fa, #2563eb);
  color: #fff;
  display: grid;
  place-items: center;
  font-weight: 650;
  font-size: 13px;
  box-shadow: 0 4px 12px -2px rgba(37, 99, 235, 0.4), inset 0 1px 0 rgba(255, 255, 255, 0.45);
}

.user-name { font-size: 13px; font-weight: 600; line-height: 1.2; color: var(--text); }
.user-role { font-size: 11px; color: var(--muted); margin-top: 2px; }

.content {
  background: transparent;
  overflow-y: auto;
  padding: 0;
}
.content :deep(.page-container) { padding: 24px 28px 40px; }

.glass-route-enter-active,
.glass-route-leave-active {
  transition: opacity 0.2s cubic-bezier(0.16, 1, 0.3, 1), transform 0.22s cubic-bezier(0.16, 1, 0.3, 1);
}
.glass-route-enter-from {
  opacity: 0;
  transform: translateY(6px);
}
.glass-route-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}
</style>
