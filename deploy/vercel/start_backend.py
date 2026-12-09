"""Copy the build-time index into the function's writable temporary filesystem."""
from pathlib import Path
import os
import shutil

index = Path('/tmp/guia-social/index')
if not index.exists():
    index.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree('/app/index', index)
os.environ['VECTOR_DB_PATH'] = str(index)
os.environ['AUDIO_LIMIT_DB'] = '/tmp/guia-social/audio_limits.sqlite3'
os.environ['LOG_DIR'] = '/tmp/guia-social/logs'
os.execvp('uvicorn', ['uvicorn', 'main:app', '--app-dir', 'Back-end', '--host',
                      '0.0.0.0', '--port', os.getenv('PORT', '80'), '--no-access-log'])
