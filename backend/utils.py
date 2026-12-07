"""
Live/historical price, FX, and metal price fetching from external
providers, each asset class with its own fallback chain (see the README's
"Price & FX data flow" section for the full order per class), plus a
5-minute in-memory cache so a burst of requests for the same ticker
doesn't re-hit rate-limited free tiers. price_service.py layers a
persistent DB cache on top of this for repeat lookups across requests.
"""
import concurrent.futures
import importlib.util
import logging
import os
import re
from datetime import date, timedelta
from time import time

import requests

logger = logging.getLogger(__name__)


def _with_timeout(fn, timeout, *args, **kwargs):
    """Bounds a call into a third-party library (nsefetch, nsepy, mftool)
    that has no timeout parameter of its own — unlike every direct
    requests.get/post call in this file, which already passes one. Python
    can't forcibly kill a running thread, so on timeout the background
    call is abandoned (not joined) rather than blocking the caller until
    it eventually finishes on its own: the fallback chain these are all
    part of needs the worker back, not a delayed exception after the real
    hang duration."""
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        return executor.submit(fn, *args, **kwargs).result(timeout=timeout)
    finally:
        executor.shutdown(wait=False)

# Optional mftool import for Indian mutual funds.
# Do NOT call Mftool() here — its __init__ calls get_scheme_codes(), which
# fetches the full AMFI scheme list over HTTP.  Running that at module import
# time blocks gunicorn's master process before any workers can spawn (with or
# without --preload, since workers also import the module).  Use
# get_mf_instance() below instead, which defers the HTTP call to first use.
_Mftool = None
# Importing mftool pulls in pandas and takes seconds, so only check that it is installed here
# and import it on first use (see get_mf_instance).
MFTOOL_AVAILABLE = importlib.util.find_spec("mftool") is not None

mf = None  # kept for backward compat — always None now; use get_mf_instance()
_mf_singleton = None


def get_mf_instance():
    """Lazy mftool singleton.  Mftool.__init__ fetches the AMFI scheme list
    over HTTP, so initialization is deferred until the first search request."""
    global _mf_singleton, _Mftool
    if _mf_singleton is None and MFTOOL_AVAILABLE:
        try:
            if _Mftool is None:
                from mftool import Mftool as _Mftool
            _mf_singleton = _with_timeout(_Mftool, 15)
            logger.info("mftool initialized on first use")
        except Exception as e:
            logger.warning("mftool initialization failed on first use: %s", e)
    return _mf_singleton

FINNHUB_API_KEY = os.environ.get("FINNHUB_API_KEY")

# Price cache: {ticker: (price, timestamp)}
# Cache prices for 5 minutes to avoid repeated API calls
_PRICE_CACHE = {}


def _without_token(exc) -> str:
    """Error text with any API token in the URL blanked, so keys never reach the logs."""
    import re

    return re.sub(r"(token=)[^&\s]+", r"\1***", str(exc))


_CACHE_TTL = 300  # 5 minutes in seconds
# A lookup that found no price is remembered much longer. A portfolio with a hundred symbols
# that never resolve takes longer than 5 minutes to loop through on the free server, so with
# the short TTL the failures expired before the loop ended and it ran forever, pinning the CPU.
_NEGATIVE_CACHE_TTL = 1800  # 30 minutes


