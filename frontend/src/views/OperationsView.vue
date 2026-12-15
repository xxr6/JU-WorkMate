<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  Refresh,
  Cpu,
  Monitor,
  Coin,
  Connection,
  Link,
} from "@element-plus/icons-vue";
import { api, type Row } from "../api/client";
const data = ref<Row | null>(null),
  error = ref(""),
  loading = ref(false),
  auto = ref(true);
const host = computed(() => data.value?.host);
const healthy = computed(
  () => data.value?.summary.available === data.value?.summary.required,
);
const labels: Record<string, string> = {
  up: "运行正常",
  down: "检测失败",
  unconfigured: "未配置",
  disabled: "已关闭",
  unchecked: "未检测",
};
const tone = (s: string) =>
  s === "up" ? "success" : s === "down" ? "danger" : "info";
const color = (n: number) =>
  n >= 85 ? "#ee6b73" : n >= 65 ? "#e2ad36" : "#4caf91";
const bytes = (n: number) =>
  n == null ? "—" : `${(n / 1024 ** 3).toFixed(2)} GB`;
const percent = (n: number | null) => (n == null ? "—" : `${n.toFixed(1)}%`);
const date = (s: string) => (s ? new Date(s).toLocaleString() : "—");
function duration(n: number) {
  if (n == null) return "—";
  const m = Math.floor(n / 60);
  return m >= 60
    ? `${Math.floor(m / 60)} 小时 ${m % 60} 分`
    : `${m} 分 ${Math.floor(n % 60)} 秒`;
}
let disposed = false;
let timer: ReturnType<typeof setInterval> | undefined;
async function load() {
  if (loading.value) return;
  loading.value = true;
  try {
    const result = await api("/operations");
    if (!disposed) {
      data.value = result;
      error.value = "";
    }
  } catch (e) {
    if (!disposed) error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
onMounted(() => {
  load();
  timer = setInterval(() => {
    if (auto.value && !document.hidden) load();
  }, 15000);
});
onUnmounted(() => {
  disposed = true;
  clearInterval(timer);
});
</script>
<template>
  <div
    class="ops-page"
    v-motion
    :initial="{ opacity: 0, y: 12 }"
    :enter="{ opacity: 1, y: 0 }"
  >
    <div class="ops-heading">
      <div class="heading">
        <div class="eyebrow">OPERATIONS CENTER</div>
        <h1>系统运维</h1>
        <p>基础设施可用性与 API 所在主机资源，一处掌握系统运行情况。</p>
      </div>
      <div class="ops-controls">
        <el-switch v-model="auto" aria-label="自动刷新" /><span
          >自动刷新 · 15s</span
        ><el-button
          type="primary"
          :icon="Refresh"
          :loading="loading"
          @click="load"
          >立即刷新</el-button
        >
      </div>
    </div>
    <el-alert
      v-if="error"
      :title="`刷新失败：${error}`"
      description="保留上次检测结果，请以检测时间为准。"
      type="error"
      :closable="false"
      show-icon
    />
    <el-skeleton v-if="!data && loading" :rows="10" animated />
    <template v-if="data">
      <el-alert
        :type="error ? 'warning' : healthy ? 'success' : 'warning'"
        :closable="false"
        show-icon
      >
        <template #title
          >{{
            error
              ? "当前结果尚未更新"
              : healthy
                ? "核心服务运行正常"
                : "部分核心服务需要关注"
          }}
          · {{ data.summary.available }}/{{
            data.summary.required
          }}
          项可用</template
        >
        最近检测：{{ date(data.checked_at) }} · 采集耗时
        {{ data.duration_ms }} ms · 外部模型不计入核心服务
      </el-alert>
      <div v-if="host" class="metrics-grid">
        <section class="metric-card">
          <div class="metric-top">
            <span
              ><el-icon><Cpu /></el-icon> CPU 使用率</span
            ><strong>{{ percent(host.cpu_percent) }}</strong>
          </div>
          <el-progress
            :percentage="host.cpu_percent ?? 0"
            :show-text="false"
            :color="color(host.cpu_percent)"
            :stroke-width="9"
          />
          <p class="metric-hint">
            {{ host.logical_cores }} 个逻辑核心 ·
            {{ host.physical_cores ?? "—" }} 个物理核心
          </p>
          <div class="core-list">
            <div
              v-for="(value, index) in host.cpu_cores"
              :key="index"
              class="core-row"
            >
              <span>C{{ Number(index) + 1 }}</span
              ><el-progress
                :percentage="value"
                :show-text="false"
                :color="color(value)"
              /><small>{{ percent(value) }}</small>
            </div>
          </div>
        </section>
        <section class="metric-card">
          <div class="metric-top">
            <span
              ><el-icon><Coin /></el-icon> 内存使用率</span
            ><strong>{{ percent(host.memory.percent) }}</strong>
          </div>
          <el-progress
            :percentage="host.memory.percent"
            :show-text="false"
            :color="color(host.memory.percent)"
            :stroke-width="9"
          />
          <p class="metric-hint">
            已用 {{ bytes(host.memory.used) }} · 可用
            {{ bytes(host.memory.available) }}
          </p>
          <p class="metric-hint">总计 {{ bytes(host.memory.total) }}</p>
          <div class="metric-divider" />
          <div class="metric-top">
            <span>交换分区</span><b>{{ percent(host.swap.percent) }}</b>
          </div>
          <el-progress
            :percentage="host.swap.percent"
            :show-text="false"
            :color="color(host.swap.percent)"
          />
          <p class="metric-hint">
            已用 {{ bytes(host.swap.used) }} / {{ bytes(host.swap.total) }}
          </p>
        </section>
        <section class="metric-card">
          <div class="metric-top">
            <span
              ><el-icon><Monitor /></el-icon> 磁盘使用率</span
            ><el-tag type="info" size="small"
              >{{ host.disks.length }} 个挂载点</el-tag
            >
          </div>
          <div class="disk-list">
            <div v-for="disk in host.disks" :key="disk.mount" class="disk-row">
              <div class="metric-top">
                <span>{{ disk.mount }}</span
                ><b>{{ percent(disk.percent) }}</b>
              </div>
              <el-progress
                :percentage="disk.percent"
                :show-text="false"
                :color="color(disk.percent)"
                :stroke-width="9"
              />
              <p class="metric-hint">
                已用 {{ bytes(disk.used) }} · 可用 {{ bytes(disk.free) }}
              </p>
              <p class="metric-hint">总计 {{ bytes(disk.total) }}</p>
            </div>
          </div>
        </section>
        <section class="metric-card">
          <div class="metric-top">
            <span
              ><el-icon><Connection /></el-icon> API 进程内存</span
            ><strong>{{ host.process.memory_percent }}%</strong>
          </div>
          <el-progress
            :percentage="Math.min(100, host.process.memory_percent)"
            :show-text="false"
            color="#6378e8"
            :stroke-width="9"
          />
          <dl class="process-details">
            <div>
              <dt>进程 PID</dt>
              <dd>{{ host.process.pid }}</dd>
            </div>
            <div>
              <dt>常驻内存</dt>
              <dd>{{ (host.process.rss / 1024 ** 2).toFixed(1) }} MB</dd>
            </div>
            <div>
              <dt>线程数量</dt>
              <dd>{{ host.process.threads }}</dd>
            </div>
            <div>
              <dt>运行时长</dt>
              <dd>{{ duration(host.process.uptime_seconds) }}</dd>
            </div>
          </dl>
        </section>
      </div>
      <el-alert
        v-else
        title="主机指标采集失败，服务检测结果仍可查看。"
        type="warning"
        :closable="false"
      />
      <section class="card ops-section">
        <div class="section-heading">
          <div>
            <h2>基础服务</h2>
            <p>连接地址用于识别服务；管理入口独立配置，在新标签页打开。</p>
          </div>
          <el-tag effect="plain">只读检测</el-tag>
        </div>
        <div class="service-grid">
          <article
            v-for="service in data.services"
            :key="service.key"
            class="service-card"
          >
            <div class="service-title">
              <h3>
                <span class="status-dot" :class="service.status" />{{
                  service.name
                }}
              </h3>
              <el-tag :type="tone(service.status)" size="small">{{
                labels[service.status]
              }}</el-tag>
            </div>
            <div class="service-address">
              {{ service.endpoint || "尚未配置连接地址" }}
            </div>
            <p class="service-detail">{{ service.detail }}</p>
            <div class="service-footer">
              <span
                >{{ service.required ? "核心服务" : "可选模型"
                }}<template v-if="service.latency_ms != null">
                  · {{ service.latency_ms }} ms</template
                ></span
              ><el-link
                v-if="service.admin_url"
                :href="service.admin_url"
                target="_blank"
                rel="noopener noreferrer"
                type="primary"
                :icon="Link"
                >管理入口</el-link
              ><span v-else>管理入口未配置</span>
            </div>
            <a
              v-if="service.admin_url"
              class="admin-address"
              :href="service.admin_url"
              target="_blank"
              rel="noopener noreferrer"
              >{{ service.admin_url }}</a
            >
          </article>
        </div>
      </section>
      <section v-if="host" class="card ops-section">
        <h2>本机系统信息</h2>
        <el-descriptions :column="2" border class="system-info">
          <el-descriptions-item label="主机名">{{
            host.hostname
          }}</el-descriptions-item><el-descriptions-item label="操作系统">{{
            host.os
          }}</el-descriptions-item>
          <el-descriptions-item label="Python 版本">{{
            host.python
          }}</el-descriptions-item><el-descriptions-item label="CPU 核心"
            >{{ host.logical_cores }} 逻辑 /
            {{ host.physical_cores ?? "—" }} 物理</el-descriptions-item
          >
          <el-descriptions-item label="系统启动时间">{{
            date(host.boot_time)
          }}</el-descriptions-item><el-descriptions-item label="系统运行时长">{{
            duration(host.uptime_seconds)
          }}</el-descriptions-item>
          <el-descriptions-item label="API 启动时间">{{
            date(host.process.started_at)
          }}</el-descriptions-item><el-descriptions-item label="API 版本">{{
            data.service_version
          }}</el-descriptions-item>
        </el-descriptions>
        <p class="metric-hint">
          指标来自 API 所在主机；CPU 为短时采样，不包含远程服务器资源。
        </p>
      </section>
      <section class="card ops-section">
        <div class="section-heading">
          <h2>本租户入库任务</h2>
          <span class="metric-hint"
            >最近更新：{{ date(data.last_job_update) }}</span
          >
        </div>
        <el-table :data="data.jobs" empty-text="暂无入库任务"
          ><el-table-column prop="status" label="状态" /><el-table-column
            prop="count"
            label="数量"
        /></el-table>
        <p class="metric-hint">
          失败任务可在文档版本详情中查看原因并重试；本地日志位于 logs 目录。
        </p>
      </section>
    </template>
  </div>
</template>
<style scoped>
.ops-page {
  display: grid;
  gap: 22px;
}
.ops-heading,
.ops-controls,
.section-heading,
.metric-top,
.service-title,
.service-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.ops-heading .heading {
  margin-bottom: 0;
}
.ops-controls {
  flex-shrink: 0;
  color: #758197;
  font-size: 13px;
}
.metrics-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 18px;
}
.metric-card {
  background: white;
  border: 1px solid #e8edf5;
  border-radius: 18px;
  padding: 23px;
  min-width: 0;
  box-shadow: 0 4px 22px #26365704;
  transition:
    transform 0.2s,
    box-shadow 0.2s;
}
.metric-card:hover {
  transform: translateY(-3px);
  box-shadow: 0 8px 24px #2636570c;
}
.metric-top {
  margin-bottom: 17px;
  font-size: 13px;
  color: #758197;
}
.metric-top > span {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}
.metric-top strong {
  color: #25334d;
  font-size: clamp(23px, 2.1vw, 33px);
  letter-spacing: -1px;
}
.metric-top b {
  color: #394860;
  font-size: 19px;
}
.metric-hint {
  color: #8a94a6;
  font-size: 12px;
  line-height: 1.8;
  margin: 13px 0 0;
}
.metric-divider {
  margin: 25px 0 18px;
  border-top: 1px solid #eef1f6;
}
.core-list,
.disk-list {
  max-height: 185px;
  overflow-y: auto;
  scrollbar-width: thin;
  padding-right: 5px;
}
.core-list {
  margin-top: 16px;
}
.core-row {
  display: grid;
  grid-template-columns: 32px 1fr 44px;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  color: #8a94a6;
  font-size: 12px;
}
.core-row small {
  text-align: right;
}
.disk-row + .disk-row {
  border-top: 1px solid #eef1f6;
  padding-top: 16px;
  margin-top: 16px;
}
.process-details {
  margin: 22px 0 0;
  font-size: 13px;
}
.process-details div {
  display: flex;
  justify-content: space-between;
  padding: 10px 0;
}
dt {
  color: #8a94a6;
}
dd {
  margin: 0;
  color: #394860;
}
.ops-section {
  margin: 0;
  padding: 25px;
  min-width: 0;
}
.ops-section h2 {
  margin: 0 0 18px;
  font-size: 17px;
}
.section-heading h2 {
  margin: 0;
}
.section-heading {
  margin-bottom: 23px;
}
.section-heading p {
  color: #8a94a6;
  font-size: 13px;
  margin: 9px 0 0;
}
.service-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}
.service-card {
  border: 1px solid #e8edf5;
  background: #fcfdff;
  border-radius: 13px;
  padding: 18px;
  min-width: 0;
}
.service-title h3 {
  display: flex;
  align-items: center;
  gap: 9px;
  font-size: 15px;
  margin: 0;
}
.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #bdc5d3;
  flex-shrink: 0;
}
.status-dot.up {
  background: #4caf91;
  box-shadow: 0 0 0 4px #4caf9114;
}
.status-dot.down {
  background: #ee6b73;
}
.service-address {
  font-family: ui-monospace, monospace;
  font-size: 12px;
  color: #546580;
  background: #f0f3f9;
  padding: 11px;
  margin-top: 18px;
  border-radius: 7px;
  overflow-wrap: anywhere;
}
.service-detail {
  font-size: 12px;
  color: #8a94a6;
  line-height: 1.8;
  min-height: 43px;
}
.service-footer {
  font-size: 11px;
  color: #8a94a6;
  flex-wrap: wrap;
}
.admin-address {
  display: block;
  margin-top: 12px;
  color: #6378e8;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.system-info {
  overflow-x: auto;
}
@media (max-width: 1250px) {
  .metrics-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .service-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .ops-heading {
    align-items: flex-start;
    flex-direction: column;
  }
}
@media (max-width: 650px) {
  .metrics-grid,
  .service-grid {
    grid-template-columns: 1fr;
  }
  .ops-section {
    padding: 18px;
  }
  .ops-controls,
  .section-heading {
    flex-wrap: wrap;
  }
}
@media (prefers-reduced-motion: reduce) {
  .metric-card {
    transition: none;
  }
  .metric-card:hover {
    transform: none;
  }
}
</style>
