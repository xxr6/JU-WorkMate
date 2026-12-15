<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { RouterLink, RouterView, useRoute } from "vue-router";
import { useSession } from "./stores/session";
const session = useSession(),
  route = useRoute(),
  online = ref(false),
  signingOut = ref(false);
const links = computed(() =>
  [
    ["/", "⌂", "工作台", ""],
    ["/documents", "▦", "知识文档", ""],
    ["/upload", "↥", "上传文档", "document.upload"],
    ["/reviews", "✓", "审核与发布", "document.approve"],
    ["/chat", "◌", "知识问答", "document.read"],
    ["/organization", "⌘", "组织与人员", "organization.read"],
    ["/access", "◇", "角色与权限", "role.manage"],
    ["/libraries", "▤", "知识库与策略", "kb.manage"],
    ["/audit", "◎", "审计追踪", "audit.read"],
  ].filter((l) => !l[3] || session.can(l[3])),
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
    /* Local session is cleared even if the server is unavailable. */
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
  <div class="shell">
    <aside>
      <div class="brand">
        <span class="mark">J</span>
        <div>JWM<span class="sub">KNOWLEDGE WORKSPACE</span></div>
      </div>
      <div class="workspace">
        <span class="tenant-label">{{
          session.me?.tenant_name || "企业知识空间"
        }}</span><small>LOCAL</small>
      </div>
      <nav aria-label="主导航" v-if="session.me">
        <RouterLink
          v-for="l in links"
          :key="l[0]"
          :to="l[0]"
          :class="{ active: route.path === l[0] }"
          ><span aria-hidden="true">{{ l[1] }}</span
          >{{ l[2] }}</RouterLink
        >
      </nav>
      <div v-else class="side-intro">
        让知识有序沉淀<br />让每次访问有据可查
      </div>
      <div class="side-bottom">
        <span :class="['dot', { ok: online }]"></span
        >{{ online ? "服务已连接" : "服务连接中" }}
        <p>企业知识与组织权限<br />开发环境 · P5</p>
      </div>
    </aside>
    <main>
      <header>
        <div class="breadcrumb">
          企业知识空间 <span>/</span>{{ route.meta.title }}
        </div>
        <div class="account" v-if="session.me">
          <span
            >{{ session.me.login_name }} · 密级
            {{ session.me.clearance_level }}</span
          ><button @click="exit" :disabled="signingOut">切换租户 / 退出</button>
        </div>
      </header>
      <section class="content">
        <p v-if="session.error" role="alert" class="alert error">
          {{ session.error }}<button @click="session.error = ''">关闭</button>
        </p>
        <RouterView v-slot="{ Component }"
          ><component
            :is="Component"
            :key="`${session.me?.tenant_id || 'guest'}:${session.me?.member_id || ''}:${route.path}`"
        /></RouterView>
      </section>
    </main>
  </div>
</template>
