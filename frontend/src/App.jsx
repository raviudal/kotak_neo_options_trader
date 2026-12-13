import React, { useState, useEffect, useRef } from 'react';
import Navbar from './components/Navbar';
import LoginModal from './components/LoginModal';
import Setup2FAModal from './components/Setup2FAModal';
import KotakModal from './components/KotakModal';
import NiftyBanner from './components/NiftyBanner';
import StrategyBuilder from './components/StrategyBuilder';
import NakedTrader from './components/NakedTrader';
import ActivePositions from './components/ActivePositions';
import OptionChain from './components/OptionChain';
import OrderBookModal from './components/OrderBookModal';
import ServerInfoModal from './components/ServerInfoModal';
import StraddleAlgoPage from './components/StraddleAlgoPage';
import TradeFromChartsPage from './components/TradeFromChartsPage';
import { MarketWebSocket } from './services/websocket';
import { api } from './services/api';
import { AlertTriangle, Table, Layers, Activity, Lock, BookOpen, Shield, Zap } from 'lucide-react';

export default function App() {
  const [user, setUser] = useState(() => {
    try {
      const saved = localStorage.getItem("user");
      if (!saved || saved === "undefined" || saved === "null") return null;
      return JSON.parse(saved);
    } catch (e) {
      console.warn("Corrupted user in localStorage:", e);
      try {
        localStorage.removeItem("user");
        localStorage.removeItem("token");
      } catch {}
      return null;
    }
  });

  const [wsConnected, setWsConnected] = useState(false);
  const [kotakStatus, setKotakStatus] = useState(null);
  const [niftyData, setNiftyData] = useState(null);
  const [sensexData, setSensexData] = useState(null);
  const [liveStrategies, setLiveStrategies] = useState([]);
  const [historicalStrategies, setHistoricalStrategies] = useState([]);
  const [serverHealth, setServerHealth] = useState(null);
  const [ltpCache, setLtpCache] = useState({});
  const [straddleLive, setStraddleLive] = useState(null);
  const [updateAvailable, setUpdateAvailable] = useState(false);
  const [darkMode, setDarkMode] = useState(() => {
    try {
      return localStorage.getItem('app_dark_mode') === 'true';
    } catch {
      return false;
    }
  });

  useEffect(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.classList.toggle('dark', darkMode);
    }
    try {
      localStorage.setItem('app_dark_mode', darkMode ? 'true' : 'false');
    } catch {}
  }, [darkMode]);
  
  // Modals
  const [kotakModalOpen, setKotakModalOpen] = useState(false);
  const [twoFAModalOpen, setTwoFAModalOpen] = useState(false);
  const [optionChainOpen, setOptionChainOpen] = useState(false);
  const [orderBookOpen, setOrderBookOpen] = useState(false);
  const [serverInfoOpen, setServerInfoOpen] = useState(false);

  // Mobile Active Tab: 'DASHBOARD' | 'BUILDER'
  const [mobileTab, setMobileTab] = useState('DASHBOARD');

  // Terminal Mode: 'HEDGED' (Strategy Builder) | 'NAKED' (Single Option with instant SL)
  const [tradingTab, setTradingTab] = useState('HEDGED');

  // Top-level Page Router ('TERMINAL' | 'STRADDLE_ALGO' | 'TRADE_FROM_CHARTS') via URL hash
  const getHashPage = () => {
    if (typeof window === 'undefined') return 'TERMINAL';
    if (window.location.hash === '#/straddle-algo') return 'STRADDLE_ALGO';
    if (window.location.hash === '#/trade-from-charts') return 'TRADE_FROM_CHARTS';
    return 'TERMINAL';
  };
  const [activePage, setActivePage] = useState(getHashPage);

  useEffect(() => {
    const onHashChange = () => {
      setActivePage(getHashPage());
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const navigateToPage = (page) => {
    setActivePage(page);
    if (typeof window !== 'undefined') {
      if (page === 'STRADDLE_ALGO') window.location.hash = '#/straddle-algo';
      else if (page === 'TRADE_FROM_CHARTS') window.location.hash = '#/trade-from-charts';
      else window.location.hash = '';
    }
  };

  // Top Mode Switcher: 'LIVE' (Real Kotak Broker Orders) | 'PAPER' (Simulated with live WebSockets)
  const [tradingMode, setTradingMode] = useState(() => {
    try {
      return localStorage.getItem('trading_mode') || 'LIVE';
    } catch {
      return 'LIVE';
    }
  });

  const handleSetTradingMode = (mode) => {
    setTradingMode(mode);
    try {
      localStorage.setItem('trading_mode', mode);
    } catch {}
  };

  // Real-time Stop Loss Alert Banner
  const [activeAlert, setActiveAlert] = useState(null);

  const wsRef = useRef(null);

  // Single-session multi-device termination listener
  useEffect(() => {
    const onSessionTerminated = (e) => {
      alert(e.detail || "Your session has expired or was opened on another device.");
      localStorage.removeItem("token");
      localStorage.removeItem("user");
      setUser(null);
    };
    window.addEventListener("session_terminated", onSessionTerminated);
    return () => window.removeEventListener("session_terminated", onSessionTerminated);
  }, []);

  // Load user status and data
  useEffect(() => {
    if (!user) return;

    fetchKotakStatus();
    fetchStrategies();

    // Setup Market WebSocket
    const ws = new MarketWebSocket(
      (data) => {
        if (data.type === 'MARKET_TICK') {
          if (data.nifty) setNiftyData(data.nifty);
          if (data.sensex) setSensexData(data.sensex);
          if (data.strategies) setLiveStrategies(data.strategies);
          if (data.server_health) setServerHealth(data.server_health);
          if (data.ltp_cache) setLtpCache(data.ltp_cache);
          if (data.straddle_live) setStraddleLive(data.straddle_live);
          if (data.frontend_bundle) {
            try {
              const scripts = Array.from(document.querySelectorAll('script[src*="/assets/index-"]'));
              const activeScript = scripts.map((s) => s.getAttribute('src') || '').find(Boolean) || '';
              if (activeScript && !activeScript.includes(data.frontend_bundle)) {
                setUpdateAvailable(true);
              }
            } catch {}
          }
        } else if (data.type === 'STOP_LOSS_ALERT') {
          setActiveAlert(data);
          fetchStrategies(); // Refresh history
          setTimeout(() => setActiveAlert(null), 8000);
        }
      },
      (isConnected) => {
        setWsConnected(isConnected);
      }
    );

    ws.connect();
    wsRef.current = ws;

    return () => {
      ws.disconnect();
    };
  }, [user]);

  // Dynamic Tab Title with live Nifty Spot
  useEffect(() => {
    const spot = Number(niftyData?.spot);
    if (!isNaN(spot) && spot > 0) {
      document.title = `${spot.toFixed(1)} | NEOTRADER PRO`;
    } else {
      document.title = "NEOTRADER PRO | Kotak Neo Options Terminal";
    }
  }, [niftyData?.spot]);

  // When Kotak connects, fetch active strategies
  useEffect(() => {
    if (kotakStatus?.is_connected) {
      fetchStrategies();
    }
  }, [kotakStatus?.is_connected]);

  const fetchKotakStatus = async () => {
    try {
      const res = await api.getKotakStatus();
      setKotakStatus(res);
      // If not connected and in LIVE mode, show gatekeeper Kotak login modal
      if (!res.is_connected && tradingMode === 'LIVE') {
        setKotakModalOpen(true);
      }
    } catch (e) {
      console.error(e);
    }
  };

  const fetchStrategies = async () => {
    try {
      const all = await api.getStrategies();
      setHistoricalStrategies(all.filter(s => s.status !== 'ACTIVE'));
      const active = all.filter(s => s.status === 'ACTIVE');
      setLiveStrategies(active);
    } catch (e) {
      console.error(e);
    }
  };

  const handleLogout = () => {
    localStorage.removeItem("token");
    localStorage.removeItem("user");
    setUser(null);
  };

  // If not authenticated into main app, show Google Authenticator Login modal
  if (!user) {
    return <LoginModal onLoginSuccess={(u) => setUser(u)} />;
  }

  const isPaperMode = tradingMode === 'PAPER';
  const isKotakLocked = !isPaperMode && !kotakStatus?.is_connected;

  const updateBanner = updateAvailable ? (
    <div className="bg-amber-500 text-slate-950 px-4 py-1.5 text-xs font-bold flex items-center justify-center gap-3 z-50 border-b border-amber-600 shadow-xs">
      <span>A newer version of NeoTrader has been deployed on the server.</span>
      <button
        type="button"
        onClick={() => window.location.reload()}
        className="px-2.5 py-0.5 rounded bg-slate-900 text-white hover:bg-slate-800 cursor-pointer font-mono text-[11px]"
      >
        Reload Now
      </button>
    </div>
  ) : null;

  if (activePage === 'TRADE_FROM_CHARTS') {
    return (
      <>
        {updateBanner}
        <TradeFromChartsPage
          onBack={() => navigateToPage('TERMINAL')}
          niftyData={niftyData}
          sensexData={sensexData}
          ltpCache={ltpCache}
        />
      </>
    );
  }

  if (activePage === 'STRADDLE_ALGO') {
    return (
      <>
        {updateBanner}
        <StraddleAlgoPage
          onBack={() => navigateToPage('TERMINAL')}
          niftyData={niftyData}
          sensexData={sensexData}
          wsConnected={wsConnected}
          straddleLive={straddleLive}
          ltpCache={ltpCache}
          darkMode={darkMode}
          onToggleDarkMode={() => setDarkMode((d) => !d)}
        />
      </>
    );
  }

  return (
    <div className="min-h-screen bg-[#f8fafc] text-slate-800 flex flex-col font-sans relative selection:bg-blue-100">
      {updateBanner}
      
      {/* Top Navigation */}
      <Navbar
        user={user}
        wsConnected={wsConnected}
        kotakStatus={kotakStatus}
        niftyData={niftyData}
        serverHealth={serverHealth}
        tradingMode={tradingMode}
        onToggleTradingMode={() => handleSetTradingMode(tradingMode === 'LIVE' ? 'PAPER' : 'LIVE')}
        onOpenStraddleAlgo={() => navigateToPage('STRADDLE_ALGO')}
        onOpenKotakModal={() => setKotakModalOpen(true)}
        onOpen2FAModal={() => setTwoFAModalOpen(true)}
        onOpenOrderBook={() => setOrderBookOpen(true)}
        onOpenServerInfo={() => setServerInfoOpen(true)}
        onLogout={handleLogout}
        darkMode={darkMode}
        onToggleDarkMode={() => setDarkMode((d) => !d)}
      />

      {/* Stop Loss Breach Emergency Alert Banner */}
      {activeAlert && (
        <div className="bg-rose-500 text-white px-4 py-2.5 border-b border-rose-600 shadow-sm flex items-center justify-between">
          <div className="max-w-7xl mx-auto flex items-center gap-3 w-full">
            <AlertTriangle className="w-5 h-5 shrink-0 text-white" />
            <div className="flex-1">
              <span className="font-bold text-xs uppercase tracking-wide">Stop Loss Executed</span>
              <p className="text-xs text-rose-100 font-medium">{activeAlert.message}</p>
            </div>
            <button 
              onClick={() => setActiveAlert(null)}
              className="text-xs font-semibold bg-white text-rose-700 border border-white/40 px-3 py-1 rounded-md shadow-sm hover:bg-rose-50"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* Main Container */}
      <main className="max-w-7xl mx-auto w-full px-4 py-4 sm:py-6 pb-8 flex-1 space-y-5 relative">
        
        {/* TOP MODE SWITCHER: Live Trading vs Paper Trading */}
        <div className="flex flex-col sm:flex-row items-center justify-between gap-3 bg-white p-2 sm:p-2.5 rounded-2xl border border-slate-200/90 shadow-xs">
          <div className="flex items-center gap-1.5 p-1 bg-slate-100/90 rounded-xl w-full sm:w-auto">
            <button
              type="button"
              onClick={() => handleSetTradingMode('LIVE')}
              className={`flex-1 sm:flex-none py-2 px-5 rounded-lg text-xs font-black tracking-wide transition-all flex items-center justify-center gap-2 cursor-pointer ${
                tradingMode === 'LIVE'
                  ? 'bg-blue-600 text-white shadow-sm'
                  : 'text-slate-600 hover:text-slate-900 hover:bg-slate-200/60'
              }`}
            >
              <span className={`w-2 h-2 rounded-full ${kotakStatus?.is_connected ? 'bg-emerald-400 animate-pulse' : 'bg-slate-400'}`} />
              <span>🚀 Live Trading</span>
            </button>

            <button
              type="button"
              onClick={() => handleSetTradingMode('PAPER')}
              className={`flex-1 sm:flex-none py-2 px-5 rounded-lg text-xs font-black tracking-wide transition-all flex items-center justify-center gap-2 cursor-pointer ${
                tradingMode === 'PAPER'
                  ? 'bg-purple-600 text-white shadow-sm'
                  : 'text-slate-600 hover:text-slate-900 hover:bg-slate-200/60'
              }`}
            >
              <span className="w-2 h-2 rounded-full bg-amber-400" />
              <span>📝 Paper Trading</span>
            </button>
          </div>

          <div className="text-xs text-slate-500 font-medium px-2 text-center sm:text-right w-full sm:w-auto">
            {tradingMode === 'PAPER' ? (
              <span className="text-purple-700 font-semibold flex items-center justify-center sm:justify-end gap-1.5">
                <span className="w-1.5 h-1.5 rounded-full bg-purple-600 animate-ping"></span>
                <span>Paper Mode: Real-time WebSocket prices • Zero broker orders</span>
              </span>
            ) : (
              <span className="text-slate-600">
                Live Broker Execution: {kotakStatus?.is_connected ? <strong className="text-emerald-700">Kotak Neo Connected</strong> : <span className="text-rose-600 font-semibold">Kotak Neo Offline</span>}
              </span>
            )}
          </div>
        </div>

        {/* Paper Mode Prominent Banner */}
        {tradingMode === 'PAPER' && (
          <div className="bg-gradient-to-r from-purple-900 via-indigo-900 to-slate-900 text-white p-3 sm:px-4 sm:py-3 rounded-2xl shadow-sm border border-purple-500/30 flex flex-wrap items-center justify-between gap-3 animate-in fade-in duration-200">
            <div className="flex items-center gap-3">
              <div className="p-2 rounded-xl bg-purple-500/20 text-purple-200 border border-purple-400/30 shrink-0">
                <Zap className="w-4 h-4 text-amber-300" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="font-black text-xs uppercase tracking-wider text-purple-200">Paper Trading Simulation Active</span>
                  <span className="text-[10px] font-bold bg-amber-400/20 text-amber-300 px-2 py-0.5 rounded border border-amber-400/30">100% Risk Free</span>
                </div>
                <p className="text-xs text-purple-100/80 mt-0.5">
                  Both Hedged Strategy Builder & Naked Options trade in full simulation with live WebSocket option quotes. No order is sent to Kotak Neo.
                </p>
              </div>
            </div>
            <button
              onClick={() => handleSetTradingMode('LIVE')}
              className="py-1.5 px-3.5 bg-white hover:bg-purple-50 text-purple-950 font-bold text-xs rounded-xl shadow-sm transition-all cursor-pointer"
            >
              Switch to Live Mode
            </button>
          </div>
        )}

        {/* Top Nifty 50 Overview */}
        <NiftyBanner 
          niftyData={niftyData} 
          isConnected={kotakStatus?.is_connected} 
        />

        {/* Mobile Navigation Tabs (visible only on mobile) */}
        <div className="flex lg:hidden bg-white border-2 border-black p-1.5 rounded-2xl shadow-[3px_3px_0px_0px_#000] text-xs font-bold gap-1">
          <button
            onClick={() => setMobileTab('DASHBOARD')}
            className={`flex-1 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-all ${
              mobileTab === 'DASHBOARD' ? 'bg-black text-white shadow-sm' : 'text-neutral-700 hover:bg-neutral-100'
            }`}
          >
            <Activity className="w-3.5 h-3.5" />
            <span>Dashboard</span>
          </button>
          <button
            onClick={() => setMobileTab('BUILDER')}
            className={`flex-1 py-2 rounded-xl flex items-center justify-center gap-1.5 transition-all ${
              mobileTab === 'BUILDER' ? 'bg-black text-white shadow-sm' : 'text-neutral-700 hover:bg-neutral-100'
            }`}
          >
            <Layers className="w-3.5 h-3.5" />
            <span>Builder</span>
          </button>
          <button
            onClick={() => setOptionChainOpen(true)}
            className="flex-1 py-2 rounded-xl flex items-center justify-center gap-1.5 text-neutral-700 hover:bg-neutral-100"
          >
            <Table className="w-3.5 h-3.5" />
            <span>Chain</span>
          </button>
          <button
            onClick={() => setOrderBookOpen(true)}
            className="flex-1 py-2 rounded-xl flex items-center justify-center gap-1.5 text-neutral-700 hover:bg-neutral-100"
          >
            <BookOpen className="w-3.5 h-3.5" />
            <span>Book</span>
          </button>
        </div>

        {/* Desktop 2-Column Layout / Mobile Switcher */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 relative">
          
          {/* Left Column: Trading Section (Hedged vs Naked Tabs) */}
          <div className={`lg:col-span-5 space-y-3.5 ${mobileTab === 'POSITIONS' ? 'hidden lg:block' : ''}`}>
            
            {/* Top Tab Bar: Hedged (Strategy Builder) vs Naked (Single Option) */}
            <div className="bg-white border border-slate-200 rounded-xl p-1 shadow-xs flex items-center gap-1">
              <button
                type="button"
                onClick={() => setTradingTab('HEDGED')}
                className={`flex-1 py-2 px-3 rounded-lg text-xs font-extrabold transition-all flex items-center justify-center gap-2 cursor-pointer ${
                  tradingTab === 'HEDGED'
                    ? 'bg-blue-600 text-white shadow-sm'
                    : 'text-slate-600 hover:text-slate-900 hover:bg-slate-100'
                }`}
              >
                <Shield className="w-4 h-4" />
                <span>Hedged</span>
              </button>

              <button
                type="button"
                onClick={() => setTradingTab('NAKED')}
                className={`flex-1 py-2 px-3 rounded-lg text-xs font-extrabold transition-all flex items-center justify-center gap-2 cursor-pointer ${
                  tradingTab === 'NAKED'
                    ? 'bg-amber-600 text-white shadow-sm'
                    : 'text-slate-600 hover:text-slate-900 hover:bg-slate-100'
                }`}
              >
                <Zap className="w-4 h-4" />
                <span>Naked</span>
              </button>
            </div>

            {/* Tab 1: Hedged Content (Strategy Builder) */}
            {tradingTab === 'HEDGED' && (
              <StrategyBuilder
                niftySpot={niftyData?.spot}
                sensexSpot={sensexData?.spot}
                ltpCache={ltpCache}
                wsClient={wsRef.current}
                kotakStatus={kotakStatus}
                isPaperMode={isPaperMode}
                onOpenKotakModal={() => setKotakModalOpen(true)}
                onStrategyCreated={() => {
                  fetchStrategies();
                  setMobileTab('DASHBOARD');
                }}
              />
            )}

            {/* Tab 2: Naked Options Trader */}
            {tradingTab === 'NAKED' && (
              <NakedTrader
                niftySpot={niftyData?.spot}
                sensexSpot={sensexData?.spot}
                ltpCache={ltpCache}
                wsClient={wsRef.current}
                kotakStatus={kotakStatus}
                isPaperMode={isPaperMode}
                onOpenKotakModal={() => setKotakModalOpen(true)}
                onOrderPlaced={() => {
                  fetchStrategies();
                  setMobileTab('DASHBOARD');
                }}
              />
            )}
          </div>

          {/* Right Column: Active Positions & SL Monitor */}
          <div className={`lg:col-span-7 space-y-5 ${mobileTab === 'BUILDER' ? 'hidden lg:block' : ''}`}>
            <ActivePositions
              liveStrategies={liveStrategies}
              historicalStrategies={historicalStrategies}
              ltpCache={ltpCache}
              isPaperMode={isPaperMode}
              onRefresh={fetchStrategies}
            />
          </div>

        </div>

        {/* GATEKEEPER OVERLAY (If Kotak Neo is not logged in, block all trading interactions) */}
        {isKotakLocked && (
          <div className="absolute inset-0 bg-neutral-900/60 backdrop-blur-sm z-30 flex items-center justify-center p-4 rounded-2xl">
            <div className="text-center p-6 sm:p-8 bg-white border-2 border-black rounded-2xl shadow-[6px_6px_0px_0px_#000] max-w-md">
              <div className="inline-flex p-3 rounded-2xl bg-[#ffc900] text-black border-2 border-black shadow-[2px_2px_0px_0px_#000] mb-3">
                <Lock className="w-7 h-7" />
              </div>
              <h3 className="text-lg font-extrabold text-black">Trading Terminal Locked</h3>
              <p className="text-xs text-neutral-600 font-medium mt-1 mb-5">
                Please complete the Kotak Neo API login to activate market data streams, order placement, and index stop loss tracking.
              </p>
              <button
                onClick={() => setKotakModalOpen(true)}
                className="w-full py-3 px-5 rounded-xl font-extrabold text-xs uppercase tracking-wider bg-[#ff90e8] hover:bg-[#ff7be5] text-black border-2 border-black shadow-[3px_3px_0px_0px_#000] hover:translate-x-[1px] hover:translate-y-[1px] transition-all cursor-pointer"
              >
                Open Kotak Neo Login Window
              </button>
            </div>
          </div>
        )}

      </main>

      {/* Floating Option Chain Button (Desktop bottom-right) */}
      <div className="fixed bottom-6 right-6 hidden sm:block z-20">
        <button
          onClick={() => setOptionChainOpen(true)}
          disabled={isKotakLocked}
          className="flex items-center gap-2 px-3.5 py-2 rounded-lg bg-white hover:bg-slate-50 disabled:opacity-40 text-slate-700 border border-slate-200 shadow-sm text-xs font-semibold transition-all cursor-pointer"
        >
          <Table className="w-4 h-4 text-blue-600" />
          <span>Nifty Option Chain</span>
        </button>
      </div>

      {/* Modals */}
      <KotakModal
        isOpen={kotakModalOpen}
        onClose={() => setKotakModalOpen(false)}
        currentStatus={kotakStatus}
        onStatusUpdated={fetchKotakStatus}
        isGatekeeper={isKotakLocked}
      />

      <Setup2FAModal
        isOpen={twoFAModalOpen}
        onClose={() => setTwoFAModalOpen(false)}
      />

      <OptionChain
        isOpen={optionChainOpen}
        onClose={() => setOptionChainOpen(false)}
        niftySpot={niftyData?.spot}
        sensexSpot={sensexData?.spot}
      />

      <OrderBookModal
        isOpen={orderBookOpen}
        onClose={() => setOrderBookOpen(false)}
      />

      <ServerInfoModal
        isOpen={serverInfoOpen}
        onClose={() => setServerInfoOpen(false)}
        liveHealthData={serverHealth}
        wsConnected={wsConnected}
      />

      {/* Footer */}
      <footer className="border-t border-slate-200 py-3.5 text-center text-slate-400 text-xs font-medium bg-white mt-8">
        Kotak Neo Option Spread & Index SL Terminal • Single Active Session Enforced
      </footer>

    </div>
  );
}
