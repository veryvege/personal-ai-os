#!/usr/bin/env python3
"""
build_site.py - GitHub Actions daily builder for the personal-ai-os Action Center.

Reads:  HOLDINGS_JSON (secret env - full holdings/funds/cash JSON),
        SITE_PASSPHRASE (secret env), data/watchlist.json, data/news.json.
Fetch:  one Yahoo v7 spark call (all symbols + MYR=X).
Writes: site/index.html (from site-src), site/payload.enc.json (AES-256-GCM
        encrypted full detail), site/brief-public.json (NO absolute amounts -
        safe for the Claude scheduled task to read and relay).
"""
import base64, json, os, shutil, urllib.request
from datetime import datetime, timezone, timedelta

MYT = timezone(timedelta(hours=8))
YAHOO_MAP = {"BTC": "BTC-USD"}
DEPLOY_THRESHOLD_PCT = 50.0
NEWS_MAX_AGE_DAYS = 14


def fetch_spark(symbols):
    url = ("https://query1.finance.yahoo.com/v7/finance/spark?symbols="
           + ",".join(symbols).replace("=", "%3D") + "&range=5d&interval=1d")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = json.load(urllib.request.urlopen(req, timeout=30))
    out = {}
    for item in raw["spark"]["result"]:
        r = item["response"][0]
        closes = [c for c in r["indicators"]["quote"][0]["close"] if c is not None]
        price = r["meta"]["regularMarketPrice"]
        if closes and abs(closes[-1] - price) < 1e-9 and len(closes) >= 2:
            prev = closes[-2]
        elif closes:
            prev = closes[-1]
        else:
            prev = None
        out[item["symbol"]] = {"price": price, "prev": prev}
    return out


def encrypt(payload: dict, passphrase: str) -> dict:
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=200000).derive(passphrase.encode())
    ct = AESGCM(key).encrypt(iv, json.dumps(payload).encode(), None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "kdf": "PBKDF2-SHA256-200000", "salt": b64(salt),
            "iv": b64(iv), "ct": b64(ct)}


