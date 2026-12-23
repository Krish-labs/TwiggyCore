import { api } from "./client";
import type { ChatMessage, Conversation, ConversationEvent } from "../types/api";

export async function listConversations(): Promise<Conversation[]> {
  return api<Conversation[]>("/api/genie/conversations");
}

export async function createConversation(title?: string): Promise<Conversation> {
  return api<Conversation>("/api/genie/conversations", {
    method: "POST",
    body: JSON.stringify(title ? { title } : {}),
  });
}

export async function getConversation(id: string): Promise<Conversation> {
  return api<Conversation>(`/api/genie/conversations/${encodeURIComponent(id)}`);
}

export async function listMessages(id: string): Promise<ChatMessage[]> {
  return api<ChatMessage[]>(`/api/genie/conversations/${encodeURIComponent(id)}/messages?limit=500`);
}

export async function listEvents(id: string): Promise<ConversationEvent[]> {
  return api<ConversationEvent[]>(`/api/genie/conversations/${encodeURIComponent(id)}/events?limit=1000`);
}
