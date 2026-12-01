"""Тести нової стратегії довгострокового 5-річного накопичення (Smart Cycle DCA):
1. Адаптивна драбинка (якір біля ринку, вагові відкати, F&G зони).
2. Робота з малими та середніми сумами ($20 поріг, $45 ділиться на 2 сходинки).
3. Guard orders: сітка навколо відкритих ордерів без хибних блокувань.
4. Розрахунок бюджетного траншу: 45% стеля, 7-денна квота, DCA boost.
5. Автоматична звірка ордерів з біржовими угодами (reconcile).
6. Синхронізація бюджету з вільними та замороженими стейблами.
"""
import datetime
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import budget, engine
from app.config import config
from app.engine import Order, _ladder, guard_orders
from app.storage import Storage


def _tmp_storage() -> Storage:
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    st = Storage(path)
    st.init()
    return st


def test_adaptive_ladder_cheap_zone():
    """У дешевій зоні (страх F&G 25 або нижче DCA) 1-ша сходинка — якір на -0.4% (50%), 2-га — відкат (50%)."""
    price = 60000.0
    amount = 50.0  # $50 на монету = 2 сходинки по $25
    orders = _ladder("BTC", price, amount, atr_pct=0.03, moment="buy", rungs=3, fng=25)
    assert len(orders) == 2
    # 1-ша сходинка: якір -0.4%
    assert round(orders[0].price) == round(price * (1 - 0.004))
    assert orders[0].notional == 25.0
    # 2-га сходинка: відкат ~ -4.5%
    drop2_pct = (1 - orders[1].price / price) * 100.0
    assert 3.5 <= drop2_pct <= 6.0
    assert orders[1].notional == 25.0


def test_adaptive_ladder_neutral_zone():
    """У нейтральній зоні (F&G 50): 35% якір (-0.4%), 65% відкат."""
    price = 60000.0
    amount = 50.0
    orders = _ladder("BTC", price, amount, atr_pct=0.03, moment="ok", rungs=3, fng=50)
    assert len(orders) == 2
    assert round(orders[0].price) == round(price * (1 - 0.004))
    assert orders[0].notional == 17.50
    assert orders[1].notional == 32.50


def test_adaptive_ladder_hot_zone_omits_anchor():
    """У гарячій зоні (F&G 65): якір вимикається (по ринку не беремо!), обидві лімітки на відкат."""
    price = 80000.0
    amount = 50.0
    orders = _ladder("BTC", price, amount, atr_pct=0.03, moment="pricey", rungs=3, fng=65)
    assert len(orders) == 2
    # Жоден ордер не повинен бути біля ринку
    for o in orders:
        drop_pct = (1 - o.price / price) * 100.0
        assert drop_pct >= 3.0


def test_45_usd_splits_into_two_rungs_at_20_min_order():
    """При min_order $20 сума $45 чисто ділиться на 2 сходинки ($22.50 кожна)."""
    price = 2000.0
    amount = 45.0
    orders = _ladder("ETH", price, amount, atr_pct=0.03, moment="buy", rungs=3, fng=30)
    assert len(orders) == 2
    for o in orders:
        assert o.notional >= config.min_order
        assert o.notional >= 20.0


def test_single_rung_in_cheap_vs_normal():
    """Коли грошей лише на 1 ордер ($25): у дешевій зоні ставимо ближче (-1.2%), у нейтральній — на відкат (-2.5%..-3.5%)."""
    price = 60000.0
    amount = 25.0
    cheap_orders = _ladder("BTC", price, amount, atr_pct=0.03, moment="buy", rungs=3, fng=25)
    assert len(cheap_orders) == 1
    assert round(cheap_orders[0].price) == round(price * (1 - 0.012))

    norm_orders = _ladder("BTC", price, amount, atr_pct=0.03, moment="ok", rungs=3, fng=50)
    assert len(norm_orders) == 1
    drop_pct = (1 - norm_orders[0].price / price) * 100.0
    assert 2.5 <= drop_pct <= 4.0


def test_guard_orders_grid_avoids_deadzone():
    """Новий guard_orders не блокує нову драбинку, якщо стара лімітка висить далеко від ринку."""
    price = 60000.0
    # На біржі висить лімітка на -6% ($56,400)
    open_by_coin = {"BTC": {"prices": [56400.0], "min_price": 56400.0, "max_price": 56400.0}}
    # Бот пропонує якір на $59,760 (-0.4%) і відкат на $57,600 (-4%)
    candidate_orders = [
        Order("BTC", 59760.0, 0.0004, 25.0),
        Order("BTC", 57600.0, 0.0004, 25.0),
    ]
    kept, note = guard_orders("BTC", price, candidate_orders, open_by_coin)
    assert len(kept) == 2
    assert note == ""


