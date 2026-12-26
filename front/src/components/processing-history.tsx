"use client";

import Link from "next/link";
import { RefreshCw } from "lucide-react";
import { EmptyState, formatDate, LoadError, LoadingRows, Pagination } from "@/components/feedback";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { type JobProcessingTotals, useProcessingHistory } from "@/lib/processing-metrics";
import { bytes } from "@/lib/system-health";
import { ModelCallMetrics } from "@/components/model-call-metrics";

const stageLabels: Record<string, string> = {
  prepare: "Video preparation",
  perception: "CV & activity selection",
  visual_embeddings: "Visual embeddings",
  captions: "VLM captions",
  summaries: "LLM summaries",
  text_embeddings: "Text embeddings",
  finalize: "Validation & publication",
};
const states = {
  in_progress: "In progress",
  recorded: "Recorded",
  incomplete: "Incomplete report",
  unavailable: "No valid report",
};
const modelLabels: Record<string, string> = {
  cv_model: "CV",
  tracker: "Tracker",
  visual_embedding_model: "Visual encoder",
  text_embedding_model: "Text encoder",
  vlm_model: "VLM",
  llm_model: "LLM",
};
function seconds(value: number | null) {
  return value == null
    ? "Unavailable"
    : `${value.toLocaleString(undefined, { maximumFractionDigits: 1 })} s`;
}

