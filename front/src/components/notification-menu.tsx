"use client";

import Link from "next/link";
import { Bell, CheckCheck, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { errorMessage, notificationSocket } from "@/lib/api-client";
import {
  notificationRefresh,
  refreshNotifications,
  watches,
  type NotificationPage,
} from "@/lib/watch-rules";

export function NotificationMenu() {
  const [data, setData] = useState<NotificationPage | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const load = useCallback(async () => {
    try {
      setData(await watches.notifications());
      setError("");
    } catch (err) {
      setError(errorMessage(err));
    }
  }, []);
  useEffect(() => {
    void load();
    const interval = window.setInterval(() => {
      if (!document.hidden) void load();
    }, 15000);
    const close = notificationSocket(() => void load());
    window.addEventListener(notificationRefresh, load);
    window.addEventListener("focus", load);
    return () => {
      window.clearInterval(interval);
      close();
      window.removeEventListener(notificationRefresh, load);
      window.removeEventListener("focus", load);
    };
  }, [load]);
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
  const count = !error ? (data?.unread_count ?? 0) : 0;
  return (
    <Popover
      open={open}
      onOpenChange={(value) => {
        setOpen(value);
        if (value) void load();
      }}
    >
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="icon-lg"
          className="relative shrink-0"
          aria-label={
            error ? "Notifications unavailable" : `Notifications${count ? `, ${count} unread` : ""}`
          }
        >
          <Bell className="size-4" aria-hidden="true" />
          {count > 0 && (
            <span className="absolute -right-1 -top-1 flex min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] font-semibold leading-4 text-primary-foreground">
              {count > 99 ? "99+" : count}
            </span>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-[min(360px,calc(100vw-24px))] p-0">
        <div className="flex items-center justify-between gap-3 border-b px-4 py-3">
          <h2 className="text-sm font-semibold">Notifications</h2>
          {!!count && (
            <Button variant="ghost" size="sm" disabled={busy} onClick={readAll}>
              <CheckCheck className="size-4" />
              Mark all read
            </Button>
          )}
        </div>
        <div className="max-h-[min(420px,60vh)] overflow-y-auto">
          {error ? (
            <div className="space-y-3 p-4 text-sm">
              <p role="alert">{error}</p>
              <Button variant="outline" size="sm" onClick={() => void load()}>
                <RefreshCw className="size-4" />
                Retry
              </Button>
            </div>
          ) : !data ? (
            <p className="p-5 text-sm text-muted-foreground" role="status">
              Loading notifications…
            </p>
          ) : !data.items.length ? (
            <p className="p-5 text-sm text-muted-foreground">No watch-rule notifications yet.</p>
          ) : (
            data.items.map((item) => (
              <Link
                key={item.notification_id}
                href={`/notifications?selected=${item.notification_id}`}
                onClick={() => setOpen(false)}
                className={`block border-b px-4 py-3 text-sm transition-colors last:border-0 hover:bg-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary ${item.read_at ? "" : "bg-sage/60"}`}
              >
                <div className="flex items-center justify-between gap-3">
                  <span className="font-semibold">{item.rule_name}</span>
                  {!item.read_at && (
                    <span className="text-xs font-medium text-primary">Unread</span>
                  )}
                </div>
                <p className="mt-1 line-clamp-2 text-xs leading-5 text-muted-foreground">
                  {item.evidence.text}
                </p>
                <p className="mt-1 text-xs text-muted-foreground">
                  {new Date(item.created_at).toLocaleString()}
                </p>
              </Link>
            ))
          )}
        </div>
        <Link
          href="/notifications"
          onClick={() => setOpen(false)}
          className="block border-t px-4 py-3 text-center text-sm font-semibold text-primary hover:bg-muted"
        >
          View all notifications
        </Link>
      </PopoverContent>
    </Popover>
  );
}
