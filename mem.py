"""Внешнее чтение памяти процесса Windows (без инъекций и записи в память игры)."""
import ctypes
import ctypes.wintypes as w
import struct
import time

k32 = ctypes.WinDLL('kernel32', use_last_error=True)
psapi = ctypes.WinDLL('psapi', use_last_error=True)

k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k32.OpenProcess.restype = w.HANDLE
k32.CloseHandle.argtypes = [w.HANDLE]
k32.CloseHandle.restype = w.BOOL
k32.ReadProcessMemory.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.ReadProcessMemory.restype = w.BOOL
k32.VirtualQueryEx.argtypes = [w.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
k32.GetExitCodeProcess.restype = w.BOOL

psapi.EnumProcessModulesEx.argtypes = [w.HANDLE, ctypes.POINTER(w.HMODULE), w.DWORD, ctypes.POINTER(w.DWORD), w.DWORD]
psapi.EnumProcessModulesEx.restype = w.BOOL
psapi.GetModuleBaseNameW.argtypes = [w.HANDLE, w.HMODULE, w.LPWSTR, w.DWORD]
psapi.GetModuleBaseNameW.restype = w.DWORD
psapi.GetModuleInformation.argtypes = [w.HANDLE, w.HMODULE, ctypes.c_void_p, w.DWORD]
psapi.GetModuleInformation.restype = w.BOOL

# Toolhelp snapshot для поиска PID по имени процесса (без subprocess/tasklist)
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('th32ProcessID', w.DWORD),
        ('th32DefaultHeapID', ctypes.POINTER(ctypes.c_ulong)), ('th32ModuleID', w.DWORD),
        ('cntThreads', w.DWORD), ('th32ParentProcessID', w.DWORD), ('pcPriClassBase', ctypes.c_long),
        ('dwFlags', w.DWORD), ('szExeFile', w.WCHAR * 260),
    ]


k32.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
k32.CreateToolhelp32Snapshot.restype = w.HANDLE
k32.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32FirstW.restype = w.BOOL
k32.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.restype = w.BOOL