def _get_price_from_finnhub(ticker: str, asset_type: str = None):
    """
    Get current price from Finnhub API.
    PRIMARY method for US stocks when FINNHUB_API_KEY is set.
    """
    if not FINNHUB_API_KEY:
        return None

    # Finnhub's free tier returns 403 for NSE-listed symbols and mutual
    # funds — not a transient error, so skip the call entirely instead of
    # logging a 403 on every price fetch.
    upper_ticker = (ticker or "").upper().strip()
    if upper_ticker.endswith((".NS", ".NSE", ".BO", ".BSE")):
        logger.debug("Skipping Finnhub for Indian-listed symbol %s (unsupported on free tier)", ticker)
        return None
    if asset_type == "mutual_fund":
        logger.debug("Skipping Finnhub for mutual fund symbol %s (unsupported on free tier)", ticker)
        return None

    try:
        # Clean ticker - remove any exchange suffixes for US stocks
        clean_ticker = ticker.upper().strip()
        # Remove common suffixes that might interfere
        if clean_ticker.endswith(".US"):
            clean_ticker = clean_ticker[:-3]
        
        url = "https://finnhub.io/api/v1/quote"
        params = {
            "symbol": clean_ticker,
            "token": FINNHUB_API_KEY,
        }
        response = requests.get(url, params=params, timeout=5)
        response.raise_for_status()
        data = response.json()

        # Check if response is empty or None
        if not data:
            logger.warning("Finnhub empty response for %s", ticker)
            return None

        # Check for API errors
        if "error" in data:
            logger.warning("Finnhub API error for %s: %s", ticker, data.get("error"))
            return None

        # Finnhub quote endpoint returns:
        # {
        #   "c": current price,
        #   "d": change,
        #   "dp": percent change,
        #   "h": high price of the day,
        #   "l": low price of the day,
        #   "o": open price of the day,
        #   "pc": previous close price,
        #   "t": timestamp
        # }
        price = data.get("c")
        
        # If current price is not available, try previous close
        if price is None or price == 0:
            price = data.get("pc")  # previous close
        
        if price is None or price == 0:
            logger.warning("Finnhub no valid price for %s, response: %s", ticker, data)
            return None

        price_float = float(price)
        if price_float <= 0:
            logger.warning("Finnhub invalid price for %s: %s", ticker, price_float)
            return None

        return price_float
    except requests.exceptions.Timeout:
        logger.warning("Finnhub timeout for %s", ticker)
        return None
    except requests.exceptions.RequestException as e:
        logger.warning("Finnhub network error for %s: %s", ticker, _without_token(e))
        return None
    except (ValueError, TypeError) as e:
        logger.warning("Finnhub data parsing error for %s: %s", ticker, e)
        return None
    except Exception as e:
        logger.warning("Finnhub price fetch failed for %s: %s", ticker, e)
        return None

def get_historical_price_from_finnhub(ticker: str, target_date: date):
    """
    Historical daily close via Finnhub's /stock/candle endpoint. Kept as a
    fallback, but verified (2026-08-13) that this endpoint returns 403 on
    the free tier — it's paid-only despite live quotes working fine.
    get_historical_price_from_yahoo is the primary historical source now.
    """
    # Paid-only endpoint: skip the guaranteed 403 unless a paid plan is opted into.
    if not FINNHUB_API_KEY or os.getenv("FINNHUB_CANDLES_ENABLED", "").lower() not in ("1", "true", "yes"):
        return None
    try:
        import calendar

        start = target_date - timedelta(days=5)
        from_ts = calendar.timegm(start.timetuple())
        to_ts = calendar.timegm((target_date + timedelta(days=1)).timetuple())

        response = requests.get(
            "https://finnhub.io/api/v1/stock/candle",
            params={"symbol": ticker.upper(), "resolution": "D", "from": from_ts, "to": to_ts, "token": FINNHUB_API_KEY},
            timeout=8,
        )
        response.raise_for_status()
        data = response.json()
        if data.get("s") != "ok" or not data.get("c"):
            return None
        price = float(data["c"][-1])
        return price if price > 0 else None
    except Exception as e:
        logger.warning("Finnhub historical price fetch failed for %s: %s", ticker, _without_token(e))
        return None


# Yahoo answers 404 for a ticker it does not know (delisted, renamed). That will not change by the
# next page load, so such a ticker is not asked about again for a day. Without this, every restart
# re-asked about every dead ticker at once, which pinned the free server's CPU for minutes.
_YAHOO_UNKNOWN_TTL = 24 * 3600
_yahoo_unknown: dict = {}

# One shared connection pool: a fresh HTTPS connection per lookup costs a full TLS handshake, which
# is the expensive part on a tenth of a CPU. Reusing connections makes each lookup far cheaper.
_yahoo_session = requests.Session()
_yahoo_session.mount("https://", requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=8))


def _yahoo_known_unknown(ticker: str) -> bool:
    expires = _yahoo_unknown.get(ticker)
    if expires is None:
        return False
    if expires < time():
        _yahoo_unknown.pop(ticker, None)
        return False
    return True


