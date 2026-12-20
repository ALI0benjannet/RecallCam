"use client";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, Clock3, FileVideo, ListOrdered, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "@/components/auth-provider";
import {
  EmptyState,
  formatDate,
  LoadError,
  LoadingRows,
  notifyError,
  PageHeading,
  Pagination,
} from "@/components/feedback";
import { IndexingStatus } from "@/components/indexing-action";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, errorMessage } from "@/lib/api-client";
import { formatDuration, formatRecorded } from "@/lib/media";
import { indexingStatusLabels, type IndexingJob, type JobStatus, type JobPage } from "@/lib/types";

const stageLabels: Record<string, string> = {
  prepare: "Video preparation",
  perception: "Computer vision & events",
  visual_embeddings: "Visual embeddings",
  captions: "VLM captions",
  summaries: "LLM summaries",
  text_embeddings: "Text embeddings",
  finalize: "Validation & publication",
};

const consumerMessages: Record<JobPage["consumer"], [string, string]> = {
  waiting_for_stages: [
    "Worker connected · indexing paused",
    "The full indexing pipeline and publication are not connected yet. Recordings keep their place in the queue.",
  ],
  waiting_for_configuration: [
    "Waiting for processing settings",
    "The next recording needs versioned camera and model settings before processing can start.",
  ],
  waiting_for_dispatch: [
    "Waiting for dispatch",
    "The worker is checking the first recording’s queue entry.",
  ],
  offline: [
    "No recent indexing heartbeat",
    "Check the worker service. Saved requests remain in the queue.",
  ],
  unknown: [
    "Indexing status unavailable",
    "The worker heartbeat could not be checked. Saved jobs are listed below.",
  ],
  idle: ["Indexing worker ready", "The worker is waiting for the next recording."],
  running: [
    "Indexing in progress",
    "One recording runs at a time. The table shows the last saved progress.",
  ],
  recovering: [
    "Checking an interrupted job",
    "The worker is checking whether the recording can resume from saved progress.",
  ],
  interrupted: ["Indexing interrupted", "Check the recording’s status before retrying."],
  invalid_inputs: [
    "Recording settings need attention",
    "Check the source and processing settings for the failed job.",
  ],
};

