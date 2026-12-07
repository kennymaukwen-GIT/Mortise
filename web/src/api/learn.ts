// 學習系統的 API（規格 3.4；地基先做 GET /api/learn/status，其他由上線站補）。
import { apiUrl } from "./client";

/** 擁有者上傳時三個同意開關的預設值（伺服器依 learn.toml 給）。 */
export interface ConsentDefaults {
  learn: boolean;
  keep_copy: boolean;
  cloud: boolean;
}

/** GET /api/learn/status 的回應。不是擁有者時只有 { owner: false }。 */
export interface LearnStatus {
  owner: boolean;
  enabled?: boolean;
  consent_defaults?: ConsentDefaults;
  slots?: unknown[];
  warnings?: string[];
  /** 上線站之後加的欄位。 */
  [extra: string]: unknown;
}

const NOT_OWNER: LearnStatus = { owner: false };

function bool(v: unknown): v is boolean {
  return typeof v === "boolean";
}

function defaultsOf(v: unknown): ConsentDefaults | undefined {
  if (!v || typeof v !== "object") return undefined;
  const d = v as Record<string, unknown>;
  return bool(d.learn) && bool(d.keep_copy) && bool(d.cloud) ? { learn: d.learn, keep_copy: d.keep_copy, cloud: d.cloud } : undefined;
}

/**
 * 問伺服器「我是不是這台電腦的擁有者」與學習系統的現況。
 * 連不上、回應不是 200、或內容看不懂，一律當作「不是擁有者」（三個同意開關全關、看不到擁有者的入口）。
 */
export async function fetchLearnStatus(signal?: AbortSignal): Promise<LearnStatus> {
  let res: Response;
  try {
    res = await fetch(apiUrl("/api/learn/status"), { credentials: "same-origin", signal });
  } catch {
    return NOT_OWNER;
  }
  if (res.status !== 200) return NOT_OWNER;
  let body: unknown;
  try {
    body = await res.json();
  } catch {
    return NOT_OWNER;
  }
  if (!body || typeof body !== "object" || (body as { owner?: unknown }).owner !== true) return NOT_OWNER;
  const raw = body as Record<string, unknown>;
  return {
    ...raw,
    owner: true,
    enabled: bool(raw.enabled) ? raw.enabled : undefined,
    consent_defaults: defaultsOf(raw.consent_defaults),
    slots: Array.isArray(raw.slots) ? raw.slots : undefined,
    warnings: Array.isArray(raw.warnings) ? raw.warnings.filter((w): w is string => typeof w === "string") : undefined,
  };
}
