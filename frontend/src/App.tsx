import { useEffect, useRef, useState } from "react";
import {
  ArrowUp,
  Check,
  CircleHelp,
  Clock3,
  Compass,
  LogOut,
  Menu,
  MessageCircle,
  Plus,
  ShieldCheck,
  ShoppingBag,
  Sparkles,
  UtensilsCrossed,
  X,
} from "lucide-react";
import { ApiError, setCsrfToken } from "./api/client";
import { acknowledgeHighValue, approveOrder, getPendingOrder, rejectOrder } from "./api/approvals";
import { currentSession, login, logout, register, startDemo } from "./api/auth";
import { refreshCart as fetchCart } from "./api/cart";
import { createConversation, getConversation, listConversations, listEvents, listMessages } from "./api/conversations";
import { acceptEventOnce, ProviderReadinessError, streamTurn, StreamInterruptedError } from "./api/streaming";
import type { CartSnapshot, ChatMessage, Conversation, GenieEvent, GenieSession, PendingOrder } from "./types/api";

type Activity = { tool: string; state: "working" | "done" | "failed"; code?: string };
type CatalogResult = { tool: "search_restaurants" | "get_menu"; data: Record<string, unknown> };
type DraftTurn = { key: string; text: string; lastEventId?: string; assistantId: string; userMessageId: string; cartMutationConfirmed?: boolean };

// Amounts are integer paise. JavaScript numbers cannot represent every
// integer above Number.MAX_SAFE_INTEGER, so string values are formatted
// exactly with integer arithmetic.
function formatPaiseBigInt(value: bigint): string {
  const negative = value < 0n;
  const abs = negative ? -value : value;
  const whole = abs / 100n;
  const frac = abs % 100n;
  const digits = whole.toString();
  const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const base = `${negative ? "-" : ""}₹${grouped}`;
  return frac === 0n ? base : `${base}.${frac.toString().padStart(2, "0")}`;
}

function formatPaiseValue(paise: number | string | undefined): string {
  if (typeof paise === "number") {
    // Accept a Number only when it is already an exact safe integer; larger
    // values must arrive as strings from exact JSON/SSE parsing.
    if (!Number.isSafeInteger(paise)) return "—";
    return formatPaiseBigInt(BigInt(paise));
  }
  if (typeof paise === "string" && /^-?\d+$/.test(paise)) {
    return formatPaiseBigInt(BigInt(paise));
  }
  return "—";
}

function exactPaise(value: unknown): string | undefined {
  if (typeof value === "string" && /^-?\d+$/.test(value)) return value;
  if (typeof value === "number" && Number.isSafeInteger(value)) return String(value);
  return undefined;
}

function multiplyPaise(unitPrice: unknown, quantity: unknown): string | undefined {
  const unit = exactPaise(unitPrice);
  const count = typeof quantity === "number" ? quantity : typeof quantity === "string" && /^\d+$/.test(quantity) ? Number(quantity) : Number.NaN;
  if (unit === undefined || !Number.isSafeInteger(count) || count < 0) return undefined;
  return (BigInt(unit) * BigInt(count)).toString();
}

export const money = (paise: number | string | undefined) => formatPaiseValue(paise);

function shortDate(value: string) {
  return new Intl.DateTimeFormat("en-IN", { month: "short", day: "numeric" }).format(new Date(value));
}

function safeString(value: unknown, fallback = "") {
  return typeof value === "string" ? value : fallback;
}

const MAX_BUDGET_RUPEES = "92233720368547758";

function isApprovalExpired(order: PendingOrder, now = Date.now()): boolean {
  if (order.status === "EXPIRED") return true;
  if (order.status !== "PENDING_APPROVAL" && order.status !== "AWAITING_HIGH_VALUE_ACK") {
    return false;
  }
  const expiry = Date.parse(order.expires_at);
  return !Number.isFinite(expiry) || expiry <= now;
}

function isModelProviderError(code: string): boolean {
  return code.startsWith("MODEL_") || code === "INVALID_MODEL_RESPONSE" || code === "INVALID_MODEL_TOOL_CALL";
}

function modelProviderMessage(code: string): string {
  switch (code) {
    case "MODEL_PROVIDER_NOT_CONFIGURED":
      return "Genie chat is unavailable because its AI provider is not configured. The site operator must set GENIE_LLM_PROVIDER, GENIE_LLM_MODEL, GENIE_LLM_API_KEY, and GENIE_LLM_BASE_URL.";
    case "MODEL_PROVIDER_AUTH_FAILED":
      return "Genie's AI provider rejected its server-side credentials. The site operator should check GENIE_LLM_API_KEY and provider access.";
    case "MODEL_PROVIDER_RATE_LIMITED":
      return "Genie's AI provider is rate-limiting requests. Please wait a little and try again.";
    case "MODEL_CONFIGURATION_INVALID":
      return "Genie's AI provider settings are invalid. The site operator should check GENIE_LLM_PROVIDER, GENIE_LLM_MODEL, and GENIE_LLM_BASE_URL.";
    case "MODEL_PROVIDER_REQUEST_REJECTED":
      return "Genie's AI provider rejected the request. The site operator should review the model request configuration and compatibility.";
    default:
      return "Genie's AI provider is unavailable right now. Please try again later.";
  }
}

