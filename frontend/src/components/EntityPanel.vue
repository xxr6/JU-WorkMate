<script setup lang="ts">
import { computed, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { Plus, EditPen, Delete, Search } from "@element-plus/icons-vue";
import type { Row } from "../api/client";
export type Field = {
  key: string;
  label: string;
  type?: string;
  required?: boolean;
  nullable?: boolean;
  options?: { value: string; label: string }[];
  initial?: any;
  visible?: (row: Row) => boolean;
  help?: string;
  min?: number;
  max?: number;
  disabledOnEdit?: boolean;
};
const props = defineProps<{
  title: string;
  rows: Row[];
  fields: Field[];
  columns: { key: string; label: string; render?: (row: Row) => string }[];
  save?: (payload: Row, id?: string) => Promise<void>;
  remove?: (row: Row) => Promise<void>;
  editable?: (row: Row) => boolean;
  allowRemoveReadonly?: boolean;
  beforeEdit?: (row: Row) => Promise<Row>;
}>();
const model = ref<Row>({}),
  editor = ref(false),
  editId = ref<string>(),
  busy = ref(false),
  error = ref(""),
  search = ref(""),
  page = ref(1);
const shown = computed(() =>
  props.fields.filter(
    (f) =>
      !f.visible || f.visible({ ...model.value, __editing: !!editId.value }),
  ),
);
const filtered = computed(() =>
  props.rows.filter(
    (r) =>
      !search.value ||
      props.columns.some((c) =>
        String(c.render ? c.render(r) : r[c.key] || "")
          .toLowerCase()
          .includes(search.value.toLowerCase()),
      ),
  ),
);
const paged = computed(() =>
  filtered.value.slice((page.value - 1) * 10, page.value * 10),
);
async function edit(row?: Row) {
  error.value = "";
  try {
    const data = row && props.beforeEdit ? await props.beforeEdit(row) : row;
    editId.value = row?.id;
    model.value = Object.fromEntries(
      props.fields.map((f) => {
        let value =
          data?.[f.key] ??
          f.initial ??
          (f.type === "checkbox" ? false : f.type === "multi" ? [] : "");
        if (f.type === "csv" && Array.isArray(value)) value = value.join(", ");
        if (f.type === "datetime-local" && value)
          value = new Date(
            new Date(value).getTime() -
              new Date(value).getTimezoneOffset() * 60000,
          )
            .toISOString()
            .slice(0, 16);
        return [f.key, value];
      }),
    );
    editor.value = true;
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function submit() {
  busy.value = true;
  error.value = "";
  try {
    const data: Row = {};
    for (const f of shown.value) {
      let v = model.value[f.key];
      if (
        f.required &&
        (v === "" ||
          v === null ||
          v === undefined ||
          (Array.isArray(v) && !v.length))
      )
        throw Error(`请填写${f.label}`);
      if (f.type === "csv")
        v = String(v)
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
      else if (f.type === "number") v = Number(v);
      else if (f.type === "datetime-local")
        v = v ? new Date(v).toISOString() : null;
      else if (v === "" && f.nullable) v = null;
      data[f.key] = v;
    }
    await props.save?.(data, editId.value);
    editor.value = false;
    model.value = {};
    ElMessage.success("保存成功");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function destroy(row: Row) {
  try {
    await ElMessageBox.confirm(
      `确认删除「${row.name || row.login_name || row.id}」？有关联人员或业务引用时系统会阻止删除。`,
      "删除确认",
      {
        type: "warning",
        confirmButtonText: "确认删除",
        cancelButtonText: "取消",
      },
    );
  } catch {
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    await props.remove?.(row);
    ElMessage.success("删除成功");
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <section class="card entity-panel">
    <div class="toolbar">
      <div>
        <h2>{{ title }}</h2>
        <el-tag size="small" type="info">{{ rows.length }} 条记录</el-tag>
      </div>
      <div>
        <el-input
          v-model="search"
          :prefix-icon="Search"
          placeholder="搜索记录"
          clearable
          @input="page = 1"
        /><el-button v-if="save" type="primary" :icon="Plus" @click="edit()"
          >新增{{ title }}</el-button
        >
      </div>
    </div>
    <el-alert
      v-if="error && !editor"
      :title="error"
      type="error"
      show-icon
      closable
      @close="error = ''"
    />
    <el-table
      :data="paged"
      stripe
      style="width: 100%"
      row-key="id"
      empty-text="暂无记录，点击新增开始维护"
      ><el-table-column
        v-for="c in columns"
        :key="c.key"
        :label="c.label"
        min-width="130"
        show-overflow-tooltip
        ><template #default="{ row }">{{
          c.render ? c.render(row) : (row[c.key] ?? "—")
        }}</template></el-table-column
      >
      <el-table-column
        v-if="save || remove"
        label="操作"
        min-width="230"
        fixed="right"
        ><template #default="{ row }"
          ><el-button
            v-if="save && (!editable || editable(row))"
            link
            type="primary"
            :icon="EditPen"
            @click="edit(row)"
            :disabled="busy"
            >编辑</el-button
          ><el-button
            v-if="remove && (allowRemoveReadonly || !editable || editable(row))"
            link
            type="danger"
            :icon="Delete"
            @click="destroy(row)"
            :disabled="busy"
            >删除</el-button
          ><slot name="actions" :row="row" /></template
      ></el-table-column> </el-table
    ><el-pagination
      v-if="filtered.length > 10"
      v-model:current-page="page"
      :page-size="10"
      :total="filtered.length"
      layout="total, prev, pager, next"
      class="panel-pagination"
    />
    <el-dialog
      v-model="editor"
      :title="`${editId ? '编辑' : '新增'}${title}`"
      width="min(760px, calc(100vw - 32px))"
      destroy-on-close
      :close-on-click-modal="false"
      :close-on-press-escape="!busy"
      @closed="model = {}"
    >
      <el-alert
        v-if="error"
        :title="error"
        type="error"
        show-icon
        :closable="false"
      />
      <el-form label-position="top" class="form-grid" @submit.prevent="submit"
        ><el-form-item
          v-for="f in shown"
          :key="f.key"
          :label="f.label"
          :required="f.required"
        >
          <el-select
            v-if="f.options?.length"
            v-model="model[f.key]"
            :multiple="f.type === 'multi'"
            filterable
            :clearable="f.nullable"
            :disabled="!!editId && f.disabledOnEdit"
            style="width: 100%"
            :placeholder="`请选择${f.label}`"
            ><el-option
              v-for="o in f.options"
              :key="o.value"
              :value="o.value"
              :label="o.label"
          /></el-select>
          <el-switch v-else-if="f.type === 'checkbox'" v-model="model[f.key]" />
          <el-input-number
            v-else-if="f.type === 'number'"
            v-model="model[f.key]"
            :min="f.min ?? 0"
            :max="f.max ?? 3"
            style="width: 100%"
          />
          <el-input
            v-else
            v-model="model[f.key]"
            :type="f.type === 'csv' ? 'text' : f.type || 'text'"
            :show-password="f.type === 'password'"
            :disabled="!!editId && f.disabledOnEdit"
            :autocomplete="f.type === 'password' ? 'new-password' : 'off'"
          />
          <div v-if="f.help" class="field-help">{{ f.help }}</div></el-form-item
        ></el-form
      >
      <template #footer
        ><el-button @click="editor = false" :disabled="busy">取消</el-button
        ><el-button type="primary" @click="submit" :loading="busy"
          >保存</el-button
        ></template
      >
    </el-dialog>
  </section>
</template>
