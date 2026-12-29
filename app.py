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
    "auto_strike": False,
    "strikes": list(),
    "strike_map": dict(),
    "expiries": list(),
    "selected_exp": "",
    "auto_trade": False,
    "stopped": True,
    "scalp_on": False,
    "scalp_pts": 10.0,
    "orb_hr": 9,
    "orb_min": 15,
    "orb_period": 5,
    "zone_res": 0.0,
    "zone_sup": 0.0,
    "opt_zone_res": 0.0,
    "opt_zone_sup": 0.0,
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
        "status": "🛑 STOPPED · CLICK START TO BEGIN", "bg": "#991b1b", "dir": 0, "trades": 0,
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

    max_sl_cap = 42.0 if is_sensex else 15.0
    min_sl_buf = 12.0 if is_sensex else 6.0

    st_hm = state.get("start_hm", "09:15")
    st_mins = (int(st_hm[:2]) * 60 + int(st_hm[3:5])) if len(st_hm) == 5 else 0

    sum_ce_pv = sum_ce_v = sum_pe_pv = sum_pe_v = 0.0
    ce_vol_bins, pe_vol_bins = dict(), dict()
    ce_sm = pe_sm = 0.0
    alpha = 2.0 / 5.0

    ce_orb_hi = ce_orb_lo = pe_orb_hi = pe_orb_lo = 0.0
    ce_orb_rng = pe_orb_rng = user_scalp
    ce_c_h, pe_c_h, ce_l_h, pe_l_h, ce_ts_h, pe_ts_h = list(), list(), list(), list(), list(), list()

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
    win_key = f"{state.get('selected_exp', '')}:{orb_hr}:{orb_min}:{orb_per}"
    today_iso = datetime.now(IST).strftime("%Y-%m-%d")

    for i, b in enumerate(bars):
        ts = b["t"]
        hr, mn = int(ts[:2]), int(ts[3:5])
        mins = hr * 60 + mn
        in_orb = orb_start_m <= mins < orb_end_m
        orb_ok = mins >= orb_end_m
        sess_ok = (9 * 60 + 20) <= mins <= (15 * 60 + 14)
        eod_exit = mins >= (15 * 60 + 15)
        is_confirmed = (i < last_idx)

        co, ch, cl, cc, cv = b["co"], b["ch"], b["cl"], b["cc"], max(b["cv"], 1.0)
        po, ph, pl, pc, pv = b["po"], b["ph"], b["pl"], b["pc"], max(b["pv"], 1.0)

        c_bin = round(cc * 2.0) / 2.0
        p_bin = round(pc * 2.0) / 2.0
        ce_vol_bins[c_bin] = ce_vol_bins.get(c_bin, 0.0) + cv
        pe_vol_bins[p_bin] = pe_vol_bins.get(p_bin, 0.0) + pv
        ce_poc = max(ce_vol_bins, key=ce_vol_bins.get)
        pe_poc = max(pe_vol_bins, key=pe_vol_bins.get)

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
        ce_orb_rng = round(max(use_ce_hi - use_ce_lo, user_scalp), 2) if use_ce_hi > 0 else user_scalp
        pe_orb_rng = round(max(use_pe_hi - use_pe_lo, user_scalp), 2) if use_pe_hi > 0 else user_scalp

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
        b["ce_ts"] = round(ce_ts, 2)
        b["pe_ts"] = round(pe_ts, 2)

        ce_c_h.append(cc); pe_c_h.append(pc)
        ce_l_h.append(cl); pe_l_h.append(pl)
        ce_ts_h.append(ce_ts); pe_ts_h.append(pe_ts)

        if i == 0:
            continue

        # Strong Rising TS Confirmation (> 20.0 & Rising) -> Blocks 10:10 NIFTY CALL & 14:00 SENSEX CALL Flickers
        #ce_dom = (ce_ts - pe_ts >= 35.0) and (ce_ts > 20.0) and (ce_ts >= ce_ts_h[-2]) and (cc > ce_vw * 1.02) and (cc > co)
        #pe_dom = (pe_ts - ce_ts >= 35.0) and (pe_ts > 20.0) and (pe_ts >= pe_ts_h[-2]) and (pc > pe_vw * 1.02) and (pc > po)
        #ce_lead_ok = True if is_sensex else (cc > pc * 1.15)
        #pe_lead_ok = True if is_sensex else (pc > cc * 1.15)
        ce_lead_ok = True if is_sensex else (cc > pc * 1.25)
        pe_lead_ok = True if is_sensex else (pc > cc * 1.25)

        ce_dom = (ce_ts - pe_ts >= 35.0) and (ce_ts > 20.0) and (ce_ts >= ce_ts_h[-2]) and (cc > ce_vw * 1.02) and (cc > co) and ce_lead_ok
        pe_dom = (pe_ts - ce_ts >= 35.0) and (pe_ts > 20.0) and (pe_ts >= pe_ts_h[-2]) and (pc > pe_vw * 1.02) and (pc > po) and pe_lead_ok

        p1_ce = ce_dom and (ce_c_h[-2] <= pe_c_h[-2]) and (cc > pc)
        p1_pe = pe_dom and (pe_c_h[-2] <= ce_c_h[-2]) and (pc > cc)

        p2_ce = ce_dom and (ce_ts > 35.0) and (ce_ts - ce_ts_h[-2] >= 12.0) and (min(ce_ts_h[max(0, i-8):i]) <= -60.0)
        p2_pe = pe_dom and (pe_ts > 35.0) and (pe_ts - pe_ts_h[-2] >= 12.0) and (min(pe_ts_h[max(0, i-8):i]) <= -60.0)

        p3_ce = ce_dom and (max(pe_ts_h[max(0, i-8):i]) >= 65.0) and (pe_ts < pe_ts_h[-2] - 10.0)
        p3_pe = pe_dom and (max(ce_ts_h[max(0, i-8):i]) >= 65.0) and (ce_ts < ce_ts_h[-2] - 10.0)

        #ts_zero_ce = (ce_ts_h[-2] <= 5.0) and (ce_ts > 20.0) and (ce_ts - pe_ts >= 35.0) and (cc > ce_vw * 1.02) and (cc > co)
        #ts_zero_pe = (pe_ts_h[-2] <= 5.0) and (pe_ts > 20.0) and (pe_ts - ce_ts >= 35.0) and (pc > pe_vw * 1.02) and (pc > po)
        ts_zero_ce = (ce_ts_h[-2] <= 5.0) and (ce_ts > 20.0) and (ce_ts - pe_ts >= 35.0) and (cc > ce_vw * 1.02) and (cc > co) and ce_lead_ok
        ts_zero_pe = (pe_ts_h[-2] <= 5.0) and (pe_ts > 20.0) and (pe_ts - ce_ts >= 35.0) and (pc > pe_vw * 1.02) and (pc > po) and pe_lead_ok
        
        p4_ce = ts_zero_ce or (ce_dom and (ce_ts_h[-2] <= pe_ts_h[-2]) and (ce_ts > pe_ts) and (ce_ts > 25.0))
        p4_pe = ts_zero_pe or (pe_dom and (pe_ts_h[-2] <= ce_ts_h[-2]) and (pe_ts > ce_ts) and (pe_ts > 25.0))

        ce_lvl = orb_ok and ((ce_mid > 0 and (cl <= ce_mid * 1.015 or ce_c_h[-2] <= ce_mid) and cc > ce_mid) or (cl <= ce_poc * 1.015 and cc > ce_poc))
        pe_lvl = orb_ok and ((pe_mid > 0 and (pl <= pe_mid * 1.015 or pe_c_h[-2] <= pe_mid) and pc > pe_mid) or (pl <= pe_poc * 1.015 and pc > pe_poc))
       # p5_ce = ce_dom and (ce_ts > 35.0) and (ce_ts - ce_ts_h[-2] >= 12.0) and ce_lvl and (i - last_act >= 6)
       # p5_pe = pe_dom and (pe_ts > 35.0) and (pe_ts - pe_ts_h[-2] >= 12.0) and pe_lvl and (i - last_act >= 6)

        #orb_brk_ce = orb_ok and (mins <= orb_end_m + 5) and (use_ce_hi > 0) and (cc > use_ce_hi) and (ce_ts > 50.0) and (ce_ts - pe_ts >= 50.0) and ce_lead_ok
        #orb_brk_pe = orb_ok and (mins <= orb_end_m + 5) and (use_pe_hi > 0) and (pc > use_pe_hi) and (pe_ts > 50.0) and (pe_ts - ce_ts >= 50.0) and pe_lead_ok
        orb_brk_ce = orb_ok and (mins <= orb_end_m + 1) and (ce_mid > 0) and (cc > ce_mid) and (ce_ts > 50.0) and (ce_ts - pe_ts >= 50.0) and ce_lead_ok
        orb_brk_pe = orb_ok and (mins <= orb_end_m + 1) and (pe_mid > 0) and (pc > pe_mid) and (pe_ts > 50.0) and (pe_ts - ce_ts >= 50.0) and pe_lead_ok
        
        p5_ce = orb_brk_ce or (ce_dom and (ce_ts > 35.0) and (ce_ts - ce_ts_h[-2] >= 12.0) and ce_lvl and (i - last_act >= 6))
        p5_pe = orb_brk_pe or (pe_dom and (pe_ts > 35.0) and (pe_ts - pe_ts_h[-2] >= 12.0) and pe_lvl and (i - last_act >= 6))
        
        if is_confirmed and sess_ok and active_dir == 0 and trades_cnt < state["max_trades"]:
            ce_prio = "TS-X" if p4_ce else ("PX-X" if p1_ce else ("TS-UP" if p2_ce else ("TS-DN" if p3_ce else ("ORB" if p5_ce else ""))))
            pe_prio = "TS-X" if p4_pe else ("PX-X" if p1_pe else ("TS-UP" if p2_pe else ("TS-DN" if p3_pe else ("ORB" if p5_pe else ""))))

            if ce_prio:
                sw_lo = min(ce_l_h[max(0, i - 6):i + 1])
                vw_flr = round(ce_vw * 0.98, 2)
                sl_px = round(max(cc - max_sl_cap, min(sw_lo, vw_flr, cc - min_sl_buf)), 2)
                init_sl_px = sl_px
                active_dir = 1; trades_cnt += 1; last_act = i; is_strong = bool(p4_ce)
                entry_px = cc; peak_px = cc; entry_t = ts; side = "CALL"
                r_pts = round(sl_px - cc, 1)
                if mins >= st_mins:
                    pills.append({"t": ts, "txt": f"▲ BUY CALL ({ce_prio}) ₹{cc:.2f} | SL ₹{sl_px:.2f} ({r_pts:+.1f}p)", "clr": "#7e22ce" if p4_ce else "#10b981"})
                markers.append({"idx": i, "px": cc, "lbl": f"▲ CE ({ce_prio})", "clr": "#7e22ce" if p4_ce else "#10b981", "above": False, "entry": cc, "sl": sl_px, "t": ts})
            elif pe_prio:
                sw_lo = min(pe_l_h[max(0, i - 6):i + 1])
                vw_flr = round(pe_vw * 0.98, 2)
                sl_px = round(max(pc - max_sl_cap, min(sw_lo, vw_flr, pc - min_sl_buf)), 2)
                init_sl_px = sl_px
                active_dir = -1; trades_cnt += 1; last_act = i; is_strong = bool(p4_pe)
                entry_px = pc; peak_px = pc; entry_t = ts; side = "PUT"
                r_pts = round(sl_px - pc, 1)
                if mins >= st_mins:
                    pills.append({"t": ts, "txt": f"▼ BUY PUT ({pe_prio}) ₹{pc:.2f} | SL ₹{sl_px:.2f} ({r_pts:+.1f}p)", "clr": "#7e22ce" if p4_pe else "#ef4444"})
                markers.append({"idx": i, "px": pc, "lbl": f"▼ PE ({pe_prio})", "clr": "#7e22ce" if p4_pe else "#ef4444", "above": False, "entry": pc, "sl": sl_px, "t": ts})
        if active_dir == 1:
            peak_px = max(peak_px, ch)
            bars_held = i - last_act
            t50  = round(entry_px + ce_orb_rng * 0.50, 2)
            t100 = round(entry_px + ce_orb_rng * 1.00, 2)
            t150 = round(entry_px + ce_orb_rng * 1.50, 2)
            t200 = round(entry_px + ce_orb_rng * 2.00, 2)

            gain_p = peak_px - entry_px
            if gain_p >= (55.0 if is_sensex else 35.0):
                sl_px = round(max(sl_px, entry_px + (30.0 if is_sensex else 2.0)), 2)
            if ce_ts <= 40.0:
                if peak_px >= t150:
                    sl_px = round(max(sl_px, t100), 2)
                elif peak_px >= t100:
                    sl_px = round(max(sl_px, t50), 2)
                elif peak_px >= t50:
                    sl_px = round(max(sl_px, round(entry_px + ce_orb_rng * 0.25, 2)), 2)

            sl_hit = (cl <= sl_px) and (bars_held >= 2)
            vw_brk = (not scalp_mode) and (bars_held >= 3) and ((cc < ce_vw and ce_ts <= 0) or ts_zero_pe)
            if eod_exit or sl_hit or vw_brk:
                ex_px = sl_px if sl_hit else cc
                hit_lvl = "200%" if peak_px >= t200 else ("150%" if peak_px >= t150 else ("100%" if peak_px >= t100 else ("50%" if peak_px >= t50 else "SL")))
                ex_tag = "⏰ 3:15 EXIT" if eod_exit else (f"🔒 ORB {hit_lvl} TRAIL" if sl_hit and ex_px > entry_px else ("🛑 SWING SL" if sl_hit else "✖ VWAP/TS EXIT"))
                pts = round(ex_px - entry_px, 2)
                if mins >= st_mins:
                    closed_trades.append({"in_t": entry_t, "out_t": ts, "side": "CALL", "sl_px": init_sl_px, "sl_p": round(init_sl_px - entry_px, 1), "in_px": entry_px, "out_px": ex_px, "pts": pts, "rs": round(pts * lot_qty, 0), "tag": ex_tag})
                    pills.append({"t": ts, "txt": f"{ex_tag} @ ₹{ex_px:.2f} ({pts:+.1f})", "clr": "#16a34a" if pts >= 0 else "#dc2626"})
                markers.append({"idx": i, "px": ex_px, "lbl": f"✖ {pts:+.0f}", "clr": "#eab308", "above": True, "entry": entry_px, "sl": sl_px, "t": ts})
                active_dir = 0; is_strong = False; last_act = i

        elif active_dir == -1:
            peak_px = max(peak_px, ph)
            bars_held = i - last_act
            t50  = round(entry_px + pe_orb_rng * 0.50, 2)
            t100 = round(entry_px + pe_orb_rng * 1.00, 2)
            t150 = round(entry_px + pe_orb_rng * 1.50, 2)
            t200 = round(entry_px + pe_orb_rng * 2.00, 2)

            gain_p = peak_px - entry_px
            if gain_p >= (55.0 if is_sensex else 35.0):
                sl_px = round(max(sl_px, entry_px + (30.0 if is_sensex else 2.0)), 2)
            if pe_ts <= 40.0:
                if peak_px >= t150:
                    sl_px = round(max(sl_px, t100), 2)
                elif peak_px >= t100:
                    sl_px = round(max(sl_px, t50), 2)
                elif peak_px >= t50:
                    sl_px = round(max(sl_px, round(entry_px + pe_orb_rng * 0.25, 2)), 2)

            sl_hit = (pl <= sl_px) and (bars_held >= 2)
            vw_brk = (not scalp_mode) and (bars_held >= 3) and ((pc < pe_vw and pe_ts <= 0) or ts_zero_ce)
            if eod_exit or sl_hit or vw_brk:
                ex_px = sl_px if sl_hit else pc
                hit_lvl = "200%" if peak_px >= t200 else ("150%" if peak_px >= t150 else ("100%" if peak_px >= t100 else ("50%" if peak_px >= t50 else "SL")))
                ex_tag = "⏰ 3:15 EXIT" if eod_exit else (f"🔒 ORB {hit_lvl} TRAIL" if sl_hit and ex_px > entry_px else ("🛑 SWING SL" if sl_hit else "✖ VWAP/TS EXIT"))
                pts = round(ex_px - entry_px, 2)
                if mins >= st_mins:
                    closed_trades.append({"in_t": entry_t, "out_t": ts, "side": "PUT", "sl_px": init_sl_px, "sl_p": round(init_sl_px - entry_px, 1), "in_px": entry_px, "out_px": ex_px, "pts": pts, "rs": round(pts * lot_qty, 0), "tag": ex_tag})
                    pills.append({"t": ts, "txt": f"{ex_tag} @ ₹{ex_px:.2f} ({pts:+.1f})", "clr": "#16a34a" if pts >= 0 else "#dc2626"})
                markers.append({"idx": i, "px": ex_px, "lbl": f"✖ {pts:+.0f}", "clr": "#eab308", "above": True, "entry": entry_px, "sl": sl_px, "t": ts})
                active_dir = 0; is_strong = False; last_act = i

    last_b = bars[-1]
    open_pts = 0.0
    sl_diff_pts = round(sl_px - entry_px, 1) if active_dir != 0 else 0.0
    active_rng = ce_orb_rng if active_dir == 1 else pe_orb_rng
    orb_tgts = [round(entry_px + active_rng * m, 2) for m in (0.50, 1.00, 1.50, 2.00)] if active_dir != 0 else list()

    if active_dir == 1:
        open_pts = round(last_b["cc"] - entry_px, 2)
        st_txt = f"{'🔥 DBL STRONG ' if is_strong else '✅ '}BUY CALL @ ₹{entry_px:.2f} ({open_pts:+.1f}p) | SL ₹{sl_px:.2f} | ORB Tgts: 50%:{orb_tgts[0]} · 100%:{orb_tgts[1]} · 150%:{orb_tgts[2]} · 200%:{orb_tgts[3]}"
        st_bg = "#7e22ce" if is_strong else "#059669"
    elif active_dir == -1:
        open_pts = round(last_b["pc"] - entry_px, 2)
        st_txt = f"{'🔥 DBL STRONG ' if is_strong else '✅ '}BUY PUT @ ₹{entry_px:.2f} ({open_pts:+.1f}p) | SL ₹{sl_px:.2f} | ORB Tgts: 50%:{orb_tgts[0]} · 100%:{orb_tgts[1]} · 150%:{orb_tgts[2]} · 200%:{orb_tgts[3]}"
        st_bg = "#7e22ce" if is_strong else "#dc2626"
    else:
        mode_lbl = f"ORB TGT 50/100/150/200% · SWING SL · {orb_per}m"
        st_txt = f"⏸ WAIT [{mode_lbl}] · ({trades_cnt}/{state['max_trades']})"
        st_bg = "#334155"

    realized_pts = round(sum(t["pts"] for t in closed_trades), 2)
    net_pts = round(realized_pts + open_pts, 2)
    hist_rows = list(reversed(closed_trades))
    if active_dir == 1:
        hist_rows.insert(0, {"in_t": entry_t, "out_t": "OPEN", "side": "CALL", "sl_px": sl_px, "sl_p": sl_diff_pts, "in_px": entry_px, "out_px": round(last_b["cc"], 2), "pts": open_pts, "rs": round(open_pts * lot_qty, 0), "tag": "🟢 RUNNING"})
    elif active_dir == -1:
        hist_rows.insert(0, {"in_t": entry_t, "out_t": "OPEN", "side": "PUT", "sl_px": sl_px, "sl_p": sl_diff_pts, "in_px": entry_px, "out_px": round(last_b["pc"], 2), "pts": open_pts, "rs": round(open_pts * lot_qty, 0), "tag": "🟢 RUNNING"})

    pnl_obj = {
        "net_pts": net_pts,
        "net_rs": round(net_pts * lot_qty, 0),
        "wins": sum(1 for t in closed_trades if t["pts"] > 0),
        "losses": sum(1 for t in closed_trades if t["pts"] <= 0),
        "open_pts": open_pts,
        "open_rs": round(open_pts * lot_qty, 0),
        "history": hist_rows
    }

    sig_obj = {
        "status": st_txt, "bg": st_bg, "dir": active_dir, "trades": trades_cnt,
        "entry": round(entry_px, 2), "sl": round(sl_px, 2), "sl_pts": sl_diff_pts,
        "peak": round(peak_px, 2), "side": side, "time": entry_t,
        "ce_mid": ce_mid, "pe_mid": pe_mid, "orb_tgts": orb_tgts,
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
            state["stopped"] = True
            state["auto_trade"] = False
            state["start_hm"] = "09:15"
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

    raw_ce = api.intraday_minute_data(str(pair["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    raw_pe = api.intraday_minute_data(str(pair["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    ce_r = raw_ce.get("data", dict()) if isinstance(raw_ce, dict) and isinstance(raw_ce.get("data"), dict) else dict()
    pe_r = raw_pe.get("data", dict()) if isinstance(raw_pe, dict) and isinstance(raw_pe.get("data"), dict) else dict()

    n = min(len(ce_r.get("close", list())), len(pe_r.get("close", list())))

    bars = list()
    for i in range(n):
        dt_b = datetime.fromtimestamp(ce_r["timestamp"][i], tz=IST)
        if dt_b.strftime("%Y-%m-%d") != d_str:
            continue
        ts = dt_b.strftime("%H:%M")
        co, ch, cl, cc, cv = float(ce_r["open"][i]), float(ce_r["high"][i]), float(ce_r["low"][i]), float(ce_r["close"][i]), float(ce_r["volume"][i] or 1)
        po, ph, pl, pc, pv = float(pe_r["open"][i]), float(pe_r["high"][i]), float(pe_r["low"][i]), float(pe_r["close"][i]), float(pe_r["volume"][i] or 1)
        bars.append({"t": ts, "co": co, "ch": ch, "cl": cl, "cc": cc, "cv": cv, "po": po, "ph": ph, "pl": pl, "pc": pc, "pv": pv, "ce_ts": 0.0, "pe_ts": 0.0})

    #q = api.quote_data(securities={cfg["idx_exch"]: [int(cfg["spot_id"])], cfg["seg"]: [int(pair["ce_id"]), int(pair["pe_id"])]}).get("data", dict()).get("data", dict())
    raw_q = api.quote_data(securities={cfg["idx_exch"]: [int(cfg["spot_id"])], cfg["seg"]: [int(pair["ce_id"]), int(pair["pe_id"])]})
    q = raw_q.get("data", dict()).get("data", dict()) if isinstance(raw_q, dict) and isinstance(raw_q.get("data"), dict) else dict()
    
    sp_live = float(q.get(cfg["idx_exch"], dict()).get(cfg["spot_id"], dict()).get("last_price", 0) or state["spot"])
    ce_live = float(q.get(cfg["seg"], dict()).get(str(pair["ce_id"]), dict()).get("last_price", 0) or (bars[-1]["cc"] if bars else pair["ce_ltp"]))
    pe_live = float(q.get(cfg["seg"], dict()).get(str(pair["pe_id"]), dict()).get("last_price", 0) or (bars[-1]["pc"] if bars else pair["pe_ltp"]))

    now_mins = now_ist.hour * 60 + now_ist.minute
    o_start = o_hr * 60 + o_min
    o_end = o_start + o_per
    w_key = f"{state['selected_exp']}:{o_hr}:{o_min}:{o_per}"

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
        else:
            bars.append({"t": cur_hm, "co": ce_live, "ch": ce_live, "cl": ce_live, "cc": ce_live, "cv": 1, "po": pe_live, "ph": pe_live, "pl": pe_live, "pc": pe_live, "pv": 1, "ce_ts": 0.0, "pe_ts": 0.0})

    sig, pnl = evaluate_priority_signals(bars, idx == "SENSEX", lot_qty)
    chart = [{
        "t": b["t"],
        "co": round(b["co"], 2), "ch": round(b["ch"], 2), "cl": round(b["cl"], 2), "ce": round(b["cc"], 2),
        "po": round(b["po"], 2), "ph": round(b["ph"], 2), "pl": round(b["pl"], 2), "pe": round(b["pc"], 2),
        "ce_ts": b.get("ce_ts", 0.0), "pe_ts": b.get("pe_ts", 0.0)
    } for b in bars]

    if state["stopped"]:
        sig["status"] = f"🛑 STOPPED [{idx} {sel}] · CLICK ▶️ START TO BEGIN"
        sig["bg"] = "#991b1b"
        sig["dir"] = 0
        sig["markers"] = list()
        sig["pills"] = list()
        pnl = {"net_pts": 0.0, "net_rs": 0.0, "wins": 0, "losses": 0, "open_pts": 0.0, "open_rs": 0.0, "history": list()}
    else:
        sig["status"] = f"[{idx} {sel}] {sig['status']}"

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
        state["last_update"] = now_ist.strftime("%H:%M:%S IST (STOPPED)" if state["stopped"] else "%H:%M:%S IST (RUNNING)")
        auto_on = state["auto_trade"]
        pos = state["live_pos"]
        is_stopped = state["stopped"]
        auto_st_on = state["auto_strike"]

    live_atm = int(round(sp_live / cfg["step"]) * cfg["step"])
    if auto_st_on and not is_stopped and not pos and str(live_atm) in s_map and abs(live_atm - int(sel)) >= cfg["step"]:
        with lock:
            state["selected_strike"] = live_atm
            state["strike_trade_count"] = 0
            state["next_prod"] = "INTRA"
            log_order(f"🔄 FUTURES MOVED ({sp_live:.1f}) -> AUTO STRIKE SHIFT {sel} -> {live_atm}")

    if auto_on and not is_stopped:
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
            state["stopped"] = True
            state["auto_trade"] = False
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
            if state["stopped"] and bool(d["auto_trade"]):
                log_order("⚠️ CLICK ▶️ START FIRST TO UNLOCK FROM STOP STATE")
                return jsonify({"ok": False})
            state["auto_trade"] = bool(d["auto_trade"])
            state["start_hm"] = datetime.now(IST).strftime("%H:%M") if state["auto_trade"] else "09:15"
            log_order(f"MODE -> {'LIVE TRADE (REAL DHAN)' if state['auto_trade'] else 'PAPER TRADE (FULL DAY P&L)'}")
            return jsonify({"ok": True})
        if "auto_strike" in d:
            state["auto_strike"] = bool(d["auto_strike"])
            log_order(f"AUTO STRIKE SHIFT -> {'ON' if state['auto_strike'] else 'OFF (MANUAL STRIKE LOCKED)'}")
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
        if "opt_zone_res" in d:
            state["opt_zone_res"] = max(0.0, float(d["opt_zone_res"] or 0.0))
        if "opt_zone_sup" in d:
            state["opt_zone_sup"] = max(0.0, float(d["opt_zone_sup"] or 0.0))
        if "nifty_lots" in d:
            state["nifty_lots"] = max(1, int(d["nifty_lots"] or 1))
        if "sensex_lots" in d:
            state["sensex_lots"] = max(1, int(d["sensex_lots"] or 1))
        if "strike" in d and int(d["strike"] or 0) > 0:
            state["auto_strike"] = False
        if "exp" in d and d["exp"]:
            state["selected_exp"] = str(d["exp"])
        if "strike" in d and int(d["strike"] or 0) > 0:
            state["selected_strike"] = int(d["strike"])
            state["auto_strike"] = False
           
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
        state["pnl"] = {"net_pts": 0.0, "net_rs": 0.0, "wins": 0, "losses": 0, "open_pts": 0.0, "open_rs": 0.0, "history": list()}
        log_order("🔄 OVERALL P&L & ROTATION RESET (STOP STATE PRESERVED)")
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
    log_order("🛑 STOP ACTIVATED · TRADING LOCKED UNTIL ▶️ START IS CLICKED")
    return jsonify({"ok": True})

@app.route("/api/start", methods=["POST"])
def api_start():
    with lock:
        state["stopped"] = False
        state["start_hm"] = "09:15" if not state["auto_trade"] else datetime.now(IST).strftime("%H:%M")
        log_order(f"▶️ START CLICKED · RUNNING ON {state['index']} {state['selected_strike']}")
    if dhan_client["api"]:
        threading.Thread(target=refresh_bars_and_signals, daemon=True).start()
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
  input[type="checkbox"] { width:15px; height:15px; cursor:pointer; accent-color:#10b981; }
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
"""
HTML += '<div id="tip"></div>'
HTML += '<div id="modeStrip" class="mode-strip" style="background:#1e3a8a;color:#dbeafe">'
HTML += '<span id="modeLabel">PAPER TRADE MODE - SIMULATED P&L ONLY (NO REAL ORDERS)</span>'
HTML += '<span id="upd" style="font-size:10px"></span></div>'
HTML += '<div id="zoneStrip" class="mode-strip" style="display:none;background:#7c2d12;color:#ffedd5"></div>'
HTML += '<div class="bar"><b>OpenTime</b>'
HTML += '<input id="tok" type="password" placeholder="Dhan Token" style="width:105px">'
HTML += '<button onclick="conn()">Connect</button>'
HTML += '<select id="idx" onchange="upd()"><option>NIFTY</option><option>SENSEX</option></select>'
HTML += '<select id="exp" onchange="upd()"></select>'
HTML += '<select id="st" onchange="upd()"></select>'
HTML += '<label style="display:inline-flex;align-items:center;gap:4px;font-size:11px;cursor:pointer" title="Auto-select ATM strike when Futures moves">'
HTML += '<input id="autoStChk" type="checkbox" onchange="toggleAutoStrike()">Auto Strike</label>'
HTML += '<span id="rotBadge" style="background:#0f766e;color:#fff;padding:4px 7px;border-radius:5px;font-size:11px;font-weight:800">NEXT: INTRA (0/2)</span>'
HTML += '<select id="themeSel" onchange="setTheme(this.value)" title="Theme">'
HTML += '<option value="slate">Slate</option><option value="oled">OLED Black</option><option value="light">Light</option><option value="navy">Ocean Blue</option></select>'
HTML += '<input id="bgPick" type="color" value="#0b1120" title="Custom Background" onchange="setCustomBg(this.value)"></div>'
HTML += '<div class="bar">'
HTML += '<button id="scalpBtn" onclick="toggleScalp()" style="background:#7e22ce">GAMMA/TREND: ON</button>'
HTML += '<span>Tgt:</span><input id="sPts" type="number" value="10" min="1" step="1" style="width:40px" onchange="saveParams()">'
HTML += '<span>ORB Hr:</span><input id="orbHr" type="number" value="9" min="9" max="15" style="width:36px" onchange="saveParams()">'
HTML += '<span>Min:</span><input id="orbMin" type="number" value="15" min="0" max="59" style="width:38px" onchange="saveParams()">'
HTML += '<span>Rng(m):</span><input id="orbPer" type="number" value="5" min="1" max="120" style="width:38px" onchange="saveParams()">'
HTML += '<span>N-Lot:</span><input id="nLots" type="number" value="1" min="1" style="width:36px" onchange="saveParams()">'
HTML += '<span>S-Lot:</span><input id="sLots" type="number" value="1" min="1" style="width:36px" disabled onchange="saveParams()">'
HTML += '<button id="autoBtn" onclick="toggleAuto()" style="background:#334155">PAPER (GO LIVE)</button>'
HTML += '<button onclick="resetLive()" style="background:#475569">Reset</button>'
HTML += '<button id="stopStartBtn" onclick="toggleStopStart()" style="background:#16a34a">START</button>'
HTML += '<button onclick="beep(880,0.18)" style="background:#0f766e">Sound</button></div>'
HTML += '<div class="bar">'
HTML += '<a href="https://zonaledge.com" target="_blank" style="color:#38bdf8;font-size:11px;font-weight:800;text-decoration:none">ZonalEdge:</a>'
HTML += '<span>Idx Res:</span><input id="zRes" type="number" step="5" placeholder="25450" style="width:62px" onchange="saveParams()">'
HTML += '<span>Idx Sup:</span><input id="zSup" type="number" step="5" placeholder="25250" style="width:62px" onchange="saveParams()">'
HTML += '<span>Opt Res:</span><input id="optZRes" type="number" step="0.5" placeholder="46.35" style="width:58px" onchange="saveParams()">'
HTML += '<span>Opt Sup:</span><input id="optZSup" type="number" step="0.5" placeholder="25.35" style="width:58px" onchange="saveParams()">'
HTML += '<button id="chartTypeBtn" onclick="toggleChartType()" style="background:#3b82f6">LINE CHART</button>'
HTML += '<button id="tsToggleBtn" onclick="toggleTsChart()" style="background:#0284c7">TS CHART: ON</button>'
HTML += '<button onclick="zoomChart(1.3)" style="background:#334155">Z+</button>'
HTML += '<button onclick="zoomChart(0.75)" style="background:#334155">Z-</button>'
HTML += '<button onclick="scrollNow()" style="background:#0f766e">NOW</button></div>'
HTML += '<div id="banner" class="banner" style="background:#991b1b"><span>STOPPED - CLICK START TO BEGIN</span><span id="spotTxt" style="font-size:12px">SPOT: 0.00</span></div>'
HTML += '<div class="grid">'
HTML += '<div class="kpi"><span id="pnlTitle">PAPER NET P&L (PTS / RS)</span><b id="pnlKpi" style="color:#10b981">0.0 pts (Rs 0)</b></div>'
HTML += '<div class="kpi"><span>WIN / LOSS - OPEN P&L</span><b id="wlKpi">0W / 0L - Rs 0</b></div>'
HTML += '<div class="kpi"><span>AUTO SWING-LOW SL (PTS)</span><b id="slKpi" style="color:#f59e0b">NONE</b></div>'
HTML += '<div class="kpi"><span>CALL LTP / CE ORB MID</span><b id="ceKpi" style="color:#14b8a6">0.00 / 0.00</b></div>'
HTML += '<div class="kpi"><span>PUT LTP / PE ORB MID</span><b id="peKpi" style="color:#f43f5e">0.00 / 0.00</b></div></div>'
HTML += '<div class="box" style="overflow-x:auto" id="scrollWrap"><canvas id="cv" height="270"></canvas>'
HTML += '<div id="tsPaneWrap" style="border-top:1px dashed #334155;margin-top:4px;padding-top:4px">'
HTML += '<div style="font-size:10px;font-weight:800;color:#38bdf8;padding-left:10px">DUAL CE (BLUE) & PE (RED) TRENDSCALPER (-100 TO +100) - ZERO CROSSOVER DOTS</div>'
HTML += '<canvas id="tsCv" height="145"></canvas></div></div>'
HTML += '<div class="box"><b style="font-size:11px;color:var(--sub)" id="ledgerTitle">PAPER TRADES & P&L LEDGER:</b>'
HTML += '<table><thead><tr><th>Time</th><th>Side</th><th>Swing SL (Rs / Pts)</th><th>In to Out</th><th>Pts</th><th>P&L (Rs)</th><th>Exit Reason</th></tr></thead><tbody id="pnlBody"></tbody></table></div>'
HTML += '<div class="box"><div id="pills"></div><div id="logs" style="font-size:11px;color:var(--sub);margin-top:6px;max-height:85px;overflow-y:auto"></div></div>'
HTML += """<script>
let lastStatus = "", autoOn = false, scalpOn = false, isStopped = true, latestData = null, hoverIdx = -1;
let chartMode = "line", showTs = true, pxPerBar = 10, autoFollow = true, pulsePhase = 0;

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
  document.getElementById('chartTypeBtn').innerText = (chartMode === "line") ? "LINE CHART" : "CANDLE CHART";
  if(latestData) draw(latestData);
}

function toggleTsChart(){
  showTs = !showTs;
  document.getElementById('tsPaneWrap').style.display = showTs ? 'block' : 'none';
  const btn = document.getElementById('tsToggleBtn');
  btn.innerText = showTs ? 'TS CHART: ON' : 'TS CHART: OFF';
  btn.style.background = showTs ? '#0284c7' : '#334155';
  if(latestData && showTs) drawTs(latestData);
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
"""
HTML += """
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

async function toggleAutoStrike(){
  const chk = document.getElementById('autoStChk').checked;
  await fetch('/api/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({auto_strike:chk})});
}

async function toggleAuto(){
  if(isStopped){ alert('Trading is currently STOPPED. Click START first to begin.'); return; }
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
    opt_zone_res:Number(document.getElementById('optZRes').value||0),
    opt_zone_sup:Number(document.getElementById('optZSup').value||0),
    nifty_lots:Number(document.getElementById('nLots').value||1),
    sensex_lots:Number(document.getElementById('sLots').value||1)
  })});
}

async function resetLive(){ await fetch('/api/reset',{method:'POST'}); }

async function toggleStopStart(){
  if(!isStopped){
    if(!confirm('STOP ALL and square off any open live position immediately?')) return;
    beep(330, 0.35);
    await fetch('/api/stop',{method:'POST'});
  } else {
    beep(880, 0.2);
    await fetch('/api/start',{method:'POST'});
  }
}
"""
HTML += """
function draw(d){
  latestData = d;
  const cv = document.getElementById('cv'), wrap = document.getElementById('scrollWrap');
  if(!d.chart || d.chart.length < 2) return;
  const w = Math.max(wrap.clientWidth - 16, d.chart.length * pxPerBar), h = 270, dpr = window.devicePixelRatio || 1;
  cv.style.width = w + 'px'; cv.width = w * dpr; cv.height = h * dpr;
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr,0,0,dpr,0,0);
  const vals = d.chart.flatMap(p => new Array(p.ch || p.ce, p.cl || p.ce, p.ph || p.pe, p.pl || p.pe));
  if(d.sig.ce_mid > 0) vals.push(d.sig.ce_mid);
  if(d.sig.pe_mid > 0) vals.push(d.sig.pe_mid);
  if(d.sig.dir !== 0 && d.sig.sl > 0) vals.push(d.sig.sl);
  if(d.opt_zone_res > 0) vals.push(d.opt_zone_res);
  if(d.opt_zone_sup > 0) vals.push(d.opt_zone_sup);
  const minV = Math.min(...vals)*0.94, maxV = Math.max(...vals)*1.06;
  const toX = i => 12 + (i/(d.chart.length-1))*(w-78);
  const toY = v => 20 + (1 - (v-minV)/Math.max(maxV-minV,1))*(h-42);

  if(d.opt_zone_res > 0){
    const yR = toY(d.opt_zone_res);
    ctx.fillStyle = 'rgba(239, 68, 68, 0.14)';
    ctx.fillRect(12, yR - 7, w - 78, 14);
    ctx.setLineDash(new Array(6, 3)); ctx.strokeStyle = '#ef4444';
    ctx.beginPath(); ctx.moveTo(12, yR); ctx.lineTo(w - 66, yR); ctx.stroke(); ctx.setLineDash(new Array());
    ctx.fillStyle = '#ef4444'; ctx.font = 'bold 9px sans-serif';
    ctx.fillText('RES ' + d.opt_zone_res, w - 64, yR + 3);
  }
  if(d.opt_zone_sup > 0){
    const yS = toY(d.opt_zone_sup);
    ctx.fillStyle = 'rgba(16, 185, 129, 0.14)';
    ctx.fillRect(12, yS - 7, w - 78, 14);
    ctx.setLineDash(new Array(6, 3)); ctx.strokeStyle = '#10b981';
    ctx.beginPath(); ctx.moveTo(12, yS); ctx.lineTo(w - 66, yS); ctx.stroke(); ctx.setLineDash(new Array());
    ctx.fillStyle = '#10b981'; ctx.font = 'bold 9px sans-serif';
    ctx.fillText('SUP ' + d.opt_zone_sup, w - 64, yS + 3);
  }
  if(d.zone_res > 0 || d.zone_sup > 0){
    ctx.fillStyle = 'rgba(56, 189, 248, 0.95)'; ctx.font = 'bold 10px sans-serif';
    ctx.fillText('ZonalEdge ' + d.index + ' Zones -> Res: ' + (d.zone_res || '--') + ' | Sup: ' + (d.zone_sup || '--'), 14, 13);
  }
"""
HTML += """
  ctx.fillStyle = '#94a3b8'; ctx.font = 'bold 10px sans-serif';
  const stepLbl = Math.max(5, Math.round(140 / pxPerBar));
  for(let i=0;i<d.chart.length;i+=stepLbl) ctx.fillText(d.chart[i].t, toX(i)-12, h-6);

  if(chartMode === "candle"){
    const cw = Math.max(3, Math.min(10, pxPerBar * 0.55));
    d.chart.forEach((p, i) => {
      const x = toX(i);
      ctx.strokeStyle = '#10b981'; ctx.fillStyle = p.ce >= p.co ? '#10b981' : '#065f46';
      ctx.beginPath(); ctx.moveTo(x - cw*0.3, toY(p.ch)); ctx.lineTo(x - cw*0.3, toY(p.cl)); ctx.stroke();
      const cy1 = toY(Math.max(p.co, p.ce)), cy2 = toY(Math.min(p.co, p.ce));
      ctx.fillRect(x - cw*0.7, cy1, cw*0.8, Math.max(2, cy2 - cy1));
      ctx.strokeStyle = '#ef4444'; ctx.fillStyle = p.pe >= p.po ? '#ef4444' : '#7f1d1d';
      ctx.beginPath(); ctx.moveTo(x + cw*0.3, toY(p.ph)); ctx.lineTo(x + cw*0.3, toY(p.pl)); ctx.stroke();
      const py1 = toY(Math.max(p.po, p.pe)), py2 = toY(Math.min(p.po, p.pe));
      ctx.fillRect(x - cw*0.1, py1, cw*0.8, Math.max(2, py2 - py1));
    });
  } else {
    const line = (k, c, lw) => { ctx.strokeStyle=c; ctx.lineWidth=lw; ctx.beginPath(); d.chart.forEach((p,i)=>i?ctx.lineTo(toX(i),toY(p[k])):ctx.moveTo(toX(i),toY(p[k]))); ctx.stroke(); };
    line('ce','#10b981',2.5); line('pe','#ef4444',2.5);
  }

  const usedY = new Array();
  const hLine = (v, c, lbl, dash) => {
    if(!v) return;
    const y = toY(v);
    ctx.setLineDash(dash); ctx.strokeStyle = c; ctx.lineWidth = 1.4;
    ctx.beginPath(); ctx.moveTo(12, y); ctx.lineTo(w - 66, y); ctx.stroke(); ctx.setLineDash(new Array());
    let ly = y + 3;
    while(usedY.some(uy => Math.abs(uy - ly) < 11)) ly += 11;
    usedY.push(ly);
    ctx.fillStyle = c; ctx.font = 'bold 9px sans-serif';
    ctx.fillText(lbl, w - 64, ly);
  };
  hLine(d.sig.ce_mid, '#14b8a6', 'CE-M ' + d.sig.ce_mid, new Array(5, 4));
  hLine(d.sig.pe_mid, '#f43f5e', 'PE-M ' + d.sig.pe_mid, new Array(5, 4));
  if(d.sig.dir !== 0 && d.sig.sl > 0){
    hLine(d.sig.sl, '#f59e0b', 'SL ' + d.sig.sl, new Array(2, 2));
  }

  let lastBx = -999, lastRow = 0;
  (d.sig.markers || new Array()).forEach(m => {
    if(m.idx < 0 || m.idx >= d.chart.length) return;
    const x = toX(m.idx), y = toY(m.px);
    ctx.fillStyle = m.clr;
    ctx.beginPath(); ctx.arc(x, y, 4.5, 0, Math.PI*2); ctx.fill();
    ctx.font = 'bold 9px sans-serif';
    const tw = ctx.measureText(m.lbl).width + 8;
    const bx = Math.min(Math.max(4, x - tw/2), w - tw - 68);
    if(Math.abs(bx - lastBx) < 62) lastRow = (lastRow + 1) % 3;
    else lastRow = 0;
    lastBx = bx;
    const offset = lastRow * 16;
    const by = m.above ? Math.max(4, y - 20 - offset) : Math.min(h - 32, y + 7 + offset);
    ctx.fillStyle = m.clr;
    ctx.fillRect(bx, by, tw, 14);
    ctx.fillStyle = '#ffffff';
    ctx.fillText(m.lbl, bx + 4, by + 10);
  });

  if(!d.stopped){
    const lastI = d.chart.length - 1;
    const lx = toX(lastI), lastPt = d.chart[lastI];
    const pulseR = 4 + (pulsePhase % 2) * 2.5;
    ctx.setLineDash(new Array(3, 3)); ctx.strokeStyle = '#22c55e'; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(lx, 16); ctx.lineTo(lx, h - 18); ctx.stroke(); ctx.setLineDash(new Array());
    ctx.fillStyle = '#22c55e';
    ctx.beginPath(); ctx.arc(lx, toY(lastPt.ce), pulseR, 0, Math.PI*2); ctx.fill();
    ctx.beginPath(); ctx.arc(lx, toY(lastPt.pe), pulseR, 0, Math.PI*2); ctx.fill();
    ctx.fillRect(Math.max(4, lx - 52), 2, 54, 13);
    ctx.fillStyle = '#052e16'; ctx.font = 'bold 9px sans-serif';
    ctx.fillText('LIVE ' + lastPt.t, Math.max(6, lx - 50), 11);
  }

  if(hoverIdx >= 0 && hoverIdx < d.chart.length){
    const hx = toX(hoverIdx);
    ctx.setLineDash(new Array(2, 2)); ctx.strokeStyle = '#38bdf8';
    ctx.beginPath(); ctx.moveTo(hx, 8); ctx.lineTo(hx, h - 18); ctx.stroke(); ctx.setLineDash(new Array());
  }

  if(showTs) drawTs(d);
  if(autoFollow && hoverIdx < 0) wrap.scrollLeft = wrap.scrollWidth;
}
"""
HTML += """
function drawTs(d){
  const cv = document.getElementById('tsCv'), wrap = document.getElementById('scrollWrap');
  if(!cv || !d.chart || d.chart.length < 2) return;
  const w = Math.max(wrap.clientWidth - 16, d.chart.length * pxPerBar), h = 145, dpr = window.devicePixelRatio || 1;
  cv.style.width = w + 'px'; cv.width = w * dpr; cv.height = h * dpr;
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr,0,0,dpr,0,0);
  const toX = i => 12 + (i/(d.chart.length-1))*(w-78);
  const toY = v => 14 + (1 - ((v + 100.0) / 200.0)) * (h - 28);

  const ref = (v, c, dash, lbl) => {
    const y = toY(v);
    ctx.setLineDash(dash); ctx.strokeStyle = c; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(12, y); ctx.lineTo(w - 66, y); ctx.stroke(); ctx.setLineDash(new Array());
    ctx.fillStyle = c; ctx.font = 'bold 9px sans-serif'; ctx.fillText(lbl, w - 64, y + 3);
  };
  ref(100, '#64748b', new Array(2, 3), '+100');
  ref(0,   '#94a3b8', new Array(4, 4), '0');
  ref(-100,'#64748b', new Array(2, 3), '-100');

  const tsLine = (k, c) => {
    ctx.strokeStyle = c; ctx.lineWidth = 2; ctx.beginPath();
    d.chart.forEach((p, i) => i ? ctx.lineTo(toX(i), toY(p[k] || 0)) : ctx.moveTo(toX(i), toY(p[k] || 0)));
    ctx.stroke();
  };
  tsLine('ce_ts', '#38bdf8');
  tsLine('pe_ts', '#f43f5e');

  const y0 = toY(0);
  ctx.font = 'bold 9px sans-serif';
  for(let i = 1; i < d.chart.length; i++){
    const prevC = d.chart[i-1].ce_ts || 0, curC = d.chart[i].ce_ts || 0;
    const prevP = d.chart[i-1].pe_ts || 0, curP = d.chart[i].pe_ts || 0;
    const x = toX(i);
    if(prevC <= 0 && curC > 0){
      ctx.fillStyle = '#00d291'; ctx.beginPath(); ctx.arc(x, y0, 4, 0, Math.PI*2); ctx.fill();
      ctx.fillText('CE', x - 6, y0 - 7);
    }
    if(prevP <= 0 && curP > 0){
      ctx.fillStyle = '#f54150'; ctx.beginPath(); ctx.arc(x, y0, 4, 0, Math.PI*2); ctx.fill();
      ctx.fillText('PE', x - 6, y0 + 14);
    }
  }

  if(!d.stopped){
    const lx = toX(d.chart.length - 1);
    ctx.setLineDash(new Array(3, 3)); ctx.strokeStyle = '#22c55e'; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(lx, 6); ctx.lineTo(lx, h - 6); ctx.stroke(); ctx.setLineDash(new Array());
  }

  if(hoverIdx >= 0 && hoverIdx < d.chart.length){
    const hx = toX(hoverIdx);
    ctx.setLineDash(new Array(2, 2)); ctx.strokeStyle = '#38bdf8';
    ctx.beginPath(); ctx.moveTo(hx, 6); ctx.lineTo(hx, h - 6); ctx.stroke(); ctx.setLineDash(new Array());
  }
}
"""
HTML += """
const cvEl = document.getElementById('cv'), tsCvEl = document.getElementById('tsCv'), tipEl = document.getElementById('tip'), wrapEl = document.getElementById('scrollWrap');
wrapEl.addEventListener('scroll', () => {
  autoFollow = (wrapEl.scrollWidth - wrapEl.clientWidth - wrapEl.scrollLeft) < 80;
});

