import os
import time
import math
import threading
from datetime import datetime, timezone, timedelta
from flask import Flask, request, jsonify, render_template_string
from dhanhq import dhanhq

app = Flask(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
lock = threading.Lock()

CLIENT_ID = "1106455254"
dhan_client = {"api": None, "token": ""}


INDEX_CFG = {
    "NIFTY":  {"spot_id": "13", "idx_exch": "IDX_I", "seg": "NSE_FNO", "step": 50,  "tick": 0.25, "lot": 65},
    "SENSEX": {"spot_id": "51", "idx_exch": "IDX_I", "seg": "BSE_FNO", "step": 100, "tick": 1.00, "lot": 20},
}

state = {
    "index": "NIFTY",
    "spot": 0.0,
    "atm": 0,
    "selected_strike": 0,
    "strikes": [],
    "strike_map": {},
    "expiries": [],
    "selected_exp": "",
    "exp_map": {},
    "study_date": "",
    "last_reset_date": "",
    "last_update": "Paste Daily Token & Click Connect",
    "ce_ltp": 0.0, "pe_ltp": 0.0,
    "ce_poc": 0.0, "pe_poc": 0.0, "str_tloc": 0.0,
    "dex_summary": {"ce_net": "+0", "pe_net": "+0", "result": "WAITING", "clr": "#64748b", "flow_bars": []},
    "ce_dom": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "pe_dom": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "ce_buy_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "ce_sell_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "pe_buy_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "pe_sell_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "ce_book_dom": {}, "pe_book_dom": {},
    "ce_vp": {}, "pe_vp": {}, "str_vp": {},
    "ce_last_vol": 0, "pe_last_vol": 0,
    "max_ce_vol": 0.0, "max_pe_vol": 0.0,
    "pa": {
        "status": "⏸ WAIT · NO TRADE", "status_bg": "#334155", "active_dir": 0,
        "entry_px": 0.0, "sl_px": 0.0, "peak_px": 0.0, "entry_time": "--:--",
        "side": "", "strong": False, "dstr": 0.0, "ce_ts": 0.0, "pe_ts": 0.0,
        "ce_vwap": 0.0, "pe_vwap": 0.0, "res": 0.0, "sup": 0.0,
        "near_res": False, "near_sup": False, "signals": []
    },
    "chart_data": [],
    "chain_rows": [],
    "power_history": [],
    "last_pwr_snap": 0.0,
    "market_trend": {"label": "WAIT", "is_bearish": False, "ce_dots": [], "pe_dots": [], "ce_cnt": "(0G/0R)", "pe_cnt": "(0G/0R)"},
}

prev_books = {"ce_bid": {}, "ce_ask": {}, "pe_bid": {}, "pe_ask": {}}

def fmt_k(val):
    av = abs(val)
    if av >= 1_000_000:
        return f"{val / 1_000_000:+.2f}M"
    if av >= 1_000:
        return f"{val / 1_000:+.1f}k"
    return f"{int(val):+d}"

def fmt_vol(val):
    av = abs(val)
    if av >= 1_000_000:
        return f"{av / 1_000_000:.2f}M"
    if av >= 1_000:
        return f"{av / 1_000:.1f}k"
    return f"{int(av)}"

def fmt_indian(val):
    s = str(abs(int(round(val))))
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        parts = []
        while len(rest) > 2:
            parts.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            parts.append(rest)
        s = ",".join(reversed(parts)) + "," + last3
    return ("-" if val < 0 else "") + s
def perform_session_reset(reason="Manual Reset"):
    with lock:
        for leg in ("ce", "pe"):
            state[f"{leg}_vp"].clear()
            state[f"{leg}_poc"] = 0.0
            state[f"{leg}_last_vol"] = 0
            state[f"{leg}_book_dom"].clear()
            for tf_k in ("2m", "5m", "15m", "30m", "60m", "day"):
                state[f"{leg}_dom"][tf_k].clear()
                state[f"{leg}_buy_tf"][tf_k].clear()
                state[f"{leg}_sell_tf"][tf_k].clear()
        state["str_vp"].clear()
        state["str_tloc"] = 0.0
        state["chart_data"].clear()
        state["power_history"].clear()
        state["last_pwr_snap"] = 0.0
        state["pa"] = {
            "status": "⏸ WAIT · NO TRADE", "status_bg": "#334155", "active_dir": 0,
            "entry_px": 0.0, "sl_px": 0.0, "peak_px": 0.0, "entry_time": "--:--",
            "side": "", "strong": False, "dstr": 0.0, "ce_ts": 0.0, "pe_ts": 0.0,
            "ce_vwap": 0.0, "pe_vwap": 0.0, "res": 0.0, "sup": 0.0,
            "near_res": False, "near_sup": False, "signals": []
        }
        state["last_update"] = f"{reason} · {datetime.now(IST).strftime('%H:%M:%S IST')}"

def classify_optionstar_flow(ce_del, pe_del, ce_chg, pe_chg):
    noise = 75_000
    if abs(ce_del) < noise and abs(pe_del) < noise:
        return "NO CLEAR FLOW", "#64748b"
    if ce_del > noise and abs(ce_chg) < 1.0:
        return "CE BUY ABSORBED", "#eab308"
    if pe_del < -noise and abs(pe_chg) < 1.0:
        return "PE SELL ABSORBED", "#eab308"
    if ce_del > noise and pe_del < -noise:
        return "CE BUY • PE SELL", "#00c896"
    if pe_del > noise and ce_del < -noise:
        return "PE BUY • CE SELL", "#f85149"
    if ce_del > noise and pe_del > noise:
        return "BOTH BUY", "#38bdf8"
    if ce_del > noise:
        return "CE BUY", "#00c896"
    if pe_del > noise:
        return "PE BUY", "#f85149"
    return ("CE SELL" if ce_del < -noise else "PE SELL"), "#f97316"

def run_pine_price_action(bars, is_sensex, pdh=0.0, pdl=0.0):
    if not bars:
        return state["pa"]

    vel_thr = 25.0 if is_sensex else 6.5
    min_gain_gamma = 45.0 if is_sensex else 10.0
    max_cap = 55.0 if is_sensex else 20.0
    min_buf = 12.0 if is_sensex else 4.0
    lock_pts = 60.0 if is_sensex else 20.0
    sr_prox = 35.0 if is_sensex else 10.0

    sum_ce_pv = sum_ce_v = sum_pe_pv = sum_pe_v = 0.0
    sum_str_pv = sum_str_v = 0.0
    ce_sm_diff = pe_sm_diff = 0.0
    alpha_ema = 2.0 / (4.0 + 1.0)

    ce_ts_hist, pe_ts_hist = list(), list()
    ce_c_hist, pe_c_hist = list(), list()
    ce_h_hist, pe_h_hist = list(), list()
    ce_l_hist, pe_l_hist = list(), list()
    ce_o_hist, pe_o_hist = list(), list()
    ce_vw_hist, pe_vw_hist = list(), list()
    ce_vel_hist, pe_vel_hist = list(), list()

    ce_mid_0915 = pe_mid_0915 = 0.0
    ce_first_rng = pe_first_rng = 0.0
    ce_orb_hi = pe_orb_hi = 0.0
    ce_orb_lo = pe_orb_lo = 0.0

    active_dir = 0
    last_action_bar = -100
    last_strong_bar = -100
    last_gamma_exit_bar = -100
    hero_done = False
    is_strong = False
    t50_trailed = False
    t100_alerted = False
    entry_px = peak_px = sl_px = 0.0
    entry_time = "--:--"
    side_txt = ""
    signals = list()
    dstr_val = 0.0

    for idx, b in enumerate(bars):
        ts = b["t"]
        hr, mn = int(ts[:2]), int(ts[3:5])
        mins_mid = hr * 60 + mn
        is_first = (hr == 9 and mn == 15)
        in_orb = (9 * 60 + 15) <= mins_mid < (9 * 60 + 30)
        orb_locked = mins_mid >= (9 * 60 + 30)
        valid_sess = (hr > 9 or (hr == 9 and mn >= 16)) and (hr < 15 or (hr == 15 and mn <= 15))
        is_hero_time = (hr == 13 or hr == 14 or (hr == 15 and mn <= 10))

        co, ch, cl, cc, cv = b["co"], b["ch"], b["cl"], b["cc"], max(b["cv"], 1.0)
        po, ph, pl, pc, pv = b["po"], b["ph"], b["pl"], b["pc"], max(b["pv"], 1.0)

        if is_first:
            ce_mid_0915 = round((ch + cl) / 2.0, 2)
            pe_mid_0915 = round((ph + pl) / 2.0, 2)
            ce_first_rng = max(ch - cl, 1.0)
            pe_first_rng = max(ph - pl, 1.0)

        if in_orb:
            ce_orb_hi = ch if ce_orb_hi == 0.0 else max(ce_orb_hi, ch)
            ce_orb_lo = cl if ce_orb_lo == 0.0 else min(ce_orb_lo, cl)
            pe_orb_hi = ph if pe_orb_hi == 0.0 else max(pe_orb_hi, ph)
            pe_orb_lo = pl if pe_orb_lo == 0.0 else min(pe_orb_lo, pl)

        ce_t50 = round(ce_mid_0915 + 1.30 * ce_first_rng, 2) if ce_mid_0915 > 0 else 0.0
        ce_t100 = round(ce_mid_0915 + 1.95 * ce_first_rng, 2) if ce_mid_0915 > 0 else 0.0
        pe_t50 = round(pe_mid_0915 + 1.30 * pe_first_rng, 2) if pe_mid_0915 > 0 else 0.0
        pe_t100 = round(pe_mid_0915 + 1.95 * pe_first_rng, 2) if pe_mid_0915 > 0 else 0.0

        sum_ce_pv += ((ch + cl + cc) / 3.0) * cv
        sum_ce_v += cv
        ce_vw = sum_ce_pv / sum_ce_v

        sum_pe_pv += ((ph + pl + pc) / 3.0) * pv
        sum_pe_v += pv
        pe_vw = sum_pe_pv / sum_pe_v

        str_c = cc + pc
        str_v = cv + pv
        sum_str_pv += str_c * str_v
        sum_str_v += str_v
        str_vw = sum_str_pv / sum_str_v
        dstr_val = str_c - str_vw

        ce_pct = ((cc - ce_vw) / ce_vw * 100.0) if ce_vw > 0 else 0.0
        pe_pct = ((pc - pe_vw) / pe_vw * 100.0) if pe_vw > 0 else 0.0
        ce_sm_diff = ce_pct if idx == 0 else (alpha_ema * ce_pct + (1 - alpha_ema) * ce_sm_diff)
        pe_sm_diff = pe_pct if idx == 0 else (alpha_ema * pe_pct + (1 - alpha_ema) * pe_sm_diff)

        ce_ep, ce_en = math.exp(min(10.0, ce_sm_diff * 0.25)), math.exp(max(-10.0, -ce_sm_diff * 0.25))
        pe_ep, pe_en = math.exp(min(10.0, pe_sm_diff * 0.25)), math.exp(max(-10.0, -pe_sm_diff * 0.25))
        ce_ts = 100.0 * ((ce_ep - ce_en) / (ce_ep + ce_en))
        pe_ts = 100.0 * ((pe_ep - pe_en) / (pe_ep + pe_en))

        ce_ts_hist.append(ce_ts); pe_ts_hist.append(pe_ts)
        ce_c_hist.append(cc); pe_c_hist.append(pc)
        ce_h_hist.append(ch); pe_h_hist.append(ph)
        ce_l_hist.append(cl); pe_l_hist.append(pl)
        ce_o_hist.append(co); pe_o_hist.append(po)
        ce_vw_hist.append(ce_vw); pe_vw_hist.append(pe_vw)

        ce_chg3 = cc - ce_c_hist[max(0, idx - 3)]
        pe_chg3 = pc - pe_c_hist[max(0, idx - 3)]
        ce_vel = ce_chg3 if idx == 0 else (0.5 * ce_chg3 + 0.5 * ce_vel_hist[-1])
        pe_vel = pe_chg3 if idx == 0 else (0.5 * pe_chg3 + 0.5 * pe_vel_hist[-1])
        ce_vel_hist.append(ce_vel); pe_vel_hist.append(pe_vel)

        if idx == 0:
            continue

        ce_zero_cross = valid_sess and (ce_ts_hist[-2] <= 0 < ce_ts) and (ce_ts > pe_ts)
        pe_zero_cross = valid_sess and (pe_ts_hist[-2] <= 0 < pe_ts) and (pe_ts > ce_ts)
        ce_near_hi = cc >= (max(ce_h_hist[max(0, idx - 45):idx]) * 0.96)
        pe_near_hi = pc >= (max(pe_h_hist[max(0, idx - 45):idx]) * 0.96)
        can_reenter = (idx - last_gamma_exit_bar) >= 12

        ce_mid_bounce = (ce_mid_0915 > 0 and (idx - last_action_bar) >= 4 and cl <= ce_mid_0915 * 1.015 and cc > ce_mid_0915 and cc > co and cc > ce_c_hist[-2])
        pe_mid_bounce = (pe_mid_0915 > 0 and (idx - last_action_bar) >= 4 and pl <= pe_mid_0915 * 1.015 and pc > pe_mid_0915 and pc > po and pc > pe_c_hist[-2])

        ce_orb_break = (orb_locked and ce_orb_hi > 0 and pe_orb_lo > 0 and cc > ce_orb_hi and ce_c_hist[-2] <= ce_orb_hi and pc < pe_orb_lo * 1.03)
        pe_orb_break = (orb_locked and pe_orb_hi > 0 and ce_orb_lo > 0 and pc > pe_orb_hi and pe_c_hist[-2] <= pe_orb_hi and cc < ce_orb_lo * 1.03)

        ce_vw_bounce = ((idx - last_action_bar) >= 10 and cc > ce_vw and (cl <= ce_vw * 1.01 or ce_l_hist[-2] <= ce_vw_hist[-2] * 1.01) and ce_ts > 15 and cc > co and cc > ce_c_hist[-2] and cc > pc)
        pe_vw_bounce = ((idx - last_action_bar) >= 10 and pc > pe_vw and (pl <= pe_vw * 1.01 or pe_l_hist[-2] <= pe_vw_hist[-2] * 1.01) and pe_ts > 15 and pc > po and pc > pe_c_hist[-2] and pc > cc)

        ce_above_mid = (ce_mid_0915 <= 0) or (cc > ce_mid_0915)
        pe_above_mid = (pe_mid_0915 <= 0) or (pc > pe_mid_0915)

        ce_swing_low = min(ce_c_hist[max(0, idx - 5):idx + 1])
        pe_swing_low = min(pe_c_hist[max(0, idx - 5):idx + 1])

        ce_enter = (valid_sess and ce_above_mid and cc > co and cc > ce_c_hist[-2] and (ce_mid_bounce or ce_orb_break or ce_zero_cross or ce_vw_bounce or (can_reenter and ce_near_hi and ce_ts > 40 and pe_ts < -40 and cc > ce_vw and cc > pc)) and active_dir != 1)
        pe_enter = (valid_sess and pe_above_mid and pc > po and pc > pe_c_hist[-2] and (pe_mid_bounce or pe_orb_break or pe_zero_cross or pe_vw_bounce or (can_reenter and pe_near_hi and pe_ts > 40 and ce_ts < -40 and pc > pe_vw and pc > cc)) and active_dir != -1)
        if ce_enter:
            raw_sl = (ce_mid_0915 - min_buf) if (ce_mid_bounce and ce_mid_0915 > 0) else min(ce_swing_low, cc - min_buf)
            sl_px = round(max(cc - max_cap, raw_sl), 2)
            active_dir = 1; last_action_bar = idx; entry_px = cc; peak_px = cc
            entry_time = ts; side_txt = "CALL"; is_strong = False; t50_trailed = False; t100_alerted = False
            kind = "🎯 MID BOUNCE CALL" if ce_mid_bounce else ("🚀 ORB BREAK CALL" if ce_orb_break else "▲ Buy CALL")
            signals.append({"t": ts, "txt": f"{kind} ₹{cc:.2f} | SL ₹{sl_px:.2f}", "clr": "#10b981"})
        elif pe_enter:
            raw_sl = (pe_mid_0915 - min_buf) if (pe_mid_bounce and pe_mid_0915 > 0) else min(pe_swing_low, pc - min_buf)
            sl_px = round(max(pc - max_cap, raw_sl), 2)
            active_dir = -1; last_action_bar = idx; entry_px = pc; peak_px = pc
            entry_time = ts; side_txt = "PUT"; is_strong = False; t50_trailed = False; t100_alerted = False
            kind = "🎯 MID BOUNCE PUT" if pe_mid_bounce else ("🚀 ORB BREAK PUT" if pe_orb_break else "▼ Buy PUT")
            signals.append({"t": ts, "txt": f"{kind} ₹{pc:.2f} | SL ₹{sl_px:.2f}", "clr": "#ef4444"})

        if active_dir == 1:
            peak_px = max(peak_px, ch)
        elif active_dir == -1:
            peak_px = max(peak_px, ph)

        ce_burst = sum(1 for v in ce_vel_hist[-3:] if v > vel_thr)
        pe_burst = sum(1 for v in pe_vel_hist[-3:] if v > vel_thr)

        if valid_sess and active_dir == 1 and ce_burst >= 2 and cc >= peak_px * 0.98 and not is_strong and (idx - last_action_bar >= 3) and (idx - last_strong_bar >= 20):
            is_strong = True; last_strong_bar = idx
            signals.append({"t": ts, "txt": f"🔥 STRONG CALL · HOLD @ ₹{cc:.2f}", "clr": "#a855f7"})
        elif valid_sess and active_dir == -1 and pe_burst >= 2 and pc >= peak_px * 0.98 and not is_strong and (idx - last_action_bar >= 3) and (idx - last_strong_bar >= 20):
            is_strong = True; last_strong_bar = idx
            signals.append({"t": ts, "txt": f"🔥 STRONG PUT · HOLD @ ₹{pc:.2f}", "clr": "#a855f7"})

        ce_dom_pct = (cc / str_c * 100.0) if str_c > 0 else 0.0
        pe_dom_pct = (pc / str_c * 100.0) if str_c > 0 else 0.0
        if is_hero_time and not hero_done and idx >= 5:
            if ce_dom_pct >= 72.0 and cc > ce_vw and cc > co and ce_c_hist[-2] > ce_o_hist[-2] and cc > max(ce_h_hist[idx - 5:idx]):
                hero_done = True
                signals.append({"t": ts, "txt": f"⚡ CE HEROZERO ₹{cc:.2f}", "clr": "#f97316"})
            elif pe_dom_pct >= 72.0 and pc > pe_vw and pc > po and pe_c_hist[-2] > pe_o_hist[-2] and pc > max(pe_h_hist[idx - 5:idx]):
                hero_done = True
                signals.append({"t": ts, "txt": f"⚡ PE HEROZERO ₹{pc:.2f}", "clr": "#f97316"})

        if active_dir == 1 and orb_locked and ce_t50 > 0 and ce_orb_hi > 0 and ch >= ce_t50 and not t50_trailed:
            t50_trailed = True
            sl_px = round(max(sl_px, ce_orb_hi), 2)
        if active_dir == -1 and orb_locked and pe_t50 > 0 and pe_orb_hi > 0 and ph >= pe_t50 and not t50_trailed:
            t50_trailed = True
            sl_px = round(max(sl_px, pe_orb_hi), 2)

        if active_dir == 1 and orb_locked and ce_t100 > 0 and ch >= ce_t100 and not t100_alerted:
            t100_alerted = True
            signals.append({"t": ts, "txt": f"🎯 100% TGT HIT ₹{ch:.2f}", "clr": "#3b82f6"})
        if active_dir == -1 and orb_locked and pe_t100 > 0 and ph >= pe_t100 and not t100_alerted:
            t100_alerted = True
            signals.append({"t": ts, "txt": f"🎯 100% TGT HIT ₹{ph:.2f}", "clr": "#3b82f6"})

        ce_gamma_ok = (not is_strong) or (cc < ce_vw)
        pe_gamma_ok = (not is_strong) or (pc < pe_vw)

        ce_gamma = (active_dir == 1 and ce_gamma_ok and idx >= 5 and max(ce_vel_hist[idx - 4:idx]) > vel_thr and ce_vel < ce_vel_hist[-2] * 0.65 and cc < ce_c_hist[-2] and cc > entry_px + min_gain_gamma and (idx - last_action_bar >= 5))
        pe_gamma = (active_dir == -1 and pe_gamma_ok and idx >= 5 and max(pe_vel_hist[idx - 4:idx]) > vel_thr and pe_vel < pe_vel_hist[-2] * 0.65 and pc < pe_c_hist[-2] and pc > entry_px + min_gain_gamma and (idx - last_action_bar >= 5))

        ce_sl_hit = (active_dir == 1 and sl_px > 0 and cl <= sl_px and (idx - last_action_bar >= 2))
        pe_sl_hit = (active_dir == -1 and sl_px > 0 and pl <= sl_px and (idx - last_action_bar >= 2))
        can_exit = (idx - last_action_bar >= 6)

        if active_dir == 1 and (ce_sl_hit or (can_exit and (ce_gamma or (ce_ts < 0 and cc < ce_vw * 0.97 and ce_c_hist[-2] < ce_vw_hist[-2] * 0.97)))):
            tag = ("💰 TRAIL SL EXIT CALL" if t50_trailed else "🛑 SL EXIT CALL") if ce_sl_hit else ("🔴 GAMMA EXIT CALL" if ce_gamma else "✖ EXIT CALL")
            if ce_gamma:
                last_gamma_exit_bar = idx
            active_dir = 0; is_strong = False; last_action_bar = idx
            signals.append({"t": ts, "txt": f"{tag} @ ₹{cc:.2f}", "clr": "#eab308"})
        elif active_dir == -1 and (pe_sl_hit or (can_exit and (pe_gamma or (pe_ts < 0 and pc < pe_vw * 0.97 and pe_c_hist[-2] < pe_vw_hist[-2] * 0.97)))):
            tag = ("💰 TRAIL SL EXIT PUT" if t50_trailed else "🛑 SL EXIT PUT") if pe_sl_hit else ("🔴 GAMMA EXIT PUT" if pe_gamma else "✖ EXIT PUT")
            if pe_gamma:
                last_gamma_exit_bar = idx
            active_dir = 0; is_strong = False; last_action_bar = idx
            signals.append({"t": ts, "txt": f"{tag} @ ₹{pc:.2f}", "clr": "#eab308"})

    sl_at_cost = (active_dir != 0 and (peak_px - entry_px) >= lock_pts and not t50_trailed)
    eff_sl = entry_px if sl_at_cost else sl_px
    if active_dir == 0:
        status_txt = "⏸ WAIT · NO TRADE"
        status_bg = "#334155"
    else:
        st_prefix = f"🔥 STRONG {side_txt} · " if is_strong else ""
        if t50_trailed:
            status_txt = f"💰 50% TRAILED · {st_prefix}HOLD"
        elif sl_at_cost:
            status_txt = f"🔒 SL AT COST · {st_prefix}HOLD"
        else:
            status_txt = f"✅ {st_prefix}BUY {side_txt}"
        status_bg = "#7e22ce" if is_strong else ("#059669" if active_dir == 1 else "#dc2626")

    return {
        "status": status_txt, "status_bg": status_bg, "active_dir": active_dir,
        "entry_px": round(entry_px, 2), "sl_px": round(eff_sl, 2), "peak_px": round(peak_px, 2),
        "entry_time": entry_time, "side": side_txt, "strong": is_strong, "t50_trailed": t50_trailed,
        "ce_mid": ce_mid_0915, "pe_mid": pe_mid_0915,
        "ce_t50": ce_t50, "ce_t100": ce_t100, "pe_t50": pe_t50, "pe_t100": pe_t100,
        "dstr": round(dstr_val, 1), "ce_ts": round(ce_ts_hist[-1], 0) if ce_ts_hist else 0,
        "pe_ts": round(pe_ts_hist[-1], 0) if pe_ts_hist else 0,
        "ce_vwap": round(ce_vw_hist[-1], 2) if ce_vw_hist else 0.0,
        "pe_vwap": round(pe_vw_hist[-1], 2) if pe_vw_hist else 0.0,
        "res": round(pdh, 2), "sup": round(pdl, 2),
        "near_res": pdh > 0 and abs(pdh - state["spot"]) <= sr_prox,
        "near_sup": pdl > 0 and abs(state["spot"] - pdl) <= sr_prox,
        "signals": list(reversed(signals))
    }

def build_dex_panel(dom_bucket, buy_bucket, sell_bucket, all_tf_dom, ltp, base_tick):
    empty_trap = {
        "has_trap": False, "status": "NO TRAP DETECTED", "clr": "#94a3b8",
        "band": "--", "vol_txt": "0", "stop_px": 0.0, "stop_note": "Waiting for trapped volume band"
    }
    if not dom_bucket:
        return {
            "rows": [],
            "add": {"px": ltp, "band": f"{ltp:.2f}", "qty": "+0"},
            "cut": {"px": ltp, "band": f"{ltp:.2f}", "qty": "+0"},
            "net_txt": "+0", "buy_txt": "0", "sell_txt": "0",
            "trap": empty_trap,
            "tf_nets": {k: "+0" for k in ("2m", "5m", "15m", "30m", "60m", "day")}
        }

    if base_tick >= 1.0:
        band_step = 2.0 if ltp > 300 else 1.0
    else:
        band_step = 1.00 if ltp > 120 else 0.50

    grouped_net, grouped_buy, grouped_sell = {}, {}, {}
    for k_str, net_v in dom_bucket.items():
        px_f = float(k_str)
        b_px = round((int(px_f / band_step)) * band_step, 2)
        grouped_net[b_px] = grouped_net.get(b_px, 0) + int(net_v)
        grouped_buy[b_px] = grouped_buy.get(b_px, 0.0) + float(buy_bucket.get(k_str, 0.0))
        grouped_sell[b_px] = grouped_sell.get(b_px, 0.0) + float(sell_bucket.get(k_str, 0.0))

    items = sorted(grouped_net.items(), key=lambda x: x[0], reverse=True)
    max_add_item = max(items, key=lambda x: x[1])
    max_cut_item = min(items, key=lambda x: x[1])

    tot_buy = sum(grouped_buy.values())
    tot_sell = sum(grouped_sell.values())
    net_val = sum(v for _, v in items)

    above_buys = [(px, v) for px, v in items if px > ltp and v > 0]
    below_sells = [(px, v) for px, v in items if px < ltp - band_step and v < 0]
    best_above = max(above_buys, key=lambda x: x[1]) if above_buys else (0.0, 0)
    best_below = min(below_sells, key=lambda x: x[1]) if below_sells else (0.0, 0)

    trap_info = dict(empty_trap)
    trap_band_px = None
    if best_above[1] >= abs(best_below[1]) and best_above[1] > 0:
        t_px, t_vol = best_above
        trap_band_px = t_px
        stop_lvl = round(t_px + band_step * 2, 2)
        trap_info = {
            "has_trap": True, "status": f"🔴 BUYERS TRAPPED @ {t_px:.2f}–{t_px + band_step:.2f}",
            "clr": "#f85149", "band": f"{t_px:.2f}–{t_px + band_step:.2f}",
            "vol_txt": fmt_vol(t_vol), "stop_px": stop_lvl,
            "stop_note": f"🛑 TRAP STOP: ₹{stop_lvl:.2f} (Reclaim above breaks bear trap)"
        }
    elif abs(best_below[1]) > 0:
        t_px, t_vol = best_below
        trap_band_px = t_px
        stop_lvl = round(max(0.05, t_px - band_step * 2), 2)
        trap_info = {
            "has_trap": True, "status": f"🟢 SELLERS TRAPPED @ {t_px:.2f}–{t_px + band_step:.2f}",
            "clr": "#10b981", "band": f"{t_px:.2f}–{t_px + band_step:.2f}",
            "vol_txt": fmt_vol(abs(t_vol)), "stop_px": stop_lvl,
            "stop_note": f"🛑 TRAP STOP: ₹{stop_lvl:.2f} (Drop below breaks bull trap)"
        }

    above_ltp = [x for x in items if x[0] > ltp][-6:]
    at_below  = [x for x in items if x[0] <= ltp][:6]
    near = above_ltp + at_below
    if not near:
        near = items[:12]

    abs_sorted = sorted([abs(v) for _, v in near if v != 0], reverse=True)
    if len(abs_sorted) >= 2 and abs_sorted[0] > abs_sorted[1] * 4:
        max_abs = max(abs_sorted[1], 1)
    else:
        max_abs = max(abs_sorted[0], 1) if abs_sorted else 1

    rows = []
    for px, val in near[:14]:
        b_v = grouped_buy.get(px, 0.0)
        s_v = grouped_sell.get(px, 0.0)
        is_add = (px == max_add_item[0] and val > 0)
        is_cut = (px == max_cut_item[0] and val < 0)
        badge = f"MAX {fmt_k(val)} ▲" if is_add else (f"MAX {fmt_k(val)} ▼" if is_cut else "")
        tooltip = f"{px:.2f} - {px + band_step:.2f} | Buy {fmt_vol(b_v)} · Sell {fmt_vol(s_v)} | Delta {fmt_k(val)}"
        rows.append({
            "px": f"{px:.2f}", "val": val, "txt": fmt_k(val), "tip": tooltip,
            "neg_pct": int(min(100, round((abs(val) / max_abs) * 100))) if val < 0 else 0,
            "pos_pct": int(min(100, round((abs(val) / max_abs) * 100))) if val > 0 else 0,
            "badge": badge,
            "is_ltp": px <= ltp < (px + band_step),
            "is_add": is_add, "is_cut": is_cut,
            "is_trap": trap_band_px is not None and abs(px - trap_band_px) < 0.01,
        })

    tf_nets = {tf_k: fmt_k(sum(all_tf_dom.get(tf_k, {}).values())) for tf_k in ("2m", "5m", "15m", "30m", "60m", "day")}
    return {
        "rows": rows,
        "add": {"px": max_add_item[0], "band": f"{max_add_item[0]:.2f}–{max_add_item[0]+band_step:.2f}", "qty": fmt_k(max_add_item[1])},
        "cut": {"px": max_cut_item[0], "band": f"{max_cut_item[0]:.2f}–{max_cut_item[0]+band_step:.2f}", "qty": fmt_k(max_cut_item[1])},
        "net_txt": fmt_k(net_val), "buy_txt": fmt_vol(tot_buy), "sell_txt": fmt_vol(tot_sell),
        "trap": trap_info, "tf_nets": tf_nets
    }
def init_index(idx_name):
    api = dhan_client["api"]
    if not api:
        return
    cfg = INDEX_CFG[idx_name]
    now_ist = datetime.now(IST)
    under_id = int(cfg["spot_id"])
    under_seg = cfg["idx_exch"]

    try:
        with lock:
            state["last_update"] = f"Fetching {idx_name} Option Chain..."

        exp_resp = api.expiry_list(under_security_id=under_id, under_exchange_segment=under_seg)
        raw_exps = exp_resp.get("data", {}).get("data", []) if isinstance(exp_resp, dict) else []
        today_iso = now_ist.strftime("%Y-%m-%d")
        valid_exps = sorted([e for e in raw_exps if isinstance(e, str) and e >= today_iso])[:8]
        if not valid_exps:
            valid_exps = ["2026-12-22", "2026-12-29"]

        chosen_exp = state["selected_exp"] if state["selected_exp"] in valid_exps else valid_exps[0]
        spot = 0.0
        exp_map = {}

        for exp_dt in valid_exps[:3]:
            oc_resp = api.option_chain(under_security_id=under_id, under_exchange_segment=under_seg, expiry=exp_dt)
            oc_data = oc_resp.get("data", {}).get("data", {}) if isinstance(oc_resp, dict) else {}
            spot_val = float(oc_data.get("last_price", 0) or 0)
            if spot_val > 0 and exp_dt == chosen_exp:
                spot = spot_val
            oc_strikes = oc_data.get("oc", {})
            st_dict = {}
            for st_key, legs in oc_strikes.items():
                try:
                    st_int = int(round(float(st_key)))
                except Exception:
                    continue
                ce_obj = legs.get("ce", {})
                pe_obj = legs.get("pe", {})
                ce_id = int(ce_obj.get("security_id", 0) or 0)
                pe_id = int(pe_obj.get("security_id", 0) or 0)
                if ce_id > 0 and pe_id > 0:
                    st_dict[str(st_int)] = {
                        "ce_id": ce_id, "pe_id": pe_id,
                        "ce_ltp": float(ce_obj.get("last_price", 0) or 0),
                        "pe_ltp": float(pe_obj.get("last_price", 0) or 0),
                        "ce_open": float(ce_obj.get("open", 0) or 0),
                        "pe_open": float(pe_obj.get("open", 0) or 0),
                        "ce_delta": 0, "pe_delta": 0,
                        "ce_last_vol": 0, "pe_last_vol": 0,
                    }
            if st_dict:
                exp_map[exp_dt] = st_dict

        if spot <= 0:
            spot = 25600.0 if idx_name == "NIFTY" else 84100.0
        atm = int(round(spot / cfg["step"]) * cfg["step"])

        chosen_map = exp_map.get(chosen_exp, {})
        all_k = sorted([int(k) for k in chosen_map.keys()])
        strikes = [k for k in all_k if abs(k - atm) <= cfg["step"] * 12] or all_k[:25]

        with lock:
            state["index"] = idx_name
            state["spot"] = spot
            state["atm"] = atm
            state["expiries"] = valid_exps
            state["selected_exp"] = chosen_exp
            state["exp_map"] = exp_map
            state["strikes"] = strikes
            state["strike_map"] = chosen_map
            if state["selected_strike"] not in strikes:
                state["selected_strike"] = atm if atm in strikes else (strikes[len(strikes) // 2] if strikes else atm)
            state["last_update"] = f"Exp: {chosen_exp} ({len(strikes)} strikes)"

        center_st = state["selected_strike"] or atm
        update_5_strike_chain(idx_name, center_st, chosen_map)
        pair = chosen_map.get(str(state["selected_strike"]))
        if pair:
            seed_selected_strike(cfg, pair, now_ist)
    except Exception as e:
        with lock:
            state["last_update"] = f"OC Err: {e}"

def update_5_strike_chain(idx_name, center_st, s_map):
    cfg = INDEX_CFG[idx_name]
    step = cfg["step"]
    rows = list()
    ce_dots_list = list()
    pe_dots_list = list()

    for k in range(-2, 3):
        st = center_st + k * step
        info = s_map.get(str(st), {})
        c_ltp = float(info.get("ce_ltp", 0))
        p_ltp = float(info.get("pe_ltp", 0))
        c_open = float(info.get("ce_open", 0) or 0)
        p_open = float(info.get("pe_open", 0) or 0)

        c_sl = round(state["pa"]["ce_vwap"] if (st == state["selected_strike"] and state["pa"]["ce_vwap"] > 0) else (c_open if c_open > 0 else (c_ltp + p_ltp) * 0.55), 2) if c_ltp > 0 else 0.0
        p_sl = round(state["pa"]["pe_vwap"] if (st == state["selected_strike"] and state["pa"]["pe_vwap"] > 0) else (p_open if p_open > 0 else (c_ltp + p_ltp) * 0.45), 2) if p_ltp > 0 else 0.0

        c_bull = (c_ltp > c_sl) if c_sl > 0 else False
        p_bull = (p_ltp > p_sl) if p_sl > 0 else False
        ce_dots_list.append(c_bull)
        pe_dots_list.append(p_bull)

        rows.append({
            "strike": st,
            "ce_sym": f"{idx_name} {state['selected_exp']} {st} CE",
            "pe_sym": f"{idx_name} {state['selected_exp']} {st} PE",
            "ce_sl": f"{c_sl:.2f} ({c_ltp:.2f}) {'▲' if c_bull else '▼'}",
            "pe_sl": f"{p_sl:.2f} ({p_ltp:.2f}) {'▲' if p_bull else '▼'}",
            "ce_bull": c_bull, "pe_bull": p_bull,
            "meter": f"{abs(c_ltp - p_ltp):.2f}"
        })

    lot_sz = max(int(cfg.get("lot", 20)), 1)
    raw_ce_15m = 0
    raw_pe_15m = 0
    for k in range(-2, 3):
        st_5 = str(center_st + k * step)
        if int(st_5) == state["selected_strike"]:
            raw_ce_15m += int(sum(state["ce_dom"]["15m"].values()))
            raw_pe_15m += int(sum(state["pe_dom"]["15m"].values()))
        else:
            info_5 = s_map.get(st_5, {})
            raw_ce_15m += int(info_5.get("ce_delta", 0))
            raw_pe_15m += int(info_5.get("pe_delta", 0))

    tot_ce_pwr = int(round(raw_ce_15m / lot_sz))
    tot_pe_pwr = int(round(raw_pe_15m / lot_sz))

    ce_g = sum(1 for x in ce_dots_list if x)
    ce_r = 5 - ce_g
    pe_g = sum(1 for x in pe_dots_list if x)
    pe_r = 5 - pe_g
    is_bearish = (pe_g > ce_g) or (tot_pe_pwr > tot_ce_pwr)

    now_ts = time.time()
    with lock:
        state["chain_rows"] = rows
        state["market_trend"] = {
            "label": "🐻📉 BEARISH" if is_bearish else "🐂📈 BULLISH",
            "is_bearish": is_bearish,
            "ce_dots": ce_dots_list, "pe_dots": pe_dots_list,
            "ce_cnt": f"({ce_g}G/{ce_r}R)", "pe_cnt": f"({pe_g}G/{pe_r}R)"
        }
        # Wait until initial historical seed finishes so partial startup ticks never cause -2500% spikes
        if len(state.get("chart_data", [])) < 3:
            return
        hist = state["power_history"]
        elapsed = now_ts - state["last_pwr_snap"]
        prev_ce = hist[0]["ce_raw"] if len(hist) > 0 else tot_ce_pwr
        prev_pe = hist[0]["pe_raw"] if len(hist) > 0 else tot_pe_pwr
        ce_chg = ((tot_ce_pwr - prev_ce) / max(abs(prev_ce), 1)) * 100.0 if len(hist) > 0 else 0.0
        pe_chg = ((tot_pe_pwr - prev_pe) / max(abs(prev_pe), 1)) * 100.0 if len(hist) > 0 else 0.0

        sig_shift = (len(hist) == 0) or (elapsed >= 15 and (abs(ce_chg) >= 8.0 or abs(pe_chg) >= 5.0 or elapsed >= 60))

        if sig_shift and (tot_ce_pwr != 0 or tot_pe_pwr != 0):
            state["last_pwr_snap"] = now_ts
            sent = "Put Buyers Strong" if tot_pe_pwr > tot_ce_pwr else "Call Buyers Strong"
            hist.insert(0, {
                "time": datetime.now(IST).strftime("%I:%M:%S %p"),
                "ce_raw": tot_ce_pwr, "pe_raw": tot_pe_pwr,
                "ce_txt": fmt_indian(tot_ce_pwr), "pe_txt": fmt_indian(tot_pe_pwr),
                "ce_pos": tot_ce_pwr >= 0,
                "pe_red": tot_pe_pwr > 0,
                "ce_chg": "N/A" if len(hist) == 0 else f"({ce_chg:+.2f}%)",
                "pe_chg": "N/A" if len(hist) == 0 else f"({pe_chg:+.2f}%)",
                "ce_dot": "#94a3b8" if len(hist) == 0 or abs(ce_chg) < 0.01 else ("#16a34a" if ce_chg > 0 else "#dc2626"),
                "pe_dot": "#94a3b8" if len(hist) == 0 or abs(pe_chg) < 0.01 else ("#16a34a" if pe_chg > 0 else "#dc2626"),
                "sent": sent, "sent_bull": tot_ce_pwr > tot_pe_pwr
            })
            state["power_history"] = hist[:5]


def seed_selected_strike(cfg, pair, now_ist):
    with lock:
        state["chart_data"] = []
        state["pa"]["signals"] = []
        state["pa"]["active_dir"] = 0
        state["pa"]["status"] = "⏸ WAIT · NO TRADE"
        state["pa"]["status_bg"] = "#334155"
        state["ce_ltp"] = float(pair.get("ce_ltp", 0) or 0)
        state["pe_ltp"] = float(pair.get("pe_ltp", 0) or 0)
        state["ce_poc"] = state["ce_ltp"]
        state["pe_poc"] = state["pe_ltp"]
        state["str_tloc"] = round(state["ce_ltp"] + state["pe_ltp"], 2)
        for leg in ("ce", "pe"):
            state[f"{leg}_vp"].clear()
            state[f"{leg}_last_vol"] = 0
            for tf_k in ("2m", "5m", "15m", "30m", "60m", "day"):
                state[f"{leg}_dom"][tf_k].clear()
                state[f"{leg}_buy_tf"][tf_k].clear()
                state[f"{leg}_sell_tf"][tf_k].clear()

    api = dhan_client["api"]
    if not api:
        return
    study_dt = state.get("study_date", "").strip()
    target_date_str = study_dt if study_dt else now_ist.strftime("%Y-%m-%d")
    f_dt = f"{target_date_str} 09:15:00"
    t_dt = f"{target_date_str} 15:30:00" if study_dt else now_ist.strftime("%Y-%m-%d %H:%M:%S")

    ce_r = api.intraday_minute_data(str(pair["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    pe_r = api.intraday_minute_data(str(pair["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    ce_d = ce_r.get("data", {}) if isinstance(ce_r, dict) else {}
    pe_d = pe_r.get("data", {}) if isinstance(pe_r, dict) else {}

    pdh = pdl = 0.0
    try:
        prev_day = (datetime.strptime(target_date_str, "%Y-%m-%d") - timedelta(days=5)).strftime("%Y-%m-%d")
        hist_idx = api.historical_daily_data(cfg["spot_id"], cfg["idx_exch"], "INDEX", prev_day, target_date_str)
        hd = hist_idx.get("data", {}) if isinstance(hist_idx, dict) else {}
        if hd.get("high") and len(hd["high"]) >= 2:
            pdh = float(hd["high"][-2])
            pdl = float(hd["low"][-2])
    except Exception:
        pass

    n = min(len(ce_d.get("close", [])), len(pe_d.get("close", [])))
    step_sz = cfg["tick"]
    tfs = ("2m", "5m", "15m", "30m", "60m", "day")
    ce_dom = {k: {} for k in tfs}; pe_dom = {k: {} for k in tfs}
    ce_buy_tf = {k: {} for k in tfs}; ce_sell_tf = {k: {} for k in tfs}
    pe_buy_tf = {k: {} for k in tfs}; pe_sell_tf = {k: {} for k in tfs}
    str_vp = {}
    flow_bars = []
    pa_bars = []
    chart_pts = []

    max_ce_vol = max_pe_vol = -1.0
    best_ce_poc = float(pair.get("ce_ltp", 0) or 0)
    best_pe_poc = float(pair.get("pe_ltp", 0) or 0)
    ce_ltp = best_ce_poc
    pe_ltp = best_pe_poc
    tot_ce_dex = tot_pe_dex = 0
    s_pv = s_v = 0.0

    valid_indices = []
    for i in range(n):
        dt_bar = datetime.fromtimestamp(ce_d["timestamp"][i], tz=IST)
        if dt_bar.strftime("%Y-%m-%d") != target_date_str:
            continue
        hm = dt_bar.hour * 60 + dt_bar.minute
        if (9 * 60 + 15) <= hm <= (15 * 60 + 29):
            valid_indices.append(i)

    tot_bars = len(valid_indices)
    for idx_pos, i in enumerate(valid_indices):
        dt_bar = datetime.fromtimestamp(ce_d["timestamp"][i], tz=IST)
        ts = dt_bar.strftime("%H:%M")
        co, ch, cl, cc, cv = float(ce_d["open"][i]), float(ce_d["high"][i]), float(ce_d["low"][i]), float(ce_d["close"][i]), float(ce_d["volume"][i] or 1)
        po, ph, pl, pc, pv = float(pe_d["open"][i]), float(pe_d["high"][i]), float(pe_d["low"][i]), float(pe_d["close"][i]), float(pe_d["volume"][i] or 1)
        ce_ltp, pe_ltp = cc, pc
        pa_bars.append({"t": ts, "co": co, "ch": ch, "cl": cl, "cc": cc, "cv": cv, "po": po, "ph": ph, "pl": pl, "pc": pc, "pv": pv})

        sc = cc + pc
        sv = max(cv + pv, 1.0)
        s_pv += sc * sv
        s_v += sv
        chart_pts.append({"t": ts, "ce": round(cc, 2), "pe": round(pc, 2), "str": round(sc, 2), "vwap": round(s_pv / s_v, 2)})

        ce_score = cv / (max(ch - cl, step_sz) ** 0.5)
        if ce_score > max_ce_vol:
            max_ce_vol = ce_score
            best_ce_poc = round(round(((co * 2.0 + ch + cl + cc) / 5.0) / step_sz) * step_sz, 2)

        pe_score = pv / (max(ph - pl, step_sz) ** 0.5)
        if pe_score > max_pe_vol:
            max_pe_vol = pe_score
            best_pe_poc = round(round(((po * 2.0 + ph + pl + pc) / 5.0) / step_sz) * step_sz, 2)

        s_bin = round(round((cc + pc) / 0.1) * 0.1, 2)
        str_vp[s_bin] = str_vp.get(s_bin, 0.0) + (cv + pv)

        ce_del = int(round(((cc - co) / max(ch - cl, step_sz)) * cv))
        pe_del = int(round(((pc - po) / max(ph - pl, step_sz)) * pv))
        tot_ce_dex += ce_del; tot_pe_dex += pe_del

        res_txt, res_clr = classify_optionstar_flow(ce_del, pe_del, cc - co, pc - po)
        flow_bars.append({"t": ts, "res": res_txt, "clr": res_clr, "ce": fmt_k(ce_del), "pe": fmt_k(pe_del)})

        rem = tot_bars - 1 - idx_pos
        for leg_h, leg_l, leg_v, leg_del, d_map, b_map, s_map in [
            (ch, cl, cv, ce_del, ce_dom, ce_buy_tf, ce_sell_tf),
            (ph, pl, pv, pe_del, pe_dom, pe_buy_tf, pe_sell_tf),
        ]:
            lo_b, hi_b = round(leg_l / step_sz) * step_sz, round(leg_h / step_sz) * step_sz
            steps = max(1, int(round((hi_b - lo_b) / step_sz)) + 1)
            per_bin = int(round(leg_del / steps))
            buy_share = max(0.0, (leg_v + leg_del) * 0.5) / steps
            sell_share = max(0.0, (leg_v - leg_del) * 0.5) / steps
            for s_i in range(steps):
                k_px = f"{round(lo_b + s_i * step_sz, 2):.2f}"
                d_map["day"][k_px] = d_map["day"].get(k_px, 0) + per_bin
                b_map["day"][k_px] = b_map["day"].get(k_px, 0.0) + buy_share
                s_map["day"][k_px] = s_map["day"].get(k_px, 0.0) + sell_share
                for mins, tf_k in [(2, "2m"), (5, "5m"), (15, "15m"), (30, "30m"), (60, "60m")]:
                    if rem < mins:
                        d_map[tf_k][k_px] = d_map[tf_k].get(k_px, 0) + per_bin
                        b_map[tf_k][k_px] = b_map[tf_k].get(k_px, 0.0) + buy_share
                        s_map[tf_k][k_px] = s_map[tf_k].get(k_px, 0.0) + sell_share

    for k_nb in (-2, -1, 1, 2):
        st_nb = str(state["selected_strike"] + k_nb * cfg["step"])
        nb_pair = state["strike_map"].get(st_nb)
        if not nb_pair:
            continue
        try:
            c_nb = api.intraday_minute_data(str(nb_pair["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt).get("data", {})
            p_nb = api.intraday_minute_data(str(nb_pair["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt).get("data", {})
            c_len, p_len = len(c_nb.get("close", [])), len(p_nb.get("close", []))
            c_d15 = sum(int(round(((float(c_nb["close"][j]) - float(c_nb["open"][j])) / max(float(c_nb["high"][j]) - float(c_nb["low"][j]), step_sz)) * float(c_nb["volume"][j] or 0))) for j in range(max(0, c_len - 15), c_len))
            p_d15 = sum(int(round(((float(p_nb["close"][j]) - float(p_nb["open"][j])) / max(float(p_nb["high"][j]) - float(p_nb["low"][j]), step_sz)) * float(p_nb["volume"][j] or 0))) for j in range(max(0, p_len - 15), p_len))
            with lock:
                state["strike_map"][st_nb]["ce_delta"] = c_d15
                state["strike_map"][st_nb]["pe_delta"] = p_d15
        except Exception:
            pass

    if not chart_pts and ce_ltp > 0 and pe_ltp > 0:
        cur_t = now_ist.strftime("%H:%M")
        sc = round(ce_ltp + pe_ltp, 2)
        chart_pts = [
            {"t": "09:15", "ce": round(ce_ltp, 2), "pe": round(pe_ltp, 2), "str": sc, "vwap": sc},
            {"t": cur_t,   "ce": round(ce_ltp, 2), "pe": round(pe_ltp, 2), "str": sc, "vwap": sc},
        ]

    pa_res = run_pine_price_action(pa_bars, state["index"] == "SENSEX", pdh, pdl)
    with lock:
        state["ce_ltp"], state["pe_ltp"] = ce_ltp, pe_ltp
        state["ce_poc"], state["pe_poc"] = best_ce_poc, best_pe_poc
        state["str_tloc"] = max(str_vp, key=str_vp.get) if str_vp else round(best_ce_poc + best_pe_poc, 2)
        state["ce_dom"], state["pe_dom"] = ce_dom, pe_dom
        state["ce_buy_tf"], state["ce_sell_tf"] = ce_buy_tf, ce_sell_tf
        state["pe_buy_tf"], state["pe_sell_tf"] = pe_buy_tf, pe_sell_tf
        state["max_ce_vol"], state["max_pe_vol"] = max_ce_vol, max_pe_vol
        state["pa"] = pa_res
        #state["chart_data"] = chart_pts[-180:]
        state["chart_data"] = chart_pts
        last_flow = flow_bars[-1] if flow_bars else {"res": "LIVE FEED", "clr": "#10b981"}
        state["dex_summary"] = {
            "ce_net": fmt_k(tot_ce_dex), "pe_net": fmt_k(tot_pe_dex),
            "result": last_flow["res"], "clr": last_flow["clr"],
            "flow_bars": flow_bars[-14:]
        }
        state["last_update"] = f"{flow_bars[-1]['t']}:00 IST (STUDY)" if (study_dt and flow_bars) else datetime.now(IST).strftime("%H:%M:%S IST")

def process_live_tick(pkt, step_sz):
    sec_id = str(pkt.get("security_id", ""))
    if not sec_id:
        return

    with lock:
        sel = str(state["selected_strike"])
        s_map = state["strike_map"]

        if sec_id == str(INDEX_CFG[state["index"]]["spot_id"]):
            sp = float(pkt.get("LTP", 0) or 0)
            if sp > 0:
                state["spot"] = sp
                state["atm"] = int(round(sp / INDEX_CFG[state["index"]]["step"]) * INDEX_CFG[state["index"]]["step"])
            return

        matched_st = None
        leg = None
        for st_k, info in s_map.items():
            if sec_id == str(info.get("ce_id")):
                matched_st, leg = st_k, "ce"
                break
            if sec_id == str(info.get("pe_id")):
                matched_st, leg = st_k, "pe"
                break

        if not matched_st:
            return

        ltp = float(pkt.get("LTP", 0) or 0)
        ltq = int(pkt.get("LTQ", 0) or 0)
        vol_now = int(pkt.get("volume", 0) or 0)
        info = s_map[matched_st]

        if vol_now > 0:
            prev_v = info.get(f"{leg}_last_vol", 0)
            true_qty = max(0, vol_now - prev_v) if prev_v > 0 else 0
            info[f"{leg}_last_vol"] = vol_now
        else:
            true_qty = ltq

        if ltp > 0:
            prev_p = info.get(f"{leg}_ltp", ltp)
            info[f"{leg}_ltp"] = ltp
            if true_qty > 0:
                d_sign = 1 if ltp >= prev_p else -1
                info[f"{leg}_delta"] = info.get(f"{leg}_delta", 0) + (true_qty * d_sign)

        if matched_st != sel:
            return

        if ltp > 0:
            state[f"{leg}_ltp"] = ltp

        depth_list = pkt.get("depth", [])
        cb, ca = {}, {}
        best_bid = best_ask = 0.0
        if isinstance(depth_list, list) and depth_list:
            for row in depth_list:
                bp, bq = float(row.get("bid_price", 0) or 0), int(row.get("bid_quantity", 0) or 0)
                ap, aq = float(row.get("ask_price", 0) or 0), int(row.get("ask_quantity", 0) or 0)
                if bp > 0:
                    if best_bid == 0.0 or bp > best_bid:
                        best_bid = bp
                    b_key = f"{round(bp / step_sz) * step_sz:.2f}"
                    cb[b_key] = cb.get(b_key, 0) + bq
                if ap > 0:
                    if best_ask == 0.0 or ap < best_ask:
                        best_ask = ap
                    a_key = f"{round(ap / step_sz) * step_sz:.2f}"
                    ca[a_key] = ca.get(a_key, 0) + aq

        now_ist = datetime.now(IST)
        cur_min = now_ist.strftime("%H:%M")
        if state.get(f"{leg}_last_min") != cur_min:
            state[f"{leg}_last_min"] = cur_min
            for k_p in list(state[f"{leg}_dom"]["15m"].keys()):
                state[f"{leg}_dom"]["15m"][k_p] = int(state[f"{leg}_dom"]["15m"][k_p] * 0.90)
            for k_p in list(state[f"{leg}_dom"]["5m"].keys()):
                state[f"{leg}_dom"]["5m"][k_p] = int(state[f"{leg}_dom"]["5m"][k_p] * 0.75)
            if state["ce_ltp"] > 0 and state["pe_ltp"] > 0:
                cd = state.setdefault("chart_data", [])
                sc = round(state["ce_ltp"] + state["pe_ltp"], 2)
                last_vw = cd[-1]["vwap"] if cd else sc
                pt = {"t": cur_min, "ce": round(state["ce_ltp"], 2), "pe": round(state["pe_ltp"], 2), "str": sc, "vwap": round((last_vw * 9 + sc) / 10.0, 2)}
                if cd and cd[-1]["t"] == cur_min:
                    cd[-1] = pt
                else:
                    cd.append(pt)

        if ltp > 0 and true_qty > 0:
            px_key = f"{round(ltp / step_sz) * step_sz:.2f}"
            px_num = float(px_key)
            vp = state[f"{leg}_vp"]
            vp[px_num] = vp.get(px_num, 0) + true_qty
            state[f"{leg}_poc"] = max(vp, key=vp.get)

            prev_ltp = state.get(f"{leg}_prev_ltp", ltp)
            last_dir = state.get(f"{leg}_last_dir", 1)
            mid_q = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
            if mid_q > 0 and ltp != mid_q:
                aggr_dir = 1 if ltp > mid_q else -1
            elif ltp > prev_ltp:
                aggr_dir = 1
            elif ltp < prev_ltp:
                aggr_dir = -1
            else:
                aggr_dir = last_dir

            state[f"{leg}_prev_ltp"] = ltp
            state[f"{leg}_last_dir"] = aggr_dir
            delta_qty = true_qty * aggr_dir
            for tf_k in ("2m", "5m", "15m", "30m", "60m", "day"):
                state[f"{leg}_dom"][tf_k][px_key] = state[f"{leg}_dom"][tf_k].get(px_key, 0) + delta_qty
                if aggr_dir == 1:
                    state[f"{leg}_buy_tf"][tf_k][px_key] = state[f"{leg}_buy_tf"][tf_k].get(px_key, 0.0) + true_qty
                else:
                    state[f"{leg}_sell_tf"][tf_k][px_key] = state[f"{leg}_sell_tf"][tf_k].get(px_key, 0.0) + true_qty

        pb, pa = prev_books[f"{leg}_bid"], prev_books[f"{leg}_ask"]
        if (cb or ca) and (pb or pa):
            for px in set(cb) | set(pb) | set(ca) | set(pa):
                book_diff = (cb.get(px, 0) - pb.get(px, 0)) - (ca.get(px, 0) - pa.get(px, 0))
                if book_diff != 0:
                    bk = state[f"{leg}_book_dom"]
                    bk[px] = bk.get(px, 0) + book_diff
        if cb or ca:
            prev_books[f"{leg}_bid"], prev_books[f"{leg}_ask"] = cb, ca

        if state["ce_ltp"] > 0 and state["pe_ltp"] > 0:
            s_px = round(round((state["ce_ltp"] + state["pe_ltp"]) / 0.1) * 0.1, 2)
            state["str_vp"][s_px] = state["str_vp"].get(s_px, 0) + max(1, true_qty)
            state["str_tloc"] = max(state["str_vp"], key=state["str_vp"].get)

        state["last_update"] = now_ist.strftime("%H:%M:%S IST (WS LIVE)")
def poll_worker():
    oc_counter = 0
    while True:
        try:
            now_ist = datetime.now(IST)
            today_str = now_ist.strftime("%Y-%m-%d")
            if now_ist.hour == 9 and now_ist.minute == 12 and state.get("last_reset_date") != today_str:
                state["last_reset_date"] = today_str
                perform_session_reset("Auto 09:12 Reset")

            with lock:
                api = dhan_client["api"]
                tok = dhan_client["token"]
                idx = state["index"]
                cfg = INDEX_CFG[idx]
                sel = str(state["selected_strike"])
                exp = state["selected_exp"]
                s_map = dict(state["strike_map"])
                study_dt = state.get("study_date", "").strip()

            if not api or not tok or study_dt or sel not in s_map:
                time.sleep(1.5)
                continue

            pair = s_map[sel]
            ce_id = int(pair["ce_id"])
            pe_id = int(pair["pe_id"])
            spot_id = int(cfg["spot_id"])

            five_ids = []
            for k_off in range(-2, 3):
                sk_5 = str(int(sel) + k_off * cfg["step"])
                if sk_5 in s_map:
                    five_ids.extend([int(s_map[sk_5]["ce_id"]), int(s_map[sk_5]["pe_id"])])

            # Fetch live Quote + Market Depth every 1.5s for Spot and all 5 strikes
            q_resp = api.quote_data(securities={
                cfg["idx_exch"]: [spot_id],
                cfg["seg"]: five_ids
            })
            q_data = q_resp.get("data", {}).get("data", {}) if isinstance(q_resp, dict) else {}

            idx_q = q_data.get(cfg["idx_exch"], {}).get(str(spot_id), {})
            if idx_q and float(idx_q.get("last_price", 0) or 0) > 0:
                process_live_tick({
                    "security_id": str(spot_id),
                    "LTP": float(idx_q.get("last_price", 0))
                }, cfg["tick"])

            fno_q = q_data.get(cfg["seg"], {})
            for opt_id in five_ids:
                oq = fno_q.get(str(opt_id), {})
                if not oq:
                    continue
                depth_raw = oq.get("depth", {})
                buy_rows = depth_raw.get("buy", []) if isinstance(depth_raw, dict) else []
                sell_rows = depth_raw.get("sell", []) if isinstance(depth_raw, dict) else []
                merged_depth = []
                for idx_d in range(max(len(buy_rows), len(sell_rows))):
                    b_r = buy_rows[idx_d] if idx_d < len(buy_rows) else {}
                    s_r = sell_rows[idx_d] if idx_d < len(sell_rows) else {}
                    merged_depth.append({
                        "bid_price": b_r.get("price", 0),
                        "bid_quantity": b_r.get("quantity", 0),
                        "ask_price": s_r.get("price", 0),
                        "ask_quantity": s_r.get("quantity", 0),
                    })
                process_live_tick({
                    "security_id": str(opt_id),
                    "LTP": float(oq.get("last_price", 0) or 0),
                    "LTQ": int(oq.get("last_quantity", 0) or 0),
                    "volume": int(oq.get("volume", 0) or 0),
                    "depth": merged_depth
                }, cfg["tick"])

            # Refresh 5-Strike Option Chain every ~4.5 seconds
            oc_counter += 1
            if oc_counter % 3 == 0 and exp:
                oc_resp = api.option_chain(
                    under_security_id=spot_id,
                    under_exchange_segment=cfg["idx_exch"],
                    expiry=exp
                )
                oc_strikes = oc_resp.get("data", {}).get("data", {}).get("oc", {}) if isinstance(oc_resp, dict) else {}
                with lock:
                    for st_k, legs in oc_strikes.items():
                        try:
                            sk = str(int(round(float(st_k))))
                        except Exception:
                            continue
                        if sk in state["strike_map"]:
                            ce_leg = legs.get("ce", {})
                            pe_leg = legs.get("pe", {})
                            state["strike_map"][sk]["ce_ltp"] = float(ce_leg.get("last_price", 0) or 0)
                            state["strike_map"][sk]["pe_ltp"] = float(pe_leg.get("last_price", 0) or 0)
                            c_oi = int(ce_leg.get("oi", 0) or 0)
                            p_oi = int(pe_leg.get("oi", 0) or 0)
                            # Fetch yesterday's closing OI once per strike so (c_oi - prev_oi) matches OptionStar 1:1
                            if "ce_prev_day_oi" not in state["strike_map"][sk]:
                                try:
                                    d_to = datetime.now(IST).strftime("%Y-%m-%d")
                                    d_fr = (datetime.now(IST) - timedelta(days=5)).strftime("%Y-%m-%d")
                                    ch_r = api.historical_daily_data(str(state["strike_map"][sk]["ce_id"]), cfg["seg"], "OPTIDX", d_fr, d_to, oi=True).get("data", {})
                                    ph_r = api.historical_daily_data(str(state["strike_map"][sk]["pe_id"]), cfg["seg"], "OPTIDX", d_fr, d_to, oi=True).get("data", {})
                                    state["strike_map"][sk]["ce_prev_day_oi"] = int(ch_r["oi"][-2]) if len(ch_r.get("oi", [])) >= 2 else c_oi
                                    state["strike_map"][sk]["pe_prev_day_oi"] = int(ph_r["oi"][-2]) if len(ph_r.get("oi", [])) >= 2 else p_oi
                                except Exception:
                                    state["strike_map"][sk]["ce_prev_day_oi"] = c_oi
                                    state["strike_map"][sk]["pe_prev_day_oi"] = p_oi
                            state["strike_map"][sk]["ce_oi_chg"] = c_oi - state["strike_map"][sk]["ce_prev_day_oi"]
                            state["strike_map"][sk]["pe_oi_chg"] = p_oi - state["strike_map"][sk]["pe_prev_day_oi"]
                    s_map = dict(state["strike_map"])

            update_5_strike_chain(idx, int(sel), s_map)
            with lock:
                state["last_update"] = f"{datetime.now(IST).strftime('%H:%M:%S')} IST (LIVE)"
            time.sleep(1.5)
        except Exception as e:
            with lock:
                state["last_update"] = f"Live Retry ({str(e)[:22]})"
            time.sleep(2.0)
@app.route("/")
def index():
    return render_template_string(HTML_PAGE)

@app.route("/api/reset", methods=["POST"])
def api_reset():
    perform_session_reset("Manual Reset")
    return jsonify({"ok": True})

@app.route("/api/clear_power", methods=["POST"])
def api_clear_power():
    with lock:
        state["power_history"].clear()
        state["last_pwr_snap"] = 0.0
    return jsonify({"ok": True})

@app.route("/api/token", methods=["POST"])
def set_token():
    try:
        tok = (request.get_json(silent=True) or {}).get("token", "").strip()
        if not tok:
            return jsonify({"ok": False, "err": "Empty token"})
        dhan_client["token"] = tok
        try:
            from dhanhq import DhanContext
            dhan_client["api"] = dhanhq(DhanContext(CLIENT_ID, tok))
        except ImportError:
            dhan_client["api"] = dhanhq(CLIENT_ID, tok)
        with lock:
            state["last_update"] = "Connecting to Dhan..."
        threading.Thread(target=init_index, args=(state["index"],), daemon=True).start()
        return jsonify({"ok": True})
    except Exception as e:
        with lock:
            state["last_update"] = f"Token Err: {e}"
        return jsonify({"ok": False, "err": str(e)}), 200

@app.route("/api/config", methods=["POST"])
def update_cfg():
    body = request.get_json(silent=True) or {}
    idx = body.get("index", state["index"])
    exp = body.get("expiry", state["selected_exp"])
    st = int(body.get("strike", state["selected_strike"]))
    dt = body.get("study_date", "").strip()
    need_reinit = (idx != state["index"])
    with lock:
        state["index"] = idx
        state["selected_exp"] = exp
        state["selected_strike"] = st
        state["study_date"] = dt
        if not need_reinit and exp in state["exp_map"]:
            state["strike_map"] = state["exp_map"][exp]
            state["strikes"] = sorted([int(k) for k, v in state["strike_map"].items() if "ce_id" in v and "pe_id" in v and abs(int(k) - state["atm"]) <= INDEX_CFG[idx]["step"] * 12])
    if need_reinit:
        threading.Thread(target=init_index, args=(idx,), daemon=True).start()
    else:
        update_5_strike_chain(idx, st, state["strike_map"])
        pair = state["strike_map"].get(str(st))
        if pair:
            threading.Thread(target=seed_selected_strike, args=(INDEX_CFG[idx], pair, datetime.now(IST)), daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/state")
def get_state():
    dex_win = request.args.get("win", "15m")
    if dex_win not in ("2m", "5m", "15m", "30m", "60m", "day"):
        dex_win = "15m"
    with lock:
        cfg = INDEX_CFG[state["index"]]
        ce_dom_full = build_dex_panel(state["ce_dom"]["day"], state["ce_buy_tf"]["day"], state["ce_sell_tf"]["day"], state["ce_dom"], state["ce_ltp"], cfg["tick"])
        pe_dom_full = build_dex_panel(state["pe_dom"]["day"], state["pe_buy_tf"]["day"], state["pe_sell_tf"]["day"], state["pe_dom"], state["pe_ltp"], cfg["tick"])
        ce_dex_15m  = build_dex_panel(state["ce_dom"][dex_win], state["ce_buy_tf"][dex_win], state["ce_sell_tf"][dex_win], state["ce_dom"], state["ce_ltp"], cfg["tick"])
        pe_dex_15m  = build_dex_panel(state["pe_dom"][dex_win], state["pe_buy_tf"][dex_win], state["pe_sell_tf"][dex_win], state["pe_dom"], state["pe_ltp"], cfg["tick"])
        if not state["chain_rows"] and state["strike_map"]:
            c_st = state["selected_strike"] or state["atm"]
            if c_st > 0:
                update_5_strike_chain(state["index"], c_st, state["strike_map"])
       
        return jsonify({
            "index": state["index"], "spot": state["spot"], "atm": state["atm"],
            "selected_strike": state["selected_strike"], "strikes": state["strikes"],
            "expiries": state["expiries"], "selected_exp": state["selected_exp"],
            "last_update": state["last_update"], "ce_ltp": state["ce_ltp"], "pe_ltp": state["pe_ltp"],
            "ce_poc": state["ce_poc"], "pe_poc": state["pe_poc"], "str_tloc": state["str_tloc"],
            "ce_dom_full": ce_dom_full, "pe_dom_full": pe_dom_full,
            "ce_panel": ce_dex_15m, "pe_panel": pe_dex_15m,
            "dex": state["dex_summary"], "pa": state["pa"],
            "chart": state.get("chart_data", []),
            "chain_rows": state["chain_rows"], "power_history": state["power_history"],
            "market_trend": state["market_trend"],
        })
HTML_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>eMpower · Frozen Unified OptionStar Terminal</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family:'Segoe UI',Inter,Arial,sans-serif; background:#0b0f17; color:#f1f5f9; }
  @keyframes blinkPulse {
    0%, 100% { background:#facc15 !important; color:#000 !important; box-shadow:0 0 10px #facc15; }
    50%      { background:#fef08a !important; color:#000 !important; box-shadow:none; }
  }
  .blink-hit { animation: blinkPulse 0.75s infinite; font-weight:900 !important; border-radius:4px; padding:1px 4px; }

  .os-ribbon { display:grid; grid-template-columns:1fr 1fr 1.1fr 1.1fr 1.1fr 1.1fr 1.3fr; gap:8px; padding:8px 12px; background:#111827; border-bottom:1px solid #1f2937; }
  .os-card { background:#1e293b; border:1px solid #334155; border-radius:6px; padding:6px 8px; text-align:center; display:flex; flex-direction:column; justify-content:center; }
  .os-lbl { font-size:10px; font-weight:800; color:#94a3b8; text-transform:uppercase; }
  .os-big { font-size:20px; font-weight:900; margin-top:2px; }
  .os-pill-bar { height:18px; border-radius:4px; margin-top:4px; font-size:11px; font-weight:900; color:#fff; display:flex; align-items:center; justify-content:center; }
  .os-trend-pill { padding:4px 6px; border-radius:4px; font-size:12px; font-weight:900; color:#fff; margin-top:3px; }
  .os-dots-line { display:flex; justify-content:space-between; font-size:11px; font-weight:800; margin-top:3px; padding:2px 4px; border:1px solid #334155; border-radius:3px; }

  .topbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; background:#0f172a; border-bottom:1px solid #1e293b; padding:6px 12px; gap:6px; }
  .brand { display:flex; align-items:center; gap:8px; font-weight:900; font-size:15px; color:#38bdf8; }
  .spot-pill { background:#facc15; color:#000; padding:3px 9px; border-radius:5px; font-weight:900; font-size:12px; }
  .controls { display:flex; flex-wrap:wrap; align-items:center; gap:5px; }
  input, select, button { background:#1e293b; color:#f8fafc; border:1px solid #334155; padding:5px 8px; border-radius:5px; font-size:12px; font-weight:700; cursor:pointer; }
  .btn-go { background:#10b981; color:#000; border:none; font-weight:900; }
  .btn-rst { background:#ef4444; color:#fff; border:none; font-weight:800; }
  .btn-tok { background:#3b82f6; color:#fff; text-decoration:none; padding:5px 8px; border-radius:5px; font-size:12px; font-weight:800; }
  .live-tag { background:#1d4ed8; color:#fff; padding:4px 8px; border-radius:5px; font-weight:800; font-size:11px; }

  /* Compact 3-Card Price Action + Blinking VWAP Strip (No Duplicate Alert Clutter) */
  .pa-bar { display:grid; grid-template-columns:1.4fr 1.1fr 1.1fr; gap:8px; padding:6px 12px; }
  .pa-card { background:#111827; border:1px solid #1e293b; border-radius:6px; padding:6px 10px; }
  .pa-main { font-size:13px; font-weight:900; margin-top:2px; }
  .os-workspace { display:grid; grid-template-columns:minmax(0, 1.1fr) minmax(0, 1fr); gap:10px; padding:0 12px 10px; }
  .chart-wrap { min-width:0; background:#111827; border:1px solid #1f2937; border-radius:8px; padding:8px; display:flex; flex-direction:column; justify-content:space-between; }
  .chart-wrap.popped { position:fixed; inset:10px; z-index:9999; box-shadow:0 0 40px #000000cc; border:2px solid #3b82f6; }
  .chart-wrap.popped #paChart { height: calc(100vh - 135px) !important; }
  .dom-float-grid { display:grid; grid-template-columns:repeat(4, 1fr); gap:6px; margin-top:8px; }
  .dom-box-item { padding:5px 6px; border-radius:5px; font-size:11px; font-weight:900; text-align:center; color:#fff; }

  .dex-grid { min-width:0; display:grid; grid-template-columns:minmax(0, 1fr) minmax(0, 1fr); gap:8px; }
  .dex-panel { background:#0b0f17; border:1px solid #1f2937; border-radius:8px; display:flex; flex-direction:column; overflow:hidden; color:#f8fafc; }
  .dex-top { padding:7px 9px; background:#161e2e; border-bottom:1px solid #1f2937; }
  .dex-title-row { display:flex; justify-content:space-between; font-size:12px; font-weight:900; }
  .dex-meta { display:flex; justify-content:space-between; font-size:10px; color:#94a3b8; margin-top:2px; font-weight:700; }
  .trap-banner { margin-top:4px; padding:4px 7px; border-radius:4px; font-size:10px; font-weight:800; background:#1e293b; display:flex; justify-content:space-between; }

  .ladder-box { padding:3px 5px; }
  .l-row { display:grid; grid-template-columns:1fr 62px 1fr 56px; align-items:center; height:24px; border-bottom:1px solid #1e293b44; gap:3px; }
  .l-left { display:flex; justify-content:flex-end; align-items:center; height:16px; background:#1e293b55; border-radius:3px 0 0 3px; position:relative; }
  .l-right { display:flex; justify-content:flex-start; align-items:center; height:16px; background:#1e293b55; border-radius:0 3px 3px 0; position:relative; }
  .bar-neg { background:#ef4444; height:100%; border-radius:3px 0 0 3px; }
  .bar-pos { background:#10b981; height:100%; border-radius:0 3px 3px 0; }
  .l-px { text-align:center; font-size:12px; font-weight:900; color:#f8fafc; background:#1e293b; border-radius:3px; padding:1px 0; }
  .l-val { text-align:right; font-size:10px; font-weight:800; }
  .tag-buy { position:absolute; left:3px; background:#059669ee; color:#fff; font-size:9px; font-weight:900; padding:1px 4px; border-radius:3px; white-space:nowrap; z-index:2; }
  .tag-sell { position:absolute; right:3px; background:#dc2626ee; color:#fff; font-size:9px; font-weight:900; padding:1px 4px; border-radius:3px; white-space:nowrap; z-index:2; }
  .row-ltp { background:#facc15 !important; color:#000 !important; border-radius:4px; }
  .row-ltp .l-px { background:#facc15 !important; color:#000 !important; }
  .row-trap { background:#7f1d1d55; border:1px dashed #ef4444; }

  .dex-foot { padding:6px 8px; background:#161e2e; border-top:1px solid #1f2937; }
  .stop-bar { font-size:11px; font-weight:900; padding:4px 6px; border-radius:4px; text-align:center; margin-bottom:5px; }
  .tf-row { display:grid; grid-template-columns:repeat(6, 1fr); gap:3px; text-align:center; }
  .tf-pill { padding:3px 1px; border-radius:4px; font-size:9px; font-weight:800; }

  .pwr-section { padding:0 12px 16px; display:flex; flex-direction:column; gap:10px; }
  .tbl-card { background:#111827; border:1px solid #1f2937; border-radius:8px; overflow-x:auto; }
  .tbl-hdr { display:flex; justify-content:space-between; align-items:center; padding:7px 12px; background:#1e293b; font-size:13px; font-weight:800; }
  table.emp-tbl { width:100%; border-collapse:collapse; font-size:12px; text-align:center; }
  table.emp-tbl th { background:#312e81; color:#fff; padding:6px 5px; font-weight:800; border:1px solid #1f2937; }
  table.emp-tbl td { padding:5px; border:1px solid #1f2937; font-weight:700; }
  .sl-bull { background:#065f46; color:#ecfdf5; }
  .sl-bear { background:#991b1b; color:#fef2f2; }
  .badge-pwr-bull { background:#16a34a; color:#fff; padding:3px 8px; border-radius:4px; font-weight:900; display:inline-block; }
  .badge-pwr-bear { background:#dc2626; color:#fff; padding:3px 8px; border-radius:4px; font-weight:900; display:inline-block; }

  body.light { background:#f1f5f9; color:#0f172a; }
  body.light .os-ribbon { background:#ffffff; border-bottom:1px solid #cbd5e1; }
  body.light .os-card { background:#ffffff; border:1px solid #cbd5e1; color:#0f172a; }
  body.light .os-dots-line { border-color:#cbd5e1; background:#f8fafc; }
  body.light .topbar { background:#f8fafc; border-bottom:1px solid #cbd5e1; }
  body.light .brand { color:#1d4ed8; }
  body.light input, body.light select, body.light button { background:#ffffff; color:#0f172a; border:1px solid #cbd5e1; }
  body.light .pa-card, body.light .chart-wrap, body.light .tbl-card { background:#ffffff; border:1px solid #cbd5e1; color:#0f172a; }
  body.light .tbl-hdr { background:#e2e8f0; color:#0f172a; }
  body.light table.emp-tbl td { border:1px solid #cbd5e1; color:#0f172a; }
  body.light table.emp-tbl td.sl-bull { color:#ecfdf5; }
  body.light table.emp-tbl td.sl-bear { color:#fef2f2; }

  @media (max-width: 1024px) {
    .os-ribbon { grid-template-columns:repeat(2, 1fr); }
    .pa-bar, .os-workspace, .dex-grid { grid-template-columns:1fr; }
    .dom-float-grid { grid-template-columns:1fr 1fr; }
  }
</style>
</head>
<body class="light">
<div class="os-ribbon">
  <div class="os-card">
    <div class="os-lbl">Call Last Close</div>
    <div class="os-big" id="ceLtpTop">0.00</div>
    <div class="os-pill-bar" style="background:#16a34a;">CALL</div>
  </div>
  <div class="os-card">
    <div class="os-lbl">Put Last Close</div>
    <div class="os-big" id="peLtpTop">0.00</div>
    <div class="os-pill-bar" style="background:#dc2626;">PUT</div>
  </div>
  <div class="os-card" style="border:2px solid #22c55e;">
    <div class="os-lbl">CALL POC</div>
    <div class="os-big" style="color:#16a34a;" id="cePocVal">0.00</div>
  </div>
  <div class="os-card" style="border:2px solid #ef4444;">
    <div class="os-lbl">PUT POC</div>
    <div class="os-big" style="color:#dc2626;" id="pePocVal">0.00</div>
  </div>
  <div class="os-card" style="border:2px solid #eab308;">
    <div class="os-lbl">STRADDLE TLOC</div>
    <div class="os-big" style="color:#ca8a04;" id="tlocVal">0.00</div>
  </div>
  <div class="os-card">
    <div class="os-lbl">FLOW &amp; DSTR</div>
    <div class="os-trend-pill" id="dexResVal" style="background:#334155;">WAITING</div>
    <div style="font-size:11px;font-weight:800;margin-top:4px;" id="dstrTopTxt">DSTR: 0.0</div>
  </div>
  <div class="os-card">
    <div class="os-lbl">Market Trend</div>
    <div class="os-trend-pill" id="mktTrendBadge" style="background:#dc2626;">🐻📉 BEARISH</div>
    <div class="os-dots-line"><span>CE:</span><span id="ceDotsRow"></span><span id="ceCntTxt">(0G/0R)</span></div>
    <div class="os-dots-line"><span>PE:</span><span id="peDotsRow"></span><span id="peCntTxt">(0G/0R)</span></div>
  </div>
</div>

<div class="topbar">
  <div class="brand">
    <span>⚡ eMpower</span>
    <span class="spot-pill" id="spotTxt">NIFTY 0.00</span>
    <span id="atmTxt" style="color:#64748b;font-size:12px;">ATM: 0</span>
  </div>
  <div class="controls">
    <a class="btn-tok" href="https://dhan.co" target="_blank">Get Dhan Token ↗</a>
    <input id="tokIn" type="password" placeholder="Paste Dhan Token..." style="width:135px;">
    <button class="btn-go" onclick="saveToken()">Connect</button>
    <button class="btn-rst" onclick="resetSession()" title="Auto-resets daily at 09:12 AM IST">Reset</button>
    <button id="themeBtn" onclick="toggleTheme()">🌙 Dark</button>
    <select id="idxSel" onchange="pushCfg()"><option value="NIFTY">NIFTY</option><option value="SENSEX">SENSEX</option></select>
    <select id="expSel" onchange="pushCfg()"></select>
    <select id="stSel" onchange="pushCfg()"></select>
    <select id="winSel"><option value="15m" selected>15m DEX</option><option value="5m">5m DEX</option><option value="2m">2m DEX</option><option value="30m">30m DEX</option><option value="60m">60m DEX</option><option value="day">Day DEX</option></select>
    <input id="dtIn" type="date" onchange="pushCfg()" title="Leave blank for Live Market">
    <span class="live-tag" id="updTxt">OFFLINE</span>
  </div>
</div>
<div class="pa-bar">
  <div class="pa-card" id="paStatusCard" style="background:#334155;color:#fff;">
    <div class="os-lbl" style="color:#e2e8f0;">PRICE ACTION SIGNAL (OPENTIME MASTER)</div>
    <div class="pa-main" id="paStatusTxt">⏸ WAIT · NO TRADE</div>
    <div style="font-size:11px;margin-top:2px;font-weight:700;" id="paTradeSub">Entry: -- | Swing SL: --</div>
  </div>
  <div class="pa-card">
    <div class="os-lbl">FUTURES S/R &amp; TREND SCALPER</div>
    <div class="pa-main" id="paSrTxt">RES: 0 | SUP: 0</div>
    <div style="font-size:11px;color:#0284c7;font-weight:800;margin-top:2px;" id="paTsTxt">CE TS: 0 | PE TS: 0</div>
  </div>
  <div class="pa-card">
    <div class="os-lbl">INTRADAY VWAP LEVELS (BLINKS ON TOUCH)</div>
    <div class="pa-main" style="color:#10b981;" id="paCeVw">CE VWAP: ₹0.00</div>
    <div class="pa-main" style="color:#ef4444;" id="paPeVw">PE VWAP: ₹0.00</div>
  </div>
</div>

<div class="os-workspace">
  <div class="chart-wrap" id="chartCardWrap">
    <div>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;flex-wrap:wrap;gap:6px;">
        <span style="font-weight:900;font-size:13px;">📈 Live CALL (CE) vs PUT (PE) Chart</span>
        <div style="display:flex;align-items:center;gap:8px;font-size:11px;font-weight:800;">
          <label><input type="checkbox" id="chkPoc" checked> POC/DOM/DEX</label>
          <label><input type="checkbox" id="chkStr"> Straddle</label>
          <label><input type="checkbox" id="chkVw"> VWAP</label>
          <button id="popBtn" onclick="togglePopChart()" style="padding:2px 7px;font-size:11px;background:#2563eb;color:#fff;border:none;">⛶ Pop Out</button>
        </div>
      </div>
      <div id="chartScrollWrap" style="width:100%;overflow-x:auto;border:1px solid #cbd5e144;border-radius:4px;">
        <canvas id="paChart" style="height:285px;display:block;"></canvas>
      </div>
    </div>
    <div class="dom-float-grid">
      <div class="dom-box-item" style="background:#059669;" id="ceAddCell">CE ADD 0.00</div>
      <div class="dom-box-item" style="background:#d97706;color:#000;" id="ceCutCell">CE CUT 0.00</div>
      <div class="dom-box-item" style="background:#dc2626;" id="peAddCell">PE ADD 0.00</div>
      <div class="dom-box-item" style="background:#d97706;color:#000;" id="peCutCell">PE CUT 0.00</div>
    </div>
  </div>

  <div class="dex-grid">
    <div class="dex-panel" id="ceBox"></div>
    <div class="dex-panel" id="peBox"></div>
  </div>
</div>

<div class="pwr-section">
  <div class="tbl-card">
    <div class="tbl-hdr"><span>📊 5-Strike Option Chain &amp; Sellers SL</span><span style="font-size:11px;color:#64748b;">Auto-Reset Daily @ 09:12 AM IST</span></div>
    <table class="emp-tbl">
      <thead><tr><th>Strike</th><th>CE Symbol</th><th>CE SELLERS SL</th><th>CE Trend</th><th>PE Symbol</th><th>PE SELLERS SL</th><th>PE Trend</th><th>Meter</th></tr></thead>
      <tbody id="chainBody"></tbody>
    </table>
  </div>

  <div class="tbl-card">
    <div class="tbl-hdr">
      <span>📈 Power History (Last 5 Updates)</span>
      <button class="btn-rst" style="padding:3px 8px;font-size:11px;" onclick="clearPower()">Clear History</button>
    </div>
    <table class="emp-tbl">
      <thead><tr><th>Time</th><th>Call Power (CE)</th><th>CE Change</th><th>Put Power (PE)</th><th>PE Change</th><th>Sentiment</th></tr></thead>
      <tbody id="pwrBody"></tbody>
    </table>
  </div>
</div>
<script>
function togglePopChart(){
  const wrap = document.getElementById('chartCardWrap');
  const btn = document.getElementById('popBtn');
  const isPopped = wrap.classList.toggle('popped');
  btn.innerText = isPopped ? '🗗 Pop In' : '⛶ Pop Out';
  document.getElementById('chartScrollWrap').dataset.scrolled = '';
}
function applyTheme(mode) {
  const isLight = mode !== 'dark';
  document.body.classList.toggle('light', isLight);
  const btn = document.getElementById('themeBtn');
  if (btn) btn.innerText = isLight ? '🌙 Dark' : '☀️ Light';
}
function toggleTheme() {
  const next = document.body.classList.contains('light') ? 'dark' : 'light';
  localStorage.setItem('empower_theme', next);
  applyTheme(next);
}

window.addEventListener('DOMContentLoaded', () => {
  applyTheme(localStorage.getItem('empower_theme') || 'light');
  const saved = localStorage.getItem('empower_dhan_token');
  if (saved) {
    document.getElementById('tokIn').value = saved;
    saveToken();
  }
});

async function saveToken(){
  const t = document.getElementById('tokIn').value.trim();
  if (!t) return;
  localStorage.setItem('empower_dhan_token', t);
  await fetch('/api/token', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token:t})});
}
async function resetSession(){ await fetch('/api/reset', {method:'POST'}); }
async function clearPower(){ await fetch('/api/clear_power', {method:'POST'}); }
async function pushCfg(){
  await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({
    index: document.getElementById('idxSel').value,
    expiry: document.getElementById('expSel').value || "",
    strike: document.getElementById('stSel').value || 0,
    study_date: document.getElementById('dtIn').value
  })});
}
function drawPaChart(d){
  const cvs = document.getElementById('paChart');
  const wrap = document.getElementById('chartScrollWrap');
  if (!cvs || !wrap || !d.chart || d.chart.length < 2) return;
  const isLight = document.body.classList.contains('light');
  const isPopped = document.getElementById('chartCardWrap').classList.contains('popped');
  const dpr = window.devicePixelRatio || 1;
  const pts = d.chart;
  const w = Math.max(wrap.clientWidth, pts.length * 11);
  const h = isPopped ? Math.max(360, window.innerHeight - 140) : 285;
  cvs.style.width = w + 'px';
  cvs.style.height = h + 'px';
  if (cvs.width !== w * dpr || cvs.height !== h * dpr){ cvs.width = w * dpr; cvs.height = h * dpr; }

  const ctx = cvs.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const showLevels = document.getElementById('chkPoc').checked;
  const showStr    = document.getElementById('chkStr').checked;
  const showVw     = document.getElementById('chkVw').checked;
  const blinkOn    = Math.floor(Date.now() / 500) % 2 === 0;
  const tol        = d.index === 'SENSEX' ? 6.0 : 2.0;

  let vals = [];
  pts.forEach(p => {
    vals.push(p.ce, p.pe);
    if (showStr) vals.push(p.str);
    if (showVw) vals.push(p.vwap);
  });
  if (showLevels){
    [d.ce_poc, d.pe_poc, d.ce_dom_full?.add?.px, d.pe_dom_full?.add?.px, d.ce_panel?.trap?.stop_px, d.pe_panel?.trap?.stop_px].forEach(v => {
      if (v && v > 0) vals.push(v);
    });
  }

  const minV = Math.min(...vals) * 0.96;
  const maxV = Math.max(...vals) * 1.04;
  const padL = 12, padR = 76, padT = 22, padB = 24;
  const cw = w - padL - padR, ch = h - padT - padB;
  const toX = i => padL + (i / (pts.length - 1)) * cw;
  const toY = v => padT + (1 - (v - minV) / Math.max(maxV - minV, 0.1)) * ch;

  ctx.strokeStyle = isLight ? '#e2e8f0' : '#1e293b';
  ctx.fillStyle = isLight ? '#475569' : '#94a3b8';
  ctx.font = 'bold 10px Segoe UI, sans-serif';
  ctx.lineWidth = 1;
  for (let g = 0; g <= 4; g++){
    const v = minV + (g / 4) * (maxV - minV);
    const y = toY(v);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillText(v.toFixed(1), w - padR + 5, y + 3);
  }

  for (let i = 0; i < pts.length; i += 10){
    ctx.fillText(pts[i].t, toX(i) - 12, h - 6);
  }

  for (let i = 0; i < pts.length - 1; i++){
    const x1 = toX(i), x2 = toX(i + 1);
    ctx.fillStyle = pts[i].ce >= pts[i].pe ? 'rgba(16,185,129,0.16)' : 'rgba(239,68,68,0.16)';
    ctx.beginPath();
    ctx.moveTo(x1, toY(pts[i].ce)); ctx.lineTo(x2, toY(pts[i+1].ce));
    ctx.lineTo(x2, toY(pts[i+1].pe)); ctx.lineTo(x1, toY(pts[i].pe));
    ctx.closePath(); ctx.fill();
  }

  const drawLine = (key, clr, lw) => {
    ctx.strokeStyle = clr; ctx.lineWidth = lw; ctx.beginPath();
    pts.forEach((p, i) => i === 0 ? ctx.moveTo(toX(i), toY(p[key])) : ctx.lineTo(toX(i), toY(p[key])));
    ctx.stroke();
  };
  drawLine('ce', '#00d291', 2.5);
  drawLine('pe', '#f54150', 2.5);
  if (showStr) drawLine('str', isLight ? '#0f172a' : '#ffffff', 1.5);
  if (showVw)  drawLine('vwap', '#eab308', 1.5);

  // Dotted POC, DOM & DEX Trap Lines (Blinks Gold When CE or PE LTP Touches Level)
  const drawTouchLevel = (val, baseClr, tag, legLtp) => {
    if (!val || val <= 0) return;
    const isHit = Math.abs(legLtp - val) <= tol;
    const clr = (isHit && blinkOn) ? '#facc15' : baseClr;
    const y = toY(val);
    ctx.save(); ctx.setLineDash([4, 3]); ctx.strokeStyle = clr; ctx.lineWidth = isHit ? 2.4 : 1.3;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.restore();
    ctx.fillStyle = clr; ctx.fillRect(w - padR + 2, y - 7, 72, 14);
    ctx.fillStyle = (isHit && blinkOn) ? '#000' : '#fff';
    ctx.fillText(`${tag} ${val.toFixed(1)}`, w - padR + 4, y + 3);
  };

  if (showLevels){
    drawTouchLevel(d.ce_poc, '#059669', 'CE POC', d.ce_ltp);
    drawTouchLevel(d.pe_poc, '#dc2626', 'PE POC', d.pe_ltp);
    drawTouchLevel(d.ce_dom_full?.add?.px, '#0d9488', 'CE DOM', d.ce_ltp);
    drawTouchLevel(d.pe_dom_full?.add?.px, '#e11d48', 'PE DOM', d.pe_ltp);
    drawTouchLevel(d.ce_panel?.trap?.stop_px, '#7c3aed', 'CE DEX', d.ce_ltp);
    drawTouchLevel(d.pe_panel?.trap?.stop_px, '#c026d3', 'PE DEX', d.pe_ltp);
  }

  // Render All Full Signal Pill Labels Directly on Chart
  const idxByTime = {};
  pts.forEach((p, i) => idxByTime[p.t] = i);
  ctx.font = 'bold 10px Segoe UI, sans-serif';
  (d.pa && d.pa.signals ? d.pa.signals : []).forEach((s, sIdx) => {
    const i = idxByTime[s.t];
    if (i === undefined) return;
    const isPut = s.txt.includes('PUT');
    const isExit = s.txt.includes('EXIT');
    const baseY = toY(isPut ? pts[i].pe : pts[i].ce);
    const x = toX(i);
    const labelTxt = `${s.t} · ${s.txt}`;
    const tw = ctx.measureText(labelTxt).width + 10;
    const boxY = isExit ? Math.max(4, baseY - 22 - (sIdx % 2) * 16) : Math.min(h - 38, baseY + 8 + (sIdx % 2) * 16);

    ctx.fillStyle = s.clr;
    ctx.beginPath(); ctx.arc(x, baseY, 4, 0, Math.PI * 2); ctx.fill();
    ctx.fillRect(x - tw / 2, boxY, tw, 15);
    ctx.fillStyle = (s.clr === '#eab308' || s.clr === '#10b981') ? '#000' : '#fff';
    ctx.fillText(labelTxt, x - tw / 2 + 5, boxY + 11);
  });
  const nearRight = (wrap.scrollWidth - wrap.clientWidth - wrap.scrollLeft) < 140;
  if (!wrap.dataset.scrolled || nearRight){
    wrap.scrollLeft = wrap.scrollWidth;
    wrap.dataset.scrolled = '1';
  }
}
function renderDexCol(elId, title, accent, p){
  const el = document.getElementById(elId);
  if (!p) return;
  const rowsHtml = (p.rows || []).map(r => {
    const isHit = r.is_ltp && (r.is_trap || r.is_add || r.is_cut);
    let cls = 'l-row';
    if (isHit) cls += ' row-ltp blink-hit';
    else if (r.is_ltp) cls += ' row-ltp';
    else if (r.is_trap) cls += ' row-trap';

    const badge = r.is_add ? `<span class="tag-buy">MAX ${r.txt} ▲</span>` : (r.is_cut ? `<span class="tag-sell">MAX ${r.txt} ▼</span>` : '');
    const rightTag = r.is_trap ? 'TRAP' : (r.is_add ? 'MAX BUY' : (r.is_cut ? 'MAX SELL' : ''));
    const rightClr = r.is_trap ? '#f87171' : (r.is_add ? '#34d399' : '#f87171');

    return `<div class="${cls}" title="${r.tip}">
      <div class="l-left">${r.is_cut ? badge : ''}<div class="bar-neg" style="width:${r.neg_pct}%"></div></div>
      <div class="l-px">${r.px}</div>
      <div class="l-right"><div class="bar-pos" style="width:${r.pos_pct}%"></div>${r.is_add ? badge : ''}</div>
      <div class="l-val" style="color:${rightClr};">${rightTag}</div>
    </div>`;
  }).join('');

  const tfs = ['2m','5m','15m','30m','60m','day'].map(k => {
    const valStr = (p.tf_nets||{})[k] || '+0';
    const isNeg = valStr.startsWith('-');
    const isZero = valStr === '+0' || valStr === '0';
    const bg = isZero ? '#334155' : (isNeg ? '#991b1b' : '#065f46');
    const clr = isZero ? '#cbd5e1' : '#ffffff';
    return `<div class="tf-pill" style="background:${bg};color:${clr};">${k.toUpperCase()}: ${valStr}</div>`;
  }).join('');

  const trapHit = (p.rows || []).some(r => r.is_ltp && r.is_trap);
  const stopBg = p.trap.clr === '#10b981' ? '#065f46' : '#7f1d1d';

  el.innerHTML = `
    <div class="dex-top">
      <div class="dex-title-row">
        <span style="color:${accent};">${title}</span>
        <span>Net <b style="color:${p.net_txt.startsWith('-')?'#f87171':'#34d399'};">${p.net_txt}</b></span>
      </div>
      <div class="dex-meta">
        <span>Buy ${p.buy_txt} / Sell ${p.sell_txt}</span>
        <span style="color:#34d399;">▲ ${p.add.qty} · ▼ ${p.cut.qty}</span>
      </div>
      <div class="trap-banner ${trapHit ? 'blink-hit' : ''}" style="color:${p.trap.clr};border-left:3px solid ${p.trap.clr};">
        <span>${p.trap.status}</span><span>Vol: ${p.trap.vol_txt}</span>
      </div>
    </div>
    <div class="ladder-box">${rowsHtml}</div>
    <div class="dex-foot">
      <div class="stop-bar" style="background:${stopBg};color:#fff;">${p.trap.stop_note}</div>
      <div class="tf-row">${tfs}</div>
    </div>`;
}

async function poll(){
  try {
    const win = document.getElementById('winSel').value;
    const r = await fetch('/api/state?win=' + win);
    const d = await r.json();
    document.getElementById('spotTxt').innerText = `${d.index} ${d.spot.toFixed(2)}`;
    document.getElementById('atmTxt').innerText = `ATM ${d.atm} · Sel ${d.selected_strike}`;
    document.getElementById('updTxt').innerText = d.last_update;
    document.getElementById('ceLtpTop').innerText = d.ce_ltp.toFixed(2);
    document.getElementById('peLtpTop').innerText = d.pe_ltp.toFixed(2);
    document.getElementById('cePocVal').innerText = d.ce_poc.toFixed(2);
    document.getElementById('pePocVal').innerText = d.pe_poc.toFixed(2);
    document.getElementById('tlocVal').innerText = d.str_tloc.toFixed(2);

    document.getElementById('ceAddCell').innerText = `CE ADD ${d.ce_dom_full.add.px.toFixed(2)} (${d.ce_dom_full.add.qty})`;
    document.getElementById('ceCutCell').innerText = `CE CUT ${d.ce_dom_full.cut.px.toFixed(2)} (${d.ce_dom_full.cut.qty})`;
    document.getElementById('peAddCell').innerText = `PE ADD ${d.pe_dom_full.add.px.toFixed(2)} (${d.pe_dom_full.add.qty})`;
    document.getElementById('peCutCell').innerText = `PE CUT ${d.pe_dom_full.cut.px.toFixed(2)} (${d.pe_dom_full.cut.qty})`;
    document.getElementById('dexResVal').innerText = d.dex.result;
    document.getElementById('dexResVal').style.background = d.dex.clr || '#334155';

    if (d.pa){
      document.getElementById('paStatusCard').style.background = d.pa.status_bg || '#334155';
      document.getElementById('paStatusTxt').innerText = d.pa.status;
      document.getElementById('paTradeSub').innerText = d.pa.active_dir !== 0
        ? `${d.pa.entry_time} · ${d.pa.side} @ ₹${d.pa.entry_px} | Swing SL: ₹${d.pa.sl_px}`
        : `Watching for Green Candle + TS Breakout`;
      document.getElementById('paSrTxt').innerText = `RES: ${d.pa.res} ${d.pa.near_res?'🚨':''} · SUP: ${d.pa.sup} ${d.pa.near_sup?'🚨':''}`;
      document.getElementById('paTsTxt').innerText = `CE TS: ${d.pa.ce_ts} | PE TS: ${d.pa.pe_ts}`;
      document.getElementById('dstrTopTxt').innerText = `DSTR: ${d.pa.dstr}`;

      // VWAP Box with ▲/▼ Arrow + Blinking Highlight When LTP Approaches VWAP
      const vwTol = d.index === 'SENSEX' ? 6.0 : 2.0;
      const ceEl = document.getElementById('paCeVw');
      const peEl = document.getElementById('paPeVw');
      const ceAbove = d.ce_ltp >= d.pa.ce_vwap;
      const peAbove = d.pe_ltp >= d.pa.pe_vwap;
      const ceNearVw = d.pa.ce_vwap > 0 && Math.abs(d.ce_ltp - d.pa.ce_vwap) <= vwTol;
      const peNearVw = d.pa.pe_vwap > 0 && Math.abs(d.pe_ltp - d.pa.pe_vwap) <= vwTol;

      ceEl.innerText = `CE VWAP: ₹${d.pa.ce_vwap.toFixed(2)} ${ceAbove ? '▲ (LTP Above)' : '▼ (LTP Below)'}`;
      ceEl.style.color = ceAbove ? '#10b981' : '#ef4444';
      ceEl.className = ceNearVw ? 'pa-main blink-hit' : 'pa-main';

      peEl.innerText = `PE VWAP: ₹${d.pa.pe_vwap.toFixed(2)} ${peAbove ? '▲ (LTP Above)' : '▼ (LTP Below)'}`;
      peEl.style.color = peAbove ? '#10b981' : '#ef4444';
      peEl.className = peNearVw ? 'pa-main blink-hit' : 'pa-main';
    }
    drawPaChart(d);
       const expSel = document.getElementById('expSel');
    if (d.expiries && d.expiries.length){
      const curExps = Array.from(expSel.options).map(o => o.value).join(',');
      if (curExps !== d.expiries.join(',')){
        expSel.innerHTML = d.expiries.map(e => `<option value="${e}">${e}</option>`).join('');
      }
      if (d.selected_exp) expSel.value = d.selected_exp;
    }
    const stSel = document.getElementById('stSel');
    if (d.strikes && d.strikes.length){
      const curSts = Array.from(stSel.options).map(o => o.value).join(',');
      if (curSts !== d.strikes.join(',')){
        stSel.innerHTML = d.strikes.map(s => `<option value="${s}">${s}</option>`).join('');
      }
      if (d.selected_strike) stSel.value = String(d.selected_strike);
    }

    renderDexCol('ceBox', `DEX Profile · ${d.selected_strike} CE`, '#10b981', d.ce_panel);
    renderDexCol('peBox', `DEX Profile · ${d.selected_strike} PE`, '#ef4444', d.pe_panel);

    if (d.market_trend){
      const mt = d.market_trend;
      const mb = document.getElementById('mktTrendBadge');
      mb.innerText = mt.label;
      mb.style.background = mt.is_bearish ? '#dc2626' : '#16a34a';
      const mkDots = arr => (arr || []).map(v => v ? '<span style="color:#22c55e;">●</span>' : '<span style="color:#ef4444;">●</span>').join('');
      document.getElementById('ceDotsRow').innerHTML = mkDots(mt.ce_dots);
      document.getElementById('peDotsRow').innerHTML = mkDots(mt.pe_dots);
      document.getElementById('ceCntTxt').innerText = mt.ce_cnt;
      document.getElementById('peCntTxt').innerText = mt.pe_cnt;
    }

    document.getElementById('chainBody').innerHTML = (d.chain_rows || []).map(r => `
      <tr>
        <td><b>${r.strike}</b></td>
        <td>${r.ce_sym}</td>
        <td class="${r.ce_bull?'sl-bull':'sl-bear'}">${r.ce_sl}</td>
        <td>${r.ce_bull?'<span style="color:#22c55e;">●●●</span>':'<span style="color:#ef4444;">●●●</span>'}</td>
        <td>${r.pe_sym}</td>
        <td class="${r.pe_bull?'sl-bull':'sl-bear'}">${r.pe_sl}</td>
        <td>${r.pe_bull?'<span style="color:#22c55e;">●●●</span>':'<span style="color:#ef4444;">●●●</span>'}</td>
        <td>${r.meter}</td>
      </tr>
    `).join('');

    document.getElementById('pwrBody').innerHTML = (d.power_history || []).map((h, idx) => `
      <tr>
        <td><b>${h.time}</b> ${idx===0?'<span style="background:#ef4444;color:#fff;font-size:9px;padding:1px 4px;border-radius:3px;">Latest</span>':''}</td>
        <td><span class="${h.ce_pos?'badge-pwr-bull':'badge-pwr-bear'}">${h.ce_txt}</span></td>
        <td><div>${h.ce_chg}</div><div style="color:${h.ce_dot||'#94a3b8'};font-size:13px;">●</div></td>
        <td><span class="${h.pe_red?'badge-pwr-bear':'badge-pwr-bull'}">${h.pe_txt}</span></td>
        <td><div>${h.pe_chg}</div><div style="color:${h.pe_dot||'#94a3b8'};font-size:13px;">●</div></td>
        <td><span class="${h.sent_bull?'badge-pwr-bull':'badge-pwr-bear'}">${h.sent}</span></td>
      </tr>
    `).join('');

  } catch(e){}
}
setInterval(poll, 1000);
</script>
</body>
</html>"""

threading.Thread(target=poll_worker, daemon=True).start()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
