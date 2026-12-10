import type {
  CharTiming,
  JobDetail,
  PolicyConfig,
  QueueItem,
  SegmentTiming,
  SpeedTier,
} from "../types";

export interface FollowAlongProgress {
  active: boolean;
  remainMs: number;
  remainSecText: string;
  remainRatio: number;
}

const SPEED_DISPLAY_LABELS: Record<SpeedTier, string> = {
  slow: "慢速",
  medium: "中速",
  normal: "常速",
};

export function findSegmentIndexAt(
  segments: ReadonlyArray<Pick<SegmentTiming, "start_ms" | "end_ms" | "gap_end_ms">>,
  ms: number,
): number {
  if (segments.length === 0) {
    return -1;
  }
  const safeMs = Number.isFinite(ms) ? ms : 0;

  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    const upper = Math.max(seg.end_ms, seg.gap_end_ms);
    const isLast = i === segments.length - 1;
    const nextStart = isLast ? Number.POSITIVE_INFINITY : segments[i + 1].start_ms;
    const boundedUpper = isLast ? upper : Math.min(upper, nextStart);

    if (
      safeMs >= seg.start_ms &&
      (isLast ? safeMs <= boundedUpper : safeMs < boundedUpper)
    ) {
      return i;
    }
  }

  for (let i = segments.length - 1; i >= 0; i -= 1) {
    if (safeMs >= segments[i].start_ms) {
      return i;
    }
  }

  return 0;
}

export function computeCharSweepPercent(
  startMs: number,
  endMs: number,
  curMs: number,
): number {
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs) || !Number.isFinite(curMs)) {
    return 0;
  }
  const safeEnd = Math.max(startMs, endMs);

  if (curMs <= startMs) {
    return 0;
  }
  if (safeEnd === startMs) {
    return curMs > startMs ? 100 : 0;
  }
  if (curMs >= safeEnd) {
    return 100;
  }

  const ratio = ((curMs - startMs) / (safeEnd - startMs)) * 100;
  return Math.max(0, Math.min(100, ratio));
}

export function computeFollowAlongProgress(
  seg: Pick<SegmentTiming, "end_ms" | "gap_end_ms">,
  curMs: number,
  isLastSegment: boolean,
): FollowAlongProgress {
  const safeCur = Number.isFinite(curMs) ? curMs : 0;
  const hasGap = seg.gap_end_ms > seg.end_ms;
  const withinGap =
    hasGap &&
    safeCur >= seg.end_ms &&
    (isLastSegment ? safeCur <= seg.gap_end_ms : safeCur < seg.gap_end_ms);

  if (!withinGap) {
    return {
      active: false,
      remainMs: 0,
      remainSecText: "0.0s",
      remainRatio: 0,
    };
  }

  const gapSpan = Math.max(1, seg.gap_end_ms - seg.end_ms);
  const remainMs = Math.max(0, seg.gap_end_ms - safeCur);
  const remainRatio = Math.max(0, Math.min(1, remainMs / gapSpan));
  const remainSecText = `${(remainMs / 1000).toFixed(1)}s`;

  return {
    active: true,
    remainMs,
    remainSecText,
    remainRatio,
  };
}

export function resolveSegmentChars(seg: SegmentTiming): CharTiming[] {
  if (Array.isArray(seg.chars) && seg.chars.length > 0) {
    return seg.chars;
  }
  const glyphs = Array.from(seg.display_text || "");
  if (glyphs.length === 0) {
    return [];
  }
  const span = Math.max(0, seg.end_ms - seg.start_ms);
  return glyphs.map((char, idx) => {
    const start_ms = seg.start_ms + Math.round((span * idx) / glyphs.length);
    const end_ms = seg.start_ms + Math.round((span * (idx + 1)) / glyphs.length);
    return {
      char,
      jyutping: "",
      start_ms,
      end_ms: Math.max(start_ms, end_ms),
      is_word: !/^\s$/.test(char),
    };
  });
}

