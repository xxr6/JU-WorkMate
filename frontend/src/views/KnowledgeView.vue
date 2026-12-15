<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { FolderOpened, Right, Search } from "@element-plus/icons-vue";
import { useSession } from "../stores/session";
const session = useSession(),
  router = useRouter(),
  search = ref(""),
  error = ref(""),
  loading = ref(true);
const rows = computed(() =>
  session.bases.filter((b) =>
    b.name.toLowerCase().includes(search.value.toLowerCase()),
  ),
);
const labels: Record<string, string> = {
  LEGACY: "显式授权",
  TENANT: "租户内公开",
  COMPANY: "公司内部",
  DEPARTMENT: "指定部门",
};
onMounted(async () => {
  try {
    await session.load();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
});
</script>
<template>
  <div>
    <div class="heading">
      <div class="eyebrow">KNOWLEDGE SPACES</div>
      <h1>我的知识库</h1>
      <p>这里仅展示当前账号有权访问或维护的知识库。</p>
    </div>
    <el-alert v-if="error" :title="error" type="error" />
    <div class="toolbar">
      <el-input
        v-model="search"
        :prefix-icon="Search"
        placeholder="搜索知识库名称"
        clearable
        style="max-width: 320px"
      /><el-button
        v-if="session.can('kb.manage')"
        type="primary"
        @click="router.push('/libraries')"
        >维护知识库</el-button
      >
    </div>
    <el-skeleton v-if="loading" :rows="4" animated />
    <div class="knowledge-grid">
      <el-card
        v-for="b in rows"
        :key="b.id"
        shadow="hover"
        class="knowledge-card"
        ><div class="toolbar">
          <div class="folder-tile">
            <el-icon><FolderOpened /></el-icon>
          </div>
          <el-tag :type="b.status === 'ACTIVE' ? 'success' : 'info'">{{
            b.status === "ACTIVE" ? "生效中" : "已停用"
          }}</el-tag>
        </div>
        <h2>{{ b.name }}</h2>
        <p>
          {{ labels[b.visibility] || "显式授权"
          }}{{ b.include_descendants ? " · 包含下属部门" : "" }}
        </p>
        <div class="kb-tags">
          <el-tag type="info" effect="plain"
            >密级 {{ b.classification_floor }}</el-tag
          ><el-tag type="info" effect="plain">{{
            b.region.toUpperCase()
          }}</el-tag>
        </div>
        <el-divider /><el-button
          link
          type="primary"
          @click="router.push('/documents?kb=' + b.id)"
          >查看文档与版本 <el-icon><Right /></el-icon></el-button
      ></el-card>
    </div>
    <el-empty
      v-if="!loading && !rows.length"
      description="没有匹配的可访问知识库"
    />
  </div>
</template>
