"""Temporary, never merged: can the position be closed by moving its own STOP to the price?"""
import json, os, random, sys
from trading import race_probe as R, exposure
from trading.paper import AlpacaPaper, FINAL, _http, _num
key, sec = os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"]
b = AlpacaPaper(key, sec)
p = R.Race(b, "SPY", "QQQ", qty=5)
def last(s):
    st, d = _http("GET", f"https://data.alpaca.markets/v2/stocks/{s}/trades/latest?feed=iex", {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": sec})
    return _num(d["trade"]["p"], "p")
p.quote = last
out = []
try:
    for i in range(14):
        p.n += 1
        ref = last("SPY"); o = b.submit_entry("SPY", 5, 1, round(ref * .995, 2), f"{p.tag}-e-{p.n}")
        o = p.until(o["id"], FINAL); p.sleep(1)
        s = next(x for x in b.order(o["id"])["legs"] if x["type"] == "stop")
        off = (-.01, -.02, .05)[i % 3]
        px = round(last("SPY") + off, 2); t0 = p.now(); row = {"i": i, "offset": off, "before": s["status"]}
        st, d = b._once("PATCH", f"/v2/orders/{s['id']}", {"stop_price": f"{px:.2f}", "client_order_id": f"{p.tag}-x-{p.n}"})
        row["http"] = st
        if st in (200, 201):
            f = p.until(d["id"], FINAL, 45); row.update(status=f["status"], filled=f["filled_qty"], answer_s=round((exposure.ts(f["created_at"]) - t0).total_seconds(), 3), new_id=d["id"], old=b.order(s["id"])["status"])
            if f.get("filled_at"): row["done_s"] = round((exposure.ts(f["filled_at"]) - t0).total_seconds(), 2)
        else: row["msg"] = (d or {}).get("message")
        p.close(); out.append(row); p.sleep(2)
finally:
    p.close(); p.sleep(3)
    rows, ex = p.history()
    json.dump({"rows": out, "result": {**R.result(rows, ex)}, "orders": [R.slim(o) for o in rows], "executions": {k: [(t.isoformat(), q, x) for t, q, x in v] for k, v in ex.items()},
               "exposure": exposure.report(rows, p.tag, p.now(), (), ex)}, open(sys.argv[1], "w"), default=str, indent=1)
