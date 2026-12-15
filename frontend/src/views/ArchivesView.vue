<script setup lang="ts">
import { onMounted, ref } from "vue";
import { allPages, request, type Row } from "../api/client";
const rows = ref<Row[]>([]),
  loading = ref(false),
  error = ref("");
async function load() {
  loading.value = true;
  try {
    rows.value = await allPages("/archives");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
async function download(row: Row) {
  try {
    const r = await request("/versions/" + row.id + "/download");
    const url = URL.createObjectURL(await r.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = row.filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  } catch (e) {
    error.value = (e as Error).message;
  }
}
onMounted(load);
</script>
<template>
  <div>
    <div class="heading">
      <div class="eyebrow">KNOWLEDGE ARCHIVE</div>
      <h1>归档文档</h1>
      <p>已被新版本替换或撤回的发布记录。归档版本保留追溯，不参与智能问答。</p>
    </div>
    <el-alert v-if="error" :title="error" type="error" show-icon />
    <section class="card">
      <div class="toolbar">
        <h2>历史发布版本</h2>
        <el-button @click="load" :loading="loading">刷新归档</el-button>
      </div>
      <el-table
        :data="rows"
        v-loading="loading"
        stripe
        empty-text="暂无有权访问的归档版本"
        ><el-table-column
          prop="title"
          label="文档"
          min-width="230"
        /><el-table-column
          prop="kb_name"
          label="所属知识库"
          min-width="180"
        /><el-table-column label="版本" width="100"
          ><template #default="{ row }"
            ><el-tag type="info">v{{ row.version_no }}</el-tag></template
          ></el-table-column
        ><el-table-column
          prop="filename"
          label="文件"
          min-width="180"
        /><el-table-column label="归档状态" width="120"
          ><el-tag type="warning">历史版本</el-tag></el-table-column
        ><el-table-column label="操作" width="140"
          ><template #default="{ row }"
            ><el-button link type="primary" @click="download(row)"
              >下载归档原文</el-button
            ></template
          ></el-table-column
        ></el-table
      >
    </section>
  </div>
</template>
