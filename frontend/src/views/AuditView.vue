<script setup lang="ts">
import { onMounted, reactive, ref } from "vue";
import { api, type Row } from "../api/client";
import { useSession } from "../stores/session";
const session = useSession(),
  events = ref<Row[]>([]),
  runs = ref<Row[]>([]),
  detail = ref<Row | null>(null),
  error = ref(""),
  busy = ref(false),
  tab = ref("events"),
  runId = ref("");
const filters = reactive({
    action: "",
    actor_id: "",
    trace_id: "",
    since: "",
    until: "",
  }),
  moreEvents = ref(false),
  moreRuns = ref(false);
async function load(append = false) {
  busy.value = true;
  error.value = "";
  try {
    const p = new URLSearchParams({ limit: "50" });
    for (const [k, v] of Object.entries(filters))
      if (v)
        p.set(
          k,
          k === "since" || k === "until" ? new Date(v).toISOString() : v,
        );
    if (append && events.value.length) p.set("after", events.value.at(-1)!.id);
    const rows = await api("/audit/events?" + p.toString());
    events.value = append ? [...events.value, ...rows] : rows;
    moreEvents.value = rows.length === 50;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function loadRuns(append = false) {
  busy.value = true;
  error.value = "";
  try {
    const rows = await api(
      "/query-runs?limit=50" +
        (append && runs.value.length ? "&after=" + runs.value.at(-1)!.id : ""),
    );
    runs.value = append ? [...runs.value, ...rows] : rows;
    moreRuns.value = rows.length === 50;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function inspect(id: string, evidence = false) {
  busy.value = true;
  error.value = "";
  try {
    detail.value = await api(
      "/query-runs/" + id + (evidence ? "?include_evidence=true" : ""),
    );
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  load();
  loadRuns();
});
</script>
<template>
  <div class="heading">
    <div class="eyebrow">AUDIT & TRACEABILITY</div>
    <h1>每次变化，都能追溯</h1>
    <p>
      入库、审批、访问与问答轨迹。正文证据使用独立权限，并检查当前来源授权。
    </p>
  </div>
  <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  <div class="tabs">
    <button :class="{ active: tab === 'events' }" @click="tab = 'events'">
      审计事件</button
    ><button :class="{ active: tab === 'runs' }" @click="tab = 'runs'">
      检索轨迹
    </button>
  </div>
  <section class="card" v-if="tab === 'events'">
    <form @submit.prevent="load(false)" class="filter-grid">
      <label
        >事件动作<input
          v-model.trim="filters.action"
          placeholder="query.completed" /></label
      ><label>操作者 UUID<input v-model.trim="filters.actor_id" /></label
      ><label>Trace ID<input v-model.trim="filters.trace_id" /></label
      ><label
        >开始时间（本机时区）<input
          type="datetime-local"
          v-model="filters.since" /></label
      ><label
        >截止时间（排他）<input
          type="datetime-local"
          v-model="filters.until" /></label
      ><button class="primary" :disabled="busy">筛选事件</button>
    </form>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>时间 / 事件</th>
            <th>操作者</th>
            <th>资源</th>
            <th>结果</th>
            <th>Trace ID</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="e in events" :key="e.id">
            <td>
              {{ new Date(e.created_at).toLocaleString()
              }}<strong class="block">{{ e.action }}</strong>
            </td>
            <td>{{ e.actor_id || "系统" }}</td>
            <td>
              {{ e.resource_type
              }}<button
                v-if="e.resource_type === 'query_run' && e.resource_id"
                @click="inspect(e.resource_id)"
              >
                查看轨迹</button
              ><small v-else class="block">{{ e.resource_id }}</small>
            </td>
            <td>
              {{ e.outcome }}<small class="block">{{ e.reason_code }}</small>
            </td>
            <td>{{ e.trace_id }}</td>
          </tr>
          <tr v-if="!events.length">
            <td colspan="5" class="empty">没有符合条件的事件</td>
          </tr>
        </tbody>
      </table>
    </div>
    <button v-if="moreEvents" @click="load(true)" :disabled="busy">
      加载更早事件
    </button>
  </section>
  <section class="card" v-else>
    <form class="toolbar" @submit.prevent="inspect(runId)">
      <label class="inline-label"
        >查询轨迹 ID<input
          v-model.trim="runId"
          required
          placeholder="完整的 query_run UUID" /></label
      ><button :disabled="busy">定位轨迹</button
      ><button type="button" @click="loadRuns(false)" :disabled="busy">
        刷新
      </button>
    </form>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>时间</th>
            <th>操作者</th>
            <th>状态</th>
            <th>Trace ID</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in runs" :key="r.id">
            <td>{{ new Date(r.created_at).toLocaleString() }}</td>
            <td>{{ r.actor_id }}</td>
            <td>
              {{ r.status }}<small class="block">{{ r.error_code }}</small>
            </td>
            <td>{{ r.trace_id }}</td>
            <td><button @click="inspect(r.id)">追踪详情</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <button v-if="moreRuns" @click="loadRuns(true)" :disabled="busy">
      加载更早轨迹
    </button>
  </section>
  <dialog
    v-modal="() => (detail = null)"
    v-if="detail"
    open
    class="modal-dialog wide"
    aria-modal="true"
    aria-label="检索轨迹详情"
  >
    <div class="toolbar">
      <h2>检索轨迹</h2>
      <button @click="detail = null">关闭</button>
    </div>
    <p>{{ detail.id }} · {{ detail.status }}</p>
    <p>
      Trace {{ detail.trace_id }} · 权限版本 {{ detail.policy_epoch }} · 管线
      {{ detail.pipeline_revision }}
    </p>
    <h3>召回与切片</h3>
    <pre class="source-preview">{{ JSON.stringify(detail.hits, null, 2) }}</pre>
    <h3>模型调用与用量</h3>
    <pre class="source-preview">{{
      JSON.stringify(detail.model_calls, null, 2)
    }}</pre>
    <button
      v-if="session.can('audit.evidence.read') && !detail.evidence"
      @click="inspect(detail.id, true)"
      :disabled="busy"
    >
      按当前来源权限读取正文证据
    </button>
    <pre v-if="detail.evidence" class="source-preview">{{
      JSON.stringify(detail.evidence, null, 2)
    }}</pre>
    <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  </dialog>
</template>
