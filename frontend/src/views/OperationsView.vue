<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, type Row } from "../api/client";
const data = ref<Row | null>(null),
  error = ref("");
async function load() {
  try {
    data.value = await api("/operations");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
onMounted(load);
</script>
<template>
  <div>
    <div class="heading">
      <div class="eyebrow">OPERATIONS CENTER</div>
      <h1>系统运维</h1>
      <p>当前租户的任务状态与服务配置，配置页面不展示凭据。</p>
    </div>
    <el-alert v-if="error" :title="error" type="error" />
    <section class="card" v-if="data">
      <div class="toolbar">
        <h2>服务运行概览</h2>
        <el-button @click="load">刷新状态</el-button>
      </div>
      <el-descriptions :column="2" border
        ><el-descriptions-item label="服务版本">{{
          data.service_version
        }}</el-descriptions-item
        ><el-descriptions-item label="数据库"
          ><el-tag :type="data.database_ready ? 'success' : 'danger'">{{
            data.database_ready ? "就绪" : "异常"
          }}</el-tag></el-descriptions-item
        ><el-descriptions-item label="对象存储">{{
          data.storage_enabled ? "启用" : "未启用"
        }}</el-descriptions-item
        ><el-descriptions-item label="外部模型">{{
          data.external_processing_enabled ? "按策略启用" : "默认关闭"
        }}</el-descriptions-item
        ><el-descriptions-item label="最近任务更新">{{
          data.last_job_update
            ? new Date(data.last_job_update).toLocaleString()
            : "暂无任务"
        }}</el-descriptions-item></el-descriptions
      >
      <h3>本租户入库任务</h3>
      <el-table :data="data.jobs" empty-text="暂无入库任务"
        ><el-table-column prop="status" label="状态" /><el-table-column
          prop="count"
          label="数量" /></el-table
      ><el-alert
        title="失败任务可在文档版本详情中查看原因并重试；本地日志位于 logs 目录。"
        type="info"
        :closable="false"
      />
    </section>
  </div>
</template>
