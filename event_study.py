"""
單日大幅波動事件研究 (Event Study)
環境變數：TICKERS / THRESHOLDS / YEARS / DETAIL_ROWS
輸出：log（ASCII 對齊）+ docs/research/event_study.html
"""
import os, html, datetime
import numpy as np
import pandas as pd
import yfinance as yf

TICKERS = [t.strip().upper() for t in
           os.environ.get("TICKERS", "IONQ").replace(" ", ",").split(",") if t.strip()]
YEARS = os.environ.get("YEARS", "max").strip()
THRS = [float(x) / 100 for x in os.environ.get("THRESHOLDS", "10,15,20").split(",")]
ROWS = int(os.environ.get("DETAIL_ROWS", "20"))
MIN_GAP = int(os.environ.get("MIN_GAP", "5"))   # 事件之間最少相隔幾多個交易日

OUT_DIR = os.path.join("docs", "research")
os.makedirs(OUT_DIR, exist_ok=True)
OUT = os.path.join(OUT_DIR, "event_study.html")

HORIZONS = (1, 3, 5, 10)
results = []


def unit(tk):
    return "¥" if tk.endswith(".T") else "$"


def dedup(mask, gap):
    """同一浪只保留第一日：距離上一個保留事件少過 gap 個交易日就剔走"""
    pos = np.where(mask.values)[0]
    keep, last = [], -10 ** 9
    for i in pos:
        if i - last >= gap:
            keep.append(i)
            last = i
    out = pd.Series(False, index=mask.index)
    if keep:
        out.iloc[keep] = True
    dropped = [str(mask.index[i].date()) for i in pos if i not in set(keep)]
    return out, dropped


def analyse(tk):
    raw = yf.download(tk, period=YEARS, auto_adjust=False, progress=False)
    if raw is None or raw.empty:
        return {"ticker": tk, "error": "攞唔到數據"}
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)

    px, vol = raw["Close"].dropna(), raw["Volume"]
    if len(px) < 60:
        return {"ticker": tk, "error": f"只有 {len(px)} 日數據"}

    ret = px.pct_change()
    dv = px * vol
    vratio = dv / dv.shift(1).rolling(20).mean()   # 只用之前 20 日，唔包當日
    fwd = {n: (px.shift(-n) / px - 1) for n in HORIZONS}

    out = {"ticker": tk, "unit": unit(tk), "error": None,
           "start": str(px.index[0].date()), "end": str(px.index[-1].date()),
           "days": len(px), "sigma": float(ret.std() * 100),
           "last": float(px.iloc[-1]), "blocks": []}

    for thr in THRS:
        raw_mask = (ret > thr).fillna(False)
        mask, dropped = dedup(raw_mask, MIN_GAP)
        nxt = (fwd[1][mask].dropna()) * 100
        blk = {"thr": thr, "n": int(mask.sum()), "n_raw": int(raw_mask.sum()),
               "dropped": dropped, "rows": [], "split": None, "events": []}
        if len(nxt) == 0:
            out["blocks"].append(blk); continue

        for d in HORIZONS:
            s = (fwd[d][mask].dropna()) * 100
            if len(s) == 0:
                continue
            blk["rows"].append({
                "d": d, "n": len(s), "mean": s.mean(), "med": s.median(),
                "win": (s > 0).mean() * 100, "sd": s.std(ddof=1) if len(s) > 1 else np.nan,
                "best": s.max(), "worst": s.min()})

        se = nxt.std(ddof=1) / np.sqrt(len(nxt)) if len(nxt) > 1 else np.nan
        blk["se"] = float(se) if se == se else None
        blk["t"] = float(nxt.mean() / se) if se and se == se and se > 0 else None

        both = pd.concat([nxt.rename("nxt"), vratio[mask].rename("vr")], axis=1).dropna()
        if len(both) >= 6:
            cut = both["vr"].median()
            hi, lo = both[both["vr"] >= cut], both[both["vr"] < cut]
            blk["split"] = {
                "cut": float(cut),
                "hi": {"n": len(hi), "mean": hi["nxt"].mean(), "med": hi["nxt"].median(),
                       "win": (hi["nxt"] > 0).mean() * 100},
                "lo": {"n": len(lo), "mean": lo["nxt"].mean(), "med": lo["nxt"].median(),
                       "win": (lo["nxt"] > 0).mean() * 100}}

        ev = pd.DataFrame({
            "day": ret[mask] * 100, "dv": dv[mask] / 1e6, "vr": vratio[mask],
            "d1": fwd[1][mask] * 100, "d5": fwd[5][mask] * 100,
        }).dropna(how="all").tail(ROWS)
        blk["events"] = [
            {"date": str(i.date()),
             **{k: (None if pd.isna(v) else float(v)) for k, v in r.items()}}
            for i, r in ev.iterrows()]
        out["blocks"].append(blk)
    return out


