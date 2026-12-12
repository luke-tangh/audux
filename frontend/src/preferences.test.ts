import { describe, expect, it, vi } from "vitest";
import { LitePreferences } from "./preferences";

describe("Lite SQLite preferences", () => {
  it("reads the per-library snapshot and skips unchanged startup writes", async () => {
    const save = vi.fn();
    const state = new LitePreferences({ volume: "0.25", "audux-theme": "dark" }, save, vi.fn());
    expect(state.getItem("audux-theme")).toBe("dark");
    state.setItem("volume", "0.25");
    state.removeItem("audux-playback-session");
    await state.flush();
    expect(save).not.toHaveBeenCalled();
  });

  it("serializes writes, preserving the latest edit and queue removal", async () => {
    let complete!: () => void;
    const save = vi.fn().mockReturnValueOnce(new Promise<void>((resolve) => {
      complete = resolve;
    })).mockResolvedValue(undefined);
    const state = new LitePreferences({}, save, vi.fn());
    state.setItem("volume", "0.1");
    state.setItem("volume", "0.25");
    state.setItem("audux-playback-session", "queue");
    state.removeItem("audux-playback-session");
    expect(save).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenCalledWith({ volume: "0.1" });
    complete();
    await state.flush();
    expect(save).toHaveBeenLastCalledWith({ volume: "0.25", "audux-playback-session": null });
    expect(state.getItem("audux-playback-session")).toBeNull();
  });

  it("keeps failed changes for retry when quitting", async () => {
    const save = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(undefined);
    const warn = vi.fn();
    const state = new LitePreferences({}, save, warn);
    state.setItem("audux-language", "zh-CN");
    await expect(state.flush()).rejects.toThrow("offline");
    expect(warn).toHaveBeenCalledOnce();
    expect(state.getItem("audux-language")).toBe("zh-CN");
    await state.flush();
    expect(save).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenLastCalledWith({ "audux-language": "zh-CN" });
  });
});
