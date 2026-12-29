"""NSE/BSE symbol & ISIN master resolver for accurate broker CSV ingestion."""

from __future__ import annotations

import csv
import io
import logging
import re
import threading

import httpx

from backend.config import get_settings

logger = logging.getLogger("omniquant.symbols")

# Built-in fallback covering Nifty 50 + widely held Nifty Next 50 / retail equities.
# Format: (symbol, company_name, isin)
_BUILTIN_NSE_EQUITIES: list[tuple[str, str, str]] = [
    ("RELIANCE", "Reliance Industries Limited", "INE002A01018"),
    ("TCS", "Tata Consultancy Services Limited", "INE467B01029"),
    ("HDFCBANK", "HDFC Bank Limited", "INE040A01034"),
    ("ICICIBANK", "ICICI Bank Limited", "INE090A01021"),
    ("INFY", "Infosys Limited", "INE009A01021"),
    ("BHARTIARTL", "Bharti Airtel Limited", "INE397D01024"),
    ("SBIN", "State Bank of India", "INE062A01020"),
    ("ITC", "ITC Limited", "INE154A01025"),
    ("LT", "Larsen & Toubro Limited", "INE018A01030"),
    ("HINDUNILVR", "Hindustan Unilever Limited", "INE030A01027"),
    ("KOTAKBANK", "Kotak Mahindra Bank Limited", "INE237A01028"),
    ("AXISBANK", "Axis Bank Limited", "INE238A01034"),
    ("BAJFINANCE", "Bajaj Finance Limited", "INE296A01024"),
    ("BAJAJFINSV", "Bajaj Finserv Limited", "INE918I01026"),
    ("BAJAJ-AUTO", "Bajaj Auto Limited", "INE917I01010"),
    ("ASIANPAINT", "Asian Paints Limited", "INE021A01026"),
    ("MARUTI", "Maruti Suzuki India Limited", "INE585B01010"),
    ("M&M", "Mahindra & Mahindra Limited", "INE101A01026"),
    ("SUNPHARMA", "Sun Pharmaceutical Industries Limited", "INE044A01036"),
    ("TITAN", "Titan Company Limited", "INE280A01028"),
    ("WIPRO", "Wipro Limited", "INE075A01022"),
    ("HCLTECH", "HCL Technologies Limited", "INE860A01027"),
    ("TECHM", "Tech Mahindra Limited", "INE669C01036"),
    ("NTPC", "NTPC Limited", "INE733E01010"),
    ("POWERGRID", "Power Grid Corporation of India Limited", "INE752E01010"),
    ("TATASTEEL", "Tata Steel Limited", "INE081A01020"),
    ("TATAMOTORS", "Tata Motors Limited", "INE155A01022"),
    ("TATACONSUM", "Tata Consumer Products Limited", "INE192A01025"),
    ("TATAPOWER", "Tata Power Company Limited", "INE245A01021"),
    ("JSWSTEEL", "JSW Steel Limited", "INE019A01038"),
    ("HINDALCO", "Hindalco Industries Limited", "INE038A01020"),
    ("COALINDIA", "Coal India Limited", "INE522F01014"),
    ("ONGC", "Oil and Natural Gas Corporation Limited", "INE213A01029"),
    ("BPCL", "Bharat Petroleum Corporation Limited", "INE029A01011"),
    ("IOC", "Indian Oil Corporation Limited", "INE242A01010"),
    ("GRASIM", "Grasim Industries Limited", "INE047A01021"),
    ("ULTRATECH", "UltraTech Cement Limited", "INE481G01011"),
    ("ADANIENT", "Adani Enterprises Limited", "INE423A01024"),
    ("ADANIPORTS", "Adani Ports and Special Economic Zone Limited", "INE742F01042"),
    ("ADANIPOWER", "Adani Power Limited", "INE814H01011"),
    ("ADANIGREEN", "Adani Green Energy Limited", "INE364U01010"),
    ("TRENT", "Trent Limited", "INE849A01020"),
    ("DMART", "Avenue Supermarts Limited", "INE192R01011"),
    ("NESTLEIND", "Nestle India Limited", "INE239A01024"),
    ("BRITANNIA", "Britannia Industries Limited", "INE216A01030"),
    ("DIVISLAB", "Divi's Laboratories Limited", "INE361B01024"),
    ("DRREDDY", "Dr. Reddy's Laboratories Limited", "INE089A01023"),
    ("CIPLA", "Cipla Limited", "INE059A01026"),
    ("APOLLOHOSP", "Apollo Hospitals Enterprise Limited", "INE437A01024"),
    ("EICHERMOT", "Eicher Motors Limited", "INE066A01021"),
    ("HEROMOTOCO", "Hero MotoCorp Limited", "INE158A01026"),
    ("INDUSINDBK", "IndusInd Bank Limited", "INE095A01012"),
    ("SHRIRAMFIN", "Shriram Finance Limited", "INE721A01013"),
    ("SBILIFE", "SBI Life Insurance Company Limited", "INE123W01016"),
    ("HDFCLIFE", "HDFC Life Insurance Company Limited", "INE795G01014"),
    ("ICICIGI", "ICICI Lombard General Insurance Company Limited", "INE765G01017"),
    ("ICICIPRULI", "ICICI Prudential Life Insurance Company Limited", "INE726G01019"),
    ("JIOFIN", "Jio Financial Services Limited", "INE758E01017"),
    ("BEL", "Bharat Electronics Limited", "INE263A01024"),
    ("HAL", "Hindustan Aeronautics Limited", "INE066F01020"),
    ("BHEL", "Bharat Heavy Electricals Limited", "INE257A01026"),
    ("PIDILITIND", "Pidilite Industries Limited", "INE318A01026"),
    ("HAVELLS", "Havells India Limited", "INE176B01034"),
    ("SIEMENS", "Siemens Limited", "INE003A01024"),
    ("ABB", "ABB India Limited", "INE117A01022"),
    ("INDIGO", "InterGlobe Aviation Limited", "INE646L01027"),
    ("ETERNAL", "Eternal Limited", "INE758T01015"),
    ("SWIGGY", "Swiggy Limited", "INE00H001014"),
    ("PAYTM", "One 97 Communications Limited", "INE982J01020"),
    ("NAUKRI", "Info Edge (India) Limited", "INE663F01024"),
    ("NYKAA", "FSN E-Commerce Ventures Limited", "INE388Y01029"),
    ("DLF", "DLF Limited", "INE271C01023"),
    ("VBL", "Varun Beverages Limited", "INE200M01039"),
    ("IRCTC", "Indian Railway Catering and Tourism Corporation Limited", "INE335Y01020"),
    ("IRFC", "Indian Railway Finance Corporation Limited", "INE053F01010"),
    ("RVNL", "Rail Vikas Nigam Limited", "INE415G01027"),
    ("PFC", "Power Finance Corporation Limited", "INE134E01011"),
    ("RECLTD", "REC Limited", "INE020B01018"),
    ("GAIL", "GAIL (India) Limited", "INE129A01019"),
    ("PNB", "Punjab National Bank", "INE160A01022"),
    ("BANKBARODA", "Bank of Baroda", "INE028A01039"),
    ("CANBK", "Canara Bank", "INE476A01022"),
    ("VEDL", "Vedanta Limited", "INE205A01025"),
    ("NMDC", "NMDC Limited", "INE584A01023"),
    ("GODREJCP", "Godrej Consumer Products Limited", "INE102D01028"),
    ("DABUR", "Dabur India Limited", "INE016A01026"),
    ("MARICO", "Marico Limited", "INE196A01026"),
    ("COLPAL", "Colgate-Palmolive (India) Limited", "INE259A01022"),
    ("BERGEPAINT", "Berger Paints India Limited", "INE463A01038"),
    ("MOTHERSON", "Samvardhana Motherson International Limited", "INE775A01035"),
    ("BOSCHLTD", "Bosch Limited", "INE323A01026"),
    ("TVSMOTOR", "TVS Motor Company Limited", "INE494B01023"),
    ("ASHOKLEY", "Ashok Leyland Limited", "INE208A01029"),
    ("LTIM", "LTIMindtree Limited", "INE214T01019"),
    ("PERSISTENT", "Persistent Systems Limited", "INE262H01021"),
    ("COFORGE", "Coforge Limited", "INE591G01017"),
    ("MPHASIS", "Mphasis Limited", "INE356A01018"),
    ("DIXON", "Dixon Technologies (India) Limited", "INE935N01020"),
    ("POLYCAB", "Polycab India Limited", "INE455K01017"),
    ("MAXHEALTH", "Max Healthcare Institute Limited", "INE027H01010"),
    ("TORNTPHARM", "Torrent Pharmaceuticals Limited", "INE685A01028"),
    ("LUPIN", "Lupin Limited", "INE326A01037"),
    ("AUROPHARMA", "Aurobindo Pharma Limited", "INE406A01037"),
    ("BIOCON", "Biocon Limited", "INE376G01013"),
    ("CHOLAFIN", "Cholamandalam Investment and Finance Company Limited", "INE121A01024"),
    ("MUTHOOTFIN", "Muthoot Finance Limited", "INE414G01012"),
    ("HDFCAMC", "HDFC Asset Management Company Limited", "INE127D01025"),
    ("ZYDUSLIFE", "Zydus Lifesciences Limited", "INE010B01027"),
    ("UNITDSPR", "United Spirits Limited", "INE854D01024"),
    ("TATACOMM", "Tata Communications Limited", "INE151A01013"),
    ("INDHOTEL", "The Indian Hotels Company Limited", "INE053A01029"),
    ("CGPOWER", "CG Power and Industrial Solutions Limited", "INE067A01029"),
    ("SUZLON", "Suzlon Energy Limited", "INE040H01021"),
    ("IDEA", "Vodafone Idea Limited", "INE669E01016"),
    ("YESBANK", "Yes Bank Limited", "INE528G01035"),
    ("NIFTYBEES", "Nippon India ETF Nifty 50 BeES", "INF204KB14I2"),
    ("JUNIORBEES", "Nippon India ETF Nifty Next 50 Junior BeES", "INF204KB15I9"),
    ("GOLDBEES", "Nippon India ETF Gold BeES", "INF204KB17I5"),
    ("MON100", "Motilal Oswal Nasdaq 100 ETF", "INF247L01AP3"),
]

