"""
optimizer.py
Microeconomic Price & Profit Optimization Engine.

Supports:
1. Log-Quadratic Demand Model: ln(Q) = b0 + b1*ln(P) + b2*(ln(P))^2
   Yields an endogenous interior revenue peak when b2 < 0:
   P*_revenue = exp(-(1 + b1) / (2 * b2))

2. Full E-Commerce Unit Economics & Profit Maximization:
   Accounts for unit product cost (c), marketplace commission (comm),
   shipping & packaging (s), return rate (r), and VAT/KDV (v) where
   listed price P is VAT-inclusive:
   pi_unit(P) = (1 - r) * (P / (1 + v) - P * comm - c) - s * (1 + r)
   Pi(P) = pi_unit(P) * Q(P)

   Explicitly flags assumed costs and negative-margin (loss-making) prices
   without clamping losses to zero.
"""

from typing import Optional
import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from scipy import stats

from models.elasticity import estimate_product_elasticity


def fit_log_quadratic_demand(sub: pd.DataFrame):
    """
    Fits ln(Q) = b0 + b1*ln(P) + b2*(ln(P))^2 using polynomial regression.
    Returns (b0, b1, b2, r2) or None if underdetermined.
    """
    n_unique = sub["UnitPrice"].nunique()
    if n_unique >= 4:
        try:
            agg = (
                sub.groupby(
                    pd.qcut(sub["UnitPrice"], q=min(12, n_unique), duplicates="drop"),
                    observed=True,
                )
                .agg(Price=("UnitPrice", "median"), Quantity=("Quantity", "mean"))
                .dropna()
            )
        except Exception:
            agg = pd.DataFrame()
    else:
        agg = pd.DataFrame()

    if len(agg) < 4:
        agg = (
            sub.groupby("UnitPrice")
            .agg(Price=("UnitPrice", "first"), Quantity=("Quantity", "mean"))
            .reset_index(drop=True)
        )

    if len(agg) < 4:
        return None

    lp = np.log(agg["Price"].values.astype(float))
    lq = np.log(agg["Quantity"].values.astype(float))
    mask = np.isfinite(lp) & np.isfinite(lq) & (agg["Quantity"].values > 0)

    if mask.sum() < 4:
        return None

    x = lp[mask]
    y = lq[mask]

    # Degree 2 polynomial: y = b2*x^2 + b1*x + b0
    coeffs = np.polyfit(x, y, deg=2)
    b2, b1, b0 = float(coeffs[0]), float(coeffs[1]), float(coeffs[2])

    y_pred = np.polyval(coeffs, x)
    ss_res = np.sum((y - y_pred) ** 2)
    ss_tot = np.sum((y - np.mean(y)) ** 2)
    r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0

    return b0, b1, b2, float(r2)


def compute_unit_profit(
    price: float,
    unit_cost: float,
    commission_rate: float = 0.0,
    shipping_cost: float = 0.0,
    return_rate: float = 0.0,
    vat_rate: float = 0.0,
) -> float:
    """
    Calculate realized net profit per ordered unit at VAT-inclusive price P.
    pi(P) = (1 - r) * (P / (1 + v) - P * comm - unit_cost) - s * (1 + r)
    """
    r = min(max(float(return_rate), 0.0), 0.90)
    comm = min(max(float(commission_rate), 0.0), 0.95)
    v = min(max(float(vat_rate), 0.0), 1.0)
    s = max(0.0, float(shipping_cost))
    c = max(0.0, float(unit_cost))
    p = max(0.0, float(price))

    net_sale_ex_vat = p / (1.0 + v)
    commission_amt = p * comm
    return (1.0 - r) * (net_sale_ex_vat - commission_amt - c) - s * (1.0 + r)


