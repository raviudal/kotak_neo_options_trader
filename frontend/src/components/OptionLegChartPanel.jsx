import React, { useEffect, useRef, useState } from 'react';
import {
  createChart,
  CandlestickSeries,
  LineSeries,
  createSeriesMarkers,
  LineStyle,
  CrosshairMode
} from 'lightweight-charts';
import { TrendingUp, TrendingDown, LogOut, ShieldAlert } from 'lucide-react';

const formatIstTime = (unixSec, withDate = false) => {
  if (!unixSec) return '';
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: 'Asia/Kolkata',
      ...(withDate ? { day: '2-digit', month: 'short' } : {}),
      hour: '2-digit',
      minute: '2-digit',
      hour12: false
    }).format(new Date(unixSec * 1000));
  } catch {
    return String(unixSec);
  }
};

export default function OptionLegChartPanel({
  title,
  optionType, // 'CE' | 'PE'
  symbol,
  liveLtp,
  candles = [],
  openPos = null,
  tradeMode = 'PAPER',
  onBuy,
  onSell,
  onExitAll,
  onSetSl,
  actionLoading = false,
  height = 290,
  darkMode = false,
  liveBar = null,
  timeframe = 1,
  straddleTrades = [],
  scalpTrades = []
}) {
  const containerRef = useRef(null);
  const chartRef = useRef(null);
  const candleSeriesRef = useRef(null);
  const prevVwapRef = useRef(null);
  const currVwapRef = useRef(null);
  const markersPluginRef = useRef(null);
  const priceLinesRef = useRef([]);
  const lastBucketRef = useRef(null);
  const shouldFitRef = useRef(true);
  const [slInput, setSlInput] = useState('');

  useEffect(() => {
    if (openPos?.sl_price > 0) {
      setSlInput(String(openPos.sl_price));
    } else if (!openPos) {
      setSlInput('');
    }
  }, [openPos?.id, openPos?.sl_price]);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const chart = createChart(el, {
      width: el.clientWidth || 360,
      height,
      layout: {
        background: { color: '#ffffff' },
        textColor: '#334155',
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
        fontSize: 10
      },
      grid: {
        vertLines: { color: '#f1f5f9' },
        horzLines: { color: '#f1f5f9' }
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: '#94a3b8', width: 1, style: LineStyle.Dashed },
        horzLine: { color: '#94a3b8', width: 1, style: LineStyle.Dashed }
      },
      localization: { timeFormatter: (t) => formatIstTime(t, true) },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#cbd5e1',
        tickMarkFormatter: (t) => formatIstTime(t, false)
      },
      rightPriceScale: { borderColor: '#cbd5e1' }
    });

    const cs = chart.addSeries(CandlestickSeries, {
      upColor: '#10b981',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#10b981',
      wickDownColor: '#ef4444',
      priceFormat: { type: 'price', precision: 2, minMove: 0.05 }
    });
    const pv = chart.addSeries(LineSeries, {
      color: '#f59e0b',
      lineWidth: 1.5,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false
    });
    const cv = chart.addSeries(LineSeries, {
      color: '#7c3aed',
      lineWidth: 2,
      lineStyle: LineStyle.Solid,
      priceLineVisible: false,
      lastValueVisible: true
    });

    chartRef.current = chart;
    candleSeriesRef.current = cs;
    prevVwapRef.current = pv;
    currVwapRef.current = cv;
    markersPluginRef.current = createSeriesMarkers(cs, []);

    const ro = new ResizeObserver((entries) => {
      if (entries.length && chartRef.current && entries[0].contentRect.width > 0) {
        chartRef.current.applyOptions({ width: entries[0].contentRect.width });
      }
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
    };
  }, [height]);

  useEffect(() => {
    if (!chartRef.current) return;
    chartRef.current.applyOptions({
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
    });
  }, [darkMode]);

  useEffect(() => {
    shouldFitRef.current = true;
    lastBucketRef.current = null;
  }, [symbol, timeframe]);

  useEffect(() => {
    if (!candleSeriesRef.current) return;
    if (!Array.isArray(candles) || candles.length === 0) {
      candleSeriesRef.current.setData([]);
      prevVwapRef.current?.setData([]);
      currVwapRef.current?.setData([]);
      lastBucketRef.current = null;
      return;
    }
    const mapped = candles.map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }));
    lastBucketRef.current = mapped[mapped.length - 1];
    candleSeriesRef.current.setData(mapped);
    prevVwapRef.current?.setData(
      candles.filter((c) => c.prev_day_vwap != null).map((c) => ({ time: c.time, value: c.prev_day_vwap }))
    );
    currVwapRef.current?.setData(
      candles.filter((c) => c.curr_day_vwap != null).map((c) => ({ time: c.time, value: c.curr_day_vwap }))
    );
    if (shouldFitRef.current) {
      chartRef.current?.timeScale().fitContent();
      shouldFitRef.current = false;
    }
  }, [candles]);

  // Live 1-second WebSocket tick update using the same straddleLive feed (zero extra API calls)
  useEffect(() => {
    const cs = candleSeriesRef.current;
    const legPx = optionType === 'CE' ? Number(liveBar?.ce_close || 0) : Number(liveBar?.pe_close || 0);
    if (!cs || !liveBar || legPx <= 0 || !lastBucketRef.current) return;

    const istSec = liveBar.time + 19800;
    const dayStartIst = Math.floor(istSec / 86400) * 86400;
    const open0915Ist = dayStartIst + 9 * 3600 + 15 * 60;
    const minsSinceOpen = Math.max(0, Math.floor((istSec - open0915Ist) / 60));
    const bucketMins = Math.floor(minsSinceOpen / timeframe) * timeframe;
    const bucketTime = (open0915Ist + bucketMins * 60) - 19800;

    const prev = lastBucketRef.current;
    let nextBar = null;
    if (bucketTime === prev.time) {
      nextBar = {
        time: bucketTime,
        open: prev.open,
        high: Math.max(prev.high, legPx),
        low: Math.min(prev.low, legPx),
        close: legPx
      };
    } else if (bucketTime > prev.time) {
      nextBar = { time: bucketTime, open: legPx, high: legPx, low: legPx, close: legPx };
    }
    if (nextBar && nextBar.time >= prev.time) {
      lastBucketRef.current = nextBar;
      try {
        cs.update(nextBar);
      } catch {}
    }
  }, [liveBar, optionType, timeframe]);

  // Render Entry & Exit arrows on CE / PE chart (from both Straddle Algo & Scalp trades)
  useEffect(() => {
    const mp = markersPluginRef.current;
    if (!mp) return;
    if (!Array.isArray(candles) || candles.length === 0) {
      mp.setMarkers([]);
      return;
    }
    const snapToCandle = (ts) => {
      if (!ts) return null;
      let match = null;
      for (const c of candles) {
        if (c.time <= ts) match = c.time;
        else break;
      }
      return match;
    };

    const markers = [];
    for (const t of straddleTrades || []) {
      const enT = snapToCandle(t.entry_ts);
      if (enT) {
        const isSell = t.side === 'SELL';
        const px = optionType === 'CE' ? t.entry_ce_price : t.entry_pe_price;
        markers.push({
          time: enT,
          position: isSell ? 'aboveBar' : 'belowBar',
          color: isSell ? '#e11d48' : '#10b981',
          shape: isSell ? 'arrowDown' : 'arrowUp',
          text: `${t.side} @ ₹${Number(px || 0).toFixed(1)}`
        });
      }
      if (t.status === 'CLOSED' && t.exit_ts) {
        const exT = snapToCandle(t.exit_ts);
        if (exT) {
          const isShort = t.side === 'SELL';
          const px = optionType === 'CE' ? t.exit_ce_price : t.exit_pe_price;
          markers.push({
            time: exT,
            position: isShort ? 'belowBar' : 'aboveBar',
            color: '#6366f1',
            shape: isShort ? 'arrowUp' : 'arrowDown',
            text: `EXIT @ ₹${Number(px || 0).toFixed(1)}`
          });
        }
      }
    }

    for (const s of scalpTrades || []) {
      if (s.option_type !== optionType) continue;
      const enT = snapToCandle(s.entry_ts);
      if (enT) {
        markers.push({
          time: enT,
          position: 'belowBar',
          color: '#10b981',
          shape: 'arrowUp',
          text: `BUY @ ₹${Number(s.avg_entry_price || 0).toFixed(1)}`
        });
      }
      if (s.status === 'CLOSED' && s.exit_ts) {
        const exT = snapToCandle(s.exit_ts);
        if (exT) {
          const p = Number(s.realized_pnl || 0);
          markers.push({
            time: exT,
            position: 'aboveBar',
            color: '#2563eb',
            shape: 'arrowDown',
            text: `OUT @ ₹${Number(s.exit_price || 0).toFixed(1)} (${p >= 0 ? '+' : ''}₹${Math.round(p)})`
          });
        }
      }
    }

    markers.sort((a, b) => a.time - b.time);
    mp.setMarkers(markers);
  }, [candles, straddleTrades, scalpTrades, optionType]);

  // Render live Entry Price & Stop-Loss horizontal lines on the option chart
  useEffect(() => {
    const cs = candleSeriesRef.current;
    if (!cs) return;
    for (const pl of priceLinesRef.current) {
      try {
        cs.removePriceLine(pl);
      } catch {}
    }
    priceLinesRef.current = [];

    if (openPos && Number(openPos.avg_entry_price) > 0) {
      try {
        priceLinesRef.current.push(
          cs.createPriceLine({
            price: Number(openPos.avg_entry_price),
            color: '#2563eb',
            lineWidth: 1.5,
            lineStyle: LineStyle.Solid,
            axisLabelVisible: true,
            title: `Entry ₹${Number(openPos.avg_entry_price).toFixed(1)}`
          })
        );
        if (Number(openPos.sl_price) > 0) {
          priceLinesRef.current.push(
            cs.createPriceLine({
              price: Number(openPos.sl_price),
              color: '#e11d48',
              lineWidth: 1.5,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
              title: `SL ₹${Number(openPos.sl_price).toFixed(1)}`
            })
          );
        }
      } catch {}
    }
  }, [openPos?.id, openPos?.avg_entry_price, openPos?.sl_price]);

  const isCe = optionType === 'CE';
  const unr = Number(openPos?.unrealized_pnl || 0);

  return (
    <div className="bg-white border border-slate-200 rounded-2xl p-3 shadow-sm flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-1.5 border-b border-slate-100 pb-2">
        <div>
          <div className="flex items-center gap-1.5">
            <span className={`px-1.5 py-0.5 rounded text-[10px] font-black ${isCe ? 'bg-emerald-100 text-emerald-800' : 'bg-rose-100 text-rose-800'}`}>
              {optionType}
            </span>
            <h3 className="text-xs font-black text-slate-900">{title}</h3>
          </div>
          <p className="text-[10px] font-mono text-slate-500 truncate">{symbol || '--'}</p>
        </div>
        <div className="text-right font-mono">
          <div className="text-xs font-black text-slate-900">
            ₹{liveLtp ? Number(liveLtp).toFixed(2) : '--'}
          </div>
          <div className="text-[9px] text-purple-700 font-bold">VWAP: (O+C)/2</div>
        </div>
      </div>

      {/* Chart */}
      <div ref={containerRef} className="w-full rounded-lg overflow-hidden border border-slate-100" style={{ height }} />

      {/* Open Scalp Position Strip */}
      {openPos && (
        <div className="flex flex-wrap items-center justify-between gap-1.5 px-2.5 py-1.5 rounded-xl bg-slate-900 text-white text-[10px] font-mono">
          <span>
            LONG <strong>{openPos.lots}L</strong> ({openPos.quantity}) @ ₹{Number(openPos.avg_entry_price).toFixed(2)}
            {openPos.sl_price > 0 ? ` • SL ₹${Number(openPos.sl_price).toFixed(1)}` : ''}
          </span>
          <span className={`font-black ${unr >= 0 ? 'text-emerald-300' : 'text-rose-300'}`}>
            {unr >= 0 ? '+' : ''}₹{unr.toFixed(0)}
          </span>
        </div>
      )}

      {/* Scalping Controls (BUY +1L / SELL -1L / SL / EXIT ALL) */}
      <div className="flex flex-wrap items-center gap-1.5 pt-1">
        <button
          type="button"
          disabled={actionLoading}
          onClick={() => onBuy(optionType, Number(slInput) || 0)}
          className="flex-1 min-w-[80px] py-1.5 px-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-black flex items-center justify-center gap-1 cursor-pointer disabled:opacity-50"
          title={`Buy +1 Lot (${tradeMode})${openPos ? ' — adds to existing Buy qty' : ''}`}
        >
          <TrendingUp className="w-3.5 h-3.5" />
          <span>{openPos ? 'BUY +1L' : 'BUY'}</span>
        </button>

        <button
          type="button"
          disabled={actionLoading || !openPos}
          onClick={() => onSell(optionType)}
          className="flex-1 min-w-[80px] py-1.5 px-2 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-black flex items-center justify-center gap-1 cursor-pointer disabled:opacity-40"
          title="Sell 1 Lot (exits one by one)"
        >
          <TrendingDown className="w-3.5 h-3.5" />
          <span>SELL -1L</span>
        </button>

        <button
          type="button"
          disabled={actionLoading || !openPos}
          onClick={() => onExitAll(optionType)}
          className="py-1.5 px-2.5 rounded-lg bg-slate-800 hover:bg-slate-900 text-white text-[11px] font-black flex items-center justify-center gap-1 cursor-pointer disabled:opacity-40"
          title="Exit entire open scalp position"
        >
          <LogOut className="w-3 h-3" />
          <span>EXIT</span>
        </button>

        <div className="flex items-center gap-1 bg-slate-50 border border-slate-200 rounded-lg px-1.5 py-1">
          <ShieldAlert className="w-3 h-3 text-amber-600 shrink-0" />
          <input
            type="number"
            step="0.5"
            placeholder="SL ₹"
            value={slInput}
            onChange={(e) => setSlInput(e.target.value)}
            className="w-14 bg-transparent text-[11px] font-mono font-bold text-slate-800 focus:outline-none"
          />
          {openPos && (
            <button
              type="button"
              disabled={actionLoading}
              onClick={() => onSetSl(optionType, Number(slInput) || 0)}
              className="text-[10px] font-black text-blue-600 hover:text-blue-800 cursor-pointer"
            >
              Set
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
