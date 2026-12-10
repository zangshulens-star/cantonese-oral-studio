import React, { useEffect, useMemo, useRef, useState } from "react";
import type {
  ChatProgressState,
  ChatTurn,
  SessionSummary,
  VisionProbeStatus,
} from "../types";
import {
  DEFAULT_OFFLINE_EXTRACTION_PROMPT,
  formatElapsedSeconds,
  formatVisionProviderPill,
  isVisionProviderReady,
  shouldUseFreshSession,
} from "../utils/chatHelpers";

export interface ChatPanelProps {
  visionStatus: VisionProbeStatus | null;
  extractionPrompt?: string;
  session: SessionSummary | null;
  chatHistory: ChatTurn[];
  sending: boolean;
  chatProgress: ChatProgressState | null;
  recovering: boolean;
  undoing: boolean;
  resetting: boolean;
  errorMessage: string | null;
  onSend: (
    message: string,
    images: File[],
    freshSession: boolean,
  ) => Promise<boolean>;
  onRecover: () => Promise<void>;
  onUndo: () => Promise<void>;
  onResetSession: () => Promise<void>;
  onOpenImportModal: () => void;
  onNotify: (message: string, tone?: "info" | "error") => void;
  onClearError: () => void;
}

interface PendingImage {
  id: string;
  file: File;
  previewUrl: string;
}

const QUICK_PROMPTS: ReadonlyArray<string> = [
  "提取图片中全部粤语例句",
  "提取对话或课文正文，忽略注释",
  "忽略手写批注，仅抓印刷体",
  "拆分斜杠双句并清理括号",
];

function formatOpBadge(turn: ChatTurn): string {
  const op = turn.operation;
  if (!op) {
    return "reply_only";
  }
  switch (op.action) {
    case "replace_queue":
      return `replace_queue · ${op.items?.length ?? 0} 句`;
    case "append_items":
      return `append_items · +${op.items?.length ?? 0} 句`;
    case "update_items":
      return `update_items · ${op.items?.length ?? 0} 句`;
    case "delete_items":
      return `delete_items · -${op.delete_ids?.length ?? 0} 句`;
    default:
      return "reply_only";
  }
}

function formatShortTime(iso: string): string {
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return "";
    return dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "";
  }
}

