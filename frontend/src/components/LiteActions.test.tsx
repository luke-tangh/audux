import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LocaleProvider } from "../i18n/LocaleProvider";
import OnboardingWizard from "./OnboardingWizard";
import UpdatesSettingsTab from "./settings/UpdatesSettingsTab";

const mocks = vi.hoisted(() => ({
  litePickerStatus: vi.fn(),
  pickLitePath: vi.fn(),
  importLibraryRoot: vi.fn(),
  checkLiteUpdate: vi.fn(),
  prepareApplicationUpdate: vi.fn()
}));

vi.mock("../runtime", () => ({ BROWSER_LITE_MODE: true }));
vi.mock("../api", () => ({ api: mocks }));

function renderOnboarding() {
  return render(
    <LocaleProvider>
      <OnboardingWizard open onClose={vi.fn()} onImported={vi.fn()} />
    </LocaleProvider>
  );
}

const picker = () => screen.findByRole("button", { name: /选择文件夹|Choose folder/ });
const check = () => screen.findByRole("button", { name: /检查更新|Check for updates/ });
const snapshot = () => screen.findByRole("button", { name: /创建升级前安全快照|Create pre-update snapshot/ });

const release = {
  current_version: "1.0.0",
  latest_version: "1.10.2",
  available: true,
  archive_name: "audux-lite-x86_64-unknown-linux-gnu.zip"
};

describe("Lite file selection", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mocks.litePickerStatus.mockResolvedValue({ available: true });
  });

  it("allows manual editing after cancellation and never imports on selection alone", async () => {
    mocks.pickLitePath.mockResolvedValueOnce({ path: null }).mockResolvedValueOnce({ path: "/music" });
    renderOnboarding();
    const field = screen.getByRole("textbox", { name: /音频文件夹|Audio folder/ });
    fireEvent.change(field, { target: { value: "/typed" } });
    fireEvent.click(await picker());
    await waitFor(() => expect(field).toBeEnabled());
    expect(field).toHaveValue("/typed");
    expect(screen.queryByRole("alert")).toBeNull();
    fireEvent.click(await picker());
    await waitFor(() => expect(field).toHaveValue("/music"));
    expect(mocks.pickLitePath).toHaveBeenCalledWith("folder", expect.any(AbortSignal));
    expect(mocks.importLibraryRoot).not.toHaveBeenCalled();
  });

  it("keeps manual input available when no system dialog is installed", async () => {
    mocks.litePickerStatus.mockResolvedValue({ available: false });
    renderOnboarding();
    await waitFor(() => expect(mocks.litePickerStatus).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: /选择文件夹|Choose folder/ })).toBeNull();
    expect(screen.getByRole("textbox")).toBeEnabled();
  });

  it("recovers from a failed dialog and aborts an open one on unmount", async () => {
    mocks.pickLitePath.mockRejectedValueOnce(new Error("unavailable"))
      .mockReturnValueOnce(new Promise(() => {}));
    const view = renderOnboarding();
    fireEvent.click(await picker());
    expect(await screen.findByRole("alert")).toHaveTextContent(/粘贴|Paste/);
    expect(screen.getByRole("textbox")).toBeEnabled();
    fireEvent.click(await picker());
    expect(screen.getByRole("textbox")).toBeDisabled();
    const signal = mocks.pickLitePath.mock.calls[1][1] as AbortSignal;
    view.unmount();
    expect(signal.aborted).toBe(true);
  });
});

describe("Lite manual updates", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    mocks.checkLiteUpdate.mockResolvedValue(release);
    render(<LocaleProvider><UpdatesSettingsTab /></LocaleProvider>);
  });

  it("checks only on request, links to the release and creates a verified snapshot separately", async () => {
    expect(mocks.checkLiteUpdate).not.toHaveBeenCalled();
    fireEvent.click(await check());
    expect(await screen.findByText(release.archive_name)).toBeInTheDocument();
    expect(screen.getByRole("link")).toHaveAttribute("href", "https://github.com/luke-tangh/audux/releases/tag/v1.10.2");
    expect(mocks.prepareApplicationUpdate).not.toHaveBeenCalled();
    mocks.prepareApplicationUpdate.mockResolvedValue({
      ok: true,
      target_version: "1.10.2",
      backup: { name: "pre-update-123", integrity_status: "valid", restore_compatible: true }
    });
    fireEvent.click(await snapshot());
    expect(await screen.findByText(/pre-update-123/)).toBeInTheDocument();
    expect(mocks.prepareApplicationUpdate).toHaveBeenCalledWith("1.10.2");
    expect(screen.queryByRole("button", { name: /安全下载并安装|Download and install/ })).toBeNull();
  });

  it("keeps the manual link after a failed check and allows retry", async () => {
    mocks.checkLiteUpdate.mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ ...release, available: false, latest_version: "1.0.0" });
    fireEvent.click(await check());
    expect(await screen.findByRole("alert")).toHaveTextContent(/官方下载页|downloads page/);
    expect(screen.getByRole("link")).toHaveAttribute("href", "https://github.com/luke-tangh/audux/releases/latest");
    fireEvent.click(await check());
    expect(await screen.findByRole("status")).toHaveTextContent(/最新版本|latest version/);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("does not recommend replacing the executable without a published archive", async () => {
    mocks.checkLiteUpdate.mockResolvedValue({ ...release, archive_name: null });
    fireEvent.click(await check());
    expect(await screen.findByText(/请保留当前版本|Keep your current version/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /创建升级前安全快照|Create pre-update snapshot/ })).toBeNull();
  });

  it("does not mark a blocked or invalid backup as ready", async () => {
    mocks.prepareApplicationUpdate.mockRejectedValueOnce(new Error("active tasks"))
      .mockResolvedValueOnce({
        ok: true, target_version: "1.10.2",
        backup: { name: "bad", integrity_status: "invalid", restore_compatible: false }
      });
    fireEvent.click(await check());
    fireEvent.click(await snapshot());
    expect(await screen.findByRole("alert")).toHaveTextContent("active tasks");
    fireEvent.click(await snapshot());
    expect(await screen.findByRole("alert")).toHaveTextContent(/快照未通过|verification failed/);
    expect(screen.queryByRole("status")).toBeNull();
  });
});
