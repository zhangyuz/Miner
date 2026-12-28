"""Celery routing for the intel queues (no broker connection needed)."""
import unittest

from minerworkers import app

from intel.tasks._stage import hard_time_limit_s


def queue_of(task_name: str) -> str:
    return app.amqp.router.route({}, task_name)['queue'].name


class QueueRoutingTest(unittest.TestCase):
    def test_ingest_tasks_route_to_ingest_queue(self):
        self.assertEqual(queue_of('intel.tasks.ingest.poll_x'), 'intel_ingest')

    def test_process_tasks_route_to_process_queue(self):
        self.assertEqual(queue_of('intel.tasks.process.embed'), 'intel_process')

    def test_other_intel_tasks_fall_back_to_process_queue(self):
        self.assertEqual(queue_of('intel.tasks.collect_x'), 'intel_process')

    def test_the_broker_waits_longer_for_the_media_worker_than_its_longest_task(self):
        """RabbitMQ closes a connection that leaves a message unacknowledged for 30 minutes, and a worker holds the next
        message while it works on one."""
        queue = app.amqp.queues['intel_media']
        longest = max(hard_time_limit_s(stage) for stage in ('video_speech', 'video_summaries'))
        self.assertGreater(queue.queue_arguments['x-consumer-timeout'], longest * 1000)

    def test_existing_routes_unchanged(self):
        self.assertEqual(queue_of('browserscraper.tasks.x'), 'browserscraper')
        self.assertEqual(queue_of('marketbreadth.tasks.x'), 'minerservice')


if __name__ == '__main__':
    unittest.main()
