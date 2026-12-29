"""
Симуляция ввода мыши и клавиатуры через SendInput.
Гарантирует отпускание всех зажатых клавиш и кнопок при остановке/выходе.
"""
import atexit
import ctypes
import ctypes.wintypes as w
from contextlib import contextmanager

# Своя таблица сигнатур. В overlay.py используются другие классы RECT и POINT.
u32 = ctypes.WinDLL('user32', use_last_error=True)

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
KEYEVENTF_KEYUP = 0x0002
INPUT_KEYBOARD = 1
INPUT_MOUSE = 0

VK_W = 0x57
VK_A = 0x41
VK_S = 0x53
VK_D = 0x44
VK_SPACE = 0x20

MOVE_VKS = [
    (VK_W, 'W'), (VK_A, 'A'), (VK_S, 'S'), (VK_D, 'D'),
    (0x26, 'Up'), (0x28, 'Down'), (0x25, 'Left'), (0x27, 'Right'),
    (VK_SPACE, 'Space'),
]
MOVE_CODES = frozenset(vk for vk, _ in MOVE_VKS)
MOVEMENT_HOTKEY_GRACE = 0.35

SAFETY_RELEASE_VKS = [VK_W, VK_A, VK_S, VK_D, VK_SPACE, 0x10]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', w.LONG), ('dy', w.LONG), ('mouseData', w.DWORD),
        ('dwFlags', w.DWORD), ('time', w.DWORD), ('dwExtraInfo', ctypes.c_void_p),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', w.WORD), ('wScan', w.WORD), ('dwFlags', w.DWORD),
        ('time', w.DWORD), ('dwExtraInfo', ctypes.c_void_p),
    ]