def test_guard_orders_filters_exact_collision():
    """Якщо кандидат потрапляє впритул (ближче 1.5%) до вже відкритої лімітки, він відсіюється."""
    price = 60000.0
    open_by_coin = {"BTC": {"prices": [57600.0]}}
    candidate_orders = [
        Order("BTC", 59760.0, 0.0004, 25.0),
        Order("BTC", 57650.0, 0.0004, 25.0),  # різниця < 0.1% з 57600
    ]
    kept, _ = guard_orders("BTC", price, candidate_orders, open_by_coin)
    assert len(kept) == 1
    assert kept[0].price == 59760.0


def test_budget_suggested_tranche_caps():
    """Перевірка обмежень траншу: 45% стеля від місяця та вільні стейбли."""
    st = {
        "active": True,
        "total": 400.0,
        "remaining": 400.0,
        "days_total": 30,
        "behind": 0.0,
    }
    # Навіть при dip (2x) сума не повинна перевищити 45% від $400 = $180
    tranche = budget.suggested_tranche(st, dip=True)
    assert tranche <= 180.0

    # Якщо на балансі вільно лише $60 — транш не може бути більшим за $60
    tranche_capped = budget.suggested_tranche(st, dip=True, free_stables=60.0)
    assert tranche_capped == 60.0


def test_budget_rolling_7d_pacing():
    """Якщо за останні 7 днів уже задіяно тижневу норму, звичайний раунд сповільнюється."""
    storage = _tmp_storage()
    now = int(time.time())
    # Запишемо виконаний ордер на $120 2 дні тому
    with storage._conn() as c:
        c.execute(
            "INSERT INTO orders(rec_id, order_index, coin, price, qty, notional, status, created_at, filled_at) "
            "VALUES(0,0,'BTC',60000,0.002,120.0,'filled',?,?)",
            (now - 172800, now - 172800),
        )

    st = {
        "active": True,
        "total": 400.0,
        "remaining": 280.0,
        "days_total": 30,
        "behind": 0.0,
    }
    # Звичайний спокійний день (не dip): транш сповільнений до 0.5x тижневої норми ($50)
    tranche = budget.suggested_tranche(st, dip=False, storage=storage)
    assert tranche <= 50.0

    # Але якщо на ринку реальний пролив (dip=True) — дозволяємо повніший вхід
    tranche_dip = budget.suggested_tranche(st, dip=True, storage=storage)
    assert tranche_dip > tranche


def test_reconcile_orders_with_exchange_trades():
    """reconcile_orders_with_trades автоматично закриває відкриті ордери за угодами біржі."""
    st = _tmp_storage()
    now = int(time.time())

    # Відкритий ордер у БД
    with st._conn() as c:
        c.execute(
            "INSERT INTO orders(id, rec_id, order_index, coin, price, qty, notional, status, created_at) "
            "VALUES(42, 0, 0, 'BTC', 67678.0, 0.000724, 49.0, 'open', ?)",
            (now - 86400,),
        )

    # Угода в exchange_trades з точністю ціни
    trades = [{
        "exchange": "OKX",
        "trade_id": "trade_999",
        "order_id": "ord_999",
        "symbol": "BTC-USDT",
        "coin": "BTC",
        "quote_coin": "USDT",
        "side": "buy",
        "price": 67678.0,
        "qty": 0.000724,
        "notional": 49.0,
        "fee": 0.04,
        "fee_coin": "USDT",
        "ts": now - 3600,
    }]
    st.save_exchange_trades(trades)

    reconciled = st.reconcile_orders_with_trades()
    assert len(reconciled) == 1
    assert reconciled[0]["id"] == 42
    assert reconciled[0]["status"] == "filled"

    order = st.get_order(42)
    assert order["status"] == "filled"
    assert order["filled_at"] == now - 3600


def test_parse_orders_from_text_and_copy_keyboard():
    """Розпізнавання стороннього тексту з ордерами та побудова клавіатури копіювання."""
    from app.handlers import _parse_orders_from_text
    from app.keyboards import build_order_copy_kb

    text = (
        "📉 Купівля на $103\n"
        "📌 BTC — ордер #1\n"
        "Ціна: 60317 $\n"
        "Сума: 25.35 $\n"
        "📌 ETH — ордер #2\n"
        "Ціна: 1692 $\n"
        "Сума: 31.04 $\n"
    )
    parsed = _parse_orders_from_text(text)
    assert len(parsed) == 2
    assert parsed[0]["coin"] == "BTC"
    assert parsed[0]["price"] == 60317.0
    assert parsed[0]["notional"] == 25.35
    assert parsed[1]["coin"] == "ETH"
    assert parsed[1]["price"] == 1692.0
    assert parsed[1]["notional"] == 31.04

    kb = build_order_copy_kb(parsed)
    # Повинно бути 2 рядки кнопок, у кожному рядку по 2 кнопки (Ціна і Сума)
    assert len(kb.inline_keyboard) == 2
    btc_row = kb.inline_keyboard[0]
    assert len(btc_row) == 2
    assert btc_row[0].copy_text.text == "60317"
    assert btc_row[1].copy_text.text == "25.35"

