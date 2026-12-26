import { apiUrl, getCsrfToken } from "./client";
import { parseJsonExact } from "./json";
import type { GenieEvent, StreamEnvelope } from "../types/api";

export interface TurnStreamOptions {
  conversationId: string;
  message: string;
  idempotencyKey: string;
  afterEventId?: string;
  onEvent: (event: GenieEvent) => void;
  signal?: AbortSignal;
}

export class StreamInterruptedError extends Error {
  readonly lastEventId?: string;

  constructor(message: string, lastEventId?: string) {
    super(message);
    this.name = "StreamInterruptedError";
    this.lastEventId = lastEventId;
  }
}

export class ProviderReadinessError extends Error {
  constructor(readonly code: string) {
    super(code);
    this.name = "ProviderReadinessError";
  }
}

export function acceptEventOnce(event: GenieEvent, seen: Set<string>): boolean {
  const key = event.id || `${event.data.conversation_id}:${event.data.sequence}`;
  if (seen.has(key)) return false;
  seen.add(key);
  return true;
}

export function createSseParser(onEvent: (event: GenieEvent) => void) {
  let buffer = "";
  let eventName = "message";
  let eventId: string | undefined;
  let dataLines: string[] = [];

  const dispatch = () => {
    if (dataLines.length) {
      const raw = dataLines.join("\n");
      try {
        const data = parseJsonExact<StreamEnvelope>(raw);
        if (data && typeof data === "object" && typeof data.sequence === "number") {
          onEvent({ id: eventId, event: eventName, data });
        }
      } catch {
        // Invalid events are ignored. Persisted replay can supply a clean copy.
      }
    }
    eventName = "message";
    eventId = undefined;
    dataLines = [];
  };

  const consumeLine = (line: string) => {
    if (!line) {
      dispatch();
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") eventName = value;
    else if (field === "id" && !value.includes("\0")) eventId = value;
    else if (field === "data") dataLines.push(value);
  };

  return {
    feed(chunk: string, final = false) {
      buffer += chunk;
      let newline: number;
      while ((newline = buffer.indexOf("\n")) >= 0) {
        let line = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 1);
        if (line.endsWith("\r")) line = line.slice(0, -1);
        consumeLine(line);
      }
      if (final) {
        if (buffer) consumeLine(buffer.replace(/\r$/, ""));
        buffer = "";
        dispatch();
      }
    },
  };
}

export async function streamTurn(options: TurnStreamOptions): Promise<string | undefined> {
  const headers = new Headers({ "Content-Type": "application/json", Accept: "text/event-stream" });
  const csrf = getCsrfToken();
  if (csrf) headers.set("X-Genie-CSRF", csrf);
  headers.set("Idempotency-Key", options.idempotencyKey);
  if (options.afterEventId) headers.set("Last-Event-ID", options.afterEventId);

  let response: Response;
  try {
    response = await fetch(
      apiUrl(`/api/genie/conversations/${encodeURIComponent(options.conversationId)}/messages/stream`),
      {
        method: "POST",
        headers,
        credentials: "include",
        body: JSON.stringify({ content: options.message }),
        signal: options.signal,
      },
    );
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new StreamInterruptedError("The stream disconnected. You can reconnect safely.", options.afterEventId);
  }

  if (!response.ok) {
    if (response.status === 503) {
      try {
        const body = await response.json() as { detail?: { code?: unknown } };
        const code = body.detail?.code;
        if (typeof code === "string" && [
          "MODEL_PROVIDER_NOT_CONFIGURED", "MODEL_PROVIDER_AUTH_FAILED",
          "MODEL_PROVIDER_RATE_LIMITED", "MODEL_PROVIDER_UNAVAILABLE",
          "MODEL_CONFIGURATION_INVALID",
        ].includes(code)) throw new ProviderReadinessError(code);
      } catch (error) {
        if (error instanceof ProviderReadinessError) throw error;
      }
    }
    if (response.status === 401) throw new StreamInterruptedError("Your session expired. Sign in again.");
    if (response.status === 403) throw new StreamInterruptedError("This request could not be verified.");
    throw new StreamInterruptedError("Twiggy Genie could not start this turn.");
  }
  if (!response.body) throw new StreamInterruptedError("This browser could not open the stream.", options.afterEventId);

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let latestId = options.afterEventId;
  const parser = createSseParser((event) => {
    if (event.id) latestId = event.id;
    options.onEvent(event);
  });
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        parser.feed(decoder.decode(), true);
        return latestId;
      }
      parser.feed(decoder.decode(value, { stream: true }));
    }
  } catch (error) {
    if (options.signal?.aborted) throw error;
    throw new StreamInterruptedError("The stream disconnected. You can reconnect safely.", latestId);
  } finally {
    reader.releaseLock();
  }
}
