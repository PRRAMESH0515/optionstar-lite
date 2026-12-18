import os
import time
import threading
import warnings
from datetime import datetime, timedelta, timezone
from flask import Flask, jsonify, render_template_string, request
from dhanhq import dhanhq, DhanContext
import pandas as pd

warnings.filterwarnings("ignore", category=pd.errors.DtypeWarning)

CLIENT_ID    = os.environ.get("CLIENT_ID", "1108455254")
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "YOUR_ACCESS_TOKEN")
IST          = timezone(timedelta(hours=5, minutes=30))

INDEX_CFG = {
    "NIFTY":  {"spot_id": "13", "step": 50,  "idx_exch": "IDX_I", "fno_exch": "NSE", "seg": "NSE_FNO"},
    "SENSEX": {"spot_id": "51", "step": 100, "idx_exch": "IDX_I", "fno_exch": "BSE", "seg": "BSE_FNO"},
}

app = Flask(__name__)
lock = threading.Lock()
dhan_client = {"api": dhanhq(DhanContext(CLIENT_ID, ACCESS_TOKEN))}

state = {
    "index": "NIFTY",
    "study_date": "",
    "spot": 0.0,
    "atm": 0,
    "selected_strike": 0,
    "available_strikes": [],
    "strike_map": {},
    "power_rows": [],
    "ce_ltp": 0.0,
    "pe_ltp": 0.0,
    "ce_bid_pct": 50,
    "pe_bid_pct": 50,
    "ce_poc": 0.0,
    "pe_poc": 0.0,
    "str_tloc": 0.0,
    "ce_day_dom": {}, "pe_day_dom": {},
    "ce_2m_dom": {},  "pe_2m_dom": {},
    "ce_5m_dom": {},  "pe_5m_dom": {},
    "ce_15m_dom": {}, "pe_15m_dom": {},
    "ce_30m_dom": {}, "pe_30m_dom": {},
    "ce_60m_dom": {}, "pe_60m_dom": {},
    "chart": {"times": [], "ce_o": [], "ce_h": [], "ce_l": [], "ce": [], "pe_o": [], "pe_h": [], "pe_l": [], "pe": [], "ce_vwap": [], "pe_vwap": [], "signals": []},
    "b2": None, "b5": None, "b15": None, "b30": None, "b60": None,
    "last_update": "Waiting for Token...",
}
prev_books = {"ce_bid": {}, "ce_ask": {}, "pe_bid": {}, "pe_ask": {}}
scrip_cache = {"df": None}

