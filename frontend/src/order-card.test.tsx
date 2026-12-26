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

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("order approval controls", () => {
  it("shows a pending preview as review and requires a final amount confirmation", () => {
    render(<OrderCard order={baseOrder({ total_paise: 200000 })} {...props} />);
    expect(screen.getByRole("region", { name: "Order preview" })).toHaveTextContent("Review order");
    expect(screen.queryByText("Confirmed")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Review order" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Test Kitchen");
    expect(screen.getByRole("alertdialog")).toHaveTextContent("₹2,000");
    expect(props.onAction).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Place order" }));
    expect(props.onAction).toHaveBeenCalledWith("approve");
    expect(screen.queryByRole("button", { name: /acknowledge/i })).not.toBeInTheDocument();
  });

  it("shows the exact authoritative total for amounts above Number.MAX_SAFE_INTEGER", () => {
    render(<OrderCard order={baseOrder({ total_paise: "900719925474099101" })} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Review order" }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Payable amount: ₹9,007,199,254,740,991.01");
  });

  it("requires a separate high-value acknowledgement after approval", () => {
    const { rerender } = render(<OrderCard order={baseOrder({ total_paise: 200001 })} {...props} />);
    expect(screen.getByRole("button", { name: "Review order" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /acknowledge/i })).not.toBeInTheDocument();
    rerender(<OrderCard order={baseOrder({ total_paise: 200001, status: "AWAITING_HIGH_VALUE_ACK", approval_required: false, high_value_acknowledgement_required: true })} {...props} />);
    expect(screen.queryByRole("button", { name: "Review order" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Review acknowledgement" }));
    expect(props.onAction).not.toHaveBeenCalledWith("acknowledge");
    expect(screen.getByRole("alertdialog")).toHaveTextContent("₹2,000.01");
    fireEvent.click(screen.getByRole("button", { name: "Acknowledge and place order" }));
    expect(props.onAction).toHaveBeenCalledWith("acknowledge");
  });

  it("shows placed only after backend placement and uses an order details title", () => {
    render(<OrderCard order={baseOrder({ status: "PLACED", order_id: "order-1", expires_at: "2020-01-01T00:00:00Z" })} {...props} />);
    expect(screen.getByRole("region", { name: "Order details" })).toHaveTextContent("Order placed");
    expect(screen.getByText(/ordering service placed your order/i)).toBeInTheDocument();
    expect(screen.queryByText("Preview expired")).not.toBeInTheDocument();
  });

  it("does not show a placed state after a failed placement", () => {
    render(<OrderCard order={baseOrder({ status: "FAILED" })} {...props} />);
    expect(screen.getByText("Placement failed")).toBeInTheDocument();
    expect(screen.queryByText("Order placed")).not.toBeInTheDocument();
  });

  it("offers only a read-only refresh for an unknown placement outcome", () => {
    render(<OrderCard order={baseOrder({ status: "OUTCOME_UNKNOWN" })} {...props} />);
    expect(screen.getByText(/manual resolution is required/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(props.onRefresh).toHaveBeenCalledTimes(1);
    expect(props.onAction).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /approve|retry|acknowledge/i })).not.toBeInTheDocument();
  });

  it.each(["PENDING_APPROVAL", "AWAITING_HIGH_VALUE_ACK"] as const)(
    "fails closed for %s when expiry is invalid",
    (status) => {
      render(<OrderCard order={baseOrder({ status, expires_at: "not-a-timestamp" })} {...props} />);
      expect(screen.getByText(/expiry could not be verified/i)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /review order|review acknowledgement/i })).not.toBeInTheDocument();
      expect(props.onAction).not.toHaveBeenCalled();
    },
  );

  it.each(["PENDING_APPROVAL", "AWAITING_HIGH_VALUE_ACK"] as const)(
    "treats the expiry boundary as expired for %s and permits only a future expiry",
    (status) => {
      vi.useFakeTimers();
      const boundary = new Date("2030-01-01T00:00:00.000Z");
      vi.setSystemTime(boundary);
      const expiredOrder = baseOrder({
        status,
        expires_at: boundary.toISOString(),
        total_paise: status === "AWAITING_HIGH_VALUE_ACK" ? 200001 : 200000,
      });
      const { rerender } = render(<OrderCard order={expiredOrder} {...props} />);
      expect(screen.getByText(/preview has expired/i)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /review order|review acknowledgement/i })).not.toBeInTheDocument();

      rerender(<OrderCard order={{ ...expiredOrder, expires_at: new Date(boundary.getTime() + 1).toISOString() }} {...props} />);
      expect(screen.getByRole("button", { name: status === "PENDING_APPROVAL" ? "Review order" : "Review acknowledgement" })).toBeEnabled();
    },
  );

  it("rechecks expiry when the explicit confirmation dialog is submitted", () => {
    vi.useFakeTimers();
    const boundary = new Date("2030-01-01T00:00:00.000Z");
    vi.setSystemTime(boundary);
    render(<OrderCard order={baseOrder({ expires_at: new Date(boundary.getTime() + 1).toISOString() })} {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Review order" }));
    vi.setSystemTime(new Date(boundary.getTime() + 1));
    fireEvent.click(screen.getByRole("button", { name: "Place order" }));
    expect(props.onAction).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(/expired or its expiry could not be verified/i);
  });

  it.each(["REJECTED", "EXPIRED"])("never exposes placement actions for %s", (status) => {
    render(<OrderCard order={baseOrder({ status })} {...props} />);
    expect(screen.queryByRole("button", { name: /review order|review acknowledgement|place order|acknowledge and place order/i })).not.toBeInTheDocument();
    expect(props.onAction).not.toHaveBeenCalled();
  });
});
