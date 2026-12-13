import React, { useEffect, useRef, useState, useCallback } from 'react';
import {
  ArrowLeft,
  Layers,
  ListOrdered,
  Briefcase,
  RefreshCw,
  FileText,
  ChevronRight,
  ChevronLeft,
} from 'lucide-react';
import { api } from '../services/api';

/**
 * Exact replica of Kotak Neo's "Trade from charts" subapp:
 * - Dark TradingView Advanced Charting Library workspace
 * - Top clickable Index tickers (NIFTY, SENSEX, BANKNIFTY) -> opens index chart
 * - Scalper Mode + Buy / Sell / Exit controls
 * - Live Option Chain on the right with dynamic Spot/ATM divider -> clicking any CE/PE opens its chart
 * - Paper & Real trading with native TV PositionLine (Entry + live P&L + Close) & draggable SL/Target
 */
export default function TradeFromChartsPage({ onBack }) {
  const [underlying, setUnderlying] = useState('NIFTY');
  const [expiries, setExpiries] = useState([]);
  const [selectedExpiry, setSelectedExpiry] = useState('');
  const [timeframe, setTimeframe] = useState(1);
  const [tradeMode, setTradeMode] = useState('PAPER');
  const [scalperMode, setScalperMode] = useState(true);
  const [lots, setLots] = useState(1);

  // Active chart target: either an Index ('INDEX') or an Option leg ('OPTION')
  const [activeChart, setActiveChart] = useState({
    kind: 'OPTION',
    symbol: 'NIFTY',
    strike: 0,
    optionType: 'CE',
    ltp: 0,
  });

  // Live market & option chain state
  const [spots, setSpots] = useState({
    NIFTY: { ltp: 0, change: 0, pct: 0 },
    SENSEX: { ltp: 0, change: 0, pct: 0 },
    BANKNIFTY: { ltp: 0, change: 0, pct: 0 },
  });
  const [optionChain, setOptionChain] = useState([]);
  const [ocTab, setOcTab] = useState('LTP'); // 'LTP' | 'OI'
  const [rightPanel, setRightPanel] = useState('OC'); // 'OC' | 'POSITIONS' | 'ORDERS'
  const [sidebarOpen, setSidebarOpen] = useState(true);

  // Candles & positions (backed by Straddle Scalper API for Paper & Real orders)
  const [candles, setCandles] = useState([]);
  const [scalpState, setScalpState] = useState(null);
  const [actionLoading, setActionLoading] = useState(false);
  const [logs, setLogs] = useState([]);

  const addLog = useCallback((action, detail) => {
    setLogs((prev) => [
      { id: Date.now() + Math.random(), time: new Date().toLocaleTimeString('en-IN', { hour12: false }), action, detail },
      ...prev.slice(0, 99),
    ]);
  }, []);

  // TradingView widget refs
  const tvContainerRef = useRef(null);
  const tvWidgetRef = useRef(null);
  const [tvReady, setTvReady] = useState(false);
  const candlesRef = useRef([]);
  const subRef = useRef(null);
  const lastBarRef = useRef(null);
  const posLineRef = useRef(null);
  const slLineRef = useRef(null);
  const tgtLineRef = useRef(null);
  const slPriceRef = useRef(null);
  const tgtPriceRef = useRef(null);
  const triggeredExitRef = useRef(null);

  useEffect(() => {
    candlesRef.current = candles;
    if (candles.length > 0) {
      const last = candles[candles.length - 1];
      lastBarRef.current = {
        time: Number(last.time) * 1000,
        open: Number(last.open),
        high: Number(last.high),
        low: Number(last.low),
        close: Number(last.close),
        volume: Number(last.volume || 1),
      };
    }
  }, [candles]);

  // Load expiries when underlying changes
  useEffect(() => {
    let active = true;
    api.getExpiries(underlying)
      .then((list) => {
        if (!active || !Array.isArray(list) || list.length === 0) return;
        setExpiries(list);
        setSelectedExpiry((prev) => (prev && list.some((e) => e.expiry_code === prev) ? prev : list[0].expiry_code));
      })
      .catch(() => {});
    return () => { active = false; };
  }, [underlying]);

  // Poll live option chain & spot prices every 2s
  const fetchOptionChain = useCallback(async () => {
    try {
      const res = await api.getOptionChain(selectedExpiry || undefined, underlying, 15);
      if (res && Array.isArray(res.chain)) {
        const spotVal = Number(res.spot_price || res.spot || res.live_spot || 0);
        setSpots((prev) => ({
          ...prev,
          [underlying]: {
            ltp: spotVal,
            change: Number(res.spot_change || 0),
            pct: Number(res.spot_pct || 0),
          },
        }));
        setOptionChain(res.chain);
        // Initialize activeChart to ATM CE if not yet set
        setActiveChart((prev) => {
          if (prev.strike > 0 || prev.kind === 'INDEX') return prev;
          const atmStrike = Number(res.atm_strike || 0);
          const atmRow = res.chain.find((r) => Number(r.strike) === atmStrike) || res.chain[Math.floor(res.chain.length / 2)];
          if (!atmRow) return prev;
          return {
            kind: 'OPTION',
            symbol: atmRow.ce?.trading_symbol || `${underlying}${atmRow.strike}CE`,
            strike: Number(atmRow.strike),
            optionType: 'CE',
            ltp: Number(atmRow.ce?.ltp || 0),
          };
        });
      }
    } catch {}
  }, [underlying, selectedExpiry]);

  useEffect(() => {
    fetchOptionChain();
    const id = setInterval(fetchOptionChain, 2000);
    return () => clearInterval(id);
  }, [fetchOptionChain]);

  // Fetch candles for any clicked strike or index via InstrumentMaster token lookup
  useEffect(() => {
    let active = true;
    setCandles([]);
    const loadCandles = async () => {
      try {
        const params = new URLSearchParams({
          underlying,
          option_type: activeChart.kind === 'INDEX' ? 'INDEX' : activeChart.optionType,
          strike: String(activeChart.strike || 0),
          tf: String(timeframe || 1),
        });
        if (selectedExpiry) params.set('expiry_code', selectedExpiry);
        const res = await api.getTfcCandles(params.toString());
        if (!active || !res || res.status !== 'success') return;
        const list = Array.isArray(res.candles) ? res.candles : [];
        setCandles(list);
        if (list.length > 0 && tvWidgetRef.current) {
          try {
            tvWidgetRef.current.activeChart().resetData();
          } catch {}
        }
      } catch {}
    };
    loadCandles();
    return () => { active = false; };
  }, [underlying, timeframe, selectedExpiry, activeChart.symbol, activeChart.kind, activeChart.optionType, activeChart.strike]);

  // Update activeChart LTP from live option chain / spots
  useEffect(() => {
    if (activeChart.kind === 'INDEX') {
      const s = spots[activeChart.symbol]?.ltp || 0;
      if (s > 0 && s !== activeChart.ltp) {
        setActiveChart((prev) => ({ ...prev, ltp: s }));
      }
      return;
    }
    const row = optionChain.find((r) => Number(r.strike) === Number(activeChart.strike));
    if (row) {
      const ltp = Number(activeChart.optionType === 'PE' ? row.pe?.ltp : row.ce?.ltp) || 0;
      if (ltp > 0 && ltp !== activeChart.ltp) {
        setActiveChart((prev) => ({ ...prev, ltp }));
      }
    }
  }, [optionChain, spots, activeChart.kind, activeChart.symbol, activeChart.strike, activeChart.optionType]);

  // Ensure TradingView loads candles whenever both tvReady and candles are ready
  useEffect(() => {
    if (tvReady && candles.length > 0 && tvWidgetRef.current) {
      try {
        tvWidgetRef.current.activeChart().resetData();
      } catch {}
    }
  }, [tvReady, candles]);

  // Push live tick to TradingView chart
  useEffect(() => {
    const sub = subRef.current;
    const px = Number(activeChart.ltp || 0);
    if (!sub || px <= 0) return;

    const tfSec = Math.max(1, Number(timeframe || 1)) * 60;
    const barTimeMs = Math.floor(Date.now() / 1000 / tfSec) * tfSec * 1000;
    const prev = lastBarRef.current;
    const nextBar = prev && prev.time === barTimeMs
      ? { ...prev, high: Math.max(prev.high, px), low: Math.min(prev.low, px), close: px }
      : { time: barTimeMs, open: px, high: px, low: px, close: px, volume: 1 };
    lastBarRef.current = nextBar;
    try { sub(nextBar); } catch {}
  }, [activeChart.ltp, timeframe]);

  const hasCandles = candles.length > 0;

  // Initialize TradingView Advanced Charting Library once candles are loaded
  useEffect(() => {
    const container = tvContainerRef.current;
    if (!container || !hasCandles || !window.TradingView || !window.TradingView.widget) return;
    setTvReady(false);

    const symName = activeChart.symbol || underlying;
    const resStr = String(timeframe || 1);

    const datafeed = {
      onReady: (cb) => setTimeout(() => cb({
        supported_resolutions: ['1', '2', '3', '5', '10', '15'],
        supports_marks: false,
        supports_timescale_marks: false,
        supports_time: true,
      }), 0),
      resolveSymbol: (symbolName, onResolve) => setTimeout(() => onResolve({
        name: symbolName,
        ticker: symbolName,
        description: symbolName,
        type: 'index',
        session: '0915-1530',
        timezone: 'Asia/Kolkata',
        exchange: 'NSE',
        minmov: 1,
        pricescale: 100,
        has_intraday: true,
        intraday_multipliers: ['1', '2', '3', '5', '10', '15'],
        supported_resolutions: ['1', '2', '3', '5', '10', '15'],
        volume_precision: 0,
        data_status: 'streaming',
      }), 0),
      getBars: (symbolInfo, resolution, periodParams, onHistoryCallback) => {
        const list = candlesRef.current || [];
        if (list.length === 0) {
          onHistoryCallback([], { noData: true });
          return;
        }
        const allBars = list.map((c) => ({
          time: Number(c.time) * 1000,
          open: Number(c.open),
          high: Number(c.high),
          low: Number(c.low),
          close: Number(c.close),
          volume: Number(c.volume || 1),
        }));
        if (periodParams.firstDataRequest) {
          lastBarRef.current = allBars[allBars.length - 1];
          onHistoryCallback(allBars, { noData: false });
          return;
        }
        const filtered = allBars.filter((b) => b.time >= periodParams.from * 1000 && b.time <= periodParams.to * 1000);
        onHistoryCallback(filtered, { noData: filtered.length === 0 });
      },
      subscribeBars: (symbolInfo, resolution, onRealtimeCallback) => {
        subRef.current = onRealtimeCallback;
      },
      unsubscribeBars: () => { subRef.current = null; },
    };

    const widget = new window.TradingView.widget({
      container,
      library_path: '/charting_library/',
      locale: 'en',
      symbol: symName,
      interval: resStr,
      datafeed,
      autosize: true,
      theme: 'dark',
      timezone: 'Asia/Kolkata',
      client_id: 'neotrader_tfc',
      user_id: 'trader',
      auto_save_delay: 1,
      disabled_features: [
        'header_symbol_search',
        'header_compare',
        'trading_account_manager',
        'object_tree',
        'right_toolbar',
        'buy_sell_buttons',
        'dom_widget',
        'order_panel',
      ],
      enabled_features: ['hide_left_toolbar_by_default', 'use_localstorage_for_settings'],
      overrides: {
        'paneProperties.background': '#131722',
        'paneProperties.backgroundType': 'solid',
      },
    });

    widget.onChartReady(() => {
      setTvReady(true);
    });
    tvWidgetRef.current = widget;

    return () => {
      setTvReady(false);
      subRef.current = null;
      posLineRef.current = null;
      slLineRef.current = null;
      tgtLineRef.current = null;
      try { widget.remove(); } catch {}
      tvWidgetRef.current = null;
    };
  }, [activeChart.symbol, timeframe, underlying, hasCandles]);

  // Poll backend scalp state (Paper & Real positions + orders)
  const fetchScalpState = useCallback(async () => {
    try {
      const res = await api.getScalpState(underlying);
      if (res && res.status === 'success') setScalpState(res);
    } catch {}
  }, [underlying]);

  useEffect(() => {
    fetchScalpState();
    const id = setInterval(fetchScalpState, 3000);
    return () => clearInterval(id);
  }, [fetchScalpState]);

  // Place Paper/Real Buy or Sell order via backend scalp API (same as StraddlePage)
  const handlePlaceOrder = async (side) => {
    if (activeChart.kind !== 'OPTION') return;
    setActionLoading(true);
    try {
      const opt = activeChart.optionType === 'PE' ? 'PE' : 'CE';
      if (side === 'BUY') {
        const res = await api.scalpBuy({
          underlying,
          option_type: opt,
          lots,
          sl_price: 0,
          expiry_code: selectedExpiry || undefined,
          strike_offset: 0,
        });
        setScalpState(res);
        addLog(`BUY ${opt} (${tradeMode})`, `${activeChart.symbol} • ${lots}L @ ₹${Number(activeChart.ltp || 0).toFixed(2)}`);
      } else {
        const res = await api.scalpSell({
          underlying,
          option_type: opt,
          lots,
          exit_all: false,
        });
        setScalpState(res);
        addLog(`SELL ${opt} (${tradeMode})`, `${activeChart.symbol} • -${lots}L @ ₹${Number(activeChart.ltp || 0).toFixed(2)}`);
      }
    } catch (e) {
      addLog('ORDER_ERROR', e?.message || `Failed ${side} ${activeChart.symbol}`);
    }
    setActionLoading(false);
  };

  const handleClosePosition = useCallback(async (optType) => {
    setActionLoading(true);
    try {
      const res = await api.scalpSell({
        underlying,
        option_type: optType || (activeChart.optionType === 'PE' ? 'PE' : 'CE'),
        lots: 1,
        exit_all: true,
      });
      setScalpState(res);
      addLog(`EXIT ${optType || 'LEG'} (${tradeMode})`, `${activeChart.symbol} exited @ ₹${Number(activeChart.ltp || 0).toFixed(2)}`);
    } catch (e) {
      addLog('EXIT_ERROR', e?.message || 'Exit failed');
    }
    setActionLoading(false);
  }, [underlying, activeChart.optionType]);

  const handleSetSl = useCallback(async (optType, newSl) => {
    try {
      const res = await api.scalpSetSl({
        underlying,
        option_type: optType,
        sl_price: newSl,
      });
      setScalpState(res);
      addLog(`EXIT ${optType || 'LEG'} (${tradeMode})`, `${activeChart.symbol} exited @ ₹${Number(activeChart.ltp || 0).toFixed(2)}`);
    } catch (e) {
      addLog('EXIT_ERROR', e?.message || 'Exit failed');
    }
  }, [underlying]);

  const positions = [scalpState?.ce_open, scalpState?.pe_open].filter(Boolean);
  const orders = scalpState?.today_trades || [];
  const realizedPnl = Number(scalpState?.pnl_summary?.realized || 0);
  const openMtm = Number(scalpState?.pnl_summary?.unrealized || 0);
  const totalPnl = realizedPnl + openMtm;

  // Sync TV native PositionLine & draggable SL/Target OrderLines for active option
  useEffect(() => {
    const widget = tvWidgetRef.current;
    if (!tvReady || !widget) return;
    let chart;
    try { chart = widget.activeChart(); } catch { return; }
    if (!chart) return;

    const leg = activeChart.optionType === 'PE' ? 'PE' : 'CE';
    const activePos = activeChart.kind === 'OPTION'
      ? (leg === 'PE' ? scalpState?.pe_open : scalpState?.ce_open)
      : null;

    const clearAll = () => {
      [posLineRef, slLineRef, tgtLineRef].forEach((ref) => {
        if (ref.current) {
          try { ref.current.remove(); } catch {}
          ref.current = null;
        }
      });
      slPriceRef.current = null;
      tgtPriceRef.current = null;
      triggeredExitRef.current = null;
    };

    if (!activePos) {
      clearAll();
      return;
    }

    const entryPx = Number(activePos.avg_entry_price ?? activePos.entry_price ?? 0);
    const qty = Number(activePos.quantity || 0);
    if (entryPx <= 0 || qty <= 0) {
      clearAll();
      return;
    }

    const curPx = Number(activeChart.ltp || entryPx);
    const pnl = (curPx - entryPx) * qty;
    const color = pnl >= 0 ? '#10b981' : '#f43f5e';

    const sync = async () => {
      if (!posLineRef.current) {
        const line = await Promise.resolve(chart.createPositionLine());
        posLineRef.current = line;
        line.onClose(() => handleClosePosition(leg));
      }
      posLineRef.current
        .setPrice(entryPx)
        .setQuantity(`${activePos.lots}L`)
        .setText(`${pnl >= 0 ? '+' : '-'}₹${Math.abs(pnl).toFixed(2)}`)
        .setLineColor(color)
        .setBodyBorderColor(color)
        .setBodyTextColor(color)
        .setQuantityBackgroundColor(color);

      // SL OrderLine (10% default, draggable)
      const backendSl = Number(activePos.sl_price || 0);
      if (backendSl > 0) slPriceRef.current = backendSl;
      else if (!slPriceRef.current) slPriceRef.current = Number((entryPx * 0.90).toFixed(2));
      const slPx = slPriceRef.current;

      if (slPx > 0) {
        if (!slLineRef.current) {
          const line = await Promise.resolve(chart.createOrderLine());
          slLineRef.current = line;
          line
            .onMove(() => {
              const newSl = Number(line.getPrice().toFixed(2));
              if (newSl > 0) {
                slPriceRef.current = newSl;
                handleSetSl(leg, newSl);
              }
            })
            .onCancel(() => {
              slPriceRef.current = null;
              try { slLineRef.current.remove(); } catch {}
              slLineRef.current = null;
              handleSetSl(leg, 0);
            });
        }
        slLineRef.current
          .setPrice(slPx)
          .setQuantity('SL')
          .setText(`SL ₹${slPx.toFixed(1)}`)
          .setLineColor('#f43f5e')
          .setBodyBorderColor('#f43f5e')
          .setBodyTextColor('#f43f5e')
          .setQuantityBackgroundColor('#f43f5e');
      }

      // Target OrderLine (20% default, draggable)
      if (!tgtPriceRef.current) tgtPriceRef.current = Number((entryPx * 1.20).toFixed(2));
      const tgtPx = tgtPriceRef.current;
      if (tgtPx > 0) {
        if (!tgtLineRef.current) {
          const line = await Promise.resolve(chart.createOrderLine());
          tgtLineRef.current = line;
          line
            .onMove(() => {
              const newTgt = Number(line.getPrice().toFixed(2));
              if (newTgt > 0) tgtPriceRef.current = newTgt;
            })
            .onCancel(() => {
              tgtPriceRef.current = null;
              try { tgtLineRef.current.remove(); } catch {}
              tgtLineRef.current = null;
            });
        }
        tgtLineRef.current
          .setPrice(tgtPx)
          .setQuantity('TGT')
          .setText(`TGT ₹${tgtPx.toFixed(1)}`)
          .setLineColor('#d97706')
          .setBodyBorderColor('#d97706')
          .setBodyTextColor('#d97706')
          .setQuantityBackgroundColor('#d97706');
      }

      // Auto-execute SL / Target on live tick (only when price actually moves away from entry)
      if (curPx > 0 && curPx !== entryPx && ((slPx > 0 && curPx <= slPx) || (tgtPx > 0 && curPx >= tgtPx))) {
        const key = `${activePos.id || entryPx}_${qty}`;
        if (triggeredExitRef.current !== key) {
          triggeredExitRef.current = key;
          handleClosePosition(leg);
        }
      }
    };
    sync().catch(() => {});
  }, [tvReady, scalpState, activeChart.kind, activeChart.optionType, activeChart.ltp, handleClosePosition, handleSetSl]);

  const activeSpot = spots[underlying]?.ltp || 0;

  return (
    <div className="h-screen overflow-hidden bg-[#0b0e14] text-slate-100 flex flex-col select-none">
      {/* TOP HEADER BAR */}
      <header className="h-12 bg-[#131722] border-b border-slate-800 px-3 flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBack}
            className="flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-xs font-bold text-slate-200 cursor-pointer"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Terminal
          </button>
          <div className="flex items-center gap-2">
            <span className="px-2 py-0.5 rounded bg-rose-600 text-white text-[10px] font-black tracking-wider">NEO</span>
            <span className="text-sm font-black tracking-tight text-white">Trade from charts</span>
          </div>
        </div>

        {/* Clickable Top Index Tickers */}
        <div className="hidden md:flex items-center gap-5 text-xs font-mono">
          {['NIFTY', 'SENSEX', 'BANKNIFTY'].map((idx) => {
            const s = spots[idx] || { ltp: 0, change: 0, pct: 0 };
            const isSel = activeChart.kind === 'INDEX' && activeChart.symbol === idx;
            return (
              <button
                key={idx}
                type="button"
                onClick={() => {
                  if (idx === 'NIFTY' || idx === 'SENSEX') setUnderlying(idx);
                  setActiveChart({ kind: 'INDEX', symbol: idx, strike: 0, optionType: 'INDEX', ltp: s.ltp });
                }}
                className={`px-2.5 py-1 rounded-lg transition cursor-pointer flex items-center gap-2 ${
                  isSel ? 'bg-blue-600/20 border border-blue-500/50 text-white' : 'hover:bg-slate-800 text-slate-300'
                }`}
              >
                <span className="font-black">{idx}</span>
                <span className="font-bold text-white">{s.ltp > 0 ? s.ltp.toFixed(2) : '--'}</span>
                <span className={`text-[11px] ${s.change >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                  {s.change >= 0 ? '+' : ''}{s.change.toFixed(2)} ({s.pct.toFixed(2)}%)
                </span>
              </button>
            );
          })}
        </div>

        {/* Mode & Profit/Loss */}
        <div className="flex items-center gap-3">
          <div className="flex bg-slate-900 p-0.5 rounded-lg border border-slate-700 text-[11px] font-black">
            {['PAPER', 'REAL'].map((m) => (
              <button
                key={m}
                type="button"
                onClick={async () => {
                  setTradeMode(m);
                  try { await api.setStraddleMode(underlying, m); } catch {}
                  addLog('MODE_SWITCH', `Switched ${underlying} to ${m} mode`);
                }}
                className={`px-2.5 py-1 rounded-md cursor-pointer ${
                  tradeMode === m ? (m === 'REAL' ? 'bg-rose-600 text-white' : 'bg-blue-600 text-white') : 'text-slate-400'
                }`}
              >
                {m}
              </button>
            ))}
          </div>
          <div className="text-right font-mono">
            <span className="text-[10px] text-slate-400 block leading-none">Profit/Loss</span>
            <span className={`text-sm font-black ${totalPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
              {totalPnl >= 0 ? '+' : ''}₹{totalPnl.toFixed(2)}
            </span>
          </div>
        </div>
      </header>

      {/* MAIN WORKSPACE */}
      <div className="flex-1 flex overflow-hidden">
        {/* LEFT: CHART TOOLBAR + TRADINGVIEW CHART */}
        <div className="flex-1 flex flex-col min-w-0 bg-[#131722]">
          {/* Sub-toolbar: Symbol, Timeframe, Scalper Mode, Buy/Sell */}
          <div className="h-11 border-b border-slate-800 px-3 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="px-2.5 py-1 rounded bg-slate-800 text-xs font-black font-mono text-white">
                {activeChart.kind === 'OPTION' && activeChart.strike > 0
                  ? `${underlying} ${activeChart.strike} ${activeChart.optionType}${selectedExpiry ? ` (${selectedExpiry})` : ''}`
                  : activeChart.symbol}
              </span>
              <span className="text-xs font-mono font-bold text-emerald-400">
                ₹{Number(activeChart.ltp || 0).toFixed(2)}
              </span>
              <div className="flex items-center gap-0.5 bg-slate-900 p-0.5 rounded-lg border border-slate-800 ml-2">
                {[1, 2, 3, 5, 10, 15].map((tf) => (
                  <button
                    key={tf}
                    type="button"
                    onClick={() => setTimeframe(tf)}
                    className={`px-2 py-0.5 rounded text-[11px] font-bold cursor-pointer ${
                      timeframe === tf ? 'bg-blue-600 text-white' : 'text-slate-400 hover:text-white'
                    }`}
                  >
                    {tf}m
                  </button>
                ))}
              </div>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setScalperMode((v) => !v)}
                className={`px-3 py-1 rounded-lg text-xs font-black border cursor-pointer ${
                  scalperMode ? 'bg-white text-slate-900 border-white' : 'bg-slate-800 text-slate-300 border-slate-700'
                }`}
              >
                Scalper Mode
              </button>
              {scalperMode && (
                <>
                  <div className="flex items-center bg-slate-900 border border-slate-700 rounded-lg px-2 py-0.5 text-xs font-mono">
                    <button type="button" onClick={() => setLots((l) => Math.max(1, l - 1))} className="px-1.5 text-slate-400 hover:text-white cursor-pointer">-</button>
                    <span className="px-2 font-black text-white">{lots}L</span>
                    <button type="button" onClick={() => setLots((l) => l + 1)} className="px-1.5 text-slate-400 hover:text-white cursor-pointer">+</button>
                  </div>
                  <button
                    type="button"
                    onClick={() => handlePlaceOrder('BUY')}
                    className="px-4 py-1 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-black cursor-pointer"
                  >
                    Buy
                  </button>
                  <button
                    type="button"
                    onClick={() => handlePlaceOrder('SELL')}
                    className="px-4 py-1 rounded-lg bg-orange-600 hover:bg-orange-500 text-white text-xs font-black cursor-pointer"
                  >
                    Sell
                  </button>
                </>
              )}
            </div>
          </div>

          {/* TradingView Advanced Chart Container */}
          <div ref={tvContainerRef} className="flex-1 w-full min-h-0" />
        </div>

        {/* RIGHT: OPTION CHAIN / POSITIONS / ORDERS PANEL */}
        {sidebarOpen && (
          <aside className="w-[370px] bg-[#131722] border-l border-slate-800 flex flex-col">
            {rightPanel === 'OC' && (
              <>
                <div className="p-2.5 border-b border-slate-800 flex items-center justify-between gap-2">
                  <select
                    value={underlying}
                    onChange={(e) => setUnderlying(e.target.value)}
                    className="bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1 text-xs font-black text-white"
                  >
                    <option value="NIFTY">NIFTY</option>
                    <option value="SENSEX">SENSEX</option>
                  </select>
                  <select
                    value={selectedExpiry}
                    onChange={(e) => setSelectedExpiry(e.target.value)}
                    className="bg-slate-900 border border-slate-700 rounded-lg px-2 py-1 text-xs font-bold text-slate-200 flex-1"
                  >
                    {expiries.map((ex) => (
                      <option key={ex.expiry_code} value={ex.expiry_code}>{ex.display || ex.expiry_code}</option>
                    ))}
                  </select>
                  <button type="button" onClick={fetchOptionChain} className="p-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 cursor-pointer">
                    <RefreshCw className="w-3.5 h-3.5" />
                  </button>
                </div>

                <div className="px-2.5 py-1.5 border-b border-slate-800 flex items-center gap-1.5 text-[11px] font-bold">
                  {['LTP', 'OI'].map((t) => (
                    <button
                      key={t}
                      type="button"
                      onClick={() => setOcTab(t)}
                      className={`px-2.5 py-0.5 rounded cursor-pointer ${ocTab === t ? 'bg-slate-700 text-white' : 'text-slate-400'}`}
                    >
                      {t}
                    </button>
                  ))}
                </div>

                <div className="grid grid-cols-3 text-[10px] font-bold text-slate-400 px-3 py-1.5 border-b border-slate-800 bg-slate-900/50">
                  <span className="text-sky-400">CALL {ocTab}</span>
                  <span className="text-center">STRIKE</span>
                  <span className="text-right text-amber-400">PUT {ocTab}</span>
                </div>

                <div className="flex-1 overflow-y-auto divide-y divide-slate-800/60 text-xs font-mono">
                  {optionChain.map((row, idx) => {
                    const strike = Number(row.strike);
                    const nextRow = optionChain[idx + 1];
                    const showSpotDivider = activeSpot > 0 && strike <= activeSpot && (!nextRow || Number(nextRow.strike) > activeSpot);
                    const isCeActive = activeChart.kind === 'OPTION' && activeChart.strike === strike && activeChart.optionType === 'CE';
                    const isPeActive = activeChart.kind === 'OPTION' && activeChart.strike === strike && activeChart.optionType === 'PE';

                    return (
                      <React.Fragment key={strike}>
                        <div className="grid grid-cols-3 items-center hover:bg-slate-800/40">
                          <button
                            type="button"
                            onClick={() => setActiveChart({
                              kind: 'OPTION',
                              symbol: row.ce?.trading_symbol || `${underlying}${strike}CE`,
                              strike,
                              optionType: 'CE',
                              ltp: Number(row.ce?.ltp || 0),
                            })}
                            className={`px-3 py-2 text-left cursor-pointer ${isCeActive ? 'bg-blue-600/25 text-blue-300 font-black' : 'text-emerald-400'}`}
                          >
                            {ocTab === 'LTP' ? Number(row.ce?.ltp || 0).toFixed(2) : Number(row.ce?.oi || 0).toLocaleString('en-IN')}
                          </button>
                          <div className="text-center font-black text-slate-200 py-2 bg-slate-900/30">
                            {strike}
                          </div>
                          <button
                            type="button"
                            onClick={() => setActiveChart({
                              kind: 'OPTION',
                              symbol: row.pe?.trading_symbol || `${underlying}${strike}PE`,
                              strike,
                              optionType: 'PE',
                              ltp: Number(row.pe?.ltp || 0),
                            })}
                            className={`px-3 py-2 text-right cursor-pointer ${isPeActive ? 'bg-blue-600/25 text-blue-300 font-black' : 'text-rose-400'}`}
                          >
                            {ocTab === 'LTP' ? Number(row.pe?.ltp || 0).toFixed(2) : Number(row.pe?.oi || 0).toLocaleString('en-IN')}
                          </button>
                        </div>
                        {showSpotDivider && (
                          <div className="px-3 py-1 bg-blue-950/60 border-y border-blue-500/40 text-center text-[11px] font-bold text-blue-300">
                            Spot price {activeSpot.toFixed(2)}
                          </div>
                        )}
                      </React.Fragment>
                    );
                  })}
                </div>
              </>
            )}

            {rightPanel === 'POSITIONS' && (
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                <div className="text-xs font-black text-slate-300 uppercase">Open Positions ({positions.length})</div>
                {positions.length === 0 ? (
                  <div className="text-xs text-slate-500 py-8 text-center">No open positions. Click Buy to trade.</div>
                ) : positions.map((p) => {
                  const entryPx = Number(p.avg_entry_price || 0);
                  const qty = Number(p.quantity || 0);
                  const cur = p.trading_symbol === activeChart.symbol && activeChart.ltp > 0 ? activeChart.ltp : entryPx;
                  const pnl = (cur - entryPx) * qty;
                  return (
                    <div key={p.id} className="p-2.5 rounded-xl bg-slate-900 border border-slate-800 space-y-1 text-xs font-mono">
                      <div className="flex items-center justify-between">
                        <span className="font-black text-white">{p.trading_symbol}</span>
                        <span className={`font-black ${pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {pnl >= 0 ? '+' : ''}₹{pnl.toFixed(2)}
                        </span>
                      </div>
                      <div className="flex items-center justify-between text-[11px] text-slate-400">
                        <span>{p.lots}L ({qty}) @ ₹{entryPx.toFixed(2)} • {p.trade_mode}</span>
                        <button type="button" disabled={actionLoading} onClick={() => handleClosePosition(p.option_type)} className="px-2 py-0.5 rounded bg-rose-600 text-white font-bold cursor-pointer">
                          Exit
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {rightPanel === 'ORDERS' && (
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                <div className="text-xs font-black text-slate-300 uppercase">Order Book ({orders.length})</div>
                {orders.length === 0 ? (
                  <div className="text-xs text-slate-500 py-8 text-center">No orders placed yet.</div>
                ) : orders.map((o, i) => (
                  <div key={`${o.id}-${i}`} className="p-2 rounded-lg bg-slate-900 border border-slate-800 text-[11px] font-mono flex items-center justify-between">
                    <div>
                      <div className="font-bold text-white">{o.trading_symbol}</div>
                      <div className="text-slate-400">{o.lots}L @ ₹{Number(o.exit_price || o.avg_entry_price || 0).toFixed(2)} • {o.trade_mode}</div>
                    </div>
                    <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">{o.status}</span>
                  </div>
                ))}
              </div>
            )}
            {rightPanel === 'LOGS' && (
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                <div className="text-xs font-black text-slate-300 uppercase">Audit &amp; Activity Logs ({logs.length})</div>
                {logs.length === 0 ? (
                  <div className="text-xs text-slate-500 py-8 text-center">No activity logged yet.</div>
                ) : logs.map((l) => (
                  <div key={l.id} className="p-2 rounded-lg bg-slate-900 border border-slate-800 text-[11px] font-mono space-y-0.5">
                    <div className="flex items-center justify-between">
                      <span className="font-black text-blue-400">{l.action}</span>
                      <span className="text-slate-500">{l.time}</span>
                    </div>
                    <div className="text-slate-300">{l.detail}</div>
                  </div>
                ))}
              </div>
            )}
          </aside>
        )}

        {/* RIGHTMOST ICON RAIL */}
        <div className="w-14 bg-[#0b0e14] border-l border-slate-800 flex flex-col items-center py-3 gap-4">
          <button
            type="button"
            onClick={() => setSidebarOpen((v) => !v)}
            className="p-2 rounded-lg bg-slate-800/70 hover:bg-slate-700 text-slate-300 cursor-pointer"
            title="Toggle Sidebar"
          >
            {sidebarOpen ? <ChevronRight className="w-4 h-4" /> : <ChevronLeft className="w-4 h-4" />}
          </button>
          {[
            { id: 'OC', label: 'Option Chain', icon: Layers },
            { id: 'ORDERS', label: 'Orders', icon: ListOrdered },
            { id: 'POSITIONS', label: 'Positions', icon: Briefcase },
            { id: 'LOGS', label: 'Logs', icon: FileText },
          ].map((item) => {
            const Icon = item.icon;
            const active = sidebarOpen && rightPanel === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => { setRightPanel(item.id); setSidebarOpen(true); }}
                className={`flex flex-col items-center gap-1 text-[9px] font-bold cursor-pointer ${
                  active ? 'text-blue-400' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                <Icon className="w-4 h-4" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
