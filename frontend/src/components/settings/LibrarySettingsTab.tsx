import { usePathPicker } from "../../hooks/usePathPicker";
import type { LibraryRoot, Playlist, ScanTask } from "../../types";
import { Button, CheckboxField, PanelCard, SelectField, TextField } from "../ui";
import { scanProgress } from "./settingsUtils";
import { useTranslation } from "react-i18next";
import { localizedStoredError } from "../../i18n/errors";
import { isActiveTaskStatus } from "../../constants";

type LibrarySettingsTabProps = {
  roots: LibraryRoot[];
  scanTasks: ScanTask[];
  path: string;
  scanResult: string;
  playlists: Playlist[];
  onPathChange: (value: string) => void;
  onAddRoot: () => void;
  onMapRoot: (root: LibraryRoot, target: LibraryRoot) => void;
  onToggleRoot: (root: LibraryRoot, isEnabled: boolean) => void;
  onRemoveRoot: (root: LibraryRoot) => void;
  onScan: (rootId: number) => void;
  onCancelScan: (task: ScanTask) => void;
  onRenamePlaylist: (playlist: Playlist) => void;
  onDeletePlaylist: (playlist: Playlist) => void;
};

export default function LibrarySettingsTab({
  roots,
  scanTasks,
  path,
  scanResult,
  playlists,
  onPathChange,
  onAddRoot,
  onMapRoot,
  onToggleRoot,
  onRemoveRoot,
  onScan,
  onCancelScan,
  onRenamePlaylist,
  onDeletePlaylist
}: LibrarySettingsTabProps) {
  const { t } = useTranslation();
  const localRoots = roots.filter(root => !root.path.startsWith("audux-archive://"));
  const picker = usePathPicker("folder", onPathChange);
  return (
    <div className="settings-grid-layout">
      <PanelCard title={t("settings.library.roots")}>
        <div className="inline-form">
          <TextField
            wrapperClassName="inline-field"
            hideLabel
            label={t("settings.library.path")}
            value={path}
            placeholder={t("library.pasteFolderPath")}
            disabled={picker.pending}
            onValueChange={onPathChange}
          />
          {picker.available && (
            <Button variant="outlined" onClick={picker.choose} disabled={picker.pending}>
              {t(picker.pending ? "library.picking" : "settings.library.chooseFolder")}
            </Button>
          )}
          <Button variant="filled" onClick={onAddRoot} disabled={!path.trim() || picker.pending}>
            {t("settings.library.addFolder")}
          </Button>
        </div>

        {picker.error && <p role="alert">{picker.error}</p>}
        <p className="muted">{t("library.folderPathExamples")}</p>
        {roots.length === 0 && <p className="muted">{t("settings.library.noRoots")}</p>}

        {roots.map((root) => root.path.startsWith("audux-archive://") ? (
          <div key={root.id} className="root-card">
            <div>
              <strong>#{root.id} · {root.path.split("/").pop()}</strong>
              <span>{t("settings.library.unmapped")}</span>
            </div>
            <SelectField
              label={t("settings.library.map")}
              hideLabel
              value=""
              disabled={!localRoots.length}
              options={[
                { value: "", label: t("settings.library.map"), disabled: true },
                ...localRoots.map(row => ({ value: String(row.id), label: row.path }))
              ]}
              onValueChange={value => {
                const target = localRoots.find(row => row.id === Number(value));
                if (target) onMapRoot(root, target);
              }}
            />
            <Button variant="danger" onClick={() => onRemoveRoot(root)}>
              {t("common.actions.remove")}
            </Button>
          </div>
        ) : (
          <div key={root.id} className={`root-card ${root.is_enabled ? "" : "disabled"}`}>
            <div>
              <strong>{root.path}</strong>
              <span>{root.is_enabled ? t("settings.library.enabled") : t("settings.library.disabled")}</span>
            </div>

            <CheckboxField
              wrapperClassName="root-toggle"
              label={root.is_enabled ? t("settings.library.enable") : t("settings.library.disable")}
              checked={root.is_enabled}
              onCheckedChange={(checked) => onToggleRoot(root, checked)}
            />

            <Button variant="text" onClick={() => onScan(root.id)}>
              {t("settings.library.scan")}
            </Button>

            <Button variant="danger" onClick={() => onRemoveRoot(root)}>
              {t("common.actions.remove")}
            </Button>
          </div>
        ))}

        {scanResult && <p className="test-result">{scanResult}</p>}
      </PanelCard>

      <PanelCard title={t("settings.library.scanTasks")}>
        {scanTasks.length === 0 && <p className="muted">{t("settings.library.noScanTasks")}</p>}

        {scanTasks.map((task) => (
          <div key={task.id} className="scan-task-row">
            <div className="scan-task-top">
              <strong>#{task.id}</strong>
              <span>root: {task.root_id}</span>
              <span className={`status-pill ${task.status}`}>{task.status}</span>
            </div>

            <div
              className="progress-line"
              role="progressbar"
              aria-label={t("settings.library.scanProgress", { id: task.id })}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={scanProgress(task)}
            >
              <div style={{ width: `${scanProgress(task)}%` }} />
            </div>

            <div className="scan-task-meta">
              {task.processed_files}/{task.total_files} · imported {task.imported} · updated{" "}
              {task.updated} · missing {task.missing}
            </div>

            {(task.error_message || task.error_code) && (
              <div className="task-error">
                {localizedStoredError(t, task.error_code, task.error_params, task.error_message)}
              </div>
            )}

            {isActiveTaskStatus(task.status) && (
              <Button variant="text" onClick={() => onCancelScan(task)}>
                {t("common.actions.cancel")}
              </Button>
            )}
          </div>
        ))}
      </PanelCard>

      <PanelCard title={t("settings.library.managePlaylists")}>
        {playlists.length === 0 && <p className="muted">{t("settings.library.noPlaylists")}</p>}

        <div className="playlist-maintenance-list">
          {playlists.map((playlist) => (
            <div key={playlist.id} className="playlist-maintenance-row">
              <div>
                <strong>{playlist.name}</strong>
                {playlist.description && <span>{playlist.description}</span>}
              </div>

              <Button variant="text" onClick={() => onRenamePlaylist(playlist)}>
                {t("settings.library.rename")}
              </Button>
              <Button variant="danger" onClick={() => onDeletePlaylist(playlist)}>
                {t("common.actions.delete")}
              </Button>
            </div>
          ))}
        </div>
      </PanelCard>
    </div>
  );
}