# ───────────────────────── log（全 ASCII 欄名，保證對齊）─────────────────────────
for tk in TICKERS:
    try:
        r = analyse(tk)
    except Exception as e:
        r = {"ticker": tk, "error": repr(e)}
    results.append(r)

    print("\n" + "=" * 74)
    print(f"  {r['ticker']} - single-day surge study")
    print("=" * 74)
    if r.get("error"):
        print(f"  ERROR: {r['error']}"); continue
    print(f"  {r['start']} -> {r['end']}  |  {r['days']} bars  |  "
          f"daily sigma {r['sigma']:.2f}%  |  last {r['unit']}{r['last']:,.2f}")

    for b in r["blocks"]:
        print("\n" + "-" * 74)
        drop_n = b['n_raw'] - b['n']
        print(f"  > DAY GAIN > {b['thr']:.0%}   n = {b['n']} independent"
              f"  (raw {b['n_raw']}, merged {drop_n} within {MIN_GAP}d)")
        if b['dropped']:
            print(f"    merged away: {', '.join(b['dropped'][-8:])}")
        if not b["rows"]:
            print("    (no sample)"); continue
        print(f"    {'HORIZON':<9}{'MEAN':>9}{'MEDIAN':>9}{'WIN%':>8}"
              f"{'SD':>8}{'BEST':>9}{'WORST':>9}")
        for row in b["rows"]:
            print(f"    {str(row['d'])+'D':<9}{row['mean']:>+8.2f}%{row['med']:>+8.2f}%"
                  f"{row['win']:>7.0f}%{row['sd']:>7.2f}%"
                  f"{row['best']:>+8.1f}%{row['worst']:>+8.1f}%")
        if b.get("t") is not None:
            verdict = "SIGNIFICANT" if abs(b["t"]) > 2 else "INDISTINGUISHABLE FROM NOISE"
            print(f"\n    next-day  SE={b['se']:.2f}%  t={b['t']:+.2f}  ->  {verdict}")
        if b["split"]:
            s = b["split"]
            hi_lbl = "HIGH (>={:.1f}x)".format(s["cut"])
            lo_lbl = "LOW  (< {:.1f}x)".format(s["cut"])
            print(f"\n    {'VOLUME GROUP':<16}{'N':>4}{'MEAN':>10}{'MEDIAN':>9}{'WIN%':>8}")
            for lbl, g in ((hi_lbl, s["hi"]), (lo_lbl, s["lo"])):
                print(f"    {lbl:<16}{g['n']:>4}{g['mean']:>+9.2f}%"
                      f"{g['med']:>+8.2f}%{g['win']:>7.0f}%")

print(f"\n{'=' * 74}\n  HTML dashboard -> {OUT}\n{'=' * 74}")


# ───────────────────────────────── HTML ─────────────────────────────────
def cls(v):
    return "pos" if v is not None and v > 0 else ("neg" if v is not None and v < 0 else "zero")


def pct(v, dp=2):
    return "—" if v is None or v != v else f"{v:+.{dp}f}%"