def get_historical_price_from_yahoo(ticker: str, target_date: date):
    """
    Historical daily close via Yahoo Finance's unofficial chart API — free,
    keyless, and works for both US tickers (SPY) and NSE tickers
    (RELIANCE.NS) with the same call, unlike Finnhub (US-only, paid-tier
    candle endpoint) or NSEpy (NSE-only, scraping-based). This is the
    primary historical price source; Finnhub/NSEpy remain as fallbacks
    since this is an unofficial, undocumented endpoint that could change.
    """
    if _yahoo_known_unknown(ticker.upper()):
        return None
    try:
        import calendar

        start = target_date - timedelta(days=5)
        period1 = calendar.timegm(start.timetuple())
        period2 = calendar.timegm((target_date + timedelta(days=1)).timetuple())

        response = _yahoo_session.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.upper()}",
            params={"period1": period1, "period2": period2, "interval": "1d"},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=8,
        )
        response.raise_for_status()
        result = response.json().get("chart", {}).get("result")
        if not result:
            return None
        closes = result[0].get("indicators", {}).get("quote", [{}])[0].get("close", [])
        closes = [c for c in closes if c is not None]
        if not closes:
            return None
        price = float(closes[-1])
        return price if price > 0 else None
    except Exception as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 404:
            _yahoo_unknown[ticker.upper()] = time() + _YAHOO_UNKNOWN_TTL
        # 404 means the ticker is unknown or delisted: expected, not worth a warning.
        log = logger.info if status == 404 else logger.warning
        log("Yahoo historical price fetch failed for %s: %s", ticker, e)
        return None



def _nav_from_mftool_library(scheme_code: str):
    """
    Get current NAV (Net Asset Value) for Indian mutual funds using mftool.
    scheme_code should be the AMFI scheme code (e.g., "120503").
    """
    if not MFTOOL_AVAILABLE or not mf:
        return None
    
    try:
        # mftool expects scheme code as string
        scheme_code_str = str(scheme_code).strip()
        
        # Get quote for the mutual fund scheme
        quote = _with_timeout(mf.get_scheme_quote, 6, scheme_code_str)
        
        if not quote:
            return None
        
        # mftool returns NAV in different formats depending on the method
        # get_scheme_quote returns: {'scheme_code': '...', 'scheme_name': '...', 'nav': '...', ...}
        nav = quote.get('nav') or quote.get('last_updated_nav')
        
        if nav:
            # NAV might be a string, convert to float
            nav_float = float(str(nav).replace(',', ''))
            if nav_float > 0:
                return nav_float
        
        return None
    except Exception as e:
        logger.warning("mftool NAV fetch failed for scheme %s: %s", scheme_code, e)
        return None


def _nav_from_mfapi(scheme_code: str):
    """Latest NAV from the free mfapi.in service (AMFI data). Used when mftool is missing or slow,
    which was leaving some funds without a latest value."""
    code = str(scheme_code).strip()
    if not code.isdigit():
        return None
    try:
        r = requests.get(f"https://api.mfapi.in/mf/{code}/latest", timeout=6)
        r.raise_for_status()
        rows = (r.json() or {}).get("data") or []
        nav = float(str(rows[0].get("nav")).replace(",", "")) if rows else 0
        return nav if nav > 0 else None
    except Exception as e:
        logger.info("mfapi.in NAV fetch failed for scheme %s: %s", code, e)
        return None


def _get_price_from_mftool(scheme_code: str):
    """Current NAV for an Indian mutual fund: mftool first, then mfapi.in."""
    return _nav_from_mftool_library(scheme_code) or _nav_from_mfapi(scheme_code)


def _get_price_from_yahoo(ticker: str):
    """Current price via Yahoo Finance's unofficial chart API (most recent
    close within a lookback window) — works for both US and NSE tickers with
    no key. Verified 2026-08-13: the entire nselib/nsepython/nsepy chain is
    down against NSE's current site, and Finnhub 403s on NSE symbols on the
    free tier, so this is the one source that reliably works for NSE stocks
    right now."""
    return get_historical_price_from_yahoo(ticker, date.today())


_BSE_CODE = re.compile(r"^(\d{6})\.BO$")
_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/html;q=0.9",
}


def _get_price_from_bse(code: str):
    """Last traded price for a six digit BSE code from BSE's own quote service. Yahoo has no listing
    for many BSE-only companies (it answers 404 for 524717.BO), so this is the way to price them."""
    try:
        response = requests.get(
            "https://api.bseindia.com/BseIndiaAPI/api/getScripHeaderData/w",
            params={"Debtflag": "", "scripcode": code, "seriesid": ""},
            headers={**_BROWSER_HEADERS, "Referer": "https://www.bseindia.com/", "Origin": "https://www.bseindia.com"},
            timeout=6,
        )
        response.raise_for_status()
        ltp = (response.json().get("CurrRate") or {}).get("LTP")
        price = float(str(ltp).replace(",", "")) if ltp not in (None, "") else None
        return price if price and price > 0 else None
    except Exception as exc:
        logger.info("BSE price fetch failed for %s: %s", code, exc)
        return None


