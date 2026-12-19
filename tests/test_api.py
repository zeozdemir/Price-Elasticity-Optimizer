"""
tests/test_api.py
Integration tests for Flask web endpoints, multi-worker persistence,
per-user/session isolation, Turkish CSV parsing, and reliability filtering.
"""

import io
import numpy as np
import pandas as pd
import pytest

import app as app_module
from app import app, _update_state, _workspace_cache


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    state_dir = str(tmp_path / "state")
    monkeypatch.setitem(app.config, "STATE_DIR", state_dir)
    app.config["TESTING"] = True
    _workspace_cache.clear()
    app_module._default_bundle = None
    app_module._default_init_attempted = False
    yield state_dir
    _workspace_cache.clear()
    app_module._default_bundle = None
    app_module._default_init_attempted = False


@pytest.fixture
def client(isolated_state):
    df = pd.DataFrame({
        "InvoiceNo": [1001, 1002, 1003, 1004, 1005, 1006],
        "Description": ["Test Kahve Makinesi"] * 6,
        "Quantity": [10, 8, 6, 4, 3, 2],
        "UnitPrice": [250.0, 300.0, 350.0, 400.0, 450.0, 500.0],
        "Country": ["İstanbul"] * 6,
        "InvoiceDate": pd.to_datetime(["2025-01-01"] * 6),
        "Revenue": [2500.0, 2400.0, 2100.0, 1600.0, 1350.0, 1000.0],
        "YearMonth": ["2025-01"] * 6,
        "Year": [2025] * 6,
        "Month": [1] * 6,
    })
    _update_state(df, dataset_name="Test Fixture Dataset", currency="₺")
    with app.test_client() as client:
        yield client


