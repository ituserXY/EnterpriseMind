<script setup lang="ts">
import { ref, onMounted, onUnmounted, computed } from "vue";
import { ElMessage } from "element-plus";
import { api, type Row } from "./api";
import {
  Plus,
  RefreshCw,
  BookOpen,
  FileText,
  UploadCloud,
  ShieldCheck,
} from "lucide-vue-next";
const props = defineProps<{ panel: string; libs: Row[] }>();
const emit = defineEmits(["refresh"]);
const manageable = computed(() => props.libs.filter((k) => k.manage));
const lib = ref(""),
  doc = ref<Row>(),
  docs = ref<Row[]>([]),
  vs = ref<Row[]>([]),
  pages = ref<Row[]>([]);
const list = ref<Row[]>([]),
  accounts = ref<Row[]>([]),
  kb = ref<Row[]>([]),
  metrics = ref<Row>({});
const code = ref(""),
  title = ref(""),
  label = ref(""),
  local = ref(true),
  file = ref<HTMLInputElement>();
const name = ref(""),
  login = ref(""),
  password = ref(""),
  department = ref(""),
  tab = ref("知识库权限"),
  filter = ref("");
const statuses: Row = {
  processing: "解析中",
  ready: "待发布",
  published: "已发布",
  withdrawn: "已停用",
  failed: "失败",
};
const fmt = (n: number) => new Date(n * 1000).toLocaleString();
let timer: number;
async function refresh() {
  if (props.panel === "文档管理") {
    lib.value ||= manageable.value[0]?.id;
    if (!lib.value) return;
    docs.value = await api("/knowledge-bases/" + lib.value + "/documents");
    await selectDoc(
      docs.value.find((x) => x.id === doc.value?.id) || docs.value[0],
    );
  } else if (props.panel === "反馈中心") list.value = await api("/feedback");
  else {
    accounts.value = await api("/users");
    kb.value = await api("/admin/libraries");
    metrics.value = await api("/admin/metrics");
    list.value = await api("/admin/audit");
  }
}
async function selectDoc(d?: Row) {
  window.clearTimeout(timer);
  doc.value = d;
  vs.value = [];
  pages.value = [];
  if (!d) return;
  const versions = await api("/documents/" + d.id + "/versions");
  if (doc.value?.id !== d.id) return;
  vs.value = versions;
  if (versions.some((v: Row) => v.status === "processing"))
    timer = window.setTimeout(refresh, 1800);
}
async function createDoc() {
  const a = await api("/knowledge-bases/" + lib.value + "/documents", {
    code: code.value,
    title: title.value,
  });
  code.value = "";
  title.value = "";
  doc.value = a;
  await refresh();
}
async function upload() {
  const input = file.value!;
  if (!input.files?.length) return;
  const fd = new FormData();
  fd.append("label", label.value);
  fd.append("file", input.files[0]);
  fd.append("local_only", String(local.value));
  await api("/documents/" + doc.value?.id + "/versions", fd);
  input.value = "";
  label.value = "";
  local.value = true;
  await refresh();
}
async function release(v: Row) {
  const op = v.status === "published" ? "withdraw" : "publish";
  const reason = prompt(
    (op === "publish"
      ? "发布 " +
        v.label +
        "，替换当前版本 " +
        (vs.value.find((a) => a.id === doc.value?.active)?.label || "无")
      : "停用 " + v.label) + "。请输入原因",
  );
  if (!reason) return;
  await api("/versions/" + v.id + "/" + op, {
    reason,
    expected_active_id: doc.value?.active,
  });
  await refresh();
  emit("refresh");
}
async function addUser() {
  await api("/users", {
    login: login.value,
    password: password.value,
    department: department.value,
  });
  login.value = "";
  department.value = "";
  password.value = "";
  await refresh();
}
async function createLib() {
  await api("/knowledge-bases", { name: name.value });
  name.value = "";
  await refresh();
}
function setRole(k: Row, id: string, e: Event) {
  const value = (e.target as HTMLSelectElement).value;
  if (value === "none") delete k.members[id];
  else k.members[id] = value === "manage";
}
async function save(k: Row) {
  await api(
    "/knowledge-bases/" + k.id + "/grants",
    { revision: k.revision, members: k.members },
    "PUT",
  );
  ElMessage.success("权限已保存");
  emit("refresh");
  await refresh();
}
async function cloud(k: Row) {
  const reason = prompt(
    (k.cloud ? "关闭云端生成" : "允许脱敏内容发送至千问 AI 平台") +
      "，请输入审批依据（至少 3 字）",
  );
  if (!reason) return;
  await api(
    "/knowledge-bases/" + k.id + "/cloud-policy",
    { revision: k.revision, cloud_allowed: !k.cloud, reason },
    "PATCH",
  );
  emit("refresh");
  await refresh();
}
async function resolve(f: Row) {
  const resolution = prompt("请输入处理结果");
  if (!resolution) return;
  await api("/feedback/" + f.id, { resolution }, "PATCH");
  await refresh();
}
async function enable(u: Row) {
  if (!confirm("变更 " + u.login + " 的登录权限？")) return;
  await api("/users/" + u.id, { enabled: !u.enabled }, "PATCH");
  await refresh();
}
onMounted(refresh);
onUnmounted(() => window.clearTimeout(timer));
</script>
<template>
  <div class="manage">
    <div v-if="panel === '文档管理'">
      <div class="bar">
        <h2>知识库文档</h2>
        <select v-model="lib" @change="refresh">
          <option v-for="k in manageable" :value="k.id">{{ k.name }}</option>
        </select>
      </div>
      <form class="bar" @submit.prevent="createDoc">
        <input required placeholder="制度编号" v-model="code" /><input
          required
          placeholder="文档名称"
          v-model="title"
        /><button class="primary"><Plus />新建文档</button>
      </form>
      <div class="columns">
        <div class="doclist">
          <button
            v-for="d in docs"
            :class="{ active: d.id === doc?.id }"
            @click="selectDoc(d)"
          >
            <FileText />{{ d.title }}
          </button>
        </div>
        <div v-if="doc" class="box">
          <small>{{ doc.code }}</small>
          <h3>{{ doc.title }}</h3>
          <form @submit.prevent="upload">
            <div class="bar">
              <input ref="file" type="file" required accept=".pdf,.md" /><input
                v-model="label"
                placeholder="版本号，如 V1"
                required
              />
            </div>
            <div class="bar">
              <label><input type="checkbox" v-model="local" /> 仅限内网</label
              ><button class="primary"><UploadCloud />上传新版本</button>
            </div>
          </form>
          <p>
            支持文本 PDF 和 Markdown，单个文件不超过 10
            MiB。请在发布前校对原文。
          </p>
          <section class="line" v-for="v in vs" :key="v.id">
            <b>{{ v.label }}</b>
            <span class="badge">{{ statuses[v.status] }}</span>
            {{ v.count }} 个片段 ·
            {{ v.local_only ? "限制外发" : "遵循库策略" }}
            <div class="bar">
              <button
                v-if="v.count"
                @click="
                  api('/versions/' + v.id + '/preview').then(
                    (result) => (pages = result),
                  )
                "
              >
                预览
              </button>
              <button
                v-if="v.status === 'failed'"
                @click="api('/jobs/' + v.job + '/retry', {}).then(refresh)"
              >
                重试
              </button>
              <button v-if="v.count" @click="release(v)">
                {{ v.status === "published" ? "停用" : "发布" }}</button>{{
                v.error
              }}
            </div>
          </section>
          <div v-if="pages.length">
            <button @click="pages = []">关闭预览</button>
            <div v-for="p in pages" class="line">
              <b>第 {{ p.page }} 页 · {{ p.heading }}</b>
              <p class="answer">{{ p.body }}</p>
            </div>
          </div>
        </div>
        <p v-else>请先新建文档，再上传第一个版本。</p>
      </div>
    </div>
    <div v-else-if="panel === '反馈中心'">
      <div class="bar">
        <h2>问题与反馈</h2>
        <select v-model="filter">
          <option value="">全部</option>
          <option value="open">待处理</option>
          <option value="resolved">已处理</option>
        </select>
      </div>
      <p v-if="!list.length">
        暂无反馈。在问答助手中点击回答下方的反馈即可提交。
      </p>
      <div
        class="box"
        v-for="f in list.filter((x) => !filter || x.status === filter)"
        :key="f.id"
      >
        <span class="badge">{{
          f.status === "open" ? "待处理" : "已处理"
        }}</span>
        {{ fmt(f.created) }}
        <h3>{{ f.question }}</h3>
        <details>
          <summary>查看回答</summary>
          <p>{{ f.answer }}</p>
        </details>
        <p>反馈内容 · {{ f.note }}</p>
        <b v-if="f.resolution">处理结果 · {{ f.resolution }}</b
        ><button
          v-if="f.manage && f.status === 'open'"
          class="primary"
          @click="resolve(f)"
        >
          处理反馈
        </button>
      </div>
    </div>
    <div v-else>
      <div class="bar tabs">
        <button
          v-for="t in ['知识库权限', '成员账号', '运行与审计']"
          :class="{ active: tab === t }"
          @click="tab = t"
        >
          {{ t }}
        </button>
      </div>
      <template v-if="tab === '知识库权限'">
        <form class="bar" @submit.prevent="createLib">
          <input v-model="name" required placeholder="知识库名称" /><button
            class="primary"
          >
            <Plus />创建知识库
          </button>
        </form>
        <p>新建的知识库默认无成员。为成员分配权限并保存后即可使用。</p>
        <div class="box" v-for="k in kb" :key="k.id">
          <div class="bar">
            <BookOpen /><strong>{{ k.name }}</strong
            ><button @click="cloud(k)">
              {{ k.cloud ? "关闭云端生成" : "申请启用云端" }}
            </button>
          </div>
          <div class="bar" v-for="a in accounts">
            <span>{{ a.login }} · {{ a.department }}</span>
            <select
              :value="
                a.id in k.members
                  ? k.members[a.id]
                    ? 'manage'
                    : 'read'
                  : 'none'
              "
              @change="setRole(k, a.id, $event)"
            >
              <option value="none">无权限</option>
              <option value="read">可阅读</option>
              <option value="manage">可管理</option>
            </select>
          </div>
          <button class="primary" @click="save(k)">保存权限</button>
        </div>
      </template>
      <template v-if="tab === '成员账号'">
        <form class="bar" @submit.prevent="addUser">
          <input v-model="login" required placeholder="账号" /><input
            v-model="department"
            placeholder="部门"
          /><input
            type="password"
            v-model="password"
            required
            minlength="12"
            autocomplete="new-password"
            placeholder="初始密码（至少12位）"
          /><button class="primary">添加成员</button>
        </form>
        <div class="bar box" v-for="a in accounts">
          {{ a.login }} · {{ a.department }} · {{ a.enabled ? "正常" : "已停用"
          }}<button v-if="!a.admin" @click="enable(a)">
            {{ a.enabled ? "停用" : "启用" }}
          </button>
        </div>
      </template>
      <template v-else-if="tab === '运行与审计'">
        <div class="box">
          <h3>今日云端用量 · UTC</h3>
          <p>
            {{ metrics.calls }} / {{ metrics.limit }} 次调用　{{
              metrics.tokens
            }}
            tokens　{{ metrics.errors }} 次异常
          </p>
          累计平均耗时 {{ Math.round(metrics.avg_ms) }} ms
        </div>
        <h3>最近操作</h3>
        <div class="line" v-for="a in list">
          <b>{{ a.action }}</b> · {{ fmt(a.created) }}
          <small>操作者 {{ a.actor }}　对象 {{ a.target }}</small>
          <p v-if="a.detail">{{ a.detail }}</p>
        </div>
      </template>
    </div>
  </div>
</template>
