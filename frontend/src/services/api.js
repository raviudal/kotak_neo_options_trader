const API_BASE = window.location.origin;

export function getAuthHeaders() {
  const token = localStorage.getItem("token");
  return {
    "Content-Type": "application/json",
    ...(token ? { "Authorization": `Bearer ${token}` } : {})
  };
}

export async function apiRequest(endpoint, options = {}) {
  const url = `${API_BASE}${endpoint}`;
  const headers = { ...getAuthHeaders(), ...(options.headers || {}) };
  
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401) {
    const data = await response.json().catch(() => ({}));
    localStorage.removeItem("token");
    localStorage.removeItem("user");
    window.dispatchEvent(new CustomEvent("session_terminated", { detail: data.detail || "Session terminated" }));
    throw new Error(data.detail || "Session expired. Please log in with Google Authenticator.");
  }
  
  const text = await response.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch (err) {
    if (!response.ok) {
      throw new Error(text || `Server error (HTTP ${response.status})`);
    }
    throw new Error(`Invalid response from server: ${text.slice(0, 100)}`);
  }

  if (!response.ok) {
    throw new Error(data.detail || data.message || `Request failed (HTTP ${response.status})`);
  }
  return data;
}

export const api = {
  // Auth
  login: (username, password, totp_code) => apiRequest("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password, totp_code })
  }),
  get2FASetup: () => apiRequest("/api/auth/setup-2fa"),
  getMe: () => apiRequest("/api/auth/me"),
  
  // Kotak Neo
  getSavedKotakConfig: () => apiRequest("/api/kotak/saved-config"),
  getKotakStatus: () => apiRequest("/api/kotak/status"),
  restoreKotakSession: () => apiRequest("/api/kotak/restore-session", { method: "POST" }),
  loginKotak: (payload) => apiRequest("/api/kotak/login", {
    method: "POST",
    body: JSON.stringify(payload)
  }),
  disconnectKotak: () => apiRequest("/api/kotak/disconnect", { method: "POST" }),
  getKotakLimits: () => apiRequest("/api/kotak/limits"),
  checkKotakMargin: (legs, max_loss = null, max_profit = null) => apiRequest("/api/kotak/check-margin", {
    method: "POST",
    body: JSON.stringify({ legs, max_loss, max_profit })
  }),
  
  // Strategies & SL
  getStrategies: () => apiRequest("/api/strategies"),
  getStrategyBook: () => apiRequest("/api/strategies/book"),
  previewStrategy: (payload) => apiRequest("/api/strategies/preview", {
    method: "POST",
    body: JSON.stringify(payload)
  }),
  createStrategy: (payload) => apiRequest("/api/strategies", {
    method: "POST",
    body: JSON.stringify(payload)
  }),
  closeStrategy: (id) => apiRequest(`/api/strategies/${id}/close`, { method: "POST" }),
  syncStrategy: (id) => apiRequest(`/api/strategies/${id}/sync`, { method: "POST" }),
  deleteStrategy: (id) => apiRequest(`/api/strategies/${id}`, { method: "DELETE" }),
  updateStrategySL: (id, payload) => apiRequest(`/api/strategies/${id}/sl`, {
    method: "PUT",
    body: JSON.stringify(payload)
  }),
  
  // Orders
  placeSingleOrder: (payload) => apiRequest("/api/orders/place", {
    method: "POST",
    body: JSON.stringify(payload)
  }),
  placeNakedOrder: (payload) => apiRequest("/api/orders/naked", {
    method: "POST",
    body: JSON.stringify(payload)
  }),
  testItcOrder: () => apiRequest("/api/orders/test-itc", { method: "POST" }),
  getOrderLogs: (limit = 100) => apiRequest(`/api/orders/logs?limit=${limit}`),

  // Market & Master
  getExpiries: (underlying = "NIFTY") => apiRequest(`/api/market/expiries?underlying=${encodeURIComponent(underlying)}`),
  getStrikes: (expiry, underlying = "NIFTY") => apiRequest(`/api/market/strikes?underlying=${encodeURIComponent(underlying)}${expiry ? `&expiry=${encodeURIComponent(expiry)}` : ''}`),
  getOptionChain: (expiry, underlying = "NIFTY", count = 10) => apiRequest(`/api/market/chain?underlying=${encodeURIComponent(underlying)}&count=${count}${expiry ? `&expiry=${encodeURIComponent(expiry)}` : ''}`),
  getOptionQuote: (underlying, expiry, strike, option_type) => apiRequest(`/api/market/option-quote?underlying=${encodeURIComponent(underlying)}&strike=${encodeURIComponent(strike)}&option_type=${encodeURIComponent(option_type)}${expiry ? `&expiry=${encodeURIComponent(expiry)}` : ''}`),
  getStraddleAlgoChart: (underlying = "NIFTY", tf = 1, expiry = "", strikeOffset = null) => apiRequest(`/api/algo/straddle/chart?underlying=${encodeURIComponent(underlying)}&tf=${encodeURIComponent(tf)}${expiry ? `&expiry=${encodeURIComponent(expiry)}` : ''}${strikeOffset !== null && strikeOffset !== undefined ? `&strike_offset=${encodeURIComponent(strikeOffset)}` : ''}`),
  getStraddleAlgoState: (underlying = "NIFTY") => apiRequest(`/api/algo/straddle/state?underlying=${encodeURIComponent(underlying)}`),
  setStraddleConfig: (payload) => apiRequest("/api/algo/straddle/config", { method: "POST", body: JSON.stringify(payload) }),
  startStraddleAlgo: (payload) => apiRequest("/api/algo/straddle/start", { method: "POST", body: JSON.stringify(payload) }),
  stopStraddleAlgo: (payload) => apiRequest("/api/algo/straddle/stop", { method: "POST", body: JSON.stringify(payload) }),
  setStraddleAlgoMode: (payload) => apiRequest("/api/algo/straddle/mode", { method: "POST", body: JSON.stringify(payload) }),
  setStraddleTradeMode: (payload) => apiRequest("/api/algo/straddle/trade-mode", { method: "POST", body: JSON.stringify(payload) }),
  placeStraddleManualOrder: (payload) => apiRequest("/api/algo/straddle/manual-order", { method: "POST", body: JSON.stringify(payload) }),
  closeStraddleAlgoTrade: (tradeId) => apiRequest(`/api/algo/straddle/trades/${tradeId}/close`, { method: "POST" }),
  getStraddlePerformance: (days = 30, underlying = "") => apiRequest(`/api/algo/straddle/performance?days=${encodeURIComponent(days)}${underlying ? `&underlying=${encodeURIComponent(underlying)}` : ''}`),
  getStraddle920State: (underlying = "NIFTY") => apiRequest(`/api/algo/straddle-920/state?underlying=${encodeURIComponent(underlying)}`),
  startStraddle920: (payload) => apiRequest("/api/algo/straddle-920/start", { method: "POST", body: JSON.stringify(payload) }),
  stopStraddle920: (payload) => apiRequest("/api/algo/straddle-920/stop", { method: "POST", body: JSON.stringify(payload) }),
  setStraddle920TradeMode: (payload) => apiRequest("/api/algo/straddle-920/trade-mode", { method: "POST", body: JSON.stringify(payload) }),
  getScalpState: (underlying = "NIFTY") => apiRequest(`/api/algo/scalp/state?underlying=${encodeURIComponent(underlying)}`),
  getTfcCandles: (underlying = "NIFTY", kind = "OPTION", strike = 0, optionType = "CE", expiryCode = "", tf = 1) =>
    apiRequest(`/api/algo/tfc/candles?underlying=${encodeURIComponent(underlying)}&kind=${encodeURIComponent(kind)}&strike=${encodeURIComponent(strike)}&option_type=${encodeURIComponent(optionType)}&expiry_code=${encodeURIComponent(expiryCode || "")}&tf=${encodeURIComponent(tf)}`),
  getScalpHistory: (days = 30, underlying = "") => apiRequest(`/api/algo/scalp/history?days=${encodeURIComponent(days)}${underlying ? `&underlying=${encodeURIComponent(underlying)}` : ''}`),
  scalpBuy: (payload) => apiRequest("/api/algo/scalp/buy", { method: "POST", body: JSON.stringify(payload) }),
  scalpSell: (payload) => apiRequest("/api/algo/scalp/sell", { method: "POST", body: JSON.stringify(payload) }),
  scalpSetSl: (payload) => apiRequest("/api/algo/scalp/sl", { method: "POST", body: JSON.stringify(payload) }),
  getStraddleAuditLogs: (underlying = "", mode = "") => apiRequest(`/api/algo/straddle/audit?limit=250${underlying ? `&underlying=${encodeURIComponent(underlying)}` : ''}${mode ? `&execution_mode=${encodeURIComponent(mode)}` : ''}`),
  downloadStraddleAuditCsv: async () => {
    const token = localStorage.getItem("token");
    const res = await fetch("/api/algo/straddle/audit/export", {
      headers: token ? { Authorization: `Bearer ${token}` } : {}
    });
    if (!res.ok) throw new Error("Failed to export SEBI audit CSV");
    return res.blob();
  },
  refreshMaster: () => apiRequest("/api/market/refresh-master", { method: "POST" }),

  // System & Server Health
  getServerHealth: () => apiRequest("/api/system/health"),
  restartService: () => apiRequest("/api/system/restart-service", { method: "POST" }),
  rebootServer: () => apiRequest("/api/system/reboot", { method: "POST" })
};
