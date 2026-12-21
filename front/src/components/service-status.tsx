"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { Popover, PopoverTrigger, PopoverContent } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import {
  Activity,
  ChevronDown,
  CircleCheckIcon,
  CircleXIcon,
  CircleHelpIcon,
  RefreshCw,
} from "lucide-react";
import { useAuth } from "@/components/auth-provider";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api-client";
import { keepObservation, useModelChecks } from "@/lib/model-health";
import type { ServiceStatus as ServiceStatusData } from "@/lib/types";
export function ServiceStatus() {
  const { user } = useAuth();
  const [status, setStatus] = useState<ServiceStatusData | null>(null);
  const [checking, setChecking] = useState(false);
  const { checking: modelChecking, checkModels } = useModelChecks((name, result) => {
    setStatus((previous) =>
      previous ? { ...previous, [name]: keepObservation(previous[name], result) } : previous,
    );
  });
  const [open, setOpen] = useState(false);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);
  useEffect(() => {
    if (!user) return;
    let active = true;
    let inFlight = false;
    let controller: AbortController | null = null;
    async function check() {
      if (inFlight || document.hidden) return;
      inFlight = true;
      setChecking(true);
      controller = new AbortController();
      const timeout = window.setTimeout(() => controller?.abort(), 6000);
      try {
        const result = await api.services(controller.signal);
        if (!active) return;
        setStatus((previous) => ({
          ...result,
          vlm: keepObservation(previous?.vlm, result.vlm),
          llm: keepObservation(previous?.llm, result.llm),
        }));
        setCheckedAt(new Date().toISOString());
      } catch {
        if (!active) return;
        setStatus((previous) => ({
          backend: {
            connected: false,
            message: "Backend status unavailable. Check the API connection.",
          },
          vlm: previous?.vlm ?? {
            connected: null,
            loaded: null,
            phase: "unknown",
            warmed_at: null,
            message: "Model status unavailable while the backend is offline.",
          },
          llm: previous?.llm ?? {
            connected: null,
            loaded: null,
            phase: "unknown",
            warmed_at: null,
            message: "Model status unavailable while the backend is offline.",
          },
          worker: {
            connected: false,
            mode: "unknown",
            message: "Worker status cannot be confirmed while the backend is unavailable.",
          },
        }));
      } finally {
        window.clearTimeout(timeout);
        inFlight = false;
        if (active) {
          setChecking(false);
        }
      }
    }
    void check();
    const timer = window.setInterval(() => void check(), 10000);
    const refresh = () => {
      if (!document.hidden) void check();
    };
    document.addEventListener("visibilitychange", refresh);
    window.addEventListener("recallcam:model-observed", refresh);
    return () => {
      active = false;
      controller?.abort();
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
      window.removeEventListener("recallcam:model-observed", refresh);
    };
  }, [user]);
  const items = (["backend", "worker", "vlm", "llm"] as const).map((name) => {
    const service = status?.[name];
    const model = name === "vlm" || name === "llm" ? status?.[name] : null;
    const pending =
      service?.connected &&
      ((name === "worker" && status?.worker.mode === "standby") ||
        (name === "vlm" &&
          model?.loaded !== true &&
          !["failed", "missing", "unavailable"].includes(model?.phase ?? "")) ||
        (model && ["unloaded", "warming", "deferred", "disabled"].includes(model.phase ?? "")));
    const healthy =
      service?.connected &&
      !pending &&
      (name !== "vlm" || (model?.loaded === true && model.phase !== "failed"));
    const state =
      !service || model?.phase === "unknown"
        ? "unknown"
        : pending
          ? "pending"
          : healthy
            ? "healthy"
            : "offline";
    const label =
      name === "backend" ? "Backend" : name === "worker" ? "Worker" : name.toUpperCase();
    const detail = !service
      ? "Checking"
      : model?.phase === "unknown"
        ? "Not checked"
        : !service.connected
          ? "Unavailable"
          : model
            ? (model.phase?.replaceAll("_", " ") ?? "Reachable")
            : name === "worker"
              ? status?.worker.mode === "media"
                ? "Playback"
                : "Standby"
              : "Connected";
    const color =
      state === "healthy"
        ? "text-primary"
        : state === "pending"
          ? "text-amber"
          : state === "offline"
            ? "text-destructive"
            : "text-muted-foreground";
    const Icon =
      state === "healthy" ? CircleCheckIcon : state === "offline" ? CircleXIcon : CircleHelpIcon;
    return {
      name,
      label,
      detail,
      state,
      color,
      Icon,
      observedAt: model?.checked_at,
      source: model?.source,
      message: service?.message ?? "Checking connection…",
    };
  });
  function refresh() {
    void checkModels(["llm", "vlm"]);
  }
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <div className="flex items-center gap-2 rounded-full xl:border xl:bg-muted/30 xl:py-1 xl:pl-3 xl:pr-1">
        <div
          className="hidden items-center gap-3 xl:flex"
          role="status"
          aria-label="Service connections"
        >
          {items.map(({ name, label, Icon, color, message }) => (
            <span
              key={name}
              title={message}
              className="inline-flex items-center gap-1.5 text-[11px] font-medium"
            >
              <Icon className={cn("size-3.5", color)} aria-hidden="true" />
              {label}
              <span className="sr-only">: {message}</span>
            </span>
          ))}
        </div>
        <PopoverTrigger asChild>
          <Button
            variant="ghost"
            size="icon-lg"
            aria-label="View service connections"
            className="relative rounded-full xl:size-8"
          >
            <Activity className="size-[18px] xl:hidden" aria-hidden="true" />
            <span
              aria-hidden="true"
              className={cn(
                "absolute right-1 top-1 size-1.5 rounded-full xl:hidden",
                items.some((item) => item.state === "offline")
                  ? "bg-destructive"
                  : items.some((item) => item.state === "pending")
                    ? "bg-amber"
                    : items.every((item) => item.state === "healthy")
                      ? "bg-primary"
                      : "bg-muted-foreground",
              )}
            />
            <ChevronDown
              className="hidden size-3.5 text-muted-foreground xl:block"
              aria-hidden="true"
            />
          </Button>
        </PopoverTrigger>
      </div>
      <PopoverContent
        aria-labelledby="service-connections-title"
        className="w-[360px] max-w-[calc(100vw-1.5rem)] max-h-[var(--radix-popover-content-available-height)] overflow-y-auto"
      >
        <div className="border-b px-5 py-4">
          <h2 id="service-connections-title" className="text-sm font-semibold">
            Service connections
          </h2>
          <p className="mt-1 text-xs text-muted-foreground">
            Last observed model responses. Checks run only when requested.
          </p>
        </div>
        <ul className="divide-y px-5">
          {items.map(({ name, label, Icon, color, detail, message, observedAt, source }) => (
            <li key={name} className="flex items-start gap-3 py-3.5">
              <Icon className={cn("mt-0.5 size-4 shrink-0", color)} aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold">{label}</span>
                  <span className={cn("text-[10px] font-medium capitalize", color)}>{detail}</span>
                </div>
                <p className="mt-1.5 break-words text-[11px] leading-5 text-muted-foreground">
                  {message}
                </p>
                {(name === "llm" || name === "vlm") && (
                  <p className="mt-2 text-[10px] leading-4 text-muted-foreground">
                    {observedAt
                      ? `Observed ${new Date(observedAt).toLocaleString()} · ${source === "manual" ? "manual check" : "model request"}`
                      : "No response observed yet"}
                  </p>
                )}
              </div>
              {(name === "llm" || name === "vlm") &&
                user?.permissions.includes("queries:create") && (
                  <Button
                    variant="ghost"
                    size="icon-lg"
                    aria-label={`Check ${label} now`}
                    title={`Send a tiny ${label} test`}
                    disabled={modelChecking.length > 0}
                    onClick={() => void checkModels([name])}
                  >
                    <RefreshCw
                      className={cn(
                        "size-3.5",
                        modelChecking.includes(name) && "animate-spin motion-reduce:animate-none",
                      )}
                      aria-hidden
                    />
                  </Button>
                )}
            </li>
          ))}
        </ul>
        <div className="border-t bg-muted/30 px-5 py-3">
          <p className="mb-3 text-[10px] text-muted-foreground">
            {checking
              ? "Updating status display…"
              : checkedAt
                ? `Status fetched ${new Date(checkedAt).toLocaleTimeString()}`
                : "Waiting for a status check"}
          </p>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={
                checking ||
                modelChecking.length > 0 ||
                !user?.permissions.includes("queries:create")
              }
              onClick={refresh}
              aria-label="Refresh model connections"
            >
              <RefreshCw className="size-3.5" aria-hidden="true" />
              {modelChecking.length ? "Checking models…" : "Refresh models"}
            </Button>
            {user?.permissions.includes("models:manage") && (
              <Link
                href="/system-health"
                onClick={() => setOpen(false)}
                className="rounded py-2 text-xs font-medium text-primary hover:underline"
              >
                Open system health
              </Link>
            )}
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
