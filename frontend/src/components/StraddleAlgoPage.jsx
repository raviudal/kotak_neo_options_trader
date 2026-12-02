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
  ArrowLeft, RefreshCw, Calendar, TrendingUp, Activity, Layers,
  Clock, Crosshair, Info, BarChart2, Eye, EyeOff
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

export default function StraddleAlgoPage({
  onBack,
  niftyData,
  sensexData,
  wsConnected
}) {
  const [underlying, setUnderlying] = useState('NIFTY'); // 'NIFTY' | 'SENSEX'
  const [timeframe, setTimeframe] = useState(1);        // 1, 2, 3, 5, 10 (min)
  const [expiries, setExpiries] = useState([]);
  const [selectedExpiry, setSelectedExpiry] = useState('');

  const [chartData, setChartData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [lastUpdated, setLastUpdated] = useState(null);

  // Layer visibility toggles
  const [showPrevVwap, setShowPrevVwap] = useState(true);
  const [showCurrVwap, setShowCurrVwap] = useState(true);
  const [showVolume, setShowVolume] = useState(true);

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

  // 2. Fetch Straddle chart data (with fitContent trigger when underlying/tf/expiry changes)
  const loadStraddleData = async (isBackground = false) => {
    if (!isBackground) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    setError('');
    try {
      const res = await api.getStraddleAlgoChart(underlying, timeframe, selectedExpiry);
      if (res && res.status === 'success' && Array.isArray(res.candles)) {
        setChartData(res);
        setLastUpdated(new Date().toLocaleTimeString('en-IN', { hour12: true }));
      } else {
        setError(res?.message || 'Unable to load straddle chart data.');
      }
    } catch (e) {
      setError(e.message || 'Failed to fetch straddle chart.');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    shouldFitContentRef.current = true;
    loadStraddleData(false);
  }, [underlying, timeframe, selectedExpiry]);

  // Periodic background refresh every 6 seconds to update live candles cleanly
  useEffect(() => {
    const timer = setInterval(() => {
      loadStraddleData(true);
    }, 6000);
    return () => clearInterval(timer);
  }, [underlying, timeframe, selectedExpiry]);

  // 3. Initialize TradingView Lightweight Chart once
  useEffect(() => {
    const container = chartContainerRef.current;
    if (!container) return;

    const chart = createChart(container, {
      width: container.clientWidth || 900,
      height: 520,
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
        scaleMargins: { top: 0.08, bottom: 0.18 }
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

  // 4. Push updated candles + VWAP data into series whenever chartData or layer toggles change
  useEffect(() => {
    if (!chartData || !Array.isArray(chartData.candles) || !candleSeriesRef.current) return;

    const candles = chartData.candles;
    const lookup = {};
    const candlePoints = [];
    const prevVwapPoints = [];
    const currVwapPoints = [];
    const volPoints = [];
    const markers = [];

    let markedPrevStart = false;
    let markedCurrStart = false;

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

      if (!markedPrevStart && c.session === 'PREV') {
        markedPrevStart = true;
        markers.push({
          time: c.time,
          position: 'aboveBar',
          color: '#f59e0b',
          shape: 'arrowDown',
          text: `Prev Day Open (${chartData.prev_day_date || ''})`
        });
      }
      if (!markedCurrStart && c.session === 'CURR') {
        markedCurrStart = true;
        markers.push({
          time: c.time,
          position: 'aboveBar',
          color: '#7c3aed',
          shape: 'arrowDown',
          text: `9:15 Open • ATM ${chartData.atm_strike}`
        });
      }
    }

    barLookupRef.current = lookup;

    candleSeriesRef.current.setData(candlePoints);
    prevVwapSeriesRef.current.setData(showPrevVwap ? prevVwapPoints : []);
    currVwapSeriesRef.current.setData(showCurrVwap ? currVwapPoints : []);
    volumeSeriesRef.current.setData(showVolume ? volPoints : []);
    if (markersPluginRef.current) {
      markersPluginRef.current.setMarkers(markers);
    }

    if (shouldFitContentRef.current && chartInstanceRef.current) {
      chartInstanceRef.current.timeScale().fitContent();
      shouldFitContentRef.current = false;
    }
  }, [chartData, showPrevVwap, showCurrVwap, showVolume]);

  const activeBar = useMemo(() => {
    if (hoveredBar) return hoveredBar;
    if (chartData?.candles?.length > 0) {
      return chartData.candles[chartData.candles.length - 1];
    }
    return null;
  }, [hoveredBar, chartData]);

  const liveIndexObj = underlying === 'SENSEX' ? sensexData : niftyData;

  return (
    <div className="min-h-screen bg-[#f8fafc] text-slate-800 flex flex-col font-sans">
      
      {/* Top Sub-Header Navigation */}
      <header className="sticky top-0 z-40 bg-white border-b border-slate-200 px-4 py-3 shadow-xs">
        <div className="max-w-7xl mx-auto flex flex-wrap items-center justify-between gap-3">
          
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
                    9:15 OPEN ANCHORED
                  </span>
                </div>
                <p className="text-[11px] text-slate-500 font-medium hidden sm:block">
                  2-Session Intraday Straddle Chart • Dual Anchored VWAP (OC2)
                </p>
              </div>
            </div>
          </div>

          {/* Right Controls: Underlying + Live Index Spot + Timeframe + Expiry */}
          <div className="flex flex-wrap items-center gap-2">
            
            {/* NIFTY / SENSEX Toggle */}
            <div className="flex bg-slate-100 p-1 rounded-xl border border-slate-200 text-xs font-bold">
              {['NIFTY', 'SENSEX'].map((und) => (
                <button
                  key={und}
                  type="button"
                  onClick={() => setUnderlying(und)}
                  className={`px-3 py-1 rounded-lg transition-all cursor-pointer ${
                    underlying === und
                      ? 'bg-blue-600 text-white shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  {und}
                </button>
              ))}
            </div>

            {/* Timeframe Switcher (1, 2, 3, 5, 10 min) */}
            <div className="flex items-center bg-slate-100 p-1 rounded-xl border border-slate-200 text-xs font-bold gap-0.5">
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
      <main className="max-w-7xl mx-auto w-full px-4 py-5 space-y-4 flex-1">
        
        {/* Top Summary Metrics Strip */}
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
          <div className="bg-white border border-slate-200 rounded-xl p-3 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block">
              9:15 Open ({underlying})
            </span>
            <span className="text-base font-black font-mono text-slate-900">
              {chartData?.open_915 ? Number(chartData.open_915).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-slate-400 block font-mono">
              Live: {Number(liveIndexObj?.spot || chartData?.live_spot || 0).toFixed(2)}
            </span>
          </div>

          <div className="bg-amber-50/70 border border-amber-200 rounded-xl p-3 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-amber-800 block">
              Anchored ATM Strike
            </span>
            <span className="text-base font-black font-mono text-amber-950">
              {chartData?.atm_strike || '--'}
            </span>
            <span className="text-[10px] text-amber-700 font-semibold block truncate">
              {chartData?.expiry_display || chartData?.expiry_code || '--'}
            </span>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl p-3 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block">
              ATM Straddle (CE + PE)
            </span>
            <span className="text-base font-black font-mono text-blue-700">
              ₹{chartData?.straddle_ltp ? Number(chartData.straddle_ltp).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-slate-500 font-mono block truncate">
              CE ₹{chartData?.ce_ltp ?? '--'} + PE ₹{chartData?.pe_ltp ?? '--'}
            </span>
          </div>

          <div className="bg-purple-50/60 border border-purple-200 rounded-xl p-3 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-purple-700 block">
              Current Day VWAP (OC2)
            </span>
            <span className="text-base font-black font-mono text-purple-900">
              ₹{chartData?.curr_day_vwap ? Number(chartData.curr_day_vwap).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-purple-600 font-semibold block">
              {chartData?.curr_day_label || 'Current Day'}
            </span>
          </div>

          <div className="bg-orange-50/60 border border-orange-200 rounded-xl p-3 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-orange-700 block">
              Prev Day VWAP (Anchored)
            </span>
            <span className="text-base font-black font-mono text-orange-900">
              ₹{chartData?.prev_day_vwap ? Number(chartData.prev_day_vwap).toFixed(2) : '--'}
            </span>
            <span className="text-[10px] text-orange-600 font-semibold block">
              From {chartData?.prev_day_label || 'Prev Working Day'}
            </span>
          </div>

          <div className="bg-white border border-slate-200 rounded-xl p-3 shadow-2xs">
            <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block">
              Candle Window ({timeframe}m)
            </span>
            <span className="text-base font-black font-mono text-slate-900">
              {chartData?.data_stats?.displayed_bars || 0} Bars
            </span>
            <span className="text-[10px] text-slate-500 block truncate">
              {chartData?.prev_day_date || '--'} → {chartData?.curr_day_date || '--'}
            </span>
          </div>
        </div>

        {/* Error Alert */}
        {error && (
          <div className="p-3 bg-rose-50 border border-rose-200 rounded-xl text-xs font-semibold text-rose-700">
            {error}
          </div>
        )}

        {/* Main Straddle Chart Card */}
        <div className="bg-white border border-slate-200 rounded-2xl p-4 shadow-sm space-y-3">
          
          {/* Chart Toolbar & Live Crosshair Legend */}
          <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-slate-100">
            
            {/* Contracts + Crosshair Readout */}
            <div className="flex flex-wrap items-center gap-3 text-xs font-mono">
              <div className="flex items-center gap-1.5 bg-slate-100 px-2.5 py-1 rounded-lg border border-slate-200 font-bold text-slate-800">
                <Crosshair className="w-3.5 h-3.5 text-blue-600" />
                <span>{chartData?.ce_symbol || `${underlying} CE`} + {chartData?.pe_symbol || 'PE'}</span>
              </div>

              {activeBar ? (
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] bg-slate-50 px-3 py-1 rounded-lg border border-slate-200">
                  <span className="font-bold text-slate-700">{activeBar.ist_time} IST</span>
                  <span>O: <strong className="text-slate-900">{activeBar.open.toFixed(2)}</strong></span>
                  <span>H: <strong className="text-emerald-700">{activeBar.high.toFixed(2)}</strong></span>
                  <span>L: <strong className="text-rose-700">{activeBar.low.toFixed(2)}</strong></span>
                  <span>C: <strong className="text-slate-900">{activeBar.close.toFixed(2)}</strong></span>
                  <span className="text-slate-400">|</span>
                  <span className="text-orange-700 font-bold">
                    Prev VWAP: {activeBar.prev_day_vwap !== null ? activeBar.prev_day_vwap.toFixed(2) : '--'}
                  </span>
                  <span className="text-purple-700 font-bold">
                    Curr VWAP: {activeBar.curr_day_vwap !== null ? activeBar.curr_day_vwap.toFixed(2) : '--'}
                  </span>
                </div>
              ) : (
                <span className="text-xs text-slate-400">Loading OHLCV & VWAP series...</span>
              )}
            </div>

            {/* Indicator Toggle Pills */}
            <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-bold">
              <button
                type="button"
                onClick={() => setShowPrevVwap(v => !v)}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-all cursor-pointer ${
                  showPrevVwap
                    ? 'bg-orange-50 border-orange-300 text-orange-800'
                    : 'bg-slate-50 border-slate-200 text-slate-400'
                }`}
              >
                <span className="w-3 h-0.5 bg-amber-500 border-b border-dashed border-amber-700 inline-block"></span>
                <span>Prev-Day Anchored VWAP</span>
              </button>

              <button
                type="button"
                onClick={() => setShowCurrVwap(v => !v)}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-all cursor-pointer ${
                  showCurrVwap
                    ? 'bg-purple-50 border-purple-300 text-purple-800'
                    : 'bg-slate-50 border-slate-200 text-slate-400'
                }`}
              >
                <span className="w-3 h-0.5 bg-purple-600 inline-block"></span>
                <span>Current-Day VWAP</span>
              </button>

              <button
                type="button"
                onClick={() => setShowVolume(v => !v)}
                className={`flex items-center gap-1.5 px-2.5 py-1 rounded-lg border transition-all cursor-pointer ${
                  showVolume
                    ? 'bg-blue-50 border-blue-300 text-blue-800'
                    : 'bg-slate-50 border-slate-200 text-slate-400'
                }`}
              >
                {showVolume ? <Eye className="w-3 h-3" /> : <EyeOff className="w-3 h-3" />}
                <span>Volume</span>
              </button>
            </div>
          </div>

          {/* Chart Canvas Wrapper */}
          <div className="relative w-full rounded-xl overflow-hidden border border-slate-100">
            {loading && !chartData && (
              <div className="absolute inset-0 z-10 bg-white/80 backdrop-blur-xs flex items-center justify-center gap-2 text-xs font-bold text-slate-600">
                <RefreshCw className="w-4 h-4 animate-spin text-blue-600" />
                <span>Building 2-session ATM Straddle & Dual VWAP Chart...</span>
              </div>
            )}
            <div ref={chartContainerRef} className="w-full h-[520px]" />
          </div>

          {/* Footer / Transparency Notes */}
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100 text-[11px] text-slate-500">
            <div className="flex items-center gap-2">
              <Info className="w-3.5 h-3.5 text-blue-500 shrink-0" />
              <span>
                VWAP Formula: <strong className="font-mono text-slate-700">(Open + Close) / 2</strong> • Prev-Day VWAP anchored at <strong className="text-slate-700">{chartData?.prev_day_label || 'Prev Working Day'} 09:15</strong> and continues through today.
              </span>
            </div>
            <div className="font-mono text-[10px] text-slate-400">
              {chartData?.data_stats ? (
                <>
                  Live Recorded: {chartData.data_stats.recorded_1m_bars}m • Index-Calibrated: {chartData.data_stats.estimated_1m_bars}m
                  {lastUpdated && ` • Updated ${lastUpdated}`}
                </>
              ) : null}
            </div>
          </div>

        </div>

      </main>
    </div>
  );
}