def _get_price_from_google_finance(code: str):
    """Same lookup from Google Finance's public quote page, as a second source for BSE codes."""
    try:
        response = requests.get(
            f"https://www.google.com/finance/quote/{code}:BOM",
            headers={**_BROWSER_HEADERS, "Accept-Language": "en-IN,en;q=0.9"},
            cookies={"CONSENT": "YES+cb", "SOCS": "CAESEwgDEgk0ODE3Nzk3MjQaAmVuIAEaBgiA_LyaBg"},
            timeout=6,
        )
        response.raise_for_status()
        match = re.search(r'data-last-price="([\d.,]+)"', response.text) or re.search(
            r'class="YMlKec fxKbKc">\D{0,4}(\d{1,3}(?:,\d{3})*(?:\.\d{1,4})?)<', response.text
        )
        price = float(match.group(1).replace(",", "")) if match else None
        if not price:
            logger.info(
                "Google Finance gave no price for %s: status %s, %s bytes, ended at %s, last-price attribute %s, price class %s",
                code, response.status_code, len(response.text), response.url,
                "data-last-price" in response.text, "YMlKec" in response.text,
            )
        return price if price and price > 0 else None
    except Exception as exc:
        logger.info("Google Finance price fetch failed for %s: %s", code, exc)
        return None


def _get_price_from_screener(code: str):
    """Current price from Screener's public company page, which accepts a six digit BSE code
    (screener.in/company/524717/). Third source for BSE-only companies."""
    try:
        response = requests.get(f"https://www.screener.in/company/{code}/", headers=_BROWSER_HEADERS, timeout=8)
        response.raise_for_status()
        match = re.search(r'Current Price.{0,300}?<span class="number">(\d{1,3}(?:,\d{3})*(?:\.\d{1,4})?)</span>', response.text, re.S)
        price = float(match.group(1).replace(",", "")) if match else None
        if not price:
            logger.info("Screener gave no price for %s: status %s, %s bytes", code, response.status_code, len(response.text))
        return price if price and price > 0 else None
    except Exception as exc:
        logger.info("Screener price fetch failed for %s: %s", code, exc)
        return None


def _get_price_from_yahoo_search(code: str):
    """Yahoo knows some BSE-only companies under a name symbol (TITANBIO.BO) rather than the six
    digit code, so look the code up and price whatever .BO or .NS symbol comes back."""
    try:
        response = requests.get(
            "https://query2.finance.yahoo.com/v1/finance/search",
            params={"q": code, "quotesCount": 6, "newsCount": 0},
            headers=_BROWSER_HEADERS,
            timeout=6,
        )
        response.raise_for_status()
        symbols = [q.get("symbol", "") for q in response.json().get("quotes", [])]
        logger.info("Yahoo search for %s returned %s", code, symbols)
        for symbol in symbols:
            if symbol.endswith((".BO", ".NS")) and symbol.upper() != f"{code}.BO":
                price = _get_price_from_yahoo(symbol)
                if price:
                    return price
        return None
    except Exception as exc:
        logger.info("Yahoo search failed for %s: %s", code, exc)
        return None


def get_current_stock_price(ticker: str, asset_type: str = None):
    """
    Get current stock price or mutual fund NAV with optimized fallback chain and caching.
    
    For Indian NSE stocks (.NS, .NSE):
    1. Yahoo Finance (works from the hosting provider)
    2. Finnhub (if FINNHUB_API_KEY is set)
    
    For Indian Mutual Funds (AMFI scheme codes):
    1. mftool (AMFI NAV data)
    
    For US and other stocks (no .NS suffix):
    1. Finnhub (if FINNHUB_API_KEY is set) - PRIMARY for US stocks
    
    Prices are cached for 5 minutes to avoid repeated API calls.
    
    Args:
        ticker: Stock symbol or mutual fund scheme code
        asset_type: Optional asset type ('mutual_fund', 'stock', etc.) to help determine data source
    """
    ticker = (ticker or "").strip().upper()
    if not ticker:
        return None

    # Check cache first
    current_time = time()
    cache_key = f"{ticker}_{asset_type or 'stock'}"  # Include asset_type in cache key
    if cache_key in _PRICE_CACHE:
        cached_price, cached_time = _PRICE_CACHE[cache_key]
        ttl = _CACHE_TTL if cached_price else _NEGATIVE_CACHE_TTL
        if current_time - cached_time < ttl:
            return cached_price
        # Cache expired, remove it
        del _PRICE_CACHE[cache_key]

    # Fetch fresh price
    price = _fetch_price_with_fallbacks(ticker, asset_type)
    
    # Cache the result, including a failed (None) lookup -- a ticker with
    # no resolvable price (delisted, wrong scheme code, every provider
    # rate-limited) would otherwise re-run the entire multi-provider
    # fallback chain on every single call within the TTL window instead
    # of being cached as "unavailable" after the first attempt, which is
    # exactly the rate-limit-abuse scenario this cache exists to prevent.
    _PRICE_CACHE[cache_key] = (price, current_time)

    return price


