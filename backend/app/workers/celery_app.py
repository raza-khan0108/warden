from celery import Celery

from app.config import get_settings

_settings = get_settings()
celery_app = Celery("warden", broker=_settings.redis_url, include=["app.workers.tasks"])
celery_app.conf.task_always_eager = _settings.celery_eager
celery_app.conf.task_acks_late = True
celery_app.conf.worker_prefetch_multiplier = 1
# Rate-limited embedding makes ingestion jobs slow (~10+ min): allow up to 1h, and keep the
# broker visibility timeout above that so acks_late tasks are not redelivered mid-run.
if celery_app.conf.task_soft_time_limit is None:
    celery_app.conf.task_soft_time_limit = 3300
if celery_app.conf.task_time_limit is None:
    celery_app.conf.task_time_limit = 3600
celery_app.conf.broker_transport_options = {
    **(celery_app.conf.broker_transport_options or {}),
    "visibility_timeout": 7200,
}