parts = []
for r in results:
    tk = html.escape(r["ticker"])
    if r.get("error"):
        parts.append(f'<section class="card"><h2>{tk}</h2>'
                     f'<p class="err">❌ {html.escape(str(r["error"]))}</p></section>')
        continue

    u = r["unit"]
    blocks = []
    for b in r["blocks"]:
        if not b["rows"]:
            blocks.append(f'<div class="thr"><h3>單日升幅 &gt; {b["thr"]:.0%}</h3>'
                          f'<p class="muted">冇樣本</p></div>')
            continue

        sig_ok = b.get("t") is not None and abs(b["t"]) > 2
        badge = (f'<span class="badge {"ok" if sig_ok else "warn"}">'
                 f't = {b["t"]:+.2f} · {"效應可能真實" if sig_ok else "同噪音分唔開"}</span>'
                 if b.get("t") is not None else "")

        hrows = "".join(
            f'<tr><td class="h">{row["d"]} 日</td>'
            f'<td class="{cls(row["mean"])}">{pct(row["mean"])}</td>'
            f'<td class="{cls(row["med"])}">{pct(row["med"])}</td>'
            f'<td>{row["win"]:.0f}%</td><td class="muted">{row["sd"]:.1f}%</td>'
            f'<td class="pos">{pct(row["best"],1)}</td>'
            f'<td class="neg">{pct(row["worst"],1)}</td></tr>' for row in b["rows"])

        split_html = ""
        if b["split"]:
            s = b["split"]
            diff = s["hi"]["mean"] - s["lo"]["mean"]
            split_html = (
                f'<h4>按成交額分組 <span class="muted">中位量比 {s["cut"]:.1f}×</span></h4>'
                f'<table class="t2"><thead><tr><th>組別</th><th>n</th><th>次日平均</th>'
                f'<th>中位</th><th>上升率</th></tr></thead><tbody>'
                f'<tr><td class="h">高量 ≥{s["cut"]:.1f}×</td><td>{s["hi"]["n"]}</td>'
                f'<td class="{cls(s["hi"]["mean"])}">{pct(s["hi"]["mean"])}</td>'
                f'<td class="{cls(s["hi"]["med"])}">{pct(s["hi"]["med"])}</td>'
                f'<td>{s["hi"]["win"]:.0f}%</td></tr>'
                f'<tr><td class="h">低量 &lt;{s["cut"]:.1f}×</td><td>{s["lo"]["n"]}</td>'
                f'<td class="{cls(s["lo"]["mean"])}">{pct(s["lo"]["mean"])}</td>'
                f'<td class="{cls(s["lo"]["med"])}">{pct(s["lo"]["med"])}</td>'
                f'<td>{s["lo"]["win"]:.0f}%</td></tr></tbody></table>'
                f'<p class="note">高量 − 低量 = <b class="{cls(diff)}">{diff:+.2f} pt</b>'
                f' · 樣本細，當方向參考</p>')

        erows = "".join(
            f'<tr><td class="mono">{e["date"]}</td>'
            f'<td class="pos">{e["day"]:+.1f}%</td>'
            f'<td class="muted">{u}{e["dv"]:,.0f}M</td>'
            f'<td class="{"hi" if e["vr"] and e["vr"] >= 2 else ""}">{e["vr"]:.1f}×</td>'
            f'<td class="{cls(e["d1"])}">{pct(e["d1"],1)}</td>'
            f'<td class="{cls(e["d5"])}">{pct(e["d5"],1)}</td></tr>'
            for e in b["events"] if e.get("day") is not None)

        dedup_note = ""
        if b.get("dropped"):
            merged = ", ".join(b["dropped"][-10:])
            dedup_note = (f'<p class="note">原始 {b["n_raw"]} 次，'
                          f'{b["n_raw"] - b["n"]} 次因為喺 {MIN_GAP} 個交易日內'
                          f'屬同一浪而合併：<span class="mono">{merged}</span></p>')

        blocks.append(
            f'<div class="thr"><h3>單日升幅 &gt; {b["thr"]:.0%} '
            f'<span class="n">{b["n"]} 次獨立事件</span> {badge}</h3>{dedup_note}'
            f'<table class="t1"><thead><tr><th>期間</th><th>平均</th><th>中位</th>'
            f'<th>上升率</th><th>σ</th><th>最好</th><th>最差</th></tr></thead>'
            f'<tbody>{hrows}</tbody></table>{split_html}'
            f'<h4>逐次明細 <span class="muted">最近 {len(b["events"])} 次</span></h4>'
            f'<div class="scroll"><table class="t3"><thead><tr><th>日期</th><th>當日</th>'
            f'<th>成交額</th><th>量比</th><th>次日</th><th>5 日後</th></tr></thead>'
            f'<tbody>{erows}</tbody></table></div></div>')

    parts.append(
        f'<section class="card"><h2>{tk} <span class="muted">'
        f'{u}{r["last"]:,.2f}</span></h2>'
        f'<p class="muted meta">{r["start"]} → {r["end"]} · {r["days"]} 個交易日 · '
        f'日波幅 σ {r["sigma"]:.2f}%</p>{"".join(blocks)}</section>')

