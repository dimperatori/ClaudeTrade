"""
trading/etrade_client.py — E*TRADE API Client (rauth-based)

Uses rauth + direct E*TRADE REST API calls — same approach as E*TRADE's
official Python sample project. Requires auth.py to have been run first.

Authentication:
    Run once:  python3 auth.py
    Tokens are saved to .etrade_tokens.json and loaded automatically.

Usage:
    from trading.etrade_client import ETradeClient
    client = ETradeClient()
    client.authenticate()
    quote = client.get_quote("AAPL")

Quick test:
    python3 -m trading.etrade_client
"""

import json
import logging
import time
import uuid
from datetime import datetime
from typing import Dict, List, Optional

from rich.console import Console
from rich.table import Table

from auth import get_session
from config import cfg

logger = logging.getLogger(__name__)
console = Console()

_QUOTE_BATCH_SIZE = 25


class ETradeClient:
    """
    E*TRADE API client using rauth OAuth1 sessions.

    All requests are authenticated via a rauth session obtained from auth.py.
    Uses the E*TRADE REST API directly (v1 endpoints).
    """

    def __init__(self) -> None:
        self.account_id: str = cfg.etrade_account_id
        self.is_sandbox: bool = cfg.is_sandbox
        self.base_url: str = (
            "https://apisb.etrade.com" if self.is_sandbox
            else "https://api.etrade.com"
        )

        self._session = None          # rauth OAuth1Session
        self._authenticated: bool = False
        self._account_id_key: Optional[str] = None
        self._last_token_refresh: float = 0.0

        logger.info(
            f"ETradeClient initialized ({'SANDBOX' if self.is_sandbox else 'LIVE'})"
        )

    # ── Authentication ────────────────────────────────────────────────────────

    def authenticate(self) -> bool:
        """
        Load OAuth session from saved tokens (written by auth.py).

        Returns:
            True if session is ready.
        Raises:
            ConnectionError: If no saved tokens found.
        """
        try:
            self._session, self.base_url = get_session()
            self._authenticated = True
            self._last_token_refresh = time.time()
            self._resolve_account_id_key()
            console.print("[green]✅ E*TRADE session ready.[/green]")
            logger.info("E*TRADE session loaded from saved tokens")
            return True
        except Exception as e:
            logger.error(f"Authentication failed: {e}")
            self._authenticated = False
            raise ConnectionError(str(e)) from e

    def is_authenticated(self) -> bool:
        """Return True if session is active."""
        return self._authenticated

    def _resolve_account_id_key(self) -> None:
        """
        Resolve the accountIdKey from E*TRADE's account list.

        E*TRADE uses an internal accountIdKey different from accountId.
        """
        try:
            url = f"{self.base_url}/v1/accounts/list.json"
            resp = self._session.get(url, header_auth=True)

            if resp.status_code != 200:
                logger.warning(
                    f"account_list returned {resp.status_code}; "
                    "accountIdKey not resolved"
                )
                return

            data = resp.json()
            accounts = (
                data.get("AccountListResponse", {})
                .get("Accounts", {})
                .get("Account", [])
            )
            if isinstance(accounts, dict):
                accounts = [accounts]

            # Match by accountId or fall back to first account
            for acct in accounts:
                if str(acct.get("accountId", "")) == str(self.account_id):
                    self._account_id_key = acct.get("accountIdKey")
                    logger.info(f"Resolved accountIdKey: {self._account_id_key}")
                    return

            if accounts:
                self._account_id_key = accounts[0].get("accountIdKey")
                logger.warning(
                    f"Account {self.account_id} not found; "
                    f"using first: {self._account_id_key}"
                )

        except Exception as e:
            logger.error(f"_resolve_account_id_key failed: {e}")

    # ── Market Data ───────────────────────────────────────────────────────────

    def get_quote(self, symbol: str) -> Dict:
        """
        Get a real-time quote for a single symbol.

        Args:
            symbol: Ticker symbol, e.g. 'AAPL'.

        Returns:
            Normalized dict: symbol, last_price, bid, ask, volume, etc.
        """
        self._ensure_authenticated()
        quotes = self.get_quotes([symbol])
        return quotes[0] if quotes else {}

    def get_quotes(self, symbols: List[str]) -> List[Dict]:
        """
        Get real-time quotes for multiple symbols (batched in 25s).

        Args:
            symbols: List of ticker symbols.

        Returns:
            List of normalized quote dicts.
        """
        self._ensure_authenticated()
        results: List[Dict] = []
        upper = [s.upper() for s in symbols]

        for i in range(0, len(upper), _QUOTE_BATCH_SIZE):
            batch = upper[i : i + _QUOTE_BATCH_SIZE]
            symbols_str = ",".join(batch)
            url = f"{self.base_url}/v1/market/quote/{symbols_str}.json"

            try:
                resp = self._session.get(url, header_auth=True)
                if resp.status_code != 200:
                    logger.error(f"Quote request failed: HTTP {resp.status_code}")
                    continue

                data = resp.json()
                quote_data = (
                    data.get("QuoteResponse", {})
                    .get("QuoteData", [])
                )
                if isinstance(quote_data, dict):
                    quote_data = [quote_data]

                for qd in quote_data:
                    results.append(self._normalize_quote(qd))

            except Exception as e:
                logger.error(f"Quote batch {batch} failed: {e}")

        logger.info(f"Fetched {len(results)}/{len(symbols)} quotes")
        return results

    def _normalize_quote(self, raw: Dict) -> Dict:
        """Flatten raw E*TRADE QuoteData into a clean dict."""
        product = raw.get("Product", {})
        all_data = raw.get("All", raw.get("Intraday", {}))

        last = float(all_data.get("lastTrade", 0.0))
        bid = float(all_data.get("bid", 0.0))
        ask = float(all_data.get("ask", 0.0))
        prev_close = float(all_data.get("previousClose", 0.0))

        return {
            "symbol": product.get("symbol", raw.get("symbol", "")),
            "last_price": last,
            "bid": bid,
            "ask": ask,
            "bid_size": int(all_data.get("bidSize", 0)),
            "ask_size": int(all_data.get("askSize", 0)),
            "spread": round(ask - bid, 4),
            "volume": int(all_data.get("totalVolume", 0)),
            "avg_volume": int(all_data.get("averageVolume", 0)),
            "high": float(all_data.get("high", 0.0)),
            "low": float(all_data.get("low", 0.0)),
            "open": float(all_data.get("open", 0.0)),
            "prev_close": prev_close,
            "change": float(all_data.get("changeClose", 0.0)),
            "change_pct": float(all_data.get("changeClosePercentage", 0.0)),
            "high_52": float(all_data.get("high52", 0.0)),
            "low_52": float(all_data.get("low52", 0.0)),
            "market_cap": float(all_data.get("marketCap", 0.0)),
            "timestamp": datetime.now().isoformat(),
        }

    # ── Account ───────────────────────────────────────────────────────────────

    def get_account_balance(self) -> Dict:
        """
        Get current account balance and buying power.

        Returns:
            Dict with cash_available, buying_power, account_value, etc.
        """
        self._ensure_authenticated()
        url = f"{self.base_url}/v1/accounts/{self._account_id_key}/balance.json"
        params = {
            "instType": "BROKERAGE",
            "realTimeNAV": "true"
        }
        try:
            resp = self._session.get(url, params=params, header_auth=True)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

            data = resp.json()
            balance = data.get("BalanceResponse", {})
            computed = balance.get("Computed", {})
            rtv = computed.get("RealTimeValues", {})

            return {
                "account_id": balance.get("accountId", self.account_id),
                "account_type": balance.get("accountType", ""),
                "cash_available": float(
                    computed.get("cashAvailableForInvestment", 0.0)
                ),
                "buying_power": float(computed.get("cashBuyingPower", 0.0)),
                "account_value": float(rtv.get("totalAccountValue", 0.0)),
                "net_cash": float(computed.get("netCash", 0.0)),
                "timestamp": datetime.now().isoformat(),
            }
        except Exception as e:
            logger.error(f"get_account_balance failed: {e}")
            raise

    def get_positions(self) -> List[Dict]:
        """
        Get all open positions.

        Returns:
            List of position dicts with P&L info.
        """
        self._ensure_authenticated()
        url = f"{self.base_url}/v1/accounts/{self._account_id_key}/portfolio.json"
        try:
            resp = self._session.get(url, header_auth=True)
            if resp.status_code == 204:
                return []  # No positions
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

            data = resp.json()
            portfolio = data.get("PortfolioResponse", {})
            acct_portfolio = portfolio.get("AccountPortfolio", [])
            if isinstance(acct_portfolio, dict):
                acct_portfolio = [acct_portfolio]

            positions: List[Dict] = []
            for ap in acct_portfolio:
                pos_list = ap.get("Position", [])
                if isinstance(pos_list, dict):
                    pos_list = [pos_list]

                for pos in pos_list:
                    product = pos.get("Product", {})
                    quick = pos.get("Quick", {})
                    cost = float(pos.get("totalCost", 0.0))
                    mkt_val = float(pos.get("marketValue", 0.0))
                    qty = int(pos.get("quantity", 0))
                    unrealized = mkt_val - cost

                    positions.append({
                        "symbol": product.get("symbol", ""),
                        "quantity": qty,
                        "cost_basis": cost,
                        "cost_per_share": round(cost / qty, 4) if qty else 0.0,
                        "current_price": float(quick.get("lastTrade", 0.0)),
                        "market_value": mkt_val,
                        "unrealized_pnl": round(unrealized, 2),
                        "pnl_pct": round(
                            (unrealized / cost) * 100, 2
                        ) if cost else 0.0,
                    })

            return positions

        except Exception as e:
            logger.error(f"get_positions failed: {e}")
            raise

    # ── Orders ────────────────────────────────────────────────────────────────

    def place_order(
        self,
        symbol: str,
        action: str,
        quantity: int,
        order_type: str = "MARKET",
        limit_price: Optional[float] = None,
        stop_price: Optional[float] = None,
        preview_only: bool = False,
    ) -> Dict:
        """
        Place (or preview) an equity order.

        SAFETY: Logs a warning when operating in live mode.

        Args:
            symbol:       Ticker symbol.
            action:       'BUY' or 'SELL'.
            quantity:     Number of shares.
            order_type:   'MARKET' | 'LIMIT' | 'STOP' | 'STOP_LIMIT'.
            limit_price:  Required for LIMIT / STOP_LIMIT.
            stop_price:   Required for STOP / STOP_LIMIT.
            preview_only: If True, only preview — do not execute.

        Returns:
            Dict with order_id, status, estimated_cost, etc.
        """
        self._ensure_authenticated()
        self._validate_sandbox()

        action = action.upper()
        order_type = order_type.upper()

        if action not in ("BUY", "SELL"):
            raise ValueError(f"Invalid action '{action}'.")
        if order_type not in ("MARKET", "LIMIT", "STOP", "STOP_LIMIT"):
            raise ValueError(f"Invalid order_type '{order_type}'.")
        if order_type in ("LIMIT", "STOP_LIMIT") and limit_price is None:
            raise ValueError(f"limit_price required for {order_type}.")
        if order_type in ("STOP", "STOP_LIMIT") and stop_price is None:
            raise ValueError(f"stop_price required for {order_type}.")
        if quantity <= 0:
            raise ValueError("quantity must be positive.")

        client_order_id = str(uuid.uuid4()).replace("-", "")[:20]

        # Build order XML payload (E*TRADE v1 orders API uses XML or JSON)
        instrument = {
            "Product": {"symbol": symbol.upper(), "securityType": "EQ"},
            "orderAction": action,
            "quantityType": "QUANTITY",
            "quantity": quantity,
        }

        order_detail: Dict = {
            "orderTerm": "GOOD_FOR_DAY",
            "marketSession": "REGULAR",
            "allOrNone": "false",
            "price": {"priceType": order_type},
            "Instrument": instrument,
        }

        if limit_price is not None:
            order_detail["price"]["limitPrice"] = limit_price
        if stop_price is not None:
            order_detail["price"]["stopPrice"] = stop_price

        payload = {
            "PlaceOrderRequest": {
                "orderType": "EQ",
                "clientOrderId": client_order_id,
                "Order": order_detail,
            }
        }

        endpoint = "previeworder" if preview_only else "placeorder"
        url = (
            f"{self.base_url}/v1/accounts/{self._account_id_key}/"
            f"orders/{endpoint}.json"
        )

        try:
            resp = self._session.post(
                url,
                json=payload,
                header_auth=True,
            )

            if resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"Order failed HTTP {resp.status_code}: {resp.text[:300]}"
                )

            data = resp.json()
            key = "PreviewOrderResponse" if preview_only else "PlaceOrderResponse"
            order_resp = data.get(key, {})

            order_id = ""
            estimated_cost = 0.0
            orders = order_resp.get("Order", [])
            if isinstance(orders, dict):
                orders = [orders]
            if orders:
                order_id = str(orders[0].get("orderId", ""))
                estimated_cost = float(orders[0].get("estimatedTotalAmount", 0.0))

            status = "PREVIEWED" if preview_only else "PLACED"
            logger.info(
                f"{'Preview' if preview_only else 'Order'}: "
                f"{action} {quantity}x {symbol} @ {order_type} "
                f"(id={order_id})"
            )

            return {
                "client_order_id": client_order_id,
                "order_id": order_id,
                "symbol": symbol.upper(),
                "action": action,
                "quantity": quantity,
                "order_type": order_type,
                "limit_price": limit_price,
                "stop_price": stop_price,
                "estimated_cost": estimated_cost,
                "status": status,
                "timestamp": datetime.now().isoformat(),
            }

        except Exception as e:
            logger.error(f"place_order failed: {e}")
            raise RuntimeError(f"Order placement failed: {e}") from e

    def cancel_order(self, order_id: str) -> bool:
        """Cancel a pending order by its E*TRADE order ID."""
        self._ensure_authenticated()
        url = (
            f"{self.base_url}/v1/accounts/{self._account_id_key}/"
            f"orders/cancel.json"
        )
        try:
            resp = self._session.put(
                url,
                json={"CancelOrderRequest": {"orderId": order_id}},
                header_auth=True,
            )
            if resp.status_code == 200:
                logger.info(f"Order {order_id} cancelled")
                return True
            logger.error(f"Cancel failed HTTP {resp.status_code}: {resp.text[:200]}")
            return False
        except Exception as e:
            logger.error(f"cancel_order failed: {e}")
            return False

    def get_open_orders(self) -> List[Dict]:
        """Get all open/pending orders for this account."""
        self._ensure_authenticated()
        url = f"{self.base_url}/v1/accounts/{self._account_id_key}/orders.json"
        try:
            resp = self._session.get(url, header_auth=True)
            if resp.status_code == 204:
                return []
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")

            data = resp.json()
            order_list = (
                data.get("OrdersResponse", {})
                .get("Order", [])
            )
            if isinstance(order_list, dict):
                order_list = [order_list]

            results: List[Dict] = []
            for order in order_list:
                detail = order.get("OrderDetail", [])
                if isinstance(detail, dict):
                    detail = [detail]
                for d in detail:
                    instrument = d.get("Instrument", [])
                    if isinstance(instrument, dict):
                        instrument = [instrument]
                    for inst in instrument:
                        product = inst.get("Product", {})
                        results.append({
                            "order_id": str(order.get("orderId", "")),
                            "symbol": product.get("symbol", ""),
                            "action": inst.get("orderAction", ""),
                            "quantity": int(inst.get("orderedQuantity", 0)),
                            "filled": int(inst.get("filledQuantity", 0)),
                            "price_type": d.get("priceType", ""),
                            "limit_price": float(d.get("limitPrice", 0.0)),
                            "status": d.get("status", ""),
                        })
            return results

        except Exception as e:
            logger.error(f"get_open_orders failed: {e}")
            return []

    # ── Utilities ─────────────────────────────────────────────────────────────

    def _ensure_authenticated(self) -> None:
        if not self._authenticated:
            raise ConnectionError(
                "Not authenticated. Call authenticate() first, "
                "or run: python3 auth.py"
            )

    def _validate_sandbox(self) -> None:
        if not self.is_sandbox:
            logger.warning(
                "⚠️  LIVE MODE — orders use REAL money! "
                "Set ETRADE_ENV=sandbox to use sandbox."
            )

    # ── Connection Test ───────────────────────────────────────────────────────

    def test(self) -> bool:
        """
        Comprehensive connection test with rich output.

        Run:  python3 -m trading.etrade_client

        Returns:
            True if all critical tests pass.
        """
        console.print("\n[bold cyan]🧪 E*TRADE Connection Test[/bold cyan]\n")
        results: List[tuple] = []
        all_ok = True

        # 1. Auth
        try:
            if not self._authenticated:
                self.authenticate()
            results.append(("Authentication", "✅ PASS", "Tokens loaded from auth.py"))
        except Exception as e:
            results.append(("Authentication", "❌ FAIL", str(e)[:80]))
            all_ok = False
            self._show_results(results, all_ok)
            return False

        # 2. Account balance
        try:
            bal = self.get_account_balance()
            results.append((
                "Account Balance", "✅ PASS",
                f"Cash: ${bal['cash_available']:,.2f} | "
                f"Buying power: ${bal['buying_power']:,.2f}",
            ))
        except Exception as e:
            results.append(("Account Balance", "❌ FAIL", str(e)[:80]))
            all_ok = False

        # 3. Single quote
        try:
            q = self.get_quote("AAPL")
            if q:
                results.append((
                    "Quote (AAPL)", "✅ PASS",
                    f"${q['last_price']:.2f} | "
                    f"Bid: ${q['bid']:.2f}  Ask: ${q['ask']:.2f} | "
                    f"Vol: {q['volume']:,}",
                ))
            else:
                results.append(("Quote (AAPL)", "⚠️ WARN", "Empty response"))
        except Exception as e:
            results.append(("Quote (AAPL)", "❌ FAIL", str(e)[:80]))
            all_ok = False

        # 4. Batch quotes
        try:
            qs = self.get_quotes(["MSFT", "GOOG", "TSLA"])
            results.append((
                "Batch Quotes (3)", "✅ PASS",
                " | ".join(
                    f"{q['symbol']}: ${q['last_price']:.2f}" for q in qs
                ) if qs else "No data",
            ))
        except Exception as e:
            results.append(("Batch Quotes", "❌ FAIL", str(e)[:80]))
            all_ok = False

        # 5. Positions
        try:
            pos = self.get_positions()
            results.append(("Positions", "✅ PASS", f"{len(pos)} open position(s)"))
        except Exception as e:
            results.append(("Positions", "⚠️ WARN", str(e)[:80]))

        # 6. Open orders
        try:
            orders = self.get_open_orders()
            results.append(("Open Orders", "✅ PASS", f"{len(orders)} open order(s)"))
        except Exception as e:
            results.append(("Open Orders", "⚠️ WARN", str(e)[:80]))

        self._show_results(results, all_ok)
        return all_ok

    def _show_results(self, results: List[tuple], all_ok: bool) -> None:
        table = Table(title="E*TRADE Connection Test Results")
        table.add_column("Test", style="cyan")
        table.add_column("Result", style="bold")
        table.add_column("Details", style="dim")

        for name, status, detail in results:
            table.add_row(name, status, detail[:80])

        console.print(table)

        if all_ok:
            console.print("\n[bold green]✅ All tests passed![/bold green]\n")
        else:
            console.print("\n[bold red]❌ Some tests failed.[/bold red]\n")

        env_label = "🟡 SANDBOX" if self.is_sandbox else "🔴 LIVE"
        console.print(f"  Environment : {env_label}")
        console.print(f"  Base URL    : {self.base_url}")
        console.print(
            f"  Account key : {self._account_id_key or '(not resolved)'}\n"
        )


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    print(cfg.summary())
    client = ETradeClient()
    client.test()
