<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import EntityPanel, { type Field } from "../components/EntityPanel.vue";
import { allPages, type Row } from "../api/client";
import { useSession } from "../stores/session";
import { useRoute } from "vue-router";
import { api } from "../api/client";
const route = useRoute(),
  roles = ref<Row[]>([]);
const session = useSession(),
  error = ref(""),
  loading = ref(false),
  tab = ref(String(route.query.tab || "companies"));
const companies = ref<Row[]>([]),
  departments = ref<Row[]>([]),
  positions = ref<Row[]>([]),
  members = ref<Row[]>([]),
  assignments = ref<Row[]>([]);
const companyOptions = computed(() =>
  companies.value.map((c) => ({ value: c.id, label: c.name })),
);
const deptOptions = computed(() =>
  departments.value.map((c) => ({ value: c.id, label: c.name })),
);
const memberOptions = computed(() =>
  members.value.map((c) => ({ value: c.id, label: c.login_name })),
);
const positionOptions = computed(() =>
  positions.value.map((c) => ({ value: c.id, label: c.name })),
);
const nameOf = (rows: Row[], id: string) =>
  rows.find((r) => r.id === id)?.name || id || "—";
const companyFields = computed<Field[]>(() => [
  { key: "code", label: "编码", required: true },
  { key: "name", label: "公司名称", required: true },
  {
    key: "parent_id",
    label: "上级公司",
    options: companyOptions.value,
    nullable: true,
  },
  {
    key: "country_code",
    label: "国家代码（两位大写）",
    required: true,
    initial: "CN",
  },
  {
    key: "data_region",
    label: "数据区域",
    required: true,
    initial: session.me?.region,
  },
]);
const departmentFields = computed<Field[]>(() => [
  {
    key: "company_id",
    label: "所属公司",
    options: companyOptions.value,
    required: true,
  },
  { key: "code", label: "部门编码", required: true },
  { key: "name", label: "部门名称", required: true },
  {
    key: "parent_id",
    label: "上级部门（同公司）",
    options: deptOptions.value,
    nullable: true,
  },
]);
const positionFields = computed<Field[]>(() => [
  {
    key: "company_id",
    label: "所属公司",
    options: companyOptions.value,
    required: true,
  },
  { key: "code", label: "岗位编码", required: true },
  { key: "name", label: "岗位名称", required: true },
]);
const memberFields = computed<Field[]>(() => [
  { key: "login_name", label: "登录名", required: true, disabledOnEdit: true },
  {
    key: "password",
    label: session.me?.demo_mode
      ? "初始密码（演示环境至少 6 位）"
      : "初始密码（至少 12 位）",
    type: "password",
    required: true,
    visible: (r) => !r.__editing,
    help: session.me?.demo_mode
      ? "演示环境至少 6 位，例如 123456"
      : "正式环境至少 12 位",
  },
  {
    key: "status",
    label: "状态",
    options: [
      { value: "ACTIVE", label: "启用" },
      { value: "DISABLED", label: "停用" },
    ],
    initial: "ACTIVE",
  },
  {
    key: "clearance_level",
    label: "密级上限（0 公开 / 1 内部 / 2 机密 / 3 严格保密）",
    type: "number",
    initial: 1,
  },
  {
    key: "allowed_regions",
    label: "允许区域（逗号分隔）",
    type: "csv",
    initial: session.me?.region ? [session.me.region] : [],
  },
  {
    key: "company_id",
    label: "所属公司",
    options: companyOptions.value,
    required: true,
  },
  {
    key: "department_id",
    label: "所属部门",
    options: deptOptions.value,
    required: true,
  },
  {
    key: "position_id",
    label: "岗位",
    options: positionOptions.value,
    nullable: true,
  },
  {
    key: "role_ids",
    label: "租户角色",
    type: "multi",
    required: true,
    options: roles.value.map((r) => ({ value: r.id, label: r.name })),
    initial: roles.value.filter((r) => r.code === "employee").map((r) => r.id),
    help: "公司/部门范围角色在角色权限中绑定；此处只维护租户角色。",
  },
]);
const assignmentFields = computed<Field[]>(() => [
  {
    key: "member_id",
    label: "成员",
    options: memberOptions.value,
    required: true,
  },
  {
    key: "company_id",
    label: "公司",
    options: companyOptions.value,
    required: true,
  },
  {
    key: "department_id",
    label: "部门（须属于所选公司）",
    options: deptOptions.value,
    required: true,
  },
  {
    key: "position_id",
    label: "岗位",
    options: positionOptions.value,
    nullable: true,
  },
  { key: "is_primary", label: "主要任职", type: "checkbox" },
  {
    key: "starts_at",
    label: "开始时间（本机时区）",
    type: "datetime-local",
    nullable: true,
  },
  {
    key: "ends_at",
    label: "截止时间（排他）",
    type: "datetime-local",
    nullable: true,
  },
]);
function tree(rows: Row[], parent: string | null = null, depth = 0): Row[] {
  return rows
    .filter((r) =>
      parent === null
        ? !r.parent_id || !rows.some((p) => p.id === r.parent_id)
        : r.parent_id === parent,
    )
    .flatMap((r) => [{ ...r, depth }, ...tree(rows, r.id, depth + 1)]);
}
const treeCompanies = computed(() => tree(companies.value));
const treeDepartments = computed(() => tree(departments.value));
async function load() {
  loading.value = true;
  error.value = "";
  try {
    await session.load();
    [companies.value, departments.value, positions.value, assignments.value] =
      await Promise.all(
        ["/companies", "/departments", "/positions", "/assignments"].map(
          allPages,
        ),
      );
    members.value = session.can("member.manage")
      ? await allPages("/members")
      : [];
    if (session.can("role.manage")) roles.value = await allPages("/roles");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}
function save(resource: string) {
  return async (payload: Row, id?: string) => {
    if (resource === "members") {
      if (id) {
        delete payload.login_name;
        delete payload.password;
      } else {
        delete payload.status;
        if (
          !payload.password ||
          payload.password.length < (session.me?.demo_mode ? 6 : 12)
        )
          throw Error(
            session.me?.demo_mode ? "演示密码至少 6 位" : "初始密码至少 12 位",
          );
      }
    }
    await session.mutate(
      `/${resource}${id ? "/" + id : ""}`,
      id ? "PUT" : "POST",
      payload,
    );
    await load();
  };
}
function remove(resource: string) {
  return async (row: Row) => {
    await session.mutate(`/${resource}/${row.id}`, "DELETE");
    await load();
  };
}
onMounted(load);
</script>
<template>
  <div class="heading">
    <div class="eyebrow">ORGANIZATION & PEOPLE</div>
    <h1>让组织与权限对应</h1>
    <p>集团内公司、部门、岗位和多任职。组织调整即时影响访问判定。</p>
  </div>
  <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  <div class="toolbar">
    <div class="tabs">
      <button
        v-for="(label, key) in {
          companies: '公司与部门',
          positions: '岗位',
          members: '成员',
          assignments: '任职',
        }"
        v-show="key !== 'members' || session.can('member.manage')"
        :key="key"
        :class="{ active: tab === key }"
        @click="tab = String(key)"
      >
        {{ label }}
      </button>
    </div>
    <button @click="load" :disabled="loading">刷新</button>
  </div>
  <div v-if="tab === 'companies'" class="organization-grid">
    <section class="card org-tree">
      <h2>公司树</h2>
      <p
        v-for="c in treeCompanies"
        :key="c.id"
        :style="{ paddingLeft: c.depth * 18 + 'px' }"
      >
        ↳ {{ c.name
        }}<small class="block"
          >{{ c.country_code }} · {{ c.data_region }}</small
        >
      </p>
      <p v-if="!companies.length" class="empty">暂无可访问的公司</p>
      <h2>部门树</h2>
      <p
        v-for="d in treeDepartments"
        :key="d.id"
        :style="{ paddingLeft: d.depth * 18 + 'px' }"
      >
        ↳ {{ d.name
        }}<small class="block">{{ nameOf(companies, d.company_id) }}</small>
      </p>
    </section>
    <div>
      <EntityPanel
        title="公司"
        :rows="companies"
        :fields="companyFields"
        :columns="[
          { key: 'name', label: '名称' },
          { key: 'code', label: '编码' },
          {
            key: 'parent_id',
            label: '上级',
            render: (r) => nameOf(companies, r.parent_id),
          },
          { key: 'data_region', label: '区域' },
        ]"
        :save="
          session.can('organization.manage') ? save('companies') : undefined
        "
        :remove="
          session.can('organization.manage') ? remove('companies') : undefined
        "
      />
      <EntityPanel
        title="部门"
        :rows="departments"
        :fields="departmentFields"
        :columns="[
          { key: 'name', label: '名称' },
          {
            key: 'company_id',
            label: '公司',
            render: (r) => nameOf(companies, r.company_id),
          },
          {
            key: 'parent_id',
            label: '上级部门',
            render: (r) => nameOf(departments, r.parent_id),
          },
        ]"
        :save="
          session.can('organization.manage') ? save('departments') : undefined
        "
        :remove="
          session.can('organization.manage') ? remove('departments') : undefined
        "
      />
    </div>
  </div>
  <EntityPanel
    v-if="tab === 'positions'"
    title="岗位"
    :rows="positions"
    :fields="positionFields"
    :columns="[
      { key: 'name', label: '名称' },
      { key: 'code', label: '编码' },
      {
        key: 'company_id',
        label: '公司',
        render: (r) => nameOf(companies, r.company_id),
      },
    ]"
    :save="session.can('organization.manage') ? save('positions') : undefined"
    :remove="
      session.can('organization.manage') ? remove('positions') : undefined
    "
  />
  <EntityPanel
    v-if="tab === 'members'"
    title="成员"
    :rows="members"
    :fields="memberFields"
    :columns="[
      { key: 'login_name', label: '账号' },
      { key: 'status', label: '状态' },
      { key: 'clearance_level', label: '密级上限' },
      {
        key: 'department_id',
        label: '所属部门',
        render: (r) => nameOf(departments, r.department_id),
      },
      {
        key: 'allowed_regions',
        label: '允许区域',
        render: (r) => r.allowed_regions.join(', '),
      },
    ]"
    :save="session.can('member.manage') ? save('members') : undefined"
    :before-edit="(r) => api('/members/' + r.id)"
    :remove="session.can('member.manage') ? remove('members') : undefined"
  />
  <EntityPanel
    v-if="tab === 'assignments'"
    title="任职"
    :rows="assignments"
    :fields="assignmentFields"
    allow-remove-readonly
    :columns="[
      {
        key: 'member_id',
        label: '成员',
        render: (r) =>
          members.find((m) => m.id === r.member_id)?.login_name || r.member_id,
      },
      {
        key: 'company_id',
        label: '公司',
        render: (r) => nameOf(companies, r.company_id),
      },
      {
        key: 'department_id',
        label: '部门',
        render: (r) => nameOf(departments, r.department_id),
      },
      {
        key: 'position_id',
        label: '岗位',
        render: (r) => nameOf(positions, r.position_id),
      },
      {
        key: 'ends_at',
        label: '任职截止',
        render: (r) =>
          r.ends_at ? new Date(r.ends_at).toLocaleString() : '永久',
      },
    ]"
    :save="session.can('member.manage') ? save('assignments') : undefined"
    :remove="session.can('member.manage') ? remove('assignments') : undefined"
  />
</template>
