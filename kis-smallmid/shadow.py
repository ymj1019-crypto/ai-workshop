"""Isolated diagnostic smallmid shadow replay. No broker client, network or orders."""
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import argparse
import json
import math
import os
import re
import sqlite3

KST = timezone(timedelta(hours=9))
PRICE = ("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100")
BOOK = ("/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn", "FHKST01010200")
PROTINA = frozenset("468530 950160 226950 310210 290650 141080 298380 086520".split())
BUCKETS = {"SEC", "SFT", "PRT", "PWR"}
FEE = 0.00015
# CP949 decoded character offsets; the published suffix lengths include newline.
LAYOUT = {
    "KOSPI": (227, 22, (29, 32, 60, 61, 62, 65, 66, 67, 158, 160), 63, 105, 113),
    "KOSDAQ": (221, 18, (24, 27, 30, 55, 56, 57, 60, 61, 62, 153, 155), 58, 100, 108),
}

def number(x):
    s = str(x)
    if not re.fullmatch(r"[0-9]+", s):
        raise ValueError("invalid unsigned integer")
    return int(s)

def valid_code(x):
    return isinstance(x, str) and bool(re.fullmatch(r"[0-9]{6}", x))

def parse_master(path, market):
    size, etp, flags, warning, listed, shares = LAYOUT[market]
    result = {}
    with Path(path).open(encoding="cp949") as handle:
        for raw in handle:
            line = raw.rstrip("\r\n")
            head, tail = line[:-size], line[-size:]
            if len(head) < 22:
                raise ValueError("short master row")
            code, name = head[:9].strip(), head[21:].strip()
            if not valid_code(code) or tail[:2] != "ST":
                continue
            if not name or re.search(r"스팩|SPAC|기업인수목적|(?:\d?우[A-C]?)$", name, re.I):
                continue
            if (tail[warning:warning+2] != "00" or tail[etp] not in "0N "
                or any(tail[i] not in "0N" for i in flags)):
                continue
            listing_text = tail[listed:listed+8]
            if not re.fullmatch(r"[0-9]{8}", listing_text):
                raise ValueError("malformed list date")
            listed_at = datetime.strptime(listing_text, "%Y%m%d").date()
            listed_shares_raw = number(tail[shares:shares+15].strip())
            if not listed_shares_raw or code in result:
                raise ValueError("invalid or duplicate master record")
            result[code] = (market, listed_at, listed_shares_raw)
    if not result:
        raise ValueError("zero verified common stocks in master")
    return result

def safe_price(code, envelope, allowed_status, allowed_vi):
    p = envelope.get("output")
    if envelope.get("rt_cd") != "0" or not isinstance(p, dict) or p.get("stck_shrn_iscd") != code:
        return "F_RISK_LIVE", None
    if p.get("vi_cls_code") not in allowed_vi:
        return "F_VI_WAIT", None
    if (p.get("iscd_stat_cls_code") not in allowed_status or p.get("mrkt_warn_cls_code") != "00"
        or any(p.get(f) not in {"N", "0"} for f in ("temp_stop_yn", "mang_issu_cls_code",
                    "invt_caful_yn", "short_over_yn", "sltr_yn"))):
        return "F_RISK_LIVE", None
    try:
        if min(number(p[k]) for k in ("stck_prpr","stck_oprc","aspr_unit")) < 1:
            raise ValueError()
    except (KeyError, ValueError):
        return "F_RISK_LIVE", None
    return None, p

