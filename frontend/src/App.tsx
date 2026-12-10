import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { ChatPanel } from "./components/ChatPanel";
import { ImportModal } from "./components/ImportModal";
import { JobsDrawer } from "./components/JobsDrawer";
import { KaraokePlayer } from "./components/KaraokePlayer";
import { PolicyBar } from "./components/PolicyBar";
import { QueueEditor } from "./components/QueueEditor";
import { isJobStaleForQueue } from "./utils/karaoke";
import { computeElapsedSeconds } from "./utils/chatHelpers";
import { SaveCoordinator } from "./utils/saveCoordinator";
import type {
  ChatProgressState,
  ChatTurn,
  HealthResponse,
  JobDetail,
  JobRecord,
  PolicyConfig,
  QueueItem,
  SessionSummary,
} from "./types";

const CHAT_POLL_INTERVAL_MS = 2000;
const CHAT_POLL_MAX_MS = 600_000;

const DEFAULT_POLICY: PolicyConfig = {
  voice: "zh-HK-HiuMaanNeural",
  speed: "slow",
  repeats: 2,
  repeat_gap_mode: "auto",
  sentence_gap_ms: 1200,
  title: "",
};

interface ToastState {
  id: number;
  message: string;
  tone: "info" | "error";
}

function getErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    return err.detail || fallback;
  }
  if (err instanceof Error && err.message) {
    return err.message;
  }
  return fallback;
}