function handleHover(clientX, clientY){
  if(!latestData || !latestData.chart || latestData.chart.length < 2) return;
  const rect = cvEl.getBoundingClientRect();
  const relX = clientX - rect.left;
  const w = rect.width;
  const frac = Math.min(1, Math.max(0, (relX - 12) / Math.max(1, w - 78)));
  hoverIdx = Math.round(frac * (latestData.chart.length - 1));
  const pt = latestData.chart[hoverIdx];
  const mk = (latestData.sig.markers || new Array()).find(m => Math.abs(m.idx - hoverIdx) <= 1);
  let html = '<b>Time: ' + pt.t + ' IST</b><br><span style="color:#10b981">CE: Rs ' + pt.ce + '</span> | <span style="color:#ef4444">PE: Rs ' + pt.pe + '</span>';
  html += '<br><span style="color:#38bdf8">CE TS: ' + pt.ce_ts + '</span> | <span style="color:#f43f5e">PE TS: ' + pt.pe_ts + '</span>';
  if(mk){
    const rPts = (mk.sl - mk.entry).toFixed(1);
    html += '<br><span style="color:#a855f7"><b>' + mk.lbl + '</b> (' + mk.t + ')</span><br>Entry: <b>Rs ' + mk.entry + '</b> | SL: <b style="color:#f59e0b">Rs ' + mk.sl + ' (' + rPts + 'p)</b>';
  } else if(latestData.sig.dir !== 0){
    html += '<br>Entry: <b>Rs ' + latestData.sig.entry + '</b> | SL: <b style="color:#f59e0b">Rs ' + latestData.sig.sl + ' (' + latestData.sig.sl_pts + 'p)</b>';
  } else {
    html += '<br>Entry: <b>--</b> | SL: <b>--</b>';
  }
  tipEl.innerHTML = html;
  tipEl.style.display = 'block';
  tipEl.style.left = Math.min(window.innerWidth - 195, Math.max(8, clientX + 10)) + 'px';
  tipEl.style.top = Math.max(8, clientY - 82) + 'px';
  draw(latestData);
}
new Array(cvEl, tsCvEl).forEach(el => {
  el.addEventListener('mousemove', e => handleHover(e.clientX, e.clientY));
  el.addEventListener('touchstart', e => { if(e.touches.item(0)) handleHover(e.touches.item(0).clientX, e.touches.item(0).clientY); }, {passive:true});
  el.addEventListener('touchmove', e => { if(e.touches.item(0)) handleHover(e.touches.item(0).clientX, e.touches.item(0).clientY); }, {passive:true});
  el.addEventListener('mouseleave', () => { hoverIdx = -1; tipEl.style.display = 'none'; if(latestData) draw(latestData); });
});
"""
HTML += """
async function poll(){
  try{
    pulsePhase += 1;
    const d = await (await fetch('/api/state')).json();
    document.getElementById('upd').innerText = d.last_update;
    document.getElementById('spotTxt').innerText = d.index + ' ' + d.spot.toFixed(2);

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
    document.getElementById('autoStChk').checked = Boolean(d.auto_strike);

    isStopped = Boolean(d.stopped);
    const ssBtn = document.getElementById('stopStartBtn');
    if(isStopped){
      ssBtn.innerText = 'START';
      ssBtn.style.background = '#16a34a';
    } else {
      ssBtn.innerText = 'STOP';
      ssBtn.style.background = '#dc2626';
    }

    const rb = document.getElementById('rotBadge');
    rb.innerText = 'NEXT: ' + (d.next_prod || 'INTRA') + ' (' + (d.strike_trade_count || 0) + '/2)';
    rb.style.background = (d.next_prod === 'MARGIN') ? '#7e22ce' : '#0f766e';
"""
HTML += """
    autoOn = d.auto_trade; scalpOn = d.scalp_on;
    const ms = document.getElementById('modeStrip'), ml = document.getElementById('modeLabel');
    const ab = document.getElementById('autoBtn'), sb = document.getElementById('scalpBtn');
    if(autoOn){
      ms.style.background = '#065f46'; ms.style.color = '#ecfdf5';
      ml.innerText = 'LIVE TRADE MODE - REAL DHAN ORDERS (' + (isSx ? d.sensex_lots + ' S-Lot' : d.nifty_lots + ' N-Lot') + ')';
      ab.innerText = 'LIVE: ON'; ab.style.background = '#16a34a';
      document.getElementById('pnlTitle').innerText = 'LIVE NET P&L (PTS / RS)';
      document.getElementById('ledgerTitle').innerText = 'LIVE TRADES & P&L LEDGER:';
    } else {
      ms.style.background = '#1e3a8a'; ms.style.color = '#dbeafe';
      ml.innerText = 'PAPER TRADE MODE - SIMULATED P&L ONLY (NO REAL ORDERS)';
      ab.innerText = 'PAPER (GO LIVE)'; ab.style.background = '#334155';
      document.getElementById('pnlTitle').innerText = 'PAPER NET P&L (PTS / RS)';
      document.getElementById('ledgerTitle').innerText = 'PAPER TRADES & P&L LEDGER:';
    }

    sb.innerText = scalpOn ? ('SCALP: ON (' + d.scalp_pts + 'pt)') : 'GAMMA/TREND: ON';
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
      slEl.innerText = 'Rs ' + d.sig.entry + ' / Rs ' + d.sig.sl + ' (' + (d.sig.sl_pts >= 0 ? '+' : '') + d.sig.sl_pts + 'p)';
      slEl.style.color = d.sig.sl_pts >= 0 ? '#10b981' : '#f59e0b';
    } else {
      slEl.innerText = 'NO OPEN TRADE';
      slEl.style.color = '#94a3b8';
    }
"""
HTML += """
    const p = d.pnl || {};
    const pk = document.getElementById('pnlKpi');
    pk.innerText = ((p.net_pts||0)>=0?'+':'') + (p.net_pts||0).toFixed(1) + ' pts (Rs ' + (p.net_rs||0) + ')';
    pk.style.color = (p.net_pts||0) >= 0 ? '#10b981' : '#ef4444';
    document.getElementById('wlKpi').innerText = (p.wins||0) + 'W / ' + (p.losses||0) + 'L - Open Rs ' + (p.open_rs||0);
    document.getElementById('ceKpi').innerText = 'Rs ' + d.ce_ltp.toFixed(2) + ' / Rs ' + d.sig.ce_mid.toFixed(2);
    document.getElementById('peKpi').innerText = 'Rs ' + d.pe_ltp.toFixed(2) + ' / Rs ' + d.sig.pe_mid.toFixed(2);

    const es = document.getElementById('exp'), ss = document.getElementById('st');
    const expKey = d.expiries.join(',');
    if(d.expiries.length && es.dataset.k !== expKey){
      es.dataset.k = expKey;
      es.innerHTML = d.expiries.map(x=>'<option>'+x+'</option>').join('');
    }
    if(d.selected_exp && document.activeElement !== es) es.value = d.selected_exp;

    const stKey = d.strikes.join(',');
    if(d.strikes.length && ss.dataset.k !== stKey){
      ss.dataset.k = stKey;
      ss.innerHTML = d.strikes.map(x=>'<option>'+x+'</option>').join('');
    }
    if(d.selected_strike && document.activeElement !== ss) ss.value = String(d.selected_strike);

    document.getElementById('pnlBody').innerHTML = (p.history||new Array()).map(t=>'<tr><td>'+t.in_t+'->'+t.out_t+'</td><td><b>'+t.side+'</b></td><td style="color:#f59e0b">Rs '+t.sl_px+' ('+t.sl_p+'p)</td><td>Rs '+t.in_px+'->Rs '+t.out_px+'</td><td style="color:'+(t.pts>=0?'#10b981':'#ef4444')+'"><b>'+(t.pts>=0?'+':'')+t.pts+'</b></td><td style="color:'+(t.rs>=0?'#10b981':'#ef4444')+'"><b>Rs '+t.rs+'</b></td><td>'+t.tag+'</td></tr>').join('');
    document.getElementById('pills').innerHTML = (d.sig.pills||new Array()).map(x=>'<span class="pill" style="background:'+x.clr+'">'+x.t+' - '+x.txt+'</span>').join('');
    document.getElementById('logs').innerHTML = (d.order_logs||new Array()).join('<br>');
    draw(d);
  }catch(e){}
}
setInterval(poll, 1500);
"""
HTML += '<' + '/script><' + '/body><' + '/html>'

@app.route("/")
def home():
    return render_template_string(HTML)

threading.Thread(target=worker, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
