// Small wrappers around localStorage. Everything here stays in this browser.
import type { ConsentValue } from "../api/types";
import type { Lang } from "../i18n/dict";

export const KEY_LANG = "mortise.lang";
/** 「保留原檔副本」（舊名「允許拿去訓練」；鍵名沿用，之前存過的選擇照樣有效）。 */
export const KEY_TRAINING = "mortise.allowTraining";
export const KEY_CONSENT_LEARN = "mortise.consent.learn";
export const KEY_CONSENT_CLOUD = "mortise.consent.cloud";
export const KEY_RECENT = "mortise.recentJobs";
const MAX_RECENT = 20;

export interface RecentJob {
  jobId: string;
  filename: string;
  format: string;
  createdAt: number; // ms since epoch
  score?: number | null;
  status?: string;
}

function read(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* storage full or disabled: settings just are not remembered */
  }
}

export function loadLang(): Lang {
  const v = read(KEY_LANG);
  if (v === "en" || v === "zh-Hant") return v;
  const nav = typeof navigator !== "undefined" ? navigator.language || "" : "";
  return /^zh-(TW|HK|MO|Hant)/i.test(nav) ? "zh-Hant" : "en";
}

export function saveLang(lang: Lang): void {
  write(KEY_LANG, lang);
}

export function loadAllowTraining(): boolean {
  return read(KEY_TRAINING) === "true";
}

export function saveAllowTraining(v: boolean): void {
  write(KEY_TRAINING, v ? "true" : "false");
}

const CONSENT_KEYS: Record<keyof ConsentValue, string> = { learn: KEY_CONSENT_LEARN, keep_copy: KEY_TRAINING, cloud: KEY_CONSENT_CLOUD };

/** 使用者自己改過（存過）的同意開關；沒改過的不放進來，好讓它跟著伺服器給的預設。 */
export function loadConsent(): Partial<ConsentValue> {
  const out: Partial<ConsentValue> = {};
  for (const k of Object.keys(CONSENT_KEYS) as (keyof ConsentValue)[]) {
    const v = read(CONSENT_KEYS[k]);
    if (v === "true" || v === "false") out[k] = v === "true";
  }
  return out;
}

/** 只存這次改的那幾個開關（存法跟舊的「允許拿去訓練」一樣）。 */
export function saveConsent(patch: Partial<ConsentValue>): void {
  for (const k of Object.keys(CONSENT_KEYS) as (keyof ConsentValue)[]) {
    const v = patch[k];
    if (typeof v === "boolean") write(CONSENT_KEYS[k], v ? "true" : "false");
  }
}

const OWNER_FALLBACK: ConsentValue = { learn: true, keep_copy: false, cloud: false };
const ALL_OFF: ConsentValue = { learn: false, keep_copy: false, cloud: false };

/**
 * 上傳時三個開關的值：擁有者以伺服器給的預設為底（拿不到就用規格的預設：只開「拿去學」），
 * 不是擁有者（區網、或問不到伺服器）一律全關；再蓋上這個瀏覽器自己改過的。
 * 「讓 Claude 看裁切小圖」只有擁有者可以開。
 */
export function resolveConsent(owner: boolean, defaults: ConsentValue | undefined, stored: Partial<ConsentValue>): ConsentValue {
  const out: ConsentValue = { ...(owner ? (defaults ?? OWNER_FALLBACK) : ALL_OFF) };
  for (const k of Object.keys(out) as (keyof ConsentValue)[]) {
    const v = stored[k];
    if (typeof v === "boolean") out[k] = v;
  }
  if (!owner) out.cloud = false;
  return out;
}

export function loadRecent(): RecentJob[] {
  const raw = read(KEY_RECENT);
  if (!raw) return [];
  try {
    const list = JSON.parse(raw) as unknown;
    if (!Array.isArray(list)) return [];
    return list.filter((j): j is RecentJob => !!j && typeof j === "object" && typeof (j as RecentJob).jobId === "string").slice(0, MAX_RECENT);
  } catch {
    return [];
  }
}

export function saveRecent(list: RecentJob[]): void {
  write(KEY_RECENT, JSON.stringify(list.slice(0, MAX_RECENT)));
}

/** Insert or update a job (newest first). */
export function upsertRecent(list: RecentJob[], job: RecentJob): RecentJob[] {
  const rest = list.filter((j) => j.jobId !== job.jobId);
  const prev = list.find((j) => j.jobId === job.jobId);
  return [{ ...prev, ...job }, ...rest].slice(0, MAX_RECENT);
}

export function removeRecent(list: RecentJob[], jobId: string): RecentJob[] {
  return list.filter((j) => j.jobId !== jobId);
}
