<script setup lang="ts">
import { reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { useSession } from "../stores/session";
const session = useSession(),
  router = useRouter();
const form = reactive({ tenant_id: "", login_name: "", password: "" }),
  busy = ref(false),
  error = ref("");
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
  <div class="heading">
    <div class="eyebrow">ENTERPRISE KNOWLEDGE</div>
    <h1>欢迎回到知识空间</h1>
    <p>在受控的组织边界中，让企业知识连接每个人。</p>
  </div>
  <section class="login card">
    <h2>登录工作空间</h2>
    <p>使用所属集团的租户 ID 和个人账号登录。</p>
    <form @submit.prevent="login">
      <label
        >租户 ID<input
          v-model.trim="form.tenant_id"
          required
          pattern="[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
          placeholder="完整的租户 UUID"
          autocomplete="organization"
      /></label>
      <label
        >账号<input
          v-model.trim="form.login_name"
          required
          autocomplete="username"
      /></label>
      <label
        >密码<input
          v-model="form.password"
          required
          type="password"
          autocomplete="current-password"
      /></label>
      <p v-if="error" class="alert error" role="alert">{{ error }}</p>
      <button class="primary" :disabled="busy">
        {{ busy ? "验证身份中…" : "登录" }}
      </button>
    </form>
    <p class="hint">开发账号信息位于本机 runtime/dev-access.json。</p>
  </section>
</template>
