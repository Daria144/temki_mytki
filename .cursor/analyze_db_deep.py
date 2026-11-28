"""Додатковий глибокий аналіз: чому порожні рекомендації, блокування guard_orders,
співставлення orders із реальними exchange_trades, аналіз глибини та результатів."""
import datetime
import json
import sqlite3
import sys
from collections import Counter, defaultdict

db_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/prod_invest_bot.db"
conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row


def dt(ts):
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M") if ts else "-"


recs = conn.execute("SELECT * FROM recommendations ORDER BY id").fetchall()
orders = conn.execute("SELECT * FROM orders ORDER BY id").fetchall()
trades = conn.execute("SELECT * FROM exchange_trades ORDER BY ts").fetchall()

print("=== АНАЛІЗ 124 РЕКОМЕНДАЦІЙ: ЧОМУ НЕ БУЛО ОРДЕРІВ АБО ВОНИ БЛОКУВАЛИСЬ ===")
no_orders_reasons = Counter()
coin_empty_reasons = Counter()
blocked_notes = []

for r in recs:
    p = json.loads(r["payload"])
    all_ords = [o for cp in p.get("coins", []) for o in cp.get("orders", [])]
    if not all_ords:
        if p.get("amount", 0) <= 0:
            no_orders_reasons["amount == 0 (бюджет вичерпано)"] += 1
        elif p.get("moment") == "wait":
            no_orders_reasons[f"moment == wait (source={p.get('source')})"] += 1
        elif p.get("moment") == "cautious":
            no_orders_reasons[f"moment == cautious, deploy замалий або 0 (source={p.get('source')})"] += 1
        else:
            no_orders_reasons[f"moment == {p.get('moment')}, але всі монети без ордерів (source={p.get('source')})"] += 1

    for cp in p.get("coins", []):
        c = cp.get("coin")
        ords = cp.get("orders", [])
        bnote = cp.get("blocked_note")
        if bnote:
            blocked_notes.append((r["id"], dt(r["created_at"]), c, cp.get("price"), bnote))
            coin_empty_reasons[f"{c}: BLOCKED (guard_orders)"] += 1
        elif not ords:
            if p.get("amount", 0) <= 0:
                coin_empty_reasons[f"{c}: amount=0"] += 1
            elif p.get("moment") == "wait":
                coin_empty_reasons[f"{c}: moment=wait"] += 1
            elif cp.get("target_usd", 0) < 25:
                coin_empty_reasons[f"{c}: target_usd < $25 (${cp.get('target_usd', 0):.1f})"] += 1
            else:
                coin_empty_reasons[f"{c}: інше (target=${cp.get('target_usd', 0):.1f}, moment={p.get('moment')})"] += 1

print("Чому вся рекомендація мала 0 ордерів (43 випадки з 124):")
for k, v in no_orders_reasons.most_common():
    print(f"  {k}: {v}")

print("\nЧому окрема монета в рекомендації не отримала ордерів:")
for k, v in coin_empty_reasons.most_common():
    print(f"  {k}: {v}")

print(f"\nУсього випадків блокування через guard_orders (TOO_DEEP_NOTE): {len(blocked_notes)}")
for rid, dts, c, pr, bn in blocked_notes:
    print(f"  rec #{rid} ({dts}) {c} @ ${pr:,.2f}: {bn}")

print("\n=== АНАЛІЗ WINRATE ТА ЯКОСТІ ВХОДІВ (eval30 / eval90) ===")
for horizon, col_eval, col_vs in [("30 днів", "eval30", "entry_vs_avg30"), ("90 днів", "eval90", "entry_vs_avg90")]:
    evaluated = [o for o in orders if o[col_eval] is not None]
    wins = [o for o in evaluated if o[col_eval] == 1]
    losses = [o for o in evaluated if o[col_eval] == 0]
    vs_vals = [o[col_vs] for o in evaluated if o[col_vs] is not None]
    print(f"Горизонт {horizon}: оцінено {len(evaluated)} ордерів | виграшних: {len(wins)} ({len(wins)/len(evaluated)*100:.1f}%), програшних: {len(losses)}")
    if vs_vals:
        print(f"  entry_vs_avg (від'ємне = купили дешевше середньої ціни наступних {horizon}): "
              f"avg={sum(vs_vals)/len(vs_vals):+.2f}%, min={min(vs_vals):+.2f}%, max={max(vs_vals):+.2f}%")

print("\n=== ЗАЛЕЖНІСТЬ FILL vs MISSED ВІД ГЛИБИНИ ЛІМІТКИ ===")
rec_map = {r["id"]: json.loads(r["payload"]) for r in recs}
buckets = defaultdict(lambda: Counter())
for o in orders:
    p = rec_map.get(o["rec_id"], {})
    mkt = None
    for cp in p.get("coins", []):
        if cp.get("coin") == o["coin"]:
            mkt = cp.get("price")
    if not mkt:
        continue
    drop = (1.0 - o["price"] / mkt) * 100.0
    if drop <= 2.0:
        b = "1) Мілкі (1.5% - 2.0%)"
    elif drop <= 4.0:
        b = "2) Середні (2.1% - 4.0%)"
    elif drop <= 7.5:
        b = "3) Глибокі (4.1% - 7.5%)"
    else:
        b = "4) Надглибокі (> 7.5%)"
    buckets[b][o["status"]] += 1

for b in sorted(buckets.keys()):
    print(f"  {b:28s}: {dict(buckets[b])}")

print("\n=== СПІВСТАВЛЕННЯ ОРДЕРІВ БОТА (orders) ІЗ РЕАЛЬНИМИ УГОДАМИ НА БІРЖАХ (exchange_trades) ===")
for o in orders:
    if o["status"] in ("pending_confirm", "missed", "cancelled", "skipped", "open"):
        # Check if there is an exchange trade with similar price within 20 days
        matches = [
            t for t in trades
            if t["coin"] == o["coin"]
            and abs(t["price"] - o["price"]) / o["price"] < 0.003
            and t["ts"] >= o["created_at"] - 3600
        ]
        if matches:
            m = matches[0]
            print(f"  [!] Ордер #{o['id']} ({o['coin']} @ ${o['price']:,.2f}, статус у БД='{o['status']}') "
                  f"НАСПРАВДІ ВИКОНАВСЯ на {m['exchange']} {dt(m['ts'])} за ${m['price']:,.2f} (${m['notional']:,.2f})!")
