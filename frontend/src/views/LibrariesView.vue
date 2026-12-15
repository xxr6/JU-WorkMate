<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import EntityPanel, { type Field } from "../components/EntityPanel.vue";
import { api, allPages, type Row } from "../api/client";
import { useSession } from "../stores/session";
const session = useSession(),
  companies = ref<Row[]>([]),
  departments = ref<Row[]>([]),
  grants = ref<Row[]>([]),
  selected = ref(""),
  error = ref(""),
  policyError = ref(""),
  policies = ref<Row | null>(null),
  capabilities = ref<Row>({});
const policyCompany = ref(""),
  busy = ref(false),
  notice = ref("");
const policy = reactive<Row>({
  enabled: false,
  providers: [],
  regions: "",
  max_classification: 0,
});
const options = computed(() =>
  companies.value.map((c) => ({ value: c.id, label: c.name })),
);
const kbFields = computed<Field[]>(() => [
  {
    key: "company_id",
    label: "所属公司（创建后固定）",
    disabledOnEdit: true,
    options: options.value,
    required: true,
  },
  { key: "name", label: "知识库名称", required: true },
  {
    key: "region",
    label: "数据区域（创建后固定）",
    disabledOnEdit: true,
    required: true,
    initial: session.me?.region,
  },
  {
    key: "classification_floor",
    label: "最低密级（0 公开 / 1 内部 / 2 机密 / 3 严格保密）",
    type: "number",
    initial: 0,
  },
  {
    key: "visibility",
    label: "知识库生效范围",
    initial: "COMPANY",
    options: [
      { value: "TENANT", label: "租户内公开" },
      { value: "COMPANY", label: "公司内部" },
      { value: "DEPARTMENT", label: "指定部门" },
      { value: "LEGACY", label: "仅显式授权主体" },
    ],
  },
  {
    key: "access_department_id",
    label: "指定生效部门",
    options: departments.value.map((d) => ({ value: d.id, label: d.name })),
    required: true,
    visible: (r) => r.visibility === "DEPARTMENT",
  },
  {
    key: "include_descendants",
    label: "包含指定部门的下属部门",
    type: "checkbox",
    visible: (r) => r.visibility === "DEPARTMENT",
  },
  {
    key: "status",
    label: "状态",
    options: [
      { value: "ACTIVE", label: "启用" },
      { value: "ARCHIVED", label: "停用（立即阻断检索）" },
    ],
    initial: "ACTIVE",
  },
]);
const subjects = [
  { value: "member_id", label: "成员" },
  { value: "company_id", label: "公司" },
  { value: "department_id", label: "部门" },
  { value: "position_id", label: "岗位" },
  { value: "role_id", label: "角色" },
];
const grantFields = computed<Field[]>(() => [
  {
    key: "effect",
    label: "效果",
    options: [
      { value: "ALLOW", label: "允许" },
      { value: "DENY", label: "拒绝（优先）" },
    ],
    initial: "ALLOW",
  },
  {
    key: "subject_type",
    label: "主体类型",
    options: subjects,
    initial: "member_id",
  },
  ...subjects.map((s) => ({
    key: s.value,
    label: s.label + " UUID",
    required: true,
    visible: (r: Row) => r.subject_type === s.value,
  })),
  { key: "include_descendants", label: "包含下级组织", type: "checkbox" },
]);
async function loadGrants() {
  grants.value = [];
  if (!selected.value) return;
  try {
    grants.value = await api(`/knowledge-bases/${selected.value}/grants`);
  } catch (e) {
    error.value = (e as Error).message;
  }
}
function loadPolicyForm() {
  const p = policyCompany.value
    ? policies.value?.companies.find(
        (p: Row) => p.company_id === policyCompany.value,
      )
    : policies.value?.tenant;
  Object.assign(policy, {
    enabled: p?.enabled || false,
    providers: [...(p?.providers || [])],
    regions: (p?.regions || []).join(", "),
    max_classification: p?.max_classification || 0,
  });
}
async function load() {
  error.value = "";
  try {
    await session.load();
    if (session.can("organization.read"))
      [companies.value, departments.value] = await Promise.all([
        allPages("/companies"),
        allPages("/departments"),
      ]);
    if (!selected.value) selected.value = session.bases[0]?.id || "";
    await loadGrants();
  } catch (e) {
    error.value = (e as Error).message;
  }
  if (session.can("policy.manage")) {
    try {
      [policies.value, capabilities.value] = await Promise.all([
        api("/model-policies"),
        api("/model-capabilities"),
      ]);
      loadPolicyForm();
    } catch (e) {
      policyError.value = (e as Error).message;
    }
  }
}
async function saveKb(payload: Row, id?: string) {
  if (payload.visibility !== "DEPARTMENT") {
    payload.access_department_id = null;
    payload.include_descendants = false;
  }
  if (id) {
    const row = session.bases.find((b) => b.id === id)!;
    if (payload.company_id !== row.company_id || payload.region !== row.region)
      throw Error("公司与数据区域创建后固定");
    const {
      name,
      classification_floor,
      status,
      visibility,
      access_department_id,
      include_descendants,
    } = payload;
    await session.mutate(`/knowledge-bases/${id}`, "PUT", {
      name,
      classification_floor,
      status,
      visibility,
      access_department_id,
      include_descendants,
    });
  } else {
    delete payload.status;
    await session.mutate("/knowledge-bases", "POST", payload);
  }
  await load();
}
async function removeKb(row: Row) {
  await session.mutate("/knowledge-bases/" + row.id, "DELETE");
  if (selected.value === row.id) selected.value = "";
  await load();
}
async function saveGrant(payload: Row) {
  delete payload.subject_type;
  await session.mutate(`/knowledge-bases/${selected.value}/grants`, "POST", {
    ...payload,
    action: "kb.read",
  });
  await loadGrants();
}
async function removeGrant(row: Row) {
  await session.mutate(
    `/knowledge-bases/${selected.value}/grants/${row.id}`,
    "DELETE",
  );
  await loadGrants();
}
async function savePolicy() {
  busy.value = true;
  policyError.value = "";
  notice.value = "";
  try {
    await session.mutate(
      "/model-policies/" +
        (policyCompany.value ? `companies/${policyCompany.value}` : "tenant"),
      "PUT",
      {
        ...policy,
        regions: policy.regions
          .split(",")
          .map((s: string) => s.trim())
          .filter(Boolean),
        max_classification: Number(policy.max_classification),
      },
    );
    notice.value = "出站策略已保存。";
    await load();
  } catch (e) {
    policyError.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
watch(selected, loadGrants);
watch(policyCompany, loadPolicyForm);
onMounted(load);
</script>
<template>
  <div class="heading">
    <div class="eyebrow">LIBRARIES & POLICIES</div>
    <h1>定义知识的边界</h1>
    <p>
      生效范围决定部门入口，显式 ACL
      可补充授权或拒绝，文档权限继续收窄；拒绝优先。
    </p>
  </div>
  <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  <EntityPanel
    title="知识库"
    :rows="session.bases"
    :fields="kbFields"
    :columns="[
      { key: 'name', label: '名称' },
      { key: 'region', label: '区域' },
      { key: 'classification_floor', label: '最低密级' },
      { key: 'status', label: '状态' },
    ]"
    :save="saveKb"
    :remove="removeKb"
  />
  <div v-if="session.can('policy.manage')">
    <div class="toolbar">
      <label
        >授权知识库<select v-model="selected">
          <option v-for="b in session.bases" :key="b.id" :value="b.id">
            {{ b.name }}
          </option>
        </select></label
      >
    </div>
    <EntityPanel
      v-if="selected"
      title="知识库 ACL"
      :rows="grants"
      :fields="grantFields"
      :columns="[
        { key: 'effect', label: '效果' },
        { key: 'action', label: '动作' },
        {
          key: 'member_id',
          label: '主体',
          render: (r) =>
            subjects
              .filter((s) => r[s.value])
              .map((s) => s.label + ' · ' + r[s.value])
              .join(''),
        },
        {
          key: 'include_descendants',
          label: '包含下级',
          render: (r) => (r.include_descendants ? '是' : '否'),
        },
      ]"
      :save="saveGrant"
      :remove="removeGrant"
      :editable="() => false"
      allow-remove-readonly
    />
  </div>
  <section v-if="session.can('policy.manage')" class="card">
    <h2>外部模型出站策略</h2>
    <p class="hint">
      必须同时通过运行配置、租户、所属公司、文档、问题密级与本次请求授权。
    </p>
    <p v-if="policyError" role="alert" class="alert error">{{ policyError }}</p>
    <p v-if="notice" role="status" class="alert success">{{ notice }}</p>
    <template v-if="policies"
      ><p
        :class="[
          'alert',
          capabilities.external_processing_enabled ? 'success' : '',
        ]"
      >
        运行配置：{{
          capabilities.external_processing_enabled
            ? "允许按策略调用"
            : "外部调用已关闭"
        }}
        · Rerank {{ capabilities.rerank_configured ? "已配置" : "未配置" }} ·
        DeepSeek {{ capabilities.generation_configured ? "已配置" : "未配置" }}
      </p>
      <form @submit.prevent="savePolicy" class="form-grid">
        <label
          >策略层级<select v-model="policyCompany">
            <option value="">租户总策略</option>
            <option v-for="c in companies" :key="c.id" :value="c.id">
              公司 · {{ c.name }}
            </option>
          </select></label
        ><label class="check"
          ><input v-model="policy.enabled" type="checkbox" />允许外部处理</label
        ><label
          >允许提供方（多选）<select v-model="policy.providers" multiple>
            <option value="deepseek">DeepSeek</option>
            <option value="dashscope">阿里 Rerank</option>
          </select></label
        ><label
          >允许数据区域（逗号分隔）<input
            v-model="policy.regions"
            placeholder="cn" /></label
        ><label
          >允许出站的最高密级<select v-model.number="policy.max_classification">
            <option v-for="n in 4" :value="n - 1" :key="n">{{ n - 1 }}</option>
          </select></label
        >
        <div class="form-footer">
          <button class="primary" :disabled="busy">保存出站策略</button>
        </div>
      </form>
    </template>
  </section>
</template>
