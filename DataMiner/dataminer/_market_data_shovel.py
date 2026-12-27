from datetime import datetime, timedelta, timezone
from functools import reduce
from io import StringIO
from typing import Dict, List, Literal, NamedTuple, Optional, Union

import numpy as np
import pandas as pd
import pytz
import requests
from detonator import (SingletonParent, add_minus_to_YYYYmmdd,
                       datetime_from_str, df_2_mongo, get_logger,
                       make_db_connection, mongo_2_df,
                       resample_ohlcv, sleep, tomorrow_of)
from detonator.types import DailyInterval, IntradayInterval
from pandas import DataFrame
from pymongo import UpdateOne
from yfinance import Ticker as YTicker
from yfinance import Tickers
from yfinance import download as yf_download

from ._bar_closure import drop_incomplete_source_bars, drop_unclosed_bars
from ._ishares_scraper import IsharesScraper
from ._trade_cal import TradeCalendarShovel
from .models import (Bar, IndexTickers, Ticker, TickerDailyInfo,
                     regulate_ticker_daily_info)
from .utils import TickerRegulator

_logger = get_logger('MarketDataShovel')


def unadjusted_splits(frame: DataFrame) -> list:
    """(day, ratio) of split bars whose stored history before them was never adjusted.

    ``frame``: one ticker's daily bars ordered by date, with ``close`` and ``stock_splits``. A split of ratio k left
    unadjusted shows a close-to-close move of about 1/k on its day: the move is nearer 1/k than 1 (in log terms).
    Ratios within 20% of 1 (Yahoo also flags some spin-offs as small fractional splits) are ignored.
    """
    close = frame['close'].to_numpy(float)
    k = frame['stock_splits'].fillna(0).to_numpy(float)
    out = []
    for t in np.flatnonzero(k > 0):
        if t == 0 or abs(np.log(k[t])) < np.log(1.2) or not close[t - 1] > 0:
            continue
        if abs(np.log(close[t] / close[t - 1] * k[t])) < 0.5 * abs(np.log(k[t])):
            out.append((frame.index[t], float(k[t])))
    return out


class SettledBars(NamedTuple):
    """Outcome of one settling run: bars rewritten, and the tickers whose close changed or could not be checked."""
    corrected: int
    reclosed: List[str]
    unresolved: List[str]


