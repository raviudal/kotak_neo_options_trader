import React, { useState, useEffect, useRef, useMemo } from 'react';
import {
  createChart,
  CandlestickSeries,
  LineSeries,
  HistogramSeries,
  BaselineSeries,
  createSeriesMarkers,
  LineStyle,
  CrosshairMode
} from 'lightweight-charts';
import {
  ArrowLeft, RefreshCw, Calendar, Activity, Clock, Crosshair, Info,
  BarChart2, Eye, EyeOff, Play, Square, Zap, Hand, TrendingUp,
  TrendingDown, CheckCircle2, AlertTriangle, FileText, ListOrdered, LogOut,
  Shield, BookOpen, Download, X, Volume2, VolumeX, Trophy, Timer, Lock, Sliders, Columns3, Sun, Moon
} from 'lucide-react';
import { api } from '../services/api';
import OptionLegChartPanel from './OptionLegChartPanel';
import TradingViewSplitOptionChart from './TradingViewSplitOptionChart';

const TIMEFRAMES = [1, 2, 3, 5, 10];
const STRIKE_OFFSETS_NIFTY = [0, 50, 100, 150, 200, 250, 300, 350, 400, 450, 500];
const STRIKE_OFFSETS_SENSEX = [0, 100, 200, 300, 400, 500];

// Web Audio API synthesizer for clean non-blocking Entry / Exit alert chimes
let _sharedAudioCtx = null;
const getAudioCtx = () => {
  if (typeof window === 'undefined') return null;
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  if (!_sharedAudioCtx) {
    _sharedAudioCtx = new AudioCtx();
  }
  if (_sharedAudioCtx.state === 'suspended') {
    _sharedAudioCtx.resume().catch(() => {});
  }
  return _sharedAudioCtx;
};

const playTradeSound = (kind = 'ENTRY') => {
  try {
    const ctx = getAudioCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const notes = kind === 'EXIT'
      ? [
          { freq: 783.99, start: 0.0, dur: 0.13, type: 'sine', gain: 0.14 },
          { freq: 523.25, start: 0.12, dur: 0.22, type: 'sine', gain: 0.16 }
        ]
      : [
          { freq: 523.25, start: 0.0, dur: 0.11, type: 'triangle', gain: 0.14 },
          { freq: 659.25, start: 0.11, dur: 0.18, type: 'triangle', gain: 0.16 },
          { freq: 783.99, start: 0.23, dur: 0.20, type: 'triangle', gain: 0.14 }
        ];
    for (const n of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = n.type;
      osc.frequency.setValueAtTime(n.freq, now + n.start);
      gain.gain.setValueAtTime(0.001, now + n.start);
      gain.gain.exponentialRampToValueAtTime(n.gain, now + n.start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + n.start + n.dur);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + n.start);
      osc.stop(now + n.start + n.dur + 0.02);
    }
  } catch (err) {
    console.warn('Audio chime skipped:', err?.message || err);
  }
};

const getIstClockInfo = (timeframeMins = 1) => {
  const istNow = new Date(Date.now() + 19800000);
  const dow = istNow.getUTCDay(); // 0=Sun .. 6=Sat
  const isWeekday = dow >= 1 && dow <= 5;
  const secOfDay = istNow.getUTCHours() * 3600 + istNow.getUTCMinutes() * 60 + istNow.getUTCSeconds();
  const openSec = 9 * 3600 + 15 * 60;
  const lock0916Sec = 9 * 3600 + 16 * 60;
  const closeSec = 15 * 3600 + 30 * 60;

  let candleRemSec = null;
  let wait0916RemSec = null;
  if (isWeekday && secOfDay < lock0916Sec) {
    wait0916RemSec = lock0916Sec - secOfDay;
  }
  if (isWeekday && secOfDay >= openSec && secOfDay < closeSec) {
    const tfSec = Math.max(1, timeframeMins) * 60;
    const elapsed = secOfDay - openSec;
    candleRemSec = tfSec - (elapsed % tfSec);
  }
  return { isWeekday, secOfDay, candleRemSec, wait0916RemSec };
};

const formatMmSs = (totalSec) => {
  if (totalSec === null || totalSec === undefined || totalSec < 0) return '--:--';
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) {
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
};

const formatIstTime = (unixSec, withDate = true) => {
  if (!unixSec) return '';
  try {
    const d = new Date(unixSec * 1000);
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: 'Asia/Kolkata',
      ...(withDate ? { day: '2-digit', month: 'short' } : {}),
      hour: '2-digit',
      minute: '2-digit',
      hour12: false
    }).format(d);
  } catch {
    return String(unixSec);
  }
};

const DECISION_BADGES = {
  ENTER_SELL: 'bg-rose-100 text-rose-800 border-rose-300',
  EXIT_SELL: 'bg-blue-100 text-blue-800 border-blue-300',
  HOLD_SHORT: 'bg-emerald-100 text-emerald-800 border-emerald-300',
  WAIT_BELOW: 'bg-amber-100 text-amber-800 border-amber-300',
  WARN_ABOVE: 'bg-orange-100 text-orange-800 border-orange-300',
  STAY_FLAT: 'bg-slate-100 text-slate-700 border-slate-300',
  MANUAL_SELL: 'bg-rose-100 text-rose-800 border-rose-300',
  MANUAL_BUY: 'bg-emerald-100 text-emerald-800 border-emerald-300',
  MANUAL_EXIT: 'bg-blue-100 text-blue-800 border-blue-300',
  ALGO_STARTED: 'bg-purple-100 text-purple-800 border-purple-300',
  INTRA_SQOFF: 'bg-amber-100 text-amber-900 border-amber-300',
  EOD_CUTOFF: 'bg-slate-200 text-slate-700 border-slate-300',
  REAL_BLOCKED: 'bg-rose-200 text-rose-900 border-rose-400',
  MANUAL_WATCH: 'bg-slate-100 text-slate-600 border-slate-200',
  MANUAL_HOLD: 'bg-indigo-100 text-indigo-700 border-indigo-200'
};