function ProcessingTotals({ totals }: { totals: JobProcessingTotals }) {
  const stateLabels = {
    complete: "Recorded totals",
    in_progress: "Totals so far",
    partial: "Partial totals · missing measurements",
    unavailable: "No processing measurements",
  };
  return (
    <details className="mt-4">
      <summary className="w-fit cursor-pointer rounded text-xs font-semibold text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
        Whole-video totals · {totals.attempt_count}{" "}
        {totals.attempt_count === 1 ? "attempt" : "attempts"}
      </summary>
      <p className="mt-3 text-xs leading-6 text-muted-foreground">
        {stateLabels[totals.measurement_state]}. Includes every retry for this processing revision,
        even on other history pages. A fresh Process request has separate totals.
      </p>
      <dl className="mt-3 grid gap-x-6 gap-y-4 text-xs sm:grid-cols-2 lg:grid-cols-3">
        {[
          ["Measured processing", seconds(totals.measured_processing_seconds)],
          ["Measured worker CPU", seconds(totals.measured_worker_cpu_seconds)],
          ["Maximum sampled RSS", bytes(totals.max_sampled_worker_rss_bytes)],
          ["Total admitted queue waits", seconds(totals.queue_wait_seconds)],
          ["Current queue wait", seconds(totals.pending_queue_wait_seconds)],
          ["Request-to-outcome time", seconds(totals.turnaround_seconds)],
        ].map(([label, value]) => (
          <div key={label}>
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="mt-1 font-semibold tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-3 text-xs leading-6 text-muted-foreground">
        Processing samples: {totals.measured_attempt_count}/{totals.attempt_count} attempts. Queue
        waits: {totals.queue_wait_measured_attempts}/{totals.attempt_count} attempts.
        {totals.queue_wait_measured_attempts < totals.attempt_count &&
          " Queue total is partial or unavailable."}
        {totals.measurement_state === "partial" &&
          " Missing crash samples are excluded; measured time is a lower bound."}{" "}
        Request-to-outcome time includes queueing, downtime and time before a manual retry; it is
        not model processing time. RAM is a peak, not a sum.
      </p>
      {totals.stages.length > 0 && (
        <div className="mt-3 overflow-x-auto rounded-lg border">
          <table className="w-full min-w-[440px] text-left text-xs">
            <caption className="sr-only">
              Stage times across all attempts for this processing revision
            </caption>
            <thead className="bg-muted">
              <tr>
                {["Stage", "Measured elapsed", "Worker CPU"].map((label) => (
                  <th key={label} className="px-3 py-3 font-medium">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {totals.stages.map((stage) => (
                <tr key={stage.name} className="border-t">
                  <th className="px-3 py-3 font-medium">{stageLabels[stage.name] ?? stage.name}</th>
                  <td className="px-3 py-3 tabular-nums">{seconds(stage.elapsed_seconds)}</td>
                  <td className="px-3 py-3 tabular-nums">{seconds(stage.worker_cpu_seconds)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-3 text-xs text-muted-foreground">
        Model-call coverage: {totals.model_call_measured_attempts ?? 0}/{totals.attempt_count}{" "}
        attempts. Missing or incomplete reports leave partial totals.
      </p>
      <ModelCallMetrics calls={totals.model_calls} />
    </details>
  );
}

export function ProcessingHistory() {
  const { data, error, checking, page, setPage, refresh } = useProcessingHistory();
  return (
    <section className="panel mt-6" aria-labelledby="processing-history-title">
      <div className="panel-header flex-wrap gap-3">
        <div>
          <h2 id="processing-history-title" className="panel-title">
            Processing history
          </h2>
          <p className="panel-description">
            Saved measurements for each indexing attempt · refreshes every 10 seconds while visible
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={refresh} disabled={checking}>
          <RefreshCw className="size-3.5" aria-hidden="true" />
          {checking ? "Refreshing…" : "Refresh history"}
        </Button>
      </div>
      <p className="border-b px-6 py-4 text-xs leading-6 text-muted-foreground">
        Timings and RAM below are saved samples from the worker process. They exclude native model
        servers and FFmpeg children. Expand whole-video totals to include retries; rates count newly
        committed units within each stage. Queue waits include dispatch and configuration waits.
      </p>
      {error ? (
        <LoadError message={error} retry={refresh} />
      ) : !data ? (
        <LoadingRows label="Loading processing history" />
      ) : data.items.length === 0 ? (
        <EmptyState
          title="No processing attempts yet"
          description="Measurements start when the worker admits an indexing job. Waiting jobs create no reports; the pipeline must be connected before real measurements appear."
        />
      ) : (
        <>
          {data.activity && (
            <div className="border-b px-6 py-5">
              <h3 className="text-sm font-semibold">Last 24 hours</h3>
              <dl className="mt-3 grid gap-4 text-xs sm:grid-cols-2 xl:grid-cols-4">
                {[
                  ["Attempts started", data.activity.attempts_started.toLocaleString()],
                  [
                    "Retry share of starts",
                    data.activity.attempts_started
                      ? `${((100 * data.activity.retry_attempts_started) / data.activity.attempts_started).toFixed(1)}% · ${data.activity.retry_attempts_started} retries`
                      : "No attempts started",
                  ],
                  [
                    "Successful revisions / hour",
                    `${(data.activity.jobs_succeeded / 24).toFixed(2)} · ${data.activity.jobs_succeeded} completed`,
                  ],
                  ["Revisions currently failed", data.activity.jobs_failed.toLocaleString()],
                ].map(([label, value]) => (
                  <div key={label}>
                    <dt className="text-muted-foreground">{label}</dt>
                    <dd className="mt-1 font-semibold tabular-nums">{value}</dd>
                  </div>
                ))}
              </dl>
              <p className="mt-3 text-xs leading-6 text-muted-foreground">
                All retained recordings, across every history page. Starts use admission time;
                revision outcomes use finish time. A retried revision no longer counts as failed.
                Through {formatDate(data.activity.until)}.
              </p>
            </div>
          )}
          {data.items.map((item) => (
            <article key={item.attempt_id} className="border-b px-6 py-5 last:border-0">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <Link
                    href={`/library/${item.video_id}`}
                    className="break-words text-sm font-semibold hover:text-primary"
                  >
                    {item.video_title}
                  </Link>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {item.camera_name} · Attempt {item.attempt} · Started{" "}
                    {formatDate(item.started_at)}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Badge variant={item.status === "failed" ? "destructive" : "secondary"}>
                    {item.status === "succeeded"
                      ? "Succeeded"
                      : item.status === "failed"
                        ? "Failed"
                        : "Running / awaiting recovery"}
                  </Badge>
                  <Badge variant="outline">{states[item.measurement_state]}</Badge>
                </div>
              </div>
              <dl className="mt-4 grid gap-4 rounded-lg bg-muted/50 p-4 text-xs sm:grid-cols-2 xl:grid-cols-4">
                <div>
                  <dt className="text-muted-foreground">Queue wait before this attempt</dt>
                  <dd className="mt-1 font-semibold tabular-nums">
                    {seconds(item.queue_wait_seconds)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Measured elapsed time</dt>
                  <dd className="mt-1 font-semibold tabular-nums">
                    {seconds(item.elapsed_seconds)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Worker CPU time</dt>
                  <dd className="mt-1 font-semibold tabular-nums">
                    {seconds(item.worker_cpu_seconds)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Maximum sampled worker RSS</dt>
                  <dd className="mt-1 font-semibold tabular-nums">
                    {bytes(item.max_sampled_worker_rss_bytes)}
                  </dd>
                </div>
              </dl>
              <p className="mt-3 text-xs leading-6 text-muted-foreground">
                {item.recorded_at
                  ? `Last saved ${formatDate(item.recorded_at)}.`
                  : "No valid measurement snapshot was saved."}
                {item.measurement_state === "incomplete" &&
                  " The final sample is missing or the worker lost its claim; these values do not cover the full attempt."}
                {item.finished_at && ` Attempt finished ${formatDate(item.finished_at)}.`}
              </p>
              {item.job_totals && <ProcessingTotals totals={item.job_totals} />}
              <ModelCallMetrics calls={item.model_calls} />
              {item.stages.length > 0 && (
                <details className="mt-3">
                  <summary className="w-fit cursor-pointer rounded text-xs font-semibold text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
                    Stage measurements & model versions
                  </summary>
                  <div className="mt-3 overflow-x-auto rounded-lg border">
                    <table className="w-full min-w-[800px] text-left text-xs">
                      <caption className="sr-only">
                        Saved stage measurements for {item.video_title}, attempt {item.attempt}
                      </caption>
                      <thead className="bg-muted">
                        <tr>
                          {[
                            "Stage",
                            "Status",
                            "New units",
                            "Batches",
                            "Elapsed",
                            "CPU",
                            "Units / second",
                            "Sampled RSS",
                          ].map((label) => (
                            <th key={label} className="px-3 py-3 font-medium">
                              {label}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {item.stages.map((stage) => (
                          <tr key={stage.name} className="border-t">
                            <th className="px-3 py-3 font-medium">
                              {stageLabels[stage.name] ?? stage.name}
                              {stage.resumed && (
                                <span className="mt-1 block font-normal text-muted-foreground">
                                  Resumed
                                </span>
                              )}
                            </th>
                            <td className="px-3 py-3">
                              {stage.status === "skipped_completed"
                                ? "Already completed"
                                : stage.status.replaceAll("_", " ")}
                            </td>
                            <td className="px-3 py-3 tabular-nums">
                              {stage.new_committed_units == null || !stage.unit
                                ? "Unavailable"
                                : `${stage.new_committed_units.toLocaleString()} ${stage.unit}`}
                            </td>
                            <td className="px-3 py-3 tabular-nums">
                              {stage.committed_batches ?? "—"}
                            </td>
                            <td className="px-3 py-3 tabular-nums">
                              {seconds(stage.elapsed_seconds)}
                            </td>
                            <td className="px-3 py-3 tabular-nums">
                              {seconds(stage.worker_cpu_seconds)}
                            </td>
                            <td className="px-3 py-3 tabular-nums">
                              {stage.new_committed_units_per_second == null || !stage.unit
                                ? "Unavailable"
                                : `${stage.new_committed_units_per_second.toFixed(2)} ${stage.unit}/s`}
                            </td>
                            <td className="px-3 py-3 tabular-nums">
                              {bytes(stage.max_sampled_worker_rss_bytes)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {item.environment && (
                    <p className="mt-3 text-xs leading-6 text-muted-foreground">
                      Worker: {item.environment.system} / {item.environment.machine} · Python{" "}
                      {item.environment.python} · OS-visible CPUs:{" "}
                      {item.environment.visible_cpu_count ?? "unknown"}
                    </p>
                  )}
                  <dl className="mt-3 grid gap-2 text-xs sm:grid-cols-2">
                    {Object.entries(item.models).map(([name, model]) => (
                      <div key={name} className="min-w-0">
                        <dt className="font-medium">{modelLabels[name] ?? name}</dt>
                        <dd className="mt-1 break-words text-muted-foreground">
                          {model.model_id} · {model.model_version}
                          {model.prompt_version && ` · Prompt ${model.prompt_version}`}
                        </dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
            </article>
          ))}
          <Pagination
            page={page}
            pageSize={data.page_size}
            total={data.total}
            onPage={setPage}
            busy={checking}
          />
        </>
      )}
    </section>
  );
}
