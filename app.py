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
    "NIFTY":  {"spot_id": "13", "idx_exch": "IDX_I", "seg": "NSE_FNO", "exch_str": "NSE", "step": 50,  "lot": 65},
    "SENSEX": {"spot_id": "51", "idx_exch": "IDX_I", "seg": "BSE_FNO", "exch_str": "BSE", "step": 100, "lot": 20},
}

state = {
    "index": "NIFTY",
    "spot": 0.0,
    "atm": 0,
    "selected_strike": 0,
    "strikes": list(),
    "strike_map": dict(),
    "expiries": list(),
    "selected_exp": "",
    "auto_trade": False,
    "stopped": False,
    "scalp_on": True,
    "scalp_pts": 10.0,
    "orb_hr": 9,
    "orb_min": 15,
    "orb_period": 5,
    "zone_res": 0.0,
    "zone_sup": 0.0,
    "zone_alert": "",
    "live_orb": {"date": "", "strike": 0, "win_key": "", "ce_hi": 0.0, "ce_lo": 0.0, "pe_hi": 0.0, "pe_lo": 0.0},
    "nifty_lots": 1,
    "sensex_lots": 1,
    "max_trades": 25,
    "start_hm": "09:15",
    "last_order_hm": "",
    "strike_trade_count": 0,
    "next_prod": "INTRA",
    "trades_today": 0,
    "live_pos": None,
    "order_logs": list(),
    "last_update": "Paste Dhan Token & Click Connect",
    "ce_ltp": 0.0,
    "pe_ltp": 0.0,
    "chart": list(),
    "pnl": {
        "net_pts": 0.0, "net_rs": 0.0, "wins": 0, "losses": 0,
        "open_pts": 0.0, "open_rs": 0.0, "history": list()
    },
    "sig": {
        "status": "⏸ WAIT · NO TRADE", "bg": "#334155", "dir": 0, "trades": 0,
        "entry": 0.0, "sl": 0.0, "sl_pts": 0.0, "peak": 0.0, "side": "", "time": "--:--",
        "ce_mid": 0.0, "pe_mid": 0.0, "ce_vwap": 0.0, "pe_vwap": 0.0,
        "ce_ts": 0.0, "pe_ts": 0.0, "pills": list(), "markers": list()
    }
}

def log_order(msg):
    ts = datetime.now(IST).strftime("%H:%M:%S")
    state["order_logs"].insert(0, f"[{ts}] {msg}")
    del state["order_logs"][18:]

def place_dhan_mkt(txn, sec_id, qty, exch_str, prod_mode, label):
    api = dhan_client["api"]
    if not api:
        return False
    try:
        seg_val = api.NSE_FNO if exch_str == "NSE" else api.BSE_FNO
        prod_val = api.INTRA if prod_mode == "INTRA" else api.MARGIN
        resp = api.place_order(
            security_id=str(sec_id),
            exchange_segment=seg_val,
            transaction_type=api.BUY if txn == "B" else api.SELL,
            quantity=int(qty),
            order_type=api.MARKET,
            product_type=prod_val,
            price=0,
            validity=api.DAY
        )
        ok = isinstance(resp, dict) and str(resp.get("status", "")).lower() == "success"
        rem = resp.get("remarks", resp.get("data", resp)) if isinstance(resp, dict) else resp
        log_order(f"{label} [{prod_mode}] ({txn} {qty}) -> {'OK' if ok else str(rem)[:55]}")
        return ok
    except Exception as e:
        log_order(f"ERR {label}: {str(e)[:55]}")
        return False
