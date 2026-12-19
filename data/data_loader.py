"""
data_loader.py
Portable data loader and cleaner for retail transaction records.
Supports Turkish/European Excel CSVs (CP1254/ISO-8859-9/UTF-8, semicolon delimiters,
comma decimals, Turkish column headers), Excel (.xlsx/.xls), and falls back to
the bundled Turkish retail sample dataset.
"""

import csv
import glob
import io
import os
import re
import unicodedata
from typing import Optional, Tuple, Union

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.getenv("DATA_DIR", os.path.join(BASE_DIR, "data"))
RAW_DIR = os.path.join(DATA_DIR, "raw")
SAMPLE_TR_PATH = os.path.join(DATA_DIR, "sample", "sample_tr_retail.csv")
SAMPLE_PATH = os.path.join(DATA_DIR, "sample", "sample_retail.csv")
CLEANED_PATH = os.path.join(DATA_DIR, "cleaned_retail.csv")

ENCODINGS_TO_TRY = ("utf-8-sig", "utf-8", "cp1254", "iso-8859-9", "cp1252", "latin1")
CANDIDATE_DELIMITERS = (";", ",", "\t", "|")

_TR_CHAR_MAP = str.maketrans({
    "ç": "c", "Ç": "c",
    "ğ": "g", "Ğ": "g",
    "ı": "i", "I": "i", "İ": "i",
    "ö": "o", "Ö": "o",
    "ş": "s", "Ş": "s",
    "ü": "u", "Ü": "u",
})


def _decode_bytes(raw_bytes: bytes) -> Tuple[str, str]:
    """Decode raw CSV bytes trying UTF-8 and Turkish encodings before Latin-1 fallback."""
    for enc in ENCODINGS_TO_TRY:
        try:
            text = raw_bytes.decode(enc, errors="strict")
            # Strip stray UTF-8 BOM or literal mojibake BOM if present
            text = text.lstrip("\ufeff")
            return text, enc
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin1", errors="replace").lstrip("\ufeff"), "latin1"


def _detect_delimiter(text: str) -> Tuple[str, str]:
    """
    Detect CSV delimiter (handles Excel 'sep=;' header and semicolon/tab/pipe CSVs).
    Returns (delimiter, possibly_trimmed_text).
    """
    lines = text.splitlines()
    if not lines:
        return ",", text

    first_line = lines[0].strip()
    if first_line.lower().startswith("sep=") and len(first_line) <= 8:
        explicit_sep = first_line[4:].strip()
        if explicit_sep:
            rest = "\n".join(lines[1:])
            return explicit_sep, rest

    sample_lines = [ln for ln in lines[:20] if ln.strip()]
    sample_text = "\n".join(sample_lines)

    # Score candidate delimiters by consistency of column count > 1 across sample lines
    best_sep = ","
    best_score = -1.0
    for sep in CANDIDATE_DELIMITERS:
        try:
            counts = [len(row) for row in csv.reader(sample_lines, delimiter=sep) if row]
        except csv.Error:
            continue
        if not counts or max(counts) <= 1:
            continue
        first_cnt = counts[0]
        if first_cnt <= 1:
            continue
        consistent = sum(1 for c in counts if c == first_cnt) / len(counts)
        # Prefer consistent multi-column split; break ties favoring semicolon/comma
        score = consistent * 100.0 + min(first_cnt, 20) * 0.5
        if score > best_score:
            best_score = score
            best_sep = sep

    if best_score > 0:
        return best_sep, text

    try:
        dialect = csv.Sniffer().sniff(sample_text, delimiters=";,|\t")
        return dialect.delimiter, text
    except csv.Error:
        return ",", text


def read_smart_csv(source: Union[str, os.PathLike, bytes, io.BytesIO], low_memory: bool = False) -> pd.DataFrame:
    """
    Read CSV from path or bytes with automatic encoding (UTF-8 / CP1254 / ISO-8859-9)
    and delimiter (',' / ';' / '\\t' / '|') detection.
    """
    if isinstance(source, (bytes, bytearray)):
        raw_bytes = bytes(source)
    elif hasattr(source, "read"):
        raw_bytes = source.read()
    else:
        with open(source, "rb") as f:
            raw_bytes = f.read()

    text, _enc = _decode_bytes(raw_bytes)
    sep, clean_text = _detect_delimiter(text)
    df = pd.read_csv(io.StringIO(clean_text), sep=sep, low_memory=low_memory)
    df.attrs["csv_delimiter"] = sep
    return df


