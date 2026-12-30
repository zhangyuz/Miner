"""What the live quotes need of BarsManager: its subscriptions and what it knows already."""

from typing import Any, Callable, Optional

from dataminer import BarsManager

from ..utils.clock import epoch_text

WAITING = 'subscribed_waiting_for_data'


class BarsManagerIntegration:
    def __init__(self):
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

    async def get_initial_bars_snapshot(self, ticker: str, interval: str) -> list[dict[str, Any]]:
        bars = self.bars_manager.get_bars(ticker, interval, 'max')
        return [{'timestamp': int(at.timestamp() * 1000), 'open': float(bar['Open']), 'high': float(bar['High']),
                 'low': float(bar['Low']), 'close': float(bar['Close']), 'volume': int(bar['Volume'])}
                for at, bar in bars.iterrows()]

    async def get_initial_quote(self, ticker: str) -> Optional[dict[str, Any]]:
        """The quote of the last seconds: zeros while a watched ticker has none yet, None for any other ticker."""
        quote = self.bars_manager.get_latest_quote(ticker)
        if not quote and ticker.upper() not in self.bars_manager.subscribed_tickers:
            return None
        return {
            'symbol': ticker,
            'price': float(quote.get('price', 0)),
            'change': float(quote.get('change', 0)),
            'changePercent': float(quote.get('change_percent', 0)),
            'volume': int(quote.get('day_volume', 0)),
            'timestamp': epoch_text(quote.get('time')),
            **({} if quote else {'status': WAITING}),
        }
