import os
import sqlite3
from datetime import datetime, timezone, timedelta
import requests
from flask import Flask, jsonify, request

app = Flask(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"
}
KST = timezone(timedelta(hours=9))


def db_path():
    base = os.environ.get("DATA_DIR") or "."
    return os.path.join(base, "virtual_accounts.db")


def get_db():
    conn = sqlite3.connect(db_path(), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS account_configs (
            user_id TEXT PRIMARY KEY,
            initial_cash INTEGER NOT NULL DEFAULT 10000000,
            order_size INTEGER NOT NULL DEFAULT 1000000
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            brief_date TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            sector TEXT NOT NULL,
            entry_price INTEGER NOT NULL,
            current_price INTEGER NOT NULL,
            qty INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            exit_price INTEGER DEFAULT 0,
            exit_amount INTEGER DEFAULT 0,
            bought_at TEXT NOT NULL,
            closed_at TEXT DEFAULT '',
            UNIQUE(user_id, brief_date, code, status)
        )
        """
    )
    conn.commit()
    return conn


def current_user_id():
    return (request.headers.get("X-User") or "owner-local").strip() or "owner-local"


def now_iso():
    return datetime.now(KST).isoformat(timespec="seconds")


@app.get("/api/load")
def load():
    return jsonify({"ok": True, "backend": "ready", "multi_user": True})


@app.get("/api/account")
def get_account():
    uid = current_user_id()
    with get_db() as conn:
        row = conn.execute(
            "SELECT initial_cash, order_size FROM account_configs WHERE user_id = ?",
            (uid,),
        ).fetchone()
        if row:
            cfg = {"initialCash": row["initial_cash"], "orderSize": row["order_size"]}
        else:
            cfg = {"initialCash": 10000000, "orderSize": 1000000}
            conn.execute(
                "INSERT OR IGNORE INTO account_configs (user_id, initial_cash, order_size) VALUES (?, ?, ?)",
                (uid, cfg["initialCash"], cfg["orderSize"]),
            )
            conn.commit()

        pos_rows = conn.execute(
            """
            SELECT id, brief_date AS date, code, name, sector, entry_price AS entryPrice,
                   current_price AS currentPrice, qty, amount, status,
                   exit_price AS exitPrice, exit_amount AS exitAmount,
                   bought_at AS boughtAt, closed_at AS closedAt
            FROM positions
            WHERE user_id = ?
            ORDER BY id DESC
            """,
            (uid,),
        ).fetchall()
        positions = [dict(r) for r in pos_rows]
    return jsonify({"ok": True, "userId": uid, "config": cfg, "positions": positions})


@app.post("/api/account/config")
def set_account_config():
    uid = current_user_id()
    body = request.get_json(silent=True) or {}
    initial_cash = max(100000, int(body.get("initialCash") or 10000000))
    order_size = max(10000, int(body.get("orderSize") or 1000000))
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO account_configs (user_id, initial_cash, order_size)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                initial_cash = excluded.initial_cash,
                order_size = excluded.order_size
            """,
            (uid, initial_cash, order_size),
        )
        conn.commit()
    return jsonify({"ok": True, "config": {"initialCash": initial_cash, "orderSize": order_size}})


