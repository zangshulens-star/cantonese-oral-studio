import type {
  AnnotateResponse,
  AuditionResponse,
  ChatRecoverResponse,
  ChatResponse,
  ChatStatusResponse,
  ChatSubmitResponse,
  ChatUndoResponse,
  HealthResponse,
  ImportQueueResponse,
  JobDetail,
  JobRecord,
  JobsListResponse,
  OpenFolderResponse,
  PolicyConfig,
  QueueItem,
  QueueResponse,
  SessionResetResponse,
  SpeedTier,
  SplitSlashesResponse,
  VoiceId,
  WorkspaceResponse,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const contentType = response.headers.get("content-type") || "";
  let parsed: unknown = null;

  if (contentType.includes("application/json")) {
    try {
      parsed = await response.json();
    } catch {
      parsed = null;
    }
  } else {
    try {
      parsed = await response.text();
    } catch {
      parsed = null;
    }
  }

  if (!response.ok) {
    let detail = `请求失败 (HTTP ${response.status})`;
    if (
      parsed &&
      typeof parsed === "object" &&
      "detail" in parsed &&
      typeof (parsed as { detail: unknown }).detail === "string"
    ) {
      detail = (parsed as { detail: string }).detail;
    } else if (typeof parsed === "string" && parsed.trim()) {
      detail = parsed.trim().slice(0, 240);
    }
    throw new ApiError(response.status, detail);
  }

  return parsed as T;
}

function jsonInit(method: string, body?: unknown): RequestInit {
  const init: RequestInit = {
    method,
    headers: {
      "Content-Type": "application/json",
    },
  };
  if (body !== undefined) {
    init.body = JSON.stringify(body);
  }
  return init;
}

export const api = {
  getHealth(): Promise<HealthResponse> {
    return requestJson<HealthResponse>("/api/health");
  },

  getWorkspace(): Promise<WorkspaceResponse> {
    return requestJson<WorkspaceResponse>("/api/workspace");
  },

  putPolicy(policy: PolicyConfig): Promise<PolicyConfig> {
    return requestJson<PolicyConfig>("/api/policy", jsonInit("PUT", policy));
  },

  putQueue(queue: QueueItem[]): Promise<QueueResponse> {
    return requestJson<QueueResponse>("/api/queue", jsonInit("PUT", { queue }));
  },

  annotateText(
    displayText: string,
    ttsText?: string | null,
  ): Promise<AnnotateResponse> {
    return requestJson<AnnotateResponse>(
      "/api/queue/annotate",
      jsonInit("POST", {
        display_text: displayText,
        tts_text: ttsText ?? null,
      }),
    );
  },

  convertScript(
    script: "simplified" | "traditional",
    itemIds?: string[] | null,
  ): Promise<QueueResponse> {
    return requestJson<QueueResponse>(
      "/api/queue/convert",
      jsonInit("POST", {
        script,
        item_ids: itemIds ?? null,
      }),
    );
  },

  splitSlashes(itemIds?: string[] | null): Promise<SplitSlashesResponse> {
    return requestJson<SplitSlashesResponse>(
      "/api/queue/split-slashes",
      jsonInit("POST", {
        item_ids: itemIds ?? null,
      }),
    );
  },

  importQueue(params: {
    raw_text: string;
    mode: "replace" | "append";
    split_slashes: boolean;
  }): Promise<ImportQueueResponse> {
    return requestJson<ImportQueueResponse>(
      "/api/queue/import",
      jsonInit("POST", params),
    );
  },

  loadSample(mode: "replace" | "append" = "replace"): Promise<QueueResponse> {
    return requestJson<QueueResponse>(
      "/api/queue/load-sample",
      jsonInit("POST", { mode }),
    );
  },

  sendChat(
    message: string,
    images: File[],
    freshSession = false,
  ): Promise<ChatResponse> {
    const form = new FormData();
    form.append("message", message);
    if (freshSession) {
      form.append("fresh_session", "true");
    }
    for (const file of images) {
      form.append("images", file, file.name || "screenshot.png");
    }
    return requestJson<ChatResponse>("/api/chat", {
      method: "POST",
      body: form,
    });
  },

  submitChat(
    message: string,
    images: File[],
    freshSession = false,
  ): Promise<ChatSubmitResponse> {
    const form = new FormData();
    form.append("message", message);
    form.append("fresh_session", freshSession ? "true" : "false");
    for (const file of images) {
      form.append("images", file, file.name || "screenshot.png");
    }
    return requestJson<ChatSubmitResponse>("/api/chat/submit", {
      method: "POST",
      body: form,
    });
  },

  getChatStatus(
    promptId: string,
    sessionId?: string | null,
  ): Promise<ChatStatusResponse> {
    const query = sessionId
      ? `?session_id=${encodeURIComponent(sessionId)}`
      : "";
    return requestJson<ChatStatusResponse>(
      `/api/chat/status/${encodeURIComponent(promptId)}${query}`,
    );
  },

  recoverChat(): Promise<ChatRecoverResponse> {
    return requestJson<ChatRecoverResponse>("/api/chat/recover", {
      method: "POST",
    });
  },

  undoChat(): Promise<ChatUndoResponse> {
    return requestJson<ChatUndoResponse>("/api/chat/undo", {
      method: "POST",
    });
  },

  resetSession(): Promise<SessionResetResponse> {
    return requestJson<SessionResetResponse>("/api/session/reset", {
      method: "POST",
    });
  },

  auditionLine(params: {
    display_text: string;
    tts_text?: string | null;
    voice?: VoiceId | null;
    speed?: SpeedTier | null;
  }): Promise<AuditionResponse> {
    return requestJson<AuditionResponse>(
      "/api/tts/audition",
      jsonInit("POST", {
        display_text: params.display_text,
        tts_text: params.tts_text ?? null,
        voice: params.voice ?? null,
        speed: params.speed ?? null,
      }),
    );
  },

  generateJob(params?: {
    include_mp4?: boolean;
    title?: string | null;
    policy?: PolicyConfig | null;
  }): Promise<JobDetail> {
    return requestJson<JobDetail>(
      "/api/generate",
      jsonInit("POST", params ?? {}),
    );
  },

  exportJobMp4(jobId: string): Promise<JobRecord> {
    return requestJson<JobRecord>(
      `/api/jobs/${encodeURIComponent(jobId)}/export-mp4`,
      { method: "POST" },
    );
  },

  openJobFolder(
    jobId: string,
    filename?: string | null,
  ): Promise<OpenFolderResponse> {
    return requestJson<OpenFolderResponse>(
      `/api/jobs/${encodeURIComponent(jobId)}/open-folder`,
      jsonInit("POST", filename ? { filename } : {}),
    );
  },

  listJobs(): Promise<JobsListResponse> {
    return requestJson<JobsListResponse>("/api/jobs");
  },

  getJob(jobId: string): Promise<JobDetail> {
    return requestJson<JobDetail>(`/api/jobs/${encodeURIComponent(jobId)}`);
  },
};
