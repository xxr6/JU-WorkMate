<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { useSession } from "../stores/session";
import { api, type Row } from "../api/client";
import { User, Lock, OfficeBuilding } from "@element-plus/icons-vue";
const session = useSession(),
  router = useRouter(),
  form = reactive({ tenant_id: "", login_name: "", password: "" }),
  busy = ref(false),
  error = ref(""),
  demo = ref<Row | null>(null);
onMounted(async () => {
  try {
    demo.value = await api("/demo/accounts", {}, false);
    form.tenant_id = demo.value!.tenant_id;
  } catch {
    /* Demo account discovery is deliberately unavailable in production. */
  }
});
function choose(account: Row) {
  form.login_name = account.login_name;
  form.password = account.password;
  form.tenant_id = demo.value!.tenant_id;
  error.value = "";
}
async function login() {
  busy.value = true;
  error.value = "";
  try {
    await session.login({ ...form });
    form.password = "";
    await router.replace("/");
  } catch (e) {
    error.value = (e as Error).message;
    form.password = "";
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <div class="login-layout">
    <div class="login-story">
      <div class="eyebrow">KNOWLEDGE WITHOUT SILOS</div>
      <h1>知识，连接团队的每一步。</h1>
      <p>
        一个安全、有序、可追溯的企业知识空间。<br />从文档沉淀，到每一次有依据的回答。
      </p>
      <div class="login-features">
        <span>✦ 多租户隔离</span><span>✦ 部门精细授权</span
        ><span>✦ 文档版本追溯</span>
      </div>
      <div class="login-illustration" aria-hidden="true">
        <div class="illustration-doc">
          W<span></span><span></span><span></span>
        </div>
        <div class="illustration-card">
          ✦<strong>让知识成为团队的力量</strong
          ><small>CONNECTED · GOVERNED · AUDITABLE</small>
        </div>
      </div>
    </div>
    <section class="card login login-panel">
      <div class="eyebrow">WELCOME TO WORKMATE</div>
      <h2>登录工作空间</h2>
      <p>{{ demo ? demo.company : "使用所属集团的租户和个人账号登录" }}</p>
      <el-alert
        v-if="error"
        :title="error"
        type="error"
        show-icon
        :closable="false"
      />
      <el-form label-position="top" @submit.prevent="login"
        ><el-form-item label="租户 ID" required
          ><el-input
            v-model.trim="form.tenant_id"
            :prefix-icon="OfficeBuilding"
            placeholder="租户 UUID"
            autocomplete="organization" /></el-form-item
        ><el-form-item label="账号" required
          ><el-input
            v-model.trim="form.login_name"
            :prefix-icon="User"
            autocomplete="username"
            placeholder="输入账号" /></el-form-item
        ><el-form-item label="密码" required
          ><el-input
            v-model="form.password"
            :prefix-icon="Lock"
            type="password"
            show-password
            autocomplete="current-password"
            placeholder="输入密码"
            @keyup.enter="login" /></el-form-item
        ><el-button
          type="primary"
          size="large"
          native-type="submit"
          :loading="busy"
          style="width: 100%"
          :disabled="!form.tenant_id || !form.login_name || !form.password"
          >登录工作空间 →</el-button
        ></el-form
      >
      <section v-if="demo" class="demo-selector">
        <div class="toolbar">
          <h3>互联网公司模拟账号</h3>
          <el-tag size="small" type="warning">仅限本地演示</el-tag>
        </div>
        <p class="hint">点击账号填入；不同岗位将看到不同知识库和菜单。</p>
        <div class="demo-account-grid">
          <button
            v-for="a in demo.accounts"
            :key="a.login_name"
            class="demo-account"
            @click="choose(a)"
          >
            <strong>{{ a.label }}</strong><span
              >{{ a.login_name }} / {{ a.password }}</span
            ><small>{{ a.department }}</small>
          </button>
        </div>
      </section>
    </section>
  </div>
</template>
