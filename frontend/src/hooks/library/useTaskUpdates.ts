import { useMemo } from "react";
import { api } from "../../api";
import type { AudioTaskStatusResponse } from "../../api/generated";
import type { AudioItem } from "../../types";
import { usePolling } from "../usePolling";
import { isBusyStatus } from "./filters";

const STATUS_BATCH_LIMIT = 500;

export function useTaskUpdates(
  enabled: boolean,
  items: AudioItem[],
  selected: AudioItem | null,
  isCurrent: () => boolean,
  onChange: (
    updates: Map<number, AudioTaskStatusResponse | null>,
    resultsChanged: boolean
  ) => void
) {
  const busy = useMemo(() => {
    const rows = new Map<number, AudioItem>();
    function track(item: AudioItem) {
      if (isBusyStatus(item.ai_status) || isBusyStatus(item.transcript_status)) {
        rows.set(item.id, item);
      }
    }
    items.forEach(track);
    if (selected) track(selected);
    return rows;
  }, [items, selected]);

  usePolling({
    enabled: enabled && busy.size > 0,
    intervalMs: 3000,
    task: async () => {
      const ids = Array.from(busy.keys());
      const updates = new Map<number, AudioTaskStatusResponse | null>();
      let resultsChanged = false;
      for (let offset = 0; offset < ids.length; offset += STATUS_BATCH_LIMIT) {
        if (!isCurrent()) return;
        const batch = ids.slice(offset, offset + STATUS_BATCH_LIMIT);
        const rows = await api.taskStatuses(batch);
        if (!isCurrent()) return;
        const byId = new Map(rows.map((row) => [row.id, row]));
        for (const id of batch) {
          const row = byId.get(id);
          const previous = busy.get(id)!;
          if (!row) {
            updates.set(id, null);
            resultsChanged = true;
            continue;
          }
          for (const field of ["transcript_status", "ai_status"] as const) {
            if (row[field] === previous[field]) continue;
            updates.set(id, row);
            if (!isBusyStatus(row[field])) resultsChanged = true;
          }
        }
      }
      if (updates.size) onChange(updates, resultsChanged);
    }
  });
}
