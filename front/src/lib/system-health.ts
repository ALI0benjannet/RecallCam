"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/components/auth-provider";
import { notifyError } from "@/components/feedback";
import { request, errorMessage } from "@/lib/api-client";
import type { ModelServiceStatus } from "@/lib/types";
import { keepObservation, useModelChecks } from "@/lib/model-health";

export type Resources = {
  container_cpu_percent: number | null;
  container_memory_bytes: number | null;
  container_memory_limit_bytes: number | null;
  worker_rss_bytes: number | null;
  scratch_used_bytes: number | null;
  scratch_total_bytes: number | null;
};
export type Health = {
  served_at: string;
  resource_history?: {
    state: "available" | "unavailable";
    samples: { collected_at: string; resources: Resources }[];
  };
  models?: Record<"vlm" | "llm", ModelServiceStatus>;
  telemetry: {
    state: "fresh" | "stale" | "unavailable";
    age_seconds: number | null;
    snapshot: null | {
      collected_at: string;
      resources: Resources;
      services: {
        name: string;
        status: "healthy" | "unhealthy" | "not_checked";
        message: string;
        phase?: string | null;
        loaded?: boolean | null;
        warmed_at?: string | null;
      }[];
    };
  };
  consumer: string;
  jobs: { indexing: Record<string, number>; playback: Record<string, number> };
  active_jobs: {
    job_id: string;
    title: string;
    current_stage: string | null;
    processed_units: number | null;
    total_units: number | null;
    unit: string | null;
  }[];
  registered_storage: { original_bytes: number; artifact_bytes: number };
};

export function useSystemHealth() {
  const { user } = useAuth();
  const allowed = !!user?.permissions.includes("models:manage");
  const [data, setData] = useState<Health | null>(null);
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const [revision, setRevision] = useState(0);
  const modelChecks = useModelChecks((name, result) => {
    setData((previous) =>
      previous?.models
        ? {
            ...previous,
            models: { ...previous.models, [name]: keepObservation(previous.models[name], result) },
          }
        : previous,
    );
  });
  const manual = useRef(false);
  const reported = useRef(false);
  useEffect(() => {
    if (!allowed) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    setData(null);
    const visibility = () => {
      setData(null);
      if (!document.hidden) setRevision((v) => v + 1);
    };
    document.addEventListener("visibilitychange", visibility);
    async function load() {
      if (!active) return;
      if (document.hidden) {
        timer = setTimeout(load, 5000);
        return;
      }
      setChecking(true);
      const timeout = setTimeout(() => controller.abort(), 8000);
      try {
        const result = await request<Health>("/api/services/metrics", {
          signal: controller.signal,
        });
        if (!active) return;
        setData((previous) =>
          result.models
            ? {
                ...result,
                models: {
                  llm: keepObservation(previous?.models?.llm, result.models.llm),
                  vlm: keepObservation(previous?.models?.vlm, result.models.vlm),
                },
              }
            : result,
        );
        setError("");
        reported.current = false;
        if (manual.current) toast.success("System snapshot refreshed.");
      } catch (err) {
        if (!active) return;
        setData(null);
        setError(errorMessage(err));
        if (!reported.current || manual.current) notifyError(err);
        reported.current = true;
      } finally {
        clearTimeout(timeout);
        if (active) {
          setChecking(false);
          manual.current = false;
          // A new controller is required after timeout; restart the effect then.
          if (controller.signal.aborted) timer = setTimeout(() => setRevision((v) => v + 1), 5000);
          else timer = setTimeout(load, 5000);
        }
      }
    }
    void load();
    return () => {
      active = false;
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [allowed, user?.user_id, revision]);
  const refresh = useCallback(() => {
    manual.current = true;
    setRevision((v) => v + 1);
  }, []);
  return {
    data: allowed ? data : null,
    error,
    checking,
    refresh,
    allowed,
    modelChecking: modelChecks.checking,
    checkModels: modelChecks.checkModels,
  };
}

export function bytes(value: number | null | undefined) {
  if (value == null) return "Unavailable";
  if (value === 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  const index = Math.min(4, Math.floor(Math.log(value) / Math.log(1024)));
  return `${(value / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

export function waiting(data: Health) {
  return (
    (data.jobs.indexing.pending_publication ?? 0) +
    (data.jobs.indexing.queued ?? 0) +
    (data.jobs.playback.queued ?? 0)
  );
}
