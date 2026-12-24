import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { api } from "../../api";
import { useDialog } from "../../components/dialog/UnifiedDialog";
import type {
  LibraryDuplicateGroup,
  LibraryHealthSummary,
  LibraryHealthTask,
  MissingAudioHealthItem,
  SafeRelinkCandidate
} from "../../types";
import { usePolling } from "../usePolling";
import type { ToastType } from "../useToast";

export function useLibraryHealthSettings({
  refresh,
  notify,
  enabled
}: {
  enabled: boolean;
  refresh: () => void;
  notify?: (message: string, type?: ToastType) => void;
}) {
  const { t } = useTranslation();
  const dialog = useDialog();
  const [summary, setSummary] = useState<LibraryHealthSummary | null>(null);
  const [tasks, setTasks] = useState<LibraryHealthTask[]>([]);
  const [offsets, setOffsets] = useState<Record<number, number | null>>({});
  const [candidates, setCandidates] = useState<Record<number, SafeRelinkCandidate[]>>({});
  const [action, setAction] = useState<string | null>(null);

  const [cursors, setCursors] = useState<number[]>([0]);
  const [duplicatePages, setDuplicatePages] = useState<number[]>([0]);
  const request = useRef(0);
  const visible = useRef(enabled);
  const loading = useRef(false);

  async function load(page = cursors, duplicates = duplicatePages, snapshot?: string) {
    if (!visible.current) return;
    const sequence = ++request.current;
    loading.current = true;
    try {
      // Read statuses first. A job finishing during the summary request will
      // then be detected by the next poll instead of leaving a stale summary.
      const taskRows = await api.listLibraryHealthTasks(20, "panel");
      if (sequence !== request.current) return;
      const nextSummary = await api.getLibraryHealth(page[page.length - 1], duplicates[duplicates.length - 1], snapshot);
      if (sequence !== request.current) return;
      if (page.length > 1 && !nextSummary.missing_audio.length) {
        await load(page.slice(0, -1), duplicates);
        return;
      }
      setCursors(page);
      setDuplicatePages(nextSummary?.duplicate_offset ? duplicates : [0]);
      setSummary(nextSummary);
      setTasks(taskRows);
    } finally {
      if (sequence === request.current) loading.current = false;
    }
  }

  useEffect(() => {
    visible.current = enabled;
    if (enabled) void load([0], [0]).catch(console.error);
    return () => {
      visible.current = false;
      request.current++;
    };
  }, [enabled]);

  usePolling({
    enabled,
    intervalMs: 3000,
    task: async () => {
      if (loading.current) return;
      const sequence = request.current;
      const rows = await api.listLibraryHealthTasks(20, "status");
      if (sequence !== request.current) return;
      if (!summary || rows.length !== tasks.length || rows.some((row, i) =>
        row.id !== tasks[i].id || row.status !== tasks[i].status)) {
        await load();
      } else {
        setTasks(rows.map((row, i) => ({ ...row, result: tasks[i].result })));
      }
    },
    onError: console.error
  });

  async function changePage(page: number[], duplicates = duplicatePages) {
    setAction("page");
    try {
      await load(page, duplicates, summary?.missing_snapshot ?? undefined);
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  async function startCheck() {
    setAction("check");
    try {
      await api.startLibraryHealthCheck();
      await load();
      notify?.(t("settings.health.checkStarted"), "success");
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  async function cancelTask(task: LibraryHealthTask) {
    setAction(`cancel-${task.id}`);
    try {
      await api.cancelLibraryHealthTask(task.id);
      await load();
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  async function retryTask(task: LibraryHealthTask) {
    setAction(`retry-${task.id}`);
    try {
      await api.retryLibraryHealthTask(task.id);
      await load();
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  async function confirmDuplicates(group: LibraryDuplicateGroup) {
    setAction(`hash-${group.candidate_key || group.hash_prefix || "group"}`);
    try {
      await api.confirmDuplicateHashes(group.audio_items.map((item) => item.id));
      await load();
      notify?.(t("settings.health.hashStarted"), "success");
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  async function findCandidates(audio: MissingAudioHealthItem) {
    setAction(`candidates-${audio.id}`);
    try {
      const offset = offsets[audio.id] ?? 0;
      const result = await api.findRelinkCandidates(audio.id, offset);
      setOffsets(current => ({ ...current, [audio.id]: result.next_offset ?? null }));
      setCandidates(current => {
        const existing = offset ? current[audio.id] ?? [] : [];
        const rows = new Map([...existing, ...result.candidates].map(row => [row.path, row]));
        return { ...current, [audio.id]: [...rows.values()].sort((a, b) => Number(b.eligible) - Number(a.eligible)) };
      });
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  async function relink(audio: MissingAudioHealthItem, candidate: SafeRelinkCandidate) {
    setAction(`preview-${audio.id}`);
    try {
      const preview = await api.previewSafeRelink(audio.id, candidate.path);
      const confirmed = await dialog.confirm({
        title: t("settings.health.relinkTitle"),
        message: t("settings.health.relinkMessage", {
          title: preview.audio.title,
          oldPath: preview.audio.old_path,
          newPath: preview.candidate.path,
          segments: preview.impacts.transcript_segments,
          tags: preview.impacts.tags_preserved,
          playlists: preview.impacts.manual_playlists_preserved,
          plays: preview.impacts.play_count_preserved
        }),
        confirmLabel: t("settings.health.relinkConfirm"),
        cancelLabel: t("common.actions.cancel"),
        tone: "warning"
      });
      if (!confirmed) return;
      await api.commitSafeRelink(audio.id, candidate.path, preview.confirmation);
      setOffsets(current => ({ ...current, [audio.id]: null }));
      setCandidates((current) => {
        const next = { ...current };
        delete next[audio.id];
        return next;
      });
      await load();
      refresh();
      notify?.(t("settings.health.relinked"), "success");
    } catch (error) {
      notify?.(error instanceof Error ? error.message : String(error), "error");
    } finally {
      setAction(null);
    }
  }

  const next = summary?.next_missing_id;
  const nextDuplicate = summary?.next_duplicate_offset;
  return {
    summary,
    tasks,
    candidates, offsets,
    action,
    reload: () => load(),
    previousPage: cursors.length > 1 ? () => changePage(cursors.slice(0, -1)) : undefined,
    nextPage: next ? () => changePage([...cursors, next]) : undefined,
    previousDuplicates: duplicatePages.length > 1 ? () => changePage(cursors, duplicatePages.slice(0, -1)) : undefined,
    nextDuplicates: nextDuplicate ? () => changePage(cursors, [...duplicatePages, nextDuplicate]) : undefined,
    startCheck,
    cancelTask,
    retryTask,
    confirmDuplicates,
    findCandidates,
    relink
  };
}
