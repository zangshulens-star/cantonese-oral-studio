import { describe, expect, it } from "vitest";
import {
  computeCharSweepPercent,
  computeFollowAlongProgress,
  extractHostPort,
  findSegmentIndexAt,
  formatBytes,
  formatMs,
  isJobStaleForQueue,
  resolveSegmentChars,
} from "./karaoke";
import type { JobDetail, PolicyConfig, QueueItem, SegmentTiming } from "../types";

function makeSegment(
  index: number,
  start_ms: number,
  end_ms: number,
  gap_end_ms: number,
): SegmentTiming {
  return {
    segment_index: index,
    item_id: `item-${index}`,
    display_text: `句${index}`,
    tts_text: `句${index}`,
    note: "",
    speed: "slow",
    repeat_index: 1,
    repeat_total: 2,
    start_ms,
    end_ms,
    gap_end_ms,
    chars: [],
  };
}

describe("findSegmentIndexAt", () => {
  const segments = [
    makeSegment(0, 0, 1200, 2400),
    makeSegment(1, 2400, 3800, 5000),
    makeSegment(2, 5000, 6200, 7400),
  ];

  it("returns -1 for empty segment list", () => {
    expect(findSegmentIndexAt([], 0)).toBe(-1);
    expect(findSegmentIndexAt([], 1500)).toBe(-1);
  });

  it("never traps on previous segment when seeking to exact next start_ms", () => {
    expect(findSegmentIndexAt(segments, 0)).toBe(0);
    expect(findSegmentIndexAt(segments, 2399)).toBe(0);
    expect(findSegmentIndexAt(segments, 2400)).toBe(1);
    expect(findSegmentIndexAt(segments, 4999)).toBe(1);
    expect(findSegmentIndexAt(segments, 5000)).toBe(2);
  });

  it("includes upper bound on the last segment", () => {
    expect(findSegmentIndexAt(segments, 7400)).toBe(2);
    expect(findSegmentIndexAt(segments, 9000)).toBe(2);
  });

  it("handles ms before first segment start and inter-segment gaps cleanly", () => {
    const gapped = [
      makeSegment(0, 200, 1000, 1500),
      makeSegment(1, 2000, 3000, 3500),
    ];
    expect(findSegmentIndexAt(gapped, 0)).toBe(0);
    expect(findSegmentIndexAt(gapped, -50)).toBe(0);
    expect(findSegmentIndexAt(gapped, 1750)).toBe(0);
    expect(findSegmentIndexAt(gapped, 2000)).toBe(1);
  });
});

describe("computeCharSweepPercent", () => {
  it("guards start === end && cur === 0 so idle playback stays 0%", () => {
    expect(computeCharSweepPercent(0, 0, 0)).toBe(0);
    expect(computeCharSweepPercent(500, 500, 500)).toBe(0);
    expect(computeCharSweepPercent(500, 500, 499)).toBe(0);
    expect(computeCharSweepPercent(500, 500, 501)).toBe(100);
  });

  it("interpolates linearly within span and clamps boundaries", () => {
    expect(computeCharSweepPercent(1000, 1400, 900)).toBe(0);
    expect(computeCharSweepPercent(1000, 1400, 1000)).toBe(0);
    expect(computeCharSweepPercent(1000, 1400, 1100)).toBe(25);
    expect(computeCharSweepPercent(1000, 1400, 1200)).toBe(50);
    expect(computeCharSweepPercent(1000, 1400, 1400)).toBe(100);
    expect(computeCharSweepPercent(1000, 1400, 1800)).toBe(100);
  });

  it("handles inverted or NaN bounds safely", () => {
    expect(computeCharSweepPercent(1000, 800, 1000)).toBe(0);
    expect(computeCharSweepPercent(1000, 800, 1001)).toBe(100);
    expect(computeCharSweepPercent(Number.NaN, 1000, 500)).toBe(0);
  });
});

