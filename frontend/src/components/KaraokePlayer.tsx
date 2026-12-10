import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { JobDetail, SegmentTiming } from "../types";
import {
  computeCharSweepPercent,
  computeFollowAlongProgress,
  findSegmentIndexAt,
  formatBytes,
  formatMs,
  getSpeedShortLabel,
  resolveSegmentChars,
} from "../utils/karaoke";

export interface KaraokePlayerProps {
  job: JobDetail | null;
  selectedCount: number;
  isPreviewStale?: boolean;
  generating: boolean;
  exportingMp4: boolean;
  openingFolder?: boolean;
  ffmpegAvailable: boolean;
  onGenerate: () => Promise<void>;
  onExportMp4: (jobId: string) => Promise<void>;
  onOpenFolder?: (jobId: string, filename?: string) => Promise<void>;
}

const MIN_FONT_SCALE = 0.78;
const MAX_FONT_SCALE = 1.48;
const WECHAT_LIMIT_BYTES = 10 * 1024 * 1024;

export const KaraokePlayer: React.FC<KaraokePlayerProps> = ({
  job,
  selectedCount,
  isPreviewStale = false,
  generating,
  exportingMp4,
  openingFolder = false,
  ffmpegAvailable,
  onGenerate,
  onExportMp4,
  onOpenFolder,
}) => {
  const segments: SegmentTiming[] = useMemo(
    () => job?.timeline?.segments ?? [],
    [job],
  );
  const totalMs = useMemo(() => {
    if (!job?.timeline) return 0;
    if (job.timeline.total_duration_ms > 0) return job.timeline.total_duration_ms;
    const last = segments[segments.length - 1];
    return last ? Math.max(last.end_ms, last.gap_end_ms) : 0;
  }, [job, segments]);

  const [activeSegIdx, setActiveSegIdx] = useState<number>(0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [singleLoop, setSingleLoop] = useState<boolean>(false);
  const [fontScale, setFontScale] = useState<number>(1.0);
  const [curMs, setCurMs] = useState<number>(0);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const rafIdRef = useRef<number | null>(null);
  const charElRefs = useRef<Array<HTMLElement | null>>([]);
  const followBoxRef = useRef<HTMLDivElement | null>(null);
  const followLabelRef = useRef<HTMLDivElement | null>(null);
  const followFillRef = useRef<HTMLDivElement | null>(null);
  const timeCurRef = useRef<HTMLSpanElement | null>(null);
  const scrubberRef = useRef<HTMLInputElement | null>(null);

  const activeSegIdxRef = useRef<number>(0);
  const singleLoopRef = useRef<boolean>(false);
  const segmentsRef = useRef<SegmentTiming[]>(segments);

  useEffect(() => {
    activeSegIdxRef.current = activeSegIdx;
  }, [activeSegIdx]);

  useEffect(() => {
    singleLoopRef.current = singleLoop;
  }, [singleLoop]);

  useEffect(() => {
    segmentsRef.current = segments;
  }, [segments]);

  const mp3Meta = job?.files?.["merged.mp3"];
  const htmlMeta = job?.files?.["karaoke.html"];
  const mp4Meta = job?.files?.["wechat_karaoke.mp4"];

  const activeSegment =
    segments.length > 0 && activeSegIdx >= 0 && activeSegIdx < segments.length
      ? segments[activeSegIdx]
      : null;

  const activeChars = useMemo(
    () => (activeSegment ? resolveSegmentChars(activeSegment) : []),
    [activeSegment],
  );

  const paintVisualsAt = useCallback(
    (nowMs: number, segIdxOverride?: number) => {
      const segs = segmentsRef.current;
      const idx =
        segIdxOverride !== undefined ? segIdxOverride : activeSegIdxRef.current;

      if (timeCurRef.current) {
        timeCurRef.current.textContent = formatMs(nowMs);
      }
      if (scrubberRef.current) {
        const clamped = Math.max(0, Math.min(totalMs, Math.round(nowMs)));
        scrubberRef.current.value = String(clamped);
      }

      const seg = idx >= 0 && idx < segs.length ? segs[idx] : null;
      if (!seg) {
        return;
      }

      const chars = resolveSegmentChars(seg);
      for (let i = 0; i < chars.length; i += 1) {
        const node = charElRefs.current[i];
        if (!node) continue;
        const pct = computeCharSweepPercent(chars[i].start_ms, chars[i].end_ms, nowMs);
        node.style.setProperty("--p", `${pct.toFixed(1)}%`);
      }

      const follow = computeFollowAlongProgress(
        seg,
        nowMs,
        idx === segs.length - 1,
      );
      if (followBoxRef.current) {
        followBoxRef.current.classList.toggle("is-visible", follow.active);
      }
      if (followLabelRef.current && follow.active) {
        followLabelRef.current.textContent = `🗣️ 請跟讀… ${follow.remainSecText}`;
      }
      if (followFillRef.current) {
        followFillRef.current.style.transform = `scaleX(${
          follow.active ? follow.remainRatio.toFixed(4) : "0"
        })`;
      }
    },
    [totalMs],
  );

  const stopRaf = useCallback(() => {
    if (rafIdRef.current !== null) {
      window.cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  }, []);

  const tickFrame = useCallback(() => {
    const audio = audioRef.current;
    const segs = segmentsRef.current;
    if (!audio) {
      rafIdRef.current = null;
      return;
    }

    let nowMs = (audio.currentTime || 0) * 1000;

    if (segs.length > 0) {
      if (singleLoopRef.current && !audio.paused && activeSegIdxRef.current >= 0) {
        const loopSeg = segs[activeSegIdxRef.current];
        if (loopSeg) {
          const loopEnd = Math.max(loopSeg.end_ms, loopSeg.gap_end_ms);
          if (loopEnd > loopSeg.start_ms && nowMs >= loopEnd) {
            audio.currentTime = loopSeg.start_ms / 1000;
            nowMs = loopSeg.start_ms;
          }
        }
      }

      const nextIdx = findSegmentIndexAt(segs, Math.round(nowMs));
      if (nextIdx >= 0 && nextIdx !== activeSegIdxRef.current) {
        activeSegIdxRef.current = nextIdx;
        setActiveSegIdx(nextIdx);
      }
      paintVisualsAt(nowMs, activeSegIdxRef.current);
    }

    if (!audio.paused && !audio.ended) {
      rafIdRef.current = window.requestAnimationFrame(tickFrame);
    } else {
      rafIdRef.current = null;
      setCurMs(Math.round(nowMs));
    }
  }, [paintVisualsAt]);

  const startRaf = useCallback(() => {
    if (rafIdRef.current === null) {
      rafIdRef.current = window.requestAnimationFrame(tickFrame);
    }
  }, [tickFrame]);

  useEffect(() => {
    stopRaf();
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.currentTime = 0;
    }
    activeSegIdxRef.current = 0;
    setActiveSegIdx(0);
    setIsPlaying(false);
    setCurMs(0);
  }, [job?.job_id, stopRaf]);

  useEffect(() => {
    charElRefs.current.length = activeChars.length;
    const audio = audioRef.current;
    const nowMs = audio ? (audio.currentTime || 0) * 1000 : curMs;
    paintVisualsAt(nowMs, activeSegIdx);
  }, [activeSegIdx, activeChars, curMs, job?.job_id, paintVisualsAt]);

  useEffect(() => {
    return () => {
      stopRaf();
    };
  }, [stopRaf]);

  const jumpToSegment = useCallback(
    (idx: number, autoPlay: boolean) => {
      const segs = segmentsRef.current;
      const audio = audioRef.current;
      if (!segs.length || !audio) return;

      const clamped = Math.max(0, Math.min(segs.length - 1, idx));
      const targetSeg = segs[clamped];
      activeSegIdxRef.current = clamped;
      setActiveSegIdx(clamped);
      audio.currentTime = targetSeg.start_ms / 1000;
      setCurMs(targetSeg.start_ms);
      paintVisualsAt(targetSeg.start_ms, clamped);

      if (autoPlay) {
        audio
          .play()
          .then(() => {
            setIsPlaying(true);
            startRaf();
          })
          .catch(() => {
            setIsPlaying(false);
          });
      }
    },
    [paintVisualsAt, startRaf],
  );

  const handleTogglePlay = () => {
    const audio = audioRef.current;
    if (!audio || !mp3Meta) return;
    if (audio.paused || audio.ended) {
      audio
        .play()
        .then(() => {
          setIsPlaying(true);
          startRaf();
        })
        .catch(() => {
          setIsPlaying(false);
        });
    } else {
      audio.pause();
      setIsPlaying(false);
      stopRaf();
      const nowMs = Math.round((audio.currentTime || 0) * 1000);
      setCurMs(nowMs);
      paintVisualsAt(nowMs, activeSegIdxRef.current);
    }
  };

  const handlePrev = () => {
    const audio = audioRef.current;
    const target = activeSegIdx > 0 ? activeSegIdx - 1 : 0;
    jumpToSegment(target, Boolean(audio && !audio.paused));
  };

  const handleNext = () => {
    const audio = audioRef.current;
    const target =
      activeSegIdx + 1 < segments.length ? activeSegIdx + 1 : segments.length - 1;
    jumpToSegment(target, Boolean(audio && !audio.paused));
  };

  const handleScrub = (event: React.ChangeEvent<HTMLInputElement>) => {
    const audio = audioRef.current;
    const nextMs = Number(event.target.value);
    if (!audio || !Number.isFinite(nextMs)) return;

    audio.currentTime = nextMs / 1000;
    const nextIdx = findSegmentIndexAt(segmentsRef.current, Math.round(nextMs));
    if (nextIdx >= 0 && nextIdx !== activeSegIdxRef.current) {
      activeSegIdxRef.current = nextIdx;
      setActiveSegIdx(nextIdx);
    }
    setCurMs(Math.round(nextMs));
    paintVisualsAt(nextMs, nextIdx >= 0 ? nextIdx : activeSegIdxRef.current);
  };

  const handleAudioEnded = () => {
    const audio = audioRef.current;
    const segs = segmentsRef.current;
    if (
      audio &&
      singleLoopRef.current &&
      activeSegIdxRef.current >= 0 &&
      activeSegIdxRef.current < segs.length
    ) {
      const loopSeg = segs[activeSegIdxRef.current];
      const loopEnd = Math.max(loopSeg.end_ms, loopSeg.gap_end_ms);
      if (loopEnd > loopSeg.start_ms) {
        audio.currentTime = loopSeg.start_ms / 1000;
        paintVisualsAt(loopSeg.start_ms, activeSegIdxRef.current);
        audio
          .play()
          .then(() => {
            setIsPlaying(true);
            startRaf();
          })
          .catch(() => {
            setIsPlaying(false);
          });
        return;
      }
    }
    stopRaf();
    setIsPlaying(false);
    const endMs = audio ? Math.round((audio.currentTime || 0) * 1000) : totalMs;
    setCurMs(endMs);
    paintVisualsAt(endMs, activeSegIdxRef.current);
  };

  const adjustFontScale = (delta: number) => {
    setFontScale((prev) =>
      Math.max(MIN_FONT_SCALE, Math.min(MAX_FONT_SCALE, Number((prev + delta).toFixed(2)))),
    );
  };

  const mp4SizeBytes = job?.mp4_report?.size_bytes ?? mp4Meta?.size_bytes ?? 0;
  const mp4SizeMb = (mp4SizeBytes / (1024 * 1024)).toFixed(2);
  const mp4UnderWechatCap = mp4SizeBytes > 0 && mp4SizeBytes < WECHAT_LIMIT_BYTES;

  return (
    <section className="panel karaoke-panel" aria-label="合成导出与卡拉OK同步预览">
      <div className="synth-cta-card">
        <button
          type="button"
          className="btn-generate-hero"
          onClick={() => void onGenerate()}
          disabled={generating || selectedCount === 0}
        >
          {generating ? (
            <>
              <span className="spinner spinner-light" aria-hidden="true" />
              <span>正在合成合并语音与唱K时间轴…</span>
            </>
          ) : (
            <>
              <span className="hero-icon" aria-hidden="true">
                🎵
              </span>
              <span>一键生成合并语音 (.mp3)</span>
              <span className="hero-count-pill">{selectedCount} 句</span>
            </>
          )}
        </button>

        {job && isPreviewStale && (
          <div className="stale-preview-banner" role="alert">
            ⚠️ 当前队列或语速/声线已更新，下方仍是上一次生成的旧预览；请点击上方「一键生成合并语音」刷新。
          </div>
        )}

        {job && (
          <div className="export-bar" aria-label="练习包导出操作">
            {mp3Meta && (
              <a
                className="export-btn export-btn-mp3"
                href={mp3Meta.clean_download_url || mp3Meta.download_url}
                download={mp3Meta.download_filename || mp3Meta.filename}
              >
                <span className="export-btn-title">⬇ 合并语音 .mp3</span>
                <span className="export-btn-sub">{formatBytes(mp3Meta.size_bytes)}</span>
              </a>
            )}

            {htmlMeta && (
              <a
                className="export-btn export-btn-html"
                href={htmlMeta.clean_download_url || htmlMeta.download_url}
                download={htmlMeta.download_filename || htmlMeta.filename}
              >
                <span className="export-btn-title">⬇ 离线唱K网页 .html</span>
                <span className="export-btn-sub">{formatBytes(htmlMeta.size_bytes)}</span>
              </a>
            )}

            {mp4Meta ? (
              <a
                className="export-btn export-btn-mp4-ready"
                href={mp4Meta.clean_download_url || mp4Meta.download_url}
                download={mp4Meta.download_filename || mp4Meta.filename}
                title={
                  job.mp4_report
                    ? `${job.mp4_report.width}x${job.mp4_report.height} @ ${job.mp4_report.fps}fps · AAC ${job.mp4_report.audio_bitrate_kbps}kbps`
                    : "微信合规唱K视频"
                }
              >
                <span className="export-btn-title">⬇ 微信唱K .mp4</span>
                <span className="export-btn-sub">
                  {mp4SizeMb} MB · {mp4UnderWechatCap ? "<10MB 微信合规" : "已生成"}
                </span>
              </a>
            ) : (
              <button
                type="button"
                className="export-btn export-btn-mp4-trigger"
                onClick={() => void onExportMp4(job.job_id)}
                disabled={exportingMp4 || generating || !ffmpegAvailable}
                title={
                  ffmpegAvailable
                    ? "压制 9:16 竖屏卡拉OK视频，自动控制在 10MB 以内方便微信直传"
                    : "当前环境未检测到 ffmpeg"
                }
              >
                <span className="export-btn-title">
                  {exportingMp4
                    ? "⏳ 正在压制唱K视频…"
                    : "🎬 导出微信唱K视频 (.mp4 ≤10MB)"}
                </span>
                <span className="export-btn-sub">
                  {exportingMp4
                    ? "自适应压缩至 <10MB，请稍候"
                    : "9:16 竖屏 · 粤拼逐字扫色"}
                </span>
              </button>
            )}

            {onOpenFolder && (
              <button
                type="button"
                className="export-btn export-btn-folder"
                onClick={() =>
                  void onOpenFolder(
                    job.job_id,
                    mp4Meta ? "wechat_karaoke.mp4" : mp3Meta ? "merged.mp3" : undefined,
                  )
                }
                disabled={openingFolder}
                title="在本地文件管理器中直接定位文件，方便拖拽分享"
              >
                <span className="export-btn-title">
                  {openingFolder
                    ? "⏳ 正在打开文件夹…"
                    : "📂 在文件夹中打开（直接拖进微信）"}
                </span>
                <span className="export-btn-sub">
                  {mp4Meta
                    ? "自动高亮定位 .mp4 视频，免受浏览器改名影响"
                    : "自动高亮定位 .mp3 音频，直接拖拽发送"}
                </span>
              </button>
            )}
          </div>
        )}
      </div>

      <div
        className="karaoke-stage-shell"
        style={{ ["--k-scale" as string]: fontScale }}
      >
        <audio
          ref={audioRef}
          src={mp3Meta?.url || undefined}
          preload="auto"
          onPlay={() => {
            setIsPlaying(true);
            startRaf();
          }}
          onPause={() => {
            setIsPlaying(false);
            stopRaf();
            if (audioRef.current) {
              const nowMs = Math.round((audioRef.current.currentTime || 0) * 1000);
              setCurMs(nowMs);
              paintVisualsAt(nowMs, activeSegIdxRef.current);
            }
          }}
          onSeeked={() => {
            if (audioRef.current) {
              const nowMs = (audioRef.current.currentTime || 0) * 1000;
              const nextIdx = findSegmentIndexAt(segmentsRef.current, Math.round(nowMs));
              if (nextIdx >= 0 && nextIdx !== activeSegIdxRef.current) {
                activeSegIdxRef.current = nextIdx;
                setActiveSegIdx(nextIdx);
              }
              setCurMs(Math.round(nowMs));
              paintVisualsAt(nowMs, nextIdx >= 0 ? nextIdx : activeSegIdxRef.current);
            }
          }}
          onEnded={handleAudioEnded}
        />

        <div className="stage-topbar">
          <div className="stage-badges">
            {activeSegment ? (
              <span className="stage-badge stage-badge-gold">
                第 {activeSegment.repeat_index}/{activeSegment.repeat_total} 遍 ·{" "}
                {getSpeedShortLabel(activeSegment.speed)}
              </span>
            ) : (
              <span className="stage-badge">卡拉OK 同步舞台</span>
            )}
            {job?.title && <span className="stage-title-pill">{job.title}</span>}
          </div>

          <div className="stage-font-controls" aria-label="字幕字号缩放">
            <button
              type="button"
              className="stage-mini-btn"
              onClick={() => adjustFontScale(-0.1)}
              disabled={fontScale <= MIN_FONT_SCALE}
              title="缩小字幕"
            >
              A-
            </button>
            <button
              type="button"
              className="stage-mini-btn"
              onClick={() => adjustFontScale(0.1)}
              disabled={fontScale >= MAX_FONT_SCALE}
              title="放大字幕"
            >
              A+
            </button>
          </div>
        </div>

        <div className="stage-canvas">
          {!job || segments.length === 0 ? (
            <div className="stage-placeholder">
              <div className="stage-placeholder-glyph" aria-hidden="true">
                粵
              </div>
              <h3>等待生成粤语跟读卡拉OK</h3>
              <p>
                勾选中间队列例句并点击上方「一键生成合并语音 (.mp3)」，即可在此实时预览逐字金色扫色、粤拼注音与「請跟讀…」倒计时。
              </p>
            </div>
          ) : (
            <>
              <div className="karaoke-lyric-line" aria-live="polite">
                {activeChars.map((ch, idx) => {
                  const isSpace = ch.char.trim() === "";
                  return (
                    <ruby
                      key={`${activeSegment?.segment_index}-${idx}`}
                      className={isSpace ? "k-char k-char-space" : "k-char"}
                      ref={(el) => {
                        charElRefs.current[idx] = el;
                      }}
                    >
                      <span className="k-glyph">{ch.char}</span>
                      <rt>{ch.jyutping}</rt>
                    </ruby>
                  );
                })}
              </div>

              {activeSegment?.note && (
                <div className="stage-note-pill">{activeSegment.note}</div>
              )}

              <div
                ref={followBoxRef}
                className="stage-follow-box"
                aria-live="polite"
              >
                <div ref={followLabelRef} className="stage-follow-label">
                  🗣️ 請跟讀…
                </div>
                <div className="stage-follow-track">
                  <div ref={followFillRef} className="stage-follow-fill" />
                </div>
              </div>
            </>
          )}
        </div>

        <div className="stage-controls">
          <div className="stage-scrubber-row">
            <span ref={timeCurRef} className="stage-time">
              {formatMs(curMs)}
            </span>
            <input
              ref={scrubberRef}
              type="range"
              className="stage-range"
              min={0}
              max={Math.max(1, totalMs)}
              defaultValue={0}
              disabled={!job || totalMs === 0}
              onChange={handleScrub}
              aria-label="音频播放进度"
            />
            <span className="stage-time">{formatMs(totalMs)}</span>
          </div>

          <div className="stage-btn-row">
            <button
              type="button"
              className="stage-ctrl-btn"
              onClick={handlePrev}
              disabled={!job || segments.length === 0}
              title="上一句"
            >
              ⏮ 上一句
            </button>
            <button
              type="button"
              className="stage-ctrl-btn stage-ctrl-play"
              onClick={handleTogglePlay}
              disabled={!job || !mp3Meta}
            >
              {isPlaying ? "⏸ 暂停" : "▶ 播放"}
            </button>
            <button
              type="button"
              className="stage-ctrl-btn"
              onClick={handleNext}
              disabled={!job || segments.length === 0}
              title="下一句"
            >
              下一句 ⏭
            </button>
            <button
              type="button"
              className={`stage-ctrl-btn stage-ctrl-loop ${singleLoop ? "active" : ""}`}
              aria-pressed={singleLoop}
              onClick={() => setSingleLoop((prev) => !prev)}
              disabled={!job || segments.length === 0}
              title="反复循环播放当前这一句（含跟读留白）"
            >
              🔁 单句循环
            </button>
          </div>
        </div>

        {segments.length > 0 && (
          <div className="stage-jump-panel">
            <div className="stage-jump-header">
              <span>段落目录 · 点击直跳</span>
              <span>
                {activeSegIdx + 1} / {segments.length} 段
              </span>
            </div>
            <div className="stage-jump-list" role="list">
              {segments.map((seg, idx) => {
                const isCurrent = idx === activeSegIdx;
                return (
                  <button
                    key={`${seg.item_id}-${seg.repeat_index}-${seg.segment_index}`}
                    type="button"
                    role="listitem"
                    className={`stage-jump-item ${isCurrent ? "is-current" : ""}`}
                    onClick={() => jumpToSegment(idx, true)}
                  >
                    <div className="jump-item-left">
                      <span className="jump-item-num">#{idx + 1}</span>
                      <div className="jump-item-texts">
                        <div className="jump-item-main">{seg.display_text}</div>
                        {seg.note && <div className="jump-item-note">{seg.note}</div>}
                      </div>
                    </div>
                    <div className="jump-item-right">
                      <span className="jump-repeat-tag">
                        {seg.repeat_index}/{seg.repeat_total}
                      </span>
                      <span className="jump-time-tag">{formatMs(seg.start_ms)}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </section>
  );
};
