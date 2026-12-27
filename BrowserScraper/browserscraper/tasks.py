from minerworkers import app

from ._market_valuation_scraper import MarketValuationScraper


@app.task
def update_market_pe_task() -> bool:
    """
    Hourly: update the US index P/E ratios from Gurufocus. HSI is only re-derived from stored anchors
    here; the HK daily chain (update_hk_market_pe_task) reads every Gurufocus HSI page once a day.
    """
    scraper = MarketValuationScraper.get_instance()
    return scraper.update_idx_pe_to_latest('spx') & scraper.update_idx_pe_to_latest('qqq') & scraper.refresh_hsi_pe() & scraper.update_idx_pe_to_latest('ndx')


@app.task
def resync_us_market_pe_task() -> bool:
    """
    Weekly: correct older US index P/E ratios that Gurufocus has recalculated since they were stored.
    """
    scraper = MarketValuationScraper.get_instance()
    return scraper.resync_us_pe('spx') & scraper.resync_us_pe('qqq', 'ndx')


@app.task
def update_hk_market_pe_task() -> bool:
    """
    HK daily chain: read every Gurufocus HSI page (new and revised monthly values) and re-derive.
    """
    scraper = MarketValuationScraper.get_instance()
    return scraper.update_idx_pe_to_latest('hsi')
