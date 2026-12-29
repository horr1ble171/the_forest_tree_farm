"""
Оверлей поверх окна The Forest (Win32 layered click-through окно, GDI, без мерцания).
Рисует только когда окно игры существует, развёрнуто и находится в фокусе.
Не забирает фокус и не перехватывает мышь (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE).
"""
import ctypes
import ctypes.wintypes as w
from contextlib import ExitStack
from dataclasses import dataclass
import math
import time

from bot import MODE_RINGS
from threats import ThreatMap

u32 = ctypes.windll.user32
gdi = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32
gdip = ctypes.windll.gdiplus

LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HANDLE = ctypes.c_void_p

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

SW_HIDE = 0
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

ULW_COLORKEY = 0x00000001
ULW_ALPHA = 0x00000002
AC_SRC_ALPHA = 1
COLOR_KEY = 1 | (1 << 8) | (1 << 16)  # RGB(1,1,1)

BK_TRANSPARENT = 1
PS_SOLID = 0
NULL_BRUSH = 5
NULL_PEN = 8
DEFAULT_CHARSET = 1
ANTIALIASED_QUALITY = 4
FW_NORMAL = 400
FW_BOLD = 700

PM_REMOVE = 0x0001
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014


def RGB(r, g, b):
    return int(r) | (int(g) << 8) | (int(b) << 16)


