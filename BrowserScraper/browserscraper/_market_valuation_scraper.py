# File: scrape_final_robust_fixed.py

import time
from datetime import datetime, timedelta
from typing import Iterator, Literal

import pandas as pd
from dataminer import MarketDataShovel, TradeCalendarShovel
from dataminer.models import MarketPe
from detonator import SingletonParent, ensure_db_connection, get_logger
from pandas import DataFrame
from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

from ._hsi_pe import parse_pe_table, recompute_hsi_derived, store_hsi_anchors

_logger = get_logger("MarketValuationScraper")


class MarketValuationScraper(SingletonParent):
    """
    Scrape market valuation data from Gurufocus.
    For hsi Gurufocus publishes one PE a month; every value is stored as an anchor and the other
    HK trading days are derived from it (see _hsi_pe).
    """
    IDX_URL_MAP = {
        'spx': "https://www.gurufocus.com/economic_indicators/57/sp-500-pe-ratio",
        'qqq': "https://www.gurufocus.com/economic_indicators/6778/nasdaq-100-pe-ratio",
        'ndx': "https://www.gurufocus.com/economic_indicators/6778/nasdaq-100-pe-ratio",
        'hsi': "https://www.gurufocus.com/economic_indicators/5732/pe-ratio-ttm-for-the-hang-seng-index"
    }

    IDX_COUNTRY_MAP = {
        'spx': ('us', 'XNYS'),
        'qqq': ('us', 'XNYS'),
        'ndx': ('us', 'XNYS'),
        'hsi': ('hk', 'XHKG')
    }

    # Gurufocus corrects a value for some days after first publishing it
    REVISION_WINDOW = timedelta(days=14)

    # It also recalculates many months at once, sometimes years back: see resync_us_pe (14 days a page)
    RESYNC_MIN_PAGES = 40
    RESYNC_QUIET_PAGES = 6

    def __init__(self):
        super().__init__()
        self._tcs = TradeCalendarShovel.get_instance()
        self._mds = MarketDataShovel.get_instance()

    def _handle_popups(self, driver, wait):
        """
        Checks for and closes the login/subscription pop-up dialog.
        This function is non-blocking and will not fail if the pop-up is not present.
        """
        try:
            # This is the specific locator for the pop-up's close button
            dialog_close_locator = (
                By.CSS_SELECTOR, 'div.el-dialog__wrapper button.el-dialog__headerbtn')
            # Use a short wait time to quickly check for the pop-up
            short_wait = WebDriverWait(driver, 2)
            close_button = short_wait.until(
                EC.element_to_be_clickable(dialog_close_locator))
            close_button.click()
            time.sleep(1)  # Give a moment for the dialog to disappear
        except TimeoutException:
            pass
        except Exception as e:
            _logger.warning(
                f"An error occurred while trying to close the pop-up: {e}")

    def _iter_pe_pages(self, idx: Literal['spx', 'qqq', 'ndx', 'hsi'] = 'spx') -> Iterator[DataFrame]:
        """
        Yields each page of the Gurufocus PE table, newest first. The browser closes when the
        pages run out, on error (re-raised) or when the consumer stops iterating.
        """
        # target_url = "https://www.gurufocus.com/economic_indicators/57/sp-500-pe-ratio"
        _logger.info("Starting scrape for index: %s", idx)
        target_url = None
        if idx not in MarketValuationScraper.IDX_URL_MAP:
            raise ValueError(
                f"Invalid index {idx}. Use {MarketValuationScraper.IDX_URL_MAP.keys()}.")
        else:
            target_url = self.IDX_URL_MAP[idx]

        table_locator = (By.ID, "non-sticky-table")
        next_button_locator = (By.CSS_SELECTOR, "button.btn-next")
        # This locator will be used to detect when a page is loading new data
        loading_mask_locator = (By.CSS_SELECTOR, "div.el-loading-mask")

        options = webdriver.ChromeOptions()
        # Running in headed mode is often more stable for complex sites like this
        # options.add_argument("--headless")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--incognito")
        options.add_experimental_option('excludeSwitches', ['enable-logging'])

        driver = None
        try:
            service = ChromeService(ChromeDriverManager().install())
            driver = webdriver.Chrome(service=service, options=options)
            wait = WebDriverWait(driver, 20)  # A reasonable default wait time
            driver.get(target_url)
            # Initial check for any pop-ups on page load
            self._handle_popups(driver, wait)
            table_element = wait.until(
                EC.visibility_of_element_located(table_locator))
            header_elements = table_element.find_elements(
                By.XPATH, ".//thead//th")
            header = [h.text.strip()
                      for h in header_elements if h.text.strip()]
            page_number = 1

            while True:
                _logger.debug("Starting scrape for page %d.", page_number)
                all_rows_data = []
                # This ensures the data on the page is stable and not from the previous page.
                wait.until(EC.invisibility_of_element_located(
                    loading_mask_locator))
                # Wait for at least one row to be present in the table body
                wait.until(EC.presence_of_element_located(
                    (By.XPATH, '//*[@id="non-sticky-table"]//tbody/tr')))
                table_rows = driver.find_elements(
                    By.XPATH, '//*[@id="non-sticky-table"]//tbody/tr')
                for row in table_rows:
                    row_data = [cell.text for cell in row.find_elements(
                        By.TAG_NAME, "td")]
                    if len(row_data) == len(header):
                        all_rows_data.append(row_data)
                    else:
                        pass
                yield pd.DataFrame(all_rows_data, columns=header)

                try:
                    # Before interacting with the 'Next' button, check for and close any pop-ups.
                    self._handle_popups(driver, wait)

                    next_button = driver.find_element(*next_button_locator)
                    if next_button.get_attribute("disabled") == "true":
                        break
                    # USE A JAVASCRIPT CLICK FOR ROBUSTNESS ---
                    # This is less likely to be intercepted than a standard Selenium click.
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block: 'center'});", next_button)
                    time.sleep(0.5)  # A brief pause can help stability
                    driver.execute_script("arguments[0].click();", next_button)
                    page_number += 1
                except NoSuchElementException:
                    _logger.info(
                        "No more 'Next' button found. Assuming end of pages.")
                    break
        finally:
            if driver:
                _logger.info("Closing the browser session.")
                driver.quit()

    def _to_db(self, idx: Literal['spx', 'qqq', 'ndx', 'hsi'] = 'spx', df: DataFrame = None, start_date: str = '', end_date: str = '') -> bool:
        """
        Stores the rows of one Gurufocus page dated within [start_date, end_date] that are new or revised.
        Returns whether the whole page was in range, i.e. whether the next (older) page may be too.
        """
        _logger.info("Saving to database for index: %s:%s %s->%s",
                     idx, df.shape, start_date, end_date)
        if df is None or df.empty:
            _logger.error("DataFrame is empty or None. Exiting.")
            return False
        try:
            rows = parse_pe_table(df)
            rows['trade_date'] = pd.to_datetime(rows['day'], format='%Y%m%d')
            keys = rows['trade_date'].dt.strftime('%Y,%m,%d,%H,%M,%S,%f')
            to_save = rows[(keys >= start_date) & (keys <= end_date)]
            if to_save.empty:
                _logger.warning(
                    "No data to save for the specified date range.")
                return False
            for row in to_save.itertuples():
                self._store_pe(idx, row.trade_date.to_pydatetime(), float(row.pe), float(row.yoy_change))
            return len(to_save) == len(df)
        except Exception as e:
            _logger.error(
                "An error occurred while saving to the database: %s", exc_info=e)
            return False

    @staticmethod
    def _store_pe(idx: str, trade_date: datetime, pe: float, yoy_change: float) -> None:
        query = MarketPe.objects(idx=idx, trade_date=trade_date)
        stored = query.first()
        if stored and (stored.pe, stored.yoy_change) == (pe, yoy_change):
            return
        if stored:
            _logger.info('PE of %s on %s revised: %s -> %s', idx, trade_date.date(), stored.pe, pe)
        query.update_one(upsert=True, set__pe=pe, set__yoy_change=yoy_change,
                         set__source='gurufocus', set__in_series=True)

    @ensure_db_connection
    def update_idx_pe_to_db(self, idx: Literal['spx', 'qqq', 'ndx', 'hsi'] = 'spx', start_date: str = '0000,00,00', end_date: str = '9999,12,31') -> bool:
        """
        Scrapes the PE ratio for a US index and saves the rows within [start_date, end_date].
        """
        try:
            for raw in self._iter_pe_pages(idx):
                if not self._to_db(idx=idx, df=raw, start_date=start_date, end_date=end_date):
                    break
            return True
        except Exception as e:
            _logger.exception("An unexpected error occurred during the scraping process:%s.", e)
            return False

    @ensure_db_connection
    def resync_us_pe(self, *idxs: Literal['spx', 'qqq', 'ndx']) -> bool:
        """
        Corrects old rows of indexes that share one Gurufocus page. Reads RESYNC_MIN_PAGES pages and then on until
        RESYNC_QUIET_PAGES in a row agree with the database. Nothing is written unless the reading completes, and
        the oldest day is written first, so an interrupted run leaves its gap where the next run looks first.
        A yearly change that is not shown does not replace a stored one.
        """
        stored = {(d.idx, d.trade_date): (d.pe, d.yoy_change) for d in MarketPe.objects(idx__in=idxs)}
        revised, pages, quiet, reached = [], 0, 0, datetime.max
        try:
            for raw in self._iter_pe_pages(idxs[0]):
                rows = [(datetime.strptime(row.day, '%Y%m%d'), float(row.pe), float(row.yoy_change), row.yoy_shown)
                        for row in parse_pe_table(raw).itertuples()]
                if not rows or rows[-1][0] >= reached:
                    raise ValueError(f'the page after {reached:%Y-%m-%d} is empty or not older')
                reached = rows[0][0]
                changes = []
                for idx in idxs:
                    for day, pe, yoy_change, shown in rows:
                        old = stored.get((idx, day), (None, 0.0))
                        new = (pe, yoy_change if shown else old[1])
                        if new != old:
                            changes.append((idx, day, *new))
                revised += changes
                pages += 1
                quiet = 0 if changes else quiet + 1
                if pages >= self.RESYNC_MIN_PAGES and quiet >= self.RESYNC_QUIET_PAGES:
                    break
            else:
                if stored and reached > min(day for _, day in stored):
                    raise ValueError(f'the table ended at {reached:%Y-%m-%d}, before the oldest stored day')
        except Exception as e:
            _logger.exception('PE check of %s failed after %s pages, nothing written: %s', idxs, pages, e)
            return False
        for change in sorted(revised, key=lambda c: c[1]):
            self._store_pe(*change)
        _logger.info('PE check of %s: %s pages read, %s rows corrected', idxs, pages, len(revised))
        return pages > 0

    def scrape_hsi_anchors(self) -> list[str]:
        """
        Stores every HSI PE Gurufocus publishes that is new or revised. Reads every page: Gurufocus
        revises old months too. Returns the days written.
        """
        written = []
        for raw in self._iter_pe_pages('hsi'):
            written += store_hsi_anchors(parse_pe_table(raw))
        return written

    def _update_hsi_to_latest(self) -> bool:
        """Daily: read every Gurufocus page, then re-derive from the earliest new or revised anchor."""
        try:
            written = self.scrape_hsi_anchors()
            since = min(written) if written else self._latest_hsi_anchor()
        except Exception as e:
            # anchors stored before the failure are not known here: re-derive every day
            _logger.exception('HSI PE scrape failed; re-deriving every day from stored anchors: %s', e)
            since = None
        recompute_hsi_derived(since)
        return self._hsi_series_complete()

    @ensure_db_connection
    def refresh_hsi_pe(self) -> bool:
        """Hourly: no browser; re-derive the latest month from stored anchors (new closes get values)."""
        recompute_hsi_derived(self._latest_hsi_anchor())
        return self._hsi_series_complete()

    @staticmethod
    def _latest_hsi_anchor() -> str | None:
        latest = MarketPe.objects(idx='hsi', source='gurufocus').order_by('-trade_date').first()
        return latest.trade_date.strftime('%Y%m%d') if latest else None

    def _hsi_series_complete(self) -> bool:
        last_closed = self._tcs.last_closed_trade_date(country='hk', exchange='XHKG')
        latest_shown = MarketPe.series('hsi', datetime(1980, 1, 1), datetime.now()).order_by('-trade_date').first()
        if not last_closed or not latest_shown or latest_shown.trade_date.strftime('%Y%m%d') < last_closed:
            _logger.warning('HSI PE series does not reach %s', last_closed)
            return False
        return True

    @ensure_db_connection
    def update_idx_pe_to_latest(self, idx: Literal['spx', 'qqq', 'ndx', 'hsi'] = 'spx') -> bool:
        """
        Scrapes the latest PE ratio for a given index and saves it to the database.
        """
        _logger.info("Updating latest PE for index: %s", idx)
        if idx == 'hsi':
            return self._update_hsi_to_latest()
        latest_pe = MarketPe.objects(idx=idx).order_by(
            '-trade_date').limit(1).first()
        if latest_pe:
            c, e = self.IDX_COUNTRY_MAP[idx]
            dates = self._tcs.trade_dates_since(country=c, exchange=e,
                                                start_date=latest_pe.trade_date)
            if dates:
                start_date = (latest_pe.trade_date - self.REVISION_WINDOW).strftime('%Y,%m,%d,%H,%M,%S,%f')
            else:
                _logger.info('Already up to date for index: %s @ %s',
                             idx, latest_pe.trade_date)
                return True
        else:
            _logger.info(
                "No existing PE data found for index: %s, and we will try to get all the PEs", idx)
            start_date = '1980,01,01,00,00,00,000000'
        self.update_idx_pe_to_db(
            idx=idx, start_date=start_date, end_date='9999,12,31,00,00,00,000000')
        country, exchange = self.IDX_COUNTRY_MAP[idx]
        last_closed = self._tcs.last_closed_trade_date(country=country, exchange=exchange)
        latest_saved = MarketPe.objects(idx=idx).order_by('-trade_date').limit(1).first()
        if not last_closed or not latest_saved or latest_saved.trade_date.strftime('%Y%m%d') < last_closed:
            _logger.warning('PE source has not published %s for %s', last_closed, idx)
            return False
        return True
