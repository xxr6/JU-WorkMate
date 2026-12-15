export type Row = Record<string, any>;
export class ApiError extends Error {
  constructor(
    public code: string,
    public trace = "",
    public status = 0,
  ) {
    const labels: Record<string, string> = {
      FORBIDDEN: "没有此操作的权限",
      UNAUTHENTICATED: "会话已失效，请重新登录",
      NOT_FOUND: "资源不存在或无权访问",
      REVISION_CONFLICT: "数据已更新，请刷新后重试",
      VERSION_ACCESS_FROZEN: "已提交版本不能修改，请创建新版本",
      EVIDENCE_CHANGED: "来源或权限已变化，答案已丢弃，请重新提问",
      MODEL_AUDIT_UNAVAILABLE: "审计暂时不可用，已停止模型调用",
      DATABASE_UNAVAILABLE: "数据库暂时不可用",
      VALIDATION_ERROR: "参数不合法，请检查必填项、UUID、密级和时间范围",
      RESOURCE_CONFLICT: "资源编码重复或关联无效，请检查后刷新重试",
      CONVERSATION_BUSY: "此会话正在处理问题",
      ROLE_IN_USE: "角色已分配给用户，解除绑定后才能删除",
      ORGANIZATION_HAS_MEMBERS: "该部门或岗位仍有人员，转移任职后才能删除",
      ORGANIZATION_NODE_IN_USE: "存在下级部门，请先调整组织结构",
      PASSWORD_TOO_SHORT: "正式环境密码至少 12 位",
      INVALID_ASSIGNMENT: "公司、部门和岗位不匹配",
      INVALID_DEPARTMENT: "指定部门必须属于当前公司",
      DEPARTMENT_REQUIRED: "请选择具体的生效部门",
      CANNOT_DELETE_SELF: "不能删除当前登录账号",
    };
    super(`${labels[code] || code}${trace ? ` · 追踪 ${trace}` : ""}`);
  }
}
let epoch = 0;
const pending = new Set<AbortController>();
let refreshJob: Promise<void> | null = null;
let expired: () => void = () => {};
export function onExpired(handler: () => void) {
  expired = handler;
}
export function clearSession() {
  epoch++;
  pending.forEach((c) => c.abort());
  pending.clear();
  sessionStorage.removeItem("jwm_access");
  sessionStorage.removeItem("jwm_refresh");
  refreshJob = null;
}
export function saveSession(pair: Row) {
  clearSession();
  sessionStorage.setItem("jwm_access", pair.access_token);
  sessionStorage.setItem("jwm_refresh", pair.refresh_token);
}
export function hasSession() {
  return !!sessionStorage.getItem("jwm_access");
}
async function rotate(start: number) {
  if (!refreshJob) {
    const job = (async () => {
      const token = sessionStorage.getItem("jwm_refresh");
      if (!token) throw new ApiError("UNAUTHENTICATED", "", 401);
      const response = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: token }),
      });
      const pair = await response.json();
      if (start !== epoch)
        throw new DOMException("Session changed", "AbortError");
      if (!response.ok)
        throw new ApiError(pair.code || "UNAUTHENTICATED", pair.trace_id, 401);
      sessionStorage.setItem("jwm_access", pair.access_token);
      sessionStorage.setItem("jwm_refresh", pair.refresh_token);
    })();
    refreshJob = job;
    job
      .finally(() => {
        if (refreshJob === job) refreshJob = null;
      })
      .catch(() => {});
  }
  return refreshJob;
}
export async function request(
  path: string,
  options: RequestInit = {},
  auth = true,
  retry = true,
): Promise<Response> {
  const start = epoch,
    controller = new AbortController();
  pending.add(controller);
  const headers = new Headers(options.headers);
  if (auth && hasSession())
    headers.set(
      "Authorization",
      "Bearer " + sessionStorage.getItem("jwm_access"),
    );
  if (options.body && !(options.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  let retained = false;
  try {
    const response = await fetch("/api/v1" + path, {
      ...options,
      headers,
      signal: options.signal
        ? AbortSignal.any([controller.signal, options.signal])
        : controller.signal,
    });
    if (start !== epoch)
      throw new DOMException("Session changed", "AbortError");
    if (response.status === 401 && auth && retry) {
      try {
        if (
          headers.get("Authorization") ===
          "Bearer " + sessionStorage.getItem("jwm_access")
        )
          await rotate(start);
      } catch (error) {
        if (start === epoch) {
          clearSession();
          expired();
        }
        throw error;
      }
      if (start !== epoch)
        throw new DOMException("Session changed", "AbortError");
      return request(path, options, auth, false);
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      if (start !== epoch)
        throw new DOMException("Session changed", "AbortError");
      if (response.status === 401 && auth) {
        clearSession();
        expired();
      }
      const failure = new ApiError(
        data.code || `HTTP_${response.status}`,
        data.trace_id,
        response.status,
      );
      if (data.code === "VALIDATION_ERROR" && Array.isArray(data.fields))
        failure.message += ` · 字段 ${data.fields.join("、")}`;
      throw failure;
    }
    if (!response.body) return response;
    const reader = response.body.getReader();
    retained = true;
    const body = new ReadableStream<Uint8Array>({
      async pull(stream) {
        try {
          const result = await reader.read();
          if (start !== epoch)
            throw new DOMException("Session changed", "AbortError");
          if (result.done) {
            pending.delete(controller);
            stream.close();
          } else stream.enqueue(result.value);
        } catch (error) {
          pending.delete(controller);
          stream.error(error);
        }
      },
      cancel(reason) {
        pending.delete(controller);
        controller.abort();
        return reader.cancel(reason);
      },
    });
    return new Response(body, {
      status: response.status,
      statusText: response.statusText,
      headers: response.headers,
    });
  } finally {
    if (!retained) pending.delete(controller);
  }
}
export async function api(
  path: string,
  options: RequestInit = {},
  auth = true,
): Promise<any> {
  const response = await request(path, options, auth);
  return response.status === 204 ? null : response.json();
}
export function json(
  method: string,
  body?: unknown,
  headers: Record<string, string> = {},
): RequestInit {
  return {
    method,
    headers,
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  };
}
export function idempotent(body: unknown = {}): RequestInit {
  return json("POST", body, { "Idempotency-Key": crypto.randomUUID() });
}
export async function allPages(path: string): Promise<Row[]> {
  let result: Row[] = [],
    after = "";
  for (let page = 0; page < 25; page++) {
    const rows = await api(
      `${path}${path.includes("?") ? "&" : "?"}limit=200${after ? `&after=${after}` : ""}`,
    );
    result = result.concat(rows);
    if (rows.length < 200) return result;
    after = rows.at(-1).id;
  }
  throw new ApiError("列表超过管理台加载上限，请缩小管理范围");
}