def main():
    hd = json.loads(os.environ["HOLDINGS_JSON"])
    passphrase = os.environ["SITE_PASSPHRASE"]
    watchlist = json.load(open("data/watchlist.json")).get("watchlist", [])
    try:
        news = json.load(open("data/news.json")).get("news", [])
    except FileNotFoundError:
        news = []
    try:
        status_map = json.load(open("data/status.json"))
    except FileNotFoundError:
        status_map = {}
    now = datetime.now(MYT)
    as_of = now.isoformat(timespec="seconds")
    today = now.date()

    symbols = sorted({YAHOO_MAP.get(h["ticker"], h["ticker"]) for h in hd["holdings"]}
                     | {YAHOO_MAP.get(w["ticker"], w["ticker"]) for w in watchlist}
                     | {"MYR=X"})
    q = fetch_spark(symbols)
    fx = q["MYR=X"]["price"]
    fx_prev = q["MYR=X"]["prev"]

    rows, today_pl, cats = [], 0.0, {}
    for h in hd["holdings"]:
        sym = YAHOO_MAP.get(h["ticker"], h["ticker"])
        if sym not in q:
            continue
        price, prev = q[sym]["price"], q[sym]["prev"]
        if h["type"] == "crypto" and h["currency"] == "MYR":
            price, prev = price * fx, (prev * fx_prev if prev and fx_prev else None)
        chg = round((price / prev - 1) * 100, 2) if prev else None
        mv, cb = h["units"] * price, h["units"] * h["avg_cost"]
        to_myr = fx if h["currency"] == "USD" else 1.0
        if chg is not None:
            today_pl += (mv - mv / (1 + chg / 100)) * to_myr
        cat = ("Crypto" if h["type"] == "crypto"
               else "MYR Stocks" if h["market"] == "MY" else "US Stocks")
        c = cats.setdefault(cat, {"mv": 0.0, "cb": 0.0,
                                  "ccy": "MYR" if cat != "US Stocks" else "USD"})
        c["mv"] += mv; c["cb"] += cb
        rows.append({"ticker": h["ticker"], "name": h["name"], "ccy": h["currency"],
                     "price": round(price, 2), "chg": chg, "mv": round(mv, 2),
                     "pl": round(mv - cb, 2),
                     "pl_pct": round((mv / cb - 1) * 100, 2) if cb else None})
    fc = cats.setdefault("Funds", {"mv": 0.0, "cb": 0.0, "ccy": "USD"})
    for f in hd.get("funds", []):
        fc["mv"] += f["amount"]; fc["cb"] += f.get("cost", f["amount"])
    idle = {}
    for c in hd.get("cash", []):
        idle[c["currency"]] = idle.get(c["currency"], 0.0) + c["amount"]

    usd_total = (cats.get("US Stocks", {}).get("mv", 0) + fc["mv"] + idle.get("USD", 0))
    nw = (cats.get("MYR Stocks", {}).get("mv", 0) + cats.get("Crypto", {}).get("mv", 0)
          + idle.get("MYR", 0) + usd_total * fx)
    parked_pct = round(((idle.get("USD", 0) + fc["mv"]) * fx + idle.get("MYR", 0))
                       / nw * 100, 1) if nw else None
    usd_pct = round(usd_total * fx / nw * 100, 1) if nw else None

    # ---- decisions: full (with amounts) and public (no amounts) ----
    decisions_full, decisions_pub = [], []
    def add(sev, cat_, ident, full_title, full_detail, pub_title):
        st = status_map.get(ident, {})
        extra = {"status": st["status"]} if st.get("status") else {}
        if st.get("comment"):
            extra["comment"] = st["comment"]
        decisions_full.append({"id": ident, "severity": sev, "category": cat_,
                               "title": full_title, "detail": full_detail, **extra})
        decisions_pub.append({"id": ident, "severity": sev, "category": cat_,
                              "title": pub_title, **extra})

    if parked_pct and parked_pct > DEPLOY_THRESHOLD_PCT:
        add("high", "Deployment", "deployment-parked",
            f"{parked_pct}% of net worth is parked in cash + money-market",
            "Strategy file names monthly USD DCA into core ETFs as the deployment path. "
            "Decide: deploy per strategy, change pace, or update the strategy.",
            f"{parked_pct}% of net worth parked in cash/money-market - deployment decision open")
    for r in rows:
        if r["pl_pct"] is not None and r["pl_pct"] <= -10:
            add("medium", "Position review", f"loss-{r['ticker'].lower()}",
                f"{r['ticker']} is {r['pl_pct']}% below avg cost",
                f"{r['name']}: price {r['price']} {r['ccy']}, unrealized {r['pl']} {r['ccy']}. "
                "Decide: thesis intact, or set a documented watch/exit level.",
                f"{r['ticker']} sits {r['pl_pct']}% below avg cost - review thesis")
        if r["chg"] is not None and abs(r["chg"]) >= 3:
            add("info", "Big move", f"move-{r['ticker'].lower()}-{today}",
                f"{r['ticker']} moved {r['chg']:+.2f}% in a day",
                f"{r['name']} at {r['price']} {r['ccy']}. Check the news section for a driver.",
                f"{r['ticker']} moved {r['chg']:+.2f}% today")
    for f in hd.get("funds", []):
        if f.get("as_of"):
            age = (today - datetime.strptime(f["as_of"], "%Y-%m-%d").date()).days
            if age > 30:
                add("medium", "Housekeeping", f"fund-stale-{age // 30}",
                    f"Fund value is {age} days old",
                    f"{f['label']}: update amount/cost from the latest statement.",
                    f"Money-market fund value is {age} days old - update from statement")
    wl_status = []
    for w in watchlist:
        sym = YAHOO_MAP.get(w["ticker"], w["ticker"])
        if sym not in q:
            continue
        price = q[sym]["price"]
        trig_lo = w.get("alert_below") and price <= w["alert_below"]
        trig_hi = w.get("alert_above") and price >= w["alert_above"]
        if trig_lo or trig_hi:
            lvl = w["alert_below"] if trig_lo else w["alert_above"]
            add("high", "Price alert", f"alert-{w['ticker'].lower()}-{today}",
                f"{w['ticker']} crossed your alert level {lvl}",
                f"Now {price}. Thesis note: {w.get('thesis', '')}",
                f"{w['ticker']} crossed your alert level")
        wl_status.append({"ticker": w["ticker"],
                          "level": (f"below {w['alert_below']}" if w.get("alert_below") else "")
                                   + (f" / above {w['alert_above']}" if w.get("alert_above") else ""),
                          "status": ("TRIGGERED" if (trig_lo or trig_hi) else "not triggered")
                                    + f" ({price})",
                          "triggered": bool(trig_lo or trig_hi)})

    news = [n for n in news if (today - datetime.strptime(n["date"], "%Y-%m-%d").date()).days
            <= NEWS_MAX_AGE_DAYS]
    movers = sorted([r for r in rows if r["chg"] is not None],
                    key=lambda r: -abs(r["chg"]))[:5]
    today_pl_pct = round(today_pl / nw * 100, 2) if nw else None

    payload = {"as_of": as_of, "usd_myr": fx,
               "net_worth_myr": round(nw, 2),
               "today_pl_myr": round(today_pl, 2), "today_pl_pct": today_pl_pct,
               "categories": {k: {"ccy": v["ccy"], "mv": round(v["mv"], 2),
                                  "pl": round(v["mv"] - v["cb"], 2),
                                  "pl_pct": round((v["mv"] / v["cb"] - 1) * 100, 2) if v["cb"] else None}
                              for k, v in cats.items()},
               "rows": rows, "decisions": decisions_full, "news": news,
               "watchlist": wl_status, "parked_pct": parked_pct, "usd_pct": usd_pct}
    brief_public = {"as_of": as_of, "usd_myr": fx,
                    "today_pl_pct": today_pl_pct,
                    "movers": [{"ticker": m["ticker"], "chg": m["chg"]} for m in movers],
                    "decisions": decisions_pub,
                    "alerts_triggered": [w["ticker"] for w in wl_status if w["triggered"]],
                    "news_headlines": [{"ticker": n["ticker"], "headline": n["headline"],
                                        "date": n["date"]} for n in news],
                    "parked_pct": parked_pct, "usd_pct_of_net_worth": usd_pct,
                    "note": "percentages only - no absolute amounts published"}

    os.makedirs("site", exist_ok=True)
    shutil.copy("site-src/index.html", "site/index.html")
    json.dump(encrypt(payload, passphrase), open("site/payload.enc.json", "w"))
    json.dump(brief_public, open("site/brief-public.json", "w"), indent=2)
    print(f"built: {len(decisions_full)} decisions, {len(news)} news, "
          f"today {today_pl_pct}%, parked {parked_pct}%")


if __name__ == "__main__":
    main()