now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
doc = f"""<!DOCTYPE html>
<html lang="zh-HK"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>事件研究 · {html.escape(', '.join(TICKERS))}</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:#0b1220;color:#e8edf7;font-family:-apple-system,BlinkMacSystemFont,
 'Segoe UI','PingFang HK','Hiragino Sans TC','Microsoft JhengHei',sans-serif;
 line-height:1.6;padding:28px 16px 80px}}
.wrap{{max-width:980px;margin:0 auto}}
h1{{font-size:26px;font-weight:700;letter-spacing:-.02em}}
.sub{{color:#93a4c0;font-size:14px;margin:6px 0 26px}}
.card{{background:#141d31;border:1px solid #2a3a56;border-radius:14px;
 padding:20px;margin-bottom:18px}}
h2{{font-size:20px;font-weight:650}}
.meta{{font-size:13px;margin-bottom:6px}}
.thr{{margin-top:22px;padding-top:18px;border-top:1px solid #243049}}
.thr:first-of-type{{border-top:0;padding-top:4px}}
h3{{font-size:16px;font-weight:600;display:flex;flex-wrap:wrap;align-items:center;gap:9px}}
h4{{font-size:13.5px;font-weight:600;color:#cfd9ea;margin:18px 0 7px}}
.n{{background:#1f2c45;color:#93a4c0;font-size:12px;padding:2px 9px;border-radius:999px;
 font-weight:500}}
.badge{{font-size:11.5px;font-weight:600;padding:3px 10px;border-radius:999px}}
.badge.ok{{background:#0e2419;color:#6ee7b7;border:1px solid #1f6b45}}
.badge.warn{{background:#2a2210;color:#fcd34d;border:1px solid #6b5a1f}}
table{{width:100%;border-collapse:collapse;font-size:13.5px;margin-top:9px}}
th{{text-align:right;font-size:11px;letter-spacing:.05em;text-transform:uppercase;
 color:#64748b;font-weight:600;padding:6px 8px;border-bottom:1px solid #2a3a56}}
th:first-child{{text-align:left}}
td{{text-align:right;padding:7px 8px;border-bottom:1px solid #1c2740;
 font-variant-numeric:tabular-nums}}
td:first-child{{text-align:left}}
tr:last-child td{{border-bottom:0}}
.h{{font-weight:600;color:#cfd9ea}}
.pos{{color:#34d399}} .neg{{color:#f87171}} .zero{{color:#93a4c0}}
.muted{{color:#93a4c0}} .err{{color:#f87171}}
.hi{{color:#fbbf24;font-weight:600}}
.mono{{font-family:ui-monospace,Menlo,monospace;font-size:12.5px;color:#93a4c0}}
.note{{font-size:12.5px;color:#93a4c0;margin-top:7px}}
.scroll{{overflow-x:auto;-webkit-overflow-scrolling:touch}}
.foot{{color:#64748b;font-size:12.5px;margin-top:28px;padding-top:18px;
 border-top:1px solid #2a3a56}}
@media(max-width:560px){{body{{padding:18px 10px 60px}} table{{font-size:12.5px}}
 td,th{{padding:6px 5px}}}}
</style></head><body><div class="wrap">
<h1>單日大升之後嘅表現</h1>
<p class="sub">門檻 {', '.join(f'{t:.0%}' for t in THRS)} · 期間 {YEARS} · 生成於 {now}</p>
{''.join(parts)}
<p class="foot">⚠️ 單一股票 event study 樣本細、事件之間時間聚集（自相關），結果多數同噪音分唔開。
先睇 t 值，再睇 σ 同最差個案 —— 通常比睇平均值有用。摘要用簡單平均（等權），
對應等權倉位；成交額做分組條件而唔做權重。<br>
事件去重：{MIN_GAP} 個交易日內嘅連續觸發當成同一浪，只保留第一日（即實時可行動嗰日）。
量比基準為事件日之前 20 個交易日嘅平均成交額，唔包含當日。</p>
</div></body></html>"""

with open(OUT, "w", encoding="utf-8") as f:
    f.write(doc)
print(f"✅ written: {OUT}  ({len(doc):,} bytes)")
