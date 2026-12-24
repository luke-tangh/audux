import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LocaleProvider } from "../i18n/LocaleProvider";
import { ThemeProvider } from "../theme";
import { DialogProvider } from "./dialog/UnifiedDialog";
import SettingsPanel from "./SettingsPanel";

const apiMocks = vi.hoisted(() => ({
  health: vi.fn(),
  testAsr: vi.fn(),
  listLibraryRoots: vi.fn(),
  providerSection: vi.fn(),
  listScanTasks: vi.fn(),
  listTags: vi.fn(),
  previewTagDeletion: vi.fn(),
  deleteTag: vi.fn(),
  listPlaylists: vi.fn(),
  getExternalAsrPreprocessingStatus: vi.fn(),
  listDatabaseBackups: vi.fn(),
  getDatabaseRestoreStatus: vi.fn(),
  getLogs: vi.fn(),
  getLibraryHealth: vi.fn(),
  listLibraryHealthTasks: vi.fn(),
  cancelLibraryHealthTask: vi.fn(),
  setSettingsSection: vi.fn()
}));

vi.mock("../api", () => ({
  api: apiMocks,
  asrEndpointPrivacyWarning: (url: string) => url.includes(".example.test") ? "remote" : null,
  endpointPrivacyWarning: () => null
}));

function renderPanel(
  onBeforeLeaveChange?: (handler: (() => Promise<boolean>) | null) => void,
  onDirtyChange = vi.fn()
) {
  render(
    <LocaleProvider>
      <ThemeProvider>
        <DialogProvider>
          <SettingsPanel
            refresh={vi.fn()}
            activityCenterEnabled={false}
            onActivityCenterEnabledChange={vi.fn().mockResolvedValue(undefined)}
            onBeforeLeaveChange={onBeforeLeaveChange}
            onDirtyChange={onDirtyChange}
          />
        </DialogProvider>
      </ThemeProvider>
    </LocaleProvider>
  );

  return { onDirtyChange };
}

async function editLlmModel() {
  fireEvent.click(screen.getByRole("button", { name: "LLM" }));
  const model = await screen.findByLabelText(/模型名称|Model name/);
  fireEvent.change(model, { target: { value: "local-model" } });
}

