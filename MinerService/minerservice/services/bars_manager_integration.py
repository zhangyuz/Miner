"""What the live quotes need of BarsManager: its subscriptions and what it knows already."""

from typing import Any, Callable, Dict, List, Optional

from dataminer import BarsManager
from detonator import get_logger

from ..utils.clock import utc_text


class BarsManagerIntegration:
    def __init__(self):
        self.logger = get_logger('BarsManagerIntegration')
        self.bars_manager = BarsManager.get_instance()

    def subscribe(self, channel: str) -> None:
        self._change(channel, self.bars_manager.subscribe, self.bars_manager.subscribe_intraday)

    def unsubscribe(self, channel: str) -> None:
        self._change(channel, self.bars_manager.unsubscribe, self.bars_manager.unsubscribe_intraday)

    def _change(self, channel: str, quotes: Callable[[str], None], bars: Callable[[str, str], None]) -> None:
        match channel.split(':'):
            case ['quotes', ticker]:
                quotes(ticker)
            case ['bars', ticker, interval] if interval in self.bars_manager.supported_intervals:
                bars(ticker, interval)

    async def get_initial_bars_snapshot(self, ticker: str, interval: str) -> Optional[List[Dict[str, Any]]]:
        """Get initial bars snapshot for a ticker and interval"""
        # Get maximum available bars from BarsManager for initial chart loading
        # Use 'max' period to get all available historical data
        bars_df = self.bars_manager.get_bars(ticker, interval, 'max')

        if bars_df.empty:
            self.logger.warning(
                f"No bars data available for {ticker} {interval}")
            return None

        # Convert to list of dictionaries
        bars = []
        for index, row in bars_df.iterrows():
            bars.append({
                # Convert to milliseconds
                'timestamp': int(index.timestamp() * 1000),
                'open': float(row['Open']),
                'high': float(row['High']),
                'low': float(row['Low']),
                'close': float(row['Close']),
                'volume': int(row['Volume'])
            })

        self.logger.info(
            f"Retrieved {len(bars)} initial bars for {ticker} {interval}")
        return bars

    async def get_initial_quote(self, ticker: str) -> Optional[Dict[str, Any]]:
        """Get initial quote data for a ticker"""
        # First try to get recent quote from BarsManager (Redis)
        quote_data = self.bars_manager.get_latest_quote(ticker)
        # Check if quote_data is empty dict or None
        if not quote_data:
            self.logger.warning(
                f"No stored quote data available for {ticker}, checking if subscribed")
            # Check if ticker is subscribed to live quotes
            if ticker.upper() in self.bars_manager.subscribed_tickers:
                self.logger.info(
                    f"{ticker} is subscribed to live quotes, will receive updates soon")
                # Return a placeholder that indicates subscription is active
                return {
                    'symbol': ticker,
                    'price': 0,  # Will be updated via real-time stream
                    'change': 0,
                    'changePercent': 0,
                    'volume': 0,
                    'timestamp': utc_text(),
                    'status': 'subscribed_waiting_for_data'
                }
            else:
                self.logger.warning(
                    f"{ticker} is not subscribed to live quotes")
                return None
        # Convert to standardized format
        quote = {
            'symbol': ticker,
            'price': float(quote_data.get('price', 0)),
            'change': float(quote_data.get('change', 0)),
            'changePercent': float(quote_data.get('change_percent', 0)),
            'volume': int(quote_data.get('day_volume', 0)),
            'timestamp': quote_data.get('timestamp', utc_text())
        }
        return quote
