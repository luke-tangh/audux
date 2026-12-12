import type { TFunction } from "i18next";

export function toErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function parseParams(value?: string | null): Record<string, unknown> {
  if (!value) return {};
  try {
    const parsed: unknown = JSON.parse(value);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : {};
  } catch {
    return {};
  }
}

export function localizedStoredError(
  t: TFunction,
  code?: string | null,
  params?: string | null,
  fallback?: string | null
): string {
  if (!code) return fallback || t("common.empty.unknownError");
  return t(`errors.${code}`, {
    ...parseParams(params),
    defaultValue: fallback || t("common.empty.unknownError")
  });
}

export function localizedPrivacyWarning(
  t: TFunction,
  code?: string | null,
  fallback?: string | null
): string {
  if (!code) return fallback || "";
  return t(`warnings.${code}`, { defaultValue: fallback || code });
}
