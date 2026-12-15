<script setup lang="ts">
import { ref, computed } from "vue";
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
  error = ref("");
const shown = computed(() =>
  props.fields.filter((f) => !f.visible || f.visible(model.value)),
);
async function edit(row?: Row) {
  error.value = "";
  try {
    const data = row && props.beforeEdit ? await props.beforeEdit(row) : row;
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
    editId.value = row?.id;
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
      let value = model.value[f.key];
      if (f.type === "csv")
        value = String(value)
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
      else if (f.type === "number") value = Number(value);
      else if (f.type === "datetime-local")
        value = value ? new Date(value).toISOString() : null;
      else if (value === "" && f.nullable) value = null;
      data[f.key] = value;
    }
    await props.save?.(data, editId.value);
    editor.value = false;
    model.value = {};
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function destroy(row: Row) {
  if (!window.confirm(`确认移除 ${row.name || row.login_name || row.id}？`))
    return;
  busy.value = true;
  error.value = "";
  try {
    await props.remove?.(row);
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
      <h2>{{ title }}</h2>
      <button v-if="save" class="primary" @click="edit()">新增</button>
    </div>
    <p v-if="error" role="alert" class="alert error">{{ error }}</p>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th v-for="c in columns" :key="c.key">{{ c.label }}</th>
            <th v-if="save || remove">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.id">
            <td v-for="c in columns" :key="c.key">
              {{ c.render ? c.render(row) : (row[c.key] ?? "—") }}
            </td>
            <td v-if="save || remove" class="actions">
              <button
                v-if="save && (!editable || editable(row))"
                @click="edit(row)"
                :disabled="busy"
              >
                编辑</button
              ><button
                v-if="
                  remove && (allowRemoveReadonly || !editable || editable(row))
                "
                @click="destroy(row)"
                :disabled="busy"
              >
                移除</button
              ><slot name="actions" :row="row" />
            </td>
          </tr>
          <tr v-if="!rows.length">
            <td :colspan="columns.length + 1" class="empty">暂无记录</td>
          </tr>
        </tbody>
      </table>
    </div>
    <dialog
      v-modal="
        () => {
          if (!busy) {
            editor = false;
            model = {};
          }
        }
      "
      :open="editor"
      v-if="editor"
      class="modal-dialog"
      aria-modal="true"
      :aria-label="title"
    >
      <div class="toolbar">
        <h2>{{ editId ? "编辑" : "新增" }}{{ title }}</h2>
        <button
          @click="
            editor = false;
            model = {};
          "
          :disabled="busy"
        >
          关闭
        </button>
      </div>
      <form @submit.prevent="submit" class="form-grid">
        <label
          v-for="f in shown"
          :key="f.key"
          :class="{ check: f.type === 'checkbox' }"
          >{{ f.label }}
          <select
            v-if="f.options?.length"
            v-model="model[f.key]"
            :multiple="f.type === 'multi'"
            :required="f.required"
          >
            <option v-if="f.nullable" value="">不设置</option>
            <option v-for="o in f.options" :key="o.value" :value="o.value">
              {{ o.label }}
            </option>
          </select>
          <input
            v-else
            v-model="model[f.key]"
            :type="f.type === 'csv' ? 'text' : f.type || 'text'"
            :required="f.required"
            :autocomplete="f.type === 'password' ? 'new-password' : 'off'"
          />
        </label>
        <div class="form-footer">
          <button class="primary" :disabled="busy">
            {{ busy ? "保存中…" : "保存" }}</button><span
            >授权修改即时生效；冲突时请刷新后重试。</span
          >
        </div>
      </form>
      <p v-if="error" role="alert" class="alert error">{{ error }}</p>
    </dialog>
  </section>
</template>