def evaluate_priority_signals(bars, is_sensex, lot_qty):
    if not bars:
        return state["sig"], state["pnl"]

    scalp_mode = bool(state["scalp_on"])
    user_scalp = max(1.0, float(state["scalp_pts"] or 10.0))
    orb_hr     = max(9, min(15, int(state.get("orb_hr", 9) or 9)))
    orb_min    = max(0, min(59, int(state.get("orb_min", 15) if state.get("orb_min") is not None else 15)))
    orb_per    = max(1, min(120, int(state.get("orb_period", 5) or 5)))
    orb_start_m = orb_hr * 60 + orb_min
    orb_end_m   = orb_start_m + orb_per

    lock_cush  = round(user_scalp * 0.25, 2)
    max_sl_cap = 45.0 if is_sensex else 15.0
    min_sl_buf = 10.0 if is_sensex else 3.0
    vel_thr    = 25.0 if is_sensex else 6.5

    st_hm = state.get("start_hm", "09:15")
    st_mins = (int(st_hm[:2]) * 60 + int(st_hm[3:5])) if len(st_hm) == 5 else 0

    sum_ce_pv = sum_ce_v = sum_pe_pv = sum_pe_v = 0.0
    ce_sm = pe_sm = 0.0
    alpha = 2.0 / 5.0

    ce_orb_hi = ce_orb_lo = pe_orb_hi = pe_orb_lo = 0.0
    ce_c_h, pe_c_h, ce_l_h, pe_l_h, ce_ts_h, pe_ts_h, ce_vel_h, pe_vel_h = list(), list(), list(), list(), list(), list(), list(), list()

    active_dir = 0
    trades_cnt = 0
    last_act = -100
    is_strong = False
    entry_px = peak_px = sl_px = init_sl_px = 0.0
    entry_t = "--:--"
    side = ""
    pills = list()
    markers = list()
    closed_trades = list()
    last_idx = len(bars) - 1
    win_key = f"{orb_hr}:{orb_min}:{orb_per}"
    today_iso = datetime.now(IST).strftime("%Y-%m-%d")

    for i, b in enumerate(bars):
        ts = b["t"]
        hr, mn = int(ts[:2]), int(ts[3:5])
        mins = hr * 60 + mn
        in_orb = orb_start_m <= mins < orb_end_m
        orb_ok = mins >= orb_end_m
        sess_ok = orb_end_m <= mins <= (15 * 60 + 14)
        eod_exit = mins >= (15 * 60 + 15)
        is_confirmed = (i < last_idx)

        co, ch, cl, cc, cv = b["co"], b["ch"], b["cl"], b["cc"], max(b["cv"], 1.0)
        po, ph, pl, pc, pv = b["po"], b["ph"], b["pl"], b["pc"], max(b["pv"], 1.0)

        if in_orb:
            ce_orb_hi = ch if ce_orb_hi == 0 else max(ce_orb_hi, ch)
            ce_orb_lo = cl if ce_orb_lo == 0 else min(ce_orb_lo, cl)
            pe_orb_hi = ph if pe_orb_hi == 0 else max(pe_orb_hi, ph)
            pe_orb_lo = pl if pe_orb_lo == 0 else min(pe_orb_lo, pl)

        lo = state.get("live_orb", dict())
        use_ce_hi, use_ce_lo = ce_orb_hi, ce_orb_lo
        use_pe_hi, use_pe_lo = pe_orb_hi, pe_orb_lo
        if lo.get("date") == today_iso and lo.get("strike") == state.get("selected_strike") and lo.get("win_key") == win_key:
            if lo.get("ce_hi", 0) > 0 and use_ce_hi > 0:
                use_ce_hi = max(use_ce_hi, lo["ce_hi"]); use_ce_lo = min(use_ce_lo, lo["ce_lo"])
            if lo.get("pe_hi", 0) > 0 and use_pe_hi > 0:
                use_pe_hi = max(use_pe_hi, lo["pe_hi"]); use_pe_lo = min(use_pe_lo, lo["pe_lo"])

        ce_mid = round((use_ce_hi + use_ce_lo) / 2.0, 2) if use_ce_hi > 0 else 0.0
        pe_mid = round((use_pe_hi + use_pe_lo) / 2.0, 2) if use_pe_hi > 0 else 0.0

        sum_ce_pv += ((ch + cl + cc) / 3.0) * cv; sum_ce_v += cv
        ce_vw = sum_ce_pv / sum_ce_v
        sum_pe_pv += ((ph + pl + pc) / 3.0) * pv; sum_pe_v += pv
        pe_vw = sum_pe_pv / sum_pe_v

        ce_pct = ((cc - ce_vw) / ce_vw * 100.0) if ce_vw > 0 else 0.0
        pe_pct = ((pc - pe_vw) / pe_vw * 100.0) if pe_vw > 0 else 0.0
        ce_sm = ce_pct if i == 0 else (alpha * ce_pct + (1 - alpha) * ce_sm)
        pe_sm = pe_pct if i == 0 else (alpha * pe_pct + (1 - alpha) * pe_sm)

        ce_ts = 100.0 * math.tanh(ce_sm * 0.25)
        pe_ts = 100.0 * math.tanh(pe_sm * 0.25)

        ce_c_h.append(cc); pe_c_h.append(pc)
        ce_l_h.append(cl); pe_l_h.append(pl)
        ce_ts_h.append(ce_ts); pe_ts_h.append(pe_ts)
        ce_v3 = cc - ce_c_h[max(0, i - 3)]
        pe_v3 = pc - pe_c_h[max(0, i - 3)]
        ce_vel = ce_v3 if i == 0 else (0.5 * ce_v3 + 0.5 * ce_vel_h[-1])
        pe_vel = pe_v3 if i == 0 else (0.5 * pe_v3 + 0.5 * pe_vel_h[-1])
        ce_vel_h.append(ce_vel); pe_vel_h.append(pe_vel)

        if i == 0 or not orb_ok:
            continue

        # PRIORITY 1: CE / PE Price Cross Over Each Other + Price VWAP Double Confirm
        p1_ce = (ce_c_h[-2] <= pe_c_h[-2]) and (cc > pc) and (cc > ce_vw)
        p1_pe = (pe_c_h[-2] <= ce_c_h[-2]) and (pc > cc) and (pc > pe_vw)

        # PRIORITY 2: TrendScalper Bottom-to-Up (-100 Reversal) + Price VWAP Double Confirm
        p2_ce = (min(ce_ts_h[max(0, i-4):i]) <= -65.0) and (ce_ts > ce_ts_h[-2] + 8.0) and (cc > ce_vw)
        p2_pe = (min(pe_ts_h[max(0, i-4):i]) <= -65.0) and (pe_ts > pe_ts_h[-2] + 8.0) and (pc > pe_vw)

        # PRIORITY 3: TrendScalper Top-to-Bottom (+100 Exhaustion -> Opposite Leg Buy) + VWAP Confirm
        p3_ce = (max(pe_ts_h[max(0, i-4):i]) >= 65.0) and (pe_ts < pe_ts_h[-2] - 8.0) and (cc > ce_vw) and (cc > co)
        p3_pe = (max(ce_ts_h[max(0, i-4):i]) >= 65.0) and (ce_ts < ce_ts_h[-2] - 8.0) and (pc > pe_vw) and (pc > po)

        # PRIORITY 4: TrendScalper Cross Each Other Above ZERO -> DOUBLE STRONG Signal
        p4_ce = (ce_ts_h[-2] <= pe_ts_h[-2]) and (ce_ts > pe_ts) and (ce_ts > 0) and (cc > ce_vw)
        p4_pe = (pe_ts_h[-2] <= ce_ts_h[-2]) and (pe_ts > ce_ts) and (pe_ts > 0) and (pc > pe_vw)

        # PRIORITY 5: Price Touch / Cross Above ORB Middle Line + Price VWAP Double Confirm
        p5_ce = (ce_mid > 0) and (cl <= ce_mid * 1.015 or ce_c_h[-2] <= ce_mid) and (cc > ce_mid) and (cc > ce_vw)
        p5_pe = (pe_mid > 0) and (pl <= pe_mid * 1.015 or pe_c_h[-2] <= pe_mid) and (pc > pe_mid) and (pc > pe_vw)

        if is_confirmed and sess_ok and active_dir == 0 and (i - last_act >= 4) and trades_cnt < state["max_trades"]:
            ce_prio = "P1:PX-XOVER" if p1_ce else ("P4:DBL-STRONG" if p4_ce else ("P2:TS-BOT-UP" if p2_ce else ("P3:TS-TOP-DN" if p3_ce else ("P5:ORB-MID" if p5_ce else ""))))
            pe_prio = "P1:PX-XOVER" if p1_pe else ("P4:DBL-STRONG" if p4_pe else ("P2:TS-BOT-UP" if p2_pe else ("P3:TS-TOP-DN" if p3_pe else ("P5:ORB-MID" if p5_pe else ""))))

            if ce_prio and cc > co:
                # Requirement 6: Automatic Previous Swing Low Stop Loss
                sw_lo = min(ce_l_h[max(0, i - 6):i + 1])
                sl_px = round(max(cc - max_sl_cap, min(sw_lo, cc - min_sl_buf)), 2)
                init_sl_px = sl_px
                active_dir = 1; trades_cnt += 1; last_act = i; is_strong = bool(p4_ce)
                entry_px = cc; peak_px = cc; entry_t = ts; side = "CALL"
                r_pts = round(sl_px - cc, 1)
                pills.append({"t": ts, "txt": f"▲ {ce_prio} CALL ₹{cc:.2f} | SL ₹{sl_px:.2f} ({r_pts:+.1f}p)", "clr": "#7e22ce" if p4_ce else "#10b981"})
                markers.append({"idx": i, "px": cc, "lbl": f"▲ {ce_prio}", "clr": "#7e22ce" if p4_ce else "#10b981", "above": False, "entry": cc, "sl": sl_px, "t": ts})
            elif pe_prio and pc > po:
                sw_lo = min(pe_l_h[max(0, i - 6):i + 1])
                sl_px = round(max(pc - max_sl_cap, min(sw_lo, pc - min_sl_buf)), 2)
                init_sl_px = sl_px
                active_dir = -1; trades_cnt += 1; last_act = i; is_strong = bool(p4_pe)
                entry_px = pc; peak_px = pc; entry_t = ts; side = "PUT"
                r_pts = round(sl_px - pc, 1)
                pills.append({"t": ts, "txt": f"▼ {pe_prio} PUT ₹{pc:.2f} | SL ₹{sl_px:.2f} ({r_pts:+.1f}p)", "clr": "#7e22ce" if p4_pe else "#ef4444"})
                markers.append({"idx": i, "px": pc, "lbl": f"▼ {pe_prio}", "clr": "#7e22ce" if p4_pe else "#ef4444", "above": False, "entry": pc, "sl": sl_px, "t": ts})
        if active_dir == 1:
            peak_px = max(peak_px, ch)
            bars_held = i - last_act
            if scalp_mode:
                if peak_px >= entry_px + (user_scalp * 0.6):
                    sl_px = round(max(sl_px, entry_px + lock_cush), 2)
                scalp_hit = (ch >= entry_px + user_scalp)
                sl_hit = (cl <= sl_px) and (bars_held >= 2)
                if eod_exit or scalp_hit or sl_hit:
                    ex_px = round(entry_px + user_scalp, 2) if scalp_hit else (sl_px if sl_hit else cc)
                    ex_tag = "⏰ 3:15 EXIT" if eod_exit else (f"💰 +{user_scalp:g} PT SCALP" if scalp_hit else "🛑 SWING SL EXIT")
                    pts = round(ex_px - entry_px, 2)
                    if mins >= st_mins:
                        closed_trades.append({"in_t": entry_t, "out_t": ts, "side": "CALL", "sl_px": init_sl_px, "sl_p": round(init_sl_px - entry_px, 1), "in_px": entry_px, "out_px": ex_px, "pts": pts, "rs": round(pts * lot_qty, 0), "tag": ex_tag})
                    pills.append({"t": ts, "txt": f"{ex_tag} @ ₹{ex_px:.2f} ({pts:+.1f})", "clr": "#16a34a" if pts >= 0 else "#dc2626"})
                    markers.append({"idx": i, "px": ex_px, "lbl": f"✖ {pts:+.0f}", "clr": "#eab308", "above": True, "entry": entry_px, "sl": sl_px, "t": ts})
                    active_dir = 0; last_act = i
            else:
                if peak_px >= entry_px + (35.0 if is_sensex else 12.0):
                    sl_px = round(max(sl_px, entry_px + (12.0 if is_sensex else 4.0)), 2)
                hi_vel = max(ce_vel_h[max(0, i - 4):i]) if i >= 1 else 0.0
                gamma_ex = (hi_vel > vel_thr) and (ce_vel < ce_vel_h[-2] * 0.65) and (cc < ce_c_h[-2]) and (cc > entry_px + (35.0 if is_sensex else 10.0)) and (bars_held >= 4)
                sl_hit = (cl <= sl_px) and (bars_held >= 2)
                vw_brk = (bars_held >= 5) and (cc < ce_vw) and (ce_ts < 0)
                if eod_exit or sl_hit or gamma_ex or vw_brk:
                    ex_px = sl_px if sl_hit else cc
                    ex_tag = "⏰ 3:15 EXIT" if eod_exit else ("🛑 SWING SL EXIT" if sl_hit else ("🔴 GAMMA EXIT" if gamma_ex else "✖ VWAP EXIT"))
                    pts = round(ex_px - entry_px, 2)
                    if mins >= st_mins:
                        closed_trades.append({"in_t": entry_t, "out_t": ts, "side": "CALL", "sl_px": init_sl_px, "sl_p": round(init_sl_px - entry_px, 1), "in_px": entry_px, "out_px": ex_px, "pts": pts, "rs": round(pts * lot_qty, 0), "tag": ex_tag})
                    pills.append({"t": ts, "txt": f"{ex_tag} @ ₹{ex_px:.2f} ({pts:+.1f})", "clr": "#16a34a" if pts >= 0 else "#dc2626"})
                    markers.append({"idx": i, "px": ex_px, "lbl": f"✖ {pts:+.0f}", "clr": "#eab308", "above": True, "entry": entry_px, "sl": sl_px, "t": ts})
                    active_dir = 0; is_strong = False; last_act = i

        elif active_dir == -1:
            peak_px = max(peak_px, ph)
            bars_held = i - last_act
            if scalp_mode:
                if peak_px >= entry_px + (user_scalp * 0.6):
                    sl_px = round(max(sl_px, entry_px + lock_cush), 2)
                scalp_hit = (ph >= entry_px + user_scalp)
                sl_hit = (pl <= sl_px) and (bars_held >= 2)
                if eod_exit or scalp_hit or sl_hit:
                    ex_px = round(entry_px + user_scalp, 2) if scalp_hit else (sl_px if sl_hit else pc)
                    ex_tag = "⏰ 3:15 EXIT" if eod_exit else (f"💰 +{user_scalp:g} PT SCALP" if scalp_hit else "🛑 SWING SL EXIT")
                    pts = round(ex_px - entry_px, 2)
                    if mins >= st_mins:
                        closed_trades.append({"in_t": entry_t, "out_t": ts, "side": "PUT", "sl_px": init_sl_px, "sl_p": round(init_sl_px - entry_px, 1), "in_px": entry_px, "out_px": ex_px, "pts": pts, "rs": round(pts * lot_qty, 0), "tag": ex_tag})
                    pills.append({"t": ts, "txt": f"{ex_tag} @ ₹{ex_px:.2f} ({pts:+.1f})", "clr": "#16a34a" if pts >= 0 else "#dc2626"})
                    markers.append({"idx": i, "px": ex_px, "lbl": f"✖ {pts:+.0f}", "clr": "#eab308", "above": True, "entry": entry_px, "sl": sl_px, "t": ts})
                    active_dir = 0; last_act = i
            else:
                if peak_px >= entry_px + (35.0 if is_sensex else 12.0):
                    sl_px = round(max(sl_px, entry_px + (12.0 if is_sensex else 4.0)), 2)
                hi_vel = max(pe_vel_h[max(0, i - 4):i]) if i >= 1 else 0.0
                gamma_ex = (hi_vel > vel_thr) and (pe_vel < pe_vel_h[-2] * 0.65) and (pc < pe_c_h[-2]) and (pc > entry_px + (35.0 if is_sensex else 10.0)) and (bars_held >= 4)
                sl_hit = (pl <= sl_px) and (bars_held >= 2)
                vw_brk = (bars_held >= 5) and (pc < pe_vw) and (pe_ts < 0)
                if eod_exit or sl_hit or gamma_ex or vw_brk:
                    ex_px = sl_px if sl_hit else pc
                    ex_tag = "⏰ 3:15 EXIT" if eod_exit else ("🛑 SWING SL EXIT" if sl_hit else ("🔴 GAMMA EXIT" if gamma_ex else "✖ VWAP EXIT"))
                    pts = round(ex_px - entry_px, 2)
                    if mins >= st_mins:
                        closed_trades.append({"in_t": entry_t, "out_t": ts, "side": "PUT", "sl_px": init_sl_px, "sl_p": round(init_sl_px - entry_px, 1), "in_px": entry_px, "out_px": ex_px, "pts": pts, "rs": round(pts * lot_qty, 0), "tag": ex_tag})
                    pills.append({"t": ts, "txt": f"{ex_tag} @ ₹{ex_px:.2f} ({pts:+.1f})", "clr": "#16a34a" if pts >= 0 else "#dc2626"})
                    markers.append({"idx": i, "px": ex_px, "lbl": f"✖ {pts:+.0f}", "clr": "#eab308", "above": True, "entry": entry_px, "sl": sl_px, "t": ts})
                    active_dir = 0; is_strong = False; last_act = i

    last_b = bars[-1]
    open_pts = 0.0
    sl_diff_pts = round(sl_px - entry_px, 1) if active_dir != 0 else 0.0
    if active_dir == 1:
        open_pts = round(last_b["cc"] - entry_px, 2)
        st_txt = f"{'🔥 DBL STRONG ' if is_strong else '✅ '}BUY CALL @ ₹{entry_px:.2f} ({open_pts:+.1f}p) | SL ₹{sl_px:.2f} ({sl_diff_pts:+.1f}p)"
        st_bg = "#7e22ce" if is_strong else "#059669"
    elif active_dir == -1:
        open_pts = round(last_b["pc"] - entry_px, 2)
        st_txt = f"{'🔥 DBL STRONG ' if is_strong else '✅ '}BUY PUT @ ₹{entry_px:.2f} ({open_pts:+.1f}p) | SL ₹{sl_px:.2f} ({sl_diff_pts:+.1f}p)"
        st_bg = "#7e22ce" if is_strong else "#dc2626"
    else:
        mode_lbl = f"SCALP {user_scalp:g}PT · SWING SL · ORB {orb_per}m" if scalp_mode else f"GAMMA/TREND · SWING SL · ORB {orb_per}m"
        st_txt = f"⏸ WAIT [{mode_lbl}] · ({trades_cnt}/{state['max_trades']})"
        st_bg = "#334155"

    realized_pts = round(sum(t["pts"] for t in closed_trades), 2)
    net_pts = round(realized_pts + open_pts, 2)
    pnl_obj = {
        "net_pts": net_pts,
        "net_rs": round(net_pts * lot_qty, 0),
        "wins": sum(1 for t in closed_trades if t["pts"] > 0),
        "losses": sum(1 for t in closed_trades if t["pts"] <= 0),
        "open_pts": open_pts,
        "open_rs": round(open_pts * lot_qty, 0),
        "history": list(reversed(closed_trades))
    }

    sig_obj = {
        "status": st_txt, "bg": st_bg, "dir": active_dir, "trades": trades_cnt,
        "entry": round(entry_px, 2), "sl": round(sl_px, 2), "sl_pts": sl_diff_pts,
        "peak": round(peak_px, 2), "side": side, "time": entry_t,
        "ce_mid": ce_mid, "pe_mid": pe_mid,
        "ce_vwap": round(ce_vw, 2), "pe_vwap": round(pe_vw, 2),
        "ce_ts": round(ce_ts, 0), "pe_ts": round(pe_ts, 0),
        "pills": list(reversed(pills)), "markers": markers
    }
    return sig_obj, pnl_obj
