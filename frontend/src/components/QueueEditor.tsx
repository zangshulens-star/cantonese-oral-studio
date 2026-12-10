import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { PolicyConfig, QueueItem } from "../types";
import { resolveTtsExpanded } from "../utils/saveCoordinator";

export interface QueueEditorProps {
  queue: QueueItem[];
  policy: PolicyConfig;
  busyAction: string | null;
  onQueueLocalChange: (nextQueue: QueueItem[], immediate?: boolean) => void;
  onDisplayTextEdit: (itemId: string, newDisplayText: string) => void;
  onConvertScript: (script: "simplified" | "traditional", targetIds: string[] | null) => Promise<void>;
  onSplitSlashes: (targetIds: string[] | null) => Promise<void>;
  onLoadSample: () => Promise<void>;
  onOpenImportModal: () => void;
  onNotify: (message: string, tone?: "info" | "error") => void;
}

function makeBlankItem(): QueueItem {
  return {
    id: `local_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
    display_text: "",
    tts_text: null,
    note: "",
    source_word: "",
    selected: true,
    speed_override: null,
    repeat_override: null,
    chars: [],
  };
}

export const QueueEditor: React.FC<QueueEditorProps> = ({
  queue,
  policy,
  busyAction,
  onQueueLocalChange,
  onDisplayTextEdit,
  onConvertScript,
  onSplitSlashes,
  onLoadSample,
  onOpenImportModal,
  onNotify,
}) => {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [auditionLoadingId, setAuditionLoadingId] = useState<string | null>(null);
  const [auditionPlayingId, setAuditionPlayingId] = useState<string | null>(null);
  const auditionAudioRef = useRef<HTMLAudioElement | null>(null);
  const auditionReqSeqRef = useRef<number>(0);

  const selectedCount = useMemo(
    () => queue.filter((item) => item.selected).length,
    [queue],
  );

  const stopAudition = useCallback(() => {
    auditionReqSeqRef.current += 1;
    if (auditionAudioRef.current) {
      const prevAudio = auditionAudioRef.current;
      prevAudio.onended = null;
      prevAudio.onerror = null;
      prevAudio.pause();
      prevAudio.currentTime = 0;
      prevAudio.src = "";
      auditionAudioRef.current = null;
    }
    setAuditionPlayingId(null);
    setAuditionLoadingId(null);
  }, []);

  useEffect(() => {
    return () => {
      stopAudition();
    };
  }, [stopAudition]);

  const handleAudition = async (item: QueueItem) => {
    if (auditionPlayingId === item.id) {
      stopAudition();
      return;
    }
    if (!item.display_text.trim()) {
      onNotify("请先输入粤语句子再试听", "error");
      return;
    }

    stopAudition();
    const reqSeq = ++auditionReqSeqRef.current;
    setAuditionLoadingId(item.id);
    try {
      const res = await api.auditionLine({
        display_text: item.display_text,
        tts_text: item.tts_text,
        voice: policy.voice,
        speed: item.speed_override ?? policy.speed,
      });
      if (reqSeq !== auditionReqSeqRef.current) {
        return;
      }

      const audio = new Audio(`data:${res.media_type};base64,${res.audio_base64}`);
      auditionAudioRef.current = audio;
      audio.onended = () => {
        if (reqSeq === auditionReqSeqRef.current && auditionAudioRef.current === audio) {
          setAuditionPlayingId(null);
        }
      };
      audio.onerror = () => {
        if (reqSeq === auditionReqSeqRef.current && auditionAudioRef.current === audio) {
          setAuditionPlayingId(null);
          onNotify("试听音频播放失败", "error");
        }
      };
      setAuditionPlayingId(item.id);
      await audio.play();
      if (reqSeq !== auditionReqSeqRef.current) {
        audio.onended = null;
        audio.onerror = null;
        audio.pause();
        audio.src = "";
      }
    } catch (err) {
      if (reqSeq !== auditionReqSeqRef.current) {
        return;
      }
      setAuditionPlayingId(null);
      const msg = err instanceof Error ? err.message : "单句试听失败";
      onNotify(msg, "error");
    } finally {
      if (reqSeq === auditionReqSeqRef.current) {
        setAuditionLoadingId(null);
      }
    }
  };

  const handleSelectAll = () => {
    onQueueLocalChange(
      queue.map((item) => ({ ...item, selected: true })),
      true,
    );
  };

  const handleInvertSelect = () => {
    onQueueLocalChange(
      queue.map((item) => ({ ...item, selected: !item.selected })),
      true,
    );
  };

  const handleSelectFirst15 = () => {
    onQueueLocalChange(
      queue.map((item, idx) => ({ ...item, selected: idx < 15 })),
      true,
    );
  };

  const handleAddRow = () => {
    const fresh = makeBlankItem();
    setExpandedIds((prev) => ({ ...prev, [fresh.id]: true }));
    onQueueLocalChange([...queue, fresh], false);
  };

  const handleMove = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= queue.length) return;
    const copy = [...queue];
    const [moved] = copy.splice(index, 1);
    copy.splice(target, 0, moved);
    onQueueLocalChange(copy, true);
  };

  const handleDelete = (itemId: string) => {
    if (auditionPlayingId === itemId || auditionLoadingId === itemId) {
      stopAudition();
    }
    onQueueLocalChange(
      queue.filter((item) => item.id !== itemId),
      true,
    );
  };

  const handleReverseOrder = () => {
    if (queue.length < 2) return;
    onQueueLocalChange([...queue].reverse(), true);
    onNotify("已反转队列顺序");
  };

  const handleClearQueue = () => {
    if (queue.length === 0) return;
    stopAudition();
    setExpandedIds({});
    onQueueLocalChange([], true);
    onNotify("已清空练习队列");
  };

  const handlePatchItem = (
    itemId: string,
    patch: Partial<QueueItem>,
    immediate = false,
  ) => {
    onQueueLocalChange(
      queue.map((item) => (item.id === itemId ? { ...item, ...patch } : item)),
      immediate,
    );
  };

  const getSelectedTargetIds = (): string[] | null => {
    const selectedIds = queue.filter((i) => i.selected).map((i) => i.id);
    if (selectedIds.length === 0 || selectedIds.length === queue.length) {
      return null;
    }
    return selectedIds;
  };

  const toggleExpanded = (itemId: string, currentlyExpanded: boolean) => {
    setExpandedIds((prev) => ({ ...prev, [itemId]: !currentlyExpanded }));
  };

  const pinExpanded = (itemId: string) => {
    setExpandedIds((prev) => (prev[itemId] === true ? prev : { ...prev, [itemId]: true }));
  };

  const isBusy = busyAction !== null;

  return (
    <div className="queue-shell">
      <div className="queue-toolbar">
        <div className="queue-toolbar-row">
          <div className="selection-group">
            <span className="selection-counter">
              已选 <strong>{selectedCount}</strong> / {queue.length} 句
            </span>
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={handleSelectAll}
              disabled={queue.length === 0 || isBusy}
            >
              全选
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={handleInvertSelect}
              disabled={queue.length === 0 || isBusy}
            >
              反选
            </button>
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={handleSelectFirst15}
              disabled={queue.length === 0 || isBusy}
            >
              前 15 句
            </button>
          </div>

          <div className="transform-group">
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={() => void onConvertScript("simplified", getSelectedTargetIds())}
              disabled={queue.length === 0 || isBusy}
              title="将已选例句（或全部例句）转为简体中文"
            >
              {busyAction === "convert-simplified" ? "转换中…" : "转简体"}
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={() => void onConvertScript("traditional", getSelectedTargetIds())}
              disabled={queue.length === 0 || isBusy}
              title="将已选例句（或全部例句）转为香港繁体"
            >
              {busyAction === "convert-traditional" ? "转换中…" : "转繁体"}
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-xs"
              onClick={() => void onSplitSlashes(getSelectedTargetIds())}
              disabled={queue.length === 0 || isBusy}
              title="将含斜杠 / 的双句拆分为独立练习项"
            >
              {busyAction === "split" ? "拆分中…" : "拆分 / 双句"}
            </button>
          </div>
        </div>

        <div className="queue-toolbar-row queue-toolbar-actions">
          <button
            type="button"
            className="btn btn-accent-soft btn-xs"
            onClick={handleAddRow}
            disabled={isBusy}
          >
            + 新增例句
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={() => void onLoadSample()}
            disabled={isBusy}
          >
            {busyAction === "sample" ? "载入中…" : "📚 载入示例语料"}
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={onOpenImportModal}
            disabled={isBusy}
          >
            📋 粘贴导入
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-xs"
            onClick={handleReverseOrder}
            disabled={queue.length < 2 || isBusy}
            title="将当前队列整体首尾反转并立即保存"
          >
            ⇅ 反转顺序
          </button>
          <button
            type="button"
            className="btn btn-danger-soft btn-xs"
            onClick={handleClearQueue}
            disabled={queue.length === 0 || isBusy}
            title="一键清空当前队列中全部例句"
          >
            🧹 清空
          </button>
          <span className="mixed-script-hint">
            支持简繁混用 · 粤拼实时标注
          </span>
        </div>
      </div>

      <div className="queue-list" role="list" aria-label="粤语跟读队列">
        {queue.length === 0 ? (
          <div className="queue-empty">
            <h3>练习队列还是空的</h3>
            <p>
              可以在左侧贴入学习截图让 AI 自动提取，或点击上方「载入示例语料」「粘贴导入」「+ 新增例句」立即开始。
            </p>
            <div className="queue-empty-actions">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => void onLoadSample()}
                disabled={isBusy}
              >
                📚 一键载入示例体验
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={onOpenImportModal}
                disabled={isBusy}
              >
                📋 粘贴文本 / JSON 导入
              </button>
            </div>
          </div>
        ) : (
          queue.map((item, idx) => {
            const isExpanded = resolveTtsExpanded(expandedIds, item.id, item.tts_text);
            const isAuditionLoading = auditionLoadingId === item.id;
            const isAuditionPlaying = auditionPlayingId === item.id;

            return (
              <article
                key={item.id}
                role="listitem"
                className={`queue-card ${item.selected ? "is-selected" : "is-unselected"}`}
              >
                <div className="queue-card-top">
                  <label className="queue-check-wrap" title="勾选纳入合并生成">
                    <input
                      type="checkbox"
                      checked={item.selected}
                      onChange={(e) =>
                        handlePatchItem(item.id, { selected: e.target.checked }, true)
                      }
                    />
                    <span className="queue-index">#{idx + 1}</span>
                  </label>

                  <input
                    type="text"
                    className="queue-text-input"
                    value={item.display_text}
                    onChange={(e) => onDisplayTextEdit(item.id, e.target.value)}
                    placeholder="输入粤语例句（支持简体/繁体混用，如：你今日开会要唔要 OT 呀？）"
                    aria-label={`第 ${idx + 1} 句粤语内容`}
                  />

                  <div className="queue-card-actions">
                    <button
                      type="button"
                      className={`icon-btn ${isAuditionPlaying ? "is-playing" : ""}`}
                      onClick={() => void handleAudition(item)}
                      disabled={isAuditionLoading}
                      title={isAuditionPlaying ? "停止试听" : "单句粤语试听"}
                      aria-label={`试听第 ${idx + 1} 句`}
                    >
                      {isAuditionLoading ? "…" : isAuditionPlaying ? "⏹" : "🔊"}
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => handleMove(idx, -1)}
                      disabled={idx === 0}
                      title="上移"
                      aria-label={`上移第 ${idx + 1} 句`}
                    >
                      ↑
                    </button>
                    <button
                      type="button"
                      className="icon-btn"
                      onClick={() => handleMove(idx, 1)}
                      disabled={idx === queue.length - 1}
                      title="下移"
                      aria-label={`下移第 ${idx + 1} 句`}
                    >
                      ↓
                    </button>
                    <button
                      type="button"
                      className="icon-btn icon-btn-danger"
                      onClick={() => handleDelete(item.id)}
                      title="删除此句"
                      aria-label={`删除第 ${idx + 1} 句`}
                    >
                      🗑
                    </button>
                  </div>
                </div>

                {item.chars.length > 0 && (
                  <div className="queue-ruby-strip" aria-label="粤拼实时预览">
                    {item.chars.map((ch, cIdx) => (
                      <ruby className="q-ruby" key={`${item.id}-${cIdx}`}>
                        <span className="q-glyph">{ch.char}</span>
                        <rt>{ch.jyutping}</rt>
                      </ruby>
                    ))}
                  </div>
                )}

                <div className="queue-meta-row">
                  <input
                    type="text"
                    className="queue-note-input"
                    value={item.note}
                    onChange={(e) =>
                      handlePatchItem(item.id, { note: e.target.value }, false)
                    }
                    placeholder="普通话释义 / 助记（可选，将显示在卡拉OK下方）"
                    aria-label={`第 ${idx + 1} 句普通话释义`}
                  />
                  {item.source_word && (
                    <span className="source-word-tag" title="关键词">
                      {item.source_word}
                    </span>
                  )}
                  <button
                    type="button"
                    className={`btn btn-ghost btn-xs tts-toggle-btn ${
                      isExpanded ? "active" : ""
                    }`}
                    onClick={() => toggleExpanded(item.id, isExpanded)}
                  >
                    {isExpanded ? "收起读音" : "读音微调"}
                  </button>
                </div>

                {isExpanded && (
                  <div className="queue-tts-row">
                    <label className="tts-label" htmlFor={`tts-${item.id}`}>
                      读音微调 (TTS)
                    </label>
                    <input
                      id={`tts-${item.id}`}
                      type="text"
                      className="queue-tts-input"
                      value={item.tts_text ?? ""}
                      onFocus={() => pinExpanded(item.id)}
                      onChange={(e) => {
                        pinExpanded(item.id);
                        const val = e.target.value;
                        handlePatchItem(
                          item.id,
                          { tts_text: val.trim() ? val : null },
                          false,
                        );
                      }}
                      placeholder="留空则自动清理括号变体后按上句朗读（用于修正多音字/口语读法）"
                    />
                  </div>
                )}
              </article>
            );
          })
        )}
      </div>
    </div>
  );
};