def compute_break_even_price(
    unit_cost: float,
    commission_rate: float = 0.0,
    shipping_cost: float = 0.0,
    return_rate: float = 0.0,
    vat_rate: float = 0.0,
) -> Optional[float]:
    """Return the minimum VAT-inclusive selling price to avoid losing money, or None if infeasible."""
    r = min(max(float(return_rate), 0.0), 0.90)
    comm = min(max(float(commission_rate), 0.0), 0.95)
    v = min(max(float(vat_rate), 0.0), 1.0)
    s = max(0.0, float(shipping_cost))
    c = max(0.0, float(unit_cost))

    net_price_factor = (1.0 - r) * ((1.0 / (1.0 + v)) - comm)
    if net_price_factor <= 1e-9:
        return None
    fixed_per_order = (1.0 - r) * c + s * (1.0 + r)
    return fixed_per_order / net_price_factor


def optimize_revenue(
    df: pd.DataFrame,
    product: str,
    cost_margin: float = 0.65,
    custom_cost: Optional[float] = None,
    commission_rate: float = 0.0,
    shipping_cost: float = 0.0,
    return_rate: float = 0.0,
    vat_rate: float = 0.0,
    cost_assumed: Optional[bool] = None,
    dataset_months: Optional[int] = None,
) -> dict:
    """
    Computes both Revenue-Maximizing and Net-Profit-Maximizing optimal prices.

    Parameters
    ----------
    df : pd.DataFrame
        Cleaned transaction dataframe.
    product : str
        Product description.
    cost_margin : float
        Assumed cost as a fraction of current average price (default 0.65 -> 35% gross margin).
    custom_cost : float, optional
        Explicit unit cost if provided by user.
    commission_rate : float
        Marketplace commission fraction (e.g. 0.18 for 18%).
    shipping_cost : float
        Shipping & packaging cost per shipped order.
    return_rate : float
        Expected return fraction (e.g. 0.05 for 5%).
    vat_rate : float
        VAT / KDV fraction included in selling price (e.g. 0.20 for 20%).
    cost_assumed : bool, optional
        Explicit override indicating whether cost is assumed.
    """
    sub = df[df["Description"] == product].copy()
    if len(sub) < 5 or sub["UnitPrice"].nunique() < 2:
        return {"error": "Fiyat optimizasyonu için yetersiz işlem veya fiyat çeşitliliği (en az 5 kayıt ve 2 farklı fiyat gerekir)."}

    current_avg_price = float(sub["UnitPrice"].mean())
    current_avg_qty = float(sub["Quantity"].mean())

    comm = min(max(float(commission_rate), 0.0), 0.95)
    ship = max(0.0, float(shipping_cost))
    ret = min(max(float(return_rate), 0.0), 0.90)
    vat = min(max(float(vat_rate), 0.0), 1.0)
    margin_ratio = min(max(float(cost_margin), 0.01), 0.99)

    if custom_cost is not None and custom_cost > 0:
        unit_cost = float(custom_cost)
        cost_source = "user_input"
        cost_is_assumed = False if cost_assumed is None else bool(cost_assumed)
    elif "UnitCost" in sub.columns and sub["UnitCost"].dropna().gt(0).any():
        unit_cost = float(sub["UnitCost"].dropna()[sub["UnitCost"].dropna() > 0].median())
        cost_source = "dataset_column"
        cost_is_assumed = False if cost_assumed is None else bool(cost_assumed)
    else:
        unit_cost = current_avg_price * margin_ratio
        cost_source = "assumed_margin"
        cost_is_assumed = True if cost_assumed is None else bool(cost_assumed)

    break_even = compute_break_even_price(
        unit_cost=unit_cost,
        commission_rate=comm,
        shipping_cost=ship,
        return_rate=ret,
        vat_rate=vat,
    )

    p_min = max(0.05, float(sub["UnitPrice"].quantile(0.02)))
    p_max = float(sub["UnitPrice"].quantile(0.98)) * 2.0

    # 1. Fit Log-Quadratic Model
    quad_res = fit_log_quadratic_demand(sub)
    log_linear_slope, log_linear_intercept = None, None

    try:
        lp_all = np.log(sub["UnitPrice"].clip(lower=0.01))
        lq_all = np.log(sub["Quantity"].clip(lower=0.01))
        m = np.isfinite(lp_all) & np.isfinite(lq_all)
        if m.sum() >= 3:
            s, i, _r, _p_val, _se = stats.linregress(lp_all[m], lq_all[m])
            log_linear_slope = float(s)
            log_linear_intercept = float(i)
    except Exception:
        pass

    has_interior_peak = False
    revenue_optimal_price = current_avg_price
    model_type = "Log-Kuadratik Dinamik Esneklik"

    if quad_res is not None:
        b0, b1, b2, _quad_r2 = quad_res
        if b2 < 0:
            ln_p_star = -(1.0 + b1) / (2.0 * b2)
            p_star = np.exp(ln_p_star)
            if p_min <= p_star <= p_max:
                revenue_optimal_price = float(p_star)
                has_interior_peak = True

    def demand_est(p: float) -> float:
        if quad_res is not None and quad_res[2] < 0:
            b0_q, b1_q, b2_q, _ = quad_res
            lp = np.log(max(p, 0.01))
            return float(np.exp(b0_q + b1_q * lp + b2_q * (lp ** 2)))
        elif log_linear_slope is not None and log_linear_intercept is not None:
            return float(np.exp(log_linear_intercept) * (max(p, 0.01) ** log_linear_slope))
        return current_avg_qty

    def neg_profit(p: float) -> float:
        q = demand_est(p)
        if not np.isfinite(q) or q <= 0:
            return 1e12
        u_pi = compute_unit_profit(p, unit_cost, comm, ship, ret, vat)
        return -(u_pi * q)

    if break_even is not None:
        search_lo = max(p_min * 0.5, break_even * 1.02)
        search_hi = max(p_max, break_even * 2.5, unit_cost * 3.0)
        if search_lo >= search_hi:
            search_hi = search_lo * 2.0
        profit_search = minimize_scalar(
            neg_profit,
            bounds=(search_lo, search_hi),
            method="bounded",
        )
        profit_optimal_price = float(profit_search.x) if profit_search.success else break_even * 1.25
    else:
        # Fee + VAT >= 100%, profit is always negative; pick highest price bound to report minimum loss
        profit_optimal_price = p_max

    if not has_interior_peak:
        model_type = f"Lerner Net Kâr Kuralı (Birim Maliyet = {unit_cost:.2f})"
        revenue_optimal_price = profit_optimal_price

    # Baseline vs Optimized comparisons (do NOT clamp losses to 0.0!)
    base_qty = demand_est(current_avg_price)
    base_rev = current_avg_price * base_qty
    base_unit_pi = compute_unit_profit(current_avg_price, unit_cost, comm, ship, ret, vat)
    base_profit = base_unit_pi * base_qty

    opt_qty = demand_est(revenue_optimal_price)
    opt_rev = revenue_optimal_price * opt_qty
    opt_unit_pi = compute_unit_profit(revenue_optimal_price, unit_cost, comm, ship, ret, vat)
    opt_profit = opt_unit_pi * opt_qty

    profit_opt_qty = demand_est(profit_optimal_price)
    profit_opt_rev = profit_optimal_price * profit_opt_qty
    profit_opt_unit_pi = compute_unit_profit(profit_optimal_price, unit_cost, comm, ship, ret, vat)
    profit_opt_profit = profit_opt_unit_pi * profit_opt_qty

    rev_boost = round(((opt_rev - base_rev) / base_rev * 100), 2) if base_rev > 0 else 0.0
    profit_boost = (
        round(((opt_profit - base_profit) / base_profit * 100), 2)
        if base_profit > 0
        else None
    )
    profit_opt_boost = (
        round(((profit_opt_profit - base_profit) / base_profit * 100), 2)
        if base_profit > 0
        else None
    )
    profit_recovered_from_loss = bool(base_profit <= 0 and profit_opt_profit > 0)
    loss_warning = bool(
        base_unit_pi <= 0
        or opt_unit_pi <= 0
        or profit_opt_unit_pi <= 0
        or break_even is None
    )

    # Curve points for interactive Plotly visualization (extend upper bound if break-even is high)
    curve_max = max(p_max, profit_optimal_price * 1.15)
    prices_grid = np.linspace(p_min, curve_max, 100)
    curve_data = []
    for p in prices_grid:
        q = demand_est(float(p))
        r = float(p) * q
        pi = compute_unit_profit(float(p), unit_cost, comm, ship, ret, vat) * q
        curve_data.append({
            "price": round(float(p), 2),
            "demand": round(float(q), 1),
            "revenue": round(float(r), 2),
            "profit": round(float(pi), 2),
        })

    diag = estimate_product_elasticity(df, product)
    reliability_badge = diag["reliability_badge"] if diag else "unreliable"
    reliability_text = diag["reliability"] if diag else "Yetersiz Veri / Güvenilir Değil"

    min_observed_price = float(sub["UnitPrice"].min())
    max_observed_price = float(sub["UnitPrice"].max())
    total_units_sold = int(sub["Quantity"].sum())
    total_product_revenue = float((sub["UnitPrice"] * sub["Quantity"]).sum())
    observation_count = int(len(sub))

    use_profit_target = (not cost_is_assumed) or comm > 0 or ship > 0 or ret > 0 or vat > 0
    recommended_price = profit_optimal_price if use_profit_target else revenue_optimal_price
    if not use_profit_target and not has_interior_peak:
        # When optimizing revenue without explicit costs and no concave interior peak exists,
        # avoid applying a profit-markup price that lowers total sales revenue.
        grid_best = max(curve_data, key=lambda d: d["revenue"]) if curve_data else None
        if grid_best and p_min <= grid_best["price"] <= float(sub["UnitPrice"].max()) * 1.15:
            recommended_price = grid_best["price"]
        else:
            recommended_price = current_avg_price

    rec_qty = demand_est(recommended_price)
    rec_expected_rev = recommended_price * rec_qty
    rec_expected_profit = compute_unit_profit(recommended_price, unit_cost, comm, ship, ret, vat) * rec_qty

    # Guard: never recommend an action that worsens the target objective
    if use_profit_target and rec_expected_profit <= base_profit:
        recommended_price = current_avg_price
        rec_qty = base_qty
        rec_expected_rev = base_rev
        rec_expected_profit = base_profit
    elif (not use_profit_target) and rec_expected_rev <= base_rev:
        recommended_price = current_avg_price
        rec_qty = base_qty
        rec_expected_rev = base_rev
        rec_expected_profit = base_profit

    # Compute suitable price range around the target optimum
    metric_key = "profit" if use_profit_target else "revenue"
    best_pt = max(curve_data, key=lambda d: d[metric_key]) if curve_data else None
    if best_pt and best_pt[metric_key] > 0:
        threshold = best_pt[metric_key] * 0.96
        near_pts = [d["price"] for d in curve_data if d[metric_key] >= threshold and d["profit"] > 0]
        if near_pts:
            range_lo = min(near_pts)
            range_hi = max(near_pts)
        else:
            range_lo = recommended_price * 0.95
            range_hi = recommended_price * 1.05
    else:
        range_lo = recommended_price * 0.95
        range_hi = recommended_price * 1.05

    if break_even is not None:
        range_lo = max(range_lo, break_even * 1.01)
        range_hi = max(range_hi, range_lo * 1.04)

    if (range_hi - range_lo) < max(0.5, recommended_price * 0.03):
        range_lo = max(break_even * 1.01 if break_even is not None else 0.05, recommended_price * 0.96)
        range_hi = max(range_lo * 1.04, recommended_price * 1.04)

    pct_diff = ((recommended_price - current_avg_price) / current_avg_price * 100.0) if current_avg_price > 0 else 0.0
    if reliability_badge != "reliable":
        recommended_action = "hold"
        recommended_price = current_avg_price
        rec_expected_rev = base_rev
        rec_expected_profit = base_profit
        action_reason = "Mevcut veri dağılımı fiyat değişikliği için yeterli değil; mevcut fiyatın korunması önerilir."
        q25 = float(sub["UnitPrice"].quantile(0.25))
        q75 = float(sub["UnitPrice"].quantile(0.75))
        range_lo, range_hi = min(q25, current_avg_price * 0.95), max(q75, current_avg_price * 1.05)
    elif pct_diff > 3.5:
        recommended_action = "increase"
        action_reason = "Talep yapısı fiyat artışını destekliyor; hedeflenen aralıkta aylık ciro artışı beklenir."
    elif pct_diff < -3.5:
        recommended_action = "decrease"
        action_reason = "Fiyat indirimi ile satış adedi ve aylık ciro artış potansiyeli bulunuyor."
    else:
        recommended_action = "hold"
        action_reason = "Mevcut fiyat zaten maksimum satış ve ciro aralığında."

    # Monthly revenue calculations (ay bazında şu anki ciro vs hedeflenen ciro)
    if dataset_months and dataset_months > 0:
        n_months = int(dataset_months)
    elif "YearMonth" in sub.columns and sub["YearMonth"].nunique() > 0:
        n_months = int(sub["YearMonth"].nunique())
    else:
        n_months = 1

    rev_multiplier = (
        (rec_expected_rev / base_rev)
        if (recommended_action != "hold" and base_rev > 0 and rec_expected_rev > 0)
        else 1.0
    )
    current_monthly_revenue = total_product_revenue / n_months
    target_monthly_revenue = current_monthly_revenue * rev_multiplier

    monthly_breakdown = []
    if "YearMonth" in sub.columns:
        sub_rev_col = sub["Revenue"] if "Revenue" in sub.columns else (sub["UnitPrice"] * sub["Quantity"])
        m_grp = (
            sub.assign(_rev=sub_rev_col)
            .groupby("YearMonth")["_rev"]
            .sum()
            .sort_index()
        )
        for ym, m_rev in m_grp.items():
            cur_m = float(m_rev)
            monthly_breakdown.append({
                "month": str(ym),
                "current_revenue": round(cur_m, 2),
                "target_revenue": round(cur_m * rev_multiplier, 2),
            })

    cost_note = (
        "Maliyet varsayımı kullanıldı — gerçek kâr için birim maliyet, komisyon, kargo, iade ve KDV girin."
        if cost_is_assumed
        else "Gerçek birim maliyet ve kesinti parametreleri ile hesaplandı."
    )
    if has_interior_peak:
        methodology_note = f"Log-Kuadratik içbükey ciro zirvesi + Net Kâr analizi ({cost_note})"
    else:
        methodology_note = f"Lerner Net Kâr optimizasyonu (c={unit_cost:.2f}) ({cost_note})"

    return {
        "product": product,
        "optimal_price": round(revenue_optimal_price, 2),
        "profit_optimal_price": round(profit_optimal_price, 2),
        "recommended_price": round(recommended_price, 2),
        "recommended_action": recommended_action,
        "action_reason": action_reason,
        "price_change_pct": round(pct_diff, 1),
        "current_avg_price": round(current_avg_price, 2),
        "min_observed_price": round(min_observed_price, 2),
        "max_observed_price": round(max_observed_price, 2),
        "optimal_price_range": {
            "min": round(float(range_lo), 2),
            "max": round(float(range_hi), 2),
        },
        "total_units_sold": total_units_sold,
        "total_product_revenue": round(total_product_revenue, 2),
        "current_monthly_revenue": round(current_monthly_revenue, 2),
        "target_monthly_revenue": round(target_monthly_revenue, 2),
        "revenue_multiplier": round(rev_multiplier, 4),
        "dataset_months": n_months,
        "monthly_breakdown": monthly_breakdown,
        "observation_count": observation_count,
        "unit_cost": round(unit_cost, 2),
        "break_even_price": round(break_even, 2) if break_even is not None else None,
        "cost_is_assumed": cost_is_assumed,
        "cost_source": cost_source,
        "loss_warning": loss_warning,
        "profit_recovered_from_loss": profit_recovered_from_loss,
        "current_unit_profit": round(base_unit_pi, 2),
        "optimal_unit_profit": round(opt_unit_pi, 2),
        "profit_optimal_unit_profit": round(profit_opt_unit_pi, 2),
        "has_interior_peak": has_interior_peak,
        "model_type": model_type,
        "revenue_increase_pct": rev_boost,
        "profit_increase_pct": profit_boost,
        "profit_optimal_increase_pct": profit_opt_boost,
        "expected_revenue": round(opt_rev, 2),
        "expected_profit": round(opt_profit, 2),
        "profit_optimal_expected_revenue": round(profit_opt_rev, 2),
        "profit_optimal_expected_profit": round(profit_opt_profit, 2),
        "baseline_revenue": round(base_rev, 2),
        "baseline_profit": round(base_profit, 2),
        "reliability_badge": reliability_badge,
        "reliability": reliability_text,
        "cost_breakdown": {
            "unit_cost": round(unit_cost, 2),
            "commission_rate": round(comm, 4),
            "shipping_cost": round(ship, 2),
            "return_rate": round(ret, 4),
            "vat_rate": round(vat, 4),
            "commission_at_profit_opt": round(profit_optimal_price * comm, 2),
            "vat_at_profit_opt": round(profit_optimal_price - (profit_optimal_price / (1.0 + vat)), 2),
        },
        "curve_data": curve_data,
        "methodology_note": methodology_note,
    }


