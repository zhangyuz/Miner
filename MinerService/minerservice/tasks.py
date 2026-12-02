from typing import List, Optional

from browserscraper.tasks import update_hk_market_pe_task
from celery import chain
from dataminer import (Indicators, IsharesScraper, MarketDataShovel,
                       TradeCalendarShovel, WedgePop, WedgePopAnalyzer)
from detonator import (GeminiCLIConfig, GeminiResult, check_gemini_cli_ready,
                        get_logger, run_gemini_on_file, run_gemini_prompt)
from marketbreadth.tasks import update_spx_market_breadth_task
from minerworkers import app

_logger = get_logger('MinerService.Tasks')


@app.task
def update_russell1000_tickers_task() -> bool:
    shovel: IsharesScraper = IsharesScraper.get_instance()
    return shovel.update_russell1000_tickers_from_ishare_2_db()


@app.task
def update_spx_tickers_task() -> bool:
    _logger.debug('update_spx_tickers_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_spx_tickers()


@app.task
def update_ndx_tickers_task() -> bool:
    _logger.debug('update_ndx_tickers_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_ndx_tickers()


@app.task
def update_iwd_tickers_task() -> bool:
    _logger.debug('update_iwd_tickers_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwd_tickers()


@app.task
def update_iwf_tickers_task() -> bool:
    _logger.debug('update_iwf_tickers_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwf_tickers()


@app.task
def update_iwm_tickers_task() -> bool:
    _logger.debug('update_iwm_tickers_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwm_tickers()


@app.task
def update_spx_tickers_info_task() -> bool:
    _logger.debug('update_spx_tickers_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_spx_tickers_info()


@app.task
def update_ndx_tickers_info_task() -> bool:
    _logger.debug('update_ndx_tickers_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_ndx_tickers_info()


@app.task
def update_iwd_tickers_info_task() -> bool:
    _logger.debug('update_iwd_tickers_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwd_tickers_info()


@app.task
def update_iwf_tickers_info_task() -> bool:
    _logger.debug('update_iwf_tickers_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwf_tickers_info()


@app.task
def update_iwm_tickers_info_task() -> bool:
    _logger.debug('update_iwm_tickers_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwm_tickers_info()


@app.task
def update_tickers_info_task(tickers: List[str]) -> bool:
    _logger.debug('update_tickers_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_tickers_info(tickers)


@app.task
def update_spx_tickers_daily_info_task() -> bool:
    _logger.debug('update_spx_tickers_daily_info')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_spx_tickers_daily_info()


@app.task
def update_ndx_tickers_daily_info_task() -> bool:
    _logger.debug('update_ndx_tickers_daily_info')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_ndx_tickers_daily_info()


@app.task
def update_iwd_tickers_daily_info_task() -> bool:
    _logger.debug('update_iwd_tickers_daily_info')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwd_tickers_daily_info()


@app.task
def update_iwf_tickers_daily_info_task() -> bool:
    _logger.debug('update_iwf_tickers_daily_info')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwf_tickers_daily_info()


@app.task
def update_iwm_tickers_daily_info_task() -> bool:
    _logger.debug('update_iwm_tickers_daily_info')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_iwm_tickers_daily_info()


@app.task
def update_us_trade_calendar_task() -> bool:
    _logger.debug('update_us_trade_calendar_task')
    tcs: TradeCalendarShovel = TradeCalendarShovel.get_instance()
    tcs.update_us_trade_calendar()
    return True


@app.task
def update_tickers_daily_info_task(tickers: List[str]) -> bool:
    _logger.debug('update_us_trade_calendar_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return not mds.update_tickers_daily_info(tickers)


@app.task
def update_us_idxs_daily_info_task() -> bool:
    _logger.debug('update_us_idxs_daily_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_ticker_daily_info('^SPX') & mds.update_ticker_daily_info('^NDX') & mds.update_ticker_daily_info(
        '^RUT')


@app.task
def update_spx_daily_ma_task() -> bool:
    _logger.debug('update_spx_daily_sma_task')
    indicators: Indicators = Indicators.get_instance()
    return indicators.update_spx_daily_ma()


@app.task
def update_iw_daily_ma_task() -> bool:
    _logger.debug('update_iw_daily_ma_task')
    indicators: Indicators = Indicators.get_instance()
    indicators.update_daily_ma_by_idx('iwd')
    indicators.update_daily_ma_by_idx('iwf')
    indicators.update_daily_ma_by_idx('iwm')
    return True


@app.task
def update_indicators_for_tickers_task(tickers: List[str]) -> bool:
    _logger.debug('update_indicators_for_tickers_task')
    indicators: Indicators = Indicators.get_instance()
    return indicators.update_indicators_for_tickers(tickers)


@app.task(
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 3},
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
)
def update_wedge_pop_for_index_task() -> bool:
    _logger.debug('update_wedge_pop_for_index_task')
    wedge_pop: WedgePop = WedgePop.get_instance()
    return all([wedge_pop.update_wedge_pop_for_index('spx'),
                wedge_pop.update_wedge_pop_for_index('iwd'),
                wedge_pop.update_wedge_pop_for_index('iwf'),
                wedge_pop.update_wedge_pop_for_index('iwm')])


@app.task(
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 2, 'countdown': 30},
    retry_backoff=True,
    time_limit=900,
    soft_time_limit=840,
)
def analyze_wedge_pop_task(self) -> dict:
    _logger.info('[%s] analyze_wedge_pop_task started', self.request.id)
    try:
        analyzer = WedgePopAnalyzer.get_instance()
        result = analyzer.analyze_today()
        _logger.info(
            '[%s] analyze_wedge_pop_task completed success=%s tickers=%d',
            self.request.id,
            result.get('success'),
            len(result.get('tickers', [])),
        )
        return result
    except Exception as e:
        # Keep chain resilient. We return a structured failure payload instead of raising.
        _logger.error('[%s] analyze_wedge_pop_task failed: %s', self.request.id, e, exc_info=True)
        return {
            'success': False,
            'error': str(e),
            'analysis': [],
            'tickers': [],
            'methodology': 'oliver_kell',
        }


@app.task
def update_ndx_intraday_bars_task() -> bool:
    _logger.debug('update_ndx_intraday_bars_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_intraday_bars_by_idx('ndx')


@app.task
def update_spx_intraday_bars_task() -> bool:
    _logger.debug('update_spx_intraday_bars_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_intraday_bars_by_idx('spx')


SWING_RETRIES = 4
SWING_RETRY_SECONDS = 30 * 60


def _run_swing(as_of: Optional[str] = None) -> dict:
    from datetime import date, datetime, timezone  # pylint: disable=import-outside-toplevel
    from .services.swing_pullback import run_daily, session_to_scan  # pylint: disable=import-outside-toplevel
    day = date.fromisoformat(as_of) if as_of else session_to_scan(datetime.now(timezone.utc))
    try:
        return run_daily(as_of=day)
    except Exception as error:  # pylint: disable=broad-exception-caught
        _logger.exception('swing pullback scan for %s failed', day)
        return {'as_of': day.isoformat(), 'error': repr(error)}


def _schedule_swing_retry(as_of: str, attempt: int) -> None:
    try:
        swing_pullback_retry_task.apply_async((as_of, attempt), countdown=SWING_RETRY_SECONDS)
        _logger.warning('swing email for %s not sent, retry %d of %d in %d min', as_of, attempt, SWING_RETRIES,
                        SWING_RETRY_SECONDS // 60)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('could not schedule the swing retry for %s', as_of)


@app.task
def swing_pullback_scan_task() -> dict:
    """Scan + email after the daily sync; on stale data or a failed send, retry outside the chain."""
    _logger.info('swing_pullback_scan_task')
    # Never raise: this task sits in the middle of the daily chain, and an exception
    # would stop the Russell updates that follow it.
    from .services.swing_pullback import needs_retry  # pylint: disable=import-outside-toplevel
    outcome = _run_swing()
    if needs_retry(outcome) and outcome.get('as_of'):
        _schedule_swing_retry(outcome['as_of'], 1)
    return outcome


@app.task
def swing_pullback_retry_task(as_of: str, attempt: int) -> dict:
    """Retry an unsent session; the last failed attempt raises so the task shows as failed."""
    from .services.swing_pullback import needs_retry  # pylint: disable=import-outside-toplevel
    outcome = _run_swing(as_of)
    if not needs_retry(outcome):
        return outcome
    if attempt >= SWING_RETRIES:
        raise RuntimeError(f'swing email for {as_of} still not sent after {attempt} retries: {outcome}')
    _schedule_swing_retry(as_of, attempt + 1)
    return outcome


# Yahoo's daily bars are not final right after the close (volume keeps arriving for a while).
# The daily chain starts once these tickers' bars for the session stop changing between polls.
US_SETTLE_SENTINELS = ('AAPL', 'MSFT', 'NVDA', 'AMZN', 'GOOGL', 'META', 'AVGO', 'JPM', 'XOM', 'WMT')
US_SETTLE_POLL_SECONDS = 5 * 60
US_SETTLE_MAX_POLLS = 36  # then run anyway; the next day's update re-fetches and corrects these bars


@app.task
def run_us_daily_updates_task(wait_for_settled_bars: bool = True) -> bool:
    """Entry point of the US daily updates (beat, after the close; API).

    Waits until the session's daily bars have settled at the source (see
    ``wait_for_us_daily_bars_task``), then runs ``us_daily_chain``.
    """
    _logger.info('Starting daily updates (wait for settled bars: %s)', wait_for_settled_bars)
    if wait_for_settled_bars:
        wait_for_us_daily_bars_task.delay()
    else:
        us_daily_chain().apply_async()
    return True


@app.task
def wait_for_us_daily_bars_task(previous: Optional[dict] = None, polls: int = 0) -> dict:
    """Poll the sentinels' bars for the last closed session; start the chain when two polls agree.

    Settled = every sentinel has a bar for the session and its close and volume equal the previous
    poll's. Without settling after ``US_SETTLE_MAX_POLLS`` polls the chain runs anyway (logged as an
    error); the next day's update re-fetches the recent sessions.
    """
    trade_date = TradeCalendarShovel.get_instance().last_closed_trade_date()
    try:
        snapshot = MarketDataShovel.get_instance().daily_bar_snapshot(list(US_SETTLE_SENTINELS), trade_date) \
            if trade_date else {}
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('settle check for %s failed', trade_date)
        snapshot = {}
    complete = len(snapshot) == len(US_SETTLE_SENTINELS)
    settled = complete and snapshot == previous
    outcome = {'trade_date': trade_date, 'polls': polls, 'complete': complete, 'settled': settled}
    if settled or polls >= US_SETTLE_MAX_POLLS:
        if not settled:
            _logger.error('Daily bars for %s not settled after %d polls, running the daily chain anyway',
                          trade_date, polls)
        else:
            _logger.info('Daily bars for %s settled after %d polls, running the daily chain', trade_date, polls)
        us_daily_chain().apply_async()
        return outcome
    _logger.info('Daily bars for %s not settled yet (complete: %s), poll %d', trade_date, complete, polls + 1)
    wait_for_us_daily_bars_task.apply_async((snapshot, polls + 1), countdown=US_SETTLE_POLL_SECONDS)
    return outcome


def us_daily_chain():
    """The US daily updates in sequence: calendar, tickers, daily bars, indicators, breadth, swing scan."""
    return chain(
        # First update trade calendar
        update_us_trade_calendar_task.si(),

        update_ndx_tickers_task.si(),
        update_ndx_tickers_info_task.si(),
        update_ndx_tickers_daily_info_task.si(),
        update_ndx_intraday_bars_task.si(),

        # Then update all ticker lists and their info
        update_spx_tickers_task.si(),
        update_spx_tickers_info_task.si(),
        update_spx_tickers_daily_info_task.si(),
        update_spx_daily_ma_task.si(),
        # update market breadth
        update_spx_market_breadth_task.si(),

        # Index bars, then the swing pullback scan + email. Both need only the NDX/SPX
        # and index bars, so they run before the long Russell updates below.
        update_us_idxs_daily_info_task.si(),
        swing_pullback_scan_task.si(),
        # update spx intraday bars
        # update_spx_intraday_bars_task.si(),

        update_iwd_tickers_task.si(),
        update_iwd_tickers_info_task.si(),
        update_iwd_tickers_daily_info_task.si(),

        update_iwf_tickers_task.si(),
        update_iwf_tickers_info_task.si(),
        update_iwf_tickers_daily_info_task.si(),

        update_iwm_tickers_task.si(),
        update_iwm_tickers_info_task.si(),
        update_iwm_tickers_daily_info_task.si(),

        # Then update daily info for all tickers
        update_iw_daily_ma_task.si(),

        # update wedge pop/drop for all tickers
        update_wedge_pop_for_index_task.si(),
    )


@app.task
def update_hk_idxs_daily_info_task() -> bool:
    _logger.debug('update_hk_idxs_daily_info_task')
    mds: MarketDataShovel = MarketDataShovel.get_instance()
    return mds.update_ticker_daily_info('^HSI')


@app.task
def update_hk_trade_calendar_task() -> bool:
    _logger.debug('update_hk_trade_calendar_info_task')
    tcs: TradeCalendarShovel = TradeCalendarShovel.get_instance()
    return tcs.update_hk_trade_calendar()


@app.task
def run_hk_daily_updates_task() -> bool:
    _logger.debug('run_hk_daily_updates_task')
    task_chain = chain(
        update_hk_trade_calendar_task.si(),
        update_hk_idxs_daily_info_task.si(),
        update_hk_market_pe_task.si(),
    )
    task_chain.apply_async()
    return True


# --- Gemini CLI tasks ---

@app.task(
    bind=True,
    autoretry_for=(TimeoutError,),
    retry_kwargs={'max_retries': 2, 'countdown': 10},
    retry_backoff=True,
    time_limit=600,
    soft_time_limit=540,
)
def gemini_prompt_task(
    self,
    prompt: str,
    timeout_seconds: int = 300,
    model: Optional[str] = None,
    working_dir: Optional[str] = None,
) -> dict:
    """
    Celery task to run a Gemini CLI prompt.

    Returns a dict with keys: success, output, exit_code, error
    """
    _logger.info('[%s] Running gemini prompt (%d chars)', self.request.id, len(prompt))

    config = GeminiCLIConfig(
        timeout_seconds=timeout_seconds,
        working_dir=working_dir,
        model=model,
    )

    result: GeminiResult = run_gemini_prompt(prompt, config)

    if not result.success:
        _logger.error('[%s] Gemini prompt failed: %s', self.request.id, result.error)

    return {
        'success': result.success,
        'output': result.output,
        'exit_code': result.exit_code,
        'error': result.error,
    }


@app.task(
    bind=True,
    autoretry_for=(TimeoutError,),
    retry_kwargs={'max_retries': 2, 'countdown': 10},
    retry_backoff=True,
    time_limit=600,
    soft_time_limit=540,
)
def gemini_file_task(
    self,
    filepath: str,
    instruction: str,
    timeout_seconds: int = 300,
    model: Optional[str] = None,
) -> dict:
    """
    Celery task to run Gemini CLI against a specific file.
    Useful for code review, analysis, or generation tasks.
    """
    _logger.info('[%s] Running gemini on file: %s', self.request.id, filepath)

    config = GeminiCLIConfig(
        timeout_seconds=timeout_seconds,
        model=model,
    )

    result: GeminiResult = run_gemini_on_file(filepath, instruction, config)

    if not result.success:
        _logger.error('[%s] Gemini file task failed: %s', self.request.id, result.error)

    return {
        'success': result.success,
        'output': result.output,
        'exit_code': result.exit_code,
        'error': result.error,
    }


@app.task
def gemini_health_check_task() -> dict:
    """Check if Gemini CLI is properly configured and ready."""
    status = check_gemini_cli_ready()
    _logger.info('Gemini CLI health check: ready=%s', status['ready'])
    return status
