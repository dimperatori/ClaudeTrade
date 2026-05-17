"""
auth.py — E*TRADE OAuth Authentication (using rauth, official E*TRADE method)

Replicates E*TRADE's official Python sample OAuth flow exactly.
Run this ONCE to authenticate; tokens are saved to .etrade_tokens.json.

Usage:
    python3 auth.py           # Authenticate and save session tokens
    python3 auth.py --check   # Test if saved tokens still work
    python3 auth.py --clear   # Delete saved tokens
"""

import json
import logging
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from rauth import OAuth1Service
from rich.console import Console

from config import cfg

console = Console()
TOKEN_FILE = Path(__file__).parent / ".etrade_tokens.json"

# E*TRADE OAuth endpoints (same for sandbox and live consumer keys)
ETRADE_OAUTH = dict(
    name="etrade",
    request_token_url="https://api.etrade.com/oauth/request_token",
    access_token_url="https://api.etrade.com/oauth/access_token",
    authorize_url="https://us.etrade.com/e/t/etws/authorize?key={}&token={}",
    base_url="https://api.etrade.com",
)


def save_tokens(request_token: str, request_token_secret: str,
                access_token: str, access_token_secret: str) -> None:
    """Save OAuth tokens to disk."""
    data = {
        "request_token": request_token,
        "request_token_secret": request_token_secret,
        "access_token": access_token,
        "access_token_secret": access_token_secret,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "consumer_key": cfg.etrade_consumer_key,
        "env": cfg.etrade_env,
    }
    TOKEN_FILE.write_text(json.dumps(data, indent=2))
    console.print(f"[green]✅ Tokens saved to {TOKEN_FILE.name}[/green]")


def load_tokens() -> dict | None:
    """Load saved tokens. Returns None if not found or mismatched key/env."""
    if not TOKEN_FILE.exists():
        return None
    try:
        data = json.loads(TOKEN_FILE.read_text())
        if (data.get("consumer_key") == cfg.etrade_consumer_key
                and data.get("env") == cfg.etrade_env):
            return data
    except Exception:
        pass
    return None


def clear_tokens() -> None:
    """Delete saved tokens."""
    if TOKEN_FILE.exists():
        TOKEN_FILE.unlink()
        console.print("[yellow]🗑  Tokens cleared.[/yellow]")
    else:
        console.print("[dim]No saved tokens found.[/dim]")


def check_tokens() -> bool:
    """Check if saved tokens exist and can reach the accounts API."""
    tokens = load_tokens()
    if not tokens:
        console.print("[red]No saved tokens. Run: python3 auth.py[/red]")
        return False

    console.print("[cyan]Found saved tokens. Testing connection...[/cyan]")
    try:
        base_url = (
            "https://apisb.etrade.com" if cfg.is_sandbox
            else "https://api.etrade.com"
        )
        etrade = _build_service()
        session = etrade.get_session(
            token=(tokens["access_token"], tokens["access_token_secret"])
        )
        resp = session.get(f"{base_url}/v1/accounts/list.json", header_auth=True)
        if resp.status_code == 200:
            console.print("[green]✅ Tokens are valid![/green]")
            return True
        else:
            console.print(f"[red]❌ Tokens invalid (HTTP {resp.status_code}). "
                          "Run: python3 auth.py[/red]")
            return False
    except Exception as e:
        console.print(f"[red]❌ Error: {e}[/red]")
        return False


def _build_service() -> OAuth1Service:
    """Build the rauth OAuth1Service with E*TRADE credentials."""
    return OAuth1Service(
        name=ETRADE_OAUTH["name"],
        consumer_key=cfg.etrade_consumer_key,
        consumer_secret=cfg.etrade_consumer_secret,
        request_token_url=ETRADE_OAUTH["request_token_url"],
        access_token_url=ETRADE_OAUTH["access_token_url"],
        authorize_url=ETRADE_OAUTH["authorize_url"],
        base_url=ETRADE_OAUTH["base_url"],
    )


