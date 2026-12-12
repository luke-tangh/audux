import { useState } from "react";
import { useTranslation } from "react-i18next";

import { api } from "../../api";
import type { LiteUpdate } from "../../api/settingsApi";
import { BROWSER_LITE_MODE } from "../../runtime";
import { flushPreferences } from "../../preferences";
import { toErrorMessage } from "../../i18n/errors";
import packageMetadata from "../../../package.json";
import { Button, MaterialIcon, PanelCard } from "../ui";

type UpdateStatus = "idle" | "checking" | "current" | "available" | "preparing" | "prepared" | "failed";

const RELEASES_URL = "https://github.com/luke-tangh/audux/releases";

export default function UpdatesSettingsTab() {
  const { t } = useTranslation();
  const [liteUpdate, setLiteUpdate] = useState<LiteUpdate | null>(null);
  const [status, setStatus] = useState<UpdateStatus>("idle");
  const [backupName, setBackupName] = useState("");
  const [error, setError] = useState("");

  const busy = status === "checking" || status === "preparing";

  async function checkForUpdate() {
    if (busy) return;
    setStatus("checking");
    setError("");
    setBackupName("");
    setLiteUpdate(null);
    try {
      const release = await api.checkLiteUpdate();
      setLiteUpdate(release);
      setStatus(release.available ? "available" : "current");
    } catch {
      setStatus("failed");
      setError(t("errors.lite.update_check_failed"));
    }
  }

  async function prepareLiteUpdate() {
    if (!liteUpdate?.available || !liteUpdate.archive_name || busy) return;
    setStatus("preparing");
    setError("");
    try {
      await flushPreferences();
      const result = await api.prepareApplicationUpdate(liteUpdate.latest_version);
      if (!result.ok || result.target_version !== liteUpdate.latest_version ||
          result.backup.integrity_status !== "valid" || !result.backup.restore_compatible) {
        throw new Error(t("settings.updates.snapshotFailed"));
      }
      setBackupName(result.backup.name);
      setStatus("prepared");
    } catch (reason) {
      setStatus("available");
      setError(toErrorMessage(reason));
    }
  }

  const downloads = liteUpdate?.available
    ? `${RELEASES_URL}/tag/v${encodeURIComponent(liteUpdate.latest_version)}`
    : `${RELEASES_URL}/latest`;

  return (
    <div className="settings-grid-layout updates-settings">
      <PanelCard
        className="settings-card-wide update-card"
        title={t("settings.updates.title")}
        actions={BROWSER_LITE_MODE ? (
          <Button
            variant="outlined"
            disabled={busy}
            leadingIcon={<MaterialIcon name="refresh" size={18} />}
            onClick={() => void checkForUpdate()}
          >
            {status === "checking"
              ? t("settings.updates.checking")
              : t("settings.updates.check")}
          </Button>
        ) : undefined}
      >
        <div className="update-version-row">
          <div className="update-mark" aria-hidden="true">
            <MaterialIcon name="download" size={28} />
          </div>
          <div>
            <strong>{t("settings.updates.currentVersion", {
              version: liteUpdate?.current_version ?? packageMetadata.version
            })}</strong>
            {BROWSER_LITE_MODE && <p>{t("settings.updates.liteCheck")}</p>}
          </div>
        </div>

        <div className="update-message">
          <p>{t("settings.updates.manualDownload")}</p>
          <a href={downloads} target="_blank" rel="noreferrer">
            {t("settings.updates.openDownloads")}
          </a>
        </div>

        {liteUpdate?.available && (
          <section className="update-available" aria-live="polite">
            <strong>{t("settings.updates.available", { version: liteUpdate.latest_version })}</strong>
            {!liteUpdate.archive_name ? (
              <p>{t("settings.updates.noArchive")}</p>
            ) : (
              <>
                <code>{liteUpdate.archive_name}</code>
                {status === "prepared" ? (
                  <p role="status">{t("settings.updates.snapshotReady", { backup: backupName })}</p>
                ) : (
                  <Button variant="filled" disabled={busy} onClick={prepareLiteUpdate}>
                    {t(status === "preparing" ? "settings.updates.snapshotBusy" : "settings.updates.snapshot")}
                  </Button>
                )}
              </>
            )}
          </section>
        )}

        {status === "current" && (
          <p className="update-message success" role="status">
            {t("settings.updates.current")}
          </p>
        )}

        {error && <p className="update-error" role="alert">{error}</p>}
      </PanelCard>

      <PanelCard className="settings-card-wide" title={t("settings.updates.safetyTitle")}>
        <ul className="update-safety-list">
          <li>{t("settings.updates.manualSteps")}</li>
          <li>{t("settings.updates.rollback")}</li>
          <li>{t("settings.updates.safetySchema")}</li>
        </ul>
      </PanelCard>
    </div>
  );
}