def _fetch_price_with_fallbacks(ticker: str, asset_type: str = None):
    """Internal function to fetch price without cache check."""
    # Check if this is a mutual fund - try mftool first for Indian mutual funds
    if asset_type == "mutual_fund":
        # For mutual funds, try mftool (AMFI scheme codes)
        if MFTOOL_AVAILABLE:
            price = _get_price_from_mftool(ticker)
            if price:
                return price
    
    # Check if this is an Indian NSE stock (ends with .NS or .NSE)
    is_nse_stock = ticker.endswith(".NS") or ticker.endswith(".NSE")
    
    # For NSE stocks, Yahoo goes first: it is the one source that works from
    # the hosting provider. NSE's own site blocks datacenter addresses, so
    # the three NSE libraries below each spend seconds failing (and log
    # warnings) before they give up. They stay as fallbacks in case Yahoo
    # ever changes.
    if is_nse_stock:
        price = _get_price_from_yahoo(ticker)
        if price:
            return price

        # 2) Finnhub (free tier does not cover NSE, kept for paid keys)
        price = _get_price_from_finnhub(ticker, asset_type)
        if price:
            return price

        # No price found for NSE stock
        return None

    # Six digit BSE codes (524717.BO): Yahoo first, then BSE's own quote service, then Google Finance.
    bse = _BSE_CODE.match(ticker)
    if bse:
        code = bse.group(1)
        return (
            _get_price_from_yahoo(ticker)
            or _get_price_from_bse(code)
            or _get_price_from_google_finance(code)
            or _get_price_from_screener(code)
            or _get_price_from_yahoo_search(code)
        )

    # For US and other non-NSE stocks:
    # 1) Try Finnhub FIRST (primary for US stocks if API key is set)
    if FINNHUB_API_KEY:
        price = _get_price_from_finnhub(ticker, asset_type)
        if price:
            return price

    # If it's a mutual fund but mftool didn't work, try other sources
    if asset_type == "mutual_fund":
        # Try Finnhub as fallback for mutual funds (might have some MF data)
        if FINNHUB_API_KEY:
            price = _get_price_from_finnhub(ticker, asset_type)
            if price:
                return price

    # Last resort for stocks: Yahoo Finance (covers the case where Finnhub
    # is rate-limited, unset, or the symbol isn't one it knows)
    if asset_type != "mutual_fund":
        price = _get_price_from_yahoo(ticker)
        if price:
            return price

    # No price found
    return None


# ---------------------------------------------------------------------------
# Crypto (CoinGecko — free, keyless), commodities (metals-api.com — free key),
# and FX (frankfurter.app — free, keyless). Same in-memory 5-minute cache
# pattern as the stock price fetching above; persistent caching into
# price_history/exchange_rates is layered on top in price_service.py.
# ---------------------------------------------------------------------------

METALS_API_KEY = os.environ.get("METALS_API_KEY")

# metals-api.com symbol for each supported commodity
METAL_SYMBOLS = {"gold": "XAU", "silver": "XAG", "platinum": "XPT"}
# Free keyless fallback: Yahoo futures tickers (USD per troy ounce)
METAL_YAHOO_TICKERS = {"XAU": "GC=F", "XAG": "SI=F", "XPT": "PL=F"}


def get_crypto_price(coingecko_id: str, currency: str = "usd"):
    """Live price for a CoinGecko coin id (e.g. 'bitcoin', 'ethereum') in the
    given currency. Free public endpoint, no API key required."""
    coingecko_id = (coingecko_id or "").strip().lower()
    currency = (currency or "usd").strip().lower()
    if not coingecko_id:
        return None

    cache_key = f"crypto_{coingecko_id}_{currency}"
    current_time = time()
    if cache_key in _PRICE_CACHE:
        cached_price, cached_time = _PRICE_CACHE[cache_key]
        if current_time - cached_time < _CACHE_TTL:
            return cached_price

    try:
        response = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": coingecko_id, "vs_currencies": currency},
            timeout=5,
        )
        response.raise_for_status()
        data = response.json()
        price = data.get(coingecko_id, {}).get(currency)
        if price is None:
            return None
        price = float(price)
        _PRICE_CACHE[cache_key] = (price, current_time)
        return price
    except Exception as e:
        logger.warning("CoinGecko price fetch failed for %s: %s", coingecko_id, e)
        return None


