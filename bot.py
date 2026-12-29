"""
Автоматический лесоруб. F9 переключает выбор между ближайшим деревом и кольцами от старта.

Управление только через симуляцию ввода (SendInput), без записи в память.
Старт всегда ВЫКЛЮЧЕН. Включается/выключается хоткеем F6.
"""
import math
import time
import uuid
from forest_mem import wrap_pi
from navigation import LocalNavigator, distance as nav_distance
from threats import ThreatMap
from chop_speed import CHOP_REVISION, BASELINE, PLANE_FAST, FAST_FALLBACK_SWINGS, timing_for

# Константы режимов (состояния работающего бота)
MODE_RINGS = 'start-rings-v1'
MODE_NEAREST = 'nearest-safe-v1'
SELECTION_LABELS = {MODE_RINGS: 'По кругу от старта', MODE_NEAREST: 'Ближайшее к игроку'}
STRIKE_RANGE_REVISION = 'tight-trunk-v2'
CHOP_MOTION_REVISION = 'moving-chop-v2'
FELLING_REVISION = 'fast-felling-v1'
CHOP_RECOVERY_REVISION = 'chop-recovery-v9'

ST_WALK = 'WALK'
ST_CHOP = 'CHOP'
ST_FALL = 'FALL'
ST_EVADE = 'EVADE'
ST_IDLE = 'IDLE'  # включён, но живых деревьев рядом не найдено (ждёт на месте)


