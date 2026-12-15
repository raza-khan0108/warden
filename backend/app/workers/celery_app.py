import logging

from celery import Celery
from celery.signals import worker_ready

from app.config import get_settings
from app.mcp.redact import install_log_redaction, register_configured_secrets
from app.safety import assert_boot_safe

# Runs at import, i.e. at worker start (and API start via task imports): fail before consuming.
assert_boot_safe()
register_configured_secrets()
install_log_redaction()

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


celery_app.conf.beat_schedule = {
    "sweep-stuck": {
        "task": "warden.sweep_stuck",
        "schedule": float(max(60, _settings.sweep_interval_seconds)),
    },
}


@worker_ready.connect
def _reap_on_worker_ready(**_kwargs) -> None:
    """A restarted worker means any `running` job from the previous one is dead: sweep."""
    try:
        from app.db import SessionLocal
        from app.services.jobs import reap_stuck_jobs
        from app.services.pr_reviews import reap_stuck_reviews

        with SessionLocal() as db:
            reap_stuck_jobs(db)
            reap_stuck_reviews(db)
    except Exception:  # noqa: BLE001 - never block worker startup
        logging.getLogger(__name__).exception("stuck-job sweep on worker_ready failed")
