"""
tests/test_optimizer.py
Unit tests for economic price & profit optimization, including Turkish
e-commerce fees (commission, shipping, returns, VAT) and loss warnings.
"""

import numpy as np
import pandas as pd
import pytest
from models.optimizer import (
    compute_break_even_price,
    compute_unit_profit,
    optimize_revenue,
    simulate_price,
)


def test_log_quadratic_interior_peak():
    """
    Test that log-quadratic demand finds a true interior peak:
    ln(Q) = 6.0 + 1.0 * ln(P) - 0.8 * (ln(P))^2
    Theoretical revenue peak:
    ln(P*) = -(1 + 1.0) / (2 * -0.8) = 2.0 / 1.6 = 1.25 => P* = exp(1.25) ≈ 3.49
    """
    prices = np.linspace(1.5, 8.0, 50)
    lp = np.log(prices)
    lq = 6.0 + 1.0 * lp - 0.8 * (lp ** 2)
    qty = np.exp(lq)

    df = pd.DataFrame({
        "Description": ["Concave Widget"] * len(prices),
        "UnitPrice": prices,
        "Quantity": qty,
    })

    result = optimize_revenue(df, "Concave Widget")
    assert "error" not in result
    assert result["has_interior_peak"] is True
    assert result["cost_is_assumed"] is True

    theoretical_p = float(np.exp(1.25))
    assert pytest.approx(result["optimal_price"], abs=0.4) == theoretical_p
    assert result["optimal_price"] > 1.5
    assert result["optimal_price"] < 8.0


def test_profit_maximization_lerner_rule():
    """
    Verify profit maximization respects the marginal cost lower bound:
    Optimal profit price must always be strictly greater than unit marginal cost.
    """
    prices = [10.0, 15.0, 20.0, 25.0, 30.0] * 10
    quantities = [100.0, 70.0, 45.0, 30.0, 20.0] * 10

    df = pd.DataFrame({
        "Description": ["Retail Product"] * len(prices),
        "UnitPrice": prices,
        "Quantity": quantities,
    })

    unit_cost = 8.0
    result = optimize_revenue(df, "Retail Product", custom_cost=unit_cost)

    assert "error" not in result
    assert result["cost_is_assumed"] is False
    assert result["profit_optimal_price"] > unit_cost
    assert result["unit_cost"] == unit_cost


def test_price_simulator_interpolation():
    """Simulate price at current and optimal points."""
    prices = [10.0, 20.0, 30.0] * 10
    quantities = [100.0, 50.0, 25.0] * 10

    df = pd.DataFrame({
        "Description": ["Sim Item"] * len(prices),
        "UnitPrice": prices,
        "Quantity": quantities,
    })

    sim = simulate_price(df, "Sim Item", target_price=20.0)
    assert "error" not in sim
    assert sim["simulated_price"] == 20.0
    assert sim["estimated_quantity"] > 0
    assert sim["estimated_revenue"] > 0


def test_ecommerce_fees_vat_shipping_returns_and_loss_detection():
    """
    Verify commission, shipping, return rate, and VAT correctly shift break-even
    and expose negative net profit without clamping losses to zero.
    """
    prices = [100.0, 120.0, 140.0, 160.0, 180.0] * 6
    quantities = [90.0, 70.0, 50.0, 35.0, 22.0] * 6
    df = pd.DataFrame({
        "Description": ["Pazaryeri Ürünü"] * len(prices),
        "UnitPrice": prices,
        "Quantity": quantities,
    })

    # Unit cost 70 TL, 20% commission, 35 TL shipping, 10% returns, 20% VAT
    be = compute_break_even_price(
        unit_cost=70.0,
        commission_rate=0.20,
        shipping_cost=35.0,
        return_rate=0.10,
        vat_rate=0.20,
    )
    assert be is not None
    assert be > 150.0  # Selling at 140 TL must lose money!

    unit_pi_at_140 = compute_unit_profit(
        140.0, unit_cost=70.0, commission_rate=0.20, shipping_cost=35.0, return_rate=0.10, vat_rate=0.20
    )
    assert unit_pi_at_140 < 0

    sim_loss = simulate_price(
        df,
        "Pazaryeri Ürünü",
        target_price=140.0,
        unit_cost=70.0,
        commission_rate=0.20,
        shipping_cost=35.0,
        return_rate=0.10,
        vat_rate=0.20,
    )
    assert sim_loss["loss_warning"] is True
    assert sim_loss["estimated_profit"] < 0
    assert sim_loss["cost_is_assumed"] is False

    opt = optimize_revenue(
        df,
        "Pazaryeri Ürünü",
        custom_cost=70.0,
        commission_rate=0.20,
        shipping_cost=35.0,
        return_rate=0.10,
        vat_rate=0.20,
    )
    assert opt["profit_optimal_price"] > be
