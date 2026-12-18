import "@testing-library/jest-dom/vitest";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { useIsVahtaRole } from "@/hooks/use-is-vahta-role";
import { RoleThemeProvider } from "./providers";

vi.mock("@/hooks/use-is-vahta-role", () => ({ useIsVahtaRole: vi.fn() }));

it("switches theme defaults after profile loading and isolates saved preferences", () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const root = createRoot(document.createElement("div"));
  const html = document.documentElement;
  const original = html.className;
  const show = (vahta: boolean) => {
    vi.mocked(useIsVahtaRole).mockReturnValue(vahta);
    act(() =>
      root.render(
        <RoleThemeProvider>
          <div />
        </RoleThemeProvider>,
      ),
    );
  };
  try {
    localStorage.setItem(
      "frigate-ui-theme",
      JSON.stringify({ theme: "light", colorScheme: "theme-green" }),
    );
    show(false);
    expect(html).toHaveClass("light", "theme-green");
    show(true);
    expect(html).toHaveClass("dark", "theme-blue");
    show(false);
    expect(html).toHaveClass("light", "theme-green");
    localStorage.setItem(
      "frigate-ui-theme-vahta",
      JSON.stringify({ theme: "dark", colorScheme: "theme-nord" }),
    );
    show(true);
    expect(html).toHaveClass("dark", "theme-nord");
  } finally {
    act(() => root.unmount());
    html.className = original;
    localStorage.clear();
    vi.unstubAllGlobals();
  }
});
