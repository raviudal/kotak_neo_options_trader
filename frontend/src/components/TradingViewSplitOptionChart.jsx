import React, { useEffect, useRef } from 'react';

/**
 * Single TradingView Advanced Charting Library widget split into 2 side-by-side panes ('2h'):
 * - Left pane (chart 0): CE Option + VWAP + CE Entry/SL lines
 * - Right pane (chart 1): PE Option + VWAP + PE Entry/SL lines
 */
export default function TradingViewSplitOptionChart({
  ceSymbol,
  peSymbol,
  ceCandles = [],
  peCandles = [],
  liveCeLtp = 0,
  livePeLtp = 0,
  liveBar = null,
  timeframe = 1,
  darkMode = false,
  height = 480,
  ceOpenPos = null,
  peOpenPos = null,
}) {
  const containerRef = useRef(null);
  const widgetRef = useRef(null);

  const ceCandlesRef = useRef(ceCandles);
  const peCandlesRef = useRef(peCandles);
  const subsRef = useRef({ CE: null, PE: null });
  const lastBarsRef = useRef({ CE: null, PE: null });

  useEffect(() => {
    ceCandlesRef.current = Array.isArray(ceCandles) ? ceCandles : [];
    if (ceCandlesRef.current.length > 0) {
      const last = ceCandlesRef.current[ceCandlesRef.current.length - 1];
      lastBarsRef.current.CE = {
        time: Number(last.time) * 1000,
        open: Number(last.open),
        high: Number(last.high),
        low: Number(last.low),
        close: Number(last.close),
        volume: Number(last.volume || 1),
      };
    }
  }, [ceCandles]);

  useEffect(() => {
    peCandlesRef.current = Array.isArray(peCandles) ? peCandles : [];
    if (peCandlesRef.current.length > 0) {
      const last = peCandlesRef.current[peCandlesRef.current.length - 1];
      lastBarsRef.current.PE = {
        time: Number(last.time) * 1000,
        open: Number(last.open),
        high: Number(last.high),
        low: Number(last.low),
        close: Number(last.close),
        volume: Number(last.volume || 1),
      };
    }
  }, [peCandles]);

  // Push live CE & PE WebSocket ticks to respective TradingView subscribers
  useEffect(() => {
    const tfSec = Math.max(1, Number(timeframe || 1)) * 60;
    const nowSec = liveBar?.time ? Number(liveBar.time) : Math.floor(Date.now() / 1000);
    const barTimeMs = Math.floor(nowSec / tfSec) * tfSec * 1000;

    const pushTick = (leg, ltp) => {
      const sub = subsRef.current[leg];
      if (!sub || !ltp || ltp <= 0) return;
      const px = Number(ltp);
      const prev = lastBarsRef.current[leg];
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
          volume: 1,
        };
      }
      lastBarsRef.current[leg] = nextBar;
      try {
        sub(nextBar);
      } catch {}
    };

    pushTick('CE', liveCeLtp);
    pushTick('PE', livePeLtp);
  }, [liveCeLtp, livePeLtp, liveBar, timeframe]);

  useEffect(() => {
    const container = containerRef.current;
    if (!container || !window.TradingView || !window.TradingView.widget) return;

    const ceSym = ceSymbol || 'CE_OPTION';
    const peSym = peSymbol || 'PE_OPTION';
    const resStr = String(timeframe || 1);

    const getLegForSymbol = (symName) => {
      if (symName === peSym || String(symName).endsWith('PE')) return 'PE';
      return 'CE';
    };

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
        const leg = getLegForSymbol(symbolInfo.name);
        const list = leg === 'PE' ? peCandlesRef.current : ceCandlesRef.current;
        if (!list || list.length === 0) {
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

        // On firstDataRequest, return ALL 2-day bars (prev day + today) so 1m TF always shows previous day too
        if (periodParams.firstDataRequest) {
          lastBarsRef.current[leg] = allBars[allBars.length - 1];
          onHistoryCallback(allBars, { noData: false });
          return;
        }

        const filtered = allBars.filter(
          (b) => b.time >= periodParams.from * 1000 && b.time <= periodParams.to * 1000
        );
        if (filtered.length > 0) {
          onHistoryCallback(filtered, { noData: false });
        } else {
          onHistoryCallback([], { noData: true });
        }
      },
      subscribeBars: (symbolInfo, resolution, onRealtimeCallback) => {
        const leg = getLegForSymbol(symbolInfo.name);
        subsRef.current[leg] = onRealtimeCallback;
      },
      unsubscribeBars: (subscriberUID) => {
        // Keep active subscriptions clean on widget unmount
      },
    };

    const widget = new window.TradingView.widget({
      container,
      library_path: '/charting_library/',
      locale: 'en',
      symbol: ceSym,
      interval: resStr,
      datafeed,
      autosize: true,
      theme: darkMode ? 'dark' : 'light',
      timezone: 'Asia/Kolkata',
      disabled_features: [
        'header_symbol_search',
        'header_compare',
        'use_localstorage_for_settings',
        'trading_account_manager',
        'object_tree',
        'right_toolbar',
        'buy_sell_buttons',
        'dom_widget',
        'order_panel',
      ],
      enabled_features: ['hide_left_toolbar_by_default'],
      overrides: {
        'paneProperties.background': darkMode ? '#0f172a' : '#ffffff',
        'paneProperties.backgroundType': 'solid',
      },
    });

    widget.onChartReady(() => {
      try {
        widget.setLayout('2h');

        const setupPane = (chart, sym, openPos) => {
          if (!chart) return;
          chart.setSymbol(sym, resStr, () => {
            try {
              chart.createStudy('VWAP', false, false);
              if (openPos && Number(openPos.entry_price) > 0) {
                chart.createOrderLine()
                  .setPrice(Number(openPos.entry_price))
                  .setText(`ENTRY @ ₹${Number(openPos.entry_price).toFixed(1)}`)
                  .setLineColor('#2563eb')
                  .setBodyBackgroundColor('#2563eb')
                  .setBodyTextColor('#ffffff');
              }
              if (openPos && Number(openPos.sl_price) > 0) {
                chart.createOrderLine()
                  .setPrice(Number(openPos.sl_price))
                  .setText(`SL @ ₹${Number(openPos.sl_price).toFixed(1)}`)
                  .setLineColor('#e11d48')
                  .setBodyBackgroundColor('#e11d48')
                  .setBodyTextColor('#ffffff');
              }
            } catch {}
          });
        };

        setupPane(widget.chart(0), ceSym, ceOpenPos);
        setupPane(widget.chart(1), peSym, peOpenPos);
      } catch {}
    });

    widgetRef.current = widget;

    return () => {
      subsRef.current = { CE: null, PE: null };
      try {
        widget.remove();
      } catch {}
      widgetRef.current = null;
    };
  }, [ceSymbol, peSymbol, timeframe, darkMode]);

  return (
    <div
      ref={containerRef}
      style={{ width: '100%', height: `${height}px` }}
      className="overflow-hidden"
    />
  );
}
