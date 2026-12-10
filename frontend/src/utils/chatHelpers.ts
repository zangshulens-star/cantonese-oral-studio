/**
 * Helpers for async AI vision chat submission, elapsed timer formatting, and fresh-context gating.
 */

import type { VisionProbeStatus } from "../types";

export const DEFAULT_OFFLINE_EXTRACTION_PROMPT = `请帮我从我发送的粤语学习图片/教材截图中，按从上到下、逐行逐页的原始顺序提取全部印刷体粤语例句（忽略手写批注和涂鸦）。
要求：
1. 拆分含斜杠 \`/\` 的双句（如「唔好急，慢慢嚟！/咪急，慢慢嚟！」或「呢/嗰杯凍檸茶幾好飲。」）为独立条目；
2. 括号内如有异体字或普通话注音（如「噉(咁)」），在 \`tts_text\` 中给出自然连贯的粤语朗读文本（无须改写则填 \`null\`）；
3. 为每句附上简明普通话释义 \`note\`；
4. 仅输出如下 JSON 代码块（可直接粘贴导入 Cantonese Oral Studio）：

\`\`\`cantonese-queue-ops
{
  "action": "replace_queue",
  "items": [
    {
      "display_text": "粵語例句原文",
      "tts_text": null,
      "note": "简明普通话释义",
      "source_word": "关键词（选填）"
    }
  ]
}
\`\`\``;

/**
 * Only start a fresh visual session when the toggle is enabled AND images are attached,
 * keeping pure-text follow-ups inside the active conversation session.
 */
export function shouldUseFreshSession(
  freshContextOnImage: boolean,
  imageCount: number,
): boolean {
  return Boolean(freshContextOnImage) && Number.isFinite(imageCount) && imageCount > 0;
}

/**
 * Compute non-negative integer elapsed seconds since an ISO-8601 submission timestamp.
 */
export function computeElapsedSeconds(
  submittedAtIso: string | null | undefined,
  nowMs: number = Date.now(),
): number {
  if (!submittedAtIso || !submittedAtIso.trim()) {
    return 0;
  }
  const parsed = Date.parse(submittedAtIso);
  if (Number.isNaN(parsed) || !Number.isFinite(nowMs)) {
    return 0;
  }
  return Math.max(0, Math.floor((nowMs - parsed) / 1000));
}

/**
 * Return true when a vision provider is ready for direct chat/image submissions
 * (either live-connected or configured OpenAI-compatible).
 */
export function isVisionProviderReady(
  status: VisionProbeStatus | null | undefined,
): boolean {
  if (!status || status.provider === "offline") {
    return false;
  }
  if (status.status === "connected" || status.status === "configured") {
    return true;
  }
  if (
    status.status === "misconfigured" ||
    status.status === "unreachable" ||
    status.status === "error" ||
    status.status === "offline"
  ) {
    return false;
  }
  return status.reachable === true || status.configured === true;
}

/**
 * Format the header status pill label for the active vision provider.
 */
export function formatVisionProviderPill(
  status: VisionProbeStatus | null | undefined,
): string {
  if (!status || !isVisionProviderReady(status)) {
    return "离线模式 · 支持粘贴导入";
  }
  if (status.provider === "openai_compatible") {
    return "OpenAI 兼容 API · 已配置";
  }
  if (status.provider === "kimi_local") {
    return "本地 Kimi Loopback · 已连接";
  }
  return "离线模式 · 支持粘贴导入";
}

/**
 * Format elapsed seconds cleanly for the live chat progress banner (e.g., "0s", "42s", "125s").
 */
export function formatElapsedSeconds(elapsedSec: number): string {
  const safe = Number.isFinite(elapsedSec) ? Math.max(0, Math.floor(elapsedSec)) : 0;
  return `${safe}s`;
}
