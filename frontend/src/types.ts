export type SpeedTier = "slow" | "medium" | "normal";

export type RepeatGapMode = "none" | "short" | "auto" | "long";

export type VoiceId =
  | "zh-HK-HiuMaanNeural"
  | "zh-HK-WanLungNeural"
  | "zh-HK-HiuGaaiNeural";

export type VisionProviderType = "openai_compatible" | "kimi_local" | "offline";

export interface CharAnnotation {
  char: string;
  jyutping: string;
  is_word: boolean;
}

export interface QueueItem {
  id: string;
  display_text: string;
  tts_text: string | null;
  note: string;
  source_word: string;
  selected: boolean;
  speed_override: SpeedTier | null;
  repeat_override: number | null;
  chars: CharAnnotation[];
}

export interface PolicyConfig {
  voice: VoiceId;
  speed: SpeedTier;
  repeats: number;
  repeat_gap_mode: RepeatGapMode;
  sentence_gap_ms: number;
  title: string;
}

export interface CharTiming {
  char: string;
  jyutping: string;
  start_ms: number;
  end_ms: number;
  is_word: boolean;
}

export interface SegmentTiming {
  segment_index: number;
  item_id: string;
  display_text: string;
  tts_text: string;
  note: string;
  speed: SpeedTier;
  repeat_index: number;
  repeat_total: number;
  start_ms: number;
  end_ms: number;
  gap_end_ms: number;
  chars: CharTiming[];
}

export interface KaraokeTimeline {
  version: number;
  title: string;
  voice: VoiceId;
  speed: SpeedTier;
  repeats: number;
  total_duration_ms: number;
  segments: SegmentTiming[];
}

export interface JobArtifactMeta {
  filename: string;
  url: string;
  download_url: string;
  clean_download_url?: string | null;
  download_filename?: string | null;
  size_bytes: number;
  media_type: string;
}

export interface OpenFolderResponse {
  ok: boolean;
  path: string;
}

export interface Mp4ExportReport {
  output_path: string;
  size_bytes: number;
  size_mb: number;
  width: number;
  height: number;
  fps: number;
  audio_bitrate_kbps: number;
  video_maxrate_kbps: number;
  crf: number;
  attempts: number;
  profile_name: string;
  duration_s: number;
  target_max_bytes: number;
  hard_limit_bytes: number;
}

export interface JobRecord {
  job_id: string;
  created_at: string;
  title: string;
  item_count: number;
  total_duration_ms: number;
  policy: PolicyConfig;
  files: Record<string, JobArtifactMeta>;
  mp4_report: Mp4ExportReport | null;
}

export interface JobDetail extends JobRecord {
  timeline: KaraokeTimeline;
}

export type QueueActionType =
  | "replace_queue"
  | "append_items"
  | "update_items"
  | "delete_items"
  | "reply_only";

export interface QueueOperation {
  action: QueueActionType;
  items: Array<Record<string, unknown>>;
  delete_ids: string[];
}

export interface UploadedImageMeta {
  filename: string;
  url: string;
  media_type: string;
  original_name: string;
  size_bytes: number;
}

export interface ChatTurn {
  id: string;
  created_at: string;
  user_message: string;
  images: UploadedImageMeta[];
  reply: string;
  raw_reply?: string;
  operation: QueueOperation;
  applied_summary: string;
  mutated: boolean;
  undone: boolean;
  undone_at?: string;
  previous_queue?: QueueItem[] | null;
  session_id: string;
  prompt_id: string;
}

export interface SessionSummary {
  provider?: VisionProviderType;
  bound: boolean;
  session_id: string | null;
  base_url: string;
  model?: string | null;
  created_at: string | null;
  warning?: string;
}

export type VisionProviderStatus =
  | "connected"
  | "configured"
  | "offline"
  | "misconfigured"
  | "unreachable"
  | "error";

export interface VisionProbeStatus {
  provider: VisionProviderType;
  status?: VisionProviderStatus;
  configured?: boolean;
  reachable: boolean;
  model?: string | null;
  base_url?: string | null;
  hint?: string | null;
  error?: string | null;
}

export interface VoiceCatalogOption {
  id: VoiceId;
  label: string;
  gender: string;
}

export interface SpeedCatalogOption {
  id: SpeedTier;
  rate: string;
  label: string;
}

export interface RepeatGapCatalogOption {
  id: RepeatGapMode;
  label: string;
}

export interface HealthResponse {
  status: string;
  ffmpeg_available: boolean;
  vision: VisionProbeStatus;
  extraction_prompt?: string;
  voices: VoiceCatalogOption[];
  speeds: SpeedCatalogOption[];
  repeat_gap_modes: RepeatGapCatalogOption[];
}

export interface PendingChatState {
  prompt_id: string;
  session_id: string;
  user_message: string;
  images: UploadedImageMeta[];
  submitted_at: string;
  fresh_session: boolean;
}

export interface ChatProgressState {
  promptId: string;
  status: "queued" | "running";
  elapsedSec: number;
  toolCallsCount: number;
  hasReasoning: boolean;
  preview: string;
}

export interface WorkspaceResponse {
  queue: QueueItem[];
  policy: PolicyConfig;
  chat_history: ChatTurn[];
  pending_chat?: PendingChatState | null;
  session: SessionSummary;
  updated_at: string;
}

export interface AnnotateResponse {
  display_text: string;
  cleaned_tts_text: string;
  chars: CharAnnotation[];
  slash_splits: string[];
}

export interface QueueResponse {
  queue: QueueItem[];
}

export interface SplitSlashesResponse {
  queue: QueueItem[];
  expanded_count: number;
}

export interface ImportQueueResponse {
  added_count: number;
  queue: QueueItem[];
}

export interface ChatResponse {
  reply: string;
  operation: QueueOperation;
  applied_summary: string;
  queue: QueueItem[];
  chat_history: ChatTurn[];
  session_id: string;
  prompt_id: string;
}

export interface ChatSubmitResponse {
  status: "queued" | "running";
  prompt_id: string;
  session_id: string;
  submitted_at: string;
  images: UploadedImageMeta[];
  user_message: string;
  fresh_session: boolean;
}

export interface ChatStatusResponse {
  status: "queued" | "running" | "completed" | "failed" | "not_found";
  prompt_id: string;
  session_id: string;
  elapsed_s?: number;
  tool_calls_count?: number;
  has_reasoning?: boolean;
  assistant_preview?: string;
  already_applied?: boolean;
  reply?: string;
  operation?: QueueOperation;
  applied_summary?: string;
  queue?: QueueItem[];
  chat_history?: ChatTurn[];
  error?: string;
}

export interface ChatRecoverResponse {
  recovered: boolean;
  already_applied: boolean;
  message?: string;
  prompt_id?: string;
  session_id?: string;
  reply?: string;
  operation?: QueueOperation;
  applied_summary?: string;
  queue: QueueItem[];
  chat_history: ChatTurn[];
}

export interface ChatUndoResponse {
  ok: boolean;
  undone_turn_id: string | null;
  queue: QueueItem[];
  chat_history: ChatTurn[];
}

export interface SessionResetResponse {
  ok: boolean;
  session: SessionSummary;
}

export interface AuditionResponse {
  audio_base64: string;
  media_type: string;
  duration_ms: number;
  cache_hit: boolean;
  chars: CharTiming[];
}

export interface JobsListResponse {
  jobs: JobRecord[];
}
