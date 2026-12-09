import React, { useEffect, useRef } from 'react';

/**
 * TradingView Advanced Charting Library wrapper for Option Leg (CE / PE) charts.
 * Feeds historical 1m/tf candles and live WebSocket bar updates via a custom UDF-like JS Datafeed.
 */
export default function TradingViewOptionChart({
  symbol,
  candles = [],
  liveLtp = 0,
  liveBar = null,
  optionType = 'CE',
  timeframe = 1,
  darkMode = false,
  height = 360,
  openPos = null,
}) {
  const containerRef = useRef(null);
  const widgetRef = useRef(null);
  const candlesRef = useRef(candles);
  const subscriberRef = useRef(null);
  const lastBarRef = useRef(null);
  const entryLineRef = useRef(null);
  const slLineRef = useRef(null);

  useEffect(() => {
    candlesRef.current = Array.isArray(candles) ? candles : [];
    if (candlesRef.current.length > 0) {
      const last = candlesRef.current[candlesRef.current.length - 1];
      lastBarRef.current = {
        time: Number(last.time) * 1000,
        open: Number(last.open),
        high: Number(last.high),
        low: Number(last.low),
        close: Number(last.close),
        volume: Number(last.volume || 0),
      };
    }
  }, [candles]);

  // Push live WebSocket ticks to TradingView subscriber
  useEffect(() => {
    const sub = subscriberRef.current;
    if (!sub || !liveLtp || liveLtp <= 0) return;

    const nowSec = liveBar?.time ? Number(liveBar.time) : Math.floor(Date.now() / 1000);
    const tfSec = Math.max(1, Number(timeframe || 1)) * 60;
    const barTimeMs = Math.floor(nowSec / tfSec) * tfSec * 1000;
    const px = Number(liveLtp);

    const prev = lastBarRef.current;
    let nextBar;
    if (prev && prev.time === barTimeMs) {
      nextBar = {
        ...prev,
        high: Math.max(prev.high, px),
        low: Math.min(prev.low, px),
        close: px,
      };
    } else {
      nextBar = {
        time: barTimeMs,
        open: px,
        high: px,
        low: px,
        close: px,
        volume: 0,
      };
    }
    lastBarRef.current = nextBar;
    try {
      sub(nextBar);
    } catch {}
  }, [liveLtp, liveBar, timeframe]);

  // Initialize TradingView Advanced Chart Widget
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !window.TradingView || !window.TradingView.widget) return;

    const symName = symbol || `${optionType}_OPTION`;
    const resStr = String(timeframe || 1);

    const datafeed = {
      onReady: (cb) => {
        setTimeout(() => cb({
          supported_resolutions: ['1', '2', '3', '5', '10', '15'],
          supports_marks: false,
          supports_timescale_marks: false,
          supports_time: true,
        }), 0);
      },
      resolveSymbol: (symbolName, onResolve) => {
        setTimeout(() => onResolve({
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
        }), 0);
      },
      getBars: (symbolInfo, resolution, periodParams, onHistoryCallback) => {
        const list = candlesRef.current || [];
        const bars = list
          .map((c) => ({
            time: Number(c.time) * 1000,
            open: Number(c.open),
            high: Number(c.high),
            low: Number(c.low),
            close: Number(c.close),
            volume: Number(c.volume || 0),
          }))
          .filter((b) => b.time >= periodParams.from * 1000 && b.time <= periodParams.to * 1000);

        if (bars.length > 0) {
          lastBarRef.current = bars[bars.length - 1];
          onHistoryCallback(bars, { noData: false });
        } else if (periodParams.firstDataRequest && list.length > 0) {
          const allBars = list.map((c) => ({
            time: Number(c.time) * 1000,
            open: Number(c.open),
            high: Number(c.high),
            low: Number(c.low),
            close: Number(c.close),
            volume: Number(c.volume || 0),
          }));
          lastBarRef.current = allBars[allBars.length - 1];
          onHistoryCallback(allBars, { noData: false });
        } else {
          onHistoryCallback([], { noData: true });
        }
      },
      subscribeBars: (symbolInfo, resolution, onRealtimeCallback) => {
        subscriberRef.current = onRealtimeCallback;
      },
      unsubscribeBars: () => {
        subscriberRef.current = null;
      },
    };

    const widget = new window.TradingView.widget({
      container,
      library_path: '/charting_library/',
      locale: 'en',
      symbol: symName,
      interval: resStr,
      datafeed,
      autosize: true,
      theme: darkMode ? 'dark' : 'light',
      timezone: 'Asia/Kolkata',
      disabled_features: [
        'header_symbol_search',
        'header_compare',
        'use_localstorage_for_settings',
      ],
      enabled_features: ['hide_left_toolbar_by_default'],
      overrides: {
        'paneProperties.background': darkMode ? '#0f172a' : '#ffffff',
        'paneProperties.backgroundType': 'solid',
      },
    });

    widget.onChartReady(() => {
      try {
        const chart = widget.activeChart();
        chart.createStudy('VWAP', false, false).catch?.(() => {});
        if (openPos && Number(openPos.entry_price) > 0) {
          entryLineRef.current = chart.createOrderLine()
            .setPrice(Number(openPos.entry_price))
            .setText(`ENTRY @ ₹${Number(openPos.entry_price).toFixed(1)}`)
            .setLineColor('#2563eb')
            .setBodyBackgroundColor('#2563eb')
            .setBodyTextColor('#ffffff');
        }
        if (openPos && Number(openPos.sl_price) > 0) {
          slLineRef.current = chart.createOrderLine()
            .setPrice(Number(openPos.sl_price))
            .setText(`SL @ ₹${Number(openPos.sl_price).toFixed(1)}`)
            .setLineColor('#e11d48')
            .setBodyBackgroundColor('#e11d48')
            .setBodyTextColor('#ffffff');
        }
      } catch {}
    });

    widgetRef.current = widget;

    return () => {
      subscriberRef.current = null;
      try {
        widget.remove();
      } catch {}
      widgetRef.current = null;
    };
  }, [symbol, timeframe, darkMode, optionType]);

  return (
    <div
      ref={containerRef}
      style={{ width: '100%', height: `${height}px` }}
      className="overflow-hidden"
    />
  );
}
