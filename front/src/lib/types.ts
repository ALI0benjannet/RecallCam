export type Role = "operator" | "supervisor" | "administrator";
export type User = {
  user_id: string;
  email: string;
  display_name: string;
  role: Role;
  permissions: string[];
  is_active: boolean;
  created_at: string;
  updated_at: string;
};
export type LoginResponse = {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  user: User;
};
export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
};
export type Camera = {
  camera_id: string;
  name: string;
  location: string | null;
  description: string | null;
  timezone: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
};
export type AuditEvent = {
  event_id: string;
  actor_id: string | null;
  actor_name: string;
  resource_name: string;
  action: string;
  resource_type: string;
  resource_id: string | null;
  occurred_at: string;
  details: Record<string, unknown>;
};
export const roleLabels: Record<Role, string> = {
  operator: "Operator",
  supervisor: "Supervisor",
  administrator: "Administrator",
};
export const roleDescriptions: Record<Role, string> = {
  operator: "Browse footage, investigate recordings, view evidence and submit feedback.",
  supervisor: "Operator access, plus evidence export, audit logs and future standing queries.",
  administrator:
    "All features, including user access, cameras, recordings and processing settings.",
};

export type UploadState = "pending" | "uploading" | "ready" | "failed" | "deleting";
export type Video = {
  schema_version: string;
  producer_version: string;
  video_id: string;
  camera_id: string;
  camera: Camera;
  title: string;
  description: string | null;
  original_filename: string;
  content_type: string;
  expected_byte_size: number;
  byte_size: number | null;
  sha256: string | null;
  upload_state: UploadState;
  metadata_state: "pending" | "ready" | "failed";
  thumbnail_state: "pending" | "ready" | "failed";
  thumbnail_url: string | null;
  recording_start: string;
  recording_end: string | null;
  recording_timezone: string;
  duration_seconds: number | null;
  width: number | null;
  height: number | null;
  frame_rate: number | null;
  video_codec: string | null;
  last_error: string | null;
  indexing_status: "not_indexed" | JobStatus;
  created_at: string;
  updated_at: string;
};
export type VideoInput = {
  camera_id: string;
  original_filename: string;
  expected_byte_size: number;
  title: string;
  description: string | null;
  recording_start: string;
};
export type UploadPolicy = { max_bytes: number; extensions: string[]; timeout_seconds: number };
export type Playback = {
  url: string;
  thumbnail_url: string | null;
  expires_in: number;
  content_type: string;
  rendition: "original" | "playback";
};
export type PlaybackPreparation = {
  schema_version: string;
  producer_version: string;
  job_id: string | null;
  status: "not_requested" | "queued" | "running" | "succeeded" | "failed";
  stage: string;
  attempts: number;
  last_error: string | null;
  updated_at: string | null;
};
export const uploadStateLabels: Record<UploadState, string> = {
  pending: "Awaiting upload",
  uploading: "Uploading",
  ready: "Stored",
  failed: "Upload failed",
  deleting: "Deletion pending",
};

export type ModelServiceStatus = {
  connected: boolean | null;
  loaded: boolean | null;
  phase: string | null;
  message: string;
  warmed_at: string | null;
  checked_at?: string | null;
  source?: "manual" | "request" | null;
  status?: "healthy" | "unhealthy" | "not_checked";
  configuration_id?: string;
  check_in_progress?: boolean;
  error_code?: string | null;
};
export type ServiceStatus = {
  backend: { connected: boolean; message: string };
  worker: { connected: boolean; mode: string; message: string };
  vlm: ModelServiceStatus;
  llm: ModelServiceStatus;
};

export type RetentionPolicy = {
  schema_version: string;
  producer_version: string;
  enabled: boolean;
  retention_days: number;
  revision: number;
  updated_at: string;
};

export type RetentionCandidate = {
  video_id: string;
  title: string;
  camera_name: string;
  recording_end: string;
};

export type RetentionPreview = Page<RetentionCandidate> & {
  schema_version: string;
  producer_version: string;
  cutoff: string;
  retention_days: number;
};

export type JobStatus = "pending_publication" | "queued" | "running" | "failed" | "succeeded";
export type JobPage = Page<IndexingJob> & {
  consumer:
    | "offline"
    | "unknown"
    | "waiting_for_stages"
    | "waiting_for_configuration"
    | "waiting_for_dispatch"
    | "running"
    | "idle"
    | "recovering"
    | "invalid_inputs"
    | "interrupted";
};

export type IndexingJob = {
  job_id: string;
  video: Video;
  status: JobStatus;
  current_stage: string | null;
  processed_units: number;
  total_units: number | null;
  unit: string | null;
  position: number | null;
  attempts: number;
  configuration_ready: boolean;
  configuration_pending: string[];
  configuration_profile: string | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
};
export const indexingStatusLabels: Record<"not_indexed" | JobStatus, string> = {
  not_indexed: "Not indexed",
  pending_publication: "Awaiting dispatch",
  queued: "Waiting",
  running: "Processing",
  failed: "Processing failed",
  succeeded: "Indexed",
};
/** P01 geometry, normalized to the reference frame: x left→right, y top→bottom, both 0–1. */
export type NormalizedPoint = { x: number; y: number };
/**
 * Positive side = right of the start→end walking direction on screen (y grows downward).
 * "negative_to_positive" counts a crossing into the positive side as an entry.
 */
export type EntryDirection = "negative_to_positive" | "positive_to_negative";
export type CameraLine = {
  line_id: string;
  name: string;
  start: NormalizedPoint;
  end: NormalizedPoint;
  entry_direction: EntryDirection;
};
export type CameraZone = { zone_id: string; name: string; polygon: NormalizedPoint[] };
export type SceneReference = {
  camera_id: string;
  version: number;
  description: string | null;
  method: string | null;
};

export type SceneDraft = {
  description: string;
  model_id: string;
  model_version: string;
  proof: string;
};

export type CameraGeometry = { lines: CameraLine[]; zones: CameraZone[] };
/** The exact P01 record that processing jobs snapshot. */
export type CameraConfigurationRecord = CameraGeometry & {
  schema_version: string;
  producer_version: string;
  camera_id: string;
  configuration_id: string;
  version: number;
  reference_frame_id: string;
};
export type CameraConfiguration = {
  configuration: CameraConfigurationRecord;
  reference_video_id: string | null;
  reference_width: number;
  reference_height: number;
  note: string | null;
  created_by: string | null;
  created_by_name: string;
  created_at: string;
  reference_thumbnail_url: string | null;
};

export type ArchiveClip = {
  video_id: string;
  start: string;
  end: string;
  indexing_status: Video["indexing_status"];
};

export type CameraDay = {
  camera_id: string;
  camera_name: string;
  day: string;
  timezone: string;
  start: string;
  end: string;
  clips: ArchiveClip[];
};
