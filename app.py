import os
import time
import csv
import io
import threading
import requests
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
    "SENSEX": {"spot_id": "51", "idx_exch": "IDX_I", "seg": "NSE_FNO", "step": 100, "tick": 1.00, "lot": 20},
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
    "last_update": "Paste Daily Token & Click Update",
    "ce_ltp": 0.0, "pe_ltp": 0.0,
    "ce_poc": 0.0, "pe_poc": 0.0, "str_tloc": 0.0,
    "dex_summary": {"ce_net": "+0", "pe_net": "+0", "result": "WAITING", "clr": "#64748b", "flow_bars": []},
    "ce_dom": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "pe_dom": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "ce_buy_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "ce_sell_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "pe_buy_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "pe_sell_tf": {"2m": {}, "5m": {}, "15m": {}, "30m": {}, "60m": {}, "day": {}},
    "ce_vp": {}, "pe_vp": {},
    "ce_last_vol": 0, "pe_last_vol": 0,
    "max_ce_vol": 0.0, "max_pe_vol": 0.0,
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

def build_dex_panel(dom_bucket, buy_bucket, sell_bucket, all_tf_dom, ltp, base_tick):
    empty_trap = {
        "has_trap": False,
        "status": "NO TRAP DETECTED",
        "clr": "#94a3b8",
        "band": "--",
        "vol_txt": "0",
        "stop_px": 0.0,
        "stop_note": "Waiting for trapped volume band"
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

    # Dynamic OptionStar band step: ₹1.00 when LTP > 120 (NIFTY), ₹0.50 when LTP <= 120 (₹2.00/₹1.00 SENSEX)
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
            "has_trap": True,
            "status": f"🔴 BUYERS TRAPPED @ {t_px:.2f}–{t_px + band_step:.2f}",
            "clr": "#f85149",
            "band": f"{t_px:.2f}–{t_px + band_step:.2f}",
            "vol_txt": fmt_vol(t_vol),
            "stop_px": stop_lvl,
            "stop_note": f"🛑 TRAP STOP: ₹{stop_lvl:.2f} (Reclaim above breaks bear trap)"
        }
    elif abs(best_below[1]) > 0:
        t_px, t_vol = best_below
        trap_band_px = t_px
        stop_lvl = round(max(0.05, t_px - band_step * 2), 2)
        trap_info = {
            "has_trap": True,
            "status": f"🟢 SELLERS TRAPPED @ {t_px:.2f}–{t_px + band_step:.2f}",
            "clr": "#10b981",
            "band": f"{t_px:.2f}–{t_px + band_step:.2f}",
            "vol_txt": fmt_vol(abs(t_vol)),
            "stop_px": stop_lvl,
            "stop_note": f"🛑 TRAP STOP: ₹{stop_lvl:.2f} (Drop below breaks bull trap)"
        }

    above_ltp = [x for x in items if x[0] > ltp][-12:]
    at_below  = [x for x in items if x[0] <= ltp][:12]
    near = above_ltp + at_below
    if not near:
        near = items[:24]

    abs_sorted = sorted([abs(v) for _, v in near if v != 0], reverse=True)
    if len(abs_sorted) >= 2 and abs_sorted[0] > abs_sorted[1] * 4:
        max_abs = max(abs_sorted[1], 1)
    else:
        max_abs = max(abs_sorted[0], 1) if abs_sorted else 1

    rows = []
    for px, val in near[:26]:
       # pct = int(min(100, round((abs(val) / max_abs) * 100)))
        b_v = grouped_buy.get(px, 0.0)
        s_v = grouped_sell.get(px, 0.0)
        is_add = (px == max_add_item[0] and val > 0)
        is_cut = (px == max_cut_item[0] and val < 0)
        badge = ""
        if is_add:
            badge = f"MAX {fmt_k(val)} ▲ @ {px:.2f}"
        elif is_cut:
            badge = f"MAX {fmt_k(val)} ▼ @ {px:.2f}"
        tooltip = f"{px:.2f} - {px + band_step:.2f} | Buy {fmt_vol(b_v)} · Sell {fmt_vol(s_v)} | Delta {fmt_k(val)}"
        rows.append({
            "px": f"{px:.2f}",
            "val": val,
            "txt": fmt_k(val),
            "tip": tooltip,
            # OptionStar exact rule: ONLY Left-Red when Delta < 0, ONLY Right-Green when Delta > 0
            "neg_pct": int(min(100, round((abs(val) / max_abs) * 100))) if val < 0 else 0,
            "pos_pct": int(min(100, round((abs(val) / max_abs) * 100))) if val > 0 else 0,
            "badge": badge,
            "is_ltp": px <= ltp < (px + band_step),
            "is_add": is_add,
            "is_cut": is_cut,
            "is_trap": trap_band_px is not None and abs(px - trap_band_px) < 0.01,
        })

    tf_nets = {tf_k: fmt_k(sum(all_tf_dom.get(tf_k, {}).values())) for tf_k in ("2m", "5m", "15m", "30m", "60m", "day")}
    return {
        "rows": rows,
        "add": {"px": max_add_item[0], "band": f"{max_add_item[0]:.2f}–{max_add_item[0]+band_step:.2f}", "qty": fmt_k(max_add_item[1])},
        "cut": {"px": max_cut_item[0], "band": f"{max_cut_item[0]:.2f}–{max_cut_item[0]+band_step:.2f}", "qty": fmt_k(max_cut_item[1])},
        "net_txt": fmt_k(net_val),
        "buy_txt": fmt_vol(tot_buy),
        "sell_txt": fmt_vol(tot_sell),
        "trap": trap_info,
        "tf_nets": tf_nets
    }

