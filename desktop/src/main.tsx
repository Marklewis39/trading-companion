import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { takeToken } from "./api";
import { App } from "./App";
import type { Dashboard as DashboardType } from "./dashboard/Dashboard";
import { applyOpacity, connectShell, inShell, isDashboardWindow } from "./shell";
import "./styles.css";

const root = createRoot(document.getElementById("root")!);
let dashboard = false; // T22: the full dashboard window shows the dashboard instead of the companion panel
let Dashboard: typeof DashboardType | null = null; // loaded only in that window (it carries the chart library)
const render = (hasToken: boolean, startError?: string) =>
  root.render(
    <StrictMode>
      {dashboard && Dashboard ? <Dashboard hasToken={hasToken} startError={startError} /> : <App hasToken={hasToken} startError={startError} />}
    </StrictMode>,
  );

function start(): void {
  if (dashboard) document.documentElement.classList.add("wide");

  if (inShell) {
    // desktop window: the token comes from the core the window started, never from a URL
    document.documentElement.classList.add("shell");
    if (!dashboard) applyOpacity(Number(localStorage.getItem("tc.opacity") ?? 1));
    render(false, "Starting the trading core…");
    void connectShell((msg) => render(false, msg)).then((ok) => ok && render(true));
  } else {
    const token = takeToken();
    // a new link with #token=… opened on the same page: pick it up
    window.addEventListener("hashchange", () => window.location.hash.includes("token=") && (takeToken(), window.location.reload()));
    render(Boolean(token));
  }
}

void isDashboardWindow().then(async (d) => {
  dashboard = d;
  if (d) Dashboard = (await import("./dashboard/Dashboard")).Dashboard;
  start();
});
