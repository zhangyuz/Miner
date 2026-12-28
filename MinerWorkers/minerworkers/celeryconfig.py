"""Celery settings of every Miner worker. ``task_routes`` patterns match in order, so the catch-all
``intel.*`` comes after the specific intel routes. ``x-consumer-timeout``: RabbitMQ closes a connection that leaves a
message unacknowledged for 30 minutes, and a worker holds its next message while it works on a longer task."""
from detonator import is_in_docker
from kombu import Queue

result_serializer = 'json'

rmq_host = 'rabbitmq' if is_in_docker() else '127.0.0.1'
redis_host = 'redis' if is_in_docker() else '127.0.0.1'

broker_url = f'amqp://miner:12qw@{rmq_host}:5672//'
result_backend = f'redis://miner:12qw@{redis_host}:6379/0'

timezone = 'America/Toronto'

worker_redirect_stdouts = False
worker_log_format = '[%(asctime)s: %(levelname)s/%(processName)s] %(name)s:%(funcName)s-> %(message)s'

broker_connection_retry_on_startup = True
broker_connection_retry = True
broker_connection_max_retries = 100
broker_connection_retry_delay = 5.0

task_queues = (
    Queue('minerservice'),
    Queue('browserscraper'),
    Queue('maintainer'),
    Queue('intel_ingest'),
    Queue('intel_process'),
    Queue('intel_media', queue_arguments={'x-consumer-timeout': 3 * 3600 * 1000}),
)

task_routes = {
    'marketbreadth.tasks.*': {'queue': 'minerservice'},
    'minerservice.tasks.*': {'queue': 'minerservice'},
    'browserscraper.tasks.*': {'queue': 'browserscraper'},
    'maintainer.tasks.*': {'queue': 'maintainer'},
    'intel.tasks.process.check_health': {'queue': 'intel_ingest'},
    'intel.tasks.process.discord_posts': {'queue': 'intel_ingest'},
    'intel.tasks.ingest.*': {'queue': 'intel_ingest'},
    'intel.tasks.media.*': {'queue': 'intel_media'},
    'intel.tasks.process.*': {'queue': 'intel_process'},
    'intel.*': {'queue': 'intel_process'},
}
