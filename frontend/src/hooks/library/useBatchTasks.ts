import { useRef } from "react";
import { api } from "../../api";
import { useDialog } from "../../components/dialog/UnifiedDialog";
import type { BatchPreviewRequest } from "../../api/generated";
import type { ToastType } from "../useToast";
import type { AudioListParams, PlaylistListParams, ViewMode } from "./types";
import { useTranslation } from "react-i18next";

type Notify = (message: string, type?: ToastType) => void;

type UseBatchTasksParams = {
  batchRevision: string | null;
  queryKey: string;
  view: ViewMode;
  selectedPlaylistId: number | null;
  activeSavedViewId: number | null;
  searchLimited: boolean;
  searchLimit: number | null;
  debouncedQ: string;
  ensureBackendReady: () => Promise<void>;
  buildAudioListParams: () => AudioListParams;
  buildPlaylistListParams: () => PlaylistListParams;
  notify: Notify;
  refresh: (reportChanges?: boolean) => void;
};

export function useBatchTasks({
  batchRevision, queryKey,
  view,
  selectedPlaylistId,
  activeSavedViewId,
  searchLimited,
  searchLimit,
  debouncedQ,
  ensureBackendReady,
  buildAudioListParams,
  buildPlaylistListParams,
  notify,
  refresh
}: UseBatchTasksParams) {
  const dialog = useDialog();
  const { t } = useTranslation();

  const running = useRef(false);
  const current = useRef({ queryKey, batchRevision });
  current.current = { queryKey, batchRevision };

  function selectionChanged() {
    // A refresh temporarily clears the revision, including after partial submission.
    const latest = current.current;
    return latest.queryKey !== queryKey ||
      (latest.batchRevision !== null && latest.batchRevision !== batchRevision);
  }

  async function run(kind: "transcribe" | "analyze") {
    if (running.current || !batchRevision) return;
    running.current = true;
    try {
      await ensureBackendReady();
      const playlist = view === "playlist" && selectedPlaylistId;
      const { limit: _limit, offset: _offset, ...filters } =
        playlist ? buildPlaylistListParams() : buildAudioListParams();
      const saved_view_id = playlist ? undefined : activeSavedViewId ?? undefined;
      let request: BatchPreviewRequest = { kind, result_revision: batchRevision, filters, saved_view_id, playlist_id: playlist || undefined };
      for (;;) {
        const plan = await api.previewBatch(request);
        if (selectionChanged()) return;
        const count = plan.count;
        const skipped = Object.values(plan.skipped).reduce((sum, n) => sum + n, 0);
        if (!count) {
          notify(t(`batch.${kind}.none`), "info");
          return;
        }
        const destination = { count, endpoint: plan.endpoint, model: plan.model_name };
        const samples = plan.sample.map(member => `#${member.audio_id} · ${member.title.replace(/\s+/g, " ")}`);
        if (count > samples.length) samples.push(t("batch.remaining", { count: count - samples.length }));
        const confirmed = await dialog.confirm({
          title: t(`batch.${kind}.title`),
          message: kind === "transcribe"
            ? t("submission.upload", { ...destination, mode: t(plan.chunking_enabled ? "submission.chunks" : "submission.original") })
            : t("submission.analysis", { ...plan.limits, ...destination }),
          details: [...samples, request.retry_batch_id ? t("batch.retryOnly", { count }) : t(`batch.${kind}.message`, {
            count,
            skipped: skipped ? t(`batch.${kind}.skipped`, { count: skipped }) : "",
            note: searchLimited && debouncedQ.trim() ? t("batch.limitNote", { count: searchLimit || 200 }) : ""
          })].join("\n"),
          confirmLabel: t("submission.confirm"),
          cancelLabel: t("common.actions.cancel"),
          tone: "privacy"
        });
        if (!confirmed || selectionChanged()) return;
        const result = await api.submitBatch(plan.batch_id).catch(async (error) => {
          refresh();
          const retry = await dialog.confirm({
            title: t("batch.resume"),
            message: error instanceof Error ? error.message : String(error),
            confirmLabel: t("common.actions.retry"),
            cancelLabel: t("common.actions.cancel"),
            tone: "warning"
          });
          return retry ? api.submitBatch(plan.batch_id) : null;
        });
        if (!result) return;
        notify(t("batch.result", {
          created: result.created, skipped: result.skipped, errors: result.errors.length,
          type: t(`batch.result.${kind}Type`)
        }), result.errors.length ? "error" : "success");
        const changed = result.errors.some(({ error }) =>
          !["audio.unavailable", "audio.file_missing"].includes(error)
        );
        refresh(changed);
        if (changed) notify(t("errors.batch.results_changed"), "error");
        if (changed || !result.errors.length || request.retry_batch_id || selectionChanged()) return;
        request = { ...request, retry_batch_id: plan.batch_id };
      }
    } catch (err) {
      refresh(err instanceof Error && "code" in err && err.code === "batch.results_changed");
      notify(err instanceof Error ? err.message : String(err), "error");
    } finally {
      running.current = false;
    }
  }

  const batchTranscribeCurrentList = () => run("transcribe");
  const batchAnalyzeCurrentList = () => run("analyze");

  return {
    batchTranscribeCurrentList,
    batchAnalyzeCurrentList
  };
}
