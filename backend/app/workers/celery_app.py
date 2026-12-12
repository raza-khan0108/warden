from celery import Celery

from app.config import get_settings

celery_app = Celery("warden", broker=get_settings().redis_url)
