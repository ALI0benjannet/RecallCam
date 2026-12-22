"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCheck, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { PageHeading, EmptyState, Pagination } from "@/components/feedback";
import { RecordingPlayer, type RecordingPlayerHandle } from "@/components/recording-player";
import { Button } from "@/components/ui/button";
import { api, errorMessage } from "@/lib/api-client";
import {
  notificationRefresh,
  refreshNotifications,
  watches,
  type NotificationPage,
  type WatchNotification,
} from "@/lib/watch-rules";
import type { Playback } from "@/lib/types";

export default function NotificationsPage() {
  const [data, setData] = useState<NotificationPage | null>(null);
  const [page, setPage] = useState(1);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [selected, setSelected] = useState<WatchNotification | null>(null);
  const [playback, setPlayback] = useState<Playback | null>(null);
  const [playbackError, setPlaybackError] = useState("");
  const player = useRef<RecordingPlayerHandle>(null);
  const generation = useRef(0);
  const load = useCallback(async () => {
    try {
      const next = await watches.notifications(page, 20);
      setData(next);
      setError("");
    } catch (err) {
      const message = errorMessage(err);
      setError(message);
      toast.error(message, { id: "notifications-load" });
    }
  }, [page]);
  useEffect(() => {
    void load();
    window.addEventListener(notificationRefresh, load);
    return () => window.removeEventListener(notificationRefresh, load);
  }, [load]);
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (!document.hidden) void load();
    }, 15000);
    return () => window.clearInterval(timer);
  }, [load]);
  async function review(item: WatchNotification) {
    const current = ++generation.current;
    setSelected(item);
    setPlayback(null);
    setPlaybackError("");
    try {
      await watches.read(item.notification_id);
      refreshNotifications();
      const source = await api.playback(item.video_id);
      if (current === generation.current) setPlayback(source);
    } catch (err) {
      if (current === generation.current) {
        setPlaybackError(errorMessage(err));
        toast.error(errorMessage(err));
      }
    }
  }
  async function readAll() {
    setBusy(true);
    try {
      await watches.read();
      refreshNotifications();
      toast.success("Notifications marked as read.");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  async function retryEmail(item: WatchNotification) {
    setBusy(true);
    try {
      await watches.retryEmail(item.notification_id);
      await load();
      toast.success("Email retry requested.");
    } catch (err) {
      toast.error(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }
  const highlighted =
    typeof window !== "undefined"
      ? new URLSearchParams(window.location.search).get("selected")
      : null;
  return (
    <div className="space-y-6">
      <PageHeading
        title="Notifications"
        description="Watch-rule matches with evidence from your indexed recordings."
        action={
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => void load()}>
              <RefreshCw className="size-4" />
              Refresh
            </Button>
            <Button disabled={busy || !data?.unread_count || !!error} onClick={readAll}>
              <CheckCheck className="size-4" />
              Mark all read
            </Button>
          </div>
        }
      />
      {error ? (
        <div className="panel space-y-3 p-5" role="alert">
          <p>{error}</p>
          <Button variant="outline" onClick={() => void load()}>
            Retry
          </Button>
        </div>
      ) : (
        <div
          className={`grid items-start gap-6 ${selected ? "xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]" : ""}`}
        >
          <section className="panel min-w-0">
            <div className="panel-header">
              <h2 className="panel-title">
                {data ? `${data.unread_count} unread` : "Your notifications"}
              </h2>
              <p className="panel-description">
                Unread items appear first. Read notifications remain available below.
              </p>
            </div>
            {!data ? (
              <p role="status" className="p-6 text-sm text-muted-foreground">
                Loading notifications…
              </p>
            ) : !data.items.length ? (
              <EmptyState
                title="No notifications yet"
                description="Matches from enabled watch rules will appear here."
                action={
                  <Button asChild variant="outline">
                    <Link href="/watch-rules">Manage watch rules</Link>
                  </Button>
                }
              />
            ) : (
              <ul className="divide-y">
                {data.items.map((item) => (
                  <li
                    key={item.notification_id}
                    className={`p-5 ${!item.read_at || highlighted === item.notification_id ? "bg-sage/40" : ""}`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-sm font-semibold">{item.rule_name}</h3>
                      {!item.read_at && (
                        <span className="status-pill status-pill-active">Unread</span>
                      )}
                    </div>
                    <p className="mt-2 text-sm leading-6">{item.evidence.text}</p>
                    <p className="mt-2 text-xs leading-5 text-muted-foreground">
                      {item.video_title} ·{" "}
                      {new Date(item.evidence.t_start_abs).toLocaleString(undefined, {
                        timeZone: item.timezone,
                      })}{" "}
                      · {item.timezone}
                    </p>
                    <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
                      <Button variant="outline" size="sm" onClick={() => void review(item)}>
                        Review evidence
                      </Button>
                      <span className="text-xs text-muted-foreground">
                        Email:{" "}
                        {item.email_status === "disabled" ? "not requested" : item.email_status}
                      </span>
                    </div>
                    {item.email_error && (
                      <div className="mt-3 space-y-2">
                        <p className="text-xs text-destructive">{item.email_error}</p>
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={busy}
                          onClick={() => void retryEmail(item)}
                        >
                          Retry email
                        </Button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {data && data.total > 0 && (
              <Pagination page={page} pageSize={20} total={data.total} onPage={setPage} />
            )}
          </section>
          {selected && (
            <section className="panel min-w-0">
              <div className="panel-header">
                <h2 className="panel-title">{selected.video_title}</h2>
                <p className="panel-description">{selected.rule_name}</p>
              </div>
              <div className="space-y-4 p-5">
                {playback && (
                  <RecordingPlayer
                    key={`${selected.notification_id}:${playback.url}`}
                    ref={player}
                    src={playback.url}
                    poster={playback.thumbnail_url}
                    title={selected.video_title}
                    initialState={{
                      time: selected.evidence.t_start,
                      paused: true,
                      rate: 1,
                      volume: 1,
                      muted: false,
                    }}
                    onPlaybackError={() =>
                      setPlaybackError(
                        "The browser could not play this source. Refresh the link or open the recording library for playback preparation.",
                      )
                    }
                    onResumeBlocked={() => toast.info("Press play to continue.")}
                  />
                )}
                {!playback && !playbackError && (
                  <p role="status" className="text-sm text-muted-foreground">
                    Preparing private playback link…
                  </p>
                )}
                {playbackError && (
                  <p role="alert" className="text-sm text-destructive">
                    {playbackError}
                  </p>
                )}
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={!playback}
                    onClick={() => player.current?.seekTo(selected.evidence.t_start)}
                  >
                    Jump to match
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => void review(selected)}>
                    Refresh playback link
                  </Button>
                  <Button asChild variant="ghost" size="sm">
                    <Link href={`/library/${selected.video_id}`}>Open recording</Link>
                  </Button>
                </div>
                <p className="text-xs leading-5 text-muted-foreground">
                  Match: {selected.evidence.t_start.toFixed(1)}–{selected.evidence.t_end.toFixed(1)}{" "}
                  seconds. The original timeline is preserved.
                </p>
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