def init_index(index_name="NIFTY", custom_strike=None):
    try:
        api = dhan_client["api"]
        cfg = INDEX_CFG[index_name]
       
        if scrip_cache["df"] is None:
           df = api.fetch_security_list("compact")
           if not isinstance(df, pd.DataFrame):
              with lock:
                 state["last_update"] = "Scrip Master Busy - Retry in 2s"
              return False
           df.columns = [str(c).strip() for c in df.columns]
           scrip_cache["df"] = df
        else:
            df = scrip_cache["df"]

        now_ist = datetime.now(IST)
        study_dt = state.get("study_date", "").strip()
        if study_dt:
            to_dt, from_dt = f"{study_dt} 15:30:00", f"{study_dt} 09:15:00"
        else:
            to_dt = now_ist.strftime("%Y-%m-%d %H:%M:%S")
            from_dt = (now_ist - timedelta(days=4)).strftime("%Y-%m-%d 09:15:00")

        s_resp = api.intraday_minute_data(cfg["spot_id"], cfg["idx_exch"], "INDEX", from_dt, to_dt)
        s_data = s_resp.get("data", {}) if isinstance(s_resp, dict) else {}
        closes = s_data.get("close", []) if isinstance(s_data, dict) else []
        if not closes:
            if state.get("spot", 0) > 0 and state.get("strike_map"):
                spot = state["spot"]
            else:
                with lock:
                    state["last_update"] = "Token Expired - Paste Fresh Token Above"
                return False
        else:
            spot = float(closes[-1])
        
        atm = int(round(spot / cfg["step"]) * cfg["step"])
        sel_strike = int(custom_strike) if custom_strike else atm

        opt = df[(df["SEM_EXM_EXCH_ID"] == cfg["fno_exch"]) &
                 (df["SEM_INSTRUMENT_NAME"] == "OPTIDX") &
                 (df["SEM_CUSTOM_SYMBOL"].astype(str).str.startswith(index_name + " "))].copy()
        opt["strike"] = pd.to_numeric(opt["SEM_STRIKE_PRICE"], errors="coerce")
        opt = opt.dropna(subset=["strike"]).copy()
        opt["strike"] = opt["strike"].astype(int)
        opt["expiry_dt"] = pd.to_datetime(opt["SEM_EXPIRY_DATE"], errors="coerce")
        opt = opt[opt["expiry_dt"] >= pd.to_datetime(now_ist.date())].sort_values("expiry_dt")

        nearest_exp = opt["expiry_dt"].iloc[0]
        exp_df = opt[opt["expiry_dt"] == nearest_exp]

        strikes_list = [atm + k * cfg["step"] for k in range(-6, 7)]
        s_map = {}
        for st in strikes_list:
            sub = exp_df[exp_df["strike"] == st]
            ce_sub = sub[sub["SEM_OPTION_TYPE"] == "CE"]
            pe_sub = sub[sub["SEM_OPTION_TYPE"] == "PE"]
            if not ce_sub.empty and not pe_sub.empty:
                s_map[str(st)] = {
                    "ce_id": int(ce_sub.iloc[0]["SEM_SMST_SECURITY_ID"]),
                    "pe_id": int(pe_sub.iloc[0]["SEM_SMST_SECURITY_ID"]),
                    "ce_name": str(ce_sub.iloc[0]["SEM_CUSTOM_SYMBOL"]),
                    "pe_name": str(pe_sub.iloc[0]["SEM_CUSTOM_SYMBOL"]),
                }

        if str(sel_strike) not in s_map and s_map:
            sel_strike = int(list(s_map.keys())[len(s_map) // 2])

        with lock:
            state["index"] = index_name
            state["spot"] = spot
            state["atm"] = atm
            state["selected_strike"] = sel_strike
            state["available_strikes"] = [int(k) for k in s_map.keys()]
            state["strike_map"] = s_map
            for k in ["ce_day_dom", "pe_day_dom", "ce_2m_dom", "pe_2m_dom", "ce_5m_dom", "pe_5m_dom", "ce_15m_dom", "pe_15m_dom", "ce_30m_dom", "pe_30m_dom", "ce_60m_dom", "pe_60m_dom"]:
                state[k].clear()
            prev_books.update({"ce_bid": {}, "ce_ask": {}, "pe_bid": {}, "pe_ask": {}})

        seed_selected_strike(cfg, s_map[str(sel_strike)], now_ist)
        return True
    except Exception as e:
        with lock:
            state["last_update"] = f"Init Waiting: {e}"
        return False
def seed_selected_strike(cfg, pair, now_ist):
    api = dhan_client["api"]
    study_dt = state.get("study_date", "").strip()
    if study_dt:
        f_dt, t_dt = f"{study_dt} 09:15:00", f"{study_dt} 15:30:00"
    else:
        today_str = now_ist.strftime("%Y-%m-%d")
        f_dt, t_dt = f"{today_str} 09:15:00", now_ist.strftime("%Y-%m-%d %H:%M:%S")

    ce_r = api.intraday_minute_data(str(pair["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    pe_r = api.intraday_minute_data(str(pair["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
    ce_d = ce_r.get("data", {}) if isinstance(ce_r, dict) else {}
    pe_d = pe_r.get("data", {}) if isinstance(pe_r, dict) else {}

    n = min(len(ce_d.get("close", [])), len(pe_d.get("close", [])))
    times, ce_o, ce_h, ce_l, ce_c, pe_o, pe_h, pe_l, pe_c, ce_v, pe_v, signals = [], [], [], [], [], [], [], [], [], [], [], []
    ce_vol_prof, pe_vol_prof, str_vol_prof = {}, {}, {}
    sum_ce_pv = sum_ce_v = sum_pe_pv = sum_pe_v = 0.0
    active_dir = 0
    step_sz = 1.0 if state["index"] == "SENSEX" else 0.25

    target_date_str = study_dt if study_dt else now_ist.strftime("%Y-%m-%d")

    for i in range(n):
        dt_bar = datetime.fromtimestamp(ce_d["timestamp"][i], tz=IST)
        if dt_bar.strftime("%Y-%m-%d") != target_date_str:
            continue
        hm = dt_bar.hour * 60 + dt_bar.minute
        if hm < (9 * 60 + 15) or hm > (15 * 60 + 29):
            continue

        ts = dt_bar.strftime("%H:%M")
        co, ch, cl, cc, cv = float(ce_d["open"][i]), float(ce_d["high"][i]), float(ce_d["low"][i]), float(ce_d["close"][i]), float(ce_d["volume"][i] or 1)
        po, ph, pl, pc, pv = float(pe_d["open"][i]), float(pe_d["high"][i]), float(pe_d["low"][i]), float(pe_d["close"][i]), float(pe_d["volume"][i] or 1)
        sum_ce_pv += cc * cv; sum_ce_v += cv
        sum_pe_pv += pc * pv; sum_pe_v += pv
        cvw = round(sum_ce_pv / sum_ce_v, 2)
        pvw = round(sum_pe_pv / sum_pe_v, 2)

        times.append(ts)
        ce_o.append(co); ce_h.append(ch); ce_l.append(cl); ce_c.append(cc)
        pe_o.append(po); pe_h.append(ph); pe_l.append(pl); pe_c.append(pc)
        ce_v.append(cvw); pe_v.append(pvw)

        # 1. Pure Single-Day (09:15 - 15:29) Volume Profile in ₹0.25 NIFTY / ₹1.00 SENSEX steps
        lo_b = round(cl / step_sz) * step_sz
        hi_b = round(ch / step_sz) * step_sz
        steps_c = max(1, int(round((hi_b - lo_b) / step_sz)) + 1)
        for s_i in range(steps_c):
            b_k = round(lo_b + s_i * step_sz, 2)
            ce_vol_prof[b_k] = ce_vol_prof.get(b_k, 0.0) + (cv / steps_c)

        plo_b = round(pl / step_sz) * step_sz
        phi_b = round(ph / step_sz) * step_sz
        steps_p = max(1, int(round((phi_b - plo_b) / step_sz)) + 1)
        for s_i in range(steps_p):
            b_k = round(plo_b + s_i * step_sz, 2)
            pe_vol_prof[b_k] = pe_vol_prof.get(b_k, 0.0) + (pv / steps_p)

        s_bin = round(round((cc + pc) / 0.1) * 0.1, 2)
        str_vol_prof[s_bin] = str_vol_prof.get(s_bin, 0.0) + (cv + pv)


        if cc > pc + 10.0 and cc > cvw and pc < pvw and active_dir != 1:
            active_dir = 1
            signals.append({"x": ts, "y": cc, "text": f"▲ BUY CE ₹{cc}", "color": "#00c896"})
        elif pc > cc + 10.0 and pc > pvw and cc < cvw and active_dir != -1:
            active_dir = -1
            signals.append({"x": ts, "y": pc, "text": f"▼ BUY PE ₹{pc}", "color": "#f85149"})

        # 2. Institutional Demand (MAX ADD at Candle Low) & Supply (MAX CUT at Candle High)
        ce_net_delta = int(round(((cc - co) / max(ch - cl, step_sz)) * cv))
        pe_net_delta = int(round(((pc - po) / max(ph - pl, step_sz)) * pv))
        ce_dom_px = f"{round((cl if ce_net_delta >= 0 else ch) / step_sz) * step_sz:.2f}"
        pe_dom_px = f"{round((pl if pe_net_delta >= 0 else ph) / step_sz) * step_sz:.2f}"

        state["ce_day_dom"][ce_dom_px] = state["ce_day_dom"].get(ce_dom_px, 0) + ce_net_delta
        state["pe_day_dom"][pe_dom_px] = state["pe_day_dom"].get(pe_dom_px, 0) + pe_net_delta

        rem = n - 1 - i
        for mins, b_key in [(2, "2m"), (5, "5m"), (15, "15m"), (30, "30m"), (60, "60m")]:
            if rem < mins:
                state[f"ce_{b_key}_dom"][ce_dom_px] = state[f"ce_{b_key}_dom"].get(ce_dom_px, 0) + ce_net_delta
                state[f"pe_{b_key}_dom"][pe_dom_px] = state[f"pe_{b_key}_dom"].get(pe_dom_px, 0) + pe_net_delta

    with lock:
        if ce_c:
            state["ce_ltp"] = ce_c[-1]
            state["pe_ltp"] = pe_c[-1]
        if ce_vol_prof:
            state["ce_poc"]   = max(ce_vol_prof, key=ce_vol_prof.get)
            state["pe_poc"]   = max(pe_vol_prof, key=pe_vol_prof.get)
            state["str_tloc"] = max(str_vol_prof, key=str_vol_prof.get)
            state["ce_vp"]    = ce_vol_prof
            state["pe_vp"]    = pe_vol_prof
            state["str_vp"]   = str_vol_prof

        state["chart"] = {
            "times": times,
            "ce_o": ce_o, "ce_h": ce_h, "ce_l": ce_l, "ce": ce_c,
            "pe_o": pe_o, "pe_h": pe_h, "pe_l": pe_l, "pe": pe_c,
            "ce_vwap": ce_v, "pe_vwap": pe_v, "signals": signals
        }

        if state.get("study_date") and ce_c and pe_c:
            center_st = state["selected_strike"]
            hist_rows = []
            for k in range(-2, 3):
                st_k = center_st + k * cfg["step"]
                pk = state["strike_map"].get(str(st_k))
                if not pk:
                    continue
                if k == 0:
                    cl_v, pl_v = ce_c[-1], pe_c[-1]
                    cv_sum = sum(float(x or 0) for x in ce_d.get("volume", [1]))
                    pv_sum = sum(float(x or 0) for x in pe_d.get("volume", [1]))
                else:
                    time.sleep(0.45)
                    c_r = api.intraday_minute_data(str(pk["ce_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
                    time.sleep(0.45)
                    p_r = api.intraday_minute_data(str(pk["pe_id"]), cfg["seg"], "OPTIDX", f_dt, t_dt)
                    c_s = c_r.get("data", {}) if isinstance(c_r, dict) else {}
                    p_s = p_r.get("data", {}) if isinstance(p_r, dict) else {}
                    if not (isinstance(c_s, dict) and c_s.get("close") and isinstance(p_s, dict) and p_s.get("close")):
                        continue
                    cl_v, pl_v = float(c_s["close"][-1]), float(p_s["close"][-1])
                    cv_sum = sum(float(x or 0) for x in c_s.get("volume", [1]))
                    pv_sum = sum(float(x or 0) for x in p_s.get("volume", [1]))
                c_p = int(round((cv_sum / max(cv_sum + pv_sum, 1.0)) * 100))
                hist_rows.append({
                    "tag": "ATM" if st_k == state["atm"] else ("SEL" if k == 0 else f"{k:+d}"),
                    "strike": st_k, "ce_ltp": cl_v, "pe_ltp": pl_v,
                    "ce_oi": int(cv_sum), "pe_oi": int(pv_sum),
                    "ce_pwr": c_p, "pe_pwr": 100 - c_p,
                    "winner": "CALL" if c_p >= (100 - c_p) else "PUT"
                })
            state["power_rows"] = hist_rows
            if times:
                state["last_update"] = f"{times[-1]}:00 IST (STUDY)"


def poll_worker():
    while True:
        try:
            with lock:
                idx = state["index"]
                cfg = INDEX_CFG[idx]
                atm = state["atm"]
                sel = str(state["selected_strike"])
                s_map = dict(state["strike_map"])
                if state.get("study_date"):
                    time.sleep(2.0)
                    continue

            if sel not in s_map:
                init_index(idx)
                time.sleep(2.0)
                continue

            center_st = int(sel) if sel.isdigit() else atm
            target_strikes = [center_st + k * cfg["step"] for k in range(-2, 3)]

            sec_ids = set()
            for st in target_strikes:
                pair = s_map.get(str(st))
                if pair:
                    sec_ids.add(pair["ce_id"])
                    sec_ids.add(pair["pe_id"])

            api = dhan_client["api"]
            resp = api.quote_data(securities={
                cfg["seg"]: list(sec_ids),
                cfg["idx_exch"]: [int(cfg["spot_id"])]
            })
            data_root = resp.get("data", {}).get("data", {}) if (isinstance(resp, dict) and isinstance(resp.get("data"), dict)) else {}

            q_seg = data_root.get(cfg["seg"], {})
            if not q_seg:
                with lock:
                    state["last_update"] = "Token Expired - Paste Fresh Token Above"
                time.sleep(2.0)
                continue

            spot_q = data_root.get(cfg["idx_exch"], {}).get(cfg["spot_id"], {})
            live_spot = float(spot_q.get("last_price", 0)) if spot_q else 0.0

            now = datetime.now(IST)
            b2  = f"{now.hour:02d}:{(now.minute // 2) * 2:02d}"
            b5  = f"{now.hour:02d}:{(now.minute // 5) * 5:02d}"
            b15 = f"{now.hour:02d}:{(now.minute // 15) * 15:02d}"
            b30 = f"{now.hour:02d}:{(now.minute // 30) * 30:02d}"
            b60 = f"{now.hour:02d}:00"

            if "open_oi" not in state:
                state["open_oi"] = {}

            p_rows = []
            for k in range(-2, 3):
                st = center_st + k * cfg["step"]
                pair = s_map.get(str(st))
                if not pair:
                    continue
                ce_id_s, pe_id_s = str(pair["ce_id"]), str(pair["pe_id"])
                cq = q_seg.get(ce_id_s, {})
                pq = q_seg.get(pe_id_s, {})
                c_ltp, p_ltp = float(cq.get("last_price", 0)), float(pq.get("last_price", 0))
                c_oi, p_oi   = int(cq.get("oi", 0)), int(pq.get("oi", 0))
                c_vol, p_vol = int(cq.get("volume", 0)), int(pq.get("volume", 0))

                if ce_id_s not in state["open_oi"] and c_oi > 0:
                    state["open_oi"][ce_id_s] = c_oi
                if pe_id_s not in state["open_oi"] and p_oi > 0:
                    state["open_oi"][pe_id_s] = p_oi

                c_oi_chg = c_oi - state["open_oi"].get(ce_id_s, c_oi)
                p_oi_chg = p_oi - state["open_oi"].get(pe_id_s, p_oi)

                dist_steps = (st - live_spot) / max(cfg["step"], 1)
                ce_delta = max(0.15, min(0.85, 0.50 - dist_steps * 0.12))
                pe_delta = max(0.15, min(0.85, 0.50 + dist_steps * 0.12))

                c_raw = max(1.0, (max(0, c_oi_chg) * ce_delta) + (c_vol * 0.25))
                p_raw = max(1.0, (max(0, p_oi_chg) * pe_delta) + (p_vol * 0.25))
                tot_raw = max(c_raw + p_raw, 1.0)
                c_pwr = int(round((c_raw / tot_raw) * 100))
                p_pwr = 100 - c_pwr
                tag = "ATM" if st == atm else ("SEL" if k == 0 else f"{k:+d}")
                p_rows.append({
                    "tag": tag, "strike": st,
                    "ce_ltp": c_ltp, "pe_ltp": p_ltp,
                    "ce_oi": c_oi_chg, "pe_oi": p_oi_chg,
                    "ce_pwr": c_pwr, "pe_pwr": p_pwr,
                    "winner": "CALL" if c_pwr >= p_pwr else "PUT"
                })
            sel_pair = s_map[sel]
            step_sz = 1.0 if idx == "SENSEX" else 0.25
            with lock:
                if live_spot > 0:
                    state["spot"] = live_spot
                    state["atm"] = int(round(live_spot / cfg["step"]) * cfg["step"])
                state["power_rows"] = p_rows

                if state["b2"] != b2:
                    state["ce_2m_dom"].clear(); state["pe_2m_dom"].clear(); state["b2"] = b2
                if state["b5"] != b5:
                    state["ce_5m_dom"].clear(); state["pe_5m_dom"].clear(); state["b5"] = b5
                if state["b15"] != b15:
                    state["ce_15m_dom"].clear(); state["pe_15m_dom"].clear(); state["b15"] = b15
                if state["b30"] != b30:
                    state["ce_30m_dom"].clear(); state["pe_30m_dom"].clear(); state["b30"] = b30
                if state["b60"] != b60:
                    state["ce_60m_dom"].clear(); state["pe_60m_dom"].clear(); state["b60"] = b60

                for leg, oid in [("ce", str(sel_pair["ce_id"])), ("pe", str(sel_pair["pe_id"]))]:
                    qd = q_seg.get(oid)
                    if not qd:
                        continue
                    ltp = float(qd.get("last_price", 0))
                    state[f"{leg}_ltp"] = ltp
                    vol_now = int(qd.get("volume", 0))
                    vol_prev = state.get(f"{leg}_last_vol", vol_now)
                    v_diff = max(0, vol_now - vol_prev)
                    state[f"{leg}_last_vol"] = vol_now
                    if ltp > 0 and v_diff > 0:
                        vp_key = f"{leg}_vp"
                        if vp_key not in state:
                            state[vp_key] = {}
                        b_px = round(round(ltp / step_sz) * step_sz, 2)
                        state[vp_key][b_px] = state[vp_key].get(b_px, 0) + v_diff
                        state[f"{leg}_poc"] = max(state[vp_key], key=state[vp_key].get)

                    depth = qd.get("depth", {})
                    cb = {f"{round(float(x['price']) / step_sz) * step_sz:.2f}": int(x["quantity"]) for x in depth.get("buy", []) if float(x.get("price", 0)) > 0}
                    ca = {f"{round(float(x['price']) / step_sz) * step_sz:.2f}": int(x["quantity"]) for x in depth.get("sell", []) if float(x.get("price", 0)) > 0}
                    tot = sum(cb.values()) + sum(ca.values())
                    if tot > 0:
                        state[f"{leg}_bid_pct"] = int(round((sum(cb.values()) / tot) * 100))

                    pb, pa = prev_books[f"{leg}_bid"], prev_books[f"{leg}_ask"]
                    if pb or pa:
                        for px in set(cb) | set(pb) | set(ca) | set(pa):
                            diff = (cb.get(px, 0) - pb.get(px, 0)) - (ca.get(px, 0) - pa.get(px, 0))
                            if diff != 0:
                                for b_name in [f"{leg}_day_dom", f"{leg}_2m_dom", f"{leg}_5m_dom", f"{leg}_15m_dom", f"{leg}_30m_dom", f"{leg}_60m_dom"]:
                                    state[b_name][px] = state[b_name].get(px, 0) + diff
                    prev_books[f"{leg}_bid"], prev_books[f"{leg}_ask"] = cb, ca

                ts_now = now.strftime("%H:%M")
                if state["chart"]["times"] and state["chart"]["times"][-1] == ts_now:
                    state["chart"]["ce"][-1] = state["ce_ltp"]
                    state["chart"]["ce_h"][-1] = max(state["chart"]["ce_h"][-1], state["ce_ltp"])
                    state["chart"]["ce_l"][-1] = min(state["chart"]["ce_l"][-1], state["ce_ltp"])
                    state["chart"]["pe"][-1] = state["pe_ltp"]
                    state["chart"]["pe_h"][-1] = max(state["chart"]["pe_h"][-1], state["pe_ltp"])
                    state["chart"]["pe_l"][-1] = min(state["chart"]["pe_l"][-1], state["pe_ltp"])
                elif state["ce_ltp"] > 0:
                    state["chart"]["times"].append(ts_now)
                    for k, v in [("ce_o", state["ce_ltp"]), ("ce_h", state["ce_ltp"]), ("ce_l", state["ce_ltp"]), ("ce", state["ce_ltp"]),
                                 ("pe_o", state["pe_ltp"]), ("pe_h", state["pe_ltp"]), ("pe_l", state["pe_ltp"]), ("pe", state["pe_ltp"])]:
                        state["chart"][k].append(v)
                    state["chart"]["ce_vwap"].append(state["chart"]["ce_vwap"][-1] if state["chart"]["ce_vwap"] else state["ce_ltp"])
                    state["chart"]["pe_vwap"].append(state["chart"]["pe_vwap"][-1] if state["chart"]["pe_vwap"] else state["pe_ltp"])
                state["last_update"] = now.strftime("%H:%M:%S IST")
                if state["ce_ltp"] > 0 and state["pe_ltp"] > 0:
                    if "str_vp" not in state:
                        state["str_vp"] = {}
                    s_px = float(round(state["ce_ltp"] + state["pe_ltp"]))
                    state["str_vp"][s_px] = state["str_vp"].get(s_px, 0) + 1
                    state["str_tloc"] = max(state["str_vp"], key=state["str_vp"].get)

        except Exception as e:
            with lock:
                state["last_update"] = f"Retry: {e}"
        time.sleep(1.0)

HTML_PAGE = """
<!DOCTYPE html>
<html>
<head>
  <title>OptionStar-Lite | Cloud Live Terminal</title>
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <style>
    body { margin:0; background:#0d1117; color:#e6edf3; font-family:system-ui,-apple-system,sans-serif; }
    #toastBox { position:fixed; top:14px; right:14px; z-index:9999; display:flex; flex-direction:column; gap:8px; max-width:330px; pointer-events:none; }
    .toast-msg { background:#161b22; color:#fff; border-left:4px solid #00c896; border:1px solid #30363d; padding:10px 14px; border-radius:8px; font-size:12px; font-weight:700; box-shadow:0 6px 20px rgba(0,0,0,0.65); }
    .tokenbar { display:flex; flex-wrap:wrap; gap:6px; align-items:center; padding:8px 14px; background:#12171f; border-bottom:1px solid #30363d; }
    .topbar { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:8px; padding:8px 14px; background:#161b22; border-bottom:1px solid #30363d; }
    .cfg-bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; padding:6px 14px; background:#0d1117; border-bottom:1px solid #30363d; font-size:11.5px; }
    .cfg-bar label { display:inline-flex; align-items:center; gap:4px; cursor:pointer; user-select:none; padding:2px 7px; background:#161b22; border:1px solid #30363d; border-radius:4px; }
    .summary-master { margin:10px 14px 0 14px; background:#161b22; border:2px solid #1f6feb; border-radius:8px; padding:10px 14px; display:grid; grid-template-columns: 1.55fr 1fr; gap:12px; align-items:center; }
    @media (max-width: 950px) { .summary-master { grid-template-columns: 1fr; } }
    .sum-grid-lines { display:grid; grid-template-columns: repeat(2, 1fr); gap:5px 14px; font-size:12px; }
    .summary-ribbon { display:grid; grid-template-columns: repeat(5, 1fr); gap:10px; padding:8px 14px; background:#161b22; border-bottom:1px solid #30363d; text-align:center; margin-top:8px; }
    @media (max-width: 1000px) { .summary-ribbon { grid-template-columns: repeat(2, 1fr); } }
    .sum-box { background:#0d1117; border:1px solid #30363d; border-radius:6px; padding:6px 8px; display:flex; flex-direction:column; justify-content:center; align-items:center; }
    .sum-lbl { font-size:10px; color:#8b949e; text-transform:uppercase; font-weight:700; margin-bottom:2px; }
    .sum-val { font-size:16px; font-weight:800; }
    .dot-row { display:flex; gap:3px; align-items:center; justify-content:center; font-size:10px; margin-top:3px; }
    .dot { width:8px; height:8px; border-radius:50%; display:inline-block; }
    .top-cards { display:grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap:10px; padding:10px 14px; background:#0d1117; border-bottom:1px solid #30363d; }
    .card { background:#161b22; border:1px solid #30363d; border-radius:8px; padding:10px; }
    .full-charts { width:100%; padding:10px 14px; box-sizing:border-box; display:flex; flex-direction:column; }
    .badge { padding:4px 10px; border-radius:6px; font-weight:700; font-size:12px; }
    .tf-circles { display:grid; grid-template-columns: repeat(6, 1fr); gap:4px; margin-top:4px; text-align:center; }
    .tf-item { display:flex; flex-direction:column; align-items:center; cursor:pointer; }
    .tf-dot { width:26px; height:26px; border-radius:50%; display:flex; align-items:center; justify-content:center; font-size:11px; font-weight:800; color:#fff; border:2px solid transparent; }
    .tf-dot.active { border-color:#ffffff; box-shadow:0 0 6px rgba(255,255,255,0.75); }
    .tf-val { font-size:9.5px; font-weight:700; margin-top:3px; }
    .dex-ladder { max-height:130px; overflow-y:auto; font-size:10.5px; border:1px solid #30363d; border-radius:5px; margin-top:6px; }
    .dex-row { display:grid; grid-template-columns: 1fr 58px 1fr; align-items:center; padding:2px 4px; border-bottom:1px solid rgba(48,54,61,0.4); }
    .dex-row.now-px { background:rgba(240,198,116,0.22); font-weight:800; border-top:1px solid #f0c674; border-bottom:1px solid #f0c674; }
    .sell-bar { height:11px; background:rgba(248,81,73,0.8); border-radius:2px; margin-left:auto; }
    .buy-bar { height:11px; background:rgba(0,200,150,0.8); border-radius:2px; margin-right:auto; }
    table { width:100%; border-collapse:collapse; font-size:11px; }
    th, td { padding:4px 4px; border-bottom:1px solid #21262d; text-align:center; }
    th { color:#8b949e; }
    .atm-row { background:#1c2433; font-weight:700; }
    select, input[type=text], input[type=date],input[type=password], button { background:#21262d; color:#fff; border:1px solid #30363d; padding:5px 9px; border-radius:6px; font-size:12px; }
    button { background:#238636; border-color:#2ea043; font-weight:700; cursor:pointer; }
    .legend-bar { display:flex; flex-wrap:wrap; gap:12px; font-size:12px; margin-bottom:6px; align-items:center; }
    .slider-bar { display:flex; flex-wrap:wrap; gap:12px; align-items:center; background:#161b22; border:1px solid #30363d; border-radius:6px; padding:7px 12px; margin-top:8px; font-size:12px; }
    @keyframes pulseRed { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
    @keyframes pulseGreen { 0%, 100% { box-shadow: 0 0 4px rgba(0,200,150,0.4); } 50% { box-shadow: 0 0 14px rgba(0,200,150,0.95); } }
    @keyframes spotGlow { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.03); } }
    .spot-pill { display:inline-block; background:#198754; color:#fff; font-weight:900; font-size:14px; padding:3px 10px; border-radius:6px; margin-left:6px; animation: spotGlow 1.5s infinite; }
    .blink-red { color: #ff4d4f !important; font-weight: 800; animation: pulseRed 1s infinite; }
    .alert-wall-buy  { background:#198754; color:#fff; font-weight:800; padding:4px 6px; border-radius:4px; margin-top:5px; font-size:10px; text-align:center; animation: pulseGreen 1s infinite; }
    .alert-wall-sell { background:#dc3545; color:#fff; font-weight:800; padding:4px 6px; border-radius:4px; margin-top:5px; font-size:10px; text-align:center; animation: pulseRed 1s infinite; }
    .alert-wall-near { background:#9e6a03; color:#fff; font-weight:700; padding:3px 6px; border-radius:4px; margin-top:5px; font-size:9.5px; text-align:center; }
    body.light { background:#f6f8fa; color:#1f2328; }
    body.light .tokenbar, body.light .topbar, body.light .summary-ribbon, body.light .card, body.light .slider-bar, body.light .cfg-bar, body.light .cfg-bar label, body.light .summary-master { background:#ffffff; border-color:#d0d7de; color:#1f2328; }
    body.light .top-cards { background:#f6f8fa; border-color:#d0d7de; }
    body.light .sum-box { background:#f6f8fa; border-color:#d0d7de; }
    body.light th, body.light td { border-color:#d0d7de; }
    body.light .atm-row { background:#ddf4ff; }
    body.light .tf-dot.active { border-color:#1f2328; box-shadow:0 0 6px rgba(0,0,0,0.4); }
    body.light select, body.light input[type=text],input[type=date], body.light input[type=password] { background:#f6f8fa; color:#1f2328; border-color:#d0d7de; }
    body.light canvas { background:#ffffff !important; border-color:#d0d7de !important; }
   

  </style>
</head>
<body>
  <div id="toastBox"></div>

  <div class="tokenbar">
    <strong style="font-size:12px; color:#8b949e;">Daily Dhan Token:</strong>
    <input type="text" id="cidIn" value="1108455254" placeholder="Client ID" style="width:130px;">
    <input type="password" id="tokIn" placeholder="Paste Daily Dhan Access Token here..." style="flex:1; min-width:200px;">
    <button onclick="saveToken()">Update Token &amp; Connect</button>
    <span id="tokMsg" style="font-size:12px; color:#3fb950;"></span>
  </div>

  <div class="topbar">
    <div>
      <strong style="font-size:16px;">OptionStar-Lite</strong>
      <span id="hdrInfo" style="margin-left:8px; color:#8b949e; font-size:12px;">Loading...</span>
    </div>
    <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
      <select id="idxSel" onchange="changeParams()"><option value="NIFTY">NIFTY</option><option value="SENSEX">SENSEX</option></select>
      <select id="strikeSel" onchange="changeParams()"></select>
      <select id="tfSel" onchange="refresh()">
        <option value="2m">2-MIN DOM</option>
        <option value="5m">5-MIN DOM</option>
        <option value="15m" selected>15-MIN DOM</option>
        <option value="30m">30-MIN DOM</option>
        <option value="60m">60-MIN DOM</option>
        <option value="day">FULL DAY DOM</option>
      </select>
      <select id="themeSel" onchange="toggleTheme()"> 
        <option value="dark">Black Theme</option>
        <option value="light">White Theme</option>
      </select>
      <input type="date" id="dateSel" onchange="changeParams()" title="Pick past trading date to study (Clear for Live)">
       <button onclick="goLiveMode()" style="background:#1f6feb; border-color:#388bfd; padding:5px 8px;">⚡ LIVE</button>
      <span id="updTime" class="badge" style="background:#1f6feb;">--:--:--</span>
    </div>
  </div>

  <div class="cfg-bar">
    <strong style="color:#8b949e;">Show Boxes:</strong>
    <label><input type="checkbox" id="visMaster" checked onchange="applyBoxConfig()"> Trade Summary</label>
    <label><input type="checkbox" id="visRibbon" checked onchange="applyBoxConfig()"> POC &amp; Trend Ribbon</label>
    <label><input type="checkbox" id="visDexCe" checked onchange="applyBoxConfig()"> DEX Profile - CE</label>
    <label><input type="checkbox" id="visDexPe" checked onchange="applyBoxConfig()"> DEX Profile - PE</label>
    <label><input type="checkbox" id="visMsvPwr" checked onchange="applyBoxConfig()"> MSV Power Table</label>
    <label><input type="checkbox" id="visPwrHist" checked onchange="applyBoxConfig()"> Power History</label>
    <label><input type="checkbox" id="visCharts" checked onchange="applyBoxConfig()"> 3-Pane Charts</label>
  </div>

  <div id="boxMaster" class="summary-master">
    <div id="masterLines" class="sum-grid-lines">
      <div><strong>Trend:</strong> Loading...</div>
      <div><strong>MSV:</strong> Loading...</div>
      <div><strong>TrendScalper:</strong> Loading...</div>
      <div><strong>Straddle:</strong> Loading...</div>
    </div>
    <div id="masterFinalBox" style="background:#21262d; border-radius:6px; padding:8px 12px; text-align:center;">
      <div style="font-size:11px; color:#8b949e; font-weight:700;">FINAL STATUS</div>
      <div style="font-size:15px; font-weight:900;">WAITING FOR DATA...</div>
    </div>
  </div>
  <div id="boxRibbon" class="summary-ribbon">
    <div class="sum-box" style="border-left:3px solid #00c896;">
      <div class="sum-lbl">CALL POC</div>
      <div class="sum-val" id="ribCePoc" style="color:#00c896;">0.00</div>
      <div id="ribCeLtpBox" style="font-size:11.5px; font-weight:800; margin-top:2px;">LTP: ₹0.00</div>
      <div id="ribCePocSub" style="font-size:10px; color:#8b949e; margin-top:2px;">• HOLDING AT POC</div>
      <div id="ribCePocAlert" style="width:95%;"></div>
    </div>
    <div class="sum-box" style="border-left:3px solid #f85149;">
      <div class="sum-lbl">PUT POC</div>
      <div class="sum-val" id="ribPePoc" style="color:#f85149;">0.00</div>
      <div id="ribPeLtpBox" style="font-size:11.5px; font-weight:800; margin-top:2px;">LTP: ₹0.00</div>
      <div id="ribPePocSub" style="font-size:10px; color:#8b949e; margin-top:2px;">• HOLDING AT POC</div>
      <div id="ribPePocAlert" style="width:95%;"></div>
    </div>
    <div class="sum-box" style="border-left:3px solid #f0c674;">
      <div class="sum-lbl">STRADDLE TLOC</div>
      <div class="sum-val" id="ribStrTloc" style="color:#f0c674;">0.00</div>
      <div id="ribStrNowLbl" style="font-size:10px; color:#8b949e; margin-top:3px;">STR NOW: ₹0.00</div>
    </div>
    <div class="sum-box">
      <div class="sum-lbl">MultiTrend</div>
      <div id="ribMultiTrend" class="badge" style="background:#238636; color:#fff; width:85%; margin-bottom:3px;">BULLISH</div>
      <div class="dot-row"><strong>CE:</strong> <span id="ceDots"></span></div>
      <div class="dot-row"><strong>PE:</strong> <span id="peDots"></span></div>
    </div>
    <div class="sum-box">
      <div class="sum-lbl">Market Trend</div>
      <div id="ribTrendBadge" class="badge" style="background:#d97706; color:#fff; width:85%; margin-bottom:4px;">CHOP / VOLATILE</div>
      <div id="ribStrSub" style="font-size:10.5px;">STR &lt; TLOC (Avoid Buying)</div>
    </div>
  </div>

  <div class="top-cards">
    <div id="boxDexCe" class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:5px;">
        <strong style="color:#00c896; font-size:13px;" id="ceTitle">DEX Profile - CE</strong>
        <strong id="ceLtp" style="color:#f0c674;">₹0.00</strong>
      </div>
      <div id="ceDexMeta"></div>
    </div>

    <div id="boxDexPe" class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:5px;">
        <strong style="color:#f85149; font-size:13px;" id="peTitle">DEX Profile - PE</strong>
        <strong id="peLtp" style="color:#f0c674;">₹0.00</strong>
      </div>
      <div id="peDexMeta"></div>
    </div>

    <div id="boxMsvPwr" class="card" style="padding:8px;">
      <div style="font-weight:700; margin-bottom:4px; font-size:12px;">CALL &amp; PUT POWER (-2 TO +2)</div>
      <table>
        <thead><tr><th>Strike</th><th>CE LTP</th><th>Call Power</th><th>PE LTP</th><th>Put Power</th><th>Dominance</th></tr></thead>
        <tbody id="pwrBody"></tbody>
      </table>
    </div>

    <div id="boxPwrHist" class="card" style="padding:8px; display:flex; flex-direction:column; justify-content:space-between;">
      <div>
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
          <strong style="font-size:12px;">Power History (Last 5 Mins / Updates)</strong>
          <button onclick="clearPwrHist()" style="padding:2px 7px; font-size:10px; background:#da3633; border-color:#f85149;">Clear History</button>
        </div>
        <table>
          <thead><tr><th>Time</th><th>Call Power (CE)</th><th>CE Chg</th><th>Put Power (PE)</th><th>PE Chg</th><th>Sentiment</th></tr></thead>
          <tbody id="pwrHistBody"></tbody>
        </table>
      </div>
      <div id="pwr5mDeltaBox" style="margin-top:5px; padding:4px 6px; background:rgba(31,111,235,0.12); border-radius:4px; font-size:10.5px; text-align:center;"></div>
      <div id="curSentimentBox" style="margin-top:5px; text-align:center; font-size:11px;"></div>
    </div>
  </div>
  <div id="boxCharts" class="full-charts">
    <div class="legend-bar">
      <span style="color:#00c896; font-weight:700;">— CE</span>
      <span style="color:#f85149; font-weight:700;">— PE</span>
      <span style="color:#ff9f1c; font-weight:700;">-- SL</span>
      <span style="color:#38bdf8; font-weight:700;">-- T1/T2</span>
      <span style="color:#58a6ff; font-weight:700;">| TS (CE Blue / PE Red)</span>
      <span style="color:#f0c674; font-weight:700;">| STR (-60/+60)</span>
      <select id="chartStyleSel" onchange="drawAllPanes(lastChartData)" style="padding:3px 6px; font-size:11px;">
        <option value="candle">Candlestick</option>
        <option value="line">Line Chart</option>
      </select>
      <button onclick="resetZoom()" style="padding:3px 8px; font-size:11px; background:#30363d; border-color:#484f58;">Full Day (100%)</button>
      <button onclick="setQuickZoom(30)" style="padding:3px 8px; font-size:11px; background:#30363d; border-color:#484f58;">Last 30m</button>
      <button onclick="setQuickZoom(60)" style="padding:3px 8px; font-size:11px; background:#30363d; border-color:#484f58;">Last 1h</button>

      <span id="hoverTip" style="margin-left:auto; font-weight:600; font-size:12px;">Hover chart for Time &amp; LTP</span>
    </div>

    <canvas id="dualCanvas" style="width:100%; height:310px; display:block; cursor:crosshair; background:#0b0f17; border:1px solid #30363d; border-bottom:none;"></canvas>
    <canvas id="tsCanvas" style="width:100%; height:130px; display:block; cursor:crosshair; background:#0b0f17; border:1px solid #30363d; border-bottom:none;"></canvas>
    <canvas id="strCanvas" style="width:100%; height:135px; display:block; cursor:crosshair; background:#0b0f17; border:1px solid #30363d;"></canvas>

    <div class="slider-bar">
      <strong style="color:#8b949e;">Time Zoom:</strong>
      <input type="range" id="zoomSlider" min="15" max="100" value="100" oninput="onSliderChange()" style="width:180px; accent-color:#1f6feb;">
      <strong style="color:#8b949e;">Pan Time:</strong>
      <input type="range" id="panSlider" min="0" max="100" value="100" oninput="onSliderChange()" style="flex:1; min-width:160px; accent-color:#00c896;">
      <span id="timeRangeLbl" style="color:#f0c674; font-weight:700;">09:15 → 15:30</span>
    </div>
  </div>
  <script>
    let lastChartData = null;
    let lastPayload = null;
    let zoomStart = null, zoomEnd = null, isDragging = false, dragStartX = 0, hoverIdx = null;
    let lastAlertAt = {};

    function showVisualToast(key, msg, isBullish) {
      const now = Date.now();
      if (lastAlertAt[key] && (now - lastAlertAt[key]) < 60000) return;
      lastAlertAt[key] = now;
      const box = document.getElementById('toastBox');
      if (!box) return;
      const div = document.createElement('div');
      div.className = 'toast-msg';
      div.style.borderLeftColor = isBullish ? '#00c896' : '#f85149';
      div.innerText = '🚨 ' + msg;
      box.appendChild(div);
      setTimeout(() => div.remove(), 6000);
    }

    const BOX_MAP = [
      ['visMaster',  'boxMaster',  'grid'],
      ['visRibbon',  'boxRibbon',  'grid'],
      ['visDexCe',   'boxDexCe',   'block'],
      ['visDexPe',   'boxDexPe',   'block'],
      ['visMsvPwr',  'boxMsvPwr',  'block'],
      ['visPwrHist', 'boxPwrHist', 'flex'],
      ['visCharts',  'boxCharts',  'flex']
    ];

    function applyBoxConfig() {
      const cfg = {};
      let anyTopCard = false;
      BOX_MAP.forEach(([chkId, boxId, disp]) => {
        const on = document.getElementById(chkId).checked;
        cfg[chkId] = on;
        const el = document.getElementById(boxId);
        if (el) el.style.display = on ? disp : 'none';
        if (on && ['boxDexCe', 'boxDexPe', 'boxMsvPwr', 'boxPwrHist'].includes(boxId)) anyTopCard = true;
      });
      const topWrap = document.querySelector('.top-cards');
      if (topWrap) topWrap.style.display = anyTopCard ? 'grid' : 'none';
      localStorage.setItem('ostar_box_cfg', JSON.stringify(cfg));
      if (document.getElementById('visCharts').checked) drawAllPanes(lastChartData);
    }

    (function loadBoxConfig() {
      try {
        const saved = JSON.parse(localStorage.getItem('ostar_box_cfg') || '{}');
        Object.entries(saved).forEach(([k, v]) => {
          const el = document.getElementById(k);
          if (el) el.checked = !!v;
        });
        applyBoxConfig();
      } catch (e) {}
    })();

    function toggleTheme() {
      const isLight = document.getElementById('themeSel').value === 'light';
      document.body.classList.toggle('light', isLight);
      drawAllPanes(lastChartData);
    }
    function resetZoom() {
      zoomStart = null;
      zoomEnd = null;
      document.getElementById('zoomSlider').value = 100;
      document.getElementById('panSlider').value = 100;
      drawAllPanes(lastChartData);
    }
    function goLiveMode() {
       const ds = document.getElementById('dateSel');
       if (ds) ds.value = '';
       changeParams();
    }

    function setQuickZoom(mins) {
       if (!lastChartData || !lastChartData.times || lastChartData.times.length < 5) return;
       const total = lastChartData.times.length;
       zoomEnd = total - 1;
       zoomStart = Math.max(0, total - mins);
       document.getElementById('zoomSlider').value = Math.max(15, Math.round((mins / total) * 100));
       document.getElementById('panSlider').value = 100;
       drawAllPanes(lastChartData);
    }

    function onSliderChange() {
      if (!lastChartData || !lastChartData.times || lastChartData.times.length < 5) return;
      const total = lastChartData.times.length;
      const zoomPct = parseInt(document.getElementById('zoomSlider').value);
      const panPct  = parseInt(document.getElementById('panSlider').value);
      if (zoomPct >= 100) {
        zoomStart = 0; zoomEnd = total - 1;
      } else {
        const winSize = Math.max(10, Math.round((zoomPct / 100) * total));
        const maxStart = Math.max(0, total - winSize);
        zoomStart = Math.round((panPct / 100) * maxStart);
        zoomEnd = Math.min(total - 1, zoomStart + winSize - 1);
      }
      drawAllPanes(lastChartData);
    }

    async function saveToken() {
      let cid = document.getElementById('cidIn').value.trim();
      let tok = document.getElementById('tokIn').value.trim();
      if (!tok) { alert('Please paste your daily Dhan Access Token first.'); return; }
      document.getElementById('tokMsg').innerText = 'Connecting...';
      let res = await fetch('/update_token', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({client_id: cid, access_token: tok})
      });
      let d = await res.json();
      document.getElementById('tokMsg').innerText = d.ok ? 'Connected! Live data active.' : 'Token failed - check & retry.';
      document.getElementById('tokIn').value = '';
      resetZoom();
      refresh();
    }

    ['dualCanvas', 'tsCanvas', 'strCanvas'].forEach(function(cid) {
      const el = document.getElementById(cid);
      el.addEventListener('wheel', function(e) {
        e.preventDefault();
        const zs = document.getElementById('zoomSlider');
        let cur = parseInt(zs.value);
        zs.value = e.deltaY < 0 ? Math.max(15, cur - 10) : Math.min(100, cur + 10);
        onSliderChange();
      }, { passive: false });

      el.addEventListener('mousedown', function(e) { isDragging = true; dragStartX = e.clientX; });
      el.addEventListener('mouseleave', function() { hoverIdx = null; drawAllPanes(lastChartData); });
      el.addEventListener('mousemove', function(e) {
        if (!lastChartData || !lastChartData.times.length) return;
        const total = lastChartData.times.length;
        let s = zoomStart === null ? 0 : zoomStart;
        let end = zoomEnd === null ? total - 1 : zoomEnd;
        if (isDragging && (end - s) < total - 1) {
          const dx = e.clientX - dragStartX;
          const shift = Math.round((-dx / this.getBoundingClientRect().width) * (end - s));
          if (shift !== 0) {
            dragStartX = e.clientX;
            const newS = Math.max(0, Math.min(total - 1 - (end - s), s + shift));
            zoomEnd = newS + (end - s); zoomStart = newS;
            const maxStart = Math.max(1, total - (end - s + 1));
            document.getElementById('panSlider').value = Math.round((zoomStart / maxStart) * 100);
          }
        }
        const rect = this.getBoundingClientRect();
        const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left - 50) / (rect.width - 66)));
        hoverIdx = s + Math.round(ratio * (end - s));
        document.getElementById('hoverTip').innerText = 'Time: ' + lastChartData.times[hoverIdx] + ' | CE LTP: ₹' + lastChartData.ce[hoverIdx].toFixed(2) + ' | PE LTP: ₹' + lastChartData.pe[hoverIdx].toFixed(2);
        drawAllPanes(lastChartData);
      });
    });
    window.addEventListener('mouseup', function() { isDragging = false; });

    function setupCanvas(id) {
      const c = document.getElementById(id);
      const r = c.getBoundingClientRect();
      c.width = r.width * window.devicePixelRatio;
      c.height = r.height * window.devicePixelRatio;
      const ctx = c.getContext('2d');
      ctx.scale(window.devicePixelRatio, window.devicePixelRatio);
      ctx.clearRect(0, 0, r.width, r.height);
      return { ctx, W: r.width, H: r.height };
    }

    function calcTsSeries(closeArr, highArr, lowArr) {
      let out = [];
      for (let i = 0; i < closeArr.length; i++) {
        const wStart = Math.max(0, i - 14);
        const hi = Math.max(...highArr.slice(wStart, i + 1));
        const lo = Math.min(...lowArr.slice(wStart, i + 1));
        const raw = ((closeArr[i] - lo) / Math.max(hi - lo, 0.5)) * 200 - 100;
        out.push(i === 0 ? raw : 0.35 * raw + 0.65 * out[i - 1]);
      }
      return out;
    }
    function drawAllPanes(chart) {
      lastChartData = chart;
      if (!chart || !chart.times || chart.times.length < 2) return;
      const total = chart.times.length;
      const s = zoomStart === null ? 0 : Math.max(0, Math.min(total - 2, zoomStart));
      const end = zoomEnd === null ? total - 1 : Math.max(s + 1, Math.min(total - 1, zoomEnd));
      const visLen = end - s + 1;
      document.getElementById('timeRangeLbl').innerText = chart.times[s] + ' → ' + chart.times[end];

      const isLight = document.body.classList.contains('light');
      const gridClr = isLight ? '#e5e7eb' : '#21262d';
      const textClr = isLight ? '#1f2328' : '#e6edf3';

      const padL = 50, padR = 16;
      const xAt = (i, plotW) => padL + ((i - s) / Math.max(visLen - 1, 1)) * plotW;

      function strokeSeries(ctx, arr, sIdx, eIdx, xFn, yFn, color, w, dash) {
        ctx.save(); ctx.strokeStyle = color; ctx.lineWidth = w;
        if (dash) ctx.setLineDash(dash);
        ctx.beginPath();
        for (let i = sIdx; i <= eIdx; i++) {
          const x = xFn(i), y = yFn(arr[i]);
          if (i === sIdx) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        }
        ctx.stroke(); ctx.restore();
      }

      function drawCircle(ctx, x, y, ringColor) {
        ctx.save(); ctx.strokeStyle = ringColor; ctx.lineWidth = 2.2;
        ctx.fillStyle = 'rgba(255, 255, 255, 0.18)';
        ctx.beginPath(); ctx.arc(x, y, 6.0, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        ctx.restore();
      }

      const recentCeLow = Math.min(...chart.ce_l.slice(Math.max(0, total - 5)));
      const recentPeLow = Math.min(...chart.pe_l.slice(Math.max(0, total - 5)));
      const ceLast = chart.ce[total - 1], peLast = chart.pe[total - 1];
      const ceSl = Math.max(ceLast * 0.88, Math.min(ceLast - 2.0, Math.max(chart.ce_vwap[total - 1], recentCeLow)));
      const peSl = Math.max(peLast * 0.88, Math.min(peLast - 2.0, Math.max(chart.pe_vwap[total - 1], recentPeLow)));
      const ceRisk = Math.max(2.0, ceLast - ceSl), peRisk = Math.max(2.0, peLast - peSl);
      const ceT1 = ceLast + (ceRisk * 1.5), ceT2 = ceLast + (ceRisk * 2.5);
      const peT1 = peLast + (peRisk * 1.5), peT2 = peLast + (peRisk * 2.5);

      const p1 = setupCanvas('dualCanvas');
      const plotW1 = p1.W - padL - padR, plotH1 = p1.H - 20;
      const activeT1 = ceLast >= peLast ? ceT1 : peT1;
      const pVals = chart.ce_h.slice(s, end + 1).concat(chart.ce_l.slice(s, end + 1), chart.pe_h.slice(s, end + 1), chart.pe_l.slice(s, end + 1), [activeT1]).filter(v => v > 0);
      const minP = Math.min(...pVals) * 0.985, maxP = Math.max(...pVals) * 1.015, spanP = Math.max(maxP - minP, 1);
      const yP = v => 10 + plotH1 - ((v - minP) / spanP) * plotH1;

      p1.ctx.strokeStyle = gridClr; p1.ctx.fillStyle = '#8b949e'; p1.ctx.font = '11px system-ui';
      for (let g = 0; g <= 4; g++) {
        const y = 10 + (g / 4) * plotH1;
        p1.ctx.beginPath(); p1.ctx.moveTo(padL, y); p1.ctx.lineTo(p1.W - padR, y); p1.ctx.stroke();
        p1.ctx.fillText('₹' + (maxP - (g / 4) * spanP).toFixed(0), 6, y + 4);
      }

      if (lastPayload) {
        const cePoc = lastPayload.ce_poc || 0, pePoc = lastPayload.pe_poc || 0;
        if (cePoc > minP && cePoc < maxP && Math.abs(ceLast - cePoc) <= 10) {
          p1.ctx.fillStyle = 'rgba(0, 200, 150, 0.14)';
          p1.ctx.fillRect(padL, yP(cePoc + 5), plotW1, Math.max(4, yP(cePoc - 5) - yP(cePoc + 5)));
        }
        if (pePoc > minP && pePoc < maxP && Math.abs(peLast - pePoc) <= 10) {
          p1.ctx.fillStyle = 'rgba(248, 81, 73, 0.14)';
          p1.ctx.fillRect(padL, yP(pePoc + 5), plotW1, Math.max(4, yP(pePoc - 5) - yP(pePoc + 5)));
        }
      }

      strokeSeries(p1.ctx, chart.ce_vwap, s, end, i => xAt(i, plotW1), yP, '#00c896', 1.4, null);
      strokeSeries(p1.ctx, chart.pe_vwap, s, end, i => xAt(i, plotW1), yP, '#f85149', 1.4, null);

      if (document.getElementById('chartStyleSel').value === 'candle' && chart.ce_o) {
        const baseCw = Math.max(2, Math.min(10, (plotW1 / visLen) * 0.65));
        for (let i = s; i <= end; i++) {
          const x = xAt(i, plotW1);
          const isCross = i > 0 && (((chart.ce[i - 1] - chart.pe[i - 1]) <= 0 && (chart.ce[i] - chart.pe[i]) > 0) ||
                                    ((chart.ce[i - 1] - chart.pe[i - 1]) >= 0 && (chart.ce[i] - chart.pe[i]) < 0));
          const cw = isCross ? Math.min(20, baseCw * 2.2) : baseCw;

          p1.ctx.strokeStyle = chart.ce[i] >= chart.ce_o[i] ? '#00c896' : '#0b7a5e'; p1.ctx.fillStyle = p1.ctx.strokeStyle;
          p1.ctx.beginPath(); p1.ctx.moveTo(x, yP(chart.ce_h[i])); p1.ctx.lineTo(x, yP(chart.ce_l[i])); p1.ctx.stroke();
          const cTop = yP(Math.max(chart.ce_o[i], chart.ce[i])), cH = Math.max(2.0, Math.abs(yP(chart.ce_o[i]) - yP(chart.ce[i])));
          p1.ctx.fillRect(x - cw / 2, cTop, cw, cH);
          if (isCross) { p1.ctx.strokeStyle = '#ffd700'; p1.ctx.lineWidth = 1.5; p1.ctx.strokeRect(x - cw / 2, cTop, cw, cH); p1.ctx.lineWidth = 1; }

          p1.ctx.strokeStyle = chart.pe[i] >= chart.pe_o[i] ? '#ff7b72' : '#da3633'; p1.ctx.fillStyle = p1.ctx.strokeStyle;
          p1.ctx.beginPath(); p1.ctx.moveTo(x, yP(chart.pe_h[i])); p1.ctx.lineTo(x, yP(chart.pe_l[i])); p1.ctx.stroke();
          const pTop = yP(Math.max(chart.pe_o[i], chart.pe[i])), pH = Math.max(2.0, Math.abs(yP(chart.pe_o[i]) - yP(chart.pe[i])));
          p1.ctx.fillRect(x - cw / 2, pTop, cw, pH);
          if (isCross) { p1.ctx.strokeStyle = '#ffd700'; p1.ctx.lineWidth = 1.5; p1.ctx.strokeRect(x - cw / 2, pTop, cw, pH); p1.ctx.lineWidth = 1; }
        }
      } else {
        strokeSeries(p1.ctx, chart.ce, s, end, i => xAt(i, plotW1), yP, '#00c896', 2.4, null);
        strokeSeries(p1.ctx, chart.pe, s, end, i => xAt(i, plotW1), yP, '#f85149', 2.4, null);
      }
      let usedTagY = new Array();
      function drawLevelTag(val, color, label, xShift) {
        if (val < minP || val > maxP) return;
        const yLine = yP(val);
        let yBox = yLine;
        while (usedTagY.some(prevY => Math.abs(prevY - yBox) < 18)) {
          yBox -= 18;
        }
        usedTagY.push(yBox);

        const boxW = 114;
        const boxX = p1.W - padR - boxW - (xShift || 0);
        p1.ctx.save();
        p1.ctx.strokeStyle = color; p1.ctx.lineWidth = 1.4; p1.ctx.setLineDash([5, 4]);
        p1.ctx.beginPath(); p1.ctx.moveTo(padL, yLine); p1.ctx.lineTo(p1.W - padR, yLine); p1.ctx.stroke();
        p1.ctx.fillStyle = color; p1.ctx.fillRect(boxX, yBox - 9, boxW, 16);
        p1.ctx.fillStyle = '#0d1117'; p1.ctx.font = 'bold 10px system-ui';
        p1.ctx.fillText(label + ' ₹' + val.toFixed(1), boxX + 4, yBox + 3);
        p1.ctx.restore();
      }

      if (ceLast >= peLast) {
        drawLevelTag(ceSl, '#ff9f1c', '🛑 CE SL', 0);
        drawLevelTag(ceT1, '#00c896', '🎯 CE T1', 118);
        drawLevelTag(ceT2, '#38bdf8', '🎯 CE T2', 0);
      } else {
        drawLevelTag(peSl, '#c77dff', '🛑 PE SL', 0);
        drawLevelTag(peT1, '#00c896', '🎯 PE T1', 118);
        drawLevelTag(peT2, '#38bdf8', '🎯 PE T2', 0);
      }

      if (lastPayload) {
        const tfSelVal = document.getElementById('tfSel') ? document.getElementById('tfSel').value : '15m';
        const actLegChart = ceLast >= peLast ? 'ce' : 'pe';
        const actDomChart = lastPayload[actLegChart + '_' + tfSelVal + '_dom'] || {};
        const domArr = Object.entries(actDomChart).map(([px, v]) => [parseFloat(px), v]).sort((a, b) => b[1] - a[1]);
        if (domArr.length) {
          if (domArr[0][1] > 0) drawLevelTag(domArr[0][0], '#00c896', '🧱 BUY WALL', 236);
          if (domArr[domArr.length - 1][1] < 0) drawLevelTag(domArr[domArr.length - 1][0], '#f85149', '🧱 SELL WALL', 236);
        }
      }


      if (hoverIdx !== null && hoverIdx >= s && hoverIdx <= end) {
        const hx = xAt(hoverIdx, plotW1);
        p1.ctx.save(); p1.ctx.strokeStyle = isLight ? 'rgba(0,0,0,0.35)' : 'rgba(255,255,255,0.35)'; p1.ctx.setLineDash([3, 3]);
        p1.ctx.beginPath(); p1.ctx.moveTo(hx, 6); p1.ctx.lineTo(hx, p1.H - 6); p1.ctx.stroke(); p1.ctx.restore();
        const boxX = Math.min(hx + 8, p1.W - 155);
        p1.ctx.fillStyle = isLight ? 'rgba(255,255,255,0.94)' : 'rgba(22,27,34,0.92)'; p1.ctx.fillRect(boxX, 10, 145, 44);
        p1.ctx.strokeStyle = isLight ? '#d0d7de' : '#30363d'; p1.ctx.strokeRect(boxX, 10, 145, 44);
        p1.ctx.fillStyle = textClr; p1.ctx.font = 'bold 10px system-ui';
        p1.ctx.fillText('Time: ' + chart.times[hoverIdx], boxX + 6, 23);
        p1.ctx.fillStyle = '#00c896'; p1.ctx.fillText('CE LTP: ₹' + chart.ce[hoverIdx].toFixed(2), boxX + 6, 36);
        p1.ctx.fillStyle = '#f85149'; p1.ctx.fillText('PE LTP: ₹' + chart.pe[hoverIdx].toFixed(2), boxX + 6, 49);
      }
      const p2 = setupCanvas('tsCanvas');
      const plotW2 = p2.W - padL - padR, plotH2 = p2.H - 16;
      const yTs = v => 8 + plotH2 - ((v + 100) / 200) * plotH2;
      const ceTs = calcTsSeries(chart.ce, chart.ce_h, chart.ce_l);
      const peTs = calcTsSeries(chart.pe, chart.pe_h, chart.pe_l);

      p2.ctx.strokeStyle = gridClr; p2.ctx.fillStyle = '#8b949e'; p2.ctx.font = '10px system-ui';
      [100, 0, -100].forEach(lvl => {
        const y = yTs(lvl);
        p2.ctx.beginPath(); p2.ctx.moveTo(padL, y); p2.ctx.lineTo(p2.W - padR, y); p2.ctx.stroke();
        p2.ctx.fillText(lvl.toString(), 8, y + 3);
      });
      p2.ctx.fillStyle = '#58a6ff'; p2.ctx.fillText('TS', 6, 13);
      strokeSeries(p2.ctx, ceTs, s, end, i => xAt(i, plotW2), yTs, '#38bdf8', 1.8, null);
      strokeSeries(p2.ctx, peTs, s, end, i => xAt(i, plotW2), yTs, '#f85149', 1.8, null);

      p2.ctx.font = 'bold 10px system-ui';
      for (let i = Math.max(s, 1); i <= end; i++) {
        if (ceTs[i - 1] < 0 && ceTs[i] >= 0) {
          const dx = xAt(i, plotW2), dy = yTs(ceTs[i]);
          p2.ctx.fillStyle = '#00c896'; p2.ctx.beginPath(); p2.ctx.arc(dx, dy, 3.8, 0, Math.PI * 2); p2.ctx.fill();
          p2.ctx.fillText('CE', dx - 7, Math.max(dy - 7, 11));
        }
        if (peTs[i - 1] < 0 && peTs[i] >= 0) {
          const dx = xAt(i, plotW2), dy = yTs(peTs[i]);
          p2.ctx.fillStyle = '#f85149'; p2.ctx.beginPath(); p2.ctx.arc(dx, dy, 3.8, 0, Math.PI * 2); p2.ctx.fill();
          p2.ctx.fillText('PE', dx - 7, Math.max(dy - 7, 11));
        }
      }

      const p3 = setupCanvas('strCanvas');
      const plotW3 = p3.W - padL - padR, plotH3 = p3.H - 26;
      const ceStr = chart.ce.map((v, i) => Math.max(-60, Math.min(60, v - chart.ce_vwap[i])));
      const peStr = chart.pe.map((v, i) => Math.max(-60, Math.min(60, v - chart.pe_vwap[i])));
      const yStr = v => 8 + plotH3 - ((v + 60) / 120) * plotH3;

      p3.ctx.strokeStyle = gridClr; p3.ctx.fillStyle = '#8b949e'; p3.ctx.font = '10px system-ui';
      [60, 0, -60].forEach(lvl => {
        const y = yStr(lvl);
        p3.ctx.beginPath(); p3.ctx.moveTo(padL, y); p3.ctx.lineTo(p3.W - padR, y); p3.ctx.stroke();
        p3.ctx.fillText(lvl.toString(), 8, y + 3);
      });
      p3.ctx.fillStyle = '#f0c674'; p3.ctx.fillText('STR', 6, 13);

      for (let i = Math.max(s, 1); i <= end; i++) {
        const x0 = xAt(i - 1, plotW3), x1 = xAt(i, plotW3);
        p3.ctx.strokeStyle = '#00c896'; p3.ctx.lineWidth = ceStr[i] > 0 ? 3.6 : 1.3;
        p3.ctx.beginPath(); p3.ctx.moveTo(x0, yStr(ceStr[i - 1])); p3.ctx.lineTo(x1, yStr(ceStr[i])); p3.ctx.stroke();

        p3.ctx.strokeStyle = '#f85149'; p3.ctx.lineWidth = peStr[i] > 0 ? 3.6 : 1.3;
        p3.ctx.beginPath(); p3.ctx.moveTo(x0, yStr(peStr[i - 1])); p3.ctx.lineTo(x1, yStr(peStr[i])); p3.ctx.stroke();

        const pDiff = ceStr[i - 1] - peStr[i - 1], cDiff = ceStr[i] - peStr[i];
        if ((pDiff <= 0 && cDiff > 0) || (pDiff >= 0 && cDiff < 0)) {
          drawCircle(p3.ctx, x1, yStr((ceStr[i] + peStr[i]) / 2.0), cDiff > 0 ? '#00c896' : '#f85149');
        }
      }

      const step = Math.max(1, Math.floor(visLen / 12));
      p3.ctx.fillStyle = textClr; p3.ctx.font = '11px system-ui';
      for (let i = s; i <= end; i += step) {
        p3.ctx.fillText(chart.times[i], xAt(i, plotW3) - 15, p3.H - 6);
      }
    }
    let pwrHistory = new Array();
    function clearPwrHist() {
      pwrHistory = new Array();
      document.getElementById('pwrHistBody').innerHTML = '';
      document.getElementById('pwr5mDeltaBox').innerHTML = '';
      document.getElementById('curSentimentBox').innerHTML = '';
    }

    function fmtK(v) {
      const av = Math.abs(v);
      if (av >= 1000000) return (v / 1000000).toFixed(2) + 'M';
      if (av >= 1000) return (v / 1000).toFixed(1) + 'k';
      return v.toString();
    }

    function sumMap(m) {
      return Object.values(m || {}).reduce((acc, v) => acc + (v || 0), 0);
    }

    function selectTf(tfVal) {
      const sel = document.getElementById('tfSel');
      if (Array.from(sel.options).some(o => o.value === tfVal)) {
        sel.value = tfVal;
        refresh();
      }
    }

    function getDomProximityAlert(legLabel, mapObj, ltp) {
      const entries = Object.entries(mapObj || {}).map(([px, val]) => [parseFloat(px), val]);
      if (!entries.length || !ltp) return '';
      entries.sort((a, b) => b[1] - a[1]);
      const maxAddPx = entries[0][0], maxAddVal = entries[0][1];
      const maxCutPx = entries[entries.length - 1][0], maxCutVal = entries[entries.length - 1][1];
      const distBuy  = Math.abs(ltp - maxAddPx);
      const distSell = Math.abs(ltp - maxCutPx);

      if (distBuy <= 5 && maxAddVal > 0) {
        showVisualToast('dom_buy_' + legLabel + '_' + maxAddPx, legLabel + ' LTP ₹' + ltp.toFixed(1) + ' AT BUY WALL ₹' + maxAddPx.toFixed(0), true);
        return '<div class="alert-wall-buy">🚨 AT BUY WALL ₹' + maxAddPx.toFixed(0) + ' (' + distBuy.toFixed(1) + ' pts) · BOUNCE ZONE</div>';
      }
      if (distSell <= 5 && maxCutVal < 0) {
        showVisualToast('dom_sell_' + legLabel + '_' + maxCutPx, legLabel + ' LTP ₹' + ltp.toFixed(1) + ' AT SELL WALL ₹' + maxCutPx.toFixed(0), false);
        return '<div class="alert-wall-sell">🚨 AT SELL WALL ₹' + maxCutPx.toFixed(0) + ' (' + distSell.toFixed(1) + ' pts) · BOOK PROFIT</div>';
      }
      if (distBuy <= 10 && maxAddVal > 0) {
        return '<div class="alert-wall-near">⚡ NEAR BUY WALL ₹' + maxAddPx.toFixed(0) + ' (' + distBuy.toFixed(1) + ' pts away)</div>';
      }
      if (distSell <= 10 && maxCutVal < 0) {
        return '<div class="alert-wall-near">⚡ NEAR SELL WALL ₹' + maxCutPx.toFixed(0) + ' (' + distSell.toFixed(1) + ' pts away)</div>';
      }
      return '<div style="margin-top:5px; font-size:10px; color:#8b949e; text-align:center;">Sup: ₹' + maxAddPx.toFixed(0) + ' | Res: ₹' + maxCutPx.toFixed(0) + ' (&gt;10 pts away)</div>';
    }
    function renderDexCircles(leg, d, activeTf) {
      const labelSide = leg === 'ce' ? 'CE' : 'PE';
      const curLtp = leg === 'ce' ? d.ce_ltp : d.pe_ltp;
      const tfs = [
        { key: '2m',  lbl: '2',  net: sumMap(d[leg + '_2m_dom']) },
        { key: '5m',  lbl: '5',  net: sumMap(d[leg + '_5m_dom']) },
        { key: '15m', lbl: '15', net: sumMap(d[leg + '_15m_dom']) },
        { key: '30m', lbl: '30', net: sumMap(d[leg + '_30m_dom']) },
        { key: '60m', lbl: '60', net: sumMap(d[leg + '_60m_dom']) },
        { key: 'day', lbl: 'D',  net: sumMap(d[leg + '_day_dom']) }
      ];
      const greenCnt = tfs.filter(t => t.net > 0).length;
      const shortGreen = tfs[0].net > 0 && tfs[1].net > 0;

      let verdictTxt = '⏸ WAIT / MIXED (' + greenCnt + '/6 Green)';
      let verdictBg  = '#484f58';
      if (greenCnt >= 4 && shortGreen) {
        verdictTxt = '✅ STRONG BUY ' + labelSide + ' (' + greenCnt + '/6 Green)';
        verdictBg  = '#198754';
      } else if (shortGreen) {
        verdictTxt = '⚡ SCALP ' + labelSide + ' ONLY (2m+5m Green)';
        verdictBg  = '#d97706';
      } else if (greenCnt <= 2) {
        verdictTxt = '❌ AVOID ' + labelSide + ' (Sellers Active)';
        verdictBg  = '#dc3545';
      }

      const vwapArr = (d.chart && d.chart[leg + '_vwap']) ? d.chart[leg + '_vwap'] : new Array();
      const lowArr  = (d.chart && d.chart[leg + '_l']) ? d.chart[leg + '_l'] : new Array();
      const curVwap = vwapArr.length ? vwapArr[vwapArr.length - 1] : curLtp;
      const swingLo = lowArr.length ? Math.min(...lowArr.slice(Math.max(0, lowArr.length - 5))) : curLtp * 0.9;
      const slPx    = Math.max(curLtp * 0.88, Math.min(curLtp - 2.0, Math.max(curVwap, swingLo)));
      const riskPts = Math.max(2.0, curLtp - slPx);
      const t1Px    = curLtp + (riskPts * 1.5);
      const t2Px    = curLtp + (riskPts * 2.5);

      const activeDomMap = activeTf === '2m' ? d[leg + '_2m_dom'] : activeTf === '5m' ? d[leg + '_5m_dom'] : activeTf === '15m' ? d[leg + '_15m_dom'] : activeTf === '30m' ? d[leg + '_30m_dom'] : activeTf === '60m' ? d[leg + '_60m_dom'] : d[leg + '_day_dom'];
      const domAlertHtml = getDomProximityAlert(labelSide, activeDomMap, curLtp);
      const domEntries = Object.entries(activeDomMap || {}).map(([px, val]) => [parseFloat(px), val]).sort((a, b) => b[0] - a[0]);
      let domDetailHtml = '';
      if (domEntries.length) {
        let mBuy = domEntries[0], mSell = domEntries[0];
        domEntries.forEach(e => { if (e[1] > mBuy[1]) mBuy = e; if (e[1] < mSell[1]) mSell = e; });
        const trapped = curLtp > mSell[0]
          ? ('<span style="color:#3fb950; font-weight:700;">TRAP ▲ Sellers Trapped</span> · Stop <strong>₹' + mSell[0].toFixed(1) + '</strong>')
          : ('<span style="color:#f85149; font-weight:700;">TRAP ▼ Buyers Trapped</span> · Stop <strong>₹' + mBuy[0].toFixed(1) + '</strong>');
        const maxAbs = Math.max(...domEntries.map(e => Math.abs(e[1])), 1);
        const nearPx = domEntries.reduce((b, c) => Math.abs(c[0] - curLtp) < Math.abs(b - curLtp) ? c[0] : b, domEntries[0][0]);

        domDetailHtml =
          '<div style="margin-top:6px; padding-top:5px; border-top:1px solid #30363d; font-size:10.5px; line-height:1.45;">' +
          '<div style="color:#3fb950; font-weight:700;">▲ MAX Buy: ₹' + mBuy[0].toFixed(1) + ' (+' + fmtK(mBuy[1]) + ')</div>' +
          '<div style="color:#f85149; font-weight:700;">▼ MAX Sell: ₹' + mSell[0].toFixed(1) + ' (' + fmtK(mSell[1]) + ')</div>' +
          '<div>' + trapped + '</div></div>' +
          '<div class="dex-ladder">' + domEntries.slice(0, 12).map(([px, val]) => {
            const isNow = (px === nearPx);
            const pct = Math.min(100, Math.round((Math.abs(val) / maxAbs) * 100));
            const lCol = val < 0 ? '<div style="display:flex; align-items:center; gap:2px;"><span style="color:#f85149; font-size:9.5px;">' + fmtK(val) + '</span><div class="sell-bar" style="width:' + pct + '%;"></div></div>' : '<div></div>';
            const rCol = val > 0 ? '<div style="display:flex; align-items:center; gap:2px;"><div class="buy-bar" style="width:' + pct + '%;"></div><span style="color:#3fb950; font-size:9.5px;">+' + fmtK(val) + '</span></div>' : '<div></div>';
            return '<div class="dex-row' + (isNow ? ' now-px' : '') + '">' + lCol + '<div style="text-align:center; font-weight:700;">' + px.toFixed(1) + (isNow ? ' ◄' : '') + '</div>' + rCol + '</div>';
          }).join('') + '</div>';
      }

      document.getElementById(leg + 'DexMeta').innerHTML =
        '<div style="background:' + verdictBg + '; color:#fff; font-weight:800; font-size:11px; text-align:center; padding:5px 6px; border-radius:5px; margin-bottom:6px;">' + verdictTxt + '</div>' +
        '<div class="tf-circles">' + tfs.map(t => {
          const isPos = t.net >= 0;
          const bg = isPos ? '#00b875' : '#e63946';
          const act = (t.key === activeTf) ? ' active' : '';
          return '<div class="tf-item" data-tf="' + t.key + '" onclick="selectTf(this.dataset.tf)">' +
            '<div class="tf-dot' + act + '" style="background:' + bg + ';">' + t.lbl + '</div>' +
            '<div class="tf-val" style="color:' + (isPos ? '#3fb950' : '#f85149') + ';">' + fmtK(t.net) + '</div>' +
          '</div>';
        }).join('') + '</div>' +
        '<div style="margin-top:6px; padding:4px 5px; background:rgba(255,159,28,0.12); border:1px solid #30363d; border-radius:4px; font-size:10px; text-align:center;">' +
        '<strong style="color:#ff9f1c;">🛑 SL: ₹' + slPx.toFixed(1) + '</strong> | ' +
        '<strong style="color:#00c896;">🎯 T1: ₹' + t1Px.toFixed(1) + '</strong> | ' +
        '<strong style="color:#38bdf8;">🎯 T2: ₹' + t2Px.toFixed(1) + '</strong></div>' +
        domAlertHtml + domDetailHtml;
    }
    async function changeParams() {
      let idx = document.getElementById('idxSel').value;
      let st  = document.getElementById('strikeSel').value;
      let dt  = document.getElementById('dateSel') ? document.getElementById('dateSel').value : '';
      resetZoom();
      clearPwrHist();
      await fetch('/switch?index=' + idx + '&strike=' + st + '&date=' + dt);
      refresh();
    }

    async function refresh() {
      let res = await fetch('/data');
      let d = await res.json();
      lastPayload = d;
      let tf = document.getElementById('tfSel').value;

      let stSel = document.getElementById('strikeSel');
      if (stSel.options.length !== d.available_strikes.length || parseInt(stSel.value) !== d.selected_strike) {
        stSel.innerHTML = d.available_strikes.map(function(s) {
          return '<option value="' + s + '"' + (s === d.selected_strike ? ' selected' : '') + '>Strike ' + s + (s === d.atm ? ' (ATM)' : '') + '</option>';
        }).join('');
        stSel.value = d.selected_strike;
      }

      document.getElementById('hdrInfo').innerHTML = d.index + ' Spot: <span class="spot-pill">' + d.spot.toFixed(2) + '</span> | ATM: <strong>' + d.atm + '</strong> | Sel: <strong>' + d.selected_strike + '</strong>';
      document.getElementById('updTime').innerText = d.last_update;
      document.getElementById('ceTitle').innerText = 'DEX Profile - ' + d.selected_strike + ' CE';
      document.getElementById('peTitle').innerText = 'DEX Profile - ' + d.selected_strike + ' PE';
      document.getElementById('ceLtp').innerText = '◄ now ₹' + d.ce_ltp.toFixed(2);
      document.getElementById('peLtp').innerText = '◄ now ₹' + d.pe_ltp.toFixed(2);

      renderDexCircles('ce', d, tf);
      renderDexCircles('pe', d, tf);

      const rows = d.power_rows || new Array();
      let bestCe = null, worstCe = null, maxCe = -1e15, minCe = 1e15;
      let bestPe = null, worstPe = null, maxPe = -1e15, minPe = 1e15;
      rows.forEach(function(r) {
        const cScore = (r.ce_oi || 0) + (r.ce_pwr * 1000);
        const pScore = (r.pe_oi || 0) + (r.pe_pwr * 1000);
        if (cScore > maxCe) { maxCe = cScore; bestCe = r.strike; }
        if (cScore < minCe) { minCe = cScore; worstCe = r.strike; }
        if (pScore > maxPe) { maxPe = pScore; bestPe = r.strike; }
        if (pScore < minPe) { minPe = pScore; worstPe = r.strike; }
      });

      document.getElementById('pwrBody').innerHTML = rows.map(function(r) {
        let rowCls = r.tag === 'SEL' || r.tag === 'ATM' ? 'atm-row' : '';
        let badgeBg = r.winner === 'CALL' ? '#00c896' : '#f85149';
        let ceStyle = r.strike === bestCe ? 'background:#198754; color:#fff; font-weight:800;'
                    : (r.strike === worstCe && r.ce_pwr < 45 ? 'background:#dc3545; color:#fff; font-weight:800;' : 'color:#00c896; font-weight:700;');
        let peStyle = r.strike === bestPe ? 'background:#198754; color:#fff; font-weight:800;'
                    : (r.strike === worstPe && r.pe_pwr < 45 ? 'background:#dc3545; color:#fff; font-weight:800;' : 'color:#f85149; font-weight:700;');
        return '<tr class="' + rowCls + '">' +
          '<td>' + r.strike + (r.tag === 'ATM' ? ' ★' : '') + '</td>' +
          '<td style="' + ceStyle + '">₹' + r.ce_ltp.toFixed(2) + '</td>' +
          '<td style="' + ceStyle + '">' + r.ce_pwr + '%</td>' +
          '<td style="' + peStyle + '">₹' + r.pe_ltp.toFixed(2) + '</td>' +
          '<td style="' + peStyle + '">' + r.pe_pwr + '%</td>' +
          '<td><span class="badge" style="background:' + badgeBg + '; color:#fff;">' + r.winner + '</span></td>' +
        '</tr>';
      }).join('');
      if (rows.length) {
        let totCePwr = 0, totPePwr = 0;
        rows.forEach(function(r) {
          const ceWeight = (r.ce_pwr - 50) / 50.0;
          const peWeight = (r.pe_pwr - 50) / 50.0;
          totCePwr += Math.round(((r.ce_oi || 0) + r.ce_ltp * 100) * ceWeight);
          totPePwr += Math.round(((r.pe_oi || 0) + r.pe_ltp * 100) * peWeight);
        });
        const fullTime = (d.last_update || '').split(' ')[0];
        const minKey   = fullTime.slice(0, 5);
        const lastRow  = pwrHistory.length ? pwrHistory[0] : null;

        if (!lastRow || (minKey && lastRow.minKey !== minKey)) {
          const ceChg = lastRow && lastRow.ce ? (((totCePwr - lastRow.ce) / Math.abs(lastRow.ce)) * 100).toFixed(2) : null;
          const peChg = lastRow && lastRow.pe ? (((totPePwr - lastRow.pe) / Math.abs(lastRow.pe)) * 100).toFixed(2) : null;
          const sent  = totCePwr >= totPePwr ? 'Call Buyers Strong' : 'Put Buyers Strong';
          pwrHistory.unshift({ time: fullTime, minKey: minKey, ce: totCePwr, pe: totPePwr, ceChg: ceChg, peChg: peChg, sent: sent });
          if (pwrHistory.length > 5) pwrHistory.pop();
        } else if (lastRow && lastRow.minKey === minKey) {
          lastRow.time = fullTime;
          lastRow.ce   = totCePwr;
          lastRow.pe   = totPePwr;
          lastRow.sent = totCePwr >= totPePwr ? 'Call Buyers Strong' : 'Put Buyers Strong';
          if (pwrHistory.length > 1) {
            const prevR = pwrHistory[1];
            lastRow.ceChg = prevR.ce ? (((totCePwr - prevR.ce) / Math.abs(prevR.ce)) * 100).toFixed(2) : null;
            lastRow.peChg = prevR.pe ? (((totPePwr - prevR.pe) / Math.abs(prevR.pe)) * 100).toFixed(2) : null;
          }
        }

        document.getElementById('pwrHistBody').innerHTML = pwrHistory.map(function(h, idx) {
          const isCall = h.sent.indexOf('Call') >= 0;
          const pillBg = isCall ? '#238636' : '#da3633';
          const cePill = h.ce >= 0 ? '#238636' : '#da3633';
          const pePill = h.pe >= 0 ? '#da3633' : '#238636';
          const latestTag = idx === 0 ? ' <span style="background:#d97706; color:#fff; padding:1px 4px; border-radius:3px; font-size:9px;">Latest</span>' : '';
          const ceDot = h.ceChg === null ? '' : (parseFloat(h.ceChg) >= 0 ? '<span style="color:#3fb950;">●</span> ' : '<span style="color:#f85149;">●</span> ');
          const peDot = h.peChg === null ? '' : (parseFloat(h.peChg) < 0  ? '<span style="color:#3fb950;">●</span> ' : '<span style="color:#f85149;">●</span> ');
          return '<tr style="' + (idx === 0 ? 'background:rgba(217,119,6,0.12);' : '') + '">' +
            '<td>' + h.time + latestTag + '</td>' +
            '<td><span style="background:' + cePill + '; color:#fff; padding:2px 5px; border-radius:4px; font-weight:700;">' + h.ce.toLocaleString('en-IN') + '</span></td>' +
            '<td>' + ceDot + (h.ceChg !== null ? '(' + (h.ceChg >= 0 ? '+' : '') + h.ceChg + '%)' : 'N/A') + '</td>' +
            '<td><span style="background:' + pePill + '; color:#fff; padding:2px 5px; border-radius:4px; font-weight:700;">' + h.pe.toLocaleString('en-IN') + '</span></td>' +
            '<td>' + peDot + (h.peChg !== null ? '(' + (h.peChg >= 0 ? '+' : '') + h.peChg + '%)' : 'N/A') + '</td>' +
            '<td><span style="background:' + pillBg + '; color:#fff; padding:2px 5px; border-radius:4px; font-size:9.5px; font-weight:700;">' + h.sent + '</span></td>' +
          '</tr>';
        }).join('');

        if (pwrHistory.length >= 2) {
          const newest = pwrHistory[0], oldest = pwrHistory[pwrHistory.length - 1];
          const ceDiff = newest.ce - oldest.ce, peDiff = newest.pe - oldest.pe;
          const ceDiffPct = oldest.ce ? ((ceDiff / Math.abs(oldest.ce)) * 100).toFixed(2) : '0.00';
          const peDiffPct = oldest.pe ? ((peDiff / Math.abs(oldest.pe)) * 100).toFixed(2) : '0.00';
          document.getElementById('pwr5mDeltaBox').innerHTML =
            '<strong>Last ' + pwrHistory.length + '-Min Power Shift:</strong> ' +
            '<span style="color:' + (ceDiff >= 0 ? '#3fb950' : '#f85149') + '; font-weight:700;">CE ' + (ceDiff >= 0 ? '▲ +' : '▼ ') + ceDiff.toLocaleString('en-IN') + ' (' + (ceDiff >= 0 ? '+' : '') + ceDiffPct + '%)</span> | ' +
            '<span style="color:' + (peDiff >= 0 ? '#f85149' : '#3fb950') + '; font-weight:700;">PE ' + (peDiff >= 0 ? '▲ +' : '▼ ') + peDiff.toLocaleString('en-IN') + ' (' + (peDiff >= 0 ? '+' : '') + peDiffPct + '%)</span>';
        } else {
          document.getElementById('pwr5mDeltaBox').innerHTML = '<span style="color:#8b949e;">Collecting 5-min power delta...</span>';
        }
        if (pwrHistory.length) {
          const topH = pwrHistory[0];
          const isBull = topH.ce >= topH.pe;
          const strPct = ((Math.abs(isBull ? topH.ce : topH.pe) / Math.max(Math.abs(topH.ce) + Math.abs(topH.pe), 1)) * 100).toFixed(1);
          const caseTxt = (topH.ce >= 0 && topH.pe >= 0) ? 'Both Positive (CE +ve, PE +ve)'
                        : (topH.ce < 0 && topH.pe < 0)   ? 'Both Negative (CE -ve, PE -ve)'
                        : 'Mixed Polarity (CE vs PE)';
          const logicTxt = isBull
            ? ('CE (' + topH.ce.toLocaleString('en-IN') + ') > PE (' + topH.pe.toLocaleString('en-IN') + ') → Call Buyers Strong')
            : ('PE (' + topH.pe.toLocaleString('en-IN') + ') > CE (' + topH.ce.toLocaleString('en-IN') + ') → Put Buyers Strong');

         document.getElementById('curSentimentBox').innerHTML =
           '<div><span style="color:#8b949e;">Current Market Sentiment: </span>' +
           '<span class="badge" style="background:' + (isBull ? '#238636' : '#da3633') + '; color:#fff;">' + (isBull ? '🐂📈 ' : '🐻📉 ') + topH.sent + '</span> ' +
           '<span class="badge" style="background:' + (isBull ? '#238636' : '#da3633') + '; color:#fff;">' + (isBull ? 'BULLISH' : 'BEARISH') + '</span> ' +
           '<strong>Strength: ' + strPct + '%</strong></div>';

        }
      }

      const ceVwapLast = (d.chart.ce_vwap && d.chart.ce_vwap.length) ? d.chart.ce_vwap[d.chart.ce_vwap.length - 1] : d.ce_ltp;
      const peVwapLast = (d.chart.pe_vwap && d.chart.pe_vwap.length) ? d.chart.pe_vwap[d.chart.pe_vwap.length - 1] : d.pe_ltp;
      const cePocVal   = d.ce_poc || ceVwapLast;
      const pePocVal   = d.pe_poc || peVwapLast;
      const strTloc    = d.str_tloc || (ceVwapLast + peVwapLast);
      const strNow     = d.ce_ltp + d.pe_ltp;

      document.getElementById('ribCePoc').innerText = cePocVal.toFixed(2);
      document.getElementById('ribPePoc').innerText = pePocVal.toFixed(2);
      document.getElementById('ribStrTloc').innerText = strTloc.toFixed(2);
      document.getElementById('ribStrNowLbl').innerText = 'STR NOW: ₹' + strNow.toFixed(2);

      const ceLtpBox = document.getElementById('ribCeLtpBox');
      ceLtpBox.innerText = 'LTP: ₹' + d.ce_ltp.toFixed(2);
      ceLtpBox.style.color = (d.ce_ltp >= cePocVal) ? '#3fb950' : '#f85149';

      const peLtpBox = document.getElementById('ribPeLtpBox');
      peLtpBox.innerText = 'LTP: ₹' + d.pe_ltp.toFixed(2);
      peLtpBox.style.color = (d.pe_ltp >= pePocVal) ? '#3fb950' : '#f85149';


      function updatePocProximity(elId, labelLeg, pocVal, ltpVal) {
        const el = document.getElementById(elId);
        if (!el || !pocVal || !ltpVal) return;
        const dist = Math.abs(ltpVal - pocVal);
        if (dist <= 5) {
          const isAbove = ltpVal >= pocVal;
          showVisualToast('poc_' + labelLeg + '_' + pocVal.toFixed(0), labelLeg + ' LTP ₹' + ltpVal.toFixed(1) + ' reached POC ₹' + pocVal.toFixed(0), isAbove);
          el.innerHTML = '<div class="' + (isAbove ? 'alert-wall-buy' : 'alert-wall-sell') + '">🚨 AT POC ₹' + pocVal.toFixed(0) + ' (' + dist.toFixed(1) + ' pts)</div>';
        } else if (dist <= 10) {
          el.innerHTML = '<div class="alert-wall-near">⚡ NEAR POC (' + dist.toFixed(1) + ' pts away)</div>';
        } else {
          el.innerHTML = '<div style="font-size:9.5px; color:#8b949e; margin-top:2px;">Gap: ' + dist.toFixed(1) + ' pts</div>';
        }
      }
      updatePocProximity('ribCePocAlert', 'CE', cePocVal, d.ce_ltp);
      updatePocProximity('ribPePocAlert', 'PE', pePocVal, d.pe_ltp);

      window.prevCePoc = window.prevCePoc || cePocVal;
      window.prevPePoc = window.prevPePoc || pePocVal;
      if (cePocVal > window.prevCePoc) {
        document.getElementById('ribCePocSub').innerHTML = '<span style="color:#3fb950; font-weight:700;">▲ FRESH BUYING (' + window.prevCePoc.toFixed(0) + ' → ' + cePocVal.toFixed(0) + ')</span>';
        window.prevCePoc = cePocVal;
      } else if (cePocVal < window.prevCePoc) {
        document.getElementById('ribCePocSub').innerHTML = '<span style="color:#f85149; font-weight:700;">▼ SELLING / UNWIND (' + window.prevCePoc.toFixed(0) + ' → ' + cePocVal.toFixed(0) + ')</span>';
        window.prevCePoc = cePocVal;
      }
      if (pePocVal > window.prevPePoc) {
        document.getElementById('ribPePocSub').innerHTML = '<span style="color:#3fb950; font-weight:700;">▲ FRESH BUYING (' + window.prevPePoc.toFixed(0) + ' → ' + pePocVal.toFixed(0) + ')</span>';
        window.prevPePoc = pePocVal;
      } else if (pePocVal < window.prevPePoc) {
        document.getElementById('ribPePocSub').innerHTML = '<span style="color:#f85149; font-weight:700;">▼ SELLING / UNWIND (' + window.prevPePoc.toFixed(0) + ' → ' + pePocVal.toFixed(0) + ')</span>';
        window.prevPePoc = pePocVal;
      }
      let ceWins = rows.filter(r => r.winner === 'CALL').length;
      let peWins = rows.length - ceWins;
      let bull = ceWins >= peWins;
      const mt = document.getElementById('ribMultiTrend');
      mt.innerText = bull ? 'BULLISH' : 'BEARISH';
      mt.style.background = bull ? '#238636' : '#da3633';

      let ceHtml = '', peHtml = '';
      for (let idx = 0; idx < 5; idx++) {
        ceHtml += '<span class="dot" style="background:' + (idx < ceWins ? '#3fb950' : '#484f58') + ';"></span>';
        peHtml += '<span class="dot" style="background:' + (idx < peWins ? '#f85149' : '#484f58') + ';"></span>';
      }
      document.getElementById('ceDots').innerHTML = ceHtml + ' (' + ceWins + 'G/' + (5 - ceWins) + 'R)';
      document.getElementById('peDots').innerHTML = peHtml + ' (' + (5 - peWins) + 'G/' + peWins + 'R)';

      const isTrending = strNow >= strTloc;
      const tb = document.getElementById('ribTrendBadge');
      const subEl = document.getElementById('ribStrSub');
      tb.innerText = isTrending ? 'TRENDING' : 'CHOP / VOLATILE';
      tb.style.background = isTrending ? '#238636' : '#d97706';
      if (isTrending) {
        subEl.className = '';
        subEl.style.color = '#3fb950';
        subEl.style.fontWeight = '700';
        subEl.innerText = 'STR ₹' + strNow.toFixed(0) + ' >= TLOC (Buyers Winning)';
      } else {
        subEl.className = 'blink-red';
        subEl.innerText = 'STR ₹' + strNow.toFixed(0) + ' < TLOC (Avoid Buying)';
      }

      const activeSide = bull ? 'CALL' : 'PUT';
      const actLeg     = bull ? 'ce' : 'pe';
      const actLtp     = bull ? d.ce_ltp : d.pe_ltp;
      const actPoc     = bull ? cePocVal : pePocVal;
      const actVwap    = bull ? ceVwapLast : peVwapLast;
      const strSide    = (d.ce_ltp - ceVwapLast) >= (d.pe_ltp - peVwapLast) ? 'CALL (CE)' : 'PUT (PE)';

      const ceTsArr = (d.chart && d.chart.ce && d.chart.ce.length) ? calcTsSeries(d.chart.ce, d.chart.ce_h, d.chart.ce_l) : new Array();
      const peTsArr = (d.chart && d.chart.pe && d.chart.pe.length) ? calcTsSeries(d.chart.pe, d.chart.pe_h, d.chart.pe_l) : new Array();
      const ceTsNow = ceTsArr.length ? ceTsArr[ceTsArr.length - 1] : 0;
      const peTsNow = peTsArr.length ? peTsArr[peTsArr.length - 1] : 0;
      const actTs   = bull ? ceTsNow : peTsNow;

      const actLowArr = (d.chart && d.chart[actLeg + '_l']) ? d.chart[actLeg + '_l'] : new Array();
      const actSwing  = actLowArr.length ? Math.min(...actLowArr.slice(Math.max(0, actLowArr.length - 5))) : actLtp * 0.9;
      const finSl     = Math.max(actLtp * 0.88, Math.min(actLtp - 2.0, Math.max(actVwap, actSwing)));
      const finRisk   = Math.max(2.0, actLtp - finSl);
      const finT1     = actLtp + (finRisk * 1.5);
      const finT2     = actLtp + (finRisk * 2.5);

      const actDom = tf === '2m' ? d[actLeg + '_2m_dom'] : tf === '5m' ? d[actLeg + '_5m_dom'] : tf === '15m' ? d[actLeg + '_15m_dom'] : tf === '30m' ? d[actLeg + '_30m_dom'] : tf === '60m' ? d[actLeg + '_60m_dom'] : d[actLeg + '_day_dom'];
      const dEnt = Object.entries(actDom || {}).map(([px, v]) => [parseFloat(px), v]).sort((a, b) => b[1] - a[1]);
      const dBuyPx = dEnt.length ? dEnt[0][0] : actLtp;
      const dSellPx = dEnt.length ? dEnt[dEnt.length - 1][0] : actLtp;
      const trapStr = actLtp > dSellPx ? ('Sellers Trapped > ₹' + dSellPx.toFixed(0)) : ('Buyers Trapped < ₹' + dBuyPx.toFixed(0));

      const passTs       = actTs > 0;
      const passStraddle = isTrending;
      const passPoc      = actLtp >= actPoc;
      const passVwap     = actLtp >= actVwap;
      const allValid     = passTs && passStraddle && passPoc && passVwap;

      let blockReasons = new Array();
      if (!passStraddle) blockReasons.push('Straddle < TLOC');
      if (!passTs)       blockReasons.push('TS (' + actTs.toFixed(0) + ') <= 0');
      if (!passPoc)      blockReasons.push('LTP < POC (₹' + actPoc.toFixed(0) + ')');
      if (!passVwap)     blockReasons.push('LTP < VWAP');

      document.getElementById('masterLines').innerHTML =
        '<div><strong>Trend:</strong> <span style="color:' + (bull ? '#3fb950' : '#f85149') + '; font-weight:800;">' + (bull ? 'BULLISH' : 'BEARISH') + '</span> · <strong>MSV:</strong> <span style="color:' + (bull ? '#3fb950' : '#f85149') + '; font-weight:800;">' + activeSide + '</span> (' + ceWins + 'G/' + peWins + 'R)</div>' +
        '<div><strong>TrendScalper (TS):</strong> <span style="color:' + (passTs ? '#3fb950' : '#f85149') + '; font-weight:800;">' + (passTs ? '✅ PASS' : '❌ FAIL') + '</span> (CE: ' + ceTsNow.toFixed(0) + ' | PE: ' + peTsNow.toFixed(0) + ')</div>' +
        '<div><strong>Straddle Check:</strong> <span style="color:' + (passStraddle ? '#3fb950' : '#f85149') + '; font-weight:800;">' + (passStraddle ? '✅ PASS' : '❌ FAIL') + '</span> (' + strSide + ' · STR ₹' + strNow.toFixed(0) + ' vs TLOC ₹' + strTloc.toFixed(0) + ')</div>' +
        '<div><strong>LTP vs POC/VWAP:</strong> ' + (passPoc ? '<span style="color:#3fb950;">Above POC</span>' : '<span style="color:#f85149;">Below POC</span>') + ' · ' + (passVwap ? '<span style="color:#3fb950;">Above VWAP</span>' : '<span style="color:#f85149;">Below VWAP</span>') + '</div>' +
        '<div style="grid-column: span 2;"><strong>DOM Levels (' + activeSide + '):</strong> ' + (actLtp >= dBuyPx ? 'Above' : 'Below') + ' Max Buy (₹' + dBuyPx.toFixed(0) + ') · ' + (actLtp >= dSellPx ? 'Above' : 'Below') + ' Max Sell (₹' + dSellPx.toFixed(0) + ') · <strong>' + trapStr + '</strong></div>';

      const finalBg = allValid ? (bull ? '#198754' : '#dc3545') : '#484f58';
      const finalAction = allValid
        ? ('✅ CONFIRMED BUY ' + d.selected_strike + ' ' + (bull ? 'CE' : 'PE'))
        : ('⏸ NO TRADE — Blocked: ' + blockReasons.join(' + '));

      document.getElementById('masterFinalBox').style.background = finalBg;
      document.getElementById('masterFinalBox').innerHTML =
        '<div style="font-size:14.5px; font-weight:900; color:#fff;">' + finalAction + '</div>' +
        '<div style="font-size:11px; color:#fff; margin-top:4px; font-weight:700;">Entry: ₹' + actLtp.toFixed(1) + ' | 🛑 SL: ₹' + finSl.toFixed(1) + ' | 🎯 T1: ₹' + finT1.toFixed(1) + ' | 🎯 T2: ₹' + finT2.toFixed(1) + '</div>';
      if (document.getElementById('visCharts').checked) drawAllPanes(d.chart);
    }
    setInterval(refresh, 1000);
    refresh();
  </script>
</body>
</html>
"""

@app.route("/")
def home():
    return render_template_string(HTML_PAGE)

@app.route("/data")
def get_data():
    with lock:
        return jsonify(state)

   
@app.route("/switch")
def switch():
     idx = request.args.get("index", "NIFTY").upper()
     st  = request.args.get("strike", "")
     dt  = request.args.get("date", "").strip()
     if idx in INDEX_CFG:
        with lock:
            state["study_date"] = dt
     custom_st = int(st) if (st.isdigit() and idx == state["index"]) else None
     init_index(idx, custom_strike=custom_st)
     return jsonify({"ok": True})

@app.route("/update_token", methods=["POST"])
def update_token():
    global CLIENT_ID, ACCESS_TOKEN
    body = request.get_json(silent=True) or {}
    if body.get("client_id"):
        CLIENT_ID = body["client_id"].strip()
    if body.get("access_token"):
        ACCESS_TOKEN = body["access_token"].strip()
    dhan_client["api"] = dhanhq(DhanContext(CLIENT_ID, ACCESS_TOKEN))
    ok = init_index(state["index"])
    return jsonify({"ok": ok})

if __name__ == "__main__":
    init_index("NIFTY")
    threading.Thread(target=poll_worker, daemon=True).start()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
