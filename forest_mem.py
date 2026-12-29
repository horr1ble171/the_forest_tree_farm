"""
Чтение структур Unity / Mono игры The Forest из памяти процесса (только чтение).
Все смещения полей, vtable, статики и системные адреса Unity вычисляются из живого процесса.
"""
import math
import struct
import time
from enemy_sensor import EnemySensor
import numpy as np
from capstone import Cs, CS_ARCH_X86, CS_MODE_64
from capstone.x86 import X86_OP_MEM, X86_OP_REG, X86_OP_IMM, X86_REG_RIP


def quat_mul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )


def quat_rot(q, v):
    x, y, z, w = q
    vx, vy, vz = v
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def wrap_pi(a):
    while a > math.pi:
        a -= 2.0 * math.pi
    while a < -math.pi:
        a += 2.0 * math.pi
    return a


def is_ptr(v):
    return isinstance(v, int) and 0x10000 <= v < 0x7FFFFFFFFFFF


def finite_vec3(p):
    return p is not None and all(math.isfinite(x) for x in p) and abs(p[0]) < 20000 and abs(p[2]) < 20000 and -1000 < p[1] < 5000


class ForestReader:
    def __init__(self, mem):
        self.m = mem
        self.mono_base = self.m.modules['mono.dll'][0]
        self.game_base = self.m.modules['theforest.exe'][0]
        self.images = {}
        self._classes_cache = {}
        self._vt_cache = {}
        self._field_cache = {}

        # Заполняется в init()
        self.lod_vt = 0
        self.th_vt = 0
        self.lod_off = {}
        self.th_off = {}
        self.tree_blk_size = 0x98
        self.th_blk_size = 0x48
        self.lp_fields = {}
        self.stats_off = {}
        self.inv_off = {}
        self.iview_off = {}
        self.fpc_off = {}
        self.tht_off = {}

        self.lp_klass = 0
        self.lp_vt = 0
        self.lod_klass = 0
        self.th_klass = 0
        self.tht_klass = 0
        self.tht_vt = 0
        self._tht_retry_t = 0.0
        self.fpc_vt = 0
        self.fpc_obj = 0
        self.tht_obj = 0

        self.item_names = {}
        self.axe_ids = set()

        # Динамически вычисляемые адреса движка (через icall, с запасными RVA)
        self.ts_slot_addr = 0
        self.ts_value_off = 0xF4
        self.cursor_slot_addr = 0
        self.cursor_lock_off = 0x194
        self.cursor_vis_off = 0x20

        # Кэш списка MonoObject деревьев (обновляется discover_trees)
        self.tree_objs = []
        self._trees_lock_time = 0.0
        self._cv_name_cache = {}
        self.nav_rocks = []  # optional runtime-discovered static rock footprints
        self.nav_rock_classes = []
        self.enemy_sensor = EnemySensor(self)

    # ---------------- Mono runtime ----------------
    def load_images(self):
        m = self.m
        self.images = {}
        node = m.u64(self.mono_base + 0x265310)
        seen = set()
        while node and node not in seen and len(seen) < 2000:
            seen.add(node)
            asm = m.u64(node)
            img = m.u64(asm + 0x58) if is_ptr(asm) else 0
            name = m.cstr(m.u64(img + 0x28)) if is_ptr(img) else ''
            if name:
                self.images[name] = img
                if name.endswith('.dll'):
                    self.images[name[:-4]] = img
            node = m.u64(node + 8)
        return self.images

    def classes(self, image_name):
        if image_name in self._classes_cache:
            return self._classes_cache[image_name]
        img = self.images.get(image_name)
        if not img and image_name + '.dll' in self.images:
            img = self.images[image_name + '.dll']
        result = {}
        if not img:
            self._classes_cache[image_name] = result
            return result
        m = self.m
        ht = img + 0x3D0
        mod = m.u32(ht + 0x18)
        table = m.u64(ht + 0x20)
        if not (0 < mod < 2000000 and is_ptr(table)):
            self._classes_cache[image_name] = result
            return result
        raw = m.rpm(table, mod * 8)
        if len(raw) != mod * 8:
            self._classes_cache[image_name] = result
            return result
        heads = struct.unpack(f'<{mod}Q', raw)
        for head in heads:
            klass = head
            guard = 0
            chain_seen = set()
            while klass and klass not in chain_seen and guard < 10000:
                guard += 1
                chain_seen.add(klass)
                hdr = m.rpm(klass, 0x108)
                if len(hdr) < 0x108:
                    break
                k_img = struct.unpack_from('<Q', hdr, 0x40)[0]
                name_p, ns_p = struct.unpack_from('<QQ', hdr, 0x48)
                next_k = struct.unpack_from('<Q', hdr, 0x100)[0]
                if k_img == img and name_p:
                    nm = m.cstr(name_p)
                    ns = m.cstr(ns_p) if ns_p else ''
                    result[(ns, nm)] = klass
                klass = next_k
        self._classes_cache[image_name] = result
        return result

    def get_class(self, image_name, ns, name):
        c = self.classes(image_name)
        if ns:
            hit = c.get((ns, name), 0)
            if hit:
                return hit
        return self._find_by_name(image_name, name, ns)

    def _find_by_name(self, image_name, name, ns=''):
        c = self.classes(image_name)
        if ns:
            for (k_ns, k_nm), k in c.items():
                if isinstance(k_nm, str) and k_nm == name and k_ns == ns:
                    return k
        for (k_ns, k_nm), k in c.items():
            if isinstance(k_nm, str) and k_nm == name:
                return k
        return 0

    def get_vt(self, klass):
        if not klass:
            return 0
        cached = self._vt_cache.get(klass)
        if cached and self.m.u64(cached) == klass:
            return cached
        m = self.m
        p = m.u64(klass + 0xF8)
        vt = m.u64(p + 8) if is_ptr(p) else 0
        if is_ptr(vt) and m.u64(vt) == klass:
            self._vt_cache[klass] = vt
            return vt
        return 0

    def fields_rt(self, klass, include_parent=True):
        key = (klass, include_parent)
        if key in self._field_cache:
            return self._field_cache[key]
        m = self.m
        res = {}
        chain = []
        cur = klass
        steps = 0
        while cur and steps < 64:
            chain.append(cur)
            steps += 1
            if not include_parent:
                break
            cur = m.u64(cur + 0x30)
        for k in reversed(chain):
            fc = m.u32(k + 0x94)
            fp = m.u64(k + 0xA8)
            if not fc or fc > 5000 or not is_ptr(fp):
                continue
            raw = m.rpm(fp, fc * 0x20)
            if len(raw) != fc * 0x20:
                continue
            for i in range(fc):
                ent = raw[i * 0x20:(i + 1) * 0x20]
                type_p, name_p = struct.unpack_from('<QQ', ent, 0)
                off = struct.unpack_from('<I', ent, 0x18)[0]
                tb = m.rpm(type_p, 16) if is_ptr(type_p) else b''
                attrs = struct.unpack_from('<H', tb, 8)[0] if len(tb) >= 10 else 0
                tkind = tb[10] if len(tb) >= 11 else 0
                nm = m.cstr(name_p) if name_p else ''
                if nm:
                    res[nm] = {
                        'off': off,
                        'static': bool(attrs & 0x10) and not bool(attrs & 0x40),
                        'kind': tkind,
                    }
        self._field_cache[key] = res
        return res

    def static_addr_rt(self, klass, field_name):
        f = self.fields_rt(klass).get(field_name)
        vt = self.get_vt(klass)
        if not f or not f['static'] or not vt:
            return 0
        sd = self.m.u64(vt + 0x18)
        return (sd + f['off']) if is_ptr(sd) else 0

    def static_get(self, ns, cls, field_name, image='Assembly-CSharp'):
        k = self.get_class(image, ns, cls)
        a = self.static_addr_rt(k, field_name)
        return self.m.u64(a) if a else 0

    def cls_vt(self, obj):
        return self.m.u64(obj) if is_ptr(obj) else 0

    def cls_name_of(self, obj):
        if not is_ptr(obj):
            return ''
        vt = self.m.u64(obj)
        k = self.m.u64(vt) if is_ptr(vt) else 0
        if not is_ptr(k):
            return ''
        nm_p = self.m.u64(k + 0x48)
        return self.m.cstr(nm_p) if nm_p else ''

    def cls_klass_of(self, obj):
        if not is_ptr(obj):
            return 0
        vt = self.m.u64(obj)
        return self.m.u64(vt) if is_ptr(vt) else 0

    # ---------------- Трансформы / GameObject ----------------
    def nat_go_of_comp(self, comp_obj):
        if not is_ptr(comp_obj):
            return 0
        nat = self.m.u64(comp_obj + 0x10)
        if not is_ptr(nat):
            return 0
        ng = self.m.u64(nat + 0x30)
        return ng if is_ptr(ng) else 0

    def nat_tr_of_nat_go(self, nat_go):
        m = self.m
        if not is_ptr(nat_go):
            return 0
        x = m.u64(nat_go + 0x30)
        if not is_ptr(x):
            return 0
        c = m.u64(x + 8)
        if is_ptr(c) and m.u32(c + 0x20) == 2 and m.u64(c + 0x38):
            return c
        raw = m.rpm(x, 0x80)
        for i in range(0, max(0, len(raw) - 8), 8):
            cand = struct.unpack_from('<Q', raw, i)[0]
            if is_ptr(cand) and (cand & 7) == 0:
                mo = m.u64(cand + 0x28)
                if is_ptr(mo) and m.u64(mo + 0x10) == cand:
                    return cand
        return 0

    def pos_rot_tr(self, native_tr):
        m = self.m
        if not is_ptr(native_tr):
            return None, None
        hdr = m.rpm(native_tr + 0x38, 12)
        if len(hdr) < 12:
            return None, None
        hier, idx = struct.unpack('<Qi', hdr)
        if not is_ptr(hier) or idx < 0 or idx > 2000000:
            return None, None
        arr = m.rpm(hier + 8, 16)
        if len(arr) < 16:
            return None, None
        da, pa = struct.unpack('<QQ', arr)
        if not is_ptr(da) or not is_ptr(pa):
            return None, None
        chain = [idx]
        p = m.i32(pa + idx * 4)
        steps = 0
        while 0 <= p < 2000000 and p not in chain and steps < 64:
            chain.append(p)
            steps += 1
            p = m.i32(pa + p * 4)
        lo = min(chain)
        hi = max(chain)
        blk = m.rpm(da + lo * 48, (hi - lo + 1) * 48)
        if len(blk) < (hi - lo + 1) * 48:
            # частичное чтение — читаем только нужные узлы
            nodes = {}
            for ni in chain:
                d = m.rpm(da + ni * 48, 48)
                if len(d) == 48:
                    nodes[ni] = d
        else:
            nodes = {ni: blk[(ni - lo) * 48:(ni - lo + 1) * 48] for ni in chain}
        if idx not in nodes:
            return None, None
        lx, ly, lz, _ = struct.unpack_from('<4f', nodes[idx], 0)
        qx, qy, qz, qw = struct.unpack_from('<4f', nodes[idx], 16)
        cp = (lx, ly, lz)
        cq = (qx, qy, qz, qw)
        for ni in chain[1:]:
            nd = nodes.get(ni)
            if not nd:
                break
            px, py, pz, _ = struct.unpack_from('<4f', nd, 0)
            pqx, pqy, pqz, pqw = struct.unpack_from('<4f', nd, 16)
            psx, psy, psz, _ = struct.unpack_from('<4f', nd, 32)
            sp = (cp[0] * psx, cp[1] * psy, cp[2] * psz)
            rp = quat_rot((pqx, pqy, pqz, pqw), sp)
            cp = (rp[0] + px, rp[1] + py, rp[2] + pz)
            cq = quat_mul((pqx, pqy, pqz, pqw), cq)
        if not all(math.isfinite(v) for v in cp):
            return None, None
        return cp, cq

    def pos_of_comp(self, comp_obj):
        ng = self.nat_go_of_comp(comp_obj)
        tr = self.nat_tr_of_nat_go(ng) if ng else 0
        return self.pos_rot_tr(tr)[0] if tr else None

    def nat_name(self, nat_go):
        if not is_ptr(nat_go):
            return ''
        p = self.m.u64(nat_go + 0x60)
        if not is_ptr(p):
            return ''
        s = self.m.cstr(p, 96)
        if any(ord(c) < 32 for c in s):
            return ''
        return s

    def comps_of_nat_go(self, nat_go):
        m = self.m
        out = []
        if not is_ptr(nat_go):
            return out
        x = m.u64(nat_go + 0x30)
        if not is_ptr(x):
            return out
        raw = m.rpm(x, 16 * 90)
        for i in range(len(raw) // 16):
            tid, _, ptr = struct.unpack_from('<IIQ', raw, i * 16)
            if not is_ptr(ptr) or tid == 0 or tid > 0x100000:
                if i >= 2:
                    break
                continue
            mo = m.u64(ptr + 0x28)
            if is_ptr(mo) and m.u64(mo + 0x10) == ptr:
                out.append((mo, ptr, tid))
        return out

    # ---------------- Поиск адресов движка (icall) ----------------
    def _pe_nonexec_sections(self):
        m = self.m
        gb = self.game_base
        hdr = m.rpm(gb, 0x1000)
        pe_off = struct.unpack_from('<I', hdr, 0x3C)[0]
        nsec = struct.unpack_from('<H', hdr, pe_off + 6)[0]
        opt_sz = struct.unpack_from('<H', hdr, pe_off + 20)[0]
        sec_base = pe_off + 24 + opt_sz
        nonexec = {}
        exec_ranges = []
        for i in range(nsec):
            b = hdr[sec_base + i * 40: sec_base + (i + 1) * 40]
            vsz, va = struct.unpack_from('<II', b, 8)
            chars = struct.unpack_from('<I', b, 36)[0]
            if chars & 0x20000000:
                exec_ranges.append((gb + va, gb + va + vsz))
                continue
            if vsz > 32 * 1024 * 1024:
                continue
            buf = bytearray(vsz)
            pos = 0
            while pos < vsz:
                chunk = m.rpm(gb + va + pos, min(0x100000, vsz - pos))
                if chunk:
                    buf[pos:pos + len(chunk)] = chunk
                pos += 0x100000
            nonexec[va] = bytes(buf)
        return nonexec, exec_ranges

    def _find_icall_rva(self, full_name, nonexec, exec_ranges):
        gb = self.game_base

        def in_exec(va):
            return any(lo <= va < hi for lo, hi in exec_ranges)

        def rstr_local(rva):
            for va, buf in nonexec.items():
                if va <= rva < va + len(buf):
                    off = rva - va
                    end = buf.find(b'\x00', off, off + 160)
                    if end <= off:
                        return None
                    s = buf[off:end]
                    return s.decode('latin1') if s and all(32 <= x < 127 for x in s) else None
            return None

        needle = full_name.encode() + b'\x00'
        for va, buf in nonexec.items():
            pos = 0
            while True:
                idx = buf.find(needle, pos)
                if idx < 0:
                    break
                if idx == 0 or buf[idx - 1] == 0:
                    srva = va + idx
                    ptr = struct.pack('<Q', gb + srva)
                    for va2, buf2 in nonexec.items():
                        p2 = 0
                        while True:
                            i2 = buf2.find(ptr, p2)
                            if i2 < 0:
                                break
                            if i2 % 8 == 0:
                                slot = va2 + i2
                                prefix = full_name.split('::')[0] + '::'
                                s0 = slot
                                while True:
                                    off = s0 - va2 - 8
                                    if off < 0:
                                        break
                                    v = struct.unpack_from('<Q', buf2, off)[0]
                                    s = rstr_local(v - gb) if v else None
                                    if not s or not s.startswith(prefix):
                                        break
                                    s0 -= 8
                                e0 = slot
                                while True:
                                    off = e0 - va2 + 8
                                    if off + 8 > len(buf2):
                                        break
                                    v = struct.unpack_from('<Q', buf2, off)[0]
                                    s = rstr_local(v - gb) if v else None
                                    if not s or not s.startswith(prefix):
                                        break
                                    e0 += 8
                                cnt = (e0 - s0) // 8 + 1
                                ii = (slot - s0) // 8
                                for gap in (0, 8, 16, 24, 32, 40):
                                    for fa in (e0 + 8 + gap + ii * 8, s0 - 8 - gap - (cnt - 1 - ii) * 8):
                                        off = fa - va2
                                        if off < 0 or off + cnt * 8 > len(buf2):
                                            continue
                                        fp = struct.unpack_from('<Q', buf2, off)[0]
                                        if not in_exec(fp):
                                            continue
                                        arr0 = fa - ii * 8
                                        good = 0
                                        for j in range(cnt):
                                            o2 = arr0 + j * 8 - va2
                                            if 0 <= o2 <= len(buf2) - 8 and in_exec(struct.unpack_from('<Q', buf2, o2)[0]):
                                                good += 1
                                        if good == cnt:
                                            return fp - gb
                            p2 = i2 + 1
                pos = idx + 1
        return None

    def resolve_engine_addrs(self):
        m = self.m
        gb = self.game_base
        # Запасные значения для этой версии игры (проверяются ниже, при успехе заменяются динамическими)
        self.ts_slot_addr = gb + 0x142E918
        self.ts_value_off = 0xF4
        self.cursor_slot_addr = gb + 0x144E790
        self.cursor_lock_off = 0x194
        self.cursor_vis_off = 0x20

        try:
            nonexec, exec_ranges = self._pe_nonexec_sections()
            md = Cs(CS_ARCH_X86, CS_MODE_64)
            md.detail = True

            # 1) Time.timeScale
            ts_rva = self._find_icall_rva('UnityEngine.Time::get_timeScale', nonexec, exec_ranges)
            if ts_rva:
                ts_ins = list(md.disasm(m.rpm(gb + ts_rva, 32), gb + ts_rva))
                call_ins = next((i for i in ts_ins if i.mnemonic == 'call'), None)
                movss = next((i for i in ts_ins if i.mnemonic == 'movss' and i.operands[1].type == X86_OP_MEM), None)
                if call_ins and movss:
                    rel = struct.unpack('<i', call_ins.bytes[1:5])[0]
                    gm_wrap = call_ins.address + call_ins.size + rel
                    wrap_ins = list(md.disasm(m.rpm(gm_wrap, 24), gm_wrap))
                    gm = None
                    idx_val = 7
                    for w in wrap_ins:
                        if w.mnemonic == 'mov' and w.operands[0].type == X86_OP_REG and w.operands[1].type == X86_OP_IMM:
                            idx_val = w.operands[1].imm
                        if w.mnemonic == 'jmp' and w.operands[0].type == X86_OP_IMM:
                            gm = w.address + w.size + w.operands[0].imm
                            break
                    if gm:
                        for ins in md.disasm(m.rpm(gm, 32), gm):
                            if ins.mnemonic == 'lea' and ins.operands[1].type == X86_OP_MEM and ins.operands[1].mem.base == X86_REG_RIP:
                                tbl = ins.address + ins.size + ins.operands[1].mem.disp
                                cand_slot = tbl + idx_val * 8
                                cand_ptr = m.u64(cand_slot)
                                ts_off = movss.operands[1].mem.disp
                                val = m.f32(cand_ptr + ts_off) if is_ptr(cand_ptr) else -1.0
                                if is_ptr(cand_ptr) and 0.0 <= val <= 10.0:
                                    self.ts_slot_addr = cand_slot
                                    self.ts_value_off = ts_off
                                    break

            # 2) Cursor.lockState и Cursor.visible
            ls_rva = self._find_icall_rva('UnityEngine.Cursor::get_lockState', nonexec, exec_ranges)
            vs_rva = self._find_icall_rva('UnityEngine.Cursor::get_visible', nonexec, exec_ranges)
            if ls_rva and vs_rva:
                ls_ins = list(md.disasm(m.rpm(gb + ls_rva, 32), gb + ls_rva))
                vs_ins = list(md.disasm(m.rpm(gb + vs_rva, 32), gb + vs_rva))
                call_l = next((i for i in ls_ins if i.mnemonic == 'call'), None)
                if call_l:
                    getter = call_l.address + call_l.size + struct.unpack('<i', call_l.bytes[1:5])[0]
                    g_bytes = m.rpm(getter, 8)
                    if len(g_bytes) == 8:
                        g_ins = list(md.disasm(g_bytes, getter))
                        if g_ins and g_ins[0].mnemonic == 'mov' and g_ins[0].operands[1].type == X86_OP_MEM:
                            cur_slot = g_ins[0].address + g_ins[0].size + g_ins[0].operands[1].mem.disp
                            cobj = m.u64(cur_slot)
                            if is_ptr(cobj):
                                c_vt = m.u64(cobj)
                                ls_jmp = next((ins for ins in ls_ins if ins.mnemonic == 'jmp' and ins.operands[0].type == X86_OP_MEM), None)
                                vs_jmp = next((ins for ins in vs_ins if ins.mnemonic == 'jmp' and ins.operands[0].type == X86_OP_MEM), None)
                                if ls_jmp and vs_jmp and is_ptr(c_vt):
                                    ls_fn = m.u64(c_vt + ls_jmp.operands[0].mem.disp)
                                    vs_fn = m.u64(c_vt + vs_jmp.operands[0].mem.disp)
                                    ls_off = next((ins.operands[1].mem.disp for ins in md.disasm(m.rpm(ls_fn, 16), ls_fn)
                                                   if ins.mnemonic == 'mov' and ins.operands[1].type == X86_OP_MEM), None)
                                    vs_bytes = m.rpm(vs_fn, 16)
                                    vs_off = next((ins.operands[1].mem.disp for ins in md.disasm(vs_bytes, vs_fn)
                                                   if ins.mnemonic == 'movzx' and len(ins.operands) > 1 and ins.operands[1].type == X86_OP_MEM), None)
                                    if ls_off is not None and vs_off is not None:
                                        ls_val = m.u32(cobj + ls_off)
                                        if ls_val in (0, 1, 2, 3):
                                            self.cursor_slot_addr = cur_slot
                                            self.cursor_lock_off = ls_off
                                            self.cursor_vis_off = vs_off
        except Exception:
            # Запасные адреса уже установлены выше
            pass

    def get_time_scale(self):
        m = self.m
        tp = m.u64(self.ts_slot_addr)
        if not is_ptr(tp):
            return 1.0
        v = m.f32(tp + self.ts_value_off)
        return v if math.isfinite(v) and 0.0 <= v <= 20.0 else 1.0

    def get_cursor_state(self):
        m = self.m
        cobj = m.u64(self.cursor_slot_addr)
        if not is_ptr(cobj):
            return 0, 0
        lo = min(self.cursor_lock_off, self.cursor_vis_off)
        hi = max(self.cursor_lock_off + 4, self.cursor_vis_off + 1)
        raw = m.rpm(cobj + lo, hi - lo)
        if len(raw) != hi - lo:
            return m.u32(cobj + self.cursor_lock_off), m.u8(cobj + self.cursor_vis_off)
        lock = struct.unpack_from('<I', raw, self.cursor_lock_off - lo)[0]
        vis = raw[self.cursor_vis_off - lo]
        return lock, vis

    # ---------------- Хип-скан по vtable ----------------
    def scan_vtables(self, vts, max_region_mb=512, mem=None):
        m = mem if mem is not None else self.m
        vt_arr = np.array(sorted(set(v for v in vts if v)), dtype=np.uint64)
        if len(vt_arr) == 0:
            return []
        regions = m.regions(force=True)
        priv = [(ba, sz) for ba, sz, rtype, prot in regions
                if rtype == 0x20000 and 0x1000 <= sz < max_region_mb * 1024 * 1024]
        out = set()
        CH = 4 * 1024 * 1024
        for ba, sz in priv:
            pos = 0
            tail = b''
            while pos < sz:
                n = min(CH, sz - pos)
                d = m.rpm(ba + pos, n)
                if len(d) != n:
                    buf = bytearray()
                    for p in range(0, n, 4096):
                        want = min(4096, n - p)
                        pg = m.rpm(ba + pos + p, want)
                        buf.extend(pg if len(pg) == want else b'\x00' * want)
                    d = bytes(buf)
                blob = tail + d
                base_off = ba + pos - len(tail)
                s0 = (-base_off) % 8
                if len(blob) - s0 >= 8:
                    end_i = len(blob) - ((len(blob) - s0) % 8)
                    q = np.frombuffer(blob[s0:end_i], dtype=np.uint64)
                    mask = np.isin(q, vt_arr)
                    for idx in np.nonzero(mask)[0]:
                        out.add(base_off + s0 + int(idx) * 8)
                tail = blob[-64:]
                pos += n
        return sorted(out)

    # ---------------- Инициализация игры ----------------
    def init(self, progress=None, world_timeout=20.0):
        def log(msg):
            if progress:
                progress(msg)

        m = self.m
        log('Читаю сборки Mono...')
        self.load_images()
        if 'Assembly-CSharp' not in self.images:
            raise RuntimeError('Не найдена сборка Assembly-CSharp в Mono (игра ещё загружается?)')

        log('Индексирую классы игры...')
        self.classes('Assembly-CSharp')

        lod_k = self.get_class('Assembly-CSharp', '', 'LOD_Trees')
        th_k = self.get_class('Assembly-CSharp', '', 'TreeHealth')
        self.lod_klass = lod_k
        self.th_klass = th_k
        self.lp_klass = self.get_class('Assembly-CSharp', 'TheForest.Utils', 'LocalPlayer')
        stats_k = self.get_class('Assembly-CSharp', '', 'PlayerStats')
        inv_k = self.get_class('Assembly-CSharp', 'TheForest.Items.Inventory', 'PlayerInventory')
        iview_k = self.get_class('Assembly-CSharp', 'TheForest.Items.Inventory', 'InventoryItemView')
        fpc_k = self.get_class('Assembly-CSharp', '', 'FirstPersonCharacter')
        tht_k = self.get_class('Assembly-CSharp', '', 'treeHitTrigger')
        item_k = self.get_class('Assembly-CSharp', 'TheForest.Items', 'Item')
        idb_k = self.get_class('Assembly-CSharp', 'TheForest.Items', 'ItemDatabase')

        if not (lod_k and th_k and self.lp_klass and stats_k and inv_k):
            raise RuntimeError('Не найдены ключевые классы игры (мир ещё не загружен — зайдите в сохранение)')

        # Ждём, пока vtable будут инициализированы движком
        t0 = time.time()
        while time.time() - t0 < world_timeout:
            self.lod_vt = self.get_vt(lod_k)
            self.th_vt = self.get_vt(th_k)
            self.lp_vt = self.get_vt(self.lp_klass)
            self.fpc_vt = self.get_vt(fpc_k) if fpc_k else 0
            tht_vt = self.get_vt(tht_k) if tht_k else 0
            lp_go_tmp = self.static_get('TheForest.Utils', 'LocalPlayer', 'GameObject')
            if self.lod_vt and self.th_vt and self.lp_vt and is_ptr(lp_go_tmp) and is_ptr(m.u64(lp_go_tmp + 0x10)):
                break
            time.sleep(0.5)
        else:
            raise RuntimeError('Игра не загрузила мир (LocalPlayer пуст). Загрузите сохранение и перезапустите скрипт.')

        lf = self.fields_rt(lod_k)
        tf = self.fields_rt(th_k)
        self.lod_off = {
            'pos': lf['_position']['off'],
            'wd': lf['lodWasDestroyed']['off'],
            'clod': lf['currentLOD']['off'],
            'cv': lf['<CurrentView>k__BackingField']['off'],
        }
        self.th_off = {
            'hp': tf['Health']['off'],
            'cut': tf['SpawnedCutTree']['off'],
        }
        self.tree_blk_size = max(self.lod_off['pos'] + 12, self.lod_off['wd'] + 1,
                                 self.lod_off['clod'] + 4, self.lod_off['cv'] + 8, 0x98)
        self.th_blk_size = max(self.th_off['hp'] + 4, self.th_off['cut'] + 1, 0x48)

        self.lp_fields = {k: f['off'] for k, f in self.fields_rt(self.lp_klass).items() if f['static']}
        sf = self.fields_rt(stats_k)
        self.stats_off = {
            'hp': sf['Health']['off'], 'stam': sf['Stamina']['off'],
            'energy': sf['Energy']['off'], 'dead': sf['Dead']['off'],
        }
        ivf = self.fields_rt(inv_k)
        self.inv_off = {
            'eq_slots': ivf['_equipmentSlots']['off'],
            'inv_go': ivf['_inventoryGO']['off'],
            'is_opening': ivf['<IsOpenningInventory>k__BackingField']['off'],
            'idb': ivf['_itemDatabase']['off'],
        }
        if iview_k:
            ivw = self.fields_rt(iview_k)
            self.iview_off = {
                'item_id': ivw['_itemId']['off'],
                'held_go': ivw['_held']['off'],
            }
        if fpc_k:
            ff = self.fields_rt(fpc_k)
            self.fpc_off = {
                'locked': ff['Locked']['off'] if 'Locked' in ff else None,
                'move_locked': ff['MovementLocked']['off'] if 'MovementLocked' in ff else None,
                'grounded': ff['<Grounded>k__BackingField']['off'] if '<Grounded>k__BackingField' in ff else None,
            }
        self.tht_klass = tht_k or 0
        self.tht_vt = tht_vt or 0
        if tht_k and tht_vt:
            thtf = self.fields_rt(tht_k)
            self.tht_off = {
                'at_tree': thtf['atTree']['off'],
                'in_any': thtf['inAnyTreeTrigger']['off'],
                'curr_tree': thtf['currTree']['off'],
                'at_stump': thtf.get('atStump', {}).get('off'),
            }
            self._find_tht(tht_vt)

        # Имена предметов и ID топоров из ItemDatabase
        log('Читаю базу предметов...')
        self._load_item_names(inv_k, idb_k, item_k)

        log('Вычисляю системные адреса движка (timeScale, Cursor)...')
        self.resolve_engine_addrs()

        # Находим компоненты игрока (FirstPersonCharacter) по GameObject
        self._refresh_player_components()

        log('Сканирую деревья в памяти (один раз, ~5 секунд)...')
        cnt = self.discover_trees()
        # Редкий временный сбой сканирования (например, в момент подгрузки сцены): повторяем
        for _ in range(2):
            if cnt > 0:
                break
            time.sleep(0.8)
            cnt = self.discover_trees()
        log(f'Найдено объектов LOD_Trees: {cnt}')
        log(f'Навигация: каменные LOD {len(self.nav_rocks)} ({", ".join(self.nav_rock_classes) or "подходящие классы не найдены"}); неизвестные препятствия обнаруживаются по движению.')
        log(f'Враги: найдено классов {len(self.enemy_sensor.actors)}, объектов-кандидатов {len(self.enemy_sensor.actor_objs)}; сначала проверяются живые позиции.')
        return cnt

    def _load_item_names(self, inv_k, idb_k, item_k):
        m = self.m
        self.item_names = {}
        self.axe_ids = set()
        try:
            if not (idb_k and item_k):
                return
            inv_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'Inventory')
            if not is_ptr(inv_obj):
                return
            idb = m.u64(inv_obj + self.inv_off['idb'])
            if not is_ptr(idb):
                return
            idf = self.fields_rt(idb_k)
            arr = m.u64(idb + idf['_items']['off'])
            if not is_ptr(arr):
                return
            ln = m.u64(arr + 0x18)
            if not (0 < ln < 5000):
                return
            ptrs = m.rpm(arr + 0x20, ln * 8)
            it_off_id = self.fields_rt(item_k)['_id']['off']
            it_off_nm = self.fields_rt(item_k)['_name']['off']
            addrs = [struct.unpack_from('<Q', ptrs, i * 8)[0] for i in range(ln)]
            addrs = [a for a in addrs if is_ptr(a)]
            blks = m.read_blocks(addrs, max(it_off_id + 4, it_off_nm + 8), gap=1024)
            for a, blk in blks.items():
                iid = struct.unpack_from('<i', blk, it_off_id)[0]
                s_ptr = struct.unpack_from('<Q', blk, it_off_nm)[0]
                nm = m.u16str(s_ptr) if is_ptr(s_ptr) else ''
                if iid > 0 and nm:
                    self.item_names[iid] = nm
            self.axe_ids = {iid for iid, nm in self.item_names.items() if 'axe' in nm.lower()}
        except Exception:
            # Резерв: известные ID топоров этой версии
            self.axe_ids = {80, 86, 87, 88, 138}
            self.item_names.update({80: 'Axe Plane', 86: 'AxeRusty', 87: 'AxeCrafted', 88: 'AxeModern', 138: 'Axe Climbing'})

    def _find_tht(self, tht_vt):
        m = self.m
        self._tht_retry_t = time.time()
        # Быстрый путь: treeHitTrigger висит на том же GameObject 'Grabber', что и LocalPlayer.Grabber
        gr = self.static_get('TheForest.Utils', 'LocalPlayer', 'Grabber')
        if is_ptr(gr) and is_ptr(m.u64(gr + 0x10)):
            ng = m.u64(m.u64(gr + 0x10) + 0x30)
            if is_ptr(ng):
                for mo, ptr, tid in self.comps_of_nat_go(ng):
                    if is_ptr(mo) and m.u64(mo) == tht_vt and is_ptr(m.u64(mo + 0x10)):
                        self.tht_obj = mo
                        return True
        # Запасной путь: сканирование по vtable с выбором ближайшего к игроку экземпляра
        st = self.read_player_state_basic()
        ppos = st['pos'] if st else None
        objs = self.scan_vtables([tht_vt])
        best = None
        best_d = 1e9
        for o in objs:
            if m.u64(o) != tht_vt or not is_ptr(m.u64(o + 0x10)):
                continue
            p = self.pos_of_comp(o)
            if p and ppos:
                d = math.dist(p, ppos)
                if d < best_d and d < 30.0:
                    best_d = d
                    best = o
        if best:
            self.tht_obj = best
            return True
        return False

    def _refresh_player_components(self):
        m = self.m
        # Сначала прямой static-указатель LocalPlayer.FpCharacter
        fpc_direct = self.static_get('TheForest.Utils', 'LocalPlayer', 'FpCharacter')
        if is_ptr(fpc_direct):
            fpc_k = self.get_class('Assembly-CSharp', '', 'FirstPersonCharacter')
            fpc_vt = self.get_vt(fpc_k) if fpc_k else 0
            if fpc_vt:
                self.fpc_vt = fpc_vt
            if fpc_vt and m.u64(fpc_direct) == fpc_vt:
                self.fpc_obj = fpc_direct
                return
        lp_go_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'GameObject')
        if not is_ptr(lp_go_obj):
            return
        ng = m.u64(lp_go_obj + 0x10)
        if not is_ptr(ng):
            return
        fpc_k = self.get_class('Assembly-CSharp', '', 'FirstPersonCharacter')
        fpc_vt = self.get_vt(fpc_k) if fpc_k else 0
        self.fpc_vt = fpc_vt
        self.fpc_obj = 0
        for mo, ptr, tid in self.comps_of_nat_go(ng):
            if fpc_vt and m.u64(mo) == fpc_vt:
                self.fpc_obj = mo
                break

    def _nav_lod_specs(self):
        """Find optional positional LOD props from runtime class metadata only.

        The exact rock classes vary by build. Do not invent offsets or scan all
        colliders: accept only LOD classes with the same position field type as trees.
        Generic prop LODs must additionally have a rock-like native object name.
        """
        specs = {}
        pos_kind = self.fields_rt(self.lod_klass).get('_position', {}).get('kind')
        if pos_kind is None:
            return specs
        for (_, name), klass in self.classes('Assembly-CSharp').items():
            lower = name.lower().replace('_', '')
            if 'lod' not in lower or klass == self.lod_klass or 'tree' in lower:
                continue
            specific = any(k in lower for k in ('rock', 'boulder', 'cliff', 'stone'))
            generic = lower in ('lodobject', 'lodobjects', 'lodprop', 'lodprops', 'lodprefab', 'lodprefabs', 'lodbase')
            if not (specific or generic):
                continue
            fields = self.fields_rt(klass)
            pos = fields.get('_position')
            if not pos or pos.get('static') or pos.get('kind') != pos_kind or not 0x10 <= pos['off'] <= 0x600:
                continue
            vt = self.get_vt(klass)
            if vt and vt != self.lod_vt:
                wd = fields.get('lodWasDestroyed')
                wo = wd['off'] if wd and not wd.get('static') and 0x10 <= wd['off'] <= 0x600 else None
                specs[vt] = (name, pos['off'], wo, specific)
            if len(specs) >= 8:
                break
        return specs

    def _read_nav_rock_candidates(self, grouped, specs):
        """Cache static rock centres; radius is an estimate, not collider geometry."""
        out = []
        m = self.m
        for vt, objs in grouped.items():
            cls, po, wo, specific = specs[vt]
            size = max(po + 12, 0x18, (wo + 1) if wo is not None else 0)
            blocks = m.read_blocks(objs, size, gap=4096, max_span=2*1024*1024)
            for o in objs:
                b = blocks.get(o)
                if not b or len(b) < size or struct.unpack_from('<Q', b)[0] != vt:
                    continue
                if wo is not None and b[wo]:
                    continue
                pos = struct.unpack_from('<3f', b, po)
                if not finite_vec3(pos) or not is_ptr(struct.unpack_from('<Q', b, 0x10)[0]):
                    continue
                ng = self.nat_go_of_comp(o)
                name = self.nat_name(ng) if ng else ''
                nm = name.lower()
                if not name or any(k in nm for k in ('pickup', 'pick_up', 'pebble', 'item', 'weapon', 'smallrock', 'rocksmall', 'stick', 'tree')):
                    continue
                if not specific and not any(k in nm for k in ('rock', 'boulder', 'cliff', 'stone')):
                    continue
                radius = 4.0 if 'cliff' in nm else (3.0 if any(k in nm for k in ('large', 'big', 'boulder')) else 2.0)
                out.append({'o': o, 'pos': pos, 'radius': radius, 'name': name})
        return out

    def read_nav_obstacles(self, ref_pos, radius=70.0):
        if not ref_pos:
            return []
        return [r for r in self.nav_rocks if math.hypot(r['pos'][0]-ref_pos[0],r['pos'][2]-ref_pos[2]) <= radius
                and abs(r['pos'][1]-ref_pos[1]) <= 8.0]

    def discover_trees(self):
        """Полный поиск LOD_Trees по vtable (однократно / фоновое обновление)."""
        m = self.m
        try:
            nav_specs = self._nav_lod_specs()
        except Exception:
            nav_specs = {}
        self.enemy_sensor.reset()
        try:
            enemy_vts = self.enemy_sensor.prepare()
        except Exception:
            enemy_vts = set()
        raw = self.scan_vtables([self.lod_vt, *nav_specs, *enemy_vts])
        enemy_groups = {vt: [] for vt in enemy_vts}
        cands = []
        grouped = {vt: [] for vt in nav_specs}
        for o in raw:
            vt = m.u64(o)
            if vt == self.lod_vt and is_ptr(m.u64(o + 0x10)):
                cands.append(o)
            elif vt in grouped:
                grouped[vt].append(o)
            elif vt in enemy_groups:
                enemy_groups[vt].append(o)
        self.enemy_sensor.accept_scan(enemy_groups, time.time())
        self.nav_rock_classes = [spec[0] for spec in nav_specs.values()]
        try:
            self.nav_rocks = self._read_nav_rock_candidates(grouped, nav_specs) if grouped else []
        except Exception as e:
            self.nav_rocks = []
            print(f'[NAV] Каменные LOD не прочитаны: {e}; остаётся обнаружение по движению.')
        cands = sorted(set(cands))
        if not cands:
            return 0
        # Отбраковка мусора по пакетному чтению _position
        blks = m.read_blocks(cands, self.tree_blk_size, gap=4096, max_span=2 * 1024 * 1024)
        po = self.lod_off['pos']
        good = []
        for o in cands:
            b = blks.get(o)
            if not b or len(b) < self.tree_blk_size:
                continue
            x, y, z = struct.unpack_from('<fff', b, po)
            if math.isfinite(x) and math.isfinite(y) and math.isfinite(z) and abs(x) < 20000 and abs(z) < 20000 and -1000 < y < 5000:
                # проверяем, что объект действительно выглядит как LOD_Trees (не стековая копия указателя)
                cv = struct.unpack_from('<Q', b, self.lod_off['cv'])[0]
                if cv == 0 or is_ptr(cv):
                    clod = struct.unpack_from('<i', b, self.lod_off['clod'])[0]
                    if -10 <= clod <= 10:
                        good.append(o)
        good = sorted(set(good))
        self.tree_objs = good
        return len(good)

    # ---------------- Чтение состояния ----------------
    def read_player_state_basic(self):
        m = self.m
        tr_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'Transform')
        nat_tr = m.u64(tr_obj + 0x10) if is_ptr(tr_obj) else 0
        pos, q = self.pos_rot_tr(nat_tr) if is_ptr(nat_tr) else (None, None)
        if not pos:
            return None
        return {'pos': pos, 'q': q, 'nat_tr': nat_tr}

    def read_state(self):
        m = self.m
        out = {
            'ok': False, 'pos': None, 'cam_pos': None, 'cam_yaw': 0.0, 'cam_pitch': 0.0,
            'right': (1.0, 0.0, 0.0), 'up': (0.0, 1.0, 0.0), 'fwd': (0.0, 0.0, 1.0),
            'm00': 0.5, 'm11': 0.9, 'hp': 0.0, 'stamina': 0.0, 'dead': 0,
            'item_id': -1, 'item_name': '', 'is_axe': False, 'held_active': False,
            'time_scale': 1.0, 'cursor_lock': 0, 'cursor_vis': 1,
            'inv_open': 0, 'move_locked': 0, 'locked': 0, 'grounded': 1,
            'at_tree': 0, 'tht_in_any': 0,
        }
        tr_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'Transform')
        nat_tr = m.u64(tr_obj + 0x10) if is_ptr(tr_obj) else 0
        if not is_ptr(nat_tr):
            return out
        pos, lp_q = self.pos_rot_tr(nat_tr)
        if not pos:
            return out
        out['pos'] = pos

        cam_tr_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'MainCamTr')
        cam_tr = m.u64(cam_tr_obj + 0x10) if is_ptr(cam_tr_obj) else 0
        cpos, cq = self.pos_rot_tr(cam_tr) if is_ptr(cam_tr) else (None, None)
        if not cpos or not cq:
            cpos, cq = pos, lp_q if lp_q else (0.0, 0.0, 0.0, 1.0)
        fwd = quat_rot(cq, (0.0, 0.0, 1.0))
        right = quat_rot(cq, (1.0, 0.0, 0.0))
        up = quat_rot(cq, (0.0, 1.0, 0.0))
        out['cam_pos'] = cpos
        out['fwd'] = fwd
        out['right'] = right
        out['up'] = up
        out['cam_yaw'] = math.atan2(fwd[0], fwd[2])
        out['cam_pitch'] = math.asin(max(-1.0, min(1.0, fwd[1])))

        cam_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'MainCam')
        nat_cam = m.u64(cam_obj + 0x10) if is_ptr(cam_obj) else 0
        if is_ptr(nat_cam):
            praw = m.rpm(nat_cam + 0x80, 64)
            if len(praw) == 64:
                proj = struct.unpack('<16f', praw)
                if abs(proj[0]) > 1e-4 and abs(proj[5]) > 1e-4:
                    out['m00'] = proj[0]
                    out['m11'] = proj[5]

        # PlayerStats — одним блоком
        st_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'Stats')
        if is_ptr(st_obj):
            offs = [v for v in self.stats_off.values() if v is not None]
            lo, hi = min(offs), max(offs) + 4
            raw = m.rpm(st_obj + lo, hi - lo)
            if len(raw) == hi - lo:
                out['hp'] = struct.unpack_from('<f', raw, self.stats_off['hp'] - lo)[0]
                out['stamina'] = struct.unpack_from('<f', raw, self.stats_off['stam'] - lo)[0]
                out['dead'] = raw[self.stats_off['dead'] - lo]

        # Инвентарь / предмет в правой руке (слот 0 в _equipmentSlots — подтверждено IL get_RightHand)
        inv_obj = self.static_get('TheForest.Utils', 'LocalPlayer', 'Inventory')
        if is_ptr(inv_obj):
            out['inv_open'] = m.u8(inv_obj + self.inv_off['is_opening'])
            eq_arr = m.u64(inv_obj + self.inv_off['eq_slots'])
            if is_ptr(eq_arr) and m.u64(eq_arr + 0x18) >= 1:
                view = m.u64(eq_arr + 0x20)
                if is_ptr(view) and self.iview_off:
                    vb = m.rpm(view + min(self.iview_off.values()), max(self.iview_off.values()) + 8)
                    lo = min(self.iview_off.values())
                    if len(vb) >= max(self.iview_off.values()) - lo + 4:
                        iid = struct.unpack_from('<i', vb, self.iview_off['item_id'] - lo)[0]
                        out['item_id'] = iid
                        if iid == -1:
                            out['item_name'] = 'Пустые руки'
                        else:
                            out['item_name'] = self.item_names.get(iid, f'Предмет #{iid}')
                        out['is_axe'] = iid in self.axe_ids
                        hgo = struct.unpack_from('<Q', vb, self.iview_off['held_go'] - lo)[0]
                        if is_ptr(hgo):
                            nhgo = m.u64(hgo + 0x10)
                            if is_ptr(nhgo):
                                out['held_active'] = m.u8(nhgo + 0x56) != 0

        # FirstPersonCharacter (блокировки движения)
        fpc_valid = self.fpc_obj and self.fpc_vt and m.u64(self.fpc_obj) == self.fpc_vt and is_ptr(m.u64(self.fpc_obj + 0x10))
        if fpc_valid:
            offs = [v for v in self.fpc_off.values() if v is not None]
            if offs:
                lo, hi = min(offs), max(offs) + 1
                raw = m.rpm(self.fpc_obj + lo, hi - lo)
                if len(raw) == hi - lo:
                    if self.fpc_off.get('move_locked') is not None:
                        out['move_locked'] = raw[self.fpc_off['move_locked'] - lo]
                    if self.fpc_off.get('locked') is not None:
                        out['locked'] = raw[self.fpc_off['locked'] - lo]
                    if self.fpc_off.get('grounded') is not None:
                        out['grounded'] = raw[self.fpc_off['grounded'] - lo]
        else:
            if time.time() - getattr(self, '_fpc_retry_t', 0.0) > 5.0:
                self._fpc_retry_t = time.time()
                self._refresh_player_components()

        out['time_scale'] = self.get_time_scale()
        out['cursor_lock'], out['cursor_vis'] = self.get_cursor_state()

        # Триггер дерева (Grabber)
        if self.tht_off and self.tht_vt:
            if not (self.tht_obj and m.u64(self.tht_obj) == self.tht_vt and is_ptr(m.u64(self.tht_obj + 0x10))):
                if time.time() - self._tht_retry_t > 10.0:
                    self._find_tht(self.tht_vt)
            if self.tht_obj and m.u64(self.tht_obj) == self.tht_vt:
                offs = [self.tht_off[k] for k in ('at_tree', 'in_any', 'at_stump')
                        if self.tht_off.get(k) is not None]
                lo, hi = min(offs), max(offs) + 1
                raw = m.rpm(self.tht_obj + lo, hi - lo)
                if len(raw) == hi - lo:
                    out['at_tree'] = raw[self.tht_off['at_tree'] - lo]
                    out['tht_in_any'] = raw[self.tht_off['in_any'] - lo]
                    stump_off = self.tht_off.get('at_stump')
                    out['at_stump'] = raw[stump_off - lo] if stump_off is not None else 0

        # currTree — GameObject ствола, который игра считает «текущим» у игрока.
        # Живой объект = ствол стоит; уничтоженный (m_CachedPtr==0) = дерево спилено.
        ct_go = m.u64(self.tht_obj + self.tht_off['curr_tree']) if (self.tht_obj and self.tht_off) else 0
        out['curr_tree'] = int(ct_go) if is_ptr(ct_go) else 0
        if out['curr_tree']:
            cached = m.u64(out['curr_tree'] + 0x10)
            out['curr_tree_valid'] = bool(is_ptr(cached))
            if out['curr_tree_valid']:
                out['curr_tree_native'] = cached
                nm = self.nat_name(cached)
                out['curr_tree_name'] = nm
                tr = self.nat_tr_of_nat_go(cached)
                if tr:
                    p, q = self.pos_rot_tr(tr)
                    if p:
                        out['curr_tree_pos'] = p
        else:
            out['curr_tree_valid'] = False

        out['ok'] = True
        return out

    # ---------------- Деревья ----------------
    def tree_go_info(self, go):
        """Состояние управляемого GameObject ствола (например treeHitTrigger.currTree).
        Живой объект: валиден vtable, m_CachedPtr и читается имя.
        Уничтоженный (сваленное дерево): m_CachedPtr затёрт/не указатель, имя не читается."""
        if not is_ptr(go):
            return {'alive': False}
        m = self.m
        vt = m.u64(go)
        cached = m.u64(go + 0x10)
        if not is_ptr(vt) or not is_ptr(cached):
            return {'alive': False}
        nm = self.nat_name(cached)
        if not nm or any(ord(c) < 32 for c in nm):
            return {'alive': False}
        return {'alive': True, 'vt': vt, 'cached': cached, 'name': nm}

    def tree_go_alive(self, go, vt=0, cached=0, name=''):
        """True, если GameObject ствола всё ещё жив (дерево стоит)."""
        info = self.tree_go_info(go)
        if not info.get('alive'):
            return False
        if vt and info.get('vt') != vt:
            return False
        if cached and info.get('cached') != cached:
            return False
        if name and info.get('name') != name:
            return False
        return True

    def _cv_classify(self, cv, cv_blk):
        """По пакету байтов TreeHealth возвращает (status, hp) где status: alive / cut / invalid."""
        m = self.m
        if not cv_blk or len(cv_blk) < self.th_blk_size:
            return 'invalid', 0
        vt = struct.unpack_from('<Q', cv_blk, 0)[0]
        nat_comp = struct.unpack_from('<Q', cv_blk, 0x10)[0]
        if vt != self.th_vt or not is_ptr(nat_comp):
            return 'invalid', 0
        hp = struct.unpack_from('<i', cv_blk, self.th_off['hp'])[0]
        cut = cv_blk[self.th_off['cut']]
        cname = self._cv_name_cache.get(nat_comp)
        if cname is None:
            cng = m.u64(nat_comp + 0x30)
            cname = self.nat_name(cng) if is_ptr(cng) else ''
            if len(self._cv_name_cache) > 30000:
                self._cv_name_cache.clear()
            self._cv_name_cache[nat_comp] = cname
        if cut != 0 or hp <= 0 or ('Cut' in cname) or ('Stump' in cname):
            return 'cut', hp
        return 'alive', hp

    def read_near_trees(self, ref_pos, max_dist=180.0, include_cut=False, include_spent=False,
                        extra_center=None):
        """Деревья в радиусе max_dist от игрока или от дополнительного центра рубки.
        Для ESP и навигации обе дистанции по-прежнему считаются от ref_pos.
        Каждый элемент: dict(o, pos, d, dxz, status, hp).
        status: 'alive' (живое по данным), 'far' (без загруженного ствола),
                'cut' — помечено игрой как срубленное В ДАННЫХ (визуально может ещё стоять!).
        include_cut=True добавляет 'cut'-деревья: их ствол часто всё ещё стоит и их можно дорубить.
        """
        m = self.m
        objs = self.tree_objs
        if not objs or not ref_pos:
            return []
        blk_sz = self.tree_blk_size
        all_blks = m.read_blocks(objs, blk_sz, gap=4096, max_span=2 * 1024 * 1024)
        po = self.lod_off['pos']
        wdo = self.lod_off['wd']
        cvo = self.lod_off['cv']
        md2 = max_dist * max_dist
        near = []
        for o in objs:
            b = all_blks.get(o)
            if not b or len(b) < blk_sz or struct.unpack_from('<Q', b, 0)[0] != self.lod_vt:
                continue
            if b[wdo] and not (include_cut or include_spent):
                continue
            x, y, z = struct.unpack_from('<fff', b, po)
            if not all(math.isfinite(v) for v in (x, y, z)):
                continue
            dx, dz = x - ref_pos[0], z - ref_pos[2]
            dxz2 = dx * dx + dz * dz
            if dxz2 > md2 and (extra_center is None or
                              (x - extra_center[0])**2 + (z - extra_center[2])**2 > md2):
                continue
            dy = y - ref_pos[1]
            d3 = math.sqrt(dxz2 + dy * dy)
            cv = struct.unpack_from('<Q', b, cvo)[0]
            clod = struct.unpack_from('<i', b, self.lod_off['clod'])[0]
            if not include_spent and (b[wdo] or clod == -1) and not is_ptr(cv):
                continue  # no remaining loaded tree view; do not select a spent LOD
            near.append((o, (x, y, z), d3, math.sqrt(dxz2), cv))

        cv_list = sorted(set(c for (_, _, _, _, c) in near if is_ptr(c)))
        cv_blks = m.read_blocks(cv_list, self.th_blk_size, gap=1024, max_span=512 * 1024) if cv_list else {}

        out = []
        for o, pos, d3, dxz, cv in near:
            status = 'far'
            hp = -1
            cname = ''
            if is_ptr(cv):
                st, hp_v = self._cv_classify(cv, cv_blks.get(cv))
                if st == 'cut':
                    # Игра пометила дерево срубленным в данных, но визуально ствол часто
                    # ещё стоит (рубка идёт по счётчику ударов, а не по TreeHealth.Health).
                    # Такие деревья можно и нужно дорубать — отдаём их боту по флагу.
                    if not include_cut:
                        continue
                    status = 'cut'
                    hp = hp_v
                elif st == 'alive':
                    status = 'alive'
                    hp = hp_v
            out.append({'o': o, 'pos': pos, 'd': d3, 'dxz': dxz, 'status': status, 'hp': hp})
        return out

    def read_tree_target(self, o):
        """Read the LOD identity and its current view, without mistaking a cut-stage swap for a fall."""
        m = self.m
        b = m.rpm(o, self.tree_blk_size)
        if len(b) < self.tree_blk_size or struct.unpack_from('<Q', b, 0)[0] != self.lod_vt:
            return {'exists': False, 'o': o}
        pos = struct.unpack_from('<3f', b, self.lod_off['pos'])
        if not all(math.isfinite(v) for v in pos):
            return {'exists': False, 'o': o}
        wd = bool(b[self.lod_off['wd']])
        clod = struct.unpack_from('<i', b, self.lod_off['clod'])[0]
        cv = struct.unpack_from('<Q', b, self.lod_off['cv'])[0]
        out = {'exists': True, 'o': o, 'pos': pos, 'wd': wd, 'clod': clod,
               'cv': cv, 'hp': -1, 'cv_go': 0, 'terminal': clod == -1 and cv == 0}
        if not is_ptr(cv):
            out['status'] = 'spent' if out['terminal'] else 'far'
            return out
        cv_blk = m.rpm(cv, self.th_blk_size)
        st, hp = self._cv_classify(cv, cv_blk)
        if st == 'invalid':
            out['status'] = 'no_cv'
        else:
            out['status'], out['hp'] = st, hp
            comp = struct.unpack_from('<Q', cv_blk, 0x10)[0]
            out['cv_go'] = m.u64(comp + 0x30) if is_ptr(comp) else 0
        return out

    def tree_short_name(self, o):
        ng = self.nat_go_of_comp(o)
        nm = self.nat_name(ng) if ng else ''
        return nm or 'Дерево'
