<script setup lang="ts">
import { ref, computed, onMounted, nextTick, onUnmounted } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  MessagesSquare,
  BookOpen,
  SlidersHorizontal,
  MessageCircleMore,
  LogOut,
  Plus,
  ArrowUp,
  Layers3,
  ChevronRight,
  FileText,
  Trash2,
  Search,
  Square,
  Menu,
  X,
  ArrowUpRight,
  ShieldCheck,
  History,
  Landmark,
  Monitor,
  Receipt,
  Network,
  Clock3,
  RefreshCw,
} from "lucide-vue-next";
import { api, type Row } from "./api";
import Manage from "./Manage.vue";
const user = ref<Row>(),
  loading = ref(true),
  login = ref(""),
  password = ref(""),
  busy = ref(false);
const libs = ref<Row[]>([]),
  scope = ref(""),
  chats = ref<Row[]>([]),
  messages = ref<Row[]>([]);
const panel = ref("问答助手"),
  collapsed = ref(false),
  question = ref(""),
  chat = ref(""),
  current = ref(""),
  source = ref<Row>(),
  feed = ref<HTMLElement>();
const options = computed(
  () =>
    [
      ["问答助手", MessagesSquare],
      ...(libs.value.some((x) => x.manage) ? [["文档管理", BookOpen]] : []),
      ["反馈中心", MessageCircleMore],
      ...(user.value?.admin ? [["系统管理", SlidersHorizontal]] : []),
    ] as [string, any][],
);
const starters = [
  {
    icon: Landmark,
    label: "差旅制度",
    q: "普通员工去上海出差，住宿上限是多少？",
  },
  { icon: Receipt, label: "财务报销", q: "差旅报销需要准备哪些材料？" },
  { icon: Network, label: "办公网络", q: "如何申请 VPN 权限？" },
  { icon: Monitor, label: "设备支持", q: "打印机卡纸怎么处理？" },
];
const selected = computed(() =>
  libs.value.filter((k) => !scope.value || scope.value === k.id),
);
const localOnly = ref(false);
const eligible = computed(
  () =>
    user.value?.configured &&
    selected.value.length > 0 &&
    selected.value.every((k) => k.cloud && !k.restricted),
);
const cloud = computed(() => eligible.value && !localOnly.value);
const name = computed(
  () => chats.value.find((c) => c.id === chat.value)?.title,
);
let stream: EventSource | undefined;
function close() {
  stream?.close();
  stream = undefined;
  current.value = "";
  busy.value = false;
}
function reset() {
  close();
  chat.value = "";
  messages.value = [];
  question.value = "";
  source.value = undefined;
  panel.value = "问答助手";
  collapsed.value = false;
}
async function reload() {
  libs.value = await api("/knowledge-bases");
  chats.value = await api("/conversations");
  if (scope.value && !libs.value.some((x) => x.id === scope.value))
    scope.value = "";
}
async function init() {
  try {
    user.value = await api("/me", undefined, "GET", true);
    await reload();
  } catch {
    user.value = undefined;
  } finally {
    loading.value = false;
  }
}
async function signIn() {
  busy.value = true;
  try {
    await api("/sessions", { login: login.value, password: password.value });
    password.value = "";
    await init();
  } finally {
    busy.value = false;
  }
}
async function rotate() {
  const opts = {
    inputType: "password",
    cancelButtonText: "取消",
    confirmButtonText: "继续",
  };
  const old = await ElMessageBox.prompt(
    "请输入当前密码",
    "修改密码",
    opts,
  ).catch(() => null);
  if (!old) return;
  const next = await ElMessageBox.prompt(
    "新密码至少 12 位，修改后所有设备都需要重新登录",
    "修改密码",
    { ...opts, confirmButtonText: "更新密码" },
  ).catch(() => null);
  if (!next) return;
  await api("/me/password", { current: old.value, replacement: next.value });
  location.reload();
}
async function signOut() {
  await api("/sessions", undefined, "DELETE");
  location.reload();
}
function navigate(p: string) {
  reset();
  panel.value = p;
  reload();
}
async function bottom() {
  await nextTick();
  if (feed.value) feed.value.scrollTop = feed.value.scrollHeight;
}
async function openChat(c: Row) {
  reset();
  scope.value = c.scope.length === 1 ? c.scope[0] : "";
  chat.value = c.id;
  const list = await api("/conversations/" + c.id + "/messages");
  if (chat.value !== c.id) return;
  messages.value = list;
  const last = list.at(-1);
  if (last && ["queued", "running"].includes(last.state)) watchRun(last.id);
  bottom();
}
async function remove(c: Row) {
  if (!confirm("删除此会话和相关反馈？")) return;
  await api("/conversations/" + c.id, undefined, "DELETE");
  if (chat.value === c.id) reset();
  await reload();
}
function watchRun(id: string) {
  busy.value = true;
  current.value = id;
  const es = (stream = new EventSource("/api/v1/runs/" + id + "/events"));
  for (const event of ["done", "failed", "cancelled", "denied"]) {
    es.addEventListener(event, (e: MessageEvent) => {
      if (id !== current.value) return;
      close();
      if (event === "denied") {
        reset();
        reload();
        ElMessage.warning("访问权限已变更");
        return;
      }
      messages.value.splice(-1, 1, JSON.parse(e.data));
      bottom();
    });
  }
  es.onerror = async () => {
    if (id !== current.value) return;
    es.close();
    try {
      const r = await api("/runs/" + id);
      if (id !== current.value) return;
      if (["running", "queued"].includes(r.state)) {
        setTimeout(() => {
          if (current.value === id) watchRun(id);
        }, 1200);
        return;
      }
      messages.value.splice(-1, 1, r);
    } catch {
      if (current.value === id) {
        close();
        ElMessage.warning("连接中断，重新打开历史会话可查看结果");
      }
    } finally {
      if (
        current.value === id &&
        stream === es &&
        es.readyState === 2 &&
        !["queued", "running"].includes(messages.value.at(-1)?.state)
      )
        close();
    }
  };
}
async function send(q: string) {
  q = q.trim();
  if (!q || busy.value || !selected.value.length) return;
  busy.value = true;
  try {
    if (!chat.value) {
      const r = await api("/conversations", {
        title: q.slice(0, 65),
        kb_ids: selected.value.map((l) => l.id),
      });
      chat.value = r.id;
      await reload();
    }
    const key = chat.value;
    const r = await api("/conversations/" + key + "/runs", {
      question: q,
      client_request_id: crypto.randomUUID(),
      allow_cloud: Boolean(cloud.value),
    });
    if (key !== chat.value) return;
    question.value = "";
    messages.value.push({ id: r.run_id, state: "queued", question: q });
    watchRun(r.run_id);
    bottom();
  } catch {
    close();
  }
}
async function suggest(m: Row) {
  const a = await ElMessageBox.prompt(
    "只提交本轮问题、回答和以下备注给知识管理员。",
    "反馈回答",
    {
      inputPlaceholder: "例如：出差政策缺少新标准",
      inputPattern: /\S/,
      inputErrorMessage: "请输入反馈内容",
      confirmButtonText: "下一步",
      cancelButtonText: "取消",
    },
  ).catch(() => null);
  if (!a) return;
  const draft = await api("/feedback/drafts", { run_id: m.id, note: a.value });
  if (!confirm("确认提交反馈？\n" + a.value)) return;
  await api("/feedback/drafts/" + draft.id + "/confirm", {});
  ElMessage.success("已提交，可在反馈中心查看进展");
}
async function reveal(id: string) {
  source.value = await api("/citations/" + id);
}
onMounted(init);
onUnmounted(close);
</script>
<template>
  <div v-if="loading" class="splash">正在连接知识中心…</div>
  <div v-else-if="!user" class="signin">
    <section>
      <div class="brand">
        <i><Layers3 /></i> EnterpriseMind <span class="version">V2.0</span>
      </div>
      <div class="intro">
        <small>KNOWLEDGE WORKSPACE</small>
        <h1>企业知识中心</h1>
        <p>从业务制度到办公手册，找到答案，核对原文。</p>
      </div>
      <div class="art"><b></b><b></b><b></b><b></b></div>
      <small>企业内网 · 仅授权成员可访问</small>
    </section>
    <form @submit.prevent="signIn">
      <h2>登录工作台</h2>
      <p>使用企业账号继续</p>
      <label
        >账号<input
          placeholder="请输入账号"
          required
          v-model="login"
          autocomplete="username"
      /></label>
      <label
        >密码<input
          type="password"
          required
          placeholder="请输入密码"
          v-model="password"
          autocomplete="current-password"
      /></label>
      <button class="primary" :disabled="busy">登录 <ArrowUpRight /></button>
    </form>
  </div>
  <div v-else class="frame">
    <aside :class="{ open: collapsed }">
      <div class="brand">
        <i><Layers3 /></i>EnterpriseMind<button
          class="mobile"
          @click="collapsed = false"
        >
          <X />
        </button>
      </div>
      <button class="primary new" @click="reset"><Plus />新建会话</button>
      <nav>
        <button
          v-for="[label, Icon] in options"
          :key="label"
          :class="{ active: panel === label }"
          @click="navigate(label)"
        >
          <component :is="Icon" />{{ label }}
        </button>
      </nav>
      <small class="over"><History />近期会话</small>
      <div class="chats">
        <div v-for="c in chats" :key="c.id" :class="{ chosen: chat === c.id }">
          <button @click="openChat(c)">{{ c.title }}</button><button
            aria-label="删除会话"
            @click="remove(c)"
          >
            <Trash2 />
          </button>
        </div>
        <p v-if="!chats.length">暂无历史会话</p>
      </div>
      <footer>
        <i>{{ user.login[0].toUpperCase() }}</i>
        <div>
          <strong
            role="button"
            title="修改密码"
            tabindex="0"
            style="cursor: pointer"
            @click="rotate"
            @keydown.enter="rotate"
            >{{ user.login }}</strong><small>{{
            user.admin ? "系统管理员" : user.department || "成员"
          }}</small>
        </div>
        <button title="退出登录" @click="signOut"><LogOut /></button>
      </footer>
    </aside>
    <main>
      <header>
        <button class="mobile" @click="collapsed = true"><Menu /></button
        ><strong>{{ panel }}</strong
        ><span v-if="name" class="crumb"><ChevronRight />{{ name }}</span>
        <span class="tag" v-if="panel === '问答助手'"
          ><ShieldCheck />{{ cloud ? "已授权云端问答" : "本地原文检索" }}</span
        >
        <button title="刷新" @click="navigate(panel)"><RefreshCw /></button>
      </header>
      <Manage
        v-if="panel !== '问答助手'"
        :key="panel"
        :panel="panel"
        :libs="libs"
        @refresh="reload"
      />
      <div class="work" v-else>
        <div class="conversation">
          <div class="feed" ref="feed">
            <section class="welcome" v-if="!messages.length">
              <div class="glyph"><Layers3 /></div>
              <h1>想了解什么？</h1>
              <p v-if="libs.length">
                从 {{ selected.length }} 个知识库中查找答案，每条引用都可追溯。
              </p>
              <p v-else>当前账号还没有可访问的知识库，请联系管理员授权。</p>
              <div class="starters" v-if="libs.length">
                <button v-for="s in starters" :key="s.label" @click="send(s.q)">
                  <span
                    ><component :is="s.icon" />{{ s.label
                    }}<ArrowUpRight /></span
                  >{{ s.q }}
                </button>
              </div>
            </section>
            <article v-for="m in messages" :key="m.id">
              <div class="bubble">{{ m.question }}</div>
              <div class="by">
                <i><Layers3 /></i> EnterpriseMind
                <span class="version">V2.0</span>
                <small v-if="m.ms">{{ (m.ms / 1000).toFixed(1) }} s</small>
              </div>
              <div v-if="m.usage?.version" class="runstats">
                <strong>{{
                  m.usage.mode === "qwen"
                    ? "千问生成 · 已复核"
                    : m.usage.mode === "extract"
                      ? "本地原文"
                      : m.usage.mode === "clarify"
                        ? "千问澄清"
                        : "系统提示"
                }}</strong>
                <template v-if="m.usage.calls">
                  <span>{{ m.usage.model }}</span><span
                    >{{ m.usage.calls }} 次请求</span
                  ><span
                    >{{ m.usage.total_tokens }} tokens{{
                      m.usage.unknown ? "（统计不完整）" : ""
                    }}</span
                  >
                </template>
                <span v-if="m.usage.fallback" class="warning"
                  >降级原因 · {{ m.usage.fallback }}</span
                >
              </div>
              <div v-if="m.answer" class="answer">{{ m.answer }}</div>
              <p v-else-if="m.state === 'failed' || m.state === 'cancelled'">
                {{
                  m.state === "failed" ? "任务失败或资料发生变化" : "已停止生成"
                }}
                <button @click="send(m.question)">重新提问</button>
              </p>
              <p v-else class="pulse">正在检索授权资料…</p>
              <div class="refs">
                <button
                  v-for="s in m.sources"
                  :key="s.id"
                  @click="reveal(s.id)"
                >
                  <FileText />{{ s.ordinal }} · {{ s.title }} {{ s.label }}
                </button>
              </div>
              <div v-if="m.answer" class="trace">
                <details v-if="m.trace">
                  <summary>执行记录 · {{ m.trace.at(-1) }}</summary>
                  <p v-if="m.usage?.intent">意图 · {{ m.usage.intent }}</p>
                  <p v-if="m.usage?.calls">
                    输入 {{ m.usage.prompt_tokens }} · 输出
                    {{ m.usage.completion_tokens }} tokens
                  </p>
                  <ol>
                    <li v-for="t in m.trace">{{ t }}</li>
                  </ol>
                </details>
                <button @click="suggest(m)"><MessageCircleMore />反馈</button>
              </div>
            </article>
          </div>
          <div class="compose">
            <div class="inputbox">
              <textarea
                aria-label="输入问题"
                maxlength="600"
                v-model="question"
                placeholder="输入问题，按 Enter 发送，Shift + Enter 换行"
                @keydown.enter.exact="
                  (e) => {
                    if (!e.isComposing) {
                      e.preventDefault();
                      send(question);
                    }
                  }
                "
              ></textarea>
              <div>
                <BookOpen /><select
                  aria-label="知识库"
                  v-model="scope"
                  @change="reset"
                >
                  <option value="">全部授权知识库</option>
                  <option v-for="k in libs" :value="k.id">{{ k.name }}</option>
                </select>
                <label v-if="eligible" class="offline"
                  ><input v-model="localOnly" type="checkbox" />仅本地</label
                >
                <button
                  v-if="current"
                  class="send"
                  aria-label="停止"
                  @click="api('/runs/' + current + '/cancel', {})"
                >
                  <Square />
                </button>
                <button
                  v-else
                  class="send"
                  aria-label="发送"
                  :disabled="!question.trim() || busy || !libs.length"
                  @click="send(question)"
                >
                  <ArrowUp />
                </button>
              </div>
            </div>
            <small
              >{{
                cloud
                  ? "经脱敏的问题和允许外发的片段将发送至千问 AI 平台"
                  : selected.some((k) => k.restricted || !k.cloud)
                    ? "范围含限内网资料，可单选已授权的知识库使用千问"
                    : "当前仅检索内网资料"
              }}
              · 请以有效原文为准</small
            >
          </div>
        </div>
        <section v-if="source" class="source">
          <button @click="source = undefined"><X /></button
          ><small>引用原文</small>
          <h3>{{ source.title }}</h3>
          <p>{{ source.label }} · 第 {{ source.page }} 页</p>
          <h4>{{ source.heading }}</h4>
          <div class="answer">{{ source.body }}</div>
        </section>
      </div>
    </main>
  </div>
</template>