def quote(book, now, tick, price_floor, prev, limit_up, code=None):
    try:
        if book.get("rt_cd") != "0":
            raise ValueError()
        if code is not None:
            meta=book["output2"]
            if not isinstance(meta,dict) or meta.get("stck_shrn_iscd") != code:
                raise ValueError()
        data = book["output1"]
        if isinstance(data, list) and len(data) == 1:
            data = data[0]
        if not isinstance(data, dict):
            raise ValueError()
        hour = data["aspr_acpt_hour"]
        if not re.fullmatch(r"[0-9]{6}",hour):
            raise ValueError()
        stamp = datetime.combine(now.date(), datetime.strptime(hour,"%H%M%S").time(), KST)
        if not 0 <= (now - stamp).total_seconds() <= 300:
            raise ValueError()
        bid = number(data["bidp1"])
        levels = [(number(data[f"askp{i}"]), number(data[f"askp_rsqn{i}"])) for i in (1,2,3)]
        ask = levels[0][0]
        if not 0 < bid < ask or not levels[0][1]:
            raise ValueError()
        if not (ask < levels[1][0] < levels[2][0]):
            raise ValueError()
    except (AttributeError, KeyError, ValueError, TypeError):
        return "F_NOQUOTE", None
    if ask-bid > 3*tick or (ask-bid)*1000 > 4*bid:
        return "F_SPREAD", None
    # Only size eligible displayed asks within the simulated price limit. Refuse ambiguous tick tiers.
    fill = ask + tick
    if any(x % tick for x in (bid, ask, fill)):
        return "F_TICK", None
    if fill * 100 > prev * 103 or fill * 100 > price_floor * 101 or fill > limit_up:
        return "F_PRICE_CAP", None
    total = sum(q for _, q in levels)
    available = sum(q for px,q in levels if px <= fill)
    return None, (fill, total//3, available)

def connect(path):
    # The fixed companion filename is outside all existing v3 files. No caller-supplied DB path.
    if path.is_symlink():
        raise ValueError("ledger cannot be a symlink")
    db = sqlite3.connect(path, timeout=1)
    with db:
        db.execute("BEGIN IMMEDIATE")
        kind = db.execute("PRAGMA application_id").fetchone()[0]
        objects = db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','trigger','view')").fetchall()
        if kind != 0x534D4944 and (kind != 0 or objects):
            raise ValueError("not a smallmid ledger")
        db.execute("PRAGMA application_id=1397573956")
        db.execute("""CREATE TABLE IF NOT EXISTS sm_entry (
            day TEXT NOT NULL, code TEXT PRIMARY KEY, sector TEXT NOT NULL,
            pattern TEXT NOT NULL, qty INTEGER NOT NULL CHECK(qty>0),
            price INTEGER NOT NULL CHECK(price>0), cost REAL NOT NULL,
            notional REAL NOT NULL)""")
        db.execute("CREATE TABLE IF NOT EXISTS sm_config (id INTEGER PRIMARY KEY CHECK(id=1), capital INTEGER NOT NULL)")
    return db

def run(data, db, masters, now):
    if os.environ.get("DRY_RUN") != "true":
        raise ValueError("DRY_RUN=true required")
    day = now.date().isoformat()
    if now.tzinfo is None or now.utcoffset() != timedelta(hours=9):
        raise ValueError("explicit KST input required")
    previous = data["prev_session"]
    if (date.fromisoformat(day) - date.fromisoformat(previous)).days not in range(1,8):
        raise ValueError("invalid preceding session metadata")
    if data["session"] != day or data["master_session"] != day or data["v3_session"] != day:
        raise ValueError("missing current-session master or v3 exclusion")
    top = set(data["v3_top60"])
    if len(top) != 60 or not all(map(valid_code,top)):
        raise ValueError("v3 top60 must contain 60 unique six-digit codes")
    extra = set(data.get("protina_additional", []))
    if not all(map(valid_code,extra)):
        raise ValueError("invalid extra exclusion code")
    # An explicit same-session approved whitelist is mandatory. No positively risky values accepted.
    statuses = set(data["reviewed_normal_status_codes"])
    vi = set(data["reviewed_inactive_vi_codes"])
    if not statuses or not vi or not statuses <= {"00", "11"} or not vi <= {"N","0","00"}:
        raise ValueError("missing or unsafe whitelist")
    # Normalized previous-close feature file carries PIT metadata. Sizing uses raw, not adjusted price.
    capital = number(data["ledger_base"])
    if not capital:
        raise ValueError("ledger base must be positive")
    rejects = {}
    def reject(key):
        rejects[key] = rejects.get(key, 0) + 1
    scales=data["reviewed_master_share_scales"]
    if set(scales) != set(LAYOUT) or any(type(v) is not int or v not in (1,1000) for v in scales.values()):
        raise ValueError("missing reviewed listed-share units")
    universe = []
    seen = set()
    overlap = pre = 0
    for row in data["rows"]:
        code = row["code"]
        if not valid_code(code) or code in seen or row["asof"] != previous:
            raise ValueError("invalid or duplicate daily feature key")
        seen.add(code)
        if code in PROTINA | extra:
            reject("F_DUP_PROTINA"); continue
        if code not in masters:
            reject("F_RISK_FLAG"); continue
        market, listed, shares_raw = masters[code]
        # Cross-check KIS share units before generating this normalized PIT field.
        close, shares = number(row["close"]), number(row["shares_normalized"])
        adv = number(row["adv20"])
        if shares != shares_raw*scales[market]:
            reject("F_MCAP_SOURCE"); continue
        if row["listed_sessions"] < 60 or listed > date.fromisoformat(previous):
            reject("F_LISTED"); continue
        if not 2_000 <= close <= 200_000:
            reject("F_PRICE"); continue
        if not 150_000_000_000 <= close*shares <= 2_000_000_000_000:
            reject("F_MCAP"); continue
        if not 3_000_000_000 <= adv <= 50_000_000_000:
            reject("F_ADV"); continue
        if row["sector"] not in BUCKETS:
            reject("F_SECTOR"); continue
        pre += 1
        if code in top:
            overlap += 1
            reject("F_DUP_V3"); continue
        universe.append(row)
    result = {"mode": "smallmid_shadow_fixture", "trade_date":day, "orders_sent":0,
              "universe":len(universe),"entries":[], "rejects":rejects}
    if pre and overlap/pre > .30:
        reject("F_V3_OVERLAP"); return result
    if len(universe) < 20:
        reject("F_UNIVERSE_MIN"); return result
    if not time(9,15) <= now.time() <= time(14,30):
        reject("F_TIME"); return result
    if data["kosdaq_above_ma60"] is not True:
        reject("F_MARKET"); return result
    if data["risk_paused"] is not False:
        reject("F_KILL"); return result
    candidates = []
    for row in universe:
        chosen = "P1" if row.get("p1") is True else "P2" if row.get("p2") is True else None
        if chosen:
            candidates.append((chosen, row["code"], row))
        else:
            reject("F_PATTERN")
    candidates.sort(key=lambda a:(a[0],a[1]))
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO sm_config VALUES (1,?)",(capital,))
        if db.execute("SELECT capital FROM sm_config WHERE id=1").fetchone()[0] != capital:
            raise ValueError("ledger base mismatch")
        holdings = db.execute("SELECT day,code,sector,notional,cost,qty,price FROM sm_entry").fetchall()
        for pat, code, row in candidates[:4]:
            sector = row["sector"]
            if any(h[1] == code for h in holdings):
                reject("F_HELD"); continue
            if len(holdings) >= 5 or sum(h[2] == sector for h in holdings) >= 2:
                reject("F_SLOTS"); continue
            if sum(h[0] == day for h in holdings) >= 2:
                reject("F_DAILY_CAP"); continue
            bundle = data["snapshots"].get(code, {})
            try:
                ts = datetime.fromisoformat(bundle["price_at"])
                if (ts.tzinfo is None or not 0 <= (now-ts).total_seconds() <= 300):
                    raise ValueError()
                issue, p = safe_price(code,bundle["price"],statuses,vi)
            except (ValueError, KeyError, TypeError, AttributeError):
                reject("F_RISK_LIVE"); continue
            if issue:
                reject(issue); continue
            op, prev, tick = number(p["stck_oprc"]), number(row["close"]), number(p["aspr_unit"])
            if op*100 >= prev*103 or op*100 < prev*97:
                reject("F_GAP_UP" if op>prev else "F_GAP_DOWN"); continue
            try:
                limit_up=number(p["stck_mxpr"])
            except (ValueError, KeyError):
                reject("F_RISK_LIVE"); continue
            issue, order = quote(bundle.get("book",{}),now,tick,op,prev,limit_up,code)
            if issue:
                reject(issue); continue
            px, depth_cap, displayed = order
            spent = sum(h[3]+h[4] for h in holdings)
            heat = sum(h[3]*.07 for h in holdings)
            budget = min(capital*.15,capital*.01/.07,number(row["adv20"])*.005,
                         (capital*.75-spent)/(1+FEE), (capital*.05-heat)/.07)
            qty = math.floor(budget/px)
            if qty < 1:
                reject("F_CASH"); continue
            qty = min(qty, depth_cap, displayed)
            if qty < 1:
                reject("F_DEPTH"); continue
            value, fee = px*qty, px*qty*FEE
            db.execute("INSERT INTO sm_entry VALUES(?,?,?,?,?,?,?,?)",
                       (day,code,sector,pat,qty,px,fee,value))
            holdings.append((day,code,sector,value,fee,qty,px))
            result["entries"].append({"code":code,"pattern":pat,"qty":qty,"price":px,"fee":fee})
    if len(candidates)>4:
        rejects["F_SCAN_CAP"]=len(candidates)-4
    return result

def main():
    if os.environ.get("DRY_RUN") != "true":
        return 9
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("--kospi", required=True, type=Path)
    cli.add_argument("--kosdaq", required=True, type=Path)
    args = cli.parse_args()
    try:
        data=json.loads(args.snapshot.read_text(encoding="utf-8"))
        master=parse_master(args.kospi,"KOSPI")
        kosdaq=parse_master(args.kosdaq,"KOSDAQ")
        if master.keys() & kosdaq.keys():
            raise ValueError("cross-market duplicate master code")
        # Fixture time, not a live timestamp. No wall-clock execution or scheduling.
        now=datetime.fromisoformat(data["scan_at"])
        db=connect(Path(__file__).resolve().parent/"smallmid-fixture.sqlite3")
        try:
            print(json.dumps(run(data,db,master|kosdaq,now), ensure_ascii=False, allow_nan=False))
        finally:
            db.close()
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        # Refuse to echo paths, raw responses, or input data.
        print(json.dumps({"mode":"smallmid_shadow_fixture","orders_sent":0,"error":"F_INPUT_OR_LEDGER"}))
        return 2
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
