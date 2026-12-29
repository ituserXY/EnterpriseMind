import { ElMessage } from "element-plus";
export type Row = Record<string, any>;
let csrf = "";
export async function api(
  path: string,
  body?: any,
  method = body === undefined ? "GET" : "POST",
  silent = false,
) {
  const form = body instanceof FormData;
  const r = await fetch("/api/v1" + path, {
    method,
    headers: {
      "X-EM-Client": "web",
      "X-CSRF-Token": csrf,
      ...(form ? {} : { "Content-Type": "application/json" }),
    },
    body: form ? body : JSON.stringify(body),
  });
  const data = await r.json().catch(() => null);
  if (!r.ok) {
    if (!silent) ElMessage.error(data?.message || "操作失败，请稍后重试");
    if (r.status === 401 && !silent && path != "/sessions") location.reload();
    throw new Error(data?.message || String(r.status));
  }
  if (data?.csrf) csrf = data.csrf;
  return data;
}
