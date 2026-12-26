"use client";

import Link from "next/link";
import {
  Activity,
  CircleCheck,
  CircleHelp,
  CircleX,
  Clock3,
  Cpu,
  HardDrive,
  MemoryStick,
  RefreshCw,
} from "lucide-react";
import { PageHeading, LoadError, LoadingRows } from "@/components/feedback";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { ProcessingHistory } from "@/components/processing-history";
import { ResourceHistory } from "@/components/resource-history";
import { bytes, useSystemHealth, waiting } from "@/lib/system-health";

type ServiceRow = {
  name: string;
  status: string;
  message: string;
  phase?: string | null;
  checked_at?: string | null;
  source?: string | null;
};

function Meter({
  title,
  value,
  detail,
  percent,
  icon: Icon,
}: {
  title: string;
  value: string;
  detail: string;
  percent?: number | null;
  icon: typeof Cpu;
}) {
  return (
    <section className="panel p-6">
      <div className="flex items-center gap-2 text-primary">
        <Icon className="size-4" aria-hidden="true" />
        <h2 className="text-xs font-semibold">{title}</h2>
      </div>
      <p className="mt-5 text-3xl font-semibold tabular-nums tracking-tight">{value}</p>
      <div className="my-4 h-1.5 overflow-hidden rounded-full bg-muted" aria-hidden="true">
        <div
          className="h-full rounded-full bg-primary transition-[width] motion-reduce:transition-none"
          style={{ width: `${Math.min(100, Math.max(0, percent ?? 0))}%` }}
        />
      </div>
      <p className="text-xs leading-6 text-muted-foreground">{detail}</p>
    </section>
  );
}

