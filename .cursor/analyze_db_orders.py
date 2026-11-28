"""Глибокий аналіз бази даних бота: рекомендації, ордери, статуси, глибина сходинок, втрачені можливості."""
import datetime
import json
import sqlite3
import sys
from collections import Counter, defaultdict

db_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/prod_invest_bot.db"
conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row


def dt(ts):
    if not ts:
        return "-"
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")


print("=== 1. ЗАГАЛЬНА СТАТИСТИКА ТАБЛИЦЬ ===")
for tbl in ("recommendations", "orders", "exchange_trades", "settings", "alert_state", "earn_deposits", "earn_income"):
    try:
        n = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        print(f"  {tbl:20s}: {n}")
    except Exception as e:
        print(f"  {tbl:20s}: помилка ({e})")

print("\n=== 2. НАЛАШТУВАННЯ (settings) ===")
for r in conn.execute("SELECT key, value FROM settings ORDER BY key"):
    val = r["value"]
    if len(val) > 100:
        val = val[:100] + "..."
    print(f"  {r['key']:25s} = {val}")

print("\n=== 3. РЕКОМЕНДАЦІЇ (recommendations) ===")
recs = conn.execute("SELECT * FROM recommendations ORDER BY id").fetchall()
print(f"Усього збережених рекомендацій (з ордерами або викликів /invest): {len(recs)}")
if recs:
    print(f"Перша: {dt(recs[0]['created_at'])}, Остання: {dt(recs[-1]['created_at'])}")

rec_map = {}
moments = Counter()
sources = Counter()
total_proposed_orders = 0
drops_by_coin = defaultdict(list)
rec_details = []

for r in recs:
    p = json.loads(r["payload"])
    rec_map[r["id"]] = (r["created_at"], p)
    moments[p.get("moment")] += 1
    sources[p.get("source", "formula")] += 1
    for cp in p.get("coins", []):
        c_price = cp.get("price")
        coin = cp.get("coin")
        for idx, o in enumerate(cp.get("orders", [])):
            total_proposed_orders += 1
            if c_price and c_price > 0:
                drop_pct = (1.0 - o["price"] / c_price) * 100.0
                drops_by_coin[coin].append(drop_pct)

print("Розподіл за moment:", dict(moments))
print("Розподіл за source:", dict(sources))
print(f"Усього запропоновано окремих лімітних ордерів у рекомендаціях: {total_proposed_orders}")
for coin, drs in drops_by_coin.items():
    if drs:
        print(f"  Глибина запропонованих ліміток {coin} (% нижче ринку на момент поради): "
              f"n={len(drs)}, min={min(drs):.2f}%, avg={sum(drs)/len(drs):.2f}%, max={max(drs):.2f}%")

print("\n=== 4. ОРДЕРИ В ЖУРНАЛІ (orders) ===")
orders = conn.execute("SELECT * FROM orders ORDER BY created_at, id").fetchall()
print(f"Усього записів у таблиці orders (де користувачка натиснула кнопку): {len(orders)}")

status_counts = Counter()
runaway_counts = Counter()
by_coin_status = defaultdict(Counter)
notional_by_status = defaultdict(float)

for o in orders:
    st = o["status"]
    status_counts[st] += 1
    if o["runaway"]:
        runaway_counts[st] += 1
    by_coin_status[o["coin"]][st] += 1
    notional_by_status[st] += (o["notional"] or 0.0)

print("За статусами:")
for st, cnt in status_counts.items():
    print(f"  {st:18s}: {cnt:3d} шт. | сума ${notional_by_status[st]:,.2f} | з них runaway=1: {runaway_counts[st]}")

print("По монетах і статусах:")
for coin, cnts in by_coin_status.items():
    print(f"  {coin}: {dict(cnts)}")

