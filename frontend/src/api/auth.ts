import { api, setCsrfToken } from "./client";
import type { GenieSession } from "../types/api";

export interface ProfileInput {
  diet: "veg" | "jain" | "eggetarian" | "nonveg";
  allergens: string[];
  city: string;
  budget: string;
  address?: string;
}

const MAX_BUDGET_RUPEES = 92233720368547758n;

function serializeProfile(profile: ProfileInput): string {
  if (!/^[1-9]\d*$/.test(profile.budget)) {
    throw new Error("Enter a whole-number budget greater than ₹0.");
  }
  const budget = BigInt(profile.budget);
  if (budget > MAX_BUDGET_RUPEES) {
    throw new Error("The budget is above the supported maximum.");
  }
  const { budget: _budget, ...fields } = profile;
  return `${JSON.stringify(fields).slice(0, -1)},"budget":${budget.toString()}}`;
}

export async function currentSession(): Promise<GenieSession> {
  const session = await api<GenieSession>("/api/genie/session");
  setCsrfToken(session.csrf_token);
  return session;
}

export async function startDemo(profile: ProfileInput): Promise<GenieSession> {
  const session = await api<GenieSession>("/api/genie/session/demo", {
    method: "POST",
    bootstrap: true,
    body: serializeProfile(profile),
  });
  setCsrfToken(session.csrf_token);
  return session;
}

export async function register(
  profile: ProfileInput & { email: string; password: string; address: string },
): Promise<GenieSession> {
  const session = await api<GenieSession>("/api/genie/session/register", {
    method: "POST",
    bootstrap: true,
    body: serializeProfile(profile),
  });
  setCsrfToken(session.csrf_token);
  return session;
}

export async function login(email: string, password: string): Promise<GenieSession> {
  const session = await api<GenieSession>("/api/genie/session/login", {
    method: "POST",
    bootstrap: true,
    body: JSON.stringify({ email, password }),
  });
  setCsrfToken(session.csrf_token);
  return session;
}

export async function logout(): Promise<void> {
  await api<void>("/api/genie/session/logout", { method: "POST" });
  setCsrfToken(null);
}
