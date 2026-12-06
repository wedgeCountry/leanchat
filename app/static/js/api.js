import { state } from "./state.js";

export async function parseErrorResponse(res, fallback = "") {
  const text = await res.text().catch(() => "");
  let msg = text || res.statusText;
  try {
    const data = JSON.parse(text);
    if (data && data.detail) msg = data.detail;
  } catch {}
  return msg || fallback;
}

async function request(path, { method = "GET", body, signal } = {}) {
  const headers = {};
  const isForm = typeof FormData !== "undefined" && body instanceof FormData;
  if (body !== undefined && !isForm) headers["Content-Type"] = "application/json";
  const res = await fetch("/api" + path, {
    method,
    headers,
    body: body !== undefined ? (isForm ? body : JSON.stringify(body)) : undefined,
    signal,
  });
  if (!res.ok) {
    const err = new Error(await parseErrorResponse(res));
    err.status = res.status;
    throw err;
  }
  if (res.status === 204) return null;
  return res.json();
}

export const api = {
  get: (path) => request(path),
  post: (path, body, opts) => request(path, { method: "POST", body, ...opts }),
  postForm: (path, form) => request(path, { method: "POST", body: form }),
  patch: (path, body) => request(path, { method: "PATCH", body }),
  put: (path, body) => request(path, { method: "PUT", body }),
  del: (path) => request(path, { method: "DELETE" }),
};

// SSE stream of the service layer (live chunks from the in-memory state of the MessageService).
export function openStream(path) {
  return new EventSource("/api" + path);
}