def get_crypto_historical_price(coingecko_id: str, target_date: date, currency: str = "usd"):
    """Historical price for a CoinGecko coin on a specific date."""
    coingecko_id = (coingecko_id or "").strip().lower()
    if not coingecko_id:
        return None
    try:
        response = requests.get(
            f"https://api.coingecko.com/api/v3/coins/{coingecko_id}/history",
            params={"date": target_date.strftime("%d-%m-%Y"), "localization": "false"},
            timeout=8,
        )
        response.raise_for_status()
        data = response.json()
        price = data.get("market_data", {}).get("current_price", {}).get(currency.lower())
        return float(price) if price is not None else None
    except Exception as e:
        logger.warning("CoinGecko historical price fetch failed for %s: %s", coingecko_id, e)
        return None


def get_metal_price(metal: str, currency: str = "USD"):
    """
    Live price for one troy ounce of gold/silver/platinum. Uses metals-api.com
    when METALS_API_KEY is set, otherwise the free Yahoo futures price.
    Returns None if the request fails — callers should treat that as "price unavailable",
    same as an unconfigured FINNHUB_API_KEY.
    """
    symbol = METAL_SYMBOLS.get((metal or "").strip().lower())
    if not symbol:
        return None

    currency = (currency or "USD").strip().upper()
    cache_key = f"metal_{symbol}_{currency}"
    current_time = time()
    if cache_key in _PRICE_CACHE:
        cached_price, cached_time = _PRICE_CACHE[cache_key]
        if current_time - cached_time < _CACHE_TTL:
            return cached_price

    if not METALS_API_KEY:
        # No paid key: use the free Yahoo futures price (USD per troy ounce)
        # and convert to the requested currency.
        usd = get_historical_price_from_yahoo(METAL_YAHOO_TICKERS[symbol], date.today())
        if not usd:
            return None
        rate = get_exchange_rate("USD", currency) if currency != "USD" else 1.0
        if not rate:
            return None
        price = float(usd) * float(rate)
        _PRICE_CACHE[cache_key] = (price, current_time)
        return price

    try:
        response = requests.get(
            "https://metals-api.com/api/latest",
            params={"access_key": METALS_API_KEY, "base": currency, "symbols": symbol},
            timeout=5,
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("success", True) and "rates" not in data:
            logger.warning("metals-api error: %s", data.get("error"))
            return None
        # metals-api returns rates as "units of the metal per 1 unit of base
        # currency" (a troy-oz fraction), not a price — invert to get price.
        rate = data.get("rates", {}).get(symbol)
        if not rate or rate <= 0:
            return None
        price = 1.0 / float(rate)
        _PRICE_CACHE[cache_key] = (price, current_time)
        return price
    except Exception as e:
        logger.warning("metals-api price fetch failed for %s: %s", metal, e)
        return None


def get_exchange_rate(from_currency: str, to_currency: str, target_date: date = None):
    """
    FX rate (1 from_currency = X to_currency) via frankfurter.app — free,
    keyless, ECB-based. target_date=None fetches the latest rate.
    """
    from_currency = (from_currency or "").strip().upper()
    to_currency = (to_currency or "").strip().upper()
    if not from_currency or not to_currency:
        return None
    if from_currency == to_currency:
        return 1.0

    cache_key = f"fx_{from_currency}_{to_currency}_{target_date or 'latest'}"
    current_time = time()
    if cache_key in _PRICE_CACHE:
        cached_rate, cached_time = _PRICE_CACHE[cache_key]
        if current_time - cached_time < _CACHE_TTL:
            return cached_rate

    try:
        path = target_date.isoformat() if target_date else "latest"
        response = requests.get(
            f"https://api.frankfurter.app/{path}",
            params={"from": from_currency, "to": to_currency},
            timeout=5,
        )
        response.raise_for_status()
        data = response.json()
        rate = data.get("rates", {}).get(to_currency)
        if rate is None:
            return None
        rate = float(rate)
        _PRICE_CACHE[cache_key] = (rate, current_time)
        return rate
    except Exception as e:
        logger.warning("frankfurter.app FX fetch failed for %s->%s: %s", from_currency, to_currency, e)
        return None