class POINT(ctypes.Structure):
    _fields_ = [('x', w.LONG), ('y', w.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [('cx', w.LONG), ('cy', w.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [('left', w.LONG), ('top', w.LONG), ('right', w.LONG), ('bottom', w.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [('BlendOp', ctypes.c_ubyte), ('BlendFlags', ctypes.c_ubyte),
                ('SourceConstantAlpha', ctypes.c_ubyte), ('AlphaFormat', ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', w.DWORD), ('biWidth', w.LONG), ('biHeight', w.LONG),
        ('biPlanes', w.WORD), ('biBitCount', w.WORD), ('biCompression', w.DWORD),
        ('biSizeImage', w.DWORD), ('biXPelsPerMeter', w.LONG), ('biYPelsPerMeter', w.LONG),
        ('biClrUsed', w.DWORD), ('biClrImportant', w.DWORD),
    ]


class RGBQUAD(ctypes.Structure):
    _fields_ = [('bBlue', ctypes.c_ubyte), ('bGreen', ctypes.c_ubyte),
                ('bRed', ctypes.c_ubyte), ('rgbReserved', ctypes.c_ubyte)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', RGBQUAD * 1)]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HANDLE, w.UINT, WPARAM, LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ('cbSize', w.UINT), ('style', w.UINT), ('lpfnWndProc', ctypes.c_void_p),
        ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
        ('hInstance', HANDLE), ('hIcon', HANDLE), ('hCursor', HANDLE),
        ('hbrBackground', HANDLE), ('lpszMenuName', w.LPCWSTR), ('lpszClassName', w.LPCWSTR),
        ('hIconSm', HANDLE),
    ]


class MSG(ctypes.Structure):
    _fields_ = [('hwnd', HANDLE), ('message', w.UINT), ('wParam', WPARAM),
                ('lParam', LPARAM), ('time', w.DWORD), ('pt', POINT)]


# --- user32 prototypes ---
u32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
u32.RegisterClassExW.restype = w.WORD
u32.UnregisterClassW.argtypes = [w.LPCWSTR, HANDLE]
u32.UnregisterClassW.restype = w.BOOL
u32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, HANDLE, HANDLE, HANDLE, ctypes.c_void_p]
u32.CreateWindowExW.restype = HANDLE
u32.DestroyWindow.argtypes = [HANDLE]
u32.DestroyWindow.restype = w.BOOL
u32.DefWindowProcW.argtypes = [HANDLE, w.UINT, WPARAM, LPARAM]
u32.DefWindowProcW.restype = LRESULT
u32.BeginPaint.argtypes = [HANDLE, ctypes.c_void_p]
u32.BeginPaint.restype = HANDLE
u32.EndPaint.argtypes = [HANDLE, ctypes.c_void_p]
u32.EndPaint.restype = w.BOOL
u32.GetForegroundWindow.argtypes = []
u32.GetForegroundWindow.restype = HANDLE
u32.GetWindowThreadProcessId.argtypes = [HANDLE, ctypes.POINTER(w.DWORD)]
u32.GetWindowThreadProcessId.restype = w.DWORD
u32.IsWindow.argtypes = [HANDLE]
u32.IsWindow.restype = w.BOOL
u32.IsIconic.argtypes = [HANDLE]
u32.IsIconic.restype = w.BOOL
u32.GetClientRect.argtypes = [HANDLE, ctypes.POINTER(RECT)]
u32.GetClientRect.restype = w.BOOL
u32.ClientToScreen.argtypes = [HANDLE, ctypes.POINTER(POINT)]
u32.ClientToScreen.restype = w.BOOL
u32.SetWindowPos.argtypes = [HANDLE, HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
u32.SetWindowPos.restype = w.BOOL
u32.ShowWindow.argtypes = [HANDLE, ctypes.c_int]
u32.ShowWindow.restype = w.BOOL
u32.UpdateLayeredWindow.argtypes = [HANDLE, HANDLE, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
                                  HANDLE, ctypes.POINTER(POINT), w.DWORD, ctypes.POINTER(BLENDFUNCTION), w.DWORD]
u32.UpdateLayeredWindow.restype = w.BOOL
u32.FillRect.argtypes = [HANDLE, ctypes.POINTER(RECT), HANDLE]
u32.FillRect.restype = ctypes.c_int
u32.GetDC.argtypes = [HANDLE]
u32.GetDC.restype = HANDLE
u32.ReleaseDC.argtypes = [HANDLE, HANDLE]
u32.ReleaseDC.restype = ctypes.c_int
u32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), HANDLE, w.UINT, w.UINT, w.UINT]
u32.PeekMessageW.restype = w.BOOL
u32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
u32.TranslateMessage.restype = w.BOOL
u32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
u32.DispatchMessageW.restype = LRESULT
u32.LoadCursorW.argtypes = [HANDLE, ctypes.c_void_p]
u32.LoadCursorW.restype = HANDLE

# --- gdi32 prototypes ---
gdi.CreateCompatibleDC.argtypes = [HANDLE]
gdi.CreateCompatibleDC.restype = HANDLE
gdi.DeleteDC.argtypes = [HANDLE]
gdi.DeleteDC.restype = w.BOOL
gdi.CreateDIBSection.argtypes = [HANDLE, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p), HANDLE, w.DWORD]
gdi.CreateDIBSection.restype = HANDLE
gdi.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, w.DWORD]
gdi.CreatePen.restype = HANDLE
gdi.CreateSolidBrush.argtypes = [w.DWORD]
gdi.CreateSolidBrush.restype = HANDLE
gdi.GetStockObject.argtypes = [ctypes.c_int]
gdi.GetStockObject.restype = HANDLE
gdi.SelectObject.argtypes = [HANDLE, HANDLE]
gdi.SelectObject.restype = HANDLE
gdi.DeleteObject.argtypes = [HANDLE]
gdi.DeleteObject.restype = w.BOOL
gdi.RoundRect.argtypes = [HANDLE] + [ctypes.c_int] * 6
gdi.RoundRect.restype = w.BOOL
gdi.Ellipse.argtypes = [HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi.Ellipse.restype = w.BOOL
gdi.MoveToEx.argtypes = [HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
gdi.MoveToEx.restype = w.BOOL
gdi.LineTo.argtypes = [HANDLE, ctypes.c_int, ctypes.c_int]
gdi.LineTo.restype = w.BOOL
gdi.SetBkMode.argtypes = [HANDLE, ctypes.c_int]
gdi.SetBkMode.restype = ctypes.c_int
gdi.SetTextColor.argtypes = [HANDLE, w.DWORD]
gdi.SetTextColor.restype = w.DWORD
gdi.CreateFontW.argtypes = ([ctypes.c_int] * 5) + ([w.DWORD] * 8) + [w.LPCWSTR]
gdi.CreateFontW.restype = HANDLE
gdi.TextOutW.argtypes = [HANDLE, ctypes.c_int, ctypes.c_int, w.LPCWSTR, ctypes.c_int]
gdi.TextOutW.restype = w.BOOL
gdi.GetTextExtentPoint32W.argtypes = [HANDLE, w.LPCWSTR, ctypes.c_int, ctypes.POINTER(SIZE)]
gdi.GetTextExtentPoint32W.restype = w.BOOL

k32.GetModuleHandleW.argtypes = [w.LPCWSTR]
k32.GetModuleHandleW.restype = HANDLE


def find_game_hwnd(pid):
    """Ищет главное видимое окно процесса с заголовком TheForest (без EnumWindows-замыканий лишних — простой EnumWindows)."""
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, HANDLE, LPARAM)

    def cb(hwnd, lparam):
        if not u32.IsWindowVisible(hwnd):
            return True
        wpid = w.DWORD()
        # GetWindowThreadProcessId
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid:
            ln = u32.GetWindowTextLengthW(hwnd)
            if ln > 0:
                buf = ctypes.create_unicode_buffer(ln + 4)
                u32.GetWindowTextW(hwnd, buf, ln + 4)
                title = buf.value
                if 'forest' in title.lower():
                    found.append(int(hwnd))
        return True

    u32.IsWindowVisible.argtypes = [HANDLE]
    u32.IsWindowVisible.restype = w.BOOL
    u32.GetWindowTextLengthW.argtypes = [HANDLE]
    u32.GetWindowTextLengthW.restype = ctypes.c_int
    u32.GetWindowTextW.argtypes = [HANDLE, w.LPWSTR, ctypes.c_int]
    u32.GetWindowTextW.restype = ctypes.c_int
    u32.EnumWindows.argtypes = [WNDENUMPROC, LPARAM]
    u32.EnumWindows.restype = w.BOOL

    ccb = WNDENUMPROC(cb)
    u32.EnumWindows(ccb, 0)
    if found:
        return found[0]
    # Запасной вариант: любое непустое окно этого PID
    all_hwnds = []

    def cb2(hwnd, lparam):
        wpid = w.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and u32.IsWindowVisible(hwnd) and u32.GetWindowTextLengthW(hwnd) > 0:
            all_hwnds.append(int(hwnd))
        return True

    u32.EnumWindows(WNDENUMPROC(cb2), 0)
    return all_hwnds[0] if all_hwnds else 0


def project_point(p, st, client_w, client_h):
    cpos = st.get('cam_pos')
    if not cpos or not p:
        return None
    dx, dy, dz = p[0] - cpos[0], p[1] - cpos[1], p[2] - cpos[2]
    r, u, f = st['right'], st['up'], st['fwd']
    depth = dx * f[0] + dy * f[1] + dz * f[2]
    if depth <= 0.25:
        return None
    vx = dx * r[0] + dy * r[1] + dz * r[2]
    vy = dx * u[0] + dy * u[1] + dz * u[2]
    m00 = st.get('m00', 0.5) or 0.5
    m11 = st.get('m11', 0.9) or 0.9
    nx = m00 * vx / depth
    ny = m11 * vy / depth
    sx = (nx + 1.0) * 0.5 * client_w
    sy = (1.0 - ny) * 0.5 * client_h
    if not (math.isfinite(sx) and math.isfinite(sy)):
        return None
    return sx, sy, depth


def _tree_type(bot):
    name = ((getattr(bot, 'attempt', None) or {}).get('name') or '').lower()
    if name.startswith('pinetree'):
        return 'Сосна', 'сосне', 'сосну'
    if name.startswith(('mapletree', 'mappletree')):
        return 'Клён', 'клёну', 'клён'
    return 'Дерево', 'дереву', 'дерево'


def tree_label(bot):
    return _tree_type(bot)[0]


def hud_status(st, bot):
    """Короткое описание текущего действия для панели и приложения."""
    if not st or not st.get('ok'):
        return 'Ожидаю загрузку мира'
    if not getattr(bot, 'enabled', False):
        return 'Бот выключен'
    state, status = getattr(bot, 'state', 'IDLE'), getattr(bot, 'status_text', '')
    if status.startswith('Датчик врагов'):
        return 'Проверяю датчик врагов'
    if state == 'EVADE':
        if status.startswith('Опасность позади'):
            return 'Проверяю обстановку'
        if status.startswith('Опасность!'):
            return 'Ищу путь отхода'
        return 'Отхожу от врагов'
    if status.startswith(('Жду захвата', 'Потеря захвата')):
        return 'Кликните в окно игры'
    if not st.get('is_axe', True):
        return 'Возьмите топор'
    if getattr(bot, 'stamina_wait_t0', None) is not None:
        return 'Восстанавливаю силы'
    if status.startswith(('Ищу проход', 'Маршрут заблокирован', 'Обход:')):
        return 'Обхожу препятствие'
    if state == 'WALK':
        return 'Иду к ' + _tree_type(bot)[1]
    if state == 'CHOP':
        if getattr(bot, 'orbit_active', False):
            return 'Обхожу ствол'
        return 'Рублю ' + _tree_type(bot)[2]
    if state == 'FALL':
        return 'Жду падения дерева'
    if status.startswith('Нет безопасных'):
        return 'Жду ухода врагов'
    if status.startswith('Нет доступных'):
        return 'Рядом нет деревьев'
    return 'Ищу дерево'


def stop_reason(reason):
    if not reason or reason in ('Выкл', 'Остановлен') or reason.startswith('Остановлен вручную'):
        return ''
    for prefix, label in (
        ('Окно игры', 'Игра потеряла фокус'),
        ('Пауза', 'Открыто меню игры'),
        ('Мышь не захвачена', 'Кликните в окно игры'),
        ('Игра не реагирует', 'Игра не принимает ввод мыши'),
        ('Потеря здоровья', 'Получен урон от неизвестной угрозы'),
        ('Не удалось безопасно', 'Не удалось уйти от врагов'),
        ('Нет безопасного пути', 'Нет безопасного пути отхода'),
        ('Ошибка логики', 'Ошибка управления'),
        ('Персонаж погиб', 'Персонаж погиб'),
    ):
        if reason.startswith(prefix):
            return label
    return reason.split(' (')[0].split(' — ')[0]


def _percent(value):
    return max(0, min(100, round(value))) if value is not None and math.isfinite(value) else None


@dataclass(frozen=True)
class _PanelData:
    title: str
    detail: str
    enabled: bool
    warning: str
    bars: bool
    hp: int | None
    stamina: int | None

    @property
    def height(self):
        return 74 + (52 if self.bars else 0) + (26 if self.warning else 0)


def _panel_data(st, bot, settings):
    st = st or {}
    enabled = bool(getattr(bot, 'enabled', False))
    mode = getattr(bot, 'active_selection_mode', MODE_RINGS)
    detail = 'По кругу' if mode == MODE_RINGS else 'Ближайшее дерево'
    ring = (getattr(bot, 'target_selection', None) or {}).get('ring')
    if enabled and mode == MODE_RINGS and getattr(bot, 'target_pos', None) and ring:
        detail += f' · Кольцо {ring}'
    detail += f" · Срублено {getattr(bot, 'trees_cut', 0)}"

    warning = ''
    if not enabled:
        warning = stop_reason(getattr(bot, 'status_text', ''))
    hp, stamina = _percent(st.get('hp')), _percent(st.get('stamina'))
    if st.get('ok') and not warning:
        if st.get('dead'):
            warning = 'Персонаж погиб'
        elif hp is not None and hp < 15:
            warning = 'Критически мало здоровья'
        elif settings.get('enemies', True) and st.get('pos'):
            p = st['pos']
            scan = st.get('enemy_scan') or {}
            nearest = min((math.hypot(q[0] - p[0], q[2] - p[2])
                           for e in scan.get('enemies', ()) if (q := e.get('pos'))
                           and abs(q[1] - p[1]) <= ThreatMap.vertical_range), default=math.inf)
            if nearest < getattr(bot, 'threats', ThreatMap).resume_radius:
                warning = f'Ближайший враг в {nearest:.0f} м'
    bars = bool(st.get('ok') and settings.get('bars', True))
    return _PanelData(hud_status(st, bot), detail, enabled, warning, bars,
                      hp if bars else None, stamina if bars else None)


def _panel_bounds(cw, ch, panel, settings):
    scale = max(75, min(150, settings.get('scale', 100))) / 100
    scale *= max(.9, min(1.5, cw / 1920))
    scale = min(scale, cw / 356, ch / (panel.height + 44))
    margin = round(22 * scale)
    width, height = round(312 * scale), round(panel.height * scale)
    corner = settings.get('position', 'tl')
    x = cw - width - margin if corner in ('tr', 'br') else margin
    y = ch - height - margin if corner in ('bl', 'br') else margin
    return x, y, width, height


class _Bitmap:
    mem_dc = hbm = None
    bm_w = bm_h = _bits_addr = 0

    def _ensure_bitmap(self, width, height):
        if self.mem_dc and self.bm_w == width and self.bm_h == height:
            return
        self._destroy_bitmap()
        scr_dc = u32.GetDC(None)
        try:
            self.mem_dc = gdi.CreateCompatibleDC(scr_dc)
        finally:
            u32.ReleaseDC(None, scr_dc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        self.hbm = gdi.CreateDIBSection(self.mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not self.mem_dc or not self.hbm or not bits.value or not gdi.SelectObject(self.mem_dc, self.hbm):
            self._destroy_bitmap()
            raise RuntimeError('Не удалось подготовить изображение оверлея')
        self._bits_addr = int(bits.value or 0)
        self.bm_w = width
        self.bm_h = height
        self._cur_pen = None
        self._cur_brush = None
        self._cur_font = None

    def _destroy_bitmap(self):
        if self.mem_dc:
            gdi.DeleteDC(self.mem_dc)
            self.mem_dc = None
        if self.hbm:
            gdi.DeleteObject(self.hbm)
            self.hbm = None
        self.bm_w = 0
        self.bm_h = 0
        self._bits_addr = 0


class _GdiPlusInput(ctypes.Structure):
    _fields_ = [('version', w.UINT), ('callback', HANDLE),
                ('no_thread', w.BOOL), ('no_codecs', w.BOOL)]


def _check(status):
    if status:
        raise RuntimeError(f'Ошибка GDI+ ({status})')


def _paint_panel(surface, data, opacity):
    """GDI+ рисует сглаженную панель сразу в premultiplied BGRA.

    Все указатели для Win64 передаются как HANDLE/byref, а не как int.
    Этот маленький слой обновляется только при изменении видимых данных.
    """
    white, gold, red = 0xFFF7F7F5, 0xFFE5C400, 0xFFFF8077
    gray, muted = 0xFFD0D1D1, 0xFF969797
    width, height = surface.bm_w, surface.bm_h
    scale = width / 312
    real = ctypes.c_float
    rectf = real * 4
    with ExitStack() as stack:
        def create(factory, release, *args):
            handle = HANDLE()
            _check(factory(*args, ctypes.byref(handle)))
            stack.callback(release, handle)
            return handle

        # PixelFormat32bppPARGB, UnitPixel, SmoothingModeAntiAlias, AntiAliasGridFit.
        image = create(gdip.GdipCreateBitmapFromScan0, gdip.GdipDisposeImage,
                       width, height, width * 4, 0xE200B, HANDLE(surface._bits_addr))
        canvas = create(gdip.GdipGetImageGraphicsContext, gdip.GdipDeleteGraphics, image)
        _check(gdip.GdipGraphicsClear(canvas, 0))
        _check(gdip.GdipSetSmoothingMode(canvas, 4))
        _check(gdip.GdipSetPixelOffsetMode(canvas, 4))
        _check(gdip.GdipSetTextRenderingHint(canvas, 3))
        _check(gdip.GdipScaleWorldTransform(canvas, real(scale), real(scale), 0))
        brush = create(gdip.GdipCreateSolidFill, gdip.GdipDeleteBrush, 0)
        family = create(gdip.GdipCreateFontFamilyFromName, gdip.GdipDeleteFontFamily, 'Segoe UI', None)
        fmt = create(gdip.GdipCreateStringFormat, gdip.GdipDeleteStringFormat, 0x1000, 0)  # NoWrap
        _check(gdip.GdipSetStringFormatTrimming(fmt, 3))  # EllipsisCharacter
        _check(gdip.GdipSetStringFormatLineAlign(fmt, 1))

        def color(argb):
            _check(gdip.GdipSetSolidFillColor(brush, w.DWORD(argb)))
            return brush

        def rounded(x, y, w_, h, radius, argb):
            path = create(gdip.GdipCreatePath, gdip.GdipDeletePath, 0)
            diameter = min(radius * 2, w_, h)
            right, bottom = x + w_ - diameter, y + h - diameter
            for px, py, angle in ((x, y, 180), (right, y, 270), (right, bottom, 0), (x, bottom, 90)):
                _check(gdip.GdipAddPathArc(path, real(px), real(py), real(diameter), real(diameter),
                                          real(angle), real(90)))
            _check(gdip.GdipClosePathFigure(path))
            _check(gdip.GdipFillPath(canvas, color(argb), path))
            return path

        def text(value, x, cy, width_, size, argb, bold=False, align_right=False):
            font = create(gdip.GdipCreateFont, gdip.GdipDeleteFont, family, real(size), int(bold), 2)
            _check(gdip.GdipSetStringFormatAlign(fmt, 2 if align_right else 0))
            box = rectf(x, cy - 15, width_, 30)
            _check(gdip.GdipDrawString(canvas, value, -1, font, ctypes.byref(box), fmt, color(argb)))

        def gauge(value, cy, tint, icon):
            points = (real * (2 * len(icon)))(*(v for x, y in icon for v in (x + 18, y + cy - 8)))
            _check(gdip.GdipFillPolygon(canvas, color(tint), points, len(icon), 0))
            rounded(46, cy - 3, 208, 6, 3, 0xFF3B3D3D)
            if value:
                rounded(46, cy - 3, 208 * value / 100, 6, 3, tint)
            text(str(value) if value is not None else '—', 258, cy, 38, 14, white, True, True)

        alpha = round(255 * opacity / 100)
        edge = rounded(.5, .5, 311, data.height - 1, 14, (alpha << 24) | 0x0D0E0F)
        frame = create(gdip.GdipCreatePen1, gdip.GdipDeletePen, 0x36FFFFFF, real(1), 2)
        _check(gdip.GdipDrawPath(canvas, frame, edge))
        dot = red if data.warning else gold if data.enabled else muted
        _check(gdip.GdipFillEllipseI(canvas, color(dot), 19, 23, 9, 9))
        text(data.title, 36, 26, 264, 17, white, True)
        text(data.detail, 16, 51, 284, 15, gray)
        if data.bars:
            low = data.hp is not None and data.hp < 15
            gauge(data.hp, 82, red if low else white,
                  ((8, 15), (1, 8), (0, 5), (1, 2), (4, 1), (6, 1.5), (8, 3.5),
                   (10, 1.5), (12, 1), (15, 2), (16, 5), (15, 8)))
            gauge(data.stamina, 105, gold, ((10, 0), (2, 9), (7, 9), (5, 16), (14, 6), (9, 6)))
        if data.warning:
            text(data.warning, 16, data.height - 22, 284, 14, red, True)


class Overlay(_Bitmap):
    CLASS_NAME = 'ForestFarmOverlayWndCls'

    def __init__(self):
        self.hwnd = None
        self._registered = False
        self._wndproc_cb = None
        self.settings = {}
        self.visible = False
        self._game_hwnd = None
        self._hud = _Bitmap()
        self._hud_hwnd = None
        self._hud_key = None
        self._hud_pos = None
        self._last_pos = None
        self._token = HANDLE()
        self._topmost_t = 0.0
        self._pens = {}
        self._brushes = {}
        self._fonts = {}
        self._cur_font = None
        self._cur_pen = None
        self._cur_brush = None
        self._null_brush = gdi.GetStockObject(NULL_BRUSH)
        self._null_pen = gdi.GetStockObject(NULL_PEN)
        self._bg_brush = gdi.CreateSolidBrush(COLOR_KEY)
        try:
            _check(gdip.GdiplusStartup(ctypes.byref(self._token), ctypes.byref(_GdiPlusInput(1)), None))
            self._create_window()
        except Exception:
            self.close()
            raise

    def _create_window(self):
        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_PAINT:
                # PAINTSTRUCT 64 байта достаточно для BeginPaint/EndPaint (sizeof ~64)
                ps = (ctypes.c_byte * 80)()
                hdc = u32.BeginPaint(hwnd, ps)
                u32.EndPaint(hwnd, ps)
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_cb = WNDPROC(wndproc)
        hinst = k32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = ctypes.cast(self._wndproc_cb, ctypes.c_void_p).value
        wc.hInstance = hinst
        wc.hCursor = u32.LoadCursorW(None, 32512)
        wc.hbrBackground = None
        wc.lpszClassName = self.CLASS_NAME
        self._registered = bool(u32.RegisterClassExW(ctypes.byref(wc)))
        if not self._registered:
            raise RuntimeError('Не удалось зарегистрировать класс окна оверлея')
        exstyle = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        self.hwnd = u32.CreateWindowExW(
            exstyle, self.CLASS_NAME, 'TheForest ESP Overlay', WS_POPUP,
            0, 0, 200, 200, None, None, hinst, None,
        )
        self._hud_hwnd = u32.CreateWindowExW(
            exstyle, self.CLASS_NAME, 'Forest Farm HUD', WS_POPUP,
            0, 0, 200, 200, None, None, hinst, None,
        )
        if not self.hwnd or not self._hud_hwnd:
            raise RuntimeError('Не удалось создать окно оверлея')

    def pump_messages(self, check_focus=True):
        msg = MSG()
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        # Во время повторного сканирования леса новые кадры не поступают.
        if check_focus and self.visible and (not self.settings.get('overlay', True)
                                             or not self._focused(self._game_hwnd)):
            self._hide()

    def _hide(self):
        if self._last_pos is not None:
            u32.ShowWindow(self.hwnd, SW_HIDE)
            self._last_pos = None
        if self._hud_pos is not None:
            u32.ShowWindow(self._hud_hwnd, SW_HIDE)
            self._hud_pos = None
        self.visible = False

    def _draw_hud(self, x, y, cw, ch, st, bot, raise_window):
        if not self.settings.get('panel', True):
            if self._hud_pos is not None:
                u32.ShowWindow(self._hud_hwnd, SW_HIDE)
                self._hud_pos = None
            return
        data = _panel_data(st, bot, self.settings)
        ox, oy, pw, ph = _panel_bounds(cw, ch, data, self.settings)
        opacity = max(50, min(100, self.settings.get('opacity', 90)))
        key = (pw, ph, data, opacity)
        position = (x + ox, y + oy, pw, ph)
        if key != self._hud_key:
            self._hud._ensure_bitmap(pw, ph)
            _paint_panel(self._hud, data, opacity)
            src, dst, size = POINT(), POINT(x + ox, y + oy), SIZE(pw, ph)
            blend = BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
            if not u32.UpdateLayeredWindow(self._hud_hwnd, None, ctypes.byref(dst), ctypes.byref(size),
                                            self._hud.mem_dc, ctypes.byref(src), 0,
                                            ctypes.byref(blend), ULW_ALPHA):
                raise ctypes.WinError()
            self._hud_key = key
        if raise_window or self._hud_pos != position:
            u32.SetWindowPos(self._hud_hwnd, HANDLE(-1), *position, SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self._hud_pos = position

    @staticmethod
    def _pid_of(hwnd):
        pid = w.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _focused(self, hwnd):
        if not hwnd or not u32.IsWindow(hwnd) or u32.IsIconic(hwnd):
            return False
        fg = int(u32.GetForegroundWindow() or 0)
        if fg == int(hwnd):
            return True
        # Всплывающее окно самой игры тоже считается частью игры.
        pid = self._pid_of(hwnd)
        return bool(fg and pid and self._pid_of(fg) == pid)

    # --- примитивы GDI ---
    def _pen(self, color, width=1):
        key = (color, width)
        p = self._pens.get(key)
        if not p:
            p = gdi.CreatePen(PS_SOLID, width, color)
            self._pens[key] = p
        if self._cur_pen != p:
            gdi.SelectObject(self.mem_dc, p)
            self._cur_pen = p
        return p

    def _brush(self, color):
        b = self._brushes.get(color)
        if not b:
            b = gdi.CreateSolidBrush(color)
            self._brushes[color] = b
        if self._cur_brush != b:
            gdi.SelectObject(self.mem_dc, b)
            self._cur_brush = b
        return b

    def _font(self, size, bold=False):
        key = (int(size), bool(bold))
        f = self._fonts.get(key)
        if not f:
            weight = FW_BOLD if bold else FW_NORMAL
            f = gdi.CreateFontW(int(size), 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET,
                                0, 0, ANTIALIASED_QUALITY, 0, 'Segoe UI')
            self._fonts[key] = f
        if self._cur_font != f:
            gdi.SelectObject(self.mem_dc, f)
            self._cur_font = f
        return f

    def line(self, x1, y1, x2, y2, color, width=1):
        self._pen(color, width)
        gdi.SelectObject(self.mem_dc, self._null_brush)
        self._cur_brush = None
        ix1, iy1, ix2, iy2 = int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))
        # защита от слишком больших значений int32
        lim = 500000
        ix1, iy1, ix2, iy2 = (max(-lim, min(lim, v)) for v in (ix1, iy1, ix2, iy2))
        gdi.MoveToEx(self.mem_dc, ix1, iy1, None)
        gdi.LineTo(self.mem_dc, ix2, iy2)

    def circle(self, cx, cy, rad, color, fill=True):
        self._pen(color, 2 if rad > 4 else 1)
        if fill:
            self._brush(color)
        else:
            gdi.SelectObject(self.mem_dc, self._null_brush)
            self._cur_brush = None
        r = max(1, int(round(rad)))
        x, y = int(round(cx)), int(round(cy))
        gdi.Ellipse(self.mem_dc, x - r, y - r, x + r, y + r)

    def text_width(self, s, size=16, bold=False):
        self._font(size, bold)
        sz = SIZE()
        gdi.GetTextExtentPoint32W(self.mem_dc, s, len(s), ctypes.byref(sz))
        return int(sz.cx)

    def text(self, x, y, s, color, size=16, bold=False, outline=True):
        self._font(size, bold)
        gdi.SetBkMode(self.mem_dc, BK_TRANSPARENT)
        ix, iy = int(round(x)), int(round(y))
        if outline:
            gdi.SetTextColor(self.mem_dc, RGB(10, 10, 14))
            gdi.TextOutW(self.mem_dc, ix - 1, iy, s, len(s))
            gdi.TextOutW(self.mem_dc, ix + 1, iy, s, len(s))
            gdi.TextOutW(self.mem_dc, ix, iy - 1, s, len(s))
            gdi.TextOutW(self.mem_dc, ix, iy + 1, s, len(s))
        gdi.SetTextColor(self.mem_dc, color)
        gdi.TextOutW(self.mem_dc, ix, iy, s, len(s))

    def text_center(self, cx, y, s, color, size=16, bold=False, outline=True):
        tw = self.text_width(s, size, bold)
        self.text(cx - tw * 0.5, y, s, color, size, bold, outline)

    # ---------------- Главный кадр ----------------
    def draw(self, game_hwnd, st, trees, bot, esp_on=True, overlay_on=True,
             show_far=False, fps=0.0, extra_notice=''):
        if not self.hwnd:
            return
        self.pump_messages(check_focus=False)
        self._game_hwnd = game_hwnd
        if not overlay_on or not self.settings.get('overlay', True) or not self._focused(game_hwnd):
            self._hide()
            return

        rc = RECT()
        u32.GetClientRect(game_hwnd, ctypes.byref(rc))
        cw, ch = int(rc.right - rc.left), int(rc.bottom - rc.top)
        if cw < 50 or ch < 50:
            self._hide()
            return

        origin = POINT()
        if not u32.ClientToScreen(game_hwnd, ctypes.byref(origin)):
            self._hide()
            return
        pos = (origin.x, origin.y, cw, ch)
        now = time.monotonic()
        refresh = now - self._topmost_t >= 1.0
        if refresh:
            self._topmost_t = now

        # Если нужна только панель, не очищаем и не копируем весь экран.
        ready = bool(st and st.get('ok'))
        enemies = ((st.get('enemy_scan') or {}).get('enemies', ())
                   if ready and self.settings.get('enemies', True) else ())
        target = (getattr(bot, 'target_pos', None)
                  if ready and self.settings.get('target', True) else None)
        notice = extra_notice
        if not notice and time.time() < getattr(bot, 'notice_until', 0):
            notice = bot.notice_text
        if notice and self.settings.get('panel', True):
            if notice.startswith(('Ожидаю мир', 'Ожидаю загрузку', 'Ожидание мира', 'Дерево срублено!')):
                notice = ''
        if not self.settings.get('panel', True) and ready and getattr(bot, 'enabled', False) and not st.get('is_axe'):
            notice = 'Возьмите топор'
        if (ready and esp_on and trees) or target or enemies or notice:
            self._draw_markers(cw, ch, st, trees, esp_on, show_far, enemies, target, bot, notice)
            src, size = POINT(), SIZE(cw, ch)
            if not u32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(origin), ctypes.byref(size),
                                            self.mem_dc, ctypes.byref(src), COLOR_KEY, None, ULW_COLORKEY):
                raise ctypes.WinError()
            if self._last_pos != pos or refresh:
                u32.SetWindowPos(self.hwnd, HANDLE(-1), *pos, SWP_NOACTIVATE | SWP_SHOWWINDOW)
                self._last_pos = pos
                refresh = True
        elif self._last_pos is not None:
            u32.ShowWindow(self.hwnd, SW_HIDE)
            self._last_pos = None
        self._draw_hud(*pos, st, bot, refresh)
        self.visible = self._last_pos is not None or self._hud_pos is not None

    def _badge(self, cx, cy, label, tint, size, scale):
        pad = round(11 * scale)
        while size > 12 and self.text_width(label, size, True) + pad * 2 > self.bm_w - 12:
            size -= 1
        half = self.text_width(label, size, True) // 2 + pad
        h = size // 2 + round(6 * scale)
        cx = int(max(half + 6, min(self.bm_w - half - 6, cx)))
        cy = int(max(h + 6, min(self.bm_h - h - 6, cy)))
        r = round(12 * scale)
        gdi.SelectObject(self.mem_dc, self._null_pen)
        self._cur_pen = None
        self._brush(RGB(13, 14, 15))
        gdi.RoundRect(self.mem_dc, cx - half, cy - h, cx + half, cy + h, r, r)
        self.text_center(cx, cy - size / 2, label, tint, size, bold=True, outline=False)
        return cx, cy + h

    def _draw_markers(self, cw, ch, st, trees, esp_on, show_far, enemies, target_pos, bot, notice):
        self._ensure_bitmap(cw, ch)
        hdc = self.mem_dc
        bg = RECT(0, 0, cw, ch)
        u32.FillRect(hdc, ctypes.byref(bg), self._bg_brush)

        scale = max(0.85, min(1.4, cw / 1920.0))
        fs = int(round(18 * scale))
        fs_small = int(round(13 * scale))

        # Цвета
        c_green = RGB(90, 245, 115)
        c_green_dim = RGB(45, 175, 85)
        c_far = RGB(110, 135, 150)
        c_cut = RGB(255, 150, 60)   # помечено в данных «срублено», но ствол может стоять
        c_gold = RGB(229, 196, 0)
        c_red = RGB(255, 104, 89)

        # ---- ESP деревьев ----
        if esp_on and st and st.get('ok'):
            max_esp_d = 170.0
            for tr in trees:
                status = tr.get('status')
                if status == 'far' and not show_far:
                    continue
                d = tr.get('d', 9999.0)
                if d > max_esp_d:
                    continue
                pos = tr.get('pos')
                pb = project_point(pos, st, cw, ch)
                if not pb:
                    continue
                # верх линии ствола ~10 м над основанием
                top_pt = (pos[0], pos[1] + 10.0, pos[2])
                pt_top = project_point(top_pt, st, cw, ch)
                if not pt_top:
                    continue
                sx_b, sy_b, depth_b = pb
                sx_t, sy_t, depth_t = pt_top
                # быстрое отсечение за пределами экрана
                if (sx_b < -60 and sx_t < -60) or (sx_b > cw + 60 and sx_t > cw + 60):
                    continue
                if (sy_b < -60 and sy_t < -60) or (sy_b > ch + 60 and sy_t > ch + 60):
                    continue
                if status == 'far':
                    col = c_far
                    self.line(sx_b, sy_b, sx_t, sy_t, col, 1)
                    continue
                if status == 'cut':
                    # Помечено игрой как срубленное в данных, но ствол часто ещё стоит
                    # (данные врут) — рисуем приглушённо-оранжевым, бот их дорубает
                    col = c_cut
                    self.line(sx_b, sy_b, sx_t, sy_t, col, 1)
                    continue
                # Линия ствола от земли до ~10 м (обрезаем верх в пределах окна, чтобы GDI не уходил в экстремумы)
                col = c_green_dim if d > 55.0 else c_green
                y_top_clip = max(-40.0, min(ch + 40.0, sy_t))
                x_top_clip = max(-40.0, min(cw + 40.0, sx_t))
                x_b_clip = max(-40.0, min(cw + 40.0, sx_b))
                y_b_clip = max(-40.0, min(ch + 40.0, sy_b))
                self.line(x_b_clip, y_b_clip, x_top_clip, y_top_clip, col, 2 if d < 45.0 else 1)

                # Маркер на высоте ~2 м
                mark_pt = project_point((pos[0], pos[1] + 2.0, pos[2]), st, cw, ch)
                if mark_pt and 0 <= mark_pt[0] <= cw and 0 <= mark_pt[1] <= ch:
                    rad = max(2.0, min(7.0, 22.0 / max(mark_pt[2], 1.0)))
                    self.circle(mark_pt[0], mark_pt[1], rad, col, fill=True)
                # Дистанция только для ближних деревьев (до 55 м), чтобы не перегружать экран
                if d <= 55.0 and 0 <= sx_b <= cw and -20 <= sy_b <= ch:
                    self.text(sx_b + 6, sy_b - 6, f'{d:.0f}м', c_green, fs_small, bold=False, outline=True)

        # Координаты маркеров и положение окна на экране хранятся отдельно.
        for enemy in enemies:
            pos = enemy.get('pos')
            if not pos or not st.get('pos'):
                continue
            d = math.dist(pos, st['pos'])
            if d > 65 or abs(pos[1] - st['pos'][1]) > ThreatMap.vertical_range:
                continue
            feet = project_point(pos, st, cw, ch)
            head = project_point((pos[0], pos[1] + 1.8, pos[2]), st, cw, ch)
            if feet and head and 0 <= head[0] <= cw and 0 <= head[1] <= ch:
                self.circle(head[0], head[1], max(5, min(16, 65 / max(head[2], 1))), c_red, fill=False)
                self.line(head[0], head[1], feet[0], feet[1], c_red, 2)
                self.text(head[0] + 9, head[1] - 18, f'Враг · {d:.0f} м', c_red, fs, bold=True)

        if target_pos and st.get('cam_pos'):
            point = (target_pos[0], target_pos[1] + 1.5, target_pos[2])
            aim = project_point(point, st, cw, ch)
            label = tree_label(bot)
            if st.get('pos'):
                distance = math.dist(target_pos, st['pos'])
                label += f' · {distance:.1f} м'.replace('.', ',')
            if aim and 0 <= aim[0] <= cw:
                x, bottom = self._badge(aim[0], min(aim[1] - 65 * scale, ch - 52 * scale),
                                        label, c_gold, fs, scale)
                # Шеврон указывает на ствол, оставляя прицел свободным.
                for color, thickness in ((RGB(13, 14, 15), 6), (c_gold, 3)):
                    for side in (-1, 1):
                        self.line(x + 10 * side * scale, bottom + 7 * scale, x, bottom + 17 * scale,
                                  color, max(2, round(thickness * scale)))
            else:
                cam, right = st['cam_pos'], st['right']
                side = (target_pos[0] - cam[0]) * right[0] + (target_pos[2] - cam[2]) * right[2]
                if not aim:
                    label += ' · позади'
                if side >= 0:
                    label += '  →'
                else:
                    label = '←  ' + label
                self._badge(cw * (.91 if side >= 0 else .09), ch * .67, label, c_gold, fs, scale)

        if notice:
            self._badge(cw / 2, ch * .12, notice, c_gold, round(20 * scale), scale)

    def close(self):
        self._hide()
        self._hud._destroy_bitmap()
        self._destroy_bitmap()
        for p in self._pens.values():
            gdi.DeleteObject(p)
        self._pens.clear()
        for b in self._brushes.values():
            gdi.DeleteObject(b)
        self._brushes.clear()
        for f in self._fonts.values():
            gdi.DeleteObject(f)
        self._fonts.clear()
        if self._bg_brush:
            gdi.DeleteObject(self._bg_brush)
            self._bg_brush = None
        if self._hud_hwnd:
            u32.DestroyWindow(self._hud_hwnd)
            self._hud_hwnd = None
        if self.hwnd:
            u32.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self._registered:
            u32.UnregisterClassW(self.CLASS_NAME, k32.GetModuleHandleW(None))
            self._registered = False
            self._wndproc_cb = None
        if self._token.value:
            gdip.GdiplusShutdown(self._token)
            self._token = HANDLE()