export const App: React.FC = () => {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [policy, setPolicy] = useState<PolicyConfig>(DEFAULT_POLICY);
  const [chatHistory, setChatHistory] = useState<ChatTurn[]>([]);
  const [session, setSession] = useState<SessionSummary | null>(null);
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [activeJob, setActiveJob] = useState<JobDetail | null>(null);

  const [bootLoading, setBootLoading] = useState(true);
  const [policySaving, setPolicySaving] = useState(false);
  const [queueBusy, setQueueBusy] = useState<string | null>(null);
  const [chatSending, setChatSending] = useState(false);
  const [chatProgress, setChatProgress] = useState<ChatProgressState | null>(null);
  const [chatRecovering, setChatRecovering] = useState(false);
  const [chatUndoing, setChatUndoing] = useState(false);
  const [sessionResetting, setSessionResetting] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [exportingMp4, setExportingMp4] = useState(false);
  const [openingFolder, setOpeningFolder] = useState(false);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [jobsOpen, setJobsOpen] = useState(false);
  const [toast, setToast] = useState<ToastState | null>(null);

  const queueRef = useRef<QueueItem[]>(queue);
  const policyRef = useRef<PolicyConfig>(policy);
  const healthBaseUrlRef = useRef<string>("");
  const annotateTimersRef = useRef<Map<string, number>>(new Map());
  const toastTimerRef = useRef<number | null>(null);
  const pollEpochRef = useRef<number>(0);
  const pollTimerRef = useRef<number | null>(null);
  const elapsedTimerRef = useRef<number | null>(null);

  useEffect(() => {
    queueRef.current = queue;
  }, [queue]);

  useEffect(() => {
    policyRef.current = policy;
  }, [policy]);

  useEffect(() => {
    if (health?.vision?.base_url) {
      healthBaseUrlRef.current = health.vision.base_url;
    }
  }, [health?.vision?.base_url]);

  const notify = useCallback((message: string, tone: "info" | "error" = "info") => {
    const id = Date.now();
    setToast({ id, message, tone });
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToast((prev) => (prev && prev.id === id ? null : prev));
    }, 3600);
  }, []);

  const notifyRef = useRef(notify);
  useEffect(() => {
    notifyRef.current = notify;
  }, [notify]);

  const queueCoordinatorRef = useRef<SaveCoordinator<QueueItem[]> | null>(null);
  if (queueCoordinatorRef.current === null) {
    queueCoordinatorRef.current = new SaveCoordinator<QueueItem[]>({
      initialValue: [],
      saveFn: async (items) => {
        const res = await api.putQueue(items);
        return res.queue;
      },
      onServerApplied: (serverQueue) => {
        queueRef.current = serverQueue;
        setQueue(serverQueue);
      },
      onError: (err) => {
        notifyRef.current(getErrorMessage(err, "保存队列失败"), "error");
      },
    });
  }

  const policyCoordinatorRef = useRef<SaveCoordinator<PolicyConfig> | null>(null);
  if (policyCoordinatorRef.current === null) {
    policyCoordinatorRef.current = new SaveCoordinator<PolicyConfig>({
      initialValue: DEFAULT_POLICY,
      saveFn: (nextPolicy) => api.putPolicy(nextPolicy),
      onServerApplied: (savedPolicy) => {
        policyRef.current = savedPolicy;
        setPolicy(savedPolicy);
      },
      onError: (err) => {
        notifyRef.current(getErrorMessage(err, "保存策略失败"), "error");
      },
      onSavingChange: (saving) => {
        setPolicySaving(saving);
      },
    });
  }

  const clearAnnotateTimers = useCallback(() => {
    annotateTimersRef.current.forEach((timerId) => window.clearTimeout(timerId));
    annotateTimersRef.current.clear();
  }, []);

  const applyServerQueue = useCallback(
    (nextQueue: QueueItem[]) => {
      clearAnnotateTimers();
      queueCoordinatorRef.current?.applyServerState(nextQueue);
      queueRef.current = nextQueue;
      setQueue(nextQueue);
    },
    [clearAnnotateTimers],
  );

  const applyServerPolicy = useCallback((nextPolicy: PolicyConfig) => {
    policyCoordinatorRef.current?.applyServerState(nextPolicy);
    policyRef.current = nextPolicy;
    setPolicy(nextPolicy);
  }, []);

  const refreshJobs = useCallback(async () => {
    setJobsLoading(true);
    try {
      const res = await api.listJobs();
      setJobs(res.jobs);
    } catch (err) {
      notify(getErrorMessage(err, "加载历史练习包失败"), "error");
    } finally {
      setJobsLoading(false);
    }
  }, [notify]);

  const loadJobDetail = useCallback(
    async (jobId: string) => {
      try {
        const detail = await api.getJob(jobId);
        setActiveJob(detail);
      } catch (err) {
        notify(getErrorMessage(err, "载入练习包详情失败"), "error");
      }
    },
    [notify],
  );

  const stopChatPolling = useCallback(() => {
    pollEpochRef.current += 1;
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (elapsedTimerRef.current !== null) {
      window.clearInterval(elapsedTimerRef.current);
      elapsedTimerRef.current = null;
    }
    setChatSending(false);
    setChatProgress(null);
  }, []);

  const startPollingPendingChat = useCallback(
    (promptId: string, sessionId: string, submittedAt?: string | null) => {
      if (pollTimerRef.current !== null) {
        window.clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      if (elapsedTimerRef.current !== null) {
        window.clearInterval(elapsedTimerRef.current);
        elapsedTimerRef.current = null;
      }

      const epoch = pollEpochRef.current + 1;
      pollEpochRef.current = epoch;

      const parsedStart = submittedAt ? Date.parse(submittedAt) : Number.NaN;
      const startedAtMs = Number.isNaN(parsedStart) ? Date.now() : parsedStart;
      const initialElapsed = computeElapsedSeconds(submittedAt, Date.now());

      setChatSending(true);
      setChatError(null);
      setChatProgress({
        promptId,
        status: "running",
        elapsedSec: initialElapsed,
        toolCallsCount: 0,
        hasReasoning: false,
        preview: "",
      });

      elapsedTimerRef.current = window.setInterval(() => {
        if (pollEpochRef.current !== epoch) {
          return;
        }
        const computed = Math.max(0, Math.floor((Date.now() - startedAtMs) / 1000));
        setChatProgress((prev) =>
          prev && prev.promptId === promptId
            ? { ...prev, elapsedSec: Math.max(prev.elapsedSec, computed) }
            : prev,
        );
      }, 1000);

      let consecutiveErrors = 0;

      const pollOnce = async () => {
        if (pollEpochRef.current !== epoch) {
          return;
        }
        try {
          const statusRes = await api.getChatStatus(promptId, sessionId);
          if (pollEpochRef.current !== epoch) {
            return;
          }
          consecutiveErrors = 0;

          if (statusRes.status === "completed") {
            stopChatPolling();
            if (Array.isArray(statusRes.queue)) {
              applyServerQueue(statusRes.queue);
            }
            if (Array.isArray(statusRes.chat_history)) {
              setChatHistory(statusRes.chat_history);
            }
            const finalSessionId = statusRes.session_id || sessionId;
            setSession((prev) => ({
              ...prev,
              bound: true,
              session_id: finalSessionId,
              base_url: prev?.base_url || healthBaseUrlRef.current,
              created_at: prev?.created_at || new Date().toISOString(),
            }));
            notify(
              statusRes.applied_summary
                ? `AI 已响应：${statusRes.applied_summary}`
                : "AI 已完成响应",
            );
            return;
          }

          if (statusRes.status === "failed") {
            stopChatPolling();
            setChatError(statusRes.error || "AI 处理失败，请重试");
            return;
          }

          if (statusRes.status === "not_found") {
            stopChatPolling();
            setChatError("未在会话中找到该请求，可点击「📥 捞回上次结果」或重新发送。");
            return;
          }

          const localElapsed = Math.max(0, Math.floor((Date.now() - startedAtMs) / 1000));
          const serverElapsed =
            typeof statusRes.elapsed_s === "number" && Number.isFinite(statusRes.elapsed_s)
              ? statusRes.elapsed_s
              : 0;
          setChatProgress((prev) => ({
            promptId,
            status: statusRes.status === "queued" ? "queued" : "running",
            elapsedSec: Math.max(prev?.elapsedSec ?? 0, localElapsed, serverElapsed),
            toolCallsCount: statusRes.tool_calls_count ?? 0,
            hasReasoning: Boolean(statusRes.has_reasoning),
            preview: statusRes.assistant_preview ?? "",
          }));

          if (Date.now() - startedAtMs >= CHAT_POLL_MAX_MS) {
            stopChatPolling();
            setChatError(
              "等待已超过 10 分钟，稍后可点击「📥 捞回上次结果」取回。",
            );
            return;
          }

          pollTimerRef.current = window.setTimeout(() => {
            void pollOnce();
          }, CHAT_POLL_INTERVAL_MS);
        } catch (err) {
          if (pollEpochRef.current !== epoch) {
            return;
          }
          consecutiveErrors += 1;
          if (consecutiveErrors >= 5 || Date.now() - startedAtMs >= CHAT_POLL_MAX_MS) {
            stopChatPolling();
            setChatError(
              getErrorMessage(err, "轮询 AI 状态失败，可点击「📥 捞回上次结果」重试"),
            );
            return;
          }
          pollTimerRef.current = window.setTimeout(() => {
            void pollOnce();
          }, CHAT_POLL_INTERVAL_MS);
        }
      };

      void pollOnce();
    },
    [applyServerQueue, notify, stopChatPolling],
  );

  useEffect(() => {
    let cancelled = false;
    queueCoordinatorRef.current?.activate();
    policyCoordinatorRef.current?.activate();
    async function bootstrap() {
      setBootLoading(true);
      try {
        const [healthRes, wsRes, jobsRes] = await Promise.all([
          api.getHealth(),
          api.getWorkspace(),
          api.listJobs(),
        ]);
        if (cancelled) return;
        setHealth(healthRes);
        if (healthRes.vision?.base_url) {
          healthBaseUrlRef.current = healthRes.vision.base_url;
        }
        applyServerQueue(wsRes.queue);
        applyServerPolicy(wsRes.policy);
        setChatHistory(wsRes.chat_history);
        setSession(wsRes.session);
        setJobs(jobsRes.jobs);

        if (wsRes.pending_chat?.prompt_id && wsRes.pending_chat?.session_id) {
          startPollingPendingChat(
            wsRes.pending_chat.prompt_id,
            wsRes.pending_chat.session_id,
            wsRes.pending_chat.submitted_at,
          );
        }

        if (jobsRes.jobs.length > 0) {
          try {
            const latest = await api.getJob(jobsRes.jobs[0].job_id);
            if (!cancelled) {
              setActiveJob(latest);
            }
          } catch {
            // Non-blocking
          }
        }
      } catch (err) {
        if (!cancelled) {
          notify(getErrorMessage(err, "无法连接本地后端服务 (127.0.0.1:8765)"), "error");
        }
      } finally {
        if (!cancelled) {
          setBootLoading(false);
        }
      }
    }

    void bootstrap();
    return () => {
      cancelled = true;
      stopChatPolling();
      clearAnnotateTimers();
      queueCoordinatorRef.current?.dispose();
      policyCoordinatorRef.current?.dispose();
      if (toastTimerRef.current !== null) {
        window.clearTimeout(toastTimerRef.current);
      }
    };
  }, [
    applyServerPolicy,
    applyServerQueue,
    clearAnnotateTimers,
    notify,
    startPollingPendingChat,
    stopChatPolling,
  ]);

  const handlePolicyChange = useCallback(
    (nextPolicy: PolicyConfig, immediate = true) => {
      setPolicy(nextPolicy);
      policyRef.current = nextPolicy;
      policyCoordinatorRef.current?.markLocalChange(nextPolicy, {
        immediate,
        debounceMs: 450,
      });
    },
    [],
  );

  const handleQueueLocalChange = useCallback(
    (nextQueue: QueueItem[], immediate = false) => {
      setQueue(nextQueue);
      queueRef.current = nextQueue;
      queueCoordinatorRef.current?.markLocalChange(nextQueue, {
        immediate,
        debounceMs: 500,
      });
    },
    [],
  );

  const handleDisplayTextEdit = useCallback(
    (itemId: string, newDisplayText: string) => {
      const nextQueue = queueRef.current.map((item) =>
        item.id === itemId
          ? {
              ...item,
              display_text: newDisplayText,
              chars: newDisplayText ? item.chars : [],
            }
          : item,
      );
      setQueue(nextQueue);
      queueRef.current = nextQueue;
      queueCoordinatorRef.current?.markLocalChange(nextQueue, {
        immediate: false,
        debounceMs: 650,
      });

      const existingAnnotateTimer = annotateTimersRef.current.get(itemId);
      if (existingAnnotateTimer !== undefined) {
        window.clearTimeout(existingAnnotateTimer);
      }
      if (newDisplayText.trim()) {
        const timerId = window.setTimeout(async () => {
          annotateTimersRef.current.delete(itemId);
          try {
            const res = await api.annotateText(newDisplayText);
            setQueue((prev) =>
              prev.map((item) =>
                item.id === itemId && item.display_text === newDisplayText
                  ? { ...item, chars: res.chars }
                  : item,
              ),
            );
          } catch {
            // Silent fallback; PUT /api/queue will re-annotate on save
          }
        }, 260);
        annotateTimersRef.current.set(itemId, timerId);
      }
    },
    [],
  );

  const handleConvertScript = useCallback(
    async (script: "simplified" | "traditional", targetIds: string[] | null) => {
      setQueueBusy(`convert-${script}`);
      try {
        await queueCoordinatorRef.current?.flush({ rethrow: true });
        const res = await api.convertScript(script, targetIds);
        applyServerQueue(res.queue);
        notify(script === "simplified" ? "已转换为简体中文" : "已转换为香港繁体");
      } catch (err) {
        notify(getErrorMessage(err, "简繁转换失败"), "error");
      } finally {
        setQueueBusy(null);
      }
    },
    [applyServerQueue, notify],
  );

  const handleSplitSlashes = useCallback(
    async (targetIds: string[] | null) => {
      setQueueBusy("split");
      try {
        await queueCoordinatorRef.current?.flush({ rethrow: true });
        const res = await api.splitSlashes(targetIds);
        applyServerQueue(res.queue);
        notify(
          res.expanded_count > 0
            ? `已拆分 ${res.expanded_count} 条含斜杠双句`
            : "当前队列中没有需要拆分的斜杠双句",
        );
      } catch (err) {
        notify(getErrorMessage(err, "拆分斜杠双句失败"), "error");
      } finally {
        setQueueBusy(null);
      }
    },
    [applyServerQueue, notify],
  );

  const handleLoadSample = useCallback(async () => {
    setQueueBusy("sample");
    try {
      clearAnnotateTimers();
      await queueCoordinatorRef.current?.cancelPendingAndWait();
      const res = await api.loadSample("replace");
      applyServerQueue(res.queue);
      notify(`已载入 ${res.queue.length} 句日常粤语示例语料`);
    } catch (err) {
      notify(getErrorMessage(err, "载入示例语料失败"), "error");
    } finally {
      setQueueBusy(null);
    }
  }, [applyServerQueue, clearAnnotateTimers, notify]);

  const handleImportQueue = useCallback(
    async (params: {
      raw_text: string;
      mode: "replace" | "append";
      split_slashes: boolean;
    }): Promise<boolean> => {
      setImporting(true);
      try {
        if (params.mode === "append") {
          await queueCoordinatorRef.current?.flush({ rethrow: true });
        } else {
          clearAnnotateTimers();
          await queueCoordinatorRef.current?.cancelPendingAndWait();
        }
        const res = await api.importQueue(params);
        applyServerQueue(res.queue);
        notify(`已成功导入 ${res.added_count} 句例句`);
        return true;
      } catch (err) {
        notify(getErrorMessage(err, "粘贴导入失败"), "error");
        return false;
      } finally {
        setImporting(false);
      }
    },
    [applyServerQueue, clearAnnotateTimers, notify],
  );

  const handleSendChat = useCallback(
    async (
      message: string,
      images: File[],
      freshSession: boolean,
    ): Promise<boolean> => {
      const submitEpoch = ++pollEpochRef.current;
      setChatSending(true);
      setChatError(null);
      try {
        await queueCoordinatorRef.current?.flush({ rethrow: true });
        if (pollEpochRef.current !== submitEpoch) {
          return false;
        }
        const submitted = await api.submitChat(message, images, freshSession);
        if (pollEpochRef.current !== submitEpoch) {
          return false;
        }
        setSession((prev) => ({
          ...prev,
          bound: true,
          session_id: submitted.session_id,
          base_url: prev?.base_url || healthBaseUrlRef.current,
          created_at: freshSession
            ? submitted.submitted_at
            : prev?.created_at || submitted.submitted_at,
        }));
        startPollingPendingChat(
          submitted.prompt_id,
          submitted.session_id,
          submitted.submitted_at,
        );
        return true;
      } catch (err) {
        if (pollEpochRef.current !== submitEpoch) {
          return false;
        }
        setChatSending(false);
        setChatProgress(null);
        const msg = getErrorMessage(
          err,
          "发送给 AI 失败，请检查 .env 视觉 API 配置或改用「粘贴导入」",
        );
        setChatError(msg);
        return false;
      }
    },
    [startPollingPendingChat],
  );

  const handleRecoverChat = useCallback(async () => {
    setChatRecovering(true);
    setChatError(null);
    try {
      await queueCoordinatorRef.current?.flush({ rethrow: true });
      const res = await api.recoverChat();
      setChatHistory(res.chat_history);
      if (res.recovered) {
        applyServerQueue(res.queue);
        stopChatPolling();
        if (res.session_id) {
          setSession((prev) => ({
            ...prev,
            bound: true,
            session_id: res.session_id ?? prev?.session_id ?? null,
            base_url: prev?.base_url || healthBaseUrlRef.current,
            created_at: prev?.created_at || new Date().toISOString(),
          }));
        }
        notify(
          res.applied_summary
            ? `已成功捞回结果：${res.applied_summary}`
            : "已成功捞回上次已完成的结果",
        );
      } else if (res.already_applied) {
        stopChatPolling();
        notify(res.message || "最近一次结果已同步到队列中，无需重复捞回。");
      } else {
        notify(res.message || "未在会话中找到可捞回的已完成结果。");
      }
    } catch (err) {
      const msg = getErrorMessage(err, "捞回结果失败");
      setChatError(msg);
      notify(msg, "error");
    } finally {
      setChatRecovering(false);
    }
  }, [applyServerQueue, notify, stopChatPolling]);

  const handleUndoChat = useCallback(async () => {
    setChatUndoing(true);
    setChatError(null);
    try {
      clearAnnotateTimers();
      await queueCoordinatorRef.current?.cancelPendingAndWait();
      const res = await api.undoChat();
      applyServerQueue(res.queue);
      setChatHistory(res.chat_history);
      notify("已撤销上一次 AI 对队列的修改");
    } catch (err) {
      const msg = getErrorMessage(err, "撤销失败");
      setChatError(msg);
      notify(msg, "error");
    } finally {
      setChatUndoing(false);
    }
  }, [applyServerQueue, clearAnnotateTimers, notify]);

  const handleResetSession = useCallback(async () => {
    setSessionResetting(true);
    setChatError(null);
    stopChatPolling();
    try {
      const res = await api.resetSession();
      setChatHistory([]);
      setSession(res.session);
      if (res.session.warning) {
        notify(`已清空本地对话，提示：${res.session.warning}`, "error");
      } else {
        notify("已清空对话并重置 AI 会话上下文");
      }
    } catch (err) {
      const msg = getErrorMessage(err, "重置会话失败");
      setChatError(msg);
      notify(msg, "error");
    } finally {
      setSessionResetting(false);
    }
  }, [notify, stopChatPolling]);

  const handleGenerate = useCallback(async () => {
    setGenerating(true);
    try {
      await queueCoordinatorRef.current?.flush({ rethrow: true });
      await policyCoordinatorRef.current?.flush({ rethrow: true });
      const detail = await api.generateJob({
        include_mp4: false,
        title: policyRef.current.title || null,
        policy: policyRef.current,
      });
      setActiveJob(detail);
      notify(`生成成功！共 ${detail.item_count} 句，已准备好唱K预览与下载`);
      void refreshJobs();
    } catch (err) {
      notify(getErrorMessage(err, "生成合并语音失败"), "error");
    } finally {
      setGenerating(false);
    }
  }, [notify, refreshJobs]);

  const handleExportMp4 = useCallback(
    async (jobId: string) => {
      setExportingMp4(true);
      try {
        const updatedRecord = await api.exportJobMp4(jobId);
        setActiveJob((prev) =>
          prev && prev.job_id === updatedRecord.job_id
            ? {
                ...prev,
                files: updatedRecord.files,
                mp4_report: updatedRecord.mp4_report,
              }
            : prev,
        );
        setJobs((prev) =>
          prev.map((j) => (j.job_id === updatedRecord.job_id ? updatedRecord : j)),
        );
        const mb = updatedRecord.mp4_report
          ? updatedRecord.mp4_report.size_mb.toFixed(2)
          : "";
        notify(
          mb
            ? `微信唱K视频压制完成（${mb} MB · <10MB 微信合规）`
            : "微信唱K视频导出成功",
        );
      } catch (err) {
        notify(getErrorMessage(err, "导出微信唱K视频失败"), "error");
      } finally {
        setExportingMp4(false);
      }
    },
    [notify],
  );

  const handleOpenFolder = useCallback(
    async (jobId: string, filename?: string) => {
      setOpeningFolder(true);
      try {
        const res = await api.openJobFolder(jobId, filename);
        notify(`已在文件夹中定位：${res.path}`);
      } catch (err) {
        notify(getErrorMessage(err, "打开所在文件夹失败"), "error");
      } finally {
        setOpeningFolder(false);
      }
    },
    [notify],
  );

  const selectedCount = useMemo(
    () => queue.filter((item) => item.selected).length,
    [queue],
  );

  const isPreviewStale = useMemo(
    () => isJobStaleForQueue(activeJob, queue, policy),
    [activeJob, queue, policy],
  );

  return (
    <div className="app-shell">
      <header className="studio-header">
        <div className="brand-group">
          <div className="brand-mark" aria-hidden="true">
            粵
          </div>
          <div>
            <h1 className="brand-title">粵語口語跟讀工坊 · Cantonese Oral Studio</h1>
            <p className="brand-subtitle">
              任意教材/对话截图提取 · 简繁混用粤拼队列 · 微信 &lt;10MB 唱K同步练习包
            </p>
          </div>
        </div>

        <div className="header-actions">
          {health && (
            <span
              className={`header-pill ${
                health.ffmpeg_available ? "pill-ok" : "pill-warn"
              }`}
              title={
                health.ffmpeg_available
                  ? "本地 ffmpeg 已就绪，支持合并音频与微信 MP4 导出"
                  : "未检测到 ffmpeg，无法合成合并音频与 MP4"
              }
            >
              {health.ffmpeg_available ? "✓ 音视频引擎就绪" : "⚠ 缺少 ffmpeg"}
            </span>
          )}

          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => {
              setJobsOpen(true);
              void refreshJobs();
            }}
          >
            🗂 历史练习包 ({jobs.length})
          </button>
        </div>
      </header>

      {toast && (
        <div
          className={`toast-banner ${
            toast.tone === "error" ? "toast-error" : "toast-info"
          }`}
          role="status"
          aria-live="polite"
        >
          <span>{toast.message}</span>
          <button
            type="button"
            className="icon-close"
            aria-label="关闭通知"
            onClick={() => setToast(null)}
          >
            ×
          </button>
        </div>
      )}

      {bootLoading ? (
        <div className="boot-screen">
          <span className="spinner" aria-hidden="true" />
          <span>正在载入粤语口语跟读工坊…</span>
        </div>
      ) : (
        <main className="workbench-grid">
          <ChatPanel
            visionStatus={health?.vision ?? null}
            extractionPrompt={health?.extraction_prompt}
            session={session}
            chatHistory={chatHistory}
            sending={chatSending}
            chatProgress={chatProgress}
            recovering={chatRecovering}
            undoing={chatUndoing}
            resetting={sessionResetting}
            errorMessage={chatError}
            onSend={handleSendChat}
            onRecover={handleRecoverChat}
            onUndo={handleUndoChat}
            onResetSession={handleResetSession}
            onOpenImportModal={() => setImportOpen(true)}
            onNotify={notify}
            onClearError={() => setChatError(null)}
          />

          <section className="panel center-panel" aria-label="语速策略与例句队列编辑">
            <PolicyBar
              policy={policy}
              saving={policySaving}
              onChange={handlePolicyChange}
            />
            <QueueEditor
              queue={queue}
              policy={policy}
              busyAction={queueBusy}
              onQueueLocalChange={handleQueueLocalChange}
              onDisplayTextEdit={handleDisplayTextEdit}
              onConvertScript={handleConvertScript}
              onSplitSlashes={handleSplitSlashes}
              onLoadSample={handleLoadSample}
              onOpenImportModal={() => setImportOpen(true)}
              onNotify={notify}
            />
          </section>

          <KaraokePlayer
            job={activeJob}
            selectedCount={selectedCount}
            isPreviewStale={isPreviewStale}
            generating={generating}
            exportingMp4={exportingMp4}
            openingFolder={openingFolder}
            ffmpegAvailable={health?.ffmpeg_available ?? true}
            onGenerate={handleGenerate}
            onExportMp4={handleExportMp4}
            onOpenFolder={handleOpenFolder}
          />
        </main>
      )}

      <ImportModal
        open={importOpen}
        importing={importing}
        extractionPrompt={health?.extraction_prompt}
        onClose={() => setImportOpen(false)}
        onNotify={notify}
        onImport={handleImportQueue}
      />

      <JobsDrawer
        open={jobsOpen}
        jobs={jobs}
        activeJobId={activeJob?.job_id ?? null}
        loading={jobsLoading}
        onClose={() => setJobsOpen(false)}
        onRefresh={refreshJobs}
        onSelectJob={loadJobDetail}
      />
    </div>
  );
};
