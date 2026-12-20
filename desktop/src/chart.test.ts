// The candle being drawn follows live prices and starts again when its time is over.
import { describe, expect, it } from "vitest";
import { addTick } from "./dashboard/ChartView";

const bar = { time: 3600, open: 10, high: 12, low: 9, close: 11 };

describe("live candle", () => {
  it("stretches with the price", () => {
    expect(addTick(bar, { bid: 13, at: 3700.5 }, 3600)).toEqual({ time: 3600, open: 10, high: 13, low: 9, close: 13 });
    expect(addTick(bar, { bid: 8, at: 7199.9 }, 3600)).toEqual({ time: 3600, open: 10, high: 12, low: 8, close: 8 });
  });
  it("starts a new candle on time, also after a quiet gap", () => {
    expect(addTick(bar, { bid: 13, at: 7200 }, 3600)).toEqual({ time: 7200, open: 13, high: 13, low: 13, close: 13 });
    expect(addTick(bar, { bid: 13, at: 14500 }, 3600).time).toBe(14400);
  });
  it("ignores an older price", () => {
    expect(addTick(bar, { bid: 99, at: 100 }, 3600)).toBe(bar);
  });
});
