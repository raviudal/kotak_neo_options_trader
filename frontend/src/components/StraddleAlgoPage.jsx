import React, { useState, useEffect, useRef, useMemo } from 'react';
import {
  createChart,
  CandlestickSeries,
  LineSeries,
  HistogramSeries,
  createSeriesMarkers,
  LineStyle,
  CrosshairMode
} from 'lightweight-charts';
import {
  ArrowLeft, RefreshCw, Calendar, Activity, Clock, Crosshair, Info,
  BarChart2, Eye, EyeOff, Play, Square, Zap, Hand, TrendingUp,
  TrendingDown, CheckCircle2, AlertTriangle, FileText, ListOrdered, LogOut
} from 'lucide-react';
import { api } from '../services/api';

const TIMEFRAMES = [1, 2, 3, 5, 10];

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
  MANUAL_WATCH: 'bg-slate-100 text-slate-600 border-slate-200',
  MANUAL_HOLD: 'bg-indigo-100 text-indigo-700 border-indigo-200'
};

export default function StraddleAlgoPage({
  onBack,
  niftyData,
  sensexData,
  wsConnected,
  straddleLive = null,
  ltpCache = {}
}) {
  const [underlying, setUnderlying] = useState('NIFTY'); // 'NIFTY' | 'SENSEX'
  const [timeframe, setTimeframe] = useState(1);        // 1, 2, 3, 5, 10 (min)
  const [expiries, setExpiries] = useState([]);
  const [selectedExpiry, setSelectedExpiry] = useState('');

  const [chartData, setChartData] = useState(null);
  const [algoState, setAlgoState] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [actionLoading, setActionLoading] = useState(false);
  const [error, setError] = useState('');
  const [algoMessage, setAlgoMessage] = useState('');
  const [lastUpdated, setLastUpdated] = useState(null);

  // Right-side panel state
  const [rightTab, setRightTab] = useState('LOGS'); // 'LOGS' | 'TRADES'
  const [tradesScope, setTradesScope] = useState('ALL'); // 'ALL' (Combined Day) | 'SELECTED'
  const [lotsInput, setLotsInput] = useState(1);

  // Layer visibility toggles
  const [showPrevVwap, setShowPrevVwap] = useState(true);
  const [showCurrVwap, setShowCurrVwap] = useState(true);
  const [showVolume, setShowVolume] = useState(true);
  const [showTradeMarkers, setShowTradeMarkers] = useState(true);

  // Crosshair hover bar readout
  const [hoveredBar, setHoveredBar] = useState(null);

  // Lightweight-Charts DOM & series refs
  const chartContainerRef = useRef(null);
  const chartInstanceRef = useRef(null);
  const candleSeriesRef = useRef(null);
  const prevVwapSeriesRef = useRef(null);
  const currVwapSeriesRef = useRef(null);
  const volumeSeriesRef = useRef(null);
  const markersPluginRef = useRef(null);
  const barLookupRef = useRef({});
  const shouldFitContentRef = useRef(true);
  const lastCandleBucketRef = useRef(null);
  const lastWsSigRef = useRef('');
  const lastRolloverBucketRef = useRef(0);
  const liveTickCandleRef = useRef(null);
  const reqSeqRef = useRef(0);
  const [liveTickCandle, setLiveTickCandle] = useState(null);

  // 1. Load expiries whenever underlying switches
  useEffect(() => {
    let active = true;
    api.getExpiries(underlying)
      .then((list) => {
        if (!active) return;
        if (Array.isArray(list) && list.length > 0) {
          setExpiries(list);
          setSelectedExpiry(list[0].code);
        } else {
          setExpiries([]);
          setSelectedExpiry('');
        }
      })
      .catch((err) => console.error('Failed to load expiries:', err));
    return () => { active = false; };
  }, [underlying]);

  // 2. Fetch Straddle chart data + Algo state together
  const loadStraddleData = async (isBackground = false) => {
    const reqSeq = ++reqSeqRef.current;
    if (!isBackground) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    if (!isBackground) setError('');
    try {
      const [cRes, sRes] = await Promise.all([
        api.getStraddleAlgoChart(underlying, timeframe, selectedExpiry),
        api.getStraddleAlgoState(underlying)
      ]);
      if (reqSeq !== reqSeqRef.current) return;
      if (cRes && cRes.status === 'success' && Array.isArray(cRes.candles)) {
        setChartData(cRes);
        setLastUpdated(new Date().toLocaleTimeString('en-IN', { hour12: true }));
      } else if (!isBackground) {
        setError(cRes?.message || 'Unable to load straddle chart data.');
      }
      if (sRes && sRes.status === 'success') {
        setAlgoState(sRes);
        const uCfg = sRes.configs?.[underlying];
        if (!isBackground && uCfg?.lots) {
          setLotsInput(uCfg.lots);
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
  }, [underlying, timeframe, selectedExpiry]);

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
    }

    markers.sort((a, b) => a.time - b.time);
    markersPluginRef.current.setMarkers(markers);
  }, [chartData, displayedTrades, showTradeMarkers]);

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
    lots: lotsInput,
    position_status: 'FLAT',
    below_vwap_streak: 0,
    above_vwap_streak: 0
  };
  const isAlgoRunning = Boolean(currentCfg.is_running);
  const execMode = currentCfg.exec_mode || 'AUTO';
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

  // Control Handlers
  const handleStartStop = async () => {
    setActionLoading(true);
    setError('');
    setAlgoMessage('');
    try {
      const res = isAlgoRunning
        ? await api.stopStraddleAlgo({ underlying })
        : await api.startStraddleAlgo({ underlying, lots: lotsInput, expiry_code: selectedExpiry });
      setAlgoState(res);
      setAlgoMessage(
        isAlgoRunning
          ? `${underlying} Straddle Algo stopped. Background monitoring paused for ${underlying}.`
          : `${underlying} Straddle Algo started (${execMode} mode, ${lotsInput} Lot). Monitoring 1m candle closes independently.`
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

  const handleManualTrade = async (action) => {
    setActionLoading(true);
    setError('');
    setAlgoMessage('');
    try {
      const res = await api.placeStraddleManualOrder({
        underlying,
        action,
        lots: lotsInput,
        expiry_code: selectedExpiry
      });
      setAlgoState(res);
      setAlgoMessage(`Manual Paper ${action} order executed for ${underlying} straddle!`);
      setTimeout(() => setAlgoMessage(''), 5000);
    } catch (e) {
      setError(e.message || 'Manual paper trade failed.');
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
      setAlgoMessage(`Paper Trade #${tradeId} squared off cleanly.`);
      setTimeout(() => setAlgoMessage(''), 5000);
    } catch (e) {
      setError(e.message || 'Failed to square off trade.');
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
                  <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded bg-purple-100 text-purple-700 border border-purple-200">
                    100% PAPER MODE • 1m VWAP
                  </span>
                  <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded border flex items-center gap-1 ${
                    wsConnected ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-rose-50 text-rose-700 border-rose-200'
                  }`}>
                    <span className={`w-1.5 h-1.5 rounded-full ${wsConnected ? 'bg-emerald-500 animate-pulse' : 'bg-rose-500'}`} />
                    <span>{wsConnected ? 'WS LIVE' : 'WS OFFLINE'}</span>
                  </span>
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

            {/* Expiry Selector */}
            <div className="flex items-center gap-1.5 bg-slate-50 border border-slate-200 rounded-xl px-2.5 py-1.5 text-xs font-semibold">
              <Calendar className="w-3.5 h-3.5 text-blue-600" />
              <select
                value={selectedExpiry}
                onChange={(e) => setSelectedExpiry(e.target.value)}
                className="bg-transparent text-xs font-bold text-slate-800 focus:outline-none cursor-pointer"
              >
                {expiries.map((exp) => (
                  <option key={exp.code} value={exp.code}>
                    {exp.display || exp.code}
                  </option>
                ))}
              </select>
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
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5">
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
              Anchored ATM Strike
            </span>
            <span className="text-sm font-black font-mono text-amber-950">
              {chartData?.atm_strike || '--'}
            </span>
            <span className="text-[10px] text-amber-700 font-semibold block truncate">
              {chartData?.expiry_display || chartData?.expiry_code || '--'}
            </span>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl p-2.5 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block">
              ATM Straddle (CE + PE)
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
              Combined Day P&amp;L
            </span>
            <span className={`text-sm font-black font-mono ${combinedPnlSummary.total >= 0 ? 'text-emerald-700' : 'text-rose-700'}`}>
              {combinedPnlSummary.total >= 0 ? '+' : ''}₹{combinedPnlSummary.total.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
            </span>
            <span className="text-[10px] text-slate-600 block font-mono truncate">
              {underlying}: {currentPnlSummary.total >= 0 ? '+' : ''}₹{currentPnlSummary.total.toFixed(0)} • {combinedPnlSummary.trades_count} Trades
            </span>
          </div>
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
          
          {/* LEFT: Main Straddle Chart Card */}
          <div className="lg:col-span-8 bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
            
            {/* Chart Toolbar & Live Crosshair Legend */}
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-100">
              <div className="flex flex-wrap items-center gap-2 text-xs font-mono">
                <div className="flex items-center gap-1.5 bg-slate-100 px-2.5 py-1 rounded-lg border border-slate-200 font-bold text-slate-800">
                  <Crosshair className="w-3.5 h-3.5 text-blue-600" />
                  <span>{chartData?.ce_symbol || `${underlying} CE`} + {chartData?.pe_symbol || 'PE'}</span>
                </div>

                {activeBar && (
                  <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11px] bg-slate-50 px-2.5 py-1 rounded-lg border border-slate-200">
                    <span className="font-bold text-slate-700">{activeBar.ist_time}</span>
                    <span>O: <strong className="text-slate-900">{activeBar.open.toFixed(2)}</strong></span>
                    <span>H: <strong className="text-emerald-700">{activeBar.high.toFixed(2)}</strong></span>
                    <span>L: <strong className="text-rose-700">{activeBar.low.toFixed(2)}</strong></span>
                    <span>C: <strong className="text-slate-900">{activeBar.close.toFixed(2)}</strong></span>
                  </div>
                )}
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
                  <span>Loading 2-session ATM Straddle & VWAP Chart...</span>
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

          {/* RIGHT: STRADDLE ALGO TRADE & 1m ACTIVITY MANAGER (4 cols) */}
          <div className="lg:col-span-4 space-y-3">
            
            {/* 1. Independent Status Card (Shows NIFTY & SENSEX separately) */}
            <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
              <div className="flex items-center justify-between border-b border-slate-100 pb-2.5">
                <div className="flex items-center gap-2">
                  <div className={`p-1.5 rounded-lg border ${isAlgoRunning ? 'bg-emerald-50 border-emerald-200 text-emerald-700' : 'bg-slate-100 border-slate-200 text-slate-600'}`}>
                    <Activity className="w-4 h-4" />
                  </div>
                  <div>
                    <h2 className="text-sm font-black text-slate-900">{underlying} Straddle Algo</h2>
                    <p className="text-[10px] text-slate-500 font-medium">Runs independently on 1m candle close</p>
                  </div>
                </div>
                <span className="text-[10px] font-mono font-black px-2 py-0.5 rounded bg-purple-100 text-purple-700 border border-purple-200">
                  PAPER ONLY
                </span>
              </div>

              {/* Dual-Index Independent Status Strip */}
              <div className="grid grid-cols-2 gap-2 text-[11px]">
                {['NIFTY', 'SENSEX'].map((sym) => {
                  const sCfg = algoState?.configs?.[sym] || {};
                  const sPnl = algoState?.pnl_summary?.[sym]?.total || 0;
                  const sRunning = Boolean(sCfg.is_running);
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
                        <span className="font-black text-slate-900">{sym}</span>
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
                    <span>Manual Straddle Paper Execution</span>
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
              <div className="bg-slate-50 border border-slate-200 rounded-xl p-2.5 text-[11px] space-y-1">
                <div className="flex items-center justify-between">
                  <span className="text-slate-500 font-semibold">VWAP Rule Streak (1m):</span>
                  <div className="flex items-center gap-2 font-mono font-bold">
                    <span className="text-emerald-700">Below: {currentCfg.below_vwap_streak || 0}/2</span>
                    <span className="text-slate-300">|</span>
                    <span className="text-rose-700">Above: {currentCfg.above_vwap_streak || 0}/2</span>
                  </div>
                </div>
                <div className="text-[10px] text-slate-500">
                  Entry/Re-entry: 1st close &lt; VWAP + 2nd candle RED &amp; completely &lt; VWAP (High &lt; VWAP) • Exit: 2 closes &gt; VWAP • Intraday Auto SqOff &amp; Cutoff: <strong>3:15 PM IST</strong>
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
                      OPEN PAPER {openTrade.side}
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
                  <span>Square Off {openTrade.underlying} Straddle (Paper)</span>
                </button>
              </div>
              );
            })()}

            {/* 3. Tabbed Section: 1-Min Candle Activity Log & Trade Ledger */}
            <div className="bg-white border border-slate-200 rounded-2xl p-3.5 shadow-sm flex flex-col">
              
              {/* Tabs */}
              <div className="flex items-center justify-between gap-2 pb-2.5 border-b border-slate-200 mb-2.5">
                <div className="flex bg-slate-100 p-0.5 rounded-lg border border-slate-200 text-xs font-bold w-full">
                  <button
                    type="button"
                    onClick={() => setRightTab('LOGS')}
                    className={`flex-1 py-1.5 px-2 rounded-md flex items-center justify-center gap-1.5 transition-all cursor-pointer ${
                      rightTab === 'LOGS' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                    }`}
                  >
                    <FileText className="w-3.5 h-3.5" />
                    <span>1m Candle Log ({candleLogs.length})</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => setRightTab('TRADES')}
                    className={`flex-1 py-1.5 px-2 rounded-md flex items-center justify-center gap-1.5 transition-all cursor-pointer ${
                      rightTab === 'TRADES' ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                    }`}
                  >
                    <ListOrdered className="w-3.5 h-3.5" />
                    <span>Trades ({displayedTrades.length})</span>
                  </button>
                </div>
              </div>

              {/* Tab 1: Minute-by-Minute 1m Candle Close & Algo Decision Log */}
              {rightTab === 'LOGS' && (
                <div className="space-y-2 max-h-[380px] overflow-y-auto pr-1">
                  {candleLogs.length === 0 ? (
                    <div className="py-8 text-center text-xs text-slate-400 font-medium">
                      Click <strong>Start {underlying} Algo</strong> to record every 1-minute candle close and decision rationale.
                    </div>
                  ) : (
                    candleLogs.map((log) => {
                      const badgeCls = DECISION_BADGES[log.decision] || 'bg-slate-100 text-slate-700 border-slate-200';
                      const isBelow = Number(log.straddle_close) < Number(log.curr_day_vwap);
                      return (
                        <div key={log.id} className="p-2.5 rounded-xl border border-slate-200 bg-slate-50/70 text-[11px] space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono font-bold text-slate-800">{log.candle_time_ist}</span>
                            <span className={`text-[9px] font-mono font-black px-1.5 py-0.5 rounded border ${badgeCls}`}>
                              {log.decision}
                            </span>
                          </div>
                          <div className="flex items-center justify-between font-mono text-[10px] text-slate-600">
                            <span>
                              Close: <strong className={isBelow ? 'text-emerald-700' : 'text-rose-700'}>₹{Number(log.straddle_close).toFixed(2)}</strong>
                            </span>
                            <span>
                              VWAP: <strong className="text-purple-700">₹{Number(log.curr_day_vwap).toFixed(2)}</strong>
                            </span>
                            <span className="text-slate-500">{log.position_before} → {log.position_after}</span>
                          </div>
                          <p className="text-[11px] text-slate-700 leading-snug">{log.reason}</p>
                        </div>
                      );
                    })
                  )}
                </div>
              )}

              {/* Tab 2: Paper Trade Ledger (Combined Day P&L & Ongoing/Completed Trades) */}
              {rightTab === 'TRADES' && (() => {
                const tradesList = tradesScope === 'ALL' ? allTodayTrades : displayedTrades;
                return (
                <div className="space-y-2 max-h-[410px] overflow-y-auto pr-1">
                  {/* Combined Day P&L Strip (All Trades Taken Today) */}
                  <div className="bg-slate-900 text-white p-2.5 rounded-xl space-y-1.5">
                    <div className="flex items-center justify-between text-[10px]">
                      <span className="font-bold uppercase tracking-wider text-slate-300">Combined Day P&amp;L (NIFTY + SENSEX)</span>
                      <span className="font-mono text-slate-300">{combinedPnlSummary.trades_count} Trades</span>
                    </div>
                    <div className="grid grid-cols-3 gap-1.5 text-center text-[10px] font-mono">
                      <div className="bg-white/5 rounded-lg py-1">
                        <span className="text-slate-400 block font-sans">Realized</span>
                        <strong className={combinedPnlSummary.realized >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                          {combinedPnlSummary.realized >= 0 ? '+' : ''}₹{combinedPnlSummary.realized.toFixed(0)}
                        </strong>
                      </div>
                      <div className="bg-white/5 rounded-lg py-1">
                        <span className="text-slate-400 block font-sans">Unrealized</span>
                        <strong className={combinedPnlSummary.unrealized >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                          {combinedPnlSummary.unrealized >= 0 ? '+' : ''}₹{combinedPnlSummary.unrealized.toFixed(0)}
                        </strong>
                      </div>
                      <div className="bg-white/10 rounded-lg py-1">
                        <span className="text-slate-300 block font-sans">Day Total</span>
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
                      No paper trades placed yet today.
                    </div>
                  ) : (
                    tradesList.map((t) => {
                      const isClosed = t.status === 'CLOSED';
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
                        <div key={t.id} className="p-2.5 rounded-xl border border-slate-200 bg-white text-[11px] space-y-1.5 shadow-2xs">
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-1.5">
                              <span className={`text-[9px] font-mono font-black px-1.5 py-0.5 rounded ${
                                t.side === 'SELL' ? 'bg-rose-100 text-rose-800' : 'bg-emerald-100 text-emerald-800'
                              }`}>
                                {t.side}
                              </span>
                              <span className="font-mono font-bold text-slate-900">
                                {t.underlying} {t.strike} ({t.lots}L)
                              </span>
                              <span className="text-[9px] font-mono px-1.5 py-0.2 rounded bg-purple-50 text-purple-700 border border-purple-200">
                                {t.mode}
                              </span>
                            </div>
                            <span className={`font-mono font-black text-xs ${pnl >= 0 ? 'text-emerald-600' : 'text-rose-600'}`}>
                              {pnl >= 0 ? '+' : ''}₹{pnl.toFixed(2)}
                            </span>
                          </div>

                          <div className="grid grid-cols-2 gap-2 text-[10px] font-mono text-slate-600 bg-slate-50 p-1.5 rounded-lg">
                            <div>
                              <span className="text-slate-400 block font-sans">Entry ({t.entry_time_ist})</span>
                              <strong>₹{Number(t.entry_straddle_price).toFixed(2)}</strong>
                              <span className="text-slate-400"> (VWAP ₹{Number(t.entry_vwap || 0).toFixed(1)})</span>
                            </div>
                            <div>
                              <span className="text-slate-400 block font-sans">
                                {isClosed ? `Exit (${t.exit_time_ist})` : 'Live LTP'}
                              </span>
                              <strong>
                                ₹{Number(isClosed ? t.exit_straddle_price : curLiveP).toFixed(2)}
                              </strong>
                              {isClosed && t.exit_vwap ? (
                                <span className="text-slate-400"> (VWAP ₹{Number(t.exit_vwap).toFixed(1)})</span>
                              ) : null}
                            </div>
                          </div>

                          {!isClosed && (
                            <button
                              type="button"
                              disabled={actionLoading}
                              onClick={() => handleSquareOffTrade(t.id)}
                              className="w-full py-1 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 font-bold text-[10px] cursor-pointer"
                            >
                              Square Off Paper Trade
                            </button>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
                );
              })()}

            </div>
          </div>

        </div>

      </main>
    </div>
  );
}
