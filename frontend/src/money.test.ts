import { describe, expect, it } from "vitest";
import { money } from "./App";

describe("money formatting uses exact integer paise handling", () => {
  it("formats whole rupee totals without decimals", () => {
    expect(money(11500)).toBe("₹115");
    expect(money(0)).toBe("₹0");
  });

  it("formats paise with a two-digit fraction", () => {
    expect(money(200001)).toBe("₹2,000.01");
    expect(money(1)).toBe("₹0.01");
  });

  it("formats values above Number.MAX_SAFE_INTEGER exactly when given as strings", () => {
    const huge = "900719925474099101";
    expect(money(huge)).toBe("₹9,007,199,254,740,991.01");
    const safePlusOne = String(Number.MAX_SAFE_INTEGER + 1);
    expect(money(safePlusOne)).toBe("₹90,071,992,547,409.92");
  });

  it("returns a dash for missing or non-integer amounts", () => {
    expect(money(undefined)).toBe("—");
    expect(money(NaN)).toBe("—");
    expect(money(1.5)).toBe("—");
    expect(money("12.5")).toBe("—");
  });
});
