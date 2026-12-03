"""
單日大幅波動事件研究 (Event Study)
環境變數：TICKERS / THRESHOLDS / YEARS / DETAIL_ROWS
"""
import os
import numpy as np
import pandas as pd
import yfinance as yf

TICKERS = [t.strip().upper() for t in
           os.environ.get("TICKERS", "IONQ").replace(" ", ",").split(",") if t.strip()]
YEARS = os.environ.get("YEARS", "max").strip()
THRS = [float(x) / 100 for x in os.environ.get("THRESHOLDS", "10,15,20").split(",")]
ROWS = int(os.environ.get("DETAIL_ROWS", "20"))


def unit(tk):
    return "¥" if tk.endswith(".T") else "$"


def one(tk):
    print("\n" + "=" * 78)
    print(f"📊 {tk} — 單日大升之後嘅表現")
    print("=" * 78)

    raw = yf.download(tk, period=YEARS, auto_adjust=False, progress=False)
    if raw is None or raw.empty:
        print("❌ 攞唔到數據"); return
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)

    px, vol = raw["Close"].dropna(), raw["Volume"]
    if len(px) < 60:
        print(f"❌ 只有 {len(px)} 日數據"); return

    ret = px.pct_change()
    dv = (px * vol)                      # 成交額
    dv_ma20 = dv.rolling(20).mean()
    vratio = dv / dv_ma20                # 量比：當日成交額 ÷ 20 日均額

    print(f"資料 {px.index[0].date()} → {px.index[-1].date()} | {len(px)} 個交易日")
    print(f"日波幅 σ = {ret.std()*100:.2f}% | 20日平均成交額 "
          f"{unit(tk)}{dv_ma20.iloc[-1]/1e6:,.0f}M")

    fwd = {n: (px.shift(-n) / px - 1) for n in (1, 3, 5, 10)}

    for thr in THRS:
        mask = ret > thr
        n = int(mask.sum())
        print("\n" + "─" * 78)
        print(f"■ 單日升幅 > {thr:.0%}   —   {n} 次")
        if n == 0:
            print("  （冇樣本）"); continue

        nxt = (fwd[1][mask].dropna()) * 100
        if len(nxt) == 0:
            print("  （冇後續數據）"); continue

        print(f"\n  【簡單平均 — 等權，對應等權倉位】")
        print(f"  {'期間':<7}{'平均':>9}{'中位':>9}{'上升率':>8}{'σ':>8}{'最好':>9}{'最差':>9}")
        for d in (1, 3, 5, 10):
            s = (fwd[d][mask].dropna()) * 100
            if len(s) == 0:
                continue
            print(f"  {str(d)+'日':<7}{s.mean():>+8.2f}%{s.median():>+8.2f}%"
                  f"{(s>0).mean()*100:>7.0f}%{s.std(ddof=1):>7.2f}%"
                  f"{s.max():>+8.1f}%{s.min():>+8.1f}%")

        se = nxt.std(ddof=1) / np.sqrt(len(nxt)) if len(nxt) > 1 else np.nan
        t = nxt.mean() / se if se and se == se and se > 0 else np.nan
        print(f"\n  次日顯著性： n={len(nxt)}  SE={se:.2f}%  t={t:+.2f}"
              f"   →  {'✅ |t|>2，效應可能真實' if abs(t) > 2 else '⚠️ |t|<2，同噪音分唔開'}")

        # 成交額唔做權重，做分組條件
        vr = vratio[mask].dropna()
        both = pd.concat([nxt.rename("nxt"), vr.rename("vr")], axis=1).dropna()
        if len(both) >= 6:
            cut = both["vr"].median()
            hi, lo = both[both["vr"] >= cut], both[both["vr"] < cut]
            print(f"\n  【按成交額分組】中位量比 = {cut:.1f}×")
            print(f"  {'組別':<16}{'n':>4}{'次日平均':>11}{'中位':>9}{'上升率':>8}")
            print(f"  {'高量 (≥' + f'{cut:.1f}×)':<16}{len(hi):>4}"
                  f"{hi['nxt'].mean():>+10.2f}%{hi['nxt'].median():>+8.2f}%"
                  f"{(hi['nxt']>0).mean()*100:>7.0f}%")
            print(f"  {'低量 (<' + f'{cut:.1f}×)':<16}{len(lo):>4}"
                  f"{lo['nxt'].mean():>+10.2f}%{lo['nxt'].median():>+8.2f}%"
                  f"{(lo['nxt']>0).mean()*100:>7.0f}%")
            print(f"  差異 {hi['nxt'].mean()-lo['nxt'].mean():+.2f} pt"
                  f"（樣本細，當方向參考唔好當結論）")

        ev = pd.DataFrame({
            "當日%": ret[mask] * 100,
            f"成交額{unit(tk)}M": dv[mask] / 1e6,
            "量比x": vratio[mask],
            "次日%": fwd[1][mask] * 100,
            "5日後%": fwd[5][mask] * 100,
        }).dropna(how="all")
        print(f"\n  逐次明細（最近 {min(ROWS, len(ev))} / 共 {len(ev)} 次）：")
        print(ev.tail(ROWS).round(1).to_string())


for tk in TICKERS:
    try:
        one(tk)
    except Exception as e:
        print(f"\n❌ {tk} 出錯: {e!r}")

print("\n" + "=" * 78)
print("⚠️ 單一股票 event study 樣本細、事件之間時間聚集（自相關），")
print("   結果多數同噪音分唔開。睇 σ 同最差個案，通常比睇平均值有用。")
print("=" * 78)