def find_pids(process_name='TheForest.exe'):
    target = process_name.lower()
    out = []
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return out
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            if pe.szExeFile.lower() == target:
                out.append(int(pe.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k32.CloseHandle(snap)
    return out


class MODULEINFO(ctypes.Structure):
    _fields_ = [('lpBaseOfDll', ctypes.c_void_p), ('SizeOfImage', w.DWORD), ('EntryPoint', ctypes.c_void_p)]


class MBI(ctypes.Structure):
    _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
                ('AllocationProtect', w.DWORD), ('RegionSize', ctypes.c_size_t),
                ('State', w.DWORD), ('Protect', w.DWORD), ('Type', w.DWORD)]


class MemError(OSError):
    pass


class Mem:
    """Чтение памяти через ReadProcessMemory. Запись в память не используется."""

    def __init__(self, pid):
        self.pid = int(pid)
        # PROCESS_VM_READ (0x10) | PROCESS_QUERY_INFORMATION (0x400)
        self.h = k32.OpenProcess(0x0410, False, self.pid)
        if not self.h:
            err = ctypes.get_last_error()
            # пробуем полный доступ, если 0x410 не хватило прав
            self.h = k32.OpenProcess(0x1F0FFF, False, self.pid)
            if not self.h:
                raise MemError(f'Не удалось открыть процесс PID {self.pid} (код ошибки {err}). Запустите от имени администратора при необходимости.')
        self.modules = {}
        self._regions_cache = []
        self._regions_time = 0.0
        self.refresh_modules()

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def is_running(self):
        if not self.h:
            return False
        code = w.DWORD()
        if not k32.GetExitCodeProcess(self.h, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE

    def refresh_modules(self):
        arr = (w.HMODULE * 2048)()
        needed = w.DWORD()
        self.modules = {}
        if psapi.EnumProcessModulesEx(self.h, arr, ctypes.sizeof(arr), ctypes.byref(needed), 3):
            cnt = min(needed.value // ctypes.sizeof(w.HMODULE), 2048)
            for i in range(cnt):
                hm = w.HMODULE(arr[i])
                name = ctypes.create_unicode_buffer(260)
                if psapi.GetModuleBaseNameW(self.h, hm, name, 260):
                    mi = MODULEINFO()
                    if psapi.GetModuleInformation(self.h, hm, ctypes.byref(mi), ctypes.sizeof(mi)):
                        self.modules[name.value.lower()] = (int(mi.lpBaseOfDll or 0), int(mi.SizeOfImage))
        return self.modules

    def rpm(self, addr, size):
        if not self.h or not addr or size <= 0:
            return b''
        buf = (ctypes.c_char * size)()
        n = ctypes.c_size_t()
        ok = k32.ReadProcessMemory(self.h, ctypes.c_void_p(int(addr)), buf, int(size), ctypes.byref(n))
        if not ok or n.value == 0:
            return b''
        return ctypes.string_at(buf, n.value)

    def rpm_complete(self, addr, size):
        """Читает ровно size байт; при частичном чтении добивает постранично нулями в нечитаемых местах."""
        if size <= 0:
            return b''
        d = self.rpm(addr, size)
        if len(d) == size:
            return d
        out = bytearray(size)
        if d:
            out[:len(d)] = d
        start_page = int(addr) & ~0xFFF
        end_page = (int(addr) + size + 0xFFF) & ~0xFFF
        p = start_page
        while p < end_page:
            p_end = p + 0x1000
            lo = max(int(addr), p)
            hi = min(int(addr) + size, p_end)
            if hi > lo:
                chunk = self.rpm(lo, hi - lo)
                if len(chunk) == hi - lo:
                    out[lo - int(addr):hi - int(addr)] = chunk
            p = p_end
        return bytes(out)

    def u8(self, a):
        b = self.rpm(a, 1)
        return b[0] if len(b) == 1 else 0

    def u16(self, a):
        b = self.rpm(a, 2)
        return struct.unpack('<H', b)[0] if len(b) == 2 else 0

    def u32(self, a):
        b = self.rpm(a, 4)
        return struct.unpack('<I', b)[0] if len(b) == 4 else 0

    def i32(self, a):
        b = self.rpm(a, 4)
        return struct.unpack('<i', b)[0] if len(b) == 4 else 0

    def u64(self, a):
        b = self.rpm(a, 8)
        return struct.unpack('<Q', b)[0] if len(b) == 8 else 0

    def f32(self, a):
        b = self.rpm(a, 4)
        return struct.unpack('<f', b)[0] if len(b) == 4 else 0.0

    def vec3(self, a):
        b = self.rpm(a, 12)
        return struct.unpack('<fff', b) if len(b) == 12 else (0.0, 0.0, 0.0)

    def cstr(self, a, maxn=160):
        if not a:
            return ''
        b = self.rpm(a, maxn)
        i = b.find(b'\x00')
        if i >= 0:
            b = b[:i]
        if not b:
            return ''
        try:
            return b.decode('utf-8')
        except Exception:
            return b.decode('latin1', 'replace')

    def u16str(self, a, max_chars=128):
        """C# System.String (UTF-16LE): длина int32 по +0x10, символы с +0x14."""
        if not a or a < 0x10000:
            return ''
        raw = self.rpm(a, 0x14)
        if len(raw) < 0x14:
            return ''
        ln = struct.unpack_from('<i', raw, 0x10)[0]
        if ln <= 0 or ln > max_chars:
            return ''
        b = self.rpm(a + 0x14, ln * 2)
        if len(b) != ln * 2:
            return ''
        return b.decode('utf-16-le', errors='ignore')

    def regions(self, ttl=2.0, force=False):
        now = time.time()
        if not force and (now - self._regions_time) < ttl and self._regions_cache:
            return self._regions_cache
        out = []
        addr = 0x10000
        mbi = MBI()
        while addr < 0x7FFFFFFFFFFF:
            r = k32.VirtualQueryEx(self.h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
            if not r:
                break
            ba = mbi.BaseAddress or 0
            sz = mbi.RegionSize
            prot = mbi.Protect & 0xFF
            # MEM_COMMIT (0x1000), читаемые страницы, без PAGE_GUARD (0x100) и PAGE_NOACCESS (0x01)
            if mbi.State == 0x1000 and prot in (2, 4, 8, 0x20, 0x40, 0x80) and not (mbi.Protect & 0x100):
                out.append((int(ba), int(sz), int(mbi.Type), int(mbi.Protect)))
            addr = ba + max(sz, 0x1000)
        self._regions_cache = out
        self._regions_time = now
        return out

    def read_blocks(self, addrs, size, gap=2048, max_span=2 * 1024 * 1024):
        """Пакетное чтение множества мелких блоков одного размера по соседним адресам."""
        uniq = sorted(set(int(a) for a in addrs if a and a > 0x10000))
        result = {}
        if not uniq:
            return result
        i = 0
        n = len(uniq)
        while i < n:
            start = uniq[i]
            end = start + size
            j = i + 1
            while j < n and uniq[j] - end <= gap and uniq[j] + size - start <= max_span:
                end = uniq[j] + size
                j += 1
            raw = self.rpm(start, end - start)
            if len(raw) != end - start:
                # добираем постранично, чтобы один битый участок не скрывал соседей
                buf = bytearray(end - start)
                p = start
                while p < end:
                    pn = min(4096 - (p & 0xFFF), end - p)
                    d = self.rpm(p, pn)
                    if len(d) == pn:
                        buf[p - start:p - start + pn] = d
                    else:
                        # повтор для каждого адреса отдельно, если страница частичная
                        pass
                    p += pn
                # проверим индивидуально те блоки, чьи байты могли не прочитаться
                raw_fixed = bytes(buf)
                for k in range(i, j):
                    a = uniq[k]
                    piece = raw_fixed[a - start:a - start + size]
                    indiv = self.rpm(a, size)
                    if len(indiv) == size:
                        result[a] = indiv
                    elif piece and piece != b'\x00' * size:
                        result[a] = piece
                i = j
                continue
            for k in range(i, j):
                a = uniq[k]
                result[a] = raw[a - start:a - start + size]
            i = j
        return result
