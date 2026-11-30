import React, { useState, useEffect, useMemo, useRef } from 'react';
import { 
  Table, RefreshCw, X, Calendar, TrendingUp, TrendingDown, 
  Activity, Shield, Zap, Info, Filter, ArrowUpRight, ArrowDownRight,
  Crosshair, Layers
} from 'lucide-react';
import { api } from '../services/api';

// Format numeric values into human-readable Indian stock market units (Lakhs / K)
const formatNumber = (num) => {
  if (num === null || num === undefined || isNaN(num) || num === 0) return '0';
  const abs = Math.abs(num);
  if (abs >= 10000000) return `${(num / 10000000).toFixed(2)} Cr`;
  if (abs >= 100000) return `${(num / 100000).toFixed(2)} L`;
  if (abs >= 1000) return `${(num / 1000).toFixed(1)} K`;
  return num.toLocaleString('en-IN');
};

export default function OptionChain({ isOpen, onClose, niftySpot, sensexSpot }) {
  const [underlying, setUnderlying] = useState('NIFTY'); // 'NIFTY' | 'SENSEX'
  const [chain, setChain] = useState([]);
  const [expiries, setExpiries] = useState([]);
  const [selectedExpiry, setSelectedExpiry] = useState('');
  const [atmStrike, setAtmStrike] = useState(0);
  const [spotPrice, setSpotPrice] = useState(0);
  const [strikeCount, setStrikeCount] = useState(12); // ±12 strikes around ATM
  const [summary, setSummary] = useState({
    total_ce_oi: 0,
    total_pe_oi: 0,
    total_ce_vol: 0,
    total_pe_vol: 0,
    pcr: 1.0,
    max_pain: 0,
    is_live: false
  });
  const [loading, setLoading] = useState(false);
  const [lastUpdated, setLastUpdated] = useState(null);

  const tableContainerRef = useRef(null);

  const activeSpot = underlying === 'SENSEX' 
    ? (sensexSpot || spotPrice || 80000) 
    : (niftySpot || spotPrice || 25150);

  // 1. Fetch available expiries when modal opens or underlying changes
  useEffect(() => {
    if (!isOpen) return;

    let isMounted = true;
    api.getExpiries(underlying)
      .then((data) => {
        if (!isMounted) return;
        if (Array.isArray(data) && data.length > 0) {
          setExpiries(data);
          const currentValid = data.some(d => d.code === selectedExpiry);
          if (!currentValid) {
            setSelectedExpiry(data[0].code);
          }
        }
      })
      .catch((err) => console.error("Error fetching expiries:", err));

    return () => {
      isMounted = false;
    };
  }, [isOpen, underlying]);

  // 2. Fetch Option Chain data
  const fetchChain = async (exp = selectedExpiry, und = underlying, count = strikeCount) => {
    setLoading(true);
    try {
      const res = await api.getOptionChain(exp, und, count);
      setChain(res.chain || []);
      if (res.atm_strike) setAtmStrike(res.atm_strike);
      if (res.spot_price) setSpotPrice(res.spot_price);
      setSummary({
        total_ce_oi: res.total_ce_oi || 0,
        total_pe_oi: res.total_pe_oi || 0,
        total_ce_vol: res.total_ce_vol || 0,
        total_pe_vol: res.total_pe_vol || 0,
        pcr: res.pcr !== undefined ? res.pcr : 1.0,
        max_pain: res.max_pain || 0,
        is_live: Boolean(res.is_live)
      });
      setLastUpdated(new Date().toLocaleTimeString('en-IN', { hour12: true }));
    } catch (e) {
      console.error("Option chain fetch error:", e);
    } finally {
      setLoading(false);
    }
  };

  // Trigger fetch when expiry, underlying, or strike count changes
  useEffect(() => {
    if (isOpen && selectedExpiry) {
      fetchChain(selectedExpiry, underlying, strikeCount);
    }
  }, [isOpen, selectedExpiry, underlying, strikeCount]);

  // Max OI values across the chain for visual proportion bars
  const maxCeOi = useMemo(() => {
    return Math.max(...chain.map(item => item.ce?.oi || 0), 1);
  }, [chain]);

  const maxPeOi = useMemo(() => {
    return Math.max(...chain.map(item => item.pe?.oi || 0), 1);
  }, [chain]);

  // Scroll to ATM strike row smoothly
  const scrollToAtm = () => {
    if (!tableContainerRef.current) return;
    const atmRow = tableContainerRef.current.querySelector('[data-is-atm="true"]');
    if (atmRow) {
      atmRow.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  };

  if (!isOpen) return null;

  // PCR sentiment indicator
  const pcrSentiment = summary.pcr >= 1.25 
    ? { label: 'Bullish', color: 'text-emerald-700 bg-emerald-50 border-emerald-300' }
    : summary.pcr >= 0.95 
      ? { label: 'Mildly Bullish / Neutral', color: 'text-blue-700 bg-blue-50 border-blue-300' }
      : summary.pcr >= 0.75 
        ? { label: 'Mildly Bearish', color: 'text-amber-700 bg-amber-50 border-amber-300' }
        : { label: 'Strongly Bearish', color: 'text-rose-700 bg-rose-50 border-rose-300' };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-4 bg-slate-900/60 backdrop-blur-sm animate-in fade-in duration-200">
      <div className="w-full max-w-6xl bg-white border border-slate-200/90 rounded-2xl shadow-2xl p-4 sm:p-5 relative max-h-[92vh] flex flex-col text-slate-800 font-sans">
        
        {/* ── TOP HEADER ── */}
        <div className="flex flex-col gap-3 pb-3.5 border-b border-slate-200">
          <div className="flex flex-wrap items-center justify-between gap-3">
            
            {/* Title & Underlying Selector */}
            <div className="flex items-center gap-3">
              <div className="p-2 rounded-xl bg-blue-50 text-blue-600 border border-blue-200 shadow-2xs">
                <Table className="w-5 h-5" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <h3 className="text-base font-black text-slate-900 tracking-tight">Live Option Chain</h3>
                  <div className="flex bg-slate-100 p-0.5 rounded-lg border border-slate-200 text-xs font-bold">
                    {['NIFTY', 'SENSEX'].map((und) => (
                      <button
                        key={und}
                        type="button"
                        onClick={() => setUnderlying(und)}
                        className={`px-2.5 py-0.5 rounded-md transition-all cursor-pointer ${
                          underlying === und 
                            ? 'bg-blue-600 text-white shadow-xs' 
                            : 'text-slate-600 hover:text-slate-900'
                        }`}
                      >
                        {und}
                      </button>
                    ))}
                  </div>
                  {summary.is_live && (
                    <span className="flex items-center gap-1 text-[10px] font-bold px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-300">
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse"></span>
                      <span>LIVE</span>
                    </span>
                  )}
                </div>
                <p className="text-xs text-slate-500 font-medium mt-0.5">
                  Spot: <strong className="font-mono text-slate-900 font-black">₹{Number(activeSpot).toFixed(2)}</strong> • ATM: <strong className="font-mono text-blue-700 font-black">{atmStrike}</strong>
                  {lastUpdated && <span className="ml-2 text-[10px] text-slate-400">({lastUpdated})</span>}
                </p>
              </div>
            </div>

            {/* Controls: Expiry, Strike Count, Jump ATM, Refresh, Close */}
            <div className="flex items-center gap-2">
              
              {/* Expiry Dropdown */}
              <div className="flex items-center gap-1.5 bg-slate-50 border border-slate-200 rounded-xl px-2.5 py-1.5 shadow-2xs text-xs font-semibold">
                <Calendar className="w-3.5 h-3.5 text-blue-600 shrink-0" />
                <select
                  value={selectedExpiry}
                  onChange={(e) => setSelectedExpiry(e.target.value)}
                  className="bg-transparent text-xs text-slate-800 font-bold focus:outline-none cursor-pointer"
                >
                  {expiries.map(exp => (
                    <option key={exp.code} value={exp.code} className="bg-white text-slate-800 font-medium">
                      {exp.display || exp.code}
                    </option>
                  ))}
                </select>
              </div>

              {/* Strikes count filter */}
              <div className="hidden sm:flex items-center gap-1 bg-slate-50 border border-slate-200 rounded-xl px-2 py-1.5 text-xs font-semibold text-slate-600">
                <span>Strikes:</span>
                <select
                  value={strikeCount}
                  onChange={(e) => setStrikeCount(Number(e.target.value))}
                  className="bg-transparent font-bold text-slate-800 focus:outline-none cursor-pointer"
                >
                  <option value={8}>±8 (16)</option>
                  <option value={12}>±12 (24)</option>
                  <option value={16}>±16 (32)</option>
                  <option value={20}>±20 (40)</option>
                </select>
              </div>

              {/* Jump to ATM Button */}
              <button
                type="button"
                onClick={scrollToAtm}
                title="Scroll to ATM strike"
                className="hidden md:flex items-center gap-1 px-2.5 py-1.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-bold shadow-2xs cursor-pointer transition-colors"
              >
                <Crosshair className="w-3.5 h-3.5 text-amber-500" />
                <span>ATM</span>
              </button>

              {/* Refresh Button */}
              <button
                type="button"
                onClick={() => fetchChain()}
                disabled={loading}
                title="Refresh option quotes and open interest in single batch request"
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 shadow-2xs cursor-pointer disabled:opacity-50 transition-colors"
              >
                <RefreshCw className={`w-3.5 h-3.5 text-blue-600 ${loading ? 'animate-spin' : ''}`} />
                <span className="hidden sm:inline">Refresh</span>
              </button>

              {/* Close Modal Button */}
              <button
                type="button"
                onClick={onClose}
                className="p-1.5 rounded-xl border border-slate-200 bg-white hover:bg-rose-50 hover:border-rose-200 hover:text-rose-600 text-slate-500 shadow-2xs transition-colors cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* ── KEY METRICS BAR: Total OI, PCR, Max Pain ── */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
            {/* Total Call OI */}
            <div className="bg-emerald-50/50 border border-emerald-200/80 rounded-xl p-2.5 flex items-center justify-between">
              <div>
                <span className="text-[10px] uppercase font-bold text-emerald-800 tracking-wider block">Total Calls OI</span>
                <span className="text-sm font-black font-mono text-emerald-900">{formatNumber(summary.total_ce_oi)}</span>
              </div>
              <span className="text-[11px] font-semibold text-emerald-700 font-mono">Vol: {formatNumber(summary.total_ce_vol)}</span>
            </div>

            {/* Total Put OI */}
            <div className="bg-rose-50/50 border border-rose-200/80 rounded-xl p-2.5 flex items-center justify-between">
              <div>
                <span className="text-[10px] uppercase font-bold text-rose-800 tracking-wider block">Total Puts OI</span>
                <span className="text-sm font-black font-mono text-rose-900">{formatNumber(summary.total_pe_oi)}</span>
              </div>
              <span className="text-[11px] font-semibold text-rose-700 font-mono">Vol: {formatNumber(summary.total_pe_vol)}</span>
            </div>

            {/* PCR (Put-Call Ratio) */}
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-2.5 flex items-center justify-between">
              <div>
                <span className="text-[10px] uppercase font-bold text-slate-500 tracking-wider block">PCR (OI Ratio)</span>
                <span className="text-sm font-black font-mono text-slate-900">{summary.pcr.toFixed(2)}</span>
              </div>
              <span className={`text-[10px] font-bold px-1.5 py-0.5 rounded border ${pcrSentiment.color}`}>
                {pcrSentiment.label}
              </span>
            </div>

            {/* Max Pain Strike */}
            <div className="bg-slate-50 border border-slate-200 rounded-xl p-2.5 flex items-center justify-between">
              <div>
                <span className="text-[10px] uppercase font-bold text-slate-500 tracking-wider block">Max Pain Strike</span>
                <span className="text-sm font-black font-mono text-purple-700">{summary.max_pain || atmStrike}</span>
              </div>
              <span className="text-[10px] text-slate-500 font-medium">Pinning Level</span>
            </div>
          </div>
        </div>

        {/* ── OPTION CHAIN TABLE ── */}
        <div ref={tableContainerRef} className="overflow-auto flex-1 rounded-xl border border-slate-200 mt-3 shadow-xs">
          <table className="w-full text-xs text-center font-mono border-collapse">
            
            {/* Table Header */}
            <thead className="sticky top-0 z-20 bg-white shadow-xs">
              {/* Group Header Row */}
              <tr className="text-[11px] font-black uppercase tracking-wider border-b border-slate-200">
                <th colSpan="5" className="py-2.5 px-3 bg-emerald-50 text-emerald-900 border-r border-slate-200">
                  <div className="flex items-center justify-center gap-1.5 font-sans font-black">
                    <span className="w-2 h-2 rounded-full bg-emerald-500"></span>
                    <span>CALLS (CE)</span>
                  </div>
                </th>
                <th className="py-2.5 px-4 bg-slate-900 text-white font-sans font-black tracking-widest text-xs">
                  STRIKE
                </th>
                <th colSpan="5" className="py-2.5 px-3 bg-rose-50 text-rose-900 border-l border-slate-200">
                  <div className="flex items-center justify-center gap-1.5 font-sans font-black">
                    <span className="w-2 h-2 rounded-full bg-rose-500"></span>
                    <span>PUTS (PE)</span>
                  </div>
                </th>
              </tr>

              {/* Column Labels */}
              <tr className="bg-slate-100/90 text-slate-700 text-[10px] font-bold border-b border-slate-200">
                {/* Calls Headers */}
                <th className="py-1.5 px-2 text-right w-20">OI</th>
                <th className="py-1.5 px-2 text-right w-16">Vol</th>
                <th className="py-1.5 px-2 text-right w-14">IV %</th>
                <th className="py-1.5 px-2 text-right w-20">Chg (₹)</th>
                <th className="py-1.5 px-3 text-right font-black text-slate-900 border-r border-slate-300 w-24">LTP (₹)</th>

                {/* Strike Header */}
                <th className="py-1.5 px-4 text-center font-black text-slate-900 bg-slate-200/80 w-28">
                  {underlying}
                </th>

                {/* Puts Headers */}
                <th className="py-1.5 px-3 text-left font-black text-slate-900 border-l border-slate-300 w-24">LTP (₹)</th>
                <th className="py-1.5 px-2 text-left w-20">Chg (₹)</th>
                <th className="py-1.5 px-2 text-left w-14">IV %</th>
                <th className="py-1.5 px-2 text-left w-16">Vol</th>
                <th className="py-1.5 px-2 text-left w-20">OI</th>
              </tr>
            </thead>

            {/* Table Body */}
            <tbody className="divide-y divide-slate-100 bg-white text-slate-800">
              {chain.length === 0 ? (
                <tr>
                  <td colSpan="11" className="py-12 text-center text-slate-400 font-sans text-xs">
                    {loading ? (
                      <div className="flex items-center justify-center gap-2">
                        <RefreshCw className="w-4 h-4 animate-spin text-blue-600" />
                        <span>Loading option chain & quotes...</span>
                      </div>
                    ) : (
                      'No contracts available for the selected expiry.'
                    )}
                  </td>
                </tr>
              ) : (
                chain.map((item) => {
                  const isAtm = item.is_atm;
                  const strike = item.strike;
                  const ce = item.ce;
                  const pe = item.pe;

                  // ITM conditions:
                  // For CALLS: ITM if strike < spot
                  // For PUTS: ITM if strike > spot
                  const isCeItm = item.is_ce_itm !== undefined ? item.is_ce_itm : (strike < activeSpot);
                  const isPeItm = item.is_pe_itm !== undefined ? item.is_pe_itm : (strike > activeSpot);

                  // Calculate OI bar percentage
                  const ceOiPct = ce?.oi ? Math.min(100, Math.round((ce.oi / maxCeOi) * 100)) : 0;
                  const peOiPct = pe?.oi ? Math.min(100, Math.round((pe.oi / maxPeOi) * 100)) : 0;

                  const isCeChgPos = (ce?.change || 0) >= 0;
                  const isPeChgPos = (pe?.change || 0) >= 0;

                  return (
                    <tr
                      key={strike}
                      data-is-atm={isAtm ? "true" : undefined}
                      className={`transition-colors hover:bg-blue-50/40 ${
                        isAtm ? 'ring-2 ring-amber-400 ring-inset bg-amber-50/40 font-bold' : ''
                      }`}
                    >
                      {/* ── CALLS (CE) SIDE ── */}
                      
                      {/* CE OI with horizontal background bar */}
                      <td className={`py-2 px-2 text-right relative font-mono text-xs ${isCeItm ? 'bg-amber-50/30 font-semibold' : ''}`}>
                        <div
                          className="absolute inset-y-0 right-0 bg-emerald-200/35 pointer-events-none"
                          style={{ width: `${ceOiPct}%` }}
                        />
                        <span className="relative z-10 font-bold text-slate-800" title={`Full OI: ${(ce?.oi || 0).toLocaleString('en-IN')}`}>
                          {formatNumber(ce?.oi)}
                        </span>
                      </td>

                      {/* CE Volume */}
                      <td className={`py-2 px-2 text-right text-slate-600 font-mono text-[11px] ${isCeItm ? 'bg-amber-50/30' : ''}`}>
                        {formatNumber(ce?.volume)}
                      </td>

                      {/* CE IV */}
                      <td className={`py-2 px-2 text-right text-slate-500 font-mono text-[11px] ${isCeItm ? 'bg-amber-50/30' : ''}`}>
                        {ce?.iv ? `${ce.iv}%` : '--'}
                      </td>

                      {/* CE Change */}
                      <td className={`py-2 px-2 text-right font-mono text-[11px] font-semibold ${isCeItm ? 'bg-amber-50/30' : ''} ${
                        isCeChgPos ? 'text-emerald-600' : 'text-rose-600'
                      }`}>
                        {ce?.change !== undefined && ce?.change !== null ? (
                          <>
                            {isCeChgPos ? '+' : ''}{Number(ce.change).toFixed(2)}
                            {ce.pct_change ? <span className="text-[9px] block opacity-80">({isCeChgPos ? '+' : ''}{ce.pct_change}%)</span> : null}
                          </>
                        ) : '--'}
                      </td>

                      {/* CE LTP */}
                      <td className={`py-2 px-3 text-right font-mono text-xs font-black border-r border-slate-300 text-slate-900 ${
                        isCeItm ? 'bg-amber-100/40' : ''
                      }`}>
                        {ce?.ltp ? `₹${Number(ce.ltp).toFixed(2)}` : '--'}
                      </td>

                      {/* ── CENTER STRIKE ── */}
                      <td className={`py-2 px-4 text-center font-black text-xs font-mono select-none ${
                        isAtm 
                          ? 'bg-amber-400 text-slate-950 font-black shadow-xs' 
                          : 'bg-slate-100/80 text-slate-900'
                      }`}>
                        <div className="flex items-center justify-center gap-1.5">
                          <span>{strike}</span>
                          {isAtm && (
                            <span className="text-[9px] font-sans font-black bg-slate-950 text-white px-1.5 py-0.2 rounded shadow-2xs">
                              ATM
                            </span>
                          )}
                        </div>
                      </td>

                      {/* ── PUTS (PE) SIDE ── */}

                      {/* PE LTP */}
                      <td className={`py-2 px-3 text-left font-mono text-xs font-black border-l border-slate-300 text-slate-900 ${
                        isPeItm ? 'bg-amber-100/40' : ''
                      }`}>
                        {pe?.ltp ? `₹${Number(pe.ltp).toFixed(2)}` : '--'}
                      </td>

                      {/* PE Change */}
                      <td className={`py-2 px-2 text-left font-mono text-[11px] font-semibold ${isPeItm ? 'bg-amber-50/30' : ''} ${
                        isPeChgPos ? 'text-emerald-600' : 'text-rose-600'
                      }`}>
                        {pe?.change !== undefined && pe?.change !== null ? (
                          <>
                            {isPeChgPos ? '+' : ''}{Number(pe.change).toFixed(2)}
                            {pe.pct_change ? <span className="text-[9px] block opacity-80">({isPeChgPos ? '+' : ''}{pe.pct_change}%)</span> : null}
                          </>
                        ) : '--'}
                      </td>

                      {/* PE IV */}
                      <td className={`py-2 px-2 text-left text-slate-500 font-mono text-[11px] ${isPeItm ? 'bg-amber-50/30' : ''}`}>
                        {pe?.iv ? `${pe.iv}%` : '--'}
                      </td>

                      {/* PE Volume */}
                      <td className={`py-2 px-2 text-left text-slate-600 font-mono text-[11px] ${isPeItm ? 'bg-amber-50/30' : ''}`}>
                        {formatNumber(pe?.volume)}
                      </td>

                      {/* PE OI with horizontal background bar */}
                      <td className={`py-2 px-2 text-left relative font-mono text-xs ${isPeItm ? 'bg-amber-50/30 font-semibold' : ''}`}>
                        <div
                          className="absolute inset-y-0 left-0 bg-rose-200/35 pointer-events-none"
                          style={{ width: `${peOiPct}%` }}
                        />
                        <span className="relative z-10 font-bold text-slate-800" title={`Full OI: ${(pe?.oi || 0).toLocaleString('en-IN')}`}>
                          {formatNumber(pe?.oi)}
                        </span>
                      </td>

                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* ── FOOTER LEGEND ── */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-3 mt-1 text-[11px] text-slate-500 font-medium border-t border-slate-200">
          <div className="flex items-center gap-4">
            <div className="flex items-center gap-1.5">
              <span className="w-3 h-3 rounded bg-amber-100/70 border border-amber-300"></span>
              <span>In-the-Money (ITM)</span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="w-3 h-3 rounded bg-white border border-slate-200"></span>
              <span>Out-of-the-Money (OTM)</span>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="w-3 h-3 rounded bg-amber-400 border border-amber-500"></span>
              <span>At-the-Money (ATM)</span>
            </div>
          </div>
          <div className="text-[11px] text-slate-400">
            Quotes retrieved in single batch call • Open interest (OI) shown in Lakhs (L)
          </div>
        </div>

      </div>
    </div>
  );
}
