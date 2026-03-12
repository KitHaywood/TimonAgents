"""
diagnose_dd.py — Drawdown Investigation
=========================================
Answers:
1. WHEN did the MDD occur? (year-by-year returns + drawdown periods)
2. WHICH positions drove it? (worst trades by period)
3. WHY didn't RM protect? (position-level analysis during DD periods)
4. Was the portfolio exposed when it shouldn't have been?
"""
from __future__ import annotations
import time
import numpy as np
import pandas as pd
from universe import Universe
from signals import SignalEngine, load_price_data, precompute_indicators
from engine import BacktestEngine, PriceStore
from rm_policy import build_rm_policy
from allocator import build_allocator

universe = Universe()
all_tickers = universe.all_tickers_ever()
price_data = load_price_data(all_tickers, start_date="2006-01-01", end_date="2024-12-31")
indicator_data = precompute_indicators(price_data, verbose=False)
price_store = PriceStore(price_data)

# Config B — best risk-adjusted
def make_engine(rm_cfg):
    return BacktestEngine(
        price_store=price_store,
        signal_engine=SignalEngine(
            indicator_data=indicator_data, mode="composite",
            momentum_lookback=252, momentum_skip=21,
            momentum_weight=0.7, pacman_weight=0.2, mario_weight=0.1,
        ),
        rm_policy=build_rm_policy(rm_cfg),
        allocator=build_allocator({"type": "vol_parity", "max_positions": 20, "target_vol_pct": 0.01}),
        universe=universe, initial_nav=1_000_000,
        commission_bps=25, min_hold_days=3, top_n_signals=20,
        rebalance_freq="monthly", verbose=False,
    )

print("Running Config B (NoRM)...")
eng = make_engine({"type": "none"})
res = eng.run("2006-01-01", "2024-12-31", indicator_data)
daily = res["daily"]
trades = res["trades"]

# ── 1. Year-by-year returns ────────────────────────────────────────────────
print("\n" + "="*60)
print("YEAR-BY-YEAR RETURNS & DRAWDOWN")
print("="*60)
daily["date"] = pd.to_datetime(daily["date"])
daily["year"] = daily["date"].dt.year
daily["month"] = daily["date"].dt.month

for yr, grp in daily.groupby("year"):
    nav_s = grp["nav"].iloc[0]
    nav_e = grp["nav"].iloc[-1]
    ret = (nav_e / nav_s - 1) * 100
    mdd = grp["drawdown"].min() * 100
    avg_exp = grp["exposure_pct"].mean() * 100
    n_pos = grp["n_positions"].mean()
    print(f"  {yr}: ret={ret:+6.1f}%  MDD={mdd:6.1f}%  AvgExp={avg_exp:5.1f}%  AvgPos={n_pos:4.1f}")

# ── 2. Identify the worst drawdown period ─────────────────────────────────
print("\n" + "="*60)
print("DRAWDOWN PERIODS (>10%)")
print("="*60)
nav = daily["nav"].values
dates = daily["date"].values
hwm = np.maximum.accumulate(nav)
dd = (nav - hwm) / hwm

# Find drawdown periods
in_dd = False
dd_start = None
dd_peak_nav = None
periods = []
for i, (d, n, h, dv) in enumerate(zip(dates, nav, hwm, dd)):
    if dv < -0.05 and not in_dd:
        in_dd = True
        dd_start = d
        dd_peak_nav = h
    elif dv >= -0.01 and in_dd:
        in_dd = False
        trough_idx = np.argmin(dd[np.where(dates == dd_start)[0][0]:i]) + np.where(dates == dd_start)[0][0]
        periods.append({
            "start": dd_start, "trough": dates[trough_idx],
            "end": d, "peak_nav": dd_peak_nav,
            "trough_nav": nav[trough_idx],
            "depth_pct": dd[trough_idx] * 100,
            "duration_days": (pd.Timestamp(d) - pd.Timestamp(dd_start)).days,
        })

for p in sorted(periods, key=lambda x: x["depth_pct"])[:8]:
    print(f"  {pd.Timestamp(p['start']).date()} → trough {pd.Timestamp(p['trough']).date()} → {pd.Timestamp(p['end']).date()}"
          f"  depth={p['depth_pct']:.1f}%  duration={p['duration_days']}d")

