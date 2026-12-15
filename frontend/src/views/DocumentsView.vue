<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, allPages, idempotent, request, type Row } from "../api/client";
import { useSession } from "../stores/session";
import AccessEditor from "../components/AccessEditor.vue";
const route = useRoute(),
  router = useRouter(),
  session = useSession();
const mode = computed(() =>
  route.path === "/upload"
    ? "upload"
    : route.path === "/reviews"
      ? "reviews"
      : "library",
);
const selected = ref(String(route.query.kb || session.bases[0]?.id || ""));
const rows = ref<Row[]>([]),
  companies = ref<Row[]>([]),
  versions = ref<Row[]>([]),
  departments = ref<Row[]>([]),
  permissions = ref<string[]>([]),
  detailPermissions = ref<string[]>([]);
const detail = ref<Row | null>(null),
  access = ref<Row | null>(null),
  accessVersion = ref(""),
  jobs = ref<Row[] | null>(null);
const error = ref(""),
  notice = ref(""),
  busy = ref(false),
  loading = ref(false),
  search = ref(""),
  status = ref(String(route.query.status || "")),
  visibilityFilter = ref("");
const file = ref<File | null>(null),
  fileInput = ref<HTMLInputElement>(),
  preview = ref(""),
  opinion = ref("");
const uploadStep = ref(1),
  editVersion = ref<string | null>(null),
  metadataOpen = ref(false);
