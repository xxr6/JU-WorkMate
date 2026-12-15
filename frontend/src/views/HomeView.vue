<script setup lang="ts">
import { onMounted, ref } from "vue";
import { RouterLink } from "vue-router";
import { useSession } from "../stores/session";
import { api, type Row } from "../api/client";
const session = useSession(),
  documents = ref<Row[]>([]),
  loading = ref(true),
  error = ref("");
onMounted(async () => {
  try {
    await session.load();
    if (session.bases[0])
      documents.value = await api(
        `/knowledge-bases/${session.bases[0].id}/documents?limit=50`,
      );
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
});
</script>
<template>
  <div class="heading">
    <div class="eyebrow">YOUR KNOWLEDGE WORKSPACE</div>
    <h1>知识，从这里流动</h1>
    <p>
      {{ session.me?.tenant_name }} · {{ session.me?.region }} 区域 ·
      当前会话仅属于此租户
    </p>
  </div>
  <p v-if="error" class="alert error" role="alert">{{ error }}</p>
  <div class="stats">
    <div class="stat">
      <span>可访问的知识库</span><strong>{{ session.bases.length }}</strong>
    </div>
    <div class="stat">
      <span>首个知识库文档（最近 50 条）</span
      ><strong>{{ loading ? "…" : error ? "—" : documents.length }}</strong>
    </div>
    <div class="stat">
      <span>其中已发布</span
      ><strong>{{
        loading
          ? "…"
          : error
            ? "—"
            : documents.filter((d) => d.current_version_id).length
      }}</strong>
    </div>
  </div>
  <div class="dashboard-grid">
    <section class="card">
      <div class="eyebrow">START WITH A QUESTION</div>
      <h2>让知识成为工作的依据</h2>
      <p>检索已审核、生效的最新版本，每个回答都能定位来源。</p>
      <RouterLink
        class="button primary"
        to="/chat"
        v-if="session.can('document.read')"
        >进入知识问答 →</RouterLink
      >
    </section>
    <section class="card">
      <h2>我的知识库</h2>
      <ul class="simple-list">
        <li v-for="kb in session.bases" :key="kb.id">
          <RouterLink :to="{ path: '/documents', query: { kb: kb.id } }">{{
            kb.name
          }}</RouterLink><span
            >{{ kb.region }} · 最低密级 {{ kb.classification_floor }}</span
          >
        </li>
      </ul>
      <p v-if="!session.bases.length" class="empty">暂未分配知识库访问权限</p>
    </section>
  </div>
  <section class="card">
    <h2>处理与访问规则</h2>
    <div class="rule-grid">
      <p>
        <strong>01　审核后生效</strong
        ><br />上传后先保存草稿，提交审核后进行异步解析与索引。
      </p>
      <p>
        <strong>02　按当前权限访问</strong
        ><br />历史回答、引用和原文件读取时均重新检查权限。
      </p>
      <p>
        <strong>03　明确的模型边界</strong
        ><br />默认使用本地摘录；外部模型需多层策略明确授权。
      </p>
    </div>
  </section>
</template>
