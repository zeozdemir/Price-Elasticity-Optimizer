"""
tests/test_data_loader.py
Tests for Turkish CSV parsing (semicolon delimiter, CP1254/UTF-8-SIG encoding,
comma decimals, dot-separated dates, and Turkish column headers).
"""

from data.data_loader import _clean_dataframe, read_smart_csv


def test_cp1254_semicolon_csv_turkish_characters_and_comma_decimals():
    raw_csv = (
        "Ürün Adı;Birim Fiyatı;Satış Adedi;Sipariş Tarihi;Şehir;Birim Maliyet\n"
        "Çelik Termos 500ml;249,90 TL;12;15.03.2025;İstanbul;140,50\n"
        "Doğal Zeytinyağlı Sabun;1.299,90;4;16.03.2025;İzmir;750,00\n"
        "Öğrenci Sırt Çantası;450,00 TL;8;17.03.2025;Şanlıurfa;250,00\n"
        "Güneş Gözlüğü;599,50;6;18.03.2025;Ağrı;300,00\n"
        "Şarjlı El Feneri;199,90;10;19.03.2025;Muğla;95,00\n"
    ).encode("cp1254")

    raw_df = read_smart_csv(raw_csv)
    cleaned = _clean_dataframe(raw_df)

    assert len(cleaned) == 5
    assert "Çelik Termos 500ml" in cleaned["Description"].values
    assert "Doğal Zeytinyağlı Sabun" in cleaned["Description"].values
    assert "Öğrenci Sırt Çantası" in cleaned["Description"].values
    assert "İstanbul" in cleaned["Country"].values
    assert "Şanlıurfa" in cleaned["Country"].values

    prices = sorted(cleaned["UnitPrice"].tolist())
    assert prices == [199.9, 249.9, 450.0, 599.5, 1299.9]
    assert "UnitCost" in cleaned.columns
    assert sorted(cleaned["UnitCost"].tolist())[0] == 95.0
    assert cleaned["InvoiceDate"].dt.month.unique().tolist() == [3]


def test_utf8_bom_sep_directive_and_lira_symbol():
    raw_csv = (
        "sep=;\n"
        "Ürün;Fiyat;Adet;Tarih\n"
        "Akıllı Lamba;349,90 ₺;5;20.04.2025\n"
        "Akıllı Lamba;399,90 ₺;3;21.04.2025\n"
    ).encode("utf-8-sig")

    raw_df = read_smart_csv(raw_csv)
    cleaned = _clean_dataframe(raw_df)
    assert len(cleaned) == 2
    assert sorted(cleaned["UnitPrice"].tolist()) == [349.9, 399.9]
