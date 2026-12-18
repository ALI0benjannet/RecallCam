"use client";

import Link from "next/link";
import { Activity, ArrowUpRight, ListOrdered, MemoryStick } from "lucide-react";
import { bytes, useSystemHealth, waiting } from "@/lib/system-health";

export function HealthSummary() {
  const { data, allowed, error } = useSystemHealth();
  if (!allowed) return null;
  const fresh = data?.telemetry.state === "fresh";
  const resources = data?.telemetry.snapshot?.resources;
  const services = data?.telemetry.snapshot?.services.filter(
    (s) => !["vlm", "llm"].includes(s.name),
  );
  const cards = [
    {
      title: "Waiting jobs",
      icon: ListOrdered,
      value: data ? String(waiting(data)) : "—",
      detail: "Indexing & playback · durable queue",
    },
    {
      title: "Worker container RAM",
      icon: MemoryStick,
      value: fresh ? bytes(resources?.container_memory_bytes) : "—",
      detail: fresh
        ? `Limit: ${bytes(resources?.container_memory_limit_bytes)}`
        : "Waiting for fresh worker telemetry",
    },
    {
      title: "Infrastructure",
      icon: Activity,
      value:
        fresh && services
          ? `${services.filter((s) => s.status === "healthy").length} / ${services.length}`
          : "—",
      detail: "Database, queue, vector & object storage",
    },
  ];
  return (
    <section aria-label="System health shortcuts" className="mb-7">
      <div className="grid gap-4 md:grid-cols-3">
        {cards.map((card) => (
          <Link
            href="/system-health"
            key={card.title}
            className="panel group p-5 transition-colors hover:border-primary/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
          >
            <div className="flex items-center justify-between">
              <card.icon className="size-4 text-primary" aria-hidden="true" />
              <ArrowUpRight className="size-3.5 text-muted-foreground" aria-hidden="true" />
            </div>
            <h2 className="mt-4 text-xs font-medium text-muted-foreground">{card.title}</h2>
            <p className="mt-2 text-2xl font-semibold tabular-nums tracking-tight">{card.value}</p>
            <p className="mt-2 text-[11px] leading-5 text-muted-foreground">{card.detail}</p>
          </Link>
        ))}
      </div>
      {error && (
        <p role="status" className="mt-2 text-xs text-destructive">
          System metrics unavailable. Open System Health to retry.
        </p>
      )}
    </section>
  );
}