const labels: Record<string, string> = {
  postgres: "PostgreSQL",
  redis: "Redis",
  qdrant: "Qdrant",
  storage: "Object storage",
  vlm: "VLM server",
  llm: "LLM server",
};
export default function SystemHealthPage() {
  const { data, error, checking, refresh, allowed, modelChecking, checkModels } = useSystemHealth();
  if (!allowed) return null;
  const modelRows = data?.models
    ? Object.entries(data.models).map(([name, value]) => ({
        name,
        status: value.status ?? "not_checked",
        message: value.message,
        phase: value.phase,
        checked_at: value.checked_at,
        source: value.source,
      }))
    : [];
  const snapshot = data?.telemetry.snapshot;
  const r = snapshot?.resources;
  const fresh = data?.telemetry.state === "fresh";
  const serviceRows: ServiceRow[] = data
    ? [
        {
          name: "backend",
          status: "healthy",
          message: "This authenticated API request succeeded.",
        },
        {
          name: "worker",
          status: fresh ? "healthy" : "not_checked",
          message: `Indexing consumer: ${data.consumer.replaceAll("_", " ")}. Connection does not imply indexing readiness.`,
        },
        ...(snapshot?.services ?? []).filter(
          (item) => !data.models || (item.name !== "llm" && item.name !== "vlm"),
        ),
        ...modelRows,
      ]
    : [];
  const memoryPercent =
    r?.container_memory_bytes != null && r.container_memory_limit_bytes
      ? (r.container_memory_bytes / r.container_memory_limit_bytes) * 100
      : null;
  const diskPercent =
    r?.scratch_used_bytes != null && r.scratch_total_bytes
      ? (r.scratch_used_bytes / r.scratch_total_bytes) * 100
      : null;
  return (
    <>
      <PageHeading
        title="System health"
        description="Resource metrics, job activity and last observed model responses."
        action={
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={refresh} disabled={checking}>
              <RefreshCw className="size-4" aria-hidden="true" />
              {checking ? "Refreshing…" : "Refresh metrics"}
            </Button>
            <Button
              variant="outline"
              onClick={() => void checkModels(["llm", "vlm"])}
              disabled={modelChecking.length > 0}
            >
              <RefreshCw className="size-4" aria-hidden />
              {modelChecking.length ? "Checking models…" : "Check models"}
            </Button>
          </div>
        }
      />
      {error ? (
        <LoadError message={error} retry={refresh} />
      ) : !data ? (
        <LoadingRows label="Loading system health" />
      ) : (
        <>
          <div className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card px-5 py-4 text-xs">
            <span className="flex items-center gap-2">
              <Clock3 className="size-4 text-muted-foreground" aria-hidden="true" />
              Polls every 5 seconds while visible
            </span>
            <span className="text-muted-foreground">
              API response: {new Date(data.served_at).toLocaleTimeString()} · Worker sample:{" "}
              {snapshot ? new Date(snapshot.collected_at).toLocaleTimeString() : "unavailable"}
            </span>
            <Badge variant={fresh ? "secondary" : "outline"}>
              {fresh
                ? "Fresh worker sample"
                : data.telemetry.state === "stale"
                  ? "Stale worker sample"
                  : "Worker telemetry unavailable"}
            </Badge>
          </div>
          {!fresh && (
            <p
              role="status"
              className="mb-6 rounded-xl border border-destructive/30 bg-card p-4 text-sm leading-6"
            >
              {snapshot
                ? "Worker measurements below are old and cannot confirm current health."
                : "No valid recent worker sample is available. Check the worker and Redis connection."}{" "}
              Job counts below come from the current database request.
            </p>
          )}
          <div className="grid gap-4 md:grid-cols-3">
            <Meter
              title="Container CPU"
              icon={Cpu}
              value={
                r?.container_cpu_percent == null
                  ? "Unavailable"
                  : `${r.container_cpu_percent.toFixed(1)}%`
              }
              percent={fresh ? r?.container_cpu_percent : null}
              detail="Worker container cgroup usage, normalized to its CPU capacity. First sample or unsupported counters: unavailable."
            />
            <Meter
              title="Container memory"
              icon={MemoryStick}
              value={bytes(r?.container_memory_bytes)}
              percent={fresh ? memoryPercent : null}
              detail={`Container limit: ${bytes(r?.container_memory_limit_bytes)}. Parent worker process RSS: ${bytes(r?.worker_rss_bytes)}.`}
            />
            <Meter
              title="Scratch filesystem"
              icon={HardDrive}
              value={bytes(r?.scratch_used_bytes)}
              percent={fresh ? diskPercent : null}
              detail={`Used on the filesystem backing worker scratch. Capacity: ${bytes(r?.scratch_total_bytes)}. Shared filesystem usage, not footage size.`}
            />
          </div>
          <p className="my-4 text-xs leading-6 text-muted-foreground">
            These measurements describe the worker’s Linux container and mounted filesystem. They
            exclude native model servers and do not measure your physical Mac or Windows host.
            Missing counters stay unavailable.
          </p>
          <ResourceHistory data={data} />
          <div className="mt-7 grid items-start gap-6 xl:grid-cols-[1.1fr_1fr]">
            <section className="panel min-w-0">
              <div className="panel-header">
                <div>
                  <h2 className="panel-title">Service connections</h2>
                  <p className="panel-description">
                    Infrastructure checks and last observed model responses
                  </p>
                </div>
                <Activity className="size-4 text-primary" aria-hidden="true" />
              </div>
              <div className="divide-y">
                {serviceRows.map((service) => {
                  const modelName =
                    service.name === "llm" || service.name === "vlm" ? service.name : null;
                  const valid =
                    service.name === "backend" || (modelName !== null && !!data.models) || fresh;
                  const status = valid ? service.status : "not_checked";
                  const phase =
                    "phase" in service && typeof service.phase === "string" ? service.phase : null;
                  const Icon =
                    status === "healthy"
                      ? CircleCheck
                      : status === "unhealthy"
                        ? CircleX
                        : CircleHelp;
                  return (
                    <div key={service.name} className="flex items-start gap-3 px-6 py-4">
                      <Icon
                        aria-hidden="true"
                        className={`mt-0.5 size-4 shrink-0 ${status === "healthy" ? "text-primary" : status === "unhealthy" ? "text-destructive" : "text-muted-foreground"}`}
                      />
                      <div className="min-w-0 flex-1">
                        <h3 className="text-xs font-semibold">
                          {labels[service.name] ??
                            (service.name === "backend" ? "Backend API" : "Worker collector")}
                        </h3>
                        <p className="mt-1.5 text-xs leading-5 text-muted-foreground">
                          {service.message}
                        </p>
                        {"checked_at" in service && (
                          <p className="mt-2 text-[10px] leading-5 text-muted-foreground">
                            {service.checked_at
                              ? `Observed ${new Date(service.checked_at).toLocaleString()} · ${service.source === "manual" ? "manual check" : "model request"}`
                              : "Not checked yet"}
                          </p>
                        )}
                      </div>
                      {modelName && (
                        <Button
                          size="icon-lg"
                          variant="ghost"
                          aria-label={`Check ${modelName.toUpperCase()} now`}
                          disabled={modelChecking.length > 0}
                          onClick={() => void checkModels([modelName])}
                        >
                          <RefreshCw
                            className={`size-4 ${modelChecking.includes(modelName) ? "animate-spin motion-reduce:animate-none" : ""}`}
                            aria-hidden
                          />
                        </Button>
                      )}
                      <span className="text-[10px] capitalize text-muted-foreground">
                        {!valid
                          ? "Stale / unknown"
                          : phase
                            ? phase.replaceAll("_", " ")
                            : status === "not_checked"
                              ? "Not checked"
                              : status === "healthy"
                                ? "Reachable"
                                : "Unhealthy"}
                      </span>
                    </div>
                  );
                })}
              </div>
            </section>
            <div className="min-w-0 space-y-6">
              <section className="panel">
                <div className="panel-header">
                  <div>
                    <h2 className="panel-title">Job activity</h2>
                    <p className="panel-description">
                      {waiting(data)} waiting · PostgreSQL durable states
                    </p>
                  </div>
                  <Link className="subtle-link" href="/queue">
                    Open queue
                  </Link>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[420px] text-left text-xs">
                    <caption className="sr-only">
                      Current durable indexing and playback job counts
                    </caption>
                    <thead>
                      <tr className="border-b text-muted-foreground">
                        <th className="px-5 py-3 font-medium">Work</th>
                        <th className="px-3 py-3 font-medium">Waiting</th>
                        <th className="px-3 py-3 font-medium">Running</th>
                        <th className="px-3 py-3 font-medium">Failed</th>
                        <th className="px-3 py-3 font-medium">Done</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(["indexing", "playback"] as const).map((kind) => {
                        const counts = data.jobs[kind];
                        return (
                          <tr key={kind} className="border-b last:border-0">
                            <th className="px-5 py-4 font-medium capitalize">{kind}</th>
                            <td className="px-3 py-4 tabular-nums">
                              {(counts.queued ?? 0) + (counts.pending_publication ?? 0)}
                            </td>
                            <td className="px-3 py-4 tabular-nums">{counts.running ?? 0}</td>
                            <td className="px-3 py-4 tabular-nums">{counts.failed ?? 0}</td>
                            <td className="px-3 py-4 tabular-nums">{counts.succeeded ?? 0}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
                <div className="border-t px-6 py-4 text-xs leading-6 text-muted-foreground">
                  Consumer: {data.consumer.replaceAll("_", " ")}. Waiting includes dispatch-pending
                  requests. Failed and done counts cover retained job records.
                </div>
                {data.active_jobs.length ? (
                  <ul className="divide-y border-t">
                    {data.active_jobs.map((job) => (
                      <li key={job.job_id} className="px-6 py-4">
                        <p className="truncate text-xs font-semibold">{job.title}</p>
                        <p className="mt-2 text-xs text-muted-foreground">
                          {job.current_stage?.replaceAll("_", " ") ?? "Starting"} ·{" "}
                          {job.processed_units ?? "Unknown"} / {job.total_units ?? "unknown"}{" "}
                          {job.unit ?? "units"}
                        </p>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="border-t px-6 py-4 text-xs text-muted-foreground">
                    No indexing job is marked running.
                  </p>
                )}
              </section>
              <section className="panel p-6">
                <h2 className="panel-title">Registered media</h2>
                <dl className="mt-5 space-y-3 text-xs">
                  <div className="flex justify-between gap-3">
                    <dt className="text-muted-foreground">Ready original recordings</dt>
                    <dd className="font-semibold tabular-nums">
                      {bytes(data.registered_storage.original_bytes)}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-3">
                    <dt className="text-muted-foreground">Registered artifacts</dt>
                    <dd className="font-semibold tabular-nums">
                      {bytes(data.registered_storage.artifact_bytes)}
                    </dd>
                  </div>
                </dl>
                <p className="mt-5 text-xs leading-6 text-muted-foreground">
                  Database-recorded sizes. Bucket capacity, unregistered objects, vectors and
                  database files are not included.
                </p>
              </section>
            </div>
          </div>
        </>
      )}
      <ProcessingHistory />
    </>
  );
}
