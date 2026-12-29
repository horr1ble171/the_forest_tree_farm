"""UTF-8 JSON Lines transport and session state for the portable desktop host.

Only the main loop touches the controller and settings. Pipe threads never use
Windows input or game memory. A stalled UI can miss frames but cannot stall a tick.
"""
from collections import deque
import json
import math
import os
from pathlib import Path
import queue
import threading
import time

from bot import MODE_NEAREST, MODE_RINGS, SELECTION_LABELS
from hotkey_catalog import DEFAULT_KEYS, VIRTUAL_KEYS
from overlay import hud_status, stop_reason, tree_label
from telemetry import BotTelemetry
from threats import ThreatMap


MODES = {'rings': MODE_RINGS, 'nearest': MODE_NEAREST}
DEFAULT_SETTINGS = dict(
    mode='rings', overlay=True, esp=True, far=False, panel=True, bars=True,
    target=True, enemies=True, position='tl', scale=100, opacity=90,
    radius=240, ringWidth=12, staminaMin=10, staminaResume=18, enemyRadius=25,
    keys=DEFAULT_KEYS,
)
LIMITS = dict(scale=(75, 150), opacity=(50, 100), radius=(24, 240), ringWidth=(4, 40),
              staminaMin=(10, 40), staminaResume=(11, 80), enemyRadius=(25, 60))
AXES = {80: 'Топор из самолёта', 86: 'Ржавый топор', 87: 'Самодельный топор',
        88: 'Современный топор', 138: 'Ледоруб'}


def updated_settings(current, patch):
    """Validate the entire patch before applying it, including swaps of two keys."""
    if not isinstance(patch, dict) or patch.keys() - DEFAULT_SETTINGS.keys():
        raise ValueError('Неизвестный параметр')
    result = current.copy()
    for key, value in patch.items():
        if key == 'keys':
            valid = (isinstance(value, dict) and value.keys() == DEFAULT_KEYS.keys()
                     and all(isinstance(v, str) and v in VIRTUAL_KEYS for v in value.values())
                     and len(set(value.values())) == len(value))
        elif key == 'mode':
            valid = isinstance(value, str) and value in MODES
        elif key == 'position':
            valid = value in ('tl', 'tr', 'bl', 'br')
        elif key in LIMITS:
            low, high = LIMITS[key]
            valid = type(value) is int and low <= value <= high
        else:
            valid = type(value) is bool
        if not valid:
            raise ValueError(f'Некорректное значение параметра {key}')
        result[key] = value
    result['staminaResume'] = max(result['staminaMin'] + 1, result['staminaResume'])
    return result


