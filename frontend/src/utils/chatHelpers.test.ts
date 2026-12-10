import { describe, expect, it } from "vitest";
import {
  DEFAULT_OFFLINE_EXTRACTION_PROMPT,
  computeElapsedSeconds,
  formatElapsedSeconds,
  formatVisionProviderPill,
  isVisionProviderReady,
  shouldUseFreshSession,
} from "./chatHelpers";

describe("shouldUseFreshSession", () => {
  it("enables fresh session only when toggle is checked AND at least one image is attached", () => {
    expect(shouldUseFreshSession(true, 1)).toBe(true);
    expect(shouldUseFreshSession(true, 3)).toBe(true);
    expect(shouldUseFreshSession(true, 0)).toBe(false);
    expect(shouldUseFreshSession(true, -1)).toBe(false);
    expect(shouldUseFreshSession(false, 2)).toBe(false);
    expect(shouldUseFreshSession(false, 0)).toBe(false);
  });
});

describe("computeElapsedSeconds & formatElapsedSeconds", () => {
  it("computes non-negative elapsed seconds from ISO timestamps", () => {
    const startIso = "2026-06-01T14:00:00.000Z";
    const startMs = Date.parse(startIso);
    expect(computeElapsedSeconds(startIso, startMs + 42_900)).toBe(42);
    expect(computeElapsedSeconds(startIso, startMs + 125_000)).toBe(125);
    expect(computeElapsedSeconds(startIso, startMs - 5_000)).toBe(0);
    expect(computeElapsedSeconds(null, startMs)).toBe(0);
    expect(computeElapsedSeconds("", startMs)).toBe(0);
    expect(computeElapsedSeconds("not-a-date", startMs)).toBe(0);
  });

  it("formats elapsed seconds cleanly as XXs", () => {
    expect(formatElapsedSeconds(0)).toBe("0s");
    expect(formatElapsedSeconds(18.9)).toBe("18s");
    expect(formatElapsedSeconds(245)).toBe("245s");
    expect(formatElapsedSeconds(-10)).toBe("0s");
    expect(formatElapsedSeconds(Number.NaN)).toBe("0s");
  });

  it("includes structured cantonese-queue-ops instructions in offline extraction prompt", () => {
    expect(DEFAULT_OFFLINE_EXTRACTION_PROMPT).toContain("cantonese-queue-ops");
    expect(DEFAULT_OFFLINE_EXTRACTION_PROMPT).toContain("display_text");
  });
});

describe("isVisionProviderReady & formatVisionProviderPill", () => {
  it("treats configured OpenAI-compatible provider as ready even without network reachability", () => {
    const status = {
      provider: "openai_compatible" as const,
      status: "configured" as const,
      configured: true,
      reachable: false,
      model: "gpt-4o-mini",
    };
    expect(isVisionProviderReady(status)).toBe(true);
    expect(formatVisionProviderPill(status)).toBe("OpenAI 兼容 API · 已配置");
  });

  it("treats configured=true without explicit status as ready", () => {
    const status = {
      provider: "openai_compatible" as const,
      configured: true,
      reachable: false,
    };
    expect(isVisionProviderReady(status)).toBe(true);
    expect(formatVisionProviderPill(status)).toBe("OpenAI 兼容 API · 已配置");
  });

  it("treats connected kimi_local as ready and unreachable/offline as not ready", () => {
    expect(
      isVisionProviderReady({
        provider: "kimi_local",
        status: "connected",
        configured: true,
        reachable: true,
      }),
    ).toBe(true);
    expect(
      formatVisionProviderPill({
        provider: "kimi_local",
        status: "connected",
        configured: true,
        reachable: true,
      }),
    ).toBe("本地 Kimi Loopback · 已连接");
    expect(
      isVisionProviderReady({
        provider: "offline",
        status: "offline",
        configured: false,
        reachable: false,
      }),
    ).toBe(false);
    expect(
      isVisionProviderReady({
        provider: "kimi_local",
        status: "unreachable",
        configured: false,
        reachable: false,
      }),
    ).toBe(false);
  });
});