export const ChatPanel: React.FC<ChatPanelProps> = ({
  visionStatus,
  extractionPrompt,
  session,
  chatHistory,
  sending,
  chatProgress,
  recovering,
  undoing,
  resetting,
  errorMessage,
  onSend,
  onRecover,
  onUndo,
  onResetSession,
  onOpenImportModal,
  onNotify,
  onClearError,
}) => {
  const [message, setMessage] = useState("");
  const [pendingImages, setPendingImages] = useState<PendingImage[]>([]);
  const [freshContextOnImage, setFreshContextOnImage] = useState(true);
  const [isDragging, setIsDragging] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const scrollEndRef = useRef<HTMLDivElement | null>(null);
  const previewUrlsRef = useRef<Set<string>>(new Set());
  const pendingImagesRef = useRef<PendingImage[]>(pendingImages);

  useEffect(() => {
    pendingImagesRef.current = pendingImages;
  }, [pendingImages]);

  const canUndo = useMemo(
    () =>
      chatHistory.some(
        (turn) =>
          turn.mutated === true &&
          !turn.undone &&
          Array.isArray(turn.previous_queue),
      ),
    [chatHistory],
  );

  useEffect(() => {
    scrollEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [chatHistory.length, sending]);

  useEffect(() => {
    const urls = previewUrlsRef.current;
    return () => {
      urls.forEach((url) => URL.revokeObjectURL(url));
      urls.clear();
    };
  }, []);

  const addImageFiles = (files: FileList | File[]) => {
    const incoming: PendingImage[] = [];
    const list = Array.from(files);
    for (const rawFile of list) {
      if (!rawFile.type.startsWith("image/")) {
        continue;
      }
      const ext = rawFile.type.split("/")[1]?.replace("jpeg", "jpg") || "png";
      const file =
        rawFile.name && rawFile.name.trim()
          ? rawFile
          : new File([rawFile], `paste_${Date.now()}_${incoming.length}.${ext}`, {
              type: rawFile.type || "image/png",
            });
      const previewUrl = URL.createObjectURL(file);
      previewUrlsRef.current.add(previewUrl);
      incoming.push({
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        file,
        previewUrl,
      });
    }
    if (incoming.length > 0) {
      setPendingImages((prev) => [...prev, ...incoming]);
    }
  };

  const removePendingImage = (id: string) => {
    if (sending) return;
    const target = pendingImagesRef.current.find((item) => item.id === id);
    setPendingImages((prev) => prev.filter((item) => item.id !== id));
    if (target) {
      URL.revokeObjectURL(target.previewUrl);
      previewUrlsRef.current.delete(target.previewUrl);
    }
  };

  const removePendingImagesByIds = (ids: ReadonlySet<string>) => {
    if (ids.size === 0) return;
    const toRevoke = pendingImagesRef.current.filter((item) => ids.has(item.id));
    setPendingImages((prev) => prev.filter((item) => !ids.has(item.id)));
    for (const item of toRevoke) {
      URL.revokeObjectURL(item.previewUrl);
      previewUrlsRef.current.delete(item.previewUrl);
    }
  };

  const handlePaste = (event: React.ClipboardEvent<HTMLElement>) => {
    if (sending) return;
    const clipboardData = event.clipboardData;
    if (!clipboardData) return;

    const imageFiles: File[] = [];
    for (const item of Array.from(clipboardData.items || [])) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) imageFiles.push(file);
      }
    }

    if (imageFiles.length > 0) {
      addImageFiles(imageFiles);
      const plainText = clipboardData.getData("text/plain");
      if (!plainText) {
        event.preventDefault();
      }
    }
  };

  const handleDrop = (event: React.DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIsDragging(false);
    if (sending) return;
    if (event.dataTransfer?.files?.length) {
      addImageFiles(event.dataTransfer.files);
    }
  };

  const handleSubmit = async () => {
    const trimmed = message.trim();
    if (sending || (!trimmed && pendingImages.length === 0)) {
      return;
    }
    const submittedImages = [...pendingImages];
    const submittedIds = new Set(submittedImages.map((item) => item.id));
    const filesToSend = submittedImages.map((item) => item.file);
    const freshSession = shouldUseFreshSession(
      freshContextOnImage,
      filesToSend.length,
    );
    const ok = await onSend(trimmed, filesToSend, freshSession);
    if (ok) {
      setMessage("");
      removePendingImagesByIds(submittedIds);
    }
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void handleSubmit();
    }
  };

  const handleQuickPrompt = (promptText: string) => {
    setMessage((prev) => (prev.trim() ? `${prev.trim()}；${promptText}` : promptText));
    textareaRef.current?.focus();
  };

  const handleCopyPrompt = async () => {
    const promptToCopy = extractionPrompt || DEFAULT_OFFLINE_EXTRACTION_PROMPT;
    try {
      await navigator.clipboard.writeText(promptToCopy);
      onNotify("已复制结构化识图提示词！粘贴到任意网页 AI 识图后再使用「粘贴导入」即可。");
    } catch {
      onNotify("无法访问剪贴板，请打开「粘贴导入」弹窗手动复制提示词。", "error");
    }
  };

  const isReachable = isVisionProviderReady(visionStatus);
  const pillText = formatVisionProviderPill(visionStatus);
  const activeModel = visionStatus?.model || session?.model || null;

  return (
    <section
      className={`panel chat-panel ${isDragging ? "is-dragging" : ""}`}
      aria-label="AI 教材解析与对话助手"
      onDragOver={(e) => {
        e.preventDefault();
        if (sending) return;
        setIsDragging(true);
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          setIsDragging(false);
        }
      }}
      onDrop={handleDrop}
      onPaste={handlePaste}
    >
      <div className="panel-header chat-header">
        <div className="panel-title-group">
          <div className="panel-title-row">
            <h2>AI 教材助手</h2>
            <span
              className={`status-pill ${isReachable ? "status-online" : "status-offline"}`}
              title={
                visionStatus?.hint ||
                visionStatus?.error ||
                "未配置视觉 API，可使用粘贴导入或示例语料"
              }
            >
              <span className="status-dot" />
              {pillText}
            </span>
          </div>
          {session?.bound && session.session_id ? (
            <span className="subtle-meta">
              会话 #{session.session_id.slice(0, 8)}
              {activeModel ? ` · ${activeModel}` : ""}
            </span>
          ) : (
            <span className="subtle-meta">
              {isReachable
                ? `支持直接 Ctrl+V 贴图${activeModel ? ` · ${activeModel}` : ""}`
                : "无需 API Key 也可使用「复制识图提示词」+「粘贴导入」"}
            </span>
          )}
        </div>

        <div className="chat-header-actions">
          <button
            type="button"
            className="btn btn-ghost btn-xs"
            onClick={() => void onRecover()}
            disabled={sending || recovering || resetting || undoing}
            title="从最近会话捞回已完成但尚未同步的结果"
          >
            {recovering ? "捞回中…" : "📥 捞回上次结果"}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-xs"
            onClick={() => void onUndo()}
            disabled={!canUndo || undoing || sending || recovering || resetting}
            title="撤销上一次 AI 对练习队列的改动"
          >
            {undoing ? "撤销中…" : "↩ 撤销上次队列改动"}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-xs"
            onClick={() => void onResetSession()}
            disabled={resetting || recovering || undoing}
            title="清空对话并重置 AI 会话上下文"
          >
            {resetting ? "重置中…" : "重置会话"}
          </button>
        </div>
      </div>

      <div className="chat-messages">
        {chatHistory.length === 0 ? (
          <div className="chat-empty">
            <div className="chat-empty-icon" aria-hidden="true">
              📸
            </div>
            <h3>贴入任意粤语教材/对话截图，自动生成练习队列</h3>
            <p>
              在下方输入框直接按 <kbd>Ctrl+V</kbd> 粘贴截图（支持多张）或拖入图片，AI
              会自动忽略手写批注、按原顺序提取粤语例句并写入中间练习队列。
            </p>
            {!isReachable && (
              <div className="chat-empty-actions">
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => void handleCopyPrompt()}
                >
                  📋 复制识图提示词
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={onOpenImportModal}
                >
                  📋 打开粘贴导入
                </button>
              </div>
            )}
          </div>
        ) : (
          chatHistory.map((turn) => (
            <div className="chat-turn" key={turn.id}>
              <div className="chat-bubble chat-bubble-user">
                {turn.images.length > 0 && (
                  <div className="chat-turn-images">
                    {turn.images.map((img) => (
                      <a
                        key={img.filename}
                        href={img.url}
                        target="_blank"
                        rel="noreferrer"
                        className="chat-image-link"
                        title={img.original_name || img.filename}
                      >
                        <img
                          src={img.url}
                          alt={img.original_name || "学习截图"}
                          loading="lazy"
                        />
                      </a>
                    ))}
                  </div>
                )}
                {turn.user_message && (
                  <div className="chat-bubble-text">{turn.user_message}</div>
                )}
                <div className="chat-bubble-time">
                  {formatShortTime(turn.created_at)}
                </div>
              </div>

              <div className="chat-bubble chat-bubble-assistant">
                <div className="chat-op-row">
                  <span
                    className={`op-badge ${
                      turn.mutated
                        ? turn.undone
                          ? "op-badge-undone"
                          : "op-badge-mutated"
                        : "op-badge-reply"
                    }`}
                  >
                    {formatOpBadge(turn)}
                  </span>
                  {turn.undone && <span className="op-undone-tag">已撤销</span>}
                </div>
                <div className="chat-bubble-text">{turn.reply}</div>
                {turn.applied_summary && (
                  <div className="chat-applied-summary">{turn.applied_summary}</div>
                )}
              </div>
            </div>
          ))
        )}

        {sending && (
          <div
            className="chat-bubble chat-bubble-assistant chat-progress-banner"
            role="status"
            aria-live="polite"
          >
            <div className="chat-progress-head">
              <span className="spinner" aria-hidden="true" />
              <span className="chat-progress-title">
                AI 正在识图整理… 已耗时{" "}
                {formatElapsedSeconds(chatProgress?.elapsedSec ?? 0)}
              </span>
            </div>
            {(chatProgress?.status === "queued" ||
              (chatProgress && chatProgress.toolCallsCount > 0) ||
              chatProgress?.hasReasoning) && (
              <div className="chat-progress-meta">
                {chatProgress.status === "queued" && (
                  <span className="chat-progress-badge">排队等待中</span>
                )}
                {chatProgress.toolCallsCount > 0 && (
                  <span className="chat-progress-badge">
                    已核对 {chatProgress.toolCallsCount} 次细节
                  </span>
                )}
                {chatProgress.hasReasoning && (
                  <span className="chat-progress-badge">深度思考中</span>
                )}
              </div>
            )}
            {chatProgress?.preview && (
              <div className="chat-progress-preview">{chatProgress.preview}</div>
            )}
            <div className="chat-progress-note">
              （后台异步处理中，刷新页面也能自动续接）
            </div>
          </div>
        )}
        <div ref={scrollEndRef} />
      </div>

      {errorMessage && (
        <div className="inline-alert inline-alert-error" role="alert">
          <div className="inline-alert-body">
            <span>{errorMessage}</span>
            {!isReachable && (
              <button
                type="button"
                className="link-btn"
                onClick={onOpenImportModal}
              >
                改用粘贴导入
              </button>
            )}
          </div>
          <button
            type="button"
            className="icon-close"
            aria-label="关闭错误提示"
            onClick={onClearError}
          >
            ×
          </button>
        </div>
      )}

      <div className="chat-composer-wrap">
        <div className="quick-chips" aria-label="快捷指令">
          {QUICK_PROMPTS.map((chip) => (
            <button
              key={chip}
              type="button"
              className="chip-btn"
              onClick={() => handleQuickPrompt(chip)}
              disabled={sending}
            >
              {chip}
            </button>
          ))}
        </div>

        {pendingImages.length > 0 && (
          <div className="pending-thumbs" aria-label="待发送截图预览">
            {pendingImages.map((img) => (
              <div className="pending-thumb" key={img.id}>
                <img src={img.previewUrl} alt={img.file.name} />
                <button
                  type="button"
                  className="thumb-remove"
                  aria-label={`移除图片 ${img.file.name}`}
                  onClick={() => removePendingImage(img.id)}
                  disabled={sending}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}

        <label className="fresh-context-toggle">
          <input
            type="checkbox"
            checked={freshContextOnImage}
            onChange={(e) => setFreshContextOnImage(e.target.checked)}
            disabled={sending}
          />
          <span>✨ 贴图自动开新上下文（防历史大图拖慢，推荐）</span>
        </label>

        <div className="composer-box">
          <textarea
            ref={textareaRef}
            className="composer-input"
            rows={3}
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="直接 Ctrl+V 贴学习截图，或输入指令（如：把第3句改成简体并拆分斜杠）…"
            disabled={sending}
          />
          <div className="composer-toolbar">
            <div className="composer-left-tools">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                multiple
                className="sr-only"
                onChange={(e) => {
                  if (e.target.files?.length) {
                    addImageFiles(e.target.files);
                  }
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => fileInputRef.current?.click()}
                disabled={sending}
              >
                📷 贴图/上传截图
              </button>
              {pendingImages.length > 0 && (
                <span className="pending-count">
                  已附 {pendingImages.length} 张图
                </span>
              )}
            </div>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => void handleSubmit()}
              disabled={sending || (!message.trim() && pendingImages.length === 0)}
            >
              {sending ? "解析中…" : "发送给 AI"}
            </button>
          </div>
        </div>
      </div>

      {isDragging && (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-overlay-card">松开鼠标，将截图添加到对话</div>
        </div>
      )}
    </section>
  );
};
