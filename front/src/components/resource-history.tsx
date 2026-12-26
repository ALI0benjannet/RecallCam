import type { Health } from "@/lib/system-health";
import { bytes } from "@/lib/system-health";
import { resourceSegments } from "@/lib/resource-history";

type Sample = NonNullable<Health["resource_history"]>["samples"][number];
const time = (value: string) => new Date(value).toLocaleTimeString();

function ResourceChart({ samples, memory = false }: { samples: Sample[]; memory?: boolean }) {
  const title = memory ? "Container memory" : "Container CPU";
  const values = samples.map((sample) => ({
    time: Date.parse(sample.collected_at),
    value: memory
      ? sample.resources.container_memory_bytes
      : sample.resources.container_cpu_percent,
  }));
  const known = values.flatMap((point) => (point.value == null ? [] : [point.value]));
  const ceiling = memory ? Math.max(1, ...known) : 100;
  const segments = resourceSegments(values, ceiling);
  return (
    <figure className="min-w-0">
      <figcaption className="flex items-baseline justify-between gap-4 text-sm font-semibold">
        {title}
        <span className="text-xs font-normal text-muted-foreground">
          {memory ? bytes(ceiling) : "100%"}
        </span>
      </figcaption>
      {!known.length ? (
        <p className="flex h-40 items-center text-sm text-muted-foreground">
          This counter is unavailable on the worker.
        </p>
      ) : (
        <svg
          viewBox="0 0 600 130"
          className="mt-3 h-40 w-full text-primary"
          role="img"
          aria-label={`${title} over time. Exact samples are available in the table below.`}
        >
          <path
            d="M6 6H594 M6 65H594 M6 124H594"
            className="stroke-border"
            strokeWidth="1"
            fill="none"
          />
          {segments.map((segment, index) =>
            segment.length === 1 ? (
              <circle key={index} cx={segment[0].x} cy={segment[0].y} r="3" fill="currentColor" />
            ) : (
              <polyline
                key={index}
                points={segment.map((p) => `${p.x},${p.y}`).join(" ")}
                stroke="currentColor"
                strokeWidth="2"
                fill="none"
                vectorEffect="non-scaling-stroke"
              />
            ),
          )}
        </svg>
      )}
      <div className="flex justify-between gap-3 text-xs tabular-nums text-muted-foreground">
        <span>0 · {time(samples[0].collected_at)}</span>
        <span>{time(samples.at(-1)!.collected_at)}</span>
      </div>
    </figure>
  );
}

export function ResourceHistory({ data }: { data: Health }) {
  const samples = data.resource_history?.samples ?? [];
  return (
    <section className="panel mt-6" aria-labelledby="resource-history-title">
      <div className="panel-header">
        <div>
          <h2 id="resource-history-title" className="panel-title">
            Resource history
          </h2>
          <p className="panel-description">
            Worker container · up to 360 samples from the last hour
          </p>
        </div>
      </div>
      <div className="p-6">
        {data.resource_history?.state !== "available" ? (
          <p role="status" className="text-sm leading-6 text-muted-foreground">
            Resource history could not be read. Check Redis and refresh metrics; the other health
            panels remain available.
          </p>
        ) : !samples.length ? (
          <p className="text-sm leading-6 text-muted-foreground">
            No recent resource samples. History fills while the media worker and Redis are
            available; it expires after an hour without collection.
          </p>
        ) : (
          <>
            <p className="mb-5 text-xs leading-6 text-muted-foreground">
              {data.telemetry.state !== "fresh" &&
                "The current worker snapshot is unavailable or stale. "}
              Collected {time(samples[0].collected_at)}–{time(samples.at(-1)!.collected_at)} ·{" "}
              {samples.length} samples. Gaps and unavailable counters are left open. Memory uses the
              observed peak as its scale.
            </p>
            <div className="grid gap-8 md:grid-cols-2">
              <ResourceChart samples={samples} />
              <ResourceChart samples={samples} memory />
            </div>
            <details className="mt-6">
              <summary className="w-fit cursor-pointer rounded text-xs font-semibold text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
                View exact resource samples
              </summary>
              <div className="mt-3 max-h-72 overflow-auto rounded-lg border">
                <table className="w-full min-w-[440px] text-left text-xs tabular-nums">
                  <caption className="sr-only">Worker container samples, newest first</caption>
                  <thead className="sticky top-0 bg-muted">
                    <tr>
                      {["Collected", "CPU", "Container RAM", "Worker RSS"].map((label) => (
                        <th key={label} className="px-3 py-3 font-medium">
                          {label}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {samples.toReversed().map((sample) => (
                      <tr key={sample.collected_at} className="border-t">
                        <td className="px-3 py-2">{time(sample.collected_at)}</td>
                        <td className="px-3 py-2">
                          {sample.resources.container_cpu_percent == null
                            ? "Unavailable"
                            : `${sample.resources.container_cpu_percent.toFixed(1)}%`}
                        </td>
                        <td className="px-3 py-2">
                          {bytes(sample.resources.container_memory_bytes)}
                        </td>
                        <td className="px-3 py-2">{bytes(sample.resources.worker_rss_bytes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          </>
        )}
      </div>
    </section>
  );
}
