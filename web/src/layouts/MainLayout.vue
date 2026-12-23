<template>
  <el-container class="layout">
    <el-aside width="232px" class="aside">
      <div class="brand">
        <div class="brand-logo">云</div>
        <div class="brand-text">
          <div class="brand-name">云集优选</div>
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
            :class="{ active: route.path === item.path }"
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
          <span class="env-tag">
            <span class="env-dot" :class="{ off: !online }" />
            {{ online ? '云集 AI 引擎在线' : '后端离线' }}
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
          <keep-alive :max="6">
            <component :is="Component" :key="route.path" />
          </keep-alive>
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

const allRoutes = computed(() =>
  router
    .getRoutes()
    .find((r) => r.path === '/')!
    .children!.filter((r) => r.meta && !r.meta.hidden)
    .map((r) => ({
      path: `/${r.path}`,
      title: r.meta!.title as string,
      icon: r.meta!.icon as string,
    })),
)

// 菜单分组：按运营动线排，找功能不用在整个列表里扫
const GROUP_MAP: { name: string; paths: string[] }[] = [
  { name: '经营概览', paths: ['/dashboard', '/inventory'] },
  { name: '商品与订单', paths: ['/products', '/orders'] },
  { name: 'AI 增长', paths: ['/content', '/knowledge', '/service', '/agent-monitor'] },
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
.layout { height: 100vh; background: var(--bg); }

/* ---------------- 侧栏：浅色，跟参考后台一致 ---------------- */
.aside {
  background: #fff;
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
}

.brand { display: flex; align-items: center; gap: 11px; padding: 20px 18px 14px; }

.brand-logo {
  width: 38px;
  height: 38px;
  border-radius: 11px;
  background: linear-gradient(135deg, #5b8cff, #2f6bff);
  display: grid;
  place-items: center;
  color: #fff;
  font-weight: 700;
  font-size: 17px;
  box-shadow: 0 4px 10px -2px rgba(47, 107, 255, 0.45);
  flex: none;
}

.brand-name { font-weight: 720; font-size: 15.5px; color: var(--text); letter-spacing: -0.2px; }
.brand-sub { color: var(--muted); font-size: 11.5px; margin-top: 3px; }

.nav-scroll { flex: 1; overflow: hidden; }

.nav-group { padding: 6px 12px 2px; }

.nav-group-title {
  font-size: 11px;
  color: #a4abbd;
  font-weight: 600;
  letter-spacing: 0.8px;
  padding: 10px 10px 6px;
}

.nav-item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 10px;
  height: 42px;
  padding: 0 12px;
  border-radius: 10px;
  color: var(--text-2);
  text-decoration: none;
  font-size: 13.5px;
  margin-bottom: 3px;
  transition: background 0.16s ease, color 0.16s ease, transform 0.16s ease;
}

.nav-item:hover { background: #f4f7fc; color: var(--brand); }

.nav-item.active {
  background: linear-gradient(90deg, var(--brand-50), rgba(239, 246, 255, 0.45));
  color: var(--brand);
  font-weight: 620;
}

.nav-item.active::before {
  content: '';
  position: absolute;
  left: 0;
  top: 9px;
  bottom: 9px;
  width: 3.5px;
  border-radius: 0 4px 4px 0;
  background: var(--brand);
}

.nav-item.active .nav-icon { color: var(--brand); }

.nav-icon { font-size: 17px; color: #98a1b8; flex: none; }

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
  border-top: 1px solid var(--border);
  display: flex;
  align-items: center;
  gap: 7px;
}

.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--success);
  box-shadow: 0 0 0 3px rgba(18, 183, 106, 0.16);
}

.dot.off { background: var(--danger); box-shadow: 0 0 0 3px rgba(240, 68, 56, 0.16); }

/* ---------------- 顶栏 ---------------- */
.header {
  height: 62px;
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: saturate(180%) blur(8px);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 26px;
}

.crumb { font-size: 13.5px; display: flex; align-items: center; gap: 8px; }
.crumb-root { color: var(--muted); }
.crumb-sep { color: #d3d8e6; }
.crumb-cur { font-weight: 650; color: var(--text); }

.header-right { display: flex; align-items: center; gap: 14px; font-size: 13px; }

.today { color: var(--muted); }

.env-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border-strong);
  border-radius: 20px;
  padding: 4px 12px;
  color: var(--text-2);
  font-size: 12px;
  background: #ffffff;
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
  box-shadow: 0 3px 10px -2px rgba(37, 99, 235, 0.35);
}

.user-name { font-size: 13px; font-weight: 600; line-height: 1.2; }
.user-role { font-size: 11px; color: var(--muted); margin-top: 2px; }

.content {
  background:
    radial-gradient(ellipse 80% 340px at 50% -120px, rgba(37, 99, 235, 0.055), transparent 72%),
    var(--bg);
  overflow-y: auto;
  padding: 0;
}
.content :deep(.page-container) { padding: 24px 28px 40px; }
</style>
