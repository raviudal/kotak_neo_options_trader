import React from 'react';
import { AlertTriangle, RefreshCw, Trash2 } from 'lucide-react';

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null, errorInfo: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, errorInfo) {
    console.error('NEOTRADER ErrorBoundary caught error:', error, errorInfo);
    this.setState({ errorInfo });
  }

  handleReset = () => {
    try {
      localStorage.removeItem('user');
      localStorage.removeItem('token');
      localStorage.removeItem('naked_trader_settings');
    } catch {}
    window.location.reload(true);
  };

  handleReload = () => {
    window.location.reload();
  };

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-[#f4f4f0] flex items-center justify-center p-4 font-sans text-black">
          <div className="w-full max-w-lg bg-white border-2 border-black rounded-2xl shadow-[6px_6px_0px_0px_#000] p-6 space-y-4">
            <div className="flex items-center gap-3 border-b-2 border-black pb-3">
              <div className="p-2.5 rounded-xl bg-rose-100 border-2 border-black text-rose-600 shadow-[2px_2px_0px_0px_#000]">
                <AlertTriangle className="w-6 h-6" />
              </div>
              <div>
                <h2 className="text-lg font-black text-black">Application Runtime Exception</h2>
                <p className="text-xs text-neutral-600 font-medium">NEOTRADER encountered an unexpected error while rendering.</p>
              </div>
            </div>

            <div className="bg-neutral-50 border border-neutral-200 rounded-xl p-3 font-mono text-xs text-rose-700 overflow-x-auto max-h-40 whitespace-pre-wrap break-all">
              {this.state.error?.toString() || 'Unknown error'}
            </div>

            <div className="flex flex-col sm:flex-row items-center gap-2 pt-2">
              <button
                type="button"
                onClick={this.handleReload}
                className="w-full sm:flex-1 py-2.5 px-4 rounded-xl border-2 border-black bg-white hover:bg-neutral-100 text-black text-xs font-bold flex items-center justify-center gap-2 shadow-[2px_2px_0px_0px_#000] cursor-pointer"
              >
                <RefreshCw className="w-4 h-4" />
                <span>Reload Terminal</span>
              </button>
              <button
                type="button"
                onClick={this.handleReset}
                className="w-full sm:flex-1 py-2.5 px-4 rounded-xl border-2 border-black bg-[#ff90e8] hover:bg-[#ff7be5] text-black text-xs font-black flex items-center justify-center gap-2 shadow-[2px_2px_0px_0px_#000] cursor-pointer"
              >
                <Trash2 className="w-4 h-4" />
                <span>Reset Cache & Reload</span>
              </button>
            </div>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}
