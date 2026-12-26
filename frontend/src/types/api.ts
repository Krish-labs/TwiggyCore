// Paise amounts are integer values. API responses and SSE payloads convert
// `*_paise` JSON numbers to exact integer strings before JSON parsing so values
// above Number.MAX_SAFE_INTEGER never pass through a JavaScript Number.
export type Paise = string | number;

export interface GenieSession {
  authenticated: true;
  user_id: string;
  email: string | null;
  city: string;
  diet: string;
  default_budget_paise: Paise;
  allergens: string[];
  session_expires_at: string;
  csrf_token: string;
}

export interface Conversation {
  id: string;
  title: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationEvent {
  id: string;
  conversation_id: string;
  sequence: number;
  event_type: string;
  payload: unknown;
  created_at: string;
}

export interface ChatMessage {
  id: string;
  conversation_id: string;
  sequence: number;
  role: "user" | "assistant";
  content: string;
  created_at: string;
}

export interface PendingOrder {
  id: string;
  summary: {
    restaurant?: { id?: string; name?: string };
    items?: Array<{
      dish_id: string;
      name: string;
      quantity: number;
      unit_price_paise: Paise;
      line_total_paise: Paise;
    }>;
    subtotal_paise?: Paise;
    total_paise?: Paise;
    currency?: "INR";
    eta_minutes?: number | null;
    requires_high_value_confirmation?: boolean;
    expires_at?: string;
  };
  total_paise: Paise;
  currency: "INR";
  expires_at: string;
  status: string;
  approval_required: boolean;
  high_value_acknowledgement_required: boolean;
  order_id: string | null;
}

export interface StreamEnvelope {
  conversation_id: string;
  turn_id: string;
  sequence: number;
  payload: Record<string, unknown>;
}

export interface GenieEvent {
  id?: string;
  event: string;
  data: StreamEnvelope;
}

export interface CartSnapshot {
  data?: Record<string, unknown>;
  result?: Record<string, unknown>;
  cart_id?: string | null;
  item_count?: number;
  total_paise?: Paise;
  cart?: Record<string, unknown>;
  items?: Array<Record<string, unknown>>;
  restaurant?: Record<string, unknown>;
}
