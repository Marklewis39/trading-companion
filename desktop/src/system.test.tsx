import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SystemCard } from "./components/SystemCard";
import { mockFetch } from "./test-utils";

const base = { version: "0.1.0", data_folder: "C:\\data", check: null, orders_held: [], restore_waiting: false, crash_reports: 0, crash_folder: null };
const NOTE = "This checks that the system works. It says nothing about whether a strategy makes money.";
afterEach(() => (cleanup(), vi.unstubAllGlobals()));

describe("System card (T25)", () => {
  it("runs the check, names the failed stage and always shows the honest note", async () => {
    let checked = false;
    const result = { ok: false, at: "2026-12-20T00:00:00Z", note: NOTE, stages: [{ id: "data", name: "Market data", status: "pass", detail: "fine" }, { id: "risk", name: "Risk limits", status: "fail", detail: "not refused" }] };
    mockFetch({ "/v1/system/check": () => ((checked = true), result), "/v1/system": () => ({ ...base, check: checked ? result : null, orders_held: checked ? ["The system check after the update failed"] : [] }) });
    render(<SystemCard />);
    fireEvent.click(await screen.findByText("Run system check"));
    await screen.findByText("Something does not work.");
    expect(screen.getByText(/not refused/).textContent).toContain("Failed");
    expect(screen.getByText(NOTE)).toBeTruthy();
    expect(screen.getByText(/Orders to a connected account are held back/)).toBeTruthy();
  });

  it("restores only after a confirmation and sends the file unchanged", async () => {
    const sent: string[] = [];
    mockFetch({ "/v1/system/restore": (b: unknown) => (sent.push((b as { content: string }).content), { restart_needed: true }), "/v1/system": base });
    render(<SystemCard />);
    const bytes = new Uint8Array(70_000).map((_, i) => i % 256);
    fireEvent.change(await screen.findByLabelText("Backup file"), { target: { files: [new File([bytes], "b.zip")] } });
    expect(sent).toHaveLength(0);
    fireEvent.click(await screen.findByText("Restore"));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(Uint8Array.from(atob(sent[0]), (c) => c.charCodeAt(0))).toEqual(bytes);
  });

  it("says where to get a newer version, only when asked", async () => {
    const asked: number[] = [];
    mockFetch({ "/v1/system/update": () => (asked.push(1), { ok: true, newer: true, text: "Version 0.2.0 is available. You have 0.1.0.", url: "https://example.test/v0.2.0" }), "/v1/system": base });
    render(<SystemCard />);
    const button = await screen.findByText("Check for updates");
    expect(asked).toHaveLength(0);
    fireEvent.click(button);
    expect((await screen.findByLabelText("Updates")).textContent).toContain("https://example.test/v0.2.0");
  });
});