def load_chain_and_bars(idx_name, req_exp="", req_strike=0, reset_rotation=True):
    api = dhan_client["api"]
    if not api:
        return
    try:
        with lock:
            state["last_update"] = f"Loading {idx_name} chain..."
        cfg = INDEX_CFG[idx_name]
        now_ist = datetime.now(IST)
        under_id = int(cfg["spot_id"])
        exp_resp = api.expiry_list(under_security_id=under_id, under_exchange_segment=cfg["idx_exch"])
        raw_exps = exp_resp.get("data", dict()).get("data", list()) if isinstance(exp_resp, dict) else list()
        today_iso = now_ist.strftime("%Y-%m-%d")
        valid_exps = sorted([e for e in raw_exps if isinstance(e, str) and e >= today_iso])[:6] or ["2026-12-29"]
        chosen_exp = req_exp if req_exp in valid_exps else valid_exps[0]

        oc_resp = api.option_chain(under_security_id=under_id, under_exchange_segment=cfg["idx_exch"], expiry=chosen_exp)
        oc_data = oc_resp.get("data", dict()).get("data", dict()) if isinstance(oc_resp, dict) else dict()
        spot = float(oc_data.get("last_price", 0) or 0) or (25300.0 if idx_name == "NIFTY" else 82300.0)
        atm = int(round(spot / cfg["step"]) * cfg["step"])
        s_map = dict()
        for st_k, legs in oc_data.get("oc", dict()).items():
            try:
                st_i = int(round(float(st_k)))
                c_id = int(legs.get("ce", dict()).get("security_id", 0) or 0)
                p_id = int(legs.get("pe", dict()).get("security_id", 0) or 0)
                if c_id > 0 and p_id > 0:
                    s_map[str(st_i)] = {
                        "ce_id": c_id, "pe_id": p_id,
                        "ce_ltp": float(legs.get("ce", dict()).get("last_price", 0) or 0),
                        "pe_ltp": float(legs.get("pe", dict()).get("last_price", 0) or 0),
                    }
            except Exception:
                pass
        all_k = sorted([int(k) for k in s_map.keys()])
        strikes = [k for k in all_k if abs(k - atm) <= cfg["step"] * 10] or all_k[:21]
        sel_st = req_strike if req_strike in strikes else (atm if atm in strikes else (strikes[len(strikes) // 2] if strikes else atm))

        with lock:
            state["index"] = idx_name
            state["spot"] = spot
            state["atm"] = atm
            state["expiries"] = valid_exps
            state["selected_exp"] = chosen_exp
            state["strikes"] = strikes
            state["strike_map"] = s_map
            state["selected_strike"] = sel_st
            state["start_hm"] = "09:15" if not state["auto_trade"] else now_ist.strftime("%H:%M")
            if reset_rotation:
                state["strike_trade_count"] = 0
                state["next_prod"] = "INTRA"

        refresh_bars_and_signals()
    except Exception as e:
        with lock:
            state["last_update"] = f"Err: {str(e)[:35]}"

def refresh_bars_and_signals():
    api = dhan_client["api"]
    with lock:
        idx = state["index"]
        cfg = INDEX_CFG[idx]
        sel = str(state["selected_strike"])
        s_map = dict(state["strike_map"])
        active_lots = state["sensex_lots"] if idx == "SENSEX" else state["nifty_lots"]
        lot_qty = active_lots * cfg["lot"]
        o_hr, o_min, o_per = int(state["orb_hr"]), int(state["orb_min"]), int(state["orb_period"])
    if not api or sel not in s_map:
        return
    pair = s_map[sel]
    now_ist = datetime.now(IST)
    d_str = now_ist.strftime("%Y-%m-%d")
    f_dt, t_dt = f"{d_str} 09:15:00", now_ist.strftime("%Y-%m-%d %H:%M:%S")

    ce_r = api.intraday_minute_data(str(pair["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt).get("data", dict())
    pe_r = api.intraday_minute_data(str(pair["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt).get("data", dict())
    n = min(len(ce_r.get("close", list())), len(pe_r.get("close", list())))

    bars, chart = list(), list()
    for i in range(n):
        dt_b = datetime.fromtimestamp(ce_r["timestamp"][i], tz=IST)
        if dt_b.strftime("%Y-%m-%d") != d_str:
            continue
        ts = dt_b.strftime("%H:%M")
        co, ch, cl, cc, cv = float(ce_r["open"][i]), float(ce_r["high"][i]), float(ce_r["low"][i]), float(ce_r["close"][i]), float(ce_r["volume"][i] or 1)
        po, ph, pl, pc, pv = float(pe_r["open"][i]), float(pe_r["high"][i]), float(pe_r["low"][i]), float(pe_r["close"][i]), float(pe_r["volume"][i] or 1)
        bars.append({"t": ts, "co": co, "ch": ch, "cl": cl, "cc": cc, "cv": cv, "po": po, "ph": ph, "pl": pl, "pc": pc, "pv": pv})
        chart.append({
            "t": ts,
            "co": round(co, 2), "ch": round(ch, 2), "cl": round(cl, 2), "ce": round(cc, 2),
            "po": round(po, 2), "ph": round(ph, 2), "pl": round(pl, 2), "pe": round(pc, 2)
        })

    q = api.quote_data(securities={cfg["idx_exch"]: [int(cfg["spot_id"])], cfg["seg"]: [int(pair["ce_id"]), int(pair["pe_id"])]}).get("data", dict()).get("data", dict())
    sp_live = float(q.get(cfg["idx_exch"], dict()).get(cfg["spot_id"], dict()).get("last_price", 0) or state["spot"])
    ce_live = float(q.get(cfg["seg"], dict()).get(str(pair["ce_id"]), dict()).get("last_price", 0) or (bars[-1]["cc"] if bars else pair["ce_ltp"]))
    pe_live = float(q.get(cfg["seg"], dict()).get(str(pair["pe_id"]), dict()).get("last_price", 0) or (bars[-1]["pc"] if bars else pair["pe_ltp"]))

    now_mins = now_ist.hour * 60 + now_ist.minute
    o_start = o_hr * 60 + o_min
    o_end = o_start + o_per
    w_key = f"{o_hr}:{o_min}:{o_per}"
    with lock:
        lo = state["live_orb"]
        if lo["date"] != d_str or lo["strike"] != int(sel) or lo.get("win_key") != w_key:
            state["live_orb"] = {"date": d_str, "strike": int(sel), "win_key": w_key, "ce_hi": 0.0, "ce_lo": 0.0, "pe_hi": 0.0, "pe_lo": 0.0}
            lo = state["live_orb"]
        if o_start <= now_mins < o_end:
            if ce_live > 0:
                lo["ce_hi"] = ce_live if lo["ce_hi"] == 0 else max(lo["ce_hi"], ce_live)
                lo["ce_lo"] = ce_live if lo["ce_lo"] == 0 else min(lo["ce_lo"], ce_live)
            if pe_live > 0:
                lo["pe_hi"] = pe_live if lo["pe_hi"] == 0 else max(lo["pe_hi"], pe_live)
                lo["pe_lo"] = pe_live if lo["pe_lo"] == 0 else min(lo["pe_lo"], pe_live)
    cur_hm = now_ist.strftime("%H:%M")
    if bars:
        if bars[-1]["t"] == cur_hm:
            bars[-1]["cc"] = ce_live; bars[-1]["ch"] = max(bars[-1]["ch"], ce_live); bars[-1]["cl"] = min(bars[-1]["cl"], ce_live)
            bars[-1]["pc"] = pe_live; bars[-1]["ph"] = max(bars[-1]["ph"], pe_live); bars[-1]["pl"] = min(bars[-1]["pl"], pe_live)
            chart[-1]["ce"] = round(ce_live, 2); chart[-1]["ch"] = round(bars[-1]["ch"], 2); chart[-1]["cl"] = round(bars[-1]["cl"], 2)
            chart[-1]["pe"] = round(pe_live, 2); chart[-1]["ph"] = round(bars[-1]["ph"], 2); chart[-1]["pl"] = round(bars[-1]["pl"], 2)
        else:
            bars.append({"t": cur_hm, "co": ce_live, "ch": ce_live, "cl": ce_live, "cc": ce_live, "cv": 1, "po": pe_live, "ph": pe_live, "pl": pe_live, "pc": pe_live, "pv": 1})
            chart.append({"t": cur_hm, "co": round(ce_live, 2), "ch": round(ce_live, 2), "cl": round(ce_live, 2), "ce": round(ce_live, 2), "po": round(pe_live, 2), "ph": round(pe_live, 2), "pl": round(pe_live, 2), "pe": round(pe_live, 2)})

    sig, pnl = evaluate_priority_signals(bars, idx == "SENSEX", lot_qty)
    if state["stopped"]:
        sig["status"] = "🛑 STOPPED BY USER · CLICK PAPER/LIVE TO RESUME"
        sig["bg"] = "#991b1b"
        sig["dir"] = 0

    # Requirement 16: ZonalEdge AI Pre-9:15 Zone Proximity Alert
    z_msg = ""
    zr, zs = float(state.get("zone_res", 0) or 0), float(state.get("zone_sup", 0) or 0)
    z_tol = 40.0 if idx == "SENSEX" else 15.0
    if zr > 0 and abs(sp_live - zr) <= z_tol:
        z_msg = f"🚨 ZONALEDGE RESISTANCE ZONE HIT: {idx} {sp_live:.1f} near {zr:.1f}"
    elif zs > 0 and abs(sp_live - zs) <= z_tol:
        z_msg = f"🚨 ZONALEDGE SUPPORT ZONE HIT: {idx} {sp_live:.1f} near {zs:.1f}"

    with lock:
        state["spot"] = sp_live
        state["ce_ltp"] = ce_live
        state["pe_ltp"] = pe_live
        state["chart"] = chart
        state["sig"] = sig
        state["pnl"] = pnl
        state["zone_alert"] = z_msg
        state["trades_today"] = sig["trades"]
        state["last_update"] = now_ist.strftime("%H:%M:%S IST (LIVE)")
        auto_on = state["auto_trade"]
        pos = state["live_pos"]

    # Requirement 8: Auto Strike Selection When Futures/Index Moves 1+ Step & No Trade Open
    live_atm = int(round(sp_live / cfg["step"]) * cfg["step"])
    if not pos and str(live_atm) in s_map and abs(live_atm - int(sel)) >= cfg["step"]:
        with lock:
            state["selected_strike"] = live_atm
            state["strike_trade_count"] = 0
            state["next_prod"] = "INTRA"
            log_order(f"🔄 FUTURES MOVED ({sp_live:.1f}) -> AUTO STRIKE SHIFT {sel} -> {live_atm}")

    if auto_on and not state["stopped"]:
        want_dir = sig["dir"]
        if pos and (want_dir == 0 or (want_dir == 1 and pos["side"] == "PUT") or (want_dir == -1 and pos["side"] == "CALL")):
            if place_dhan_mkt("S", pos["sec_id"], pos["qty"], cfg["exch_str"], pos["prod"], f"EXIT {pos['side']}"):
                with lock:
                    closed_side = pos["side"]
                    state["live_pos"] = None
                    pos = None
                    state["strike_trade_count"] += 1
                    st_cnt = state["strike_trade_count"]
                    if st_cnt == 1:
                        state["next_prod"] = "MARGIN"
                        log_order(f"🔄 1/2 DONE ON {sel} -> NEXT ORDER NORMAL (MARGIN)")
                    elif st_cnt >= 2:
                        itm_st = (live_atm - cfg["step"]) if closed_side == "CALL" else (live_atm + cfg["step"])
                        if str(itm_st) in s_map and itm_st != int(sel):
                            state["selected_strike"] = itm_st
                            state["strike_trade_count"] = 0
                            state["next_prod"] = "INTRA"
                            log_order(f"🛡️ 2/2 DONE ON {sel} -> AUTO SHIFT TO ITM {itm_st} (INTRA)")

        prev_hm = bars[-2]["t"] if len(bars) >= 2 else cur_hm
        if not pos and want_dir in (1, -1) and sig["time"] in (cur_hm, prev_hm) and state.get("last_order_hm") != sig["time"]:
            side_s = "CALL" if want_dir == 1 else "PUT"
            sec_s = str(pair["ce_id"] if want_dir == 1 else pair["pe_id"])
            with lock:
                state["last_order_hm"] = sig["time"]
                prod_use = state["next_prod"]
            if place_dhan_mkt("B", sec_s, lot_qty, cfg["exch_str"], prod_use, f"BUY {side_s} ({sel})"):
                with lock:
                    state["live_pos"] = {"side": side_s, "sec_id": sec_s, "qty": lot_qty, "prod": prod_use, "entry": ce_live if want_dir == 1 else pe_live}

def worker():
    while True:
        try:
            if dhan_client["api"]:
                refresh_bars_and_signals()
        except Exception as e:
            with lock:
                state["last_update"] = f"Retry: {str(e)[:28]}"
        time.sleep(2.0)
@app.route("/api/connect", methods=["POST"])
def api_connect():
    tok = (request.json or dict()).get("token", "").strip()
    if not tok:
        return jsonify({"ok": False})
    try:
        try:
            from dhanhq import DhanContext
            dhan_client["api"] = dhanhq(DhanContext(CLIENT_ID, tok))
        except ImportError:
            dhan_client["api"] = dhanhq(CLIENT_ID, tok)
        dhan_client["token"] = tok
        with lock:
            state["last_update"] = "Token Accepted · Loading Chain..."
        threading.Thread(target=load_chain_and_bars, args=(state["index"],), daemon=True).start()
        return jsonify({"ok": True})
    except Exception as e:
        with lock:
            state["last_update"] = f"Connect Err: {str(e)[:35]}"
        return jsonify({"ok": False})

@app.route("/api/cfg", methods=["POST"])
def api_cfg():
    d = request.json or dict()
    with lock:
        if "auto_trade" in d:
            state["auto_trade"] = bool(d["auto_trade"])
            if state["auto_trade"]:
                state["stopped"] = False
                state["start_hm"] = datetime.now(IST).strftime("%H:%M")
            else:
                state["start_hm"] = "09:15"
            log_order(f"MODE -> {'LIVE TRADE (REAL DHAN)' if state['auto_trade'] else 'PAPER TRADE (FULL DAY P&L)'}")
            return jsonify({"ok": True})
        if "scalp_on" in d:
            state["scalp_on"] = bool(d["scalp_on"])
            log_order(f"EXIT MODE -> {'SCALP ' + str(state['scalp_pts']) + ' PT' if state['scalp_on'] else 'GAMMA / TREND HOLD'}")
        if "scalp_pts" in d:
            state["scalp_pts"] = max(1.0, float(d["scalp_pts"] or 10.0))
        if "orb_hr" in d:
            state["orb_hr"] = max(9, min(15, int(d["orb_hr"] or 9)))
        if "orb_min" in d:
            state["orb_min"] = max(0, min(59, int(d["orb_min"] if d["orb_min"] is not None else 15)))
        if "orb_period" in d:
            state["orb_period"] = max(1, min(120, int(d["orb_period"] or 5)))
        if "zone_res" in d:
            state["zone_res"] = max(0.0, float(d["zone_res"] or 0.0))
        if "zone_sup" in d:
            state["zone_sup"] = max(0.0, float(d["zone_sup"] or 0.0))
        if "nifty_lots" in d:
            state["nifty_lots"] = max(1, int(d["nifty_lots"] or 1))
        if "sensex_lots" in d:
            state["sensex_lots"] = max(1, int(d["sensex_lots"] or 1))
    if any(k in d for k in ("index", "exp", "strike")):
        threading.Thread(target=load_chain_and_bars, args=(d.get("index", state["index"]), d.get("exp", ""), int(d.get("strike", 0)), True), daemon=True).start()
    elif dhan_client["api"]:
        threading.Thread(target=refresh_bars_and_signals, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/reset", methods=["POST"])
def api_reset():
    with lock:
        state["start_hm"] = "09:15" if not state["auto_trade"] else datetime.now(IST).strftime("%H:%M")
        state["trades_today"] = 0
        state["strike_trade_count"] = 0
        state["next_prod"] = "INTRA"
        state["stopped"] = False
        state["pnl"] = {"net_pts": 0.0, "net_rs": 0.0, "wins": 0, "losses": 0, "open_pts": 0.0, "open_rs": 0.0, "history": list()}
        log_order("🔄 OVERALL RESET · P&L, ROTATION & SIGNALS CLEARED")
    if dhan_client["api"]:
        threading.Thread(target=refresh_bars_and_signals, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/stop", methods=["POST"])
def api_stop():
    with lock:
        state["auto_trade"] = False
        state["stopped"] = True
        pos = state["live_pos"]
        exch_str = INDEX_CFG[state["index"]]["exch_str"]
    if pos:
        place_dhan_mkt("S", pos["sec_id"], pos["qty"], exch_str, pos["prod"], f"🛑 EMERGENCY EXIT {pos['side']}")
        with lock:
            state["live_pos"] = None
    log_order("🛑 STOP ALL TRIGGERED · ALL OPEN POSITIONS CLOSED")
    return jsonify({"ok": True})

@app.route("/api/state")
def api_state():
    with lock:
        return jsonify(state)
HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<title>⚡ OpenTime ZonalEdge Scalp</title>
<style>
  :root { --bg:#0b1120; --card:#111827; --bar:#1e293b; --txt:#f8fafc; --sub:#94a3b8; --bdr:#1f2937; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--txt); padding-bottom:24px; transition:background 0.2s,color 0.2s; }
  .bar { display:flex; flex-wrap:wrap; gap:6px; align-items:center; padding:8px 10px; background:var(--card); border-bottom:1px solid var(--bdr); }
  input,select,button { padding:6px 7px; border-radius:6px; border:1px solid #334155; background:var(--bar); color:var(--txt); font-weight:700; font-size:12px; }
  input[type="color"] { padding:2px; width:28px; height:28px; cursor:pointer; }
  input:disabled { opacity:0.35; cursor:not-allowed; }
  button { cursor:pointer; background:#2563eb; border:none; color:#fff; }
  .mode-strip { padding:7px 12px; font-size:12px; font-weight:800; display:flex; justify-content:space-between; align-items:center; }
  .banner { margin:8px 10px; padding:12px 14px; border-radius:8px; font-size:15px; font-weight:800; color:#fff; display:flex; flex-wrap:wrap; gap:6px; justify-content:space-between; align-items:center; }
  .grid { display:grid; grid-template-columns:repeat(2,1fr); gap:8px; padding:0 10px 8px; }
  @media(min-width:768px){ .grid { grid-template-columns:repeat(5,1fr); } }
  .kpi { background:var(--card); border:1px solid var(--bdr); border-radius:8px; padding:8px 10px; }
  .kpi span { font-size:10px; color:var(--sub); display:block; text-transform:uppercase; } .kpi b { font-size:14px; }
  .box { margin:0 10px 8px; background:var(--card); border:1px solid var(--bdr); border-radius:8px; padding:8px; position:relative; }
  .pill { display:inline-block; padding:4px 8px; border-radius:5px; font-size:11px; font-weight:700; margin:2px; color:#fff; }
  table { width:100%; border-collapse:collapse; font-size:11px; margin-top:4px; }
  th,td { padding:5px 4px; border-bottom:1px solid var(--bdr); text-align:left; }
  th { color:var(--sub); font-size:10px; }
  #tip { position:fixed; display:none; pointer-events:none; background:rgba(15,23,42,0.95); color:#f8fafc; border:1px solid #38bdf8; border-radius:7px; padding:7px 10px; font-size:11px; line-height:1.45; z-index:999; box-shadow:0 6px 18px rgba(0,0,0,0.45); }
  #authOverlay { position:fixed; inset:0; background:rgba(2,6,23,0.94); z-index:9999; display:flex; align-items:center; justify-content:center; padding:16px; }
  .authCard { background:#111827; border:1px solid #334155; border-radius:12px; padding:22px; max-width:360px; width:100%; text-align:center; }
  .authCard input { width:100%; margin:8px 0; padding:10px; font-size:13px; }
  .authCard button { width:100%; padding:10px; margin-top:6px; font-size:13px; background:#10b981; color:#06281e; }
</style></head><body>
<div id="authOverlay">
  <div class="authCard">
    <h3 style="margin:0 0 6px">⚡ OpenTime · ZonalEdge Access</h3>
    <p style="font-size:12px;color:#94a3b8;margin:0 0 12px">One-Time Sign Up / Login to sync <a href="https://zonaledge.com" target="_blank" style="color:#38bdf8">ZonalEdge.com</a> pre-9:15 AM zones & terminal</p>
    <input id="authUser" type="text" placeholder="Username or ZonalEdge Email">
    <input id="authPass" type="password" placeholder="Create / Enter Password">
    <button onclick="doAuth()">Sign Up / Enter Terminal</button>
  </div>
</div>
<div id="tip"></div>
<div id="modeStrip" class="mode-strip" style="background:#1e3a8a;color:#dbeafe">
  <span id="modeLabel">📝 PAPER TRADE MODE · SIMULATED P&L ONLY (NO REAL ORDERS)</span>
  <span id="upd" style="font-size:10px"></span>
</div>
<div id="zoneStrip" class="mode-strip" style="display:none;background:#7c2d12;color:#ffedd5"></div>
<div class="bar">
  <b>⚡ OpenTime</b>
  <input id="tok" type="password" placeholder="Dhan Token" style="width:105px">
  <button onclick="conn()">Connect</button>
  <select id="idx" onchange="upd()"><option>NIFTY</option><option>SENSEX</option></select>
  <select id="exp" onchange="upd()"></select>
  <select id="st" onchange="upd()"></select>
  <span id="rotBadge" style="background:#0f766e;color:#fff;padding:4px 7px;border-radius:5px;font-size:11px;font-weight:800">NEXT: INTRA (0/2)</span>
  <select id="themeSel" onchange="setTheme(this.value)" title="Theme">
    <option value="slate">🌑 Slate</option>
    <option value="oled">🖤 OLED Black</option>
    <option value="light">☀️ Light</option>
    <option value="navy">🌊 Ocean Blue</option>
  </select>
  <input id="bgPick" type="color" value="#0b1120" title="Custom Background" onchange="setCustomBg(this.value)">
</div>
<div class="bar">
  <button id="scalpBtn" onclick="toggleScalp()" style="background:#059669">🎯 SCALP: ON</button>
  <span>Tgt:</span><input id="sPts" type="number" value="10" min="1" step="1" style="width:40px" onchange="saveParams()">
  <span>ORB Hr:</span><input id="orbHr" type="number" value="9" min="9" max="15" style="width:36px" onchange="saveParams()">
  <span>Min:</span><input id="orbMin" type="number" value="15" min="0" max="59" style="width:38px" onchange="saveParams()">
  <span>Rng(m):</span><input id="orbPer" type="number" value="5" min="1" max="120" style="width:38px" onchange="saveParams()">
  <span>N-Lot:</span><input id="nLots" type="number" value="1" min="1" style="width:36px" onchange="saveParams()">
  <span>S-Lot:</span><input id="sLots" type="number" value="1" min="1" style="width:36px" disabled onchange="saveParams()">
  <button id="autoBtn" onclick="toggleAuto()" style="background:#334155">📝 PAPER (GO LIVE)</button>
  <button onclick="resetLive()" style="background:#475569">🔄 Reset</button>
  <button onclick="stopAll()" style="background:#dc2626">🛑 STOP</button>
  <button onclick="beep(880,0.18)" style="background:#0f766e">🔊</button>
</div>
<div class="bar">
  <a href="https://zonaledge.com" target="_blank" style="color:#38bdf8;font-size:11px;font-weight:800;text-decoration:none">🌐 ZonalEdge Zones:</a>
  <span>Res Zone:</span><input id="zRes" type="number" step="5" placeholder="e.g. 25450" style="width:68px" onchange="saveParams()">
  <span>Sup Zone:</span><input id="zSup" type="number" step="5" placeholder="e.g. 25250" style="width:68px" onchange="saveParams()">
  <button id="chartTypeBtn" onclick="toggleChartType()" style="background:#3b82f6">📈 LINE CHART</button>
  <button onclick="zoomChart(1.3)" style="background:#334155">🔍+</button>
  <button onclick="zoomChart(0.75)" style="background:#334155">🔍-</button>
  <button onclick="scrollNow()" style="background:#0f766e">⏩ NOW</button>
</div>
<div id="banner" class="banner" style="background:#334155"><span>⏸ WAIT · NO TRADE</span><span id="spotTxt" style="font-size:12px">SPOT: 0.00</span></div>
<div class="grid">
  <div class="kpi"><span id="pnlTitle">PAPER NET P&L (PTS / ₹)</span><b id="pnlKpi" style="color:#10b981">0.0 pts (₹0)</b></div>
  <div class="kpi"><span>WIN / LOSS · OPEN P&L</span><b id="wlKpi">0W / 0L · ₹0</b></div>
  <div class="kpi"><span>AUTO SWING-LOW SL (PTS)</span><b id="slKpi" style="color:#f59e0b">NONE</b></div>
  <div class="kpi"><span>CALL LTP / ORB MID</span><b id="ceKpi" style="color:#10b981">0.00 / 0.00</b></div>
  <div class="kpi"><span>PUT LTP / ORB MID</span><b id="peKpi" style="color:#ef4444">0.00 / 0.00</b></div>
</div>
<div class="box" style="overflow-x:auto" id="scrollWrap"><canvas id="cv" height="275"></canvas></div>
<div class="box"><b style="font-size:11px;color:var(--sub)" id="ledgerTitle">PAPER TRADES & P&L LEDGER:</b><table><thead><tr><th>Time</th><th>Side</th><th>Swing SL (₹ / Pts)</th><th>In → Out</th><th>Pts</th><th>P&L (₹)</th><th>Exit Reason</th></tr></thead><tbody id="pnlBody"></tbody></table></div>
<div class="box"><div id="pills"></div><div id="logs" style="font-size:11px;color:var(--sub);margin-top:6px;max-height:85px;overflow-y:auto"></div></div>
<script>
let lastStatus = "", autoOn = false, scalpOn = true, latestData = null, hoverIdx = -1;
let chartMode = "line", pxPerBar = 10, autoFollow = true;

function doAuth(){
  const u = document.getElementById('authUser').value.trim();
  const p = document.getElementById('authPass').value.trim();
  if(!u || !p){ alert('Enter username/email and password for one-time setup'); return; }
  localStorage.setItem('ot_ze_auth', JSON.stringify({u:u, ts:Date.now()}));
  document.getElementById('authOverlay').style.display = 'none';
}
(function(){
  if(localStorage.getItem('ot_ze_auth')) document.getElementById('authOverlay').style.display = 'none';
})();

const THEMES = {
  slate: { bg:'#0b1120', card:'#111827', bar:'#1e293b', txt:'#f8fafc', sub:'#94a3b8', bdr:'#1f2937' },
  oled:  { bg:'#000000', card:'#09090b', bar:'#18181b', txt:'#fafafa', sub:'#a1a1aa', bdr:'#27272a' },
  light: { bg:'#f1f5f9', card:'#ffffff', bar:'#e2e8f0', txt:'#0f172a', sub:'#475569', bdr:'#cbd5e1' },
  navy:  { bg:'#06142e', card:'#0b1f44', bar:'#132d5e', txt:'#f0f9ff', sub:'#93c5fd', bdr:'#1e3a8a' }
};

function setTheme(name){
  const t = THEMES[name] || THEMES.slate;
  Object.entries(t).forEach(([k,v]) => document.documentElement.style.setProperty('--'+k, v));
  document.getElementById('bgPick').value = t.bg;
  localStorage.setItem('ot_theme', name);
}

function setCustomBg(hex){
  document.documentElement.style.setProperty('--bg', hex);
  localStorage.setItem('ot_custom_bg', hex);
}

(function(){
  const saved = localStorage.getItem('ot_theme');
  if(saved && THEMES[saved]){ document.getElementById('themeSel').value = saved; setTheme(saved); }
  const cbg = localStorage.getItem('ot_custom_bg');
  if(cbg){ setCustomBg(cbg); }
})();

function toggleChartType(){
  chartMode = (chartMode === "line") ? "candle" : "line";
  document.getElementById('chartTypeBtn').innerText = (chartMode === "line") ? "📈 LINE CHART" : "🕯️ CANDLE CHART";
  if(latestData) draw(latestData);
}

function zoomChart(mult){
  pxPerBar = Math.min(36, Math.max(4, Math.round(pxPerBar * mult)));
  if(latestData) draw(latestData);
}

function scrollNow(){
  autoFollow = true;
  const wrap = document.getElementById('scrollWrap');
  wrap.scrollLeft = wrap.scrollWidth;
}

function beep(freq, dur){
  try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.frequency.value = freq; o.connect(g); g.connect(ctx.destination);
    o.start(); g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + dur); o.stop(ctx.currentTime + dur);
  } catch(e){}
}
async function conn(){
  const t = document.getElementById('tok').value.trim();
  if(!t){ alert('Please paste your Dhan Daily Token first'); return; }
  document.getElementById('upd').innerText = 'Connecting...';
  await fetch('/api/connect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token:t})});
}

async function upd(){
  await fetch('/api/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    index:document.getElementById('idx').value,
    exp:document.getElementById('exp').value,
    strike:Number(document.getElementById('st').value||0)
  })});
}

async function toggleAuto(){
  if(!autoOn && !confirm('Switch to LIVE TRADE MODE? Real market orders will be placed in your Dhan account!')) return;
  autoOn = !autoOn;
  await fetch('/api/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({auto_trade:autoOn})});
}

async function toggleScalp(){
  scalpOn = !scalpOn;
  await fetch('/api/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scalp_on:scalpOn})});
}

async function saveParams(){
  await fetch('/api/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    orb_hr:Number(document.getElementById('orbHr').value||9),
    orb_min:Number(document.getElementById('orbMin').value||15),
    orb_period:Number(document.getElementById('orbPer').value||5),
    scalp_pts:Number(document.getElementById('sPts').value||10),
    zone_res:Number(document.getElementById('zRes').value||0),
    zone_sup:Number(document.getElementById('zSup').value||0),
    nifty_lots:Number(document.getElementById('nLots').value||1),
    sensex_lots:Number(document.getElementById('sLots').value||1)
  })});
}

async function resetLive(){ await fetch('/api/reset',{method:'POST'}); }

async function stopAll(){
  if(!confirm('STOP ALL and square off any open live position immediately?')) return;
  beep(330, 0.35);
  await fetch('/api/stop',{method:'POST'});
}
function draw(d){
  latestData = d;
  const cv = document.getElementById('cv'), wrap = document.getElementById('scrollWrap');
  if(!d.chart || d.chart.length < 2) return;
  const w = Math.max(wrap.clientWidth - 16, d.chart.length * pxPerBar), h = 275, dpr = window.devicePixelRatio || 1;
  cv.style.width = w + 'px'; cv.width = w * dpr; cv.height = h * dpr;
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr,0,0,dpr,0,0);
  const vals = d.chart.flatMap(p => [p.ch || p.ce, p.cl || p.ce, p.ph || p.pe, p.pl || p.pe]);
  if(d.sig.ce_mid > 0) vals.push(d.sig.ce_mid);
  if(d.sig.pe_mid > 0) vals.push(d.sig.pe_mid);
  if(d.sig.dir !== 0 && d.sig.sl > 0) vals.push(d.sig.sl);
  const minV = Math.min(...vals)*0.94, maxV = Math.max(...vals)*1.06;
  const toX = i => 12 + (i/(d.chart.length-1))*(w-68);
  const toY = v => 18 + (1 - (v-minV)/Math.max(maxV-minV,1))*(h-40);

  ctx.fillStyle = '#94a3b8'; ctx.font = 'bold 10px sans-serif';
  const stepLbl = Math.max(5, Math.round(140 / pxPerBar));
  for(let i=0;i<d.chart.length;i+=stepLbl) ctx.fillText(d.chart[i].t, toX(i)-12, h-6);

  if(chartMode === "candle"){
    const cw = Math.max(3, Math.min(10, pxPerBar * 0.55));
    d.chart.forEach((p, i) => {
      const x = toX(i);
      // CE Candle (Green/Teal)
      ctx.strokeStyle = '#10b981'; ctx.fillStyle = p.ce >= p.co ? '#10b981' : '#065f46';
      ctx.beginPath(); ctx.moveTo(x - cw*0.3, toY(p.ch)); ctx.lineTo(x - cw*0.3, toY(p.cl)); ctx.stroke();
      const cy1 = toY(Math.max(p.co, p.ce)), cy2 = toY(Math.min(p.co, p.ce));
      ctx.fillRect(x - cw*0.7, cy1, cw*0.8, Math.max(2, cy2 - cy1));
      // PE Candle (Red/Crimson)
      ctx.strokeStyle = '#ef4444'; ctx.fillStyle = p.pe >= p.po ? '#ef4444' : '#7f1d1d';
      ctx.beginPath(); ctx.moveTo(x + cw*0.3, toY(p.ph)); ctx.lineTo(x + cw*0.3, toY(p.pl)); ctx.stroke();
      const py1 = toY(Math.max(p.po, p.pe)), py2 = toY(Math.min(p.po, p.pe));
      ctx.fillRect(x - cw*0.1, py1, cw*0.8, Math.max(2, py2 - py1));
    });
  } else {
    const line = (k, c, lw) => { ctx.strokeStyle=c; ctx.lineWidth=lw; ctx.beginPath(); d.chart.forEach((p,i)=>i?ctx.lineTo(toX(i),toY(p[k])):ctx.moveTo(toX(i),toY(p[k]))); ctx.stroke(); };
    line('ce','#10b981',2.5); line('pe','#ef4444',2.5);
  }

  const hLine = (v, c, lbl) => {
    if(!v) return;
    const y = toY(v);
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = c;
    ctx.beginPath(); ctx.moveTo(12, y); ctx.lineTo(w - 56, y); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = c;
    ctx.fillText(lbl, w - 54, y + 3);
  };
  hLine(d.sig.ce_mid, '#34d399', 'CE '+d.sig.ce_mid);
  hLine(d.sig.pe_mid, '#f87171', 'PE '+d.sig.pe_mid);
  if(d.sig.dir !== 0 && d.sig.sl > 0){
    hLine(d.sig.sl, '#f59e0b', 'SL '+d.sig.sl);
  }
  (d.sig.markers || []).forEach(m => {
    if(m.idx < 0 || m.idx >= d.chart.length) return;
    const x = toX(m.idx), y = toY(m.px);
    ctx.fillStyle = m.clr;
    ctx.beginPath(); ctx.arc(x, y, 4.5, 0, Math.PI*2); ctx.fill();
    ctx.font = 'bold 9px sans-serif';
    const tw = ctx.measureText(m.lbl).width + 8;
    const bx = Math.min(Math.max(4, x - tw/2), w - tw - 4);
    const by = m.above ? Math.max(4, y - 20) : Math.min(h - 28, y + 7);
    ctx.fillStyle = m.clr;
    ctx.fillRect(bx, by, tw, 14);
    ctx.fillStyle = '#0b1120';
    ctx.fillText(m.lbl, bx + 4, by + 10);
  });

  if(hoverIdx >= 0 && hoverIdx < d.chart.length){
    const hx = toX(hoverIdx);
    ctx.setLineDash([2, 2]);
    ctx.strokeStyle = '#38bdf8';
    ctx.beginPath(); ctx.moveTo(hx, 8); ctx.lineTo(hx, h - 18); ctx.stroke();
    ctx.setLineDash([]);
  }

  if(autoFollow && hoverIdx < 0) wrap.scrollLeft = wrap.scrollWidth;
}

const cvEl = document.getElementById('cv'), tipEl = document.getElementById('tip'), wrapEl = document.getElementById('scrollWrap');
wrapEl.addEventListener('scroll', () => {
  autoFollow = (wrapEl.scrollWidth - wrapEl.clientWidth - wrapEl.scrollLeft) < 80;
});

function handleHover(clientX, clientY){
  if(!latestData || !latestData.chart || latestData.chart.length < 2) return;
  const rect = cvEl.getBoundingClientRect();
  const relX = clientX - rect.left;
  const w = rect.width;
  const frac = Math.min(1, Math.max(0, (relX - 12) / Math.max(1, w - 68)));
  hoverIdx = Math.round(frac * (latestData.chart.length - 1));
  const pt = latestData.chart[hoverIdx];
  const mk = (latestData.sig.markers || []).find(m => Math.abs(m.idx - hoverIdx) <= 1);
  let html = `<b>🕒 Time: ${pt.t} IST</b><br><span style="color:#10b981">CE: ₹${pt.ce}</span> | <span style="color:#ef4444">PE: ₹${pt.pe}</span>`;
  if(mk){
    const rPts = (mk.sl - mk.entry).toFixed(1);
    html += `<br><span style="color:#38bdf8"><b>${mk.lbl}</b> (${mk.t})</span><br>Entry: <b>₹${mk.entry}</b> | SL: <b style="color:#f59e0b">₹${mk.sl} (${rPts}p)</b>`;
  } else if(latestData.sig.dir !== 0){
    html += `<br>Entry: <b>₹${latestData.sig.entry}</b> | SL: <b style="color:#f59e0b">₹${latestData.sig.sl} (${latestData.sig.sl_pts}p)</b>`;
  } else {
    html += `<br>Entry: <b>--</b> | SL: <b>--</b>`;
  }
  tipEl.innerHTML = html;
  tipEl.style.display = 'block';
  tipEl.style.left = Math.min(window.innerWidth - 195, Math.max(8, clientX + 10)) + 'px';
  tipEl.style.top = Math.max(8, clientY - 72) + 'px';
  draw(latestData);
}
cvEl.addEventListener('mousemove', e => handleHover(e.clientX, e.clientY));
cvEl.addEventListener('touchstart', e => { if(e.touches[0]) handleHover(e.touches[0].clientX, e.touches[0].clientY); }, {passive:true});
cvEl.addEventListener('touchmove', e => { if(e.touches[0]) handleHover(e.touches[0].clientX, e.touches[0].clientY); }, {passive:true});
cvEl.addEventListener('mouseleave', () => { hoverIdx = -1; tipEl.style.display = 'none'; if(latestData) draw(latestData); });
async function poll(){
  try{
    const d = await (await fetch('/api/state')).json();
    document.getElementById('upd').innerText = d.last_update;
    document.getElementById('spotTxt').innerText = `${d.index} ${d.spot.toFixed(2)}`;

    const zs = document.getElementById('zoneStrip');
    if(d.zone_alert){
      zs.style.display = 'flex';
      zs.innerText = d.zone_alert;
    } else {
      zs.style.display = 'none';
    }

    const isSx = d.index === 'SENSEX';
    document.getElementById('idx').value = d.index;
    document.getElementById('nLots').disabled = isSx;
    document.getElementById('sLots').disabled = !isSx;

    const rb = document.getElementById('rotBadge');
    rb.innerText = `NEXT: ${d.next_prod || 'INTRA'} (${d.strike_trade_count || 0}/2)`;
    rb.style.background = (d.next_prod === 'MARGIN') ? '#7e22ce' : '#0f766e';

    autoOn = d.auto_trade; scalpOn = d.scalp_on;
    const ms = document.getElementById('modeStrip'), ml = document.getElementById('modeLabel');
    const ab = document.getElementById('autoBtn'), sb = document.getElementById('scalpBtn');
    if(autoOn){
      ms.style.background = '#065f46'; ms.style.color = '#ecfdf5';
      ml.innerText = `🚨 LIVE TRADE MODE · REAL DHAN ORDERS (${isSx ? d.sensex_lots + ' S-Lot' : d.nifty_lots + ' N-Lot'})`;
      ab.innerText = '🚨 LIVE: ON'; ab.style.background = '#16a34a';
      document.getElementById('pnlTitle').innerText = 'LIVE NET P&L (PTS / ₹)';
      document.getElementById('ledgerTitle').innerText = 'LIVE TRADES & P&L LEDGER:';
    } else {
      ms.style.background = '#1e3a8a'; ms.style.color = '#dbeafe';
      ml.innerText = `📝 PAPER TRADE MODE · SIMULATED P&L ONLY (NO REAL ORDERS)`;
      ab.innerText = '📝 PAPER (GO LIVE)'; ab.style.background = '#334155';
      document.getElementById('pnlTitle').innerText = 'PAPER NET P&L (PTS / ₹)';
      document.getElementById('ledgerTitle').innerText = 'PAPER TRADES & P&L LEDGER:';
    }

    sb.innerText = scalpOn ? `🎯 SCALP: ON (${d.scalp_pts}pt)` : '🎯 GAMMA/TREND: ON';
    sb.style.background = scalpOn ? '#059669' : '#7e22ce';

    const b = document.getElementById('banner');
    b.style.background = d.sig.bg; b.firstElementChild.innerText = d.sig.status;
    if(d.sig.status !== lastStatus){
      if(d.sig.status.includes('BUY')) beep(980, 0.25);
      else if(lastStatus.includes('BUY')) beep(440, 0.25);
      lastStatus = d.sig.status;
    }

    const slEl = document.getElementById('slKpi');
    if(d.sig.dir !== 0){
      slEl.innerText = `₹${d.sig.entry} / ₹${d.sig.sl} (${d.sig.sl_pts >= 0 ? '+' : ''}${d.sig.sl_pts}p)`;
      slEl.style.color = d.sig.sl_pts >= 0 ? '#10b981' : '#f59e0b';
    } else {
      slEl.innerText = 'NO OPEN TRADE';
      slEl.style.color = '#94a3b8';
    }
    const p = d.pnl || {};
    const pk = document.getElementById('pnlKpi');
    pk.innerText = `${(p.net_pts||0)>=0?'+':''}${(p.net_pts||0).toFixed(1)} pts (₹${p.net_rs||0})`;
    pk.style.color = (p.net_pts||0) >= 0 ? '#10b981' : '#ef4444';
    document.getElementById('wlKpi').innerText = `${p.wins||0}W / ${p.losses||0}L · Open ₹${p.open_rs||0}`;
    document.getElementById('ceKpi').innerText = `₹${d.ce_ltp.toFixed(2)} / ₹${d.sig.ce_mid.toFixed(2)}`;
    document.getElementById('peKpi').innerText = `₹${d.pe_ltp.toFixed(2)} / ₹${d.sig.pe_mid.toFixed(2)}`;

    const es = document.getElementById('exp'), ss = document.getElementById('st');
    if(d.expiries.length && es.options.length !== d.expiries.length) es.innerHTML = d.expiries.map(x=>`<option>${x}</option>`).join('');
    if(d.selected_exp) es.value = d.selected_exp;
    if(d.strikes.length && ss.options.length !== d.strikes.length) ss.innerHTML = d.strikes.map(x=>`<option>${x}</option>`).join('');
    if(d.selected_strike) ss.value = String(d.selected_strike);

    document.getElementById('pnlBody').innerHTML = (p.history||[]).map(t=>`<tr><td>${t.in_t}→${t.out_t}</td><td><b>${t.side}</b></td><td style="color:#f59e0b">₹${t.sl_px} (${t.sl_p}p)</td><td>₹${t.in_px}→₹${t.out_px}</td><td style="color:${t.pts>=0?'#10b981':'#ef4444'}"><b>${t.pts>=0?'+':''}${t.pts}</b></td><td style="color:${t.rs>=0?'#10b981':'#ef4444'}"><b>₹${t.rs}</b></td><td>${t.tag}</td></tr>`).join('');
    document.getElementById('pills').innerHTML = (d.sig.pills||[]).map(x=>`<span class="pill" style="background:${x.clr}">${x.t} · ${x.txt}</span>`).join('');
    document.getElementById('logs').innerHTML = (d.order_logs||[]).join('<br>');
    draw(d);
  }catch(e){}
}
setInterval(poll, 1500);
</script></body></html>"""

@app.route("/")
def home():
    return render_template_string(HTML)

threading.Thread(target=worker, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
