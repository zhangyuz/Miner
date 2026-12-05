from datetime import datetime
from typing import Literal, Optional
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup
from detonator import SingletonParent, get_logger
from pandas import DataFrame

_logger = get_logger('IsharesScraper')


class IsharesScraper(SingletonParent):
    """
    A class to fetch ETF component tickers from iShares pages.
    """
    IDX_URL_MAP = {
        'spx': 'https://www.ishares.com/us/products/239726/ishares-core-sp-500-etf',
        'iwd': 'https://www.ishares.com/us/products/239708/ishares-russell-1000-value-etf',
        'iwf': 'https://www.ishares.com/us/products/239706/ishares-russell-1000-growth-etf',
        'iwm': 'https://www.ishares.com/us/products/239710/ishares-russell-2000-etf'
    }

    # Names are cut at 34 characters, so a warrant may end 'EQUITY WA' or 'WARRAN', or carry 'EXP ...'.
    # Rights and CVRs only as the last word: 'CVR ENERGY INC' is a stock.
    NON_STOCK_NAME = (r'\bWARRANTS?\b|\bWARR[ANTS]*$|\bEQUITY W[ARNTS]*$'
                      r'|\b(?:RIGHTS?|CVRS?)\s*$')

    def __init__(self):
        pass

    def _get_ishares_holdings_link(self, url: str) -> tuple[Optional[str], Optional[str]]:
        """
        Requests an iShares ETF page and extracts its holdings CSV link.

        Args:
            url (str): The URL of the iShares ETF page.

        Returns:
            tuple: A tuple containing (link_label, href_link) if found,
                   otherwise (None, None).
        """
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        }

        try:
            response = requests.get(url, headers=headers)
            response.raise_for_status()  # Raise an HTTPError for bad responses (4xx or 5xx)
        except requests.exceptions.RequestException as e:
            _logger.error(f"Error requesting the {url}", exc_info=e)
            return None, None

        soup = BeautifulSoup(response.content, 'html.parser')

        link_tag = soup.find('a', href=lambda href: href and href.split('?')[0].endswith('/latest-holdings.csv')) or soup.find(
            'a', string='Download Holdings CSV') or soup.find(
            'a', string='Detailed Holdings and Analytics')

        if link_tag:
            link_label = link_tag.get_text(strip=True)
            href_link = link_tag.get('href')

            # iShares often provides relative URLs for these links.
            # We need to construct a full URL if it's relative.
            if href_link and not href_link.startswith(('http://', 'https://')):
                # Assume it's a relative path to the base domain
                base_url = url.split('/us/products/')[0] + '/'
                href_link = urljoin(base_url, href_link)

            return link_label, href_link
        else:
            _logger.warning(
                'Holdings CSV link not found on the page.')
            return None, None

    def _fetch_tickers_by_idx(self, idx: Literal['spx', 'iwd', 'iwf', 'iwm']) -> DataFrame:
        """
        get the component tickers of the specified index, and return a DataFrame with columns ['ticker', 'name'].
        """
        if idx not in IsharesScraper.IDX_URL_MAP:
            raise ValueError(f'Invalid index code: {idx}')
        _, href = self._get_ishares_holdings_link(
            IsharesScraper.IDX_URL_MAP[idx])
        if href:
            _logger.info(f'Fetching ticker data from {href}')
            data = pd.read_csv(href, names=range(17), dtype=str)
            header = data.loc[data[0] == 'Ticker']
            holdings_date = data.loc[data[0] == 'Fund Holdings as of', 1]
            if header.empty or holdings_date.empty or not {'Ticker', 'Name', 'Asset Class', 'Exchange'}.issubset(header.iloc[0].values):
                raise ValueError(f'Invalid holdings CSV from {href}')
            as_of_date = datetime.strptime(
                holdings_date.iloc[0],
                '%b %d, %Y',
            ).strftime('%Y%m%d')
            data.columns = header.iloc[0].values
            data = data.iloc[header.index[0] + 1:]
            data = data[(data['Asset Class'] == 'Equity')
                        & (data['Ticker'] != '-')
                        & (data['Exchange'] != 'Non-Nms Quotation Service (Nnqs)')
                        & (data['Exchange'] != 'NO MARKET (E.G. UNLISTED)')
                        & (
                data['Exchange'].str.contains('NASDAQ', case=False, na=False) |
                data['Exchange'].isin(['NYSE', 'Cboe BZX']) |
                data['Exchange'].str.contains('New York Stock Exchange', case=False, na=False)
            )]
            if 'Type' in data.columns:
                data = data[data['Type'] == 'EQUITY']
            data = data.dropna(subset=['Ticker', 'Name'])
            # iShares lists distributed warrants/rights as 'Equity' (e.g. ENVXW in IWM): not stocks.
            data = data[~data['Name'].str.contains(IsharesScraper.NON_STOCK_NAME, case=False, regex=True)]
            data = data[['Ticker', 'Name']]
            data['Ticker'] = data['Ticker'].str.replace(r' ([A-Z])$', r'-\1', regex=True)
            data.sort_values(by=['Ticker'], ascending=True,
                             inplace=True, ignore_index=True)
            data.rename({'Ticker': 'ticker', 'Name': 'name'},
                        axis='columns', inplace=True)
            data.attrs['as_of_date'] = as_of_date
            return data
        else:
            _logger.error(
                f'Failed to fetch tickers for index {idx}, href is not found')
            return DataFrame()

    def fetch_tickers_by_idx(self, index_name: Literal['spx', 'iwd', 'iwf', 'iwm']) -> DataFrame:
        """
        get the component tickers of the specified index, and return a DataFrame with columns ['ticker', 'name'].
        """
        return self._fetch_tickers_by_idx(index_name)

    def fetch_iwd_tickers(self) -> DataFrame:
        """
        get the component tickers of iwd (iShares Russell 1000 Value ETF), and return a DataFrame with columns ['ticker', 'name'].
        """
        return self._fetch_tickers_by_idx('iwd')

    def fetch_iwf_tickers(self) -> DataFrame:
        """
        get the component tickers of iwf (iShares Russell 1000 Growth ETF), and return a DataFrame with columns ['ticker', 'name'].
        """
        return self._fetch_tickers_by_idx('iwf')

    def fetch_iwm_tickers(self) -> DataFrame:
        """
        get the component tickers of iwm (iShares Russell 2000 ETF), and return a DataFrame with columns ['ticker', 'name'].
        """
        return self._fetch_tickers_by_idx('iwm')
