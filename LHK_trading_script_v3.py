# =============================================================================
# 🅱️ RS 核心策略 — Production
#
# 策略邏輯同已驗證嘅 IS 設定（R2）逐行對齊：
#   RS Top20 · 美日一齊 · 每月第一個交易日換倉 · 等權 · 無止損
#   唯一過濾層：個股趨勢（現價 > 50MA > 200MA）
#
# ⚠️ 改任何策略參數 = 你實盤跑緊嘅唔再係驗證過嗰個策略
# =============================================================================

import pandas as pd, numpy as np, yfinance as yf, matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import warnings, os, datetime, json, logging, time, requests, csv, io, re
from io import StringIO

logging.getLogger('yfinance').setLevel(logging.CRITICAL)
warnings.filterwarnings('ignore')
plt.style.use('dark_background'); plt.ioff()

# =============================================================================
# 系統設定
# =============================================================================
OUTPUT_DIR = "docs"
CHARTS_DIR = os.path.join(OUTPUT_DIR, "charts")
os.makedirs(CHARTS_DIR, exist_ok=True)

#daily
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
#rebalance
DISCORD_REBAL  = os.environ.get("DISCORD_SUMMARY_WEBHOOK", "")

HISTORY_FILE    = os.path.join(OUTPUT_DIR, "rs_trade_history.json")
CSV_EXPORT_FILE = os.path.join(OUTPUT_DIR, "rs_trade_history.csv")
WATCHLIST_CACHE = os.path.join(OUTPUT_DIR, "watchlist_cache.json")
INFO_CACHE_FILE = os.path.join(OUTPUT_DIR, "stock_info_cache.json")
DATA_CACHE_FILE = os.path.join(OUTPUT_DIR, "market_data_cache.pkl")

# =============================================================================
# 🔒 策略參數 — 同 IS 驗證設定完全一致，唔好改
# =============================================================================
RS_TAG          = "🅱️ RS 核心"
RS_TOP_N        = 20
RS_USE_TREND    = True          # ✅ 唯一啟用嘅過濾層
PCT_LIQUIDITY   = 0.35
BENCH           = ['SPY', '^VIX', '^N225', 'JPY=X']
LOOKBACK_YEARS  = 3             # 夠計 252 日動能 + 200MA

COMMISSION_PCT  = 0.0005
SLIPPAGE_PCT    = 0.0010
ROUND_TRIP_COST = (COMMISSION_PCT + SLIPPAGE_PCT) * 2      # 0.3%

# 資金
INITIAL_EQUITY  = float(os.environ.get("INITIAL_EQUITY", "100000"))
FORCE_REBALANCE = os.environ.get("FORCE_REBALANCE", "0") == "1"

print("=" * 70)
print(f"🅱️ RS 核心 Production | Top{RS_TOP_N} | 美日 | 趨勢過濾={RS_USE_TREND}")
print("=" * 70)

# =============================================================================
# 功能函數
# =============================================================================
STOCK_INFO_CACHE = {}
if os.path.exists(INFO_CACHE_FILE):
    try:
        with open(INFO_CACHE_FILE, "r", encoding="utf-8") as f:
            STOCK_INFO_CACHE = json.load(f)
    except Exception:
        STOCK_INFO_CACHE = {}


def get_stock_info(tk):
    if tk in STOCK_INFO_CACHE:
        return STOCK_INFO_CACHE[tk]
    try:
        info = yf.Ticker(tk).info
        data = {'sector': info.get('sector', 'N/A'),
                'name': info.get('shortName', tk),
                'mcap': info.get('marketCap', 0)}
        if data['sector'] == 'N/A':
            return data                 # 失敗唔 cache，下次重試
        time.sleep(0.3)                 # 避免 yfinance 限流
    except Exception:
        return {'sector': 'N/A', 'name': tk, 'mcap': 0}
    STOCK_INFO_CACHE[tk] = data
    return data


def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


trade_history = load_history()


def calc_pnl(t):
    """真實 P&L（美元，已扣來回成本，日股已換匯）"""
    buy, last, sh = t.get('px', 0), t.get('last_px', 0), t.get('shares', 0)
    if not buy or buy <= 0 or not sh:
        return 0.0
    pnl = (last - buy) * sh
    fx_e = t.get('fx_entry')
    fx_x = t.get('fx_exit') or fx_e
    if fx_e and fx_x and fx_x > 0:
        pnl /= fx_x
    notional = buy * sh / (fx_e if fx_e else 1)
    return pnl - notional * ROUND_TRIP_COST


def unit_of(tk):
    return "¥" if tk.endswith(".T") else "$"


# =============================================================================
# MODULE 1 — 觀察名單（只用指數成分股，同 IS 一致）
# =============================================================================
HDR = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                     '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'}


