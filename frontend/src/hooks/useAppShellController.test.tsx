import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import "../i18n";

const mocks = vi.hoisted(() => ({
  confirm: vi.fn()
}));

vi.mock("../components/dialog/UnifiedDialog", () => ({
  useDialog: () => ({ confirm: mocks.confirm })
}));
import { useAppShellController } from "./useAppShellController";

const baseParams = {
  selected: null,
  setSelected: vi.fn(),
  view: "library" as const,
  openSettings: vi.fn(),
  initialized: true,
  navigationReady: true,
  rootsLength: 1,
  activeSavedViewId: null,
  selectedPlaylistId: null,
  selectedTag: undefined
};

describe("useAppShellController", () => {
  beforeEach(() => {
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn()
    }));
    mocks.confirm.mockReset();
  });

  it("does not open onboarding until navigation has loaded successfully", async () => {
    const { result, rerender } = renderHook(
      (props) => useAppShellController(props),
      { initialProps: { ...baseParams, navigationReady: false, rootsLength: 0 } }
    );

    expect(result.current.onboardingOpen).toBe(false);
    rerender({ ...baseParams, navigationReady: true, rootsLength: 0 });
    await waitFor(() => expect(result.current.onboardingOpen).toBe(true));
  });

  it.each(["setInspectorDirty", "setSettingsDirty"] as const)(
    "guards browser navigation until edits are saved (%s)", (markDirty) => {
      const { result, unmount } = renderHook(() => useAppShellController(baseParams));
      const canLeave = () => window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
      expect(canLeave()).toBe(true);
      act(() => result.current[markDirty](true));
      expect(canLeave()).toBe(false);
      act(() => result.current[markDirty](false));
      expect(canLeave()).toBe(true);
      act(() => result.current[markDirty](true));
      unmount();
      expect(canLeave()).toBe(true);
    }
  );

  it("keeps the workspace open when the user declines to discard changes", async () => {
    mocks.confirm.mockResolvedValue(false);
    const { result } = renderHook(() => useAppShellController(baseParams));
    act(() => result.current.setInspectorDirty(true));
    await expect(result.current.prepareWorkspaceNavigation()).resolves.toBe(false);
    expect(mocks.confirm).toHaveBeenCalledOnce();
  });
});
