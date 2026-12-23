import { act, cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api/client";
import type { GenieEvent, GenieSession } from "./types/api";

const apiMocks = vi.hoisted(() => ({
  currentSession: vi.fn(), startDemo: vi.fn(), login: vi.fn(), register: vi.fn(), logout: vi.fn(),
  listConversations: vi.fn(), createConversation: vi.fn(), getConversation: vi.fn(), listMessages: vi.fn(), listEvents: vi.fn(),
  streamTurn: vi.fn(),
}));

vi.mock("./api/auth", () => ({ currentSession: apiMocks.currentSession, startDemo: apiMocks.startDemo, login: apiMocks.login, register: apiMocks.register, logout: apiMocks.logout }));
vi.mock("./api/conversations", () => ({ listConversations: apiMocks.listConversations, createConversation: apiMocks.createConversation, getConversation: apiMocks.getConversation, listMessages: apiMocks.listMessages, listEvents: apiMocks.listEvents }));
vi.mock("./api/approvals", () => ({ getPendingOrder: vi.fn(), approveOrder: vi.fn(), acknowledgeHighValue: vi.fn(), rejectOrder: vi.fn() }));
vi.mock("./api/streaming", async () => {
  const actual = await vi.importActual<typeof import("./api/streaming")>("./api/streaming");
  return { ...actual, streamTurn: apiMocks.streamTurn };
});

import App from "./App";

const session: GenieSession = { authenticated: true, user_id: "user-1", email: null, city: "Pune", diet: "veg", default_budget_paise: 50000, allergens: [], session_expires_at: "2099-01-01T00:00:00Z", csrf_token: "csrf" };
const conversation = { id: "conversation-1", title: null, created_at: "2026-12-23T00:00:00Z", updated_at: "2026-12-23T00:00:00Z" };
const event = (id: string, sequence: number, name: string, payload: Record<string, unknown>): GenieEvent => ({ id, event: name, data: { conversation_id: conversation.id, turn_id: "turn-1", sequence, payload } });

beforeEach(() => {
  vi.clearAllMocks();
  apiMocks.currentSession.mockRejectedValue(new ApiError(401, "Your session has expired. Please sign in again."));
  apiMocks.startDemo.mockResolvedValue(session);
  apiMocks.listConversations.mockResolvedValue([]);
  apiMocks.createConversation.mockResolvedValue(conversation);
  apiMocks.getConversation.mockResolvedValue(conversation);
  apiMocks.listMessages.mockResolvedValue([]);
  apiMocks.listEvents.mockResolvedValue([]);
});

afterEach(cleanup);

describe("chat turn lifecycle", () => {
  it("starts a demo, submits a message, renders deltas and tool activity once", async () => {
    const user = userEvent.setup();
    let finishStream: ((value: string) => void) | undefined;
    let captured: Parameters<typeof apiMocks.streamTurn>[0] | undefined;
    apiMocks.streamTurn.mockImplementation((options) => {
      captured = options;
      options.onEvent(event("conversation-1:1", 1, "assistant_delta", { delta: "Hello" }));
      options.onEvent(event("conversation-1:1", 1, "assistant_delta", { delta: "Hello" }));
      options.onEvent(event("conversation-1:2", 2, "tool_call_started", { tool: "search_restaurants" }));
      return new Promise((resolve) => { finishStream = resolve; });
    });
    apiMocks.listMessages.mockResolvedValue([{ id: "assistant-db", conversation_id: conversation.id, sequence: 2, role: "assistant", content: "I found dinner options.", created_at: "2026-12-23T00:00:00Z" }]);
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    const input = screen.getByRole("textbox", { name: "Message Genie" });
    await user.type(input, "Find dinner{enter}");
    expect(await screen.findByText("Hello")).toBeInTheDocument();
    expect(screen.getByText("Genie is finding restaurants…")).toBeInTheDocument();
    expect(captured?.idempotencyKey).toMatch(/^[0-9a-f-]{36}$/i);
    expect(captured?.message).toBe("Find dinner");
    expect(screen.getAllByText("Hello")).toHaveLength(1);
    await act(async () => {
      captured?.onEvent(event("conversation-1:3", 3, "tool_call_completed", { tool: "search_restaurants", ok: true }));
      captured?.onEvent(event("conversation-1:4", 4, "assistant_completed", { status: "completed", message: "I found dinner options." }));
      finishStream?.("conversation-1:4");
    });
    expect(await screen.findByText("I found dinner options.")).toBeInTheDocument();
    expect(apiMocks.streamTurn).toHaveBeenCalledTimes(1);
  });

  it("reconnects with the same idempotency key and last event id", async () => {
    const user = userEvent.setup();
    const requests: Array<{ idempotencyKey: string; afterEventId?: string; onEvent: (event: GenieEvent) => void }> = [];
    apiMocks.streamTurn.mockImplementationOnce(async (options) => {
      requests.push(options);
      options.onEvent(event("conversation-1:7", 7, "assistant_delta", { delta: "Checking" }));
      throw new (await import("./api/streaming")).StreamInterruptedError("The stream disconnected. You can reconnect safely.", "conversation-1:7");
    }).mockImplementationOnce(async (options) => {
      requests.push(options);
      return "conversation-1:8";
    });
    apiMocks.currentSession.mockResolvedValue(session);
    apiMocks.listConversations.mockResolvedValue([conversation]);
    render(<App />);
    await screen.findByRole("textbox", { name: "Message Genie" });
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Check my cart{enter}");
    await screen.findByRole("button", { name: "Reconnect safely" });
    await user.click(screen.getByRole("button", { name: "Reconnect safely" }));
    expect(screen.queryByRole("button", { name: "Reconnect safely" })).not.toBeInTheDocument();
    expect(requests).toHaveLength(2);
    expect(requests[1]?.idempotencyKey).toBe(requests[0]?.idempotencyKey);
    expect(requests[1]?.afterEventId).toBe("conversation-1:7");
  });
});