describe("settings auto-save", () => {
  beforeEach(() => {
    for (const mock of Object.values(apiMocks)) mock.mockReset();

    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({
      matches: false,
      media: "",
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn()
    }));

    apiMocks.health.mockResolvedValue({ status: "ok" });
    apiMocks.listLibraryRoots.mockResolvedValue([]);
    apiMocks.providerSection.mockResolvedValue({ revision: "before", items: [] });
    apiMocks.listScanTasks.mockResolvedValue([]);
    apiMocks.listTags.mockResolvedValue([]);
    apiMocks.listPlaylists.mockResolvedValue([]);
    apiMocks.getExternalAsrPreprocessingStatus.mockResolvedValue({
      available: true,
      ffmpeg_available: true,
      ffprobe_available: true,
      vad_available: true,
      vad_model_available: true,
      missing: []
    });
    apiMocks.listDatabaseBackups.mockResolvedValue([]);
    apiMocks.getDatabaseRestoreStatus.mockResolvedValue(null);
    apiMocks.getLogs.mockResolvedValue({ content: "" });
    apiMocks.getLibraryHealth.mockResolvedValue(null);
    apiMocks.listLibraryHealthTasks.mockResolvedValue([]);
    apiMocks.setSettingsSection.mockResolvedValue({ revision: "after", items: [] });
  });

  it("shows the current tag name and uses the version the user confirmed", async () => {
    apiMocks.listTags.mockResolvedValue([{ id: 7, name: "old" }]);
    apiMocks.previewTagDeletion.mockResolvedValue({ name: "updated", entry_count: 0, revision: "seen" });
    apiMocks.deleteTag.mockResolvedValue({ ok: true });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /维护|Maintenance/ }));
    const row = (await screen.findByText("#old")).closest(".tag") as HTMLElement;
    fireEvent.click(within(row).getByRole("button", { name: /删除|Delete/ }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("#updated");
    expect(apiMocks.deleteTag).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: /删除标签|Delete tag/ }));
    await waitFor(() => expect(apiMocks.deleteTag).toHaveBeenCalledWith(7, "seen"));
  });

  it("loads health only while selected and follows the missing recording cursor", async () => {
    const summary = {
      roots: [], missing_audio: [], duplicate_groups: [], next_missing_id: 200, missing_snapshot: "page-version"
    };
    apiMocks.getLibraryHealth.mockResolvedValueOnce(summary).mockResolvedValueOnce({
      ...summary, next_missing_id: null, missing_audio: [{ id: 201, title: "last", file_path: "last.wav" }]
    });
    renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    expect(apiMocks.getLibraryHealth).not.toHaveBeenCalled();
    expect(apiMocks.listLibraryHealthTasks).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: /资料库健康|Library Health/ }));
    fireEvent.click(await screen.findByRole("button", { name: /下一页缺失录音|Next missing/ }));
    await waitFor(() => expect(apiMocks.getLibraryHealth).toHaveBeenLastCalledWith(200, 0, "page-version"));
    expect(await screen.findByRole("button", { name: /上一页缺失录音|Previous missing/ })).toBeEnabled();
    await waitFor(() => expect(apiMocks.listLibraryHealthTasks).toHaveBeenCalledWith(20, "status"), { timeout: 4000 });
    expect(apiMocks.getLibraryHealth).toHaveBeenCalledTimes(2);
  });

  it("keeps a long check cancelable and refreshes when it leaves the active set", async () => {
    const history = Array.from({ length: 20 }, (_, index) => ({
      id: index + 2, status: "done", task_type: "health_check", processed_items: 1, total_items: 1
    }));
    const check = { ...history[0], id: 1, status: "running" };
    apiMocks.getLibraryHealth.mockResolvedValue({ roots: [], duplicate_groups: [], missing_audio: [] });
    apiMocks.listLibraryHealthTasks.mockResolvedValueOnce([check, ...history])
      .mockResolvedValueOnce([{ ...check, status: "cancel_requested" }, ...history])
      .mockResolvedValue(history);
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /资料库健康|Library Health/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^(取消|Cancel)$/ }));
    await waitFor(() => expect(apiMocks.cancelLibraryHealthTask).toHaveBeenCalledWith(1));
    await waitFor(() => expect(apiMocks.getLibraryHealth).toHaveBeenCalledTimes(3), { timeout: 4500 });
    expect(screen.queryByText(/^#1 ·/)).not.toBeInTheDocument();
  }, 8000);

  it("browses duplicate groups independently of the missing recordings cursor", async () => {
    const first = { roots: [], missing_audio: [], duplicate_groups: [], next_duplicate_offset: 100 };
    apiMocks.getLibraryHealth.mockResolvedValueOnce(first).mockResolvedValueOnce({
      ...first, duplicate_offset: 100, next_duplicate_offset: null,
      duplicate_groups: [{ candidate_key: "last", title: "Group 101", audio_items: [] }]
    }).mockResolvedValueOnce(first);
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: /资料库健康|Library Health/ }));
    fireEvent.click(await screen.findByRole("button", { name: /下一页重复候选|Next duplicate/ }));
    expect(await screen.findByText("Group 101")).toBeInTheDocument();
    expect(apiMocks.getLibraryHealth).toHaveBeenLastCalledWith(0, 100, undefined);
    fireEvent.click(screen.getByRole("button", { name: /上一页重复候选|Previous duplicate/ }));
    await waitFor(() => expect(apiMocks.getLibraryHealth).toHaveBeenLastCalledWith(0, 0, undefined));
  });

  it("keeps old local installations inactive until the user selects a service", async () => {
    apiMocks.providerSection.mockResolvedValue({ revision: "before", items: [
      { key: "asr.provider", value: "faster_whisper" },
      { key: "asr.external.endpoint", value: "https://old.example.test/v1" },
      { key: "asr.external.allow_remote_endpoint", value: "true" }
    ] });
    renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "ASR" }));
    expect(await screen.findByPlaceholderText("http://127.0.0.1:8000/v1")).toHaveValue("");
    expect(screen.getByRole("button", { name: /合成音|synthetic tone/ })).toBeDisabled();
    expect(apiMocks.testAsr).not.toHaveBeenCalled();
    expect(apiMocks.setSettingsSection).not.toHaveBeenCalled();
  });

  it("drops LLM consent and the saved key reference when the destination changes", async () => {
    apiMocks.providerSection.mockResolvedValue({ revision: "before", items: [
      { key: "llm.endpoint", value: "https://old.example.test/v1" },
      { key: "llm.model_name", value: "fixture" },
      { key: "llm.allow_remote_endpoint", value: "true" },
      { key: "llm.has_api_key", value: "true" }
    ] });
    renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalledWith("llm"));
    fireEvent.click(screen.getByRole("button", { name: "LLM" }));
    const endpoint = await screen.findByDisplayValue("https://old.example.test/v1");
    fireEvent.change(endpoint, { target: { value: "https://new.example.test/v1" } });
    await waitFor(() => expect(apiMocks.setSettingsSection).toHaveBeenCalledWith("llm", expect.objectContaining({
      "llm.allow_remote_endpoint": "false",
      "llm.api_key": "",
      clearCredential: "true"
    }), "before", undefined), { timeout: 2500 });
  });

  it("probes only on request and revokes consent when changing ASR addresses", async () => {
    apiMocks.providerSection.mockResolvedValue({ revision: "before", items: [
      { key: "asr.provider", value: "external" },
      { key: "asr.external.endpoint", value: "https://old.example.test/v1" },
      { key: "asr.external.model_name", value: "offline" },
      { key: "asr.external.allow_remote_endpoint", value: "true" }
    ] });
    apiMocks.testAsr.mockResolvedValue({ has_segments: false });
    renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "ASR" }));
    const endpoint = await screen.findByDisplayValue("https://old.example.test/v1");
    const probe = screen.getByRole("button", { name: /合成音|synthetic tone/ });
    expect(apiMocks.testAsr).not.toHaveBeenCalled();
    fireEvent.click(probe);
    expect(await screen.findByText(/未返回有效分段|No timed segments/)).toBeInTheDocument();
    fireEvent.change(endpoint, { target: { value: "https://new.example.test/v1" } });
    expect(probe).toBeDisabled();
    expect(screen.queryByText(/未返回有效分段|No timed segments/)).not.toBeInTheDocument();
    await waitFor(() => expect(apiMocks.setSettingsSection).toHaveBeenCalledWith("asr", expect.objectContaining({
      "asr.provider": "disabled",
      "asr.external.allow_remote_endpoint": "false",
      "asr.external.api_key": ""
    }), "before", undefined), { timeout: 2000 });
    expect(apiMocks.testAsr).toHaveBeenCalledTimes(1);
  });

  it("automatically saves a changed section as one grouped request", async () => {
    const { onDirtyChange } = renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    await editLlmModel();
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true));

    await waitFor(() => {
      expect(apiMocks.setSettingsSection).toHaveBeenCalledTimes(1);
    }, { timeout: 2000 });
    expect(apiMocks.setSettingsSection).toHaveBeenCalledWith("llm", {
      "llm.endpoint": "",
      "llm.model_name": "local-model",
      "llm.api_key": "",
      "llm.timeout": "60",
      "llm.max_tokens": "800",
      "llm.temperature": "0.2",
      "llm.allow_remote_endpoint": "false",
      "ai.output_language": "auto"
    }, "before", undefined);
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
    expect(await screen.findByText(/已自动保存|Auto-saved/)).toBeInTheDocument();
  });

  it("flushes auto-save before switching settings sections", async () => {
    renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    await editLlmModel();
    fireEvent.click(screen.getByRole("button", { name: "ASR" }));

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "ASR" })).toHaveAttribute(
        "aria-current",
        "page"
      );
    });
    expect(apiMocks.setSettingsSection).toHaveBeenCalledTimes(1);
  });

  it("keeps invalid drafts local instead of sending them to the backend", async () => {
    const { onDirtyChange } = renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    fireEvent.click(screen.getByRole("button", { name: "LLM" }));
    fireEvent.click(await screen.findByRole("checkbox", {
      name: /显示高级设置|Show advanced settings/
    }));
    fireEvent.change(screen.getByLabelText(/Timeout/), {
      target: { value: "" }
    });

    expect(await screen.findByText(
      /LLM Timeout 必须为|LLM timeout must be/
    )).toBeInTheDocument();
    expect(apiMocks.setSettingsSection).not.toHaveBeenCalled();
    expect(onDirtyChange).toHaveBeenLastCalledWith(true);
  });

  it("flushes the latest change when leaving the settings page", async () => {
    let beforeLeave: (() => Promise<boolean>) | null = null;
    const onBeforeLeaveChange = vi.fn((handler: (() => Promise<boolean>) | null) => {
      beforeLeave = handler;
    });
    renderPanel(onBeforeLeaveChange);
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    await editLlmModel();
    await waitFor(() => expect(beforeLeave).not.toBeNull());

    let leaveResult: Promise<boolean>;
    act(() => {
      leaveResult = beforeLeave!();
    });
    await expect(leaveResult!).resolves.toBe(true);
    expect(apiMocks.setSettingsSection).toHaveBeenCalledTimes(1);
  });

  it("stays on the current section and exposes retry when auto-save fails", async () => {
    apiMocks.setSettingsSection.mockRejectedValueOnce(new Error("save failed"));
    renderPanel();
    await waitFor(() => expect(apiMocks.providerSection).toHaveBeenCalled());
    await editLlmModel();

    fireEvent.click(screen.getByRole("button", { name: "ASR" }));
    const dialog = await screen.findByRole("dialog", {
      name: /设置尚未保存|Settings not saved/
    });
    expect(dialog).toHaveTextContent(/自动保存未能完成|Auto-save could not finish/);
    expect(screen.getByRole("button", { name: "LLM" })).toHaveAttribute(
      "aria-current",
      "page"
    );
    expect(screen.getByLabelText(/模型名称|Model name/)).toHaveValue("local-model");
    expect(screen.getByRole("button", { name: /重试|Retry/ })).toBeInTheDocument();
  });
});