def build_watchlist():
    src = {}

    def add(tickers, label):
        for t in tickers:
            if not isinstance(t, str) or not t.strip():
                continue
            ct = t.strip()
            if not ct.endswith('.T'):
                ct = ct.replace('.', '-')
            src.setdefault(ct, [])
            if label not in src[ct]:
                src[ct].append(label)

    for url, label in [
        ("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", "S&P500"),
        ("https://en.wikipedia.org/wiki/List_of_S%26P_400_companies", "S&P400"),
        ("https://en.wikipedia.org/wiki/List_of_S%26P_600_companies", "S&P600"),
        ("https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies", "NDX100"),
    ]:
        try:
            res = requests.get(url, headers=HDR, timeout=15)
            for df in pd.read_html(StringIO(res.text)):
                col = next((c for c in df.columns
                            if 'symbol' in str(c).lower() or 'ticker' in str(c).lower()), None)
                if col is not None:
                    add(df[col].dropna().astype(str).tolist(), label)
                    print(f"  ✅ {label}: {len(df)} 隻")
                    break
        except Exception as e:
            print(f"  ⚠️ {label} 失敗: {e}")

    for url, label in [
        ("https://zh.wikipedia.org/zh-hk/%E6%97%A5%E7%B6%93%E5%B9%B3%E5%9D%87%E6%8C%87%E6%95%B8", "NK225"),
        ("https://ja.wikipedia.org/wiki/TOPIX_Mid400", "TOPIX400"),
        ("https://ja.wikipedia.org/wiki/TOPIX_Small500", "TOPIX500"),
    ]:
        try:
            res = requests.get(url, headers=HDR, timeout=15)
            tgt = max(pd.read_html(StringIO(res.text)), key=len)
            col = next((c for c in tgt.columns if any(
                k in str(c).lower() for k in ('code', 'ticker', 'symbol', 'コード', '編號', '编号'))), None)
            if col is None:
                for c in tgt.columns:
                    sv = tgt[c].dropna().astype(str).tolist()[:5]
                    if sv and all(re.search(r'\d{4}', str(x)) for x in sv):
                        col = c
                        break
            if col is not None:
                found = [f"{m.group(1)}.T" for x in tgt[col].dropna()
                         if (m := re.search(r'(\d{4})', str(x)))]
                add(list(dict.fromkeys(found)), label)
                print(f"  ✅ {label}: {len(found)} 隻")
        except Exception as e:
            print(f"  ⚠️ {label} 失敗: {e}")

    add(BENCH, "基準")
    return src


_wl_built, TICKER_MAP = None, {}
if os.path.exists(WATCHLIST_CACHE):
    try:
        with open(WATCHLIST_CACHE, "r", encoding="utf-8") as f:
            _raw = json.load(f)
        _wl_built = _raw.get("_built_at")
        TICKER_MAP = {k: v for k, v in _raw.items() if not k.startswith("_")}
    except Exception as e:
        print(f"⚠️ Watchlist cache 讀取失敗: {e}")
        TICKER_MAP, _wl_built = {}, None

_stale = True
if _wl_built and TICKER_MAP:
    try:
        _stale = (datetime.date.today() -
                  datetime.date.fromisoformat(_wl_built)).days >= 7
    except Exception:
        _stale = True

if _stale:
    print("⏳ [1/6] 重建觀察名單...")
    _new = build_watchlist()
    _n_us = sum(1 for k in _new if not k.endswith('.T'))
    _n_jp = sum(1 for k in _new if k.endswith('.T'))
    if _n_us > 500 and _n_jp > 200:          # 🛡️ 兩個市場都要夠數
        TICKER_MAP = _new
        _out = dict(TICKER_MAP)
        _out["_built_at"] = datetime.date.today().isoformat()
        with open(WATCHLIST_CACHE, "w", encoding="utf-8") as f:
            json.dump(_out, f, ensure_ascii=False)
        print(f"💾 名單已更新（美股{_n_us} / 日股{_n_jp}）")
    elif TICKER_MAP:
        print(f"⚠️ 只爬到 美股{_n_us}/日股{_n_jp} → 保留舊名單（{len(TICKER_MAP)} 隻）")
    else:
        raise SystemExit("❌ 觀察名單建立失敗，而且冇舊 cache")
else:
    print(f"⚡ Cache 讀取觀察名單（{len(TICKER_MAP)} 隻，{_wl_built} 建立）")

ALL_TICKERS = list(TICKER_MAP.keys())

# =============================================================================
# MODULE 2 — 數據（分批下載 + 重試）
# =============================================================================
print(f"⏳ [2/6] 市場數據 ({len(ALL_TICKERS)} 隻)...")

