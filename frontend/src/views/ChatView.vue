<script setup lang="ts">
import { nextTick, onMounted, onUnmounted, ref } from "vue";
import { api, ApiError, json, request, type Row } from "../api/client";
import { useSession } from "../stores/session";
const session = useSession(),
  question = ref(""),
  selected = ref<string[]>([]),
  external = ref(false),
  classification = ref(3);
const conversations = ref<Row[]>([]),
  messages = ref<Row[]>([]),
  active = ref<string | null>(null),
  source = ref<Row | null>(null),
  result = ref<Row | null>(null);
const busy = ref(false),
  error = ref(""),
  stage = ref(""),
  transcript = ref<HTMLElement>();
let abort: AbortController | null = null,
  reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
const stages: Record<string, string> = {
  authorizing: "验证权限",
  retrieving: "受权检索",
  reranking: "排序来源",
  generating: "生成回答",
  validating: "最终权限复核",
  complete: "已完成",
};
const warnings: Record<string, string> = {
  EXTERNAL_PROCESSING_NOT_ALLOWED: "当前策略禁止外部模型处理，已返回本地摘录。",
  SEMANTIC_SEARCH_UNAVAILABLE: "语义检索暂不可用，已使用关键词候选。",
  HYBRID_SEARCH_UNAVAILABLE: "稠密向量与 BM25 混合检索暂不可用。",
  DENSE_SEARCH_UNAVAILABLE: "稠密向量服务暂不可用，已使用 BM25 稀疏向量检索。",
  KEYWORD_FALLBACK_NOT_BM25: "当前降级为数据库关键词匹配，未使用 BM25。",
  REGION_REQUIRES_SEPARATE_SEARCH:
    "不同数据区域需分别检索，当前仅返回允许在本区域处理的候选。",
  RERANK_UNAVAILABLE: "Rerank 不可用，已保留融合排序。",
  GENERATION_UNAVAILABLE: "生成模型不可用，已返回本地摘录。",
};
async function loadList() {
  conversations.value = await api("/conversations?limit=100");
}
async function open(id: string) {
  if (busy.value) return;
  error.value = "";
  source.value = null;
  result.value = null;
  try {
    const history = await api("/conversations/" + id);
    active.value = id;
    messages.value = history.messages;
  } catch (e) {
    messages.value = [];
    error.value = (e as Error).message;
  }
}
function fresh() {
  if (!busy.value) {
    active.value = null;
    messages.value = [];
    source.value = null;
    result.value = null;
    error.value = "";
  }
}
async function remove() {
  if (!active.value || !confirm("隐藏此会话？审计证据仍保留。")) return;
  try {
    await api("/conversations/" + active.value, json("DELETE"));
    fresh();
    await loadList();
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function citation(id: string) {
  source.value = null;
  try {
    source.value = await api("/citations/" + id);
  } catch (e) {
    error.value = (e as Error).message;
  }
}
async function scroll() {
  await nextTick();
  transcript.value?.scrollTo({
    top: transcript.value.scrollHeight,
    behavior: "smooth",
  });
}
async function send() {
  if (!question.value.trim() || busy.value) return;
  busy.value = true;
  error.value = "";
  result.value = null;
  source.value = null;
  stage.value = "正在连接";
  abort = new AbortController();
  const query = question.value;
  let completed = false;
  try {
    const response = await request("/chat/stream", {
      ...json("POST", {
        query,
        kb_ids: selected.value,
        query_classification: classification.value,
        use_external: external.value,
        conversation_id: active.value,
      }),
      signal: abort.signal,
    });
    if (!response.body) throw Error("服务未返回问答流");
    reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let end;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const frame = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const event = frame
          .split("\n")
          .find((l) => l.startsWith("event:"))
          ?.slice(6)
          .trim();
        const raw = frame
          .split("\n")
          .filter((l) => l.startsWith("data:"))
          .map((l) => l.slice(5).trim())
          .join("\n");
        if (!raw) continue;
        const data = JSON.parse(raw);
        if (event === "progress")
          stage.value = stages[data.stage] || data.stage;
        if (event === "error") throw new ApiError(data.code);
        if (event === "answer") {
          completed = true;
          result.value = data;
          active.value = data.conversation_id;
          const history = await api("/conversations/" + data.conversation_id);
          messages.value = history.messages;
          question.value = "";
          await loadList();
          await scroll();
        }
      }
    }
    if (!completed) throw Error("连接中断，未收到经过最终复核的答案。");
  } catch (e) {
    error.value =
      (e as Error).name === "AbortError"
        ? "本次问答已取消。"
        : (e as Error).message;
  } finally {
    busy.value = false;
    reader = null;
    abort = null;
    stage.value = "";
  }
}
function cancel() {
  abort?.abort();
  reader?.cancel().catch(() => {});
}
onMounted(async () => {
  try {
    await loadList();
  } catch (e) {
    error.value = (e as Error).message;
  }
});
onUnmounted(cancel);
</script>
<template>
  <div class="heading">
    <div class="eyebrow">ANSWERS WITH EVIDENCE</div>
    <h1>每个回答，都有出处</h1>
    <p>每次问题独立检索，引用按当前权限重新验证。请在问题中提供足够上下文。</p>
  </div>
  <p v-if="error" role="alert" class="alert error">{{ error }}</p>
  <div class="chat-layout">
    <section class="card conversation-list">
      <div class="toolbar">
        <h2>我的会话</h2>
        <button @click="fresh" :disabled="busy">新建</button>
      </div>
      <button
        v-for="c in conversations"
        :key="c.id"
        :class="{ active: active === c.id }"
        @click="open(c.id)"
        :disabled="busy"
      >
        知识库问答<small class="block">{{
          new Date(c.created_at).toLocaleString()
        }}</small>
      </button>
      <p v-if="!conversations.length" class="hint">尚无问答记录</p>
    </section>
    <section class="card chat-main">
      <div class="toolbar">
        <h2>{{ active ? "会话记录" : "开始一次有依据的提问" }}</h2>
        <button v-if="active" @click="remove" :disabled="busy">隐藏会话</button>
      </div>
      <div class="chat-options">
        <label
          >检索知识库（多选，留空为全部可访问）<select
            v-model="selected"
            multiple
            :disabled="busy"
          >
            <option v-for="b in session.bases" :key="b.id" :value="b.id">
              {{ b.name }}
            </option>
          </select></label
        ><label
          >问题密级<select v-model.number="classification" :disabled="busy">
            <option v-for="n in 4" :value="n - 1" :key="n">{{ n - 1 }}</option>
          </select></label
        ><label class="check"
          ><input
            type="checkbox"
            v-model="external"
            :disabled="busy"
          />请求外部模型（需策略放行）</label
        >
      </div>
      <div ref="transcript" class="transcript" aria-live="polite">
        <div v-if="!messages.length" class="chat-empty">
          <span>◌</span>
          <h2>让知识连接你的问题</h2>
          <p>例如：知识库文档发布需要哪些条件？</p>
        </div>
        <article v-for="m in messages" :key="m.id" :class="['message', m.role]">
          <small>{{
            m.role === "user"
              ? "我"
              : m.status === "REDACTED"
                ? "来源不可用"
                : "知识库回答"
          }}</small>
          <p class="answer-text">{{ m.content }}</p>
          <div class="actions">
            <button
              v-for="c in m.citations"
              :key="c.id"
              @click="citation(c.id)"
            >
              [{{ c.label }}] 查看来源
            </button>
          </div>
        </article>
      </div>
      <div v-if="result" class="result-status" role="status">
        <span class="badge">{{
          {
            generated: "模型生成",
            extractive: "本地摘录",
            no_evidence: "未找到依据",
          }[result.mode as string] || result.mode
        }}</span><span class="hint">本轮 {{ result.run_id }}</span>
        <p v-for="w in result.warnings" :key="w" class="hint">
          {{ warnings[w] || w }}
        </p>
      </div>
      <p v-if="busy" role="status" class="progress-status">
        ● {{ stage }} · 答案将在权限复核通过后显示
      </p>
      <form @submit.prevent="send" class="composer">
        <label class="sr-only" for="question">提问内容</label
        ><textarea
          id="question"
          v-model="question"
          required
          maxlength="2000"
          rows="3"
          :disabled="busy"
          placeholder="输入与已发布知识相关的问题…"
        />
        <div class="toolbar">
          <span class="hint">默认本地摘录，所有文档内容作为纯文本展示。</span
          ><button v-if="busy" type="button" @click="cancel">取消问答</button
          ><button class="primary" :disabled="busy || !question.trim()">
            发送问题 ↗
          </button>
        </div>
      </form>
    </section>
  </div>
  <dialog
    v-modal="() => (source = null)"
    v-if="source"
    open
    class="modal-dialog wide"
    aria-modal="true"
    aria-label="引用来源"
  >
    <div class="toolbar">
      <h2>
        [{{ source.label }}] {{ source.title }} · v{{ source.version_no }}
      </h2>
      <button @click="source = null">关闭</button>
    </div>
    <p class="hint">
      {{ source.heading_path }} · 定位 {{ JSON.stringify(source.locator) }}
    </p>
    <pre class="source-preview">{{ source.text_body }}</pre>
  </dialog>
</template>