# Extra friendly aliases commonly exported by brokers or typed manually
_ALIASES: dict[str, str] = {
    "L&T": "LT.NS",
    "LARSEN AND TOUBRO": "LT.NS",
    "SBI": "SBIN.NS",
    "STATE BANK": "SBIN.NS",
    "M&M": "M&M.NS",
    "MAHINDRA": "M&M.NS",
    "MAHINDRA AND MAHINDRA": "M&M.NS",
    "HUL": "HINDUNILVR.NS",
    "ZOMATO": "ETERNAL.NS",
    "ULTRATECH CEMENT": "ULTRATECH.NS",
    "ULTRACEMCO": "ULTRATECH.NS",
    "DMART": "DMART.NS",
    "AVENUE SUPERMARTS": "DMART.NS",
    "PIDILITE": "PIDILITIND.NS",
    "BAJAJ FINSERV": "BAJAJFINSV.NS",
    "MARUTI SUZUKI": "MARUTI.NS",
    "SUN PHARMA": "SUNPHARMA.NS",
    "HERO MOTOCORP": "HEROMOTOCO.NS",
    "DR REDDYS": "DRREDDY.NS",
    "DR REDDY": "DRREDDY.NS",
    "POWER GRID": "POWERGRID.NS",
    "RELIANCE": "RELIANCE.NS",
    "INFOSYS": "INFY.NS",
    "INTERGLOBE AVIATION": "INDIGO.NS",
    "INFO EDGE": "NAUKRI.NS",
    "ONE 97 COMMUNICATIONS": "PAYTM.NS",
    "FSN E-COMMERCE": "NYKAA.NS",
    "VODAFONE IDEA": "IDEA.NS",
    "INDIAN HOTELS": "INDHOTEL.NS",
}