def _normalize_col_name(col: str) -> str:
    """Transliterate Turkish characters and normalize column names for alias matching."""
    s = str(col).strip().lstrip("\ufeff").replace("\u00ef\u00bb\u00bf", "")
    s = s.translate(_TR_CHAR_MAP)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _parse_single_localized_number(val, decimal_comma_hint: bool = False):
    """Parse a string or numeric value supporting Turkish/EU ('1.299,90', '49,90') and US ('1,299.90') formats."""
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return np.nan
    if isinstance(val, (int, float, np.number)):
        return float(val)

    s = str(val).strip()
    if not s:
        return np.nan

    # Remove currency symbols, TL/TRY/GBP/USD/EUR labels, and whitespace
    s = re.sub(r"(?i)\b(try|tl|gbp|usd|eur|adet|ad)\b", "", s)
    s = re.sub(r"[₺£$€%\s\u00a0]", "", s)
    if not s:
        return np.nan

    has_dot = "." in s
    has_comma = "," in s

    if has_dot and has_comma:
        # Whichever appears last is the decimal separator
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif has_comma:
        # Multiple commas like 1,234,567 -> thousand separators
        if s.count(",") > 1:
            s = s.replace(",", "")
        else:
            # Single comma: if decimal_comma_hint or non-3-digit tail, treat comma as decimal
            parts = s.split(",")
            if decimal_comma_hint or len(parts[1]) != 3:
                s = s.replace(",", ".")
            else:
                # Ambiguous e.g. "1,250" without hint: in standard comma CSV treat as thousand, else decimal
                s = s.replace(",", "")
    elif has_dot and s.count(".") > 1:
        # Multiple dots like 1.234.567 -> thousand separators
        s = s.replace(".", "")

    try:
        return float(s)
    except ValueError:
        return np.nan


def _parse_localized_series(series: pd.Series, decimal_comma_hint: bool = False) -> pd.Series:
    """Convert a Series of possibly localized numeric strings into float64."""
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")

    # Infer decimal comma hint from the column itself if values contain ",dd"
    sample_strs = series.dropna().astype(str).head(100)
    if not decimal_comma_hint and len(sample_strs) > 0:
        comma_decimals = sample_strs.str.contains(r",\d{1,2}(?:\D|$)", regex=True).sum()
        dot_thousands = sample_strs.str.contains(r"\d\.\d{3},", regex=True).sum()
        if comma_decimals > 0 or dot_thousands > 0:
            decimal_comma_hint = True

    parsed = series.map(lambda v: _parse_single_localized_number(v, decimal_comma_hint=decimal_comma_hint))
    return pd.to_numeric(parsed, errors="coerce")


def _parse_dates_smart(series: pd.Series) -> pd.Series:
    """Parse dates supporting both ISO (YYYY-MM-DD) and Turkish (DD.MM.YYYY / DD/MM/YYYY)."""
    if pd.api.types.is_datetime64_any_dtype(series):
        return series

    sample = series.dropna().astype(str).head(50)
    use_dayfirst = False
    if len(sample) > 0:
        dot_dates = sample.str.contains(r"^\s*\d{1,2}\.\d{1,2}\.\d{2,4}", regex=True).sum()
        slash_dmy = sample.str.contains(r"^\s*\d{1,2}/\d{1,2}/\d{2,4}", regex=True).sum()
        if dot_dates > 0 or slash_dmy > 0:
            use_dayfirst = True

    parsed = pd.to_datetime(series, errors="coerce", dayfirst=use_dayfirst)
    # Fallback pass for mixed formats
    if parsed.isna().any():
        fallback = pd.to_datetime(series[parsed.isna()], errors="coerce", dayfirst=not use_dayfirst)
        parsed = parsed.fillna(fallback)
    return parsed