class MarketDataShovel(SingletonParent):
    """
    A class to fetch and manage market bars, including index tickers and ticker information.
    """

    TICKER_EXCHANGE_MAP = {
        '^HSI': ('hk', 'XHKG', pytz.timezone('Asia/Hong_Kong')),
        '^SPX': ('us', 'XNYS', pytz.timezone('America/New_York')),
        '^NDX': ('us', 'XNYS', pytz.timezone('America/New_York')),
        '^RUT': ('us', 'XNYS', pytz.timezone('America/New_York')),
    }

    def __init__(self):
        self._last_yahoo_fetch_time = datetime.now()
        self._ishares_shovel: IsharesScraper = IsharesScraper.get_instance()
        self._ticker_regulator: TickerRegulator = TickerRegulator.get_instance()
        self._tcs: TradeCalendarShovel = TradeCalendarShovel.get_instance()

    def _country_exchange_of(self, ticker: str) -> tuple[str, str, pytz.timezone]:
        if ticker in self.TICKER_EXCHANGE_MAP:
            return self.TICKER_EXCHANGE_MAP[ticker]
        else:
            return ('us', 'XNYS', pytz.timezone('America/New_York'))

    def _fetch_idx_tickers_from_slickcharts(self, idx: Literal['spx', 'ndx'] = 'spx') -> pd.DataFrame:
        # sourcery skip: extract-method, remove-unnecessary-else
        url_dict = {
            'spx': 'https://www.slickcharts.com/sp500',
            'ndx': 'https://www.slickcharts.com/nasdaq100'
        }
        url = url_dict[idx]
        headers = {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'

        }
        try:
            resp = requests.get(url, headers=headers, timeout=10)
            if datas := pd.read_html(StringIO(resp.text)):
                data = datas[0]
                data.sort_values(by=['Symbol'], ascending=True,
                                 inplace=True, ignore_index=True)
                data = data[['Company', 'Symbol']]
                data.rename({'Symbol': 'ticker', 'Company': 'name'},
                            axis='columns', inplace=True)
                data['ticker'] = data['ticker'].str.replace(
                    '.', '-', regex=False)
                _logger.debug(f'{idx} tickers: %s', data)
                return data
            else:
                _logger.error('Failed to get bars from %s', url)
                return DataFrame()
        except Exception as e:
            _logger.error('Failed to get bars from %s', url, exc_info=e)
            return DataFrame()

    def _fetch_tickers_by_idx(self, index_name: Literal['spx', 'ndx', 'iwd', 'iwf', 'iwm'] = 'spx') -> pd.DataFrame:
        """
        fetch component tickers by index name
        spx: IVV holdings as a proxy for the S&P 500 Index
        iwd: iShares Russell 1000 Value ETF
        iwf: iShares Russell 1000 Growth ETF
        iwm: iShares Russell 2000 ETF
        """
        if index_name == 'ndx':
            return self._fetch_idx_tickers_from_slickcharts(idx=index_name)
        elif index_name in ['spx', 'iwd', 'iwf', 'iwm']:
            _logger.info('Fetching %s tickers from ishares_shovel', index_name)
            return self._ishares_shovel.fetch_tickers_by_idx(index_name=index_name)
        _logger.warning(
            'Unknown index: %s, returning empty DataFrame', index_name)
        return DataFrame()

    def update_tickers_by_idx(self, idx: Literal['spx', 'ndx', 'iwd', 'iwf', 'iwm'] = 'spx') -> bool:
        make_db_connection()
        if self._is_index_tickers_latest(idx):
            _logger.info(f'{idx} index already latest, skip updating')
            return True
        tickers = self._fetch_tickers_by_idx(index_name=idx)
        if tickers.empty:
            _logger.error('Got Empty tickers for spx')
            return False

        def _accumulte(l: list, i) -> list:
            i = self._ticker_regulator.validate_ticker(i)
            if i:
                l.append(i.replace('-', '.'))
            return l

        ticker_list = reduce(lambda x, y: _accumulte(
            x, y), tickers['ticker'].values, [])
        _logger.info('%s ticker list:\n%s', idx, ticker_list)
        as_of_date = (tickers.attrs.get('as_of_date') if idx != 'ndx'
                      else self._tcs.last_closed_us_trade_date())
        if not as_of_date:
            _logger.error('No holdings date for %s', idx)
            return False
        _logger.debug('as_of_date:%s', as_of_date)
        if local_latest_tickers := self.get_latest_index_tickers(
                index_name=idx
        ):
            _logger.debug('local_latest_tickers:%s', local_latest_tickers)
            if local_latest_tickers.as_of_date >= as_of_date:
                if local_latest_tickers.as_of_date > as_of_date:
                    _logger.warning('%s holdings date %s is older than stored %s',
                                    idx, as_of_date, local_latest_tickers.as_of_date)
                    return False
                return True
        _logger.info('Save new tickers for %s', idx)
        IndexTickers(index_name=idx, tickers=ticker_list,
                     as_of_date=as_of_date).save()
        return True

    def update_spx_tickers(self) -> bool:
        return self.update_tickers_by_idx(idx='spx')

    def update_ndx_tickers(self) -> bool:
        return self.update_tickers_by_idx(idx='ndx')

    def update_iwd_tickers(self) -> bool:
        return self.update_tickers_by_idx(idx='iwd')

    def update_iwf_tickers(self) -> bool:
        return self.update_tickers_by_idx(idx='iwf')

    def update_iwm_tickers(self) -> bool:
        return self.update_tickers_by_idx(idx='iwm')

    def _is_index_tickers_latest(self, index_name: str) -> bool:
        as_of_date = self._tcs.last_closed_us_trade_date()
        return IndexTickers.objects(index_name=index_name, as_of_date=as_of_date).count() > 0

    def get_index_tickers_on(self, index_name: str, as_of_date: str = '') -> IndexTickers:
        """
        获取指定日期的指数成分股
        """
        make_db_connection()
        as_of_date = as_of_date or self._tcs.last_us_trade_day_before_today()
        queries = {
            'index_name': index_name,
            'as_of_date__gte': as_of_date
        }
        _logger.debug(f'get_index_tickers_on:{queries}')
        return IndexTickers.objects(**queries).order_by('as_of_date').limit(1).first()

    def get_latest_index_tickers(self, index_name: str) -> IndexTickers:
        make_db_connection()
        return IndexTickers.objects(index_name=index_name).order_by('-as_of_date').limit(1).first()

    def update_ticker_info(self, ticker: str | YTicker) -> bool:
        if not isinstance(ticker, (str, YTicker)):
            _logger.error(f'update_ticker_info: invalid arg: {ticker}')
            return False
        _logger.info('updating ticker info: %s', ticker)
        try:
            make_db_connection()
            if ticker:
                # ensure cap ticker
                if isinstance(ticker, str):
                    ticker = ticker.upper()
                    yticker = YTicker(ticker.replace('.', '-'))
                elif isinstance(ticker, Ticker):
                    yticker = ticker
                    ticker = ticker.ticker.replace('-', '.').upper()
                else:
                    _logger.error(
                        f'Illegal argument ticker:{ticker} typeof {type(ticker)}')
                    return False

                local_ticker: Ticker = Ticker.objects(ticker=ticker).order_by('-as_of_date').limit(
                    1).first() or Ticker(
                    ticker=ticker).save()

                def is_info_full() -> bool:
                    if local_ticker:
                        return all([local_ticker.industry, local_ticker.industryKey, local_ticker.industryDisp,
                                    local_ticker.sector, local_ticker.sectorKey, local_ticker.sectorDisp])
                    else:
                        return False

                if is_info_full():
                    _logger.info('Tikcer(%s) already full, skip', ticker)
                    return True
                _logger.info('Fetching info for %s from yahoo', ticker)
                if (datetime.now() - self._last_yahoo_fetch_time).total_seconds() < 2:
                    _logger.info('sleeping ......')
                    sleep()
                self._last_yahoo_fetch_time = datetime.now()
                info = yticker.get_info()

                local_ticker.name = info['shortName'] if 'shortName' in info else 'N/A'
                local_ticker.industry = info['industry'] if 'industry' in info else 'N/A'
                local_ticker.industryKey = info['industryKey'] if 'industryKey' in info else 'N/A'
                local_ticker.industryDisp = info['industryDisp'] if 'industryDisp' in info else 'N/A'
                local_ticker.sector = info['sector'] if 'sector' in info else 'N/A'
                local_ticker.sectorKey = info['sectorKey'] if 'sectorKey' in info else 'N/A'
                local_ticker.sectorDisp = info['sectorDisp'] if 'sectorDisp' in info else 'N/A'
                local_ticker.save()
                # for k, v in info.items():
                #     _logger.debug(f'{k}:{v}')
                return True
            else:
                _logger.error('update_ticker_info failed: No ticker provided')
                return False
        except Exception as e:
            _logger.error(f'Failed to update ticker:{ticker}', exc_info=e)
            return False

    def update_hsi_daily_info(self) -> bool:
        return self.update_ticker_daily_info('^HSI')

    def update_tickers_info(self, tickers: List[str | YTicker]) -> bool:
        if tickers:
            return all([self.update_ticker_info(ticker) for ticker in tickers])
        else:
            _logger.warning('no tickers provided')
            return False

    def update_tickers_info_by_idx(self, index_name: str) -> bool:
        try:
            _logger.info(index_name)
            make_db_connection()
            if tickers := self.get_latest_index_tickers(index_name=index_name):
                results = {}
                results = {ticker: self.update_ticker_info(
                    ticker) for ticker in tickers.tickers}
                false_tickers = [k for k, v in results.items() if not v]
                _logger.info('%s results: %s',
                             index_name, ('failure: ' + ','.join(false_tickers)) if false_tickers else 'all success')
                return all(results.values())
            else:
                _logger.error('No tickers provided for %s', index_name)
                return False
        except Exception as e:
            _logger.error('Failed to update %s tickers info',
                          index_name, exc_info=e)
            return False

    def update_spx_tickers_info(self) -> bool:
        return self.update_tickers_info_by_idx('spx')

    def update_ndx_tickers_info(self) -> bool:
        return self.update_tickers_info_by_idx('ndx')

    def update_iwd_tickers_info(self) -> bool:
        return self.update_tickers_info_by_idx('iwd')

    def update_iwf_tickers_info(self) -> bool:
        return self.update_tickers_info_by_idx('iwf')

    def update_iwm_tickers_info(self) -> bool:
        return self.update_tickers_info_by_idx('iwm')

    def update_ticker_daily_info(self, ticker: str | YTicker) -> bool:
        if isinstance(ticker, str):
            ticker = ticker.upper()
            yticker: YTicker = YTicker(ticker.replace('.', '-'))
        elif isinstance(ticker, YTicker):
            yticker = ticker
            ticker = yticker.ticker.replace('-', '.')
        else:
            _logger.error(
                'Illegal argument for update_ticker_daily_info: %s', ticker)
            return False
        now = datetime.now()
        tdi = TickerDailyInfo.objects(
            ticker=ticker).order_by('-trade_date').limit(1).first()
        if tdi:
            _logger.debug(tdi.trade_date)
        tdi_time = (datetime.now() - now).total_seconds()
        if tdi_time > 0.5:
            _logger.warning('Slow query %s: %s', ticker, tdi_time)
        country, exchange, _ = self._country_exchange_of(ticker)
        if trade_dates := self._tcs.trade_dates_since(country=country, exchange=exchange,
                                                      start_date=tdi.trade_date.strftime(
                                                          '%Y%m%d') if tdi else '00000000'):
            earliest_gap_trade_date = trade_dates[-1]
            _logger.debug('gap trade date: %s', earliest_gap_trade_date)
            _logger.info('Update ticker daily info for %s %s',
                         ticker, (datetime.now() - now).total_seconds())
            last_closed_trade_date = self._tcs.last_closed_trade_date(
                country=country, exchange=exchange)
            if earliest_gap_trade_date > last_closed_trade_date:
                _logger.info(
                    'No update ticker daily info for %s since %s', ticker, earliest_gap_trade_date)
                return True
            return self.fetch_ticker_daily_info_to_db(yticker=yticker, start_date=earliest_gap_trade_date,
                                                      end_date=tomorrow_of(last_closed_trade_date).strftime(
                                                          '%Y%m%d'))
        else:
            _logger.info(
                'No update ticker daily info for %s since %s', ticker, tdi.trade_date)
        return True

    def fetch_ticker_daily_info_to_db(self, yticker: YTicker, start_date: str = None, end_date: str = None,
                                      interval='1d',
                                      period='max') -> bool:
        """
        更新指定日期期间日线/股票基本数据
        start_date:inclusive
        end_date:inclusive
        """
        try:
            _logger.info(
                'Daily info from yfinance: %s:%s->%s %s %s', yticker.ticker, start_date, end_date, interval, period)
            start_date = add_minus_to_YYYYmmdd(
                start_date) if start_date else start_date
            end_date = add_minus_to_YYYYmmdd(
                end_date) if end_date else end_date
            if ((datetime.now() - self._last_yahoo_fetch_time).total_seconds() < 2):
                _logger.info('sleeping ......')
                sleep()
            self._last_yahoo_fetch_time = datetime.now()
            his: DataFrame = yticker.history(
                start=start_date, end=end_date, interval=interval, period=period)
            if his.empty:
                _logger.error(
                    'Failed to get history for %s from yahoo', yticker)
                return False
            fetched = len(his)
            his = self._daily_frame(his, yticker, interval)
            if his is None:
                return False
            reaches_the_end = len(his) == fetched
            if start_date:
                # Yahoo may answer with the last bar it has even when it is older than the window; that bar is
                # already stored, and inserting it again fails the whole batch on the unique key.
                his = his[his['trade_date'] >= start_date.replace('-', ',')]
                if his.empty:
                    _logger.warning('No new bar for %s since %s from yahoo', yticker.ticker, start_date)
                    return False
            make_db_connection()
            if start_date and 'stock_splits' in his and (his['stock_splits'].fillna(0) != 0).any():
                # Yahoo re-adjusts the whole history for a split; the stored rows before it are now off by the ratio.
                # Refresh them first: if that fails the new bars stay out, so the next run sees the split again.
                _logger.info('Split in new bars of %s: refreshing its daily history', yticker.ticker)
                if not self.refresh_daily_history(yticker, interval, before=his['trade_date'].min()[:10]):
                    return False
            df_2_mongo(his, TickerDailyInfo)
            info = yticker.info
            regulated_info = regulate_ticker_daily_info(info)
            tdi: TickerDailyInfo = TickerDailyInfo.objects(
                ticker=yticker.ticker.replace('-', '.'), interval=interval).order_by(
                '-trade_date').limit(1).first()
            tdi.update(**regulated_info)
            tdi.save()
            return reaches_the_end
        except Exception as e:
            _logger.error(
                'Failed _update_ticker_daily_info for %s', yticker.ticker, exc_info=e)
            return False

    @staticmethod
    def _daily_frame(his: DataFrame, yticker: YTicker, interval: str) -> Optional[DataFrame]:
        """yfinance history as TickerDailyInfo rows, without trailing bars Yahoo has not filled in yet (seen for the
        last session after 20:00 ET). None if nothing is left or an earlier bar misses an OHLC value."""
        his = his.rename(columns={'Open': 'open', 'High': 'high', 'Low': 'low', 'Close': 'close', 'Volume': 'volume',
                                  'Dividends': 'dividends',
                                  'Stock Splits': 'stock_splits', 'Capital Gains': 'capitalGains'})
        ohlc = ['open', 'high', 'low', 'close']
        if his.empty or any(field not in his.columns for field in ohlc):
            _logger.error('Incomplete OHLC for %s, refusing to insert history', yticker.ticker)
            return None
        complete = his[ohlc].notna().all(axis=1)
        pending = his.index[~complete.iloc[::-1].cummax().iloc[::-1]]
        holes = his.index[~complete].difference(pending)
        if len(holes) or len(pending) == len(his):
            _logger.error('Incomplete OHLC for %s on %s, refusing to insert history', yticker.ticker,
                          [f'{d:%Y-%m-%d}' for d in (holes if len(holes) else pending)][:5])
            return None
        if len(pending):
            _logger.warning('No complete bar yet for %s on %s', yticker.ticker, [f'{d:%Y-%m-%d}' for d in pending])
            his = his.drop(pending)
        his['trade_date'] = his.index.strftime('%Y,%m,%d,%H,%M,%S,%f')
        his['ticker'] = yticker.ticker.replace('-', '.')
        his['interval'] = interval
        return his

    OHLCV = ('open', 'high', 'low', 'close', 'volume')
    INDICATORS = ('ema10', 'ema20', 'sma10', 'sma20', 'sma50', 'sma200')

    def refresh_daily_history(self, yticker: YTicker, interval: str = '1d', before: Optional[str] = None) -> bool:
        """Re-fetch the full adjusted history and overwrite the stored bars date by date (upsert on ticker, trade_date,
        interval). Only bars before `before` ('YYYYmmdd' or 'YYYY,mm,dd'; default today) are written, so a session
        still trading is never stored. Rows Yahoo no longer returns are kept; nothing is deleted, so a failed fetch
        leaves the old rows. Written rows get `refreshed_at` (when their prices were fetched; the momentum audit
        reads it) and lose their moving averages, which the indicator job recomputes from the new closes."""
        try:
            self._last_yahoo_fetch_time = datetime.now()
            his = self._daily_frame(yticker.history(period='max', interval=interval), yticker, interval)
            if his is None:
                return False
            day = before or datetime.now().strftime('%Y%m%d')
            cutoff = day if ',' in day else f'{day[:4]},{day[4:6]},{day[6:8]}'
            his = his[his['trade_date'] < cutoff]
            make_db_connection()
            ticker = yticker.ticker.replace('-', '.')
            stored = set(TickerDailyInfo._get_collection().distinct(
                'trade_date', {'ticker': ticker, 'interval': interval, 'trade_date': {'$lt': cutoff}}))
            if stored:
                if his.empty or his['trade_date'].min()[:10] > min(stored)[:10]:   # Yahoo cut the history short
                    _logger.error('Refresh of %s refused: fetched history starts after the stored one', ticker)
                    return False
                if his['trade_date'].max()[:10] < max(stored)[:10]:   # the bars after it would keep the old scale
                    _logger.error('Refresh of %s refused: fetched history ends before the stored one', ticker)
                    return False
                inside = his[(his['trade_date'] >= min(stored)) & (his['trade_date'] <= max(stored))]['trade_date']
                if inside.isin(stored).mean() < 0.9:     # keys would not line up: upserts duplicate
                    _logger.error('Refresh of %s refused: fetched dates do not match the stored ones', ticker)
                    return False
            if his.empty:
                return True
            now = datetime.utcnow()
            docs = [d.to_mongo().to_dict() for d in TickerDailyInfo.objects.from_json(his.to_json(orient='records'))]
            ops = [UpdateOne({k: d[k] for k in ('ticker', 'trade_date', 'interval')},
                             {'$set': {**{k: v for k, v in d.items() if k != '_id'}, 'refreshed_at': now},
                              '$unset': {k: '' for k in self.INDICATORS}}, upsert=True) for d in docs]
            TickerDailyInfo._get_collection().bulk_write(ops, ordered=False)
            _logger.info('Refreshed %d daily bars of %s', len(ops), yticker.ticker)
            return True
        except Exception as e:  # pylint: disable=broad-exception-caught
            _logger.error('Failed refresh_daily_history for %s', yticker.ticker, exc_info=e)
            return False

    SETTLE_BATCH = 50
    SETTLE_MAX_CLOSE_MOVE = 0.05
    _NY = pytz.timezone('America/New_York')

    def settle_us_daily_bars(self, sessions: int = 3, before: Optional[str] = None) -> SettledBars:
        """Overwrite OHLCV of the US bars that were stored on the evening of their own session, when Yahoo's values
        are still preliminary, with today's values. Covers the last `sessions` sessions before `before` ('YYYYmmdd',
        default today in New York), so a missed run is caught up by the next one. A close that moved more than
        SETTLE_MAX_CLOSE_MOVE means Yahoo rescaled the history (a split): the daily update handles that, not this.
        Bars from the first changed close on lose their moving averages; recompute them for `reclosed`."""
        before = before or datetime.now(self._NY).strftime('%Y%m%d')
        since = (datetime.strptime(before, '%Y%m%d') - timedelta(days=2 * sessions + 10)).strftime('%Y%m%d')
        days = self._tcs.us_trade_dates_since(since)
        if days is None:
            raise RuntimeError(f'US trade calendar unavailable since {since}')
        days = sorted(d for d in days if d < before)[-sessions:]
        make_db_connection()
        pending = self._bars_stored_on_session_evening(days)
        tickers = sorted(pending)
        corrected, reclosed, unresolved = 0, [], []
        for i in range(0, len(tickers), self.SETTLE_BATCH):
            batch = tickers[i:i + self.SETTLE_BATCH]
            if i:
                sleep()
            final = self._final_bars(batch, days)
            if final.empty:
                _logger.error('Yahoo returned no daily bars for %d tickers from %s on; stopping', len(batch), batch[0])
                unresolved += tickers[i:]
                break
            for ticker in batch:
                settled = self._settle_ticker(pending[ticker], final, ticker)
                corrected += settled.corrected
                reclosed += settled.reclosed
                unresolved += settled.unresolved
        _logger.info('Settled daily bars of %s: %d corrected, closes changed: %s, not checked: %s',
                     days, corrected, reclosed, unresolved)
        return SettledBars(corrected, reclosed, unresolved)

    def _bars_stored_on_session_evening(self, days: List[str]) -> Dict[str, List[dict]]:
        pending: Dict[str, List[dict]] = {}
        for day in days:
            session = datetime.strptime(day, '%Y%m%d')
            next_premarket = self._NY.localize(session + timedelta(days=1, hours=4))
            for bar in TickerDailyInfo._get_collection().find(
                    {'trade_date': session.strftime('%Y,%m,%d,%H,%M,%S,%f'), 'interval': '1d',
                     'refreshed_at': None},
                    dict.fromkeys(('ticker', 'trade_date', *self.OHLCV), 1)):
                if (bar['_id'].generation_time < next_premarket
                        and self._country_exchange_of(bar['ticker'])[0] == 'us'):
                    pending.setdefault(bar['ticker'], []).append(bar)
        return pending

    @staticmethod
    def _final_bars(tickers: List[str], days: List[str]) -> DataFrame:
        """Complete bars as published now, indexed by (stored ticker, stored trade_date). Not dividend-adjusted, like
        a bar fetched on its own evening."""
        symbols = {t.replace('.', '-'): t for t in tickers}
        try:
            raw = yf_download(list(symbols), start=add_minus_to_YYYYmmdd(days[0]),
                              end=tomorrow_of(days[-1]).strftime('%Y-%m-%d'), auto_adjust=False, actions=False,
                              group_by='ticker', threads=4, progress=False)
        except Exception as e:  # pylint: disable=broad-exception-caught
            _logger.error('Failed to fetch final daily bars', exc_info=e)
            return DataFrame()
        if raw is None or raw.empty:
            return DataFrame()
        frames = {symbols[s]: raw[s].rename(columns=str.lower) for s in raw.columns.get_level_values(0).unique()}
        final = pd.concat(frames)[list(MarketDataShovel.OHLCV)].dropna()
        final = final[(final[['open', 'high', 'low', 'close']] > 0).all(axis=1)]
        final.index = [(t, d.strftime('%Y,%m,%d,%H,%M,%S,%f')) for t, d in final.index]
        return final

    def _settle_ticker(self, bars: List[dict], final: DataFrame, ticker: str) -> SettledBars:
        ops, first_changed_close, checked = [], None, True
        for bar in bars:
            key = (ticker, bar['trade_date'])
            if key not in final.index:
                checked = False
                continue
            values = {k: float(v) for k, v in final.loc[[key]].iloc[0].items()}
            stored = {k: float('nan') if bar.get(k) is None else bar[k] for k in self.OHLCV}
            if values['volume'] == 0 and stored['volume'] > 0:
                checked = False
                continue
            if abs(values['close'] / stored['close'] - 1) > self.SETTLE_MAX_CLOSE_MOVE:
                _logger.warning('Close of %s on %s moved from %s to %s: not settled', *key, stored['close'], values['close'])
                checked = False
                continue
            if np.allclose([values[k] for k in self.OHLCV], [stored[k] for k in self.OHLCV], rtol=1e-6, atol=0):
                continue
            ops.append(UpdateOne({'_id': bar['_id']}, {'$set': values}))
            if first_changed_close is None and not np.isclose(values['close'], stored['close'], rtol=1e-6, atol=0):
                first_changed_close = bar['trade_date']
        if first_changed_close:   # before the closes: a run that dies in between is redone by the next one
            TickerDailyInfo._get_collection().update_many(
                {'ticker': ticker, 'interval': '1d', 'trade_date': {'$gte': first_changed_close}},
                {'$unset': dict.fromkeys(self.INDICATORS, '')})
        if ops:
            TickerDailyInfo._get_collection().bulk_write(ops, ordered=False)
        return SettledBars(len(ops), [ticker] if first_changed_close else [], [] if checked else [ticker])

    def update_tickers_daily_info_by_idx(self, index_name: str = 'spx') -> bool:
        try:
            make_db_connection()
            if not (tickers := self.get_latest_index_tickers(index_name=index_name)):
                return False
            _logger.debug('index: %s len: %s', index_name,
                          len(tickers.tickers))
            to_update = list(tickers.tickers)
            for i in range(6):
                _logger.info(
                    'update_tickers_daily_info_by_idx:%s->%s:%s', index_name, i, to_update)
                to_update = self.update_tickers_daily_info(to_update)
                if not to_update:
                    return True
                else:
                    _logger.warning(
                        'Re-Update failed %s tickers: %s', index_name, to_update)
            _logger.error(
                'Failed to update %s tickers info after 6 attempts: ', index_name)
            return False
        except Exception as e:
            _logger.error('Failed to update %s tickers info',
                          index_name, exc_info=e)
            return False

    def update_spx_tickers_daily_info(self) -> bool:
        return self.update_tickers_daily_info_by_idx('spx')

    def update_ndx_tickers_daily_info(self) -> bool:
        return self.update_tickers_daily_info_by_idx('ndx')

    def update_iwd_tickers_daily_info(self) -> bool:
        return self.update_tickers_daily_info_by_idx('iwd')

    def update_iwf_tickers_daily_info(self) -> bool:
        return self.update_tickers_daily_info_by_idx('iwf')

    def update_iwm_tickers_daily_info(self) -> bool:
        return self.update_tickers_daily_info_by_idx('iwm')

    def update_tickers_daily_info(self, tickers: List[str]) -> List[str]:
        _logger.debug('tickers:%s', tickers)
        try:
            make_db_connection()
            if tickers:
                results = {}
                for ticker in tickers:
                    now = datetime.now()
                    results[ticker] = self.update_ticker_daily_info(ticker)
                    _logger.info('%s loop time for %s', ticker,
                                 (datetime.now() - now).total_seconds())
                filtered_dict = {key: value for key,
                                 value in results.items() if not value}
                return list(filtered_dict.keys())

            else:
                _logger.error('Illegal argument %s', tickers)
                return tickers
        except Exception as e:
            _logger.error(
                'Failed to update daily info for %s', tickers, exc_info=e)
            return tickers

    def get_tickers_daily_info_on(self, tickers: str | List[str], trade_date: str | datetime,
                                  interval: str = '1d') -> DataFrame:
        if isinstance(tickers, str):
            tickers = [tickers]
        if isinstance(trade_date, str):
            trade_date = datetime_from_str(trade_date)
        if not trade_date:
            _logger.error('Illegal trade_date: %s', trade_date)
            return pd.DataFrame()
        return mongo_2_df(TickerDailyInfo.objects(ticker__in=tickers, trade_date=trade_date, interval=interval))

    def get_ticker_daily_info(self, ticker: str, start_date: str | datetime, end_date: str | datetime,
                              interval: str = '1d') -> DataFrame:
        ticker = ticker.replace('-', '.').upper()
        if isinstance(start_date, str):
            try:
                # Try common date formats in order of preference
                if ',' in start_date:
                    start_date = datetime.strptime(
                        start_date, '%Y,%m,%d,%H,%M,%S,%f')
                else:
                    start_date = datetime_from_str(start_date)
                    if start_date is None:
                        raise ValueError(
                            f"Invalid start_date format: {start_date}")
            except Exception as e:
                _logger.error(
                    f"Failed to parse start_date '{start_date}': {e}")
                raise ValueError(
                    f"Invalid start_date format: {start_date}. Expected YYYY-MM-DD, YYYYMMDD, or YYYY,MM,DD,HH,MM,SS,fff")
        if isinstance(end_date, str):
            try:
                # Try common date formats in order of preference
                if ',' in end_date:
                    end_date = datetime.strptime(
                        end_date, '%Y,%m,%d,%H,%M,%S,%f')
                else:
                    end_date = datetime_from_str(end_date)
                    if end_date is None:
                        raise ValueError(
                            f"Invalid end_date format: {end_date}")
            except Exception as e:
                _logger.error(f"Failed to parse end_date '{end_date}': {e}")
                raise ValueError(
                    f"Invalid end_date format: {end_date}. Expected YYYY-MM-DD, YYYYMMDD, or YYYY,MM,DD,HH,MM,SS,fff")
        return mongo_2_df(TickerDailyInfo.objects(ticker=ticker, trade_date__gte=start_date, trade_date__lte=end_date,
                                                  interval=interval).order_by('trade_date'))

    def _convert_multi_level_to_single_level(self, df: DataFrame, interval: str) -> DataFrame:
        _logger.warning('Converting multi-level to single-level for %s %s %s', df.columns, interval, df)
        ohlcv_columns = ['Open', 'High', 'Low', 'Close', 'Volume']
        df_ohlcv = df.loc[:, df.columns.get_level_values(
            'Price').isin(ohlcv_columns)]
        # Stack and reset index
        stacked = df_ohlcv.stack(
            level='Ticker', future_stack=True).reset_index()
        # Rename columns to match desired format
        columns = {
            'Ticker': 'ticker',
            'Open': 'open',
            'High': 'high',
            'Low': 'low',
            'Close': 'close',
            'Volume': 'volume'
        }
        if interval[-1] == 'm':
            columns['Datetime'] = 'timestamp'
        else:
            columns['Date'] = 'timestamp'
        _logger.warning('Renaming columns for %s %s', stacked.columns, columns)
        stacked = stacked.rename(columns=columns)
        # Reorder columns to match desired format and reset index to start from 0
        column_order = ['timestamp', 'ticker',
                        'close', 'high', 'low', 'open', 'volume']
        result = stacked[column_order].reset_index(drop=True)
        # Remove the index name
        result.index.name = None
        # Reset column names to remove the 'Price' name from MultiIndex
        result.columns.name = None
        return result

    def fetch_bars(self, tickers: str | list[str], period: str = '1d', interval: str = '5m') -> DataFrame:
        '''
        fetch bars from yahoo finance and convert to pandas DataFrame whith the following columns:
        timestamp ticker, open, high, low, close, volume
        '''
        _logger.debug('Fetching intraday bars %s %s %s',
                      tickers, period, interval)
        if tickers and isinstance(tickers, str):
            tickers = [tickers]
        if not tickers:
            _logger.warning('No tickers provided.')
            return DataFrame()
        try:
            tickers = Tickers(tickers)
            df = tickers.history(
                period=period, interval=interval, repair=True, rounding=True, timeout=30)
            df = self._convert_multi_level_to_single_level(df, interval)
            if not df.empty:
                df['timestamp'] = df['timestamp'].apply(
                    lambda x: int(x.timestamp()))
                df['interval'] = interval
            else:
                _logger.error(f'Got empty tickers for {tickers}')
                return DataFrame()
            if period != 'max':
                expected = len(tickers.tickers) * \
                    int(period[0:-1]) * (390 / int(interval[0:-1]))
                if expected != len(df):
                    _logger.warning(
                        'Expected bars number: %s, actual: %s', expected, len(df))
            return df
        except Exception as e:
            _logger.error('Failed to fetch intraday bars for %s',
                          tickers, exc_info=e)
            return DataFrame()

    def update_intraday_bars(self, tickers: str | list[str], interval: str = '5m') -> bool:
        if isinstance(tickers, str):
            tickers = [tickers]
        make_db_connection()
        last_bar_date = Bar.objects(ticker__in=tickers).order_by(
            '-timestamp').limit(1).first()
        period = 'max'
        if last_bar_date:
            count = len(self._tcs.trade_dates_since(country='us', exchange='XNYS',
                                                    start_date=datetime.fromtimestamp(last_bar_date.timestamp,
                                                                                      pytz.timezone('UTC')),
                                                    end_date=self._tcs.last_closed_us_trade_date()))
            if count == 0:
                _logger.info(
                    'No bars gap, do not have to update for %s', tickers)
                return True
            period = f'{count}d'
        batch_size = 10
        for i in range(0, len(tickers), batch_size):
            start_time = datetime.now()
            df = self.fetch_bars(
                tickers[i:i + batch_size], period=period, interval=interval)
            if df.empty:
                _logger.error('None bars available for %s',
                              tickers[i:i + batch_size])
                continue
            df_2_mongo(df, Bar)
            sleep()
            _logger.debug('loop %s seconds',
                          (datetime.now() - start_time).seconds)
        return True

    def update_intraday_bars_by_idx(self, idx: Literal['spx', 'ndx'], interval='5m') -> bool:
        try:
            _logger.info(idx)
            if idx not in ['spx', 'ndx']:
                _logger.error('Invalid index %s', idx)
                return False
            make_db_connection()
            if tickers := self.get_latest_index_tickers(index_name=idx):
                tickers = [ticker.upper().replace('.', '-')
                           for ticker in tickers.tickers]
                return self.update_intraday_bars(tickers, interval=interval)
            else:
                _logger.error('No tickers provided for %s', idx)
                return False
        except Exception as e:
            _logger.error('Failed to update %s tickers info',
                          idx, exc_info=e)
            return False

    def get_intraday_bars(self, tickers: str | List[str],
                          intervals: IntradayInterval,
                          period: str = 'max',
                          live: Optional[bool] = None,
                          closed_only: bool = False,
                          now_utc: Optional[datetime] = None) -> Dict[str, Dict[str, DataFrame]]:
        '''
        Get intraday bars: stored 5m bars from the database, plus today's live 5m bars, resampled.
        TODO: this function is like the one in BarsManager, will merge the 2 function as one.
        Args:
            tickers: str | List[str]
            intervals: str = '5m'
            period: str = 'max', not used for now
            live: fetch today's 5m bars from the live source; None means only while the market is open
            closed_only: drop bars that have not closed yet, including any bar whose last 5m source
                bar is still missing (provider lag right after a boundary)
            now_utc: reference time for closed_only; defaults to now

        Returns:
            Dict of List of Dict of ticker:DataFrame map,{"65m":[{"AAPL":DataFrame}, {"30m":DataFrame}], "30m":[{"AAPL":DataFrame}, {"NVDA":DataFrame}]}
        '''
        _logger.debug('Getting intraday bars for %s %s %s',
                      tickers, intervals, period)
        if isinstance(tickers, str):
            tickers = [tickers]
        if isinstance(intervals, str):
            intervals = [intervals]
        tcs = TradeCalendarShovel.get_instance()
        now_utc = now_utc or datetime.now(timezone.utc)

        # Fetch live bars once (already per-ticker internally)
        if live is None:
            live = tcs.is_mkt_open()
        live_df: DataFrame = DataFrame()
        if live:
            live_df = self.fetch_bars(
                tickers=tickers, period='1d', interval='5m')
        else:
            _logger.debug('Market not open now %s', tickers)

        results: Dict[str, Dict[str, DataFrame]] = {
            interval: {} for interval in intervals}

        # Process one ticker at a time to avoid loading all tickers into memory
        for ticker in tickers:
            ticker_bars = mongo_2_df(Bar.objects(
                ticker=ticker, interval='5m').order_by('timestamp'))
            if not live_df.empty:
                ticker_live = live_df[live_df.ticker == ticker] if 'ticker' in live_df.columns else live_df
                if not ticker_live.empty:
                    ticker_bars = pd.concat([ticker_bars, ticker_live])
            if ticker_bars.empty:
                continue
            # Stored and live bars overlap for today; the live copy is the most recent one.
            ticker_bars = (ticker_bars.drop_duplicates(subset='timestamp', keep='last')
                           .sort_values('timestamp'))
            ticker_bars['timestamp'] = pd.to_datetime(
                ticker_bars['timestamp'], unit='s')
            ticker_bars = ticker_bars.set_index('timestamp')
            if closed_only:
                ticker_bars = drop_incomplete_source_bars(ticker_bars, now_utc)
                if ticker_bars.empty:
                    continue
            source_end = ticker_bars.index.max().tz_localize('UTC') + timedelta(minutes=5)

            for interval in intervals:
                resampled = resample_ohlcv(
                    ticker_bars, f'{interval[:-1]}min')
                if closed_only:
                    resampled = drop_unclosed_bars(
                        resampled, timedelta(minutes=int(interval[:-1])), now_utc, source_end)
                resampled['interval'] = interval
                results[interval][ticker] = resampled

        return results

    def get_bars(self, tickers: str | List[str], intervals: DailyInterval = '1d') -> Dict[str, Dict[str, DataFrame]]:
        if isinstance(tickers, str):
            tickers = [tickers]
        if isinstance(intervals, str):
            intervals = [intervals]

        live_df: DataFrame = DataFrame()
        if self._tcs.is_mkt_open():
            live_df = self.fetch_bars(tickers=tickers, interval='1d')

        results: Dict[str, Dict[str, DataFrame]] = {
            interval: {} for interval in intervals}

        for ticker in tickers:
            ticker_bars = mongo_2_df(TickerDailyInfo.objects(
                ticker=ticker).order_by('trade_date'))

            if live_df.empty and ticker_bars.empty:
                continue

            if not ticker_bars.empty:
                ticker_bars = ticker_bars[['trade_date', 'ticker', 'open',
                                           'high', 'low', 'close', 'volume']]
                ticker_bars['timestamp'] = pd.to_datetime(
                    ticker_bars['trade_date'], format='%Y%m%d')
                ticker_bars = ticker_bars.drop(columns=['trade_date'])

            if not live_df.empty:
                ticker_live = live_df[live_df.ticker == ticker] if 'ticker' in live_df.columns else DataFrame()
                if not ticker_live.empty:
                    ticker_bars = pd.concat([ticker_bars, ticker_live])

            if ticker_bars.empty:
                continue

            ticker_bars = ticker_bars.sort_values('timestamp')
            ticker_bars['timestamp'] = pd.to_datetime(
                ticker_bars['timestamp'], unit='s')
            ticker_bars = ticker_bars.set_index('timestamp')

            for interval in intervals:
                resampled = ticker_bars
                if interval != '1d':
                    resampled = resample_ohlcv(
                        ticker_bars, f'{interval[:-1]}min')
                resampled['interval'] = interval
                results[interval][ticker] = resampled

        return results


    def get_historical_bars(self, tickers: Union[str, List, None] = None, interval:Literal['1d']='1d',
                            start_date:Union[str, datetime, None]=None,
                            end_date:Union[str, datetime, None]=None) -> Dict[str, DataFrame]:
        """
        Get historical bars from local database.
        At least one parameter must be provided.
        Args:
            tickers: str | List[str]
            interval: Literal['1d'] = '1d', now only support '1d'
            start_date: Union[str, datetime, None] = None, if str, it should be in format YYYYMMDD or YYYY-MM-DD
            end_date: Union[str, datetime, None] = None, if str, it should be in format YYYYMMDD or YYYY-MM-DD

        Returns:
            Dict of ticker:DataFrame map,{"AAPL":DataFrame, "NVDA":DataFrame}
        """
        if isinstance(tickers, str):
            tickers = [tickers]
        if start_date and isinstance(start_date, str):
            start_date = datetime_from_str(start_date)
        if end_date and isinstance(end_date, str):
            end_date = datetime_from_str(end_date)

        # Build base query excluding ticker (we'll query per-ticker)
        base_query = {}
        if interval:
            base_query['interval'] = interval
        if start_date:
            base_query['trade_date__gte'] = start_date
        if end_date:
            base_query['trade_date__lte'] = end_date

        if not tickers and not base_query:
            _logger.warning('No query provided')
            return {}

        # If no tickers specified, fall back to a single query to discover them
        if not tickers:
            bars = mongo_2_df(TickerDailyInfo.objects(
                **base_query).order_by('trade_date'))
            if bars.empty:
                _logger.warning('No bars found for %s', base_query)
                return {}
            bars = bars[['trade_date', 'ticker', 'open',
                         'high', 'low', 'close', 'volume']]
            bars = bars.rename(columns={'trade_date': 'timestamp'})
            return {ticker: group.reset_index(drop=True)
                    for ticker, group in bars.groupby('ticker')}

        results = {}
        for ticker in tickers:
            query = {'ticker': ticker, **base_query}
            ticker_bars = mongo_2_df(TickerDailyInfo.objects(
                **query).order_by('trade_date'))
            if ticker_bars.empty:
                continue
            ticker_bars = ticker_bars[['trade_date', 'ticker',
                                       'open', 'high', 'low', 'close', 'volume']]
            ticker_bars = ticker_bars.rename(
                columns={'trade_date': 'timestamp'})
            results[ticker] = ticker_bars

        if not results:
            _logger.warning('No bars found for tickers=%s', tickers)
        return results
