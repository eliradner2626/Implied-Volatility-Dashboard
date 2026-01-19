import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog
import threading
import time
from datetime import datetime

import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract

import warnings
warnings.filterwarnings("ignore", category=UserWarning, module="matplotlib")


# -----------------------------
# IB API Client/Wrapper
# -----------------------------
class IBGateway(EWrapper, EClient):
    """
    Minimal IB wrapper that:
      - tracks connection readiness (via nextValidId)
      - collects historical bars into a dict keyed by reqId
      - signals completion via threading.Event
      - forwards errors via a user-provided callback
    """

    def __init__(self, on_log=None):
        EClient.__init__(self, self)
        self._on_log = on_log

        self.is_ready = False
        self._hist_store = {}         # reqId -> list[dict]
        self._hist_done_event = {}    # reqId -> threading.Event
        self._lock = threading.Lock()

    def _log(self, msg: str):
        if callable(self._on_log):
            self._on_log(msg)
        else:
            print(msg)

    def nextValidId(self, orderId: int):
        self.is_ready = True
        self._log("IB connection handshake complete (nextValidId received).")

    def error(self, reqId, errorCode, errorString):
        # Keep your original ignore rule if it spams:
        if errorCode == 2176 and "fractional share" in str(errorString).lower():
            return
        self._log(f"IB Error | reqId={reqId} code={errorCode} msg={errorString}")

    # --- Historical data callbacks ---
    def historicalData(self, reqId, bar):
        row = {
            "date": bar.date,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
        }
        with self._lock:
            self._hist_store.setdefault(reqId, []).append(row)

    def historicalDataEnd(self, reqId, start, end):
        self._log(f"Historical data completed | reqId={reqId} start={start} end={end}")
        with self._lock:
            ev = self._hist_done_event.get(reqId)
        if ev is not None:
            ev.set()

    # --- Helper API ---
    def request_historical(self, reqId: int, contract: Contract, duration: str, bar_size: str,
                           what_to_show: str, use_rth: int = 1, timeout_sec: int = 30) -> pd.DataFrame:
        """
        Synchronous convenience wrapper around reqHistoricalData.
        Waits for historicalDataEnd (or timeout).
        """
        done = threading.Event()
        with self._lock:
            self._hist_store[reqId] = []
            self._hist_done_event[reqId] = done

        self.reqHistoricalData(
            reqId=reqId,
            contract=contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=use_rth,
            formatDate=1,
            keepUpToDate=False,
            chartOptions=[]
        )

        ok = done.wait(timeout=timeout_sec)
        if not ok:
            self._log(f"Timed out waiting for historical data end | reqId={reqId}")

        with self._lock:
            rows = list(self._hist_store.get(reqId, []))

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows)
        # IB sometimes returns date as "YYYYMMDD" or unix-like string depending on settings
        df["date"] = pd.to_datetime(df["date"], errors="coerce")
        df = df.dropna(subset=["date"]).set_index("date").sort_index()
        return df