_fresh = (os.path.exists(DATA_CACHE_FILE) and
          datetime.datetime.fromtimestamp(os.path.getmtime(DATA_CACHE_FILE))
          > datetime.datetime.now() - datetime.timedelta(hours=6))

if _fresh:
    print("⚡ 使用 6 小時內 cache")
    data_raw = pd.read_pickle(DATA_CACHE_FILE)
else:
    def dl(tickers, label, chunk=150, retries=3):
        frames = []
        for i in range(0, len(tickers), chunk):
            batch = tickers[i:i + chunk]
            for a in range(1, retries + 1):
                try:
                    df = yf.download(batch, period=f"{LOOKBACK_YEARS}y", progress=False,
                                     threads=True, timeout=60, group_by='column',
                                     auto_adjust=False)
                    if df is not None and not df.empty:
                        frames.append(df); break
                    raise ValueError("空數據")
                except Exception as e:
                    if a == retries:
                        print(f"   ⚠️ {label} 批次 {i//chunk+1} 失敗: {e}")
                    else:
                        time.sleep(5 * a)
            print(f"   👉 {label} {min(i+chunk, len(tickers))}/{len(tickers)}")
        return pd.concat(frames, axis=1) if frames else pd.DataFrame()

    parts = [d for d in (dl([t for t in ALL_TICKERS if not t.endswith('.T')], "美股"),
                         dl([t for t in ALL_TICKERS if t.endswith('.T')], "日股"))
             if d is not None and not d.empty]
    if not parts:
        raise SystemExit("❌ 數據下載完全失敗")
    data_raw = pd.concat(parts, axis=1)
    data_raw.to_pickle(DATA_CACHE_FILE)
    print("💾 已寫入 cache")

data_raw.index = pd.to_datetime(data_raw.index).tz_localize(None).normalize()
data_raw = data_raw.groupby(data_raw.index).max()
closes = data_raw['Close'].ffill()
vols   = data_raw['Volume'].ffill()

if closes.empty or len(closes.index) < 260:
    raise SystemExit(f"❌ 數據不足（{len(closes.index)} 個交易日，需要 260+）")

# 🔪 遲到容忍：剝走「日股有價、美股未定價」嘅最後幾行，
#    令一個遲到嘅 run 仍然可以用「最後一個美股完整交易日」嘅收市價換倉
_raw_spy = data_raw['Close']['SPY']
_trim = 0
while len(closes.index) > 300 and _trim < 5:
    _d = closes.index[-1]
    if (_d in _raw_spy.index) and (not pd.isna(_raw_spy.loc[_d])):
        break
    closes = closes.iloc[:-1]
    vols   = vols.iloc[:-1]
    _trim += 1
if _trim:
    print(f"🔪 剝走 {_trim} 個美股未定價嘅日子 → 以 {closes.index[-1].date()} 收市價為準")

today_str = closes.index[-1].strftime('%Y-%m-%d')
print(f"✅ 數據到 {today_str} | {len(closes.index)} 交易日 | "
      f"{closes.notna().any().sum()}/{len(closes.columns)} 隻有數據")

# =============================================================================
# MODULE 3 — RS 排名（公式同 IS 逐字一致）
# =============================================================================
print("⏳ [3/6] 計算 RS...")

r126 = closes / closes.shift(126) - 1
r252 = closes / closes.shift(252) - 1
if r252.isna().all().all():
    score = r126.rank(axis=1, pct=True) * 99 + 1
else:
    r252_filled = r252.fillna(r126)
    score = ((0.6 * r126.fillna(0)) + (0.4 * r252_filled.fillna(0))).rank(axis=1, pct=True) * 99 + 1

us_cols = [c for c in score.columns if not str(c).endswith('.T') and c not in BENCH]
jp_cols = [c for c in score.columns if str(c).endswith('.T')]
rs_rank = pd.concat([
    score[us_cols].rank(axis=1, pct=True) * 99 + 1,
    score[jp_cols].rank(axis=1, pct=True) * 99 + 1,
], axis=1).reindex(columns=closes.columns)

dict_rs        = rs_rank.iloc[-1].to_dict()
current_prices = closes.iloc[-1].to_dict()
dict_sma50     = closes.rolling(50).mean().iloc[-1].to_dict()
dict_sma200    = closes.rolling(200).mean().iloc[-1].to_dict()

# 流動性（分市場百分位）
dollar_vol_20 = (closes * vols).rolling(20).mean().iloc[-1]
_is_jp = dollar_vol_20.index.str.endswith('.T')
_dv_us, _dv_jp = dollar_vol_20[~_is_jp].dropna(), dollar_vol_20[_is_jp].dropna()
if len(_dv_us) > 50 and len(_dv_jp) > 50:
    us_thresh, jp_thresh = _dv_us.quantile(PCT_LIQUIDITY), _dv_jp.quantile(PCT_LIQUIDITY)