# ── 3. SPY returns during worst DD periods ────────────────────────────────
print("\n" + "="*60)
print("PORTFOLIO vs SPY DURING WORST PERIODS")
print("="*60)
spy_df = price_data.get("SPY", pd.DataFrame()).copy()
spy_df["date"] = pd.to_datetime(spy_df["date"])
spy_df = spy_df.set_index("date")

for p in sorted(periods, key=lambda x: x["depth_pct"])[:5]:
    s, t = pd.Timestamp(p["start"]), pd.Timestamp(p["trough"])
    port_ret = p["depth_pct"]
    spy_sub = spy_df.loc[s:t, "close"]
    spy_ret = (spy_sub.iloc[-1] / spy_sub.iloc[0] - 1) * 100 if len(spy_sub) >= 2 else float("nan")
    # Avg exposure during this period
    mask = (daily["date"] >= s) & (daily["date"] <= t)
    avg_exp = daily.loc[mask, "exposure_pct"].mean() * 100
    avg_pos = daily.loc[mask, "n_positions"].mean()
    print(f"  {s.date()} → {t.date()}: port={port_ret:.1f}%  SPY={spy_ret:.1f}%  AvgExp={avg_exp:.1f}%  AvgPos={avg_pos:.1f}")

# ── 4. Worst trades during the 2008-2009 period ───────────────────────────
print("\n" + "="*60)
print("WORST TRADES 2008-2009")
print("="*60)
t08 = trades[
    (pd.to_datetime(trades["entry_date"]) >= "2007-06-01") &
    (pd.to_datetime(trades["entry_date"]) <= "2009-06-01")
].sort_values("net_pnl")
print(t08[["ticker","entry_date","exit_date","entry_price","exit_price",
           "holding_days","net_pnl","net_pnl_pct","exit_reason"]].head(15).to_string())

# ── 5. RM exit analysis — did D2ReversalRM actually fire? ─────────────────
print("\n" + "="*60)
print("EXIT REASON BREAKDOWN")
print("="*60)
print(trades["exit_reason"].value_counts().to_string())

print("\n" + "="*60)
print("Running Config B (D2ReversalRM) for comparison...")
eng2 = make_engine({"type": "d2_reversal", "er_threshold": 0.4, "min_hold_days": 3})
res2 = eng2.run("2006-01-01", "2024-12-31", indicator_data)
trades2 = res2["trades"]
daily2 = res2["daily"]
print("Exit reason breakdown (D2ReversalRM):")
print(trades2["exit_reason"].value_counts().to_string())

# Year-by-year for D2 version
print("\nYear-by-year (D2ReversalRM):")
daily2["date"] = pd.to_datetime(daily2["date"])
daily2["year"] = daily2["date"].dt.year
for yr, grp in daily2.groupby("year"):
    nav_s = grp["nav"].iloc[0]
    nav_e = grp["nav"].iloc[-1]
    ret = (nav_e / nav_s - 1) * 100
    mdd = grp["drawdown"].min() * 100
    avg_exp = grp["exposure_pct"].mean() * 100
    print(f"  {yr}: ret={ret:+6.1f}%  MDD={mdd:6.1f}%  AvgExp={avg_exp:5.1f}%")

# ── 6. Exposure during 2008 crash ─────────────────────────────────────────
print("\n" + "="*60)
print("MONTHLY EXPOSURE DURING 2008-2009 (NoRM)")
print("="*60)
mask_08 = (daily["date"] >= "2007-10-01") & (daily["date"] <= "2009-06-01")
monthly_08 = daily[mask_08].groupby(daily[mask_08]["date"].dt.to_period("M")).agg(
    avg_exp=("exposure_pct", "mean"),
    n_pos=("n_positions", "mean"),
    month_ret=("daily_return", lambda x: (1+x).prod()-1),
).reset_index()
for _, row in monthly_08.iterrows():
    print(f"  {row['date']}: exp={row['avg_exp']*100:.1f}%  pos={row['n_pos']:.1f}  ret={row['month_ret']*100:+.1f}%")
