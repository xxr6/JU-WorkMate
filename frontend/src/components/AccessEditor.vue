<script setup lang="ts">
import { reactive, ref } from "vue";
import type { Row } from "../api/client";
const props = defineProps<{
  value: Row;
  save: (payload: Row) => Promise<void>;
  close: () => void;
}>();
const data = reactive<Row>(JSON.parse(JSON.stringify(props.value)));
const busy = ref(false),
  error = ref("");
const regions = ref((data.abac_rules.allowed_regions || []).join(", "));
const companies = ref((data.abac_rules.allowed_company_ids || []).join(", "));
const positions = ref((data.abac_rules.required_position_ids || []).join(", "));
const types = [
  { value: "member_id", label: "成员" },
  { value: "company_id", label: "公司" },
  { value: "department_id", label: "部门" },
  { value: "position_id", label: "岗位" },
  { value: "role_id", label: "角色" },
];
data.grants = data.grants.map((g: Row) => ({
  ...g,
  subject: types.find((t) => g[t.value])?.value || "member_id",
  subject_id: types.map((t) => g[t.value]).find(Boolean) || "",
}));
const actions = [
  "document.read",
  "document.metadata",
  "document.download",
  "document.preview",
  "document.history.read",
];
function csv(text: string) {
  return text
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
}
async function submit() {
  error.value = "";
  busy.value = true;
  try {
    await props.save({
      classification: Number(data.classification),
      visibility: data.visibility,
      access_department_id:
        data.visibility === "DEPARTMENT"
          ? data.access_department_id || null
          : null,
      include_descendants: data.include_descendants,
      external_processing_allowed: data.external_processing_allowed,
      abac_rules: {
        allowed_regions: csv(regions.value),
        allowed_company_ids: csv(companies.value),
        required_position_ids: csv(positions.value),
      },
      grants: data.grants.map((g: Row) => ({
        action: g.action,
        effect: g.effect,
        [g.subject]: g.subject_id,
        include_descendants: g.include_descendants,
      })),
    });
    props.close();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <dialog
    v-modal="
      () => {
        if (!busy) close();
      }
    "
    open
    class="modal-dialog wide"
    aria-modal="true"
    aria-label="版本权限策略"
  >
    <div class="toolbar">
      <h2>版本权限 · ABAC 与 ACL</h2>
      <button @click="close" :disabled="busy">关闭</button>
    </div>
    <p class="hint">
      密级是强制上限；可见范围与 ACL 不会越过知识库、区域和岗位规则。PRIVATE
      仅本人。提交后权限冻结。
    </p>
    <form @submit.prevent="submit">
      <fieldset :disabled="data.frozen || busy">
        <div class="form-grid">
          <label
            >密级<select v-model.number="data.classification">
              <option v-for="n in 4" :value="n - 1" :key="n">
                {{ n - 1 }}
              </option>
            </select></label
          >
          <label
            >可见范围<select v-model="data.visibility">
              <option value="TENANT">租户内公开</option>
              <option value="COMPANY">本公司</option>
              <option value="DEPARTMENT">指定部门</option>
              <option value="TARGETED">指定主体（ACL）</option>
              <option value="PRIVATE">仅本人</option>
            </select></label
          >
          <label v-if="data.visibility === 'DEPARTMENT'"
            >指定访问部门 UUID（留空使用所属部门）<input
              v-model.trim="data.access_department_id" /></label
          ><label class="check"
            ><input
              type="checkbox"
              v-model="data.include_descendants"
            />包含下级组织</label
          ><label class="check"
            ><input
              type="checkbox"
              v-model="data.external_processing_allowed"
            />允许外部模型处理（仍需租户/公司策略）</label
          >
          <label
            >允许的数据区域（逗号分隔，空为不额外限制）<input
              v-model="regions" /></label
          ><label
            >允许的公司 UUID（逗号分隔）<input v-model="companies" /></label
          ><label
            >必须具备的岗位 UUID（逗号分隔）<input v-model="positions"
          /></label>
        </div>
        <h3>文档 ACL</h3>
        <div v-for="(g, i) in data.grants" :key="i" class="grant-row">
          <label
            >效果<select v-model="g.effect">
              <option>ALLOW</option>
              <option>DENY</option>
            </select></label
          ><label
            >动作<select v-model="g.action">
              <option v-for="a in actions" :key="a">{{ a }}</option>
            </select></label
          >
          <label
            >主体<select v-model="g.subject">
              <option v-for="t in types" :key="t.value" :value="t.value">
                {{ t.label }}
              </option>
            </select></label
          ><label>主体 UUID<input v-model.trim="g.subject_id" required /></label
          ><label class="check"
            ><input
              type="checkbox"
              v-model="g.include_descendants"
            />下级</label
          ><button type="button" @click="data.grants.splice(i, 1)">移除</button>
        </div>
        <button
          type="button"
          @click="
            data.grants.push({
              effect: 'ALLOW',
              action: 'document.read',
              subject: 'member_id',
              subject_id: '',
              include_descendants: false,
            })
          "
        >
          添加 ACL 条目
        </button>
        <div class="form-footer"><button class="primary">保存策略</button></div>
      </fieldset>
    </form>
    <p v-if="data.frozen" class="alert">
      此版本已提交，策略只读。请上传新版本修改。
    </p>
    <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  </dialog>
</template>
