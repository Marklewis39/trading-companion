// Which market is on the screen? Read from the tab's address and title only: nothing is read from, or put into, a page.

export interface Site {
  name: string;
  origin: string; // the permission the user grants for this site
  hosts: RegExp;
}

export const SITES: Site[] = [
  { name: "TradingView", origin: "https://*.tradingview.com/*", hosts: /(^|\.)tradingview\.com$/ },
  { name: "Binance", origin: "https://*.binance.com/*", hosts: /(^|\.)binance\.com$/ },
  { name: "Bybit", origin: "https://*.bybit.com/*", hosts: /(^|\.)bybit\.com$/ },
  { name: "OKX", origin: "https://*.okx.com/*", hosts: /(^|\.)okx\.com$/ },
];

/** "OANDA:XAUUSD" gives "XAUUSD", "BTCUSDT.P" and "btc-usdt-swap" give "BTCUSDT". Null when it is no symbol. */
export function clean(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const s = raw
    .trim()
    .toUpperCase()
    .replace(/^.*:/, "")
    .replace(/\.P$/, "")
    .replace(/[-_/](SWAP|PERP)$/, "")
    .replace(/[-_/]/g, "");
  return s.length <= 20 && /^[A-Z0-9]{2,}(\.[A-Z0-9]+)?$/.test(s) && /[A-Z]/.test(s) ? s : null;
}

export function siteOf(url: string | undefined): Site | null {
  try {
    const u = new URL(url ?? "");
    return u.protocol === "https:" ? (SITES.find((s) => s.hosts.test(u.hostname)) ?? null) : null;
  } catch {
    return null;
  }
}

export function detect(url: string | undefined, title: string | undefined): string | null {
  const site = siteOf(url);
  if (!site || !url) return null;
  const u = new URL(url);
  const parts = u.pathname.split("/").filter(Boolean);
  const after = (found: number) => (found >= 0 ? clean(parts[found + 1]) : null);
  switch (site.name) {
    case "TradingView": {
      // the title follows the chart ("XAUUSD 2,650.12 ▲ +0.5% …"); the address keeps the symbol the page opened with
      const live = title?.match(/^([A-Z0-9.!_]{2,20})\s+[\d,. ]*\d/);
      if (live) return clean(live[1]);
      const page = parts[parts.indexOf("symbols") + 1]; // /symbols/OANDA-XAUUSD/
      return clean(u.searchParams.get("symbol")) ?? (parts.includes("symbols") ? clean(page?.replace(/^[A-Z0-9]+-/, "")) : null);
    }
    case "Binance": // /en/trade/BTC_USDT, /en/futures/BTCUSDT
      return after(parts.findIndex((p) => ["trade", "futures", "delivery"].includes(p)));
    case "Bybit": {
      // /trade/spot/BTC/USDT, /trade/usdt/BTCUSDT
      const i = parts.indexOf("trade");
      return i < 0 ? null : clean(parts.slice(i + 2, i + 4).join(""));
    }
    default: // OKX: /trade-spot/btc-usdt, /trade-swap/btc-usdt-swap
      return after(parts.findIndex((p) => p.startsWith("trade-")));
  }
}
