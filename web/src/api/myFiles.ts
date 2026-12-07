// 「我的檔案」與每份工作的同意開關（規格 3.5 的 files_api；地基先寫好呼叫方式，伺服器端由收集站做）。
import { ApiError, apiUrl, errorMessage } from "./client";
import type { ConsentValue, JobConsent } from "./types";

/** GET /api/jobs 的一列（收集站之後可以加欄位）。 */
export interface MyFileRow {
  job_id: string;
  filename: string | null;
  created_at: number | null;
  status: string;
  consent?: JobConsent;
  origin?: "owner" | "lan";
}

async function send(path: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(apiUrl(path), { credentials: "same-origin", ...init });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError(0, e instanceof Error ? e.message : String(e));
  }
  return res;
}

async function fail(res: Response): Promise<never> {
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    /* not JSON */
  }
  throw new ApiError(res.status, errorMessage(body, `HTTP ${res.status}`));
}

/** 這台伺服器上所有還在的工作（只有擁有者拿得到）。伺服器還沒有這個端點時回空清單。 */
export async function listMyFiles(signal?: AbortSignal): Promise<MyFileRow[]> {
  const res = await send("/api/jobs", { signal });
  if (res.status === 404 || res.status === 405) return [];
  if (!res.ok) return fail(res);
  const body = (await res.json()) as unknown;
  const list = Array.isArray(body) ? body : body && typeof body === "object" && Array.isArray((body as { jobs?: unknown }).jobs) ? (body as { jobs: unknown[] }).jobs : [];
  return list.filter((r): r is MyFileRow => !!r && typeof r === "object" && typeof (r as MyFileRow).job_id === "string");
}

/** 補開或撤回一份工作的同意開關（區網上傳的工作，補開一律被伺服器拒絕）。 */
export async function setJobConsent(jobId: string, patch: Partial<ConsentValue>): Promise<void> {
  const res = await send(`/api/jobs/${encodeURIComponent(jobId)}/consent`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) await fail(res);
}

/**
 * 這份工作改回「不用任何學出來的模型」，伺服器從第 5 步重新處理。
 * （不取名 useRules：use 開頭的函式會被當成 React Hook。）
 */
export async function revertToRules(jobId: string): Promise<void> {
  const res = await send(`/api/jobs/${encodeURIComponent(jobId)}/use-rules`, { method: "POST" });
  if (!res.ok) await fail(res);
}
