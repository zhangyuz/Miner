import asyncio
import os
from unittest import TestCase
from unittest.mock import MagicMock, patch

from dataminer import SettledBars
from fastapi import FastAPI
from fastapi.testclient import TestClient
from minerservice import setup_periodic_tasks, tasks
from minerservice.api.v1 import diagnostics, tasks as api_tasks

# Outside Docker the Celery settings point at the production RabbitMQ.
os.environ['CELERY_BROKER_URL'] = 'amqp://a-test-must-not-publish.invalid//'


class BrokerTestCase(TestCase):

    def test_a_task_that_a_test_forgot_to_patch_reaches_no_broker(self):
        self.assertEqual(tasks.app.connection_for_write().hostname, 'a-test-must-not-publish.invalid')


class DailyUpdatesTaskTestCase(TestCase):

    @patch('minerservice.tasks.chain')
    def test_daily_chain_skips_automatic_wedge_pop_analysis(self, mock_chain):
        workflow = MagicMock()
        mock_chain.return_value = workflow

        self.assertTrue(tasks.run_us_daily_updates_task.run())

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

    @patch('minerservice.tasks.Indicators.get_instance')
    @patch('minerservice.tasks.MarketDataShovel.get_instance')
    def test_settling_bars_recomputes_averages_of_changed_closes_only(self, shovel, indicators):
        settle = shovel.return_value.settle_us_daily_bars
        settle.return_value = SettledBars(corrected=3, reclosed=['AME'], unresolved=['GONE'])
        self.assertEqual(tasks.settle_us_daily_bars_task.run(),
                         {'corrected': 3, 'reclosed': ['AME'], 'unresolved': ['GONE']})
        settle.assert_called_once_with(sessions=3)
        indicators.return_value.update_indicators_for_tickers.assert_called_once_with(['AME'])

    @patch('minerservice.is_prod', return_value=True)
    def test_bars_settle_on_the_morning_after_each_session(self, _):
        sender = MagicMock()
        setup_periodic_tasks(sender)
        when = {c.kwargs['name']: c.args[0] for c in sender.add_periodic_task.call_args_list}['us-daily-bars-settle-0700']
        self.assertEqual((when.hour, when.minute, when.day_of_week), ({7}, {0}, {2, 3, 4, 5, 6}))

    @patch('minerservice.tasks.MarketDataShovel.get_instance')
    def test_index_step_fetches_spy_and_qqq(self, mock_instance):
        mds = mock_instance.return_value
        mds.update_ticker_daily_info.return_value = True

        self.assertTrue(tasks.update_us_idxs_daily_info_task.run())

        called = [c.args[0] for c in mds.update_ticker_daily_info.call_args_list]
        self.assertEqual(called, ['^SPX', '^NDX', '^RUT', 'SPY', 'QQQ'])

    @patch('minerservice.tasks.MarketDataShovel.get_instance')
    def test_index_step_reports_any_failure(self, mock_instance):
        mock_instance.return_value.update_ticker_daily_info.side_effect = lambda t: t != 'QQQ'
        self.assertFalse(tasks.update_us_idxs_daily_info_task.run())

    @patch('minerservice.api.v1.tasks.analyze_wedge_pop_task.delay')
    def test_manual_wedge_pop_analysis_remains_available(self, mock_delay):
        self.assertEqual(asyncio.run(api_tasks.analyze_wedge_pop()), 'GOOD')
        mock_delay.assert_called_once_with()


class TaskAddressTestCase(TestCase):

    def setUp(self):
        app = FastAPI()
        for router in (api_tasks.router, diagnostics.router):
            app.include_router(router)
        self.app, self.client = app, TestClient(app, base_url='http://localhost:3080')
        for name in ('minerservice.api.v1.tasks.update_market_pe_task.delay',
                     'minerservice.api.v1.diagnostics.get_websocket_manager'):
            patcher = patch(name, return_value=None)
            setattr(self, name.rsplit('.', 1)[1], patcher.start())
            self.addCleanup(patcher.stop)

    def test_opening_an_address_starts_nothing(self):
        acting = {path for path in self.app.openapi()['paths'] if path.startswith('/tasks/') or '/cleanup_' in path}
        self.assertEqual(len(acting), 23)
        self.assertEqual({path for path in acting if self.client.get(path).status_code != 405}, set())
        self.delay.assert_not_called()
        self.get_websocket_manager.assert_not_called()

    def test_a_script_and_the_page_of_the_service_start_a_task(self):
        for headers in ({}, {'Sec-Fetch-Site': 'same-origin'}, {'Sec-Fetch-Site': 'none'}):
            with self.subTest(headers):
                self.delay.reset_mock()
                self.assertEqual(self.client.post('/tasks/update_market_pe', headers=headers).json(), 'GOOD')
                self.delay.assert_called_once_with()

    def test_the_page_of_another_site_or_a_foreign_host_name_starts_nothing(self):
        for path in ('/tasks/update_market_pe', '/diagnostics/cleanup_subscriptions'):
            for headers, status in (({'Sec-Fetch-Site': 'cross-site'}, 403), ({'Sec-Fetch-Site': 'same-site'}, 403),
                                    ({'Host': 'evil.example'}, 400)):
                with self.subTest(path, **headers):
                    self.assertEqual(self.client.post(path, headers=headers).status_code, status)
        self.delay.assert_not_called()
        self.get_websocket_manager.assert_not_called()
