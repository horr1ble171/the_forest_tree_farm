# -*- coding: utf-8 -*-
"""
The Forest — внешний ESP деревьев + авто-лесоруб (только чтение памяти + SendInput).

Запуск: python -X utf8 main.py
Все ответы и интерфейс — на русском.
"""
import contextlib
import ctypes
import ctypes.wintypes as w
import math
import os
import signal
import sys
import time
import traceback
from pathlib import Path

from mem import Mem, find_pids
from forest_mem import ForestReader
from input_ctl import CursorGuardError, InputController, MOVE_CODES
from bot import BotController, CHOP_RECOVERY_REVISION, MODE_RINGS, SELECTION_LABELS
from telemetry import BotTelemetry
from overlay import Overlay, find_game_hwnd, u32
from desktop_bridge import (DEFAULT_KEYS, VIRTUAL_KEYS, DesktopBridge, DesktopTelemetry,
                            JsonLines, read_in_background)

VK_F5 = 0x74
VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_INSERT = 0x2D
VK_END = 0x23
CURSOR_STARTUP_RETRY_S = .6
INSTANCE_MUTEX = r'Local\ForestFarm.AutoChop'
ERROR_ALREADY_EXISTS = 183
SELECTION_FILE = Path(__file__).with_name('selection_mode.txt')


def load_selection_mode():
    try:
        mode = SELECTION_FILE.read_text(encoding='utf-8-sig').strip()
    except FileNotFoundError:
        return MODE_RINGS
    except (OSError, UnicodeError) as exc:
        print(f'[F9] Не удалось прочитать режим выбора деревьев: {exc}')
        return MODE_RINGS
    if mode in SELECTION_LABELS:
        return mode
    print('[F9] Неизвестный режим выбора деревьев. Использую рубку по кругу.')
    return MODE_RINGS


class Hotkeys:
    """Отслеживает фронты нажатия клавиш (один раз на нажатие)."""

    def __init__(self, vks):
        self.prev = {vk: bool(u32.GetAsyncKeyState(vk) & 0x8000) for vk in vks}

    def pressed(self, vk):
        down = bool(u32.GetAsyncKeyState(vk) & 0x8000)
        was = self.prev.get(vk, False)
        self.prev[vk] = down
        return down and not was


def print_banner(selection_mode=MODE_RINGS):
    print('=' * 74)
    print(f'  THE FOREST — ЛЕСОРУБ (ESP деревьев + авто-рубка)  |  {CHOP_RECOVERY_REVISION}')
    print(f'  F9 — выбор деревьев  |  {SELECTION_LABELS[selection_mode]}  |  {selection_mode}')
    print('=' * 74)
    print('  ВНИМАНИЕ:')
    print('  1) Используйте ТОЛЬКО в одиночной игре (single-player / offline).')
    print('  2) Игра должна быть в оконном режиме или режиме «Без рамок» (не эксклюзивный Fullscreen),')
    print('     иначе Windows не покажет оверлей поверх игры.')
    print('  3) Для рубки нужен ТОПОР В РУКАХ. Без топора бот не бьёт кулаками — он ждёт на месте.')
    print('  4) Бот ВЫКЛЮЧЕН по умолчанию. Включается в игре клавишей F6.')
    print('  5) Если игра запущена от имени администратора, а Python нет — память читается,')
    print('     но игра может игнорировать ввод клавиатуры/мыши (SendInput). Запустите Python')
    print('     с теми же правами (обычно оба БЕЗ прав администратора — лучший вариант).')
    print('-' * 74)
    print('  ГОРЯЧИЕ КЛАВИШИ (нажимать, когда активно окно игры):')
    print('    F6      — включить / выключить авто-режим (ходьба + рубка)')
    print('    F7      — включить / выключить ESP живых деревьев')
    print('    F8      — показ / скрыть дальние непроверенные деревья (без загруженного ствола)')
    print('    F9      — ближайшее дерево / по кругу от старта (со следующей цели)')
    print('    F5      — принудительно пересканировать деревья в памяти')
    print('    Insert  — скрыть / показать весь оверлей целиком')
    print('    End     — безопасно выйти из скрипта (отпускает все клавиши и закрывает оверлей)')
    print('-' * 74)
    print('  АВТОСТОП бота (без автовозобновления — снова F6):')
    print('    • окно игры свёрнуто / потеряло фокус (Alt+Tab)')
    print('    • пауза (ESC) или открытый инвентарь / меню / курсор мыши разблокирован')
    print('    • открыт чат (движение заблокировано), сюжетная анимация, санки и т.п.')
    print('    • смерть персонажа')
    print('    • вы сами нажали клавишу движения (W, A, S, D, стрелки или Пробел)')
    print('=' * 74)
    sys.stdout.flush()