# Tickers that exist on BOTH US exchanges (ADR/primary) and NSE India.
# Used to emit transparent disambiguation warnings.
CROSS_LISTED_BASE_SYMBOLS: frozenset[str] = frozenset({
    "INFY",
    "WIT",
    "HDB",
    "IBN",
    "RDY",
    "TTM",
    "SIFY",
    "MMYT",
    "WNS",
})

_SUFFIX_RE = re.compile(
    r"\s+(LTD\.?|LIMITED|PVT\.?|PRIVATE|CORP\.?|CORPORATION|INC\.?|INDIA|INDUSTRIES)\s*$",
    re.IGNORECASE,
)


def _normalize_name(name: str) -> str:
    cleaned = name.upper().strip()
    cleaned = cleaned.replace("&", " AND ")
    cleaned = re.sub(r"['.,()\[\]\"]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Strip trailing corporate suffixes repeatedly
    prev = None
    while prev != cleaned:
        prev = cleaned
        cleaned = _SUFFIX_RE.sub("", cleaned).strip()
    return cleaned


class SymbolMaster:
    """Thread-safe ISIN, company name, and symbol resolver for NSE equities."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._isin_to_ticker: dict[str, str] = {}
        self._name_to_ticker: dict[str, str] = {}
        self._symbol_set: set[str] = set()
        self._remote_loaded = False
        self._load_builtin()

    def _load_builtin(self) -> None:
        for symbol, name, isin in _BUILTIN_NSE_EQUITIES:
            nse_ticker = f"{symbol}.NS"
            self._symbol_set.add(symbol)
            self._isin_to_ticker[isin.upper()] = nse_ticker
            self._name_to_ticker[_normalize_name(name)] = nse_ticker
            self._name_to_ticker[_normalize_name(symbol)] = nse_ticker

        # Keep ULTRACEMCO as NSE canonical symbol too
        self._isin_to_ticker["INE481G01011"] = "ULTRACEMCO.NS"
        self._symbol_set.add("ULTRACEMCO")
        self._name_to_ticker[_normalize_name("UltraTech Cement Limited")] = "ULTRACEMCO.NS"
        self._name_to_ticker[_normalize_name("ULTRATECH")] = "ULTRACEMCO.NS"

        for alias, target in _ALIASES.items():
            # Preserve ULTRACEMCO correction
            if alias in {"ULTRATECH CEMENT", "ULTRACEMCO"}:
                target = "ULTRACEMCO.NS"
            self._name_to_ticker[_normalize_name(alias)] = target
            self._name_to_ticker[alias.upper().strip()] = target

    def maybe_refresh_from_nse(self) -> bool:
        """Optionally load the official NSE EQUITY_L.csv master if enabled by env var."""
        settings = get_settings()
        if not settings.enable_nse_remote_master:
            return False
        with self._lock:
            if self._remote_loaded:
                return True
        url = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/csv,text/plain,*/*",
        }
        try:
            with httpx.Client(timeout=6.0, follow_redirects=True) as client:
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
            reader = csv.DictReader(io.StringIO(resp.text))
            loaded = 0
            with self._lock:
                for row in reader:
                    sym = (row.get("SYMBOL") or "").strip().upper()
                    name = (row.get("NAME OF COMPANY") or "").strip()
                    isin = (row.get(" ISIN NUMBER") or row.get("ISIN NUMBER") or "").strip().upper()
                    if not sym:
                        continue
                    nse_ticker = f"{sym}.NS"
                    self._symbol_set.add(sym)
                    if isin:
                        self._isin_to_ticker[isin] = nse_ticker
                    if name:
                        self._name_to_ticker[_normalize_name(name)] = nse_ticker
                    self._name_to_ticker[sym] = nse_ticker
                    loaded += 1
                self._remote_loaded = loaded > 0
            logger.info("Loaded %d symbols from NSE EQUITY_L.csv", loaded)
            return loaded > 0
        except Exception as exc:
            logger.warning(
                "Could not refresh NSE EQUITY_L.csv (%s); using built-in master",
                type(exc).__name__,
            )
            return False

    def resolve(
        self,
        raw: str = "",
        isin: str | None = None,
        prefer_indian: bool = False,
    ) -> dict[str, str]:
        """Resolve a ticker, company name, and/or ISIN into a market-feed symbol."""
        self.maybe_refresh_from_nse()

        clean_isin = (isin or "").strip().upper()
        if clean_isin and clean_isin in self._isin_to_ticker:
            return {
                "input": raw or clean_isin,
                "isin": clean_isin,
                "resolved": self._isin_to_ticker[clean_isin],
                "method": "isin",
            }

        symbol = (raw or "").strip().upper()
        symbol = symbol.strip("\"'[] ")
        if symbol.startswith(("NSE:", "BSE:")):
            prefix, rest = symbol.split(":", 1)
            suffix = ".BO" if prefix == "BSE" else ".NS"
            if "." not in rest:
                return {
                    "input": raw,
                    "isin": clean_isin,
                    "resolved": f"{rest.strip()}{suffix}",
                    "method": "exchange_prefix",
                }
            symbol = rest.strip()

        if not symbol:
            return {"input": raw, "isin": clean_isin, "resolved": "", "method": "unresolved"}

        # Already explicitly qualified (e.g. AAPL, RELIANCE.NS, BTC-USD, ^NSEI, USDINR=X)
        if any(ch in symbol for ch in (".", "^", "=")) or symbol.endswith(("-USD", "-INR", "-EUR")):
            return {"input": raw, "isin": clean_isin, "resolved": symbol, "method": "explicit"}

        # Check exact alias / normalized company name
        norm = _normalize_name(symbol)
        if symbol in self._name_to_ticker:
            return {
                "input": raw,
                "isin": clean_isin,
                "resolved": self._name_to_ticker[symbol],
                "method": "name_map",
            }
        if norm in self._name_to_ticker:
            return {
                "input": raw,
                "isin": clean_isin,
                "resolved": self._name_to_ticker[norm],
                "method": "name_map",
            }

        # Partial prefix match for truncated broker names (e.g. "Reliance Ind")
        if len(norm) >= 6:
            for key, mapped in self._name_to_ticker.items():
                if len(key) >= 6 and (key.startswith(norm) or norm.startswith(key)):
                    return {
                        "input": raw,
                        "isin": clean_isin,
                        "resolved": mapped,
                        "method": "prefix_match",
                    }

        if prefer_indian and re.fullmatch(r"[A-Z0-9&-]{2,15}", symbol):
            return {
                "input": raw,
                "isin": clean_isin,
                "resolved": f"{symbol}.NS",
                "method": "indian_default_suffix",
            }

        return {"input": raw, "isin": clean_isin, "resolved": symbol, "method": "passthrough"}

    def is_known_nse_symbol(self, symbol: str) -> bool:
        return symbol.upper().strip() in self._symbol_set


_master = SymbolMaster()


def get_symbol_master() -> SymbolMaster:
    return _master