class _INPUT_U(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ('u',)
    _fields_ = [('type', w.DWORD), ('u', _INPUT_U)]


assert ctypes.sizeof(INPUT) == 40, f'Неверный размер INPUT: {ctypes.sizeof(INPUT)}'

u32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
u32.SendInput.restype = w.UINT
u32.MapVirtualKeyW.argtypes = [w.UINT, w.UINT]
u32.MapVirtualKeyW.restype = w.UINT
u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
u32.GetAsyncKeyState.restype = ctypes.c_short
u32.GetForegroundWindow.argtypes = []
u32.GetForegroundWindow.restype = w.HWND
u32.IsIconic.argtypes = [w.HWND]
u32.IsIconic.restype = w.BOOL
u32.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
u32.GetClientRect.restype = w.BOOL
u32.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
u32.ClientToScreen.restype = w.BOOL
u32.GetCursorPos.argtypes = [ctypes.POINTER(w.POINT)]
u32.GetCursorPos.restype = w.BOOL
u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
u32.SetCursorPos.restype = w.BOOL
u32.GetSystemMetrics.argtypes = [ctypes.c_int]
u32.GetSystemMetrics.restype = ctypes.c_int
u32.GetClipCursor.argtypes = [ctypes.POINTER(w.RECT)]
u32.GetClipCursor.restype = w.BOOL
u32.ClipCursor.argtypes = [ctypes.POINTER(w.RECT)]
u32.ClipCursor.restype = w.BOOL
if hasattr(u32, 'SetThreadDpiAwarenessContext'):
    u32.SetThreadDpiAwarenessContext.argtypes = [w.HANDLE]
    u32.SetThreadDpiAwarenessContext.restype = w.HANDLE


class CursorGuardError(RuntimeError):
    """Нельзя гарантировать ввод внутри активного окна игры."""


@contextmanager
def _screen_pixels():
    # Временно используем физические координаты монитора, не меняя DPI оверлея.
    set_dpi = getattr(u32, 'SetThreadDpiAwarenessContext', None)
    previous = set_dpi(-3) if set_dpi else None  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE
    try:
        yield
    finally:
        if previous:
            set_dpi(previous)


class GameCursor:
    """Ограничение системного указателя на время автоуправления в игре."""

    def __init__(self):
        self.hwnd = None
        self._owned = None
        self.fallback = False

    @staticmethod
    def _clip():
        rc = w.RECT()
        if u32.GetClipCursor(ctypes.byref(rc)):
            return rc.left, rc.top, rc.right, rc.bottom
        return None

    @staticmethod
    def _bounds(hwnd):
        rc = w.RECT()
        if not u32.GetClientRect(hwnd, ctypes.byref(rc)):
            raise CursorGuardError('Не удалось прочитать размеры окна игры')
        a, b = w.POINT(rc.left, rc.top), w.POINT(rc.right, rc.bottom)
        if (not u32.ClientToScreen(hwnd, ctypes.byref(a))
                or not u32.ClientToScreen(hwnd, ctypes.byref(b))
                or b.x - a.x < 50 or b.y - a.y < 50):
            raise CursorGuardError('Недоступна игровая область окна')
        return a.x, a.y, b.x, b.y

    @staticmethod
    def _check_focus(hwnd):
        if not hwnd or u32.GetForegroundWindow() != hwnd or u32.IsIconic(hwnd):
            raise CursorGuardError('Окно игры потеряло фокус')

    @staticmethod
    def _inside(clip, client):
        x, y, right, bottom = clip
        return (client[0] <= x < right <= client[2]
                and client[1] <= y < bottom <= client[3])

    @staticmethod
    def _desktop():
        # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN.
        x, y, width, height = (u32.GetSystemMetrics(i) for i in range(76, 80))
        return x, y, x + width, y + height

    @staticmethod
    def _position():
        point = w.POINT()
        if not u32.GetCursorPos(ctypes.byref(point)):
            raise CursorGuardError('Не удалось проверить положение курсора')
        return point.x, point.y

    def _guard_position(self, hwnd, client, current, dx, dy, click):
        left, top, right, bottom = client
        x, y = self._position()
        if click and not (left <= x < right and top <= y < bottom):
            raise CursorGuardError('Курсор за пределами игры, клик отменён')

        def safe(x, y):
            # Запас у края и по направлению шага с учётом ускорения указателя.
            return (left + 16 <= x < right - 16 and top + 16 <= y < bottom - 16
                    and left + 8 <= x + 2*dx < right - 8 and top + 8 <= y + 2*dy < bottom - 8)

        if safe(x, y):
            return
        cx, cy = (left + right) // 2, (top + bottom) // 2
        if not (current[0] <= cx < current[2] and current[1] <= cy < current[3] and safe(cx, cy)):
            raise CursorGuardError('Нет безопасного места для поворота камеры')
        self._check_focus(hwnd)
        if not u32.SetCursorPos(cx, cy) or not safe(*self._position()):
            raise CursorGuardError('Не удалось вернуть курсор внутрь игры')

    def ensure(self, hwnd, *, click=False, dx=0, dy=0):
        """Перепроверяем захват даже если игра сама сбросила ClipCursor между кадрами."""
        self._check_focus(hwnd)
        with _screen_pixels():
            client = self._bounds(hwnd)
            left, top, right, bottom = client
            bounds = (left + 8, top + 8, right - 8, bottom - 8)
            current = self._clip()
            if current is None:
                raise CursorGuardError('Не удалось проверить ограничение курсора')
            if current != self._owned:
                self._owned = None
            # Не расширяем более узкий захват Unity и не снимаем его при выходе.
            if not self._inside(current, client) or (self._owned is not None and current != bounds):
                self._check_focus(hwnd)
                # Не меняем чужой ClipCursor. При отказе Windows проверяем
                # координаты перед каждой командой до снятия управления.
                if not self.fallback and (self._owned or current == self._desktop()):
                    if u32.ClipCursor(ctypes.byref(w.RECT(*bounds))):
                        self._owned = bounds
                        current = self._clip()
                        if current is None:
                            raise CursorGuardError('Не удалось проверить ограничение курсора')
                if not self._inside(current, client):
                    self.fallback = True
                    self._guard_position(hwnd, client, current, dx, dy, click)
            if click:
                x, y = self._position()
                if not (left <= x < right and top <= y < bottom):
                    raise CursorGuardError('Курсор за пределами игры, клик отменён')
            self._check_focus(hwnd)
            self.hwnd = hwnd

    def release(self):
        self.hwnd = None
        self.fallback = False
        if self._owned is None:
            return
        with _screen_pixels():
            current = self._clip()
            if current is not None and current != self._owned:
                self._owned = None
            elif u32.ClipCursor(None):
                self._owned = None


def is_key_physically_down(vk):
    return bool(u32.GetAsyncKeyState(vk) & 0x8000)


class InputController:
    def __init__(self):
        self.cursor = GameCursor()
        self.keys_down = set()
        self.lmb_down = False
        self.send_failures = 0
        self.send_ok_count = 0
        self._last_released = {}
        self._movement_hotkey_until = {}
        atexit.register(self.release_all)

    def _send_batch(self, items):
        if not items:
            return True
        arr = (INPUT * len(items))()
        needs_focus = click = False
        dx = dy = 0
        for i, (kind, a, b, flags) in enumerate(items):
            if kind == 'key':
                needs_focus |= flags != KEYEVENTF_KEYUP
                arr[i].type = INPUT_KEYBOARD
                arr[i].ki.wVk = a
                arr[i].ki.wScan = u32.MapVirtualKeyW(a, 0)
                arr[i].ki.dwFlags = flags
            else:
                needs_focus |= flags != MOUSEEVENTF_LEFTUP
                click |= flags == MOUSEEVENTF_LEFTDOWN
                if flags == MOUSEEVENTF_MOVE:
                    dx += int(a)
                    dy += int(b)
                arr[i].type = INPUT_MOUSE
                arr[i].mi.dx = int(a)
                arr[i].mi.dy = int(b)
                arr[i].mi.dwFlags = flags
        n = len(items)
        # Отпускание клавиш и кнопок разрешено при любом фокусе.
        if needs_focus:
            self.cursor.ensure(self.cursor.hwnd, click=click, dx=dx, dy=dy)
        sent = u32.SendInput(n, arr, ctypes.sizeof(INPUT))
        if sent != n:
            self.send_failures += 1
            return False
        self.send_ok_count += n
        return True

    def set_held(self, vks):
        """Оставляет зажатыми ровно клавиши из множества vks (с нашей стороны)."""
        vks = set(vks)
        to_up = [vk for vk in self.keys_down if vk not in vks]
        to_down = [vk for vk in vks if vk not in self.keys_down]
        batch = []
        for vk in to_up:
            batch.append(('key', vk, 0, KEYEVENTF_KEYUP))
        for vk in to_down:
            batch.append(('key', vk, 0, 0))
        if batch and self._send_batch(batch):
            import time as _t
            now = _t.time()
            for vk in to_up:
                self.keys_down.discard(vk)
                self._last_released[vk] = now
            for vk in to_down:
                self.keys_down.add(vk)

    def key_down(self, vk):
        if vk not in self.keys_down:
            self.set_held(self.keys_down | {vk})

    def key_up(self, vk):
        if vk in self.keys_down:
            self.set_held(self.keys_down - {vk})

    def mouse_down(self):
        if not self.lmb_down:
            if self._send_batch([('mouse', 0, 0, MOUSEEVENTF_LEFTDOWN)]):
                self.lmb_down = True

    def mouse_up(self):
        if self.lmb_down:
            if self._send_batch([('mouse', 0, 0, MOUSEEVENTF_LEFTUP)]):
                self.lmb_down = False

    def click_left(self):
        self.mouse_down()
        self.mouse_up()

    def move_mouse(self, dx, dy):
        dx = int(max(-1500, min(1500, int(round(dx)))))
        dy = int(max(-1500, min(1500, int(round(dy)))))
        if dx == 0 and dy == 0:
            return False
        return self._send_batch([('mouse', dx, dy, MOUSEEVENTF_MOVE)])

    def release_all(self):
        """Отпускает все клавиши движения и ЛКМ (вызывается в finally/atexit/при паузе)."""
        self.cursor.release()
        vks = set(self.keys_down) | set(SAFETY_RELEASE_VKS)
        batch = [('key', vk, 0, KEYEVENTF_KEYUP) for vk in sorted(vks)]
        batch.append(('mouse', 0, 0, MOUSEEVENTF_LEFTUP))
        self._send_batch(batch)
        import time as _t
        now = _t.time()
        for vk in vks:
            self._last_released[vk] = now
        self.keys_down.clear()
        self.lmb_down = False

    def consume_movement_hotkey(self, vk):
        """A tap runs its assigned action. Holding for movement still stops the bot."""
        import time as _t
        self._movement_hotkey_until[vk] = _t.monotonic() + MOVEMENT_HOTKEY_GRACE

    def user_movement_key_pressed(self):
        """Возвращает имя клавиши движения, нажатой пользователем (не нами)."""
        import time as _t
        now = _t.time()
        for vk, label in MOVE_VKS:
            if vk in self.keys_down:
                continue
            if now - self._last_released.get(vk, 0.0) < 0.15:
                continue
            if not u32.GetAsyncKeyState(vk) & 0x8000:
                self._movement_hotkey_until.pop(vk, None)
                continue
            if vk in self._movement_hotkey_until and _t.monotonic() < self._movement_hotkey_until[vk]:
                continue
            return label
        return None
