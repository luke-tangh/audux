import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { api, asrEndpointPrivacyWarning, endpointPrivacyWarning } from "../../api";
import type { ProviderSectionResponse } from "../../api/generated";
import {
  DEFAULT_CASE_GLOSSARY,
  validCaseGlossary
} from "../../components/settings/settingsUtils";
import { localizedPrivacyWarning } from "../../i18n/errors";
import type { ExternalAsrPreprocessingStatus } from "../../types";
import { useAutoSaveSection } from "../useAutoSaveSection";
import type { ToastType } from "../useToast";

type Section = "asr" | "llm";
type Snapshot = { data: ProviderSectionResponse; credentialAction: number };

function signature(values: Record<string, string>, action: number) {
  return JSON.stringify([action, Object.entries(values).filter(([key]) =>
    key !== "clearCredential" && !key.endsWith(".api_key")
  )]);
}

type AsrForm = {
  externalEndpoint: string;
  externalModelName: string;
  hasCredential: boolean;
  credentialAction: number;
  clearCredential: boolean;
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
};

type LlmForm = {
  endpoint: string;
  model: string;
  hasCredential: boolean;
  credentialAction: number;
  clearCredential: boolean;
  apiKey: string;
  timeout: string;
  maxTokens: string;
  temperature: string;
  allowRemoteEndpoint: boolean;
  outputLanguage: string;
};

const ASR_DEFAULTS: AsrForm = {
  externalEndpoint: "",
  externalModelName: "",
  hasCredential: false,
  credentialAction: 0,
  clearCredential: false,
  externalApiKey: "",
  externalLanguage: "auto",
  externalTimestampPolicy: "preferred",
  externalTimeout: "3600",
  externalAllowRemoteEndpoint: false,
  externalChunkingEnabled: false,
  externalChunkSeconds: "28",
  externalChunkOverlapSeconds: "1",
  externalChunkConcurrency: "1",
  externalPreferSilence: true,
  externalVadThreshold: "0.5",
  externalMinimumSilenceMs: "400",
  externalFormattingEnabled: true,
  externalCaseGlossary: DEFAULT_CASE_GLOSSARY
};

const LLM_DEFAULTS: LlmForm = {
  endpoint: "",
  model: "",
  hasCredential: false,
  credentialAction: 0,
  clearCredential: false,
  apiKey: "",
  timeout: "60",
  maxTokens: "800",
  temperature: "0.2",
  allowRemoteEndpoint: false,
  outputLanguage: "auto"
};

function validHttpEndpoint(value: string): boolean {
  try {
    const parsed = new URL(value);
    return (
      (parsed.protocol === "http:" || parsed.protocol === "https:") &&
      Boolean(parsed.hostname) &&
      !parsed.username &&
      !parsed.password &&
      !parsed.search &&
      !parsed.hash
    );
  } catch {
    return false;
  }
}

function settingValue(settings: Map<string, string>, key: string, fallback: string): string {
  return settings.get(key) ?? fallback;
}

function enabledSetting(value: string): boolean {
  return ["1", "true", "yes", "on"].includes(value.toLowerCase());
}

function disabledSetting(value: string): boolean {
  return ["0", "false", "no", "off"].includes(value.toLowerCase());
}

