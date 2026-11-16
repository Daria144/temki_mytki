"""Діагностика: перевіряємо, чи віддають ключі OKX та Bybit історію угод (fills/executions)."""
import asyncio
from app.config import config
from app.portfolio import PortfolioReader

async def main():
    reader = PortfolioReader()
    print("Has OKX keys:", config.has_okx)
    print("Has Bybit keys:", config.has_bybit)

    if config.has_bybit:
        print("\n--- Bybit: /v5/execution/list ---")
        try:
            res = await reader._bybit("/v5/execution/list", {"category": "spot", "limit": 10})
            ret_code = res.get("retCode")
            ret_msg = res.get("retMsg")
            items = (res.get("result") or {}).get("list") or []
            print(f"Bybit retCode: {ret_code}, retMsg: {ret_msg}, items count: {len(items)}")
            if items:
                print("First item sample:", items[0])
        except Exception as e:
            print("Bybit error:", e)

    if config.has_okx:
        print("\n--- OKX: /api/v5/trade/fills ---")
        try:
            items = await reader._okx("/api/v5/trade/fills", {"instType": "SPOT", "limit": 10})
            print(f"OKX fills (last 3 days) count: {len(items)}")
            if items:
                print("First item sample:", items[0])
        except Exception as e:
            print("OKX /trade/fills error:", e)

        print("\n--- OKX: /api/v5/trade/fills-history ---")
        try:
            items = await reader._okx("/api/v5/trade/fills-history", {"instType": "SPOT", "limit": 10})
            print(f"OKX fills-history (last 3 months) count: {len(items)}")
            if items:
                print("First item sample:", items[0])
        except Exception as e:
            print("OKX /trade/fills-history error:", e)

        print("\n--- OKX: /api/v5/trade/fills-history-archive ---")
        try:
            items = await reader._okx("/api/v5/trade/fills-history-archive", {"instType": "SPOT", "limit": 10})
            print(f"OKX fills-history-archive count: {len(items)}")
            if items:
                print("First item sample:", items[0])
        except Exception as e:
            print("OKX /trade/fills-history-archive error:", e)

if __name__ == "__main__":
    asyncio.run(main())
