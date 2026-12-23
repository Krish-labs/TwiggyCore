import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OrderCard } from "./App";
import type { PendingOrder } from "./types/api";

const baseOrder = (overrides: Partial<PendingOrder> = {}): PendingOrder => ({
  id: "pending-1",
  summary: { restaurant: { name: "Test Kitchen" }, items: [{ dish_id: "dish-1", name: "Masala dosa", quantity: 2, unit_price_paise: 15000, line_total_paise: 30000 }], subtotal_paise: 30000, total_paise: 30000, currency: "INR", expires_at: "2099-01-01T00:00:00Z" },
  total_paise: 30000,
  currency: "INR",
  expires_at: "2099-01-01T00:00:00Z",
  status: "PENDING_APPROVAL",
  approval_required: true,
  high_value_acknowledgement_required: false,
  order_id: null,
  ...overrides,
});

const props = { busy: false, onAction: vi.fn(), onRefresh: vi.fn(), onTrack: vi.fn() };

afterEach(cleanup);

describe("order approval controls", () => {
  it("offers one explicit approval for a total at or below ₹2,000", () => {
    render(<OrderCard order={baseOrder({ total_paise: 200000 })} {...props} />);
    expect(screen.getByRole("button", { name: "Approve order" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /acknowledge/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Approve order" }));
    expect(props.onAction).toHaveBeenCalledWith("approve");
  });

  it("requires a separate high-value acknowledgement after approval", () => {
    const { rerender } = render(<OrderCard order={baseOrder({ total_paise: 200001 })} {...props} />);
    expect(screen.getByRole("button", { name: "Approve order" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /acknowledge/i })).not.toBeInTheDocument();
    rerender(<OrderCard order={baseOrder({ total_paise: 200001, status: "AWAITING_HIGH_VALUE_ACK", approval_required: false, high_value_acknowledgement_required: true })} {...props} />);
    expect(screen.queryByRole("button", { name: "Approve order" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "I acknowledge this order exceeds ₹2,000" }));
    expect(props.onAction).toHaveBeenCalledWith("acknowledge");
  });

  it("does not offer retry for an unknown placement outcome", () => {
    render(<OrderCard order={baseOrder({ status: "OUTCOME_UNKNOWN" })} {...props} />);
    expect(screen.getByText(/could not confirm the result/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /approve|retry|acknowledge/i })).not.toBeInTheDocument();
  });
});
