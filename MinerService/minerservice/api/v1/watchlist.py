from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ...utils.clock import utc_text
from ._database import miner_db
from ._own_pages import OWN_PAGES_ONLY

router = APIRouter(prefix='/watchlist', tags=['watchlist'], dependencies=OWN_PAGES_ONLY)
TICKER = r'^[A-Za-z0-9^][A-Za-z0-9.^=_-]{0,19}$'
MinerDb = Annotated[Database, Depends(miner_db)]


@router.get('')
def get_watchlist(db: MinerDb) -> dict[str, Any]:
    return {'watchlist': [{'ticker': kept['_id'], 'added_at': kept['added_at']}
                          for kept in db.watchlist.find().sort('added_at')]}


@router.post('')
def add_to_watchlist(ticker: Annotated[str, Query(pattern=TICKER)], db: MinerDb) -> dict[str, str]:
    ticker = ticker.upper()
    try:
        db.watchlist.insert_one({'_id': ticker, 'added_at': utc_text()})
    except DuplicateKeyError:
        return {'status': 'error', 'message': f'{ticker} already in watchlist'}
    return {'status': 'success', 'message': f'{ticker} added to watchlist'}


@router.delete('/{ticker}')
def remove_from_watchlist(ticker: Annotated[str, Path(pattern=TICKER)], db: MinerDb) -> dict[str, str]:
    ticker = ticker.upper()
    if db.watchlist.delete_one({'_id': ticker}).deleted_count:
        return {'status': 'success', 'message': f'{ticker} removed from watchlist'}
    return {'status': 'error', 'message': f'{ticker} not found in watchlist'}
