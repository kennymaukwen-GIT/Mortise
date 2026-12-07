import { useCallback, useEffect, useMemo, useReducer, useRef, useState, type KeyboardEvent } from "react";
import * as api from "./api/client";
import { fetchLearnStatus, type LearnStatus } from "./api/learn";
import type { FormatInfo, LearnedModel, PageSizePreset } from "./api/types";
import "./App.css";
import { AccountMenu } from "./components/AccountMenu";
import { ConsentSwitches } from "./components/ConsentSwitches";
import { FileMenu } from "./components/FileMenu";
import { Logo } from "./components/Icons";
import { LearnPage } from "./components/LearnPage";
import { MyFiles } from "./components/MyFiles";
import { NoticeBanner } from "./components/NoticeBanner";
import { SettingsCard } from "./components/SettingsCard";
import { Stage } from "./components/Stage";
import type { Lang } from "./i18n/dict";
import { I18nProvider, useI18n } from "./i18n/I18n";
import { DEFAULT_ACCEPTED, DEFAULT_MAX_FILE_MB, FALLBACK_PAGE_SIZES, FORMAT_LABELS_EN, formatName } from "./lib/catalog";
import { CAMERA_ACCEPT, pickerAccept } from "./lib/files";
import type { PrepInfo } from "./lib/imagePrep";
import * as storage from "./lib/storage";
import type { RecentJob } from "./lib/storage";
import { initialState, isWorking, reducer } from "./state/store";
import { useController } from "./state/useController";
import { useFeedback } from "./state/useFeedback";

const FALLBACK_FORMATS: FormatInfo[] = Object.entries(FORMAT_LABELS_EN).map(([format, label_en]) => ({ format, label: label_en, label_en, available: false }));

/** 蓋在整個畫面上的一頁（只有擁有者打得開）。 */
type Page = "learn" | "files";
const CONSENT_STORAGE_KEYS = [storage.KEY_TRAINING, storage.KEY_CONSENT_LEARN, storage.KEY_CONSENT_CLOUD];