class BotController:
    def __init__(self, reader, inp, telemetry=None, selection_mode=MODE_RINGS):
        self.reader = reader
        self.inp = inp
        self.telemetry = telemetry
        self.selection_mode = selection_mode
        self.toggle_key = 'F6'
        self.threats = ThreatMap()
        self.enemy_scan_status = 'unavailable'
        self.enemy_sources = []
        self.enemy_ids = set()
        self.nearest_enemy_dist = float('inf')
        self.no_safe_trees = False
        self.threat_last_health = None
        self._reset_evade()
        self.confirmed_felled = set()
        self.run_id = None
        self.run_start_cuts = 0
        self.attempt = None
        self.last_player = None
        self.next_sample_t = 0.0

        self.enabled = False
        self.state = ST_WALK
        self.status_text = 'Выкл'
        self.last_stop_reason = ''

        # Цель
        self.harvest_origin = None
        self.target_o = 0
        self.target_pos = None
        self.target_hp = -1
        self.target_start_hp = -1
        self.target_initial_view_status = None
        self.target_selection = None
        self.target_t0 = 0.0
        self.walk_timeout_s = 75.
        self.target_far_t0 = None

        # Прогресс и застревание
        self.blacklist = {}  # o -> timestamp конца бана (float('inf') допустимо, но используем часы)
        self.trees_cut = 0
        self.move_check_t = 0.0
        self.move_check_pos = None
        self.stuck_count = 0
        self.last_progress_t = 0.0
        self.min_dist_to_target = 1e9

        # Манёвр обхода препятствия
        self.avoid_until = 0.0
        self.avoid_dir = 1
        self.avoid_yaw_target = 0.0
        self.avoid_jump_until = 0.0
        self.navigator = LocalNavigator()
        self.nav_stall_s = .32
        self._reset_navigation()

        # Рубка
        self.swings = 0
        self.swings_without_damage = 0
        self.last_swing_t = 0.0
        self.lmb_down_until = 0.0
        self.lmb_is_down = False
        self.next_swing_time = 0.0
        self.chop_enter_t = 0.0
        self.step_fwd_until = 0.0
        self.step_back_until = 0.0
        self.next_step_adjust_t = 0.0

        # Таймеры безопасности
        self.start_time = 0.0
        self.cursor_loss_t0 = None
        self.cursor_ever_locked = False
        self.fall_until = 0.0
        self.idle_next_search_t = 0.0

        # Калибровка мыши: k = радианы поворота камеры на 1 пиксель мыши
        self.k_yaw = 0.0065
        self.k_pitch = -0.0055
        self.cal_y_conf = False
        self.cal_p_conf = False
        self.cal_y_hits = 0
        self.cal_p_hits = 0
        self.win_t0 = 0.0
        self.win_yaw0 = 0.0
        self.win_pitch0 = 0.0
        self.win_dx = 0
        self.win_dy = 0
        self.no_turn_dx_accum = 0.0

        # Уведомления для оверлея
        self.notice_text = ''
        self.notice_until = 0.0

        # Параметры
        self.ring_width_m = 12.0
        self.far_search_radius = 240.0  # от точки F6 либо от игрока
        self.chop_reach_dist = 2.85  # approach-to-chop handoff, NOT attack range
        self.chop_stamina_min = 10.
        self.chop_stamina_resume = 18.  # минимум + расход одного взмаха Axe Plane по журналу
        self.chop_stamina_plateau_s = .60
        self.chop_max_dist = 4.4    # reacquisition / terminal confirmation only
        self.chop_orbit_radius = 2.15
        self.chop_strike_max = 2.45
        self.chop_strike_min = 1.30
        self.chop_orbit_slack = .03
        self.chop_range_resume = 2.25
        self.chop_spacing_extra = .05  # только при подтверждённом контакте
        self.chop_range_settle_s = .10
        self.chop_edge_margin = .10  # только для манёвра, дальность удара прежняя
        self.chop_edge_stuck_s = .25
        self.chop_approach_stuck_s = .45
        self.chop_contact_grace_s = .35
        self.chop_retry_grace_s = .15
        self.recovery_arc_limit = 3
        self.recovery_timeout_s = 3.0
        self.chop_root_tolerance = .10
        self.chop_trigger_tolerance = .60
        self.chop_yaw_tol = .095
        self.chop_pitch_tol = .20
        self.moving_yaw_tol = .075
        self.cut_pulse_yaw_tol = .13
        self.orbit_lead_s = .048
        self.chop_center_max_shift = 1.10
        self.chop_aim_lateral_max = .18
        self.chop_interval = BASELINE.swing_interval_s   # темп ударов как при ручной рубке (замер по логу: 0.23-0.35 с)
        self.lmb_hold = BASELINE.lmb_hold_s
        self.max_chop_time = 300.0  # максимум на одно дерево (деревья требуют до ~70 ударов)

        # One physical target per chopping session. Unity swaps the standing
        # object for a _Cut view on the first hit; neither pointer nor HP is completion.
        self.orbit_swings_per_sector = 4
        self.orbit_step_rad = math.radians(55)
        self.orbit_max_s = 5.0
        self.orbit_stuck_s = 1.25
        self.cut_orbit_stuck_s = .60
        self._reset_chop_tracking()
        self.fall_confirm_s = 1.5  # запасная проверка, если не видели взмаха по надрезанному стволу
        self.acquire_timeout_s = 20.0
        self.missing_view_timeout_s = .8
        self.reacquire_timeout_s = 35.0

    # ---------------- Hostile NPC avoidance ----------------
    def _reset_evade(self):
        self.evade_goal = None
        self.evade_started_t = 0.
        self.evade_refresh_t = 0.
        self.evade_clear_t = None
        self.evade_motion_pos = None
        self.evade_motion_t = 0.
        self.evade_failures = 0

    @property
    def enemy_label(self):
        if self.enemy_scan_status != 'ready':
            return f'Датчик врагов: {self.enemy_scan_status} — ожидание'
        d = self.nearest_enemy_dist
        return (f'Врагов обнаружено: {len(self.threats.enemies)} | ближайший: {d:.1f} м' if math.isfinite(d)
                else f'Врагов на том же уровне: 0 (обнаружено всего {len(self.threats.enemies)})')

    def _begin_evade(self, now, reason):
        self._log('evade_start', now, reason=reason, nearest_m=self.nearest_enemy_dist,
                  enemies=[{'id':e.key,'pos':e.pos,'name':e.name} for e in self.threats.enemies])
        if self.target_o:
            self._finish_attempt('interrupted', reason, now)
            self._drop_target(reason, ban_s=0, now=now)
        self.inp.set_held(set())
        self._ensure_lmb_up()
        self._reset_evade()
        self.evade_started_t=now
        self.state=ST_EVADE

    def _tick_evade(self, st, near_trees, dt, now):
        p=st['pos']; player=(p[0],p[2]); nearest=self.threats.nearest(p)
        self._ensure_lmb_up()
        if nearest >= self.threats.resume_radius:
            self.inp.set_held(set())
            if self.evade_clear_t is None:self.evade_clear_t=now
            self.status_text='Опасность позади — проверяю безопасность'
            if now-self.evade_clear_t>=2.0:
                self._log('evade_end', now, elapsed_s=round(now-self.evade_started_t,3), nearest_m=nearest,
                          outcome='clear')
                self._reset_evade();self._reset_navigation()
                self.state=ST_IDLE;self.idle_next_search_t=now
            return
        self.evade_clear_t=None
        if now-self.evade_started_t>20.:
            self._log('evade_end', now, outcome='timeout',nearest_m=nearest)
            self.stop('Не удалось безопасно отойти от врагов — ручное управление',now=now)
            return
        if 0x57 in self.inp.keys_down and self.evade_motion_pos is not None and now-self.evade_motion_t>=.8:
            moved=nav_distance(player,self.evade_motion_pos)
            if moved<.4 and self.evade_goal:
                self.navigator.observe_block(player,self.evade_goal,p[1],now)
                self.evade_goal=None;self.evade_refresh_t=0.
                self._log('evade_collision',now,player_pos=p,nearest_m=nearest)
            self.evade_motion_pos=player;self.evade_motion_t=now
        if self.evade_goal is None and now<self.evade_refresh_t:
            self.inp.set_held(set());return
        if (self.evade_goal is None or nav_distance(player,self.evade_goal)<.8 or
                now>=self.evade_refresh_t or not self.threats.escape_segment_safe(p,self.evade_goal)):
            self._refresh_nav_map(p,near_trees,now)
            static=[o for o in self.nav_obstacles if o.source!='enemy']
            self.evade_goal=self.threats.escape_waypoint(p,static,self.navigator)
            self.evade_refresh_t=now+.65
            if self.evade_goal is None:
                self.inp.set_held(set());self.evade_failures+=1
                self.status_text='Опасность! Нет безопасного направления отхода'
                if self.evade_failures>=3:
                    self._log('evade_end',now,outcome='no_safe_path',nearest_m=nearest)
                    self.stop('Нет безопасного пути отступления — ручное управление',now=now)
                return
            self.evade_failures=0
            self._log('evade_route',now,waypoint=self.evade_goal,nearest_m=nearest)
        yaw=math.atan2(self.evade_goal[0]-player[0],self.evade_goal[1]-player[1])
        self._steer(st,yaw,-.08,dt,now)
        if not self.enabled:return
        if abs(wrap_pi(yaw-st['cam_yaw']))<=.4:
            keys={0x57}
            if (self._stamina(st) or 0.) > 15.:
                keys.add(0x10)  # default sprint while retreating
            self.inp.set_held(keys)
            if self.evade_motion_pos is None:
                self.evade_motion_pos=player;self.evade_motion_t=now
        else:
            self.inp.set_held(set());self.evade_motion_pos=None
        self.status_text=f'ОТОЙТИ ОТ ВРАГОВ: ближайший {nearest:.1f} м'

    def _handle_threats(self, st, near_trees, dt, now):
        """Returns True if normal harvesting is safe to continue this tick."""
        scan=st.get('enemy_scan')
        if scan is None:
            # Unit tests and older diagnostic readers use no sensor. Production
            # main.py always supplies a snapshot, including explicit failures.
            return True
        old_status=self.enemy_scan_status
        self.threats.update(scan)
        self.enemy_scan_status=self.threats.status
        self.enemy_sources=scan.get('sources',[])
        p=st['pos'];self.nearest_enemy_dist=self.threats.nearest(p)
        ids={e.key for e in self.threats.enemies}
        if old_status!=self.enemy_scan_status:
            self._log('enemy_scan_status',now,scan_status=self.enemy_scan_status,sources=self.enemy_sources,
                      scan_age_s=scan.get('scan_age_s'),actor_count=scan.get('actor_count'),
                      actor_validated=scan.get('actor_validated'),error=scan.get('error'))
        if ids!=self.enemy_ids:
            self._log('enemy_observation',now,added=sorted(ids-self.enemy_ids),removed=sorted(self.enemy_ids-ids),
                      enemies=[{'id':e.key,'name':e.name,'pos':e.pos} for e in self.threats.enemies])
            self.enemy_ids=ids
        hp=st.get('hp');damage=(self.threat_last_health is not None and hp is not None and hp<self.threat_last_health-.8)
        if hp is not None:self.threat_last_health=hp
        if damage:
            self._log('damage_detected',now,hp=hp,nearest_m=self.nearest_enemy_dist)
        if self.enemy_scan_status!='ready':
            # Unknown is not safe. Do not send attack/movement until the sensor recovers.
            if self.target_o:
                self._finish_attempt('interrupted','Датчик врагов недоступен',now)
                self._drop_target('Датчик врагов недоступен',ban_s=0,now=now)
            self.inp.set_held(set());self._ensure_lmb_up()
            self.status_text='Датчик врагов недоступен — жду проверку'
            return False
        if damage and self.nearest_enemy_dist>=self.threats.resume_radius:
            self.stop('Потеря здоровья без обнаруженного врага — ручное управление',now=now)
            return False
        if self.state==ST_EVADE or self.nearest_enemy_dist<self.threats.flee_radius or (damage and self.nearest_enemy_dist<self.threats.resume_radius):
            if self.state!=ST_EVADE:self._begin_evade(now,'Враг приблизился / получен урон')
            self._tick_evade(st,near_trees,dt,now)
            return False
        if self.target_pos and not self.threats.tree_safe(self.target_pos):
            self._log('target_unsafe',now,target_pos=self.target_pos,enemy_distance_m=self.threats.nearest(self.target_pos))
            self._finish_attempt('interrupted','Враг рядом с деревом',now)
            self._drop_target('Враг рядом с деревом — выбираю безопасное',ban_s=0,now=now)
        return True

    # ---------------- Local runtime diagnostics ----------------
    def _log(self, event, now=None, **data):
        if self.telemetry is None:
            return
        context = {'run_id': self.run_id, 'selection_mode': self.active_selection_mode,
                   'tree_id': hex(self.target_o) if self.target_o else None,
                   'attempt_id': self.attempt['id'] if self.attempt else None}
        context.update(data)
        self.telemetry.emit(event, now=now, **context)

    def _sample_player(self, st, now):
        if self.telemetry is None:
            return
        pos = tuple(st['pos'])
        row = dict(pos=pos, hp=st.get('hp'), stamina=st.get('stamina'),
                   energy=st.get('energy'), item_id=st.get('item_id'),
                   item_name=st.get('item_name'), yaw=st.get('cam_yaw'),
                   pitch=st.get('cam_pitch'), at_tree=st.get('at_tree'),
                   grounded=st.get('grounded'), state=self.state)
        scan=st.get('enemy_scan')
        if scan is not None:
            observed=sorted(scan.get('enemies',[]),key=lambda e:math.dist(pos,e['pos']))
            row.update(enemy_scan_status=scan.get('status'),enemy_count=len(observed),
                       enemy_sources=scan.get('sources'),enemy_scan_age_s=scan.get('scan_age_s'),
                       enemy_actor_count=scan.get('actor_count'),enemy_actor_validated=scan.get('actor_validated'),
                       enemy_list_verified=scan.get('list_verified'),enemy_scan_error=scan.get('error'),
                       nearest_enemy_m=math.dist(pos,observed[0]['pos']) if observed else None,
                       enemies=observed[:20])
        a = self.attempt
        if a:
            previous = a.get('last_player')
            previous_t = a.get('last_t')
            if previous is not None and previous_t is not None:
                dt = max(0., now-previous_t)
                # The controller has been in this phase since the last tick.
                # The previous sample may still describe the tree we just left.
                phase = self.state
                d = nav_distance((previous['pos'][0],previous['pos'][2]),(pos[0],pos[2]))
                if phase in (ST_WALK, ST_CHOP):
                    prefix = 'walk' if phase == ST_WALK else 'chop'
                    a[prefix+'_s'] += dt
                    # Ignore map reloads/teleports, not normal character movement.
                    if d <= max(2.0, dt*15.0):
                        a[prefix+'_m'] += d
            a['last_player'] = row
            a['last_t'] = now
            for key, name in (('hp','min_hp'),('stamina','min_stamina')):
                v = row.get(key)
                if isinstance(v,(int,float)) and math.isfinite(v):
                    a[name] = v if a.get(name) is None else min(a[name],v)
        self.last_player = row
        if now >= self.next_sample_t:
            self.next_sample_t = now + 2.0
            self._log('sample', now, **row, route_points=len(self.nav_path),
                      learned_obstacles=len(self.navigator.learned), swings=self.swings,
                      sector=self.orbit_sector, target_pos=self.target_pos,
                      tree_view_hp=self.target_hp, status=self.status_text)

    def _begin_attempt(self, now, name):
        if self.telemetry is None:
            return
        if self.last_player is not None:
            self.last_player = dict(self.last_player, state=self.state)
        self.attempt = dict(id=uuid.uuid4().hex[:12], started_t=now, name=name,
                            walk_s=0., chop_s=0., walk_m=0., chop_m=0.,
                            first_chop_t=None, first_swing_t=None, route_plans=0,
                            route_failures=0, collisions=0, orbits=0, orbit_reversals=0,
                            orbit_s=0., contact_losses=0, last_contact=None,
                            last_t=now, last_player=self.last_player,
                            min_hp=None, min_stamina=None)
        self._log('target_start', now, target_pos=self.target_pos, tree_name=name,
                  player=self.last_player, initial_view_hp=self.target_start_hp,
                  initial_view_status=self.target_initial_view_status,
                  selection=self.target_selection, chop_revision=CHOP_REVISION)

    def _finish_attempt(self, outcome, reason, now):
        a = self.attempt
        if not a:
            return
        elapsed=max(0.,now-a['started_t'])
        self._log('target_end', now, outcome=outcome, reason=reason,
                  target_pos=self.target_pos, tree_name=a['name'],
                  elapsed_s=round(elapsed,3), walk_s=round(a['walk_s'],3),
                  chop_s=round(a['chop_s'],3), walk_m=round(a['walk_m'],2),
                  chop_m=round(a['chop_m'],2),
                  first_chop_s=(round(a['first_chop_t']-a['started_t'],3) if a['first_chop_t'] is not None else None),
                  first_swing_s=(round(a['first_swing_t']-a['started_t'],3) if a['first_swing_t'] is not None else None),
                  swings=self.swings, route_plans=a['route_plans'], route_failures=a['route_failures'],
                  collision_count=a['collisions'], orbit_count=a['orbits'], orbit_reversals=a['orbit_reversals'],
                  orbit_s=round(a['orbit_s'] + (max(0.,now-self.orbit_started_t) if self.orbit_active else 0.),3),
                  sectors=self.orbit_sector, contact_losses=a['contact_losses'],
                  min_hp=a['min_hp'], min_stamina=a['min_stamina'], player=self.last_player,
                  chop_revision=CHOP_REVISION, chop_profile_swings=dict(self.chop_profile_swings),
                  initial_view_status=self.target_initial_view_status,
                  fast_fallback=self.chop_fast_fallback, moving_swings=self.moving_swings,
                  chop_motion_revision=CHOP_MOTION_REVISION)
        self.attempt=None

    def _count_attempt(self, key, amount=1):
        if self.attempt is not None:
            self.attempt[key] += amount

    # ---------------- Target cache ----------------
    @property
    def active_selection_mode(self):
        """Для текущего дерева сохраняем режим, в котором оно было выбрано."""
        if self.target_o and self.target_selection:
            return self.target_selection.get('selection_mode', self.selection_mode)
        return self.selection_mode

    @property
    def selection_label(self):
        return SELECTION_LABELS[self.selection_mode]

    @property
    def uses_rings(self):
        return self.selection_mode == MODE_RINGS

    def toggle_selection_mode(self, now=None):
        previous = self.selection_mode
        self.selection_mode = MODE_NEAREST if self.uses_rings else MODE_RINGS
        self.idle_next_search_t = 0.
        self._log('selection_mode_changed', now, previous_mode=previous,
                  selection_mode=self.selection_mode, run_id=self.run_id if self.enabled else None,
                  pending=self.active_selection_mode != self.selection_mode)
        return self.selection_mode

    def reset_tree_selection(self, reason, now=None, world_changed=False):
        """Only a new world invalidates previously confirmed tree identities."""
        now=time.time() if now is None else now
        self._log('target_selection_reset', now, reason=reason, world_changed=world_changed,
                  known_felled=len(self.confirmed_felled), blacklist_size=len(self.blacklist))
        if world_changed:
            self.harvest_origin = None
            self.confirmed_felled.clear()
            self.blacklist.clear()
            self.navigator.forget()
        self.no_safe_trees=False
        self.idle_next_search_t=now

    def _reset_navigation(self):
        """Clear the current route, retaining learned obstacles for other trees."""
        self.nav_path = []
        self.nav_obstacles = []
        self.nav_refresh_t = 0.0
        self.nav_retry_t = 0.0
        self.nav_plan_failures = 0
        self.nav_collisions = 0
        self.nav_motion_pos = None
        self.nav_motion_wp = None
        self.nav_motion_t = 0.0

    def _refresh_nav_map(self, ppos, near_trees, now):
        rocks = []
        get_rocks = getattr(self.reader, 'read_nav_obstacles', None)
        if get_rocks:
            try:
                rocks = get_rocks(ppos)
            except Exception:
                rocks = []  # optional rock sensor; collision feedback still works
        self.nav_obstacles = self.navigator.collect(ppos, near_trees, rocks, now) + self.threats.obstacles(ppos)
        self.nav_refresh_t = now + .45

    def _walk_navigation(self, st, near_trees, pos, dt, now):
        """Follow waypoints, learn unknown collisions, and replan without changing the tree."""
        ppos = st['pos']
        player = (ppos[0], ppos[2])
        target = (pos[0], pos[2])
        dxz = nav_distance(player, target)
        cam_yaw = st['cam_yaw']
        cam_pos = st.get('cam_pos') or (ppos[0], ppos[1]+1.9, ppos[2])
        self._ensure_lmb_up()

        # Consume reached waypoints (short radius avoids cutting corners).
        while self.nav_path and nav_distance(player, self.nav_path[0]) <= .42:
            self.nav_path.pop(0)
            self.nav_motion_pos = self.nav_motion_wp = None
            self.last_progress_t = now
        threats = self.threats.obstacles(ppos)
        if self.nav_path and not self.navigator.clear_segment(player, self.nav_path[0], threats):
            self.nav_path=[];self.nav_motion_pos=self.nav_motion_wp=None
            self.inp.set_held(set());self.nav_refresh_t=0.
            self._log('route_enemy_replan',now,player_pos=ppos)
        if now >= self.nav_refresh_t:
            self._refresh_nav_map(ppos, near_trees, now)
            if self.nav_path and not self.navigator.clear_segment(player, self.nav_path[0], self.nav_obstacles):
                self.nav_path = []
                self.nav_motion_pos = self.nav_motion_wp = None
                self.inp.set_held(set())

        # Не разворачиваемся к пройденному углу. При срезе оставляем запас
        # на границе препятствий и отдельно проверяем свежие позиции врагов.
        if (len(self.nav_path) > 1 and nav_distance(player, self.nav_path[0]) <= 1.2
                and self.navigator.clear_segment(player, self.nav_path[1], self.nav_obstacles, margin=.35)
                and self.navigator.clear_segment(player, self.nav_path[1], threats)):
            previous = self.nav_path.pop(0)
            self.nav_motion_pos = self.nav_motion_wp = None
            self.last_progress_t = now
            self._log('route_shortcut', now, player_pos=ppos, skipped=previous, waypoint=self.nav_path[0])

        # Feedback must measure a continuous forward command. Turning in place
        # or pausing is not a collision, nor is a moving detour away from the target.
        wp = self.nav_path[0] if self.nav_path else None
        if wp and 0x57 in self.inp.keys_down:
            if self.nav_motion_pos is None or self.nav_motion_wp != wp:
                self.nav_motion_pos, self.nav_motion_wp, self.nav_motion_t = player, wp, now
            elif now - self.nav_motion_t >= self.nav_stall_s:
                elapsed = now - self.nav_motion_t
                moved = nav_distance(player, self.nav_motion_pos)
                gained = nav_distance(self.nav_motion_pos, wp) - nav_distance(player, wp)
                # Быстро реагируем на упор. Для скольжения и медленного
                # прохода по склону оставляем полное окно наблюдения.
                stopped = moved < .20 and gained < .18
                if stopped or (elapsed >= .85 and (moved < .38 or gained < .22)):
                    self.navigator.observe_block(player, wp, ppos[1], now)
                    self.nav_collisions += 1
                    self._count_attempt('collisions')
                    self._log('collision', now, player_pos=ppos, waypoint=wp, moved_m=round(moved,3),
                              progress_m=round(gained,3), collision_count=self.nav_collisions,
                              elapsed_s=round(elapsed,3), early=elapsed < .85)
                    self.inp.set_held(set())
                    self.nav_motion_pos = self.nav_motion_wp = None
                    self.nav_path = []
                    self._refresh_nav_map(ppos, near_trees, now)
                    self.last_progress_t = now
                    self.nav_retry_t = now
                    if self.nav_collisions >= 14:
                        self._drop_target('Обход не найден — временно пропускаю дерево', ban_s=120.0, now=now)
                        return
                elif moved >= .38 and gained >= .22:
                    self.nav_motion_pos, self.nav_motion_t = player, now
                    self.last_progress_t = now
        else:
            self.nav_motion_pos = self.nav_motion_wp = None

        if not self.nav_path:
            if now < self.nav_retry_t:
                self.inp.set_held(set())
                self.status_text = 'Ищу проход вокруг препятствия...'
                return
            plan_t = time.perf_counter()
            self.nav_path = self.navigator.plan(player, target, self.nav_obstacles) or []
            self._count_attempt('route_plans')
            path_m = sum(nav_distance(a,b) for a,b in zip([player]+self.nav_path,self.nav_path))
            self._log('route_plan', now, found=bool(self.nav_path), waypoints=self.nav_path,
                      path_m=round(path_m,2), computation_ms=round((time.perf_counter()-plan_t)*1000,3),
                      obstacles=len(self.nav_obstacles), learned=len(self.navigator.learned))
            if not self.nav_path:
                self._count_attempt('route_failures')
                self.inp.set_held(set())
                self.nav_plan_failures += 1
                self.nav_retry_t = now + .6
                self.status_text = 'Маршрут заблокирован — перестраиваю'
                if self.nav_plan_failures >= 4:
                    self._drop_target('Нет доступного маршрута — следующее дерево', ban_s=90.0, now=now)
                return
            self.nav_plan_failures = 0
            self.nav_motion_pos = self.nav_motion_wp = None
            self.nav_retry_t = now

        wp = self.nav_path[0]
        yaw = math.atan2(wp[0] - player[0], wp[1] - player[1])
        # Only look at the trunk when the segment points toward the approach;
        # on detours look near the horizon instead of aiming through the rock.
        if len(self.nav_path) == 1 and dxz < 8.0 and abs(wrap_pi(yaw - math.atan2(target[0]-player[0], target[1]-player[1]))) < .35:
            aim_y = pos[1] + 1.5
            if pos[1]-ppos[1] < -3.5:
                aim_y = max(aim_y, cam_pos[1]-1.1)
            pitch = math.atan2(aim_y-cam_pos[1], max(dxz, .8))
        else:
            pitch = -.12
        self._steer(st, yaw, pitch, dt, now)
        if not self.enabled:
            return
        turn = wrap_pi(yaw - cam_yaw)
        keys = set()
        if abs(turn) <= .38:
            keys = {0x57}
        elif len(self.nav_path) > 1 and abs(turn) <= math.pi/4 + .38:
            # Входим в обход по диагонали уже на повороте камеры.
            heading = cam_yaw + math.copysign(math.pi/4, turn)
            step = (player[0] + .5*math.sin(heading), player[1] + .5*math.cos(heading))
            if (self.navigator.clear_segment(player, step, self.nav_obstacles)
                    and self.navigator.clear_segment(player, step, threats)):
                keys = {0x57, 0x44 if turn > 0 else 0x41}
        self.inp.set_held(keys)
        if keys:
            if self.nav_motion_pos is None:
                self.nav_motion_pos, self.nav_motion_wp, self.nav_motion_t = player, wp, now
        else:
            self.nav_motion_pos = self.nav_motion_wp = None
        detour = len(self.nav_path) > 1 or abs(wrap_pi(yaw - math.atan2(target[0]-player[0],target[1]-player[1]))) >= .22
        self.status_text = (f'Обход: точек {len(self.nav_path)}, цель {dxz:.1f} м' if detour else
                            f'Иду по маршруту к дереву ({dxz:.1f} м)')

    def _reset_chop_tracking(self):
        self.stamina_wait_t0 = None
        self.stamina_plateau_value = None
        self.stamina_plateau_t = None
        self.chop_go = 0
        self.chop_center = None
        self.orbit_bearing_prev = None
        self.orbit_bearing_t = None
        self.orbit_bearing_rate = 0.
        self.orbit_aim_error = 0.
        self.orbit_lead = 0.
        self.pulse_gap_swing = 0
        self.moving_swings = 0
        self.orbit_delay_swing = 0
        self.chop_contact_seen = False
        self.chop_cut_view = False
        self.swung_at_cut = False
        self.chop_terminal_t0 = None
        self.chop_no_tree_t0 = None
        self.chop_enter_t = 0.0
        self.step_fwd_until = 0.0
        self.step_back_until = 0.0
        self.next_step_adjust_t = 0.0
        self.orbit_active = False
        self.orbit_recovery = False
        self.orbit_from_block = False
        self.recovery_arcs = 0
        self.recovery_started_t = None
        self.orbit_dir = -1  # -1 = D (right), +1 = A (left), in polar coordinates
        self.orbit_start_angle = 0.0
        self.orbit_started_t = 0.0
        self.orbit_progress_t = 0.0
        self.orbit_best_progress = 0.0
        self.orbit_radius = self.chop_orbit_radius
        self.orbit_radius_sample = None
        self.orbit_radius_progress_t = 0.
        self.range_dir = 0
        self.range_motion_t = None
        self.range_best_error = None
        self.range_settle_until = 0.
        self.range_recoveries = 0
        self.edge_arcs = 0
        self.orbit_reversed = False
        self.orbit_settle_until = 0.0
        self.orbit_recover_after = 0.0
        self.orbit_next_swings = self.orbit_swings_per_sector
        self.orbit_sector = 1
        self.chop_timing = BASELINE
        self.chop_item_id = None
        self.chop_fast_fallback = False
        self.chop_profile_swings = {}
        self.pending_swing_observation = None
        self.last_swing_t = 0.0
        self.last_normal_swing_t = None

    @staticmethod
    def _stamina(st):
        value = st.get('stamina')
        return value if isinstance(value, (int, float)) and math.isfinite(value) else None

    def _wait_for_stamina(self, st, now):
        """Приостановить рубку до восстановления, оставив активными проверки игры и цели."""
        stamina = self._stamina(st)
        enough = stamina is not None and stamina >= self.chop_stamina_min
        if self.stamina_wait_t0 is None:
            if enough:
                return False
            self.stamina_wait_t0 = now
            self._log('stamina_wait', now, stamina=stamina, swings=self.swings,
                      resume_at=self.chop_stamina_resume, orbit=self.orbit_active)

        # У уставшего персонажа доступный максимум может быть ниже 18.
        # Время ниже порога удара не засчитываем в ожидание плато.
        if not enough:
            self.stamina_plateau_value = None
        elif self.stamina_plateau_value is None or abs(stamina - self.stamina_plateau_value) >= .1:
            self.stamina_plateau_value = stamina
            self.stamina_plateau_t = now

        if enough and (stamina >= self.chop_stamina_resume
                       or now - self.stamina_plateau_t >= self.chop_stamina_plateau_s):
            elapsed = max(0., now - self.stamina_wait_t0)
            self.stamina_wait_t0 = None
            # Отдых не является застреванием. Продолжаем с той же точки дуги,
            # сохраняя реальное время последнего удара и интервал топора.
            self.chop_enter_t += elapsed
            if self.chop_no_tree_t0 is not None:
                self.chop_no_tree_t0 = min(now, self.chop_no_tree_t0 + elapsed)
            if self.recovery_started_t is not None:
                self.recovery_started_t = min(now, self.recovery_started_t + elapsed)
            if self.orbit_active:
                self.orbit_started_t += elapsed
                self.orbit_progress_t += elapsed
                self.orbit_radius_progress_t += elapsed
            self._log('stamina_resume', now, stamina=stamina, elapsed_s=round(elapsed, 3),
                      plateau=stamina < self.chop_stamina_resume)
            return False

        self._ensure_lmb_up(now, 'stamina')
        self.inp.set_held(set())
        self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])
        self.status_text = (f'Восстанавливаю выносливость: {stamina:.1f} / {self.chop_stamina_resume:g}'
                            if stamina is not None else 'Жду данные о выносливости')
        return True

    def _select_chop_timing(self, st, now):
        item = st.get('item_id')
        # A long series is not proof of missed hits; it only triggers a conservative
        # retry at the known baseline cadence. The target and angles stay unchanged.
        if (self.chop_timing is PLANE_FAST and self.swings >= FAST_FALLBACK_SWINGS
                and not self.chop_fast_fallback):
            self.chop_fast_fallback = True
            self._log('chop_profile_fallback', now, swings=self.swings,
                      reason='many_inputs_without_confirmed_fall', item_id=item)
        wanted = timing_for(item, self.swings, self.chop_fast_fallback)
        if wanted != self.chop_timing or item != self.chop_item_id:
            self.chop_item_id = item
            self.chop_timing = wanted
            if self.last_swing_t:
                self.next_swing_time = max(self.next_swing_time, self.last_swing_t+wanted.swing_interval_s)
            self._log('chop_profile', now, profile=wanted.name, item_id=item,
                      item_name=st.get('item_name'), revision=CHOP_REVISION,
                      swing_interval_s=wanted.swing_interval_s, orbit_settle_s=wanted.orbit_settle_s,
                      swings=self.swings)

    def _observe_swing(self, st, now, final=False):
        """Record stamina response as diagnostic only; not a hit/fall detector."""
        obs=self.pending_swing_observation
        if obs is None:
            return
        elapsed=max(0.,now-obs['t'])
        same_target=self.target_o==obs['target'] and self.state==ST_CHOP
        same_item=st.get('item_id')==obs['item_id']
        moved=math.dist(st['pos'],obs['pos']) if st.get('pos') else float('inf')
        stationary=same_target and same_item and moved<=.25 and not self.inp.keys_down
        if stationary and not final:
            value = self._stamina(st)
            if value is not None:
                obs['min_stamina']=min(obs['min_stamina'],value) if obs['min_stamina'] is not None else value
                obs['samples']+=1
        if final or elapsed>=.30 or not stationary:
            self._log('swing_observation', now, number=obs['number'], profile=obs['profile'],
                      observed_s=round(elapsed,3), stationary=stationary, samples=obs['samples'],
                      stamina_before=obs['stamina_before'], min_stamina=obs['min_stamina'],
                      stamina_drop=(round(obs['stamina_before']-obs['min_stamina'],4)
                                    if obs['stamina_before'] is not None and obs['min_stamina'] is not None else None))
            self.pending_swing_observation=None

    @staticmethod
    def _trunk_angle(player_pos, tree_pos):
        return math.atan2(player_pos[0] - tree_pos[0], player_pos[2] - tree_pos[2])

    @property
    def _chopping_cut(self):
        """Есть контакт с надрезанным стволом и уже был взмах по этой цели."""
        return self.chop_cut_view and self.swings > 0

    def _just_out_of_reach(self, distance):
        return self.chop_strike_max < distance <= self.chop_strike_max + self.chop_edge_margin

    def _strike_distance(self, player, center):
        """Для близких опорных точек ствола отделяем дальность от прицела."""
        distance = math.hypot(player[0] - center[0], player[2] - center[2])
        root = self.target_pos
        # У надрезанной сосны триггер смещён от основания на 6–8 см.
        # Проверяем сам ствол, только если он остаётся в пределах удара.
        # При большем смещении (например, 46 см у тонкой сосны) нужен живой центр.
        if (self._chopping_cut and self._just_out_of_reach(distance)
                and math.hypot(center[0] - root[0], center[2] - root[2]) <= self.chop_root_tolerance):
            root_distance = math.hypot(player[0] - root[0], player[2] - root[2])
            if root_distance <= self.chop_strike_max:
                return root_distance
        return distance

    def _in_strike_range(self, st, distance, now):
        if self.chop_strike_min <= distance <= self.chop_strike_max:
            return True
        # На толстом стволе при смене сектора радиус кратко вырастает
        # с 2,44 до 2,47 м. Разрешаем один взмах у границы после обычного.
        # Сам этот взмах окно не продлевает. Перед первым ударом и во время
        # поиска позиции предел остаётся прежним.
        if not (self.chop_strike_max < distance <= self.chop_strike_max + self.chop_orbit_slack
                and self._chopping_cut and self.last_normal_swing_t is not None
                and (self.lmb_is_down or (self.last_swing_t == self.last_normal_swing_t
                                          and now - self.last_normal_swing_t < .80))
                and (self.orbit_active or self.lmb_is_down)
                and not self.orbit_recovery and not self.orbit_from_block):
            return False
        cam, center, root = st.get('cam_pos'), self.chop_center, self.target_pos
        return bool(cam and center and root
                    and math.hypot(center[0]-root[0], center[2]-root[2]) <= self.chop_root_tolerance
                    and math.hypot(cam[0]-center[0], cam[2]-center[2]) <= self.chop_range_resume)

    def _begin_orbit(self, now, player_pos, tree_pos, distance, recovery=False, reason='series'):
        self.range_dir=0
        self.range_motion_t=None
        self.range_best_error=None
        self.range_settle_until=0.
        # Measure actual movement around the trunk, never just elapsed key time.
        self.orbit_active = True
        self._count_attempt('orbits')
        self.orbit_from_block = reason == 'strike_range_blocked'
        if recovery or self.orbit_from_block:
            if self.recovery_started_t is None:
                self.recovery_started_t = now
            self.recovery_arcs += 1
        if reason == 'series' and not recovery and self._chopping_cut:
            # Не закрепляем случайное сближение в конце прошлой дуги.
            # При необходимости S добавляется к A/D без остановки рубки.
            self.orbit_radius = self.chop_orbit_radius + self.chop_spacing_extra
        else:
            self.orbit_radius = max(1.65,min(self.chop_orbit_radius,distance))
        self.orbit_radius_sample=distance
        self.orbit_radius_progress_t=now
        self._log('orbit_start', now, player_pos=player_pos, radius_m=distance, desired_radius_m=self.orbit_radius,
                  recovery=recovery, reason=reason, swings=self.swings, recovery_arcs=self.recovery_arcs,
                  contact_lost_s=round(now-self.chop_no_tree_t0,3) if self.chop_no_tree_t0 is not None else None)
        self.orbit_recovery = recovery
        self.orbit_start_angle = self._trunk_angle(player_pos, tree_pos)
        self.orbit_started_t = self.orbit_progress_t = now
        self.orbit_turn_until = now
        self.orbit_peak_lead = 0.
        self.orbit_best_progress = 0.0
        self.orbit_reversed = False
        self.step_back_until = self.step_fwd_until = 0.0
        self.orbit_next_swings = self.swings + self.orbit_swings_per_sector
        self.orbit_bearing_prev=None;self.orbit_bearing_t=None;self.orbit_bearing_rate=0.
        # Do not terminate an ordinary click merely because the feet begin moving.
        if recovery or reason!='series':self._ensure_lmb_up()

    def _finish_orbit(self, now, progress=0.0, distance=None, resume=False):
        duration=max(0.,now-self.orbit_started_t)
        self._count_attempt('orbit_s', duration)
        recovery = self.orbit_recovery
        clean=(progress>=self.orbit_step_rad and not self.orbit_reversed and not recovery)
        settle=self.chop_timing.orbit_settle_s if clean else BASELINE.orbit_settle_s
        # После измеренной дуги на уже надрезанном стволе достаточно
        # обычного интервала топора и проверки прицела на каждом тике.
        continuous = (self._chopping_cut or self.swung_at_cut) and not recovery and progress >= self.orbit_step_rad
        # При поиске сигнал нужного дерева может вернуться всего на один кадр.
        # Не задерживаем следующий взмах и не обрываем уже начатый.
        if continuous or resume:
            settle = 0.
        self._log('orbit_end', now, elapsed_s=round(duration,3), progress_deg=round(math.degrees(progress),1),
                  reversed=self.orbit_reversed, recovery=recovery, profile=self.chop_timing.name,
                  peak_lead_deg_s=round(math.degrees(self.orbit_peak_lead),1),
                  settle_s=settle, clean=clean, end_radius_m=distance, desired_radius_m=self.orbit_radius)
        self.orbit_active = False
        self.orbit_recovery = False
        self.orbit_from_block = False
        if progress >= math.radians(18):
            self.orbit_sector += 1
        self.orbit_settle_until = now + settle
        self.orbit_recover_after = now + (self.chop_retry_grace_s if recovery else self.chop_contact_grace_s)
        self.next_swing_time = max(self.next_swing_time, self.orbit_settle_until)
        self.next_step_adjust_t = max(self.next_step_adjust_t, self.orbit_settle_until)
        self.inp.set_held(set())
        if not clean and not continuous and not resume:self._ensure_lmb_up()
        self.orbit_bearing_prev=None;self.orbit_bearing_t=None;self.orbit_bearing_rate=0.

    def _update_chop_center(self, st, target, contact, now):
        """Use a verified live pivot in X/Z; keep the locked LOD identity and root Y."""
        old=self.chop_center or target
        cp=st.get('curr_tree_pos')
        center=old
        if contact and cp and len(cp)==3 and all(math.isfinite(v) for v in cp):
            shift=math.hypot(cp[0]-target[0],cp[2]-target[2])
            if shift<=self.chop_center_max_shift:
                center=(cp[0],target[1],cp[2])
        delta=math.hypot(center[0]-old[0],center[2]-old[2])
        if delta>.025:
            if self.orbit_active:
                before=self._trunk_angle(st['pos'],old);after=self._trunk_angle(st['pos'],center)
                self.orbit_start_angle=wrap_pi(self.orbit_start_angle+wrap_pi(after-before))
                self.orbit_bearing_prev=None;self.orbit_bearing_t=None;self.orbit_bearing_rate=0.
                self.orbit_radius_sample=None
            self._log('chop_center_changed',now,old_center=old,new_center=center,
                      root_offset_m=round(math.hypot(center[0]-target[0],center[2]-target[2]),3))
            self.chop_center=center
        elif self.chop_center is None:
            self.chop_center=tuple(center)
        return self.chop_center

    @staticmethod
    def _chop_aim(st, center, yaw_offset=0., height=1.15):
        p=st['pos'];cam=st.get('cam_pos') or (p[0],p[1]+1.9,p[2])
        dx=center[0]-cam[0];dz=center[2]-cam[2]
        d=math.hypot(dx,dz)
        y=center[1]+height
        # On slopes aim at the reachable part of the upright trunk, not at a
        # root buried below the player's feet. Keep horizontal pivot independent.
        if center[1]-p[1]<-.7:y=max(y,cam[1]-.5)
        return math.atan2(dx,dz)+yaw_offset,math.atan2(y-cam[1],max(d,.6)),d

    def _chop_aim_ready(self, st, yaw, pitch, camera_distance, moving=False):
        err=abs(wrap_pi(yaw-st['cam_yaw']))
        # Небольшое качание камеры вблизи ствола не обрывает начатый
        # импульс. Для нового взмаха и бокового промаха допуски прежние.
        tol = self.moving_yaw_tol if moving else self.chop_yaw_tol
        if self.lmb_is_down:
            tol = self.cut_pulse_yaw_tol if self._chopping_cut else self.chop_yaw_tol
        return (err<=tol and abs(math.sin(err))*camera_distance<=self.chop_aim_lateral_max
                and abs(pitch-st['cam_pitch'])<self.chop_pitch_tol)

    def _orbit_yaw_rate(self, bearing, now, aim_error):
        # Скорость обхода измеряем по позиции игрока. При взмахе камера
        # смещается относительно него и может дать обратный знак скорости.
        correction = 0.
        self.orbit_lead = 0.
        if self.orbit_bearing_t is not None:
            elapsed=now-self.orbit_bearing_t
            if .005<=elapsed<=.22 and self.inp.keys_down.intersection({0x41,0x44}):
                previous = self.orbit_bearing_rate
                raw=max(-4.,min(4.,wrap_pi(bearing-self.orbit_bearing_prev)/elapsed))
                self.orbit_bearing_rate=.65*raw+.35*self.orbit_bearing_rate
                # Уменьшаем доворот, когда камера уже догоняет ствол.
                # Пропускаем запоздавшие кадры и резкую смену направления.
                if (self.cal_y_conf and elapsed <= .08
                        and max(abs(aim_error), abs(self.orbit_aim_error)) < .28):
                    change = (aim_error - self.orbit_aim_error) / elapsed
                    correction = max(-1.5, min(1.5, .30 * change))
                    # После удара персонаж может начать боковой шаг с задержкой,
                    # а затем резко ускориться. Упреждаем только реальный разгон
                    # в сторону шага, пока прицел не обогнал ствол.
                    speed = self.orbit_bearing_rate
                    if (not self.orbit_recovery and not self.orbit_from_block
                            and now - self.orbit_started_t < .40 and speed*self.orbit_dir > .25
                            and (speed-previous)*self.orbit_dir > 0
                            and aim_error*self.orbit_dir >= -.015):
                        lead = (speed-previous) / elapsed * self.orbit_lead_s
                        self.orbit_lead = max(-1.6, min(1.6, lead))
                        self.orbit_peak_lead = max(self.orbit_peak_lead, abs(self.orbit_lead))
            else:self.orbit_bearing_rate=0.
        self.orbit_bearing_prev=bearing;self.orbit_bearing_t=now
        self.orbit_aim_error = aim_error
        return self.orbit_bearing_rate + correction + self.orbit_lead

    def _keep_cut_pulse(self, st, info, center, distance, bearing, dt, now):
        """Пережить один пустой кадр триггера в пределах уже начатого нажатия."""
        if not (self.lmb_is_down and self.swings != self.pulse_gap_swing
                and self.chop_no_tree_t0 == now and st.get('at_tree') == 0
                and not st.get('curr_tree') and not st.get('curr_tree_valid')
                and info.get('exists') and info.get('cv') and info.get('status') == 'cut'
                and self.target_hp > 0 and self.chop_strike_min <= distance <= self.chop_strike_max):
            return False
        yaw, pitch, cam_distance = self._chop_aim(st, center)
        if not self._chop_aim_ready(st, yaw, pitch, cam_distance):
            return False
        if self.orbit_active:
            angle = self._trunk_angle(st['pos'], center)
            if self.orbit_dir * wrap_pi(angle - self.orbit_start_angle) >= self.orbit_step_rad:
                return False
        # Не меняем контакт, таймер отпускания, счётчик взмахов или цель.
        self.pulse_gap_swing = self.swings
        rate = self._orbit_yaw_rate(bearing, now, wrap_pi(yaw-st['cam_yaw'])) if self.orbit_active else 0.
        self._log('swing_trigger_gap', now, number=self.swings, held_s=round(now-self.last_swing_t,3))
        self._steer(st, yaw, pitch, dt, now, yaw_rate=rate, tracking=True)
        return True

    def _tick_orbit(self, st, tree_pos, distance, target_yaw, dt, now, contact=False):
        """Strafe tangentially while steering, with radius feedback and blocked-side recovery."""
        angle = self._trunk_angle(st['pos'], tree_pos)
        progress = self.orbit_dir * wrap_pi(angle - self.orbit_start_angle)
        if progress >= self.orbit_best_progress + math.radians(4):
            self.orbit_best_progress = progress
            self.orbit_progress_t = now
        # Credit real inward progress as well as an angular advance. The bot
        # should not reverse simply because it first has to close a wide gap.
        if self.orbit_radius_sample is None or distance<self.orbit_radius_sample-.06:
            self.orbit_radius_sample=distance
            self.orbit_radius_progress_t=now
            self.orbit_progress_t=now
        elif distance>self.orbit_radius_sample+.12:
            self.orbit_radius_sample=distance
            # При новом сносе наружу опять даём приоритет сближению.
            # Снос не считается продвижением по дуге.
            self.orbit_radius_progress_t=now
        aim_yaw,aim_pitch,cam_distance=self._chop_aim(st,tree_pos)
        in_range = self._in_strike_range(st, distance, now)
        searching = self.orbit_recovery or self.orbit_from_block
        reacquired = searching and contact and in_range
        stalled_s = now - self.orbit_progress_t
        stuck_limit = self.cut_orbit_stuck_s if self._chopping_cut or searching else self.orbit_stuck_s
        blocked = self.orbit_reversed and stalled_s >= stuck_limit
        timed_out = now - self.orbit_started_t >= self.orbit_max_s
        if reacquired or progress >= self.orbit_step_rad or blocked or timed_out:
            # На последнем кадре дуги тоже доворачиваем камеру. Без упреждения,
            # так как боковое движение сейчас закончится.
            self._steer(st, aim_yaw, aim_pitch, dt, now, tracking=True)
            if not self.enabled:
                return
            moving=bool(self.inp.keys_down.intersection({0x41,0x44}))
            aligned = contact and in_range and self._chop_aim_ready(st,aim_yaw,aim_pitch,cam_distance,moving=moving)
            if aligned:
                self._try_swing(now,st,aim_yaw,aim_pitch,moving=moving)
            else:
                self._ensure_lmb_up(now, 'aim')  # Потеря контакта или дистанции обработана до обхода.
            # Даже если обе стороны заблокированы, уже готовый взмах
            # с текущей позиции не должен прерываться при отпускании A/D.
            resume = searching or (aligned and (self.orbit_reversed or timed_out))
            self._finish_orbit(now, max(0., progress), distance, resume=resume)
            if reacquired:
                self.status_text = 'Контакт со стволом восстановлен'
            elif blocked or timed_out:
                self.status_text = 'Обход ограничен — продолжаю рубить'
            else:
                self.status_text = f'Новая сторона: {self.orbit_sector} — навожу топор'
            return
        if stalled_s >= stuck_limit:
            self.orbit_dir *= -1
            self._count_attempt('orbit_reversals')
            self._log('orbit_reverse', now, progress_deg=round(math.degrees(progress),1),
                      stalled_s=round(stalled_s,3), radius_m=round(distance,3))
            self.orbit_start_angle = angle
            self.orbit_progress_t = now
            self.orbit_best_progress = 0.0
            self.orbit_reversed = True
            self.orbit_radius = min(self.chop_range_resume, self.orbit_radius + .10)
            self.orbit_radius_sample=distance
            self.orbit_radius_progress_t=now
            self.orbit_bearing_prev=None;self.orbit_bearing_t=None;self.orbit_bearing_rate=0.
            # Условия удара ниже проверяются и в тик смены направления.
            # Не обрываем текущий импульс ЛКМ при точном наведении.
            stalled_s = 0.
            progress = 0.0
        rate=self._orbit_yaw_rate(target_yaw,now,wrap_pi(aim_yaw-st['cam_yaw']))
        self._steer(st,aim_yaw,aim_pitch,dt,now,yaw_rate=rate,tracking=True)
        if not self.enabled:return
        # A/D moves on a tangent only while the camera faces the trunk.
        # Add a radial correction to keep the axe in reach as the tangent shifts.
        sharp_turn = abs(wrap_pi(target_yaw - st['cam_yaw'])) > .28
        # После резкого поворота даём камере догнать ствол до возврата
        # к боковому шагу. Сохраняем и начатый на месте импульс ЛКМ.
        if sharp_turn:
            self.orbit_turn_until = now + .15
        finish_turn = (now < self.orbit_turn_until and contact and in_range
                       and (now >= self.next_swing_time or self.lmb_is_down)
                       and abs(wrap_pi(aim_yaw - st['cam_yaw'])) > self.moving_yaw_tol)
        if sharp_turn or finish_turn:
            self.inp.set_held(set())
        else:
            self.orbit_turn_until = now
            tangent=0x41 if self.orbit_dir>0 else 0x44
            keys={tangent}
            if distance>self.orbit_radius+.12:
                radial_stall = now - self.orbit_radius_progress_t
                near_edge = contact and self._just_out_of_reach(distance)
                if self.orbit_from_block and distance > self.chop_strike_max:
                    # Прямой подход уже не сработал. Сначала выходим из упора
                    # вбок, затем добавляем W при продвижении по дуге.
                    if self.orbit_best_progress > 0 and stalled_s < self.chop_edge_stuck_s:
                        keys.add(0x57)
                elif self._chopping_cut and distance <= self.chop_strike_max + self.chop_edge_margin:
                    # W может прижимать игрока к стволу и в пределах удара.
                    # До разворота пробуем чистый боковой шаг с тем же прицелом.
                    if stalled_s < self.chop_edge_stuck_s:
                        keys.add(0x57)
                elif near_edge:
                    if not self.range_recoveries and radial_stall < self.chop_edge_stuck_s:
                        keys.add(0x57)
                else:
                    keys.add(0x57)
                    if distance>self.chop_strike_max and radial_stall<.55:
                        keys={0x57}
            elif distance<self.orbit_radius-.18:
                keys.add(0x53)
            self.inp.set_held(keys)
        moving=bool(self.inp.keys_down.intersection({0x41,0x44}))
        reason = None
        if not contact:
            reason = 'contact'
        elif self.orbit_recovery:
            reason = 'recovery'
        elif not in_range:
            reason = 'range'
        elif not self._chop_aim_ready(st, aim_yaw, aim_pitch, cam_distance, moving=moving):
            reason = 'aim' if moving else 'turn'
        if reason is None:
            self._try_swing(now,st,aim_yaw,aim_pitch,moving=moving)
        else:
            # Never keep LMB pressed blindly if the live trigger/aim/range is lost.
            self._ensure_lmb_up(now, reason)
            if (self.telemetry is not None and self.swings != self.orbit_delay_swing
                    and now - self.next_swing_time >= .10):
                # Один снимок на задержку. Обычный sample раз в 2 с пропускает короткие паузы.
                self.orbit_delay_swing = self.swings
                self._log('orbit_swing_delay', now, after_swing=self.swings, reason=reason,
                          overdue_s=round(now-self.next_swing_time,3), radius_m=round(distance,3),
                          progress_deg=round(math.degrees(progress),1),
                          bearing_rate_deg_s=round(math.degrees(self.orbit_bearing_rate),1),
                          lead_deg_s=round(math.degrees(self.orbit_lead),1),
                          peak_lead_deg_s=round(math.degrees(self.orbit_peak_lead),1),
                          yaw_error_deg=round(math.degrees(wrap_pi(aim_yaw-st['cam_yaw'])),2),
                          pitch_error_deg=round(math.degrees(aim_pitch-st['cam_pitch']),2),
                          movement_keys=sorted(self.inp.keys_down))
        if reason is None:
            action = 'Рублю на ходу' if moving else 'Рублю'
            self.status_text = f'{action}: {self.swings} | {math.degrees(max(0.,progress)):.0f}°'
        else:
            self.status_text = f'Обхожу ствол: {math.degrees(max(0.,progress)):.0f}° / {math.degrees(self.orbit_step_rad):.0f}°'

    def _correct_chop_range(self, st, pos, distance, target_yaw, now, contact=False):
        """Use measured radius, not trigger alone; no click until feet stop in range."""
        direction=0
        preferred = self.chop_range_resume
        if contact and not self.swings:
            preferred += self.chop_spacing_extra
        if distance>self.chop_strike_max or (self.range_dir==1 and distance>preferred
                                             and not self._chopping_cut):
            direction=1
        elif distance<self.chop_strike_min or (self.range_dir==-1 and distance<1.46):
            direction=-1
        # Отличаем упор в ствол от обычного подхода. Если уже в пределах
        # удара, не пытаемся любой ценой приблизиться до нужного радиуса.
        progress_m = .07
        edge_stalled = (contact and direction == self.range_dir == 1 and self.range_motion_t is not None
                        and 0x57 in self.inp.keys_down and distance <= self.chop_strike_max + self.chop_edge_margin
                        and now - self.range_motion_t >= self.chop_edge_stuck_s
                        and distance >= self.range_best_error - progress_m)
        if edge_stalled and distance <= self.chop_strike_max:
            direction = 0
        if not direction:
            if self.range_dir:
                resume_cut = self._chopping_cut and self.range_dir == 1
                self._log('strike_range_end',now,distance_m=round(distance,3),direction=self.range_dir,
                          edge_stalled=edge_stalled,resume_cut=resume_cut)
                self.range_dir=0;self.range_motion_t=None;self.range_best_error=None
                self.range_settle_until=now if resume_cut else now+self.chop_range_settle_s
                self.inp.set_held(set());self._ensure_lmb_up()
            if now<self.range_settle_until:
                self.inp.set_held(set());self._ensure_lmb_up();return True
            return False
        self._ensure_lmb_up()
        self.step_fwd_until=self.step_back_until=0.
        error=distance if direction==1 else -distance
        key=0x57 if direction==1 else 0x53
        if direction!=self.range_dir:
            self.range_dir=direction;self.range_motion_t=None;self.range_best_error=error
            self._log('strike_range_start',now,distance_m=round(distance,3),direction=direction,
                      strike_max_m=self.chop_strike_max,preferred_m=preferred)
        self.status_text=f'Подхожу плотнее к стволу ({distance:.2f} м)' if direction>0 else f'Отступаю от ствола ({distance:.2f} м)'
        if ((self.last_swing_t and now-self.last_swing_t<self.chop_timing.orbit_attack_guard_s)
                or abs(wrap_pi(target_yaw-st['cam_yaw']))>.28):
            self.inp.set_held(set());self.range_motion_t=None;return True
        if self.range_motion_t is None or key not in self.inp.keys_down:
            self.range_motion_t=now;self.range_best_error=error
        elif error<self.range_best_error-progress_m:
            self.range_best_error=error;self.range_motion_t=now
        elif (edge_stalled or now-self.range_motion_t >=
              (self.chop_approach_stuck_s if contact and direction == 1 else 1.15)):
            stalled_s = now - self.range_motion_t
            self.inp.set_held(set());self.range_motion_t=None;self.range_dir=0
            self.range_recoveries+=1
            self._log('strike_range_blocked',now,distance_m=round(distance,3),recoveries=self.range_recoveries,
                      edge_stalled=edge_stalled,stalled_s=round(stalled_s,3))
            if self.range_recoveries>=3:
                self._drop_target('Не удалось занять позицию для рубки — без зачёта',ban_s=90.,now=now)
            else:
                self._begin_orbit(now,st['pos'],pos,distance,reason='strike_range_blocked')
            return True
        self.inp.set_held({key})
        return True

    def _contact_is_target(self, st, info, pos):
        """Follow the trigger even when the game replaces the original tree view."""
        if st.get('at_tree') != 1 or not st.get('curr_tree_valid'):
            return False
        go = st.get('curr_tree', 0)
        if not go:
            return False
        native = st.get('curr_tree_native', 0)
        if native and native == info.get('cv_go'):
            return True
        cp = st.get('curr_tree_pos')
        if cp:
            # У соседних клёна и сосны триггеры могут перекрываться. Без
            # точного совпадения объекта допускаем только близкий триггер.
            return math.hypot(cp[0]-pos[0],cp[2]-pos[2]) <= self.chop_trigger_tolerance
        # If transform is temporarily unavailable, only trust the last
        # already associated GameObject, never a new unverified neighbour.
        return go == self.chop_go

    # ---------------- Управление режимом ----------------
    def notify(self, text, duration=4.0):
        self.notice_text = text
        self.notice_until = time.time() + duration

    def toggle(self, pos=None):
        if self.enabled:
            self.stop(f'Остановлен вручную ({self.toggle_key})')
        else:
            self.start(origin=pos)

    def start(self, now=None, origin=None):
        self.enabled = True
        self.harvest_origin = tuple(origin) if origin is not None else None
        self.start_time = now if now is not None else time.time()
        self.run_id = uuid.uuid4().hex[:12]
        self.run_start_cuts = self.trees_cut
        self._reset_evade()
        self.threat_last_health=None
        self.last_player = None
        self.next_sample_t = self.start_time
        self.last_stop_reason = ''
        self.cursor_loss_t0 = None
        self.cursor_ever_locked = False
        self.target_o = 0
        self.target_pos = None
        self.state = ST_IDLE
        self.status_text = 'Поиск цели...'
        self.stuck_count = 0
        self.avoid_until = 0.0
        self.swings = 0
        self.swings_without_damage = 0
        self.step_fwd_until = 0.0
        self.step_back_until = 0.0
        self.win_t0 = 0.0  # окно калибровки инициализируется по первому реальному чтению камеры
        self._reset_chop_tracking()
        self._reset_navigation()
        self.idle_next_search_t = 0.0
        self.inp.release_all()
        self._log('run_start', self.start_time, swing_interval_s=self.chop_interval,
                  origin_pos=self.harvest_origin, ring_width_m=self.ring_width_m if self.uses_rings else None,
                  harvest_radius_m=self.far_search_radius,
                  swings_per_sector=self.orbit_swings_per_sector, orbit_step_deg=math.degrees(self.orbit_step_rad),
                  chop_revision=CHOP_REVISION, plane_swing_interval_s=PLANE_FAST.swing_interval_s,
                  plane_orbit_settle_s=PLANE_FAST.orbit_settle_s, baseline_orbit_settle_s=BASELINE.orbit_settle_s,
                  fallback_after_swings=FAST_FALLBACK_SWINGS, felling_revision=FELLING_REVISION,
                  fallback_confirm_s=self.fall_confirm_s, fall_wait_s=0.,
                  chop_recovery_revision=CHOP_RECOVERY_REVISION, contact_grace_s=self.chop_contact_grace_s,
                  chop_stamina_min=self.chop_stamina_min, chop_stamina_resume=self.chop_stamina_resume,
                  chop_stamina_plateau_s=self.chop_stamina_plateau_s,
                  recovery_arc_limit=self.recovery_arc_limit, recovery_timeout_s=self.recovery_timeout_s,
                  orbit_slack_m=self.chop_orbit_slack, orbit_rate_source='player',
                  orbit_lead_s=self.orbit_lead_s, cut_pulse_yaw_tol_deg=math.degrees(self.cut_pulse_yaw_tol),
                  retry_grace_s=self.chop_retry_grace_s,
                  edge_margin_m=self.chop_edge_margin, edge_stuck_s=self.chop_edge_stuck_s,
                  approach_stuck_s=self.chop_approach_stuck_s,
                   root_tolerance_m=self.chop_root_tolerance, trigger_tolerance_m=self.chop_trigger_tolerance,
                   cut_orbit_stuck_s=self.cut_orbit_stuck_s, nav_stall_s=self.nav_stall_s,
                  missing_view_timeout_s=self.missing_view_timeout_s,
                  orbit_attack_guard_s=BASELINE.orbit_attack_guard_s,
                  strike_range_revision=STRIKE_RANGE_REVISION, strike_min_m=self.chop_strike_min,
                  strike_max_m=self.chop_strike_max, orbit_radius_m=self.chop_orbit_radius,
                  series_radius_m=self.chop_orbit_radius+self.chop_spacing_extra,
                  approach_radius_m=self.chop_range_resume+self.chop_spacing_extra,
                  range_resume_m=self.chop_range_resume, yaw_tolerance_deg=math.degrees(self.chop_yaw_tol),
                  chop_motion_revision=CHOP_MOTION_REVISION, moving_yaw_tolerance_deg=math.degrees(self.moving_yaw_tol))

    def stop(self, reason='Остановлен', now=None):
        was = self.enabled
        now = time.time() if now is None else now
        self._finish_attempt('interrupted', reason, now)
        if was:
            self._log('run_stop', now, reason=reason, selection_mode=self.selection_mode,
                      elapsed_s=round(max(0.,now-self.start_time),3),
                      trees_cut=self.trees_cut-self.run_start_cuts, player=self.last_player)
        self.enabled = False
        self.harvest_origin = None
        self._reset_evade()
        self.state = ST_IDLE
        self.target_o = 0
        self.target_pos = None
        self.target_hp = -1
        self.avoid_until = 0.0
        self.lmb_is_down = False
        self._reset_chop_tracking()
        self._reset_navigation()
        self.status_text = reason
        self.last_stop_reason = reason
        self.inp.release_all()

    def release_inputs(self):
        self.lmb_is_down = False
        self.inp.release_all()

    # ---------------- Выбор цели ----------------
    def _tree_name(self, o):
        try:
            lookup = getattr(self.reader, 'tree_short_name', None)
            return lookup(o) if lookup else None
        except Exception:
            return None

    def _prune_blacklist(self, now):
        dead_keys = [k for k, exp in self.blacklist.items() if exp <= now]
        for k in dead_keys:
            self.blacklist.pop(k, None)

    def _ensure_harvest_origin(self, pos):
        # После смены мира координаты берём из первого свежего кадра, до
        # ожидания топора и возможного отступления. Ручной F5 центр сохраняет.
        if self.harvest_origin is None:
            self.harvest_origin = tuple(pos)
        return self.harvest_origin

    def _ring_number(self, radius):
        # Первая полоса включает и сам центр, и внешнюю границу 12 м.
        return max(1, math.ceil(radius / self.ring_width_m))

    def _pick_target(self, near_trees, st, now):
        """Общие проверки цели, два способа задать центр поиска и порядок выбора."""
        self._prune_blacklist(now)
        self.no_safe_trees=False
        ppos=st['pos']
        origin = self._ensure_harvest_origin(ppos)
        rings = self.uses_rings
        center = origin if rings else ppos
        counts=dict(scanned=len(near_trees or ()), eligible=0, dangerous=0,
                    blacklisted=0, inaccessible=0, unavailable=0, felled=0, small_trees=0,
                    outside_radius=0)
        candidates=[];seen=set()
        allowed=('alive','far','cut','no_cv')
        max_stale_shift=3.

        def radius_at(pos):
            return math.hypot(pos[0] - center[0], pos[2] - center[2])

        def priority(distance, radius, oid):
            if rings:
                return (self._ring_number(radius), distance, radius, oid)
            return (distance, oid)

        def viable_position(pos):
            if not pos or len(pos)!=3 or not all(math.isfinite(v) for v in pos):return False
            dxz=math.hypot(pos[0]-ppos[0],pos[2]-ppos[2]);dy=pos[1]-ppos[1]
            return (abs(dy)<=35.
                    and not (dxz<14. and abs(dy)>9.5)
                    and not (dxz<=self.chop_reach_dist and not -8.<=dy<=4.2))

        for tr in near_trees or ():
            o=tr.get('o');pos=tr.get('pos')
            if not o or o in seen:continue
            seen.add(o)
            if o in self.confirmed_felled or tr.get('status','far') not in allowed:
                counts['felled']+=1;continue
            if o in self.blacklist:
                counts['blacklisted']+=1;continue
            if not viable_position(pos):
                counts['inaccessible']+=1;continue
            radius = radius_at(pos)
            if radius > self.far_search_radius:
                counts['outside_radius'] += 1
                continue
            if not self.threats.tree_safe(pos):
                counts['dangerous']+=1;continue
            # Уточнение координат может перенести дерево через границу кольца.
            # Сортируем по лучшему возможному месту с учётом допустимого сдвига.
            min_radius = max(0., radius - max_stale_shift)
            min_distance = max(0., math.dist(ppos, pos) - max_stale_shift)
            bound = priority(min_distance, min_radius, o)
            candidates.append((bound, pos))
        counts['eligible']=len(candidates)
        candidates.sort()
        best=None
        for bound, pos in candidates:
            if best is not None and bound >= best[0]:
                break
            o = bound[-1]
            try:
                info=self.reader.read_tree_target(o)
            except Exception:
                counts['unavailable']+=1;continue
            if not info.get('exists'):
                counts['unavailable']+=1;continue
            if info.get('terminal') or (info.get('wd') and not info.get('cv')):
                self.blacklist[o]=now+600.
                counts['felled']+=1;continue
            ipos=info.get('pos') or pos
            if not viable_position(ipos) or math.dist(pos,ipos)>max_stale_shift:
                counts['inaccessible']+=1;continue
            radius = radius_at(ipos)
            if radius > self.far_search_radius:
                counts['outside_radius'] += 1
                continue
            if not self.threats.tree_safe(ipos):
                counts['dangerous']+=1;continue
            if info.get('status') not in allowed:
                counts['unavailable']+=1;continue
            actual_d=math.dist(ppos,ipos)
            rank = priority(actual_d, radius, o)
            if best is None or rank < best[0]:
                # В LOD_Trees попадают и кусты. Имя читаем только у кандидата
                # на выбор, не у всех объектов при каждом сканировании.
                name = self._tree_name(o)
                if name and name.partition('_')[0].casefold() == 'smalltree':
                    self.blacklist[o] = now + 600.
                    counts['small_trees'] += 1
                    self._log('small_tree_skipped', now, tree_id=hex(o), tree_name=name, distance_m=round(actual_d,3))
                    continue
                best=(rank, o, ipos, info, name, actual_d, radius)
        if best is None:
            self.no_safe_trees=counts['dangerous']>0
            self._log('target_selection',now,**counts,chosen_tree_id=None,player_pos=ppos,
                      search_center=center, origin_pos=origin)
            return False
        _, o, ipos, info, name, d, radius = best
        summary=dict(counts, selection_mode=self.selection_mode, distance_m=round(d,3),
                     nearest_enemy_m=self.threats.nearest(ipos), search_center=center)
        if rings:
            ring = self._ring_number(radius)
            summary.update(origin_pos=origin, origin_distance_m=round(radius, 3), ring=ring,
                           ring_inner_m=(ring - 1) * self.ring_width_m,
                           ring_outer_m=min(ring * self.ring_width_m, self.far_search_radius))
        self._log('target_selection',now,**summary,chosen_tree_id=hex(o),player_pos=ppos)
        self._set_target(o,ipos,info.get('hp',-1),now,initial_view_status=info.get('status'),selection=summary,
                         tree_name=name, walk_distance=math.hypot(ipos[0]-ppos[0], ipos[2]-ppos[2]))
        return True

    def _start_approach(self, now, distance):
        self.state = ST_WALK
        self.target_t0 = self.last_progress_t = now
        self.min_dist_to_target = 1e9
        # Между краями круга бывает до 480 м. Для дальних переходов сохраняем
        # прежний запас времени на метр (75 с на 240 м). Контроль застревания отдельный.
        self.walk_timeout_s = 75. * max(1., distance / 240.)

    def _set_target(self, o, pos, hp, now, initial_view_status=None, selection=None, tree_name=None,
                    walk_distance=0.):
        self.target_o = o
        self.target_pos = pos
        self.target_hp = hp
        self.target_start_hp = hp
        self.target_initial_view_status = initial_view_status
        self.target_selection = selection
        self.target_far_t0 = None
        self.swings = 0
        self.swings_without_damage = 0
        self.move_check_t = now
        self.move_check_pos = None
        self.stuck_count = 0
        self.avoid_until = 0.0
        self._reset_chop_tracking()
        self._reset_navigation()
        self._start_approach(now, walk_distance)
        self.status_text = 'Иду к дереву'
        self._begin_attempt(now, tree_name)

    def _skip_target(self, reason, ban_s=7200.0, now=None):
        """Пропустить цель (уже срубленное дерево/пень) НЕ засчитывая её в статистику."""
        now = now or time.time()
        self._finish_attempt('skipped', reason, now)
        if self.target_o:
            self.blacklist[self.target_o] = now + ban_s
        self.inp.set_held(set())
        self._ensure_lmb_up()
        self.target_o = 0
        self.target_pos = None
        self.target_hp = -1
        self._reset_chop_tracking()
        self._reset_navigation()
        self.state = ST_FALL
        self.fall_until = now + 0.6
        self.status_text = reason

    def _drop_target(self, reason, ban_s=240.0, now=None):
        now = now or time.time()
        self._finish_attempt('failed', reason, now)
        if self.target_o:
            self.blacklist[self.target_o] = now + ban_s
        self.inp.set_held(set())
        self._ensure_lmb_up()
        self.target_o = 0
        self.target_pos = None
        self.target_hp = -1
        self._reset_chop_tracking()
        self._reset_navigation()
        self.state = ST_IDLE
        self.idle_next_search_t = now  # сразу попробуем выбрать другую
        self.status_text = reason

    def _on_tree_felled(self, now):
        self._log('fall_confirmed', now, mode='cut' if self.swung_at_cut else 'fallback',
                  confirm_s=round(now-self.chop_terminal_t0,3) if self.chop_terminal_t0 is not None else None,
                  since_last_swing_s=round(now-self.last_swing_t,3) if self.last_swing_t else None)
        self._finish_attempt('felled', 'Падение подтверждено', now)
        if self.target_pos:
            self.navigator.mark_stump(self.chop_center or self.target_pos, now)
        if self.target_o:
            self.blacklist[self.target_o] = now + 7200.0
            self.confirmed_felled.add(self.target_o)
        self.trees_cut += 1
        self.inp.set_held(set())
        self._ensure_lmb_up()
        self.target_o = 0
        self.target_pos = None
        self.target_hp = -1
        self._reset_chop_tracking()
        self._reset_navigation()
        self.state = ST_IDLE
        self.idle_next_search_t = now
        self.status_text = 'Ищу следующее дерево'
        self.notify(f'Дерево срублено! Всего за сессию: {self.trees_cut}', duration=3.0)

    # ---------------- Мышь / поворот с автокалибровкой ----------------
    def _reset_cal_window(self, now, yaw=0.0, pitch=0.0):
        self.win_t0 = now
        self.win_yaw0 = yaw
        self.win_pitch0 = pitch
        self.win_dx = 0
        self.win_dy = 0

    def _steer(self, st, target_yaw, target_pitch, dt, now, yaw_rate=0., tracking=False):
        yaw_cur = st['cam_yaw']
        pitch_cur = st['cam_pitch']
        if self.win_t0 <= 0.0:
            self._reset_cal_window(now, yaw_cur, pitch_cur)

        # 1) Обновление калибровки по завершившемуся окну
        elapsed = now - self.win_t0
        if elapsed >= 0.14:
            dyaw = wrap_pi(yaw_cur - self.win_yaw0)
            dp = wrap_pi(pitch_cur - self.win_pitch0)
            wdx, wdy = self.win_dx, self.win_dy

            # yaw
            if abs(wdx) >= 18:
                if abs(dyaw) < 0.003:
                    self.no_turn_dx_accum += abs(wdx)
                else:
                    self.no_turn_dx_accum = 0.0
                k_meas = dyaw / wdx
                if 0.00015 <= abs(k_meas) <= 0.04:
                    if not self.cal_y_conf:
                        if self.cal_y_hits > 0 and (k_meas * self.k_yaw > 0) and (0.33 * self.k_yaw <= abs(k_meas) <= 3.0 * abs(self.k_yaw)):
                            self.cal_y_hits += 1
                            self.k_yaw = self.k_yaw * 0.5 + k_meas * 0.5
                        else:
                            self.k_yaw = k_meas
                            self.cal_y_hits = 1
                        if self.cal_y_hits >= 2:
                            self.cal_y_conf = True
                    else:
                        if k_meas * self.k_yaw > 0 and 0.35 <= abs(k_meas / self.k_yaw) <= 2.8:
                            self.k_yaw = 0.8 * self.k_yaw + 0.2 * k_meas

            # pitch (не калибруем у упора ограничителя угла взгляда)
            if abs(wdy) >= 8 and abs(pitch_cur) < 1.2 and abs(self.win_pitch0) < 1.2:
                k_p = dp / wdy
                if 0.00015 <= abs(k_p) <= 0.04:
                    if not self.cal_p_conf:
                        if self.cal_p_hits > 0 and (k_p * self.k_pitch > 0) and (0.33 <= abs(k_p / self.k_pitch) <= 3.0):
                            self.cal_p_hits += 1
                            self.k_pitch = self.k_pitch * 0.5 + k_p * 0.5
                        else:
                            self.k_pitch = k_p
                            self.cal_p_hits = 1
                        if self.cal_p_hits >= 2:
                            self.cal_p_conf = True
                    else:
                        if k_p * self.k_pitch > 0 and 0.35 <= abs(k_p / self.k_pitch) <= 2.8:
                            self.k_pitch = 0.8 * self.k_pitch + 0.2 * k_p

            # Детектор полного игнорирования мыши игрой (SendInput заблокирован правами)
            if self.no_turn_dx_accum > 520.0:
                self.no_turn_dx_accum = 0.0
                self.stop('Игра не реагирует на мышь! Запустите Python с теми же правами, что и игра (или от администратора).')
                self.notify('Игра не получает ввод мыши (SendInput)! Проверьте права администратора.', 10.0)
                return

            self._reset_cal_window(now, yaw_cur, pitch_cur)

        # 2) Вычисление желаемого поворота
        err_y = wrap_pi(target_yaw - yaw_cur)
        pitch_target_clamped = max(-1.05, min(1.05, target_pitch))
        err_p = pitch_target_clamped - pitch_cur

        # Ограничение скорости поворота (рад/с)
        if tracking:
            # Быстрее догоняем уходящий ствол. У прицела оставляем плавную
            # коррекцию, а до калибровки не увеличиваем чувствительность.
            # На дуге скорость шага и изменение ошибки уже учтены в yaw_rate.
            fast_turn = abs(err_y) >= .28 if self.orbit_active else abs(err_y) > self.moving_yaw_tol
            gain = 13. if self.cal_y_conf and fast_turn else 8.
            rate=max(-5.5,min(5.5,yaw_rate+gain*err_y))
            step_yaw_rad=max(-.22,min(.22,rate*dt))
            if abs(yaw_rate)<.02:
                step_yaw_rad=max(-abs(err_y)*.72,min(abs(err_y)*.72,step_yaw_rad))
        else:
            rate_y = min(4.8, abs(err_y) * 4.2)
            step_yaw_rad = max(-rate_y * dt, min(rate_y * dt, err_y * 0.62))
        rate_p = min(2.6, abs(err_p) * 3.5)
        step_pitch_rad = max(-rate_p * dt, min(rate_p * dt, err_p * 0.58))

        dx_des = step_yaw_rad / self.k_yaw if abs(self.k_yaw) > 1e-5 else 0.0
        dy_des = step_pitch_rad / self.k_pitch if abs(self.k_pitch) > 1e-5 else 0.0

        if not self.cal_y_conf:
            # На неподтверждённой калибровке — бюджет на всё окно (не более 55 px суммарно), чтобы не крутило вхолостую
            budget = max(0.0, 55.0 - abs(self.win_dx))
            dx_des = max(-min(budget, 40.0), min(min(budget, 40.0), dx_des))
        else:
            dx_des = max(-180.0, min(180.0, dx_des))

        if not self.cal_p_conf:
            budget_p = max(0.0, 45.0 - abs(self.win_dy))
            dy_des = max(-min(budget_p, 35.0), min(min(budget_p, 35.0), dy_des))
        else:
            dy_des = max(-120.0, min(120.0, dy_des))

        dx_i = int(round(dx_des))
        dy_i = int(round(dy_des))
        if dx_i != 0 or dy_i != 0:
            if self.inp.move_mouse(dx_i, dy_i):
                self.win_dx += dx_i
                self.win_dy += dy_i

    # ---------------- ЛКМ (неблокирующие клики) ----------------
    def _ensure_lmb_up(self, now=None, reason=None):
        if self.lmb_is_down:
            self.inp.mouse_up()
            self.lmb_is_down = False
            if now is not None and now < self.lmb_down_until:
                self._log('swing_interrupted', now, number=self.swings, reason=reason,
                          held_s=round(now-self.last_swing_t,3), orbit=self.orbit_active,
                          planned_s=round(self.lmb_down_until-self.last_swing_t,3))
        if self.inp.lmb_down:
            self.inp.mouse_up()

    def _update_lmb(self, now):
        if self.lmb_is_down and now >= self.lmb_down_until:
            self.inp.mouse_up()
            self.lmb_is_down = False

    def _try_swing(self, now, st=None, aim_yaw=None, aim_pitch=None, moving=False):
        # Secondary safety gate: a wide trigger does not guarantee axe reach.
        if not st or not st.get('pos') or not self.target_pos:
            return False
        stamina = self._stamina(st)
        if self.stamina_wait_t0 is not None or stamina is None or stamina < self.chop_stamina_min:
            self._ensure_lmb_up(now, 'stamina')
            return False
        center=self.chop_center or self.target_pos
        strike_distance = self._strike_distance(st['pos'], center)
        if not self._in_strike_range(st, strike_distance, now):
            self._ensure_lmb_up()
            return False
        self._update_lmb(now)
        if self.lmb_is_down:
            return False
        if now < self.next_swing_time:
            return False
        self.inp.mouse_down()
        if not self.inp.lmb_down:
            self.next_swing_time = now + .15
            self._log('swing_input_failed', now)
            return False
        self.lmb_is_down = True
        self.lmb_down_until = now + self.chop_timing.lmb_hold_s
        previous_swing = self.last_swing_t
        if strike_distance <= self.chop_strike_max:
            self.last_normal_swing_t = now
        self.swings += 1
        if self.chop_cut_view:
            self.swung_at_cut = True
        if moving:self.moving_swings+=1
        self.range_recoveries=0
        self.edge_arcs=0
        self.recovery_arcs = 0
        self.recovery_started_t = None
        profile = self.chop_timing.name
        self.chop_profile_swings[profile] = self.chop_profile_swings.get(profile,0)+1
        self.swings_without_damage += 1
        self.last_swing_t = now
        self.next_swing_time = now + self.chop_timing.swing_interval_s
        if self.attempt is not None and self.attempt['first_swing_t'] is None:
            self.attempt['first_swing_t'] = now
        st = st or {}
        p = st.get('pos') or (self.last_player.get('pos') if self.last_player else None)
        center_distance = math.hypot(p[0] - center[0], p[2] - center[2])
        self._log('swing', now, number=self.swings, sector=self.orbit_sector,
                  player_pos=p, tree_view_hp=self.target_hp, profile=profile,
                  interval_s=self.chop_timing.swing_interval_s,
                  actual_gap_s=round(now-previous_swing,3) if previous_swing else None,
                  stamina_before=stamina, item_id=st.get('item_id'), contact=True,
                  distance_to_trunk_m=round(strike_distance,3), strike_range_revision=STRIKE_RANGE_REVISION,
                  orbit_slack_used=strike_distance > self.chop_strike_max,
                  aim_center_distance_m=round(center_distance,3),
                  range_source='root' if strike_distance != center_distance else 'aim_center',
                  trigger_pos=st.get('curr_tree_pos'), aim_center=center, moving=moving,
                  chop_motion_revision=CHOP_MOTION_REVISION, camera_pos=st.get('cam_pos'),
                  yaw_error_deg=round(math.degrees(abs(wrap_pi(aim_yaw-st['cam_yaw']))),2) if aim_yaw is not None else None,
                  signed_yaw_error_deg=round(math.degrees(wrap_pi(aim_yaw-st['cam_yaw'])),2) if aim_yaw is not None else None,
                  bearing_rate_deg_s=round(math.degrees(self.orbit_bearing_rate),2) if moving else None,
                  movement_keys=sorted(self.inp.keys_down),
                  pitch_error_deg=round(math.degrees(abs(aim_pitch-st['cam_pitch'])),2) if aim_pitch is not None else None,
                  trunk_angle_deg=round(math.degrees(self._trunk_angle(p,center)),2) if p and center else None)
        if self.telemetry is not None and p:
            self.pending_swing_observation=dict(t=now,number=self.swings,profile=profile,target=self.target_o,
                                                pos=p,item_id=st.get('item_id'),stamina_before=stamina,
                                                min_stamina=stamina,samples=0)
        return True

    # ---------------- Обработка цели каждый тик ----------------

    # ---------------- Главный тик бота ----------------
    def tick(self, st, near_trees, game_focused, game_ok, dt=0.03, now=None):
        now = now or time.time()
        dt = max(0.005, min(0.15, dt))

        if not self.enabled:
            if self.lmb_is_down:
                self._ensure_lmb_up()
            if self.inp.keys_down:
                self.inp.release_all()
            return

        # --- Проверки безопасности ---
        if not game_ok or not st or not st.get('ok') or not st.get('pos'):
            self.stop('Потеряна связь с игрой / игроком')
            return
        self._ensure_harvest_origin(st['pos'])
        self._sample_player(st, now)
        self._observe_swing(st, now)
        if not game_focused:
            self.stop('Окно игры не в фокусе (alt-tab / сворачивание)')
            self.notify(f'Бот остановлен: окно игры не в фокусе. {self.toggle_key} — продолжить.', 6.0)
            return
        if st.get('time_scale', 1.0) < 0.05:
            self.stop('Пауза / открыто меню (ESC или инвентарь)')
            return
        if st.get('dead', 0) != 0 or st.get('hp', 1.0) <= 0.5:
            self.stop('Персонаж погиб — бот остановлен')
            self.notify('Персонаж погиб! Бот остановлен.', 8.0)
            return
        if st.get('move_locked', 0) != 0:
            self.stop('Движение заблокировано игрой (чат / скрипт)')
            return
        if st.get('locked', 0) != 0:
            self.stop('Персонаж занят (анимация / санки / сюжет)')
            return

        # Курсор: при старте даём до ~2.2 с на первый захват мыши (клик в окно игры).
        # Если мышь УЖЕ была захвачена и внезапно отпустилась — ждём только 0.45 с и стопаем бота.
        if st.get('cursor_lock', 0) != 1:
            if self.cursor_loss_t0 is None:
                self.cursor_loss_t0 = now
            loss_dur = now - self.cursor_loss_t0
            since_start = now - self.start_time
            self.inp.set_held(set())
            self._ensure_lmb_up()
            self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])

            if not self.cursor_ever_locked and since_start < 2.2 and loss_dur < 2.0:
                self.status_text = 'Жду захвата мыши (кликните в окно игры)'
                return
            if loss_dur >= 0.45 or (not self.cursor_ever_locked and since_start >= 2.2):
                self.stop(f'Мышь не захвачена игрой (меню/инвентарь/alt-tab). Нажмите {self.toggle_key} в игре')
                self.notify(f'Бот остановлен: мышь свободна. Кликните в игру и нажмите {self.toggle_key}.', 6.0)
                return
            self.status_text = 'Потеря захвата курсора...'
            return
        else:
            self.cursor_loss_t0 = None
            self.cursor_ever_locked = True

        # Ручное нажатие клавиш движения пользователем
        ukey = self.inp.user_movement_key_pressed()
        if ukey:
            self.stop(f'Ручное управление (клавиша {ukey})')
            self.notify(f'Бот остановлен: вы нажали {ukey}. {self.toggle_key} — снова включить.', 5.0)
            return

        self._update_lmb(now)
        if not self._handle_threats(st,near_trees,dt,now):
            return

        # Если нет топора — стоим на месте и ждём (не бьём кулаками!)
        if not st.get('is_axe', False):
            self.inp.set_held(set())
            self._ensure_lmb_up()
            self.status_text = f"Жду топор в руках (сейчас: {st.get('item_name') or 'пусто'})"
            self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])
            return

        # Короткая пауза только при пропуске уже срубленного дерева.
        if self.state == ST_FALL:
            self.inp.set_held(set())
            self._ensure_lmb_up()
            self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])
            if now < self.fall_until:
                return
            self.state = ST_IDLE
            self.idle_next_search_t = now

        if self.state != ST_IDLE:
            if not self._tick_target(st, near_trees, dt, now):
                return
            # Попытка завершена. Сразу используем обычный выбор цели и навигацию.
            self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])

        self.inp.set_held(set())
        self._ensure_lmb_up()
        if now < self.idle_next_search_t:
            self.status_text = 'Поиск следующего дерева...'
            self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])
            return
        if not self._pick_target(near_trees, st, now):
            self.idle_next_search_t = now + 2.0
            center = 'старта' if self.uses_rings else 'игрока'
            self.status_text = ('Нет безопасных деревьев — жду ухода врагов' if self.no_safe_trees else
                                f'Нет доступных деревьев в {self.far_search_radius:g} м от {center} — жду')
            self._reset_cal_window(now, st['cam_yaw'], st['cam_pitch'])
            return
        self._tick_target(st, near_trees, dt, now)

    def _tick_target(self, st, near_trees, dt, now):
        """True разрешает выбрать следующую цель в этом же тике."""
        if not self.target_o or not self.target_pos:
            self.state = ST_IDLE
            self.idle_next_search_t = now
            return

        ppos = st['pos']
        pos = self.target_pos

        # An unreadable LOD or the first-hit cut flag is NOT a successful fall.
        # Preserve the locked position even when the view changes or a read fails.
        info = self.reader.read_tree_target(self.target_o)
        if info.get('exists'):
            ipos = info.get('pos') or pos
            if math.dist(ipos, pos) > 3.0:
                self._drop_target('Объект цели изменился — без зачёта', ban_s=60.0, now=now)
                return
            self.target_hp = info.get('hp', -1)
        else:
            self.target_hp = -1

        dx = pos[0] - ppos[0]
        dz = pos[2] - ppos[2]
        dy_v = pos[1] - ppos[1]
        dxz = math.hypot(dx, dz)
        target_yaw = math.atan2(dx, dz)

        # Прогресс сближения
        if dxz < self.min_dist_to_target - 1.2:
            self.min_dist_to_target = dxz
            self.last_progress_t = now

        # Если дерево далеко не рубится или мы слишком долго без прогресса — смена цели
        if now - self.last_progress_t > 26.0 and self.state == ST_WALK:
            self._drop_target('Нет прогресса к цели — выбираю другую', ban_s=200.0, now=now)
            return
        if now - self.target_t0 > self.walk_timeout_s and self.state == ST_WALK:
            self._drop_target('Слишком долгий путь к дереву — выбираю другое', ban_s=240.0, now=now)
            return

        # Проверка невозможной высоты цели (обрыв/скала)
        if self.state == ST_WALK and dxz < 14.0 and abs(dy_v) > 9.5:
            self._drop_target('Дерево на обрыве/скале (большой перепад высоты)', ban_s=360.0, now=now)
            return
        if self.state == ST_WALK and dxz <= self.chop_reach_dist and not (-8.0 <= dy_v <= 4.2):
            self._drop_target('Дерево слишком высоко/глубоко относительно игрока', ban_s=360.0, now=now)
            return

        cam_pitch = st['cam_pitch']
        cam_yaw = st['cam_yaw']
        cam_pos = st.get('cam_pos') or (ppos[0], ppos[1] + 1.9, ppos[2])

        # ================= WALK =================
        if self.state == ST_WALK:
            self.status_text = f'Иду к дереву ({dxz:.1f} м)'

            # Переход к рубке
            if dxz <= self.chop_reach_dist and -8.0 <= dy_v <= 4.2:
                self.state = ST_CHOP
                if self.attempt is not None and self.attempt['first_chop_t'] is None:
                    self.attempt['first_chop_t'] = now
                self._log('chop_enter', now, distance_m=round(dxz,2), player_pos=ppos)
                self._reset_navigation()
                if not self.chop_enter_t:
                    self.chop_enter_t = now
                # Соседний ствол может быть в радиусе удара уже в этом тике.
                self.next_swing_time = max(self.next_swing_time, now + 0.18)
                self.step_fwd_until = 0.0
                self.chop_no_tree_t0 = None
                self.target_far_t0 = None
                self.chop_terminal_t0 = None
                self.inp.set_held(set())
                self.status_text = f'Рублю дерево ({dxz:.1f} м)'
                self._wait_for_stamina(st, now)
            else:
                self._update_lmb(now)
                self._ensure_lmb_up()

                self._walk_navigation(st, near_trees, pos, dt, now)
            return

        # ================= CHOP =================
        if self.state == ST_CHOP:
            contact = self._contact_is_target(st, info, pos)
            # Вдали модель может ещё не загрузиться. Отсчёт начинаем лишь
            # вблизи, до первого контакта, при читаемом объекте LOD.
            if (not contact and not self.chop_contact_seen and not self.swings
                    and dxz <= self.chop_strike_max and info.get('exists')
                    and info.get('status') in ('far', 'no_cv') and not info.get('terminal')):
                if self.target_far_t0 is None:
                    self.target_far_t0 = now
                elif now - self.target_far_t0 >= self.missing_view_timeout_s:
                    self._drop_target('Нет модели ствола и контакта — пропускаю', ban_s=90., now=now)
                    return True
            else:
                self.target_far_t0 = None
            # На первом ударе HP старого объекта может кратко обнулиться.
            # Быстрый переход разрешаем лишь после взмаха по загруженной _Cut-модели.
            self.chop_cut_view = bool(contact and info.get('exists') and info.get('cv')
                                      and info.get('status') == 'cut' and self.target_hp > 0)
            if self.attempt is not None and self.attempt['last_contact'] != contact:
                if self.attempt['last_contact'] is True and not contact:
                    self._count_attempt('contact_losses')
                self.attempt['last_contact'] = contact
                trigger = st.get('curr_tree_pos')
                last_center = self.chop_center or pos
                self._log('contact_changed', now, contact=contact, current_tree=st.get('curr_tree_name'),
                          at_tree=st.get('at_tree'), trigger_pos=trigger,
                          last_center_distance_m=round(math.hypot(ppos[0]-last_center[0],ppos[2]-last_center[2]),3),
                          root_offset_m=round(math.hypot(trigger[0]-pos[0],trigger[2]-pos[2]),3) if trigger else None,
                          native_match=bool(info.get('cv_go') and st.get('curr_tree_native') == info['cv_go']),
                          view_status=info.get('status'), tree_view_hp=self.target_hp, swings=self.swings)
            if contact:
                # The pointer can legitimately switch on the first strike.
                if (self.chop_contact_seen and self.chop_no_tree_t0 is not None
                        and self.recovery_started_t is None):
                    # Игра может чередовать свой ствол с пустым триггером.
                    # Не теряем время первой пропажи до успешного взмаха.
                    self.recovery_started_t = self.chop_no_tree_t0
                self.chop_go = st['curr_tree']
                self.chop_contact_seen = True
                self.chop_no_tree_t0 = None
            elif self.chop_no_tree_t0 is None:
                self.chop_no_tree_t0 = now

            # CurrentView == 0 и currentLOD == -1. Триггер иногда отстаёт на кадр.
            terminal = info.get('exists') and info.get('terminal') and dxz <= self.chop_max_dist
            if terminal:
                if self.orbit_active:
                    self._finish_orbit(now, self.orbit_best_progress)
                self.inp.set_held(set())
                self._ensure_lmb_up()
                self.status_text = 'Проверяю падение ствола...'
                if self.chop_terminal_t0 is None:
                    self.chop_terminal_t0 = now
                if contact:
                    if now - self.chop_terminal_t0 >= self.fall_confirm_s:
                        self._drop_target('Ствол исчез, контакт остался — без зачёта', ban_s=60., now=now)
                    return
                # Оба признака должны сохраниться хотя бы до следующего тика.
                stable_s = now - max(self.chop_terminal_t0, self.chop_no_tree_t0)
                if stable_s <= 0 or (not self.swung_at_cut and stable_s < self.fall_confirm_s):
                    return
                if not self.chop_contact_seen or not self.swings:
                    self._skip_target('Ствола уже нет — без зачёта', ban_s=7200.0, now=now)
                    return
                self._observe_swing(st, now, final=True)
                self._on_tree_felled(now)
                return True
            self.chop_terminal_t0 = None

            if dxz > self.chop_max_dist or (not contact and not (-8.0 <= dy_v <= 4.5)):
                if self.orbit_active:
                    self._finish_orbit(now, self.orbit_best_progress)
                self.inp.set_held(set())
                self._ensure_lmb_up()
                self._log('approach_retry', now, distance_m=round(dxz,2), player_pos=ppos)
                self._start_approach(now, dxz)
                self._reset_navigation()
                self.move_check_pos = None
                return

            if self._wait_for_stamina(st, now):
                return

            if now - self.chop_enter_t > self.max_chop_time:
                self._drop_target('Падение не подтверждено — проверю позже, без зачёта',
                                  ban_s=300.0, now=now)
                return

            # Missing contact alone means neither fall nor stump. Correct
            # approach/aim and reacquire the SAME locked target first.
            no_tree_for = 0. if contact else now - self.chop_no_tree_t0
            timeout = self.reacquire_timeout_s if self.chop_contact_seen else self.acquire_timeout_s
            if not contact and no_tree_for >= timeout:
                self._drop_target('Не удалось вернуть контакт со стволом — без зачёта',
                                  ban_s=90.0, now=now)
                return

            # Real angular repositioning: finish the attack animation, then
            # move to the next face of the same trunk. Preserve target ID and count.
            self._select_chop_timing(st,now)
            center=self._update_chop_center(st,pos,contact,now)
            chop_d = self._strike_distance(ppos, center)
            chop_yaw=math.atan2(center[0]-ppos[0],center[2]-ppos[2])
            if not contact and self._keep_cut_pulse(st, info, center, chop_d, chop_yaw, dt, now):
                return
            live_view = info.get('exists') and info.get('cv') and info.get('status') in ('alive', 'cut')
            neighbour = (not contact and live_view and st.get('at_tree') == 1
                         and st.get('curr_tree_valid') and st.get('curr_tree'))
            # Два близких ствола могут переключать триггер чаще, чем раз
            # в 0,35 с. Не даём миганию отложить даже первую попытку обхода.
            if neighbour and self.recovery_started_t is None:
                self.recovery_started_t = now
            search_s = 0. if self.recovery_started_t is None else now - self.recovery_started_t
            if not contact or not self._in_strike_range(st, chop_d, now):
                self._ensure_lmb_up(now, 'range' if contact else 'contact')
                exhausted = (self.recovery_arcs >= self.recovery_arc_limit
                             and not self.orbit_active and now >= self.orbit_recover_after)
                if exhausted or search_s >= self.recovery_timeout_s:
                    self._log('contact_recovery_exhausted', now, arcs=self.recovery_arcs,
                              elapsed_s=round(search_s,3), swings=self.swings,
                              contact=contact, distance_m=round(chop_d,3))
                    self._drop_target('Не удалось достать ствол — вернусь позже', ban_s=20., now=now)
                    return True
            # После смены модели триггер может мигнуть. При более долгой
            # потере контакта ищем другую сторону того же видимого ствола.
            recovery_delay = self.chop_contact_grace_s if live_view else 3.0
            if neighbour and self.recovery_arcs:
                recovery_delay = self.chop_retry_grace_s
            recover_side = ((self.chop_contact_seen or neighbour) and not contact
                            and max(no_tree_for, search_s) >= recovery_delay
                            and now >= self.orbit_recover_after and 1.0 <= chop_d <= 3.8)
            # У толстого ствола несколько сантиметров сноса раньше запускали
            # полный цикл остановки и сближения после каждой дуги.
            series_due = self.swings >= self.orbit_next_swings
            follow_edge = (not series_due and self._chopping_cut and self._just_out_of_reach(chop_d)
                           and self.edge_arcs < 2)
            if not self.orbit_active and (series_due or recover_side or follow_edge):
                self.inp.set_held(set())
                # Normal chopping can strafe as soon as the click pulse has
                # finished, instead of waiting for the entire attack animation.
                recovery = recover_side and not series_due
                guard=self.chop_timing.orbit_attack_guard_s if recovery else self.chop_timing.lmb_hold_s
                if self.last_swing_t and now < self.last_swing_t+guard:
                    self.status_text = 'Завершаю взмах...'
                    return
                reason = 'contact_lost' if recovery else 'series'
                if follow_edge:
                    # Дуга без взмаха ещё не означает, что прямой подход заблокирован.
                    self.edge_arcs += 1
                    reason = 'strike_edge'
                self._begin_orbit(now,ppos,center,chop_d,recovery=recovery,reason=reason)
            if self.orbit_active:
                self._tick_orbit(st,center,chop_d,chop_yaw,dt,now,contact=contact)
                return
            settling = now < self.orbit_settle_until

            self.status_text = (f'Рублю: взмахов {self.swings}, сектор {self.orbit_sector}' if contact else
                                f'Ищу ствол: взмахов {self.swings} (цель сохранена)')
            variants = [(0.0, 1.15), (0.045, 1.15), (-0.045, 1.15),
                        (0.09, 1.0), (-0.09, 1.0), (0.0, 1.5),
                        (0.13, 1.2), (-0.13, 1.2), (0.06, 0.85), (-0.06, 0.85)]
            v_idx = 0 if contact or no_tree_for < 1.5 else (1 + int((no_tree_for - 1.5) / 1.5)) % len(variants)
            yaw_off, aim_h = variants[v_idx]
            aim_yaw,target_pitch,cam_distance=self._chop_aim(st,center,yaw_off,aim_h)
            self._steer(st,aim_yaw,target_pitch,dt,now,tracking=True)
            if not self.enabled:
                return
            if settling:
                # Continue aiming during a clean arc transition. Let a valid click
                # finish its normal pulse; only revoke input if reach/aim/contact is lost.
                self.inp.set_held(set())
                if (contact and self.chop_strike_min<=chop_d<=self.chop_strike_max
                        and self._chop_aim_ready(st,aim_yaw,target_pitch,cam_distance)):
                    self._update_lmb(now)
                else:self._ensure_lmb_up()
                return

            if self._correct_chop_range(st,center,chop_d,chop_yaw,now,contact):
                return
            if contact:
                self.step_back_until = self.step_fwd_until = 0.0
            if now < self.step_back_until:
                self.inp.set_held({0x53})
                self._ensure_lmb_up()
                return
            if now < self.step_fwd_until:
                self.inp.set_held({0x57})
                self._ensure_lmb_up()
                return
            self.inp.set_held(set())

            # Small distance corrections only when no target contact. Do
            # not walk away from a tree that already took a first hit.
            if not contact and no_tree_for > 0.7 and now >= self.next_step_adjust_t:
                if chop_d < 1.3:
                    self.step_back_until = now + 0.25
                    self.next_step_adjust_t = now + 1.6
                    return
                if chop_d > self.chop_range_resume:
                    self.step_fwd_until = now + 0.12
                    self.next_step_adjust_t = now + 1.5
                    return

            aim_ready=self._chop_aim_ready(st,aim_yaw,target_pitch,cam_distance)
            if not contact or not aim_ready:
                self._ensure_lmb_up(now, 'aim' if contact else 'contact')
                return
            self._try_swing(now,st,aim_yaw,target_pitch)
            return
