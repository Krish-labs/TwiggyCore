import { api } from "./client";
import type { PendingOrder } from "../types/api";

const path = (id: string) => `/api/genie/pending-orders/${encodeURIComponent(id)}`;

export function getPendingOrder(id: string): Promise<PendingOrder> {
  return api<PendingOrder>(path(id), { csrf: true });
}

export function approveOrder(id: string): Promise<PendingOrder> {
  return api<PendingOrder>(`${path(id)}/approve`, { method: "POST" });
}

export function acknowledgeHighValue(id: string): Promise<PendingOrder> {
  return api<PendingOrder>(`${path(id)}/acknowledge-high-value`, { method: "POST" });
}

export function rejectOrder(id: string): Promise<PendingOrder> {
  return api<PendingOrder>(`${path(id)}/reject`, { method: "POST" });
}
