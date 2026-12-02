import asyncio
from unittest import TestCase
from unittest.mock import MagicMock, patch

from minerservice import tasks
from minerservice.api.v1 import tasks as api_tasks


class DailyUpdatesTaskTestCase(TestCase):

    @patch('minerservice.tasks.chain')
    def test_daily_chain_skips_automatic_wedge_pop_analysis(self, mock_chain):
        workflow = MagicMock()
        mock_chain.return_value = workflow

        self.assertTrue(tasks.run_us_daily_updates_task.run(wait_for_settled_bars=False))

        task_names = [signature.task for signature in mock_chain.call_args.args]
        self.assertIn(tasks.update_wedge_pop_for_index_task.name, task_names)
        self.assertNotIn(tasks.analyze_wedge_pop_task.name, task_names)
        self.assertEqual(task_names[-1], tasks.update_wedge_pop_for_index_task.name)
        # Index bars and the swing scan follow the SPX section, before the long Russell updates.
        order = [task_names.index(t.name) for t in (
            tasks.update_spx_tickers_daily_info_task, tasks.update_us_idxs_daily_info_task,
            tasks.swing_pullback_scan_task, tasks.update_iwd_tickers_task)]
        self.assertEqual(order, sorted(order))
        self.assertEqual(order[2], order[1] + 1)
        workflow.apply_async.assert_called_once_with()

    @patch('minerservice.api.v1.tasks.analyze_wedge_pop_task.delay')
    def test_manual_wedge_pop_analysis_remains_available(self, mock_delay):
        self.assertEqual(asyncio.run(api_tasks.analyze_wedge_pop()), 'GOOD')
        mock_delay.assert_called_once_with()


class SettledBarsGateTestCase(TestCase):
    SNAP = {t: [100.0, 1e6] for t in tasks.US_SETTLE_SENTINELS}

    def _run(self, snapshot, previous=None, polls=0):
        with patch('minerservice.tasks.TradeCalendarShovel') as tcs, \
                patch('minerservice.tasks.MarketDataShovel') as mds, \
                patch('minerservice.tasks.us_daily_chain') as daily_chain, \
                patch.object(tasks.wait_for_us_daily_bars_task, 'apply_async') as again:
            tcs.get_instance.return_value.last_closed_trade_date.return_value = '20261202'
            if isinstance(snapshot, Exception):
                mds.get_instance.return_value.daily_bar_snapshot.side_effect = snapshot
            else:
                mds.get_instance.return_value.daily_bar_snapshot.return_value = snapshot
            outcome = tasks.wait_for_us_daily_bars_task.run(previous, polls)
        return outcome, daily_chain, again

    def test_entry_point_waits_by_default(self):
        with patch.object(tasks.wait_for_us_daily_bars_task, 'delay') as wait, \
                patch('minerservice.tasks.us_daily_chain') as daily_chain:
            self.assertTrue(tasks.run_us_daily_updates_task.run())
        wait.assert_called_once_with()
        daily_chain.assert_not_called()

    def test_first_poll_waits_for_a_second_one(self):
        outcome, daily_chain, again = self._run(self.SNAP)
        self.assertFalse(outcome['settled'])
        daily_chain.assert_not_called()
        again.assert_called_once_with((self.SNAP, 1), countdown=tasks.US_SETTLE_POLL_SECONDS)

    def test_changed_volume_keeps_waiting(self):
        moved = {**self.SNAP, 'AAPL': [100.0, 1.1e6]}
        outcome, daily_chain, again = self._run(moved, previous=self.SNAP, polls=3)
        self.assertFalse(outcome['settled'])
        daily_chain.assert_not_called()
        again.assert_called_once_with((moved, 4), countdown=tasks.US_SETTLE_POLL_SECONDS)

    def test_equal_complete_polls_start_the_chain(self):
        outcome, daily_chain, again = self._run(self.SNAP, previous=self.SNAP, polls=2)
        self.assertTrue(outcome['settled'])
        daily_chain.return_value.apply_async.assert_called_once_with()
        again.assert_not_called()

    def test_missing_bar_is_never_settled(self):
        partial = {t: v for t, v in self.SNAP.items() if t != 'WMT'}
        outcome, daily_chain, _ = self._run(partial, previous=partial, polls=5)
        self.assertEqual((outcome['complete'], outcome['settled']), (False, False))
        daily_chain.assert_not_called()

    def test_gives_up_and_runs_after_the_last_poll(self):
        outcome, daily_chain, again = self._run(RuntimeError('yahoo down'), polls=tasks.US_SETTLE_MAX_POLLS)
        self.assertFalse(outcome['settled'])
        daily_chain.return_value.apply_async.assert_called_once_with()
        again.assert_not_called()
