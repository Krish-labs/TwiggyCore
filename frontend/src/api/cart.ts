import { api } from "./client";
import type { CartSnapshot } from "../types/api";

/** Fetch the current authenticated cart through the BFF's official MCP view_cart call. */
export function refreshCart(): Promise<CartSnapshot> {
  return api<CartSnapshot>("/api/genie/cart", { csrf: true });
}