CSV_CACHE = {"text": ""}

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
            state["last_update"] = f"Fetching {idx_name} Expiries..."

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
                ce_id = int(legs.get("ce", {}).get("security_id", 0) or 0)
                pe_id = int(legs.get("pe", {}).get("security_id", 0) or 0)
                if ce_id > 0 and pe_id > 0:
                    st_dict[str(st_int)] = {"ce_id": ce_id, "pe_id": pe_id}
            if st_dict:
                exp_map[exp_dt] = st_dict

        if spot <= 0:
            spot = 25728.55 if idx_name == "NIFTY" else 84100.0
        atm = int(round(spot / cfg["step"]) * cfg["step"])

        chosen_map = exp_map.get(chosen_exp, {})
        strikes = sorted([int(k) for k in chosen_map.keys() if abs(int(k) - atm) <= cfg["step"] * 12])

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

        pair = chosen_map.get(str(state["selected_strike"]))
        if pair:
            seed_selected_strike(cfg, pair, now_ist)
    except Exception as e:
        with lock:
            state["last_update"] = f"OC Err: {e}"


def seed_selected_strike(cfg, pair, now_ist):
    api = dhan_client["api"]
    study_dt = state.get("study_date", "").strip()
    target_date_str = study_dt if study_dt else now_ist.strftime("%Y-%m-%d")
    f_dt = f"{target_date_str} 09:15:00"
    t_dt = f"{target_date_str} 15:30:00" if study_dt else now_ist.strftime("%Y-%m-%d %H:%M:%S")

    ce_r = api.intraday_minute_data(str(pair["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    pe_r = api.intraday_minute_data(str(pair["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    ce_d = ce_r.get("data", {}) if isinstance(ce_r, dict) else {}
    pe_d = pe_r.get("data", {}) if isinstance(pe_r, dict) else {}

    n = min(len(ce_d.get("close", [])), len(pe_d.get("close", [])))
    step_sz = cfg["tick"]
    tfs = ("2m", "5m", "15m", "30m", "60m", "day")
    ce_dom = {k: {} for k in tfs}
    pe_dom = {k: {} for k in tfs}
    ce_buy_tf = {k: {} for k in tfs}
    ce_sell_tf = {k: {} for k in tfs}
    pe_buy_tf = {k: {} for k in tfs}
    pe_sell_tf = {k: {} for k in tfs}
    str_vp = {}
    flow_bars = []

    max_ce_vol = max_pe_vol = -1.0
    best_ce_poc = best_pe_poc = 0.0
    ce_ltp = pe_ltp = 0.0
    tot_ce_dex = tot_pe_dex = 0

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

        ce_score = cv / (max(ch - cl, step_sz) ** 0.5)
        if ce_score > max_ce_vol:
            max_ce_vol = ce_score
            best_ce_poc = round(round(cc / step_sz) * step_sz, 2)

        pe_score = pv / (max(ph - pl, step_sz) ** 0.5)
        if pe_score > max_pe_vol:
            max_pe_vol = pe_score
            best_pe_poc = round(round(pc / step_sz) * step_sz, 2)

        s_bin = round(round((cc + pc) / 0.1) * 0.1, 2)
        str_vp[s_bin] = str_vp.get(s_bin, 0.0) + (cv + pv)

        ce_del = int(round(((cc - co) / max(ch - cl, step_sz)) * cv))
        pe_del = int(round(((pc - po) / max(ph - pl, step_sz)) * pv))
        tot_ce_dex += ce_del
        tot_pe_dex += pe_del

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

    with lock:
        state["ce_ltp"], state["pe_ltp"] = ce_ltp, pe_ltp
        state["ce_poc"], state["pe_poc"] = best_ce_poc, best_pe_poc
        state["str_tloc"] = max(str_vp, key=str_vp.get) if str_vp else round(best_ce_poc + best_pe_poc, 2)
        state["ce_dom"], state["pe_dom"] = ce_dom, pe_dom
        state["ce_buy_tf"], state["ce_sell_tf"] = ce_buy_tf, ce_sell_tf
        state["pe_buy_tf"], state["pe_sell_tf"] = pe_buy_tf, pe_sell_tf
        state["max_ce_vol"], state["max_pe_vol"] = max_ce_vol, max_pe_vol
        last_flow = flow_bars[-1] if flow_bars else {"res": "NO DATA", "clr": "#64748b"}
        state["dex_summary"] = {
            "ce_net": fmt_k(tot_ce_dex),
            "pe_net": fmt_k(tot_pe_dex),
            "result": last_flow["res"],
            "clr": last_flow["clr"],
            "flow_bars": flow_bars[-16:]
        }
        state["last_update"] = f"{flow_bars[-1]['t']}:00 IST (STUDY)" if (study_dt and flow_bars) else datetime.now(IST).strftime("%H:%M:%S IST")

from dhanhq import marketfeed

def process_live_tick(pkt, step_sz):
    """Processes every millisecond WebSocket Full/Depth packet from Dhan Live Market Feed."""
    sec_id = str(pkt.get("security_id", ""))
    if not sec_id:
        return

    with lock:
        sel = str(state["selected_strike"])
        pair = state["strike_map"].get(sel)
        if not pair:
            return
        if sec_id == str(pair["ce_id"]):
            leg = "ce"
        elif sec_id == str(pair["pe_id"]):
            leg = "pe"
        elif sec_id == str(INDEX_CFG[state["index"]]["spot_id"]):
            sp = float(pkt.get("LTP", 0) or 0)
            if sp > 0:
                state["spot"] = sp
                state["atm"] = int(round(sp / INDEX_CFG[state["index"]]["step"]) * INDEX_CFG[state["index"]]["step"])
            return
        else:
            return

        ltp = float(pkt.get("LTP", 0) or 0)
        ltq = int(pkt.get("LTQ", 0) or 0)
        vol_now = int(pkt.get("volume", 0) or 0)

        # Use true cumulative volume delta (v_diff) so zero traded volume is ever missed
        if vol_now > 0:
            prev_v = state.get(f"{leg}_last_vol", 0)
            true_qty = max(0, vol_now - prev_v) if prev_v > 0 else 0
            state[f"{leg}_last_vol"] = vol_now
        else:
            true_qty = ltq

        if ltp > 0:
            state[f"{leg}_ltp"] = ltp

        # Parse 20-Level Market Depth (or 5-Level if standard packet)
        depth_list = pkt.get("depth", [])
        cb, ca = {}, {}
        best_bid, best_ask = 0.0, 0.0

        if isinstance(depth_list, list) and depth_list:
            for row in depth_list:
                bp = float(row.get("bid_price", 0) or 0)
                bq = int(row.get("bid_quantity", 0) or 0)
                ap = float(row.get("ask_price", 0) or 0)
                aq = int(row.get("ask_quantity", 0) or 0)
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

        # Smooth 15m / 5m rolling decay every minute (never wipes ladder blank at :15/:30/:45)
        now_ist = datetime.now(IST)
        cur_min = now_ist.strftime("%H:%M")
        if state.get(f"{leg}_last_min") != cur_min:
            state[f"{leg}_last_min"] = cur_min
            for k_p in list(state[f"{leg}_dom"]["15m"].keys()):
                state[f"{leg}_dom"]["15m"][k_p] = int(state[f"{leg}_dom"]["15m"][k_p] * 0.90)
            for k_p in list(state[f"{leg}_dom"]["5m"].keys()):
                state[f"{leg}_dom"]["5m"][k_p] = int(state[f"{leg}_dom"]["5m"][k_p] * 0.75)

        # 1. True Tick POC & Mid-Quote / Tick-Rule Aggressor Classification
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



        # 2. 20-Level Order-Book DOM Additions (SB) & Cancellations (SC)
        pb, pa = prev_books[f"{leg}_bid"], prev_books[f"{leg}_ask"]
        if (cb or ca) and (pb or pa):
            for px in set(cb) | set(pb) | set(ca) | set(pa):
                bid_d = cb.get(px, 0) - pb.get(px, 0)
                ask_d = ca.get(px, 0) - pa.get(px, 0)
                book_diff = bid_d - ask_d
                if book_diff != 0:
                    state[f"{leg}_dom"]["day"][px] = state[f"{leg}_dom"]["day"].get(px, 0) + book_diff
        if cb or ca:
            prev_books[f"{leg}_bid"], prev_books[f"{leg}_ask"] = cb, ca

        # Update Straddle TLOC live
        if state["ce_ltp"] > 0 and state["pe_ltp"] > 0:
            if "str_vp" not in state:
                state["str_vp"] = {}
            s_px = round(round((state["ce_ltp"] + state["pe_ltp"]) / 0.1) * 0.1, 2)
            state["str_vp"][s_px] = state["str_vp"].get(s_px, 0) + max(1, ltq)
            state["str_tloc"] = max(state["str_vp"], key=state["str_vp"].get)

        state["last_update"] = datetime.now(IST).strftime("%H:%M:%S IST (WS LIVE)")


def poll_worker():
    """Streams Dhan v2 Live Market Feed WebSocket (Full Tick + 20-Level Depth) in real time."""
    active_sub = None
    feed = None

    while True:
        try:
            with lock:
                tok = dhan_client["token"]
                idx = state["index"]
                cfg = INDEX_CFG[idx]
                sel = str(state["selected_strike"])
                s_map = dict(state["strike_map"])
                study_dt = state.get("study_date", "").strip()

            # Pause live WebSocket processing when user explicitly picks a past Study Date
            if not tok or study_dt or sel not in s_map:
                time.sleep(1.5)
                continue

            pair = s_map[sel]
            sub_key = (tok, idx, pair["ce_id"], pair["pe_id"])

            # Re-subscribe immediately whenever Token, Index, Expiry, or Strike changes
            if sub_key != active_sub:
                if feed:
                    try:
                        feed.close_connection()
                    except Exception:
                        pass
                from dhanhq import DhanContext, MarketFeed
                feed_seg = 2 if idx == "NIFTY" else 8   # 2 = NSE_FNO, 8 = BSE_FNO
                instruments = [
                    (0, str(cfg["spot_id"]), 21),       # 0 = IDX, 21 = Full Tick Packet
                    (feed_seg, str(pair["ce_id"]), 21),
                    (feed_seg, str(pair["pe_id"]), 21),
                ]
                feed = MarketFeed(DhanContext(CLIENT_ID, tok), instruments, "v2")

                active_sub = sub_key
                with lock:
                    state["last_update"] = "WS Connected · Streaming Live Ticks..."

            feed.run_forever()
            pkt = feed.get_data()
            if pkt and isinstance(pkt, dict):
                process_live_tick(pkt, cfg["tick"])

        except Exception as e:
            active_sub = None
            with lock:
                state["last_update"] = f"WS Reconnecting... ({str(e)[:28]})"
            time.sleep(2.0)


@app.route("/")
def index():
    return render_template_string(HTML_PAGE)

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
        return jsonify({
            "index": state["index"],
            "spot": state["spot"],
            "atm": state["atm"],
            "selected_strike": state["selected_strike"],
            "strikes": state["strikes"],
            "expiries": state["expiries"],
            "selected_exp": state["selected_exp"],
            "last_update": state["last_update"],
            "ce_ltp": state["ce_ltp"],
            "pe_ltp": state["pe_ltp"],
            "ce_poc": state["ce_poc"],
            "pe_poc": state["pe_poc"],
            "str_tloc": state["str_tloc"],
            "ce_dom_full": ce_dom_full,
            "pe_dom_full": pe_dom_full,
            "ce_panel": ce_dex_15m,
            "pe_panel": pe_dex_15m,
            "dex": state["dex_summary"],
        })

HTML_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>OptionStar-Lite · Clean Pro Terminal</title>
<style>
  * { box-sizing: border-box; }
  body { margin:0; font-family:'Segoe UI',Inter,Arial,sans-serif; background:#0b0f17; color:#f1f5f9; height:100vh; display:flex; flex-direction:column; overflow:hidden; }
  @keyframes blinkPulse {
    0%, 100% { background:#facc15 !important; color:#000 !important; box-shadow:0 0 10px #facc15; }
    50%      { background:#fef08a !important; color:#000 !important; box-shadow:none; }
  }
  .blink-hit { animation: blinkPulse 0.75s infinite; font-weight:900 !important; }

  .topbar { display:flex; align-items:center; justify-content:space-between; background:#111827; border-bottom:1px solid #1f2937; padding:6px 12px; font-size:12px; flex-shrink:0; }
  .brand { display:flex; align-items:center; gap:8px; font-weight:800; font-size:14px; color:#38bdf8; }
  .spot-pill { background:#facc15; color:#000; padding:2px 8px; border-radius:4px; font-weight:900; font-size:12px; }
  .controls { display:flex; align-items:center; gap:5px; }
  input, select, button { background:#1e293b; color:#f8fafc; border:1px solid #334155; padding:4px 7px; border-radius:4px; font-size:12px; font-weight:600; }
  .btn-go { background:#10b981; color:#000; border:none; font-weight:800; cursor:pointer; }
  .btn-go:hover { background:#34d399; }
  .live-tag { background:#2563eb; color:#fff; padding:3px 7px; border-radius:4px; font-weight:800; font-size:11px; }

  .kpi-strip { display:grid; grid-template-columns:1fr 1fr 1fr 1.25fr 1.25fr; gap:8px; padding:6px 12px; background:#0f172a; border-bottom:1px solid #1e293b; flex-shrink:0; }
  .kpi { background:#111827; border:1px solid #1e293b; border-radius:6px; padding:5px 10px; display:flex; flex-direction:column; justify-content:center; }
  .kpi-lbl { font-size:10px; color:#94a3b8; font-weight:700; letter-spacing:0.5px; text-transform:uppercase; }
  .kpi-row { display:flex; align-items:baseline; justify-content:space-between; margin-top:2px; }
  .kpi-num { font-size:18px; font-weight:900; }
  .kpi-sub { font-size:11px; font-weight:700; color:#cbd5e1; }
  .dom-pills { display:grid; grid-template-columns:1fr 1fr; gap:4px; margin-top:3px; }
  .dom-pill { padding:3px 6px; border-radius:4px; font-size:11px; font-weight:800; text-align:center; }

  .dex-grid { flex:1; display:grid; grid-template-columns:1fr 1fr; gap:10px; padding:8px 12px; min-height:0; }
  .dex-panel { background:#111827; border:1px solid #1f2937; border-radius:8px; display:flex; flex-direction:column; min-height:0; overflow:hidden; }
  .dex-top { padding:7px 10px; background:#161e2e; border-bottom:1px solid #1f2937; flex-shrink:0; }
  .dex-title-row { display:flex; justify-content:space-between; align-items:center; font-size:13px; font-weight:900; }
  .dex-meta { display:flex; justify-content:space-between; font-size:11px; color:#94a3b8; margin-top:2px; font-weight:600; }
  .trap-banner { margin-top:5px; padding:4px 8px; border-radius:4px; font-size:11px; font-weight:800; background:#1e293b; display:flex; justify-content:space-between; }

  .ladder-scroll { flex:1; overflow-y:auto; padding:3px 6px; }
  .l-row { display:grid; grid-template-columns:1fr 62px 1fr 56px; align-items:center; height:22px; border-bottom:1px solid #1e293b33; gap:3px; }
  .l-left { display:flex; justify-content:flex-end; align-items:center; height:15px; background:#1e293b44; border-radius:2px 0 0 2px; position:relative; }
  .l-right { display:flex; justify-content:flex-start; align-items:center; height:15px; background:#1e293b44; border-radius:0 2px 2px 0; position:relative; }
  .bar-neg { background:#ef4444; height:100%; border-radius:2px 0 0 2px; }
  .bar-pos { background:#10b981; height:100%; border-radius:0 2px 2px 0; }
  .l-px { text-align:center; font-size:12px; font-weight:800; color:#e2e8f0; border-left:1px solid #334155; border-right:1px solid #334155; }
  .l-val { text-align:right; font-size:11px; font-weight:700; color:#94a3b8; }
  .tag-buy { position:absolute; left:4px; background:#059669ee; color:#fff; font-size:10px; font-weight:900; padding:0 5px; border-radius:3px; white-space:nowrap; z-index:2; }
  .tag-sell { position:absolute; right:4px; background:#dc2626ee; color:#fff; font-size:10px; font-weight:900; padding:0 5px; border-radius:3px; white-space:nowrap; z-index:2; }
  .row-ltp { background:#facc15 !important; color:#000 !important; border-radius:3px; }
  .row-ltp .l-px, .row-ltp .l-val { color:#000 !important; font-weight:900; }
  .row-trap { background:#7f1d1d55; border:1px dashed #ef4444; }

  .dex-foot { padding:6px 10px; background:#161e2e; border-top:1px solid #1f2937; flex-shrink:0; }
  .stop-bar { font-size:12px; font-weight:900; padding:4px 8px; border-radius:4px; text-align:center; margin-bottom:5px; }
  .tf-row { display:grid; grid-template-columns:repeat(6, 1fr); gap:4px; text-align:center; }
  .tf-pill { padding:3px 2px; border-radius:4px; font-size:10px; font-weight:800; }

  .flow-bar { display:flex; align-items:center; gap:5px; padding:4px 12px; background:#111827; border-top:1px solid #1f2937; font-size:11px; overflow-x:auto; white-space:nowrap; flex-shrink:0; }
  .f-chip { padding:2px 6px; border-radius:3px; font-weight:800; color:#000; font-size:10px; }
</style>
</head>
<body>
<div class="topbar">
  <div class="brand">
    <span>OptionStar-Lite</span>
    <span class="spot-pill" id="spotTxt">NIFTY 0.00</span>
    <span id="atmTxt" style="color:#94a3b8;font-size:12px;">ATM: 0</span>
  </div>
  <div class="controls">
    <input id="tokIn" type="password" placeholder="Paste Dhan Token..." style="width:145px;">
    <button class="btn-go" onclick="saveToken()">Connect</button>
    <select id="idxSel" onchange="pushCfg()"><option value="NIFTY">NIFTY</option><option value="SENSEX">SENSEX</option></select>
    <select id="expSel" onchange="pushCfg()"></select>
    <select id="stSel" onchange="pushCfg()"></select>
    <select id="winSel"><option value="15m" selected>15m DEX</option><option value="5m">5m DEX</option><option value="2m">2m DEX</option><option value="30m">30m DEX</option><option value="60m">60m DEX</option><option value="day">Day DEX</option></select>
    <input id="dtIn" type="date" onchange="pushCfg()" title="Leave blank for Live Market">
    <span class="live-tag" id="updTxt">OFFLINE</span>
  </div>
</div>

<div class="kpi-strip">
  <div class="kpi">
    <div class="kpi-lbl">CALL POC · LTP</div>
    <div class="kpi-row"><span class="kpi-num" style="color:#10b981;" id="cePocVal">0.00</span><span class="kpi-sub" id="ceLtpVal">₹0.00</span></div>
  </div>
  <div class="kpi">
    <div class="kpi-lbl">PUT POC · LTP</div>
    <div class="kpi-row"><span class="kpi-num" style="color:#ef4444;" id="pePocVal">0.00</span><span class="kpi-sub" id="peLtpVal">₹0.00</span></div>
  </div>
  <div class="kpi">
    <div class="kpi-lbl">STRADDLE TLOC · FLOW</div>
    <div class="kpi-row"><span class="kpi-num" style="color:#facc15;" id="tlocVal">0.00</span><span class="kpi-sub" id="dexResVal">WAIT</span></div>
  </div>
  <div class="kpi">
    <div class="kpi-lbl">FULL DAY DOM · CALL (CE)</div>
    <div class="dom-pills">
      <div class="dom-pill" style="background:#059669;color:#fff;" id="ceAddCell">ADD 0.00</div>
      <div class="dom-pill" style="background:#d97706;color:#000;" id="ceCutCell">CUT 0.00</div>
    </div>
  </div>
  <div class="kpi">
    <div class="kpi-lbl">FULL DAY DOM · PUT (PE)</div>
    <div class="dom-pills">
      <div class="dom-pill" style="background:#dc2626;color:#fff;" id="peAddCell">ADD 0.00</div>
      <div class="dom-pill" style="background:#d97706;color:#000;" id="peCutCell">CUT 0.00</div>
    </div>
  </div>
</div>

<div class="dex-grid">
  <div class="dex-panel" id="ceBox"></div>
  <div class="dex-panel" id="peBox"></div>
</div>

<div class="flow-bar">
  <span style="color:#94a3b8;font-weight:800;">FLOW:</span>
  <div id="flowStrip" style="display:flex;gap:4px;"></div>
</div>
<script>
async function saveToken(){
  const t = document.getElementById('tokIn').value;
  await fetch('/api/token', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token:t})});
}
async function pushCfg(){
  await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({
    index: document.getElementById('idxSel').value,
    expiry: document.getElementById('expSel').value || "",
    strike: document.getElementById('stSel').value || 0,
    study_date: document.getElementById('dtIn').value
  })});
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

    const badge = r.is_add
      ? `<span class="tag-buy ${r.is_ltp ? 'blink-hit' : ''}">MAX ${r.txt} ▲</span>`
      : (r.is_cut ? `<span class="tag-sell ${r.is_ltp ? 'blink-hit' : ''}">MAX ${r.txt} ▼</span>` : '');

    return `<div class="${cls}" title="${r.tip}">
      <div class="l-left">${r.is_cut ? badge : ''}<div class="bar-neg" style="width:${r.neg_pct}%"></div></div>
      <div class="l-px">${r.px}</div>
      <div class="l-right"><div class="bar-pos" style="width:${r.pos_pct}%"></div>${r.is_add ? badge : ''}</div>
      <div class="l-val" style="color:${r.is_trap ? '#f87171' : (r.is_add ? '#34d399' : '#f87171')};">${r.is_trap ? 'TRAP' : (r.is_add ? 'MAX BUY' : (r.is_cut ? 'MAX SELL' : ''))}</div>

    </div>`;
  }).join('');

  const tfs = ['2m','5m','15m','30m','60m','day'].map(k => {
    const valStr = (p.tf_nets||{})[k] || '+0';
    const isNeg = valStr.startsWith('-');
    const isZero = valStr === '+0' || valStr === '0';
    const bg = isZero ? '#1e293b' : (isNeg ? '#991b1b' : '#065f46');
    const clr = isZero ? '#94a3b8' : '#ffffff';
    return `<div class="tf-pill" style="background:${bg};color:${clr};">${k.toUpperCase()}: ${valStr}</div>`;
  }).join('');

  const trapHit = (p.rows || []).some(r => r.is_ltp && r.is_trap);
  const stopBg = p.trap.clr === '#10b981' ? '#065f46' : '#7f1d1d';

  el.innerHTML = `
    <div class="dex-top">
      <div class="dex-title-row">
        <span style="color:${accent};">${title}</span>
        <span>Net <b style="color:${p.net_txt.startsWith('-')?'#f87171':'#34d399'};">${p.net_txt}</b> · Buy ${p.buy_txt} / Sell ${p.sell_txt}</span>
      </div>
      <div class="dex-meta">
        <span style="color:#34d399;">▲ Max Buy: ${p.add.band} (${p.add.qty})</span>
        <span style="color:#f87171;">▼ Max Sell: ${p.cut.band} (${p.cut.qty})</span>
      </div>
      <div class="trap-banner ${trapHit ? 'blink-hit' : ''}" style="color:${p.trap.clr};border-left:3px solid ${p.trap.clr};">
        <span>${p.trap.status}</span><span>Vol: ${p.trap.vol_txt}</span>
      </div>
    </div>
    <div class="ladder-scroll">${rowsHtml}</div>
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
    document.getElementById('cePocVal').innerText = d.ce_poc.toFixed(2);
    document.getElementById('pePocVal').innerText = d.pe_poc.toFixed(2);
    document.getElementById('ceLtpVal').innerText = `LTP ₹${d.ce_ltp.toFixed(2)}`;
    document.getElementById('peLtpVal').innerText = `LTP ₹${d.pe_ltp.toFixed(2)}`;
    document.getElementById('tlocVal').innerText = d.str_tloc.toFixed(2);

    document.getElementById('ceAddCell').innerText = `ADD ${d.ce_dom_full.add.px.toFixed(2)} (${d.ce_dom_full.add.qty})`;
    document.getElementById('ceCutCell').innerText = `CUT ${d.ce_dom_full.cut.px.toFixed(2)} (${d.ce_dom_full.cut.qty})`;
    document.getElementById('peAddCell').innerText = `ADD ${d.pe_dom_full.add.px.toFixed(2)} (${d.pe_dom_full.add.qty})`;
    document.getElementById('peCutCell').innerText = `CUT ${d.pe_dom_full.cut.px.toFixed(2)} (${d.pe_dom_full.cut.qty})`;

    document.getElementById('dexResVal').innerText = d.dex.result;
    document.getElementById('dexResVal').style.color = d.dex.clr || '#cbd5e1';

    const expSel = document.getElementById('expSel');
    if (d.expiries && d.expiries.length && expSel.options.length !== d.expiries.length){
      expSel.innerHTML = d.expiries.map(e => `<option value="${e}" ${e===d.selected_exp?'selected':''}>${e}</option>`).join('');
    }
    const stSel = document.getElementById('stSel');
    if (d.strikes && d.strikes.length && stSel.options.length !== d.strikes.length){
      stSel.innerHTML = d.strikes.map(s => `<option value="${s}" ${s===d.selected_strike?'selected':''}>${s}</option>`).join('');
    }
    renderDexCol('ceBox', `${d.selected_strike} CE · DEX Profile`, '#10b981', d.ce_panel);
    renderDexCol('peBox', `${d.selected_strike} PE · DEX Profile`, '#ef4444', d.pe_panel);
    document.getElementById('flowStrip').innerHTML = (d.dex.flow_bars || []).map(b =>
      `<span class="f-chip" style="background:${b.clr};">${b.t} ${b.res}</span>`
    ).join('');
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