else:
    us_thresh, jp_thresh = 20_000_000, 300_000_000
print(f"💧 流動性門檻 | 美股 ${us_thresh/1e6:.1f}M | 日股 ¥{jp_thresh/1e6:.0f}M")

valid_tickers = dollar_vol_20[((~_is_jp) & (dollar_vol_20 >= us_thresh)) |
                              ((_is_jp) & (dollar_vol_20 >= jp_thresh))].index.tolist()
valid_tickers = [t for t in valid_tickers
                 if t not in BENCH and not pd.isna(dict_rs.get(t, np.nan))]
print(f"🧹 候選池 {len(valid_tickers)} 隻")

# 大市狀態（僅供顯示，唔影響選股）
spx, spx200 = float(closes['SPY'].iloc[-1]), float(closes['SPY'].rolling(200).mean().iloc[-1])
n225, n225200 = float(closes['^N225'].iloc[-1]), float(closes['^N225'].rolling(200).mean().iloc[-1])
us_ok, jp_ok = spx > spx200, n225 > n225200
us_regime = "🟢 SPY > 200MA" if us_ok else "🔴 SPY < 200MA"
jp_regime = "🟢 N225 > 200MA" if jp_ok else "🔴 N225 < 200MA"
print(f"🇺🇸 {us_regime} | 🇯🇵 {jp_regime}   (僅供參考)")

today_fx = float(current_prices.get('JPY=X', 0)) \
    if not pd.isna(current_prices.get('JPY=X', np.nan)) else 0

# =============================================================================
# MODULE 4 — 更新持倉 + 計算目前資金
# =============================================================================
print("⏳ [4/6] 更新持倉...")

open_trades = [t for t in trade_history if t.get('status') == 'OPEN']

# 🔀 拆股調整：yfinance 歷史價已還原，但我哋記低嘅 px/shares 係入倉當日嘅
_split_log = []
for t in open_trades:
    try:
        _sp = yf.Ticker(t['tk']).splits
        if _sp is None or len(_sp) == 0:
            continue
        _di = pd.to_datetime(_sp.index)
        if getattr(_di, 'tz', None) is not None:
            _di = _di.tz_localize(None)
        _sp = pd.Series(list(_sp.values), index=_di)
        _sp = _sp[_di > pd.to_datetime(t['date'])]
        if len(_sp) == 0:
            continue
        _cum  = float(np.prod(_sp.values))
        _prev = float(t.get('split_adj', 1.0))
        if _cum <= 0 or abs(_cum - _prev) < 1e-9:
            continue
        _f = _cum / _prev
        t['px']     = round(t['px'] / _f, 4)
        t['shares'] = round(t['shares'] * _f, 4)
        t['split_adj'] = _cum
        _split_log.append(f"{t['tk']} {_f:g}:1")
        time.sleep(0.2)
    except Exception as e:
        print(f"   ⚠️ {t['tk']} 拆股檢查失敗: {e}")
if _split_log:
    print(f"🔀 已調整拆股：{', '.join(_split_log)}")

for t in open_trades:
    px = current_prices.get(t['tk'])
    if px is not None and not pd.isna(px):
        t['last_px'] = round(float(px), 2)
    r = dict_rs.get(t['tk'])
    t['curr_rs'] = int(r) if r is not None and not pd.isna(r) else None
    if t.get('fx_entry') and today_fx:
        t['fx_exit'] = round(today_fx, 4)

realized = sum(calc_pnl(t) for t in trade_history if t.get('status') != 'OPEN')
floating = 0.0
for t in open_trades:
    v = (t['last_px'] - t['px']) * t.get('shares', 0)
    if t.get('fx_entry') and t.get('fx_exit'):
        v /= t['fx_exit']
    floating += v

EQUITY = max(INITIAL_EQUITY + realized + floating, INITIAL_EQUITY * 0.1)
POSITION_SIZE = EQUITY / RS_TOP_N
print(f"📂 持倉 {len(open_trades)} 隻 | 已實現 ${realized:,.0f} | 浮動 ${floating:,.0f}")
print(f"💰 目前資金 ${EQUITY:,.0f} → 每倉 ${POSITION_SIZE:,.0f}")

# =============================================================================
# MODULE 5 — 換倉判斷 + 指令
# =============================================================================
# _prev = closes.index[-2] if len(closes.index) >= 2 else None
REBAL_STATE = os.path.join(OUTPUT_DIR, "last_rebalance.json")
_last_ym = None
if os.path.exists(REBAL_STATE):
    try:
        with open(REBAL_STATE, "r", encoding="utf-8") as f:
            _last_ym = json.load(f).get("ym")
    except Exception:
        _last_ym = None

