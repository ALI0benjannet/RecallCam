import type {
  IndexingJob,
  JobPage,
  CameraDay,
  Camera,
  CameraConfiguration,
  CameraGeometry,
  SceneReference,
  SceneDraft,
  Page,
  User,
  LoginResponse,
  AuditEvent,
  Video,
  VideoInput,
  UploadPolicy,
  Playback,
  PlaybackPreparation,
  ServiceStatus,
  ModelServiceStatus,
  RetentionPolicy,
  RetentionPreview,
} from "./types";
// Empty means same-origin requests through Next.js, including inside Compose.
const baseUrl = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");
let accessToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;
export function setAccessToken(token: string | null) {
  accessToken = token;
}
export function onUnauthorized(handler: (() => void) | null) {
  unauthorizedHandler = handler;
}
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public fields: Record<string, string> = {},
  ) {
    super(message);
    this.name = "ApiError";
  }
}
type RequestOptions = RequestInit & { authenticated?: boolean };
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await send(path, options);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}
/** A private file. The browser keeps it in memory until it is saved. */
export async function download(path: string, options: RequestOptions, filename: string) {
  const url = URL.createObjectURL(await (await send(path, options)).blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
/** A successful response whose body is read while it arrives. */
export const openStream = (path: string, options: RequestOptions) => send(path, options);
async function send(path: string, options: RequestOptions): Promise<Response> {
  const { authenticated = true, ...init } = options;
  const headers = new Headers(init.headers);
  const dispatchedToken = authenticated ? accessToken : null;
  if (init.body) headers.set("Content-Type", "application/json");
  if (dispatchedToken) headers.set("Authorization", `Bearer ${dispatchedToken}`);
  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, {
      ...init,
      headers,
      cache: "no-store",
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(0, "Could not reach the backend. Check the connection and try again.");
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const fields: Record<string, string> = {};
    if (Array.isArray(body?.detail)) {
      for (const entry of body.detail) {
        const field = entry.loc?.at(-1);
        if (typeof field === "string") fields[field] = entry.msg ?? "Check this field.";
      }
    }
    const message =
      typeof body?.detail === "string"
        ? body.detail
        : response.status === 422
          ? "Check the highlighted fields and try again."
          : response.status === 403
            ? "Your role does not have access to this action."
            : response.status === 401
              ? "Your sign-in has expired. Sign in again to continue."
              : `The request could not be completed (HTTP ${response.status}).`;
    if (response.status === 401 && dispatchedToken && accessToken === dispatchedToken)
      unauthorizedHandler?.();
    throw new ApiError(response.status, message, fields);
  }
  return response;
}
export type CameraInput = {
  name: string;
  location: string | null;
  description: string | null;
  timezone: string;
};
export const api = {
  jobs: (params: URLSearchParams, signal?: AbortSignal) =>
    request<JobPage>(`/api/jobs?${params}`, { signal }),
  job: (id: string, signal?: AbortSignal) => request<IndexingJob>(`/api/jobs/${id}`, { signal }),
  processVideo: (id: string) =>
    request<IndexingJob>(`/api/videos/${id}/process`, { method: "POST" }),
  retryJob: (id: string) => request<IndexingJob>(`/api/jobs/${id}/retry`, { method: "POST" }),
  resolveJobConfiguration: (id: string) =>
    request<IndexingJob>(`/api/jobs/${id}/configuration`, { method: "POST" }),
  retentionPolicy: (signal?: AbortSignal) => request<RetentionPolicy>("/api/retention", { signal }),
  retentionPreview: (days: number, page: number) =>
    request<RetentionPreview>(`/api/retention/preview?retention_days=${days}&page=${page}`),
  updateRetentionPolicy: (body: {
    enabled: boolean;
    retention_days: number;
    expected_revision: number;
    confirm_deletion: boolean;
  }) => request<RetentionPolicy>("/api/retention", { method: "PUT", body: JSON.stringify(body) }),
  services: (signal?: AbortSignal) => request<ServiceStatus>("/api/services/status", { signal }),
  checkModel: (name: "llm" | "vlm", signal?: AbortSignal) =>
    request<ModelServiceStatus>(`/api/services/models/${name}/check`, { method: "POST", signal }),
  uploadPolicy: () => request<UploadPolicy>("/api/videos/upload-policy"),
  cameraArchive: (params: URLSearchParams, signal?: AbortSignal) =>
    request<Page<CameraDay>>(`/api/videos/archive?${params}`, { signal }),
  videos: (params: URLSearchParams) => request<Page<Video>>(`/api/videos?${params}`),
  video: (id: string) => request<Video>(`/api/videos/${id}`),
  createVideo: (body: VideoInput) =>
    request<Video>("/api/videos", { method: "POST", body: JSON.stringify(body) }),
  updateVideo: (id: string, body: { title: string; description: string | null }) =>
    request<Video>(`/api/videos/${id}`, { method: "PATCH", body: JSON.stringify(body) }),
  deleteVideo: (id: string) =>
    request<{ status: "pending" } | undefined>(`/api/videos/${id}`, { method: "DELETE" }),
  playback: (id: string) => request<Playback>(`/api/videos/${id}/playback`, { method: "POST" }),
  playbackPreparation: (id: string, signal?: AbortSignal) =>
    request<PlaybackPreparation>(`/api/videos/${id}/playback-preparation`, { signal }),
  preparePlayback: (id: string) =>
    request<PlaybackPreparation>(`/api/videos/${id}/playback-preparation`, { method: "POST" }),
  login: (email: string, password: string) =>
    request<LoginResponse>("/api/auth/login", {
      method: "POST",
      authenticated: false,
      body: JSON.stringify({ email, password }),
    }),
  me: () => request<User>("/api/auth/me"),
  changePassword: (current_password: string, new_password: string) =>
    request<void>("/api/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password, new_password }),
    }),
  users: (params: URLSearchParams) => request<Page<User>>(`/api/users?${params}`),
  createUser: (body: { email: string; display_name: string; password: string; role: string }) =>
    request<User>("/api/users", { method: "POST", body: JSON.stringify(body) }),
  updateUser: (id: string, body: { display_name?: string; role?: string; is_active?: boolean }) =>
    request<User>(`/api/users/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  resetPassword: (id: string, password: string) =>
    request<void>(`/api/users/${id}/password`, {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  cameras: (params: URLSearchParams) => request<Page<Camera>>(`/api/cameras?${params}`),
  createCamera: (body: CameraInput) =>
    request<Camera>("/api/cameras", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  updateCamera: (id: string, body: Partial<CameraInput> & { is_active?: boolean }) =>
    request<Camera>(`/api/cameras/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  camera: (id: string) => request<Camera>(`/api/cameras/${id}`),
  sceneReference: (id: string, signal?: AbortSignal) =>
    request<SceneReference>(`/api/cameras/${id}/scene-reference`, { signal }),
  generateScene: (id: string, videoId: string, signal: AbortSignal) =>
    request<SceneDraft>(`/api/cameras/${id}/scene-reference/generate`, {
      method: "POST",
      body: JSON.stringify({ reference_video_id: videoId }),
      signal,
    }),
  saveScene: (
    id: string,
    body: {
      reference_video_id: string;
      base_version: number;
      description: string;
      draft: SceneDraft | null;
    },
  ) =>
    request<SceneReference>(`/api/cameras/${id}/scene-reference`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  clearScene: (id: string, version: number) =>
    request<SceneReference>(`/api/cameras/${id}/scene-reference?base_version=${version}`, {
      method: "DELETE",
    }),
  cameraConfiguration: (id: string, signal?: AbortSignal) =>
    request<{ current: CameraConfiguration | null }>(`/api/cameras/${id}/configuration`, {
      signal,
    }),
  cameraConfigurations: (id: string, params: URLSearchParams) =>
    request<Page<CameraConfiguration>>(`/api/cameras/${id}/configurations?${params}`),
  createCameraConfiguration: (
    id: string,
    body: CameraGeometry & {
      base_version: number;
      reference_video_id: string;
      note: string | null;
    },
  ) =>
    request<CameraConfiguration>(`/api/cameras/${id}/configurations`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  audit: (params: URLSearchParams) => request<Page<AuditEvent>>(`/api/audit-events?${params}`),
};
export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Something went wrong. Try again.";
}
export function errorFields(error: unknown) {
  return error instanceof ApiError ? error.fields : {};
}

/** Stream the raw File, with network progress; no base64, FormData or whole-file arrayBuffer. */
export function uploadVideoContent(
  id: string,
  file: File,
  options: { timeoutSeconds: number; signal: AbortSignal; onProgress: (percent: number) => void },
): Promise<Video> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const dispatchedToken = accessToken;
    const abort = () => xhr.abort();
    const cleanup = () => options.signal.removeEventListener("abort", abort);
    xhr.open("PUT", `${baseUrl}/api/videos/${id}/content`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    if (dispatchedToken) xhr.setRequestHeader("Authorization", `Bearer ${dispatchedToken}`);
    xhr.timeout = (options.timeoutSeconds + 120) * 1000;
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable)
        options.onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
    };
    xhr.onload = () => {
      cleanup();
      let body;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        body = null;
      }
      if (xhr.status >= 200 && xhr.status < 300 && body) {
        resolve(body as Video);
        return;
      }
      if (xhr.status === 401 && dispatchedToken && accessToken === dispatchedToken)
        unauthorizedHandler?.();
      reject(
        new ApiError(
          xhr.status,
          typeof body?.detail === "string"
            ? body.detail
            : `Upload could not be completed (HTTP ${xhr.status}). Check the library before retrying.`,
        ),
      );
    };
    xhr.onerror = () => {
      cleanup();
      reject(new ApiError(0, "Upload connection lost. Check the library before retrying."));
    };
    xhr.ontimeout = () => {
      cleanup();
      reject(new ApiError(408, "Upload request timed out. Check the library before retrying."));
    };
    xhr.onabort = () => {
      cleanup();
      reject(new DOMException("Upload request canceled.", "AbortError"));
    };
    options.signal.addEventListener("abort", abort, { once: true });
    if (options.signal.aborted) {
      cleanup();
      reject(new DOMException("Upload request canceled.", "AbortError"));
      return;
    }
    xhr.send(file);
  });
}

/** First-frame auth keeps the JWT out of URLs, access logs and notification payloads. */
export function notificationSocket(onChange: () => void): () => void {
  const url = new URL(`${baseUrl}/api/notifications/live`, window.location.href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url);
  socket.onopen = () => {
    if (accessToken) socket.send(JSON.stringify({ token: accessToken }));
    else socket.close();
  };
  socket.onmessage = (event) => {
    try {
      if (JSON.parse(event.data).event === "notifications.changed") onChange();
    } catch {
      /* Ignore unknown frames. */
    }
  };
  return () => {
    socket.onopen = null;
    socket.onmessage = null;
    socket.close();
  };
}
