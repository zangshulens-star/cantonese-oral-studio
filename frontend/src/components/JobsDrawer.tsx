import React from "react";
import type { JobRecord } from "../types";
import { formatBytes, formatMs, getSpeedShortLabel } from "../utils/karaoke";

export interface JobsDrawerProps {
  open: boolean;
  jobs: JobRecord[];
  activeJobId: string | null;
  loading: boolean;
  onClose: () => void;
  onRefresh: () => Promise<void>;
  onSelectJob: (jobId: string) => Promise<void>;
}

function formatDateTime(iso: string): string {
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    return dt.toLocaleString([], {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

export const JobsDrawer: React.FC<JobsDrawerProps> = ({
  open,
  jobs,
  activeJobId,
  loading,
  onClose,
  onRefresh,
  onSelectJob,
}) => {
  if (!open) {
    return null;
  }

  return (
    <div
      className="drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="历史跟读练习包"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <aside className="drawer-panel">
        <div className="drawer-header">
          <div>
            <h2>历史练习包</h2>
            <p className="modal-subtitle">点击任意历史记录即可重新载入唱K预览与下载</p>
          </div>
          <div className="drawer-header-actions">
            <button
              type="button"
              className="btn btn-ghost btn-xs"
              onClick={() => void onRefresh()}
              disabled={loading}
            >
              {loading ? "刷新中…" : "刷新"}
            </button>
            <button
              type="button"
              className="icon-close"
              aria-label="关闭历史抽屉"
              onClick={onClose}
            >
              ×
            </button>
          </div>
        </div>

        <div className="drawer-body">
          {jobs.length === 0 ? (
            <div className="drawer-empty">
              <p>暂无已生成的练习包。</p>
              <p>在主界面点击「一键生成合并语音 (.mp3)」后，会自动保存在这里。</p>
            </div>
          ) : (
            <div className="jobs-list">
              {jobs.map((job) => {
                const isActive = job.job_id === activeJobId;
                const mp3 = job.files["merged.mp3"];
                const html = job.files["karaoke.html"];
                const mp4 = job.files["wechat_karaoke.mp4"];

                return (
                  <button
                    key={job.job_id}
                    type="button"
                    className={`job-card ${isActive ? "is-active" : ""}`}
                    onClick={() => {
                      void onSelectJob(job.job_id);
                      onClose();
                    }}
                  >
                    <div className="job-card-head">
                      <span className="job-card-title">
                        {job.title || `练习包 ${job.job_id}`}
                      </span>
                      <span className="job-card-date">
                        {formatDateTime(job.created_at)}
                      </span>
                    </div>

                    <div className="job-card-meta">
                      <span>{job.item_count} 句</span>
                      <span>·</span>
                      <span>{formatMs(job.total_duration_ms)}</span>
                      <span>·</span>
                      <span>
                        {getSpeedShortLabel(job.policy.speed)} × {job.policy.repeats}遍
                      </span>
                    </div>

                    <div className="job-artifact-pills">
                      {mp3 && (
                        <span className="artifact-pill">
                          MP3 {formatBytes(mp3.size_bytes)}
                        </span>
                      )}
                      {html && (
                        <span className="artifact-pill">
                          HTML {formatBytes(html.size_bytes)}
                        </span>
                      )}
                      {mp4 && (
                        <span className="artifact-pill artifact-pill-mp4">
                          MP4 {formatBytes(mp4.size_bytes)}
                        </span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </aside>
    </div>
  );
};
