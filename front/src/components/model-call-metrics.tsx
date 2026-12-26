import type { ModelCallTotals } from "@/lib/processing-metrics";

const duration = (value: number) =>
  `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })} s`;
function usage(value: number | null, known: number, requests: number) {
  return value == null
    ? "Not reported"
    : `${value.toLocaleString()} · ${known}/${requests} requests`;
}

export function ModelCallMetrics({ calls }: { calls?: ModelCallTotals[] | null }) {
  return (
    <details className="mt-4">
      <summary className="w-fit cursor-pointer rounded text-xs font-semibold text-primary focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring">
        Model HTTP calls & token usage
      </summary>
      <p className="mt-3 text-xs leading-6 text-muted-foreground">
        {calls == null
          ? "This report predates model-call collection, or no valid report was saved."
          : calls.length === 0
            ? "No VLM or LLM HTTP requests were observed. Cached outputs and completed stages make no calls."
            : "Each HTTP attempt counts, including retries. Latency excludes backoff waits. Token totals cover only requests with provider-reported usage; they are not a bill or a cost estimate."}
      </p>
      {!!calls?.length && (
        <div className="mt-3 overflow-x-auto rounded-lg border">
          <table className="w-full min-w-[720px] text-left text-xs tabular-nums">
            <caption className="sr-only">
              Observed model HTTP attempts and reported token coverage
            </caption>
            <thead className="bg-muted">
              <tr>
                {[
                  "Role",
                  "Requests",
                  "Failed",
                  "Mean latency",
                  "Longest",
                  "Input tokens",
                  "Output tokens",
                ].map((label) => (
                  <th key={label} className="px-3 py-3 font-medium">
                    {label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {calls.map((call) => (
                <tr key={call.role} className="border-t">
                  <th className="px-3 py-3 font-medium">{call.role.toUpperCase()}</th>
                  <td className="px-3 py-3">{call.requests.toLocaleString()}</td>
                  <td className="px-3 py-3">{call.failures.toLocaleString()}</td>
                  <td className="px-3 py-3">
                    {call.requests ? duration(call.elapsed_seconds / call.requests) : "—"}
                  </td>
                  <td className="px-3 py-3">{duration(call.max_latency_seconds)}</td>
                  <td className="px-3 py-3">
                    {usage(call.input_tokens, call.input_usage_requests, call.requests)}
                  </td>
                  <td className="px-3 py-3">
                    {usage(call.output_tokens, call.output_usage_requests, call.requests)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}