def test_index_page(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Price Elasticity &amp; Revenue Optimizer" in response.data or b"Price Elasticity & Revenue Optimizer" in response.data


def test_api_summary(client):
    response = client.get("/api/summary")
    assert response.status_code == 200
    data = response.get_json()
    assert "total_revenue" in data
    assert "top_products" in data
    assert data["currency_symbol"] == "₺"


def test_api_elasticity(client):
    response = client.get("/api/elasticity")
    assert response.status_code == 200
    data = response.get_json()
    assert isinstance(data, dict)


def test_api_optimize_missing_product(client):
    response = client.get("/api/optimize")
    assert response.status_code == 400
    data = response.get_json()
    assert "error" in data


def test_api_simulate_valid(client):
    response = client.get("/api/simulate?product=Test%20Kahve%20Makinesi&price=350")
    assert response.status_code == 200
    data = response.get_json()
    assert data["simulated_price"] == 350.0
    assert "estimated_quantity" in data
    assert "estimated_revenue" in data
    assert "estimated_profit" in data


def test_gunicorn_lazy_default_load_without_startup(isolated_state):
    """Verify default Turkish dataset loads even when _startup() was never called (gunicorn mode)."""
    with app.test_client() as c:
        res = c.get("/api/summary")
        assert res.status_code == 200
        data = res.get_json()
        assert data["total_rows"] > 0
        assert data["currency_symbol"] == "₺"


def test_session_isolation_and_multiworker_persistence(isolated_state):
    """Client A's upload is isolated from Client B and survives worker cache clears."""
    csv_a = (
        "Ürün Adı;Birim Fiyat;Adet;Tarih;Şehir\n"
        "Özel Çaydanlık;100,00;20;01.01.2025;Ankara\n"
        "Özel Çaydanlık;120,00;15;02.01.2025;Ankara\n"
        "Özel Çaydanlık;140,00;11;03.01.2025;İzmir\n"
        "Özel Çaydanlık;160,00;8;04.01.2025;İstanbul\n"
        "Özel Çaydanlık;180,00;5;05.01.2025;Bursa\n"
    ).encode("cp1254")

    with app.test_client() as client_a:
        up_res = client_a.post(
            "/api/upload",
            data={"files": (io.BytesIO(csv_a), "satis_tr.csv"), "currency": "₺"},
            content_type="multipart/form-data",
        )
        assert up_res.status_code == 200
        up_json = up_res.get_json()
        assert up_json["success"] is True
        assert "Özel Çaydanlık" in up_json["top_products"]

        # Simulate switching to a different Gunicorn worker by wiping in-memory cache
        _workspace_cache.clear()

        sum_a = client_a.get("/api/summary").get_json()
        assert sum_a["dataset_name"] == "satis_tr.csv"
        assert "Özel Çaydanlık" in sum_a["top_products"]

    # Client B (separate browser session) must NOT see Client A's private upload
    with app.test_client() as client_b:
        sum_b = client_b.get("/api/summary").get_json()
        assert sum_b["dataset_name"] != "satis_tr.csv"
        assert "Özel Çaydanlık" not in sum_b["top_products"]


def test_auth_register_login_and_user_isolation(isolated_state):
    """Registered users get private persistent workspaces isolated from other users."""
    csv_u1 = (
        "Ürün Adı;Fiyat;Miktar;Tarih\n"
        "Gizli Ürün Alpha;50,00;40;10.02.2025\n"
        "Gizli Ürün Alpha;60,00;30;11.02.2025\n"
        "Gizli Ürün Alpha;70,00;22;12.02.2025\n"
        "Gizli Ürün Alpha;80,00;16;13.02.2025\n"
        "Gizli Ürün Alpha;90,00;11;14.02.2025\n"
    ).encode("utf-8")

    with app.test_client() as c1:
        r1 = c1.post("/api/auth/register", json={"name": "Satıcı 1", "email": "s1@test.com", "password": "password123"})
        assert r1.status_code == 201

        up = c1.post(
            "/api/upload",
            data={"files": (io.BytesIO(csv_u1), "u1.csv"), "currency": "₺"},
            content_type="multipart/form-data",
        )
        assert up.status_code == 200
        assert "Gizli Ürün Alpha" in c1.get("/api/summary").get_json()["top_products"]

    with app.test_client() as c2:
        r2 = c2.post("/api/auth/register", json={"name": "Satıcı 2", "email": "s2@test.com", "password": "password123"})
        assert r2.status_code == 201

        sum_u2 = c2.get("/api/summary").get_json()
        assert "Gizli Ürün Alpha" not in sum_u2["top_products"]

    with app.test_client() as c1_again:
        login_res = c1_again.post("/api/auth/login", json={"email": "s1@test.com", "password": "password123"})
        assert login_res.status_code == 200
        assert "Gizli Ürün Alpha" in c1_again.get("/api/summary").get_json()["top_products"]

        c1_again.post("/api/auth/logout")
        sum_after_logout = c1_again.get("/api/summary").get_json()
        assert "Gizli Ürün Alpha" not in sum_after_logout["top_products"]


def test_headline_boost_filters_out_unreliable_models(isolated_state):
    """Unreliable products must not inflate headline best_revenue_boost_pct."""
    # Product 1: unreliable upward-sloping / noisy data
    noisy_prices = [100.0, 120.0, 140.0, 160.0] * 3
    noisy_qty = [10, 12, 15, 20] * 3
    # Product 2: strictly reliable concave demand
    p2_prices = np.linspace(100.0, 200.0, 12)
    p2_qty = np.round(np.exp(10.0 - 1.2 * np.log(p2_prices))).astype(int)

    df = pd.DataFrame({
        "InvoiceNo": list(range(len(noisy_prices) + len(p2_prices))),
        "Description": ["Gürültülü Ürün"] * len(noisy_prices) + ["Güvenilir Ürün"] * len(p2_prices),
        "Quantity": list(noisy_qty) + list(p2_qty),
        "UnitPrice": noisy_prices + list(p2_prices),
        "Country": ["İstanbul"] * (len(noisy_prices) + len(p2_prices)),
        "InvoiceDate": pd.to_datetime(["2025-03-01"] * (len(noisy_prices) + len(p2_prices))),
    })
    df["Revenue"] = df["UnitPrice"] * df["Quantity"]
    df["Year"] = 2025
    df["Month"] = 3
    df["YearMonth"] = "2025-03"

    bundle = _update_state(df, dataset_name="Reliability Check", currency="₺")
    assert bundle["summary"]["best_boost_product"] != "Gürültülü Ürün"


def test_api_recommendations_buckets_and_price_ranges(isolated_state):
    """Verify /api/recommendations groups products into hold/decrease/increase with min/max/range and monthly revenue."""
    with app.test_client() as c:
        res = c.get("/api/recommendations")
        assert res.status_code == 200
        data = res.get_json()
        assert set(data["groups"].keys()) == {"hold", "decrease", "increase"}
        assert data["counts"]["hold"] > 0
        assert data["counts"]["decrease"] > 0
        assert data["counts"]["increase"] > 0

        assert data["dataset_months"] == 12
        assert data["current_monthly_revenue"] > 0
        assert data["target_monthly_revenue"] >= data["current_monthly_revenue"]
        assert len(data["monthly_breakdown"]) == 12

        sample_item = data["groups"]["increase"][0]
        assert sample_item["min_observed_price"] <= sample_item["current_avg_price"] <= sample_item["max_observed_price"]
        assert sample_item["current_monthly_revenue"] > 0
        assert sample_item["target_monthly_revenue"] >= sample_item["current_monthly_revenue"]
        rng = sample_item["optimal_price_range"]
        assert rng["min"] < rng["max"]