@app.post("/api/account/buy")
def buy_position():
    uid = current_user_id()
    body = request.get_json(silent=True) or {}
    date = str(body.get("date") or "").strip()
    code = str(body.get("code") or "").strip()
    name = str(body.get("name") or "").strip()
    sector = str(body.get("sector") or "").strip()
    entry_price = int(body.get("entryPrice") or 0)
    current_price = int(body.get("currentPrice") or entry_price)
    qty = int(body.get("qty") or 0)
    if not date or not code or entry_price <= 0 or qty <= 0:
        return jsonify({"ok": False, "error": "invalid_order"}), 400

    amount = entry_price * qty
    with get_db() as conn:
        existing = conn.execute(
            "SELECT id, qty, amount FROM positions WHERE user_id = ? AND brief_date = ? AND code = ? AND status = 'open'",
            (uid, date, code),
        ).fetchone()
        if existing:
            new_qty = existing["qty"] + qty
            new_amt = existing["amount"] + amount
            new_avg = round(new_amt / new_qty)
            conn.execute(
                """
                UPDATE positions
                SET qty = ?, amount = ?, entry_price = ?, current_price = ?
                WHERE id = ?
                """,
                (new_qty, new_amt, new_avg, current_price, existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO positions (user_id, brief_date, code, name, sector, entry_price, current_price, qty, amount, status, bought_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (uid, date, code, name, sector, entry_price, current_price, qty, amount, now_iso()),
            )
        conn.commit()
    return jsonify({"ok": True})


@app.post("/api/account/sell")
def sell_position():
    uid = current_user_id()
    body = request.get_json(silent=True) or {}
    pos_id = int(body.get("id") or 0)
    exit_price = int(body.get("exitPrice") or 0)
    if pos_id <= 0:
        return jsonify({"ok": False, "error": "invalid_id"}), 400
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, qty, entry_price, current_price, amount FROM positions WHERE id = ? AND user_id = ? AND status = 'open'",
            (pos_id, uid),
        ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "not_found"}), 404
        px = exit_price if exit_price > 0 else (row["current_price"] or row["entry_price"])
        exit_amount = row["qty"] * px if (row["qty"] > 0 and px > 0) else row["amount"]
        # Remove any old closed row for same unique key or insert cleanly by updating status
        conn.execute(
            "DELETE FROM positions WHERE user_id = ? AND id != ? AND status = 'closed' AND brief_date = (SELECT brief_date FROM positions WHERE id = ?) AND code = (SELECT code FROM positions WHERE id = ?)",
            (uid, pos_id, pos_id, pos_id),
        )
        conn.execute(
            """
            UPDATE positions
            SET status = 'closed', exit_price = ?, exit_amount = ?, closed_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (px, exit_amount, now_iso(), pos_id, uid),
        )
        conn.commit()
    return jsonify({"ok": True})


@app.post("/api/account/reset")
def reset_account():
    uid = current_user_id()
    with get_db() as conn:
        conn.execute("DELETE FROM positions WHERE user_id = ?", (uid,))
        conn.commit()
    return jsonify({"ok": True})


@app.get("/api/quotes")
def quotes():
    raw_codes = (request.args.get("codes") or "").strip()
    codes = [c.strip() for c in raw_codes.split(",") if c.strip().isdigit() and len(c.strip()) == 6]
    if not codes:
        return jsonify({"ok": True, "quotes": {}})

    result = {}
    for i in range(0, len(codes), 25):
        chunk = ",".join(codes[i : i + 25])
        try:
            resp = requests.get(
                f"https://polling.finance.naver.com/api/realtime/domestic/stock/{chunk}",
                headers=HEADERS,
                timeout=4,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            for item in data.get("datas") or []:
                code = str(item.get("itemCode") or "")
                if not code:
                    continue
                price_raw = item.get("closePriceRaw")
                try:
                    price = int(str(price_raw).replace(",", ""))
                except (TypeError, ValueError):
                    price = 0
                result[code] = {
                    "code": code,
                    "name": item.get("stockName") or "",
                    "price": price,
                    "diff": item.get("compareToPreviousClosePrice") or "0",
                    "ratio": item.get("fluctuationsRatioRaw") or item.get("fluctuationsRatio") or "0",
                    "open": item.get("openPriceRaw") or "",
                    "high": item.get("highPriceRaw") or "",
                    "low": item.get("lowPriceRaw") or "",
                    "marketStatus": item.get("marketStatus") or "",
                    "tradedAt": item.get("localTradedAt") or "",
                }
        except Exception:
            continue

    return jsonify({"ok": True, "quotes": result})


@app.get("/api/search")
def search():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"ok": True, "items": []})
    try:
        resp = requests.get(
            "https://ac.stock.naver.com/ac",
            params={"q": q, "target": "stock"},
            headers=HEADERS,
            timeout=4,
        )
        if resp.status_code != 200:
            return jsonify({"ok": False, "items": []}), 502
        raw_items = resp.json().get("items") or []
        items = []
        for it in raw_items:
            if it.get("nationCode") != "KOR":
                continue
            code = str(it.get("code") or "")
            if not code:
                continue
            items.append(
                {
                    "code": code,
                    "name": it.get("name") or "",
                    "market": it.get("typeName") or it.get("typeCode") or "",
                }
            )
            if len(items) >= 10:
                break
        return jsonify({"ok": True, "items": items})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc), "items": []}), 500
