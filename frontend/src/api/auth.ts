import { api, setCsrfToken } from "./client";
import type { GenieSession } from "../types/api";

export interface ProfileInput {
  diet: "veg" | "jain" | "eggetarian" | "nonveg";
  allergens: string[];
  city: string;
  budget: number;
  address?: string;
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
    body: JSON.stringify(profile),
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
    body: JSON.stringify(profile),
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