_cur_ym = today_str[:7]
_done = (_last_ym == _cur_ym) or any(
    RS_TAG in t.get('tag', '') and (
        str(t.get('date', ''))[:7] == _cur_ym or
        str(t.get('close_date', ''))[:7] == _cur_ym)
    for t in trade_history)
IS_REBAL = FORCE_REBALANCE or (not _done and len(trade_history) > 0)

# 🕘 換倉守衛：美股已收市（UTC≥21）+ 最新 bar 真係有美股價（唔係 ffill 填出嚟）
_now_h      = datetime.datetime.now(datetime.timezone.utc).hour
_us_last    = _raw_spy.last_valid_index()
_us_data_ok = (_us_last is not None and _us_last == closes.index[-1])
#  安全時段：美股收市後(21:00) → 下個交易日開市前(13:00，已預留夏令)
_us_fresh   = _us_data_ok and (_now_h >= 21 or _now_h < 13)
if not _us_fresh and not FORCE_REBALANCE:
    if IS_REBAL:
        print("⏭️ 美股價未定案 → 唔換倉（下次自動重試）")
    IS_REBAL = False
# ⏱️ 純診斷：記低邊條 cron 觸發、遲咗幾耐（唔影響任何判斷）
_cron  = os.environ.get("CRON_ID", "")
_now_u = datetime.datetime.now(datetime.timezone.utc)
_delay = ""
if _cron:
    try:
        _mm, _hh = _cron.split()[0], _cron.split()[1]
        _sched = _now_u.replace(hour=int(_hh), minute=int(_mm), second=0, microsecond=0)
        if _sched > _now_u:
            _sched -= datetime.timedelta(days=1)
        _delay = f"{int((_now_u - _sched).total_seconds() // 60)} 分鐘"
    except Exception:
        _delay = "?"
print(f"⏱️ 觸發={_cron or '手動'} | 實際 {_now_u:%Y-%m-%d %H:%M} UTC | 遲到 {_delay or '—'}")
try:
    _rl = os.path.join(OUTPUT_DIR, "run_log.csv")
    _new = not os.path.exists(_rl)
    with open(_rl, "a", newline="", encoding="utf-8") as f:
        _w = csv.writer(f)
        if _new:
            _w.writerow(["actual_utc", "cron", "delay_min", "data_date", "is_rebal"])
        _w.writerow([f"{_now_u:%Y-%m-%d %H:%M}", _cron or "manual",
                     _delay.replace(" 分鐘", ""), today_str, int(IS_REBAL)])
except Exception:
    pass
# 🔒 FORCE 可以蓋過時鐘，但永遠唔可以蓋過「美股價係 ffill 抄嚟」
if IS_REBAL and not _us_data_ok:
    raise SystemExit(f"❌ SPY 最新 {_us_last} ≠ 數據最新日 {closes.index[-1].date()}"
                     f" → 美股價係填出嚟，唔換倉")
print(f"🔎 SPY最新={_us_last.date() if _us_last is not None else None}"
      f" | index最新={closes.index[-1].date()} | UTC={_now_h}時"
      f" | US_FRESH={_us_fresh} | FORCE={FORCE_REBALANCE} | IS_REBAL={IS_REBAL}")
if IS_REBAL and not today_fx:
    raise SystemExit("❌ 攞唔到 JPY 匯率 → 唔換倉（避免日股全部被略過），明日自動重試")
_jp_list = sum(1 for t in ALL_TICKERS if t.endswith('.T'))
_jp_live = sum(1 for t in valid_tickers if str(t).endswith('.T'))
print(f"🇯🇵 日股 名單{_jp_list} → 有價且夠流動性 {_jp_live}")
if IS_REBAL and _jp_live < 200:
    raise SystemExit(f"❌ 只有 {_jp_live} 隻日股有數據（名單有 {_jp_list}）"
                     f" → 唔換倉（策略係美日雙市場），明日自動重試")
if IS_REBAL:
    print(f"🔔 本月（{_cur_ym}）未換倉 → 執行")

# 排行榜（每日都出）
ranking = []
for tk in valid_tickers:
    r, px = dict_rs.get(tk), current_prices.get(tk)
    if r is None or pd.isna(r) or px is None or pd.isna(px) or float(px) <= 0:
        continue
    is_jp = tk.endswith('.T')
    trend_ok = True
    if RS_USE_TREND:
        s50, s200 = dict_sma50.get(tk), dict_sma200.get(tk)
        trend_ok = (s50 is not None and s200 is not None
                    and not pd.isna(s50) and not pd.isna(s200)
                    and float(px) > float(s50) > float(s200))
    ranking.append({'rs': round(float(r), 1), 'tk': tk, 'px': round(float(px), 2),
                    'unit': unit_of(tk), 'mkt': 'JP' if is_jp else 'US', 'trend': trend_ok})
