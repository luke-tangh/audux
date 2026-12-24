import type { ArchiveImportResponse, ProviderSectionResponse } from "./generated";
import type { PreferenceChanges } from "../preferences";
import type {
  ArchiveImportDryRun,
  ApplicationUpdatePreparation,
  DatabaseBackup,
  DatabaseRestorePreflight,
  DatabaseRestoreStatus,
  DiagnosticBundleRecord,
  ExternalAsrPreprocessingStatus,
  PendingDatabaseRestore,
  PortableArchiveRecord,
} from "../types";
import type { ApiContext } from "./context";

interface SettingRecord {
  key: string;
  value: string;
  updated_at: string;
}

export type LiteUpdate = {
  current_version: string;
  latest_version: string;
  available: boolean;
  archive_name: string | null;
};

export function createSettingsApi(context: ApiContext) {
  const { request, appendAccessToken, getApiBase } = context;

  return {
    litePickerStatus: (signal: AbortSignal) =>
      request<{ available: boolean }>("/lite/picker", { signal }),
    pickLitePath: (kind: "folder" | "audio", signal: AbortSignal) =>
      request<{ path: string | null }>(`/lite/picker/${kind}`, { method: "POST", signal }),
    checkLiteUpdate: () => request<LiteUpdate>("/lite/updates/check", { method: "POST" }),
    litePreferences: () => request<Record<string, string>>("/lite/preferences"),
    saveLitePreferences: (changes: PreferenceChanges) => request("/lite/preferences", {
      method: "PATCH",
      body: JSON.stringify(changes),
      keepalive: true
    }),
    checkLiteShutdown: () => request("/lite/shutdown?check_only=true", { method: "POST" }),
    shutdownLite: () => request("/lite/shutdown", { method: "POST" }),
    setSetting: (key: string, value: string) => request("/settings", {
      method: "PUT",
      body: JSON.stringify({ key, value })
    }),
    providerSection: (section: "asr" | "llm") => request<ProviderSectionResponse>('/settings/' + section),
    setSettingsSection: (
      section: "asr" | "llm", form: Record<string, string>, expected_revision: string,
      approved_endpoint?: string
    ) => {
      const prefix = section === "llm" ? "llm" : "asr.external";
      const { clearCredential, ...values } = form;
      const credential = values[prefix + ".api_key"] ? "replace" : clearCredential ? "clear" : "keep";
      return request<ProviderSectionResponse>('/settings/' + section, {
        method: "PUT",
        body: JSON.stringify({ values, credential, expected_revision, approved_endpoint })
      });
    },
    listSettings: () => request<SettingRecord[]>("/settings"),
    testAsr: () => request<{ has_segments: boolean }>("/asr/probe", { method: "POST" }),
    getExternalAsrPreprocessingStatus: () =>
      request<ExternalAsrPreprocessingStatus>("/asr/external-preprocessing"),
    rebuildSearchIndex: () =>
      request<{ ok: boolean; count: number }>("/maintenance/rebuild-search-index", {
        method: "POST"
      }),
    cleanupTags: () => request<{ ok: boolean; deleted: number }>(
      "/maintenance/cleanup-tags",
      { method: "POST" }
    ),
    createPortableArchive: () =>
      request<PortableArchiveRecord>("/maintenance/archives", { method: "POST" }),
    portableArchiveUrl: (id: string) => appendAccessToken(
      `${getApiBase()}/maintenance/archives/${encodeURIComponent(id)}/file`
    ),
    dryRunPortableArchiveImport: (file: File) => {
      const body = new FormData();
      body.append("file", file);
      return request<ArchiveImportDryRun>("/maintenance/archives/import/dry-run", {
        method: "POST",
        body
      });
    },
    executePortableArchiveImport: (archiveId: string, fingerprint: string) =>
      request<ArchiveImportResponse>(
        "/maintenance/archives/import",
        { method: "POST", body: JSON.stringify({ archive_id: archiveId, fingerprint }) }
      ),
    createDiagnosticBundle: () =>
      request<DiagnosticBundleRecord>("/maintenance/diagnostics", { method: "POST" }),
    diagnosticBundleUrl: (id: string) => appendAccessToken(
      `${getApiBase()}/maintenance/diagnostics/${encodeURIComponent(id)}/file`
    ),
    listDatabaseBackups: () => request<DatabaseBackup[]>("/maintenance/database-backups"),
    createDatabaseBackup: (name?: string) =>
      request<DatabaseBackup>("/maintenance/database-backups", {
        method: "POST",
        body: JSON.stringify({ name: name || null })
      }),
    prepareApplicationUpdate: (targetVersion: string) =>
      request<ApplicationUpdatePreparation>("/maintenance/application-update/prepare", {
        method: "POST",
        body: JSON.stringify({ target_version: targetVersion })
      }),
    validateDatabaseBackup: (snapshotId: string) => request<DatabaseBackup>(
      `/maintenance/database-backups/${encodeURIComponent(snapshotId)}/validate`,
      { method: "POST" }
    ),
    deleteDatabaseBackup: (snapshotId: string) => request<{ ok: boolean; id: string }>(
      `/maintenance/database-backups/${encodeURIComponent(snapshotId)}`,
      { method: "DELETE" }
    ),
    preflightDatabaseRestore: (snapshotId: string) => request<DatabaseRestorePreflight>(
      `/maintenance/database-backups/${encodeURIComponent(snapshotId)}/restore/preflight`,
      { method: "POST" }
    ),
    scheduleDatabaseRestore: (snapshotId: string, expectedSha256: string) =>
      request<PendingDatabaseRestore & { status: string; restart_required: boolean }>(
        `/maintenance/database-backups/${encodeURIComponent(snapshotId)}/restore`,
        { method: "POST", body: JSON.stringify({ expected_sha256: expectedSha256 }) }
      ),
    getDatabaseRestoreStatus: () =>
      request<DatabaseRestoreStatus>("/maintenance/database-restore"),
    cancelPendingDatabaseRestore: () => request<{ ok: boolean }>(
      "/maintenance/database-restore/pending",
      { method: "DELETE" }
    ),
    getLogs: (lines = 300) =>
      request<{ file: string; content: string }>(`/logs/app?lines=${lines}`),
    logsFileUrl: () => appendAccessToken(`${getApiBase()}/logs/app/file`)
  };
}