function Welcome({ onDemo, onLogin, onRegister, initialError }: {
  onDemo: (data: ProfileForm) => Promise<void>;
  onLogin: (email: string, password: string) => Promise<void>;
  onRegister: (data: ProfileForm & { email: string; password: string; address: string }) => Promise<void>;
  initialError?: string;
}) {
  const [mode, setMode] = useState<"demo" | "login" | "register">("demo");
  const [error, setError] = useState(initialError || "");
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ city: "Bengaluru", diet: "veg", budget: "500", allergens: "", email: "", password: "", address: "" });
  const update = (key: keyof typeof form, value: string) => setForm((state) => ({ ...state, [key]: value }));
  const changeMode = (next: typeof mode) => { setMode(next); setError(""); };
  const base = (): ProfileForm => ({
    city: form.city.trim(), diet: form.diet as ProfileForm["diet"],
    budget: form.budget,
    allergens: form.allergens.split(",").map((value) => value.trim()).filter(Boolean),
  });
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(""); setBusy(true);
    try {
      if (mode === "login") await onLogin(form.email, form.password);
      else if (mode === "register") await onRegister({ ...base(), email: form.email, password: form.password, address: form.address });
      else await onDemo(base());
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "We couldn't start your session.");
    } finally { setBusy(false); }
  }
  return (
    <main className="welcome-shell">
      <section className="welcome-visual" aria-label="Twiggy Genie welcome">
        <div className="brand brand-light"><span className="brand-mark"><Sparkles size={19} /></span><span>twiggy<span className="brand-weight">genie</span></span></div>
        <div className="welcome-copy"><span className="eyebrow">A little more thought in every meal</span><h1>Good food,<br /><em>good feeling.</em></h1><p>Tell Genie what sounds good. We’ll help you find a meal that fits.</p></div>
        <div className="welcome-orbit" aria-hidden="true"><div className="orbit-plate"><UtensilsCrossed size={54} strokeWidth={1.2} /></div><span>made for your table</span></div>
        <span className="welcome-note">A calmer way to decide what’s for dinner.</span>
      </section>
      <section className="welcome-form-wrap">
        <div className="mobile-brand brand"><span className="brand-mark"><Sparkles size={19} /></span><span>twiggy<span className="brand-weight">genie</span></span></div>
        <div className="welcome-form-head"><span className="eyebrow">Welcome to Genie</span><h2>{mode === "demo" ? "Let’s make it personal." : mode === "login" ? "Welcome back." : "Create your account."}</h2><p>{mode === "demo" ? "Try a demo session with the preferences that matter to you." : mode === "login" ? "Sign in to pick up where you left off." : "Set up your profile to get started."}</p></div>
        <div className="auth-tabs" role="tablist" aria-label="Choose how to continue">
          <button role="tab" aria-selected={mode === "demo"} onClick={() => changeMode("demo")}>Try demo</button>
          <button role="tab" aria-selected={mode === "login"} onClick={() => changeMode("login")}>Sign in</button>
          <button role="tab" aria-selected={mode === "register"} onClick={() => changeMode("register")}>Register</button>
        </div>
        <form onSubmit={submit} className="auth-form">
          {mode !== "demo" && <label>Email<input type="email" autoComplete="email" required value={form.email} onChange={(e) => update("email", e.target.value)} /></label>}
          {mode !== "demo" && <label>Password<input type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} required minLength={mode === "register" ? 12 : undefined} value={form.password} onChange={(e) => update("password", e.target.value)} />{mode === "register" && <small>Use at least 12 characters.</small>}</label>}
          {mode !== "login" && <>
            <div className="form-grid"><label>City<input required value={form.city} onChange={(e) => update("city", e.target.value)} /></label><label>Food budget<input required type="number" min="1" max={MAX_BUDGET_RUPEES} step="1" value={form.budget} onInvalid={(event) => event.currentTarget.setCustomValidity(`Enter a whole-number budget from ₹1 to ₹${MAX_BUDGET_RUPEES}.`)} onChange={(e) => { e.currentTarget.setCustomValidity(""); update("budget", e.target.value); }} /><small>₹ per order · whole rupees</small></label></div>
          <label>Food preference<select value={form.diet} onChange={(e) => update("diet", e.target.value)}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select></label>
            <label>Allergens <span className="muted-inline">(optional)</span><input placeholder="e.g. peanuts, dairy" value={form.allergens} onChange={(e) => update("allergens", e.target.value)} /><small>Separate multiple entries with commas.</small></label>
            {mode === "register" && <label>Delivery address<input required value={form.address} onChange={(e) => update("address", e.target.value)} /></label>}
          </>}
          {error && <p className="inline-error" role="alert">{error}</p>}
          <button className="button button-primary button-wide" disabled={busy}>{busy ? "Getting things ready…" : mode === "demo" ? "Start with demo" : mode === "login" ? "Sign in" : "Create account"}<ArrowUp size={17} className="arrow-right" /></button>
        </form>
        <p className="privacy-note"><ShieldCheck size={15} /> Your sign-in stays protected by Twiggy Genie.</p>
      </section>
    </main>
  );
}

type ProfileForm = { city: string; diet: "veg" | "jain" | "eggetarian" | "nonveg"; budget: string; allergens: string[] };