class JsonLines:
    """Bounded input queue and a single replaceable pending frame on stdout."""

    def __init__(self, stdin, stdout):
        self.commands = queue.Queue(maxsize=256)
        self.frames = queue.Queue(maxsize=1)
        self.disconnected = threading.Event()
        self.wake = threading.Event()
        # Use raw descriptors. A daemon blocked in buffered readline at shutdown
        # can otherwise prevent CPython from closing stdin.
        self.writer = threading.Thread(target=self._write, args=(stdout,), daemon=True)
        self.writer.start()
        threading.Thread(target=self._read, args=(stdin,), daemon=True).start()

    def _read(self, fd):
        pending = b''
        try:
            while chunk := os.read(fd, 4096):
                *lines, pending = (pending + chunk).split(b'\n')
                if len(pending) > 16384:
                    break
                for line in lines:
                    if not line.strip():
                        continue
                    try:
                        command = json.loads(line.decode('utf-8-sig'))
                    except (ValueError, RecursionError):
                        command = None
                    self.commands.put_nowait((time.monotonic(), command))
                    self.wake.set()
        except (OSError, queue.Full):
            pass
        finally:
            self.disconnected.set()
            self.wake.set()

    def _write(self, fd):
        try:
            while (frame := self.frames.get()) is not None:
                data = json.dumps(frame, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
                buf = memoryview((data + '\n').encode('utf-8', errors='replace'))
                while buf:
                    buf = buf[os.write(fd, buf):]
        except (OSError, TypeError, ValueError):
            self.disconnected.set()
            self.wake.set()

    def send(self, frame):
        try:
            self.frames.get_nowait()
        except queue.Empty:
            pass
        self.frames.put_nowait(frame)

    def close(self):
        try:
            self.frames.put(None, timeout=.2)
            self.writer.join(.2)
        except queue.Full:
            pass


def read_in_background(read, on_progress, pump):
    """Keep the Windows message pump and commands live during long read-only scans."""
    messages = queue.SimpleQueue()

    def worker():
        try:
            result = read(lambda text: messages.put(('progress', text)))
        except Exception as exc:
            messages.put(('error', exc))
        else:
            messages.put(('result', result))

    threading.Thread(target=worker, daemon=True, name='world-scan').start()
    while True:
        pump()
        try:
            kind, value = messages.get(timeout=.05)
        except queue.Empty:
            continue
        if kind == 'result':
            return value
        if kind == 'error':
            raise value
        on_progress(value)


class DesktopTelemetry(BotTelemetry):
    def __init__(self, desktop):
        self.desktop = desktop
        super().__init__(desktop.directory / 'logs')

    def emit(self, event, now=None, **data):
        super().emit(event, now, **data)
        self.desktop.observe(event, data)


def finite(value):
    return round(value, 2) if isinstance(value, (int, float)) and math.isfinite(value) else None


class DesktopBridge:
    def __init__(self, pipe, directory):
        self.pipe = pipe
        self.directory = Path(directory)
        self.path = self.directory / 'settings.json'
        self.events = deque(maxlen=60)
        self.closed = False
        self.visible = True
        self.pending_until = 0.
        self.rescan = False
        self.cuts = 0
        self.elapsed = 0.
        self.run_started = None
        self.next_frame = 0.
        self.phase = 'waiting'
        self.status = 'Ожидаю запуск The Forest'
        self.hwnd = 0
        self.settings = DEFAULT_SETTINGS.copy()
        try:
            self.settings = updated_settings(self.settings, json.loads(self.path.read_text(encoding='utf-8-sig')))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            self.event('Не удалось прочитать настройки. Использую стандартные значения', 'warn')

    @property
    def selection_mode(self):
        return MODES[self.settings['mode']]

    def event(self, text, kind='info'):
        self.events.appendleft(dict(time=time.strftime('%H:%M:%S'), text=text[:240], kind=kind))
        self.next_frame = 0.

    def observe(self, event, data):
        if event == 'game_connected':
            self.event('Игра обнаружена')
        elif event == 'game_disconnected':
            self.event('Игра закрыта', 'warn')
        elif event == 'reader_ready':
            self.event(f"Мир загружен. Найдено деревьев — {data['trees']}")
        elif event == 'reader_init_error':
            self.event('Ожидаю загрузку мира. ' + data['error'], 'warn')
        elif event == 'world_rescan':
            self.event('Обновляю список деревьев')
        elif event == 'run_start':
            self.run_started = time.monotonic()
            self.event('Рубка запущена. ' + SELECTION_LABELS[self.selection_mode])
        elif event == 'run_stop':
            if self.run_started is not None:
                self.elapsed += time.monotonic() - self.run_started
                self.run_started = None
            self.event(data['reason'], 'info' if data['reason'].startswith('Остановлен вручную') else 'warn')
        elif event == 'selection_mode_changed':
            suffix = ' со следующей цели' if data['pending'] else ''
            self.event(SELECTION_LABELS[data['selection_mode']] + suffix)
        elif event == 'fall_confirmed':
            self.cuts += 1
            self.event(f'Дерево срублено. Всего за сеанс — {self.cuts}', 'cut')
        elif event == 'stamina_wait':
            self.event('Восстанавливаю выносливость')
        elif event == 'stamina_resume':
            self.event('Выносливость восстановлена. Продолжаю рубку')
        elif event == 'evade_start':
            self.event('Враг рядом. Отхожу на безопасное расстояние', 'warn')
        elif event == 'evade_end' and data['outcome'] == 'clear':
            self.event('Опасность миновала')
        elif event == 'target_unsafe':
            self.event('Рядом с целью враг. Ищу другое дерево', 'warn')

    def patch(self, patch):
        try:
            settings = updated_settings(self.settings, patch)
        except ValueError as exc:
            self.event(str(exc), 'warn')
            return
        if settings == self.settings:
            return
        self.settings = settings
        self.next_frame = 0.
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix('.tmp')
            temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding='utf-8')
            temp.replace(self.path)
        except OSError:
            self.event('Не удалось сохранить настройки. Изменения действуют до выхода', 'warn')

    def configure(self, bot):
        s = self.settings
        if bot.selection_mode != self.selection_mode:
            bot.toggle_selection_mode()
        bot.toggle_key = s['keys']['toggle']
        bot.far_search_radius = s['radius']
        bot.ring_width_m = s['ringWidth']
        bot.chop_stamina_min = s['staminaMin']
        bot.chop_stamina_resume = s['staminaResume']
        # Keep the original margins between avoiding a tree, routing around
        # enemies, retreating and resuming when the user expands the radius.
        delta = s['enemyRadius'] - ThreatMap.tree_radius
        for field in ('tree_radius', 'path_radius', 'flee_radius', 'resume_radius'):
            setattr(bot.threats, field, getattr(ThreatMap, field) + delta)

    def set_phase(self, phase, status='', hwnd=0):
        if (phase, status, hwnd) != (self.phase, self.status, self.hwnd):
            self.next_frame = 0.
        if phase != 'ready' or self.hwnd != hwnd:
            self.pending_until = 0.
            self.rescan = False
        self.phase, self.status, self.hwnd = phase, status, int(hwnd or 0)

    def command(self, received, message, bot):
        self.next_frame = 0.
        action = message.get('type') if isinstance(message, dict) else None
        if action == 'shutdown':
            self.closed = True
        elif action == 'settings':
            self.patch(message.get('patch'))
        elif action == 'stop':
            self.pending_until = 0.
            if bot and bot.enabled:
                bot.stop('Остановлен вручную')
        elif action in ('start', 'rescan'):
            if self.phase != 'ready' or bot is None or not self.hwnd:
                self.event('Сначала загрузите сохранение в The Forest', 'warn')
            elif action == 'rescan':
                self.rescan = True
            elif not bot.enabled:
                # The deadline starts when bytes arrive, even during a slow scan.
                self.pending_until = received + 8.
        elif action == 'visibility':
            self.visible = message.get('visible') is not False
        elif action != 'sync':
            self.event('Не удалось распознать команду', 'warn')

    def poll(self, bot=None):
        self.pipe.wake.clear()
        while not self.closed:
            try:
                received, command = self.pipe.commands.get_nowait()
            except queue.Empty:
                break
            self.command(received, command, bot)
        if self.pipe.disconnected.is_set():
            self.closed = True
            self.pending_until = 0.
        self.expire_start()

    def expire_start(self):
        if self.pending_until and time.monotonic() >= self.pending_until:
            self.pending_until = 0.
            self.event('Запуск отменён. Окно игры не получило фокус за 8 секунд', 'warn')

    def take_start(self, focused):
        self.expire_start()
        if not self.pending_until or not focused or self.closed or self.pipe.disconnected.is_set():
            return False
        self.pending_until = 0.
        return True

    def publish(self, bot=None, st=None):
        now = time.monotonic()
        if now < self.next_frame:
            return
        self.next_frame = now + (.25 if self.visible else 1.)
        st = st if self.phase == 'ready' and st else {}
        enabled = bool(bot and bot.enabled)
        pos = st.get('pos')
        target = bot.target_pos if enabled and bot.target_o else None
        distance = math.hypot(pos[0] - target[0], pos[2] - target[2]) if pos and target else None
        enemies = nearest = None
        scan = st.get('enemy_scan')
        if pos and scan and scan.get('status') == 'ready':
            # The bot's own map is not updated while disabled.
            threats = ThreatMap()
            threats.update(scan)
            enemies = len(threats.enemies)
            nearest = finite(threats.nearest(pos))
        elapsed = self.elapsed + (now - self.run_started if self.run_started is not None else 0.)
        status = self.status
        if self.phase == 'ready':
            status = hud_status(st, bot) if enabled else (stop_reason(bot.last_stop_reason) or 'Готов к запуску')
        if self.pending_until:
            status = 'Переключитесь в окно игры для запуска'
        mode = bot.active_selection_mode if bot else self.selection_mode
        self.pipe.send(dict(
            type='state', phase=self.phase, hwnd=self.hwnd, enabled=enabled,
            pending=bool(self.pending_until), status=status, action=bot.state if enabled else 'IDLE',
            hp=finite(st.get('hp')), stamina=finite(st.get('stamina')),
            item=AXES.get(st.get('item_id'), st.get('item_name') or ''), axe=bool(st.get('is_axe')),
            cuts=self.cuts, elapsed=int(elapsed), distance=finite(distance),
            tree=tree_label(bot) if target else '',
            ring=(bot.target_selection or {}).get('ring') if target else None,
            swings=bot.swings if target else 0, enemies=enemies, nearestEnemy=nearest,
            activeMode='rings' if mode == MODE_RINGS else 'nearest',
            settings=self.settings, events=list(self.events),
        ))

    def fail(self, reason):
        self.event(reason, 'error')
        self.set_phase('error', reason)
        self.publish()

    def run_test(self):
        """Real pipes and settings, no game lookup, hooks, overlay or input."""
        while not self.closed:
            self.poll()
            self.publish()
            if not self.closed:
                self.pipe.wake.wait(.25)