describe("computeFollowAlongProgress", () => {
  const seg = makeSegment(0, 0, 1000, 2500);

  it("is inactive before end_ms or when no follow gap exists", () => {
    expect(computeFollowAlongProgress(seg, 500, false).active).toBe(false);
    expect(computeFollowAlongProgress(makeSegment(0, 0, 1000, 1000), 1000, true).active).toBe(
      false,
    );
  });

  it("computes remaining countdown ratio and text during gap", () => {
    const startGap = computeFollowAlongProgress(seg, 1000, false);
    expect(startGap.active).toBe(true);
    expect(startGap.remainMs).toBe(1500);
    expect(startGap.remainRatio).toBeCloseTo(1, 5);
    expect(startGap.remainSecText).toBe("1.5s");

    const midGap = computeFollowAlongProgress(seg, 1750, false);
    expect(midGap.active).toBe(true);
    expect(midGap.remainMs).toBe(750);
    expect(midGap.remainRatio).toBeCloseTo(0.5, 5);
    expect(midGap.remainSecText).toBe("0.8s");
  });

  it("uses half-open gap_end_ms for non-last segments and inclusive for last segment", () => {
    expect(computeFollowAlongProgress(seg, 2500, false).active).toBe(false);
    const lastAtEnd = computeFollowAlongProgress(seg, 2500, true);
    expect(lastAtEnd.active).toBe(true);
    expect(lastAtEnd.remainMs).toBe(0);
    expect(lastAtEnd.remainRatio).toBe(0);
  });
});

describe("resolveSegmentChars & formatters", () => {
  it("falls back to evenly split characters when segment.chars is empty", () => {
    const seg = makeSegment(0, 100, 500, 1000);
    const chars = resolveSegmentChars(seg);
    expect(chars).toHaveLength(2);
    expect(chars[0].char).toBe("句");
    expect(chars[0].start_ms).toBe(100);
    expect(chars[0].end_ms).toBe(300);
    expect(chars[1].start_ms).toBe(300);
    expect(chars[1].end_ms).toBe(500);
  });

  it("formats milliseconds cleanly as M:SS", () => {
    expect(formatMs(-100)).toBe("0:00");
    expect(formatMs(0)).toBe("0:00");
    expect(formatMs(999)).toBe("0:00");
    expect(formatMs(5000)).toBe("0:05");
    expect(formatMs(65400)).toBe("1:05");
    expect(formatMs(600000)).toBe("10:00");
  });

  it("formats byte sizes and extracts host:port", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(2048)).toBe("2 KB");
    expect(formatBytes(1_572_864)).toBe("1.50 MB");
    expect(extractHostPort("http://127.0.0.1:11434/v1")).toBe("127.0.0.1:11434");
  });
});

function makeQueueItem(
  id: string,
  display_text: string,
  overrides: Partial<QueueItem> = {},
): QueueItem {
  return {
    id,
    display_text,
    tts_text: null,
    note: "",
    source_word: "",
    selected: true,
    speed_override: null,
    repeat_override: null,
    chars: [],
    ...overrides,
  };
}

function makeJobForQueue(
  items: QueueItem[],
  policy: PolicyConfig,
): JobDetail {
  const selected = items.filter((it) => it.selected);
  const segments: SegmentTiming[] = [];
  let segIdx = 0;
  let cursor = 0;
  for (const item of selected) {
    const repeats = item.repeat_override ?? policy.repeats;
    const speed = item.speed_override ?? policy.speed;
    for (let rep = 1; rep <= repeats; rep += 1) {
      segments.push({
        segment_index: segIdx,
        item_id: item.id,
        display_text: item.display_text,
        tts_text: item.tts_text ?? item.display_text,
        note: item.note,
        speed,
        repeat_index: rep,
        repeat_total: repeats,
        start_ms: cursor,
        end_ms: cursor + 1000,
        gap_end_ms: cursor + 2000,
        chars: [],
      });
      segIdx += 1;
      cursor += 2000;
    }
  }
  return {
    job_id: "job_test_1",
    created_at: "2026-06-01T16:00:00Z",
    title: policy.title,
    item_count: selected.length,
    total_duration_ms: cursor,
    policy: { ...policy },
    files: {},
    mp4_report: null,
    timeline: {
      version: 1,
      title: policy.title,
      voice: policy.voice,
      speed: policy.speed,
      repeats: policy.repeats,
      total_duration_ms: cursor,
      segments,
    },
  };
}

