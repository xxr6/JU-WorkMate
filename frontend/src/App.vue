<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
type Row = Record<string, any>;
const tenant = ref(""),
  username = ref(""),
  password = ref(""),
  token = ref(sessionStorage.getItem("jwm_access") || "");
const rows = ref<Row[]>([]),
  bases = ref<Row[]>([]),
  selected = ref(""),
  company = ref(""),
  department = ref(""),
  title = ref(""),
  visibility = ref("TENANT"),
  classification = ref(0);
const file = ref<File | null>(null),
  tab = ref("library"),
  error = ref(""),
  notice = ref(""),
  online = ref(false),
  busy = ref(false),
  detail = ref<Row | null>(null),
  versions = ref<Row[]>([]);
const now = ref(new Date()),
  expiry = ref(""),
  effective = ref(""),
  me = ref<Row | null>(null),
  fileInput = ref<HTMLInputElement | null>(null);
const counts = computed(() => ({
  total: rows.value.length,
  published: rows.value.filter((r) => r.current_version_id).length,
  pending: rows.value.filter((r) => r.review_status === "SUBMITTED").length,
}));
async function api(path: string, options: RequestInit = {}) {
  const headers = new Headers(options.headers);
  if (token.value) headers.set("Authorization", `Bearer ${token.value}`);
  if (options.body && !(options.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  const res = await fetch("/api/v1" + path, { ...options, headers });
  const data = await res.json();
  if (!res.ok) {
    if (res.status === 401) logout();
    throw Error(
      `${data.code || res.status} · ${data.trace_id || "请检查请求"}`,
    );
  }
  return data;
}
async function refresh() {
  try {
    const health = await fetch("/api/v1/health/ready");
    online.value = health.ok;
  } catch {
    online.value = false;
  }
  now.value = new Date();
  if (!token.value) return;
  try {
    me.value = await api("/me");
    bases.value = await api("/knowledge-bases");
    if (!selected.value && bases.value.length)
      selected.value = bases.value[0]!.id;
    if (selected.value) {
      const kb = bases.value.find((x) => x.id === selected.value);
      if (kb) company.value = kb.company_id;
      rows.value = await api(
        "/knowledge-bases/" + selected.value + "/documents",
      );
    }
    if (detail.value) {
      detail.value =
        rows.value.find((r) => r.id === detail.value!.id) || detail.value;
    }
    if (detail.value)
      versions.value = await api("/documents/" + detail.value.id + "/versions");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function login() {
  busy.value = true;
  error.value = "";
  try {
    if (
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        tenant.value,
      )
    )
      throw Error("租户 ID 需要完整的 36 位 UUID，请从本地账号文件复制。");
    const pair = await api("/auth/login", {
      method: "POST",
      body: JSON.stringify({
        tenant_id: tenant.value,
        login_name: username.value,
        password: password.value,
      }),
    });
    token.value = pair.access_token;
    sessionStorage.setItem("jwm_access", token.value);
    password.value = "";
    await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function logout() {
  token.value = "";
  sessionStorage.removeItem("jwm_access");
  rows.value = [];
  bases.value = [];
  detail.value = null;
  me.value = null;
  selected.value = "";
  company.value = "";
  department.value = "";
  file.value = null;
}
async function exit() {
  try {
    await api("/auth/logout", { method: "POST" });
  } finally {
    logout();
  }
}
async function upload() {
  if (!file.value) return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    const meta = {
      title: title.value || file.value.name,
      owning_company_id: company.value,
      owning_department_id: department.value || null,
      classification: classification.value,
      visibility: visibility.value,
      effective_from: effective.value
        ? new Date(effective.value).toISOString()
        : null,
      effective_until: expiry.value
        ? new Date(expiry.value).toISOString()
        : null,
    };
    const data = new FormData();
    data.append("file", file.value);
    data.append("metadata", JSON.stringify(meta));
    await api("/knowledge-bases/" + selected.value + "/documents", {
      method: "POST",
      body: data,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    });
    notice.value = "已保存草稿，请提交审核。";
    title.value = "";
    file.value = null;
    if (fileInput.value) fileInput.value.value = "";
    await refresh();
    tab.value = "library";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function inspect(row: Row) {
  detail.value = row;
  try {
    versions.value = await api("/documents/" + row.id + "/versions");
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function action(path: string, body: Row = {}) {
  busy.value = true;
  error.value = "";
  try {
    const result = await api(path, {
      method: "POST",
      body: JSON.stringify(body),
      headers: { "Idempotency-Key": crypto.randomUUID() },
    });
    notice.value =
      result.status === "SCHEDULED"
        ? "已安排在生效时间自动发布。"
        : "操作已完成";
    await refresh();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function newVersion(event: Event) {
  const f = (event.target as HTMLInputElement).files?.[0];
  if (!f || !detail.value) return;
  busy.value = true;
  try {
    const data = new FormData();
    data.append("file", f);
    await api("/documents/" + detail.value.id + "/versions", {
      method: "POST",
      body: data,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    });
    await refresh();
    notice.value = "新版本草稿已保存，原发布版仍然有效。";
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
const labels: Record<string, string> = {
  DRAFT: "草稿",
  SUBMITTED: "待审核",
  APPROVED: "已通过",
  REJECTED: "已驳回",
  PENDING: "等待任务",
  PARSING: "解析中",
  EMBEDDING: "向量化",
  INDEXING: "索引写入",
  READY: "索引就绪",
  FAILED: "处理失败",
  CANCELLED: "已取消",
};
let timer: ReturnType<typeof setInterval>;
onMounted(async () => {
  await refresh();
  timer = setInterval(refresh, 3000);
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
      <div class="workspace">企业知识空间 <span>DEV</span></div>
      <nav>
        <button :class="{ active: tab === 'library' }" @click="tab = 'library'">
          ▦　知识文档</button
        ><button :class="{ active: tab === 'upload' }" @click="tab = 'upload'">
          ↥　上传文档</button
        ><button
          :class="{ active: tab === 'reviews' }"
          @click="tab = 'reviews'"
        >
          ✓　审核工作台 <small>{{ counts.pending }}</small>
        </button>
      </nav>
      <div class="side-bottom">
        <span :class="['dot', { ok: online }]"></span
        >{{ online ? "服务已连接" : "服务初始化中" }}
        <p>状态每 3 秒自动更新<br />本地代码变更实时生效</p>
      </div>
    </aside>
    <main>
      <header>
        <div class="breadcrumb">
          知识管理 <span>/</span>
          {{
            tab === "upload"
              ? "上传文档"
              : tab === "reviews"
                ? "审核工作台"
                : "知识文档"
          }}
        </div>
        <div class="account">
          {{ me ? "已验证的租户会话" : "本地开发环境"
          }}<button v-if="token" @click="exit">退出</button>
        </div>
      </header>
      <section class="content">
        <div class="heading">
          <div class="eyebrow">ENTERPRISE KNOWLEDGE BASE</div>
          <h1>
            {{
              tab === "upload"
                ? "让知识有序沉淀"
                : tab === "reviews"
                  ? "审核与发布"
                  : "企业知识文档"
            }}
          </h1>
          <p>版本可追溯，访问有边界。所有内容经过审核后生效。</p>
        </div>
        <div v-if="error" role="alert" class="alert error">
          {{ error }}<button @click="error = ''">×</button>
        </div>
        <div v-if="notice" role="status" class="alert success">
          {{ notice }}<button @click="notice = ''">×</button>
        </div>
        <div v-if="!token" class="login card">
          <h2>登录工作空间</h2>
          <p>
            使用开发环境初始化的租户和账号。首次登录信息保存在本地
            runtime/dev-access.json。
          </p>
          <form @submit.prevent="login">
            <label
              >租户 ID<input
                v-model.trim="tenant"
                required
                minlength="36"
                maxlength="36"
                placeholder="完整的 36 位租户 UUID" /></label
            ><label
              >账号<input
                v-model="username"
                required
                autocomplete="username"
                placeholder="admin 或 employee" /></label
            ><label
              >密码<input
                v-model="password"
                required
                type="password"
                autocomplete="current-password" /></label
            ><button class="primary" :disabled="busy">
              {{ busy ? "正在验证…" : "进入知识空间 →" }}
            </button>
          </form>
        </div>
        <template v-else
          ><div class="stats">
            <div class="card">
              <span>知识文档</span><strong>{{ counts.total }}</strong
              ><small>当前知识库可见文档</small>
            </div>
            <div class="card">
              <span>已发布</span><strong>{{ counts.published }}</strong
              ><small>以最新发布指针为准</small>
            </div>
            <div class="card">
              <span>待审核</span><strong>{{ counts.pending }}</strong
              ><small>审核通过且索引就绪后发布</small>
            </div>
          </div>
          <div class="toolbar">
            <div>
              <label class="sr-only" for="kb">知识库</label
              ><select id="kb" v-model="selected" @change="refresh">
                <option v-for="kb in bases" :key="kb.id" :value="kb.id">
                  {{ kb.name }}
                </option></select
              ><span class="live">● 实时状态</span>
            </div>
            <button class="primary" @click="tab = 'upload'">＋ 上传文档</button>
          </div>
          <form
            v-if="tab === 'upload'"
            class="card upload"
            @submit.prevent="upload"
          >
            <h2>上传 Word / Markdown</h2>
            <p>支持 .docx、.md，最大 20 MiB。上传后先保存草稿，再提交审核。</p>
            <label class="drop"
              >选择或拖入文档<input
                ref="fileInput"
                required
                type="file"
                accept=".docx,.md,.markdown"
                @change="
                  file = ($event.target as HTMLInputElement).files?.[0] || null
                "
            /></label>
            <div class="form-grid">
              <label
                >文档标题<input
                  v-model="title"
                  placeholder="默认使用文件名" /></label
              ><label
                >所属部门 ID（可选）<input
                  v-model="department"
                  placeholder="部门 UUID" /></label
              ><label
                >密级<select v-model.number="classification">
                  <option :value="0">公开</option>
                  <option :value="1">内部</option>
                  <option :value="2">机密</option>
                  <option :value="3">严格限制</option>
                </select></label
              ><label
                >可见范围<select v-model="visibility">
                  <option value="TENANT">集团内公开</option>
                  <option value="COMPANY">所属公司</option>
                  <option value="DEPARTMENT">所属部门</option>
                  <option value="PRIVATE">仅自己</option>
                </select></label
              ><label
                >生效时间（本地时区）<input
                  v-model="effective"
                  type="datetime-local" /></label
              ><label
                >截止时间（可留空）<input
                  v-model="expiry"
                  type="datetime-local"
              /></label>
            </div>
            <button class="primary" :disabled="busy || !selected">
              {{ busy ? "正在上传…" : "保存文档草稿" }}
            </button>
          </form>
          <div v-else class="card library">
            <div class="table-title">
              <h2>{{ tab === "reviews" ? "待处理文档" : "文档目录" }}</h2>
              <span>{{ now.toLocaleTimeString() }} 更新</span>
            </div>
            <table>
              <thead>
                <tr>
                  <th>文档名称</th>
                  <th>版本</th>
                  <th>审核</th>
                  <th>入库状态</th>
                  <th>发布</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in rows.filter(
                    (r) => tab !== 'reviews' || r.review_status === 'SUBMITTED',
                  )"
                  :key="row.id"
                >
                  <td>
                    <span class="file-icon">{{
                      row.filename?.endsWith(".docx") ? "W" : "M"
                    }}</span><strong>{{ row.title }}</strong
                    ><small class="filename">{{ row.filename }}</small>
                  </td>
                  <td>v{{ row.version_no }}</td>
                  <td>
                    <span :class="['badge', row.review_status]">{{
                      labels[row.review_status] || row.review_status
                    }}</span>
                  </td>
                  <td>
                    <span class="badge">{{
                      labels[row.index_status] || row.index_status
                    }}</span>
                  </td>
                  <td>{{ row.current_version_id ? "已发布" : "未发布" }}</td>
                  <td><button @click="inspect(row)">版本与操作 →</button></td>
                </tr>
              </tbody>
            </table>
            <div v-if="!rows.length" class="empty">
              <div>▤</div>
              <h3>从第一份知识文档开始</h3>
              <p>上传文档后，可在这里查看版本、审核和入库进度。</p>
              <button @click="tab = 'upload'">上传文档 →</button>
            </div>
          </div>
        </template>
        <footer>
          JWM KNOWLEDGE WORKSPACE <span>访问控制 · 多租户隔离 · 审计追溯</span>
        </footer>
      </section>
    </main>
    <div v-if="detail" class="modal-backdrop" @click.self="detail = null">
      <section class="modal card">
        <button class="close" @click="detail = null">×</button>
        <div class="eyebrow">DOCUMENT HISTORY</div>
        <h2>{{ detail.title }}</h2>
        <p>审核与入库独立进行；只有审核通过且索引就绪的版本可以发布。</p>
        <div v-for="v in versions" :key="v.id" class="version">
          <div>
            <strong>版本 {{ v.version_no }}</strong
            ><span class="badge">{{ labels[v.review_status] }}</span
            ><span class="badge">{{ labels[v.index_status] }}</span>
          </div>
          <p>
            {{ v.filename }} · {{ v.byte_size }} bytes
            <span v-if="v.error_code">· {{ v.error_code }}</span>
          </p>
          <div class="actions">
            <button
              v-if="v.review_status === 'DRAFT'"
              :disabled="busy"
              @click="action('/versions/' + v.id + '/submit')"
            >
              提交审核</button
            ><template v-if="v.review_status === 'SUBMITTED'"
              ><button
                :disabled="busy"
                @click="action('/versions/' + v.id + '/approve')"
              >
                审核通过</button
              ><button
                :disabled="busy"
                @click="
                  action('/versions/' + v.id + '/reject', {
                    reason: '审核未通过，请修改后重提',
                  })
                "
              >
                驳回
              </button></template
            ><button
              v-if="
                v.review_status === 'APPROVED' && v.index_status === 'READY'
              "
              :disabled="busy"
              @click="
                action('/versions/' + v.id + '/publish', {
                  expected_current_version_id: detail.current_version_id,
                  schedule_future: true,
                })
              "
            >
              发布此版本</button
            ><button
              v-if="v.index_status === 'FAILED'"
              :disabled="busy"
              @click="action('/versions/' + v.id + '/retry')"
            >
              重试入库
            </button>
          </div>
        </div>
        <label class="new-version"
          >＋ 上传新版本<input
            type="file"
            accept=".docx,.md,.markdown"
            @change="newVersion" /></label
        ><button
          v-if="detail.current_version_id"
          :disabled="busy"
          @click="action('/documents/' + detail.id + '/withdraw')"
        >
          撤回发布
        </button>
      </section>
    </div>
  </div>
</template>
