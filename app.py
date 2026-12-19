"""
app.py  –  PriceOptix (Price Elasticity & Revenue Optimizer) Flask Application
Multi-worker safe backend with per-user/session workspace isolation,
SQLite user authentication, Turkish/localized CSV & Excel ingestion,
econometric elasticity modeling, and full e-commerce unit economics.
"""

from datetime import datetime, timezone
import io
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
import uuid
from typing import Any, Dict, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from flask import Flask, jsonify, render_template, request, session
import numpy as np
import pandas as pd
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from data.data_loader import _clean_dataframe, get_top_products, load_and_clean, read_smart_csv
from models.elasticity import calculate_elasticity, estimate_product_elasticity
from models.optimizer import optimize_revenue, simulate_price
from models.supply_demand import supply_demand_equilibrium

ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls"}
DEFAULT_CURRENCY = os.getenv("DEFAULT_CURRENCY", "₺")
DEFAULT_STATE_DIR = os.getenv("STATE_DIR", os.path.join(BASE_DIR, "data", ".app_state"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 250 * 1024 * 1024  # 250 MB
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.config["STATE_DIR"] = DEFAULT_STATE_DIR
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"


def _get_state_dir() -> str:
    state_dir = app.config.get("STATE_DIR") or DEFAULT_STATE_DIR
    os.makedirs(state_dir, exist_ok=True)
    os.makedirs(os.path.join(state_dir, "workspaces"), exist_ok=True)
    return state_dir


def _load_or_create_secret_key() -> str:
    env_key = os.getenv("SECRET_KEY")
    if env_key:
        return env_key
    key_path = os.path.join(_get_state_dir(), ".secret_key")
    if os.path.exists(key_path):
        try:
            with open(key_path, "r", encoding="utf-8") as f:
                existing = f.read().strip()
            if existing:
                return existing
        except OSError:
            pass
    new_key = secrets.token_hex(32)
    try:
        # Exclusive creation ensures concurrent workers converge on the same key
        with open(key_path, "x", encoding="utf-8") as f:
            f.write(new_key)
        return new_key
    except FileExistsError:
        with open(key_path, "r", encoding="utf-8") as f:
            return f.read().strip() or new_key


app.secret_key = _load_or_create_secret_key()

# Process-local read-only cache for the bundled default dataset and per-workspace mtime cache
_init_lock = threading.Lock()
_default_bundle: Optional[Dict[str, Any]] = None
_default_init_attempted = False
_workspace_cache: Dict[str, Dict[str, Any]] = {}


def _is_auth_required() -> bool:
    return os.getenv("REQUIRE_AUTH", "0").strip().lower() in ("1", "true", "yes")


# ── SQLite User Authentication Store ─────────────────────────────────────────

def _get_db_path() -> str:
    return os.path.join(_get_state_dir(), "users.db")


def _get_db_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(_get_db_path(), timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _init_auth_db() -> None:
    with _get_db_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def _get_current_user() -> Optional[Dict[str, Any]]:
    user_id = session.get("user_id")
    if not user_id:
        return None
    try:
        _init_auth_db()
        with _get_db_conn() as conn:
            row = conn.execute(
                "SELECT id, email, name, created_at FROM users WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            if row:
                return {
                    "id": row["id"],
                    "email": row["email"],
                    "name": row["name"],
                    "created_at": row["created_at"],
                }
    except Exception:
        pass
    session.pop("user_id", None)
    return None


def _get_workspace_id(create_session_if_missing: bool = True) -> Optional[str]:
    """
    Resolve the isolated workspace ID for the current request.
    Authenticated users get `user_<id>`; guests get `sess_<uuid>`.
    """
    user_id = session.get("user_id")
    if user_id:
        return f"user_{int(user_id)}"

    sid = session.get("sid")
    if not sid and create_session_if_missing:
        sid = uuid.uuid4().hex
        session["sid"] = sid
        session.permanent = False
    return f"sess_{sid}" if sid else None


# ── Econometric Bundle Computation & Disk-Backed Multi-Worker Store ───────────

def _build_bundle(
    df: pd.DataFrame,
    dataset_name: str = "Aktif Veri Seti",
    currency: str = DEFAULT_CURRENCY,
    is_sample: bool = False,
) -> Dict[str, Any]:
    """Precompute top products, elasticity diagnostics, and reliability-filtered summary."""
    top_prods = get_top_products(df, n=20)
    elasticity_map = calculate_elasticity(df, top_prods)

    total_rev = float(df["Revenue"].sum())
    total_tx = int(df["InvoiceNo"].nunique()) if "InvoiceNo" in df.columns else len(df)
    avg_price = float(df["UnitPrice"].mean())
    date_min = str(df["InvoiceDate"].min())[:10] if "InvoiceDate" in df.columns else "N/A"
    date_max = str(df["InvoiceDate"].max())[:10] if "InvoiceDate" in df.columns else "N/A"

    top_country = "Türkiye"
    if "Country" in df.columns and not df["Country"].dropna().empty:
        top_country = str(df.groupby("Country")["Revenue"].sum().idxmax())

    # Filter strictly to statistically reliable models (p < 0.05, R^2 >= 0.20, negative slope)
    reliable_prods = [
        p for p in top_prods
        if elasticity_map.get(p, {}).get("reliability_badge") == "reliable"
    ]

    valid_e = [
        abs(elasticity_map[p]["elasticity"])
        for p in reliable_prods
        if isinstance(elasticity_map[p].get("elasticity"), (int, float))
    ]
    avg_e = round(float(np.mean(valid_e)), 2) if valid_e else None

    # Compute best projected revenue & profit boosts ONLY among reliable models
    best_rev_boost: Optional[float] = None
    best_profit_boost: Optional[float] = None
    best_boost_product: Optional[str] = None
    has_dataset_cost = bool("UnitCost" in df.columns and df["UnitCost"].dropna().gt(0).any())

    for p in reliable_prods:
        opt = optimize_revenue(df, p)
        if "error" in opt:
            continue
        r_boost = opt.get("revenue_increase_pct")
        p_boost = opt.get("profit_increase_pct")
        if r_boost is not None and (best_rev_boost is None or r_boost > best_rev_boost):
            best_rev_boost = round(float(r_boost), 1)
            best_boost_product = p
            best_profit_boost = round(float(p_boost), 1) if p_boost is not None else None

    top_prod = top_prods[0] if top_prods else None
    summary = {
        "dataset_name": dataset_name,
        "is_sample": is_sample,
        "total_revenue": round(total_rev, 2),
        "total_transactions": total_tx,
        "avg_price": round(avg_price, 2),
        "date_range": f"{date_min} – {date_max}",
        "top_country": top_country,
        "top_product": top_prod if top_prod else "N/A",
        "best_revenue_boost_pct": best_rev_boost,
        "best_profit_boost_pct": best_profit_boost,
        "best_boost_product": best_boost_product,
        "reliable_models_count": len(reliable_prods),
        "evaluated_models_count": len(elasticity_map),
        "summary_cost_assumed": not has_dataset_cost,
        "avg_elasticity": avg_e,
        "top_products": top_prods,
        "total_rows": len(df),
        "currency_symbol": currency,
    }

    return {
        "df": df,
        "top_products": top_prods,
        "elasticity": elasticity_map,
        "summary": summary,
        "dataset_name": dataset_name,
        "currency_symbol": currency,
        "is_sample": is_sample,
    }


def _workspace_dir(workspace_id: str) -> str:
    safe_id = "".join(ch for ch in workspace_id if ch.isalnum() or ch in ("_", "-"))
    return os.path.join(_get_state_dir(), "workspaces", safe_id)


def _save_workspace_bundle(workspace_id: str, bundle: Dict[str, Any]) -> None:
    """Persist workspace dataset and metadata atomically so all gunicorn workers share it."""
    wdir = _workspace_dir(workspace_id)
    os.makedirs(wdir, exist_ok=True)
    version = uuid.uuid4().hex

    df_tmp_fd, df_tmp_path = tempfile.mkstemp(dir=wdir, suffix=".pkl")
    os.close(df_tmp_fd)
    try:
        bundle["df"].to_pickle(df_tmp_path)
        os.replace(df_tmp_path, os.path.join(wdir, "dataset.pkl"))
    except Exception:
        if os.path.exists(df_tmp_path):
            os.remove(df_tmp_path)
        raise

    meta = {
        "version": version,
        "dataset_name": bundle["dataset_name"],
        "currency_symbol": bundle["currency_symbol"],
        "top_products": bundle["top_products"],
        "elasticity": bundle["elasticity"],
        "summary": bundle["summary"],
        "is_sample": bundle.get("is_sample", False),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    meta_tmp_fd, meta_tmp_path = tempfile.mkstemp(dir=wdir, suffix=".json")
    os.close(meta_tmp_fd)
    try:
        with open(meta_tmp_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        os.replace(meta_tmp_path, os.path.join(wdir, "meta.json"))
    except Exception:
        if os.path.exists(meta_tmp_path):
            os.remove(meta_tmp_path)
        raise

    _workspace_cache[workspace_id] = {"version": version, "bundle": bundle}


def _load_workspace_bundle(workspace_id: str) -> Optional[Dict[str, Any]]:
    """Load a user/session workspace from disk if it exists, checking version freshness."""
    wdir = _workspace_dir(workspace_id)
    meta_path = os.path.join(wdir, "meta.json")
    df_path = os.path.join(wdir, "dataset.pkl")
    if not (os.path.exists(meta_path) and os.path.exists(df_path)):
        return None

    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        return None

    version = meta.get("version")
    cached = _workspace_cache.get(workspace_id)
    if cached and cached.get("version") == version:
        return cached["bundle"]

    try:
        df = pd.read_pickle(df_path)
    except Exception:
        return None

    bundle = {
        "df": df,
        "top_products": meta.get("top_products", []),
        "elasticity": meta.get("elasticity", {}),
        "summary": meta.get("summary", {}),
        "dataset_name": meta.get("dataset_name", "Aktif Veri Seti"),
        "currency_symbol": meta.get("currency_symbol", DEFAULT_CURRENCY),
        "is_sample": meta.get("is_sample", False),
    }
    _workspace_cache[workspace_id] = {"version": version, "bundle": bundle}
    return bundle


def _delete_workspace_bundle(workspace_id: str) -> None:
    _workspace_cache.pop(workspace_id, None)
    wdir = _workspace_dir(workspace_id)
    if os.path.isdir(wdir):
        shutil.rmtree(wdir, ignore_errors=True)


def _get_default_bundle() -> Optional[Dict[str, Any]]:
    """Thread-safe lazy loader for the bundled Turkish retail sample dataset (works under Gunicorn)."""
    global _default_bundle, _default_init_attempted
    if _default_bundle is not None:
        return _default_bundle

    with _init_lock:
        if _default_bundle is not None:
            return _default_bundle
        if _default_init_attempted:
            return None
        _default_init_attempted = True
        try:
            print("[app] Initializing PriceOptix econometric engine with default dataset...")
            df = load_and_clean()
            _default_bundle = _build_bundle(
                df,
                dataset_name="Türk E-Ticaret Örnek Veri Seti (TRY)",
                currency=DEFAULT_CURRENCY,
                is_sample=True,
            )
            print(f"[app] Engine ready: {len(df):,} transactions loaded.")
        except Exception as e:
            print(f"[app] Startup warning: Could not load initial data: {e}")
            _default_bundle = None
    return _default_bundle


def _update_state(
    df: pd.DataFrame,
    dataset_name: str = "Active Dataset",
    currency: str = DEFAULT_CURRENCY,
    workspace_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Update dataset state for a specific isolated workspace, or seed the
    read-only default bundle (used by test fixtures).
    """
    global _default_bundle, _default_init_attempted
    bundle = _build_bundle(df, dataset_name=dataset_name, currency=currency, is_sample=(workspace_id is None))
    if workspace_id:
        _save_workspace_bundle(workspace_id, bundle)
    else:
        with _init_lock:
            _default_bundle = bundle
            _default_init_attempted = True
    return bundle


def _resolve_active_bundle(create_session: bool = True) -> Optional[Dict[str, Any]]:
    """Return the caller's isolated workspace bundle if uploaded, else the read-only default sample."""
    wid = _get_workspace_id(create_session_if_missing=create_session)
    if wid:
        ws_bundle = _load_workspace_bundle(wid)
        if ws_bundle is not None:
            return ws_bundle
    return _get_default_bundle()


def _parse_float_arg(name: str, default: Optional[float] = None) -> Optional[float]:
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _extract_unit_economics_params() -> Dict[str, Any]:
    """Parse cost, margin, commission, shipping, return rate, and VAT parameters from query string."""
    cost_margin = _parse_float_arg("cost_margin", 0.65)
    if cost_margin is None or cost_margin <= 0 or cost_margin >= 1:
        cost_margin = 0.65

    custom_cost = _parse_float_arg("custom_cost", None)
    if custom_cost is not None and custom_cost <= 0:
        custom_cost = None

    commission_rate = _parse_float_arg("commission_rate", 0.0) or 0.0
    shipping_cost = _parse_float_arg("shipping_cost", 0.0) or 0.0
    return_rate = _parse_float_arg("return_rate", 0.0) or 0.0
    vat_rate = _parse_float_arg("vat_rate", 0.0) or 0.0

    # Support explicit flag if UI sent whether user actively entered cost/margin
    cost_assumed_raw = request.args.get("cost_assumed")
    cost_assumed = None
    if cost_assumed_raw in ("0", "false", "False"):
        cost_assumed = False
    elif cost_assumed_raw in ("1", "true", "True"):
        cost_assumed = True

    return {
        "cost_margin": cost_margin,
        "custom_cost": custom_cost,
        "commission_rate": min(max(commission_rate, 0.0), 0.95),
        "shipping_cost": max(0.0, shipping_cost),
        "return_rate": min(max(return_rate, 0.0), 0.90),
        "vat_rate": min(max(vat_rate, 0.0), 1.0),
        "cost_assumed": cost_assumed,
    }


def _startup():
    """Initialize auth database and warm up default dataset."""
    _init_auth_db()
    _get_default_bundle()


# Initialize safely on import so Gunicorn / Docker workers are immediately ready
if os.getenv("DISABLE_AUTO_INIT", "0") != "1":
    _init_auth_db()
    # Avoid loading 1500+ rows during pytest collection; test_api seeds or triggers lazy load cleanly
    if "PYTEST_CURRENT_TEST" not in os.environ:
        _get_default_bundle()


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


# ── Authentication Routes ─────────────────────────────────────────────────────

@app.route("/api/auth/me", methods=["GET"])
def api_auth_me():
    user = _get_current_user()
    wid = _get_workspace_id(create_session_if_missing=True)
    has_custom_data = bool(wid and _load_workspace_bundle(wid) is not None)
    return jsonify({
        "authenticated": user is not None,
        "user": user,
        "workspace_type": "user" if user else "guest_session",
        "has_custom_data": has_custom_data,
        "require_auth": _is_auth_required(),
    })


@app.route("/api/auth/register", methods=["POST"])
def api_auth_register():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    name = str(payload.get("name", "")).strip()
    password = str(payload.get("password", ""))

    if not email or "@" not in email:
        return jsonify({"error": "Geçerli bir e-posta adresi girin."}), 400
    if not name or len(name) < 2:
        return jsonify({"error": "Ad/Mağaza adı en az 2 karakter olmalıdır."}), 400
    if len(password) < 6:
        return jsonify({"error": "Şifre en az 6 karakter olmalıdır."}), 400

    _init_auth_db()
    pw_hash = generate_password_hash(password)
    created_at = datetime.now(timezone.utc).isoformat()
    try:
        with _get_db_conn() as conn:
            cur = conn.execute(
                "INSERT INTO users (email, name, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (email, name, pw_hash, created_at),
            )
            user_id = cur.lastrowid
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Bu e-posta adresi zaten kayıtlı."}), 409

    # Migrate active guest upload into the new user's private workspace if they haven't uploaded before
    old_sid = session.get("sid")
    session["user_id"] = user_id
    if old_sid:
        guest_bundle = _load_workspace_bundle(f"sess_{old_sid}")
        if guest_bundle is not None:
            _save_workspace_bundle(f"user_{user_id}", guest_bundle)
            _delete_workspace_bundle(f"sess_{old_sid}")

    return jsonify({
        "success": True,
        "user": {"id": user_id, "email": email, "name": name},
    }), 201


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))

    if not email or not password:
        return jsonify({"error": "E-posta ve şifre zorunludur."}), 400

    _init_auth_db()
    with _get_db_conn() as conn:
        row = conn.execute(
            "SELECT id, email, name, password_hash FROM users WHERE email = ?",
            (email,),
        ).fetchone()

    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "E-posta veya şifre hatalı."}), 401

    session["user_id"] = row["id"]
    return jsonify({
        "success": True,
        "user": {"id": row["id"], "email": row["email"], "name": row["name"]},
    })


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.pop("user_id", None)
    # Rotate guest session ID so subsequent browsing cannot touch previous session state
    session["sid"] = uuid.uuid4().hex
    return jsonify({"success": True})


@app.route("/api/reset_sample", methods=["POST"])
def api_reset_sample():
    wid = _get_workspace_id(create_session_if_missing=False)
    if wid:
        _delete_workspace_bundle(wid)
    bundle = _get_default_bundle()
    return jsonify({
        "success": True,
        "summary": bundle["summary"] if bundle else {},
        "top_products": bundle["top_products"] if bundle else [],
        "currency_symbol": bundle["currency_symbol"] if bundle else DEFAULT_CURRENCY,
    })


# ── Core Dashboard & Analytics Routes ─────────────────────────────────────────

@app.route("/")
def index():
    bundle = _resolve_active_bundle(create_session=True)
    top_products = bundle["top_products"] if bundle else []
    summary = bundle["summary"] if bundle else {}
    currency = bundle["currency_symbol"] if bundle else DEFAULT_CURRENCY
    return render_template(
        "index.html",
        top_products=top_products,
        summary=summary,
        currency=currency,
    )


@app.route("/api/summary")
def api_summary():
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None:
        return jsonify({"error": "No dataset loaded."}), 503
    return jsonify(bundle["summary"])


@app.route("/api/elasticity")
def api_elasticity():
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None:
        return jsonify({"error": "No dataset loaded."}), 503
    return jsonify(bundle["elasticity"])


@app.route("/api/product_diagnostics")
def api_product_diagnostics():
    product = request.args.get("product", "")
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None or bundle["df"] is None:
        return jsonify({"error": "No dataset loaded."}), 503
    if not product:
        return jsonify({"error": "Parameter 'product' is required."}), 400

    diag = estimate_product_elasticity(bundle["df"], product)
    if diag is None:
        return jsonify({"error": f"Insufficient data for product '{product}'"}), 404
    return jsonify(diag)


@app.route("/api/optimize")
def api_optimize():
    product = request.args.get("product", "")
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None or bundle["df"] is None:
        return jsonify({"error": "No dataset loaded."}), 503
    if not product:
        return jsonify({"error": "Parameter 'product' is required."}), 400

    params = _extract_unit_economics_params()
    df = bundle["df"]
    dataset_months = max(1, int(df["YearMonth"].nunique())) if "YearMonth" in df.columns and df["YearMonth"].nunique() > 0 else 1
    res = optimize_revenue(
        df,
        product,
        cost_margin=params["cost_margin"],
        custom_cost=params["custom_cost"],
        commission_rate=params["commission_rate"],
        shipping_cost=params["shipping_cost"],
        return_rate=params["return_rate"],
        vat_rate=params["vat_rate"],
        cost_assumed=params["cost_assumed"],
        dataset_months=dataset_months,
    )
    return jsonify(res)


@app.route("/api/recommendations")
def api_recommendations():
    """Group catalog products into Hold / Decrease / Increase pricing recommendations with monthly revenue projections."""
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None or bundle["df"] is None:
        return jsonify({"error": "No dataset loaded."}), 503

    params = _extract_unit_economics_params()
    df = bundle["df"]
    dataset_months = max(1, int(df["YearMonth"].nunique())) if "YearMonth" in df.columns and df["YearMonth"].nunique() > 0 else 1
    groups = {"hold": [], "decrease": [], "increase": []}
    product_multipliers = {}

    for product in bundle.get("top_products", []):
        opt = optimize_revenue(
            df,
            product,
            cost_margin=params["cost_margin"],
            custom_cost=params["custom_cost"],
            commission_rate=params["commission_rate"],
            shipping_cost=params["shipping_cost"],
            return_rate=params["return_rate"],
            vat_rate=params["vat_rate"],
            cost_assumed=params["cost_assumed"],
            dataset_months=dataset_months,
        )
        if "error" in opt:
            continue

        action = opt.get("recommended_action", "hold")
        if action not in groups:
            action = "hold"

        product_multipliers[product] = opt.get("revenue_multiplier", 1.0)
        groups[action].append({
            "product": opt["product"],
            "current_avg_price": opt["current_avg_price"],
            "min_observed_price": opt["min_observed_price"],
            "max_observed_price": opt["max_observed_price"],
            "optimal_price_range": opt["optimal_price_range"],
            "recommended_price": opt["recommended_price"],
            "optimal_price": opt["optimal_price"],
            "profit_optimal_price": opt["profit_optimal_price"],
            "break_even_price": opt["break_even_price"],
            "price_change_pct": opt["price_change_pct"],
            "recommended_action": action,
            "action_reason": opt["action_reason"],
            "cost_is_assumed": opt["cost_is_assumed"],
            "loss_warning": opt["loss_warning"],
            "total_units_sold": opt["total_units_sold"],
            "total_product_revenue": opt["total_product_revenue"],
            "current_monthly_revenue": opt["current_monthly_revenue"],
            "target_monthly_revenue": opt["target_monthly_revenue"],
            "observation_count": opt["observation_count"],
        })

    # Portfolio monthly breakdown: actual monthly revenue vs projected monthly revenue under recommendations
    total_rev = float(df["Revenue"].sum())
    current_monthly_avg = round(total_rev / dataset_months, 2)

    monthly_breakdown = []
    if "YearMonth" in df.columns:
        mult_series = df["Description"].map(product_multipliers).fillna(1.0)
        df_proj = pd.DataFrame({
            "YearMonth": df["YearMonth"],
            "current_rev": df["Revenue"],
            "target_rev": df["Revenue"] * mult_series,
        })
        m_agg = (
            df_proj.groupby("YearMonth")[["current_rev", "target_rev"]]
            .sum()
            .sort_index()
        )
        for ym, row in m_agg.iterrows():
            monthly_breakdown.append({
                "month": str(ym),
                "current_revenue": round(float(row["current_rev"]), 2),
                "target_revenue": round(float(row["target_rev"]), 2),
            })
        target_monthly_avg = round(float(m_agg["target_rev"].sum()) / dataset_months, 2) if len(m_agg) > 0 else current_monthly_avg
    else:
        target_monthly_avg = current_monthly_avg

    return jsonify({
        "currency_symbol": bundle.get("currency_symbol", DEFAULT_CURRENCY),
        "dataset_name": bundle.get("dataset_name", "Aktif Veri Seti"),
        "dataset_months": dataset_months,
        "current_monthly_revenue": current_monthly_avg,
        "target_monthly_revenue": target_monthly_avg,
        "monthly_breakdown": monthly_breakdown,
        "counts": {k: len(v) for k, v in groups.items()},
        "groups": groups,
    })


@app.route("/api/simulate")
def api_simulate():
    product = request.args.get("product", "")
    price_str = request.args.get("price", "")
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None or bundle["df"] is None:
        return jsonify({"error": "No dataset loaded."}), 503
    if not product or not price_str:
        return jsonify({"error": "'product' and 'price' parameters are required."}), 400

    try:
        price = float(price_str)
        if price <= 0:
            return jsonify({"error": "Price must be strictly positive."}), 400
    except ValueError:
        return jsonify({"error": "Invalid price value."}), 400

    params = _extract_unit_economics_params()
    res = simulate_price(
        bundle["df"],
        product,
        price,
        unit_cost=params["custom_cost"],
        cost_margin=params["cost_margin"],
        commission_rate=params["commission_rate"],
        shipping_cost=params["shipping_cost"],
        return_rate=params["return_rate"],
        vat_rate=params["vat_rate"],
    )
    return jsonify(res)


@app.route("/api/supply_demand")
def api_supply_demand():
    product = request.args.get("product", "")
    bundle = _resolve_active_bundle(create_session=True)
    if bundle is None or bundle["df"] is None:
        return jsonify({"error": "No dataset loaded."}), 503
    if not product:
        return jsonify({"error": "Parameter 'product' is required."}), 400

    res = supply_demand_equilibrium(bundle["df"], product)
    return jsonify(res)


@app.route("/api/time_series")
def api_time_series():
    bundle = _resolve_active_bundle(create_session=True)
    df = bundle["df"] if bundle else None
    if df is None or "YearMonth" not in df.columns:
        return jsonify({"error": "No time series data available."}), 503

    monthly = (
        df.groupby("YearMonth")["Revenue"]
        .sum()
        .reset_index()
        .sort_values("YearMonth")
    )
    return jsonify({
        "dates": monthly["YearMonth"].tolist(),
        "revenues": [round(float(r), 2) for r in monthly["Revenue"].tolist()],
    })


@app.route("/api/price_distribution")
def api_price_distribution():
    bundle = _resolve_active_bundle(create_session=True)
    df = bundle["df"] if bundle else None
    if df is None or "UnitPrice" not in df.columns:
        return jsonify({"error": "No price data available."}), 503

    p99 = float(df["UnitPrice"].quantile(0.98))
    prices = df["UnitPrice"].clip(upper=p99).dropna().tolist()

    if len(prices) > 4000:
        prices = list(np.random.choice(prices, size=4000, replace=False))

    return jsonify({
        "prices": [round(float(p), 2) for p in prices],
        "mean": round(float(df["UnitPrice"].mean()), 2),
        "median": round(float(df["UnitPrice"].median()), 2),
        "p99": round(p99, 2),
    })


@app.route("/api/upload", methods=["POST"])
def api_upload():
    """Secure multi-file upload isolated per authenticated user or browser session."""
    if _is_auth_required() and _get_current_user() is None:
        return jsonify({"error": "Veri yüklemek için giriş yapmalısınız."}), 401

    if "files" not in request.files:
        return jsonify({"error": "Dosya akışı alınamadı."}), 400

    files = request.files.getlist("files")
    if not files or len(files) == 0:
        return jsonify({"error": "Dosya seçilmedi."}), 400

    if len(files) > 10:
        return jsonify({"error": "Tek seferde en fazla 10 dosya yüklenebilir."}), 400

    currency = request.form.get("currency", DEFAULT_CURRENCY) or DEFAULT_CURRENCY
    dfs = []
    file_names = []

    for file in files:
        if not file.filename:
            continue
        fname = secure_filename(file.filename) or "uploaded_file"
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            return jsonify({"error": f"Desteklenmeyen dosya türü: {fname}. İzin verilenler: CSV, XLSX, XLS."}), 400

        try:
            content = file.read()
            if ext == ".csv":
                df_single = read_smart_csv(content, low_memory=False)
            else:
                df_single = pd.read_excel(io.BytesIO(content))

            if not df_single.empty:
                dfs.append(df_single)
                file_names.append(fname)
        except Exception as e:
            return jsonify({"error": f"Dosya okunamadı '{fname}': {str(e)}"}), 400

    if not dfs:
        return jsonify({"error": "Yüklenen dosyalarda geçerli satır bulunamadı."}), 400

    try:
        combined = pd.concat(dfs, ignore_index=True)
        # Preserve csv_delimiter attr when single CSV was uploaded
        if len(dfs) == 1 and "csv_delimiter" in dfs[0].attrs:
            combined.attrs["csv_delimiter"] = dfs[0].attrs["csv_delimiter"]
        cleaned = _clean_dataframe(combined)

        if len(cleaned) < 5:
            return jsonify({"error": "En az 5 geçerli satış satırı (pozitif fiyat ve miktar) gereklidir."}), 400

        label = file_names[0] if len(file_names) == 1 else f"{len(file_names)} Dosya ({file_names[0]}...)"
        workspace_id = _get_workspace_id(create_session_if_missing=True)
        bundle = _update_state(cleaned, dataset_name=label, currency=currency, workspace_id=workspace_id)

        return jsonify({
            "success": True,
            "message": f"{len(file_names)} dosya başarıyla yüklendi ve analiz edildi ({len(cleaned):,} satır).",
            "summary": bundle["summary"],
            "top_products": bundle["top_products"],
            "currency_symbol": currency,
        })
    except Exception as e:
        return jsonify({"error": f"Veri temizleme hatası: {str(e)}"}), 400


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    _startup()
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", 5000))
    app.run(debug=False, port=port, host=host)
