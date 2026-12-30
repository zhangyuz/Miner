from fastapi import APIRouter

from ...ws.connection_manager import get_websocket_manager
from ...ws.session import Refused, interval_of, symbol_of

router = APIRouter(prefix="/market-data", tags=["market-data"])

UNAVAILABLE = {'error': 'The live quotes are not available'}


@router.get('/realtime/quote/{symbol}')
async def get_realtime_quote(symbol: str):
    source = get_websocket_manager().bars_manager_integration
    if not source:
        return UNAVAILABLE
    try:
        ticker = symbol_of({'symbol': symbol.lstrip('$')})
        return await source.get_initial_quote(ticker) or {'error': f'No quote data available for {ticker}'}
    except Exception as error:
        return {'error': f'Failed to fetch quote for {symbol}: {error}'}


@router.get('/bars/{symbol}/{interval}')
async def get_bars(symbol: str, interval: str):
    source = get_websocket_manager().bars_manager_integration
    if not source:
        return UNAVAILABLE
    try:
        ticker = symbol_of({'symbol': symbol.lstrip('$')})
        bars = await source.get_initial_bars_snapshot(ticker, interval_of({'interval': interval}))
        if not bars:
            return {'error': f'No bars data available for {ticker} {interval}'}
        return {'symbol': ticker, 'interval': interval, 'bars': bars}
    except Refused as refusal:
        return {'error': str(refusal)}
    except Exception as error:
        return {'error': f'Failed to fetch bars for {symbol} {interval}: {error}'}