print("\n=== 5. ДЕТАЛЬНИЙ СПИСОК УСІХ ОРДЕРІВ У БАЗІ ===")
for o in orders:
    rec_info = rec_map.get(o["rec_id"])
    mkt_price = None
    moment = "?"
    src = "?"
    drop_str = ""
    if rec_info:
        _, payload = rec_info
        moment = payload.get("moment", "?")
        src = payload.get("source", "?")
        for cp in payload.get("coins", []):
            if cp.get("coin") == o["coin"]:
                mkt_price = cp.get("price")
                if mkt_price:
                    drop = (1.0 - o["price"] / mkt_price) * 100.0
                    drop_str = f"(-{drop:.2f}% від ${mkt_price:,.2f})"
    wait_days = ""
    if o["filled_at"] and o["created_at"]:
        wait_days = f"fill через {(o['filled_at'] - o['created_at'])/86400:.1f} дн."
    elif o["status"] == "open" and o["created_at"]:
        wait_days = f"висить {(int(datetime.datetime.now().timestamp()) - o['created_at'])/86400:.1f} дн."
    print(
        f"  #{o['id']:2d} | rec={o['rec_id']:2d}[{ o['order_index'] }] | {dt(o['created_at'])} | "
        f"{o['coin']:3s} | ліміт ${o['price']:>9,.2f} {drop_str:24s} | ${o['notional']:>6.2f} | "
        f"status={o['status']:15s} | runaway={o['runaway']} | eval30={o['eval30']} ({o['entry_vs_avg30']}%) | "
        f"eval90={o['eval90']} ({o['entry_vs_avg90']}%) | {wait_days}"
    )

print("\n=== 6. РЕКОМЕНДАЦІЇ, ДЕ ЖОДЕН ОРДЕР НЕ БУВ ПІДТВЕРДЖЕНИЙ / ОБРАНИЙ ===")
orders_by_rec = defaultdict(list)
for o in orders:
    orders_by_rec[o["rec_id"]].append(o)

unacted_recs = 0
for r in recs:
    rid = r["id"]
    p = json.loads(r["payload"])
    rec_orders = [o for cp in p.get("coins", []) for o in cp.get("orders", [])]
    if rec_orders and rid not in orders_by_rec:
        unacted_recs += 1
print(f"Рекомендацій з ордерами: {sum(1 for r in recs if any(cp.get('orders') for cp in json.loads(r['payload']).get('coins', [])))}")
print(f"З них без жодної натиснутої кнопки (проігноровані або повторні): {unacted_recs}")

print("\n=== 7. УСІ РЕКОМЕНДАЦІЇ ХРОНОЛОГІЧНО ===")
for r in recs:
    rid = r["id"]
    p = json.loads(r["payload"])
    coins_summary = []
    for cp in p.get("coins", []):
        ords = cp.get("orders", [])
        if ords:
            prices_s = ", ".join(f"${o['price']:g}(-{(1-o['price']/cp['price'])*100:.1f}%)" for o in ords)
            coins_summary.append(f"{cp['coin']}@{cp['price']:g}: [{prices_s}]")
        elif cp.get("blocked_note"):
            coins_summary.append(f"{cp['coin']}@{cp['price']:g}: BLOCKED({cp['blocked_note'][:35]}...)")
        else:
            coins_summary.append(f"{cp['coin']}@{cp['price']:g}: []")
    decs = [f"idx{o['order_index']}:{o['status']}(run={o['runaway']})" for o in orders_by_rec.get(rid, [])]
    print(f"  rec #{rid:2d} | {dt(r['created_at'])} | {p.get('source','?'):7s} | {p.get('moment','?'):10s} | "
          f"amt=${p.get('amount',0):g} | fng={p.get('fng')} | {' ; '.join(coins_summary)} | рішень: {decs}")

print("\n=== 8. БІРЖОВІ УГОДИ (exchange_trades) ===")
trades = conn.execute("SELECT * FROM exchange_trades ORDER BY ts").fetchall()
print(f"Усього записів у exchange_trades: {len(trades)}")
for t in trades:
    print(f"  {dt(t['ts'])} | {t['exchange']:5s} | {t['side']:4s} | {t['coin']:5s} | "
          f"price=${t['price']:,.2f} | qty={t['qty']} | notional=${t['notional']:,.2f}")