export function formatMs(ms: number): string {
  const safe = Number.isFinite(ms) ? Math.max(0, ms) : 0;
  const totalSec = Math.floor(safe / 1000);
  const minutes = Math.floor(totalSec / 60);
  const seconds = totalSec % 60;
  return `${minutes}:${String(seconds).padStart(2, "0")}`;
}

export function formatBytes(bytes: number): string {
  const safe = Number.isFinite(bytes) ? Math.max(0, bytes) : 0;
  if (safe < 1024) {
    return `${Math.round(safe)} B`;
  }
  if (safe < 1024 * 1024) {
    return `${(safe / 1024).toFixed(0)} KB`;
  }
  return `${(safe / (1024 * 1024)).toFixed(2)} MB`;
}

export function getSpeedShortLabel(speed: SpeedTier): string {
  return SPEED_DISPLAY_LABELS[speed] ?? speed;
}

export function extractHostPort(baseUrl: string): string {
  try {
    const parsed = new URL(baseUrl);
    return parsed.host || baseUrl;
  } catch {
    return baseUrl.replace(/^https?:\/\//i, "");
  }
}

function extractTimelineItemSignature(
  segments: ReadonlyArray<SegmentTiming>,
): Array<{
  display_text: string;
  tts_text: string;
  note: string;
  speed: SpeedTier;
  repeats: number;
}> {
  const result: Array<{
    display_text: string;
    tts_text: string;
    note: string;
    speed: SpeedTier;
    repeats: number;
  }> = [];
  for (let i = 0; i < segments.length; i += 1) {
    const seg = segments[i];
    const prev = i > 0 ? segments[i - 1] : null;
    const isRepeatOfPrev =
      prev !== null &&
      seg.item_id === prev.item_id &&
      seg.repeat_index > prev.repeat_index;
    if (!isRepeatOfPrev) {
      result.push({
        display_text: seg.display_text,
        tts_text: seg.tts_text,
        note: seg.note,
        speed: seg.speed,
        repeats: seg.repeat_total,
      });
    }
  }
  return result;
}

export function isJobStaleForQueue(
  job: JobDetail | null,
  queue: ReadonlyArray<QueueItem>,
  policy: PolicyConfig,
): boolean {
  if (!job) {
    return false;
  }

  const timeline = job.timeline;
  if (!timeline) {
    return true;
  }

  if (
    timeline.voice !== policy.voice ||
    timeline.speed !== policy.speed ||
    timeline.repeats !== policy.repeats
  ) {
    return true;
  }

  if (
    job.policy &&
    (job.policy.repeat_gap_mode !== policy.repeat_gap_mode ||
      job.policy.sentence_gap_ms !== policy.sentence_gap_ms ||
      (job.policy.title ?? "").trim() !== (policy.title ?? "").trim())
  ) {
    return true;
  }

  const selectedItems = queue.filter((item) => item.selected);
  const jobItems = extractTimelineItemSignature(timeline.segments ?? []);

  if (selectedItems.length !== jobItems.length) {
    return true;
  }

  for (let i = 0; i < selectedItems.length; i += 1) {
    const qItem = selectedItems[i];
    const jItem = jobItems[i];
    const effSpeed = qItem.speed_override ?? policy.speed;
    const effRepeats = qItem.repeat_override ?? policy.repeats;
    const trimmedTtsOverride = qItem.tts_text?.trim() ?? "";
    const ttsOverrideMismatch =
      trimmedTtsOverride.length > 0 && trimmedTtsOverride !== jItem.tts_text;
    if (
      qItem.display_text !== jItem.display_text ||
      qItem.note !== jItem.note ||
      ttsOverrideMismatch ||
      effSpeed !== jItem.speed ||
      effRepeats !== jItem.repeats
    ) {
      return true;
    }
  }

  return false;
}
