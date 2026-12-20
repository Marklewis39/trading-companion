// The few parts of the extension API this extension uses, typed by hand so that no extra package is needed.
export interface Tab {
  url?: string; // only filled in for sites the user allowed
  title?: string;
}

interface Listener {
  addListener: (f: () => void) => void;
  removeListener: (f: () => void) => void;
}

export interface ChromeApi {
  runtime: { id: string };
  sidePanel: { setPanelBehavior: (o: { openPanelOnActionClick: boolean }) => Promise<void> };
  storage: {
    local: {
      get: (k: string) => Promise<Record<string, unknown>>;
      set: (v: Record<string, unknown>) => Promise<void>;
      remove: (k: string) => Promise<void>;
    };
  };
  permissions: {
    contains: (p: { origins: string[] }) => Promise<boolean>;
    request: (p: { origins: string[] }) => Promise<boolean>;
  };
  tabs: {
    query: (q: { active: boolean; currentWindow: boolean }) => Promise<Tab[]>;
    onActivated: Listener;
    onUpdated: Listener;
  };
}

export const chromeApi = (globalThis as unknown as { chrome: ChromeApi }).chrome;
