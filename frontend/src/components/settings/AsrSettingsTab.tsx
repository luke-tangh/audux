import {
  Button,
  CheckboxField,
  PanelCard,
  SelectField,
  TextareaField,
  TextField
} from "../ui";
import { useTranslation } from "react-i18next";
import { useState } from "react";
import type { AutoSaveStatus } from "../../hooks/useAutoSaveSection";
import type {
  ExternalAsrPreprocessingStatus,
} from "../../types";
import SettingsAutoSaveStatus from "./SettingsAutoSaveStatus";

type AsrSettingsTabProps = {
  externalEndpoint: string;
  externalModelName: string;
  onClearKey?: () => void;
  externalApiKey: string;
  externalLanguage: string;
  externalTimestampPolicy: string;
  externalTimeout: string;
  externalAllowRemoteEndpoint: boolean;
  externalChunkingEnabled: boolean;
  externalChunkSeconds: string;
  externalChunkOverlapSeconds: string;
  externalChunkConcurrency: string;
  externalPreferSilence: boolean;
  externalVadThreshold: string;
  externalMinimumSilenceMs: string;
  externalFormattingEnabled: boolean;
  externalCaseGlossary: string;
  externalPreprocessing: ExternalAsrPreprocessingStatus | null;
  externalWarning: string | null;
  onExternalEndpointChange: (value: string) => void;
  onExternalModelNameChange: (value: string) => void;
  onExternalApiKeyChange: (value: string) => void;
  onExternalLanguageChange: (value: string) => void;
  onExternalTimestampPolicyChange: (value: string) => void;
  onExternalTimeoutChange: (value: string) => void;
  onExternalAllowRemoteEndpointChange: (value: boolean) => void;
  onExternalChunkingEnabledChange: (value: boolean) => void;
  onExternalChunkSecondsChange: (value: string) => void;
  onExternalChunkOverlapSecondsChange: (value: string) => void;
  onExternalChunkConcurrencyChange: (value: string) => void;
  onExternalPreferSilenceChange: (value: boolean) => void;
  onExternalVadThresholdChange: (value: string) => void;
  onExternalMinimumSilenceMsChange: (value: string) => void;
  onExternalFormattingEnabledChange: (value: boolean) => void;
  onExternalCaseGlossaryChange: (value: string) => void;
  onResetExternalCaseGlossary: () => void;
  onTestAsr: () => void;
  testingAsr: boolean;
  testResult: string;
  saveStatus: AutoSaveStatus;
  saveError: string | null;
  onRetrySave: () => void;
  onFlushSave: () => void;
};