# -----------------------------
# Dashboard / UI
# -----------------------------
class VolatilityLensApp:
    """
    A small GUI to:
      - connect to IB TWS/Gateway
      - fetch OPTION_IMPLIED_VOLATILITY daily bars for an underlying
      - compute rolling percentile regime + forward-window analysis
      - plot 3 charts
      - export processed data
    """

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Volatility Lens (IB Implied Vol Dashboard)")
        self.root.geometry("1450x1200")

        # Data state
        self.raw_df: pd.DataFrame | None = None
        self.vol_df: pd.DataFrame | None = None
        self.current_iv: float | None = None

        # IB state
        self._req_id = 1
        self.connected = False
        self.ib = IBGateway(on_log=self.log)

        # defaults / config
        self.trading_days = 252

        self._build_ui()

    # ---------- UI helpers ----------
    def log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.status_box.insert(tk.END, f"[{ts}] {msg}\n")
        self.status_box.see(tk.END)
        self.root.update_idletasks()

    @staticmethod
    def _make_stock_contract(symbol: str) -> Contract:
        c = Contract()
        c.symbol = symbol.upper().strip()
        c.secType = "STK"
        c.exchange = "SMART"
        c.currency = "USD"
        return c

    def _build_ui(self):
        main = ttk.Frame(self.root, padding="10")
        main.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        # Row weights: keep plots expanding
        main.rowconfigure(6, weight=1)
        main.columnconfigure(0, weight=1)

        # --- Connection ---
        conn = ttk.LabelFrame(main, text="IB Connection", padding="6")
        conn.grid(row=0, column=0, sticky="ew", pady=(0, 8))

        ttk.Label(conn, text="Host:").grid(row=0, column=0, padx=(0, 6))
        self.host_var = tk.StringVar(value="127.0.0.1")
        ttk.Entry(conn, textvariable=self.host_var, width=14).grid(row=0, column=1, padx=(0, 12))

        ttk.Label(conn, text="Port:").grid(row=0, column=2, padx=(0, 6))
        self.port_var = tk.StringVar(value="7497")
        ttk.Entry(conn, textvariable=self.port_var, width=8).grid(row=0, column=3, padx=(0, 12))

        self.btn_connect = ttk.Button(conn, text="Connect", command=self.connect)
        self.btn_connect.grid(row=0, column=4, padx=(0, 8))

        self.btn_disconnect = ttk.Button(conn, text="Disconnect", command=self.disconnect, state="disabled")
        self.btn_disconnect.grid(row=0, column=5)

        # --- Query controls ---
        query = ttk.LabelFrame(main, text="Query + Settings", padding="6")
        query.grid(row=1, column=0, sticky="ew", pady=(0, 8))

        ttk.Label(query, text="Symbol:").grid(row=0, column=0, padx=(0, 6))
        self.symbol_var = tk.StringVar(value="SPY")
        ttk.Entry(query, textvariable=self.symbol_var, width=10).grid(row=0, column=1, padx=(0, 14))

        ttk.Label(query, text="Duration:").grid(row=0, column=2, padx=(0, 6))
        self.duration_var = tk.StringVar(value="2 Y")
        ttk.Entry(query, textvariable=self.duration_var, width=10).grid(row=0, column=3, padx=(0, 14))

        ttk.Label(query, text="Bar Size:").grid(row=0, column=4, padx=(0, 6))
        self.bar_size_var = tk.StringVar(value="1 day")
        ttk.Entry(query, textvariable=self.bar_size_var, width=10).grid(row=0, column=5, padx=(0, 14))

        # Annualization toggle
        self.ib_annualized_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            query,
            text="IB data is already annualized (common)",
            variable=self.ib_annualized_var
        ).grid(row=0, column=6, padx=(0, 14))

        ttk.Label(query, text="Percentile Window (days):").grid(row=1, column=0, padx=(0, 6), pady=(6, 0))
        self.pctl_window_var = tk.StringVar(value="252")
        ttk.Entry(query, textvariable=self.pctl_window_var, width=10).grid(row=1, column=1, padx=(0, 14), pady=(6, 0))

        ttk.Label(query, text="Forward Window (days):").grid(row=1, column=2, padx=(0, 6), pady=(6, 0))
        self.fwd_window_var = tk.StringVar(value="30")
        ttk.Entry(query, textvariable=self.fwd_window_var, width=10).grid(row=1, column=3, padx=(0, 14), pady=(6, 0))

        self.btn_query = ttk.Button(query, text="Fetch IV History", command=self.fetch_iv, state="disabled")
        self.btn_query.grid(row=1, column=4, padx=(0, 8), pady=(6, 0))

        self.btn_analyze = ttk.Button(query, text="Run Analysis", command=self.analyze, state="disabled")
        self.btn_analyze.grid(row=1, column=5, padx=(0, 8), pady=(6, 0))

        self.btn_export = ttk.Button(query, text="Export CSV", command=self.export_csv, state="disabled")
        self.btn_export.grid(row=1, column=6, padx=(0, 8), pady=(6, 0))

        # --- Current IV summary ---
        summary = ttk.LabelFrame(main, text="Summary", padding="6")
        summary.grid(row=2, column=0, sticky="ew", pady=(0, 8))

        ttk.Label(summary, text="Current IV:").grid(row=0, column=0, padx=(0, 6))
        self.lbl_current = ttk.Label(summary, text="N/A", font=("Arial", 12, "bold"))
        self.lbl_current.grid(row=0, column=1, padx=(0, 18))

        ttk.Label(summary, text="Vol Range:").grid(row=0, column=2, padx=(0, 6))
        self.lbl_range = ttk.Label(summary, text="N/A")
        self.lbl_range.grid(row=0, column=3, padx=(0, 18))

        ttk.Label(summary, text="Regime:").grid(row=0, column=4, padx=(0, 6))
        self.lbl_regime = ttk.Label(summary, text="N/A", font=("Arial", 11, "bold"))
        self.lbl_regime.grid(row=0, column=5, padx=(0, 18))

        ttk.Label(summary, text="Percentile:").grid(row=0, column=6, padx=(0, 6))
        self.lbl_pctl = ttk.Label(summary, text="N/A")
        self.lbl_pctl.grid(row=0, column=7, padx=(0, 18))

        ttk.Label(summary, text="Signal:").grid(row=0, column=8, padx=(0, 6))
        self.lbl_signal = ttk.Label(summary, text="N/A")
        self.lbl_signal.grid(row=0, column=9, padx=(0, 18))

        # --- Status log ---
        status = ttk.LabelFrame(main, text="Status", padding="6")
        status.grid(row=3, column=0, sticky="ew", pady=(0, 8))
        status.columnconfigure(0, weight=1)

        self.status_box = scrolledtext.ScrolledText(status, height=7)
        self.status_box.grid(row=0, column=0, sticky="ew")

        # --- Plots ---
        plots = ttk.LabelFrame(main, text="Charts", padding="6")
        plots.grid(row=6, column=0, sticky="nsew")
        plots.columnconfigure(0, weight=1)
        plots.rowconfigure(0, weight=1)

        self.fig, (self.ax1, self.ax2, self.ax3) = plt.subplots(1, 3, figsize=(18, 6))
        self.canvas = FigureCanvasTkAgg(self.fig, plots)
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")

    # ---------- Connection ----------
    def connect(self):
        try:
            host = self.host_var.get().strip()
            port = int(self.port_var.get().strip())
        except Exception:
            messagebox.showerror("Invalid Settings", "Please provide a valid host/port.")
            return

        self.log(f"Connecting to IB at {host}:{port} ...")

        def _run_ib():
            try:
                self.ib.connect(host, port, clientId=0)
                self.ib.run()
            except Exception as e:
                self.log(f"IB thread error: {e}")

        t = threading.Thread(target=_run_ib, daemon=True)
        t.start()

        # Wait briefly for nextValidId handshake
        for _ in range(60):
            if self.ib.is_ready:
                break
            time.sleep(0.1)

        if self.ib.is_ready:
            self.connected = True
            self.btn_connect.config(state="disabled")
            self.btn_disconnect.config(state="normal")
            self.btn_query.config(state="normal")
            self.log("Connected.")
        else:
            self.log("Connection not confirmed (no nextValidId yet). Check TWS/Gateway + port.")

    def disconnect(self):
        try:
            self.ib.disconnect()
        except Exception as e:
            self.log(f"Disconnect error: {e}")

        self.connected = False
        self.btn_connect.config(state="normal")
        self.btn_disconnect.config(state="disabled")
        self.btn_query.config(state="disabled")
        self.btn_analyze.config(state="disabled")
        self.btn_export.config(state="disabled")

        self.raw_df = None
        self.vol_df = None
        self.current_iv = None
        self._update_summary(reset=True)

        self.log("Disconnected.")

    # ---------- Data ----------
    def fetch_iv(self):
        if not self.connected:
            messagebox.showerror("Not Connected", "Connect to IB first.")
            return

        symbol = self.symbol_var.get().strip().upper()
        duration = self.duration_var.get().strip()
        bar_size = self.bar_size_var.get().strip()

        if not symbol:
            messagebox.showerror("Missing Symbol", "Please enter a symbol.")
            return

        self.log(f"Requesting OPTION_IMPLIED_VOLATILITY | {symbol} | duration={duration} | bar={bar_size}")

        contract = self._make_stock_contract(symbol)
        req_id = self._req_id
        self._req_id += 1

        df = self.ib.request_historical(
            reqId=req_id,
            contract=contract,
            duration=duration,
            bar_size=bar_size,
            what_to_show="OPTION_IMPLIED_VOLATILITY",
            use_rth=1,
            timeout_sec=35,
        )

        if df.empty:
            self.log("No data received. The symbol may not support OPTION_IMPLIED_VOLATILITY via this request.")
            self.raw_df = None
            self.vol_df = None
            self.current_iv = None
            self._update_summary(reset=True)
            self.btn_analyze.config(state="disabled")
            self.btn_export.config(state="disabled")
            return

        self.raw_df = df.copy()

        # Interpret IV series as the "close" field
        self.raw_df["iv_raw"] = self.raw_df["close"].astype(float)

        self.log(f"Received {len(self.raw_df)} rows | {self.raw_df.index.min().date()} → {self.raw_df.index.max().date()}")
        self._process_iv()

        self.btn_analyze.config(state="normal")
        self.btn_export.config(state="normal")

    def _process_iv(self):
        if self.raw_df is None or self.raw_df.empty:
            return

        try:
            pctl_window = int(self.pctl_window_var.get())
            if pctl_window < 20:
                pctl_window = 20
        except Exception:
            pctl_window = 252

        # If IB already returns annualized IV (common), do NOT multiply by sqrt(252).
        if self.ib_annualized_var.get():
            iv = self.raw_df["iv_raw"].copy()
            annual_note = "IB annualized IV (no extra scaling)"
        else:
            iv = self.raw_df["iv_raw"] * np.sqrt(self.trading_days)
            annual_note = "Annualized via sqrt(252)"

        out = pd.DataFrame(index=self.raw_df.index)
        out["implied_vol"] = iv

        # Rolling percentile rank over chosen window
        out["iv_percentile"] = out["implied_vol"].rolling(window=pctl_window).rank(pct=True)

        self.vol_df = out.dropna().copy()

        if self.vol_df.empty:
            self.log("Not enough data after rolling calculations (try shorter window or longer duration).")
            self.current_iv = None
            self._update_summary(reset=True)
            return

        self.current_iv = float(self.vol_df["implied_vol"].iloc[-1])

        self.log(f"Processed IV | current={self.current_iv:.4f} ({self.current_iv*100:.2f}%) | {annual_note}")
        self._update_summary(reset=False)

    # ---------- Summary / Regime ----------
    def _update_summary(self, reset: bool):
        if reset or self.vol_df is None or self.vol_df.empty or self.current_iv is None:
            self.lbl_current.config(text="N/A", foreground="black")
            self.lbl_range.config(text="N/A")
            self.lbl_regime.config(text="N/A", foreground="black")
            self.lbl_pctl.config(text="N/A")
            self.lbl_signal.config(text="N/A", foreground="black")
            return

        vol_min = float(self.vol_df["implied_vol"].min())
        vol_mean = float(self.vol_df["implied_vol"].mean())
        vol_max = float(self.vol_df["implied_vol"].max())
        self.lbl_range.config(text=f"Min {vol_min:.3f} | Mean {vol_mean:.3f} | Max {vol_max:.3f}")

        self.lbl_current.config(text=f"{self.current_iv*100:.2f}%")

        p = float(self.vol_df["iv_percentile"].iloc[-1])
        self.lbl_pctl.config(text=f"{p:.1%}")

        # Regime buckets (percentile-based)
        if p >= 0.85:
            regime, reg_color = "HIGH IV", "red"
            signal, sig_color = "Mean reversion down bias", "blue"
        elif p >= 0.65:
            regime, reg_color = "ABOVE AVG IV", "orange"
            signal, sig_color = "Slight down bias", "blue"
        elif p >= 0.35:
            regime, reg_color = "MID IV", "black"
            signal, sig_color = "Neutral", "black"
        elif p >= 0.15:
            regime, reg_color = "BELOW AVG IV", "blue"
            signal, sig_color = "Slight up bias", "red"
        else:
            regime, reg_color = "LOW IV", "green"
            signal, sig_color = "Mean reversion up bias", "red"

        self.lbl_regime.config(text=regime, foreground=reg_color)
        self.lbl_signal.config(text=signal, foreground=sig_color)

        # Color current IV label based on percentile (more consistent than absolute thresholds)
        if p >= 0.85:
            self.lbl_current.config(foreground="red")
        elif p <= 0.15:
            self.lbl_current.config(foreground="green")
        else:
            self.lbl_current.config(foreground="black")

    # ---------- Analysis + Plots ----------
    def analyze(self):
        if self.vol_df is None or self.vol_df.empty:
            messagebox.showerror("No Data", "Fetch IV history first.")
            return

        try:
            fwd_window = int(self.fwd_window_var.get())
            if fwd_window < 5:
                fwd_window = 5
        except Exception:
            fwd_window = 30

        self.log(f"Running analysis | forward_window={fwd_window} days")

        series = self.vol_df["implied_vol"].copy()
        forward_avg = series.rolling(window=fwd_window, min_periods=fwd_window).mean().shift(-fwd_window)

        df = pd.DataFrame({
            "current_vol": series,
            "forward_vol": forward_avg,
        }).dropna()

        df["vol_diff"] = df["forward_vol"] - df["current_vol"]

        if len(df) < max(50, fwd_window + 5):
            self.log("Insufficient cleaned rows for analysis. Try longer duration or smaller windows.")
            return

        # Lazy import to keep startup fast
        from scipy import stats

        # Regression 1: forward ~ current
        slope1, intercept1, r1, p1, se1 = stats.linregress(df["current_vol"], df["forward_vol"])

        # Intersection with y=x (no-change)
        if abs(1 - slope1) > 1e-9:
            x_star = intercept1 / (1 - slope1)
        else:
            x_star = float(df["current_vol"].median())

        hi = df["current_vol"] > x_star
        lo = ~hi

        # Regression 2 (overall): diff ~ current
        slope2, intercept2, r2, p2, se2 = stats.linregress(df["current_vol"], df["vol_diff"])

        # Regime diff regressions
        def safe_regress(mask):
            if mask.sum() < 15:
                return None
            return stats.linregress(df.loc[mask, "current_vol"], df.loc[mask, "vol_diff"])

        reg_hi = safe_regress(hi)
        reg_lo = safe_regress(lo)

        # ---- Plot 1: forward vs current
        self.ax1.clear()
        self.ax1.scatter(df["current_vol"], df["forward_vol"], alpha=0.6, s=18)
        x = np.linspace(df["current_vol"].min(), df["current_vol"].max(), 120)
        self.ax1.plot(x, slope1 * x + intercept1, linewidth=2, label=f"Fit R²={r1**2:.3f}")
        mn = min(df["current_vol"].min(), df["forward_vol"].min())
        mx = max(df["current_vol"].max(), df["forward_vol"].max())
        self.ax1.plot([mn, mx], [mn, mx], linestyle="--", linewidth=1, alpha=0.7, label="y=x")
        self.ax1.set_title(f"Forward {fwd_window}D Avg IV vs Current\n"
                           f"y={slope1:.3f}x+{intercept1:.3f} (R²={r1**2:.3f})")
        self.ax1.set_xlabel("Current IV")
        self.ax1.set_ylabel(f"Forward {fwd_window}D Avg IV")
        self.ax1.grid(True, alpha=0.3)
        self.ax1.legend()

        # ---- Plot 2: diff vs current (regimes + lines)
        self.ax2.clear()
        self.ax2.scatter(df.loc[hi, "current_vol"], df.loc[hi, "vol_diff"], alpha=0.6, s=18, label="High-vol regime")
        self.ax2.scatter(df.loc[lo, "current_vol"], df.loc[lo, "vol_diff"], alpha=0.6, s=18, label="Low-vol regime")

        # overall diff line (helpful baseline)
        self.ax2.plot(x, slope2 * x + intercept2, linewidth=2, label=f"Overall diff fit R²={r2**2:.3f}")

        # regime lines
        if reg_hi is not None:
            sh, ih, rh, ph, seh = reg_hi
            xh = np.linspace(df.loc[hi, "current_vol"].min(), df.loc[hi, "current_vol"].max(), 120)
            self.ax2.plot(xh, sh * xh + ih, linewidth=2, label=f"High-regime fit R²={rh**2:.3f}")

        if reg_lo is not None:
            sl, il, rl, pl, sel = reg_lo
            xl = np.linspace(df.loc[lo, "current_vol"].min(), df.loc[lo, "current_vol"].max(), 120)
            self.ax2.plot(xl, sl * xl + il, linewidth=2, label=f"Low-regime fit R²={rl**2:.3f}")

        self.ax2.axhline(0, linestyle="--", linewidth=1, alpha=0.7, label="No change (diff=0)")
        self.ax2.axvline(x_star, linestyle=":", linewidth=1, alpha=0.7, label=f"Split @ {x_star:.3f}")
        self.ax2.set_title("Forward - Current (Diff) vs Current IV")
        self.ax2.set_xlabel("Current IV")
        self.ax2.set_ylabel(f"Diff (Forward {fwd_window}D Avg - Current)")
        self.ax2.grid(True, alpha=0.3)
        self.ax2.legend()

        # ---- Plot 3: time series + bands
        self.ax3.clear()
        self.ax3.plot(self.vol_df.index, self.vol_df["implied_vol"], linewidth=1, label="IV")

        q25 = float(self.vol_df["implied_vol"].quantile(0.25))
        q75 = float(self.vol_df["implied_vol"].quantile(0.75))
        mu = float(self.vol_df["implied_vol"].mean())

        self.ax3.axhline(q25, linestyle="--", alpha=0.7, label="25th pct")
        self.ax3.axhline(q75, linestyle="--", alpha=0.7, label="75th pct")
        self.ax3.axhline(mu, linestyle="--", alpha=0.7, label="Mean")

        if self.current_iv is not None:
            self.ax3.scatter(self.vol_df.index[-1], self.current_iv, s=90, zorder=5, label="Current")

        self.ax3.set_title("IV Time Series (bands)")
        self.ax3.set_xlabel("Date")
        self.ax3.set_ylabel("IV")
        self.ax3.grid(True, alpha=0.3)
        self.ax3.legend()
        self.ax3.tick_params(axis="x", rotation=45)

        self.fig.tight_layout()
        self.canvas.draw()

        self.log("Analysis complete.")

    # ---------- Export ----------
    def export_csv(self):
        if self.vol_df is None or self.vol_df.empty:
            messagebox.showerror("No Data", "Nothing to export yet.")
            return

        symbol = self.symbol_var.get().strip().upper() or "SYMBOL"
        default_name = f"{symbol}_iv_history.csv"

        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
            initialfile=default_name,
            title="Save IV Data to CSV",
        )
        if not path:
            return

        try:
            out = self.vol_df.copy()
            out.to_csv(path)
            self.log(f"Exported CSV: {path}")
        except Exception as e:
            messagebox.showerror("Export Failed", str(e))


def main():
    root = tk.Tk()
    app = VolatilityLensApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