describe("isJobStaleForQueue", () => {
  const basePolicy: PolicyConfig = {
    voice: "zh-HK-HiuMaanNeural",
    speed: "slow",
    repeats: 2,
    repeat_gap_mode: "auto",
    sentence_gap_ms: 1200,
    title: "Lesson 1",
  };

  const baseQueue: QueueItem[] = [
    makeQueueItem("q1", "早晨！今日天氣好好，不如去飲茶吖？"),
    makeQueueItem("q2", "唔選呢句", { selected: false }),
    makeQueueItem("q3", "你今日开会要唔要 OT 呀？"),
  ];

  it("returns false when no job is loaded", () => {
    expect(isJobStaleForQueue(null, baseQueue, basePolicy)).toBe(false);
  });

  it("returns false when job matches active selected queue and policy", () => {
    const job = makeJobForQueue(baseQueue, basePolicy);
    expect(isJobStaleForQueue(job, baseQueue, basePolicy)).toBe(false);
    const editedUnselected = baseQueue.map((it) =>
      it.id === "q2" ? { ...it, display_text: "仍然未選" } : it,
    );
    expect(isJobStaleForQueue(job, editedUnselected, basePolicy)).toBe(false);
  });

  it("returns true when selected queue order is reversed or text changes", () => {
    const job = makeJobForQueue(baseQueue, basePolicy);
    expect(isJobStaleForQueue(job, [...baseQueue].reverse(), basePolicy)).toBe(true);

    const textEdited = baseQueue.map((it) =>
      it.id === "q1" ? { ...it, display_text: "唔使唔該，慢慢行！" } : it,
    );
    expect(isJobStaleForQueue(job, textEdited, basePolicy)).toBe(true);

    const selectionChanged = baseQueue.map((it) =>
      it.id === "q2" ? { ...it, selected: true } : it,
    );
    expect(isJobStaleForQueue(job, selectionChanged, basePolicy)).toBe(true);
    expect(isJobStaleForQueue(job, [], basePolicy)).toBe(true);
  });

  it("returns true when policy or per-item overrides change", () => {
    const job = makeJobForQueue(baseQueue, basePolicy);
    expect(
      isJobStaleForQueue(job, baseQueue, { ...basePolicy, voice: "zh-HK-WanLungNeural" }),
    ).toBe(true);
    expect(
      isJobStaleForQueue(job, baseQueue, { ...basePolicy, speed: "normal" }),
    ).toBe(true);
    expect(
      isJobStaleForQueue(job, baseQueue, { ...basePolicy, repeats: 3 }),
    ).toBe(true);
    expect(
      isJobStaleForQueue(job, baseQueue, { ...basePolicy, repeat_gap_mode: "long" }),
    ).toBe(true);

    const speedOverridden = baseQueue.map((it) =>
      it.id === "q1" ? { ...it, speed_override: "normal" as const } : it,
    );
    expect(isJobStaleForQueue(job, speedOverridden, basePolicy)).toBe(true);
  });

  it("detects note, tts_text, title, and sentence_gap_ms changes without false positives for null tts_text", () => {
    const parenQueue: QueueItem[] = [
      makeQueueItem("q1", "噉(咁)，我哋聽日再傾啦！", { tts_text: null, note: "那我们明天再聊吧！" }),
      makeQueueItem("q3", "你今日开会要唔要 OT 呀？", { tts_text: null, note: "今天开会要不要加班？" }),
    ];
    const job = makeJobForQueue(parenQueue, basePolicy);
    job.timeline.segments.forEach((seg) => {
      if (seg.item_id === "q1") {
        seg.tts_text = "咁，我哋聽日再傾啦！";
      }
    });

    expect(isJobStaleForQueue(job, parenQueue, basePolicy)).toBe(false);

    const matchingOverride = parenQueue.map((it) =>
      it.id === "q1" ? { ...it, tts_text: "  咁，我哋聽日再傾啦！  " } : it,
    );
    expect(isJobStaleForQueue(job, matchingOverride, basePolicy)).toBe(false);

    const editedOverride = parenQueue.map((it) =>
      it.id === "q1" ? { ...it, tts_text: "咁我哋聽日傾啦！" } : it,
    );
    expect(isJobStaleForQueue(job, editedOverride, basePolicy)).toBe(true);

    const noteEdited = parenQueue.map((it) =>
      it.id === "q1" ? { ...it, note: "新普通话释义" } : it,
    );
    expect(isJobStaleForQueue(job, noteEdited, basePolicy)).toBe(true);

    expect(
      isJobStaleForQueue(job, parenQueue, { ...basePolicy, title: "  Lesson 1  " }),
    ).toBe(false);
    expect(
      isJobStaleForQueue(job, parenQueue, { ...basePolicy, title: "Lesson 2" }),
    ).toBe(true);
    expect(
      isJobStaleForQueue(job, parenQueue, { ...basePolicy, sentence_gap_ms: 1800 }),
    ).toBe(true);
  });
});