export default function AsrSettingsTab({
  externalEndpoint,
  externalModelName,
  onClearKey,
  externalApiKey,
  externalLanguage,
  externalTimestampPolicy,
  externalTimeout,
  externalAllowRemoteEndpoint,
  externalChunkingEnabled,
  externalChunkSeconds,
  externalChunkOverlapSeconds,
  externalChunkConcurrency,
  externalPreferSilence,
  externalVadThreshold,
  externalMinimumSilenceMs,
  externalFormattingEnabled,
  externalCaseGlossary,
  externalPreprocessing,
  externalWarning,
  onExternalEndpointChange,
  onExternalModelNameChange,
  onExternalApiKeyChange,
  onExternalLanguageChange,
  onExternalTimestampPolicyChange,
  onExternalTimeoutChange,
  onExternalAllowRemoteEndpointChange,
  onExternalChunkingEnabledChange,
  onExternalChunkSecondsChange,
  onExternalChunkOverlapSecondsChange,
  onExternalChunkConcurrencyChange,
  onExternalPreferSilenceChange,
  onExternalVadThresholdChange,
  onExternalMinimumSilenceMsChange,
  onExternalFormattingEnabledChange,
  onExternalCaseGlossaryChange,
  onResetExternalCaseGlossary,
  onTestAsr,
  testingAsr,
  testResult,
  saveStatus,
  saveError,
  onRetrySave,
  onFlushSave
}: AsrSettingsTabProps) {
  const { t } = useTranslation();
  const [advanced, setAdvanced] = useState(false);
  return (
    <div
      className={`settings-tab-stack ${advanced ? "settings-mode-advanced" : "settings-mode-basic"}`}
      onBlurCapture={(event) => {
        if (
          event.target instanceof HTMLInputElement ||
          event.target instanceof HTMLTextAreaElement
        ) {
          window.setTimeout(onFlushSave, 0);
        }
      }}
    >
      <PanelCard
        title={t("settings.asr.providerTitle")}
        className="max-form-card"
        actions={
          <SettingsAutoSaveStatus
            status={saveStatus}
            error={saveError}
            onRetry={onRetrySave}
          />
        }
      >
        <div className="settings-form-grid">
          {(!externalEndpoint || !externalModelName) && <p className="wide muted">{t("settings.asr.notConfigured")}</p>}
          <TextField
            label={t("settings.common.endpoint")}
            value={externalEndpoint}
            placeholder="http://127.0.0.1:8000/v1"
            onValueChange={onExternalEndpointChange}
          />

          <TextField
            label={t("settings.common.modelName")}
            value={externalModelName}
            placeholder="qwen3-asr-1.7b"
            onValueChange={onExternalModelNameChange}
          />

          <TextField
            label={t("settings.common.apiKey")}
            type="password"
            autoComplete="off"
            value={externalApiKey}
            placeholder={t("settings.common.optional")}
            onValueChange={onExternalApiKeyChange}
          />
          {onClearKey && <button type="button" onClick={onClearKey}>{t("settings.common.clearKey")}</button>}

          <TextField
            label={t("settings.asr.language")}
            value={externalLanguage}
            placeholder="auto / zh / en"
            onValueChange={onExternalLanguageChange}
          />

          <CheckboxField
            wrapperClassName="wide"
            label={t("settings.asr.allowRemote")}
            description={t("settings.asr.allowRemoteDescription")}
            checked={externalAllowRemoteEndpoint}
            onCheckedChange={onExternalAllowRemoteEndpointChange}
          />

          <CheckboxField
            wrapperClassName="wide settings-advanced-toggle"
            label={t("settings.simple.showAdvanced")}
            description={t("settings.simple.advancedDescription")}
            checked={advanced}
            onCheckedChange={setAdvanced}
          />

          <div className="asr-device-field advanced-setting">
            <span className="ui-field-label" aria-hidden="true">
              {t("settings.asr.timestampPolicy")}
            </span>

            <SelectField
              label={t("settings.asr.timestampPolicy")}
              hideLabel
              controlHeight={48}
              controlWidth="100%"
              controlMinWidth={0}
              controlMaxWidth="100%"
              menuWidth="control"
              value={externalTimestampPolicy}
              options={[
                { value: "off", label: t("settings.asr.timestampOff") },
                { value: "preferred", label: t("settings.asr.timestampPreferred") },
                { value: "required", label: t("settings.asr.timestampRequired") }
              ]}
              onValueChange={onExternalTimestampPolicyChange}
            />
          </div>

          <TextField
            wrapperClassName="advanced-setting"
            label={t("settings.common.timeout")}
            inputMode="numeric"
            value={externalTimeout}
            placeholder="3600"
            onValueChange={onExternalTimeoutChange}
          />

          <CheckboxField
            wrapperClassName="wide advanced-setting"
            label={t("settings.asr.formattingEnabled")}
            description={t("settings.asr.formattingDescription")}
            checked={externalFormattingEnabled}
            onCheckedChange={onExternalFormattingEnabledChange}
          />

          {advanced && externalFormattingEnabled && (
            <>
              <TextareaField
                wrapperClassName="advanced-setting"
                wide
                label={t("settings.asr.caseGlossary")}
                helperText={t("settings.asr.caseGlossaryDescription")}
                value={externalCaseGlossary}
                rows={10}
                placeholder={"ark asr=ARK-ASR\npytorch=PyTorch\nopenai=OpenAI"}
                onValueChange={onExternalCaseGlossaryChange}
              />
              <div className="wide advanced-setting">
                <Button variant="outlined" onClick={onResetExternalCaseGlossary}>
                  {t("settings.asr.resetCaseGlossary")}
                </Button>
              </div>
            </>
          )}
        </div>

        {externalWarning && (
          <p className="privacy-warning">{t("settings.common.privacy", { warning: externalWarning })}</p>
        )}

        <p className="muted">{t("settings.asr.externalHelp")}</p>
        {externalWarning && !externalAllowRemoteEndpoint && <p className="muted">{t("settings.asr.allowRemoteRequired")}</p>}
        <Button variant="outlined" disabled={testingAsr || !externalEndpoint || !externalModelName || (!!externalWarning && !externalAllowRemoteEndpoint)}
          onClick={onTestAsr}>{t(testingAsr ? "settings.llm.testing" : "settings.asr.probe")}</Button>
        <p className="muted" role="status">{testResult}</p>
      </PanelCard>
      <PanelCard
        title={t("settings.asr.chunkingTitle")}
        className="max-form-card"
      >
        <div className="settings-form-grid">
          <CheckboxField
            wrapperClassName="wide"
            label={t("settings.asr.chunkingEnabled")}
            description={t("settings.asr.chunkingDescription")}
            checked={externalChunkingEnabled}
            onCheckedChange={onExternalChunkingEnabledChange}
          />

          {externalChunkingEnabled && (
            <>
              <div className="wide" aria-live="polite">
                {externalPreprocessing?.available ? (
                  <p className="muted">
                    {t("settings.asr.preprocessingAvailable", {
                      version: externalPreprocessing.vad_runtime_version
                    })}
                  </p>
                ) : (
                  <p className="privacy-warning">
                    {externalPreprocessing
                      ? t("settings.asr.ffmpegInstallRequired")
                      : t("settings.asr.ffmpegChecking")}
                  </p>
                )}
              </div>

              <TextField
                label={t("settings.asr.chunkSeconds")}
                inputMode="decimal"
                value={externalChunkSeconds}
                placeholder="28"
                onValueChange={onExternalChunkSecondsChange}
              />

              <TextField
                label={t("settings.asr.chunkOverlapSeconds")}
                inputMode="decimal"
                value={externalChunkOverlapSeconds}
                placeholder="1"
                onValueChange={onExternalChunkOverlapSecondsChange}
              />

              <TextField
                label={t("settings.asr.chunkConcurrency")}
                helperText={t("settings.asr.chunkConcurrencyDescription")}
                inputMode="numeric"
                value={externalChunkConcurrency}
                placeholder="1"
                onValueChange={onExternalChunkConcurrencyChange}
              />

              <CheckboxField
                wrapperClassName="wide"
                label={t("settings.asr.preferSilence")}
                description={t("settings.asr.preferSilenceDescription")}
                checked={externalPreferSilence}
                onCheckedChange={onExternalPreferSilenceChange}
              />

              {externalPreferSilence && (
                <>
                  <TextField
                    label={t("settings.asr.vadThreshold")}
                    inputMode="decimal"
                    value={externalVadThreshold}
                    placeholder="0.5"
                    onValueChange={onExternalVadThresholdChange}
                  />

                  <TextField
                    label={t("settings.asr.minimumSilenceMs")}
                    inputMode="numeric"
                    value={externalMinimumSilenceMs}
                    placeholder="400"
                    onValueChange={onExternalMinimumSilenceMsChange}
                  />
                </>
              )}
            </>
          )}
        </div>
      </PanelCard>
    </div>
  );
}
