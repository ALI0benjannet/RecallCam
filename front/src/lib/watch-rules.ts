import { request } from "@/lib/api-client";

export type RuleInput = {
  name: string;
  purpose: string;
  description: string;
  kind: "event" | "semantic";
  camera_id: string;
  enabled: boolean;
  email_enabled: boolean;
  include_historical: boolean;
  event_type: string | null;
  subject: {
    class: string;
    upper_colour?: string | null;
    lower_colour?: string | null;
    colour?: string | null;
  } | null;
  line_id: string | null;
  zone_id: string | null;
  min_duration_seconds: number;
  min_confidence: number;
  daily_start: string | null;
  daily_end: string | null;
  weekdays: number[];
  date_start: string | null;
  date_end: string | null;
};
export type WatchRule = RuleInput & {
  rule_id: string;
  version: number;
  timezone: string;
  created_at: string;
  last_evaluation: { status: string; matches: number; error: string | null; at: string } | null;
};
export type WatchNotification = {
  notification_id: string;
  rule_id: string;
  rule_name: string;
  video_id: string;
  video_title: string;
  timezone: string;
  created_at: string;
  read_at: string | null;
  email_status: string;
  email_error: string | null;
  evidence: {
    text: string;
    t_start: number;
    t_end: number;
    t_start_abs: string;
    t_end_abs: string;
    camera_id: string;
  };
};
export type NotificationPage = {
  items: WatchNotification[];
  unread_count: number;
  total: number;
  page: number;
  page_size: number;
};
export const watches = {
  list: () =>
    request<{ items: WatchRule[]; evaluation_enabled: boolean; email_enabled: boolean }>(
      "/api/watch-rules",
    ),
  save: (body: RuleInput, item?: WatchRule) =>
    request<WatchRule>(item ? `/api/watch-rules/${item.rule_id}` : "/api/watch-rules", {
      method: item ? "PUT" : "POST",
      body: JSON.stringify(item ? { ...body, expected_version: item.version } : body),
    }),
  toggle: (item: WatchRule) =>
    request<WatchRule>(`/api/watch-rules/${item.rule_id}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled: !item.enabled, expected_version: item.version }),
    }),
  remove: (id: string) => request<void>(`/api/watch-rules/${id}`, { method: "DELETE" }),
  retry: (id: string) => request<void>(`/api/watch-rules/${id}/retry`, { method: "POST" }),
  notifications: (page = 1, pageSize = 5) =>
    request<NotificationPage>(`/api/notifications?page=${page}&page_size=${pageSize}`),
  retryEmail: (id: string) =>
    request<void>(`/api/notifications/${id}/email-retry`, { method: "POST" }),
  read: (id?: string) =>
    request<void>(id ? `/api/notifications/${id}/read` : "/api/notifications/read", {
      method: "POST",
    }),
};
export const notificationRefresh = "recallcam:notifications-changed";
export function refreshNotifications() {
  window.dispatchEvent(new Event(notificationRefresh));
}