export default function QueuePage() {
  const { user } = useAuth();
  const allowed = !!user?.permissions.includes("jobs:manage");
  const [data, setData] = useState<JobPage | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState("all");
  const [revision, setRevision] = useState(0);
  const [updated, setUpdated] = useState<string | null>(null);
  const [retrying, setRetrying] = useState<string | null>(null);
  const retryLock = useRef(false);
  const [configuring, setConfiguring] = useState<string | null>(null);
  const configurationLock = useRef(false);

  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let initial = true;
    setBusy(true);
    setError("");
    async function load() {
      try {
        const params = new URLSearchParams({ page: String(page), page_size: "20" });
        if (filter !== "all") params.set("status", filter);
        const result = await api.jobs(params, controller.signal);
        if (controller.signal.aborted) return;
        const last = Math.max(1, Math.ceil(result.total / 20));
        if (page > last) {
          setPage(last);
          return;
        }
        setData(result);
        setError("");
        setUpdated(new Date().toISOString());
      } catch (err) {
        if (controller.signal.aborted) return;
        setError(errorMessage(err));
        if (initial) notifyError(err);
        else
          toast.error("Queue updates interrupted. Retrying automatically.", { id: "queue-poll" });
      } finally {
        if (!controller.signal.aborted) {
          setBusy(false);
          initial = false;
          timer = setTimeout(() => void load(), 5000);
        }
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [allowed, user?.user_id, page, filter, revision]);

  async function retry(job: IndexingJob) {
    if (retryLock.current) return;
    retryLock.current = true;
    setRetrying(job.job_id);
    try {
      await api.retryJob(job.job_id);
      toast.success("Retry requested. The job is waiting for dispatch.");
      setRevision((value) => value + 1);
    } catch (err) {
      notifyError(err);
    } finally {
      retryLock.current = false;
      setRetrying(null);
    }
  }
  async function resolveConfiguration(job: IndexingJob) {
    if (configurationLock.current) return;
    configurationLock.current = true;
    setConfiguring(job.job_id);
    try {
      const updatedJob = await api.resolveJobConfiguration(job.job_id);
      if (updatedJob.configuration_ready) {
        toast.success("Processing settings captured. Pipeline readiness is checked separately.");
      } else {
        toast.info("Configuration saved. Complete the listed settings, then resolve again.");
      }
      setRevision((value) => value + 1);
    } catch (err) {
      notifyError(err);
    } finally {
      configurationLock.current = false;
      setConfiguring(null);
    }
  }
  if (!allowed) return null;
  const [title, description] =
    consumerMessages[data?.consumer ?? "unknown"] ?? consumerMessages.unknown;
  return (
    <>
      <PageHeading
        title="Processing queue"
        description="Track recording requests and see which video is next."
        action={
          <Button asChild variant="outline">
            <Link href="/library">
              <FileVideo className="size-4" />
              Choose a recording
            </Link>
          </Button>
        }
      />
      {data && !error && (
        <section
          role="status"
          className="mb-6 flex items-start gap-3 rounded-xl border bg-sage p-5 text-sm"
        >
          <Clock3 className="mt-0.5 size-5 shrink-0 text-primary" aria-hidden="true" />
          <div>
            <h2 className="font-semibold">{title}</h2>
            <p className="mt-1 max-w-3xl text-xs leading-6 text-muted-foreground">{description}</p>
          </div>
        </section>
      )}
      <section className="table-shell">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">
              Recording jobs
              {data && !busy && !error && (
                <span className="ml-2 rounded-md bg-muted px-2 py-0.5 text-[11px] text-muted-foreground">
                  {data.total}
                </span>
              )}
            </h2>
            <p className="panel-description">
              One video per job. Waiting videos follow enqueue order.
            </p>
          </div>
          <ListOrdered className="size-5 text-primary" strokeWidth={1.5} aria-hidden="true" />
        </div>
        <div className="list-toolbar flex-wrap gap-3">
          <Select
            value={filter}
            onValueChange={(value) => {
              setFilter(value);
              setPage(1);
            }}
          >
            <SelectTrigger className="w-52" aria-label="Filter jobs by status">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">All jobs</SelectItem>
              {(
                Object.keys(indexingStatusLabels).filter(
                  (status) => status !== "not_indexed",
                ) as JobStatus[]
              ).map((status) => (
                <SelectItem key={status} value={status}>
                  {indexingStatusLabels[status]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <div className="ml-auto flex items-center gap-3">
            <p className="text-[11px] text-muted-foreground">
              {updated ? `Updated ${formatDate(updated)}` : "Updates every 5 seconds"}
            </p>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Refresh queue"
              disabled={busy}
              onClick={() => setRevision((value) => value + 1)}
            >
              <RefreshCw className="size-4" />
            </Button>
          </div>
        </div>
        {busy ? (
          <LoadingRows label="Loading processing jobs" />
        ) : error ? (
          <LoadError message={error} retry={() => setRevision((value) => value + 1)} />
        ) : !data?.items.length ? (
          <EmptyState
            title={filter === "all" ? "No processing requests yet" : "No jobs with this status"}
            description={
              filter === "all"
                ? "Choose Process on a stored recording to add it to the queue. Uploading alone creates no job."
                : "Choose another status or return to all jobs."
            }
            action={
              filter === "all" ? (
                <Button asChild variant="outline">
                  <Link href="/library">Open recording library</Link>
                </Button>
              ) : undefined
            }
          />
        ) : (
          <>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-5">Recording</TableHead>
                  <TableHead>Camera & capture time</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Stage & progress</TableHead>
                  <TableHead>Processing settings</TableHead>
                  <TableHead className="pr-5 text-right">Action</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.items.map((job) => (
                  <TableRow key={job.job_id}>
                    <TableCell className="pl-5">
                      <Link
                        href={`/library/${job.video.video_id}`}
                        className="group flex items-center gap-3"
                      >
                        <span className="relative grid h-12 w-20 shrink-0 place-items-center overflow-hidden rounded-md border bg-muted">
                          <FileVideo className="size-5 text-primary" aria-hidden="true" />
                          {job.video.thumbnail_url && (
                            <img
                              src={job.video.thumbnail_url}
                              alt=""
                              referrerPolicy="no-referrer"
                              className="absolute inset-0 h-full w-full bg-muted object-contain"
                              onError={(event) => {
                                event.currentTarget.style.display = "none";
                              }}
                            />
                          )}
                        </span>
                        <span className="min-w-0">
                          <span className="block max-w-60 truncate text-[13px] font-semibold group-hover:text-primary">
                            {job.video.title}
                          </span>
                          <span className="mt-1 block max-w-60 truncate text-[11px] text-muted-foreground">
                            {job.video.original_filename} ·{" "}
                            {formatDuration(job.video.duration_seconds)}
                          </span>
                        </span>
                      </Link>
                    </TableCell>
                    <TableCell className="text-xs">
                      <p className="font-medium">{job.video.camera.name}</p>
                      <p className="mt-1.5 whitespace-nowrap text-[11px] text-muted-foreground">
                        {formatRecorded(job.video.recording_start, job.video.recording_timezone)}
                      </p>
                      <p className="mt-1 text-[10px] text-muted-foreground">
                        {job.video.recording_timezone}
                      </p>
                    </TableCell>
                    <TableCell>
                      <IndexingStatus status={job.status} />
                      {job.position !== null && (
                        <p className="mt-2 text-[11px] text-muted-foreground">
                          Waiting position {job.position}
                        </p>
                      )}
                      <p className="mt-2 text-[11px] text-muted-foreground">
                        {job.attempts
                          ? `${job.attempts} execution attempt${job.attempts === 1 ? "" : "s"}`
                          : "Not started"}
                      </p>
                    </TableCell>
                    <TableCell className="max-w-sm text-xs">
                      <p className="font-medium">
                        {job.current_stage
                          ? (stageLabels[job.current_stage] ?? job.current_stage)
                          : job.status === "pending_publication"
                            ? "Awaiting dispatch"
                            : job.status === "failed"
                              ? "Stopped before stage"
                              : job.status === "succeeded"
                                ? "Index published"
                                : job.status === "running"
                                  ? "Starting"
                                  : "Awaiting start"}
                      </p>
                      {job.unit && (
                        <p className="mt-2 text-[11px] tabular-nums text-muted-foreground">
                          {job.processed_units.toLocaleString()}
                          {job.total_units !== null
                            ? ` / ${job.total_units.toLocaleString()}`
                            : ""}{" "}
                          {job.unit}
                        </p>
                      )}
                      {job.total_units !== null && job.total_units > 0 && (
                        <progress
                          className="mt-2 h-1.5 w-36 accent-primary"
                          value={Math.min(job.processed_units, job.total_units)}
                          max={job.total_units}
                          aria-label={`${job.video.title} stage progress`}
                        />
                      )}
                      {job.last_error && (
                        <p className="mt-2 max-w-64 break-words text-[11px] leading-5 text-destructive">
                          {job.last_error}
                        </p>
                      )}
                    </TableCell>
                    <TableCell className="max-w-xs text-xs">
                      <p className="font-medium">
                        {job.configuration_ready ? "Settings captured" : "Configuration pending"}
                      </p>
                      {job.configuration_profile && (
                        <p className="mt-1 break-words text-[11px] text-muted-foreground">
                          Profile: {job.configuration_profile}
                        </p>
                      )}
                      {job.configuration_pending.length > 0 && (
                        <ul className="mt-2 space-y-1 text-[11px] leading-5 text-muted-foreground">
                          {job.configuration_pending.map((reason) => (
                            <li key={reason}>{reason}</li>
                          ))}
                        </ul>
                      )}
                    </TableCell>
                    <TableCell className="pr-5 text-right">
                      {job.status === "failed" ? (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={retrying !== null}
                          onClick={() => void retry(job)}
                        >
                          <RefreshCw className="size-3.5" />
                          {retrying === job.job_id ? "Retrying…" : "Retry"}
                        </Button>
                      ) : !job.configuration_ready &&
                        job.attempts === 0 &&
                        (job.status === "queued" || job.status === "pending_publication") ? (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={configuring !== null}
                          onClick={() => void resolveConfiguration(job)}
                        >
                          <RefreshCw className="size-3.5" />
                          {configuring === job.job_id ? "Resolving…" : "Resolve settings"}
                        </Button>
                      ) : (
                        <Button asChild variant="ghost" size="icon">
                          <Link
                            href={`/library/${job.video.video_id}`}
                            aria-label={`Open ${job.video.title}`}
                          >
                            <ArrowUpRight className="size-4" />
                          </Link>
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <Pagination page={page} pageSize={20} total={data.total} onPage={setPage} busy={busy} />
          </>
        )}
      </section>
    </>
  );
}