export function useIntelligenceSettings({
  notify
}: {
  notify?: (message: string, type?: ToastType) => void;
}) {
  const { t } = useTranslation();
  const [asr, setAsr] = useState<AsrForm>(ASR_DEFAULTS);
  const [llm, setLlm] = useState<LlmForm>(LLM_DEFAULTS);
  const snapshots = useRef<Partial<Record<Section, Snapshot>>>({});
  const [conflict, setConflict] = useState<Section | null>(null);
  const [loadVersion, setLoadVersion] = useState(0);
  const [backendStatus, setBackendStatus] = useState("checking");
  const [llmTestResult, setLlmTestResult] = useState("");
  const [externalPreprocessing, setExternalPreprocessing] =
    useState<ExternalAsrPreprocessingStatus | null>(null);
  const [asrTestResult, setAsrTestResult] = useState("");
  const [testingAsr, setTestingAsr] = useState(false);

  function setAsrField<K extends keyof AsrForm>(key: K, value: AsrForm[K]) {
    setAsrTestResult("");
    setAsr((current) => ({
      ...current,
      ...(key === "externalApiKey" ? { credentialAction: current.credentialAction + 1 } : {}),
      ...(key === "externalEndpoint" && current.externalEndpoint !== value
        ? { externalAllowRemoteEndpoint: false, externalApiKey: "", credentialAction: current.credentialAction + 1, hasCredential: false, clearCredential: true }
        : {}),
      [key]: value
    }));
  }

  function setLlmField<K extends keyof LlmForm>(key: K, value: LlmForm[K]) {
    setLlmTestResult("");
    setLlm((current) => ({
      ...current,
      ...(key === "apiKey" ? { credentialAction: current.credentialAction + 1 } : {}),
      ...(key === "endpoint" && current.endpoint !== value
        ? { allowRemoteEndpoint: false, apiKey: "", credentialAction: current.credentialAction + 1, hasCredential: false, clearCredential: true } : {}),
      [key]: value
    }));
  }

  const asrValues: Record<string, string> = {
    "asr.provider": !asr.externalEndpoint.trim() ||
      (asrEndpointPrivacyWarning(asr.externalEndpoint) && !asr.externalAllowRemoteEndpoint)
      ? "disabled" : "external",
    "asr.external.endpoint": asr.externalEndpoint.trim(),
    "asr.external.model_name": asr.externalModelName.trim(),
    "asr.external.api_key": asr.externalApiKey,
    ...(asr.clearCredential ? { clearCredential: "true" } : {}),
    "asr.external.language": asr.externalLanguage.trim(),
    "asr.external.timestamp_policy": asr.externalTimestampPolicy,
    "asr.external.timeout": asr.externalTimeout.trim(),
    "asr.external.allow_remote_endpoint": String(asr.externalAllowRemoteEndpoint),
    "asr.external.chunking_enabled": String(asr.externalChunkingEnabled),
    "asr.external.chunk_seconds": asr.externalChunkSeconds.trim(),
    "asr.external.chunk_overlap_seconds": asr.externalChunkOverlapSeconds.trim(),
    "asr.external.chunk_concurrency": asr.externalChunkConcurrency.trim(),
    "asr.external.prefer_silence": String(asr.externalPreferSilence),
    "asr.external.vad_threshold": asr.externalVadThreshold.trim(),
    "asr.external.minimum_silence_ms": asr.externalMinimumSilenceMs.trim(),
    "asr.external.formatting_enabled": String(asr.externalFormattingEnabled),
    "asr.external.case_glossary": asr.externalCaseGlossary
  };
  const llmValues: Record<string, string> = {
    "llm.endpoint": llm.endpoint.trim(),
    "llm.model_name": llm.model.trim(),
    "llm.api_key": llm.apiKey,
    ...(llm.clearCredential ? { clearCredential: "true" } : {}),
    "llm.timeout": llm.timeout.trim(),
    "llm.max_tokens": llm.maxTokens.trim(),
    "llm.temperature": llm.temperature.trim(),
    "llm.allow_remote_endpoint": String(llm.allowRemoteEndpoint),
    "ai.output_language": llm.outputLanguage
  };

  function validateAsr(values: Record<string, string>): string | null {
    const endpoint = values["asr.external.endpoint"];
    if (!endpoint && values["asr.provider"] === "disabled") return null;
    if (!validHttpEndpoint(endpoint) || !values["asr.external.model_name"]) {
      return t("settings.autoSave.externalAsrRequired");
    }
    const timeout = Number(values["asr.external.timeout"]);
    if (!Number.isInteger(timeout) || timeout <= 0) {
      return t("settings.autoSave.timeoutInvalid");
    }

    const chunkSeconds = Number(values["asr.external.chunk_seconds"]);
    const overlapSeconds = Number(values["asr.external.chunk_overlap_seconds"]);
    const concurrency = Number(values["asr.external.chunk_concurrency"]);
    const vadThreshold = Number(values["asr.external.vad_threshold"]);
    const minimumSilenceMs = Number(values["asr.external.minimum_silence_ms"]);
    if (
      !Number.isFinite(chunkSeconds) || chunkSeconds < 5 || chunkSeconds > 600 ||
      !Number.isFinite(overlapSeconds) || overlapSeconds < 0 || overlapSeconds > 10 ||
      overlapSeconds >= chunkSeconds / 2 ||
      !Number.isInteger(concurrency) || concurrency < 1 || concurrency > 4 ||
      !Number.isFinite(vadThreshold) || vadThreshold < 0.1 || vadThreshold > 0.9 ||
      !Number.isInteger(minimumSilenceMs) || minimumSilenceMs < 100 || minimumSilenceMs > 5000
    ) {
      return t("settings.asr.chunkingInvalid");
    }
    if (
      values["asr.external.formatting_enabled"] === "true" &&
      !validCaseGlossary(values["asr.external.case_glossary"])
    ) {
      return t("settings.asr.caseGlossaryInvalid");
    }
    return null;
  }

  function validateLlm(values: Record<string, string>): string | null {
    const endpoint = values["llm.endpoint"];
    if (endpoint && !validHttpEndpoint(endpoint)) {
      return t("settings.autoSave.llmEndpointInvalid");
    }
    const timeout = Number(values["llm.timeout"]);
    const maxTokens = Number(values["llm.max_tokens"]);
    const temperature = Number(values["llm.temperature"]);
    return !Number.isInteger(timeout) || timeout < 1 || timeout > 3600 ||
      !Number.isInteger(maxTokens) || maxTokens <= 0 ||
      !values["llm.temperature"] || !Number.isFinite(temperature) ||
      temperature < 0 || temperature > 2
      ? t("settings.autoSave.llmParametersInvalid")
      : null;
  }

  async function saveSection(section: Section, form: Record<string, string>, action: number) {
    const snapshot = snapshots.current[section];
    if (!snapshot) throw new Error(t("settings.autoSave.conflict"));
    const prefix = section === "asr" ? "asr.external" : "llm";
    const previous = new Map(snapshot.data.items.map(({ key, value }) => [key, value]));
    const allow = prefix + ".allow_remote_endpoint";
    const address = prefix + ".endpoint";
    const approval = form[allow] === "true" &&
      (previous.get(allow) !== "true" || previous.get(address) !== form[address])
      ? form[address] : undefined;
    const values = { ...form };
    if (snapshot.credentialAction === action) {
      delete values.clearCredential;
      values[prefix + ".api_key"] = "";
    }
    let saved: ProviderSectionResponse;
    try {
      saved = await api.setSettingsSection(section, values, snapshot.data.revision, approval);
    } catch (error) {
      if (error && typeof error === "object" && "status" in error && error.status === 409) {
        setConflict(section);
        throw new Error(t("settings.autoSave.conflict"));
      }
      throw error;
    }
    if (snapshots.current[section] !== snapshot) return;
    snapshots.current[section] = { data: saved, credentialAction: action };
    const hasCredential = saved.items.some(({ key, value }) =>
      key === prefix + ".has_api_key" && enabledSetting(value));
    if (section === "asr") {
      setAsr((current) => current.credentialAction !== action ? current :
        { ...current, externalApiKey: "", clearCredential: false, hasCredential });
    } else {
      setLlm((current) => current.credentialAction !== action ? current :
        { ...current, apiKey: "", clearCredential: false, hasCredential });
    }
  }

  const asrAutoSave = useAutoSaveSection({
    value: asrValues,
    signature: signature(asrValues, asr.credentialAction),
    enabled: loadVersion > 0,
    resetVersion: loadVersion,
    validate: validateAsr,
    save: (values) => saveSection("asr", values, asr.credentialAction)
  });
  const llmAutoSave = useAutoSaveSection({
    value: llmValues,
    signature: signature(llmValues, llm.credentialAction),
    enabled: loadVersion > 0,
    resetVersion: loadVersion,
    validate: validateLlm,
    save: (values) => saveSection("llm", values, llm.credentialAction)
  });

  async function load() {
    try {
      await api.health();
      setBackendStatus("ok");
      const [asrRows, llmRows, preprocessing] = await Promise.all([
        api.providerSection("asr"), api.providerSection("llm"),
        api.getExternalAsrPreprocessingStatus()
      ]);
      snapshots.current = {
        asr: { data: asrRows, credentialAction: 0 },
        llm: { data: llmRows, credentialAction: 0 }
      };
      setConflict(null);
      const settings = new Map(
        [...asrRows.items, ...llmRows.items].map((setting) => [setting.key, setting.value])
      );
      setAsr(!["external", "disabled"].includes(settings.get("asr.provider") || "") ? ASR_DEFAULTS : {
        externalEndpoint: settingValue(settings, "asr.external.endpoint", ""),
        externalModelName: settingValue(settings, "asr.external.model_name", ""),
        externalApiKey: "",
        hasCredential: enabledSetting(settings.get("asr.external.has_api_key") ?? ""),
        credentialAction: 0,
        clearCredential: false,
        externalLanguage: settingValue(settings, "asr.external.language", "auto"),
        externalTimestampPolicy: settingValue(settings, "asr.external.timestamp_policy", "preferred"),
        externalTimeout: settingValue(settings, "asr.external.timeout", "3600"),
        externalAllowRemoteEndpoint: enabledSetting(settingValue(settings, "asr.external.allow_remote_endpoint", "")),
        externalChunkingEnabled: enabledSetting(settingValue(settings, "asr.external.chunking_enabled", "")),
        externalChunkSeconds: settingValue(settings, "asr.external.chunk_seconds", "28"),
        externalChunkOverlapSeconds: settingValue(settings, "asr.external.chunk_overlap_seconds", "1"),
        externalChunkConcurrency: settingValue(settings, "asr.external.chunk_concurrency", "1"),
        externalPreferSilence: !disabledSetting(settingValue(settings, "asr.external.prefer_silence", "true")),
        externalVadThreshold: settingValue(settings, "asr.external.vad_threshold", "0.5"),
        externalMinimumSilenceMs: settingValue(settings, "asr.external.minimum_silence_ms", "400"),
        externalFormattingEnabled: !disabledSetting(settingValue(settings, "asr.external.formatting_enabled", "true")),
        externalCaseGlossary: settingValue(settings, "asr.external.case_glossary", DEFAULT_CASE_GLOSSARY)
      });
      setLlm({
        endpoint: settingValue(settings, "llm.endpoint", ""),
        model: settingValue(settings, "llm.model_name", ""),
        apiKey: "",
        hasCredential: enabledSetting(settings.get("llm.has_api_key") ?? ""),
        credentialAction: 0,
        clearCredential: false,
        timeout: settingValue(settings, "llm.timeout", "60"),
        maxTokens: settingValue(settings, "llm.max_tokens", "800"),
        temperature: settingValue(settings, "llm.temperature", "0.2"),
        allowRemoteEndpoint: enabledSetting(settingValue(settings, "llm.allow_remote_endpoint", "")),
        outputLanguage: settingValue(settings, "ai.output_language", "auto")
      });
      setExternalPreprocessing(preprocessing);
      setLoadVersion((version) => version + 1);
    } catch (error) {
      setBackendStatus("failed");
      notify?.(error instanceof Error ? error.message : String(error), "error");
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function testAsr() {
    if (testingAsr) return;
    const invalid = asrValues["asr.provider"] === "disabled"
      ? t("settings.asr.allowRemoteRequired") : validateAsr(asrValues);
    if (invalid) {
      setAsrTestResult(invalid);
      return;
    }
    setTestingAsr(true);
    try {
      if (asrAutoSave.isDirty && !(await asrAutoSave.flush())) return;
      const result = await api.testAsr();
      setAsrTestResult(t(result.has_segments ? "settings.asr.probeSegments" : "settings.asr.probeText"));
    } catch (error) {
      setAsrTestResult(error instanceof Error ? error.message : String(error));
    } finally {
      setTestingAsr(false);
    }
  }

  async function prepareLlmProbe(): Promise<boolean> {
    if (!endpointPrivacyWarning(llm.endpoint)) return true;
    if (!llm.allowRemoteEndpoint) {
      notify?.(t("settings.llm.allowRemoteRequired"), "error");
      return false;
    }
    return !llmAutoSave.isDirty || await llmAutoSave.flush();
  }

  async function testLlm() {
    if (!(await prepareLlmProbe())) return;
    setLlmTestResult(t("settings.llm.testing"));
    try {
      const result = await api.testLlm({
        endpoint: llm.endpoint.trim(),
        model_name: llm.model.trim(),
        api_key: llm.apiKey || undefined,
        timeout: Number(llm.timeout || "60"),
        max_tokens: Number(llm.maxTokens || "64"),
        temperature: Number(llm.temperature || "0")
      });
      if (result.privacy_warning) {
        notify?.(
          localizedPrivacyWarning(t, result.privacy_warning_code, result.privacy_warning),
          "error"
        );
      }
      setLlmTestResult(t("settings.llm.testDiagnostic", {
        endpoint: result.is_local_endpoint ? t("settings.llm.endpointLocal") : t("settings.llm.endpointRemote"),
        model: result.model_name || llm.model,
        latency: result.latency_ms ?? "—",
        content: result.content,
        capabilities: result.capabilities?.agent_execution
          ? t("settings.llm.agentToolsAvailable")
          : t("settings.llm.agentToolsUnavailable")
      }));
      notify?.(t("settings.llm.testSuccess"), "success");
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      setLlmTestResult(t("settings.llm.testFailedResult", { error: message }));
      notify?.(t("settings.llm.testFailed", { error: message }), "error");
    }
  }

  async function discoverLlmModels(): Promise<string[] | null> {
    if (!(await prepareLlmProbe())) return null;
    const result = await api.discoverLlmModels({
      endpoint: llm.endpoint.trim(),
      api_key: llm.apiKey || undefined,
      timeout: Number(llm.timeout || "60")
    });
    return result.models;
  }

  async function flushDirty(): Promise<"asr" | "llm" | null> {
    if (asrAutoSave.isDirty && !(await asrAutoSave.flush())) return "asr";
    if (llmAutoSave.isDirty && !(await llmAutoSave.flush())) return "llm";
    return null;
  }

  return {
    asr,
    clearAsrKey: () => setAsr((current) => ({ ...current, externalApiKey: "", credentialAction: current.credentialAction + 1, clearCredential: true, hasCredential: false })),
    clearLlmKey: () => setLlm((current) => ({ ...current, apiKey: "", credentialAction: current.credentialAction + 1, clearCredential: true, hasCredential: false })),
    setAsrField,
    llm,
    setLlmField,
    asrAutoSave,
    llmAutoSave,
    isDirty: asrAutoSave.isDirty || llmAutoSave.isDirty,
    flushDirty,
    backendStatus,
    llmTestResult,
    externalPreprocessing,
    asrWarning: asrEndpointPrivacyWarning(asr.externalEndpoint),
    llmWarning: endpointPrivacyWarning(llm.endpoint),
    conflict,
    reload: load,
    testAsr,
    testingAsr,
    asrTestResult,
    testLlm,
    discoverLlmModels
  };
}
