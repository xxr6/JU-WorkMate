<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { RouterView, useRoute } from "vue-router";
import {
  House,
  FolderOpened,
  DocumentChecked,
  ChatDotRound,
  OfficeBuilding,
  Key,
  DataAnalysis,
  Setting,
  Upload,
  Collection,
  Files,
} from "@element-plus/icons-vue";
import zhCn from "element-plus/es/locale/lang/zh-cn";
import { useSession } from "./stores/session";
const session = useSession(),
  route = useRoute(),
  online = ref(false),
  signingOut = ref(false),
  mobileOpen = ref(false);
const active = computed(() =>
  route.path === "/organization" && route.query.tab
    ? `${route.path}?tab=${route.query.tab}`
    : route.path,
);
let timer: ReturnType<typeof setInterval>;
async function health() {
  try {
    online.value = (await fetch("/api/v1/health/ready")).ok;
  } catch {
    online.value = false;
  }
}
async function exit() {
  signingOut.value = true;
  try {
    await session.logout();
  } catch {
  } finally {
    signingOut.value = false;
  }
}
onMounted(() => {
  health();
  timer = setInterval(health, 15000);
});
onUnmounted(() => clearInterval(timer));
</script>
<template>
  <el-config-provider :locale="zhCn"
    ><div class="shell console-shell">
      <aside :class="{ 'mobile-open': mobileOpen }">
        <div class="brand">
          <span class="mark">J</span>
          <div>WorkMate<span class="sub">ENTERPRISE KNOWLEDGE</span></div>
          <button
            v-if="mobileOpen"
            class="mobile-nav-close"
            aria-label="关闭导航"
            @click="mobileOpen = false"
          >
            ×
          </button>
        </div>
        <div class="workspace">
          <span class="tenant-label">{{
            session.me?.tenant_name || "企业知识空间"
          }}</span><small>{{
            session.me?.demo_mode ? "DEMO" : "WORKSPACE"
          }}</small>
        </div>
        <el-menu
          v-if="session.me"
          router
          :default-active="active"
          :default-openeds="['knowledge']"
          class="side-menu"
          @select="mobileOpen = false"
        >
          <el-menu-item index="/"
            ><el-icon><House /></el-icon><span>工作台</span></el-menu-item
          >
          <el-sub-menu index="knowledge"
            ><template #title
              ><el-icon><FolderOpened /></el-icon><span>知识库</span></template
            >
            <el-menu-item index="/knowledge">我的知识库</el-menu-item
            ><el-menu-item index="/documents">文档与版本</el-menu-item>
            <el-menu-item v-if="session.can('document.upload')" index="/upload"
              ><el-icon><Upload /></el-icon>上传文档</el-menu-item
            >
            <el-menu-item index="/archives"
              ><el-icon><Files /></el-icon>归档文档</el-menu-item
            >
            <el-menu-item v-if="session.can('kb.manage')" index="/libraries"
              >知识库维护</el-menu-item
            >
          </el-sub-menu>
          <el-menu-item v-if="session.can('document.approve')" index="/reviews"
            ><el-icon><DocumentChecked /></el-icon
            ><span>审核中心</span></el-menu-item
          >
          <el-menu-item v-if="session.can('document.read')" index="/chat"
            ><el-icon><ChatDotRound /></el-icon
            ><span>智能问答</span></el-menu-item
          >
          <el-sub-menu
            v-if="session.can('organization.read')"
            index="organization"
            ><template #title
              ><el-icon><OfficeBuilding /></el-icon
              ><span>组织管理</span></template
            >
            <el-menu-item index="/organization?tab=companies"
              >公司与部门</el-menu-item
            ><el-menu-item index="/organization?tab=positions"
              >岗位管理</el-menu-item
            ><el-menu-item
              v-if="session.can('member.manage')"
              index="/organization?tab=members"
              >人员管理</el-menu-item
            ><el-menu-item index="/organization?tab=assignments"
              >任职管理</el-menu-item
            >
          </el-sub-menu>
          <el-menu-item v-if="session.can('role.manage')" index="/access"
            ><el-icon><Key /></el-icon><span>角色权限</span></el-menu-item
          >
          <el-menu-item v-if="session.can('audit.read')" index="/audit"
            ><el-icon><DataAnalysis /></el-icon
            ><span>审计中心</span></el-menu-item
          >
          <el-menu-item v-if="session.can('system.manage')" index="/operations"
            ><el-icon><Setting /></el-icon><span>系统运维</span></el-menu-item
          >
        </el-menu>
        <div v-else class="side-intro">
          企业知识，有序连接<br />让每次访问有据可查
        </div>
        <div class="side-bottom">
          <span :class="['dot', { ok: online }]"></span
          >{{ online ? "服务运行正常" : "服务连接中" }}
          <p>安全隔离 · 版本追溯 · 智能检索</p>
        </div>
      </aside>
      <button
        v-if="mobileOpen"
        class="mobile-nav-backdrop"
        aria-label="关闭导航遮罩"
        @click="mobileOpen = false"
      ></button>
      <main>
        <header>
          <div class="breadcrumb">
            <el-button
              class="mobile-menu"
              text
              @click="mobileOpen = !mobileOpen"
              >☰</el-button
            >工作空间 <span>/</span>{{ route.meta.title }}
          </div>
          <div class="account" v-if="session.me">
            <el-tag type="info" effect="plain">{{
              session.me.tenant_name
            }}</el-tag><el-avatar :size="30">{{
              session.me.login_name.slice(0, 1).toUpperCase()
            }}</el-avatar
            ><span>{{ session.me.login_name }}</span
            ><el-button text @click="exit" :loading="signingOut"
              >切换租户 / 退出</el-button
            >
          </div>
        </header>
        <section class="content">
          <el-alert
            v-if="session.error"
            :title="session.error"
            type="error"
            show-icon
            closable
            @close="session.error = ''"
          />
          <RouterView v-slot="{ Component }"
            ><transition name="route-fade" mode="out-in"
              ><div
                class="route-surface"
                :key="`${session.me?.tenant_id || 'guest'}:${session.me?.member_id || ''}:${route.fullPath}`"
              >
                <component :is="Component" /></div></transition
          ></RouterView>
        </section>
      </main></div
  ></el-config-provider>
</template>