function Shell({ lang, setLang }: { lang: Lang; setLang: (l: Lang) => void }) {
  const { t } = useI18n();
  const [state, dispatch] = useReducer(reducer, initialState);
  const [maxMb, setMaxMb] = useState(DEFAULT_MAX_FILE_MB);
  const [accepted, setAccepted] = useState<string[]>(DEFAULT_ACCEPTED);
  const [formats, setFormats] = useState<FormatInfo[] | null>(null);
  const [formatsError, setFormatsError] = useState<string | null>(null);
  const [presets, setPresets] = useState<PageSizePreset[]>(FALLBACK_PAGE_SIZES);
  // 是不是這台電腦的擁有者（GET /api/learn/status）。問到之前、或問不到，都當作「不是」：三個同意開關全關、看不到擁有者的入口。
  const [learn, setLearn] = useState<LearnStatus>({ owner: false });
  const owner = learn.owner === true;
  const [storedConsent, setStoredConsent] = useState(storage.loadConsent);
  const consent = useMemo(() => storage.resolveConsent(owner, learn.consent_defaults, storedConsent), [owner, learn.consent_defaults, storedConsent]);
  const [page, setPage] = useState<Page | null>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const pageReturn = useRef<HTMLElement | null>(null);
  const [learned, setLearned] = useState<{ jobId: string; models: LearnedModel[] } | null>(null);
  const [recent, setRecent] = useState<RecentJob[]>(storage.loadRecent);
  const [toast, setToast] = useState<string | null>(null);
  const [hasLibreOffice, setHasLibreOffice] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const cameraInput = useRef<HTMLInputElement>(null);

  // Server facts: limits, formats, page sizes.
  useEffect(() => {
    let alive = true;
    api
      .getHealth()
      .then((h) => {
        if (!alive) return;
        if (typeof h.max_file_mb === "number" && h.max_file_mb > 0) setMaxMb(h.max_file_mb);
        if (Array.isArray(h.accepted) && h.accepted.length) setAccepted(h.accepted);
        setHasLibreOffice(!!h.verify_engine);
      })
      .catch(() => undefined);
    api
      .getFormats()
      .then((list) => {
        if (!alive) return;
        setFormats(list);
        dispatch({ type: "FORMATS_AVAILABLE", formats: list.filter((f) => f.available).map((f) => f.format) });
      })
      .catch(() => {
        if (!alive) return;
        setFormats(FALLBACK_FORMATS);
        setFormatsError(t("err.network"));
      });
    api
      .getPageSizes()
      .then((list) => alive && Array.isArray(list) && list.length && setPresets(list))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const ac = new AbortController();
    void (async () => {
      let s = await fetchLearnStatus(ac.signal);
      // 用 Vite 開發伺服器時 index.html 不是 FastAPI 給的，擁有者 cookie 在第一次問狀態時才發：不是擁有者就再問一次。
      if (!s.owner && !ac.signal.aborted) s = await fetchLearnStatus(ac.signal);
      if (!ac.signal.aborted) setLearn(s);
    })();
    return () => ac.abort();
  }, []);

  const notify = useCallback((text: string) => setToast(text), []);
  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(id);
  }, [toast]);

  // The list is shared with other tabs: always merge into what is stored now (not this tab's copy),
  // and follow changes made in other tabs (the storage event fires only in the other tabs).
  const onRecent = useCallback((job: RecentJob) => {
    const next = storage.upsertRecent(storage.loadRecent(), job);
    storage.saveRecent(next);
    setRecent(next);
  }, []);
  const onRecentRemoved = useCallback((jobId: string) => {
    const next = storage.removeRecent(storage.loadRecent(), jobId);
    storage.saveRecent(next);
    setRecent(next);
  }, []);
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === storage.KEY_RECENT) setRecent(storage.loadRecent());
      if (e.key === null || CONSENT_STORAGE_KEYS.includes(e.key)) setStoredConsent(storage.loadConsent());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  // What was done to a phone photo before it was shown (converted from HEIC, or made smaller).
  const onPrepared = useCallback(
    (info: PrepInfo) => {
      const mb = (n: number) => (n / (1024 * 1024)).toFixed(1);
      const px = (p: [number, number] | null) => (p ? `${p[0]} × ${p[1]}` : "—");
      setToast(
        info.shrinkFailed
          ? t("prep.notShrunk", { size: mb(info.bytesBefore) })
          : info.convertedFromHeic
            ? t("prep.heic", { after: mb(info.bytesAfter) })
            : t("prep.shrunk", { from: px(info.from), to: px(info.to), before: mb(info.bytesBefore), after: mb(info.bytesAfter) }),
      );
    },
    [t],
  );
  const onAddFailed = useCallback(
    (format: string, reason: string) => setToast(t("card.addFailed", { format: formatName(format, formats, lang), msg: reason })),
    [t, formats, lang],
  );
  const onConsentChanged = useCallback(() => setStoredConsent(storage.loadConsent()), []);
  const ctl = useController(state, dispatch, { maxMb, accepted, presets, formats: formats ?? [], consent, onConsentChanged, onRecent, onRecentRemoved, notify, onPrepared, onAddFailed });
  const feedback = useFeedback(state.jobId, state.phase === "done", state.resultVersion);
  const exportFeedback = useCallback(async () => {
    const id = state.jobId;
    if (!id) return;
    const base = (state.jobFilename ?? "mortise").replace(/\.[^.]+$/, "");
    try {
      const name = await api.downloadFeedbackBundle(id, `${base}.mortise-feedback.zip`);
      setToast(t("file.exported", { name }));
    } catch (e) {
      setToast(t("file.exportFailed", { msg: e instanceof Error ? e.message : String(e) }));
    }
  }, [state.jobId, state.jobFilename, t]);

  // The job on screen is part of the address (?job=…), so a reload or a shared tab comes back to it.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const id = new URLSearchParams(window.location.search).get("job");
    if (id && /^[A-Za-z0-9_-]{1,64}$/.test(id)) {
      const known = storage.loadRecent().find((j) => j.jobId === id);
      void ctl.openJob(known ?? { jobId: id, filename: id, format: "", createdAt: Date.now() });
    }
  }, [ctl]);
  useEffect(() => {
    if (!started.current) return;
    const url = new URL(window.location.href);
    const want = state.jobId ?? null;
    if (url.searchParams.get("job") === want) return;
    if (want) url.searchParams.set("job", want);
    else url.searchParams.delete("job");
    window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
  }, [state.jobId]);

  // Dropping a file anywhere else must not navigate away from the app.
  useEffect(() => {
    const stop = (e: DragEvent) => {
      if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) e.preventDefault();
    };
    window.addEventListener("dragover", stop);
    window.addEventListener("drop", stop);
    return () => {
      window.removeEventListener("dragover", stop);
      window.removeEventListener("drop", stop);
    };
  }, []);

  // 擁有者看的工作用了哪些學出來的模型（動作列的「改回規則」要用）：處理完、或重跑完都再問一次。
  const done = state.phase === "done";
  useEffect(() => {
    const id = state.jobId;
    if (!owner || !id || !done) return;
    let alive = true;
    api
      .getJob(id)
      .then((st) => alive && setLearned({ jobId: id, models: Array.isArray(st.learned_models) ? st.learned_models : [] }))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [owner, state.jobId, done, state.resultVersion]);
  const learnedModels = learned && learned.jobId === state.jobId ? learned.models : [];

  // 學習紀錄、我的檔案：蓋在整個畫面上；Esc 或「關閉」回到原本的畫面，焦點回到打開它的按鈕。
  const openPage = useCallback((p: Page) => {
    pageReturn.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setPage(p);
  }, []);
  const closePage = useCallback(() => {
    setPage(null);
    const back = pageReturn.current;
    requestAnimationFrame(() => back?.focus());
  }, []);
  useEffect(() => {
    if (page) pageRef.current?.focus();
  }, [page]);
  const onPageKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      closePage();
    }
  };

  const pickFile = () => fileInput.current?.click();
  const takePhoto = () => cameraInput.current?.click();
  const fileName = state.file?.name ?? state.jobFilename;
  const toastText = toast === "file.deleted" ? t("file.deleted") : toast;
  const formatsReady = useMemo(() => !!formats?.some((f) => f.available), [formats]);

  return (
    <div className="app">
      <header className="header">
        <a
          className="brand"
          href="/"
          aria-label={t("header.home")}
          onClick={(e) => {
            // Back to the empty frame (like File → Start over), except while a file is converting.
            e.preventDefault();
            if (!isWorking(state)) ctl.startOver();
          }}
        >
          <Logo size={35} />
          <span className="brand__name">{t("brand")}</span>
        </a>
        <div className="header__actions">
          <FileMenu
            fileName={fileName}
            jobId={state.jobId}
            format={state.jobFormat}
            done={state.phase === "done"}
            onOpen={pickFile}
            onStartOver={ctl.startOver}
            onDelete={() => void ctl.deleteFromServer()}
            canStartOver={state.phase !== "empty" && !isWorking(state)}
            canOpen={!isWorking(state)}
            onExportFeedback={() => void exportFeedback()}
          />
          <AccountMenu
            lang={lang}
            onLang={setLang}
            allowTraining={consent.keep_copy}
            onAllowTraining={(v) => ctl.changeConsent({ ...consent, keep_copy: v })}
            owner={owner}
            onOpenLearn={() => openPage("learn")}
            onOpenMyFiles={() => openPage("files")}
            recent={recent}
            currentJobId={state.jobId}
            onOpenJob={(j) => void ctl.openJob(j)}
            onDeleteJob={(j) => void ctl.deleteJob(j)}
          />
        </div>
        <input
          ref={fileInput}
          type="file"
          className="visually-hidden"
          tabIndex={-1}
          aria-hidden="true"
          accept={pickerAccept(accepted)}
          data-testid="file-input"
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (f) void ctl.openFile(f);
          }}
        />
        {/* Phones: opens the camera straight away (the "Take a photo" button shows on touch screens only). */}
        <input
          ref={cameraInput}
          type="file"
          className="visually-hidden"
          tabIndex={-1}
          aria-hidden="true"
          accept={CAMERA_ACCEPT}
          capture="environment"
          data-testid="camera-input"
          onChange={(e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (f) void ctl.openFile(f);
          }}
        />
      </header>

      <NoticeBanner owner={owner} onOpenLearn={() => openPage("learn")} />

      <main className="main">
        <div className="stage-col">
        <Stage
          state={state}
          dispatch={dispatch}
          maxMb={maxMb}
          serverHasLibreOffice={hasLibreOffice}
          onJobMissing={() => void ctl.checkJob()}
          onPickFile={pickFile}
          onTakePhoto={takePhoto}
          formats={formats}
          onDropFile={(f) => void ctl.openFile(f)}
          onCancel={() => void ctl.cancel()}
          onRetry={() => void ctl.retry()}
          onCorrect={ctl.correct}
          feedback={feedback}
          onStartOver={ctl.startOver}
          onDeleteJob={() => void ctl.deleteFromServer()}
          onRestarted={() => void ctl.correct([], async () => true)}
          owner={owner}
          learnedModels={learnedModels}
          uploadExtras={<ConsentSwitches value={consent} onChange={ctl.changeConsent} owner={owner} />}
        />
        {/* 選好檔案、按「轉換」之前（真正上傳的時候）：開關留在預覽下面，看得到、也改得到這次會分享什麼
            （審查 F5：原本放檔區一換成預覽，開關就不見了；手機「拍照 → 轉換」完全看不到）。上傳中照樣顯示、不能改。 */}
        {(state.phase === "loaded" || state.phase === "uploading") && !state.jobId && (
          <div className="stage-consent" data-testid="consent-before-convert">
            <ConsentSwitches value={consent} onChange={ctl.changeConsent} owner={owner} disabled={state.phase === "uploading"} />
          </div>
        )}
        </div>
        <SettingsCard
          state={state}
          dispatch={dispatch}
          formats={formats}
          formatsError={formatsError}
          presets={presets}
          onConvert={() => formatsReady && void ctl.convert()}
          onConvertAgain={ctl.convertAgain}
          feedback={feedback}
          onCorrect={ctl.correct}
        />
      </main>

      <div className="toast-region" aria-live="polite">
        {toastText && <div className="toast">{toastText}</div>}
      </div>

      {page && owner && (
        <div className="page-overlay" ref={pageRef} tabIndex={-1} onKeyDown={onPageKey} data-testid="page-overlay">
          {page === "learn" ? (
            <LearnPage onClose={closePage} />
          ) : (
            <MyFiles
              onClose={closePage}
              currentJobId={state.jobId}
              onOpenJob={(jobId) => {
                closePage();
                const known = storage.loadRecent().find((j) => j.jobId === jobId);
                void ctl.openJob(known ?? { jobId, filename: jobId, format: "", createdAt: Date.now() });
              }}
            />
          )}
        </div>
      )}
    </div>
  );
}

export default function App() {
  const [lang, setLangState] = useState<Lang>(storage.loadLang);
  const setLang = useCallback((l: Lang) => {
    setLangState(l);
    storage.saveLang(l);
  }, []);
  useEffect(() => {
    // A language chosen in another tab applies here too.
    const onStorage = (e: StorageEvent) => {
      if (e.key === null || e.key === storage.KEY_LANG) setLangState(storage.loadLang());
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);
  return (
    <I18nProvider lang={lang}>
      <Shell lang={lang} setLang={setLang} />
    </I18nProvider>
  );
}
