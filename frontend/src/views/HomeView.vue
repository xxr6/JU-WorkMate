<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useSession } from "../stores/session";
import { api, type Row } from "../api/client";
import {
  Collection,
  Document,
  EditPen,
  Clock,
  DocumentChecked,
  Right,
} from "@element-plus/icons-vue";
const session = useSession(),
  router = useRouter(),
  data = ref<Row | null>(null),
  error = ref("");
onMounted(async () => {
  try {
    await session.load();
    data.value = await api("/dashboard");
  } catch (e) {
    error.value = (e as Error).message;
  }
});
</script>
<template>
  <div class="home-page">
    <div
      class="welcome-banner"
      v-motion
      :initial="{ opacity: 0, y: 12 }"
      :enter="{ opacity: 1, y: 0, transition: { duration: 280 } }"
    >
      <div>
        <div class="eyebrow">YOUR KNOWLEDGE, CONNECTED</div>
        <h1>你好，{{ session.me?.login_name }} <span class="wave">✦</span></h1>
        <p>让每一份知识，都成为团队前进的力量。</p>
        <el-button
          type="primary"
          size="large"
          v-if="session.can('document.read')"
          @click="router.push('/chat')"
          >开始智能问答 <el-icon class="el-icon--right"><Right /></el-icon
        ></el-button>
      </div>
      <div class="welcome-visual" aria-hidden="true">
        <el-icon><Collection /></el-icon><span class="orbit one"></span
        ><span class="orbit two"></span>
      </div>
    </div>
    <el-alert
      v-if="error"
      :title="error"
      type="error"
      show-icon
      :closable="false"
    />
    <el-skeleton v-if="!data && !error" :rows="3" animated />
    <div v-if="data" class="metric-grid">
      <div class="metric-card" @click="router.push('/knowledge')">
        <el-icon class="metric-icon purple"><Collection /></el-icon
        ><span>我的知识库</span><strong>{{ data.libraries }}</strong
        ><small>按当前访问权限展示</small>
      </div>
      <div class="metric-card" @click="router.push('/documents')">
        <el-icon class="metric-icon blue"><Document /></el-icon
        ><span>可检索文档</span><strong>{{ data.readable_documents }}</strong
        ><small>已发布且当前有效</small>
      </div>
      <div
        class="metric-card"
        v-if="session.can('document.upload')"
        @click="router.push('/documents?status=DRAFT')"
      >
        <el-icon class="metric-icon amber"><EditPen /></el-icon
        ><span>我的草稿</span><strong>{{ data.my_drafts }}</strong
        ><small>等待你手动提交审核</small>
      </div>
      <div
        class="metric-card"
        v-if="session.can('document.approve')"
        @click="router.push('/reviews')"
      >
        <el-icon class="metric-icon green"><DocumentChecked /></el-icon
        ><span>待我审核</span><strong>{{ data.pending_reviews }}</strong
        ><small>不包含本人上传内容</small>
      </div>
      <div
        class="metric-card"
        v-else-if="session.can('document.upload')"
        @click="router.push('/documents?status=SUBMITTED')"
      >
        <el-icon class="metric-icon green"><Clock /></el-icon
        ><span>我的审核中</span><strong>{{ data.my_submitted }}</strong
        ><small>已提交，等待管理员审批</small>
      </div>
    </div>
    <div class="dashboard-grid">
      <section class="card">
        <div class="toolbar">
          <h2>我的知识空间</h2>
          <el-button link type="primary" @click="router.push('/knowledge')"
            >查看全部 →</el-button
          >
        </div>
        <div
          class="library-shortcut"
          v-for="b in session.bases.slice(0, 5)"
          :key="b.id"
          @click="router.push('/documents?kb=' + b.id)"
        >
          <div class="folder-tile">
            <el-icon><Collection /></el-icon>
          </div>
          <div>
            <strong>{{ b.name }}</strong>
            <p>
              密级 {{ b.classification_floor }} · {{ b.region.toUpperCase() }}
            </p>
          </div>
          <el-icon><Right /></el-icon>
        </div>
        <el-empty
          v-if="!session.bases.length"
          description="暂无可访问的知识库，请联系管理员分配范围"
          :image-size="80"
        />
      </section>
      <section class="card">
        <div class="toolbar">
          <h2>
            {{
              session.can("document.approve")
                ? "审核与发布流程"
                : "我的知识贡献"
            }}
          </h2>
          <el-tag type="info">全程可追溯</el-tag>
        </div>
        <el-steps direction="vertical" :active="1" class="workflow-steps"
          ><el-step
            title="保存草稿"
            description="上传文件后保留为草稿，可配置部门和时效。" /><el-step
            title="手动提交审核"
            description="确认内容后点击提交审核，审核人才能收到待办。" /><el-step
            title="审批与索引"
            description="独立管理员审核，后台完成解析和向量索引。" /><el-step
            title="发布生效"
            description="仅当前已发布版本参与问答，旧版进入归档。" /></el-steps
        ><el-button
          v-if="session.can('document.upload')"
          @click="router.push('/upload')"
          type="primary"
          plain
          >上传我的第一份知识</el-button
        >
      </section>
    </div>
  </div>
</template>