def simulate_price(
    df: pd.DataFrame,
    product: str,
    target_price: float,
    unit_cost: Optional[float] = None,
    cost_margin: float = 0.65,
    commission_rate: float = 0.0,
    shipping_cost: float = 0.0,
    return_rate: float = 0.0,
    vat_rate: float = 0.0,
) -> dict:
    """Simulate revenue and net profit (after fees, shipping, returns, and VAT) for a target price."""
    opt_result = optimize_revenue(
        df,
        product,
        cost_margin=cost_margin,
        custom_cost=unit_cost,
        commission_rate=commission_rate,
        shipping_cost=shipping_cost,
        return_rate=return_rate,
        vat_rate=vat_rate,
    )
    if "error" in opt_result:
        return opt_result

    curve = opt_result["curve_data"]
    if not curve:
        return {"error": "Talep eğrisi hesaplanamadı."}

    prices = [c["price"] for c in curve]
    demands = [c["demand"] for c in curve]
    target_p = float(target_price)

    est_qty = float(np.interp(target_p, prices, demands))
    est_rev = target_p * est_qty
    cost = opt_result["unit_cost"]

    unit_pi = compute_unit_profit(
        target_p,
        unit_cost=cost,
        commission_rate=commission_rate,
        shipping_cost=shipping_cost,
        return_rate=return_rate,
        vat_rate=vat_rate,
    )
    est_profit = unit_pi * est_qty

    max_rev = opt_result["expected_revenue"]
    vs_opt_pct = round(((est_rev - max_rev) / max_rev * 100), 2) if max_rev > 0 else 0.0

    return {
        "product": product,
        "simulated_price": round(target_p, 2),
        "estimated_quantity": round(est_qty, 1),
        "estimated_revenue": round(est_rev, 2),
        "estimated_profit": round(est_profit, 2),
        "estimated_unit_profit": round(unit_pi, 2),
        "break_even_price": opt_result["break_even_price"],
        "loss_warning": bool(unit_pi <= 0),
        "cost_is_assumed": opt_result["cost_is_assumed"],
        "optimal_price": opt_result["optimal_price"],
        "profit_optimal_price": opt_result["profit_optimal_price"],
        "vs_optimal_pct": vs_opt_pct,
    }
