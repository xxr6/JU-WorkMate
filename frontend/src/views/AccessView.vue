<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import EntityPanel, { type Field } from "../components/EntityPanel.vue";
import { allPages, api, type Row } from "../api/client";
import { useSession } from "../stores/session";
const session = useSession(),
  roles = ref<Row[]>([]),
  bindings = ref<Row[]>([]),
  members = ref<Row[]>([]),
  companies = ref<Row[]>([]),
  departments = ref<Row[]>([]),
  dictionary = ref<string[]>([]),
  error = ref("");
const selectedRole = ref<Row | null>(null);
async function inspectRole(row: Row) {
  try {
    selectedRole.value = await api("/roles/" + row.id);
  } catch (e) {
    error.value = (e as Error).message;
  }
}
const options = (rows: Row[]) =>
  rows.map((r) => ({ value: r.id, label: r.name || r.login_name }));
const roleFields = computed<Field[]>(() => [
  { key: "code", label: "角色编码", required: true },
  { key: "name", label: "角色名称", required: true },
  {
    key: "permissions",
    label: "动作权限（Ctrl / Command 多选）",
    type: "multi",
    options: dictionary.value.map((c) => ({ value: c, label: c })),
  },
]);
const bindingFields = computed<Field[]>(() => [
  {
    key: "member_id",
    label: "成员",
    options: options(members.value),
    required: true,
  },
  {
    key: "role_id",
    label: "角色",
    options: options(roles.value),
    required: true,
  },
  {
    key: "scope_type",
    label: "作用范围",
    options: ["TENANT", "COMPANY", "DEPARTMENT", "KB"].map((v) => ({
      value: v,
      label:
        {
          TENANT: "整个租户",
          COMPANY: "指定公司",
          DEPARTMENT: "指定部门",
          KB: "指定知识库",
        }[v] || v,
    })),
    initial: "TENANT",
  },
  {
    key: "company_id",
    label: "公司",
    options: options(companies.value),
    required: true,
    visible: (r) => r.scope_type === "COMPANY",
  },
  {
    key: "department_id",
    label: "部门",
    options: options(departments.value),
    required: true,
    visible: (r) => r.scope_type === "DEPARTMENT",
  },
  {
    key: "kb_id",
    label: "知识库",
    options: options(session.bases),
    required: true,
    visible: (r) => r.scope_type === "KB",
  },
  { key: "include_descendants", label: "包含下级组织", type: "checkbox" },
]);
async function load() {
  error.value = "";
  try {
    await session.load();
    [roles.value, bindings.value, dictionary.value] = await Promise.all([
      allPages("/roles"),
      allPages("/role-bindings"),
      api("/permissions"),
    ]);
    if (session.can("member.manage"))
      members.value = await allPages("/members");
    if (session.can("organization.read"))
      [companies.value, departments.value] = await Promise.all([
        allPages("/companies"),
        allPages("/departments"),
      ]);
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function saveRole(payload: Row, id?: string) {
  await session.mutate(
    "/roles" + (id ? "/" + id : ""),
    id ? "PUT" : "POST",
    payload,
  );
  await load();
}
async function removeRole(row: Row) {
  await session.mutate("/roles/" + row.id, "DELETE");
  await load();
}
async function bind(payload: Row) {
  await session.mutate("/role-bindings", "POST", payload);
  await load();
}
async function unbind(row: Row) {
  await session.mutate("/role-bindings/" + row.id, "DELETE");
  await load();
}
onMounted(load);
</script>
<template>
  <div class="heading">
    <div class="eyebrow">ROLES & BOUNDARIES</div>
    <h1>动作与范围，共同授权</h1>
    <p>
      RBAC 定义动作和组织范围，ABAC 与 ACL
      继续限制文档。管理员身份不自动获得全部正文访问权。
    </p>
  </div>
  <p v-if="error" class="alert error" role="alert">{{ error }}</p>
  <div class="toolbar"><button @click="load">刷新权限状态</button></div>
  <EntityPanel
    title="角色"
    :rows="roles"
    :fields="roleFields"
    :columns="[
      { key: 'name', label: '名称' },
      { key: 'code', label: '编码' },
      {
        key: 'system_managed',
        label: '类型',
        render: (r) => (r.system_managed ? '系统角色（只读）' : '自定义角色'),
      },
    ]"
    :save="saveRole"
    :remove="removeRole"
    :editable="(r) => !r.system_managed"
    :before-edit="(r) => api('/roles/' + r.id)"
    ><template #actions="{ row }"
      ><button @click="inspectRole(row)">查看权限</button></template
    ></EntityPanel
  >
  <EntityPanel
    title="角色范围绑定"
    :rows="bindings"
    :fields="bindingFields"
    :columns="[
      {
        key: 'member_id',
        label: '成员',
        render: (r) =>
          members.find((m) => m.id === r.member_id)?.login_name || r.member_id,
      },
      {
        key: 'role_id',
        label: '角色',
        render: (r) => roles.find((m) => m.id === r.role_id)?.name || r.role_id,
      },
      { key: 'scope_type', label: '范围' },
      {
        key: 'company_id',
        label: '作用对象',
        render: (r) =>
          [...companies, ...departments, ...session.bases].find(
            (m) => m.id === (r.company_id || r.department_id || r.kb_id),
          )?.name || '整个租户',
      },
      {
        key: 'include_descendants',
        label: '含下级',
        render: (r) => (r.include_descendants ? '是' : '否'),
      },
    ]"
    :save="bind"
    :remove="unbind"
    :editable="() => false"
    allow-remove-readonly
  />
  <dialog
    v-if="selectedRole"
    v-modal="() => (selectedRole = null)"
    open
    class="modal-dialog"
    aria-modal="true"
    aria-label="角色权限详情"
  >
    <div class="toolbar">
      <h2>{{ selectedRole.name }}</h2>
      <button @click="selectedRole = null">关闭</button>
    </div>
    <p class="hint">动作权限还需结合绑定范围和文档策略判定。</p>
    <ul class="simple-list">
      <li v-for="code in selectedRole.permissions" :key="code">{{ code }}</li>
    </ul>
  </dialog>
</template>
