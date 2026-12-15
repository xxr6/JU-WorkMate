import os
from pathlib import Path

from app.core.config import PROJECT_ROOT, load_settings
from app.workers.tasks import build_celery

app = build_celery(load_settings(Path(os.environ.get("JWM_ENV_FILE", PROJECT_ROOT / ".env.local"))))