ranking.sort(key=lambda x: -x['rs'])

sell_orders, buy_orders, hold_list, _skipped, _unpriced = [], [], [], [], []

if IS_REBAL:
    print(f"🔔 [{today_str}] 換倉日")
    _elig = [r for r in ranking if r['trend']]
    picks, _skipped = [], []
    for r in _elig:
        if len(picks) >= RS_TOP_N:
            break
        _fx = today_fx if (r['mkt'] == 'JP' and today_fx) else None
        _budget = POSITION_SIZE * _fx if _fx else POSITION_SIZE
        if r['mkt'] == 'JP':
            _s = (int(_budget / r['px']) // 100) * 100      # 日股：一手 100 股
        else:
            _s = round(_budget / r['px'], 4)                # 美股：碎股，4 位小數
        if _s <= 0:
            _skipped.append({
                'tk': r['tk'], 'rs': r['rs'], 'px': r['px'],
                'unit': '¥' if r['mkt'] == 'JP' else '$',
                'need': round(r['px'] * 100 / today_fx) if (r['mkt'] == 'JP' and today_fx) else round(r['px'])
            })
            continue
        r['_shares'], r['_fx'] = _s, _fx
        picks.append(r)

    if _skipped:
        print(f"   ⚠️ 資金不足一手，略過 {len(_skipped)} 隻："
              + ", ".join(f"{s['tk']}(需${s['need']:,})" for s in _skipped[:8]))
    if len(picks) < RS_TOP_N:
        print(f"   ⚠️ 只湊到 {len(picks)}/{RS_TOP_N} 隻")
    pick_set = {r['tk'] for r in picks}

    for t in open_trades:
        if t['tk'] in pick_set:
            hold_list.append(t); continue
        px = current_prices.get(t['tk'])
        if px is None or pd.isna(px):
            print(f"   🚨 {t['tk']} 攞唔到價 → 無法平倉，倉位保留（需人手跟進）")
            _unpriced.append(t['tk'])
            continue
        t['last_px'] = round(float(px), 2)
        t['status'] = '✅ RS 換倉平倉'
        t['close_date'] = today_str
        t['days_held'] = max(int(round(
            (pd.to_datetime(today_str) - pd.to_datetime(t['date'])).days * 21 / 30.44)), 1)
        if t.get('fx_entry') and today_fx:
            t['fx_exit'] = round(today_fx, 4)
        sell_orders.append({'tk': t['tk'], 'shares': t.get('shares', 0),
                            'px': t['last_px'], 'unit': unit_of(t['tk']),
                            'pnl': round(calc_pnl(t), 2)})

    held = {t['tk'] for t in hold_list}
    for r in picks:
        tk, px, is_jp = r['tk'], r['px'], r['mkt'] == 'JP'
        if tk in held:
            continue
        fx, shares = r['_fx'], r['_shares']
        info = get_stock_info(tk)
        rec = {'date': today_str, 'tk': tk, 'name': info.get('name', tk),
               'px': px, 'shares': shares, 'last_px': px, 'status': 'OPEN',
               'tag': RS_TAG, 'entry_rs': int(r['rs']), 'curr_rs': int(r['rs']),
               'sector': info.get('sector', 'N/A'), 'mcap': info.get('mcap', 0),
               'mkt': r['mkt'], 'sources': TICKER_MAP.get(tk, []),
               'cfg': f"N{RS_TOP_N}|trd{int(RS_USE_TREND)}|liq{PCT_LIQUIDITY}"}
        if fx:
            rec['fx_entry'] = round(fx, 4)
        trade_history.append(rec)
        buy_orders.append({'tk': tk, 'shares': shares, 'px': px, 'unit': unit_of(tk),
                           'rs': int(r['rs']), 'cost': round(shares * px, 0),
                           'name': info.get('name', tk)})

    print(f"🔄 賣 {len(sell_orders)} | 保留 {len(hold_list)} | 買 {len(buy_orders)}")
else:
    print(f"😴 唔係換倉日。下次：下個月第一個交易日")

# ---- 儲存 ----
_op = [t for t in trade_history if t.get('status') == 'OPEN']
_cl = [t for t in trade_history if t.get('status') != 'OPEN']
with open(HISTORY_FILE, "w", encoding="utf-8") as f:
    json.dump(_op + _cl[-5000:], f, indent=4, ensure_ascii=False)

# 📍 交易記錄落咗盤先記低「今個月換咗」，次序唔可以掉轉
if IS_REBAL:
    with open(REBAL_STATE, "w", encoding="utf-8") as f:
        json.dump({"ym": _cur_ym, "date": today_str,
                   "sell": len(sell_orders), "buy": len(buy_orders),
                   "hold": len(hold_list)}, f, ensure_ascii=False, indent=2)
    print(f"📍 已記錄 {_cur_ym} 換倉")

try:
    with open(INFO_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(STOCK_INFO_CACHE, f, ensure_ascii=False)
except Exception:
    pass

if trade_history:
    _ORDER = ['date', 'close_date', 'tk', 'name', 'tag', 'mkt', 'sector',
              'entry_rs', 'curr_rs', 'px', 'last_px', 'shares', 'days_held',
              'status', 'fx_entry', 'fx_exit', 'mcap', 'sources', 'cfg']
    keys = set().union(*(t.keys() for t in trade_history))
    cols = [k for k in _ORDER if k in keys] + [k for k in sorted(keys) if k not in _ORDER]
    try:
        with open(CSV_EXPORT_FILE, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
            w.writeheader(); w.writerows(trade_history)
    except Exception as e:
        print(f"⚠️ CSV 匯出失敗: {e}")

# =============================================================================
# MODULE 6 — Discord
# =============================================================================
print("⏳ [5/6] 發送通知...")
def fmt_shares(s):
    return f"{s:,.0f}" if float(s) == int(s) else f"{s:,.4f}"

closed = [t for t in trade_history if t.get('status') != 'OPEN']
wins = [t for t in closed if calc_pnl(t) > 0]
win_rate = round(len(wins) / len(closed) * 100, 1) if closed else 0

if DISCORD_REBAL or DISCORD_WEBHOOK:
    if IS_REBAL:
        s_txt = "\n".join(f"🔴 **{o['tk']}** × {fmt_shares(o['shares'])} @ {o['unit']}{o['px']} "
                          f"({'+' if o['pnl'] >= 0 else ''}${o['pnl']:,.0f})"
                          for o in sell_orders) or "無"
        b_txt = "\n".join(f"🟢 **{o['tk']}** × {fmt_shares(o['shares'])} @ {o['unit']}{o['px']} (RS {o['rs']})"
                          for o in buy_orders) or "無"
        _sk_txt = ""
        if _skipped:
            _sk_txt = ("\n\n**⚠️ 資金不足略過 (%d)**\n" % len(_skipped)) + "\n".join(
                f"`{s['tk']}` RS {s['rs']} · {s['unit']}{s['px']} · 一手需 ${s['need']:,}"
                for s in _skipped[:10])
        if _unpriced:
            _sk_txt += ("\n\n**🚨 攞唔到價、無法平倉 (%d)**\n" % len(_unpriced)) + ", ".join(
                f"`{x}`" for x in _unpriced)
        desc = (f"**🔴 賣出 ({len(sell_orders)})**\n{s_txt}\n\n"
                f"**🟢 買入 ({len(buy_orders)})**\n{b_txt}\n\n"
                f"**⏸️ 保留 ({len(hold_list)})**\n" +
                (", ".join(t['tk'] for t in hold_list) or "無") + _sk_txt)
        title, color = f"🔔 換倉指令 ({today_str})", 3066993
    else:
        top = "\n".join(f"`{i+1:>2}.` **{r['tk']}** RS {r['rs']} {r['unit']}{r['px']}"
                        for i, r in enumerate([x for x in ranking if x['trend']][:10]))
        desc = f"今日唔換倉。合資格 RS 前十：\n{top}"
        title, color = f"📊 每日監察 ({today_str})", 3447003

    try:
        _hook = (DISCORD_REBAL or DISCORD_WEBHOOK) if IS_REBAL else (DISCORD_WEBHOOK or DISCORD_REBAL)
        requests.post(_hook, json={"embeds": [{
            "title": title, "description": desc[:4000], "color": color,
            "fields": [
                {"name": "💰 資金", "value": f"${EQUITY:,.0f}", "inline": True},
                {"name": "📂 持倉", "value": f"{len(_op)} 隻", "inline": True},
                {"name": "🌊 浮動", "value": f"${floating:,.0f}", "inline": True},
                {"name": "📈 勝率", "value": f"{win_rate}% ({len(wins)}/{len(closed)})", "inline": True},
            ],
            "footer": {"text": f"RS Top{RS_TOP_N} · 趨勢過濾 · 每倉 ${POSITION_SIZE:,.0f}"}
        }]}, timeout=15)
    except Exception as e:
        print(f"⚠️ Discord 失敗: {e}")

# SPY 圖
try:
    spy = closes['SPY']
    fig, ax = plt.subplots(figsize=(8, 3), dpi=100)
    ax.plot(spy.index[-250:], spy.iloc[-250:], color='#cbd5e1', lw=1.5, label='SPY')
    ax.plot(spy.index[-250:], spy.rolling(200).mean().iloc[-250:],
            color='#dc2626', ls='-.', lw=1.5, label='200MA')
    fig.patch.set_facecolor('#0f172a'); ax.set_facecolor('#0f172a')
    ax.tick_params(colors='white', labelsize=8)
    ax.legend(facecolor='#1e293b', labelcolor='white', fontsize=8)
    for s in ax.spines.values(): s.set_edgecolor('#334155')
    plt.tight_layout(); plt.savefig(os.path.join(CHARTS_DIR, "SPY_Trend.png"), transparent=True)
    plt.close(fig)
except Exception as e:
    print(f"⚠️ 圖表失敗: {e}")

# =============================================================================
# MODULE 7 — Dashboard（共用 rs_dashboard.py）
# =============================================================================
print("⏳ [6/6] 生成 Dashboard...")

from rs_dashboard import build_dashboard

build_dashboard(
    trade_history, closes, OUTPUT_DIR, today_str,
    cfg={'top_n': RS_TOP_N, 'cost': ROUND_TRIP_COST,
         'ticket': POSITION_SIZE, 'tag': 'RS 核心'},
    regime=[{'label': '🇺🇸 美股', 'ok': bool(us_ok), 'text': us_regime},
            {'label': '🇯🇵 日股', 'ok': bool(jp_ok), 'text': jp_regime}]
           + ([{'label': '⚠️ 略過', 'ok': False,
                'text': f"{len(_skipped)} 隻資金不足"}] if _skipped else []),
)

# 📌 待執行指令：寫成 markdown，隨時查得返
if IS_REBAL:
    _md = os.path.join(OUTPUT_DIR, f"orders_{today_str}.md")
    with open(_md, "w", encoding="utf-8") as f:
        f.write(f"# 📌 待執行指令 · {today_str}\n\n")
        f.write(f"> 資金 ${EQUITY:,.0f} · 每倉 ${POSITION_SIZE:,.0f}\n")
        f.write(f"> **喺下一個交易日開市執行**\n\n")

        f.write(f"## 🔴 賣出 ({len(sell_orders)})\n\n")
        if sell_orders:
            f.write("| 代號 | 股數 | 參考價 | 已實現 |\n|---|---|---|---|\n")
            for o in sell_orders:
                f.write(f"| {o['tk']} | {fmt_shares(o['shares'])} | {o['unit']}{o['px']} | ${o['pnl']:,.0f} |\n")
        else:
            f.write("無\n")

        f.write(f"\n## 🟢 買入 ({len(buy_orders)})\n\n")
        f.write("| 代號 | 股數 | 參考價 | RS | 成本 |\n|---|---|---|---|---|\n")
        for o in buy_orders:
            f.write(f"| {o['tk']} | {fmt_shares(o['shares'])} | {o['unit']}{o['px']} | {o['rs']} | {o['unit']}{o['cost']:,.0f} |\n")

        f.write(f"\n## ⏸️ 保留 ({len(hold_list)})\n\n")
        f.write((", ".join(t['tk'] for t in hold_list) or "無") + "\n")

        if _skipped:
            f.write(f"\n## ⚠️ 資金不足略過 ({len(_skipped)})\n\n")
            f.write(f"> 日股一手 100 股，目前買得到嘅上限約 "
                    f"¥{POSITION_SIZE*(today_fx or 150):,.0f}\n\n")
            f.write("| 代號 | RS | 現價 | 一手需要 |\n|---|---|---|---|\n")
            for s in _skipped:
                f.write(f"| {s['tk']} | {s['rs']} | {s['unit']}{s['px']} | ${s['need']:,} |\n")

        f.write("\n---\n\n### ✍️ 實際成交紀錄（自己填）\n\n")
        f.write("| 代號 | 參考價 | 實際成交價 | 滑價 % |\n|---|---|---|---|\n")
        for o in buy_orders:
            f.write(f"| {o['tk']} | {o['unit']}{o['px']} | | |\n")
    print(f"📌 指令已寫入 {_md}")

_HB = os.environ.get("HEARTBEAT_URL", "")
if _HB:
    try:
        requests.get(_HB, timeout=10)
        print("💓 心跳已發送")
    except Exception as e:
        print(f"⚠️ 心跳失敗: {e}")

print("\n🎉 完成")
if IS_REBAL:
    print("⚠️ 今日係換倉日 —— 請於下一個交易日開市執行指令")
