import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { LocaleProvider } from "../i18n/LocaleProvider";
import StartupScreen from "./StartupScreen";

describe("StartupScreen", () => {
  it("shows an actionable permission hint and recovery actions", () => {
    const onRetry = vi.fn();
    render(
      <LocaleProvider>
        <StartupScreen
          state="error"
          error="Permission denied while opening database"
          onRetry={onRetry}
        />
      </LocaleProvider>
    );

    expect(screen.getByRole("alert")).toHaveTextContent(/权限|permission/i);
    fireEvent.click(screen.getByRole("button", { name: /重试|Retry/ }));

    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("only offers retry and terminal recovery guidance in a browser", () => {
    const onRetry = vi.fn();
    render(<LocaleProvider><StartupScreen state="error" onRetry={onRetry} /></LocaleProvider>);
    expect(screen.getByRole("alert")).toHaveTextContent(/终端|terminal/);
    expect(screen.getAllByRole("button")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /重试|Retry/ }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("renders a non-error startup status", () => {
    render(
      <LocaleProvider>
        <StartupScreen state="starting" onRetry={vi.fn()} />
      </LocaleProvider>
    );

    expect(screen.getByRole("status")).toHaveTextContent(/正在启动|Starting/i);
    expect(screen.queryByRole("button", { name: /重试|Retry/ })).toBeNull();
  });
});
