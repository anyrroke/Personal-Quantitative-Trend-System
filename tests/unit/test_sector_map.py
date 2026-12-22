"""sector-map-v1: SEC SIC code -> collected sector ETF (TEST DATA)."""

from pqp.core.sectors import sector_etf


def test_watch_list_stocks_map_to_collected_funds() -> None:
    # SIC codes as SEC EDGAR files them (MU, AAPL, MSFT/GOOGL/META, AMZN, TSLA, MRNA, BRK.B, WDC)
    assert sector_etf("3674") == "SMH"
    assert (
        sector_etf("3571") == "XLK" and sector_etf("7372") == "XLK" and sector_etf("7370") == "XLK"
    )
    assert sector_etf("5961") == "XLY" and sector_etf("3711") == "XLY"
    assert (
        sector_etf("2836") == "XLV" and sector_etf("6331") == "XLF" and sector_etf("3572") == "XLK"
    )


def test_unknown_codes_give_no_benchmark() -> None:
    assert sector_etf(None) is None and sector_etf("abc") is None
    assert sector_etf("0100") is None  # agriculture: no collected fund -> None, never a guess