const form = reactive<Row>({
  title: "",
  owning_company_id: "",
  owning_department_id: "",
  classification: 0,
  visibility: "TENANT",
  effective_from: "",
  effective_until: "",
  external_processing_allowed: false,
  access_department_id: "",
  include_descendants: false,
});
const kb = computed(() => session.bases.find((b) => b.id === selected.value));
const visible = computed(() =>
  rows.value.filter(
    (r) =>
      (!search.value ||
        `${r.title} ${r.filename}`
          .toLowerCase()
          .includes(search.value.toLowerCase())) &&
      (!status.value || r.review_status === status.value) &&
      (!visibilityFilter.value || r.visibility === visibilityFilter.value) &&
      (mode.value !== "reviews" ||
        r.review_status === "SUBMITTED" ||
        r.review_status === "APPROVED"),
  ),
);
const labels: Record<string, string> = {
  DRAFT: "草稿",
  SUBMITTED: "待审核",
  APPROVED: "已通过",
  REJECTED: "已驳回",
  PENDING: "待处理",
  PARSING: "解析中",
  EMBEDDING: "向量化",
  INDEXING: "索引写入",
  READY: "索引就绪",
  FAILED: "处理失败",
  CANCELLED: "已取消",
  TENANT: "租户内公开",
  COMPANY: "本公司",
  DEPARTMENT: "指定部门",
  TARGETED: "指定主体",
  PRIVATE: "仅本人",
};
function can(code: string) {
  return permissions.value.includes(code);
}
function canDetail(code: string) {
  return detailPermissions.value.includes(code);
}
function local(value: string | null) {
  return value
    ? new Date(
        new Date(value).getTime() - new Date(value).getTimezoneOffset() * 60000,
      )
        .toISOString()
        .slice(0, 16)
    : "";
}
function date(value: string | null) {
  return value ? new Date(value).toLocaleString() : "不设置";
}
async function load() {
  if (!selected.value) {
    rows.value = [];
    return;
  }
  loading.value = true;
  try {
    const current = selected.value;
    const data = await allPages(`/knowledge-bases/${current}/documents`);
    if (current !== selected.value) return;
    rows.value = data;
    if (detail.value) {
      const updated = rows.value.find((r) => r.id === detail.value?.id);
      if (updated) {
        detail.value = updated;
        versions.value = await api(
          `/documents/${updated.id}/versions?limit=200`,
        );
      } else {
        detail.value = null;
        versions.value = [];
      }
    }
  } catch (e) {
    if ((e as Error).name !== "AbortError") error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
async function changeBase() {
  detail.value = null;
  versions.value = [];
  access.value = null;
  jobs.value = null;
  rows.value = [];
  if (!kb.value) return;
  permissions.value = [];
  try {
    permissions.value = await session.scoped({
      company_id: kb.value.company_id,
      kb_id: selected.value,
    });
    const assignment =
      session.assignments.find((a) => a.company_id === kb.value?.company_id) ||
      session.assignments[0];
    form.owning_company_id = assignment?.company_id || kb.value.company_id;
    form.owning_department_id = assignment?.department_id || "";
    form.access_department_id = assignment?.department_id || "";
    if (permissions.value.includes("document.upload")) {
      const options = await api(
        `/knowledge-bases/${selected.value}/upload-options`,
      );
      departments.value = options.departments;
      companies.value = options.companies;
    }
    form.classification = Math.max(
      kb.value.classification_floor,
      Number(form.classification),
    );
    await load();
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function inspect(row: Row) {
  error.value = "";
  preview.value = "";
  jobs.value = null;
  try {
    const perms = await session.scoped({
      company_id: row.owning_company_id,
      department_id: row.owning_department_id,
      kb_id: selected.value,
    });
    const data = await api(`/documents/${row.id}/versions?limit=200`);
    detail.value = row;
    detailPermissions.value = perms;
    versions.value = data;
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function act(path: string, body: Row = {}) {
  busy.value = true;
  error.value = "";
  try {
    const result = await api(path, idempotent(body));
    notice.value =
      result.status === "SCHEDULED"
        ? "已安排在生效时间自动发布。"
        : "操作已完成。";
    await session.load();
    await load();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function payload() {
  return {
    ...form,
    owning_department_id: form.owning_department_id || null,
    access_department_id:
      form.visibility === "DEPARTMENT"
        ? form.access_department_id || form.owning_department_id || null
        : null,
    effective_from: form.effective_from
      ? new Date(form.effective_from).toISOString()
      : null,
    effective_until: form.effective_until
      ? new Date(form.effective_until).toISOString()
      : null,
  };
}
async function upload() {
  if (!file.value || !selected.value) return;
  busy.value = true;
  error.value = "";
  try {
    const data = new FormData();
    data.append("file", file.value);
    data.append("metadata", JSON.stringify(payload()));
    const created = await api(`/knowledge-bases/${selected.value}/documents`, {
      method: "POST",
      body: data,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    });
    notice.value = `已保存为 v${created.version_no} 草稿，请手动提交审核。`;
    file.value = null;
    if (fileInput.value) fileInput.value.value = "";
    await router.push({
      path: "/documents",
      query: {
        kb: selected.value,
        document: created.document_id,
        version: created.version_no,
      },
    });
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function newVersion(event: Event) {
  const input = event.target as HTMLInputElement,
    f = input.files?.[0];
  if (!f || !detail.value) return;
  busy.value = true;
  error.value = "";
  try {
    const data = new FormData();
    data.append("file", f);
    await api(`/documents/${detail.value.id}/versions`, {
      method: "POST",
      body: data,
      headers: { "Idempotency-Key": crypto.randomUUID() },
    });
    notice.value = "新版本草稿已保存，原发布版继续生效。";
    await load();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
    input.value = "";
  }
}
async function download(version: Row, view = false) {
  busy.value = true;
  error.value = "";
  try {
    const response = await request(`/versions/${version.id}/download`);
    if (view && /\.md$/i.test(version.filename))
      preview.value = (await response.text()).slice(0, 100000);
    else {
      const url = URL.createObjectURL(await response.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = version.filename;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    }
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function editAccess(v: Row) {
  try {
    access.value = await api(`/versions/${v.id}/access`);
    accessVersion.value = v.id;
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function saveAccess(data: Row) {
  await session.mutate(`/versions/${accessVersion.value}/access`, "PUT", data);
  await load();
}
async function showJobs(v: Row) {
  try {
    jobs.value = await api(`/versions/${v.id}/jobs`);
  } catch (e) {
    error.value = (e as Error).message;
  }
}
function editMetadata(v: Row) {
  Object.assign(form, {
    title: detail.value!.title,
    owning_company_id: detail.value!.owning_company_id,
    owning_department_id: detail.value!.owning_department_id || "",
    classification: v.classification,
    visibility: v.visibility,
    effective_from: local(v.effective_from),
    effective_until: local(v.effective_until),
    external_processing_allowed: v.external_processing_allowed,
    access_department_id: v.access_department_id || "",
    include_descendants: v.include_descendants,
  });
  editVersion.value = v.id;
  metadataOpen.value = true;
}
async function saveMetadata() {
  busy.value = true;
  try {
    await session.mutate(
      `/versions/${editVersion.value}/metadata`,
      "PATCH",
      payload(),
    );
    metadataOpen.value = false;
    await load();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
let timer: ReturnType<typeof setInterval>;
watch(selected, changeBase);
onMounted(async () => {
  try {
    if (session.can("organization.read"))
      departments.value = await allPages("/departments");
    await changeBase();
    if (route.query.document) {
      const row = rows.value.find((r) => r.id === route.query.document);
      if (row) await inspect(row);
    }
  } catch (e) {
    error.value = (e as Error).message;
  }
  timer = setInterval(() => {
    if (!busy.value && !loading.value && !document.hidden) load();
  }, 5000);
});
onUnmounted(() => clearInterval(timer));
</script>
<template>
  <el-alert
    v-if="route.query.version"
    :title="`文档已保存为 v${route.query.version} 草稿，确认后请点击「提交审核」。`"
    type="success"
    show-icon
    :closable="false"
  />
  <div class="heading">
    <div class="eyebrow">GOVERNED KNOWLEDGE</div>
    <h1>
      {{
        mode === "upload"
          ? "让知识有序沉淀"
          : mode === "reviews"
            ? "审核与发布"
            : "企业知识文档"
      }}
    </h1>
    <p>版本可追溯，访问有边界。租户内公开仅面向有知识库访问权限的员工。</p>
  </div>
  <div class="toolbar">
    <label class="inline-label"
      >知识库<select v-model="selected">
        <option v-for="b in session.bases" :key="b.id" :value="b.id">
          {{ b.name }}
        </option>
      </select></label
    ><button @click="load" :disabled="loading">
      {{ loading ? "更新中…" : "刷新" }}</button
    ><span class="hint">每 5 秒更新处理状态</span>
  </div>
  <p v-if="error" role="alert" class="alert error">
    {{ error }}<button @click="error = ''">关闭</button>
  </p>
  <p v-if="notice" role="status" class="alert success">{{ notice }}</p>
  <p v-if="!session.bases.length" class="card empty">
    暂未分配可访问的知识库。
  </p>
  <section v-else-if="mode === 'upload'" class="card">
    <div class="steps">
      <span
        v-for="(s, i) in ['选择文件', '访问与时效', '确认保存']"
        :key="s"
        :class="{ active: uploadStep === i + 1 }"
        >{{ i + 1 }}　{{ s }}</span
      >
    </div>
    <form @submit.prevent="uploadStep < 3 ? uploadStep++ : upload()">
      <div v-if="uploadStep === 1" class="form-grid">
        <label
          >Word / Markdown 文件<input
            ref="fileInput"
            type="file"
            accept=".docx,.md"
            required
            @change="
              file = ($event.target as HTMLInputElement).files?.[0] || null
            " /></label
        ><label
          >文档标题<input v-model.trim="form.title" required maxlength="300"
        /></label>
        <p class="hint">
          支持 .docx、UTF-8 .md，最大 20 MiB；旧版 .doc 暂不支持。
        </p>
      </div>
      <div v-if="uploadStep === 2" class="form-grid">
        <label
          >所属公司<el-select
            v-model="form.owning_company_id"
            filterable
            placeholder="选择所属公司"
            ><el-option
              v-for="c in companies"
              :key="c.id"
              :label="c.name"
              :value="c.id" /></el-select></label
        ><label
          >所属部门<select
            v-if="departments.length"
            v-model="form.owning_department_id"
          >
            <option value="">不设置</option>
            <option
              v-for="d in departments.filter(
                (d) => d.company_id === form.owning_company_id,
              )"
              :value="d.id"
              :key="d.id"
            >
              {{ d.name }}
            </option></select
          ><input
            v-else
            v-model.trim="form.owning_department_id"
            placeholder="部门 UUID，可选" /></label
        ><label
          >密级<select v-model.number="form.classification">
            <option
              v-for="n in 4"
              :value="n - 1"
              :key="n"
              :disabled="
                n - 1 > session.me!.clearance_level ||
                n - 1 < kb!.classification_floor
              "
            >
              {{ n - 1 }}
            </option>
          </select></label
        >
        <label
          >可见范围<select v-model="form.visibility">
            <option
              v-for="v in [
                'TENANT',
                'COMPANY',
                'DEPARTMENT',
                'TARGETED',
                'PRIVATE',
              ]"
              :value="v"
              :key="v"
            >
              {{ labels[v] }}
            </option>
          </select></label
        ><label v-if="form.visibility === 'DEPARTMENT'"
          >指定访问部门<el-select
            v-model="form.access_department_id"
            filterable
            placeholder="选择具体部门"
            ><el-option
              v-for="d in departments.filter(
                (d) => d.company_id === form.owning_company_id,
              )"
              :key="d.id"
              :label="d.name"
              :value="d.id" /></el-select></label
        ><label v-if="form.visibility === 'DEPARTMENT'" class="check"
          ><input
            type="checkbox"
            v-model="form.include_descendants"
          />包含指定部门的下属部门</label
        ><label
          >生效时间（本机时区）<input
            v-model="form.effective_from"
            type="datetime-local" /></label
        ><label
          >截止时间（到达即失效）<input
            v-model="form.effective_until"
            type="datetime-local" /></label
        ><label class="check"
          ><input
            v-model="form.external_processing_allowed"
            type="checkbox"
          />允许外部模型处理（需其他策略同时放行）</label
        >
        <p class="hint">
          时间留空为永久；指定主体的 ACL 由权限管理员在提交前配置。
        </p>
      </div>
      <div v-if="uploadStep === 3" class="upload-summary">
        <h2>确认权限与时效</h2>
        <p>{{ file?.name }} → {{ form.title }}</p>
        <p>
          密级 {{ form.classification }} · {{ labels[form.visibility] }} ·
          {{
            form.external_processing_allowed
              ? "允许按策略出站"
              : "禁止外部模型处理"
          }}
        </p>
        <p>
          {{ form.effective_from || "立即可生效" }} 至
          {{ form.effective_until || "永久" }}
        </p>
        <p>
          保存后为草稿；提交审核、索引就绪并发布后，符合权限的员工才能检索。
        </p>
      </div>
      <div class="form-footer">
        <button
          v-if="uploadStep > 1"
          type="button"
          @click="uploadStep--"
          :disabled="busy"
        >
          上一步</button
        ><button class="primary" :disabled="busy || !can('document.upload')">
          {{ busy ? "保存中…" : uploadStep < 3 ? "下一步" : "保存草稿" }}
        </button>
      </div>
    </form>
  </section>
  <section v-else class="card">
    <div class="toolbar">
      <input
        v-model="search"
        placeholder="搜索标题或文件名"
        aria-label="搜索文档"
      /><select v-model="status" aria-label="审核状态">
        <option value="">全部审核状态</option>
        <option
          v-for="s in ['DRAFT', 'SUBMITTED', 'APPROVED', 'REJECTED']"
          :key="s"
          :value="s"
        >
          {{ labels[s] }}
        </option></select
      ><select v-model="visibilityFilter" aria-label="可见范围">
        <option value="">全部可见范围</option>
        <option
          v-for="v in [
            'TENANT',
            'COMPANY',
            'DEPARTMENT',
            'TARGETED',
            'PRIVATE',
          ]"
          :key="v"
          :value="v"
        >
          {{ labels[v] }}
        </option>
      </select>
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>文档 / 版本</th>
            <th>密级与范围</th>
            <th>审核</th>
            <th>索引</th>
            <th>发布</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in visible" :key="r.id">
            <td>
              <strong>{{ r.title }}</strong><small class="block"
                >{{ r.filename }} ·
                <el-tag size="small">v{{ r.version_no }}</el-tag></small
              >
            </td>
            <td>{{ r.classification }} · {{ labels[r.visibility] }}</td>
            <td>
              <span class="badge">{{ labels[r.review_status] }}</span>
            </td>
            <td>
              {{ labels[r.index_status]
              }}<small v-if="r.error_code" class="block">{{
                r.error_code
              }}</small>
            </td>
            <td>{{ r.current_version_id ? "已发布" : "未发布" }}</td>
            <td><button @click="inspect(r)">版本详情</button></td>
          </tr>
          <tr v-if="!visible.length">
            <td colspan="6" class="empty">
              {{ loading ? "正在读取文档…" : "没有符合条件的文档" }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
  <dialog
    v-if="detail"
    v-modal="
      () => {
        if (!busy) {
          detail = null;
          preview = '';
          jobs = null;
        }
      }
    "
    open
    class="modal-dialog wide"
    aria-modal="true"
    aria-label="文档版本详情"
  >
    <div class="toolbar">
      <div>
        <h2>{{ detail.title }}</h2>
        <p class="hint">
          当前发布指针：{{
            detail.current_version_id ? "已有生效版本" : "未发布"
          }}
        </p>
      </div>
      <button
        @click="
          detail = null;
          preview = '';
          jobs = null;
        "
        :disabled="busy"
      >
        关闭
      </button>
    </div>
    <p v-if="error" role="alert" class="alert error">{{ error }}</p>
    <label v-if="canDetail('document.approve')"
      >审核意见<input
        v-model="opinion"
        maxlength="1000"
        placeholder="审批或驳回时写入审计"
    /></label>
    <article v-for="v in versions" :key="v.id" class="version-card">
      <div class="toolbar">
        <h3>v{{ v.version_no }} · {{ v.filename }}</h3>
        <span class="badge"
          >{{ labels[v.review_status] }} / {{ labels[v.index_status] }}</span
        >
      </div>
      <p>
        密级 {{ v.classification }} · {{ labels[v.visibility] }} ·
        {{ date(v.effective_from) }} — {{ date(v.effective_until) }}
      </p>
      <div class="actions">
        <button
          v-if="canDetail('document.download') || canDetail('document.preview')"
          @click="download(v)"
          :disabled="busy"
        >
          下载原文件</button
        ><button
          v-if="/\.md$/i.test(v.filename)"
          @click="download(v, true)"
          :disabled="busy"
        >
          纯文本预览
        </button>
        <button
          v-if="
            v.review_status === 'DRAFT' &&
            (detail.owner_member_id === session.me?.member_id ||
              canDetail('policy.manage'))
          "
          @click="editMetadata(v)"
        >
          编辑草稿时效
        </button>
        <button v-if="canDetail('policy.manage')" @click="editAccess(v)">
          权限策略
        </button>
        <button
          v-if="
            v.review_status === 'DRAFT' &&
            canDetail('document.upload') &&
            detail.owner_member_id === session.me?.member_id
          "
          @click="act(`/versions/${v.id}/submit`)"
          :disabled="busy"
        >
          提交审核
        </button>
        <button
          v-if="
            v.review_status === 'SUBMITTED' &&
            canDetail('document.approve') &&
            detail.owner_member_id !== session.me?.member_id
          "
          @click="act(`/versions/${v.id}/approve`, { reason: opinion })"
          :disabled="busy"
        >
          审核通过
        </button>
        <button
          v-if="
            v.review_status === 'SUBMITTED' &&
            canDetail('document.approve') &&
            detail.owner_member_id !== session.me?.member_id
          "
          @click="act(`/versions/${v.id}/reject`, { reason: opinion })"
          :disabled="busy"
        >
          驳回
        </button>
        <button
          v-if="
            v.review_status === 'APPROVED' &&
            v.index_status === 'READY' &&
            canDetail('document.publish') &&
            detail.current_version_id !== v.id
          "
          class="primary"
          @click="
            act(`/versions/${v.id}/publish`, {
              expected_current_version_id: detail.current_version_id,
              schedule_future: true,
            })
          "
          :disabled="busy"
        >
          发布 / 安排生效
        </button>
        <button
          v-if="
            v.index_status === 'FAILED' &&
            canDetail('document.upload') &&
            detail.owner_member_id === session.me?.member_id
          "
          @click="act(`/versions/${v.id}/retry`)"
          :disabled="busy"
        >
          重试入库</button
        ><button
          v-if="
            detail.owner_member_id === session.me?.member_id ||
            canDetail('document.preview')
          "
          @click="showJobs(v)"
        >
          处理任务
        </button>
      </div>
    </article>
    <div class="toolbar">
      <label v-if="canDetail('document.upload')" class="button"
        >上传新版本<input
          type="file"
          accept=".docx,.md"
          @change="newVersion"
          :disabled="busy" /></label
      ><button
        v-if="detail.current_version_id && canDetail('document.withdraw')"
        @click="act(`/documents/${detail.id}/withdraw`)"
        :disabled="busy"
      >
        撤回发布
      </button>
    </div>
    <pre v-if="preview" class="source-preview">{{ preview }}</pre>
    <section v-if="jobs" class="card">
      <h3>处理任务</h3>
      <p v-for="j in jobs" :key="j.id">
        {{ j.status }} · 已尝试 {{ j.attempts }} 次 ·
        {{ j.error_code || "无错误" }}
      </p>
      <p v-if="!jobs.length">尚未创建入库任务，提交审核后开始处理。</p>
    </section>
  </dialog>
  <AccessEditor
    v-if="access"
    :value="access"
    :save="saveAccess"
    :close="() => (access = null)"
  />
  <dialog
    v-if="metadataOpen"
    v-modal="
      () => {
        if (!busy) metadataOpen = false;
      }
    "
    open
    class="modal-dialog"
    aria-modal="true"
    aria-label="编辑草稿时效"
  >
    <div class="toolbar">
      <h2>草稿时效</h2>
      <button @click="metadataOpen = false">关闭</button>
    </div>
    <form @submit.prevent="saveMetadata">
      <label
        >生效时间（本机时区）<input
          type="datetime-local"
          v-model="form.effective_from" /></label
      ><label
        >截止时间（排他边界）<input
          type="datetime-local"
          v-model="form.effective_until"
      /></label>
      <p class="hint">留空表示不限制。提交审核后时间冻结。</p>
      <button class="primary" :disabled="busy">保存时效</button>
    </form>
    <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  </dialog>
</template>
