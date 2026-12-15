import { defineStore } from "pinia";
import { ref } from "vue";
import {
  api,
  allPages,
  clearSession,
  hasSession,
  json,
  onExpired,
  saveSession,
  type Row,
} from "../api/client";
export const useSession = defineStore("session", () => {
  const me = ref<Row | null>(null),
    permissions = ref<string[]>([]),
    assignments = ref<Row[]>([]);
  const bases = ref<Row[]>([]),
    scopePermissions = ref<Record<string, string[]>>({});
  const error = ref(""),
    ready = ref(false);
  let booting: Promise<void> | null = null;
  function reset() {
    clearSession();
    me.value = null;
    permissions.value = [];
    assignments.value = [];
    bases.value = [];
    scopePermissions.value = {};
    error.value = "";
  }
  onExpired(() => {
    reset();
    window.location.hash = "#/login";
  });
  async function load() {
    const identity = await api("/me");
    const nav = await api("/me/navigation");
    const libraries = await allPages("/knowledge-bases");
    me.value = identity;
    permissions.value = nav.permissions;
    assignments.value = nav.assignments;
    bases.value = libraries;
    scopePermissions.value = {};
  }
  async function boot() {
    if (ready.value) return;
    if (!booting)
      booting = (async () => {
        try {
          if (hasSession()) await load();
        } catch (e) {
          error.value = (e as Error).message;
          if (!hasSession()) reset();
        } finally {
          ready.value = true;
          booting = null;
        }
      })();
    await booting;
  }
  async function login(payload: Row) {
    reset();
    const pair = await api("/auth/login", json("POST", payload), false);
    saveSession(pair);
    try {
      await load();
      ready.value = true;
    } catch (e) {
      reset();
      throw e;
    }
  }
  async function logout() {
    try {
      if (hasSession()) await api("/auth/logout", json("POST"));
    } finally {
      reset();
      window.location.hash = "#/login";
    }
  }
  async function scoped(scope: Row) {
    const params = new URLSearchParams(
      Object.entries(scope).filter(([, v]) => !!v) as [string, string][],
    );
    const key = params.toString();
    const data = await api("/me/permissions?" + key);
    scopePermissions.value[key] = data.permissions;
    return data.permissions as string[];
  }
  function can(code: string) {
    return permissions.value.includes(code);
  }
  async function mutate(path: string, method: string, payload?: Row) {
    // Revision comes from the last rendered state; conflicts are surfaced, never retried silently.
    const result = await api(
      path,
      json(method, payload, { "If-Match": String(me.value?.revision || 0) }),
    );
    await load();
    return result;
  }
  return {
    me,
    permissions,
    assignments,
    bases,
    error,
    ready,
    scopePermissions,
    boot,
    load,
    login,
    logout,
    reset,
    scoped,
    can,
    mutate,
  };
});
