"""Celery routing for the intel queues (no broker connection needed)."""
import unittest

from minerworkers import app


def queue_of(task_name: str) -> str:
    return app.amqp.router.route({}, task_name)['queue'].name


class QueueRoutingTest(unittest.TestCase):
    def test_ingest_tasks_route_to_ingest_queue(self):
        self.assertEqual(queue_of('intel.tasks.ingest.poll_x'), 'intel_ingest')

    def test_process_tasks_route_to_process_queue(self):
        self.assertEqual(queue_of('intel.tasks.process.embed'), 'intel_process')

    def test_other_intel_tasks_fall_back_to_process_queue(self):
        self.assertEqual(queue_of('intel.tasks.collect_x'), 'intel_process')

    def test_existing_routes_unchanged(self):
        self.assertEqual(queue_of('browserscraper.tasks.x'), 'browserscraper')
        self.assertEqual(queue_of('marketbreadth.tasks.x'), 'minerservice')


if __name__ == '__main__':
    unittest.main()