function App() {
  const [session, setSession] = useState<GenieSession | null>(null);
  const [sessionChecked, setSessionChecked] = useState(false);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeConversation, setActiveConversation] = useState<Conversation | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [providerUnavailable, setProviderUnavailable] = useState(false);
  const [activities, setActivities] = useState<Activity[]>([]);
  const [catalogResult, setCatalogResult] = useState<CatalogResult | null>(null);
  const [cart, setCart] = useState<CartSnapshot | null>(null);
  const [cartRefreshing, setCartRefreshing] = useState(false);
  const [cartRefreshSuggested, setCartRefreshSuggested] = useState(false);
  const [pendingOrder, setPendingOrder] = useState<PendingOrder | null>(null);
  const [busyApproval, setBusyApproval] = useState(false);
  const [notice, setNotice] = useState("");
  const [noticeError, setNoticeError] = useState(false);
  const [fatal, setFatal] = useState("");
  const [mobileNav, setMobileNav] = useState(false);
  const [cartOpen, setCartOpen] = useState(false);
  const turnRef = useRef<DraftTurn | null>(null);
  const composerRef = useRef<HTMLFormElement>(null);
  const seenEvents = useRef(new Set<string>());
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    currentSession().then(async (value) => {
      setSession(value);
      const list = await listConversations(); setConversations(list);
      if (list[0]) await selectConversation(list[0]);
    }).catch((error: unknown) => {
      if (error instanceof ApiError && error.status === 401) setFatal("");
      else setFatal(error instanceof Error ? error.message : "Twiggy Genie is unavailable right now.");
    }).finally(() => setSessionChecked(true));
  }, []);

  useEffect(() => {
    const element = scrollRef.current;
    if (element && typeof element.scrollTo === "function") {
      element.scrollTo({ top: element.scrollHeight, behavior: "smooth" });
    }
  }, [messages, streaming, activities]);

  async function refreshConversations(select?: Conversation) {
    const list = await listConversations(); setConversations(list);
    if (select) await selectConversation(select);
  }
  async function selectConversation(conversation: Conversation) {
    const details = await getConversation(conversation.id);
    setActiveConversation(details); setMessages(await listMessages(details.id));
    setActivities([]); setCatalogResult(null); setPendingOrder(null); setCart(null); setMobileNav(false); setNotice(""); setNoticeError(false);
    const events = await listEvents(conversation.id);
    const latestCatalog = [...events].reverse().find((event) => event.event_type === "tool_call_completed" && event.payload && typeof event.payload === "object" && ((event.payload as Record<string, unknown>).tool === "search_restaurants" || (event.payload as Record<string, unknown>).tool === "get_menu") && (event.payload as Record<string, unknown>).result && typeof (event.payload as Record<string, unknown>).result === "object");
    if (latestCatalog?.payload && typeof latestCatalog.payload === "object") {
      const payload = latestCatalog.payload as { tool?: unknown; result?: unknown };
      if ((payload.tool === "search_restaurants" || payload.tool === "get_menu") && payload.result && typeof payload.result === "object") setCatalogResult({ tool: payload.tool, data: payload.result as Record<string, unknown> });
    }
    const latestPreview = [...events].reverse().find((event) => event.event_type === "order_preview" && event.payload && typeof event.payload === "object");
    const preview = latestPreview?.payload as { preview?: { pending_order_id?: unknown } } | undefined;
    if (typeof preview?.preview?.pending_order_id === "string") await loadPending(preview.preview.pending_order_id);
    const latestCart = [...events].reverse().find((event) => event.event_type === "cart_updated" && event.payload && typeof event.payload === "object");
    const cartPayload = latestCart?.payload as { cart?: unknown } | undefined;
    if (cartPayload?.cart && typeof cartPayload.cart === "object") setCart(cartPayload.cart as CartSnapshot);
  }
  async function newConversation() {
    try {
      const conversation = await createConversation();
      setConversations((items) => [conversation, ...items]);
      setActiveConversation(conversation); setMessages([]); setPendingOrder(null); setActivities([]); setCatalogResult(null); setCart(null); setNotice(""); setNoticeError(false); setMobileNav(false);
    } catch (error) { setFatal(error instanceof Error ? error.message : "Couldn't start a new conversation."); }
  }
  async function enterSession(value: GenieSession) {
    setSession(value); setFatal("");
    const list = await listConversations(); setConversations(list);
    if (list[0]) await selectConversation(list[0]); else await newConversation();
  }
  async function doDemo(data: ProfileForm) { await enterSession(await startDemo(data)); }
  async function doLogin(email: string, password: string) { await enterSession(await login(email, password)); }
  async function doRegister(data: ProfileForm & { email: string; password: string; address: string }) { await enterSession(await register(data)); }
  async function doLogout() {
    try { await logout(); } finally { setCsrfToken(null); setSession(null); setActiveConversation(null); setConversations([]); setMessages([]); setCart(null); setPendingOrder(null); }
  }

  function receiveEvent(event: GenieEvent, turn: DraftTurn) {
    if (!acceptEventOnce(event, seenEvents.current)) return;
    const payload = event.data.payload;
    if (event.event === "assistant_delta" && typeof payload.delta === "string") {
      const delta = payload.delta;
      setMessages((rows) => {
        const index = rows.findIndex((row) => row.id === turn.assistantId);
        if (index < 0) return [...rows, { id: turn.assistantId, conversation_id: event.data.conversation_id, sequence: event.data.sequence, role: "assistant", content: delta, created_at: new Date().toISOString() }];
        const next = [...rows]; next[index] = { ...next[index]!, content: next[index]!.content + delta }; return next;
      });
    } else if (event.event === "tool_call_started") {
      const tool = safeString(payload.tool, "Ordering service");
      setActivities((rows) => [...rows, { tool, state: "working" }]);
    } else if (event.event === "tool_call_completed" || event.event === "tool_call_failed") {
      const tool = safeString(payload.tool, "Ordering service");
      if (event.event === "tool_call_completed" && tool === "add_to_cart" && payload.ok === true) turn.cartMutationConfirmed = true;
      if (event.event === "tool_call_completed" && (tool === "search_restaurants" || tool === "get_menu") && payload.result && typeof payload.result === "object") {
        setCatalogResult({ tool, data: payload.result as Record<string, unknown> });
      }
      setActivities((rows) => { let index = -1; for (let i = rows.length - 1; i >= 0; i -= 1) if (rows[i]?.tool === tool && rows[i]?.state === "working") { index = i; break; } if (index < 0) return rows; const next = [...rows]; next[index] = { tool, state: event.event === "tool_call_completed" ? "done" : "failed", code: safeString(payload.code) }; return next; });
    } else if (event.event === "cart_updated" && payload.cart && typeof payload.cart === "object") {
      setCart(payload.cart as CartSnapshot);
    } else if (event.event === "order_preview" && payload.preview && typeof payload.preview === "object") {
      const preview = payload.preview as Record<string, unknown>;
      const id = safeString(preview.pending_order_id);
      if (id) {
        setPendingOrder({ id, summary: preview, total_paise: exactPaise(preview.total_paise) ?? "", currency: "INR", expires_at: safeString(preview.expires_at), status: safeString(preview.approval_status, "PENDING_APPROVAL"), approval_required: true, high_value_acknowledgement_required: false, order_id: null });
      }
    } else if (event.event === "assistant_completed") {
      const errorCode = safeString(payload.error_code);
      if (isModelProviderError(errorCode)) {
        setNotice(turn.cartMutationConfirmed
          ? "The cart update was confirmed by the ordering service, but Genie couldn't finish its reply. Your current cart is still shown; refresh it to verify the latest state."
          : modelProviderMessage(errorCode));
        setNoticeError(true);
        setCartRefreshSuggested(Boolean(turn.cartMutationConfirmed));
        setMessages((rows) => rows.filter((row) => row.id !== turn.assistantId));
        setStreaming(false); turnRef.current = null;
        void listMessages(event.data.conversation_id).then(setMessages).catch(() => undefined);
        void refreshConversations();
        return;
      }
      const message = safeString(payload.message);
      if (message) setMessages((rows) => { const index = rows.findIndex((row) => row.id === turn.assistantId); if (index < 0) return [...rows, { id: turn.assistantId, conversation_id: event.data.conversation_id, sequence: event.data.sequence, role: "assistant", content: message, created_at: new Date().toISOString() }]; const next = [...rows]; next[index] = { ...next[index]!, content: message }; return next; });
      setStreaming(false); turnRef.current = null;
      void listMessages(event.data.conversation_id).then(setMessages).catch(() => undefined);
      void refreshConversations();
    } else if (event.event === "error") {
      setNoticeError(false);
      const code = safeString(payload.code, "TURN_ERROR");
      if (code === "OUTCOME_UNKNOWN" || code === "TURN_INTERRUPTED") setNotice("The order action may have started, but its outcome is unknown. Please contact support before trying again.");
      else setNotice("Genie couldn't complete that step. You can ask it to try a safe read again.");
    }
  }

  async function runTurn(turn: DraftTurn) {
    if (!activeConversation) return;
    setStreaming(true); setNotice(""); setNoticeError(false); setProviderUnavailable(false);
    try {
      const lastId = await streamTurn({ conversationId: activeConversation.id, message: turn.text, idempotencyKey: turn.key, afterEventId: turn.lastEventId, onEvent: (event) => { if (event.id) turn.lastEventId = event.id; receiveEvent(event, turn); } });
      turn.lastEventId = lastId;
      if (turnRef.current === turn) { setStreaming(false); turnRef.current = null; }
    } catch (error) {
      if (error instanceof ProviderReadinessError) {
        setMessages((rows) => rows.filter((row) => row.id !== turn.userMessageId));
        setNotice(modelProviderMessage(error.code)); setNoticeError(true); setProviderUnavailable(true); setStreaming(false);
      } else if (error instanceof StreamInterruptedError) {
        turn.lastEventId = error.lastEventId || turn.lastEventId;
        setNotice(error.message); setStreaming(false);
      } else if (error instanceof ApiError && error.status === 401) {
        setSession(null); setFatal(""); setStreaming(false);
      } else {
        setNotice("The turn could not be resumed safely. Refresh the conversation before sending another request."); setStreaming(false);
      }
    }
  }
  function sendMessage(text = draft) {
    const content = text.trim();
    if (!content || turnRef.current || streaming || !activeConversation) return;
    const turnKey = crypto.randomUUID();
    const turn: DraftTurn = { key: turnKey, text: content, assistantId: `assistant-${turnKey}`, userMessageId: `user-${turnKey}` };
    turnRef.current = turn; seenEvents.current.clear(); setCatalogResult(null);
    setCartRefreshSuggested(false);
    const userMessage: ChatMessage = { id: turn.userMessageId, conversation_id: activeConversation.id, sequence: Date.now(), role: "user", content, created_at: new Date().toISOString() };
    setMessages((rows) => [...rows, userMessage]); setDraft(""); setActivities([]);
    void runTurn(turn);
  }
  function reconnectTurn() { if (turnRef.current) void runTurn(turnRef.current); }

  async function refreshCurrentCart() {
    setCartRefreshing(true);
    try {
      const current = await fetchCart();
      setCart(current);
      setCartRefreshSuggested(false);
      setNotice("Cart refreshed from the ordering service.");
      setNoticeError(false);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not verify the cart with the ordering service.");
      setNoticeError(true);
    } finally {
      setCartRefreshing(false);
    }
  }

  async function loadPending(id: string) {
    try {
      const row = await getPendingOrder(id);
      setPendingOrder(row);
      if (row.status === "OUTCOME_UNKNOWN") {
        setNotice("The placement outcome is still unknown. No retry was made; manual resolution is required.");
        setNoticeError(true);
      }
    } catch (error) {
      setNoticeError(false);
      setNotice(error instanceof Error ? error.message : "Could not load order status.");
    }
  }
  async function actOnOrder(action: "approve" | "acknowledge" | "reject") {
    if (!pendingOrder) return;
    if (action !== "reject" && isApprovalExpired(pendingOrder)) {
      setNotice("This approval expired or its expiry could not be verified. Refresh the status before continuing.");
      setNoticeError(true);
      void loadPending(pendingOrder.id);
      return;
    }
    setBusyApproval(true); setNotice(""); setNoticeError(false);
    try {
      const next = action === "approve" ? await approveOrder(pendingOrder.id) : action === "acknowledge" ? await acknowledgeHighValue(pendingOrder.id) : await rejectOrder(pendingOrder.id);
      setPendingOrder(next);
      if (next.status === "AWAITING_HIGH_VALUE_ACK") setNotice("Order approved. Review the total, then complete the separate acknowledgement below.");
      else if (next.status === "PLACED") setNotice("Your order is confirmed by the ordering service.");
      else if (next.status === "REJECTED") setNotice("This preview was rejected. The underlying confirmation expires under the ordering service’s rules.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "The order action could not be completed.");
      setNoticeError(true);
      if (error instanceof ApiError && error.status === 401) { setSession(null); setFatal(""); }
      // Refresh the authoritative state through the read-only status endpoint.
      // No action is retried automatically.
      try {
        const row = await getPendingOrder(pendingOrder.id);
        setPendingOrder(row);
        if (row.status === "OUTCOME_UNKNOWN") {
          setNotice("The placement outcome is unknown. No retry was made; manual resolution is required.");
        }
      } catch { /* keep the last known state */ }
    }
    finally { setBusyApproval(false); }
  }

  if (!sessionChecked) return <div className="boot-screen"><span className="brand-mark"><Sparkles size={20} /></span><span>Getting Genie ready…</span></div>;
  if (!session) return <Welcome onDemo={doDemo} onLogin={doLogin} onRegister={doRegister} initialError={fatal} />;

  const cartRoot = cart?.data && typeof cart.data === "object" ? cart.data : cart?.result && typeof cart.result === "object" ? cart.result : cart?.cart && typeof cart.cart === "object" ? cart.cart as Record<string, unknown> : cart as unknown as Record<string, unknown> | null;
  const cartItems = (cartRoot?.items as Array<Record<string, unknown>> | undefined) || [];
  const restaurantValue = cartRoot?.restaurant;
  const cartRestaurant = safeString((restaurantValue && typeof restaurantValue === "object" ? (restaurantValue as Record<string, unknown>).name : undefined), safeString(cartRoot?.restaurant_name));
  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileNav ? "sidebar-open" : ""}`} aria-label="Conversations and account">
        <div className="sidebar-top"><div className="brand"><span className="brand-mark"><Sparkles size={18} /></span><span>twiggy<span className="brand-weight">genie</span></span></div><button className="icon-button sidebar-close" aria-label="Close navigation" onClick={() => setMobileNav(false)}><X size={19} /></button></div>
        <button className="button new-chat" onClick={() => void newConversation()}><Plus size={17} /> New conversation</button>
        <div className="sidebar-section-label">YOUR CONVERSATIONS <span>{conversations.length}</span></div>
        <nav className="conversation-list" aria-label="Conversation history">
          {conversations.length === 0 ? <p className="empty-history">Your chats will show up here.</p> : conversations.map((conversation) => (
            <button key={conversation.id} className={`conversation-link ${activeConversation?.id === conversation.id ? "active" : ""}`} onClick={() => void selectConversation(conversation)}>
              <MessageCircle size={16} /><span>{conversation.title || "New conversation"}</span><small>{shortDate(conversation.updated_at)}</small>
            </button>
          ))}
        </nav>
        <div className="sidebar-bottom"><div className="profile-mini"><div className="avatar">{session.city.slice(0, 1).toUpperCase()}</div><div><strong>{session.email || "Demo diner"}</strong><small>{session.city} · {session.diet}</small></div></div><button className="logout-button" onClick={() => void doLogout()} aria-label="Log out"><LogOut size={17} /></button></div>
      </aside>
      {mobileNav && <button className="scrim" aria-label="Close navigation" onClick={() => setMobileNav(false)} />}

      <main className="main-column">
        <header className="topbar"><div className="topbar-left"><button className="icon-button mobile-menu" aria-label="Open navigation" onClick={() => setMobileNav(true)}><Menu size={20} /></button><div className="breadcrumb"><span>Genie</span><span className="slash">/</span><strong>{activeConversation?.title || "New conversation"}</strong></div></div><button className="cart-mobile-button" onClick={() => setCartOpen(true)} aria-label="Open cart"><ShoppingBag size={18} /> Cart{cart?.item_count ? <b>{cart.item_count}</b> : null}</button><div className="topbar-status"><span className="status-dot" /> Your profile is ready</div></header>
        <section className="conversation-view" ref={scrollRef} aria-label="Conversation" aria-live="polite">
          {messages.length === 0 && <div className="chat-welcome"><div className="welcome-orb"><Sparkles size={25} /></div><span className="eyebrow">Your food companion</span><h1>What sounds good<br />today?</h1><p>Tell me what you’re in the mood for, or start with one of these.</p><div className="suggestions"><button onClick={() => sendMessage("Find a good place for dinner nearby") }><Compass size={16} /> Find restaurants</button><button onClick={() => sendMessage("Show me the menu at a restaurant that suits my profile") }><UtensilsCrossed size={16} /> Explore a menu</button><button onClick={() => sendMessage("Show my cart") }><ShoppingBag size={16} /> View my cart</button></div></div>}
          <div className="message-stack">
            {messages.map((message) => <article key={message.id} className={`message-row ${message.role === "user" ? "message-user" : "message-assistant"}`}>
              {message.role === "assistant" && <div className="message-avatar"><Sparkles size={15} /></div>}
              <div className="message-content"><div className="message-label">{message.role === "assistant" ? "Genie" : "You"}</div><div className="message-bubble">{message.content || (streaming ? <span className="typing-caret" aria-label="Genie is responding" /> : "")}</div></div>
            </article>)}
          </div>
          {catalogResult && <CatalogCards result={catalogResult} />}
          {activities.length > 0 && <div className="activity-tray" aria-label="Tool activity">{activities.filter((item) => item.state === "working").map((item, index) => <div key={`${item.tool}-${index}`} className="activity-line"><span className="activity-spinner" /> Genie is {activityLabel(item.tool)}…</div>)}{!streaming && activities.every((item) => item.state !== "working") && <div className="activity-done"><Check size={14} /> Ordering details updated</div>}</div>}
          {notice && <div className={`notice ${noticeError ? "notice-error" : ""}`} role={noticeError ? "alert" : "status"}><CircleHelp size={16} /><span>{notice}</span>{cartRefreshSuggested && <button disabled={cartRefreshing} onClick={() => void refreshCurrentCart()}>{cartRefreshing ? "Refreshing cart…" : "Refresh cart"}</button>}{turnRef.current && <button onClick={reconnectTurn}>{providerUnavailable ? "Retry this message" : "Reconnect safely"}</button>}<button className="notice-dismiss" aria-label="Dismiss notice" onClick={() => { if (!providerUnavailable) { setNotice(""); setNoticeError(false); } }}><X size={15} /></button></div>}
          {fatal && <div className="notice notice-error" role="alert"><span>{fatal}</span><button onClick={() => setSession(null)}>Sign in again</button></div>}
          {pendingOrder && <OrderCard order={pendingOrder} busy={busyApproval} onAction={actOnOrder} onRefresh={() => void loadPending(pendingOrder.id)} onTrack={() => pendingOrder.order_id && sendMessage(`Track order ${pendingOrder.order_id}`)} />}
        </section>
        <div className="composer-wrap"><form ref={composerRef} className="composer" onSubmit={(event) => { event.preventDefault(); sendMessage(); }}><textarea value={draft} onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); composerRef.current?.requestSubmit(); } }} placeholder="Tell Genie what you’re craving…" aria-label="Message Genie" disabled={streaming || providerUnavailable || !activeConversation} rows={1} /><button className="send-button" type="submit" disabled={!draft.trim() || streaming || providerUnavailable || !activeConversation} aria-label="Send message"><ArrowUp size={19} /></button></form><div className="composer-foot"><span>Enter to send <i>·</i> Shift + Enter for a new line</span><span><ShieldCheck size={13} /> Your preferences stay private</span></div></div>
      </main>
      <aside className={`cart-panel ${cartOpen ? "cart-panel-open" : ""}`} aria-label="Current cart">
        <div className="cart-head"><div><span className="eyebrow">Your order</span><h2>Cart <span>{cart?.item_count ? `(${cart.item_count})` : ""}</span></h2></div><button className="icon-button cart-close" onClick={() => setCartOpen(false)} aria-label="Close cart"><X size={18} /></button></div>
        {!cart ? <div className="cart-empty"><div className="cart-empty-icon"><ShoppingBag size={23} /></div><h3>Your cart is waiting</h3><p>Ask Genie to find something delicious. Confirmed cart details will appear here.</p><button className="text-button" onClick={() => { setCartOpen(false); sendMessage("Show me my cart"); }}>View cart in chat <ArrowUp size={14} /></button></div> : <>
          {cartRestaurant && <div className="cart-restaurant"><span className="restaurant-bullet" /><div><small>ORDERING FROM</small><strong>{cartRestaurant}</strong></div></div>}
          {cartItems.length > 0 ? <div className="cart-items">{cartItems.map((item, index) => <div className="cart-item" key={`${safeString(item.dish_id, String(index))}-${index}`}><div className="dish-plate"><UtensilsCrossed size={16} /></div><div className="cart-item-info"><strong>{safeString(item.name, safeString(item.dish_name, "Menu item"))}</strong><small>Qty {String(item.quantity ?? 1)}</small></div><span>{money(exactPaise(item.line_total_paise) ?? multiplyPaise(item.unit_price_paise, item.quantity))}</span></div>)}</div> : <div className="cart-count-note">{cart.item_count || 0} item{cart.item_count === 1 ? "" : "s"} confirmed in your cart.</div>}
          <div className="cart-total"><span>Current total</span><strong>{money(cart.total_paise)}</strong></div><p className="cart-footnote">Final pricing is confirmed in your order preview.</p>
          <button className="button button-quiet button-wide" disabled={cartRefreshing} onClick={() => void refreshCurrentCart()}>{cartRefreshing ? "Refreshing cart…" : "Refresh cart from ordering service"}</button>
          <button className="button button-primary button-wide" onClick={() => { setCartOpen(false); sendMessage("Preview my current order"); }}>Review order <ArrowUp size={16} className="arrow-right" /></button>
        </>}
        <div className="cart-profile"><div className="profile-check"><Check size={14} /></div><div><strong>Made for your profile</strong><span>{session.diet} · {session.allergens.length ? `${session.allergens.length} allergen preference${session.allergens.length > 1 ? "s" : ""}` : "No allergens added"}</span></div></div>
      </aside>
      {cartOpen && <button className="scrim cart-scrim" aria-label="Close cart panel" onClick={() => setCartOpen(false)} />}
    </div>
  );
}

function CatalogCards({ result }: { result: CatalogResult }) {
  const root = result.data.data && typeof result.data.data === "object" ? result.data.data as Record<string, unknown> : result.data;
  if (result.tool === "search_restaurants") {
    const restaurants = Array.isArray(root.results) ? root.results as Array<Record<string, unknown>> : [];
    if (!restaurants.length) return <div className="catalog-note">No restaurant cards were returned for that search.</div>;
    return <div className="catalog-cards" aria-label="Restaurants from Genie search">{restaurants.map((restaurant, index) => <article className="restaurant-card" key={safeString(restaurant.id, String(index))}><div className="restaurant-initial">{safeString(restaurant.name, "R").slice(0, 1).toUpperCase()}</div><div className="restaurant-card-body"><div className="restaurant-card-title"><h3>{safeString(restaurant.name, "Restaurant")}</h3><span>★ {typeof restaurant.rating === "number" ? restaurant.rating.toFixed(1) : "—"}</span></div><p>{safeString(restaurant.cuisine, "Cuisine not listed")} · {safeString(restaurant.city)}</p><div className="restaurant-facts"><span>{typeof restaurant.distance_km === "number" ? `${restaurant.distance_km.toFixed(1)} km` : "Distance unavailable"}</span><span>{typeof restaurant.eta_minutes === "number" ? `${restaurant.eta_minutes} min` : "ETA unavailable"}</span><span className={restaurant.accepting_orders === true ? "open-tag" : "closed-tag"}>{restaurant.accepting_orders === true ? "Accepting orders" : "Not accepting orders"}</span></div></div></article>)}</div>;
  }
  const restaurant = root.restaurant && typeof root.restaurant === "object" ? root.restaurant as Record<string, unknown> : {};
  const dishes = Array.isArray(root.dishes) ? root.dishes as Array<Record<string, unknown>> : [];
  if (!dishes.length) return <div className="catalog-note">No menu items were returned for that restaurant.</div>;
  return <div className="menu-results"><div className="menu-results-head"><div><span className="eyebrow">Menu from backend</span><h3>{safeString(restaurant.name, "Restaurant menu")}</h3></div><span className={restaurant.accepting_orders === true ? "open-tag" : "closed-tag"}>{restaurant.accepting_orders === true ? "Accepting orders" : "Not accepting orders"}</span></div><div className="dish-grid">{dishes.map((dish, index) => <article className="dish-card" key={safeString(dish.id, String(index))}><div className="dish-card-top"><div className="dish-plate"><UtensilsCrossed size={16} /></div><span className="diet-tag">{safeString(dish.veg_type, "Type unavailable")}</span></div><h4>{safeString(dish.name, "Menu item")}</h4><div className="dish-card-price">{money(exactPaise(dish.price_paise))}<span>· {typeof dish.rating === "number" ? `★ ${dish.rating.toFixed(1)}` : "rating unavailable"}</span></div><div className="dish-tags">{dish.jain_friendly === true && <span>Jain-friendly</span>}{typeof dish.spice_level === "number" && <span>Spice {dish.spice_level}/5</span>}{Array.isArray(dish.allergens) && dish.allergens.length > 0 && <span>Contains: {dish.allergens.map(String).join(", ")}</span>}</div></article>)}</div><p className="catalog-caveat">Dietary and allergen details shown here come from the restaurant menu response. Ask Genie if you need help checking a specific item.</p></div>;
}

function activityLabel(tool: string) {
  const labels: Record<string, string> = { search_restaurants: "finding restaurants", get_menu: "checking the menu", add_to_cart: "updating your cart", view_cart: "checking your cart", preview_order: "preparing your order preview", track_order: "checking your delivery", cancel_order: "checking cancellation" };
  return labels[tool] || "checking the details";
}

export function OrderCard({ order, busy, onAction, onRefresh, onTrack }: { order: PendingOrder; busy: boolean; onAction: (action: "approve" | "acknowledge" | "reject") => void; onRefresh: () => void; onTrack: () => void }) {
  const [confirmAction, setConfirmAction] = useState<"approve" | "acknowledge" | null>(null);
  const [expiryBlocked, setExpiryBlocked] = useState(false);
  const summary = order.summary;
  const placed = order.status === "PLACED";
  const unknown = order.status === "OUTCOME_UNKNOWN";
  const failed = order.status === "FAILED";
  const expired = isApprovalExpired(order);
  useEffect(() => {
    setConfirmAction(null);
    setExpiryBlocked(false);
  }, [order.id, order.status, order.expires_at]);
  function requestConfirmation(action: "approve" | "acknowledge") {
    if (isApprovalExpired(order)) {
      setExpiryBlocked(true);
      return;
    }
    setExpiryBlocked(false);
    setConfirmAction(action);
  }
  function confirmActionIfCurrent() {
    if (!confirmAction) return;
    if (isApprovalExpired(order)) {
      setConfirmAction(null);
      setExpiryBlocked(true);
      return;
    }
    onAction(confirmAction);
    setConfirmAction(null);
  }
  const items = summary.items || [];
  const title = placed ? "Order details" : "Order preview";
  const stateLabel = placed ? "Order placed" : unknown ? "Outcome unknown" : failed ? "Placement failed" : expired ? "Preview expired" : order.status === "AWAITING_HIGH_VALUE_ACK" ? "Awaiting acknowledgement" : "Review order";
  return <section className="order-card" aria-label={title}>
    <div className="order-card-top"><div className="order-icon"><ShoppingBag size={17} /></div><div><span className="eyebrow">{title}</span><h3>{safeString(summary.restaurant?.name, "Your order")}</h3></div><span className={`order-state ${placed ? "state-success" : unknown || failed ? "state-warning" : ""}`}>{stateLabel}</span></div>
    <div className="preview-items">{items.map((item, index) => <div key={`${item.dish_id}-${index}`}><span>{item.quantity} × {item.name}</span><strong>{money(item.line_total_paise)}</strong></div>)}</div>
    <div className="preview-total"><span>Order total</span><strong>{money(order.total_paise)}</strong></div>
    <div className="preview-meta"><span><Clock3 size={14} /> Expires {new Date(order.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</span>{summary.eta_minutes ? <span>About {summary.eta_minutes} min</span> : null}</div>
    {unknown ? <><p className="order-warning">The ordering service could not confirm the result. No placement retry was made. Manual resolution is required.</p><div className="approval-actions"><button className="button button-quiet" disabled={busy} onClick={onRefresh}>Refresh status</button></div></> : failed ? <p className="order-warning">The ordering service did not place this order. Review its latest status before taking another action.</p> : expired ? <p className="order-warning">This preview has expired or its expiry could not be verified. Refresh the status or ask Genie for a fresh preview.</p> : placed ? <><p className="order-success"><Check size={15} /> The ordering service placed your order{order.order_id ? ` · ${order.order_id}` : ""}.</p><div className="approval-actions"><button className="button button-quiet" onClick={onTrack}>Track this order in chat</button></div></> : order.status === "REJECTED" ? <p className="order-warning">This preview was rejected or superseded. It cannot be placed.</p> : <div className="approval-actions">
      {order.status === "PENDING_APPROVAL" && <><button className="button button-primary" disabled={busy || expired} onClick={() => requestConfirmation("approve")}>Review order</button><button className="button button-quiet" disabled={busy || expired} onClick={() => onAction("reject")}>Decline</button></>}
      {order.status === "AWAITING_HIGH_VALUE_ACK" && <><p className="high-value-note"><ShieldCheck size={15} /> This order is above ₹2,000. Approval is recorded. Review the total, then complete the separate acknowledgement below.</p><button className="button button-primary" disabled={busy || expired} onClick={() => requestConfirmation("acknowledge")}>Review acknowledgement</button><button className="button button-quiet" disabled={busy || expired} onClick={() => onAction("reject")}>Decline</button></>}
      {order.status !== "PENDING_APPROVAL" && order.status !== "AWAITING_HIGH_VALUE_ACK" && <button className="button button-quiet" onClick={onRefresh}>Refresh status</button>}
    </div>}
    {expiryBlocked && <p className="order-warning" role="alert">This approval expired or its expiry could not be verified. Refresh the status before continuing.</p>}
    {confirmAction && <div className="approval-dialog-backdrop"><section className="approval-dialog" role="alertdialog" aria-modal="true" aria-labelledby="approval-dialog-title" aria-describedby="approval-dialog-description"><h3 id="approval-dialog-title">{confirmAction === "approve" ? "Review before placing" : "Review high-value acknowledgement"}</h3><p id="approval-dialog-description">{confirmAction === "approve" ? "Place this order?" : "Acknowledge the high-value requirement and place this order?"}</p><p><strong>{safeString(summary.restaurant?.name, "Your order")}</strong></p><p className="approval-dialog-total">Payable amount: <strong>{money(order.total_paise)}</strong></p><div className="approval-actions"><button className="button button-quiet" disabled={busy} onClick={() => setConfirmAction(null)}>Go back</button><button className="button button-primary" disabled={busy} onClick={confirmActionIfCurrent}>{confirmAction === "approve" ? "Place order" : "Acknowledge and place order"}</button></div></section></div>}
  </section>;
}

export default App;