def _clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Standardize Turkish/English column names, clean localized types, and remove invalid records."""
    df = df.copy()
    csv_delim = df.attrs.get("csv_delimiter")
    decimal_comma_hint = csv_delim == ";"

    cleaned_headers = [
        str(c).strip().lstrip("\ufeff").replace("\u00ef\u00bb\u00bf", "").strip()
        for c in df.columns
    ]
    df.columns = cleaned_headers

    col_map = {}
    used_targets = set()

    price_aliases = {
        "unitprice", "price", "fiyat", "fiyati", "birimfiyat", "birimfiyati",
        "satisfiyat", "satisfiyati", "urunfiyat", "urunfiyati",
        "kdvdahilfiyat", "kdvdahilfiyati", "saleprice", "sellingprice",
    }
    qty_aliases = {
        "quantity", "qty", "miktar", "miktari", "adet", "adedi",
        "satismiktari", "satisadeti", "satisadedi", "siparisadeti", "siparisadedi",
        "toplamadet", "toplamadedi", "urunadeti", "urunadedi",
    }
    desc_aliases = {
        "description", "product", "productname", "urun", "urunadi",
        "urunaciklamasi", "stokadi", "malzeme", "item", "title", "baslik",
    }
    date_aliases = {
        "invoicedate", "date", "tarih", "orderdate", "siparistarihi",
        "faturatarihi", "satistarihi", "islemtarihi",
    }
    country_aliases = {
        "country", "ulke", "sehir", "city", "il", "bolge", "region",
        "pazar", "market", "platform", "pazaryeri",
    }
    invoice_aliases = {
        "invoiceno", "invoice", "faturano", "siparisno", "orderid", "orderno", "belgeno",
    }
    customer_aliases = {"customerid", "customer", "musterino", "musteriid", "musteri"}
    cost_aliases = {
        "unitcost", "cost", "maliyet", "birimmaliyet", "alisfiyati", "urunmaliyeti",
    }

    alias_groups = [
        (price_aliases, "UnitPrice"),
        (qty_aliases, "Quantity"),
        (desc_aliases, "Description"),
        (date_aliases, "InvoiceDate"),
        (country_aliases, "Country"),
        (invoice_aliases, "InvoiceNo"),
        (customer_aliases, "CustomerID"),
        (cost_aliases, "UnitCost"),
    ]

    for col in df.columns:
        norm = _normalize_col_name(col)
        for aliases, target in alias_groups:
            if norm in aliases and target not in used_targets:
                col_map[col] = target
                used_targets.add(target)
                break

    df = df.rename(columns=col_map)

    if "UnitPrice" not in df.columns or "Quantity" not in df.columns:
        raise ValueError(
            "Veri setinde Fiyat (UnitPrice/Fiyat) ve Miktar (Quantity/Adet/Miktar) sütunları bulunamadı."
        )

    if "Description" not in df.columns:
        text_cols = df.select_dtypes(include=["object", "string"]).columns
        df["Description"] = df[text_cols[0]] if len(text_cols) > 0 else "Ürün"

    if "InvoiceDate" not in df.columns:
        df["InvoiceDate"] = pd.Timestamp.now()
    else:
        df["InvoiceDate"] = _parse_dates_smart(df["InvoiceDate"]).fillna(pd.Timestamp.now())

    if "Country" not in df.columns:
        df["Country"] = "Türkiye"

    if "InvoiceNo" not in df.columns:
        df["InvoiceNo"] = np.arange(len(df))

    # Numeric conversion & filter (supports Turkish comma decimals and currency prefixes)
    df["UnitPrice"] = _parse_localized_series(df["UnitPrice"], decimal_comma_hint=decimal_comma_hint)
    df["Quantity"] = _parse_localized_series(df["Quantity"], decimal_comma_hint=decimal_comma_hint)
    if "UnitCost" in df.columns:
        df["UnitCost"] = _parse_localized_series(df["UnitCost"], decimal_comma_hint=decimal_comma_hint)

    df = df.dropna(subset=["UnitPrice", "Quantity", "Description"])
    df = df[(df["UnitPrice"] > 0) & (df["Quantity"] > 0)]

    df["Description"] = df["Description"].astype(str).str.strip()
    df = df[df["Description"] != ""]

    df["Revenue"] = df["UnitPrice"] * df["Quantity"]
    df["Year"] = df["InvoiceDate"].dt.year
    df["Month"] = df["InvoiceDate"].dt.month
    df["YearMonth"] = df["InvoiceDate"].dt.to_period("M").astype(str)

    return df


def load_and_clean() -> pd.DataFrame:
    """
    Load data from available sources in order of priority:
    1. Custom path in DATA_PATH environment variable
    2. Any raw CSV or Excel files in data/raw/
    3. Cached cleaned dataset (data/cleaned_retail.csv) ONLY when USE_UCI_DATASET=1
    4. Bundled Turkish retail sample (data/sample/sample_tr_retail.csv)
    5. Legacy fallback sample (data/sample/sample_retail.csv)
    """
    custom_path = os.getenv("DATA_PATH")
    if custom_path and os.path.exists(custom_path):
        print(f"[data_loader] Loading from DATA_PATH: {custom_path}")
        ext = os.path.splitext(custom_path)[1].lower()
        df = pd.read_excel(custom_path) if ext in [".xlsx", ".xls"] else read_smart_csv(custom_path, low_memory=False)
        return _clean_dataframe(df)

    # Check raw directory
    raw_files = (
        glob.glob(os.path.join(RAW_DIR, "*.csv"))
        + glob.glob(os.path.join(RAW_DIR, "*.xlsx"))
        + glob.glob(os.path.join(RAW_DIR, "*.xls"))
    )
    if raw_files:
        print(f"[data_loader] Found {len(raw_files)} files in raw directory: {RAW_DIR}")
        frames = []
        for p in raw_files:
            try:
                ext = os.path.splitext(p)[1].lower()
                f_df = pd.read_excel(p) if ext in [".xlsx", ".xls"] else read_smart_csv(p, low_memory=False)
                frames.append(f_df)
            except Exception as e:
                print(f"[data_loader] Could not read {p}: {e}")
        if frames:
            combined = pd.concat(frames, ignore_index=True)
            cleaned = _clean_dataframe(combined)
            cleaned.to_csv(CLEANED_PATH, index=False, encoding="utf-8")
            return cleaned

    if os.getenv("USE_UCI_DATASET", "0") == "1" and os.path.exists(CLEANED_PATH):
        try:
            print(f"[data_loader] Loading cached UCI dataset from: {CLEANED_PATH}")
            df = read_smart_csv(CLEANED_PATH, low_memory=False)
            return _clean_dataframe(df)
        except Exception as e:
            print(f"[data_loader] Cached data read failed ({e}), falling back...")

    if os.path.exists(SAMPLE_TR_PATH):
        print(f"[data_loader] Loading bundled Turkish sample dataset: {SAMPLE_TR_PATH}")
        df = read_smart_csv(SAMPLE_TR_PATH, low_memory=False)
        return _clean_dataframe(df)

    if os.path.exists(SAMPLE_PATH):
        print(f"[data_loader] Loading bundled fallback sample dataset: {SAMPLE_PATH}")
        df = read_smart_csv(SAMPLE_PATH, low_memory=False)
        return _clean_dataframe(df)

    raise FileNotFoundError(
        "No retail data found. Run `python scripts/download_data.py` or place CSV/XLSX into `data/raw/`."
    )


def get_top_products(df: pd.DataFrame, n: int = 20) -> list:
    """Return top-N products by total revenue with at least 5 price observations."""
    valid_prods = (
        df.groupby("Description")
        .filter(lambda x: len(x) >= 5 and x["UnitPrice"].nunique() >= 2)
    )
    if valid_prods.empty:
        return df["Description"].value_counts().head(n).index.tolist()

    top = (
        valid_prods.groupby("Description")["Revenue"]
        .sum()
        .sort_values(ascending=False)
        .head(n)
        .index.tolist()
    )
    return top
