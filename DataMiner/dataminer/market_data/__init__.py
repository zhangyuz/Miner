"""Read-only market-data domain layer (used by MinerMCP).

Reads stored bars, normalizes them to NYSE regular sessions, derives intervals,
computes ta-v1 indicators on the full series and pages the result. Nothing is
written back to MongoDB.
"""

from ._contracts import (BAR_TRANSFORM_VERSION, BASE_COLUMNS, DEFAULT_PAGE_SIZE, HISTORY_MODE,
                         MAX_COLUMNS, MAX_INDICATOR_CONFIGS, MAX_PAGE_CELLS, MAX_PAGE_SIZE,
                         MAX_PERIOD, MIN_PERIOD, TA_ALGORITHM_VERSION, IndexConstituentResult,
                         IndexCoverage, IndexId, IndicatorKind, IndicatorSpec, Interval,
                         MarketDataPage, MarketDataQuery, NativeInterval, PageRequest,
                         normalize_indicators)
from ._errors import (CoverageUnavailableError, DataNotFoundError, DeadlineExceededError,
                      DependencyUnavailableError, InvalidArgumentError, MarketDataDomainError,
                      ResourceBusyError, SourceChangedError)
from ._service import MarketDataService
from ._symbols import normalize_symbol

__all__ = [
    'BAR_TRANSFORM_VERSION', 'BASE_COLUMNS', 'DEFAULT_PAGE_SIZE', 'HISTORY_MODE', 'MAX_COLUMNS',
    'MAX_INDICATOR_CONFIGS', 'MAX_PAGE_CELLS', 'MAX_PAGE_SIZE', 'MAX_PERIOD', 'MIN_PERIOD',
    'TA_ALGORITHM_VERSION',
    'IndexConstituentResult', 'IndexCoverage', 'IndexId', 'IndicatorKind', 'IndicatorSpec',
    'Interval', 'MarketDataPage', 'MarketDataQuery', 'NativeInterval', 'PageRequest',
    'normalize_indicators', 'normalize_symbol', 'MarketDataService',
    'CoverageUnavailableError', 'DataNotFoundError', 'DeadlineExceededError',
    'DependencyUnavailableError', 'InvalidArgumentError', 'MarketDataDomainError',
    'ResourceBusyError', 'SourceChangedError',
]
