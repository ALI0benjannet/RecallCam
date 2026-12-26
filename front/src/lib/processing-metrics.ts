"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/components/auth-provider";
import { notifyError } from "@/components/feedback";
import { errorMessage, request } from "@/lib/api-client";

export type ModelCallTotals = {
  role: "vlm" | "llm";
  requests: number;
  failures: number;
  elapsed_seconds: number;
  max_latency_seconds: number;
  input_tokens: number | null;
  output_tokens: number | null;
  input_usage_requests: number;
  output_usage_requests: number;
};
export type ProcessingActivity = {
  since: string;
  until: string;
  attempts_started: number;
  retry_attempts_started: number;
  jobs_succeeded: number;
  jobs_failed: number;
};
export type StageMeasurement = {
  name: string;
  status: "running" | "succeeded" | "failed" | "skipped_completed";
  resumed: boolean | null;
  committed_batches: number | null;
  new_committed_units: number | null;
  unit: string | null;
  elapsed_seconds: number | null;
  worker_cpu_seconds: number | null;
  new_committed_units_per_second: number | null;
  max_sampled_worker_rss_bytes: number | null;
};
export type AttemptMeasurement = {
  attempt_id: string;
  job_id: string;
  video_id: string;
  video_title: string;
  camera_name: string;
  attempt: number;
  status: "running" | "succeeded" | "failed";
  measurement_state: "in_progress" | "recorded" | "incomplete" | "unavailable";
  started_at: string;
  finished_at: string | null;
  recorded_at: string | null;
  queue_wait_seconds: number | null;
  job_totals: JobProcessingTotals | null;
  elapsed_seconds: number | null;
  worker_cpu_seconds: number | null;
  max_sampled_worker_rss_bytes: number | null;
  environment: null | {
    system: string;
    machine: string;
    python: string;
    visible_cpu_count: number | null;
  };
  models: Record<
    string,
    { model_id: string; model_version: string; prompt_version: string | null }
  >;
  stages: StageMeasurement[];
  model_calls?: ModelCallTotals[] | null;
};
export type JobProcessingTotals = {
  index_revision_id: string;
  status: string;
  attempt_count: number;
  measured_attempt_count: number;
  measurement_state: "complete" | "in_progress" | "partial" | "unavailable";
  measured_processing_seconds: number | null;
  measured_worker_cpu_seconds: number | null;
  max_sampled_worker_rss_bytes: number | null;
  queue_wait_seconds: number | null;
  queue_wait_measured_attempts: number;
  pending_queue_wait_seconds: number | null;
  turnaround_seconds: number | null;
  model_calls?: ModelCallTotals[] | null;
  model_call_measured_attempts: number;
  stages: {
    name: string;
    measured_attempts: number;
    elapsed_seconds: number | null;
    worker_cpu_seconds: number | null;
  }[];
};
type ProcessingHistory = {
  items: AttemptMeasurement[];
  page: number;
  page_size: number;
  total: number;
  served_at: string;
  activity?: ProcessingActivity | null;
};

export function useProcessingHistory() {
  const { user } = useAuth();
  const allowed = !!user?.permissions.includes("models:manage");
  const [data, setData] = useState<ProcessingHistory | null>(null);
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const manual = useRef(false);
  const reported = useRef(false);
  useEffect(() => {
    if (!allowed) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    let controller: AbortController | undefined;
    setData(null);
    setError("");
    const visibility = () => {
      setData(null);
      if (!document.hidden) setRevision((value) => value + 1);
    };
    document.addEventListener("visibilitychange", visibility);
    async function load() {
      if (!active) return;
      if (document.hidden) {
        timer = setTimeout(load, 10000);
        return;
      }
      controller = new AbortController();
      const timeout = setTimeout(() => controller?.abort(), 8000);
      setChecking(true);
      try {
        const result = await request<ProcessingHistory>(
          `/api/services/processing-metrics?page=${page}&page_size=10`,
          { signal: controller.signal },
        );
        if (!active || document.hidden) return;
        const lastPage = Math.max(1, Math.ceil(result.total / result.page_size));
        if (page > lastPage) {
          setPage(lastPage);
          return;
        }
        setData(result);
        setError("");
        reported.current = false;
        if (manual.current) toast.success("Processing history refreshed.");
      } catch (err) {
        if (!active) return;
        setData(null);
        setError(errorMessage(err));
        if (!reported.current || manual.current) notifyError(err);
        reported.current = true;
      } finally {
        clearTimeout(timeout);
        if (active) {
          manual.current = false;
          setChecking(false);
          timer = setTimeout(load, 10000);
        }
      }
    }
    void load();
    return () => {
      active = false;
      controller?.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [allowed, user?.user_id, page, revision]);
  function refresh() {
    manual.current = true;
    setRevision((value) => value + 1);
  }
  return { data: allowed ? data : null, error, checking, page, setPage, refresh };
}