export default function StraddleAlgoPage({
  onBack,
  niftyData,
  sensexData,
  wsConnected,
  straddleLive = null,
  ltpCache = {},
  darkMode = false,
  onToggleDarkMode
}) {
  const [underlying, setUnderlying] = useState('NIFTY'); // 'NIFTY' | 'SENSEX'
  const [timeframe, setTimeframe] = useState(1);        // 1, 2, 3, 5, 10 (min)
  const [expiries, setExpiries] = useState([]);
  const [selectedExpiry, setSelectedExpiry] = useState('');
  const [selectedOffset, setSelectedOffset] = useState(0); // 0 = ATM Straddle, 50..500 = OTM Strangle

  const [chartData, setChartData] = useState(null);
  const [algoState, setAlgoState] = useState(null);
  const [algo920State, setAlgo920State] = useState(null);
  const [scalpState, setScalpState] = useState(null);
  const [scalpTab, setScalpTab] = useState('TODAY'); // 'TODAY' | 'HISTORY'
  const [scalpHistory, setScalpHistory] = useState(null);
  const [sideBySide, setSideBySide] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [error, setError] = useState('');
  const [algoMessage, setAlgoMessage] = useState('');
  const [lastUpdated, setLastUpdated] = useState(null);

  // Right-side panel state
  const [rightTab, setRightTab] = useState('LOGS'); // 'LOGS' | 'TRADES' | 'AUDIT'
  const [tradesScope, setTradesScope] = useState('ALL'); // 'ALL' (Combined Day) | 'SELECTED'
  const [auditFilterMode, setAuditFilterMode] = useState('ALL'); // 'ALL' | 'REAL' | 'PAPER'
  const [lotsInput, setLotsInput] = useState(1);
  const [showRulesModal, setShowRulesModal] = useState(false);
  const [confirmRealModal, setConfirmRealModal] = useState(false);

  // Sound Alerts toggle & trade transition tracking
  const [soundEnabled, setSoundEnabled] = useState(() => {
    try {
      return localStorage.getItem('straddle_sound_enabled') !== 'false';
    } catch {
      return true;
    }
  });
  const soundEnabledRef = useRef(soundEnabled);
  useEffect(() => {
    soundEnabledRef.current = soundEnabled;
    try {
      localStorage.setItem('straddle_sound_enabled', soundEnabled ? 'true' : 'false');
    } catch {}
  }, [soundEnabled]);
  const prevTradeStatesRef = useRef(null);

  // 1-second Candle Close Countdown & 09:16 Wait Clock
  const [istClock, setIstClock] = useState(() => getIstClockInfo(1));

  // Past Performance P&L Modal state
  const [showPastPnlModal, setShowPastPnlModal] = useState(false);
  const [pastPnlTab, setPastPnlTab] = useState('DAILY'); // 'DAILY' | 'TRADES'
  const [pastPnlDays, setPastPnlDays] = useState(30);
  const [pastPnlUnd, setPastPnlUnd] = useState('');
  const [pastPnlData, setPastPnlData] = useState(null);
  const [pastPnlLoading, setPastPnlLoading] = useState(false);

  // Layer visibility toggles
  const [showPrevVwap, setShowPrevVwap] = useState(true);
  const [showCurrVwap, setShowCurrVwap] = useState(true);
  const [showVolume, setShowVolume] = useState(true);
  const [showTradeMarkers, setShowTradeMarkers] = useState(true);

  // Crosshair hover bar readout
  const [hoveredBar, setHoveredBar] = useState(null);
  const [hoveredPnlPoint, setHoveredPnlPoint] = useState(null);
  const [livePnlExtremes, setLivePnlExtremes] = useState(null);

  // Lightweight-Charts DOM & series refs (Main Straddle Chart)
  const chartContainerRef = useRef(null);
  const chartInstanceRef = useRef(null);
  const candleSeriesRef = useRef(null);
  const prevVwapSeriesRef = useRef(null);
  const currVwapSeriesRef = useRef(null);
  const volumeSeriesRef = useRef(null);
  const markersPluginRef = useRef(null);
  const straddle920LinesRef = useRef([]);
  const barLookupRef = useRef({});
  const shouldFitContentRef = useRef(true);
  const lastCandleBucketRef = useRef(null);
  const lastWsSigRef = useRef('');
  const lastRolloverBucketRef = useRef(0);
  const liveTickCandleRef = useRef(null);
  const reqSeqRef = useRef(0);
  const [liveTickCandle, setLiveTickCandle] = useState(null);

  // Lightweight-Charts DOM & series refs (Intraday P&L Trend Chart)
  const pnlChartContainerRef = useRef(null);
  const pnlChartInstanceRef = useRef(null);
  const pnlBaselineSeriesRef = useRef(null);
  const pnl920SeriesRef = useRef(null);
  const pnlMarkersPluginRef = useRef(null);
  const pnlPriceLinesRef = useRef([]);
  const pnlLookupRef = useRef({});
  const lastPnlPointRef = useRef(null);

  // 1. Load expiries whenever underlying switches
  useEffect(() => {
    let active = true;
    const savedCfg = algoState?.configs?.[underlying];
    if (savedCfg && savedCfg.strike_offset !== undefined && savedCfg.strike_offset !== null) {
      setSelectedOffset(Number(savedCfg.strike_offset) || 0);
    }
    api.getExpiries(underlying)
      .then((list) => {
        if (!active) return;
        if (Array.isArray(list) && list.length > 0) {
          setExpiries(list);
          const cfgExp = (savedCfg?.expiry_code || '').trim();
          const matched = cfgExp ? list.find((e) => e.code.toUpperCase() === cfgExp.toUpperCase()) : null;
          setSelectedExpiry(matched ? matched.code : list[0].code);
        } else {
          setExpiries([]);
          setSelectedExpiry('');
        }
      })
      .catch((err) => console.error('Failed to load expiries:', err));
    return () => { active = false; };
  }, [underlying]);

  // 2. Fetch Straddle chart data + Algo state together
  const loadStraddleData = async (isBackground = false, overrideExp = null, overrideOffset = null) => {
    const reqSeq = ++reqSeqRef.current;
    if (!isBackground) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    if (!isBackground) setError('');
    const effExp = overrideExp !== null ? overrideExp : selectedExpiry;
    const effOff = overrideOffset !== null ? overrideOffset : selectedOffset;
    try {
      const [cRes, sRes, s920Res, scpRes] = await Promise.all([
        api.getStraddleAlgoChart(underlying, timeframe, effExp, effOff),
        api.getStraddleAlgoState(underlying),
        api.getStraddle920State(underlying).catch(() => null),
        api.getScalpState(underlying).catch(() => null)
      ]);
      if (reqSeq !== reqSeqRef.current) return;
      if (s920Res && s920Res.status === 'success') setAlgo920State(s920Res);
      if (scpRes && scpRes.status === 'success') setScalpState(scpRes);
      if (cRes && (cRes.status === 'success' || cRes.status === 'waiting') && Array.isArray(cRes.candles)) {
        setChartData(cRes);
        setLastUpdated(new Date().toLocaleTimeString('en-IN', { hour12: true }));
      } else if (!isBackground) {
        setError(cRes?.message || 'Unable to load straddle chart data.');
      }
      if (sRes && sRes.status === 'success') {
        setAlgoState(sRes);
        const uCfg = sRes.configs?.[underlying];
        if (!isBackground && uCfg) {
          if (uCfg.lots) setLotsInput(uCfg.lots);
          if (uCfg.strike_offset !== undefined && uCfg.strike_offset !== null && overrideOffset === null) {
            setSelectedOffset(Number(uCfg.strike_offset) || 0);
          }
          if (uCfg.expiry_code && overrideExp === null) {
            setSelectedExpiry(uCfg.expiry_code);
          }
        }
      }
    } catch (e) {
      if (reqSeq === reqSeqRef.current && !isBackground) setError(e.message || 'Failed to fetch straddle data.');
    } finally {
      if (reqSeq === reqSeqRef.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  };

  useEffect(() => {
    shouldFitContentRef.current = true;
    lastCandleBucketRef.current = null;
    lastRolloverBucketRef.current = 0;
    liveTickCandleRef.current = null;
    setHoveredBar(null);
    setLiveTickCandle(null);
    loadStraddleData(false);
  }, [underlying, timeframe, selectedExpiry, selectedOffset]);

  // Real-time WebSocket Live Stream Update (No polling interval)
  useEffect(() => {
    const wsObj = straddleLive?.[underlying];
    if (!wsObj) return;

    // 1. Trigger event-driven refresh ONLY when a new 1m candle log or trade execution arrives via WS
    const sig = `${wsObj.last_log_id || 0}-${wsObj.last_trade_id || 0}-${wsObj.config?.position_status || ''}`;
    if (lastWsSigRef.current && lastWsSigRef.current !== sig) {
      api.getStraddleAlgoState(underlying)
        .then((sRes) => {
          if (sRes && sRes.status === 'success') {
            setAlgoState(sRes);
          }
        })
        .catch(() => {});
    }
    lastWsSigRef.current = sig;

    // 2. Patch algoState live config & PnL seamlessly on every WS tick
    if (wsObj.config || wsObj.pnl) {
      setAlgoState((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          configs: {
            ...prev.configs,
            ...(straddleLive?.NIFTY?.config ? { NIFTY: straddleLive.NIFTY.config } : {}),
            ...(straddleLive?.SENSEX?.config ? { SENSEX: straddleLive.SENSEX.config } : {})
          },
          pnl_summary: {
            ...prev.pnl_summary,
            ...(straddleLive?.NIFTY?.pnl ? { NIFTY: { ...(prev.pnl_summary?.NIFTY || {}), ...straddleLive.NIFTY.pnl } } : {}),
            ...(straddleLive?.SENSEX?.pnl ? { SENSEX: { ...(prev.pnl_summary?.SENSEX || {}), ...straddleLive.SENSEX.pnl } } : {}),
            ...(straddleLive?.COMBINED ? { COMBINED: { ...(prev.pnl_summary?.COMBINED || {}), ...straddleLive.COMBINED } } : {})
          }
        };
      });
    }

    // 3. Real-time chart series .update() directly from WebSocket live_bar
    const liveBar = wsObj.live_bar;
    if (!liveBar || !candleSeriesRef.current || !lastCandleBucketRef.current) return;
    if (chartData && chartData.underlying !== underlying) return;
    if (wsObj.underlying && wsObj.underlying !== underlying) return;

    // Compute exact IST 09:15-aligned bucket timestamp for active chart timeframe
    const istSec = liveBar.time + 19800;
    const dayStartIst = Math.floor(istSec / 86400) * 86400;
    const open0915Ist = dayStartIst + 9 * 3600 + 15 * 60;
    const minsSinceOpen = Math.max(0, Math.floor((istSec - open0915Ist) / 60));
    const bucketMins = Math.floor(minsSinceOpen / timeframe) * timeframe;
    const bucketTime = (open0915Ist + bucketMins * 60) - 19800;

    const prevLast = lastCandleBucketRef.current;
    let updatedCandle = null;

    if (bucketTime === prevLast.time) {
      updatedCandle = {
        ...prevLast,
        high: Math.max(prevLast.high, liveBar.high, liveBar.close),
        low: Math.min(prevLast.low, liveBar.low, liveBar.close),
        close: liveBar.close,
        volume: Math.max(prevLast.volume || 0, liveBar.volume || 0),
        ist_time: formatIstTime(bucketTime, true),
        curr_day_vwap: wsObj.curr_day_vwap ?? prevLast.curr_day_vwap,
        prev_day_vwap: wsObj.prev_day_vwap ?? prevLast.prev_day_vwap
      };
    } else if (bucketTime > prevLast.time) {
      // New candle bucket opened cleanly
      updatedCandle = {
        time: bucketTime,
        open: liveBar.open,
        high: liveBar.high,
        low: liveBar.low,
        close: liveBar.close,
        volume: liveBar.volume || 1,
        ist_time: formatIstTime(bucketTime, true),
        curr_day_vwap: wsObj.curr_day_vwap ?? prevLast.curr_day_vwap,
        prev_day_vwap: wsObj.prev_day_vwap ?? prevLast.prev_day_vwap
      };
      // Sync finalized previous closed bar cleanly in background once on bucket rollover
      if (lastRolloverBucketRef.current !== bucketTime) {
        lastRolloverBucketRef.current = bucketTime;
        loadStraddleData(true);
      }
    }

    if (updatedCandle && updatedCandle.time >= prevLast.time) {
      lastCandleBucketRef.current = updatedCandle;
      liveTickCandleRef.current = { underlying, candle: updatedCandle };
      barLookupRef.current[updatedCandle.time] = updatedCandle;
      setLiveTickCandle(updatedCandle);
      setLastUpdated(new Date().toLocaleTimeString('en-IN', { hour12: true }));

      try {
        candleSeriesRef.current.update({
          time: updatedCandle.time,
          open: updatedCandle.open,
          high: updatedCandle.high,
          low: updatedCandle.low,
          close: updatedCandle.close
        });
        if (showPrevVwap && prevVwapSeriesRef.current && updatedCandle.prev_day_vwap != null) {
          prevVwapSeriesRef.current.update({ time: updatedCandle.time, value: updatedCandle.prev_day_vwap });
        }
        if (showCurrVwap && currVwapSeriesRef.current && updatedCandle.curr_day_vwap != null) {
          currVwapSeriesRef.current.update({ time: updatedCandle.time, value: updatedCandle.curr_day_vwap });
        }
        if (showVolume && volumeSeriesRef.current) {
          volumeSeriesRef.current.update({
            time: updatedCandle.time,
            value: updatedCandle.volume,
            color: updatedCandle.close >= updatedCandle.open ? 'rgba(16, 185, 129, 0.25)' : 'rgba(239, 68, 68, 0.25)'
          });
        }
      } catch (wsChartErr) {
        console.warn('Live WS chart update skipped:', wsChartErr?.message || wsChartErr);
      }
    }

    // 4. Real-time Intraday P&L Trend update on every WS tick
    if (pnlBaselineSeriesRef.current && wsObj.pnl && lastPnlPointRef.current) {
      const curMinTs = Math.floor(liveBar.time / 60) * 60;
      const liveTotalPnl = Number(wsObj.pnl.total ?? 0);
      const liveRealized = Number(wsObj.pnl.realized ?? 0);
      const liveUnrealized = Number(wsObj.pnl.unrealized ?? 0);
      if (curMinTs >= lastPnlPointRef.current.time) {
        const nextPnlPt = {
          time: curMinTs,
          ist_time: formatIstTime(curMinTs, true),
          pnl: liveTotalPnl,
          realized: liveRealized,
          unrealized: liveUnrealized,
        };
        lastPnlPointRef.current = nextPnlPt;
        pnlLookupRef.current[curMinTs] = nextPnlPt;
        try {
          pnlBaselineSeriesRef.current.update({ time: curMinTs, value: liveTotalPnl });
        } catch {}
        setLivePnlExtremes((prev) => {
          if (!prev) return prev;
          const next = { ...prev, current_pnl: liveTotalPnl };
          if (liveTotalPnl > prev.peak_pnl) {
            next.peak_pnl = liveTotalPnl;
            next.peak_time_ist = nextPnlPt.ist_time;
          }
          if (liveTotalPnl < prev.bottom_pnl) {
            next.bottom_pnl = liveTotalPnl;
            next.bottom_time_ist = nextPnlPt.ist_time;
          }
          return next;
        });
      }
    }
  }, [straddleLive, underlying, timeframe, showPrevVwap, showCurrVwap, showVolume]);

  // 3. Initialize TradingView Lightweight Chart once
  useEffect(() => {
    const container = chartContainerRef.current;
    if (!container) return;

    const chart = createChart(container, {
      width: container.clientWidth || 720,
      height: 490,
      layout: {
        background: { color: '#ffffff' },
        textColor: '#334155',
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
        fontSize: 11
      },
      grid: {
        vertLines: { color: '#f1f5f9' },
        horzLines: { color: '#f1f5f9' }
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: '#94a3b8', width: 1, style: LineStyle.Dashed, labelBackgroundColor: '#1e293b' },
        horzLine: { color: '#94a3b8', width: 1, style: LineStyle.Dashed, labelBackgroundColor: '#1e293b' }
      },
      localization: {
        timeFormatter: (time) => formatIstTime(time, true)
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#cbd5e1',
        rightOffset: 6,
        barSpacing: 6,
        tickMarkFormatter: (time) => formatIstTime(time, false)
      },
      rightPriceScale: {
        borderColor: '#cbd5e1',
        scaleMargins: { top: 0.1, bottom: 0.18 }
      }
    });

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#10b981',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#10b981',
      wickDownColor: '#ef4444',
      priceFormat: { type: 'price', precision: 2, minMove: 0.05 }
    });

    const prevVwapSeries = chart.addSeries(LineSeries, {
      color: '#f59e0b',
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      title: 'Prev VWAP',
      priceLineVisible: false,
      lastValueVisible: true
    });

    const currVwapSeries = chart.addSeries(LineSeries, {
      color: '#7c3aed',
      lineWidth: 2.5,
      lineStyle: LineStyle.Solid,
      title: 'Today VWAP',
      priceLineVisible: false,
      lastValueVisible: true
    });

    const volumeSeries = chart.addSeries(HistogramSeries, {
      color: '#cbd5e1',
      priceFormat: { type: 'volume' },
      priceScaleId: ''
    });
    volumeSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.84, bottom: 0 }
    });

    const markersPlugin = createSeriesMarkers(candleSeries, []);

    chart.subscribeCrosshairMove((param) => {
      if (!param || !param.time) {
        setHoveredBar(null);
        return;
      }
      const match = barLookupRef.current[param.time];
      setHoveredBar(match || null);
    });

    chartInstanceRef.current = chart;
    candleSeriesRef.current = candleSeries;
    prevVwapSeriesRef.current = prevVwapSeries;
    currVwapSeriesRef.current = currVwapSeries;
    volumeSeriesRef.current = volumeSeries;
    markersPluginRef.current = markersPlugin;

    const resizeObserver = new ResizeObserver((entries) => {
      if (!entries.length || !chartInstanceRef.current) return;
      const { width } = entries[0].contentRect;
      if (width > 0) {
        chartInstanceRef.current.applyOptions({ width });
      }
    });
    resizeObserver.observe(container);

    return () => {
      resizeObserver.disconnect();
      chart.remove();
      chartInstanceRef.current = null;
    };
  }, []);

  // 3b. Initialize Intraday P&L Trend Chart (starting from 09:15 morning open)
  useEffect(() => {
    const container = pnlChartContainerRef.current;
    if (!container) return;

    const pnlChart = createChart(container, {
      width: container.clientWidth || 720,
      height: 220,
      layout: {
        background: { color: '#ffffff' },
        textColor: '#334155',
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
        fontSize: 11
      },
      grid: {
        vertLines: { color: '#f1f5f9' },
        horzLines: { color: '#f1f5f9' }
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: '#94a3b8', width: 1, style: LineStyle.Dashed, labelBackgroundColor: '#1e293b' },
        horzLine: { color: '#94a3b8', width: 1, style: LineStyle.Dashed, labelBackgroundColor: '#1e293b' }
      },
      localization: {
        timeFormatter: (time) => formatIstTime(time, true)
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#cbd5e1',
        rightOffset: 6,
        barSpacing: 6,
        tickMarkFormatter: (time) => formatIstTime(time, false)
      },
      rightPriceScale: {
        borderColor: '#cbd5e1',
        scaleMargins: { top: 0.16, bottom: 0.16 }
      }
    });

    const baselineSeries = pnlChart.addSeries(BaselineSeries, {
      baseValue: { type: 'price', price: 0 },
      topLineColor: '#059669',
      topFillColor1: 'rgba(16, 185, 129, 0.28)',
      topFillColor2: 'rgba(16, 185, 129, 0.03)',
      bottomLineColor: '#e11d48',
      bottomFillColor1: 'rgba(244, 63, 94, 0.03)',
      bottomFillColor2: 'rgba(244, 63, 94, 0.28)',
      lineWidth: 2.2,
      priceFormat: { type: 'price', precision: 2, minMove: 0.5 }
    });

    const pnlMarkers = createSeriesMarkers(baselineSeries, []);

    const pnl920Series = pnlChart.addSeries(LineSeries, {
      color: '#6366f1',
      lineWidth: 2,
      priceLineVisible: false,
      lastValueVisible: true,
      title: '9:20 P&L',
      priceFormat: { type: 'price', precision: 2, minMove: 0.5 }
    });

    pnlChart.subscribeCrosshairMove((param) => {
      if (!param || !param.time) {
        setHoveredPnlPoint(null);
        return;
      }
      const match = pnlLookupRef.current[param.time];
      setHoveredPnlPoint(match || null);
    });

    pnlChartInstanceRef.current = pnlChart;
    pnlBaselineSeriesRef.current = baselineSeries;
    pnl920SeriesRef.current = pnl920Series;
    pnlMarkersPluginRef.current = pnlMarkers;

    const resizeObserver = new ResizeObserver((entries) => {
      if (!entries.length || !pnlChartInstanceRef.current) return;
      const { width } = entries[0].contentRect;
      if (width > 0) {
        pnlChartInstanceRef.current.applyOptions({ width });
      }
    });
    resizeObserver.observe(container);

    return () => {
      resizeObserver.disconnect();
      pnlChart.remove();
      pnlChartInstanceRef.current = null;
      pnlBaselineSeriesRef.current = null;
      pnlMarkersPluginRef.current = null;
      pnlPriceLinesRef.current = [];
    };
  }, []);

  // Sync Main Straddle Chart & P&L Trend Chart theme with darkMode
  useEffect(() => {
    const themeOpts = {
      layout: {
        background: { color: darkMode ? '#0f172a' : '#ffffff' },
        textColor: darkMode ? '#cbd5e1' : '#334155'
      },
      grid: {
        vertLines: { color: darkMode ? '#1e293b' : '#f1f5f9' },
        horzLines: { color: darkMode ? '#1e293b' : '#f1f5f9' }
      },
      timeScale: { borderColor: darkMode ? '#334155' : '#cbd5e1' },
      rightPriceScale: { borderColor: darkMode ? '#334155' : '#cbd5e1' }
    };
    if (chartInstanceRef.current) chartInstanceRef.current.applyOptions(themeOpts);
    if (pnlChartInstanceRef.current) pnlChartInstanceRef.current.applyOptions(themeOpts);
  }, [darkMode]);

  // Active trades list (from live algoState if matching current underlying, else chartData.trades)
  const displayedTrades = useMemo(() => {
    if (algoState && algoState.selected_underlying === underlying && Array.isArray(algoState.trades)) {
      return algoState.trades;
    }
    return Array.isArray(chartData?.trades) ? chartData.trades : [];
  }, [algoState, chartData, underlying]);

  // 4. Push updated candles & VWAPs into Lightweight Charts (preserve newer live WS bar)
  useEffect(() => {
    if (!chartData || chartData.underlying !== underlying || !Array.isArray(chartData.candles) || !candleSeriesRef.current) return;

    const candles = chartData.candles.map((c) => ({ ...c }));
    const liveWrap = liveTickCandleRef.current;
    const liveCur = liveWrap?.underlying === chartData.underlying ? liveWrap.candle : null;
    if (candles.length > 0 && liveCur) {
      const last = candles[candles.length - 1];
      if (liveCur.time === last.time) {
        candles[candles.length - 1] = {
          ...last,
          high: Math.max(last.high, liveCur.high),
          low: Math.min(last.low, liveCur.low),
          close: liveCur.close,
          volume: Math.max(last.volume || 0, liveCur.volume || 0),
          curr_day_vwap: liveCur.curr_day_vwap ?? last.curr_day_vwap,
          prev_day_vwap: liveCur.prev_day_vwap ?? last.prev_day_vwap
        };
      } else if (liveCur.time > last.time) {
        candles.push({ ...liveCur });
      }
    }

    const lookup = {};
    const candlePoints = [];
    const prevVwapPoints = [];
    const currVwapPoints = [];
    const volPoints = [];

    for (const c of candles) {
      lookup[c.time] = c;
      candlePoints.push({
        time: c.time,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close
      });

      if (showPrevVwap && c.prev_day_vwap !== null && c.prev_day_vwap !== undefined) {
        prevVwapPoints.push({ time: c.time, value: c.prev_day_vwap });
      }
      if (showCurrVwap && c.curr_day_vwap !== null && c.curr_day_vwap !== undefined) {
        currVwapPoints.push({ time: c.time, value: c.curr_day_vwap });
      }
      if (showVolume) {
        const isUp = c.close >= c.open;
        volPoints.push({
          time: c.time,
          value: c.volume,
          color: isUp ? 'rgba(16, 185, 129, 0.25)' : 'rgba(239, 68, 68, 0.25)'
        });
      }
    }

    barLookupRef.current = lookup;
    if (candles.length > 0) {
      lastCandleBucketRef.current = candles[candles.length - 1];
    } else {
      lastCandleBucketRef.current = null;
    }

    candleSeriesRef.current.setData(candlePoints);
    prevVwapSeriesRef.current.setData(showPrevVwap ? prevVwapPoints : []);
    currVwapSeriesRef.current.setData(showCurrVwap ? currVwapPoints : []);
    volumeSeriesRef.current.setData(showVolume ? volPoints : []);

    if (shouldFitContentRef.current && chartInstanceRef.current) {
      chartInstanceRef.current.timeScale().fitContent();
      shouldFitContentRef.current = false;
    }
  }, [chartData, showPrevVwap, showCurrVwap, showVolume]);

  // 4b. Update session & entry/exit markers independently without resetting candle series
  useEffect(() => {
    if (!chartData || !Array.isArray(chartData.candles) || !markersPluginRef.current) return;

    const candles = chartData.candles;
    const markers = [];
    let markedPrevStart = false;
    let markedCurrStart = false;

    for (const c of candles) {
      if (!markedPrevStart && c.session === 'PREV') {
        markedPrevStart = true;
        markers.push({
          time: c.time,
          position: 'aboveBar',
          color: '#f59e0b',
          shape: 'circle',
          text: `Prev Open`
        });
      }
      if (!markedCurrStart && c.session === 'CURR') {
        markedCurrStart = true;
        markers.push({
          time: c.time,
          position: 'aboveBar',
          color: '#7c3aed',
          shape: 'circle',
          text: `09:15 ATM ${chartData.atm_strike}`
        });
      }
    }

    const snapToCandleTime = (ts) => {
      if (!candles.length || !ts) return null;
      let matchTime = null;
      for (const c of candles) {
        if (c.time <= ts) {
          matchTime = c.time;
        } else {
          break;
        }
      }
      return matchTime;
    };

    if (showTradeMarkers && displayedTrades.length > 0) {
      for (const t of displayedTrades) {
        const entryBucket = snapToCandleTime(t.entry_ts);
        if (entryBucket) {
          const isSell = t.side === 'SELL';
          markers.push({
            time: entryBucket,
            position: isSell ? 'aboveBar' : 'belowBar',
            color: isSell ? '#e11d48' : '#059669',
            shape: isSell ? 'arrowDown' : 'arrowUp',
            text: `${t.mode === 'MANUAL' ? 'MAN ' : ''}${t.side} @ ₹${Number(t.entry_straddle_price).toFixed(1)}`
          });
        }
        if (t.status === 'CLOSED' && t.exit_ts) {
          const exitBucket = snapToCandleTime(t.exit_ts);
          if (exitBucket) {
            const isShort = t.side === 'SELL';
            const pnlNum = Number(t.realized_pnl || 0);
            const pnlTxt = `${pnlNum >= 0 ? '+' : ''}₹${Math.round(pnlNum)}`;
            markers.push({
              time: exitBucket,
              position: isShort ? 'belowBar' : 'aboveBar',
              color: '#2563eb',
              shape: isShort ? 'arrowUp' : 'arrowDown',
              text: `EXIT @ ₹${Number(t.exit_straddle_price).toFixed(1)} (${pnlTxt})`
            });
          }
        }
      }

      // 9:20 Straddle Algo Entry & Exit arrows on the same Straddle Chart
      for (const t920 of algo920State?.trades || []) {
        const enB = snapToCandleTime(t920.entry_ts);
        if (enB) {
          markers.push({
            time: enB,
            position: 'aboveBar',
            color: '#6366f1',
            shape: 'arrowDown',
            text: `9:20${t920.is_reentry ? ' RE' : ''} SELL @ ₹${Number(t920.entry_straddle_price).toFixed(1)}`
          });
        }
        if (t920.status === 'CLOSED' && t920.exit_ts) {
          const exB = snapToCandleTime(t920.exit_ts);
          if (exB) {
            const p920 = Number(t920.realized_pnl || 0);
            markers.push({
              time: exB,
              position: 'belowBar',
              color: '#0ea5e9',
              shape: 'arrowUp',
              text: `9:20 EXIT @ ₹${Number(t920.exit_straddle_price).toFixed(1)} (${p920 >= 0 ? '+' : ''}₹${Math.round(p920)})`
            });
          }
        }
      }
    }

    markers.sort((a, b) => a.time - b.time);
    markersPluginRef.current.setMarkers(markers);
  }, [chartData, displayedTrades, algo920State, showTradeMarkers]);

  // 4b-bis. Plot 9:20 Straddle Algo Entry & 20% Stop-Loss levels on Main Straddle Chart
  useEffect(() => {
    const cs = candleSeriesRef.current;
    if (!cs) return;
    for (const pl of straddle920LinesRef.current) {
      try {
        cs.removePriceLine(pl);
      } catch {}
    }
    straddle920LinesRef.current = [];

    const cfg920 = algo920State?.configs?.[underlying];
    const waiting0916 = Boolean(chartData?.waiting_for_0916 || algoState?.waiting_for_0916);
    if (!cfg920 || waiting0916) return;
    const slPx = Number(cfg920.sl_price || 0);
    const enPx = Number(cfg920.entry_price || 0);
    const isActive920 = cfg920.position_status === 'SHORT_OPEN' || cfg920.position_status === 'SL_HIT_WAIT_REENTRY';
    if (!isActive920) return;

    try {
      if (enPx > 0) {
        straddle920LinesRef.current.push(
          cs.createPriceLine({
            price: enPx,
            color: '#6366f1',
            lineWidth: 1.5,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: `9:20 Entry ₹${enPx.toFixed(1)}`
          })
        );
      }
      if (slPx > 0 && cfg920.position_status === 'SHORT_OPEN') {
        straddle920LinesRef.current.push(
          cs.createPriceLine({
            price: slPx,
            color: '#e11d48',
            lineWidth: 2,
            lineStyle: LineStyle.Dashed,
            axisLabelVisible: true,
            title: `9:20 SL (20%) ₹${slPx.toFixed(1)}`
          })
        );
      }
    } catch {}
  }, [algo920State, underlying, chartData?.waiting_for_0916, algoState?.waiting_for_0916]);

  // 4c. Populate Intraday P&L Trend Chart (starting from 09:15 IST), Peak/Bottom lines & Entry/Exit markers
  useEffect(() => {
    const series = pnlBaselineSeriesRef.current;
    const series920 = pnl920SeriesRef.current;
    const markersPlugin = pnlMarkersPluginRef.current;
    if (!series || !markersPlugin) return;

    // Remove previous horizontal reference lines
    for (const pl of pnlPriceLinesRef.current) {
      try {
        series.removePriceLine(pl);
      } catch {}
    }
    pnlPriceLinesRef.current = [];

    if (!chartData || chartData.underlying !== underlying || chartData.waiting_for_0916 || !Array.isArray(chartData.pnl_history) || chartData.pnl_history.length === 0) {
      series.setData([]);
      if (series920) series920.setData([]);
      markersPlugin.setMarkers([]);
      pnlLookupRef.current = {};
      lastPnlPointRef.current = null;
      setLivePnlExtremes(null);
      return;
    }

    const hist = chartData.pnl_history;
    const lookup = {};
    const linePoints = [];
    for (const pt of hist) {
      lookup[pt.time] = pt;
      linePoints.push({ time: pt.time, value: Number(pt.pnl || 0) });
    }
    pnlLookupRef.current = lookup;
    lastPnlPointRef.current = hist[hist.length - 1];
    series.setData(linePoints);

    if (series920) {
      const hist920 = Array.isArray(chartData.pnl_920_history) ? chartData.pnl_920_history : [];
      series920.setData(hist920.map((pt) => ({ time: pt.time, value: Number(pt.pnl || 0) })));
    }

    const stats = chartData.pnl_stats || {};
    const peakVal = Number(stats.peak_pnl || 0);
    const bottomVal = Number(stats.bottom_pnl || 0);
    setLivePnlExtremes({
      current_pnl: Number(stats.current_pnl || 0),
      peak_pnl: peakVal,
      peak_time_ist: stats.peak_time_ist || null,
      bottom_pnl: bottomVal,
      bottom_time_ist: stats.bottom_time_ist || null,
    });

    // Zero break-even line + Peak & Bottom horizontal lines
    try {
      pnlPriceLinesRef.current.push(
        series.createPriceLine({
          price: 0,
          color: '#94a3b8',
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: '₹0'
        })
      );
      if (peakVal > 0) {
        pnlPriceLinesRef.current.push(
          series.createPriceLine({
            price: peakVal,
            color: '#059669',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: `Peak +₹${Math.round(peakVal)}`
          })
        );
      }
      if (bottomVal < 0) {
        pnlPriceLinesRef.current.push(
          series.createPriceLine({
            price: bottomVal,
            color: '#e11d48',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
            title: `Bottom ₹${Math.round(bottomVal)}`
          })
        );
      }
    } catch {}

    // Plot Entry & Exit timestamps directly on the P&L timeline
    const snapToPnlTime = (ts) => {
      if (!hist.length || !ts) return null;
      let matchTime = hist[0].time;
      for (const p of hist) {
        if (p.time <= ts) matchTime = p.time;
        else break;
      }
      return matchTime;
    };

    const pMarkers = [];
    for (const t of displayedTrades) {
      const enTime = snapToPnlTime(t.entry_ts);
      if (enTime) {
        const isSell = t.side === 'SELL';
        pMarkers.push({
          time: enTime,
          position: 'aboveBar',
          color: isSell ? '#7c3aed' : '#059669',
          shape: 'circle',
          text: `IN ${formatIstTime(t.entry_ts, false)} (${t.side})`
        });
      }
      if (t.status === 'CLOSED' && t.exit_ts) {
        const exTime = snapToPnlTime(t.exit_ts);
        if (exTime) {
          const rPnl = Number(t.realized_pnl || 0);
          pMarkers.push({
            time: exTime,
            position: rPnl >= 0 ? 'aboveBar' : 'belowBar',
            color: '#2563eb',
            shape: rPnl >= 0 ? 'arrowUp' : 'arrowDown',
            text: `OUT ${formatIstTime(t.exit_ts, false)} (${rPnl >= 0 ? '+' : ''}₹${Math.round(rPnl)})`
          });
        }
      }
    }
    pMarkers.sort((a, b) => a.time - b.time);
    markersPlugin.setMarkers(pMarkers);

    if (pnlChartInstanceRef.current) {
      pnlChartInstanceRef.current.timeScale().fitContent();
    }
  }, [chartData, displayedTrades, underlying]);

  const activeBar = useMemo(() => {
    if (hoveredBar) return hoveredBar;
    if (liveTickCandle) return liveTickCandle;
    if (chartData?.candles?.length > 0) {
      return chartData.candles[chartData.candles.length - 1];
    }
    return null;
  }, [hoveredBar, liveTickCandle, chartData]);

  const wsObj = straddleLive?.[underlying];
  const liveCeLtp = (wsObj?.ce_ltp > 0 ? wsObj.ce_ltp : null) ?? (chartData?.ce_token && ltpCache?.[chartData.ce_token]) ?? chartData?.ce_ltp;
  const livePeLtp = (wsObj?.pe_ltp > 0 ? wsObj.pe_ltp : null) ?? (chartData?.pe_token && ltpCache?.[chartData.pe_token]) ?? chartData?.pe_ltp;
  const liveStraddleLtp = (liveCeLtp > 0 && livePeLtp > 0) ? Number(liveCeLtp) + Number(livePeLtp) : (wsObj?.straddle_ltp || chartData?.straddle_ltp);
  const liveBrokerAtp = (wsObj?.broker_atp > 0 ? wsObj.broker_atp : null) ?? chartData?.broker_atp;
  const liveCurrVwap = wsObj?.curr_day_vwap ?? chartData?.curr_day_vwap;
  const livePrevVwap = wsObj?.prev_day_vwap ?? chartData?.prev_day_vwap;

  const currentCfg = algoState?.configs?.[underlying] || {
    underlying,
    is_running: 0,
    exec_mode: 'AUTO',
    trade_mode: 'PAPER',
    algo_id: `SEBI_STRADDLE_${underlying}_V1`,
    lots: lotsInput,
    position_status: 'FLAT',
    below_vwap_streak: 0,
    above_vwap_streak: 0
  };
  const isAlgoRunning = Boolean(currentCfg.is_running);
  const execMode = currentCfg.exec_mode || 'AUTO';
  const tradeMode = (currentCfg.trade_mode || 'PAPER').toUpperCase();
  const isRealMode = tradeMode === 'REAL';
  const currentPnlSummary = algoState?.pnl_summary?.[underlying] || { realized: 0, unrealized: 0, total: 0, trades_count: 0, open_count: 0 };
  const combinedPnlSummary = algoState?.pnl_summary?.COMBINED || {
    realized: (algoState?.pnl_summary?.NIFTY?.realized || 0) + (algoState?.pnl_summary?.SENSEX?.realized || 0),
    unrealized: (algoState?.pnl_summary?.NIFTY?.unrealized || 0) + (algoState?.pnl_summary?.SENSEX?.unrealized || 0),
    total: (algoState?.pnl_summary?.NIFTY?.total || 0) + (algoState?.pnl_summary?.SENSEX?.total || 0),
    trades_count: (algoState?.pnl_summary?.NIFTY?.trades_count || 0) + (algoState?.pnl_summary?.SENSEX?.trades_count || 0),
    open_count: (algoState?.pnl_summary?.NIFTY?.open_count || 0) + (algoState?.pnl_summary?.SENSEX?.open_count || 0)
  };
  const allTodayTrades = Array.isArray(algoState?.all_today_trades) ? algoState.all_today_trades : displayedTrades;
  const openTrade = displayedTrades.find((t) => t.status === 'OPEN') || null;
  const closedTrades = displayedTrades.filter((t) => t.status === 'CLOSED');
  const candleLogs = algoState?.logs || [];
  const auditLogs = Array.isArray(algoState?.audit_logs) ? algoState.audit_logs : [];
  const isWaiting0916 = Boolean(chartData?.waiting_for_0916 || algoState?.waiting_for_0916 || wsObj?.waiting_for_0916);
  const offsetOptions = underlying === 'SENSEX' ? STRIKE_OFFSETS_SENSEX : STRIKE_OFFSETS_NIFTY;
  const activeStrategyLabel = selectedOffset > 0 ? `OTM Strangle (±${selectedOffset})` : 'ATM Straddle';
  const isConfigLocked = Boolean(
    currentCfg.config_locked ||
    chartData?.config_locked ||
    openTrade ||
    (istClock.isWeekday && istClock.secOfDay >= (9 * 3600 + 15 * 60) && isAlgoRunning)
  );
  const configLockReason = currentCfg.lock_reason || chartData?.lock_reason || (
    openTrade
      ? `Locked: An active ${underlying} position is currently OPEN.`
      : `Locked after 09:15 IST while ${underlying} Algo is running. Stop algo while FLAT to change strikes/expiry.`
  );

  // Live 1-second IST clock tick for Candle Close Countdown, 09:16 lock rollover & midnight nightly refresh
  const lastIstDayRef = useRef(new Date(Date.now() + 19800000).toISOString().slice(0, 10));
  const wasWaitingRef = useRef(isWaiting0916);
  useEffect(() => {
    wasWaitingRef.current = isWaiting0916;
  }, [isWaiting0916]);

  useEffect(() => {
    setIstClock(getIstClockInfo(timeframe));
    const timer = setInterval(() => {
      const next = getIstClockInfo(timeframe);
      setIstClock(next);
      const todayKey = new Date(Date.now() + 19800000).toISOString().slice(0, 10);
      if (todayKey !== lastIstDayRef.current) {
        lastIstDayRef.current = todayKey;
        loadStraddleData(false);
      } else if (wasWaitingRef.current && next.wait0916RemSec === null && next.isWeekday) {
        // 09:16:00 IST just crossed: immediately fetch today's locked ATM chart & start algo view
        wasWaitingRef.current = false;
        loadStraddleData(false);
      }
    }, 1000);
    return () => clearInterval(timer);
  }, [timeframe, underlying, selectedExpiry]);

  // Play Entry/Exit sound alert cleanly whenever any NIFTY/SENSEX trade opens or closes
  useEffect(() => {
    if (!algoState || !Array.isArray(algoState.all_today_trades)) return;
    const nextMap = {};
    for (const tr of algoState.all_today_trades) {
      nextMap[tr.id] = tr.status;
    }
    if (prevTradeStatesRef.current === null) {
      prevTradeStatesRef.current = nextMap;
      return;
    }
    const prevMap = prevTradeStatesRef.current;
    let triggerSound = null;
    for (const tr of algoState.all_today_trades) {
      const prevStatus = prevMap[tr.id];
      if (!prevStatus) {
        triggerSound = tr.status === 'CLOSED' ? 'EXIT' : 'ENTRY';
      } else if (prevStatus === 'OPEN' && tr.status === 'CLOSED') {
        triggerSound = 'EXIT';
      }
    }
    prevTradeStatesRef.current = nextMap;
    if (triggerSound && soundEnabledRef.current) {
      playTradeSound(triggerSound);
    }
  }, [algoState]);

  const loadPastPerformance = async (daysVal = pastPnlDays, undVal = pastPnlUnd) => {
    setPastPnlLoading(true);
    try {
      const res = await api.getStraddlePerformance(daysVal, undVal);
      if (res && res.status === 'success') {
        setPastPnlData(res);
      }
    } catch (e) {
      setError(e.message || 'Failed to load past performance P&L.');
    } finally {
      setPastPnlLoading(false);
    }
  };

  useEffect(() => {
    if (showPastPnlModal) {
      loadPastPerformance(pastPnlDays, pastPnlUnd);
    }
  }, [showPastPnlModal, pastPnlDays, pastPnlUnd]);

  useEffect(() => {
    if (scalpTab === 'HISTORY') {
      api.getScalpHistory(30, underlying)
        .then((res) => { if (res?.status === 'success') setScalpHistory(res); })
        .catch(() => {});
    }
  }, [scalpTab, underlying]);

  // Control Handlers
  const handleUpdateStrategyConfig = async (nextOffset, nextExpiry) => {
    if (isConfigLocked) {
      setError(configLockReason);
      return;
    }
    setActionLoading(true);
    setError('');
    setAlgoMessage('');
    try {
      const res = await api.setStraddleConfig({
        underlying,
        strike_offset: nextOffset,
        expiry_code: nextExpiry
      });
      setAlgoState(res);
      const savedOff = res?.configs?.[underlying]?.strike_offset ?? nextOffset;
      const savedExp = (res?.configs?.[underlying]?.expiry_code || nextExpiry || '').trim();
      shouldFitContentRef.current = true;
      setSelectedOffset(Number(savedOff) || 0);
      if (savedExp) setSelectedExpiry(savedExp);
      const stratName = Number(savedOff) > 0 ? `OTM Strangle (±${savedOff} pts)` : 'ATM Straddle (0 pts)';
      setAlgoMessage(`${underlying} set to ${stratName}${savedExp ? ` • ${savedExp}` : ''}.`);
      setTimeout(() => setAlgoMessage(''), 4000);
    } catch (e) {
      setError(e.message || 'Cannot update strike distance or expiry.');
    } finally {
      setActionLoading(false);
    }
  };

  const handleStartStop = async () => {
    setActionLoading(true);
    setError('');
    setAlgoMessage('');
    try {
      const res = isAlgoRunning
        ? await api.stopStraddleAlgo({ underlying })
        : await api.startStraddleAlgo({ underlying, lots: lotsInput, expiry_code: selectedExpiry, strike_offset: selectedOffset });
      setAlgoState(res);
      setAlgoMessage(
        isAlgoRunning
          ? `${underlying} ${activeStrategyLabel} Algo stopped. Background monitoring paused for ${underlying}.`
          : `${underlying} ${activeStrategyLabel} Algo started (${execMode} mode, ${lotsInput} Lot). Monitoring 1m candle closes independently.`
      );
      setTimeout(() => setAlgoMessage(''), 5000);
    } catch (e) {
      setError(e.message || 'Failed to update algo running state.');
    } finally {
      setActionLoading(false);
    }
  };

  const handleToggleMode = async (newMode) => {
    setActionLoading(true);
    setError('');
    try {
      const res = await api.setStraddleAlgoMode({ underlying, exec_mode: newMode, lots: lotsInput });
      setAlgoState(res);
    } catch (e) {
      setError(e.message || 'Failed to switch execution mode.');
    } finally {
      setActionLoading(false);
    }
  };

  const handleToggleTradeMode = async (targetMode) => {
    if (targetMode === tradeMode) return;
    if (targetMode === 'REAL') {
      setConfirmRealModal(true);
      return;
    }
    setActionLoading(true);
    setError('');
    try {
      const res = await api.setStraddleTradeMode({ underlying, trade_mode: 'PAPER' });
      setAlgoState(res);
      setAlgoMessage(`${underlying} switched safely to PAPER mode.`);
      setTimeout(() => setAlgoMessage(''), 4000);
    } catch (e) {
      setError(e.message || 'Failed to switch trade mode.');
    } finally {
      setActionLoading(false);
    }
  };

  const confirmArmRealMode = async () => {
    setConfirmRealModal(false);
    setActionLoading(true);
    setError('');
    try {
      const res = await api.setStraddleTradeMode({ underlying, trade_mode: 'REAL' });
      setAlgoState(res);
      setAlgoMessage(`${underlying} armed for REAL BROKER orders (Kotak MIS • SEBI Audit Active).`);
      setTimeout(() => setAlgoMessage(''), 5000);
    } catch (e) {
      setError(e.message || 'Failed to enable REAL Broker mode.');
    } finally {
      setActionLoading(false);
    }
  };

  const handleDownloadAuditCsv = async () => {
    try {
      const blob = await api.downloadStraddleAuditCsv();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `sebi_algo_audit_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      setError(e.message || 'Failed to download SEBI Audit CSV.');
    }
  };

  const handleManualTrade = async (action) => {
    setActionLoading(true);
    setError('');
    setAlgoMessage('');
    try {
      const res = await api.placeStraddleManualOrder({
        underlying,
        action,
        lots: lotsInput,
        expiry_code: selectedExpiry,
        strike_offset: selectedOffset
      });
      setAlgoState(res);
      setAlgoMessage(`Manual ${tradeMode} ${action} order executed for ${underlying} ${activeStrategyLabel}!`);
      setTimeout(() => setAlgoMessage(''), 5000);
    } catch (e) {
      setError(e.message || 'Manual straddle order failed.');
    } finally {
      setActionLoading(false);
    }
  };

  const handleSquareOffTrade = async (tradeId) => {
    setActionLoading(true);
    setError('');
    try {
      const res = await api.closeStraddleAlgoTrade(tradeId);
      setAlgoState(res);
      setAlgoMessage(`Trade #${tradeId} squared off cleanly.`);
      setTimeout(() => setAlgoMessage(''), 5000);
    } catch (e) {
      setError(e.message || 'Failed to square off trade.');
    } finally {
      setActionLoading(false);
    }
  };

  const handle920StartStop = async () => {
    setActionLoading(true);
    setError('');
    const is920Run = Boolean(algo920State?.configs?.[underlying]?.is_running);
    try {
      const res = is920Run
        ? await api.stopStraddle920({ underlying })
        : await api.startStraddle920({ underlying, lots: lotsInput, trade_mode: tradeMode });
      setAlgo920State(res);
      setAlgoMessage(`9:20 Straddle Algo (${underlying}) ${is920Run ? 'stopped' : 'started'}.`);
      setTimeout(() => setAlgoMessage(''), 4000);
    } catch (e) {
      setError(e.message || 'Failed to toggle 9:20 Straddle Algo.');
    } finally {
      setActionLoading(false);
    }
  };

  const handleScalpBuy = async (optionType, slPrice = 0) => {
    setActionLoading(true);
    setError('');
    try {
      const res = await api.scalpBuy({
        underlying, option_type: optionType, lots: 1, sl_price: slPrice,
        expiry_code: selectedExpiry, strike_offset: selectedOffset
      });
      setScalpState(res);
    } catch (e) {
      setError(e.message || `Scalp BUY ${optionType} failed.`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleScalpSell = async (optionType) => {
    setActionLoading(true);
    setError('');
    try {
      const res = await api.scalpSell({ underlying, option_type: optionType, lots: 1, exit_all: false });
      setScalpState(res);
    } catch (e) {
      setError(e.message || `Scalp SELL ${optionType} failed.`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleScalpExitAll = async (optionType) => {
    setActionLoading(true);
    setError('');
    try {
      const res = await api.scalpSell({ underlying, option_type: optionType, exit_all: true });
      setScalpState(res);
    } catch (e) {
      setError(e.message || `Scalp EXIT ${optionType} failed.`);
    } finally {
      setActionLoading(false);
    }
  };

  const handleScalpSetSl = async (optionType, slPrice) => {
    setActionLoading(true);
    setError('');
    try {
      const res = await api.scalpSetSl({ underlying, option_type: optionType, sl_price: slPrice });
      setScalpState(res);
    } catch (e) {
      setError(e.message || `Failed to set ${optionType} SL.`);
    } finally {
      setActionLoading(false);
    }
  };

  const liveIndexObj = underlying === 'SENSEX' ? sensexData : niftyData;

  return (
    <div className="min-h-screen bg-[#f8fafc] text-slate-800 flex flex-col font-sans">
      
      {/* Top Sub-Header Navigation */}
      <header className="sticky top-0 z-40 bg-white border-b border-slate-200 px-4 py-3 shadow-xs">
        <div className="max-w-[1480px] mx-auto flex flex-wrap items-center justify-between gap-3">
          
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={onBack}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-800 border border-slate-200 text-xs font-bold transition-colors cursor-pointer"
            >
              <ArrowLeft className="w-4 h-4" />
              <span>Back to Terminal</span>
            </button>

            <div className="flex items-center gap-2">
              <div className="p-2 rounded-xl bg-purple-600 text-white shadow-xs">
                <BarChart2 className="w-4 h-4" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <h1 className="text-sm sm:text-base font-black text-slate-900 tracking-tight">
                    ATM Straddle Algo Workbench
                  </h1>
                  <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded border ${
                    isRealMode
                      ? 'bg-rose-600 text-white border-rose-700 animate-pulse'
                      : 'bg-purple-100 text-purple-700 border-purple-200'
                  }`}>
                    {isRealMode ? 'REAL BROKER LIVE • 1m VWAP' : 'PAPER MODE • 1m VWAP'}
                  </span>
                  <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded border flex items-center gap-1 ${
                    wsConnected ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-rose-50 text-rose-700 border-rose-200'
                  }`}>
                    <span className={`w-1.5 h-1.5 rounded-full ${wsConnected ? 'bg-emerald-500 animate-pulse' : 'bg-rose-500'}`} />
                    <span>{wsConnected ? 'WS LIVE' : 'WS OFFLINE'}</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowRulesModal(true)}
                    className="text-[10px] font-bold px-2 py-0.5 rounded bg-slate-100 hover:bg-slate-200 text-slate-700 border border-slate-300 flex items-center gap-1 cursor-pointer"
                  >
                    <BookOpen className="w-3 h-3 text-blue-600" />
                    <span>Rules &amp; SEBI</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setShowPastPnlModal(true)}
                    className="text-[10px] font-bold px-2 py-0.5 rounded bg-emerald-50 hover:bg-emerald-100 text-emerald-800 border border-emerald-300 flex items-center gap-1 cursor-pointer"
                  >
                    <Trophy className="w-3 h-3 text-emerald-600" />
                    <span>Past P&amp;L</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setSideBySide((v) => !v)}
                    className={`text-[10px] font-bold px-2 py-0.5 rounded border flex items-center gap-1 cursor-pointer ${
                      sideBySide
                        ? 'bg-indigo-600 text-white border-indigo-700'
                        : 'bg-slate-100 hover:bg-slate-200 text-slate-700 border-slate-300'
                    }`}
                    title="Toggle Side-by-Side 3-Chart View (Straddle + CE + PE) with Algo Info on Top"
                  >
                    <Columns3 className="w-3 h-3" />
                    <span>Side-by-Side</span>
                  </button>
                  {onToggleDarkMode && (
                    <button
                      type="button"
                      onClick={onToggleDarkMode}
                      title={darkMode ? 'Switch to Light Mode' : 'Switch to Dark Mode'}
                      className="text-[10px] font-bold px-2 py-0.5 rounded border bg-slate-100 hover:bg-slate-200 text-slate-700 border-slate-300 flex items-center gap-1 cursor-pointer"
                    >
                      {darkMode ? <Sun className="w-3 h-3 text-amber-400" /> : <Moon className="w-3 h-3 text-slate-600" />}
                      <span className="hidden md:inline">{darkMode ? 'Light' : 'Dark'}</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => {
                      const next = !soundEnabled;
                      setSoundEnabled(next);
                      if (next) playTradeSound('ENTRY');
                    }}
                    title={soundEnabled ? 'Trade Entry/Exit Sound Alerts ON (click to mute)' : 'Trade Sound Alerts Muted (click to enable)'}
                    className={`text-[10px] font-bold px-2 py-0.5 rounded border flex items-center gap-1 cursor-pointer ${
                      soundEnabled
                        ? 'bg-blue-50 hover:bg-blue-100 text-blue-700 border-blue-200'
                        : 'bg-slate-100 hover:bg-slate-200 text-slate-500 border-slate-300'
                    }`}
                  >
                    {soundEnabled ? <Volume2 className="w-3 h-3" /> : <VolumeX className="w-3 h-3" />}
                    <span className="hidden md:inline">{soundEnabled ? 'Sound ON' : 'Muted'}</span>
                  </button>
                  {isWaiting0916 && (
                    <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-300 animate-pulse">
                      WAIT 09:16 IST
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-slate-500 font-medium hidden sm:block">
                  9:15 Open Anchored ATM Straddle • Independent NIFTY & SENSEX Engines
                </p>
              </div>
            </div>
          </div>

          {/* Right Controls: Underlying + Timeframe + Expiry + Refresh */}
          <div className="flex flex-wrap items-center gap-2">
            
            {/* NIFTY / SENSEX Toggle */}
            <div className="flex bg-slate-100 p-1 rounded-xl border border-slate-200 text-xs font-bold">
              {['NIFTY', 'SENSEX'].map((und) => {
                const uRun = Boolean(algoState?.configs?.[und]?.is_running);
                return (
                  <button
                    key={und}
                    type="button"
                    onClick={() => setUnderlying(und)}
                    className={`px-3 py-1 rounded-lg transition-all flex items-center gap-1.5 cursor-pointer ${
                      underlying === und
                        ? 'bg-blue-600 text-white shadow-xs'
                        : 'text-slate-600 hover:text-slate-900'
                    }`}
                  >
                    <span className={`w-1.5 h-1.5 rounded-full ${uRun ? 'bg-emerald-400 animate-pulse' : 'bg-slate-400'}`} />
                    <span>{und}</span>
                  </button>
                );
              })}
            </div>

            {/* Timeframe Switcher (1, 2, 3, 5, 10 min) - Affects Chart Display Only */}
            <div className="flex items-center bg-slate-100 p-1 rounded-xl border border-slate-200 text-xs font-bold gap-0.5" title="Chart display timeframe (Algo strictly runs on 1m closes)">
              <Clock className="w-3.5 h-3.5 text-slate-500 mx-1.5" />
              {TIMEFRAMES.map((tfVal) => (
                <button
                  key={tfVal}
                  type="button"
                  onClick={() => setTimeframe(tfVal)}
                  className={`px-2.5 py-1 rounded-lg font-mono transition-all cursor-pointer ${
                    timeframe === tfVal
                      ? 'bg-slate-900 text-white shadow-xs'
                      : 'text-slate-600 hover:bg-slate-200/70'
                  }`}
                >
                  {tfVal}m
                </button>
              ))}
            </div>

            {/* Strike Offset (Straddle 0 vs OTM Strangle 50..500) + Expiry Selector */}
            <div
              className={`flex flex-wrap items-center gap-1.5 rounded-xl px-2.5 py-1 text-xs font-semibold border ${
                isConfigLocked
                  ? 'bg-amber-50/70 border-amber-300 text-slate-600'
                  : 'bg-slate-50 border-slate-200 text-slate-800'
              }`}
              title={isConfigLocked ? configLockReason : 'Select OTM distance from ATM (0 = Straddle, 50-500 = Strangle) & Expiry. Locked after 09:15 IST while trade/algo is active.'}
            >
              <div className="flex items-center gap-1 pr-2 border-r border-slate-200">
                {isConfigLocked ? <Lock className="w-3.5 h-3.5 text-amber-600 shrink-0" /> : <Sliders className="w-3.5 h-3.5 text-purple-600 shrink-0" />}
                <span className="text-[10px] font-bold uppercase text-slate-500 hidden xl:inline">Dist:</span>
                <select
                  value={selectedOffset}
                  disabled={isConfigLocked || actionLoading}
                  onChange={(e) => handleUpdateStrategyConfig(Number(e.target.value), selectedExpiry)}
                  className="bg-transparent text-xs font-bold text-slate-800 focus:outline-none cursor-pointer disabled:cursor-not-allowed disabled:opacity-65"
                >
                  {offsetOptions.map((off) => (
                    <option key={off} value={off}>
                      {off === 0 ? '0 pts (ATM Straddle)' : `±${off} pts (Strangle)`}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex items-center gap-1 pl-0.5">
                <Calendar className="w-3.5 h-3.5 text-blue-600 shrink-0" />
                <select
                  value={selectedExpiry}
                  disabled={isConfigLocked || actionLoading}
                  onChange={(e) => handleUpdateStrategyConfig(selectedOffset, e.target.value)}
                  className="bg-transparent text-xs font-bold text-slate-800 focus:outline-none cursor-pointer disabled:cursor-not-allowed disabled:opacity-65"
                >
                  {expiries.map((exp) => (
                    <option key={exp.code} value={exp.code}>
                      {exp.display || exp.code}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* Refresh Button */}
            <button
              type="button"
              onClick={() => {
                shouldFitContentRef.current = false;
                loadStraddleData(false);
              }}
              disabled={loading || refreshing}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-white hover:bg-slate-50 border border-slate-200 text-xs font-bold text-slate-700 shadow-2xs cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 text-blue-600 ${(loading || refreshing) ? 'animate-spin' : ''}`} />
              <span className="hidden sm:inline">Refresh</span>
            </button>
          </div>

        </div>
      </header>

      {/* Main Content */}
      <main className="max-w-[1480px] mx-auto w-full px-4 py-4 space-y-4 flex-1">
        
        {/* Top Summary Metrics Strip */}
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-7 gap-2.5">
          <div className="bg-white border border-slate-200 rounded-xl p-2.5 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block">
              9:15 Open ({underlying})
            </span>
            <span className="text-sm font-black font-mono text-slate-900">
              {chartData?.open_915 ? Number(chartData.open_915).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-slate-400 block font-mono">
              Live: {Number(liveIndexObj?.spot || chartData?.live_spot || 0).toFixed(2)}
            </span>
          </div>

          <div className="bg-amber-50/70 border border-amber-200 rounded-xl p-2.5 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-amber-800 block">
              {selectedOffset > 0 ? `Strikes (ATM±${selectedOffset})` : 'Anchored ATM Strike'}
            </span>
            <span className="text-sm font-black font-mono text-amber-950">
              {chartData?.ce_strike && chartData?.pe_strike && selectedOffset > 0
                ? `${chartData.ce_strike}CE / ${chartData.pe_strike}PE`
                : (chartData?.atm_strike || '--')}
            </span>
            <span className="text-[10px] text-amber-700 font-semibold block truncate">
              {chartData?.atm_strike ? `ATM ${chartData.atm_strike} • ` : ''}{chartData?.expiry_display || chartData?.expiry_code || '--'}
            </span>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl p-2.5 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block">
              {activeStrategyLabel} (CE + PE)
            </span>
            <span className="text-sm font-black font-mono text-blue-700">
              ₹{liveStraddleLtp ? Number(liveStraddleLtp).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-slate-500 font-mono block truncate">
              CE ₹{liveCeLtp ? Number(liveCeLtp).toFixed(2) : '--'} + PE ₹{livePeLtp ? Number(livePeLtp).toFixed(2) : '--'}
            </span>
          </div>

          <div className="bg-purple-50/60 border border-purple-200 rounded-xl p-2.5 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-purple-700 block">
              Live 1m VWAP (OC2)
            </span>
            <span className="text-sm font-black font-mono text-purple-900">
              ₹{liveCurrVwap ? Number(liveCurrVwap).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-purple-700 font-mono font-semibold block truncate">
              Broker ATP: {liveBrokerAtp ? `₹${Number(liveBrokerAtp).toFixed(2)}` : '--'}
            </span>
          </div>

          <div className="bg-orange-50/60 border border-orange-200 rounded-xl p-2.5 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-orange-700 block">
              {livePrevVwap ? 'Prev VWAP / Ref' : 'Broker Day O / Prev C'}
            </span>
            <span className="text-sm font-black font-mono text-orange-900">
              {livePrevVwap
                ? `₹${Number(livePrevVwap).toFixed(2)}`
                : (chartData?.broker_prev_close ? `₹${Number(chartData.broker_prev_close).toFixed(2)}` : '--')}
            </span>
            <span className="text-[10px] text-orange-700 font-mono font-semibold block truncate">
              {livePrevVwap
                ? `From ${chartData?.prev_day_label || 'Prev Working Day'}`
                : `9:15 Open: ${chartData?.broker_day_open ? `₹${Number(chartData.broker_day_open).toFixed(2)}` : '--'}`}
            </span>
          </div>

          <div className={`border rounded-xl p-2.5 shadow-2xs ${combinedPnlSummary.total >= 0 ? 'bg-emerald-50/60 border-emerald-200' : 'bg-rose-50/60 border-rose-200'}`}>
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-600 block">
              VWAP Algo P&amp;L
            </span>
            <span className={`text-sm font-black font-mono ${combinedPnlSummary.total >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
              {combinedPnlSummary.total >= 0 ? '+' : ''}₹{combinedPnlSummary.total.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
            </span>
            <span className="text-[10px] text-slate-600 block font-mono truncate">
              {underlying}: {currentPnlSummary.total >= 0 ? '+' : ''}₹{currentPnlSummary.total.toFixed(0)} • {combinedPnlSummary.trades_count}T
            </span>
          </div>

          {/* 9:20 ATM Straddle Algo (20% SL, 1x Re-Entry, 3:20 Exit) P&L Card */}
          {(() => {
            const p920 = algo920State?.pnl_summary?.[underlying] || { total: 0, trades_count: 0 };
            const p920All = algo920State?.pnl_summary?.COMBINED || { total: 0, trades_count: 0 };
            const u920Cfg = algo920State?.configs?.[underlying] || { is_running: 0, position_status: 'FLAT', reentry_count: 0 };
            const is920Run = Boolean(u920Cfg.is_running);
            return (
              <div className={`border rounded-xl p-2.5 shadow-2xs ${p920.total >= 0 ? 'bg-indigo-50/60 border-indigo-200' : 'bg-rose-50/60 border-rose-200'}`}>
                <div className="flex items-center justify-between gap-1">
                  <span className="text-[10px] font-bold uppercase tracking-wider text-indigo-800">
                    9:20 Algo P&amp;L
                  </span>
                  <button
                    type="button"
                    disabled={actionLoading}
                    onClick={handle920StartStop}
                    className={`px-1.5 py-0.5 rounded text-[9px] font-black cursor-pointer ${
                      is920Run ? 'bg-rose-600 text-white' : 'bg-emerald-600 text-white'
                    }`}
                  >
                    {is920Run ? 'STOP' : 'START'}
                  </button>
                </div>
                <span className={`text-sm font-black font-mono ${p920.total >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                  {p920.total >= 0 ? '+' : ''}₹{Number(p920.total || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                </span>
                <span className="text-[10px] text-indigo-700 block font-mono truncate">
                  {underlying}: {p920.trades_count || 0}T • {u920Cfg.position_status} • Re:{u920Cfg.reentry_count || 0}/1{p920All.trades_count > (p920.trades_count || 0) ? ` • All:${p920All.total >= 0 ? '+' : ''}₹${Number(p920All.total || 0).toFixed(0)}` : ''}
                </span>
              </div>
            );
          })()}
        </div>

        {/* Alerts */}
        {error && (
          <div className="p-3 bg-rose-50 border border-rose-200 rounded-xl text-xs font-semibold text-rose-700 flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}
        {algoMessage && (
          <div className="p-3 bg-emerald-50 border border-emerald-200 rounded-xl text-xs font-semibold text-emerald-800 flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 shrink-0 text-emerald-600" />
            <span>{algoMessage}</span>
          </div>
        )}

        {/* ── TWO-COLUMN WORKBENCH: CHART LEFT (8 cols) + ALGO MANAGER RIGHT (4 cols) ── */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          
          {/* LEFT: Main Straddle Chart Card + Intraday P&L Trend Card */}
          <div className={`${sideBySide ? 'lg:col-span-12' : 'lg:col-span-8'} space-y-4`}>
          <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
            
            {/* Chart Toolbar & Live Crosshair Legend */}
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-100">
              <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
                <div className="flex items-center gap-1.5 bg-slate-100 px-2.5 py-1 rounded-lg border border-slate-200 font-bold text-slate-800">
                  <Crosshair className="w-3.5 h-3.5 text-blue-600" />
                  <span>{chartData?.ce_symbol || `${underlying} CE`} + {chartData?.pe_symbol || 'PE'}</span>
                </div>

                {activeBar && !isWaiting0916 && (
                  <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11px] bg-slate-50 px-2.5 py-1 rounded-lg border border-slate-200">
                    <span className="font-bold text-slate-700">{activeBar.ist_time}</span>
                    <span>O: <strong className="text-slate-900">{activeBar.open.toFixed(2)}</strong></span>
                    <span>H: <strong className="text-emerald-700">{activeBar.high.toFixed(2)}</strong></span>
                    <span>L: <strong className="text-rose-700">{activeBar.low.toFixed(2)}</strong></span>
                    <span>C: <strong className="text-slate-900">{activeBar.close.toFixed(2)}</strong></span>
                  </div>
                )}

                {/* Live Candle Close Countdown Pill */}
                <div className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[11px] font-mono font-bold ${
                  isWaiting0916
                    ? 'bg-amber-50 border-amber-300 text-amber-800'
                    : istClock.candleRemSec !== null && istClock.candleRemSec <= 10
                      ? 'bg-rose-50 border-rose-300 text-rose-700 animate-pulse'
                      : istClock.candleRemSec !== null
                        ? 'bg-slate-900 border-slate-800 text-emerald-300'
                        : 'bg-slate-100 border-slate-200 text-slate-500'
                }`}>
                  <Timer className="w-3.5 h-3.5 shrink-0" />
                  {isWaiting0916 ? (
                    <span>ATM Lock 09:16 IST ({formatMmSs(istClock.wait0916RemSec)})</span>
                  ) : istClock.candleRemSec !== null ? (
                    <span>Candle Close ({timeframe}m): {formatMmSs(istClock.candleRemSec)}</span>
                  ) : (
                    <span>Market Closed (--:--)</span>
                  )}
                </div>
              </div>

              {/* Indicator Toggle Pills */}
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-bold">
                <button
                  type="button"
                  onClick={() => setShowPrevVwap(v => !v)}
                  className={`flex items-center gap-1 px-2 py-1 rounded-lg border transition-all cursor-pointer ${
                    showPrevVwap ? 'bg-orange-50 border-orange-300 text-orange-800' : 'bg-slate-50 border-slate-200 text-slate-400'
                  }`}
                >
                  <span className="w-2.5 h-0.5 bg-amber-500 border-b border-dashed border-amber-700 inline-block"></span>
                  <span>Prev VWAP</span>
                </button>

                <button
                  type="button"
                  onClick={() => setShowCurrVwap(v => !v)}
                  className={`flex items-center gap-1 px-2 py-1 rounded-lg border transition-all cursor-pointer ${
                    showCurrVwap ? 'bg-purple-50 border-purple-300 text-purple-800' : 'bg-slate-50 border-slate-200 text-slate-400'
                  }`}
                >
                  <span className="w-2.5 h-0.5 bg-purple-600 inline-block"></span>
                  <span>Curr VWAP</span>
                </button>

                <button
                  type="button"
                  onClick={() => setShowTradeMarkers(v => !v)}
                  className={`flex items-center gap-1 px-2 py-1 rounded-lg border transition-all cursor-pointer ${
                    showTradeMarkers ? 'bg-rose-50 border-rose-300 text-rose-800' : 'bg-slate-50 border-slate-200 text-slate-400'
                  }`}
                >
                  <span>Entry/Exit</span>
                </button>

                <button
                  type="button"
                  onClick={() => setShowVolume(v => !v)}
                  className={`flex items-center gap-1 px-2 py-1 rounded-lg border transition-all cursor-pointer ${
                    showVolume ? 'bg-blue-50 border-blue-300 text-blue-800' : 'bg-slate-50 border-slate-200 text-slate-400'
                  }`}
                >
                  {showVolume ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                  <span>Vol</span>
                </button>
              </div>
            </div>

            {/* Chart Canvas Wrapper */}
            <div className="relative w-full rounded-xl overflow-hidden border border-slate-100">
              {loading && !chartData && (
                <div className="absolute inset-0 z-10 bg-white/80 backdrop-blur-xs flex items-center justify-center gap-2 text-xs font-bold text-slate-600">
                  <RefreshCw className="w-4 h-4 animate-spin text-blue-600" />
                  <span>Loading ATM Straddle &amp; VWAP Chart...</span>
                </div>
              )}

              {isWaiting0916 && (
                <div className="absolute inset-0 z-20 bg-white/95 backdrop-blur-xs flex flex-col items-center justify-center p-6 text-center space-y-3">
                  <div className="w-12 h-12 rounded-2xl bg-amber-100 border border-amber-300 flex items-center justify-center text-amber-700 shadow-xs">
                    <Timer className="w-6 h-6 animate-pulse" />
                  </div>
                  <div className="space-y-1 max-w-md">
                    <h3 className="text-base font-black text-slate-900">
                      Waiting for 09:16 IST — {underlying} ATM Strike Pending
                    </h3>
                    <p className="text-xs text-slate-600 leading-relaxed">
                      Previous day&apos;s ATM chart is intentionally hidden. Today&apos;s <strong>{underlying}</strong> ATM strike will be anchored to the 09:15 Open and plotted automatically at <strong>09:16:00 IST</strong>.
                    </p>
                  </div>
                  <div className="px-4 py-2 rounded-xl bg-slate-900 text-amber-300 font-mono text-lg font-black tracking-wider shadow-sm">
                    {istClock.wait0916RemSec !== null ? formatMmSs(istClock.wait0916RemSec) : '09:16 IST'}
                  </div>
                  <p className="text-[11px] text-slate-500 font-medium">
                    {isAlgoRunning
                      ? `${underlying} Algo is ARMED and will start rule evaluation cleanly once 09:16 locks today's ATM.`
                      : `You may start/arm ${underlying} Algo now; it will stay in Waiting state until 09:16 IST.`}
                  </p>
                </div>
              )}

              {/* Live In-Chart Candle Close Countdown Overlay */}
              {!isWaiting0916 && istClock.candleRemSec !== null && (
                <div className={`pointer-events-none absolute top-2.5 right-16 z-10 px-2 py-0.5 rounded-md border font-mono text-[11px] font-black shadow-2xs ${
                  istClock.candleRemSec <= 10
                    ? 'bg-rose-600/90 border-rose-700 text-white'
                    : 'bg-slate-900/80 border-slate-700 text-emerald-300'
                }`}>
                  {timeframe}m Close {formatMmSs(istClock.candleRemSec)}
                </div>
              )}

              <div ref={chartContainerRef} className="w-full h-[490px]" />
            </div>

            {/* Footer / Transparency Notes */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100 text-[11px] text-slate-500">
              <div className="flex items-center gap-1.5">
                <Info className="w-3.5 h-3.5 text-blue-500 shrink-0" />
                <span>
                  Kotak Official Historical + Live 1m Feed (No DB candle storage) • VWAP: <strong className="font-mono text-slate-700">(O+C)/2</strong> • Auto SqOff: <strong>3:15 PM IST</strong>.
                </span>
              </div>
              <div className="font-mono text-[10px] text-slate-400">
                {chartData?.data_stats && (
                  <>Live Broker 1m Bars: {chartData.data_stats.recorded_1m_bars}m {lastUpdated ? `• ${lastUpdated}` : ''}</>
                )}
              </div>
            </div>
          </div>

          {/* INTRADAY P&L TREND CHART (09:15 IST Morning Open → Live, Peak/Bottom & Entry/Exit Times) */}
          <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-100">
              <div className="flex flex-wrap items-center gap-2">
                <div className="p-1.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-700">
                  <TrendingUp className="w-4 h-4" />
                </div>
                <div>
                  <h2 className="text-xs sm:text-sm font-black text-slate-900">
                    {underlying} Intraday P&amp;L Trend (From 09:15 IST)
                  </h2>
                  {hoveredPnlPoint ? (
                    <div className="flex flex-wrap items-center gap-x-2.5 text-[10px] font-mono text-slate-600">
                      <span className="font-bold text-slate-800">{hoveredPnlPoint.ist_time}</span>
                      <span>Net: <strong className={hoveredPnlPoint.pnl >= 0 ? 'text-emerald-700' : 'text-rose-700'}>{hoveredPnlPoint.pnl >= 0 ? '+' : ''}₹{Number(hoveredPnlPoint.pnl).toFixed(2)}</strong></span>
                      <span>Realized: <strong>{hoveredPnlPoint.realized >= 0 ? '+' : ''}₹{Number(hoveredPnlPoint.realized || 0).toFixed(2)}</strong></span>
                      <span>Open MTM: <strong>{hoveredPnlPoint.unrealized >= 0 ? '+' : ''}₹{Number(hoveredPnlPoint.unrealized || 0).toFixed(2)}</strong></span>
                    </div>
                  ) : (
                    <p className="text-[10px] text-slate-500 font-medium">
                      Full day equity curve • Shows exact Entry/Exit timestamps, Intraday Peak &amp; Bottom drawdown
                    </p>
                  )}
                </div>
              </div>

              {/* Peak, Bottom & Live Day P&L Pills */}
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
                <div className="px-2.5 py-1 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800">
                  <span className="text-[9px] uppercase font-bold block text-emerald-600">Peak P&amp;L</span>
                  <span className="font-black">
                    +₹{Number(livePnlExtremes?.peak_pnl ?? 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </span>
                  {livePnlExtremes?.peak_time_ist && (
                    <span className="text-[9px] text-emerald-700 ml-1">@ {livePnlExtremes.peak_time_ist.slice(7)}</span>
                  )}
                </div>

                <div className="px-2.5 py-1 rounded-lg bg-rose-50 border border-rose-200 text-rose-800">
                  <span className="text-[9px] uppercase font-bold block text-rose-600">Bottom P&amp;L</span>
                  <span className="font-black">
                    {Number(livePnlExtremes?.bottom_pnl ?? 0) >= 0 ? '+' : ''}₹{Number(livePnlExtremes?.bottom_pnl ?? 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </span>
                  {livePnlExtremes?.bottom_time_ist && (
                    <span className="text-[9px] text-rose-700 ml-1">@ {livePnlExtremes.bottom_time_ist.slice(7)}</span>
                  )}
                </div>

                <div className={`px-2.5 py-1 rounded-lg border ${currentPnlSummary.total >= 0 ? 'bg-slate-900 border-slate-800 text-emerald-300' : 'bg-slate-900 border-slate-800 text-rose-300'}`}>
                  <span className="text-[9px] uppercase font-bold block text-slate-400">Day Net</span>
                  <span className="font-black">
                    {currentPnlSummary.total >= 0 ? '+' : ''}₹{Number(currentPnlSummary.total || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </span>
                </div>
              </div>
            </div>

            {/* Entry & Exit Times Ribbon */}
            {displayedTrades.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-mono">
                <span className="font-bold text-slate-500 uppercase tracking-wide mr-1">Trades Timeline:</span>
                {[...displayedTrades].sort((a, b) => a.id - b.id).map((tr, idx) => {
                  const pnlV = tr.status === 'OPEN' ? Number(tr.unrealized_pnl || 0) : Number(tr.realized_pnl || 0);
                  const inTime = formatIstTime(tr.entry_ts, false);
                  const outTime = tr.status === 'CLOSED' && tr.exit_ts ? formatIstTime(tr.exit_ts, false) : 'OPEN';
                  return (
                    <span
                      key={tr.id}
                      className={`px-2 py-0.5 rounded-md border flex items-center gap-1 ${
                        pnlV >= 0 ? 'bg-emerald-50/80 border-emerald-200 text-emerald-800' : 'bg-rose-50/80 border-rose-200 text-rose-800'
                      }`}
                    >
                      <span className="font-bold text-slate-600">#{idx + 1}</span>
                      <span>{tr.side} {inTime} → {outTime}</span>
                      <strong className="ml-0.5">({pnlV >= 0 ? '+' : ''}₹{Math.round(pnlV)})</strong>
                    </span>
                  );
                })}
              </div>
            )}

            {/* P&L Baseline Chart Canvas */}
            <div className="relative w-full rounded-xl overflow-hidden border border-slate-100">
              {isWaiting0916 && (
                <div className="absolute inset-0 z-20 bg-white/95 flex items-center justify-center text-xs font-bold text-amber-800 gap-2">
                  <Timer className="w-4 h-4 text-amber-600" />
                  <span>Intraday P&amp;L curve activates after 09:16 IST once today&apos;s ATM strike locks.</span>
                </div>
              )}
              {!isWaiting0916 && (!chartData?.pnl_history || chartData.pnl_history.length === 0) && !loading && (
                <div className="absolute inset-0 z-10 bg-slate-50/80 flex items-center justify-center text-xs font-semibold text-slate-500">
                  No morning 1m bars available yet for today&apos;s {underlying} P&amp;L timeline.
                </div>
              )}
              <div ref={pnlChartContainerRef} className="w-full h-[220px]" />
            </div>
          </div>
          </div>

          {/* RIGHT: STRADDLE ALGO TRADE & 1m ACTIVITY MANAGER (moves to TOP in Side-by-Side mode) */}
          <div className={sideBySide ? 'lg:col-span-12 order-first grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3 items-start' : 'lg:col-span-4 space-y-3'}>
            
            {/* 1. Independent Status Card (Shows NIFTY & SENSEX separately) */}
            <div className="bg-white border border-slate-200 rounded-2xl p-3 shadow-sm space-y-2.5">
              <div className="flex items-center justify-between border-b border-slate-100 pb-2">
                <div className="flex items-center gap-2">
                  <div className={`p-1.5 rounded-lg border ${isAlgoRunning ? 'bg-emerald-50 border-emerald-200 text-emerald-700' : 'bg-slate-100 border-slate-200 text-slate-600'}`}>
                    <Activity className="w-4 h-4" />
                  </div>
                  <div>
                    <h2 className="text-sm font-black text-slate-900">{underlying} Straddle Algo</h2>
                    <p className="text-[10px] text-slate-500 font-mono">{currentCfg.algo_id || `SEBI_STRADDLE_${underlying}_V1`}</p>
                  </div>
                </div>
                {/* PAPER vs REAL BROKER Execution Control */}
                <div className="flex bg-slate-100 p-0.5 rounded-lg border border-slate-200 text-[10px] font-black">
                  <button
                    type="button"
                    disabled={actionLoading}
                    onClick={() => handleToggleTradeMode('PAPER')}
                    className={`px-2 py-1 rounded-md cursor-pointer transition-all ${
                      !isRealMode ? 'bg-purple-600 text-white shadow-2xs' : 'text-slate-500 hover:text-slate-900'
                    }`}
                  >
                    PAPER
                  </button>
                  <button
                    type="button"
                    disabled={actionLoading}
                    onClick={() => handleToggleTradeMode('REAL')}
                    className={`px-2 py-1 rounded-md cursor-pointer transition-all ${
                      isRealMode ? 'bg-rose-600 text-white shadow-2xs' : 'text-slate-500 hover:text-slate-900'
                    }`}
                  >
                    REAL
                  </button>
                </div>
              </div>

              {/* Dual-Index Independent Status Strip */}
              <div className="grid grid-cols-2 gap-2 text-[11px]">
                {['NIFTY', 'SENSEX'].map((sym) => {
                  const sCfg = algoState?.configs?.[sym] || {};
                  const sPnl = algoState?.pnl_summary?.[sym]?.total || 0;
                  const sRunning = Boolean(sCfg.is_running);
                  const sReal = (sCfg.trade_mode || 'PAPER').toUpperCase() === 'REAL';
                  const isSel = sym === underlying;
                  return (
                    <button
                      key={sym}
                      type="button"
                      onClick={() => setUnderlying(sym)}
                      className={`p-2 rounded-xl border text-left transition-all cursor-pointer ${
                        isSel
                          ? 'border-blue-400 bg-blue-50/50 ring-1 ring-blue-300'
                          : 'border-slate-200 bg-slate-50/60 hover:bg-slate-100'
                      }`}
                    >
                      <div className="flex items-center justify-between">
                        <span className="font-black text-slate-900">{sym} <span className={`text-[8px] font-mono px-1 rounded ${sReal ? 'bg-rose-600 text-white' : 'bg-purple-100 text-purple-700'}`}>{sReal ? 'REAL' : 'PPR'}</span></span>
                        <span className={`text-[9px] font-mono font-black px-1.5 py-0.2 rounded ${
                          sRunning ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-200 text-slate-600'
                        }`}>
                          {sRunning ? 'ON' : 'OFF'}
                        </span>
                      </div>
                      <div className="flex items-center justify-between mt-1 font-mono">
                        <span className="text-[10px] text-slate-500">{sCfg.position_status || 'FLAT'}</span>
                        <span className={`text-[10px] font-bold ${sPnl >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                          {sPnl >= 0 ? '+' : ''}₹{Math.round(sPnl)}
                        </span>
                      </div>
                    </button>
                  );
                })}
              </div>

              {/* Start/Stop + Lots + Auto/Manual Controls */}
              <div className="grid grid-cols-12 gap-2 items-center">
                {/* Lots */}
                <div className="col-span-4 bg-slate-50 border border-slate-200 rounded-xl p-1.5 flex items-center justify-between">
                  <span className="text-[10px] font-bold text-slate-500 pl-1">Lots</span>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      disabled={isAlgoRunning || lotsInput <= 1}
                      onClick={() => setLotsInput((v) => Math.max(1, v - 1))}
                      className="w-5 h-5 rounded bg-white border border-slate-300 text-xs font-bold disabled:opacity-40 cursor-pointer"
                    >-</button>
                    <span className="text-xs font-black font-mono w-4 text-center">{lotsInput}</span>
                    <button
                      type="button"
                      disabled={isAlgoRunning}
                      onClick={() => setLotsInput((v) => v + 1)}
                      className="w-5 h-5 rounded bg-white border border-slate-300 text-xs font-bold disabled:opacity-40 cursor-pointer"
                    >+</button>
                  </div>
                </div>

                {/* Start / Stop Button */}
                <button
                  type="button"
                  disabled={actionLoading}
                  onClick={handleStartStop}
                  className={`col-span-8 py-2 px-3 rounded-xl font-black text-xs uppercase tracking-wide flex items-center justify-center gap-1.5 shadow-xs transition-all cursor-pointer ${
                    isAlgoRunning
                      ? 'bg-rose-600 hover:bg-rose-700 text-white'
                      : 'bg-emerald-600 hover:bg-emerald-700 text-white'
                  } disabled:opacity-50`}
                >
                  {isAlgoRunning ? (
                    <>
                      <Square className="w-3.5 h-3.5 fill-current" />
                      <span>Stop {underlying} Algo</span>
                    </>
                  ) : (
                    <>
                      <Play className="w-3.5 h-3.5 fill-current" />
                      <span>Start {underlying} Algo</span>
                    </>
                  )}
                </button>
              </div>

              {/* AUTO vs MANUAL Mode Switch */}
              <div className="bg-slate-100 p-1 rounded-xl border border-slate-200 grid grid-cols-2 gap-1 text-xs font-extrabold">
                <button
                  type="button"
                  disabled={actionLoading}
                  onClick={() => handleToggleMode('AUTO')}
                  className={`py-1.5 rounded-lg flex items-center justify-center gap-1.5 transition-all cursor-pointer ${
                    execMode === 'AUTO'
                      ? 'bg-purple-600 text-white shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  <Zap className="w-3.5 h-3.5" />
                  <span>AUTO MODE</span>
                </button>
                <button
                  type="button"
                  disabled={actionLoading}
                  onClick={() => handleToggleMode('MANUAL')}
                  className={`py-1.5 rounded-lg flex items-center justify-center gap-1.5 transition-all cursor-pointer ${
                    execMode === 'MANUAL'
                      ? 'bg-amber-600 text-white shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  <Hand className="w-3.5 h-3.5" />
                  <span>MANUAL MODE</span>
                </button>
              </div>

              {/* Manual Buy / Sell Trade Buttons (Visible when in MANUAL mode) */}
              {execMode === 'MANUAL' && (
                <div className="bg-amber-50/70 border border-amber-200 rounded-xl p-3 space-y-2 animate-in fade-in duration-150">
                  <div className="flex items-center justify-between text-[11px] font-bold text-amber-900">
                    <span>Manual {isRealMode ? 'REAL BROKER (MIS)' : 'Paper'} Execution</span>
                    <span className="font-mono">{lotsInput * (chartData?.lot_size || (underlying === 'SENSEX' ? 20 : 65))} Qty</span>
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <button
                      type="button"
                      disabled={actionLoading}
                      onClick={() => handleManualTrade('SELL')}
                      className="py-2.5 px-3 rounded-xl bg-rose-600 hover:bg-rose-700 text-white font-black text-xs uppercase flex items-center justify-center gap-1.5 shadow-xs cursor-pointer disabled:opacity-50"
                    >
                      <TrendingDown className="w-3.5 h-3.5" />
                      <span>{openTrade?.side === 'BUY' ? 'Exit Long' : 'Sell Straddle'}</span>
                    </button>
                    <button
                      type="button"
                      disabled={actionLoading}
                      onClick={() => handleManualTrade('BUY')}
                      className="py-2.5 px-3 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-black text-xs uppercase flex items-center justify-center gap-1.5 shadow-xs cursor-pointer disabled:opacity-50"
                    >
                      <TrendingUp className="w-3.5 h-3.5" />
                      <span>{openTrade?.side === 'SELL' ? 'Buy / Cover' : 'Buy Straddle'}</span>
                    </button>
                  </div>
                </div>
              )}

              {/* Live Strategy Streak & Rules Summary */}
              <div className="bg-slate-50 border border-slate-200 rounded-xl p-2 text-[10px] space-y-1">
                <div className="flex items-center justify-between">
                  <span className="text-slate-600 font-bold">Live Condition Streaks (1m):</span>
                  <div className="flex items-center gap-2 font-mono font-bold">
                    <span className="text-emerald-700">FullRed&lt;VWAP: {currentCfg.below_vwap_streak || 0}/2</span>
                    <span className="text-slate-300">|</span>
                    <span className="text-rose-700">Above: {currentCfg.above_vwap_streak || 0}/2</span>
                  </div>
                </div>
                <div className="text-[10px] text-slate-600 leading-snug space-y-0.5">
                  <div><strong>Entry/Re-entry:</strong> After Close &lt; VWAP, enter SELL on <strong>2nd Full RED candle</strong> completely &lt; VWAP (High &lt; VWAP; any count/green bars in between keep count).</div>
                  <div><strong>Exit:</strong> 2 consecutive closes &gt; VWAP • <strong>Cutoff:</strong> Auto Square-off at <strong>3:15 PM IST</strong> (no new entries after).</div>
                </div>
              </div>
            </div>

            {/* 2. Ongoing Active Paper Trade Card */}
            {openTrade && (() => {
              const curStrad = liveStraddleLtp > 0 ? Number(liveStraddleLtp) : Number(openTrade.current_straddle_price || openTrade.entry_straddle_price);
              const enP = Number(openTrade.entry_straddle_price || 0);
              const q = Number(openTrade.quantity || 0);
              const liveOpenPnl = (openTrade.side === 'SELL' ? (enP - curStrad) : (curStrad - enP)) * q;
              return (
              <div className="bg-gradient-to-br from-slate-900 to-slate-800 text-white rounded-2xl p-4 shadow-md border border-slate-700 space-y-2.5">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <span className={`text-[10px] font-mono font-black px-2 py-0.5 rounded ${
                      openTrade.side === 'SELL' ? 'bg-rose-500 text-white' : 'bg-emerald-500 text-white'
                    }`}>
                      OPEN {(openTrade.trade_mode || (openTrade.is_paper ? 'PAPER' : 'REAL'))} {openTrade.side}
                    </span>
                    <span className="text-xs font-bold font-mono">{openTrade.underlying} {openTrade.strike}</span>
                  </div>
                  <span className="text-[10px] font-mono text-slate-300">{openTrade.lots} Lot ({openTrade.quantity} Qty)</span>
                </div>

                <div className="grid grid-cols-3 gap-2 text-xs font-mono bg-white/5 p-2.5 rounded-xl border border-white/10">
                  <div>
                    <span className="text-[9px] text-slate-400 uppercase block font-sans">Entry</span>
                    <span className="font-bold">₹{enP.toFixed(2)}</span>
                  </div>
                  <div>
                    <span className="text-[9px] text-slate-400 uppercase block font-sans">Current LTP</span>
                    <span className="font-bold text-amber-300">₹{curStrad.toFixed(2)}</span>
                  </div>
                  <div className="text-right">
                    <span className="text-[9px] text-slate-400 uppercase block font-sans">Live P&L</span>
                    <span className={`font-black ${liveOpenPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                      {liveOpenPnl >= 0 ? '+' : ''}₹{liveOpenPnl.toFixed(2)}
                    </span>
                  </div>
                </div>

                <div className="text-[10px] text-slate-300 leading-relaxed">
                  Entered at <strong>{openTrade.entry_time_ist}</strong> ({openTrade.mode}) • CE ₹{openTrade.entry_ce_price} + PE ₹{openTrade.entry_pe_price}
                </div>

                <button
                  type="button"
                  disabled={actionLoading}
                  onClick={() => handleSquareOffTrade(openTrade.id)}
                  className="w-full py-2 rounded-xl bg-rose-500 hover:bg-rose-600 text-white font-black text-xs uppercase tracking-wide flex items-center justify-center gap-1.5 cursor-pointer disabled:opacity-50"
                >
                  <LogOut className="w-3.5 h-3.5" />
                  <span>Square Off {openTrade.underlying} Straddle ({openTrade.trade_mode || (openTrade.is_paper ? 'Paper' : 'Real')})</span>
                </button>
              </div>
              );
            })()}

            {/* 3. Tabbed Section: Compact 1-Min Candle Logs, Trades & SEBI Audit Trail */}
            <div className="bg-white border border-slate-200 rounded-2xl p-2.5 shadow-sm flex flex-col">
              
              {/* Tabs */}
              <div className="flex items-center justify-between gap-1 pb-2 border-b border-slate-200 mb-2">
                <div className="flex bg-slate-100 p-0.5 rounded-lg border border-slate-200 text-[11px] font-bold w-full">
                  <button
                    type="button"
                    onClick={() => setRightTab('LOGS')}
                    className={`flex-1 py-1 px-1.5 rounded-md flex items-center justify-center gap-1 transition-all cursor-pointer ${
                      rightTab === 'LOGS' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                    }`}
                  >
                    <FileText className="w-3 h-3" />
                    <span>1m Log ({candleLogs.length})</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setRightTab('TRADES')}
                    className={`flex-1 py-1 px-1.5 rounded-md flex items-center justify-center gap-1 transition-all cursor-pointer ${
                      rightTab === 'TRADES' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                    }`}
                  >
                    <ListOrdered className="w-3 h-3" />
                    <span>Trades ({allTodayTrades.length})</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setRightTab('AUDIT')}
                    className={`flex-1 py-1 px-1.5 rounded-md flex items-center justify-center gap-1 transition-all cursor-pointer ${
                      rightTab === 'AUDIT' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                    }`}
                  >
                    <Shield className="w-3 h-3 text-blue-600" />
                    <span>SEBI ({auditLogs.length})</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setRightTab('ALGO920')}
                    className={`flex-1 py-1 px-1.5 rounded-md flex items-center justify-center gap-1 transition-all cursor-pointer ${
                      rightTab === 'ALGO920' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                    }`}
                  >
                    <Clock className="w-3 h-3 text-indigo-600" />
                    <span>9:20 ({(algo920State?.logs || []).length})</span>
                  </button>
                </div>
              </div>

              {/* Tab 1: Ultra-Compact Professional Minute-by-Minute 1m Evaluation Log */}
              {rightTab === 'LOGS' && (
                <div className="space-y-1 max-h-[430px] overflow-y-auto pr-0.5">
                  {candleLogs.length === 0 ? (
                    <div className="py-8 text-center text-xs text-slate-400 font-medium">
                      Click <strong>Start {underlying} Algo</strong> to record every 1-minute candle evaluation and condition status.
                    </div>
                  ) : (
                    candleLogs.map((log) => {
                      const badgeCls = DECISION_BADGES[log.decision] || 'bg-slate-100 text-slate-700 border-slate-200';
                      const isBelow = Number(log.straddle_close) < Number(log.curr_day_vwap);
                      return (
                        <div key={log.id} className="px-2 py-1 rounded-lg border border-slate-200/80 bg-slate-50/60 text-[10px] leading-tight">
                          <div className="flex items-center justify-between gap-1.5 font-mono">
                            <div className="flex items-center gap-1.5 min-w-0">
                              <span className="font-bold text-slate-800 shrink-0">{log.candle_time_ist}</span>
                              <span className="text-slate-500 truncate">
                                O:{Number(log.straddle_open).toFixed(1)} H:{Number(log.straddle_high).toFixed(1)} C:<strong className={isBelow ? 'text-emerald-700' : 'text-rose-700'}>{Number(log.straddle_close).toFixed(1)}</strong>
                                {' '}VW:<strong className="text-purple-700">{Number(log.curr_day_vwap).toFixed(1)}</strong>
                              </span>
                            </div>
                            <span className={`text-[8.5px] font-mono font-black px-1 py-0.2 rounded border shrink-0 ${badgeCls}`}>
                              {log.decision}
                            </span>
                          </div>
                          <div className="text-[10px] text-slate-700 mt-0.5 flex items-baseline justify-between gap-2">
                            <span className="leading-snug">{log.reason}</span>
                            <span className="font-mono text-[9px] text-slate-400 shrink-0">{log.position_before}→{log.position_after}</span>
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              )}

              {/* Tab 2: Paper/Real Trade Ledger (Combined Day P&L & Ongoing/Completed Trades) */}
              {rightTab === 'TRADES' && (() => {
                const tradesList = tradesScope === 'ALL' ? allTodayTrades : displayedTrades;
                return (
                <div className="space-y-1.5 max-h-[430px] overflow-y-auto pr-0.5">
                  {/* Combined Day P&L Strip (All Trades Taken Today) */}
                  <div className="bg-slate-900 text-white p-2 rounded-xl space-y-1">
                    <div className="flex items-center justify-between text-[10px]">
                      <span className="font-bold uppercase tracking-wider text-slate-300">Combined Day P&amp;L (NIFTY + SENSEX)</span>
                      <span className="font-mono text-slate-300">{combinedPnlSummary.trades_count} Trades</span>
                    </div>
                    <div className="grid grid-cols-3 gap-1.5 text-center text-[10px] font-mono">
                      <div className="bg-white/5 rounded-lg py-0.5">
                        <span className="text-slate-400 block font-sans text-[9px]">Realized</span>
                        <strong className={combinedPnlSummary.realized >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                          {combinedPnlSummary.realized >= 0 ? '+' : ''}₹{combinedPnlSummary.realized.toFixed(0)}
                        </strong>
                      </div>
                      <div className="bg-white/5 rounded-lg py-0.5">
                        <span className="text-slate-400 block font-sans text-[9px]">Unrealized</span>
                        <strong className={combinedPnlSummary.unrealized >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                          {combinedPnlSummary.unrealized >= 0 ? '+' : ''}₹{combinedPnlSummary.unrealized.toFixed(0)}
                        </strong>
                      </div>
                      <div className="bg-white/10 rounded-lg py-0.5">
                        <span className="text-slate-300 block font-sans text-[9px]">Day Total</span>
                        <strong className={combinedPnlSummary.total >= 0 ? 'text-emerald-300' : 'text-rose-300'}>
                          {combinedPnlSummary.total >= 0 ? '+' : ''}₹{combinedPnlSummary.total.toFixed(2)}
                        </strong>
                      </div>
                    </div>
                  </div>

                  {/* Scope Toggle: All Today vs Selected Underlying */}
                  <div className="flex items-center justify-between gap-2 text-[10px] font-bold">
                    <div className="flex bg-slate-100 p-0.5 rounded-lg border border-slate-200 w-full">
                      <button
                        type="button"
                        onClick={() => setTradesScope('ALL')}
                        className={`flex-1 py-1 rounded-md cursor-pointer transition-all ${
                          tradesScope === 'ALL' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500'
                        }`}
                      >
                        All Today ({allTodayTrades.length})
                      </button>
                      <button
                        type="button"
                        onClick={() => setTradesScope('SELECTED')}
                        className={`flex-1 py-1 rounded-md cursor-pointer transition-all ${
                          tradesScope === 'SELECTED' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500'
                        }`}
                      >
                        {underlying} ({displayedTrades.length}) • {currentPnlSummary.total >= 0 ? '+' : ''}₹{currentPnlSummary.total.toFixed(0)}
                      </button>
                    </div>
                  </div>

                  {tradesList.length === 0 ? (
                    <div className="py-8 text-center text-xs text-slate-400 font-medium">
                      No trades placed yet today.
                    </div>
                  ) : (
                    tradesList.map((t) => {
                      const isClosed = t.status === 'CLOSED';
                      const tIsReal = (t.trade_mode === 'REAL' || t.is_paper === 0);
                      const wsLegLtp = straddleLive?.[t.underlying]?.straddle_ltp;
                      const curLiveP = (!isClosed && wsLegLtp > 0)
                        ? Number(wsLegLtp)
                        : ((!isClosed && t.underlying === underlying && liveStraddleLtp > 0)
                          ? Number(liveStraddleLtp)
                          : Number(t.current_straddle_price || t.entry_straddle_price));
                      const pnl = isClosed
                        ? Number(t.realized_pnl || 0)
                        : ((t.side === 'SELL' ? (Number(t.entry_straddle_price) - curLiveP) : (curLiveP - Number(t.entry_straddle_price))) * Number(t.quantity || 0));
                      return (
                        <div key={t.id} className="p-2 rounded-xl border border-slate-200 bg-white text-[10px] space-y-1 shadow-2xs">
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-1">
                              <span className={`text-[8.5px] font-mono font-black px-1 py-0.2 rounded ${
                                tIsReal ? 'bg-rose-600 text-white' : 'bg-slate-200 text-slate-700'
                              }`}>
                                {tIsReal ? 'REAL' : 'PPR'}
                              </span>
                              <span className={`text-[8.5px] font-mono font-black px-1 py-0.2 rounded ${
                                t.side === 'SELL' ? 'bg-rose-100 text-rose-800' : 'bg-emerald-100 text-emerald-800'
                              }`}>
                                {t.side}
                              </span>
                              <span className="font-mono font-bold text-slate-900">
                                {t.underlying} {t.strike} ({t.lots}L)
                              </span>
                              <span className="text-[8.5px] font-mono px-1 rounded bg-purple-50 text-purple-700 border border-purple-200">
                                {t.mode}
                              </span>
                            </div>
                            <span className={`font-mono font-black text-[11px] ${pnl >= 0 ? 'text-emerald-600' : 'text-rose-600'}`}>
                              {pnl >= 0 ? '+' : ''}₹{pnl.toFixed(2)}
                            </span>
                          </div>

                          <div className="grid grid-cols-2 gap-1.5 text-[10px] font-mono text-slate-600 bg-slate-50 px-1.5 py-1 rounded-lg">
                            <div>
                              <span className="text-slate-400 block font-sans text-[9px]">Entry ({t.entry_time_ist})</span>
                              <strong>₹{Number(t.entry_straddle_price).toFixed(2)}</strong>
                              <span className="text-slate-400"> (VW {Number(t.entry_vwap || 0).toFixed(1)})</span>
                            </div>
                            <div>
                              <span className="text-slate-400 block font-sans text-[9px]">
                                {isClosed ? `Exit (${t.exit_time_ist})` : 'Live LTP'}
                              </span>
                              <strong>₹{Number(isClosed ? t.exit_straddle_price : curLiveP).toFixed(2)}</strong>
                              {isClosed && t.exit_vwap ? (
                                <span className="text-slate-400"> (VW {Number(t.exit_vwap).toFixed(1)})</span>
                              ) : null}
                            </div>
                          </div>

                          {tIsReal && (t.ce_entry_order_id || t.pe_entry_order_id) && (
                            <div className="font-mono text-[9px] text-slate-500 flex flex-wrap gap-x-2">
                              {t.ce_entry_order_id && <span>En CE#{t.ce_entry_order_id}</span>}
                              {t.pe_entry_order_id && <span>PE#{t.pe_entry_order_id}</span>}
                              {t.ce_exit_order_id && <span>• Ex CE#{t.ce_exit_order_id}</span>}
                              {t.pe_exit_order_id && <span>PE#{t.pe_exit_order_id}</span>}
                            </div>
                          )}

                          {!isClosed && (
                            <button
                              type="button"
                              disabled={actionLoading}
                              onClick={() => handleSquareOffTrade(t.id)}
                              className="w-full py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 font-bold text-[10px] cursor-pointer"
                            >
                              Square Off {tIsReal ? 'REAL' : 'Paper'} Trade
                            </button>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
                );
              })()}

              {/* Tab 3: SEBI Algo Order Audit Trail (Every Broker/Paper Leg Order + Reason) */}
              {rightTab === 'AUDIT' && (() => {
                const filteredAudits = auditLogs.filter((a) => auditFilterMode === 'ALL' || a.execution_mode === auditFilterMode);
                return (
                <div className="space-y-1.5 max-h-[430px] overflow-y-auto pr-0.5">
                  <div className="flex items-center justify-between gap-1.5 bg-slate-50 border border-slate-200 rounded-lg p-1.5">
                    <div className="flex gap-1 text-[9.5px] font-bold">
                      {['ALL', 'REAL', 'PAPER'].map((m) => (
                        <button
                          key={m}
                          type="button"
                          onClick={() => setAuditFilterMode(m)}
                          className={`px-2 py-0.5 rounded cursor-pointer ${
                            auditFilterMode === m ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-200'
                          }`}
                        >
                          {m}
                        </button>
                      ))}
                    </div>
                    <button
                      type="button"
                      onClick={handleDownloadAuditCsv}
                      className="flex items-center gap-1 px-2 py-0.5 rounded bg-blue-600 hover:bg-blue-700 text-white text-[9.5px] font-bold cursor-pointer"
                    >
                      <Download className="w-3 h-3" />
                      <span>Export SEBI CSV</span>
                    </button>
                  </div>

                  {filteredAudits.length === 0 ? (
                    <div className="py-8 text-center text-xs text-slate-400 font-medium">
                      No SEBI order audit records yet for selected filter.
                    </div>
                  ) : (
                    filteredAudits.map((a) => (
                      <div key={a.id} className="px-2 py-1 rounded-lg border border-slate-200 bg-slate-50/70 text-[10px] space-y-0.5">
                        <div className="flex items-center justify-between gap-1 font-mono">
                          <div className="flex items-center gap-1">
                            <span className={`text-[8.5px] font-black px-1 rounded ${a.execution_mode === 'REAL' ? 'bg-rose-600 text-white' : 'bg-purple-100 text-purple-800'}`}>
                              {a.execution_mode}
                            </span>
                            <span className={`font-bold ${a.transaction_type === 'S' ? 'text-rose-700' : 'text-emerald-700'}`}>
                              {a.transaction_type === 'S' ? 'SELL' : 'BUY'} {a.trading_symbol}
                            </span>
                            <span className="text-slate-500">({a.quantity})</span>
                          </div>
                          <span className={`text-[8.5px] font-black px-1 rounded border ${
                            ['EXECUTED', 'PLACED'].includes(a.order_status) ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                            : (a.order_status === 'PAPER_SIMULATED' ? 'bg-slate-100 text-slate-700 border-slate-300' : 'bg-rose-50 text-rose-700 border-rose-200')
                          }`}>
                            {a.order_status}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center justify-between gap-x-2 font-mono text-[9px] text-slate-500">
                          <span>{a.created_at?.replace('T', ' ').slice(0, 23)} IST</span>
                          <span>Algo: <strong>{a.algo_id}</strong></span>
                          <span>Fill: <strong>₹{Number(a.fill_price || 0).toFixed(2)}</strong></span>
                          {a.broker_order_id && <span>Ord#: <strong>{a.broker_order_id}</strong></span>}
                          {a.client_static_ip && <span>IP: {a.client_static_ip}</span>}
                        </div>
                        <p className="text-[10px] text-slate-700 leading-snug">
                          <strong>Reason:</strong> {a.signal_reason}
                        </p>
                      </div>
                    ))
                  )}
                </div>
                );
              })()}

              {/* Tab 4: 9:20 Straddle Algo Audit Logs & Trades */}
              {rightTab === 'ALGO920' && (
                <div className="space-y-1.5 max-h-[430px] overflow-y-auto pr-0.5">
                  {(!algo920State?.logs || algo920State.logs.length === 0) ? (
                    <div className="py-8 text-center text-xs text-slate-400 font-medium">
                      No 9:20 Algo events logged yet for {underlying}.
                    </div>
                  ) : (
                    algo920State.logs.map((l) => (
                      <div key={l.id} className="px-2 py-1.5 rounded-lg border border-slate-200 bg-slate-50/70 text-[10px] space-y-0.5">
                        <div className="flex items-center justify-between gap-1 font-mono">
                          <span className="font-bold text-slate-800">{l.event_time_ist}</span>
                          <span className="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-800 font-black text-[9px]">
                            {l.decision}
                          </span>
                        </div>
                        <div className="flex items-center justify-between font-mono text-[9.5px] text-slate-600">
                          <span>ATM {l.strike} • Strad ₹{Number(l.straddle_price).toFixed(2)}</span>
                          <span>SL ₹{Number(l.sl_price).toFixed(2)}</span>
                        </div>
                        <p className="text-[10px] text-slate-700 leading-snug">{l.reason}</p>
                      </div>
                    ))
                  )}
                </div>
              )}

            </div>
          </div>

        </div>

        {/* FULL-WIDTH UNIFIED CE & PE SPLIT TRADINGVIEW CHART + SCALPING CONTROLS */}
        <div className="w-full bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
          <div className="grid grid-cols-1 lg:grid-cols-2 border-b border-slate-100">
            <div className="flex items-center justify-between px-4 py-2 border-b lg:border-b-0 lg:border-r border-slate-100">
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded text-[10px] font-black bg-emerald-50 text-emerald-700 border border-emerald-200">CE</span>
                <span className="text-xs font-black text-slate-900">{chartData?.ce_strike || '--'} CE</span>
                <span className="text-[10px] font-mono text-slate-500">{chartData?.ce_symbol || ''}</span>
              </div>
              <span className="text-sm font-black font-mono text-slate-900">₹{Number(liveCeLtp || 0).toFixed(2)}</span>
            </div>
            <div className="flex items-center justify-between px-4 py-2">
              <div className="flex items-center gap-2">
                <span className="px-2 py-0.5 rounded text-[10px] font-black bg-rose-50 text-rose-700 border border-rose-200">PE</span>
                <span className="text-xs font-black text-slate-900">{chartData?.pe_strike || '--'} PE</span>
                <span className="text-[10px] font-mono text-slate-500">{chartData?.pe_symbol || ''}</span>
              </div>
              <span className="text-sm font-black font-mono text-slate-900">₹{Number(livePeLtp || 0).toFixed(2)}</span>
            </div>
          </div>

          <TradingViewSplitOptionChart
            ceSymbol={chartData?.ce_symbol}
            peSymbol={chartData?.pe_symbol}
            ceCandles={chartData?.ce_candles || []}
            peCandles={chartData?.pe_candles || []}
            liveCeLtp={liveCeLtp}
            livePeLtp={livePeLtp}
            liveBar={wsObj?.live_bar || null}
            timeframe={timeframe}
            darkMode={darkMode}
            height={480}
            ceOpenPos={scalpState?.ce_open || null}
            peOpenPos={scalpState?.pe_open || null}
            onExitAll={handleScalpExitAll}
            onSetSl={handleScalpSetSl}
          />

          <div className="grid grid-cols-1 lg:grid-cols-2 border-t border-slate-100">
            <div className="p-2.5 border-b lg:border-b-0 lg:border-r border-slate-100 flex items-center gap-2">
              <button type="button" disabled={actionLoading} onClick={() => handleScalpBuy('CE')} className="flex-1 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-black cursor-pointer">
                ↗ BUY {scalpState?.ce_open ? '+1L' : 'CE'}
              </button>
              <button type="button" disabled={actionLoading || !scalpState?.ce_open} onClick={() => handleScalpSell('CE')} className="flex-1 py-2 rounded-xl bg-rose-600 hover:bg-rose-700 disabled:opacity-40 text-white text-xs font-black cursor-pointer">
                ↘ SELL -1L
              </button>
              <button type="button" disabled={actionLoading || !scalpState?.ce_open} onClick={() => handleScalpExitAll('CE')} className="px-3 py-2 rounded-xl bg-slate-700 hover:bg-slate-800 disabled:opacity-40 text-white text-xs font-black cursor-pointer">
                EXIT
              </button>
            </div>
            <div className="p-2.5 flex items-center gap-2">
              <button type="button" disabled={actionLoading} onClick={() => handleScalpBuy('PE')} className="flex-1 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-black cursor-pointer">
                ↗ BUY {scalpState?.pe_open ? '+1L' : 'PE'}
              </button>
              <button type="button" disabled={actionLoading || !scalpState?.pe_open} onClick={() => handleScalpSell('PE')} className="flex-1 py-2 rounded-xl bg-rose-600 hover:bg-rose-700 disabled:opacity-40 text-white text-xs font-black cursor-pointer">
                ↘ SELL -1L
              </button>
              <button type="button" disabled={actionLoading || !scalpState?.pe_open} onClick={() => handleScalpExitAll('PE')} className="px-3 py-2 rounded-xl bg-slate-700 hover:bg-slate-800 disabled:opacity-40 text-white text-xs font-black cursor-pointer">
                EXIT
              </button>
            </div>
          </div>
        </div>

        {/* FULL-WIDTH SCALPING P&L SUMMARY & LEDGER (TODAY + HISTORICAL ANALYTICS) */}
        <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-100">
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="text-base font-black text-slate-900">
                {underlying} CE / PE Scalping P&amp;L &amp; Ledger
              </h2>
              {(() => {
                const ceOpen = scalpState?.ce_open;
                const peOpen = scalpState?.pe_open;
                const ceEntry = Number(ceOpen?.avg_entry_price ?? ceOpen?.entry_price ?? 0);
                const peEntry = Number(peOpen?.avg_entry_price ?? peOpen?.entry_price ?? 0);
                const ceMtm = ceOpen && liveCeLtp > 0 && ceEntry > 0 ? (Number(liveCeLtp) - ceEntry) * Number(ceOpen.quantity || 0) : 0;
                const peMtm = peOpen && livePeLtp > 0 && peEntry > 0 ? (Number(livePeLtp) - peEntry) * Number(peOpen.quantity || 0) : 0;
                const liveOpenMtm = (ceOpen || peOpen) ? (ceMtm + peMtm) : Number(scalpState?.pnl_summary?.unrealized || 0);
                const realized = Number(scalpState?.pnl_summary?.realized || 0);
                const liveTotal = realized + liveOpenMtm;
                return (
                  <div className="flex flex-wrap items-center gap-2 text-sm font-mono">
                    <span className={`px-3 py-1 rounded-lg border font-black text-base ${liveTotal >= 0 ? 'bg-emerald-50 border-emerald-200 text-emerald-700' : 'bg-rose-50 border-rose-200 text-rose-700'}`}>
                      Today Net: {liveTotal >= 0 ? '+' : ''}₹{liveTotal.toFixed(2)}
                    </span>
                    <span className="px-2.5 py-1 rounded-lg bg-slate-50 border border-slate-200 text-slate-700">
                      Realized: <strong>{realized >= 0 ? '+' : ''}₹{realized.toFixed(2)}</strong>
                    </span>
                    <span className={`px-2.5 py-1 rounded-lg border ${liveOpenMtm >= 0 ? 'bg-emerald-50/50 border-emerald-200 text-emerald-700' : 'bg-rose-50/50 border-rose-200 text-rose-700'}`}>
                      Open MTM: <strong>{liveOpenMtm >= 0 ? '+' : ''}₹{liveOpenMtm.toFixed(2)}</strong>
                    </span>
                  </div>
                );
              })()}
            </div>

            <div className="flex bg-slate-100 p-0.5 rounded-lg border border-slate-200 text-xs font-bold">
              <button
                type="button"
                onClick={() => setScalpTab('TODAY')}
                className={`px-3 py-1 rounded-md cursor-pointer ${scalpTab === 'TODAY' ? 'bg-blue-600 text-white' : 'text-slate-600 hover:text-slate-900'}`}
              >
                Today&apos;s Ledger ({scalpState?.today_trades?.length || 0})
              </button>
              <button
                type="button"
                onClick={() => setScalpTab('HISTORY')}
                className={`px-3 py-1 rounded-md cursor-pointer ${scalpTab === 'HISTORY' ? 'bg-blue-600 text-white' : 'text-slate-600 hover:text-slate-900'}`}
              >
                Historical Trades &amp; Analytics
              </button>
            </div>
          </div>

          {scalpTab === 'TODAY' ? (
            (!scalpState?.today_trades || scalpState.today_trades.length === 0) ? (
              <p className="text-xs text-slate-400 text-center py-4">No CE/PE scalp trades placed today yet.</p>
            ) : (
              <div className="overflow-x-auto border border-slate-200 rounded-xl">
                <table className="w-full text-left text-[11px] font-mono">
                  <thead className="bg-slate-50 text-[10px] font-sans uppercase text-slate-500 border-b border-slate-200">
                    <tr>
                      <th className="px-3 py-2">Contract</th>
                      <th className="px-3 py-2">Mode</th>
                      <th className="px-3 py-2 text-right">Lots (Qty)</th>
                      <th className="px-3 py-2 text-right">Avg Entry</th>
                      <th className="px-3 py-2 text-right">SL</th>
                      <th className="px-3 py-2 text-right">Exit</th>
                      <th className="px-3 py-2">Status</th>
                      <th className="px-3 py-2 text-right">P&amp;L</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {scalpState.today_trades.map((t) => {
                      const p = t.status === 'OPEN' ? Number(t.unrealized_pnl || 0) : Number(t.realized_pnl || 0);
                      return (
                        <tr key={t.id} className="hover:bg-slate-50">
                          <td className="px-3 py-1.5 font-bold text-slate-900">{t.trading_symbol}</td>
                          <td className="px-3 py-1.5">{t.trade_mode}</td>
                          <td className="px-3 py-1.5 text-right">{t.lots}L ({t.quantity})</td>
                          <td className="px-3 py-1.5 text-right">₹{Number(t.avg_entry_price || 0).toFixed(2)}</td>
                          <td className="px-3 py-1.5 text-right">{t.sl_price > 0 ? `₹${Number(t.sl_price).toFixed(1)}` : '--'}</td>
                          <td className="px-3 py-1.5 text-right">{t.exit_price ? `₹${Number(t.exit_price).toFixed(2)}` : '--'}</td>
                          <td className="px-3 py-1.5">
                            <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${t.status === 'OPEN' ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-600'}`}>
                              {t.status}
                            </span>
                          </td>
                          <td className={`px-3 py-1.5 text-right font-black ${p >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                            {p >= 0 ? '+' : ''}₹{p.toFixed(2)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )
          ) : (
            <div className="space-y-3">
              {/* Historical Scalp Analytics KPIs */}
              <div className="grid grid-cols-2 sm:grid-cols-6 gap-2">
                <div className="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                  <span className="text-[10px] font-bold text-slate-500 block">Total Scalp P&amp;L</span>
                  <span className={`text-sm font-black font-mono ${(scalpHistory?.summary?.total_pnl || 0) >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                    {(scalpHistory?.summary?.total_pnl || 0) >= 0 ? '+' : ''}₹{Number(scalpHistory?.summary?.total_pnl || 0).toFixed(2)}
                  </span>
                </div>
                <div className="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                  <span className="text-[10px] font-bold text-slate-500 block">Win Rate</span>
                  <span className="text-sm font-black font-mono text-slate-900">
                    {scalpHistory?.summary?.win_rate ?? 0}% ({scalpHistory?.summary?.wins || 0}W/{scalpHistory?.summary?.losses || 0}L)
                  </span>
                </div>
                <div className="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                  <span className="text-[10px] font-bold text-slate-500 block">CE / PE P&amp;L</span>
                  <span className="text-xs font-black font-mono text-slate-800">
                    ₹{Number(scalpHistory?.summary?.ce_pnl || 0).toFixed(0)} / ₹{Number(scalpHistory?.summary?.pe_pnl || 0).toFixed(0)}
                  </span>
                </div>
                <div className="p-2.5 rounded-xl bg-slate-50 border border-slate-200">
                  <span className="text-[10px] font-bold text-slate-500 block">Avg Trade P&amp;L</span>
                  <span className="text-sm font-black font-mono text-slate-900">₹{Number(scalpHistory?.summary?.avg_pnl || 0).toFixed(2)}</span>
                </div>
                <div className="p-2.5 rounded-xl bg-emerald-50 border border-emerald-200">
                  <span className="text-[10px] font-bold text-emerald-700 block">Best Trade</span>
                  <span className="text-sm font-black font-mono text-emerald-800">+₹{Number(scalpHistory?.summary?.best_pnl || 0).toFixed(2)}</span>
                </div>
                <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200">
                  <span className="text-[10px] font-bold text-rose-700 block">Worst Trade</span>
                  <span className="text-sm font-black font-mono text-rose-800">₹{Number(scalpHistory?.summary?.worst_pnl || 0).toFixed(2)}</span>
                </div>
              </div>

              {(!scalpHistory?.trades || scalpHistory.trades.length === 0) ? (
                <p className="text-xs text-slate-400 text-center py-4">No closed historical scalp trades in the last 30 days.</p>
              ) : (
                <div className="overflow-x-auto border border-slate-200 rounded-xl">
                  <table className="w-full text-left text-[11px] font-mono">
                    <thead className="bg-slate-50 text-[10px] font-sans uppercase text-slate-500 border-b border-slate-200">
                      <tr>
                        <th className="px-3 py-2">Entry</th>
                        <th className="px-3 py-2">Exit</th>
                        <th className="px-3 py-2">Contract</th>
                        <th className="px-3 py-2">Mode</th>
                        <th className="px-3 py-2 text-right">Avg Entry</th>
                        <th className="px-3 py-2 text-right">Exit Px</th>
                        <th className="px-3 py-2 text-right">Realized P&amp;L</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {scalpHistory.trades.map((t) => {
                        const p = Number(t.realized_pnl || 0);
                        return (
                          <tr key={t.id} className="hover:bg-slate-50">
                            <td className="px-3 py-1.5 text-slate-600">{t.entry_time_ist}</td>
                            <td className="px-3 py-1.5 text-slate-600">{t.exit_time_ist}</td>
                            <td className="px-3 py-1.5 font-bold text-slate-900">{t.trading_symbol}</td>
                            <td className="px-3 py-1.5">{t.trade_mode}</td>
                            <td className="px-3 py-1.5 text-right">₹{Number(t.avg_entry_price || 0).toFixed(2)}</td>
                            <td className="px-3 py-1.5 text-right">₹{Number(t.exit_price || 0).toFixed(2)}</td>
                            <td className={`px-3 py-1.5 text-right font-black ${p >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                              {p >= 0 ? '+' : ''}₹{p.toFixed(2)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>

      </main>

      {/* Strategy Rules, Kotak Rate Limits & SEBI Audit Specification Modal */}
      {showRulesModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-2xl w-full max-h-[85vh] flex flex-col overflow-hidden">
            <div className="flex items-center justify-between px-4 py-3 border-b border-slate-200 bg-slate-50">
              <div className="flex items-center gap-2">
                <BookOpen className="w-4 h-4 text-blue-600" />
                <h3 className="text-sm font-black text-slate-900">ATM Straddle Algo Rules, Broker Limits &amp; SEBI Compliance</h3>
              </div>
              <button type="button" onClick={() => setShowRulesModal(false)} className="p-1 rounded-lg hover:bg-slate-200 text-slate-500 cursor-pointer">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-4 overflow-y-auto space-y-3 text-xs text-slate-700">
              <div className="p-3 rounded-xl bg-blue-50/70 border border-blue-200 space-y-1">
                <h4 className="font-black text-blue-950">1. Straddle Chart &amp; Anchoring Rules</h4>
                <ul className="list-disc pl-4 space-y-0.5 text-[11px]">
                  <li>ATM strike is anchored to the day&apos;s <strong>09:15 IST Index Open</strong> once the market passes <strong>09:16 IST</strong> (before 09:16 IST, engine &amp; chart stay in Waiting state without plotting previous day&apos;s ATM).</li>
                  <li>Charts &amp; 1m evaluation logs automatically refresh every night at <strong>00:00 IST</strong> while preserving closed trade history (Past Performance P&amp;L) and SEBI audit records.</li>
                  <li>Candles fetched directly from Kotak Neo Historical API (`market-data/1.0/historical/details`) for Prev Working Day + Current Day (`09:15–15:29`), refreshed at 1m intervals in RAM (zero SQLite option candle storage).</li>
                  <li>VWAP Source: <strong>(Open + Close) / 2</strong>. Prev VWAP anchors from Prev Working Day open; Curr VWAP resets at 09:15 today.</li>
                </ul>
              </div>
              <div className="p-3 rounded-xl bg-emerald-50/70 border border-emerald-200 space-y-1">
                <h4 className="font-black text-emerald-950">2. Autonomous 1-Minute Entry, Exit &amp; Intraday Rules</h4>
                <ul className="list-disc pl-4 space-y-0.5 text-[11px]">
                  <li><strong>Entry &amp; Re-entry (SELL):</strong> Once Straddle closes below Current-Day VWAP (`Close &lt; VWAP`), wait for <strong>2 full RED 1m candles</strong> closed completely below VWAP (`Close &lt; Open` AND `High &lt; VWAP`). Intermediate green or wick-touching bars below VWAP do not reset the count (can be 2nd, 3rd, or later red candle). Closing strictly above VWAP resets the counter.</li>
                  <li><strong>Exit:</strong> Exit active Short Straddle when <strong>2 consecutive 1m candles</strong> close strictly above Current-Day VWAP (`Close &gt; VWAP`).</li>
                  <li><strong>3:15 PM Intraday Cutoff:</strong> All open trades (`AUTO` &amp; `MANUAL`, `PAPER` &amp; `REAL`) automatically square off at <strong>15:15 IST</strong>; no new entries allowed at or after 15:15 IST.</li>
                </ul>
              </div>
              <div className="p-3 rounded-xl bg-amber-50/70 border border-amber-200 space-y-1">
                <h4 className="font-black text-amber-950">3. Kotak Neo API Rate Limits &amp; SEBI Algo Audit (SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013)</h4>
                <ul className="list-disc pl-4 space-y-0.5 text-[11px]">
                  <li><strong>Kotak Historical API:</strong> ~1 req/sec sustained limit (`1.05s` paced lock); 1m–5m max 30 days/call, 10m–15m 60 days, 30m–60m 90 days, D/W 180 days.</li>
                  <li><strong>Kotak Quotes API:</strong> 25 req/sec, max 50 instruments per batch call (`get_batch_quotes`).</li>
                  <li><strong>Kotak Order API &amp; SEBI OPS Threshold:</strong> Broker allows up to 10 orders/sec (~10,000 orders/day); our engine throttles to <strong>≤ 8 orders/sec</strong> cleanly under SEBI&apos;s 10 OPS self-coded threshold.</li>
                  <li><strong>SEBI Audit Trail (`algo_order_audit_log`):</strong> Every REAL and PAPER leg order logs millisecond IST timestamp, Unique `Algo ID`, Origin Static IP, Client Order Tag, Broker Order ID, Fill Price, full parameter snapshot JSON, and exact <strong>Signal Reason Why Order Was Sent</strong> (exportable CSV for 5-year archiving).</li>
                </ul>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Past Performance P&L Modal */}
      {showPastPnlModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/55 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-4xl w-full max-h-[88vh] flex flex-col overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3 border-b border-slate-200 bg-slate-50">
              <div className="flex items-center gap-2">
                <Trophy className="w-4 h-4 text-emerald-600" />
                <h3 className="text-sm font-black text-slate-900">Straddle Algo Past Performance P&amp;L</h3>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { label: '7D', val: 7 },
                  { label: '30D', val: 30 },
                  { label: '90D', val: 90 },
                  { label: 'ALL', val: 0 }
                ].map((opt) => (
                  <button
                    key={opt.label}
                    type="button"
                    onClick={() => setPastPnlDays(opt.val)}
                    className={`px-2 py-0.5 rounded text-[11px] font-bold border cursor-pointer ${
                      pastPnlDays === opt.val
                        ? 'bg-slate-900 text-white border-slate-900'
                        : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-100'
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
                <select
                  value={pastPnlUnd}
                  onChange={(e) => setPastPnlUnd(e.target.value)}
                  className="text-[11px] font-bold px-2 py-0.5 rounded border border-slate-200 bg-white text-slate-700 cursor-pointer"
                >
                  <option value="">All Indices</option>
                  <option value="NIFTY">NIFTY</option>
                  <option value="SENSEX">SENSEX</option>
                </select>
                <button
                  type="button"
                  onClick={() => setShowPastPnlModal(false)}
                  className="p-1 rounded-lg hover:bg-slate-200 text-slate-500 cursor-pointer ml-1"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            <div className="p-4 overflow-y-auto space-y-4">
              {pastPnlLoading && !pastPnlData ? (
                <div className="py-12 text-center text-xs font-bold text-slate-500 flex items-center justify-center gap-2">
                  <RefreshCw className="w-4 h-4 animate-spin text-blue-600" />
                  <span>Loading historical straddle performance...</span>
                </div>
              ) : (
                <>
                  {/* KPI Summary Cards */}
                  <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
                    <div className={`p-3 rounded-xl border ${(pastPnlData?.summary?.total_realized_pnl || 0) >= 0 ? 'bg-emerald-50/70 border-emerald-200' : 'bg-rose-50/70 border-rose-200'}`}>
                      <span className="text-[10px] font-bold uppercase text-slate-500 block">Net Realized P&amp;L</span>
                      <span className={`text-sm font-black font-mono ${(pastPnlData?.summary?.total_realized_pnl || 0) >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                        {(pastPnlData?.summary?.total_realized_pnl || 0) >= 0 ? '+' : ''}₹{Number(pastPnlData?.summary?.total_realized_pnl || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                      </span>
                    </div>
                    <div className="p-3 rounded-xl border border-slate-200 bg-slate-50">
                      <span className="text-[10px] font-bold uppercase text-slate-500 block">NIFTY P&amp;L</span>
                      <span className={`text-sm font-black font-mono ${(pastPnlData?.summary?.nifty_pnl || 0) >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                        {(pastPnlData?.summary?.nifty_pnl || 0) >= 0 ? '+' : ''}₹{Number(pastPnlData?.summary?.nifty_pnl || 0).toFixed(2)}
                      </span>
                    </div>
                    <div className="p-3 rounded-xl border border-slate-200 bg-slate-50">
                      <span className="text-[10px] font-bold uppercase text-slate-500 block">SENSEX P&amp;L</span>
                      <span className={`text-sm font-black font-mono ${(pastPnlData?.summary?.sensex_pnl || 0) >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                        {(pastPnlData?.summary?.sensex_pnl || 0) >= 0 ? '+' : ''}₹{Number(pastPnlData?.summary?.sensex_pnl || 0).toFixed(2)}
                      </span>
                    </div>
                    <div className="p-3 rounded-xl border border-slate-200 bg-slate-50">
                      <span className="text-[10px] font-bold uppercase text-slate-500 block">Win Rate</span>
                      <span className="text-sm font-black font-mono text-slate-900">
                        {pastPnlData?.summary?.win_rate ?? 0}% <span className="text-[10px] text-slate-500 font-normal">({pastPnlData?.summary?.winning_trades || 0}W/{pastPnlData?.summary?.losing_trades || 0}L)</span>
                      </span>
                    </div>
                    <div className="p-3 rounded-xl border border-slate-200 bg-slate-50">
                      <span className="text-[10px] font-bold uppercase text-slate-500 block">Best / Worst</span>
                      <span className="text-[11px] font-mono font-bold block text-emerald-700">
                        +{Number(pastPnlData?.summary?.best_trade_pnl || 0).toFixed(0)} / <span className="text-rose-700">{Number(pastPnlData?.summary?.worst_trade_pnl || 0).toFixed(0)}</span>
                      </span>
                    </div>
                  </div>

                  {/* Modal Tabs */}
                  <div className="flex items-center gap-2 border-b border-slate-200 pb-2 text-xs font-bold">
                    <button
                      type="button"
                      onClick={() => setPastPnlTab('DAILY')}
                      className={`px-3 py-1 rounded-lg cursor-pointer ${
                        pastPnlTab === 'DAILY' ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                      }`}
                    >
                      Daily Breakdown ({pastPnlData?.days_breakdown?.length || 0})
                    </button>
                    <button
                      type="button"
                      onClick={() => setPastPnlTab('TRADES')}
                      className={`px-3 py-1 rounded-lg cursor-pointer ${
                        pastPnlTab === 'TRADES' ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                      }`}
                    >
                      Closed Trades History ({pastPnlData?.trades?.length || 0})
                    </button>
                  </div>

                  {pastPnlTab === 'DAILY' ? (
                    (!pastPnlData?.days_breakdown || pastPnlData.days_breakdown.length === 0) ? (
                      <p className="text-xs text-slate-400 text-center py-8">No closed straddle trades recorded in this period yet.</p>
                    ) : (
                      <div className="overflow-x-auto border border-slate-200 rounded-xl">
                        <table className="w-full text-left text-xs">
                          <thead className="bg-slate-50 text-[10px] uppercase text-slate-500 border-b border-slate-200">
                            <tr>
                              <th className="px-3 py-2">Session Date</th>
                              <th className="px-3 py-2 text-right">Trades</th>
                              <th className="px-3 py-2 text-right">Win %</th>
                              <th className="px-3 py-2 text-right">NIFTY P&amp;L</th>
                              <th className="px-3 py-2 text-right">SENSEX P&amp;L</th>
                              <th className="px-3 py-2 text-right">Combined P&amp;L</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-100 font-mono text-[11px]">
                            {pastPnlData.days_breakdown.map((d) => (
                              <tr key={d.date} className="hover:bg-slate-50">
                                <td className="px-3 py-2 font-sans font-bold text-slate-800">{d.date_label}</td>
                                <td className="px-3 py-2 text-right">{d.trades_count} ({d.wins}W/{d.losses}L)</td>
                                <td className="px-3 py-2 text-right">{d.win_rate}%</td>
                                <td className={`px-3 py-2 text-right font-bold ${d.nifty_pnl >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                                  {d.nifty_pnl >= 0 ? '+' : ''}₹{Number(d.nifty_pnl).toFixed(2)}
                                </td>
                                <td className={`px-3 py-2 text-right font-bold ${d.sensex_pnl >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                                  {d.sensex_pnl >= 0 ? '+' : ''}₹{Number(d.sensex_pnl).toFixed(2)}
                                </td>
                                <td className={`px-3 py-2 text-right font-black ${d.combined_pnl >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                                  {d.combined_pnl >= 0 ? '+' : ''}₹{Number(d.combined_pnl).toFixed(2)}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )
                  ) : (
                    (!pastPnlData?.trades || pastPnlData.trades.length === 0) ? (
                      <p className="text-xs text-slate-400 text-center py-8">No historical closed trades found.</p>
                    ) : (
                      <div className="overflow-x-auto border border-slate-200 rounded-xl">
                        <table className="w-full text-left text-[11px]">
                          <thead className="bg-slate-50 text-[10px] uppercase text-slate-500 border-b border-slate-200">
                            <tr>
                              <th className="px-2.5 py-2">Date</th>
                              <th className="px-2.5 py-2">Index / Strike</th>
                              <th className="px-2.5 py-2">Mode</th>
                              <th className="px-2.5 py-2 text-right">Entry</th>
                              <th className="px-2.5 py-2 text-right">Exit</th>
                              <th className="px-2.5 py-2 text-right">Realized P&amp;L</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-100 font-mono">
                            {pastPnlData.trades.map((tr) => {
                              const p = Number(tr.realized_pnl || 0);
                              return (
                                <tr key={tr.id} className="hover:bg-slate-50">
                                  <td className="px-2.5 py-1.5 font-sans text-slate-700">{tr.trade_date_label}</td>
                                  <td className="px-2.5 py-1.5 font-bold text-slate-900">
                                    {tr.underlying} {tr.strike} ({tr.side})
                                  </td>
                                  <td className="px-2.5 py-1.5">
                                    <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[9px] font-bold">
                                      {tr.trade_mode || 'PAPER'} • {tr.mode}
                                    </span>
                                  </td>
                                  <td className="px-2.5 py-1.5 text-right">₹{Number(tr.entry_straddle_price || 0).toFixed(2)}</td>
                                  <td className="px-2.5 py-1.5 text-right">₹{Number(tr.exit_straddle_price || 0).toFixed(2)}</td>
                                  <td className={`px-2.5 py-1.5 text-right font-black ${p >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
                                    {p >= 0 ? '+' : ''}₹{p.toFixed(2)}
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Confirm Arming REAL BROKER Mode Modal */}
      {confirmRealModal && (
        <div className="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl border-2 border-rose-500 shadow-2xl max-w-md w-full p-5 space-y-3">
            <div className="flex items-center gap-2 text-rose-700">
              <AlertTriangle className="w-5 h-5 shrink-0" />
              <h3 className="text-sm font-black">Enable REAL BROKER Orders for {underlying}?</h3>
            </div>
            <p className="text-xs text-slate-700 leading-relaxed">
              Switching <strong>{underlying}</strong> to <strong>REAL</strong> mode will route real live intraday (<strong>MIS • MKT</strong>) orders for both CE &amp; PE legs directly to your Kotak Neo account when entry/exit/3:15 PM rules fire (or when you click Manual Sell/Buy).
            </p>
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-2.5 text-[11px] font-mono text-slate-600 space-y-0.5">
              <div>SEBI Algo ID: <strong>{currentCfg.algo_id || `SEBI_STRADDLE_${underlying}_V1`}</strong></div>
              <div>Order Rate Cap: <strong>≤ 8 OPS</strong> (SEBI &lt; 10 OPS compliant)</div>
              <div>Audit Logging: <strong>Full Signal + Broker Order ID + Static IP</strong></div>
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setConfirmRealModal(false)} className="px-3 py-1.5 rounded-xl border border-slate-300 text-xs font-bold text-slate-700 hover:bg-slate-100 cursor-pointer">
                Stay in Paper
              </button>
              <button type="button" onClick={confirmArmRealMode} className="px-3.5 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-xs font-black cursor-pointer">
                Arm REAL Broker ({underlying})
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
