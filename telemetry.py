"""Local, append-only runtime diagnostics. No network, screenshots or raw memory dumps."""
from datetime import datetime
import json
import math
from pathlib import Path
import time
import uuid


class BotTelemetry:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else Path(__file__).with_name('logs')
        self.session = uuid.uuid4().hex[:12]
        self.path = self.directory / f'forest_bot_{datetime.now().strftime("%Y%m%d_%H%M%S")}_{self.session}.jsonl'
        self.file = None
        self.sequence = 0
        self.closed = False
        self.error_reported = False
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            # Unique file per launch. Flush each complete JSON record, so past
            # observations survive even if the script is closed unexpectedly.
            self.file = self.path.open('x', encoding='utf-8', buffering=1)
            self.emit('session_start', schema=1, app='forest_farm')
        except OSError as e:
            self._report(e)

    def _report(self, exc):
        if not self.error_reported:
            print(f'[LOG] Журнал недоступен: {exc}. Бот продолжит работу без журнала.')
            self.error_reported = True

    def emit(self, event, now=None, **data):
        if not self.file or self.closed:
            return
        self.sequence += 1
        rec = {'event': event, 'session_id': self.session, 'seq': self.sequence,
               'ts': round(time.time() if now is None else now, 3), **data}
        def clean(value):
            if isinstance(value, float) and not math.isfinite(value):
                return None
            if isinstance(value, dict):
                return {str(k):clean(v) for k,v in value.items()}
            if isinstance(value,(tuple,list)):
                return [clean(v) for v in value]
            return value
        try:
            self.file.write(json.dumps(clean(rec), ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n')
            self.file.flush()
        except (OSError, ValueError, TypeError) as exc:
            self._report(exc)
            # Keep failures local; logging must never affect character control.
            try:
                self.file.close()
            except OSError:
                pass
            self.file = None

    def close(self):
        if self.closed:
            return
        self.emit('session_end')
        self.closed = True
        if self.file:
            try:
                self.file.close()
            except OSError as exc:
                self._report(exc)
            self.file = None
