import React, { useEffect, useRef, useState } from 'react';

/**
 * Single TradingView Advanced Charting Library widget split into 2 side-by-side panes ('2h'):
 * - Left pane (chart 0): CE Option + VWAP + TV native PositionLine (Entry + live P&L + Close) & OrderLines (SL / Target)
 * - Right pane (chart 1): PE Option + VWAP + TV native PositionLine (Entry + live P&L + Close) & OrderLines (SL / Target)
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
  onExitAll = null,
  onSetSl = null,
}) {
  const containerRef = useRef(null);
  const widgetRef = useRef(null);
  const [chartsReady, setChartsReady] = useState(false);

  const ceCandlesRef = useRef(ceCandles);
  const peCandlesRef = useRef(peCandles);
  const subsRef = useRef({ CE: null, PE: null });
  const lastBarsRef = useRef({ CE: null, PE: null });
  const linesRef = useRef({
    CE: { pos: null, sl: null, tgt: null },
    PE: { pos: null, sl: null, tgt: null },
  });
  const creatingRef = useRef({
    CE: { pos: false, sl: false, tgt: false },
    PE: { pos: false, sl: false, tgt: false },
  });
  const slPricesRef = useRef({ CE: null, PE: null });
  const targetPricesRef = useRef({ CE: null, PE: null });
  const cancelledRef = useRef({ CE: { sl: false, tgt: false }, PE: { sl: false, tgt: false } });
  const triggeredExitRef = useRef({ CE: null, PE: null });
  const onExitAllRef = useRef(onExitAll);
  const onSetSlRef = useRef(onSetSl);
  onExitAllRef.current = onExitAll;
  onSetSlRef.current = onSetSl;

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

  // Initialize TradingView widget
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !window.TradingView || !window.TradingView.widget) return;
    setChartsReady(false);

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
      unsubscribeBars: () => {},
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
        'trading_account_manager',
        'object_tree',
        'right_toolbar',
        'buy_sell_buttons',
        'dom_widget',
        'order_panel',
      ],
      enabled_features: ['hide_left_toolbar_by_default', 'use_localstorage_for_settings'],
      client_id: 'neotrader_tv',
      user_id: 'trader',
      auto_save_delay: 1,
      overrides: {
        'paneProperties.background': darkMode ? '#0f172a' : '#ffffff',
        'paneProperties.backgroundType': 'solid',
      },
    });

    widget.onChartReady(() => {
      try {
        widget.setLayout('2h');
        const setupPane = (chart, sym) => {
          if (!chart) return;
          chart.setSymbol(sym, resStr, () => {
            try {
              chart.createStudy('VWAP', false, false);
            } catch {}
          });
        };
        setupPane(widget.chart(0), ceSym);
        setupPane(widget.chart(1), peSym);
        setChartsReady(true);
      } catch {}
    });

    widgetRef.current = widget;

    return () => {
      setChartsReady(false);
      subsRef.current = { CE: null, PE: null };
      linesRef.current = {
        CE: { pos: null, sl: null, tgt: null },
        PE: { pos: null, sl: null, tgt: null },
      };
      creatingRef.current = {
        CE: { pos: false, sl: false, tgt: false },
        PE: { pos: false, sl: false, tgt: false },
      };
      try {
        widget.remove();
      } catch {}
      widgetRef.current = null;
    };
  }, [ceSymbol, peSymbol, timeframe, darkMode]);

  // Reactively sync TV native PositionLine (Entry + live P&L + Close) & OrderLines (SL / Target)
  useEffect(() => {
    const widget = widgetRef.current;
    if (!chartsReady || !widget) return;

    let cancelled = false;

    const syncLegLines = async (paneIdx, leg, openPos, ltp) => {
      let chart;
      try {
        chart = widget.chart(paneIdx);
      } catch {
        return;
      }
      if (!chart || cancelled) return;

      const store = linesRef.current[leg];
      const creating = creatingRef.current[leg];
      const clearLine = (key) => {
        if (store[key]) {
          try {
            store[key].remove();
          } catch {}
          store[key] = null;
        }
      };

      const entryPx = Number(openPos?.avg_entry_price ?? openPos?.entry_price ?? 0);
      const qty = Number(openPos?.quantity || 0);
      const lots = Number(openPos?.lots || 1);

      if (!openPos || entryPx <= 0 || qty <= 0) {
        clearLine('pos');
        clearLine('sl');
        clearLine('tgt');
        slPricesRef.current[leg] = null;
        targetPricesRef.current[leg] = null;
        cancelledRef.current[leg] = { sl: false, tgt: false };
        triggeredExitRef.current[leg] = null;
        return;
      }

      const curPx = Number(ltp || entryPx);
      const pnl = (curPx - entryPx) * qty;
      const isProfit = pnl >= 0;
      const pnlText = `${isProfit ? '+' : '-'}₹${Math.abs(pnl).toFixed(2)}`;
      const posColor = isProfit ? '#059669' : '#e11d48';

      // 1. Entry PositionLine with live P&L and Close (×) button
      if (!store.pos && !creating.pos) {
        creating.pos = true;
        try {
          const line = await Promise.resolve(chart.createPositionLine());
          if (!cancelled && line) {
            store.pos = line;
            line.onClose(() => {
              if (onExitAllRef.current) onExitAllRef.current(leg);
            });
          } else if (line) {
            try { line.remove(); } catch {}
          }
        } catch {}
        creating.pos = false;
      }
      if (store.pos && !cancelled) {
        try {
          store.pos
            .setPrice(entryPx)
            .setQuantity(`${lots}L`)
            .setText(pnlText)
            .setLineColor(posColor)
            .setLineWidth(1.5)
            .setBodyBackgroundColor(darkMode ? '#0f172a' : '#ffffff')
            .setBodyBorderColor(posColor)
            .setBodyTextColor(posColor)
            .setQuantityBackgroundColor(posColor)
            .setQuantityBorderColor(posColor)
            .setQuantityTextColor('#ffffff')
            .setCloseButtonBackgroundColor(darkMode ? '#0f172a' : '#ffffff')
            .setCloseButtonBorderColor(posColor)
            .setCloseButtonIconColor(posColor);
        } catch {}
      }

      // 2. SL OrderLine (red, draggable; defaults to 10% below entry if not set and not cancelled)
      const backendSl = Number(openPos?.sl_price || 0);
      if (backendSl > 0) {
        slPricesRef.current[leg] = backendSl;
        cancelledRef.current[leg].sl = false;
      } else if (!slPricesRef.current[leg] && !cancelledRef.current[leg].sl) {
        slPricesRef.current[leg] = Number((entryPx * 0.90).toFixed(2));
      }
      const slPx = cancelledRef.current[leg].sl ? 0 : slPricesRef.current[leg];

      if (slPx > 0) {
        if (!store.sl && !creating.sl) {
          creating.sl = true;
          try {
            const line = await Promise.resolve(chart.createOrderLine());
            if (!cancelled && line) {
              store.sl = line;
              line
                .onMove(() => {
                  try {
                    const newSl = Number(line.getPrice().toFixed(2));
                    if (newSl > 0) {
                      slPricesRef.current[leg] = newSl;
                      if (onSetSlRef.current) onSetSlRef.current(leg, newSl);
                    }
                  } catch {}
                })
                .onCancel(() => {
                  cancelledRef.current[leg].sl = true;
                  slPricesRef.current[leg] = null;
                  clearLine('sl');
                  if (onSetSlRef.current) onSetSlRef.current(leg, 0);
                });
            } else if (line) {
              try { line.remove(); } catch {}
            }
          } catch {}
          creating.sl = false;
        }
        if (store.sl && !cancelled) {
          try {
            const slPnl = (slPx - entryPx) * qty;
            store.sl
              .setPrice(slPx)
              .setQuantity('SL')
              .setText(`${slPnl >= 0 ? '+' : '-'}₹${Math.abs(slPnl).toFixed(0)}`)
              .setLineColor('#e11d48')
              .setLineWidth(1.5)
              .setBodyBackgroundColor(darkMode ? '#0f172a' : '#ffffff')
              .setBodyBorderColor('#e11d48')
              .setBodyTextColor('#e11d48')
              .setQuantityBackgroundColor('#e11d48')
              .setQuantityBorderColor('#e11d48')
              .setQuantityTextColor('#ffffff')
              .setCancelButtonBackgroundColor(darkMode ? '#0f172a' : '#ffffff')
              .setCancelButtonBorderColor('#e11d48')
              .setCancelButtonIconColor('#e11d48');
          } catch {}
        }
      } else {
        clearLine('sl');
      }

      // 3. Target OrderLine (amber/gold, draggable; defaults to +20% above entry if not cancelled)
      const backendTgt = Number(openPos?.target_price || 0);
      if (backendTgt > 0) {
        targetPricesRef.current[leg] = backendTgt;
        cancelledRef.current[leg].tgt = false;
      } else if (!targetPricesRef.current[leg] && !cancelledRef.current[leg].tgt) {
        targetPricesRef.current[leg] = Number((entryPx * 1.20).toFixed(2));
      }
      const tgtPx = cancelledRef.current[leg].tgt ? 0 : targetPricesRef.current[leg];

      if (tgtPx > 0) {
        if (!store.tgt && !creating.tgt) {
          creating.tgt = true;
          try {
            const line = await Promise.resolve(chart.createOrderLine());
            if (!cancelled && line) {
              store.tgt = line;
              line
                .onMove(() => {
                  try {
                    const newTgt = Number(line.getPrice().toFixed(2));
                    if (newTgt > 0) targetPricesRef.current[leg] = newTgt;
                  } catch {}
                })
                .onCancel(() => {
                  cancelledRef.current[leg].tgt = true;
                  targetPricesRef.current[leg] = null;
                  clearLine('tgt');
                });
            } else if (line) {
              try { line.remove(); } catch {}
            }
          } catch {}
          creating.tgt = false;
        }
        if (store.tgt && !cancelled) {
          try {
            const tgtPnl = (tgtPx - entryPx) * qty;
            store.tgt
              .setPrice(tgtPx)
              .setQuantity('TGT')
              .setText(`${tgtPnl >= 0 ? '+' : '-'}₹${Math.abs(tgtPnl).toFixed(0)}`)
              .setLineColor('#d97706')
              .setLineWidth(1.5)
              .setBodyBackgroundColor(darkMode ? '#0f172a' : '#ffffff')
              .setBodyBorderColor('#d97706')
              .setBodyTextColor('#d97706')
              .setQuantityBackgroundColor('#d97706')
              .setQuantityBorderColor('#d97706')
              .setQuantityTextColor('#ffffff')
              .setCancelButtonBackgroundColor(darkMode ? '#0f172a' : '#ffffff')
              .setCancelButtonBorderColor('#d97706')
              .setCancelButtonIconColor('#d97706');
          } catch {}
        }
      } else {
        clearLine('tgt');
      }
    };

    syncLegLines(0, 'CE', ceOpenPos, liveCeLtp);
    syncLegLines(1, 'PE', peOpenPos, livePeLtp);

    // Live SL / Target auto-execution on WebSocket ticks (works in both PAPER & REAL mode via onExitAll)
    const checkAutoExit = (leg, openPos, ltp) => {
      if (!openPos || !onExitAll || !ltp || ltp <= 0) return;
      const entryPx = Number(openPos?.avg_entry_price ?? openPos?.entry_price ?? 0);
      const qty = Number(openPos?.quantity || 0);
      if (entryPx <= 0 || qty <= 0) return;

      const slPx = Number(slPricesRef.current[leg] || 0);
      const tgtPx = Number(targetPricesRef.current[leg] || 0);
      const hitSl = slPx > 0 && Number(ltp) <= slPx;
      const hitTgt = tgtPx > 0 && Number(ltp) >= tgtPx;
      if (hitSl || hitTgt) {
        const posKey = `${openPos.id || entryPx}_${qty}`;
        if (triggeredExitRef.current[leg] !== posKey) {
          triggeredExitRef.current[leg] = posKey;
          onExitAll(leg);
        }
      }
    };
    checkAutoExit('CE', ceOpenPos, liveCeLtp);
    checkAutoExit('PE', peOpenPos, livePeLtp);

    return () => {
      cancelled = true;
    };
  }, [chartsReady, ceOpenPos, peOpenPos, liveCeLtp, livePeLtp, darkMode, onExitAll, onSetSl]);

  return (
    <div
      ref={containerRef}
      style={{ width: '100%', height: `${height}px` }}
      className="overflow-hidden"
    />
  );
}