def authenticate() -> dict:
    """
    Full OAuth1 flow — exactly as E*TRADE's official Python sample.

    Step 1: Get request token
    Step 2: Open browser → user logs in → copies verification code
    Step 3: Exchange for access token → save to disk

    Returns:
        dict with access_token, access_token_secret
    """
    console.print("\n[bold cyan]🔐 E*TRADE OAuth Authentication[/bold cyan]")
    console.print(f"Environment : {'🟡 SANDBOX' if cfg.is_sandbox else '🔴 LIVE'}")
    console.print(f"Consumer Key: {cfg.etrade_consumer_key[:8]}...\n")

    etrade = _build_service()

    # Step 1: Get OAuth1 request token and secret
    console.print("[dim]Step 1/3 — Requesting token from E*TRADE...[/dim]")
    try:
        request_token, request_token_secret = etrade.get_request_token(
            params={"oauth_callback": "oob", "format": "json"}
        )
    except Exception as e:
        console.print(f"\n[red]❌ Failed to get request token: {e}[/red]")
        console.print(
            "\n[yellow]Possible causes:[/yellow]\n"
            "  • E*TRADE rate-limiting (wait 5-10 min after a failed attempt)\n"
            "  • Consumer key not activated — check developer.etrade.com\n"
        )
        sys.exit(1)

    # Step 2: Open browser for user to authorize
    console.print("[dim]Step 2/3 — Opening browser...[/dim]\n")
    authorize_url = etrade.authorize_url.format(
        etrade.consumer_key, request_token
    )
    console.print(f"[bold]Auth URL:[/bold] {authorize_url}\n")
    webbrowser.open(authorize_url)

    console.print(
        "[bold]Step 3/3 — Enter the verification code shown in the browser:[/bold]"
    )
    text_code = input("  Verification code: ").strip()

    if not text_code:
        console.print("[red]❌ No code entered. Exiting.[/red]")
        sys.exit(1)

    # Step 3: Exchange for an authenticated OAuth1 session
    try:
        session = etrade.get_auth_session(
            request_token,
            request_token_secret,
            params={"oauth_verifier": text_code},
        )
    except Exception as e:
        console.print(f"\n[red]❌ Token exchange failed: {e}[/red]")
        console.print(
            "[yellow]Make sure you entered the code exactly as shown "
            "(usually 5 characters, e.g. 6B4GC).[/yellow]"
        )
        sys.exit(1)

    # Save tokens for reuse
    access_token = session.access_token
    access_token_secret = session.access_token_secret
    save_tokens(request_token, request_token_secret,
                access_token, access_token_secret)

    console.print("\n[bold green]✅ Authentication successful![/bold green]")
    return {
        "access_token": access_token,
        "access_token_secret": access_token_secret,
        "session": session,
    }


def get_session():
    """
    Return an authenticated rauth session, loading from disk if available.

    This is the main entry point for etrade_client.py.

    Returns:
        (session, base_url) tuple
    Raises:
        ConnectionError if no saved tokens and can't authenticate interactively.
    """
    base_url = (
        "https://apisb.etrade.com" if cfg.is_sandbox
        else "https://api.etrade.com"
    )

    tokens = load_tokens()
    if tokens:
        logging.getLogger(__name__).info("Loading saved OAuth tokens")
        etrade = _build_service()
        session = etrade.get_session(
            token=(tokens["access_token"], tokens["access_token_secret"])
        )
        return session, base_url

    raise ConnectionError(
        "No saved tokens found. Run:  python3 auth.py"
    )


def main() -> None:
    if "--clear" in sys.argv:
        clear_tokens()
        return

    if "--check" in sys.argv:
        check_tokens()
        return

    # Authenticate and save tokens
    console.print(cfg.summary())
    result = authenticate()
    session = result["session"]

    # Quick API test — list accounts
    base_url = (
        "https://apisb.etrade.com" if cfg.is_sandbox
        else "https://api.etrade.com"
    )
    console.print("\n[dim]Quick test: listing accounts...[/dim]")
    try:
        resp = session.get(
            f"{base_url}/v1/accounts/list.json", header_auth=True
        )
        if resp.status_code == 200:
            data = resp.json()
            accounts = (
                data.get("AccountListResponse", {})
                .get("Accounts", {})
                .get("Account", [])
            )
            if isinstance(accounts, dict):
                accounts = [accounts]
            console.print(f"[green]✅ Found {len(accounts)} account(s):[/green]")
            for acct in accounts:
                acct_id = acct.get("accountId", "")
                desc = acct.get("accountDesc", "").strip()
                console.print(f"   • {acct_id}  {desc}")
                console.print(
                    f"\n[bold]📌 Add your Account ID to .env:[/bold]\n"
                    f"   ETRADE_ACCOUNT_ID={acct_id}"
                )
        else:
            console.print(f"[yellow]⚠  Accounts returned HTTP {resp.status_code}[/yellow]")
    except Exception as e:
        console.print(f"[yellow]⚠  Account test skipped: {e}[/yellow]")

    console.print("\n[bold green]🚀 Ready! You can now run:[/bold green]")
    console.print("   python3 -m trading.etrade_client\n")


if __name__ == "__main__":
    main()