def is_game_window_ready(hwnd):
    if not hwnd:
        return False
    if not u32.IsWindow(hwnd):
        return False
    if u32.IsIconic(hwnd):
        return False
    return True


def is_game_focused(hwnd):
    if not hwnd or not u32.IsWindow(hwnd):
        return False
    fg = u32.GetForegroundWindow()
    return bool(fg and int(fg) == int(hwnd))


def check_trees_health(mem, reader):
    """Быстрая проверка: жив ли список tree_objs (не сменилась ли сцена/сохранение)."""
    objs = reader.tree_objs
    if not objs:
        return False
    n = len(objs)
    sample_cnt = min(120, n)
    if sample_cnt <= 0:
        return False
    step = max(1, n // sample_cnt)
    sample = objs[::step][:sample_cnt]
    ok = 0
    for o in sample:
        if mem.u64(o) == reader.lod_vt:
            ok += 1
    return (ok / max(1, len(sample))) >= 0.5


def run(desktop=None):
    selection_mode = desktop.selection_mode if desktop else load_selection_mode()
    if not desktop:
        print_banner(selection_mode)
    telemetry = DesktopTelemetry(desktop) if desktop else BotTelemetry()
    if telemetry.file:
        print(f'[LOG] Журнал работы: {telemetry.path}')
    inp = InputController()

    # Гарантия отпускания клавиш даже при Ctrl+Break, закрытии окна консоли (крестик), выходе из системы
    def _sigbreak_handler(signum, frame):
        raise KeyboardInterrupt()

    try:
        signal.signal(signal.SIGBREAK, _sigbreak_handler)
    except Exception:
        pass

    HANDLER_ROUTINE = ctypes.WINFUNCTYPE(w.BOOL, w.DWORD)

    def _console_ctrl_handler(ctrl_type):
        # 0 = Ctrl+C, 1 = Ctrl+Break (их обрабатывает signal -> KeyboardInterrupt в главном потоке)
        # 2 = закрытие окна консоли, 5 = logoff, 6 = shutdown — отпускаем ввод сразу из обработчика
        if ctrl_type in (2, 5, 6):
            try:
                inp.release_all()
            except Exception:
                pass
            return True
        return False

    ctrl_handler_cb = HANDLER_ROUTINE(_console_ctrl_handler)  # сохраняем ссылку от GC
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetConsoleCtrlHandler.argtypes = [ctypes.c_void_p, w.BOOL]
        kernel32.SetConsoleCtrlHandler.restype = w.BOOL
        kernel32.SetConsoleCtrlHandler(ctypes.cast(ctrl_handler_cb, ctypes.c_void_p), True)
    except Exception:
        pass

    overlay = None
    try:
        overlay = Overlay()
        print('[OK] Окно оверлея создано (click-through, без захвата фокуса).')
    except Exception as e:
        print(f'[ОШИБКА] Не удалось создать оверлей: {e} — продолжаю без визуального слоя (бот будет недоступен без предупреждений).')
        traceback.print_exc()
        if desktop:
            desktop.event(f'Не удалось создать оверлей. {e}', 'error')

    keys = desktop.settings['keys'] if desktop else DEFAULT_KEYS
    hotkeys = Hotkeys(VIRTUAL_KEYS[key] for key in keys.values())
    applied_settings = None
    st = None

    esp_on = True
    show_far = False
    overlay_on = True

    mem = None
    reader = None
    bot = None
    pid = None
    game_hwnd = 0
    hwnd_check_t = 0.0
    cursor_retry_until = 0.0
    cursor_fallback_logged = False

    init_retry_after = 0.0
    near_trees = []
    last_tree_scan_t = 0.0
    last_scan_pos = None
    trees_health_t = 0.0

    extra_notice = ''
    extra_notice_until = 0.0
    prev_ov_visible = False
    prev_tick_perf = time.perf_counter()
    fps_smooth = 40.0

    def set_extra_notice(text, dur=4.0):
        nonlocal extra_notice, extra_notice_until
        extra_notice = text
        extra_notice_until = time.time() + dur

    def pressed(action):
        vk = VIRTUAL_KEYS[keys[action]]
        # Always sample the edge, including while our own movement/axe button
        # is held. An ignored press must not be replayed after a focus change.
        if not hotkeys.pressed(vk):
            return False
        if not desktop:
            return True
        if vk in inp.keys_down or (vk == VIRTUAL_KEYS['Mouse1'] and inp.lmb_down):
            return False
        if not is_game_focused(game_hwnd):
            # Keep the original emergency keys, but a mouse click or a letter
            # in the app must never close it or cancel a pending switch to play.
            can_stop = bool(desktop.pending_until or (bot and bot.enabled))
            return can_stop and action in ('toggle', 'exit') and keys[action] == DEFAULT_KEYS[action]
        if vk in MOVE_CODES:
            inp.consume_movement_hotkey(vk)
        return True

    def new_controller():
        controller = BotController(reader, inp, telemetry, selection_mode)
        if desktop:
            controller.trees_cut = desktop.cuts
            desktop.configure(controller)
        return controller

    def apply_settings():
        nonlocal applied_settings, esp_on, show_far, overlay_on, keys, hotkeys
        nonlocal selection_mode, last_tree_scan_t
        settings = desktop.settings
        if settings is applied_settings:
            return
        applied_settings = settings
        if settings['keys'] != keys:
            keys = settings['keys']
            hotkeys = Hotkeys(VIRTUAL_KEYS[key] for key in keys.values())
        esp_on, show_far, overlay_on = settings['esp'], settings['far'], settings['overlay']
        if overlay:
            overlay.settings = settings
        if bot:
            if selection_mode != desktop.selection_mode or bot.far_search_radius != settings['radius']:
                last_tree_scan_t = 0.
            desktop.configure(bot)
        selection_mode = desktop.selection_mode

    def pump_desktop():
        desktop.poll(bot)
        if desktop.closed:
            raise KeyboardInterrupt()
        apply_settings()
        desktop.publish(bot, st)

    def wait_idle(seconds):
        if not desktop:
            time.sleep(seconds)
            return
        end = time.monotonic() + seconds
        while (remaining := end - time.monotonic()) > 0:
            pump_desktop()
            if overlay:
                overlay.pump_messages()
            desktop.pipe.wake.wait(min(.25, remaining))

    def pump_scan():
        if bot.enabled and not is_game_focused(game_hwnd):
            bot.stop('Окно игры не в фокусе')
        pump_desktop()
        if pressed('exit'):
            raise KeyboardInterrupt()
        if pressed('toggle') and bot.enabled:
            bot.toggle()
        if overlay:
            overlay.pump_messages()

    def discover_trees():
        if not desktop:
            return reader.discover_trees()
        desktop.set_phase('connecting', 'Обновляю список деревьев', game_hwnd)
        return read_in_background(lambda _: reader.discover_trees(), None, pump_scan)

    def safe_overlay_draw(st=None, trees=None, bot_ref=None, notice='', fps=0.0):
        if overlay is None:
            return
        nonlocal extra_notice
        nt = extra_notice if (extra_notice and time.time() < extra_notice_until) else ''
        try:
            overlay.draw(
                game_hwnd, st, trees or [], bot_ref,
                esp_on=esp_on, overlay_on=overlay_on,
                show_far=show_far, fps=fps,
                extra_notice=(notice or nt),
            )
        except Exception as e:
            print(f'[Предупреждение] Ошибка отрисовки оверлея: {e}')

    def cleanup_conn():
        nonlocal mem, reader, bot, pid, game_hwnd, near_trees, st
        if bot:
            try:
                if bot.enabled:
                    bot.stop('Игра закрыта / соединение потеряно')
                bot.release_inputs()
            except Exception:
                pass
        inp.release_all()
        telemetry.emit('game_disconnected', pid=pid)
        if reader:
            reader.enemy_sensor.close()
            reader.tree_objs = []
        reader = None
        bot = None
        near_trees = []
        if mem:
            try:
                mem.close()
            except Exception:
                pass
        mem = None
        pid = None
        game_hwnd = 0
        st = None
        if desktop:
            desktop.set_phase('waiting', 'Ожидаю запуск The Forest')

    try:
        while True:
            loop_t0 = time.perf_counter()
            if desktop:
                pump_desktop()

            # ---- End — выход ----
            if pressed('exit'):
                print(f'\n[Выход] Нажата клавиша {keys["exit"]} — отпускаю клавиши и завершаю работу...')
                break

            # ---- Поиск / переподключение к процессу игры ----
            if mem is None or not mem.is_running():
                if mem is not None:
                    print('[!] Процесс игры завершён. Отключаюсь, жду новый запуск TheForest.exe...')
                    cleanup_conn()
                    if bot and bot.enabled:
                        bot.stop('Игра закрыта')
                    inp.release_all()
                pids = find_pids('TheForest.exe')
                if not pids:
                    if desktop:
                        desktop.set_phase('waiting', 'Ожидаю запуск The Forest')
                    if overlay:
                        overlay.pump_messages()
                    wait_idle(1.0)
                    continue
                new_pid = pids[0]
                try:
                    m = Mem(new_pid)
                    print(f'[OK] Подключился к процессу TheForest.exe (PID {new_pid}).')
                    telemetry.emit('game_connected', pid=new_pid)
                    mem = m
                    pid = new_pid
                    reader = None
                    bot = new_controller()  # пересоздадим после init
                    bot.enabled = False
                    game_hwnd = find_game_hwnd(pid)
                    init_retry_after = 0.0
                except Exception as e:
                    print(f'[!] Не удалось открыть процесс PID {new_pid}: {e}')
                    print('    (Если игра запущена от администратора — запустите этот скрипт тоже от администратора, либо игру без админа.)')
                    try:
                        m.close()
                    except Exception:
                        pass
                    if desktop:
                        desktop.set_phase('error', 'Не удалось открыть процесс игры. Проверьте права доступа')
                    wait_idle(3.0)
                    continue

            now = time.time()

            # ---- Обновление HWND окна игры ----
            if now - hwnd_check_t > 2.0 or not u32.IsWindow(game_hwnd or 0):
                game_hwnd = find_game_hwnd(pid)
                hwnd_check_t = now

            # ---- Инициализация ForestReader (один раз на подключение) ----
            if reader is None:
                if now < init_retry_after:
                    safe_overlay_draw(st=None, notice='Ожидаю загрузку мира The Forest...')
                    time.sleep(0.05)
                    continue

                if bot is not None and bot.enabled:
                    bot.stop('Инициализация памяти — клавиши отпущены')
                inp.release_all()

                progress_lines = []

                def on_progress(msg):
                    progress_lines.append(msg)
                    print(f'    [Инициализация] {msg}')
                    sys.stdout.flush()
                    if desktop and msg.startswith('Сканирую деревья'):
                        desktop.set_phase('connecting', 'Ищу деревья в загруженном мире', game_hwnd)
                    safe_overlay_draw(st=None, notice=msg)

                r = None
                try:
                    r = ForestReader(mem)
                    t0 = time.time()
                    if desktop:
                        desktop.set_phase('connecting', 'Ожидаю загрузку мира', game_hwnd)
                        cnt = read_in_background(r.init, on_progress, pump_scan)
                    else:
                        cnt = r.init(progress=on_progress)
                    if not mem.is_running():
                        raise RuntimeError('Процесс игры закрылся во время инициализации')
                    reader = r
                    bot = new_controller()
                    bot.enabled = False
                    bot.status_text = 'Выкл'
                    # No player-state snapshot exists on the first connection yet.
                    # read_state() below creates it before polling the enemy sensor.
                    near_trees = []
                    last_tree_scan_t = 0.0
                    last_scan_pos = None
                    now = time.time()
                    trees_health_t = now
                    print(f'[OK] Инициализация завершена за {time.time() - t0:.1f} с. Объектов деревьев: {cnt}.')
                    telemetry.emit('reader_ready', pid=pid, trees=cnt, detected_rocks=len(reader.nav_rocks),
                                   rock_classes=reader.nav_rock_classes, enemy_classes=[v[0] for v in reader.enemy_sensor.actors.values()])
                    print(f'     Бот ВЫКЛЮЧЕН. Разверните игру, возьмите топор в руки и нажмите {keys["toggle"]} для старта.')
                    sys.stdout.flush()
                    set_extra_notice(f'Оверлей готов! {keys["toggle"]} — старт бота, {keys["esp"]} — ESP', dur=5.0)
                except Exception as e:
                    if r is not None:
                        r.enemy_sensor.close()
                    reader = None
                    msg = str(e)
                    telemetry.emit('reader_init_error', pid=pid, error=msg, error_type=type(e).__name__,
                                   stage=progress_lines[-1] if progress_lines else None)
                    print(f'[!] Не удалось инициализировать чтение игры: {msg}')
                    print('    Убедитесь, что вы загрузили сохранение и находитесь в игровом мире (не в главном меню).')
                    print('    Повторная попытка через 5 секунд...')
                    sys.stdout.flush()
                    init_retry_after = time.time() + 5.0
                    if desktop:
                        desktop.set_phase('connecting', 'Ожидаю загрузку сохранения', game_hwnd)
                    set_extra_notice(f'Ожидание мира: {msg[:70]}', dur=5.0)
                    safe_overlay_draw(st=None, notice=f'Ожидаю мир: {msg[:60]}')
                    wait_idle(1.0)
                    continue

            # --- Основной цикл чтения / бота / оверлея ---

            # Чтение состояния игрока каждый кадр
            try:
                st = reader.read_state()
            except Exception as e:
                print(f'[!] Ошибка чтения состояния игрока: {e}')
                inp.release_all()
                if bot:
                    bot.stop('Ошибка чтения памяти')
                if desktop:
                    desktop.set_phase('error', 'Не удалось прочитать состояние игрока', game_hwnd)
                st = {'ok': False, 'pos': None}
                time.sleep(0.05)
                continue

            if st.get('ok') and st.get('pos'):
                try:
                    st['enemy_scan'] = reader.enemy_sensor.poll(st['pos'], now)
                except Exception as e:
                    st['enemy_scan'] = {'status':'unavailable','enemies':[],'sources':[],'error':str(e)}
            if desktop:
                if st.get('ok') and st.get('pos') and game_hwnd:
                    desktop.set_phase('ready', hwnd=game_hwnd)
                else:
                    desktop.set_phase('connecting', 'Ожидаю загрузку персонажа', game_hwnd)

            # Проверка целостности списка деревьев (смена сцены / перезагрузка сейва)
            if now - trees_health_t > 4.0:
                trees_health_t = now
                need_rescan = False
                try:
                    cur_lod_vt = reader.get_vt(reader.lod_klass)
                    if cur_lod_vt and cur_lod_vt != reader.lod_vt:
                        reader.lod_vt = cur_lod_vt
                        need_rescan = True
                    if not check_trees_health(mem, reader):
                        need_rescan = True
                except Exception:
                    need_rescan = True
                if need_rescan:
                    print('[i] Обнаружено изменение набора деревьев (смена сцены/загрузка). Пересканирую...')
                    bot.navigator.forget()
                    if bot.enabled:
                        bot._drop_target('Пересканирование деревьев', ban_s=0.0, now=now)
                        bot.release_inputs()
                    else:
                        inp.release_all()
                    bot.reset_tree_selection('Смена сцены / пересканирование', now=now, world_changed=True)
                    telemetry.emit('world_rescan', reason='scene_change')
                    try:
                        cnt = discover_trees()
                        print(f'[i] Пересканирование завершено: {cnt} деревьев.')
                    except Exception as e:
                        print(f'[!] Ошибка пересканирования: {e}')
                        if desktop:
                            desktop.event(f'Ошибка пересканирования. {e}', 'error')
                    near_trees = []
                    last_tree_scan_t = 0.0
                    last_scan_pos = None
                    trees_health_t = time.time()
                    # The pre-rescan player and enemy snapshot is stale. Don't tick
                    # the controller on it; read a fresh snapshot next iteration.
                    continue

            # --- Хоткеи ---
            if pressed('esp'):
                esp_on = not esp_on
                if desktop:
                    desktop.patch({'esp': esp_on})
                print(f'[{keys["esp"]}] ESP деревьев: {"ВКЛ" if esp_on else "ВЫКЛ"}')
                set_extra_notice(f'ESP деревьев: {"ВКЛ" if esp_on else "ВЫКЛ"}', 2.0)

            if pressed('far'):
                show_far = not show_far
                if desktop:
                    desktop.patch({'far': show_far})
                print(f'[{keys["far"]}] Показ дальних непроверенных деревьев: {"ВКЛ" if show_far else "ВЫКЛ"}')
                set_extra_notice(f'Дальние (непроверенные): {"ВКЛ" if show_far else "ВЫКЛ"}', 2.5)

            if pressed('overlay'):
                overlay_on = not overlay_on
                if desktop:
                    desktop.patch({'overlay': overlay_on})
                print(f'[{keys["overlay"]}] Оверлей целиком: {"ПОКАЗАН" if overlay_on else "СКРЫТ"}')

            if pressed('rescan') or (desktop and desktop.rescan):
                source = 'Приложение' if desktop and desktop.rescan else keys['rescan']
                print(f'[{source}] Принудительное пересканирование деревьев...')
                bot.navigator.forget()
                if bot.enabled:
                    bot._drop_target(f'Пересканирование деревьев ({source})', ban_s=0.0, now=time.time())
                    bot.release_inputs()
                else:
                    inp.release_all()
                bot.reset_tree_selection(f'{source} — пересканирование', now=now)
                telemetry.emit('world_rescan', reason=source)
                safe_overlay_draw(st, near_trees, bot, notice='Пересканирую деревья...')
                t0 = time.time()
                try:
                    cnt = discover_trees()
                    print(f'[{source}] Готово за {time.time() - t0:.1f} с: {cnt} объектов LOD_Trees.')
                    if desktop:
                        desktop.event(f'Поиск завершён. Найдено деревьев — {cnt}')
                    set_extra_notice(f'Пересканирование завершено: {cnt} деревьев', 3.0)
                except Exception as e:
                    print(f'[{source}] Ошибка: {e}')
                    if desktop:
                        desktop.event(f'Ошибка пересканирования. {e}', 'error')
                    set_extra_notice(f'Ошибка пересканирования: {e}', 4.0)
                near_trees = []
                last_tree_scan_t = 0.0
                last_scan_pos = None
                trees_health_t = time.time()
                # Refresh state and enemy coordinates after the blocking rescan.
                continue

            if pressed('mode') and is_game_focused(game_hwnd):
                selection_mode = bot.toggle_selection_mode(now)
                last_tree_scan_t = 0.0
                notice = f'{keys["mode"]} — {bot.selection_label}'
                if bot.active_selection_mode != selection_mode:
                    notice += ' (со следующей цели)'
                if desktop:
                    desktop.patch({'mode': 'rings' if bot.uses_rings else 'nearest'})
                else:
                    try:
                        SELECTION_FILE.write_text(selection_mode + '\n', encoding='utf-8')
                    except OSError as exc:
                        print(f'[F9] Не удалось сохранить режим: {exc}')
                        notice += ' — только на этот запуск'
                print(notice)
                set_extra_notice(notice, 3.0)

            toggle = pressed('toggle')
            if desktop and desktop.pending_until:
                # F6 (or the chosen toggle key) cancels an outstanding UI start.
                if toggle:
                    desktop.pending_until = 0.
                    toggle = False
                else:
                    toggle = desktop.take_start(is_game_window_ready(game_hwnd) and is_game_focused(game_hwnd))
            if toggle:
                if not st.get('ok') or not st.get('pos'):
                    print(f'[{keys["toggle"]}] Не могу включить бота: позиция игрока ещё не читается (вы в мире?).')
                    set_extra_notice('Бот не запущен: игрок не найден', 3.0)
                else:
                    was_enabled = bot.enabled
                    bot.toggle(st['pos'])
                    if not was_enabled and bot.enabled:
                        last_tree_scan_t = 0.0
                        near_trees = []
                        cursor_retry_until = time.perf_counter() + CURSOR_STARTUP_RETRY_S
                        cursor_fallback_logged = False
                        print(f'[{keys["toggle"]}] Бот ВКЛЮЧЁН. {bot.selection_label}, радиус {bot.far_search_radius:g} м.')
                        if bot.uses_rings:
                            x, _, z = bot.harvest_origin
                            print(f'     Центр X={x:.1f}, Z={z:.1f}. Кольца по {bot.ring_width_m:g} м.')
                        if not st.get('is_axe'):
                            print('     ВНИМАНИЕ: сейчас в руках не топор! Бот будет ждать, пока вы возьмёте топор.')
                        set_extra_notice(f'Бот включён ({keys["toggle"]} — стоп)', 2.5)
                    else:
                        print(f'[{keys["toggle"]}] Бот ВЫКЛЮЧЕН ({bot.status_text}).')

            # Один снимок для ESP, навигации у игрока и всей области вокруг старта.
            if st.get('ok') and st.get('pos'):
                p = st['pos']
                moved = 999.0
                if last_scan_pos is not None:
                    moved = math.hypot(p[0] - last_scan_pos[0], p[2] - last_scan_pos[2])
                if (now - last_tree_scan_t >= 0.4) or (moved > 5.0 and now - last_tree_scan_t >= 0.12):
                    try:
                        # После первого удара модель cut ещё можно дорубить.
                        near_trees = reader.read_near_trees(p, bot.far_search_radius, include_cut=True,
                                                            extra_center=bot.harvest_origin if bot.uses_rings else None)
                    except Exception as e:
                        print(f'[Предупреждение] Ошибка read_near_trees: {e}')
                    last_tree_scan_t = now
                    last_scan_pos = (p[0], p[1], p[2])

            # --- Тик бота ---
            t_now_perf = time.perf_counter()
            dt = max(0.005, min(0.2, t_now_perf - prev_tick_perf))
            prev_tick_perf = t_now_perf
            fps_smooth = fps_smooth * 0.9 + (1.0 / max(dt, 0.005)) * 0.1

            # Чтение игры и поиск деревьев могут занять время. Проверяем окно
            # после них, перед управлением, независимо от видимости оверлея.
            if desktop and (desktop.pipe.disconnected.is_set() or desktop.pipe.wake.is_set()):
                pump_desktop()
            game_ready = is_game_window_ready(game_hwnd)
            game_focus = is_game_focused(game_hwnd)
            try:
                if bot is not None:
                    if bot.enabled:
                        if (game_ready and game_focus and st.get('ok') and st.get('cursor_lock') == 1
                                and st.get('time_scale', 1.) >= .05):
                            inp.cursor.ensure(game_hwnd)
                            cursor_retry_until = 0.0
                            if inp.cursor.fallback and not cursor_fallback_logged:
                                telemetry.emit('cursor_fallback', run_id=bot.run_id, mode='position_guard')
                                cursor_fallback_logged = True
                        else:
                            # В том числе на первом кадре меню, до тайм-аута Unity.
                            inp.cursor.release()
                    bot.tick(st, near_trees, game_focus, game_ready and st.get('ok', False), dt=dt, now=now)
            except CursorGuardError as e:
                # После F6 Windows может ещё не разрешать захват. До его
                # подтверждения пропускаем тик, сохраняя хоткеи и автостоп.
                if (t_now_perf < cursor_retry_until and is_game_window_ready(game_hwnd)
                        and is_game_focused(game_hwnd)):
                    bot.release_inputs()
                    bot.status_text = 'Жду захвата мыши в игре...'
                else:
                    bot.stop(str(e))
                    bot.notify(f'Бот остановлен. {e}. {keys["toggle"]} — продолжить.', 6.0)
                    print(f'[Стоп] {e}.')
            except Exception as e:
                print(f'[ОШИБКА в bot.tick] {e} — бот остановлен, клавиши отпущены.')
                traceback.print_exc()
                try:
                    bot.stop(f'Ошибка логики: {str(e)[:50]}')
                except Exception:
                    pass
                inp.release_all()

            # Если бот выключен — клавиши и кнопки мыши всегда отпущены
            if bot is not None and not bot.enabled and (inp.keys_down or inp.lmb_down):
                inp.release_all()

            # --- Отрисовка оверлея ---
            cur_extra = extra_notice if (extra_notice and time.time() < extra_notice_until) else ''
            safe_overlay_draw(st, near_trees if esp_on else [], bot, notice=cur_extra, fps=fps_smooth)

            # Поясняем в консоли, почему оверлей появился/исчез (чтобы не было путаницы с Insert/фокусом)
            ov_vis = bool(overlay and overlay.visible)
            if ov_vis != prev_ov_visible:
                prev_ov_visible = ov_vis
                if not overlay_on:
                    print(f'[i] Оверлей скрыт. Нажмите {keys["overlay"]}, чтобы вернуть.')
                elif not game_focus:
                    print('[i] Оверлей скрыт: окно игры не в фокусе (кликните по игре).')
                else:
                    print('[i] Оверлей показан поверх окна игры.')
                sys.stdout.flush()

            # Поддержание частоты цикла ~40 Гц
            elapsed = time.perf_counter() - loop_t0
            sleep_s = 0.024 - elapsed
            if sleep_s > 0:
                time.sleep(sleep_s)

    except KeyboardInterrupt:
        print('\n[Выход] Останавливаю бота и отпускаю клавиши...')
    finally:
        try:
            inp.release_all()
        except Exception:
            pass
        if bot:
            try:
                if bot.enabled:
                    bot.stop('Выход из скрипта')
                bot.release_inputs()
            except Exception:
                pass
        if overlay:
            try:
                overlay.close()
            except Exception:
                pass
        if reader:
            reader.enemy_sensor.close()
        if mem:
            try:
                mem.close()
            except Exception:
                pass
        telemetry.close()
        print('[OK] Все клавиши отпущены, оверлей закрыт. До встречи!')


def run_single_instance(desktop=None):
    # Обе копии читают F6 глобально. Проверяем дубликат до создания
    # InputController, чтобы выход второй копии не отпустил клавиши первой.
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, w.BOOL, w.LPCWSTR]
    kernel.CreateMutexW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    u32.FindWindowW.argtypes = [w.LPCWSTR, w.LPCWSTR]
    u32.FindWindowW.restype = w.HWND
    ctypes.set_last_error(0)
    handle = kernel.CreateMutexW(None, False, INSTANCE_MUTEX)
    error = ctypes.get_last_error()
    if not handle:
        reason = f'Не удалось проверить запуск второй копии. {ctypes.WinError(error)}'
        print(f'[Стоп] {reason}')
        if desktop:
            desktop.fail(reason)
            return 2
        return
    try:
        # У v5/v6 ещё нет мьютекса, но их окно существует даже при скрытом ESP.
        if error == ERROR_ALREADY_EXISTS or u32.FindWindowW(Overlay.CLASS_NAME, None):
            print('[Стоп] Лесоруб уже запущен. Для смены версии нажмите End, '
                  'дождитесь выхода старой копии и запустите скрипт один раз.')
            if desktop:
                desktop.fail('Лесоруб уже запущен. Закройте предыдущую копию.')
                return 2
            return
        if desktop:
            run(desktop)
        else:
            run()
    finally:
        kernel.CloseHandle(handle)


def run_desktop(test=False):
    output = sys.stdout.fileno()
    with contextlib.redirect_stdout(sys.stderr):
        pipe = JsonLines(sys.stdin.fileno(), output)
        try:
            directory = os.environ.get('FOREST_FARM_DATA') or Path(__file__).with_name('data')
            desktop = DesktopBridge(pipe, directory)
            if test:
                desktop.run_test()
            else:
                try:
                    return run_single_instance(desktop)
                except Exception as exc:
                    desktop.fail(f'Сбой в работе лесоруба. {exc}')
                    raise
        finally:
            pipe.close()


if __name__ == '__main__':
    if '--desktop' in sys.argv or '--desktop-test' in sys.argv:
        sys.exit(run_desktop(test='--desktop-test' in sys.argv))
    else:
        run_single_instance()
