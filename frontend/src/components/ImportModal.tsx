import React, { useState } from "react";
import { DEFAULT_OFFLINE_EXTRACTION_PROMPT } from "../utils/chatHelpers";

export interface ImportModalProps {
  open: boolean;
  importing: boolean;
  extractionPrompt?: string;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "error") => void;
  onImport: (params: {
    raw_text: string;
    mode: "replace" | "append";
    split_slashes: boolean;
  }) => Promise<boolean>;
}

const SAMPLE_PLACEHOLDER = `支持每行一句、用 | 分隔普通话释义，或直接粘贴网页 AI 返回的 JSON 代码块：
早晨！今日天氣好好，不如去飲茶吖？ | 早上好！今天天气很好，不如去喝茶吧？
唔好急，慢慢嚟！/咪急，慢慢嚟！ | 别着急，慢慢来！
呢間茶餐廳嘅菠蘿油好正呀！ | 这家茶餐厅的菠萝油很棒呀！`;

export const ImportModal: React.FC<ImportModalProps> = ({
  open,
  importing,
  extractionPrompt,
  onClose,
  onNotify,
  onImport,
}) => {
  const [rawText, setRawText] = useState("");
  const [mode, setMode] = useState<"append" | "replace">("append");
  const [splitSlashes, setSplitSlashes] = useState(true);
  const [localError, setLocalError] = useState<string | null>(null);
  const [copiedPrompt, setCopiedPrompt] = useState(false);

  if (!open) {
    return null;
  }

  const handleCopyPrompt = async () => {
    const promptText = extractionPrompt || DEFAULT_OFFLINE_EXTRACTION_PROMPT;
    try {
      await navigator.clipboard.writeText(promptText);
      setCopiedPrompt(true);
      onNotify("已复制识图提示词！把截图和提示词发给 ChatGPT / Gemini / Kimi 网页版，再将返回的 JSON 粘贴到下方即可。");
      window.setTimeout(() => setCopiedPrompt(false), 2400);
    } catch {
      onNotify("剪贴板写入受限，请检查浏览器权限后重试。", "error");
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!rawText.trim()) {
      setLocalError("请先粘贴例句文本或 JSON 数据。");
      return;
    }
    setLocalError(null);
    const ok = await onImport({
      raw_text: rawText,
      mode,
      split_slashes: splitSlashes,
    });
    if (ok) {
      setRawText("");
      onClose();
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="import-modal-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !importing) onClose();
      }}
    >
      <div className="modal-card">
        <div className="modal-header">
          <div>
            <h2 id="import-modal-title">粘贴导入例句（零 API 离线可用）</h2>
            <p className="modal-subtitle">
              支持简体/繁体混用、纯文本逐行粘贴、`粤语 | 释义` 格式，或网页 AI 生成的 JSON 代码块。
            </p>
          </div>
          <button
            type="button"
            className="icon-close"
            aria-label="关闭导入弹窗"
            onClick={onClose}
            disabled={importing}
          >
            ×
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="modal-body">
          <div className="offline-prompt-bar">
            <span>
              💡 没有配置视觉 API？先复制专用提示词丢进 ChatGPT / Gemini / Kimi 网页版识图，再将返回的 JSON 粘贴到下方：
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={() => void handleCopyPrompt()}
              disabled={importing}
            >
              {copiedPrompt ? "✓ 已复制提示词" : "📋 复制识图提示词"}
            </button>
          </div>

          <textarea
            className="modal-textarea"
            rows={9}
            value={rawText}
            onChange={(e) => setRawText(e.target.value)}
            placeholder={SAMPLE_PLACEHOLDER}
            disabled={importing}
            autoFocus
          />

          <div className="modal-options-row">
            <div className="segmented-control" role="group" aria-label="导入模式">
              <button
                type="button"
                className={`seg-btn ${mode === "append" ? "active" : ""}`}
                onClick={() => setMode("append")}
                disabled={importing}
              >
                追加到队列末尾
              </button>
              <button
                type="button"
                className={`seg-btn ${mode === "replace" ? "active" : ""}`}
                onClick={() => setMode("replace")}
                disabled={importing}
              >
                替换当前队列
              </button>
            </div>

            <label className="checkbox-inline">
              <input
                type="checkbox"
                checked={splitSlashes}
                onChange={(e) => setSplitSlashes(e.target.checked)}
                disabled={importing}
              />
              <span>自动拆分斜杠 `/` 双句</span>
            </label>
          </div>

          {localError && (
            <div className="inline-alert inline-alert-error" role="alert">
              <span>{localError}</span>
            </div>
          )}

          <div className="modal-footer">
            <button
              type="button"
              className="btn btn-secondary"
              onClick={onClose}
              disabled={importing}
            >
              取消
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={importing || !rawText.trim()}
            >
              {importing ? "解析导入中…" : "确认导入队列"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
