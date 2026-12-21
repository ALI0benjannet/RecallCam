"use client";

import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useAuth } from "@/components/auth-provider";
import { api, errorMessage } from "@/lib/api-client";
import type { ModelServiceStatus } from "@/lib/types";

export type ModelName = "llm" | "vlm";
export function keepObservation(
  previous: ModelServiceStatus | undefined,
  next: ModelServiceStatus,
) {
  if (previous?.checked_at && previous.configuration_id === next.configuration_id) {
    if (!next.checked_at || Date.parse(next.checked_at) < Date.parse(previous.checked_at))
      return previous;
  }
  return next;
}

/** Only explicit button clicks invoke this hook's action; mounting it makes no request. */
export function useModelChecks(onResult: (name: ModelName, result: ModelServiceStatus) => void) {
  const { user } = useAuth();
  const active = useRef<AbortController | null>(null);
  const [checking, setChecking] = useState<ModelName[]>([]);
  useEffect(() => {
    active.current?.abort();
    active.current = null;
    setChecking([]);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [user?.user_id]);
  async function checkModels(names: ModelName[]) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setChecking(names);
    const timeout = window.setTimeout(() => controller.abort(), 140000);
    try {
      const results = await Promise.allSettled(
        names.map(async (name) => ({
          name,
          result: await api.checkModel(name, controller.signal),
        })),
      );
      if (active.current !== controller) return;
      for (const item of results) {
        if (item.status === "rejected") {
          toast.error(errorMessage(item.reason));
          continue;
        }
        const { name, result } = item.value;
        onResult(name, result);
        if (result.check_in_progress)
          toast.info(`${name.toUpperCase()} check is already in progress.`);
        else if (result.connected)
          toast.success(`${name.toUpperCase()} responded to the short test.`);
        else
          toast.error(
            `${name.toUpperCase()} did not pass the check. See its last observed status.`,
          );
      }
      window.dispatchEvent(new Event("recallcam:model-observed"));
    } finally {
      window.clearTimeout(timeout);
      if (active.current === controller) {
        active.current = null;
        setChecking([]);
      }
    }
  }
  return { checking, checkModels };
}
