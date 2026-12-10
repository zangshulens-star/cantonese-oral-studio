import React from "react";
import type { PolicyConfig, RepeatGapMode, SpeedTier, VoiceId } from "../types";

export interface PolicyBarProps {
  policy: PolicyConfig;
  saving: boolean;
  onChange: (next: PolicyConfig, immediate?: boolean) => void;
}

const SPEED_OPTIONS: ReadonlyArray<{ id: SpeedTier; label: string }> = [
  { id: "slow", label: "慢速 -25%" },
  { id: "medium", label: "中速 -10%" },
  { id: "normal", label: "常速 0%" },
];

const GAP_OPTIONS: ReadonlyArray<{ id: RepeatGapMode; label: string }> = [
  { id: "none", label: "无" },
  { id: "short", label: "短 1.2s" },
  { id: "auto", label: "自适应" },
  { id: "long", label: "长 2.5s" },
];

const VOICE_OPTIONS: ReadonlyArray<{ id: VoiceId; label: string }> = [
  { id: "zh-HK-HiuMaanNeural", label: "曉曼 女声" },
  { id: "zh-HK-WanLungNeural", label: "雲龍 男声" },
  { id: "zh-HK-HiuGaaiNeural", label: "曉佳 女声" },
];

const REPEAT_COUNTS: ReadonlyArray<number> = [1, 2, 3, 4, 5];

export const PolicyBar: React.FC<PolicyBarProps> = ({
  policy,
  saving,
  onChange,
}) => {
  const update = (patch: Partial<PolicyConfig>, immediate = true) => {
    onChange({ ...policy, ...patch }, immediate);
  };

  return (
    <div className="policy-card" aria-label="语速与跟读策略配置">
      <div className="policy-top-row">
        <div className="policy-title-input-wrap">
          <label className="field-label" htmlFor="daily-title-input">
            练习标题
          </label>
          <input
            id="daily-title-input"
            type="text"
            className="text-input title-input"
            value={policy.title}
            onChange={(e) => update({ title: e.target.value }, false)}
            placeholder="例如：第 1 课 日常对话跟读（选填）"
          />
        </div>

        <div className="policy-voice-wrap">
          <label className="field-label" htmlFor="voice-select">
            粤语声线
          </label>
          <select
            id="voice-select"
            className="select-input"
            value={policy.voice}
            onChange={(e) => update({ voice: e.target.value as VoiceId }, true)}
          >
            {VOICE_OPTIONS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="policy-save-indicator" aria-live="polite">
          {saving ? "保存策略中…" : "策略已同步"}
        </div>
      </div>

      <div className="policy-controls-grid">
        <div className="policy-group">
          <span className="field-label">三档语速</span>
          <div className="segmented-control" role="group" aria-label="三档语速">
            {SPEED_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`seg-btn ${policy.speed === opt.id ? "active" : ""}`}
                aria-pressed={policy.speed === opt.id}
                onClick={() => update({ speed: opt.id }, true)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        <div className="policy-group">
          <span className="field-label">每句重复</span>
          <div className="segmented-control repeat-control" role="group" aria-label="每句重复次数">
            {REPEAT_COUNTS.map((cnt) => (
              <button
                key={cnt}
                type="button"
                className={`seg-btn seg-btn-compact ${policy.repeats === cnt ? "active" : ""}`}
                aria-pressed={policy.repeats === cnt}
                onClick={() => update({ repeats: cnt }, true)}
              >
                {cnt}次
              </button>
            ))}
          </div>
        </div>

        <div className="policy-group">
          <span className="field-label">跟读留白</span>
          <div className="segmented-control" role="group" aria-label="跟读留白时长">
            {GAP_OPTIONS.map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`seg-btn ${policy.repeat_gap_mode === opt.id ? "active" : ""}`}
                aria-pressed={policy.repeat_gap_mode === opt.id}
                onClick={() => update({ repeat_gap_mode: opt.id }, true)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
};
