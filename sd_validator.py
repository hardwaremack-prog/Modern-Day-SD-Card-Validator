#!/usr/bin/env python3
"""
Modern Day SD Card Validator - SD card durability tester & card catalog
=======================================================================
Fills a card's free space with unique test data, reads every bit back and
compares it. Measures write/read speed, 4K random IOPS (A1/A2), finds fake
capacity cards, then saves the result to a card catalog (SQLite) together
with a photo / generated picture of the card and a full HTML report.

Runs on Windows 10/11 and Raspberry Pi OS / Linux.  Python 3.9+.
Pillow (pip install pillow) is used for the card pictures.
Non-destructive: only writes test files into free space, your files stay.
"""
import os, sys, time, json, struct, random, threading, queue, sqlite3, shutil, platform
import math, re, base64, csv, html, errno, mmap, webbrowser, datetime, subprocess, traceback, hashlib, uuid, urllib.parse, tempfile

try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, colorchooser
except Exception:  # engine/selftest still work without Tk
    tk = None

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    HAVE_PIL = True
except Exception:
    HAVE_PIL = False
try:
    from PIL import ImageTk
except Exception:
    ImageTk = None

APP = "Modern Day SD Card Validator"
VERSION = "2.7"
RAW_BASE = "https://raw.githubusercontent.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/main/"
COMMUNITY_REPO = "hardwaremack-prog/Modern-Day-SD-Card-Validator"
COMMUNITY_PAGE = "https://hardwaremack-prog.github.io/Modern-Day-SD-Card-Validator/"
MiB = 1024 * 1024
CHUNK = MiB                    # unit of writing/verifying
FILE_CHUNKS = 1024             # 1 GiB per test file (FAT32 safe)
RESERVE = 4 * MiB              # leave a little room for file system metadata
MAGIC = b"MDSDVAL1"
HDR = struct.Struct("<8sQQ")   # magic, session, chunk index -> catches address wrap
TEST_DIR = "SDValidator_Test"
IS_WIN = os.name == "nt"
ZERO_CHUNK = bytes(CHUNK)
FF_CHUNK = b"\xff" * CHUNK

HOME = os.path.expanduser("~")
CATALOG_DIR = os.path.join(HOME, "SDCardCatalog")
DB_PATH = os.path.join(CATALOG_DIR, "catalog.db")
PHOTO_DIR = os.path.join(CATALOG_DIR, "photos")
REPORT_DIR = os.path.join(CATALOG_DIR, "reports")
SETTINGS_PATH = os.path.join(CATALOG_DIR, "settings.json")
DRAFT_PATH = os.path.join(CATALOG_DIR, "draft.json")


def row_photos(r):
    """All saved photos of a catalog entry (oldest entries only have photo_path)."""
    out = []
    try:
        out = [p for p in json.loads(r["photos_json"] or "[]") if p]
    except Exception:
        pass
    if not out and r["photo_path"]:
        out = [r["photo_path"]]
    return [p for p in out if os.path.exists(p)]


def load_settings():
    try:
        with open(SETTINGS_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def save_settings(d):
    try:
        os.makedirs(CATALOG_DIR, exist_ok=True)
        with open(SETTINGS_PATH, "w") as f:
            json.dump(d, f, indent=1)
    except Exception:
        pass

# --------------------------------------------------------------------------
# Test pattern
# --------------------------------------------------------------------------
def chunk_data(session, idx):
    """Deterministic, unique 1 MiB block. Header holds its own address."""
    r = random.Random((session << 32) | idx)
    return HDR.pack(MAGIC, session, idx) + r.randbytes(CHUNK - HDR.size)


def bit_errors(a, b):
    if len(a) != len(b):
        n = max(len(a), len(b))
        a = a.ljust(n, b"\0"); b = b.ljust(n, b"\0")
    x = int.from_bytes(a, "little") ^ int.from_bytes(b, "little")
    return x.bit_count() if hasattr(x, "bit_count") else bin(x).count("1")


def is_disk_full(e):
    return getattr(e, "errno", None) in (errno.ENOSPC, getattr(errno, "EFBIG", -1)) or \
        getattr(e, "winerror", None) in (112, 39)

# --------------------------------------------------------------------------
# Unbuffered file I/O (so we measure the CARD, not the RAM cache)
# --------------------------------------------------------------------------
if IS_WIN:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
    SHARE_RW = 1 | 2
    CREATE_ALWAYS, OPEN_EXISTING = 2, 3
    NO_BUFFERING, WRITE_THROUGH = 0x20000000, 0x80000000
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _rw_args = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.ReadFile.argtypes = _rw_args
    k32.WriteFile.argtypes = _rw_args
    k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    k32.VirtualAlloc.restype = ctypes.c_void_p
    k32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k32.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                          ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]

    class RawFile:
        """CreateFile with FILE_FLAG_NO_BUFFERING | WRITE_THROUGH and an aligned buffer."""
        def __init__(self, path, mode, direct=True):
            self.direct = direct
            flags = 0x80 | ((NO_BUFFERING | WRITE_THROUGH) if direct else 0)
            if mode == "w":
                acc, disp = GENERIC_READ | GENERIC_WRITE, CREATE_ALWAYS
            elif mode == "rw":
                acc, disp = GENERIC_READ | GENERIC_WRITE, OPEN_EXISTING
            else:
                acc, disp = GENERIC_READ, OPEN_EXISTING
            h = k32.CreateFileW(path, acc, SHARE_RW, None, disp, flags, None)
            if not h or h == INVALID_HANDLE:
                raise ctypes.WinError(ctypes.get_last_error())
            self.h = h
            self.buf = k32.VirtualAlloc(None, CHUNK, 0x3000, 0x04)

        def _err(self):
            raise ctypes.WinError(ctypes.get_last_error())

        def write(self, data):
            n = len(data)
            ctypes.memmove(self.buf, data, n)
            done = wintypes.DWORD(0)
            if not k32.WriteFile(self.h, self.buf, n, ctypes.byref(done), None):
                self._err()
            if done.value != n:
                raise OSError(errno.ENOSPC, "short write")

        def read(self, n=CHUNK):
            done = wintypes.DWORD(0)
            if not k32.ReadFile(self.h, self.buf, n, ctypes.byref(done), None):
                self._err()
            return ctypes.string_at(self.buf, done.value)

        def seek(self, off):
            if not k32.SetFilePointerEx(self.h, off, None, 0):
                self._err()

        def pread(self, off, n):
            self.seek(off); return self.read(n)

        def pwrite(self, off, data):
            self.seek(off); self.write(data)

        def sync(self):
            k32.FlushFileBuffers(self.h)

        def close(self):
            if self.h:
                k32.CloseHandle(self.h); self.h = None
            if self.buf:
                k32.VirtualFree(self.buf, 0, 0x8000); self.buf = None
else:
    import fcntl

    class RawFile:
        """O_DIRECT with page-aligned mmap buffers; falls back to fsync + fadvise."""
        def __init__(self, path, mode, direct=True):
            if mode == "w":
                flags = os.O_RDWR | os.O_CREAT | os.O_TRUNC
            elif mode == "rw":
                flags = os.O_RDWR
            else:
                flags = os.O_RDONLY
            self.direct = False
            fd = None
            if direct and hasattr(os, "O_DIRECT"):
                try:
                    fd = os.open(path, flags | os.O_DIRECT, 0o644)
                    self.direct = True
                except OSError:
                    fd = None
            if fd is None:
                fd = os.open(path, flags, 0o644)
            self.fd = fd
            self.big = mmap.mmap(-1, CHUNK)
            self.small = mmap.mmap(-1, 4096)
            if not self.direct:
                self._drop_cache()

        def _drop_cache(self):
            try:
                os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_DONTNEED)
            except Exception:
                pass

        def _undirect(self):
            try:
                fl = fcntl.fcntl(self.fd, fcntl.F_GETFL)
                fcntl.fcntl(self.fd, fcntl.F_SETFL, fl & ~os.O_DIRECT)
            except Exception:
                pass
            self.direct = False

        def _buf(self, n):
            return self.big if n == CHUNK else self.small

        def write(self, data):
            n = len(data)
            if self.direct and n not in (CHUNK, 4096) and n % 512 == 0 and n < CHUNK:
                self.big.seek(0); self.big.write(data)
                mv = memoryview(self.big)
                try:
                    w = os.write(self.fd, mv[:n])
                finally:
                    mv.release()
                if w != n:
                    raise OSError(errno.ENOSPC, "short write")
                return
            if self.direct and n in (CHUNK, 4096):
                b = self._buf(n); b.seek(0); b.write(data)
                try:
                    w = os.write(self.fd, b)
                except OSError as e:
                    if e.errno != errno.EINVAL:
                        raise
                    self._undirect(); w = os.write(self.fd, data)
            else:
                w = os.write(self.fd, data)
            if w != n:
                raise OSError(errno.ENOSPC, "short write")

        def read(self, n=CHUNK):
            if self.direct and n not in (CHUNK, 4096) and n % 512 == 0 and n < CHUNK:
                mv = memoryview(self.big)
                try:
                    got = os.readv(self.fd, [mv[:n]])
                finally:
                    mv.release()
                return self.big[:got]
            if self.direct and n in (CHUNK, 4096):
                b = self._buf(n)
                try:
                    got = os.readv(self.fd, [b])
                    return b[:got]
                except OSError as e:
                    if e.errno != errno.EINVAL:
                        raise
                    self._undirect()
            return os.read(self.fd, n)

        def seek(self, off):
            os.lseek(self.fd, off, os.SEEK_SET)

        def pread(self, off, n):
            if self.direct and n == 4096:
                got = os.preadv(self.fd, [self.small], off)
                return self.small[:got]
            return os.pread(self.fd, n, off)

        def pwrite(self, off, data):
            if self.direct and len(data) == 4096:
                self.small.seek(0); self.small.write(data)
                os.pwritev(self.fd, [self.small], off)
            else:
                os.pwrite(self.fd, data, off)
                if not self.direct:
                    os.fsync(self.fd)

        def sync(self):
            try:
                os.fsync(self.fd)
            except OSError:
                pass

        def close(self):
            if self.fd is not None:
                if not self.direct:
                    self._drop_cache()
                os.close(self.fd); self.fd = None
            for b in (self.big, self.small):
                try:
                    b.close()
                except Exception:
                    pass

# --------------------------------------------------------------------------
# Drives & card info
# --------------------------------------------------------------------------
SD_MANUFACTURERS = {
    0x01: "Panasonic", 0x02: "Toshiba / Kioxia", 0x03: "SanDisk", 0x09: "ATP", 0x12: "Patriot",
    0x13: "Micron", 0x1B: "Samsung", 0x1D: "ADATA", 0x27: "Phison (various brands)", 0x28: "Lexar",
    0x31: "Silicon Power", 0x41: "Kingston", 0x6F: "STEC / budget OEM", 0x74: "Transcend",
    0x76: "Patriot", 0x82: "Sony", 0x9C: "Angelbird / Hoodman", 0x9F: "Kingston (some)",
    0xAD: "Longsys / Lexar",
}


def human(n, dec=1):
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or u == "TB":
            return f"{n:.{dec}f} {u}" if u != "B" else f"{int(n)} B"
        n /= 1000.0


def mount_point(path):
    path = os.path.abspath(path)
    while not os.path.ismount(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def list_drives():
    """Return list of (display, path). Removable drives first."""
    out = []
    if IS_WIN:
        mask = k32.GetLogicalDrives()
        sysdrive = os.environ.get("SystemDrive", "C:").upper()
        rem, fixed = [], []
        for i in range(26):
            if not mask & (1 << i):
                continue
            root = f"{chr(65 + i)}:\\"
            t = k32.GetDriveTypeW(root)
            if t not in (2, 3) or root[:2].upper() == sysdrive:
                continue
            try:
                tot = shutil.disk_usage(root).total
            except Exception:
                continue
            lab = win_volume_info(root).get("fs_label") or "No label"
            item = (f"{root}  {lab}  ({human(tot)})  {'removable' if t == 2 else 'fixed disk'}", root)
            (rem if t == 2 else fixed).append(item)
        out = rem + fixed
    else:
        seen = set()
        try:
            with open("/proc/mounts") as f:
                for line in f:
                    p = line.split()
                    if len(p) < 3:
                        continue
                    dev, mnt, fs = p[0], p[1].replace("\\040", " "), p[2]
                    if not dev.startswith("/dev/") or mnt in ("/", "/boot", "/boot/firmware", "/home"):
                        continue
                    if not (mnt.startswith("/media") or mnt.startswith("/run/media") or mnt.startswith("/mnt")):
                        continue
                    if mnt in seen:
                        continue
                    seen.add(mnt)
                    try:
                        tot = shutil.disk_usage(mnt).total
                    except Exception:
                        continue
                    out.append((f"{mnt}  ({os.path.basename(dev)}, {fs}, {human(tot)})", mnt))
        except Exception:
            pass
    return out


def win_volume_info(root):
    if not IS_WIN:
        return {}
    name = ctypes.create_unicode_buffer(261); fsn = ctypes.create_unicode_buffer(261)
    ser = wintypes.DWORD(); mcl = wintypes.DWORD(); flg = wintypes.DWORD()
    ok = k32.GetVolumeInformationW(root, name, 261, ctypes.byref(ser), ctypes.byref(mcl),
                                   ctypes.byref(flg), fsn, 261)
    if not ok:
        return {}
    return {"fs_label": name.value, "fs_type": fsn.value, "volume_serial": f"{ser.value:08X}"}


def is_system_disk(path):
    mp = mount_point(path)
    if IS_WIN:
        return mp[:2].upper() == os.environ.get("SystemDrive", "C:").upper()
    try:
        d = os.stat(mp).st_dev
        return d in (os.stat("/").st_dev, os.stat(HOME).st_dev) or mp in ("/", "/boot", "/boot/firmware")
    except Exception:
        return True


def card_info(path):
    """Best-effort info about the card behind a folder."""
    info = {"mount": mount_point(path)}
    try:
        du = shutil.disk_usage(path)
        info["fs_total"], info["fs_free"] = du.total, du.free
    except Exception:
        pass
    if IS_WIN:
        info.update(win_volume_info(info["mount"][:3]))
        return info
    try:
        dev = None
        with open("/proc/mounts") as f:
            for line in f:
                p = line.split()
                if len(p) >= 3 and p[1].replace("\\040", " ") == info["mount"]:
                    dev, info["fs_type"] = p[0], p[2]
        if dev:
            info["device"] = dev
            try:
                for u in os.listdir("/dev/disk/by-uuid"):
                    if os.path.realpath(os.path.join("/dev/disk/by-uuid", u)) == os.path.realpath(dev):
                        info["fs_uuid"] = u
            except Exception:
                pass
            try:
                for lab in os.listdir("/dev/disk/by-label"):
                    if os.path.realpath(os.path.join("/dev/disk/by-label", lab)) == os.path.realpath(dev):
                        info["fs_label"] = lab.replace("\\x20", " ")
            except Exception:
                pass
            base = os.path.basename(os.path.realpath(dev))
            disk = base.rsplit("p", 1)[0] if base.startswith("mmcblk") else base.rstrip("0123456789")
            sysd = f"/sys/block/{disk}/device"
            if base.startswith("mmcblk") and os.path.isdir(sysd):
                for k in ("cid", "name", "manfid", "oemid", "serial", "date", "hwrev", "fwrev", "type"):
                    try:
                        with open(os.path.join(sysd, k)) as fh:
                            info["sd_" + k] = fh.read().strip()
                    except Exception:
                        pass
                try:
                    mid = int(info.get("sd_manfid", "0"), 16)
                    info["manufacturer"] = SD_MANUFACTURERS.get(mid, f"Unknown (ID 0x{mid:02X})")
                except Exception:
                    pass
            else:
                vend = f"/sys/block/{disk}/device/vendor"
                model = f"/sys/block/{disk}/device/model"
                for k, pth in (("reader_vendor", vend), ("reader_model", model)):
                    try:
                        with open(pth) as fh:
                            info[k] = fh.read().strip()
                    except Exception:
                        pass
    except Exception:
        pass
    return info


def card_uid(info):
    """(source, id) - 'chip' = permanent CID serial, 'volume' = changes when reformatted."""
    if info.get("sd_cid"):
        return "chip", info["sd_cid"].lower()
    vs = info.get("volume_serial") or info.get("fs_uuid")
    if vs:
        return "volume", f"{vs}-{int(info.get('fs_total') or 0) // 10**8}"
    return "", ""


def card_type_for(gb):
    if not gb:
        return "SD"
    if gb <= 2.1:
        return "SD"
    if gb <= 32.5:
        return "SDHC"
    if gb <= 2050:
        return "SDXC"
    return "SDUC"

# --------------------------------------------------------------------------
# Ratings & verdict
# --------------------------------------------------------------------------
CLAIM_OPTIONS = ["Unknown", "Class 2", "Class 4", "Class 6", "Class 10", "U1", "U3",
                 "V6", "V10", "V30", "V60", "V90"]
CLAIM_MIN = {"Class 2": 2, "Class 4": 4, "Class 6": 6, "Class 10": 10, "U1": 10, "U3": 30,
             "V6": 6, "V10": 10, "V30": 30, "V60": 60, "V90": 90}
APP_OPTIONS = ["Unknown / none", "A1", "A2"]


def speed_rating(mbps):
    for lim, name in ((90, "V90"), (60, "V60"), (30, "U3 / V30"), (10, "Class 10 / U1 / V10"),
                      (6, "Class 6 / V6"), (4, "Class 4"), (2, "Class 2")):
        if mbps >= lim:
            return name
    return "Below Class 2"


def app_rating(r, w):
    if r is None or w is None:
        return "Not tested"
    if r >= 4000 and w >= 2000:
        return "A2"
    if r >= 1500 and w >= 500:
        return "A1"
    return "Below A1"


def judge(res, meta):
    """Returns (verdict, grade, score, notes[])"""
    notes = []
    labeled = meta.get("labeled_gb") or 0
    if res["bad_chunks"] > 0:
        if res.get("fake"):
            real = res.get("real_capacity", 0)
            v = f"FAKE CARD - real capacity about {human(real)}"
            notes.append("Data written past the real capacity was lost or wrapped around to the start "
                         "of the card. This is the classic counterfeit-capacity card.")
        else:
            v = "FAIL - data errors found"
            notes.append(f"{res['bad_chunks']} MiB came back wrong ({res['bit_errors']:,} flipped bits). "
                         "Do not trust this card with anything important.")
        return v, "F", 0, notes
    if res.get("stopped"):
        return "INCOMPLETE - test was stopped", "?", None, ["Test was stopped before it finished."]
    score = 100
    partial = res["verified_bytes"] < res["fs_free_start"] * 0.95
    if partial:
        notes.append(f"Quick test: only {human(res['verified_bytes'])} of {human(res['fs_free_start'])} "
                     "free space was checked, so a fake capacity card could still slip by.")
    if labeled:
        ratio = res["fs_total"] / (labeled * 1e9)
        if ratio < 0.88:
            score -= 40
            notes.append(f"Card shows only {human(res['fs_total'])} but the label says {labeled:g} GB.")
        elif not partial:
            notes.append(f"Full capacity verified: {human(res['verified_bytes'])} free space all good.")
    sus = res["write"]["sustained"]
    claim = meta.get("claimed_class") or "Unknown"
    if claim in CLAIM_MIN:
        need = CLAIM_MIN[claim]
        if sus < need:
            r = sus / need
            score -= 35 if r < 0.5 else 20 if r < 0.8 else 8
            notes.append(f"Sustained write {sus:.1f} MB/s is below what {claim} promises ({need} MB/s).")
        else:
            notes.append(f"Meets its {claim} claim ({sus:.1f} MB/s sustained, needs {need}).")
    capp = meta.get("claimed_app") or ""
    if capp in ("A1", "A2") and res.get("iops"):
        got = res["iops"]["rating"]
        order = {"Below A1": 0, "A1": 1, "A2": 2}
        if order.get(got, 0) < order[capp]:
            score -= 10
            notes.append(f"Random 4K speed rates {got}, label says {capp} "
                         "(A2 needs a reader that supports command queuing).")
    score = max(score, 0)
    grade = "A" if score >= 90 else "B" if score >= 80 else "C" if score >= 65 else "D" if score >= 50 else "F"
    v = "PASS (quick test)" if partial else "PASS - every bit verified"
    return v, grade, score, notes

# --------------------------------------------------------------------------
# Test engine (background thread)
# --------------------------------------------------------------------------
class TestEngine(threading.Thread):
    def __init__(self, target, opts, q):
        super().__init__(daemon=True)
        self.target, self.opts, self.q = target, opts, q
        self.stop_ev = threading.Event()

    def emit(self, **kw):
        self.q.put(kw)

    def stop(self):
        self.stop_ev.set()

    def run(self):
        try:
            res = self._run()
            self.emit(type="done", result=res)
        except Exception as e:
            self.emit(type="error", msg=str(e), tb=traceback.format_exc())

    # ----------------------------------------------------------------------
    def _run(self):
        t0 = time.time()
        work = os.path.join(self.target, TEST_DIR)
        os.makedirs(work, exist_ok=True)
        for f in os.listdir(work):
            if f.startswith("SDT_"):
                try:
                    os.remove(os.path.join(work, f))
                except OSError:
                    pass
        du = shutil.disk_usage(self.target)
        plan = du.free - RESERVE
        if self.opts.get("limit_bytes"):
            plan = min(plan, self.opts["limit_bytes"])
        plan = (plan // CHUNK) * CHUNK
        if plan < 16 * MiB:
            raise RuntimeError("Not enough free space on the card to test (need at least 16 MB free).")
        passes = max(1, int(self.opts.get("passes", 1)))
        do_iops = self.opts.get("iops", True)
        self.overall_total = plan * 2 * passes
        self.overall_done = 0
        self.emit(type="plan", plan=plan, fs_total=du.total, fs_free=du.free, passes=passes)

        res = {"fs_total": du.total, "fs_free_start": du.free, "planned": plan, "passes_planned": passes,
               "passes_done": 0, "bad_chunks": 0, "bit_errors": 0, "alias": 0, "stale": 0, "blank": 0,
               "unreadable": 0, "corrupt": 0, "first_bad": None, "bad_ranges": [], "verified_bytes": 0,
               "stopped": False, "direct_io": True, "fake": False, "pass_stats": []}
        w_win, r_win = [], []
        w_bytes = w_time = r_bytes = r_time = 0.0
        w_samples = r_samples = []
        for p in range(passes):
            session = random.getrandbits(40) | 1
            label = f"pass {p + 1}/{passes}"
            self.emit(type="pass", n=p + 1, passes=passes)
            files, wb, wt, wwin, wsam, direct = self._write(work, session, plan, label)
            if not direct:
                res["direct_io"] = False
            w_bytes += wb; w_time += wt; w_win += wwin
            if self.stop_ev.is_set():
                res["stopped"] = True
                break
            rb, rt, rwin, rsam, vres = self._verify(files, session, wb // CHUNK, label)
            r_bytes += rb; r_time += rt; r_win += rwin
            if p == 0:
                w_samples, r_samples = wsam, rsam
            for k in ("bad_chunks", "bit_errors", "alias", "stale", "blank", "unreadable", "corrupt"):
                res[k] += vres[k]
            res["bad_ranges"] += vres["bad_ranges"]
            if vres["first_bad"] is not None and (res["first_bad"] is None or vres["first_bad"] < res["first_bad"]):
                res["first_bad"] = vres["first_bad"]
            res["verified_bytes"] = vres["good"] * CHUNK if p == 0 else min(res["verified_bytes"], vres["good"] * CHUNK)
            res["written_bytes"] = wb
            res["pass_stats"].append({"pass": p + 1, "write_avg": wb / wt / 1e6 if wt else 0,
                                      "read_avg": rb / rt / 1e6 if rt else 0, "bad": vres["bad_chunks"]})
            if self.stop_ev.is_set():
                res["stopped"] = True
                break
            res["passes_done"] = p + 1
            if vres["bad_chunks"]:
                # fake-capacity detection: everything from first bad to the end is bad
                total = wb // CHUNK
                fb = vres["first_bad"] // CHUNK
                if vres["alias"] > 0 or (fb > 0 and vres["bad_chunks"] >= (total - fb) * 0.98 and total - fb > 8):
                    res["fake"] = True
                    res["real_capacity"] = du.total - du.free + vres["first_bad"]
                break
            if p < passes - 1 and not (do_iops and p == passes - 1):
                self._cleanup(files, keep_first=False)

        def stats(wins, b, t):
            sp = sorted(s for s in wins if s > 0)
            if not sp:
                return {"avg": 0, "min": 0, "max": 0, "sustained": 0}
            avg = b / t / 1e6 if t else 0
            return {"avg": avg, "min": min(sp[0], avg), "max": sp[-1],
                    "sustained": sp[max(0, int(len(sp) * 0.05) - 1)] if len(sp) > 20 else sp[0]}
        res["write"] = stats(w_win, w_bytes, w_time)
        res["read"] = stats(r_win, r_bytes, r_time)
        res["write_samples"], res["read_samples"] = w_samples, r_samples

        res["iops"] = None
        if do_iops and not self.stop_ev.is_set():
            first = os.path.join(work, "SDT_0001.bin")
            if os.path.exists(first):
                res["iops"] = self._iops(first)
        res["duration"] = time.time() - t0
        res["mode"] = "quick" if self.opts.get("limit_bytes") else "full"
        res["coverage"] = round(res.get("written_bytes", 0) / max(1, du.free), 4)
        res["full_test"] = bool(res["mode"] == "full" and not res["stopped"] and res["passes_done"] >= 1
                                and res["coverage"] >= 0.95)
        res["test_id"] = uuid.uuid4().hex
        if self.opts.get("cleanup", True):
            shutil.rmtree(work, ignore_errors=True)
        return res

    def _cleanup(self, files, keep_first=False):
        for f in files[1 if keep_first else 0:]:
            try:
                os.remove(f)
            except OSError:
                pass

    def _progress(self, phase, kind, pos, plan, speed, errors=0):
        done = self.overall_done
        self.emit(type="progress", phase=phase, kind=kind, pos=pos, plan=plan, speed=speed,
                  done=done, total=self.overall_total, errors=errors)

    # ----------------------------------------------------------------------
    def _write(self, work, session, plan, label):
        total = plan // CHUNK
        idx = 0
        files, wins, samples = [], [], []
        io_time = 0.0
        win_b, win_t, win_wall = 0, 0.0, time.perf_counter()
        direct = True
        full = False
        while idx < total and not self.stop_ev.is_set() and not full:
            fname = os.path.join(work, f"SDT_{len(files) + 1:04d}.bin")
            try:
                f = RawFile(fname, "w")
            except OSError as e:
                if is_disk_full(e):
                    break
                raise
            files.append(fname)
            direct = direct and f.direct
            n = min(FILE_CHUNKS, total - idx)
            try:
                for _ in range(n):
                    if self.stop_ev.is_set():
                        break
                    data = chunk_data(session, idx)
                    t = time.perf_counter()
                    f.write(data)
                    dt = time.perf_counter() - t
                    io_time += dt; win_t += dt; win_b += CHUNK
                    idx += 1
                    self.overall_done += CHUNK
                    now = time.perf_counter()
                    if now - win_wall >= 0.5 and win_t > 0:
                        sp = win_b / win_t / 1e6
                        wins.append(sp); samples.append((idx * CHUNK, round(sp, 2)))
                        self._progress(f"Writing ({label})", "w", idx * CHUNK, plan, sp)
                        win_b, win_t, win_wall = 0, 0.0, now
            except OSError as e:
                if not is_disk_full(e):
                    raise
                full = True
            finally:
                t = time.perf_counter()
                f.sync()
                f.close()
                io_time += time.perf_counter() - t
        if not direct:
            # make sure nothing is still sitting in RAM before we read it back
            try:
                os.sync()
            except Exception:
                pass
        self.overall_done += (total - idx) * CHUNK  # skipped part (disk filled early)
        return files, idx * CHUNK, io_time, wins, samples, direct

    def _verify(self, files, session, total, label):
        v = {"bad_chunks": 0, "bit_errors": 0, "alias": 0, "stale": 0, "blank": 0, "unreadable": 0, "corrupt": 0,
             "first_bad": None, "bad_ranges": [], "good": 0}
        idx = 0
        wins, samples = [], []
        io_time = 0.0
        win_b, win_t, win_wall = 0, 0.0, time.perf_counter()
        plan = total * CHUNK
        cur = None  # current bad range [start, end, kind]

        def mark(i, kind, bits):
            nonlocal cur
            v["bad_chunks"] += 1
            v["bit_errors"] += bits
            v[kind] += 1
            if v["first_bad"] is None:
                v["first_bad"] = i * CHUNK
            if cur and cur[2] == kind and cur[1] == i:
                cur[1] = i + 1
            else:
                if cur and len(v["bad_ranges"]) < 300:
                    v["bad_ranges"].append(list(cur))
                cur = [i, i + 1, kind]
            if v["bad_chunks"] <= 2000 or v["bad_chunks"] % 64 == 0:
                self.emit(type="bad", pos=i * CHUNK, kind=kind)

        for fname in files:
            if idx >= total or self.stop_ev.is_set():
                break
            n = min(FILE_CHUNKS, total - idx)
            try:
                f = RawFile(fname, "r")
            except OSError:
                for k in range(n):
                    mark(idx + k, "unreadable", CHUNK * 8)
                idx += n
                continue
            try:
                for k in range(n):
                    if self.stop_ev.is_set():
                        break
                    t = time.perf_counter()
                    try:
                        data = f.read(CHUNK)
                    except OSError:
                        data = None
                    dt = time.perf_counter() - t
                    io_time += dt; win_t += dt; win_b += CHUNK
                    exp = chunk_data(session, idx)
                    if data is None:
                        mark(idx, "unreadable", CHUNK * 8)
                        try:
                            f.seek((k + 1) * CHUNK)
                        except OSError:
                            pass
                    elif data == exp:
                        v["good"] += 1
                    else:
                        data = bytes(data)
                        bits = bit_errors(data, exp)
                        kind = "bit_errors_only"
                        if len(data) >= HDR.size:
                            m, s, j = HDR.unpack_from(data)
                            if m == MAGIC and s == session and j != idx:
                                kind = "alias"
                            elif m == MAGIC and s != session:
                                kind = "stale"
                        if kind == "bit_errors_only":
                            kind = "blank" if data in (ZERO_CHUNK, FF_CHUNK) else "corrupt"
                        mark(idx, kind, bits)
                    idx += 1
                    self.overall_done += CHUNK
                    now = time.perf_counter()
                    if now - win_wall >= 0.5 and win_t > 0:
                        sp = win_b / win_t / 1e6
                        wins.append(sp); samples.append((idx * CHUNK, round(sp, 2)))
                        self._progress(f"Verifying ({label})", "r", idx * CHUNK, plan, sp, v["bad_chunks"])
                        win_b, win_t, win_wall = 0, 0.0, now
            finally:
                f.close()
        if cur and len(v["bad_ranges"]) < 300:
            v["bad_ranges"].append(list(cur))
        return idx * CHUNK, io_time, wins, samples, v

    def _iops(self, path, seconds=6.0):
        size = os.path.getsize(path)
        region = min(size, 256 * MiB) // 4096
        if region < 4096:
            return None
        out = {}
        f = RawFile(path, "rw")
        try:
            rnd = random.Random(7)
            buf = os.urandom(4096)
            for mode in ("read", "write"):
                self.emit(type="progress", phase=f"4K random {mode} test (A1/A2)", kind="i", pos=0, plan=1,
                          speed=0, done=self.overall_done, total=self.overall_total, errors=0)
                n = 0
                end = time.perf_counter() + seconds
                while time.perf_counter() < end and not self.stop_ev.is_set():
                    off = rnd.randrange(region) * 4096
                    if mode == "read":
                        f.pread(off, 4096)
                    else:
                        f.pwrite(off, buf)
                    n += 1
                out[mode] = n / seconds
            f.sync()
            out["direct"] = f.direct
        finally:
            f.close()
        out["rating"] = app_rating(out.get("read"), out.get("write"))
        return out

# --------------------------------------------------------------------------
# Card picture (generated)
# --------------------------------------------------------------------------
def _font(size, bold=True):
    names = (["DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "arialbd.ttf", "C:/Windows/Fonts/arialbd.ttf", "seguisb.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"] if bold else
             ["DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf",
              "C:/Windows/Fonts/arial.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"])
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _hex(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def _shade(rgb, f):
    return tuple(max(0, min(255, int(v * f))) for v in rgb)


def make_card_art(meta, verdict=None, grade=None, out=None, scale=1.0):
    """Draws an SD card picture from what the user typed. Returns PIL image."""
    if not HAVE_PIL:
        return None
    S = 2  # supersample for smooth edges
    W, H = 520, 700
    img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = lambda *v: [int(x * S) for x in v]
    body = _hex(meta.get("color") or "#1f2a44")
    lum = 0.299 * body[0] + 0.587 * body[1] + 0.114 * body[2]
    ink = (25, 25, 30) if lum > 150 else (245, 245, 250)
    # shadow
    d.polygon(s(52, 52, 392, 52, 492, 152, 492, 672, 52, 672), fill=(0, 0, 0, 90))
    # body with chamfered corner
    pts = s(40, 40, 380, 40, 480, 140, 480, 660, 40, 660)
    d.polygon(pts, fill=body + (255,), outline=_shade(body, 0.6) + (255,))
    d.line(pts + pts[:2], fill=_shade(body, 0.55) + (255,), width=4 * S)
    # gold contacts
    for i in range(9):
        x = 62 + i * 36
        if x + 22 > 380 - 10 and i > 6:
            continue
        d.rounded_rectangle(s(x, 58, x + 24, 128), radius=4 * S, fill=(214, 172, 70, 255),
                            outline=(160, 120, 40, 255))
    # write-protect slider
    d.rectangle(s(30, 200, 42, 280), fill=_shade(body, 0.7) + (255,))
    d.rounded_rectangle(s(26, 210, 44, 240), radius=3 * S, fill=(230, 230, 230, 255))
    # label panel
    panel = _shade(body, 1.25) if lum < 150 else _shade(body, 0.92)
    d.rounded_rectangle(s(62, 160, 458, 560), radius=18 * S, fill=panel + (255,))
    brand = (meta.get("brand") or "Unknown brand").strip()[:16]
    fb = _font(48 * S)
    tw = d.textlength(brand, font=fb)
    if tw > 370 * S:
        fb = _font(int(48 * S * 370 * S / tw)); tw = d.textlength(brand, font=fb)
    d.text(((W * S - tw) / 2 + 0 * S, 185 * S), brand, font=fb, fill=ink)
    model = (meta.get("model") or "").strip()[:28]
    if model:
        fm = _font(22 * S, bold=False); tw = d.textlength(model, font=fm)
        d.text(((W * S - tw) / 2, 245 * S), model, font=fm, fill=ink)
    gb = meta.get("labeled_gb") or 0
    cap = (f"{gb / 1000:g}TB" if gb >= 1000 else f"{gb:g}GB") if gb else "?? GB"
    fc = _font(110 * S)
    tw = d.textlength(cap, font=fc)
    if tw > 380 * S:
        fc = _font(int(110 * S * 380 * S / tw)); tw = d.textlength(cap, font=fc)
    d.text(((W * S - tw) / 2, 285 * S), cap, font=fc, fill=ink)
    ctype = card_type_for(gb)
    ft = _font(34 * S)
    tw = d.textlength(ctype, font=ft)
    d.text(((W * S - tw) / 2, 415 * S), ctype, font=ft, fill=ink)
    # badges
    badges = []
    cl = meta.get("claimed_class") or ""
    if cl.startswith("Class"):
        badges.append(("C" + cl.split()[1], "circle"))
    elif cl.startswith("U"):
        badges.append((cl, "u"))
    elif cl.startswith("V"):
        badges.append((cl, "box"))
    if meta.get("claimed_app") in ("A1", "A2"):
        badges.append((meta["claimed_app"], "box"))
    if badges:
        fbad = _font(30 * S)
        total_w = sum(d.textlength(t, font=fbad) + 34 * S for t, _ in badges) + 20 * S * (len(badges) - 1)
        x = (W * S - total_w) / 2
        y = 475 * S
        for t, shape in badges:
            w = d.textlength(t, font=fbad) + 34 * S
            if shape == "circle":
                d.ellipse([x, y, x + w, y + 60 * S], outline=ink, width=4 * S)
            elif shape == "u":
                d.line([x + 4 * S, y, x + 4 * S, y + 44 * S], fill=ink, width=5 * S)
                d.line([x + w - 4 * S, y, x + w - 4 * S, y + 44 * S], fill=ink, width=5 * S)
                d.arc([x + 4 * S, y + 20 * S, x + w - 4 * S, y + 64 * S], 0, 180, fill=ink, width=5 * S)
            else:
                d.rounded_rectangle([x, y, x + w, y + 60 * S], radius=8 * S, outline=ink, width=4 * S)
            d.text((x + 17 * S, y + 12 * S), t, font=fbad, fill=ink)
            x += w + 20 * S
    # verdict ribbon
    if verdict:
        bad = grade == "F"
        col = (200, 40, 40) if bad else (40, 150, 80) if grade in ("A", "B") else (210, 140, 30) if grade != "?" else (110, 110, 120)
        d.rounded_rectangle(s(52, 580, 468, 640), radius=12 * S, fill=col + (255,))
        word = verdict.split(" - ")[0].split(" (")[0]
        txt = f"{word}  ·  Grade {grade}" if grade and grade != "?" else word
        fv = _font(32 * S)
        tw = d.textlength(txt, font=fv)
        if tw > 400 * S:
            fv = _font(int(32 * S * 400 * S / tw)); tw = d.textlength(txt, font=fv)
        d.text(((W * S - tw) / 2, 591 * S), txt, font=fv, fill=(255, 255, 255))
    else:
        nick = (meta.get("nickname") or "").strip()[:30]
        if nick:
            fn = _font(24 * S, bold=False); tw = d.textlength(nick, font=fn)
            d.text(((W * S - tw) / 2, 596 * S), nick, font=fn, fill=ink)
    img = img.resize((int(W * scale), int(H * scale)), Image.LANCZOS)
    if out:
        img.save(out)
    return img

# --------------------------------------------------------------------------
# Catalog database
# --------------------------------------------------------------------------
COLUMNS = [
    ("tested_at", "TEXT"), ("nickname", "TEXT"), ("brand", "TEXT"), ("model", "TEXT"),
    ("labeled_gb", "REAL"), ("claimed_class", "TEXT"), ("claimed_app", "TEXT"), ("color", "TEXT"),
    ("card_type", "TEXT"), ("cid", "TEXT"), ("manufacturer", "TEXT"), ("fs_label", "TEXT"),
    ("fs_type", "TEXT"), ("fs_total", "INTEGER"), ("tested_bytes", "INTEGER"), ("verified_bytes", "INTEGER"),
    ("bad_mib", "INTEGER"), ("bit_errors", "INTEGER"), ("real_capacity", "INTEGER"),
    ("write_avg", "REAL"), ("write_min", "REAL"), ("write_sustained", "REAL"), ("write_max", "REAL"),
    ("read_avg", "REAL"), ("read_min", "REAL"), ("read_max", "REAL"),
    ("iops_read", "REAL"), ("iops_write", "REAL"), ("speed_rating", "TEXT"), ("app_rating", "TEXT"),
    ("passes", "INTEGER"), ("duration", "REAL"), ("verdict", "TEXT"), ("grade", "TEXT"), ("score", "INTEGER"),
    ("notes", "TEXT"), ("photo_path", "TEXT"), ("art_path", "TEXT"), ("report_path", "TEXT"),
    ("result_json", "TEXT"), ("host", "TEXT"), ("bought_at", "TEXT"), ("price", "TEXT"),
    ("card_info_json", "TEXT"), ("test_id", "TEXT"), ("full_test", "INTEGER"), ("shared", "TEXT"),
    ("card_uid", "TEXT"), ("uid_source", "TEXT"), ("photos_json", "TEXT"),
]


class Catalog:
    def __init__(self, path=DB_PATH):
        for dpath in (CATALOG_DIR, PHOTO_DIR, REPORT_DIR):
            os.makedirs(dpath, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        cols = ", ".join(f"{n} {t}" for n, t in COLUMNS)
        self.db.execute(f"CREATE TABLE IF NOT EXISTS tests (id INTEGER PRIMARY KEY AUTOINCREMENT, {cols})")
        have = {r[1] for r in self.db.execute("PRAGMA table_info(tests)")}
        for n, t in COLUMNS:
            if n not in have:
                self.db.execute(f"ALTER TABLE tests ADD COLUMN {n} {t}")
        self.db.commit()

    def add(self, row):
        keys = [k for k, _ in COLUMNS if k in row]
        cur = self.db.execute(f"INSERT INTO tests ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                              [row[k] for k in keys])
        self.db.commit()
        return cur.lastrowid

    def update(self, rid, **kw):
        sets = ", ".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE tests SET {sets} WHERE id=?", list(kw.values()) + [rid])
        self.db.commit()

    def last_for_uid(self, uid):
        return self.db.execute("SELECT * FROM tests WHERE card_uid=? ORDER BY id DESC LIMIT 1", (uid,)).fetchone() if uid else None

    def all(self, search=""):
        if search:
            like = f"%{search}%"
            return self.db.execute("SELECT * FROM tests WHERE nickname LIKE ? OR brand LIKE ? OR model LIKE ? "
                                   "OR verdict LIKE ? OR notes LIKE ? ORDER BY id DESC",
                                   (like,) * 5).fetchall()
        return self.db.execute("SELECT * FROM tests ORDER BY id DESC").fetchall()

    def get(self, rid):
        return self.db.execute("SELECT * FROM tests WHERE id=?", (rid,)).fetchone()

    def history(self, nickname, cid, uid=""):
        if uid:
            return self.db.execute("SELECT * FROM tests WHERE card_uid=? OR (nickname=? AND nickname!='') ORDER BY id",
                                   (uid, nickname)).fetchall()
        if cid:
            return self.db.execute("SELECT * FROM tests WHERE cid=? OR (nickname=? AND nickname!='') ORDER BY id",
                                   (cid, nickname)).fetchall()
        return self.db.execute("SELECT * FROM tests WHERE nickname=? AND nickname!='' ORDER BY id",
                               (nickname,)).fetchall()

    def delete(self, rid):
        r = self.get(rid)
        if r:
            for p in [r["photo_path"], r["art_path"], r["report_path"]] + row_photos(r):
                if p and os.path.exists(p) and os.path.dirname(os.path.abspath(p)).startswith(os.path.abspath(CATALOG_DIR)):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        self.db.execute("DELETE FROM tests WHERE id=?", (rid,))
        self.db.commit()

    def export_csv(self, path):
        rows = self.all()
        keys = ["id"] + [k for k, _ in COLUMNS if k not in ("result_json",)]
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(keys)
            for r in rows:
                w.writerow([r[k] for k in keys])

# --------------------------------------------------------------------------
# HTML report
# --------------------------------------------------------------------------
def svg_chart(ws, rs, total, bad=None, w=820, h=280):
    pad_l, pad_b, pad_t, pad_r = 52, 34, 16, 16
    allv = [v for _, v in ws] + [v for _, v in rs]
    top = max(allv) if allv else 10
    top = max(10, math.ceil(top / 10) * 10)
    total = max(total, 1)
    X = lambda p: pad_l + (w - pad_l - pad_r) * p / total
    Y = lambda v: pad_t + (h - pad_t - pad_b) * (1 - v / top)
    out = [f'<svg viewBox="0 0 {w} {h}" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:auto">',
           f'<rect x="0" y="0" width="{w}" height="{h}" fill="#10151f" rx="8"/>']
    for i in range(6):
        v = top * i / 5; y = Y(v)
        out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#263042"/>')
        out.append(f'<text x="{pad_l - 6}" y="{y + 4:.1f}" fill="#8b97ab" font-size="11" text-anchor="end">{v:.0f}</text>')
    for i in range(6):
        p = total * i / 5; x = X(p)
        out.append(f'<text x="{x:.1f}" y="{h - 12}" fill="#8b97ab" font-size="11" text-anchor="middle">{human(p, 0)}</text>')
    for (a, b, kind) in (bad or [])[:300]:
        x1, x2 = X(a * CHUNK), X(b * CHUNK)
        out.append(f'<rect x="{x1:.1f}" y="{pad_t}" width="{max(1.5, x2 - x1):.1f}" height="{h - pad_t - pad_b}" fill="#e0454566"/>')
    for pts, col in ((ws, "#4ea1ff"), (rs, "#3ccf7a")):
        if len(pts) > 1:
            step = max(1, len(pts) // 800)
            d = " ".join(f"{X(p):.1f},{Y(v):.1f}" for p, v in pts[::step])
            out.append(f'<polyline points="{d}" fill="none" stroke="{col}" stroke-width="2"/>')
    out.append(f'<text x="{pad_l + 8}" y="{pad_t + 14}" fill="#4ea1ff" font-size="12">● write</text>')
    out.append(f'<text x="{pad_l + 70}" y="{pad_t + 14}" fill="#3ccf7a" font-size="12">● read</text>')
    out.append(f'<text x="14" y="{h / 2}" fill="#8b97ab" font-size="11" transform="rotate(-90 14 {h / 2})" text-anchor="middle">MB/s</text>')
    out.append("</svg>")
    return "".join(out)


def img_b64(path):
    if not path or not os.path.exists(path):
        return ""
    ext = os.path.splitext(path)[1].lower().strip(".")
    mime = "jpeg" if ext in ("jpg", "jpeg") else ext or "png"
    with open(path, "rb") as f:
        return f"data:image/{mime};base64," + base64.b64encode(f.read()).decode()


def build_report(row, res, meta, info, notes, history, path):
    e = html.escape
    grade = row["grade"]
    col = "#d84040" if grade == "F" else "#2f9e5c" if grade in ("A", "B") else "#d98c1e" if grade != "?" else "#707080"
    def tr(k, v):
        return f"<tr><th>{e(k)}</th><td>{v}</td></tr>"
    try:
        pics = json.loads(row.get("photos_json") or "[]")
    except Exception:
        pics = []
    pics = (pics or [row.get("photo_path")]) + [row.get("art_path")]
    imgs = "".join(f'<img src="{img_b64(p)}" alt="card">' for p in pics if p and os.path.exists(p))
    card_rows = [tr("Nickname", e(meta.get("nickname") or "-")), tr("Brand / model", e(f"{meta.get('brand') or '-'} {meta.get('model') or ''}")),
                 tr("Label capacity", f"{meta.get('labeled_gb') or '?'} GB ({card_type_for(meta.get('labeled_gb'))})"),
                 tr("Label speed", e(f"{meta.get('claimed_class')}  {meta.get('claimed_app') or ''}")),
                 tr("Shows as", f"{human(res['fs_total'])} total, {human(res['fs_free_start'])} free"),
                 tr("File system", e(f"{info.get('fs_type', '?')}  label '{info.get('fs_label', '')}'"))]
    if info.get("sd_cid"):
        card_rows += [tr("Maker (from CID)", e(info.get("manufacturer", "?"))), tr("Product name", e(info.get("sd_name", ""))),
                      tr("Serial", e(info.get("sd_serial", ""))), tr("Made", e(info.get("sd_date", ""))),
                      tr("CID", f"<code>{e(info['sd_cid'])}</code>")]
    if info.get("volume_serial"):
        card_rows.append(tr("Volume serial", e(info["volume_serial"])))
    if info.get("reader_model"):
        card_rows.append(tr("Card reader", e(f"{info.get('reader_vendor', '')} {info['reader_model']}")))
    if meta.get("notes"):
        card_rows.append(tr("Notes", e(meta["notes"])))
    W, R = res["write"], res["read"]
    iops = res.get("iops")
    rr = [tr("Verdict", f"<b style='color:{col}'>{e(row['verdict'])}</b>"),
          tr("Grade / score", f"{grade} / {row['score'] if row['score'] is not None else '-'}"),
          tr("Data written", human(res.get("written_bytes", 0))),
          tr("Verified good", human(res["verified_bytes"])),
          tr("Bad data", f"{res['bad_chunks']} MiB  ({res['bit_errors']:,} bit errors)"),
          tr("Error types", f"wrapped/aliased {res['alias']}, lost (old data) {res['stale']}, blank {res['blank']}, "
                            f"unreadable {res['unreadable']}, corrupted {res.get('corrupt', 0)}"),
          tr("Write speed", f"avg <b>{W['avg']:.1f}</b> MB/s · sustained {W['sustained']:.1f} · min {W['min']:.1f} · max {W['max']:.1f}"),
          tr("Read speed", f"avg <b>{R['avg']:.1f}</b> MB/s · min {R['min']:.1f} · max {R['max']:.1f}"),
          tr("Measured speed class", e(row["speed_rating"])),
          tr("4K random (A1/A2)", (f"read {iops['read']:.0f} IOPS · write {iops['write']:.0f} IOPS → <b>{e(iops['rating'])}</b>"
                                   + ("" if iops.get("direct") else " <i>(cache not bypassed, numbers too high)</i>")) if iops else "Not tested"),
          tr("Passes", f"{res['passes_done']} of {res['passes_planned']}"),
          tr("Test time", str(datetime.timedelta(seconds=int(res.get("duration", 0))))),
          tr("Tested on", e(row.get("host", "")))]
    if res.get("fake"):
        rr.insert(2, tr("Real capacity", f"<b>about {human(res['real_capacity'])}</b>"))
    if len(res.get("pass_stats", [])) > 1:
        rr.append(tr("Per pass", "<br>".join(f"Pass {p['pass']}: write {p['write_avg']:.1f}, read {p['read_avg']:.1f} MB/s, bad {p['bad']} MiB"
                                              for p in res["pass_stats"])))
    bad_html = ""
    if res["bad_ranges"]:
        lines = "".join(f"<tr><td>{human(a * CHUNK)} – {human(b * CHUNK)}</td><td>{b - a} MiB</td><td>{e(k)}</td></tr>"
                        for a, b, k in res["bad_ranges"][:100])
        bad_html = f"<h2>Bad areas</h2><table class='list'><tr><th>Where</th><th>Size</th><th>Type</th></tr>{lines}</table>"
    hist_html = ""
    if history and len(history) > 1:
        lines = "".join(f"<tr><td>{e(h['tested_at'] or '')}</td><td>{e(h['verdict'] or '')}</td><td>{e(h['grade'] or '')}</td>"
                        f"<td>{(h['write_avg'] or 0):.1f}</td><td>{(h['read_avg'] or 0):.1f}</td></tr>" for h in history)
        hist_html = (f"<h2>This card's history</h2><table class='list'><tr><th>Date</th><th>Verdict</th><th>Grade</th>"
                     f"<th>Write MB/s</th><th>Read MB/s</th></tr>{lines}</table>")
    note_html = "".join(f"<li>{e(n)}</li>" for n in notes)
    doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{APP} report – {e(meta.get('nickname') or meta.get('brand') or 'SD card')}</title>
<style>
body{{background:#0b0f17;color:#e4e9f2;font-family:Segoe UI,DejaVu Sans,Arial,sans-serif;margin:0;padding:28px}}
.wrap{{max-width:980px;margin:auto}} h1{{margin:0 0 4px}} h2{{margin-top:30px;color:#9fb3d1;font-size:18px}}
.badge{{display:inline-block;padding:8px 16px;border-radius:10px;background:{col};font-weight:700;font-size:20px;margin:10px 0}}
.top{{display:flex;gap:24px;flex-wrap:wrap;align-items:flex-start}} .imgs img{{height:260px;border-radius:12px;margin-right:10px;background:#151b27}}
table{{border-collapse:collapse;width:100%}} th{{text-align:left;color:#8b97ab;font-weight:600;width:200px;vertical-align:top}}
th,td{{padding:6px 8px;border-bottom:1px solid #1d2533}} .list th{{width:auto}} code{{font-size:12px;color:#a9c2ff}}
.card{{background:#121826;border-radius:14px;padding:18px;flex:1;min-width:300px}} ul{{margin:6px 0 0 18px}}
.small{{color:#7d889b;font-size:12px;margin-top:30px;line-height:1.5}}
</style></head><body><div class="wrap">
<h1>{e(meta.get('nickname') or meta.get('brand') or 'SD card')}</h1><div style="color:#8b97ab">{e(row['tested_at'])} · {APP} {VERSION}</div>
<div class="badge">{e(row['verdict'])} · Grade {e(grade)}</div><ul>{note_html}</ul>
<div class="top" style="margin-top:16px"><div class="imgs">{imgs}</div><div class="card"><table>{''.join(card_rows)}</table></div></div>
<h2>Results</h2><div class="card"><table>{''.join(rr)}</table></div>
<h2>Speed across the card (pass 1)</h2>{svg_chart(res.get('write_samples', []), res.get('read_samples', []), res.get('written_bytes', 0), res['bad_ranges'])}
{bad_html}{hist_html}
<div class="small">How it works: the card's free space is filled with 1&nbsp;MiB blocks of unique pseudo-random data. Each block carries its own address,
so a card that wraps around (fake capacity) is caught. Every byte is then read back and compared bit by bit. Speeds are measured with the
operating system cache bypassed. "Sustained" is the 5th-percentile write speed, used for the speed-class check. A2 needs a reader with command
queuing, so most USB readers can only show A1-level results. Your own files on the card are never touched.</div>
</div></body></html>"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)

# --------------------------------------------------------------------------
# Scan: figure out as much as possible about a card
# --------------------------------------------------------------------------
STD_SIZES = (1, 2, 4, 8, 16, 32, 64, 128, 200, 256, 400, 512, 1000, 1500, 2000)
LABEL_BRANDS = [
    ("SanDisk", ("sandisk", "san disk")), ("Samsung", ("samsung",)), ("Lexar", ("lexar",)), ("Kingston", ("kingston",)),
    ("PNY", ("pny",)), ("Transcend", ("transcend",)), ("Sony", ("sony",)), ("Kioxia", ("kioxia",)), ("Toshiba", ("toshiba",)),
    ("Silicon Power", ("silicon power", "silicon-power", "siliconpower")), ("Patriot", ("patriot",)), ("Gigastone", ("gigastone",)),
    ("Integral", ("integral",)), ("Verbatim", ("verbatim",)), ("Netac", ("netac",)), ("TeamGroup", ("teamgroup", "team group")),
    ("ADATA", ("adata",)), ("Delkin", ("delkin",)), ("ProGrade", ("prograde",)), ("Angelbird", ("angelbird",)),
    ("Western Digital", ("western digital", "wd purple")), ("Nextorage", ("nextorage",)), ("OWC", ("owc",)), ("Kodak", ("kodak",)),
    ("Lenovo", ("lenovo",)), ("Xiaomi", ("xiaomi",)), ("Amazon Basics", ("amazon basics", "amazonbasics")),
    ("Micro Center", ("micro center", "microcenter")), ("Inland", ("inland",)), ("Strontium", ("strontium",)),
    ("Emtec", ("emtec",)), ("Hiksemi", ("hiksemi",)), ("Hikvision", ("hikvision",)), ("Panasonic", ("panasonic",)),
    ("Sabrent", ("sabrent",)), ("Vansuny", ("vansuny",)), ("Gigabyte", ("gigabyte",)),
]
LABEL_MODELS = ["Extreme PRO", "Extreme Plus", "Extreme", "Ultra Plus", "Ultra", "High Endurance", "Max Endurance",
                "PRO Endurance", "PRO Plus", "EVO Plus", "EVO Select", "Canvas Select Plus", "Canvas Go! Plus",
                "Canvas React Plus", "Canvas Select", "Industrial", "PLAY", "Professional", "SILVER", "GOLD",
                "Pro Elite", "Elite", "EXCEED", "Purple", "Endurance", "Nintendo Switch", "Gaming", "Ultimate",
                "Premier Pro", "High Performance"]
BRAND_COLORS = {"sandisk": "#c4122f", "samsung": "#1b5fa8", "lexar": "#222222", "kingston": "#d0d0d0", "pny": "#1d1d1d",
                "transcend": "#c8102e", "sony": "#111111", "kioxia": "#ffffff", "silicon power": "#0a62a9", "patriot": "#111111",
                "teamgroup": "#e60012", "adata": "#c8102e", "western digital": "#6b2fa0", "prograde": "#0b2b5c"}
_MODEL_COLORS = {"extreme pro": "#1a1a1a", "extreme": "#d4a017", "ultra": "#9aa0a6", "high endurance": "#e9e9e9",
                 "evo plus": "#e85d24", "evo select": "#2e8b57", "pro plus": "#1f4fa3", "pro endurance": "#ffffff",
                 "canvas select plus": "#d71920", "canvas go! plus": "#e88a1a", "play": "#3c3c3c", "purple": "#6b2fa0"}


STORES = ["Amazon", "Walmart", "Best Buy", "Micro Center", "Costco", "Target", "eBay", "AliExpress", "Temu", "B&H Photo",
          "Newegg", "Staples", "Sam's Club", "Adorama", "Office Depot"]


def fmt_price(s):
    """'9.99' -> '$9.99'. Leaves anything with its own currency or words alone."""
    s = (s or "").strip()
    m = re.fullmatch(r"\$?\s*(\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?", s)          # 1,299.99
    if m:
        return f"${int(m.group(1).replace(',', '')):,}.{(m.group(2) or '0').ljust(2, '0')}"
    m = re.fullmatch(r"\$?\s*(\d{1,6})(?:[.,](\d{1,2}))?", s)
    if not m:
        return s
    cents = (m.group(2) or "0").ljust(2, "0")
    return f"${int(m.group(1)):,}.{cents}"


def std_size_gb(nbytes):
    """Disk size in bytes -> size printed on the label (GB)."""
    if not nbytes:
        return 0
    gb = nbytes / 1e9
    for std in STD_SIZES:
        if gb <= std * 1.02:
            return std
    return round(gb)


def _edits(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def parse_label_text(text):
    """Pick out brand, line, size, speed marks from OCR'd label text."""
    out = {}
    t = " " + re.sub(r"\s+", " ", text or "") + " "
    low = t.lower()
    for name, keys in LABEL_BRANDS:
        if any(k in low for k in keys):
            out["brand"] = name
            break
    if "brand" not in out:                       # forgive OCR typos like "SanDlsk"
        words = set(re.findall(r"[a-z]{4,}", low))
        for name, keys in LABEL_BRANDS:
            k = keys[0].replace(" ", "")
            if len(k) >= 5 and any(abs(len(w) - len(k)) <= 1 and _edits(w, k) <= (2 if len(k) >= 7 else 1) for w in words):
                out["brand"] = name
                break
    for m in LABEL_MODELS:
        if re.search(r"(?<![a-z])" + re.escape(m.lower()) + r"(?![a-z])", low):
            out["model"] = m
            break
    sizes = []
    for num, unit in re.findall(r"(\d{1,4}(?:[.,]\d)?)\s*([GT])\s*[B8]", t, re.I):
        v = float(num.replace(",", "."))
        gb = v * 1000 if unit.upper() == "T" else v
        if gb in STD_SIZES or (unit.upper() == "T" and v <= 2):
            sizes.append(gb)
    if sizes:
        out["labeled_gb"] = int(max(sizes))
    up = t.upper()
    v = re.findall(r"(?<![A-Z0-9])V\s?(90|60|30|10|6)(?![0-9])", up)
    if v:
        out["claimed_class"] = "V" + str(max(int(x) for x in v))
    elif re.search(r"(?<![A-Z0-9])U\s?3(?![0-9])", up):
        out["claimed_class"] = "U3"
    elif re.search(r"(?<![A-Z0-9])U\s?1(?![0-9])", up):
        out["claimed_class"] = "U1"
    elif re.search(r"CLASS\s?10|(?<![A-Z0-9])C\s?10(?![0-9])", up):
        out["claimed_class"] = "Class 10"
    a = re.findall(r"(?<![A-Z0-9])A\s?([12])(?![0-9])", up)
    if a:
        out["claimed_app"] = "A" + max(a)
    for kind in ("SDXC", "SDHC", "SDUC"):
        if kind in up.replace(" ", ""):
            out["card_type"] = kind
    sp = [int(x) for x in re.findall(r"(\d{2,3})\s*MB\s*/?\s*S", up)]
    if sp:
        out["label_speed"] = max(sp)
    return out


def guess_color(brand="", model=""):
    m, b = (model or "").lower(), (brand or "").lower()
    return _MODEL_COLORS.get(m) or BRAND_COLORS.get(b)


def photo_color(path):
    """Main color of the card in a photo (center of the picture, ignoring near white/black)."""
    if not HAVE_PIL:
        return None
    try:
        im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        w, h = im.size
        im = im.crop((int(w * .33), int(h * .3), int(w * .67), int(h * .7))).resize((80, 80))
        q = im.quantize(colors=6).convert("RGB")
        counts = sorted(q.getcolors(6400), reverse=True)
        for n, (r, g, b) in counts:
            mx, mn = max(r, g, b), min(r, g, b)
            if mx > 235 and mn > 215:      # paper / white background
                continue
            if mx < 25:                    # deep shadow
                continue
            return f"#{r:02x}{g:02x}{b:02x}"
        n, (r, g, b) = counts[0]
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return None


def ocr_photo(path):
    """Read the text printed on the card. Returns (text, note)."""
    if not HAVE_PIL:
        return "", "Install Pillow to read labels from photos."
    try:
        import pytesseract
    except Exception:
        return "", ("Reading the label needs Tesseract OCR. On a Pi run: sudo apt install tesseract-ocr python3-pytesseract  "
                    "- on Windows re-run the installer (or: pip install pytesseract + install Tesseract-OCR).")
    if IS_WIN:
        for c in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
                  os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe")):
            if os.path.exists(c):
                pytesseract.pytesseract.tesseract_cmd = c
                break
    try:
        im = ImageOps.exif_transpose(Image.open(path)).convert("L")
        if im.width < 2400:
            f = 2400 / im.width
            im = im.resize((2400, int(im.height * f)), Image.LANCZOS)
        im = ImageOps.autocontrast(im)
        texts = []
        for variant in (im, ImageOps.invert(im)):
            for psm in (11, 6):
                try:
                    texts.append(pytesseract.image_to_string(variant, config=f"--psm {psm}"))
                except Exception:
                    pass
        txt = "\n".join(texts)
        return txt, "" if txt.strip() else "No text could be read from the photo - try a sharper, closer photo."
    except Exception as e:
        return "", f"Couldn't read the photo: {e}"


def win_disk_details(root):
    """Physical disk info behind a drive letter (Windows)."""
    if not IS_WIN:
        return {}
    letter = root[0]
    ps = ("$ErrorActionPreference='SilentlyContinue';"
          f"$p=Get-Partition -DriveLetter {letter};$d=Get-Disk -Number $p.DiskNumber;"
          "$pd=Get-PhysicalDisk | Where-Object DeviceId -eq $d.Number;"
          "[pscustomobject]@{FriendlyName=$d.FriendlyName;Model=$d.Model;Serial=$d.SerialNumber;Bus=[string]$d.BusType;"
          "Size=$d.Size;Partitions=$d.NumberOfPartitions;Style=[string]$d.PartitionStyle;Media=[string]$pd.MediaType}|ConvertTo-Json")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20,
                             creationflags=0x08000000)
        d = json.loads(out.stdout or "{}")
        return {k: v for k, v in d.items() if v not in (None, "", 0)}
    except Exception:
        return {}


def linux_disk_size(dev):
    try:
        base = os.path.basename(os.path.realpath(dev))
        disk = base.rsplit("p", 1)[0] if base.startswith("mmcblk") else base.rstrip("0123456789")
        with open(f"/sys/block/{disk}/size") as f:
            return int(f.read().strip()) * 512
    except Exception:
        return 0


def content_hints(path):
    """What the card seems to be used for, from its top-level files."""
    try:
        names = {n.lower() for n in os.listdir(mount_point(path))}
    except Exception:
        return []
    hints = []
    if {"config.txt", "cmdline.txt"} <= names or "bootcode.bin" in names or "start4.elf" in names:
        hints.append("Raspberry Pi boot card")
    if "dcim" in names:
        hints.append("camera / phone photos (DCIM)")
    if "nintendo" in names:
        hints.append("Nintendo Switch")
    if "android" in names or "lost.dir" in names:
        hints.append("Android phone/tablet")
    if "private" in names and "dcim" in names:
        hints.append("Sony camera")
    if any(n.startswith(("normal", "event", "dashcam", "movie")) for n in names):
        hints.append("dashcam")
    if "retroarch" in names or "roms" in names:
        hints.append("retro gaming handheld")
    return hints


def community_lookup(brand, gb):
    """How many full tests of this card are in The Flash Standard."""
    import urllib.request
    try:
        with urllib.request.urlopen(COMMUNITY_PAGE + "cards.json", timeout=6) as r:
            rows = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    b = (brand or "").strip().lower()
    m = [x for x in rows if (x.get("brand") or "").strip().lower() == b and (not gb or float(x.get("labeled_gb") or 0) == float(gb))]
    if not m:
        return {"tests": 0}
    w = sorted(x["write_avg"] for x in m if not x.get("fake"))
    rd = sorted(x["read_avg"] for x in m if not x.get("fake"))
    return {"tests": len(m), "fakes": sum(1 for x in m if x.get("fake")),
            "write": w[len(w) // 2] if w else 0, "read": rd[len(rd) // 2] if rd else 0,
            "stores": sorted({x.get("bought_at") for x in m if x.get("bought_at")})[:5]}


def _catalog_last(uid):
    try:
        return Catalog().last_for_uid(uid)
    except Exception:
        return None


def deep_scan(path=None, photo=None):
    """Everything we can find out. Returns (fields, report_lines)."""
    found, lines = {}, []
    if path and os.path.isdir(path):
        info = card_info(path)
        found["_info"] = info
        disk_bytes = 0
        if IS_WIN:
            dd = win_disk_details(info.get("mount", path))
            if dd:
                disk_bytes = int(dd.get("Size") or 0)
                lines.append(f"Reader / disk: {dd.get('FriendlyName') or dd.get('Model', '?')}  (bus {dd.get('Bus', '?')})")
                if dd.get("Serial"):
                    lines.append(f"Disk serial: {str(dd['Serial']).strip()}")
                if dd.get("Partitions"):
                    lines.append(f"Partitions: {dd['Partitions']} ({dd.get('Style', '')})")
        elif info.get("device"):
            disk_bytes = linux_disk_size(info["device"])
            if info.get("reader_model"):
                lines.append(f"Reader: {info.get('reader_vendor', '')} {info['reader_model']}".strip())
        total = disk_bytes or info.get("fs_total") or 0
        if total:
            found["labeled_gb"] = std_size_gb(total)
            lines.append(f"Card size: {human(total)} → label size about {found['labeled_gb']} GB "
                         f"({card_type_for(found['labeled_gb'])})")
        if info.get("fs_type") or info.get("fs_label"):
            lines.append(f"File system: {info.get('fs_type', '?')}  label '{info.get('fs_label', '')}'  "
                         f"free {human(info.get('fs_free', 0))}")
        if info.get("manufacturer"):
            mk = info["manufacturer"]
            lines.append(f"Chip maker (CID): {mk}  product '{info.get('sd_name', '')}'  made {info.get('sd_date', '')}  "
                         f"serial {info.get('sd_serial', '')}")
            if "Unknown" not in mk:
                found["brand"] = mk.split(" /")[0].split(" (")[0]
            else:
                lines.append("  ⚠ Unknown chip maker - common on no-name and counterfeit cards.")
        elif not IS_WIN:
            lines.append("Chip ID (CID): not readable through a USB reader (needs a built-in SD slot).")
        lab = (info.get("fs_label") or "").strip()
        if lab and "brand" not in found:
            pb = parse_label_text(lab)
            if pb.get("brand"):
                found["brand"] = pb["brand"]
                lines.append(f"Brand from the volume label: {pb['brand']}")
        src, uid = card_uid(info)
        if src == "chip":
            lines.append(f"Unique card ID: chip serial (CID) {uid}. Permanent, so retests of this card get linked.")
        elif src == "volume":
            lines.append(f"Card ID: volume serial {uid.split('-')[0]}. Changes if the card is reformatted. "
                         "(A built-in SD slot on Linux can read the permanent chip serial.)")
        else:
            lines.append("No serial number readable on this card/reader.")
        if src:
            prev = _catalog_last(uid)
            if prev:
                found["nickname"] = prev["nickname"]
                lines.append(f"You've tested this exact card before: '{prev['nickname']}' on {prev['tested_at']} ({prev['verdict']}).")
        hints = content_hints(path)
        if hints:
            found["used_for"] = ", ".join(hints)
            lines.append("Looks like it's used for: " + found["used_for"])
    if photo and os.path.exists(photo):
        col = photo_color(photo)
        if col:
            found["color"] = col
            lines.append(f"Card color from the photo: {col}")
        txt, note = ocr_photo(photo)
        if txt.strip():
            lab = parse_label_text(txt)
            if lab:
                nice = {"brand": "brand", "model": "line", "labeled_gb": "size", "claimed_class": "speed mark", "claimed_app": "app class",
                        "card_type": "type", "label_speed": "speed"}
                unit = {"labeled_gb": " GB", "label_speed": " MB/s"}
                lines.append("From the label photo: " + ", ".join(f"{nice.get(k, k)} {v}{unit.get(k, '')}" for k, v in lab.items()))
                for k in ("brand", "model", "labeled_gb", "claimed_class", "claimed_app", "label_speed"):
                    if k in lab:
                        if k == "labeled_gb" and "labeled_gb" in found and found["labeled_gb"] != lab[k]:
                            lines.append(f"  ⚠ The label says {lab[k]} GB but the card reports about {found['labeled_gb']} GB.")
                            continue
                        found[k] = lab[k]
            else:
                lines.append("Read some text from the photo but couldn't spot the brand or size.")
        elif note:
            lines.append(note)
    if "color" not in found:
        c = guess_color(found.get("brand"), found.get("model"))
        if c:
            found["color"] = c
    if found.get("brand"):
        cl = community_lookup(found["brand"], found.get("labeled_gb"))
        if cl is None:
            lines.append("Community database: couldn't connect.")
        elif cl["tests"]:
            s = (f"Community: {cl['tests']} full test(s) of {found['brand']} {found.get('labeled_gb', '')} GB, "
                 f"median write {cl['write']:.0f} / read {cl['read']:.0f} MB/s")
            if cl["fakes"]:
                s += f"  🚨 {cl['fakes']} FAKE reported"
            if cl["stores"]:
                s += f"  (bought at {', '.join(cl['stores'])})"
            lines.append(s)
        else:
            lines.append(f"Community: no tests of this card yet - yours could be the first!")
    return found, lines


# --------------------------------------------------------------------------
# Raspberry Pi: use the built-in SD slot as a test slot
# --------------------------------------------------------------------------
def pi_model():
    try:
        with open("/proc/device-tree/model") as f:
            return f.read().strip("\x00\n ")
    except Exception:
        return ""


def is_pi():
    return os.environ.get("SDV_FORCE_PI") == "1" or "raspberry pi" in pi_model().lower()


def _disk_of(name):
    name = os.path.basename(name or "")
    if name.startswith(("mmcblk", "nvme")):
        return re.sub(r"p\d+$", "", name)
    return name.rstrip("0123456789")


def root_disk():
    """The disk the running system lives on, e.g. 'mmcblk0', 'sda', 'nvme0n1'."""
    try:
        src = subprocess.run(["findmnt", "-n", "-o", "SOURCE", "/"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        src = ""
    if src in ("", "/dev/root"):
        try:
            with open("/proc/cmdline") as f:
                m = re.search(r"root=(\S+)", f.read())
            src = m.group(1) if m else src
            if src.startswith("PARTUUID="):
                p = os.path.join("/dev/disk/by-partuuid", src.split("=", 1)[1])
                src = os.path.realpath(p) if os.path.exists(p) else src
        except Exception:
            pass
    return _disk_of(os.path.realpath(src) if src.startswith("/dev/") else src)


def _read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return default


def sd_slot_state():
    """What's in the Pi's SD slot right now."""
    root = root_disk()
    st = {"root": root, "present": False, "busy": root.startswith("mmcblk")}
    try:
        disks = sorted(d for d in os.listdir("/sys/block") if re.fullmatch(r"mmcblk\d+", d))
    except Exception:
        disks = []
    for d in disks:
        if _read(f"/sys/block/{d}/device/type") not in ("SD", ""):
            continue                       # skip built-in eMMC (Compute Modules)
        size = int(_read(f"/sys/block/{d}/size", "0") or 0) * 512
        if not size:
            continue
        st.update(present=True, disk=d, dev=f"/dev/{d}", size=size, is_root=(d == root))
        for k in ("cid", "name", "manfid", "oemid", "serial", "date", "hwrev", "fwrev"):
            st["sd_" + k] = _read(f"/sys/block/{d}/device/{k}")
        try:
            st["manufacturer"] = SD_MANUFACTURERS.get(int(st["sd_manfid"], 16), f"Unknown (ID {st['sd_manfid']})")
        except Exception:
            st["manufacturer"] = "?"
        parts = []
        try:
            out = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,SIZE,FSTYPE,MOUNTPOINT,LABEL", st["dev"]],
                                 capture_output=True, text=True, timeout=5).stdout
            for c in (json.loads(out).get("blockdevices", [{}])[0].get("children") or []):
                parts.append({"dev": "/dev/" + c["name"], "size": int(c.get("size") or 0), "fs": c.get("fstype") or "",
                              "mount": c.get("mountpoint") or "", "label": c.get("label") or ""})
        except Exception:
            pass
        st["parts"] = parts
        break
    return st


def slot_test_partition(st):
    """Best partition to test on: the biggest one with a file system we can write to."""
    ok = [p for p in st.get("parts", []) if p["fs"] in ("vfat", "exfat", "ntfs", "ext4", "ext3", "ext2", "f2fs", "btrfs")]
    return max(ok, key=lambda p: p["size"]) if ok else None


def run_cmd(args, timeout=120):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception as e:
        return 1, str(e)


# --------------------------------------------------------------------------
# Destructive whole-card test (runs as admin in a helper process)
# --------------------------------------------------------------------------
def classify_chunk(data, exp, session, idx):
    """None if good, else (kind, bit_errors)."""
    if data is not None and data == exp:
        return None
    if data is None or len(data) < HDR.size:
        return "unreadable", CHUNK * 8
    data = bytes(data)
    bits = bit_errors(data, exp)
    m, s, j = HDR.unpack_from(data)
    if m == MAGIC and s == session and j != idx:
        return "alias", bits
    if m == MAGIC and s != session:
        return "stale", bits
    if data in (ZERO_CHUNK, FF_CHUNK):
        return "blank", bits
    return "corrupt", bits


def _ps_json(script, timeout=30):
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                         timeout=timeout, creationflags=0x08000000)
    return json.loads(out.stdout or "null")


def win_disk_for_letter(letter):
    """Disk number + safety facts for a drive letter (Windows)."""
    ps = ("$ErrorActionPreference='Stop';"
          f"$p=Get-Partition -DriveLetter {letter[0]};$d=Get-Disk -Number $p.DiskNumber;"
          "[pscustomobject]@{Number=$d.Number;FriendlyName=$d.FriendlyName;Size=$d.Size;IsBoot=$d.IsBoot;IsSystem=$d.IsSystem;"
          "Bus=[string]$d.BusType;Removable=$true}|ConvertTo-Json")
    return _ps_json(ps)


def destructive_target(path=None, dev=None):
    """Work out which whole disk to wipe, and refuse anything unsafe. Returns dict or raises."""
    if IS_WIN:
        if not path:
            raise RuntimeError("Pick the SD card's drive letter first.")
        d = win_disk_for_letter(mount_point(path))
        if not d:
            raise RuntimeError("Couldn't find the disk behind that drive letter.")
        sysd = os.environ.get("SystemDrive", "C:")[0]
        try:
            sysnum = win_disk_for_letter(sysd).get("Number")
        except Exception:
            sysnum = -1
        if d.get("IsBoot") or d.get("IsSystem") or d.get("Number") in (0, sysnum):
            raise RuntimeError("That's a system disk. Refusing to wipe it.")
        if str(d.get("Bus")) not in ("USB", "SD", "MMC", "7", "12", "13"):
            raise RuntimeError(f"That disk is connected by '{d.get('Bus')}', not a card reader. Refusing to wipe it.")
        if int(d.get("Size") or 0) > 2.2e12:
            raise RuntimeError("That disk is bigger than any SD card. Refusing to wipe it.")
        return {"dev": rf"\\.\PhysicalDrive{d['Number']}", "disk_num": int(d["Number"]), "size": int(d["Size"]),
                "name": d.get("FriendlyName") or "card reader"}
    if not dev:
        info = card_info(path) if path else {}
        if not info.get("device"):
            raise RuntimeError("Couldn't find the device for that card.")
        dev = "/dev/" + _disk_of(os.path.realpath(info["device"]))
    disk = os.path.basename(dev)
    protected = {root_disk()}
    for mp in (HOME, "/boot", "/boot/firmware", "/home"):
        try:
            with open("/proc/mounts") as f:
                for line in f:
                    p = line.split()
                    if len(p) > 1 and p[1] == mp:
                        protected.add(_disk_of(os.path.realpath(p[0])))
        except Exception:
            pass
    if disk in protected:
        raise RuntimeError(f"{dev} holds the running system. Refusing to wipe it.")
    removable = _read(f"/sys/block/{disk}/removable", "0") == "1" or disk.startswith("mmcblk")
    if not removable:
        raise RuntimeError(f"{dev} isn't a removable card. Refusing to wipe it.")
    size = int(_read(f"/sys/block/{disk}/size", "0") or 0) * 512
    if not size or size > 2.2e12:
        raise RuntimeError(f"{dev} has an unexpected size. Refusing to wipe it.")
    name = " ".join(x for x in (_read(f"/sys/block/{disk}/device/vendor"), _read(f"/sys/block/{disk}/device/model"),
                                _read(f"/sys/block/{disk}/device/name")) if x) or "SD card"
    return {"dev": dev, "size": size, "name": name}


def raw_test_main(dev, progress, passes=1, fmt=True, size=0, disk_num=None):
    """The admin helper. Streams JSON lines (same messages as the normal test) into the progress file."""
    out = open(progress, "a", buffering=1, encoding="utf-8")
    t0 = time.time()

    def emit(**kw):
        out.write(json.dumps(kw, default=str) + "\n")
    stopf = progress + ".stop"
    stopped = lambda: os.path.exists(stopf)
    try:
        emit(type="note", msg="Preparing the card…")
        if IS_WIN:
            d = _ps_json(f"Get-Disk -Number {disk_num} | Select-Object IsBoot,IsSystem,Size | ConvertTo-Json")
            if not d or d.get("IsBoot") or d.get("IsSystem"):
                raise RuntimeError("Safety check failed: that's a system disk.")
            scr = os.path.join(os.path.dirname(progress), "sdv_clean.txt")
            with open(scr, "w") as f:
                f.write(f"select disk {disk_num}\nclean\nrescan\n")
            subprocess.run(["diskpart", "/s", scr], capture_output=True, timeout=180, creationflags=0x08000000)
            size = size or int(d.get("Size") or 0)
        elif os.environ.get("SDV_SIM_DIR"):
            size = os.path.getsize(dev)
        elif os.environ.get("SDV_RAM"):                            # RAM test mode: the boot card is already out
            size = int(_read(f"/sys/block/{os.path.basename(dev)}/size", "0") or 0) * 512
        else:
            tgt = destructive_target(dev=dev)                      # re-check as admin
            size = tgt["size"]
            try:
                for p in sorted(os.listdir(f"/sys/block/{os.path.basename(dev)}")):
                    if p.startswith(os.path.basename(dev)):
                        subprocess.run(["umount", "/dev/" + p], capture_output=True)
            except OSError:
                pass
        total = size // CHUNK
        if total < 16:
            raise RuntimeError("The card looks too small to test.")
        f = RawFile(dev, "rw")
        plan = total * CHUNK
        overall_total, done = plan * 2 * passes, 0
        emit(type="plan", plan=plan, fs_total=size, fs_free=size, passes=passes)
        res = {"fs_total": size, "fs_free_start": size, "planned": plan, "passes_planned": passes, "passes_done": 0,
               "bad_chunks": 0, "bit_errors": 0, "alias": 0, "stale": 0, "blank": 0, "unreadable": 0, "corrupt": 0,
               "first_bad": None, "bad_ranges": [], "verified_bytes": 0, "stopped": False, "direct_io": f.direct,
               "fake": False, "pass_stats": [], "write_errors": 0, "untested_tail": (size - plan) % 512}
        ww, rw = [], []
        wb = wt = rb = rt = 0.0
        wsam = rsam = None
        for pss in range(passes):
            session = random.getrandbits(40) | 1
            label = f"pass {pss + 1}/{passes}"
            emit(type="pass", n=pss + 1, passes=passes)
            # ---- write every chunk of the card
            f.seek(0); win_b = 0; win_t = 0.0; wall = time.perf_counter(); samples = []
            for idx in range(total):
                if stopped():
                    break
                data = chunk_data(session, idx)
                t = time.perf_counter()
                try:
                    f.write(data)
                except OSError:
                    res["write_errors"] += 1
                    try:
                        f.seek((idx + 1) * CHUNK)
                    except OSError:
                        pass
                dt = time.perf_counter() - t
                wt += dt; win_t += dt; win_b += CHUNK; wb += CHUNK; done += CHUNK
                now = time.perf_counter()
                if now - wall >= 0.5 and win_t > 0:
                    sp = win_b / win_t / 1e6; ww.append(sp); samples.append(((idx + 1) * CHUNK, round(sp, 2)))
                    emit(type="progress", phase=f"Wiping & writing ({label})", kind="w", pos=(idx + 1) * CHUNK, plan=plan,
                         speed=sp, done=done, total=overall_total, errors=0)
                    win_b, win_t, wall = 0, 0.0, now
            tail = (size - total * CHUNK) // 512 * 512
            if tail and not stopped():                      # the last partial MiB, so every bit gets tested
                try:
                    f.seek(total * CHUNK); f.write(chunk_data(session, total)[:tail]); wb += tail; done += tail
                except OSError:
                    res["write_errors"] += 1
            t = time.perf_counter(); f.sync(); wt += time.perf_counter() - t
            if stopped():
                res["stopped"] = True
                break
            # ---- read every chunk back
            f.seek(0); win_b = 0; win_t = 0.0; wall = time.perf_counter(); rsamples = []
            good = bad = 0; cur = None; first_bad = None
            for idx in range(total):
                if stopped():
                    break
                t = time.perf_counter()
                try:
                    data = f.read(CHUNK)
                except OSError:
                    data = None
                    try:
                        f.seek((idx + 1) * CHUNK)
                    except OSError:
                        pass
                dt = time.perf_counter() - t
                rt += dt; win_t += dt; win_b += CHUNK; rb += CHUNK; done += CHUNK
                c = classify_chunk(data, chunk_data(session, idx), session, idx)
                if c is None:
                    good += 1
                else:
                    kind, bits = c
                    bad += 1; res[kind] += 1; res["bit_errors"] += bits
                    first_bad = idx * CHUNK if first_bad is None else first_bad
                    if cur and cur[2] == kind and cur[1] == idx:
                        cur[1] = idx + 1
                    else:
                        if cur and len(res["bad_ranges"]) < 300:
                            res["bad_ranges"].append(list(cur))
                        cur = [idx, idx + 1, kind]
                    if bad <= 2000 or bad % 64 == 0:
                        emit(type="bad", pos=idx * CHUNK, kind=kind)
                now = time.perf_counter()
                if now - wall >= 0.5 and win_t > 0:
                    sp = win_b / win_t / 1e6; rw.append(sp); rsamples.append(((idx + 1) * CHUNK, round(sp, 2)))
                    emit(type="progress", phase=f"Checking every bit ({label})", kind="r", pos=(idx + 1) * CHUNK, plan=plan,
                         speed=sp, done=done, total=overall_total, errors=bad)
                    win_b, win_t, wall = 0, 0.0, now
            if tail and not stopped():
                try:
                    f.seek(total * CHUNK); got = bytes(f.read(tail))
                except OSError:
                    got = b""
                if got == chunk_data(session, total)[:tail]:
                    res["tail_ok"] = True
                else:
                    bad += 1; res["corrupt"] += 1; res["bit_errors"] += bit_errors(got.ljust(tail, b"\0"), chunk_data(session, total)[:tail])
                    if cur is None or len(res["bad_ranges"]) < 300:
                        res["bad_ranges"].append([total, total + 1, "corrupt"])
                rb += tail; done += tail
            if cur and len(res["bad_ranges"]) < 300:
                res["bad_ranges"].append(list(cur))
            if wsam is None:
                wsam, rsam = samples, rsamples
            res["bad_chunks"] += bad
            vb = good * CHUNK + (tail if res.get("tail_ok") else 0)
            res["verified_bytes"] = vb if pss == 0 else min(res["verified_bytes"], vb)
            if first_bad is not None and (res["first_bad"] is None or first_bad < res["first_bad"]):
                res["first_bad"] = first_bad
            res["pass_stats"].append({"pass": pss + 1, "write_avg": total * CHUNK / max(wt, 1e-9) / 1e6,
                                      "read_avg": total * CHUNK / max(rt, 1e-9) / 1e6, "bad": bad})
            if stopped():
                res["stopped"] = True
                break
            res["passes_done"] = pss + 1
            if bad:
                tail_bad = first_bad is not None and bad >= (total - first_bad // CHUNK) * 0.98 and total - first_bad // CHUNK > 8
                if res["alias"] > 0 or tail_bad:
                    res["fake"] = True
                    res["real_capacity"] = good * CHUNK if res["alias"] > 0 else first_bad
                break
        # ---- 4K random speed (A1/A2) on the first 256 MB, before formatting
        res["iops"] = None
        if not res["stopped"]:
            try:
                emit(type="progress", phase="4K random test (A1/A2)", kind="i", pos=0, plan=1, speed=0, done=done,
                     total=overall_total, errors=res["bad_chunks"])
                region = min(total * CHUNK, 256 * MiB) // 4096
                rnd = random.Random(7); buf = os.urandom(4096); io = {}
                for mode in ("read", "write"):
                    n, end = 0, time.perf_counter() + 6
                    while time.perf_counter() < end:
                        off = rnd.randrange(region) * 4096
                        f.pread(off, 4096) if mode == "read" else f.pwrite(off, buf)
                        n += 1
                    io[mode] = n / 6
                f.sync()
                io["direct"] = f.direct; io["rating"] = app_rating(io["read"], io["write"])
                res["iops"] = io
            except Exception:
                pass
        f.close()

        def stats(w, b, t):
            avg = b / t / 1e6 if t else 0
            sp = sorted(x for x in w if x > 0) or ([avg] if avg else [])
            if not sp:
                return {"avg": 0, "min": 0, "max": 0, "sustained": 0}
            return {"avg": avg, "min": min(sp[0], avg), "max": sp[-1],
                    "sustained": sp[max(0, int(len(sp) * 0.05) - 1)] if len(sp) > 20 else sp[0]}
        res.update(write=stats(ww, wb, wt), read=stats(rw, rb, rt), write_samples=wsam or [], read_samples=rsam or [],
                   written_bytes=total * CHUNK + (size - total * CHUNK) // 512 * 512, duration=time.time() - t0, mode="full",
                   source="raw", coverage=round((total * CHUNK + (size - total * CHUNK) // 512 * 512) / size, 4),
                   test_id=uuid.uuid4().hex)
        res["full_test"] = bool(not res["stopped"] and res["passes_done"] >= 1 and res["coverage"] >= 0.95)
        # ---- make the card usable again
        if fmt:
            emit(type="note", msg="Formatting the card so it's usable again…")
            if IS_WIN:
                with open(scr, "w") as fsc:
                    fsc.write(f"select disk {disk_num}\nclean\ncreate partition primary\nformat fs=exfat quick label=SDTEST\nassign\n")
                subprocess.run(["diskpart", "/s", scr], capture_output=True, timeout=600, creationflags=0x08000000)
            else:
                pn = dev + ("p1" if os.path.basename(dev)[-1].isdigit() else "1")
                if shutil.which("mkfs.exfat"):
                    mk = ["mkfs.exfat", "-L", "SDTEST", pn]
                else:
                    mk = [shutil.which("mkfs.vfat") or shutil.which("mkfs.fat") or "mkfs.vfat", "-F", "32", "-n", "SDTEST", pn]

                def q(args, **kw):
                    try:
                        return subprocess.run(args, capture_output=True, **kw)
                    except OSError:
                        return None
                if os.environ.get("SDV_SIM_DIR"):
                    pass
                elif shutil.which("parted"):
                    q(["parted", "-s", dev, "mklabel", "msdos", "mkpart", "primary", "1MiB", "100%"])
                    q(["partprobe", dev]); q(["udevadm", "settle"])
                else:
                    q(["sfdisk", dev], input=b"label: dos\n2048,,c\n")
                if not os.environ.get("SDV_SIM_DIR"):
                    time.sleep(1.5)
                    q(mk)
        emit(type="done", result=res)
    except Exception as e:
        emit(type="error", msg=str(e), tb=traceback.format_exc())
    finally:
        out.close()


class RawJob:
    """Looks like a TestEngine to the GUI, but the work happens in the admin helper."""
    def __init__(self, progress):
        self.progress, self.done, self.proc = progress, False, None

    def is_alive(self):
        return not self.done

    def stop(self):
        try:
            open(self.progress + ".stop", "w").close()
        except Exception:
            pass

    def join(self, timeout=None):
        end = time.time() + (timeout or 0)
        while not self.done and time.time() < end:
            time.sleep(0.2)


# --------------------------------------------------------------------------
# Raspberry Pi RAM test mode: a tester that runs entirely from memory,
# so the boot SD card can be taken out and the built-in slot used for testing.
# --------------------------------------------------------------------------
RAM_IMG, RAM_CMDLINE, RAM_SETTINGS, RAM_RESULTS = "sdv-ramtest.img", "sdv-cmdline.txt", "sdv-ramtest.json", "sdv-results"


def boot_dir():
    for d in ("/boot/firmware", "/boot"):
        if os.path.exists(os.path.join(d, "config.txt")):
            return d
    return None


def pi_supports_tryboot():
    m = pi_model()
    return any(k in m for k in ("Pi 4", "Pi 400", "Pi 5", "Pi 500", "Compute Module 4", "Compute Module 5"))


def make_tryboot_txt(config_text):
    """config.txt for the one-time RAM boot: same settings, simple framebuffer, our initramfs."""
    out = []
    for line in config_text.splitlines():
        s = line.strip().lower()
        if s.startswith(("dtoverlay=vc4-kms", "dtoverlay=vc4-fkms", "initramfs ", "auto_initramfs", "cmdline=")):
            out.append("#sdv " + line)
        else:
            out.append(line)
    out += ["", "[all]", "# --- Modern Day SD Card Validator: RAM test mode (one-time boot) ---", "auto_initramfs=0",
            f"initramfs {RAM_IMG} followkernel", f"cmdline={RAM_CMDLINE}", "framebuffer_depth=32", "framebuffer_ignore_alpha=1",
            "disable_splash=1", ""]
    return "\n".join(out)


RAM_CMDLINE_TEXT = "console=tty1 rdinit=/init loglevel=1 quiet consoleblank=0 vt.global_cursor_default=0 fbcon=nodefer\n"

RAM_INIT = r'''#!/usr/bin/python3 -S
import os, sys, ctypes, time
os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", TERM="linux", PYTHONDONTWRITEBYTECODE="1", SDV_RAM="1")
libc = ctypes.CDLL(None, use_errno=True)
for src, tgt, fs in (("proc", "/proc", "proc"), ("sysfs", "/sys", "sysfs"), ("devtmpfs", "/dev", "devtmpfs"), ("tmpfs", "/tmp", "tmpfs")):
    os.makedirs(tgt, exist_ok=True)
    libc.mount(src.encode(), tgt.encode(), fs.encode(), 0, None)
sys.path[:0] = ["/sdv"] + @@PATHS@@
try:
    import sd_validator as V
    V.ram_mode_main()
except BaseException:
    import traceback
    traceback.print_exc()
    print("\n  Something went wrong. Restarting into your normal system in 60 seconds...")
    sys.stdout.flush()
    time.sleep(60)
os.sync()
libc.reboot(0x01234567)
time.sleep(10)
'''


def _cpio_newc(entries, fobj):
    """entries: (path, mode, data_bytes, (rdev_major, rdev_minor))"""
    ino = 1

    def pad(n):
        fobj.write(b"\0" * ((4 - n % 4) % 4))
    for path, mode, data, (maj, mnr) in entries + [("TRAILER!!!", 0, b"", (0, 0))]:
        name = path.lstrip("/").encode() + b"\0"
        data = data or b""
        hdr = ("070701" + "".join("%08X" % v for v in (ino, mode, 0, 0, 1, 0, len(data), 0, 0, maj, mnr, len(name), 0))).encode()
        fobj.write(hdr + name); pad(len(hdr) + len(name))
        fobj.write(data); pad(len(data))
        ino += 1


def _ldd(path):
    try:
        out = subprocess.run(["ldd", path], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return []
    libs = []
    for line in out.splitlines():
        m = re.search(r"=>\s*(/\S+)", line) or re.match(r"\s*(/\S+)\s+\(", line)
        if m:
            libs.append(m.group(1))
    return libs


def build_ram_image(out_path, log=lambda s: None):
    """Builds the RAM test system from this Pi's own files. Returns the image size in bytes."""
    import gzip, glob
    files = {}

    def add(src, dest=None):
        if src and os.path.exists(src):
            files[dest or src] = os.path.realpath(src)
    exe = os.path.realpath(sys.executable)
    add(exe, "/usr/bin/python3")
    stdlib = os.path.dirname(os.__file__)
    skip = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "pydoc_data", "venv",
            "site-packages", "dist-packages", "__pycache__", "unittest", "distutils"}
    log("Collecting Python…")
    for root, dirs, fns in os.walk(stdlib):
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith("config-")]
        for fn in fns:
            if fn.endswith(".py") or (root.endswith("lib-dynload") and fn.endswith(".so") and "tkinter" not in fn and not fn.startswith("_test")):
                add(os.path.join(root, fn))
    if HAVE_PIL:                                        # pictures on the screen
        import PIL
        pil_dir = os.path.dirname(PIL.__file__)
        for root, dirs, fns in os.walk(pil_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in fns:
                if fn.endswith((".py", ".so")) and "ImageTk" not in fn and "_imagingtk" not in fn:
                    add(os.path.join(root, fn))
        libsdir = os.path.join(os.path.dirname(pil_dir), "pillow.libs")
        if os.path.isdir(libsdir):
            for fn in os.listdir(libsdir):
                add(os.path.join(libsdir, fn))
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        add(f)
    tools = [shutil.which(t) for t in ("sfdisk", "mkfs.vfat", "mkfs.fat", "mkfs.exfat")]
    for t in tools:
        if t:
            add(t, "/usr/sbin/" + os.path.basename(t))
    log("Finding libraries…")
    elves = [exe] + [s for d, s in files.items() if s.endswith(".so") or ".so." in s] + [t for t in tools if t]
    seen, seen_libs = set(), set()
    while elves:
        e = elves.pop()
        if e in seen:
            continue
        seen.add(e)
        for lib in _ldd(e):
            if lib in seen_libs:
                continue
            seen_libs.add(lib)
            dest = "/usr" + lib if lib.startswith("/lib/") else lib      # /lib is a link to /usr/lib in the image
            add(lib, dest)
            d = os.path.dirname(dest)
            if "pillow.libs" not in d and not (d == "/usr/lib" or d == "/lib64" or re.fullmatch(r"/usr/lib/[\w-]+-linux-gnu\w*", d)):
                add(lib, "/usr/lib/" + os.path.basename(lib))              # somewhere the loader always looks
            elves.append(os.path.realpath(lib))
    try:
        kver = os.uname().release
        for name in ("fat", "vfat", "nls_cp437", "nls_ascii", "nls_iso8859-1", "evdev"):
            for p in glob.glob(f"/lib/modules/{kver}/kernel/**/{name}.ko*", recursive=True):
                add(p, "/sdv/mod/" + os.path.basename(p))
    except Exception:
        pass
    add(os.path.abspath(__file__), "/sdv/sd_validator.py")
    extra = [os.path.dirname(os.path.dirname(PIL.__file__))] if HAVE_PIL else []
    log("Packing…")
    entries, dirs_done = [], set()

    def add_dirs(p):
        parts = os.path.dirname(p).strip("/").split("/")
        for i in range(1, len(parts) + 1):
            d = "/" + "/".join(parts[:i])
            if d != "/" and d not in dirs_done:
                dirs_done.add(d)
                entries.append((d, 0o40755, b"", (0, 0)))
    for d in ("/dev", "/proc", "/sys", "/tmp", "/mnt", "/root", "/sdv"):
        if d not in dirs_done:
            dirs_done.add(d); entries.append((d, 0o40755, b"", (0, 0)))
    for ln, target in (("/lib", "usr/lib"), ("/bin", "usr/bin"), ("/sbin", "usr/sbin")):
        dirs_done.add(ln); entries.append((ln, 0o120777, target.encode(), (0, 0)))
    for p, mj, mn in (("/dev/console", 5, 1), ("/dev/tty1", 4, 1), ("/dev/null", 1, 3)):
        entries.append((p, 0o20600, b"", (mj, mn)))
    add_dirs("/init")
    entries.append(("/init", 0o100755, RAM_INIT.replace("@@PATHS@@", repr(extra)).encode(), (0, 0)))
    for dest in sorted(files):
        add_dirs(dest)
        with open(files[dest], "rb") as f:
            data = f.read()
        entries.append((dest, 0o100755 if os.access(files[dest], os.X_OK) else 0o100644, data, (0, 0)))
    with gzip.open(out_path, "wb", compresslevel=6) as gz:
        _cpio_newc(entries, gz)
    return os.path.getsize(out_path)


# ---------------- inside the RAM system ----------------
def _libc():
    import ctypes
    return ctypes.CDLL(None, use_errno=True)


def _mount(src, tgt, fs, ro=False):
    import ctypes
    os.makedirs(tgt, exist_ok=True)
    if _libc().mount(src.encode(), tgt.encode(), fs.encode(), 1 if ro else 0, None) != 0:
        raise OSError(ctypes.get_errno(), f"mount {src} failed")


def _umount(tgt):
    os.sync()
    _libc().umount2(tgt.encode(), 0)


def _load_fat_modules(names=("fat", "vfat", "nls_cp437", "nls_ascii", "nls_iso8859-1")):
    import ctypes, lzma, platform
    nr = {"aarch64": 105, "armv7l": 128, "armv6l": 128, "x86_64": 175}.get(platform.machine(), 105)
    libc = _libc()
    for name in names:
        for ext in (".ko", ".ko.xz"):
            p = f"/sdv/mod/{name}{ext}"
            if os.path.exists(p):
                data = open(p, "rb").read()
                if ext == ".ko.xz":
                    data = lzma.decompress(data)
                buf = ctypes.create_string_buffer(data, len(data))
                libc.syscall(nr, buf, ctypes.c_ulong(len(data)), b"")


class _Keys:
    """Reads key presses from any keyboard (Pi 400/500 built-in or USB) without a desktop."""
    ENTER, YES, NO, T, ESC, SPACE = (28, 96), (21,), (49,), (20,), (1,), (57,)

    def __init__(self, sim=None):
        self.sim, self.fds = sim, []
        self.fmt = "llHHi"; self.sz = struct.calcsize(self.fmt)
        if sim:
            return
        try:
            _load_fat_modules(("evdev",))
        except Exception:
            pass
        self.rescan()

    def rescan(self):
        if self.sim:
            return
        have = {p for p, _ in self.fds}
        try:
            for n in sorted(os.listdir("/dev/input")):
                p = "/dev/input/" + n
                if n.startswith("event") and p not in have:
                    try:
                        self.fds.append((p, os.open(p, os.O_RDONLY | os.O_NONBLOCK)))
                    except OSError:
                        pass
        except OSError:
            pass

    def read(self):
        """Key codes pressed since last call."""
        out = []
        if self.sim:
            kp = os.path.join(self.sim, "keys.txt")
            if os.path.exists(kp):
                out = [int(x) for x in open(kp).read().split()]
                os.remove(kp)
            return out
        for p, fd in list(self.fds):
            while True:
                try:
                    data = os.read(fd, self.sz * 32)
                except BlockingIOError:
                    break
                except OSError:
                    self.fds.remove((p, fd)); break
                if not data:
                    break
                for i in range(0, len(data) - self.sz + 1, self.sz):
                    _, _, typ, code, val = struct.unpack(self.fmt, data[i:i + self.sz])
                    if typ == 1 and val == 1:
                        out.append(code)
        return out


class _Led:
    """Green activity LED as a backup status display."""
    def __init__(self, sim=None):
        self.p = None if sim else next((f"/sys/class/leds/{n}" for n in ("ACT", "led0") if os.path.isdir(f"/sys/class/leds/{n}")), None)
        self.mode = "slow"
        if self.p:
            try:
                open(self.p + "/trigger", "w").write("none")
            except Exception:
                self.p = None
        threading.Thread(target=self._run, daemon=True).start()

    def set(self, mode):
        self.mode = mode

    def _w(self, v):
        try:
            open(self.p + "/brightness", "w").write("1" if v else "0")
        except Exception:
            pass

    def _run(self):
        while self.p:
            m = self.mode
            pat = {"slow": [(1, 1), (0, 1)], "fast": [(1, .1), (0, .1)], "on": [(1, 1)],
                   "sos": [(1, .2), (0, .2)] * 3 + [(1, .6), (0, .2)] * 3 + [(1, .2), (0, .2)] * 3 + [(0, 1)]}[m]
            for v, t in pat:
                self._w(v); time.sleep(t)


class _RamScreen:
    """Full-screen graphics straight onto the framebuffer (no desktop needed). Falls back to text."""
    BG, PANEL, FG, MUT, ACC, GOOD, BAD, WARN = (10, 15, 26), (19, 28, 46), (232, 238, 248), (141, 155, 179), (78, 161, 255), (52, 208, 122), (255, 90, 90), (255, 179, 64)

    def __init__(self, sim=None):
        self.sim, self.fb, self.n = sim, None, 0
        if HAVE_PIL:
            try:
                if sim:
                    self.w, self.h, self.bpp, self.stride = 1280, 720, 32, 1280 * 4
                else:
                    base = "/sys/class/graphics/fb0"
                    self.bpp = int(open(base + "/bits_per_pixel").read())
                    vw, vh = map(int, open(base + "/virtual_size").read().split(","))
                    mode = open(base + "/modes").read().strip() if os.path.exists(base + "/modes") else ""
                    m = re.search(r"(\d+)x(\d+)", mode)
                    self.w, self.h = (int(m.group(1)), int(m.group(2))) if m else (vw, vh)
                    self.stride = int(open(base + "/stride").read()) if os.path.exists(base + "/stride") else vw * self.bpp // 8
                    self.fb = open("/dev/fb0", "r+b", buffering=0)
                    try:
                        open("/sys/class/graphics/fbcon/cursor_blink", "w").write("0")
                    except Exception:
                        pass
                    sys.stdout.write("\033[?25l\033[2J"); sys.stdout.flush()
                self.u = self.h / 1080
                self.ok = True
            except Exception:
                self.ok = False
        else:
            self.ok = False

    def F(self, size, bold=True):
        return _font(int(size * self.u), bold)

    def _blit(self, im):
        if self.sim:
            self.n += 1
            open(os.path.join(self.sim, "status.txt"), "w").write(self.last_title)
            im.save(os.path.join(self.sim, f"screen_{self.n:03d}.png"))
            im.save(os.path.join(self.sim, "screen_last.png"))
            return
        if self.bpp == 32:
            data = im.tobytes("raw", "BGRX")
        else:                                   # 16-bit RGB565
            from PIL import ImageChops
            r, g, b = im.split()
            hi = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
            lo = ImageChops.add(g.point(lambda v: (v << 3) & 0xE0), b.point(lambda v: v >> 3))
            data = Image.merge("LA", (lo, hi)).tobytes()
        row = self.w * self.bpp // 8
        if row == self.stride:
            self.fb.seek(0); self.fb.write(data)
        else:
            for y in range(self.h):
                self.fb.seek(y * self.stride); self.fb.write(data[y * row:(y + 1) * row])

    def show(self, title, lines=(), color=None, card=None, progress=None, stats=None, footer="", results=None):
        self.last_title = title
        if not self.ok:
            c = {self.GOOD: "32", self.BAD: "31", self.WARN: "33"}.get(color, "36")
            out = "\033[2J\033[H\033[1;37m  Modern Day SD Card Validator - RAM test mode\033[0m\n\n" + f"\033[1;{c}m  {title}\033[0m\n\n"
            out += "".join(f"  {l}\n" for l in lines)
            if progress is not None:
                out += "\n  [" + "#" * int(progress * 40) + "." * (40 - int(progress * 40)) + f"] {progress * 100:.0f}%\n"
            if stats:
                out += "\n  " + "   ".join(f"{k}: {v}" for k, v in stats) + "\n"
            if footer:
                out += f"\n  \033[33m{footer}\033[0m\n"
            sys.stdout.write(out); sys.stdout.flush()
            return
        W, H, u = self.w, self.h, self.u
        im = Image.new("RGB", (W, H), self.BG)
        d = ImageDraw.Draw(im)
        # header
        d.rectangle([0, 0, W, int(90 * u)], fill=(15, 22, 38))
        d.text((int(40 * u), int(24 * u)), "Modern Day SD Card Validator", font=self.F(36), fill=self.FG)
        d.text((W - int(40 * u), int(30 * u)), "RAM test mode · running from memory", font=self.F(26, False), fill=self.MUT, anchor="ra")
        top = int(140 * u)
        # card picture
        cx = int(60 * u)
        if card is not None:
            art = make_card_art(card, card.get("_verdict"), card.get("_grade"), scale=0.62 * u)
            im.paste(art, (cx, top), art)
            tx = cx + art.width + int(60 * u)
        else:
            tx = int(70 * u)
        # title + lines
        d.text((tx, top), title, font=self.F(62), fill=color or self.FG)
        y = top + int(100 * u)
        for l in lines:
            d.text((tx, y), l, font=self.F(32, False), fill=(205, 215, 232)); y += int(48 * u)
        if progress is not None:
            y += int(20 * u); bw = W - tx - int(70 * u)
            d.rounded_rectangle([tx, y, tx + bw, y + int(46 * u)], radius=int(23 * u), fill=(13, 20, 36))
            pw = max(int(46 * u), int(bw * min(1, progress)))
            d.rounded_rectangle([tx, y, tx + pw, y + int(46 * u)], radius=int(23 * u), fill=self.ACC)
            d.text((tx + bw, y + int(60 * u)), f"{progress * 100:.1f} %", font=self.F(34), fill=self.FG, anchor="ra")
            y += int(110 * u)
        if stats:
            bx = tx
            for k, v in stats:
                bwid = int(250 * u)
                d.rounded_rectangle([bx, y, bx + bwid, y + int(110 * u)], radius=int(16 * u), fill=self.PANEL)
                d.text((bx + int(20 * u), y + int(14 * u)), k, font=self.F(22, False), fill=self.MUT)
                d.text((bx + int(20 * u), y + int(46 * u)), str(v), font=self.F(38), fill=self.FG)
                bx += bwid + int(20 * u)
            y += int(140 * u)
        if results:
            d.text((tx, y), "Cards tested this session", font=self.F(28), fill=self.MUT); y += int(46 * u)
            for r in results[-6:]:
                col = self.GOOD if r["grade"] in ("A", "B") else self.BAD if r["grade"] == "F" else self.WARN
                d.ellipse([tx, y + int(8 * u), tx + int(22 * u), y + int(30 * u)], fill=col)
                d.text((tx + int(36 * u), y), r["line"], font=self.F(28, False), fill=self.FG); y += int(42 * u)
        if footer:
            d.rectangle([0, H - int(110 * u), W, H], fill=(15, 22, 38))
            d.text((W // 2, H - int(55 * u)), footer, font=self.F(34), fill=self.WARN, anchor="mm")
        self._blit(im)


def ram_mode_main(sim=None):
    """Runs as the whole system (PID 1) in RAM test mode."""
    sim = sim or os.environ.get("SDV_SIM_DIR")
    scr, led, keys = _RamScreen(sim), _Led(sim), _Keys(sim)
    mono0 = time.monotonic()

    def slot():
        if sim:
            try:
                with open(os.path.join(sim, "slot.json")) as f:
                    return json.load(f)
            except Exception:
                return {"present": False}
        return sd_slot_state()

    def wait(present, poll=0.5, cid=None):
        """Wait until a card is in (present=True) or out (present=False). When waiting for a card to
        leave, a different card showing up (a very quick swap) counts too."""
        while True:
            cur = slot()
            if bool(cur.get("present")) == present:
                break
            if not present and cid and (cur.get("sd_cid") or "").lower() != cid:
                break
            time.sleep(poll)
        time.sleep(1.0)            # let the card settle
        return slot()

    def boot_mount(rw):
        if sim:
            return os.path.join(sim, "boot")
        part = slot()["dev"] + "p1"
        try:
            _mount(part, "/mnt/boot", "vfat", ro=not rw)
        except OSError:
            _load_fat_modules()
            _mount(part, "/mnt/boot", "vfat", ro=not rw)
        return "/mnt/boot"

    def boot_umount():
        if not sim:
            _umount("/mnt/boot")

    settings, st = {}, slot()
    if st.get("present"):
        try:
            bd = boot_mount(False)
            with open(os.path.join(bd, RAM_SETTINGS)) as f:
                settings = json.load(f)
            boot_umount()
        except Exception:
            pass
    boot_cid = (settings.get("boot_cid") or st.get("sd_cid") or "").lower()
    passes, fmt = int(settings.get("passes", 1)), bool(settings.get("format", True))
    started = float(settings.get("started", 0) or 0)
    now = lambda: (started + time.monotonic() - mono0) if started else time.time()
    results, saved = [], []
    boot_card = {"brand": "BOOT CARD", "model": "keep it safe", "labeled_gb": std_size_gb(st.get("size", 0)), "color": "#2563eb"}
    if st.get("present"):
        led.set("slow")
        scr.show("You can take out your boot card now", [
            "This Pi is now running completely from memory.",
            "Your boot SD card isn't needed while testing. Put it somewhere safe.",
            "It's recognized by its chip serial and will never be erased."],
            color=scr.GOOD, card=boot_card, footer="Take out the boot SD card to continue")
        wait(False)
    n = 0
    while True:
        led.set("slow")
        scr.show("Insert an SD card to test", [
            "Every card you insert is erased and 100% tested: every single bit.",
            "Erasing only removes the card's data; it doesn't harm the card.",
            f"Passes per card: {passes}.   Cards tested so far: {len(results)}."],
            card={"brand": "?", "labeled_gb": 0, "color": "#33476b"},
            results=results, footer="Done? Put your boot card back in to save the results and restart")
        st = wait(True)
        cid = (st.get("sd_cid") or "").lower()
        if boot_cid and cid == boot_cid:
            keys.rescan(); keys.read()                      # forget old key presses
            led.set("slow")
            keep_going, t_end = False, time.monotonic() + 20
            while True:
                left = int(t_end - time.monotonic() + 0.99)
                if left <= 0:
                    break
                scr.show("Any more cards to test?", [
                    f"You've tested {len(results)} card(s) this session.",
                    "More to test?  Take the boot card back out (or press T).",
                    "All done?  Press ENTER, or just wait.",
                    f"Saving and restarting in {left} seconds…"],
                    color=scr.ACC, card=boot_card, results=results,
                    footer="Take the boot card out to keep testing  ·  ENTER = finish now")
                ks = []
                for _ in range(4):
                    time.sleep(0.25)
                    ks += keys.read()
                    if not slot().get("present"):
                        keep_going = True
                        break
                    if any(k in keys.ENTER + keys.YES for k in ks) or any(k in keys.T + keys.NO + keys.ESC for k in ks):
                        break
                if keep_going or any(k in keys.T + keys.NO + keys.ESC for k in ks):
                    keep_going = True
                    break
                if any(k in keys.ENTER + keys.YES for k in ks):
                    break
            if keep_going:
                if slot().get("present"):
                    scr.show("OK, let's keep testing", ["Take the boot card out, then insert the next card to test."],
                             color=scr.GOOD, card=boot_card, results=results, footer="Take out the boot card")
                    wait(False)
                continue
            led.set("on")
            scr.show("Boot card found: saving results", [f"Saving {len(results)} result(s) onto your boot card…"],
                     color=scr.ACC, card=boot_card)
            try:
                bd = boot_mount(True)
                os.makedirs(os.path.join(bd, RAM_RESULTS), exist_ok=True)
                for r in results:
                    if r["file"] in saved:
                        continue
                    with open(os.path.join(bd, RAM_RESULTS, r["file"]), "w") as f:
                        json.dump(r["data"], f)
                    saved.append(r["file"])
                boot_umount()
                os.sync()
                scr.show("All saved! Restarting…", [f"{len(results)} result(s) saved. The Pi now restarts into your normal system.",
                                                    "Open Modern Day SD Card Validator to see them in your catalog."],
                         color=scr.GOOD, card=boot_card, results=results)
                time.sleep(6)
                return results
            except Exception as e:
                led.set("sos")
                scr.show("Couldn't save to the boot card", [str(e)[:80], "Take the boot card out and put it back in to try again."],
                         color=scr.BAD, card=boot_card, results=results, footer="Take out the boot card")
                wait(False)
                continue
        info = {"brand": (st.get("manufacturer") or "Card").split(" (")[0].split(" /")[0], "model": st.get("sd_name", ""),
                "labeled_gb": std_size_gb(st.get("size", 0)), "color": guess_color((st.get("manufacturer") or "").split(" (")[0]) or "#1f2a44"}
        if not cid:
            led.set("sos")
            scr.show("This card can't be identified", ["Its chip serial couldn't be read, so it's skipped to be safe."],
                     color=scr.WARN, card=info, footer="Remove the card")
            wait(False)
            continue
        n += 1
        prog = os.path.join(sim or "/tmp", f"sdv_{n}.jsonl")
        open(prog, "w").close()
        t = threading.Thread(target=raw_test_main, args=(st["dev"], prog), kwargs={"passes": passes, "fmt": fmt}, daemon=True)
        t.start(); led.set("fast")
        pos, last, bad, removed, final, phase, t0 = 0, {}, 0, False, None, "Getting ready…", time.monotonic()
        while True:
            alive = t.is_alive()
            with open(prog) as f:
                f.seek(pos); chunk = f.read(); pos = f.tell()
            for line in chunk.splitlines():
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                if m["type"] == "progress":
                    last = m; phase = m["phase"]; bad = m.get("errors", bad)
                elif m["type"] == "note":
                    phase = m["msg"]
                elif m["type"] == "bad":
                    bad += 1
                elif m["type"] in ("done", "error"):
                    final = m
            if final is None and not removed and not slot().get("present"):
                removed = True
                open(prog + ".stop", "w").close()
            if not alive and final is not None:
                break
            if not alive and final is None:
                final = {"type": "error", "msg": "The test stopped unexpectedly."}
                break
            frac = last.get("done", 0) / max(1, last.get("total", 1))
            el = time.monotonic() - t0
            left = el / frac - el if frac > 0.003 else 0
            scr.show("Testing…", [phase, f"{info['brand']} {info['model']}  ·  {human(st.get('size', 0))}  ·  serial {st.get('sd_serial', '?')}"],
                     card=info, progress=frac,
                     stats=[("Speed now", f"{last.get('speed', 0):.1f} MB/s"), ("Bad data", f"{bad} MB"),
                            ("Time left", str(datetime.timedelta(seconds=int(left))))],
                     footer="Don't remove the card until it says DONE")
            time.sleep(1)
        if final["type"] == "done" and not final["result"].get("stopped"):
            removed = False
        if removed or final["type"] == "error" or final["result"].get("stopped"):
            led.set("sos")
            scr.show("Not finished", ["The card was removed before the test finished, so nothing was saved."
                                      if removed else final.get("msg", "The test stopped.")],
                     color=scr.WARN, card=info, footer="Remove the card")
            wait(False)
            continue
        res = final["result"]
        verdict, grade, score, notes = judge(res, {"labeled_gb": info["labeled_gb"]})
        info["_verdict"], info["_grade"] = verdict, grade
        ok = grade not in ("F", "?")
        stamp = datetime.datetime.fromtimestamp(now())
        line = f"{info['brand']} {info['model']} {info['labeled_gb']} GB: {verdict.split(' - ')[0]} (grade {grade})"
        card_meta = {k: st.get(k) for k in ("sd_cid", "sd_name", "sd_manfid", "sd_oemid", "sd_serial", "sd_date", "sd_hwrev",
                                             "sd_fwrev", "manufacturer", "size")}
        results.append({"grade": grade, "line": line, "file": f"{stamp:%Y%m%d_%H%M%S}_{st.get('sd_serial', n)}.json",
                        "data": {"version": 1, "tested_at": stamp.isoformat(timespec="seconds"), "tested_ts": now(), "card": card_meta,
                                 "meta": info, "result": res}})
        led.set("on" if ok else "sos")
        W, R = res["write"], res["read"]
        scr.show(("DONE: PASS" if ok else "DONE: " + verdict.split(" - ")[0]), [
            verdict, f"Write {W['avg']:.1f} MB/s · Read {R['avg']:.1f} MB/s · {human(res['verified_bytes'])} verified",
            f"Bad data: {res['bad_chunks']} MB" + (f" · Real size about {human(res.get('real_capacity') or 0)}" if res.get("fake") else "")],
            color=scr.GOOD if ok else scr.BAD, card=info, results=results,
            footer="Remove the card. Insert the next one, or put your boot card back to finish")
        wait(False, cid=cid)


# --------------------------------------------------------------------------
# Phone bridge: scan a QR code, take a photo of the label with your phone
# --------------------------------------------------------------------------
PHONE_PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Send a label photo</title><style>*{box-sizing:border-box}body{margin:0;background:#0a0f1a;color:#e8eef8;font:17px system-ui,sans-serif;text-align:center;padding:28px 18px}
h1{font-size:24px;margin:8px 0 6px}p{color:#9fb0c9}.b{display:block;width:100%;padding:22px;border:0;border-radius:18px;font-size:21px;font-weight:800;
background:linear-gradient(135deg,#2f7cf6,#2563eb);color:#fff;margin:22px 0}#st{font-size:18px;min-height:30px}img{max-width:100%;border-radius:14px;margin-top:10px}</style></head>
<body><div style="font-size:46px">&#128247;</div><h1>Photo of the SD card label</h1><p>Hold the card close, label facing the camera, in good light. Fill the screen with the card.</p>
<label class="b">&#128248; Take photo<input id="f" type="file" accept="image/*" capture="environment" hidden></label>
<div id="st"></div><img id="pv">
<script>
const st=document.getElementById('st');
document.getElementById('f').onchange=async e=>{const file=e.target.files[0];if(!file)return;st.textContent='Sending...';
 try{const img=await createImageBitmap(file);const s=Math.min(1,1800/Math.max(img.width,img.height));const c=document.createElement('canvas');
 c.width=Math.round(img.width*s);c.height=Math.round(img.height*s);c.getContext('2d').drawImage(img,0,0,c.width,c.height);
 const blob=await new Promise(r=>c.toBlob(r,'image/jpeg',.88));document.getElementById('pv').src=URL.createObjectURL(blob);
 const r=await fetch(location.pathname.replace(/\/$/,'')+'/photo',{method:'POST',body:blob});
 st.innerHTML=r.ok?'&#9989; Sent! Look at your computer.<br><small>You can take another one.</small>':'&#10060; The computer said no ('+r.status+')';}
 catch(err){st.textContent='&#10060; '+err.message;} e.target.value='';};
</script></body></html>"""


def lan_ip():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


class PhoneBridge:
    """Tiny web server on your Wi-Fi. The phone opens it from the QR code and uploads a photo."""
    def __init__(self, q):
        self.q, self.httpd, self.url = q, None, None

    def start(self):
        if self.httpd:
            return self.url
        import http.server
        q, token = self.q, uuid.uuid4().hex[:10]
        os.makedirs(PHOTO_DIR, exist_ok=True)

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="text/plain"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.split("?")[0].rstrip("/") != "/" + token:
                    return self._send(404, b"not found")
                q.put({"type": "phone_opened"})
                self._send(200, PHONE_PAGE.encode(), "text/html; charset=utf-8")

            def do_POST(self):
                if self.path != f"/{token}/photo":
                    return self._send(404, b"not found")
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 < n <= 25 * MiB:
                    return self._send(413, b"too big")
                data = self.rfile.read(n)
                path = os.path.join(PHOTO_DIR, f"phone_{datetime.datetime.now():%Y%m%d_%H%M%S}.jpg")
                with open(path, "wb") as f:
                    f.write(data)
                q.put({"type": "phone_photo", "path": path})
                self._send(200, b"ok")

        self.httpd = http.server.ThreadingHTTPServer(("0.0.0.0", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://{lan_ip()}:{self.httpd.server_address[1]}/{token}"
        return self.url

    def stop(self):
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception:
                pass
        self.httpd = self.url = None


def qr_image(text, box=8):
    try:
        import qrcode
    except Exception:
        return None
    qr = qrcode.QRCode(border=2, box_size=box, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")


# --------------------------------------------------------------------------
# Updates
# --------------------------------------------------------------------------
def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))) or (0,)


def check_update():
    """Returns (latest_version, new_source_text) or raises."""
    import urllib.request
    req = urllib.request.Request(RAW_BASE + "sd_validator.py", headers={"Cache-Control": "no-cache", "User-Agent": APP})
    with urllib.request.urlopen(req, timeout=15) as r:
        text = r.read().decode("utf-8")
    m = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    if not m:
        raise RuntimeError("Couldn't find a version number in the download.")
    return m.group(1), text


def install_update(text):
    compile(text, "sd_validator.py", "exec")          # refuse broken downloads
    me = os.path.abspath(__file__)
    shutil.copy2(me, me + ".bak")
    tmp = me + ".new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, me)
    return me


# --------------------------------------------------------------------------
# Community sharing (full bit-by-bit tests only)
# --------------------------------------------------------------------------
def shareable(res):
    """Public-database rule: only finished destructive whole-card tests can be shared."""
    return bool(res.get("full_test") and res.get("source") == "raw" and not res.get("stopped"))


def share_check(payload):
    """Fingerprint of the payload; the GitHub bot rejects hand-edited entries."""
    body = {k: v for k, v in payload.items() if k != "check"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def build_share(row, res):
    r = dict(row)
    try:
        info = json.loads(r.get("card_info_json") or "{}")
    except Exception:
        info = {}
    f = lambda v, n=1: round(float(v or 0), n)
    iops = res.get("iops") or {}
    p = {
        "schema": 1, "app": APP, "app_version": VERSION, "test_id": r.get("test_id") or res.get("test_id"),
        "tested_on": (r.get("tested_at") or "")[:10],
        "brand": (r.get("brand") or "").strip()[:40], "model": (r.get("model") or "").strip()[:40],
        "labeled_gb": f(r.get("labeled_gb"), 1), "claimed_class": r.get("claimed_class") or "Unknown",
        "claimed_app": r.get("claimed_app") or "", "color": r.get("color") or "#1f2a44",
        "bought_at": (r.get("bought_at") or "").strip()[:40], "price": (r.get("price") or "").strip()[:20],
        "card_type": r.get("card_type") or "", "chip_maker": info.get("manufacturer", ""),
        "chip_name": info.get("sd_name", ""), "chip_date": info.get("sd_date", ""),
        "reader": (f"{info.get('reader_vendor', '')} {info.get('reader_model', '')}").strip(),
        "os": platform.system(), "fs_type": r.get("fs_type") or "",
        "shows_gb": f((r.get("fs_total") or 0) / 1e9, 2), "free_gb": f(res.get("fs_free_start", 0) / 1e9, 2),
        "written_gb": f(res.get("written_bytes", 0) / 1e9, 2), "verified_gb": f(res.get("verified_bytes", 0) / 1e9, 2),
        "coverage": f(res.get("coverage", 0), 4), "bad_mib": int(res.get("bad_chunks", 0)),
        "bit_errors": int(res.get("bit_errors", 0)), "fake": bool(res.get("fake")),
        "real_gb": f((res.get("real_capacity") or 0) / 1e9, 2),
        "write_avg": f(res["write"]["avg"]), "write_sustained": f(res["write"]["sustained"]),
        "write_min": f(res["write"]["min"]), "write_max": f(res["write"]["max"]),
        "read_avg": f(res["read"]["avg"]), "read_min": f(res["read"]["min"]), "read_max": f(res["read"]["max"]),
        "iops_read": int(iops.get("read") or 0), "iops_write": int(iops.get("write") or 0),
        "app_rating": iops.get("rating", "Not tested"), "speed_rating": r.get("speed_rating") or "",
        "passes": int(res.get("passes_done", 0)), "duration_min": f(res.get("duration", 0) / 60, 1),
        "verdict": r.get("verdict") or "", "grade": r.get("grade") or "", "score": r.get("score"),
        "full_test": bool(res.get("full_test")), "mode": res.get("mode", ""), "destructive": res.get("source") == "raw",
        "card_uid": hashlib.sha256(("flashstd:" + r["card_uid"]).encode()).hexdigest()[:16] if r.get("card_uid") else "",
        "uid_source": r.get("uid_source") or "",
        "source": res.get("source") or "",
    }
    p["check"] = share_check(p)
    return p


def fetch_public_rows(timeout=10):
    """The public database right now (tries the website, then GitHub directly)."""
    import urllib.request
    for url in (COMMUNITY_PAGE + "cards.json?t=" + str(int(time.time())), RAW_BASE + "docs/cards.json"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": APP})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                rows = json.loads(r.read().decode("utf-8"))
            if isinstance(rows, list):
                return rows
        except Exception:
            continue
    return None


def find_share_issue(test_id, timeout=10):
    """The GitHub post a test was shared in, even before the website catches up."""
    import urllib.request
    if not re.fullmatch(r"[0-9a-f]{32}", test_id or ""):
        return None
    url = ("https://api.github.com/search/issues?q=" + urllib.parse.quote(f"repo:{COMMUNITY_REPO} {test_id} in:body") + "&per_page=5")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": APP, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            items = json.loads(r.read().decode("utf-8")).get("items") or []
        for it in items:
            if (it.get("title") or "").startswith("[card-result]"):
                return int(it["number"])
    except Exception:
        pass
    return None


def removal_url(rows):
    """Ready-made post asking the bot to take these tests out of the public database."""
    names = ", ".join(f"{r['brand'] or 'Card'} {r['model'] or ''} {(r['labeled_gb'] or 0):g} GB".replace("  ", " ") for r in rows[:3])
    title = f"[card-remove] {names}" + (f" +{len(rows) - 3} more" if len(rows) > 3 else "")
    body = ("Sent from **Modern Day SD Card Validator**.\n\n"
            "👉 Press **Create** to remove these tests from the community database. "
            "Only the database owner can remove tests; anyone else's request goes to the owner for review.\n\n"
            "```json\n" + json.dumps({"remove": [r["test_id"] for r in rows]}, indent=1) + "\n```\n")
    return (f"https://github.com/{COMMUNITY_REPO}/issues/new?title=" + urllib.parse.quote(title[:200])
            + "&body=" + urllib.parse.quote(body))


def share_photo_copies(row, limit=4):
    """Copies of a card's photos that are safe to post: smaller, and with location and camera info removed."""
    out = []
    if not HAVE_PIL:
        return out
    d = os.path.join(CATALOG_DIR, "share_photos")
    os.makedirs(d, exist_ok=True)
    for f in os.listdir(d):                     # only the current card's photos in this folder
        try:
            os.remove(os.path.join(d, f))
        except OSError:
            pass
    name = "".join(ch for ch in (row["nickname"] or row["brand"] or "card") if ch.isalnum() or ch in "-_ ")[:30].strip() or "card"
    for n, src in enumerate([p for p in row_photos(row) if os.path.exists(p)][:limit], 1):
        try:
            im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
            im.thumbnail((1600, 1600))
            clean = Image.new("RGB", im.size); clean.paste(im)          # fresh picture: no hidden info carried over
            dst = os.path.join(d, f"{name} photo {n}.jpg".replace(" ", "_"))
            clean.save(dst, "JPEG", quality=88)
            out.append(dst)
        except Exception:
            pass
    return out


def share_url(payload):
    gb = payload["labeled_gb"]
    size = f"{gb:g} GB" if gb else "? GB"
    word = payload["verdict"].split(" - ")[0]
    title = f"[card-result] {payload['brand']} {payload['model']} {size} - {word} (grade {payload['grade']})".replace("  ", " ")
    body = ("Sent from **Modern Day SD Card Validator** after a **full bit-by-bit test**.\n\n"
            "👉 Just press **Create** / **Submit new issue**. A bot checks the result and adds it to the "
            f"[community card database]({COMMUNITY_PAGE}) within a minute or two.\n\n"
            f"**{payload['brand']} {payload['model']} {size}** · {payload['verdict']} · grade {payload['grade']}  \n"
            f"Write {payload['write_avg']} MB/s · Read {payload['read_avg']} MB/s · "
            f"verified {payload['verified_gb']} GB · bad {payload['bad_mib']} MiB\n\n"
            "📷 **Add a photo of the card:** drag it into this box (above or below the result block) and wait for it "
            "to upload, then press Create.\n\n"
            "<details><summary>Test data (please don't edit: edited results are rejected)</summary>\n\n"
            "```json\n" + json.dumps(payload, indent=1) + "\n```\n\n</details>\n")
    return (f"https://github.com/{COMMUNITY_REPO}/issues/new?title=" + urllib.parse.quote(title)
            + "&body=" + urllib.parse.quote(body))


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
BG, PANEL, FG, MUTED, ACC, GREEN, RED, ORANGE = "#0f1420", "#171e2d", "#e4e9f2", "#8b97ab", "#4ea1ff", "#3ccf7a", "#e04545", "#e0a030"


def open_path(p):
    try:
        if IS_WIN:
            os.startfile(p)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
    except Exception:
        webbrowser.open("file://" + os.path.abspath(p))


def record_test(catalog, res, meta, info, photos=(), now=None, host=None):
    """Saves a finished test to the catalog with its picture and report. Returns (rid, row, verdict, grade, score, notes)."""
    verdict, grade, score, notes = judge(res, meta)
    uid_src, uid = card_uid(info)
    if uid and not meta.get("nickname"):
        prev = catalog.last_for_uid(uid)
        meta["nickname"] = (prev["nickname"] if prev and prev["nickname"] else
                            f"{meta.get('brand') or 'Card'} {meta.get('labeled_gb') or ''}GB #{hashlib.sha256(uid.encode()).hexdigest()[:4].upper()}")
    now = now or datetime.datetime.now()
    stamp = now.strftime("%Y%m%d_%H%M%S")
    safe = "".join(ch for ch in (meta["nickname"] or meta["brand"] or "card") if ch.isalnum() or ch in "-_")[:30] or "card"
    base = f"{stamp}_{safe}"
    saved = []
    for n, src in enumerate([p for p in photos if os.path.exists(p)], 1):
        dst = os.path.join(PHOTO_DIR, f"{base}_photo{n}" + (".jpg" if HAVE_PIL else os.path.splitext(src)[1]))
        try:
            if HAVE_PIL:
                im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
                im.thumbnail((1400, 1400)); im.save(dst, quality=88)
            else:
                shutil.copy2(src, dst)
            saved.append(dst)
        except Exception:
            pass
    photo = saved[0] if saved else None
    art = None
    if HAVE_PIL:
        art = os.path.join(PHOTO_DIR, base + "_card.png")
        try:
            make_card_art(meta, verdict, grade, out=art)
        except Exception:
            art = None
    report = os.path.join(REPORT_DIR, base + ".html")
    iops = res.get("iops") or {}
    cid = info.get("sd_cid", "")
    row = {"tested_at": now.strftime("%Y-%m-%d %H:%M"), **{k: meta[k] for k in ("nickname", "brand", "model", "labeled_gb",
           "claimed_class", "claimed_app", "color", "notes", "bought_at", "price")},
           "card_info_json": json.dumps(info), "test_id": res.get("test_id"), "card_uid": uid, "uid_source": uid_src, "full_test": int(bool(res.get("full_test"))),
           "card_type": card_type_for(meta["labeled_gb"] or res["fs_total"] / 1e9), "cid": cid,
           "manufacturer": info.get("manufacturer", ""), "fs_label": info.get("fs_label", ""),
           "fs_type": info.get("fs_type", ""), "fs_total": res["fs_total"], "tested_bytes": res.get("written_bytes", 0),
           "verified_bytes": res["verified_bytes"], "bad_mib": res["bad_chunks"], "bit_errors": res["bit_errors"],
           "real_capacity": res.get("real_capacity"),
           "write_avg": res["write"]["avg"], "write_min": res["write"]["min"], "write_sustained": res["write"]["sustained"],
           "write_max": res["write"]["max"], "read_avg": res["read"]["avg"], "read_min": res["read"]["min"],
           "read_max": res["read"]["max"], "iops_read": iops.get("read"), "iops_write": iops.get("write"),
           "speed_rating": speed_rating(res["write"]["sustained"]) if res.get("written_bytes") else "-",
           "app_rating": iops.get("rating", "Not tested"), "passes": res["passes_done"], "duration": res.get("duration", 0),
           "verdict": verdict, "grade": grade, "score": score, "photo_path": photo, "photos_json": json.dumps(saved), "art_path": art,
           "report_path": report, "host": host or f"{platform.node()} ({platform.system()} {platform.machine()})",
           "result_json": json.dumps({k: v for k, v in res.items() if k not in ("write_samples", "read_samples")})}
    rid = catalog.add(row)
    hist = catalog.history(meta["nickname"], cid, uid)
    try:
        build_report(row, res, meta, info, notes, hist, report)
    except Exception as e:
        notes.append(f"(Report could not be written: {e})")
    return rid, row, verdict, grade, score, notes


def update_record(catalog, rid, fields, new_photos=(), photos_keep=None):
    """Applies edits (name, label, color, notes, photos) to a saved test, then redoes its verdict, picture and report."""
    r = dict(catalog.get(rid))
    r.update(fields)
    res = json.loads(r.get("result_json") or "{}")
    info = json.loads(r.get("card_info_json") or "{}")
    meta = {k: r.get(k) or "" for k in ("nickname", "brand", "model", "claimed_class", "claimed_app", "color", "notes",
                                         "bought_at", "price")}
    meta["labeled_gb"] = float(r.get("labeled_gb") or 0)
    photos = list(row_photos(r) if photos_keep is None else photos_keep)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    for n, src in enumerate(new_photos, 1):
        dst = os.path.join(PHOTO_DIR, f"{stamp}_{rid}_photo{n}" + (".jpg" if HAVE_PIL else os.path.splitext(src)[1]))
        try:
            if HAVE_PIL:
                im = ImageOps.exif_transpose(Image.open(src)).convert("RGB")
                im.thumbnail((1400, 1400)); im.save(dst, quality=88)
            else:
                shutil.copy2(src, dst)
            photos.append(dst)
        except Exception:
            pass
    upd = dict(fields)
    upd.update(photos_json=json.dumps(photos), photo_path=photos[0] if photos else None)
    if res.get("write"):
        verdict, grade, score, notes = judge(res, meta)
        upd.update(verdict=verdict, grade=grade, score=score,
                   card_type=card_type_for(meta["labeled_gb"] or res.get("fs_total", 0) / 1e9))
        if HAVE_PIL:
            art = r.get("art_path") or os.path.join(PHOTO_DIR, f"{stamp}_{rid}_card.png")
            try:
                make_card_art(meta, verdict, grade, out=art)
                upd["art_path"] = art
            except Exception:
                pass
        catalog.update(rid, **upd)
        r.update(upd)
        rp = r.get("report_path") or os.path.join(REPORT_DIR, f"{stamp}_{rid}.html")
        try:
            build_report(r, res, meta, info, notes, catalog.history(meta["nickname"], r.get("cid") or "", r.get("card_uid") or ""), rp)
            if rp != r.get("report_path"):
                catalog.update(rid, report_path=rp)
        except Exception:
            pass
    else:
        catalog.update(rid, **upd)


def auto_crop_box(im):
    """Finds the SD card in a photo: the biggest thing that stands out from the background.
    Returns (left, top, right, bottom) in the picture's pixels, or None."""
    if not HAVE_PIL:
        return None
    from PIL import ImageChops, ImageFilter
    sm = im.convert("RGB").copy(); sm.thumbnail((220, 220))
    W, H = sm.size
    if W < 20 or H < 20:
        return None
    px = sm.load()
    edge = [px[x, y] for x in range(W) for y in (0, 1, H - 2, H - 1)] + [px[x, y] for y in range(H) for x in (0, 1, W - 2, W - 1)]
    bg = tuple(sorted(c[i] for c in edge)[len(edge) // 2] for i in range(3))
    diff = ImageChops.difference(sm.filter(ImageFilter.GaussianBlur(1)), Image.new("RGB", sm.size, bg))
    r, g, b = diff.split()
    d = ImageChops.lighter(ImageChops.lighter(r, g), b)
    # how much the border itself varies (shadows, uneven light) sets the threshold
    dpx = d.load()
    bvals = sorted(dpx[x, y] for x in range(W) for y in (0, H - 1)) + sorted(dpx[x, y] for y in range(H) for x in (0, W - 1))
    bvals.sort()
    thr = max(28, bvals[int(len(bvals) * 0.9)] + 12)
    mask = d.point(lambda v: 255 if v > thr else 0).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5))
    m = mask.load()
    seen = bytearray(W * H)
    best = None
    for sy in range(H):
        for sx in range(W):
            if m[sx, sy] and not seen[sy * W + sx]:
                stack = [(sx, sy)]; seen[sy * W + sx] = 1
                n = 0; x0 = x1 = sx; y0 = y1 = sy
                while stack:
                    x, y = stack.pop(); n += 1
                    x0 = min(x0, x); x1 = max(x1, x); y0 = min(y0, y); y1 = max(y1, y)
                    for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                        if 0 <= nx < W and 0 <= ny < H and m[nx, ny] and not seen[ny * W + nx]:
                            seen[ny * W + nx] = 1; stack.append((nx, ny))
                if not best or n > best[0]:
                    best = (n, x0, y0, x1, y1)
    if not best:
        return None
    n, x0, y0, x1, y1 = best
    area = (x1 - x0 + 1) * (y1 - y0 + 1)
    if n < W * H * 0.02 or area > W * H * 0.97:
        return None
    sc = im.width / W
    pad = 0.04 * max(x1 - x0, y1 - y0)
    return (max(0, int((x0 - pad) * sc)), max(0, int((y0 - pad) * sc)),
            min(im.width, int((x1 + 1 + pad) * sc)), min(im.height, int((y1 + 1 + pad) * sc)))


def import_ram_results(catalog):
    """Adds tests done in Pi RAM test mode (saved on the boot card) to the catalog. Returns how many were new."""
    bd = boot_dir()
    if not bd or not os.path.isdir(os.path.join(bd, RAM_RESULTS)):
        return []
    have = {r["test_id"] for r in catalog.all() if r["test_id"]}
    new = []
    for fn in sorted(os.listdir(os.path.join(bd, RAM_RESULTS))):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(bd, RAM_RESULTS, fn)) as f:
                d = json.load(f)
            res, card = d["result"], d.get("card") or {}
            if res.get("test_id") in have:
                continue
            m = d.get("meta") or {}
            meta = {"nickname": "", "brand": m.get("brand") or "", "model": m.get("model") or "", "labeled_gb": m.get("labeled_gb") or 0,
                    "claimed_class": "", "claimed_app": "", "color": m.get("color") or "#1f2a44", "bought_at": "", "price": "",
                    "notes": "Tested in Pi RAM test mode (built-in SD slot)."}
            info = {k: v for k, v in card.items() if v is not None}
            info["sd_path"] = "Pi built-in SD slot (RAM test mode)"
            when = (datetime.datetime.fromtimestamp(d["tested_ts"]) if d.get("tested_ts") else
                    datetime.datetime.fromisoformat(d.get("tested_at")))
            rid = record_test(catalog, res, meta, info, (), now=when,
                              host=f"{platform.node()} (Pi RAM test mode)")[0]
            have.add(res.get("test_id"))
            new.append(rid)
        except Exception:
            continue
    return new


class App(tk.Tk if tk else object):
    def __init__(self):
        super().__init__()
        self.title(f"{APP} {VERSION}")
        self.configure(bg=BG)
        self.geometry("1180x870")
        self.minsize(1000, 800)
        self.catalog = Catalog()
        self.q = queue.Queue()
        self.engine = None
        self.photo_src = None
        self.color = "#1f2a44"
        self.last_report = None
        self.last_rid = None
        self.photos = []
        self._gidx = {}
        self._draft_ready = False
        self._auto_gb = None
        self._color_user = False
        self._imgrefs = {}
        self._art_job = None
        self._style()
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=10, pady=(8, 0))
        tk.Label(top, text="💾 " + APP, bg=BG, fg=FG, font=("TkDefaultFont", 13, "bold")).pack(side="left")
        self.upd_btn = ttk.Button(top, text="⟳ Check for updates", command=lambda: self.update_app(ask=True))
        self.upd_btn.pack(side="right")
        self.ver_lbl = tk.Label(top, text=f"Version {VERSION}", bg=BG, fg=MUTED)
        self.ver_lbl.pack(side="right", padx=10)
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.nb = nb
        self.tab_test = ttk.Frame(nb, style="Bg.TFrame")
        self.tab_cat = ttk.Frame(nb, style="Bg.TFrame")
        nb.add(self.tab_test, text="  Test a card  ")
        nb.add(self.tab_cat, text="  Card catalog  ")
        self._build_test()
        self._build_catalog()
        if not IS_WIN and is_pi():
            self.tab_pi = ttk.Frame(nb, style="Bg.TFrame")
            nb.add(self.tab_pi, text="  🍓 Pi SD slot  ")
            self._build_pi()
        self.refresh_drives()
        self.refresh_catalog()
        self.update_art()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self.poll)
        self.bridge = PhoneBridge(self.q)
        self.load_draft()
        self.after(1500, self.import_ram)
        self.after(4000, lambda: self.update_app(ask=False))
        self.public = []
        self.after(2500, lambda: self.sync_public(silent=True))

    # ---------------------------------------------------------------- style
    def _style(self):
        st = ttk.Style(self)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor="#2a3447",
                     lightcolor=PANEL, darkcolor=PANEL, font=("Segoe UI", 10) if IS_WIN else ("DejaVu Sans", 10))
        st.configure("Bg.TFrame", background=BG)
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("Panel.TLabel", background=PANEL, foreground=FG)
        st.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
        st.configure("TNotebook", background=BG, borderwidth=0)
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(14, 6))
        st.map("TNotebook.Tab", background=[("selected", "#24304a")], foreground=[("selected", FG)])
        st.configure("TButton", background="#24304a", foreground=FG, padding=(10, 5), borderwidth=0)
        st.map("TButton", background=[("active", "#2f3e5f"), ("disabled", "#1b2233")], foreground=[("disabled", "#566")])
        st.configure("Go.TButton", background="#2563eb", font=("TkDefaultFont", 11, "bold"), padding=(16, 8))
        st.map("Go.TButton", background=[("active", "#3b7bff"), ("disabled", "#1b2233")])
        st.configure("Stop.TButton", background="#7f1d1d", padding=(16, 8))
        st.map("Stop.TButton", background=[("active", "#a32626"), ("disabled", "#1b2233")])
        st.configure("TEntry", fieldbackground="#0d1220", foreground=FG, insertcolor=FG)
        st.configure("TCombobox", fieldbackground="#0d1220", foreground=FG, background="#24304a", arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", "#0d1220")], foreground=[("readonly", FG)])
        self.option_add("*TCombobox*Listbox.background", "#0d1220")
        self.option_add("*TCombobox*Listbox.foreground", FG)
        st.configure("TCheckbutton", background=PANEL, foreground=FG)
        st.map("TCheckbutton", background=[("active", PANEL)])
        st.configure("TRadiobutton", background=PANEL, foreground=FG)
        st.map("TRadiobutton", background=[("active", PANEL)])
        st.configure("TSpinbox", fieldbackground="#0d1220", foreground=FG, arrowcolor=FG, background="#24304a")
        st.configure("Horizontal.TProgressbar", troughcolor="#0d1220", background=ACC, thickness=18)
        st.configure("Treeview", background="#0d1220", fieldbackground="#0d1220", foreground=FG, rowheight=26)
        st.configure("Treeview.Heading", background="#24304a", foreground=FG)
        st.map("Treeview", background=[("selected", "#2a4a80")])
        st.configure("TLabelframe", background=PANEL, bordercolor="#2a3447")
        st.configure("TLabelframe.Label", background=PANEL, foreground=ACC)

    # ------------------------------------------------------------ test tab
    def _build_test(self):
        t = self.tab_test
        t.columnconfigure(0, weight=0); t.columnconfigure(1, weight=1); t.rowconfigure(0, weight=1)
        left = ttk.Frame(t, style="Panel.TFrame", padding=12)
        left.grid(row=0, column=0, sticky="nsw", padx=(0, 10))
        right = ttk.Frame(t, style="Panel.TFrame", padding=12)
        right.grid(row=0, column=1, sticky="nsew")

        # 1. card
        f1 = ttk.LabelFrame(left, text=" 1. Pick the SD card ", padding=8)
        f1.pack(fill="x")
        self.drive_var = tk.StringVar()
        self.drive_cb = ttk.Combobox(f1, textvariable=self.drive_var, width=46, state="readonly")
        self.drive_cb.grid(row=0, column=0, columnspan=3, sticky="we")
        self.drive_cb.bind("<<ComboboxSelected>>", lambda e: self.on_drive())
        ttk.Button(f1, text="Refresh", command=self.refresh_drives).grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Button(f1, text="Browse folder…", command=self.browse).grid(row=1, column=1, sticky="w", pady=(6, 0), padx=6)
        self.scan_btn = ttk.Button(f1, text="🔍 Scan card", style="Go.TButton", command=self.scan)
        self.scan_btn.grid(row=1, column=2, sticky="e", pady=(6, 0))
        self.info_lbl = ttk.Label(f1, text="", style="Muted.TLabel", wraplength=360, justify="left")
        self.info_lbl.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # 2. describe
        f2 = ttk.LabelFrame(left, text=" 2. Describe it (goes in the catalog) ", padding=8)
        f2.pack(fill="x", pady=8)
        row = ttk.Frame(f2, style="Panel.TFrame"); row.pack(fill="x")
        form = ttk.Frame(row, style="Panel.TFrame"); form.pack(side="left", fill="x", expand=True)
        self.v = {k: tk.StringVar() for k in ("nickname", "brand", "model", "labeled_gb", "notes", "bought_at", "price")}
        self.v["claimed_class"] = tk.StringVar(value="Unknown")
        self.v["claimed_app"] = tk.StringVar(value=APP_OPTIONS[0])
        lab = [("Nickname", "nickname"), ("Brand", "brand"), ("Model / line", "model"), ("Label size (GB)", "labeled_gb")]
        for i, (txt, key) in enumerate(lab):
            ttk.Label(form, text=txt, style="Panel.TLabel").grid(row=i, column=0, sticky="w", pady=2)
            if key in ("brand", "model"):
                e = self.remember_entry(form, self.v[key], key, 20, brand_var=self.v["brand"] if key == "model" else None)
                e.bind("<<ComboboxSelected>>", lambda ev: self.schedule_art())
            else:
                e = ttk.Entry(form, textvariable=self.v[key], width=20)
            e.grid(row=i, column=1, sticky="we", pady=2)
            e.bind("<KeyRelease>", lambda ev: self.schedule_art(), add="+")
        ttk.Label(form, text="Label speed", style="Panel.TLabel").grid(row=4, column=0, sticky="w", pady=2)
        cb = ttk.Combobox(form, textvariable=self.v["claimed_class"], values=CLAIM_OPTIONS, width=17, state="readonly")
        cb.grid(row=4, column=1, sticky="w"); cb.bind("<<ComboboxSelected>>", lambda e: self.schedule_art())
        ttk.Label(form, text="App class", style="Panel.TLabel").grid(row=5, column=0, sticky="w", pady=2)
        cb2 = ttk.Combobox(form, textvariable=self.v["claimed_app"], values=APP_OPTIONS, width=17, state="readonly")
        cb2.grid(row=5, column=1, sticky="w"); cb2.bind("<<ComboboxSelected>>", lambda e: self.schedule_art())
        ttk.Label(form, text="Card color", style="Panel.TLabel").grid(row=6, column=0, sticky="w", pady=2)
        self.color_btn = tk.Button(form, text="      ", bg=self.color, relief="flat", command=self.pick_color, width=6)
        self.color_btn.grid(row=6, column=1, sticky="w", pady=2)
        for i, (txt, key) in enumerate((("Bought at", "bought_at"), ("Price paid", "price"), ("Notes", "notes"))):
            ttk.Label(form, text=txt, style="Panel.TLabel").grid(row=7 + i, column=0, sticky="w", pady=2)
            e = (self.remember_entry(form, self.v[key], key, 20) if key == "bought_at" else
                 self.price_entry(form, self.v[key], 20) if key == "price" else ttk.Entry(form, textvariable=self.v[key], width=20))
            e.grid(row=7 + i, column=1, sticky="we", pady=2)

        pic = ttk.Frame(row, style="Panel.TFrame"); pic.pack(side="left", padx=(10, 0))
        self.pic_canvas = tk.Canvas(pic, width=130, height=175, bg="#0d1220", highlightthickness=0)
        self.pic_canvas.pack()
        ttk.Button(pic, text="Add photo…", command=self.add_photo).pack(fill="x", pady=(4, 0))
        self.cam_btn = ttk.Button(pic, text="Webcam snap", command=self.webcam)
        self.cam_btn.pack(fill="x", pady=(4, 0))
        ttk.Button(pic, text="📱 Phone photo", command=self.phone_photo).pack(fill="x", pady=(4, 0))
        prow = ttk.Frame(pic, style="Panel.TFrame"); prow.pack(fill="x", pady=(4, 0))
        ttk.Button(prow, text="✂ Crop", width=7, command=self.crop_test_photo).pack(side="left", fill="x", expand=True)
        ttk.Button(prow, text="Clear", width=6, command=self.clear_photo).pack(side="left", fill="x", expand=True, padx=(4, 0))

        # 3. options
        f3 = ttk.LabelFrame(left, text=" 3. Test options ", padding=8)
        f3.pack(fill="x")
        self.mode = tk.StringVar(value="full")
        ttk.Radiobutton(f3, text="Full test – every bit of free space (finds fakes)", variable=self.mode, value="full").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(f3, text="Quick test – first", variable=self.mode, value="quick").grid(row=1, column=0, sticky="w")
        self.quick_gb = tk.StringVar(value="4")
        ttk.Spinbox(f3, from_=1, to=2000, textvariable=self.quick_gb, width=6).grid(row=1, column=1, sticky="w")
        ttk.Label(f3, text="GB", style="Panel.TLabel").grid(row=1, column=2, sticky="w")
        ttk.Label(f3, text="Passes (durability / endurance)", style="Panel.TLabel").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.passes = tk.StringVar(value="1")
        ttk.Spinbox(f3, from_=1, to=50, textvariable=self.passes, width=6).grid(row=2, column=1, sticky="w", pady=(6, 0))
        self.do_iops = tk.BooleanVar(value=True)
        self.do_clean = tk.BooleanVar(value=True)
        ttk.Checkbutton(f3, text="4K random test (A1/A2 rating)", variable=self.do_iops).grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(f3, text="Delete test files when done", variable=self.do_clean).grid(row=4, column=0, columnspan=3, sticky="w")
        self.do_destroy = tk.BooleanVar(value=False)
        tk.Checkbutton(f3, text="⚠ Full-card test (erases the card's data, NOT harmful), 100% tested", variable=self.do_destroy,
                       bg=PANEL, fg="#ff8a8a", selectcolor="#0d1220", activebackground=PANEL, activeforeground="#ffaaaa",
                       command=self._destroy_toggled).grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.settings = load_settings()
        self.auto_share = tk.BooleanVar(value=self.settings.get("auto_share", True))
        ttk.Checkbutton(f3, text="☁ Sync destructive-test results with the public database",
                        variable=self.auto_share, command=self._save_settings).grid(row=5, column=0, columnspan=3, sticky="w")

        bt = ttk.Frame(left, style="Panel.TFrame"); bt.pack(fill="x", pady=(10, 0))
        self.start_btn = ttk.Button(bt, text="▶  Start test", style="Go.TButton", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(bt, text="■  Stop", style="Stop.TButton", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=8)
        self.safe_note = ttk.Label(left, text="Your files on the card are not touched.\nOnly free space is used for test files.",
                                   style="Muted.TLabel")
        self.safe_note.pack(anchor="w", pady=(8, 0))


        # right: live view
        right.columnconfigure(0, weight=1)
        self.phase_lbl = tk.Label(right, text="Ready.", bg=PANEL, fg=FG, font=("TkDefaultFont", 16, "bold"), anchor="w")
        self.phase_lbl.grid(row=0, column=0, sticky="we")
        self.pbar = ttk.Progressbar(right, maximum=1000)
        self.pbar.grid(row=1, column=0, sticky="we", pady=6)
        stats = ttk.Frame(right, style="Panel.TFrame"); stats.grid(row=2, column=0, sticky="we")
        self.live = {}
        for i, (k, t_) in enumerate((("speed", "Speed now"), ("done", "Progress"), ("eta", "Time left"), ("errors", "Bad data"))):
            box = tk.Frame(stats, bg="#0d1220", padx=12, pady=6)
            box.grid(row=0, column=i, sticky="we", padx=(0 if i == 0 else 6, 0))
            stats.columnconfigure(i, weight=1)
            tk.Label(box, text=t_, bg="#0d1220", fg=MUTED).pack(anchor="w")
            lb = tk.Label(box, text="–", bg="#0d1220", fg=FG, font=("TkDefaultFont", 15, "bold"))
            lb.pack(anchor="w")
            self.live[k] = lb
        self.graph = tk.Canvas(right, height=250, bg="#0b0f19", highlightthickness=0)
        self.graph.grid(row=3, column=0, sticky="nsew", pady=8)
        right.rowconfigure(3, weight=1)
        self.graph.bind("<Configure>", lambda e: self.draw_graph())
        res = ttk.Frame(right, style="Panel.TFrame"); res.grid(row=4, column=0, sticky="nsew")
        right.rowconfigure(4, weight=1)
        res.columnconfigure(0, weight=1)
        self.result_txt = tk.Text(res, height=12, bg="#0d1220", fg=FG, relief="flat", wrap="word",
                                  insertbackground=FG, padx=10, pady=8)
        self.result_txt.grid(row=0, column=0, sticky="nsew")
        res.rowconfigure(0, weight=1)
        self.result_txt.tag_configure("big", font=("TkDefaultFont", 14, "bold"))
        self.result_txt.tag_configure("good", foreground=GREEN)
        self.result_txt.tag_configure("bad", foreground=RED)
        self.result_txt.tag_configure("warn", foreground=ORANGE)
        self.result_txt.tag_configure("muted", foreground=MUTED)
        rb = ttk.Frame(right, style="Panel.TFrame"); rb.grid(row=5, column=0, sticky="we", pady=(8, 0))
        self.report_btn = ttk.Button(rb, text="Open full report", command=lambda: self.last_report and open_path(self.last_report), state="disabled")
        self.report_btn.pack(side="left")
        ttk.Button(rb, text="Open catalog folder", command=lambda: open_path(CATALOG_DIR)).pack(side="left", padx=8)
        self.share_btn = ttk.Button(rb, text="⬆ Share with community", state="disabled",
                                    command=lambda: self.last_rid and self.share(self.last_rid, ask=True))
        self.share_btn.pack(side="left")
        ttk.Button(rb, text="🌐 Community database", command=lambda: webbrowser.open(COMMUNITY_PAGE)).pack(side="right")
        self.result_txt.insert("end", "How to use:\n", "big")
        self.result_txt.insert("end", "1. Put the SD card in a card reader and pick it at the top left.\n"
                               "2. Type in what the label says (brand, size, speed marks). Add a photo if you like –\n"
                               "   otherwise a picture of the card is drawn from what you typed.\n"
                               "3. Press Start. A full test of a 64 GB card takes roughly 15–60 minutes.\n\n"
                               "When it finishes, the result, picture and report are saved to the Card catalog tab.\n", "muted")
        if not HAVE_PIL:
            self.result_txt.insert("end", "\nTip: install Pillow (pip install pillow) to get card pictures.\n", "warn")
        self.w_pts, self.r_pts, self.bad_pts, self.plan = [], [], [], 1

    def _save_settings(self):
        self.settings["auto_share"] = bool(self.auto_share.get())
        save_settings(self.settings)

    def share(self, rid, ask=False):
        r = self.catalog.get(rid)
        if not r:
            return
        try:
            res = json.loads(r["result_json"] or "{}")
        except Exception:
            res = {}
        if not shareable(res):
            messagebox.showinfo(APP, "Only DESTRUCTIVE whole-card tests can be shared with the public database.\n\n"
                                     "Tick '⚠ Full-card test' in Test options and run the card again. It erases the card's data "
                                     "(it doesn't harm the card) and checks 100% of it, so the community gets the most trustworthy results.")
            return
        issue = self.public_issue(r)
        if issue:                                       # already in the public database: just send photos
            photos = share_photo_copies(r)
            if not photos:
                messagebox.showinfo(APP, "This card is already in the public database.\n\n"
                                         "To add photos, press '✏ Edit details & photos', add some, then press Share again.")
                return
            webbrowser.open(f"https://github.com/{COMMUNITY_REPO}/issues/{int(issue)}#new_comment_field")
            self.photo_helper(photos, already=True)
            return
        if ask and not messagebox.askyesno(APP, "Share this result with the community card database on GitHub?\n\n"
                                                "Your browser opens a ready-made post. Press 'Create' there to send it "
                                                "(needs a free GitHub account).\nNo names or serial numbers are sent. "
                                                "Photos are only included if you drag them in (location info is removed first)."):
            return
        photos = share_photo_copies(r)
        webbrowser.open(share_url(build_share(r, res)))
        self.catalog.update(rid, shared="sent " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M") + " (press ⟳ Sync to confirm)")
        if photos:
            self.photo_helper(photos)

    def public_issue(self, r):
        """Which public post holds this test? Checks what's loaded, then asks the internet (no Sync needed)."""
        tid = r["test_id"]
        if not tid:
            return None
        pub = next((p for p in (getattr(self, "public", None) or []) if p.get("test_id") == tid), None)
        if pub is None:
            self.configure(cursor="watch"); self.update_idletasks()
            try:
                rows = fetch_public_rows()
                if rows is not None:
                    self.public = rows
                    pub = next((p for p in rows if p.get("test_id") == tid), None)
                if pub is None and (r["shared"] or ""):                # shared, but the website hasn't caught up yet
                    n = find_share_issue(tid)
                    if n:
                        return n
            finally:
                self.configure(cursor="")
        if pub and pub.get("issue"):
            if not (r["shared"] or "").startswith("✓"):
                self.catalog.update(r["id"], shared="✓ in public database")
            return int(pub["issue"])
        return None

    def photo_helper(self, photos, already=False):
        """Small window showing which photos to drag into the GitHub page."""
        w = tk.Toplevel(self); w.title("Add your photos"); w.configure(bg=PANEL); w.attributes("-topmost", True)
        tk.Label(w, text="📷 Add your photos to the post", bg=PANEL, fg=FG, font=("TkDefaultFont", 14, "bold"),
                 anchor="w").pack(fill="x", padx=18, pady=(14, 4))
        steps = ("1.  Press '📂 Show the photos' below. A folder opens with them.\n"
                 + ("2.  Drag them into the comment box on the GitHub page that just opened.\n"
                    "3.  Wait until they finish uploading, then press 'Comment'.\n"
                    "The bot adds them to your card on the community page."
                    if already else
                    "2.  Drag them into the big text box on the GitHub page that just opened.\n"
                    "3.  Wait until they finish uploading, then press 'Create'.\n"
                    "Forgot? You can add photos later as a comment on your post."))
        tk.Label(w, text=steps, bg=PANEL, fg="#c9d6ea", justify="left", anchor="w", font=("TkDefaultFont", 11)).pack(fill="x", padx=18)
        row = tk.Frame(w, bg=PANEL); row.pack(padx=18, pady=10, anchor="w")
        refs = []
        for p in photos:
            try:
                im = Image.open(p); im.thumbnail((140, 140)); ph = ImageTk.PhotoImage(im); refs.append(ph)
                tk.Label(row, image=ph, bg=PANEL).pack(side="left", padx=4)
            except Exception:
                pass
        w._refs = refs
        tk.Label(w, text="These copies are made smaller, and location and camera info is removed.", bg=PANEL, fg=MUTED,
                 anchor="w").pack(fill="x", padx=18)
        b = tk.Frame(w, bg=PANEL); b.pack(fill="x", padx=18, pady=(10, 16))
        ttk.Button(b, text="📂 Show the photos", style="Go.TButton", command=lambda: open_path(os.path.dirname(photos[0]))).pack(side="left")
        ttk.Button(b, text="Done", command=w.destroy).pack(side="right")

    # ------------------------------------------------------ catalog tab
    def _build_catalog(self):
        t = self.tab_cat
        t.columnconfigure(0, weight=1); t.rowconfigure(2, weight=1)
        top = ttk.Frame(t, style="Panel.TFrame", padding=8); top.grid(row=0, column=0, columnspan=2, sticky="we")
        sb2 = ttk.Frame(t, style="Panel.TFrame", padding=(8, 0, 8, 8)); sb2.grid(row=1, column=0, columnspan=2, sticky="we")
        self.view = tk.StringVar(value="mine")
        ttk.Radiobutton(sb2, text="My cards", variable=self.view, value="mine", command=self.refresh_catalog).pack(side="left")
        ttk.Radiobutton(sb2, text="🌐 Public database", variable=self.view, value="public",
                        command=self.refresh_catalog).pack(side="left", padx=(8, 18))
        ttk.Checkbutton(sb2, text="☁ Sync with the public database (The Flash Standard)", variable=self.auto_share,
                        command=self._save_settings).pack(side="left")
        ttk.Button(sb2, text="⟳ Sync now", command=lambda: self.sync_public(silent=False)).pack(side="left", padx=8)
        self.pending_btn = ttk.Button(sb2, text="", style="Go.TButton", command=self.share_pending)
        self.sync_lbl = ttk.Label(sb2, text="", style="Muted.TLabel")
        self.sync_lbl.pack(side="right")
        ttk.Label(top, text="Search", style="Panel.TLabel").pack(side="left")
        self.search = tk.StringVar()
        en = ttk.Entry(top, textvariable=self.search, width=30); en.pack(side="left", padx=6)
        en.bind("<KeyRelease>", lambda e: self.refresh_catalog())
        ttk.Button(top, text="Export CSV…", command=self.export_csv).pack(side="right")
        ttk.Button(top, text="Open folder", command=lambda: open_path(CATALOG_DIR)).pack(side="right", padx=6)
        ttk.Button(top, text="🌐 Community database", command=lambda: webbrowser.open(COMMUNITY_PAGE)).pack(side="right")
        self.cat_count = ttk.Label(top, text="", style="Muted.TLabel"); self.cat_count.pack(side="left", padx=12)
        cols = ("date", "grade", "nick", "brand", "label", "real", "write", "read", "class", "verdict")
        heads = ("Tested", "Grade", "Nickname", "Brand", "Label", "Verified", "Write", "Read", "Class", "Verdict")
        widths = (118, 50, 140, 90, 58, 72, 60, 60, 110, 420)
        frame = ttk.Frame(t, style="Bg.TFrame"); frame.grid(row=2, column=0, sticky="nsew", pady=(8, 0))
        frame.rowconfigure(0, weight=1); frame.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="extended")
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h); self.tree.column(c, width=w, minwidth=40, anchor="w", stretch=False)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew"); sb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="we")
        # Shift + mouse wheel (or a sideways wheel/trackpad) also scrolls left and right
        self.tree.bind("<Shift-MouseWheel>", lambda e: self.tree.xview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.tree.bind("<Shift-Button-4>", lambda e: self.tree.xview_scroll(-3, "units"))
        self.tree.bind("<Shift-Button-5>", lambda e: self.tree.xview_scroll(3, "units"))
        try:                                    # sideways wheel / trackpad (newer Tk only; older Tk says no)
            self.tree.bind("<Button-6>", lambda e: self.tree.xview_scroll(-3, "units"))
            self.tree.bind("<Button-7>", lambda e: self.tree.xview_scroll(3, "units"))
        except tk.TclError:
            pass
        self.tree.tag_configure("F", foreground="#ff7a7a")
        self.tree.tag_configure("ok", foreground="#a6f0c0")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show_entry())
        self.tree.bind("<Delete>", lambda e: self.delete_entry())
        self.tree.bind("<Double-1>", lambda e: self.open_entry_report())
        det = ttk.Frame(t, style="Panel.TFrame", padding=10); det.grid(row=2, column=1, sticky="ns", padx=(10, 0), pady=(8, 0))
        self.det_img = tk.Canvas(det, width=220, height=300, bg="#0d1220", highlightthickness=0)
        self.det_img.pack()
        self.det_txt = tk.Text(det, width=30, height=14, bg="#0d1220", fg=FG, relief="flat", wrap="word", padx=8, pady=6)
        self.det_txt.pack(fill="both", expand=True, pady=8)
        bb = ttk.Frame(det, style="Panel.TFrame"); bb.pack(fill="x")
        ttk.Button(det, text="✏ Edit details & photos", style="Go.TButton", command=self.edit_entry).pack(fill="x", pady=(0, 6), before=bb)
        ttk.Button(bb, text="Open report", command=self.open_entry_report).pack(side="left")
        ttk.Button(bb, text="Retest", command=self.retest).pack(side="left", padx=4)
        ttk.Button(bb, text="⬆ Share", command=lambda: self.sel() and self.share(self.sel()["id"], ask=True)).pack(side="left")
        ttk.Button(bb, text="🗑 Delete / Remove", command=self.delete_entry).pack(side="right")

    # --------------------------------------------------------- helpers
    def meta(self):
        try:
            gb = float(self.v["labeled_gb"].get().replace(",", ".").lower().replace("gb", "").strip() or 0)
        except ValueError:
            gb = 0
        app = self.v["claimed_app"].get()
        return {"nickname": self.v["nickname"].get().strip(), "brand": self.v["brand"].get().strip(),
                "model": self.v["model"].get().strip(), "labeled_gb": gb,
                "claimed_class": self.v["claimed_class"].get(), "claimed_app": app if app in ("A1", "A2") else "",
                "color": self.color, "notes": self.v["notes"].get().strip(),
                "bought_at": self.v["bought_at"].get().strip(), "price": fmt_price(self.v["price"].get())}

    def target_path(self):
        val = self.drive_var.get()
        for disp, p in getattr(self, "drives", []):
            if disp == val:
                return p
        return val.strip() or None

    def refresh_drives(self):
        self.drives = list_drives()
        vals = [d for d, _ in self.drives]
        cur = self.drive_var.get()
        if cur and cur not in vals and os.path.isdir(cur):
            vals.append(cur)
        self.drive_cb["values"] = vals
        if vals and cur not in vals:
            self.drive_var.set(vals[0])
        if not vals:
            self.drive_var.set("")
            self.info_lbl.configure(text="No SD card / removable drive found. Insert one and press Refresh, "
                                         "or use Browse to pick its folder.")
        else:
            self.on_drive()

    def browse(self):
        p = filedialog.askdirectory(title="Pick the SD card (its top folder)")
        if p:
            vals = list(self.drive_cb["values"]) + [p]
            self.drive_cb["values"] = vals
            self.drive_var.set(p)
            self.on_drive()

    def on_drive(self):
        p = self.target_path()
        if not p or not os.path.isdir(p):
            self.info_lbl.configure(text="")
            return
        info = card_info(p)
        self.cur_info = info
        txt = f"Size {human(info.get('fs_total'))}, free {human(info.get('fs_free'))}"
        if info.get("fs_type"):
            txt += f", {info['fs_type']}"
        if info.get("fs_label"):
            txt += f", label '{info['fs_label']}'"
        if info.get("manufacturer"):
            txt += f"\nMaker (from chip): {info['manufacturer']}  {info.get('sd_name', '')}  made {info.get('sd_date', '')}"
        if is_system_disk(p):
            txt += "\n⚠ This is your system disk – pick the SD card instead."
        self.info_lbl.configure(text=txt)
        if not self.v["labeled_gb"].get() and info.get("fs_total"):
            gb = info["fs_total"] / 1e9
            for std in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1000, 1024, 2000):
                if gb <= std * 1.02:
                    self.v["labeled_gb"].set(str(std)); self._auto_gb = str(std); break
            self.schedule_art()
        if not self.v["brand"].get() and info.get("manufacturer") and "Unknown" not in info["manufacturer"]:
            self.v["brand"].set(info["manufacturer"].split(" /")[0].split(" (")[0])

    def pick_color(self):
        c = colorchooser.askcolor(color=self.color, title="Card color")
        if c and c[1]:
            self._color_user = True
            self.color = c[1]
            self.save_draft()
            self.color_btn.configure(bg=self.color, activebackground=self.color)
            self.schedule_art()

    def schedule_art(self):
        if self._art_job:
            self.after_cancel(self._art_job)
        self._art_job = self.after(300, self.update_art)

    def _show_on(self, canvas, key, path=None, pil=None):
        canvas.delete("all")
        cw, ch = int(canvas["width"]), int(canvas["height"])
        img = None
        zs = getattr(self, "_zoom", {}).get(key)
        src = path if path is not None else id(pil)
        try:
            if HAVE_PIL and ImageTk:
                cache = getattr(self, "_zcache", {}).get(key)
                if cache and cache[0] == src:
                    full = cache[1]
                else:
                    full = pil if pil is not None else ImageOps.exif_transpose(Image.open(path))
                    full.load()
                    self.__dict__.setdefault("_zcache", {})[key] = (src, full)
                if not zs or zs["src"] != src:                  # new picture: start un-zoomed
                    zs = {"src": src, "z": 1.0, "cx": 0.5, "cy": 0.5}
                    self.__dict__.setdefault("_zoom", {})[key] = zs
                W, H = full.size
                s0 = min(cw / W, ch / H)
                if zs["z"] <= 1.001:
                    im = full.copy(); im.thumbnail((cw, ch))
                else:
                    sc = s0 * zs["z"]
                    vw, vh = min(W, cw / sc), min(H, ch / sc)
                    cx = min(max(zs["cx"] * W, vw / 2), W - vw / 2)
                    cy = min(max(zs["cy"] * H, vh / 2), H - vh / 2)
                    zs["cx"], zs["cy"] = cx / W, cy / H
                    box = (int(cx - vw / 2), int(cy - vh / 2), int(cx + vw / 2), int(cy + vh / 2))
                    im = full.crop(box).resize((max(1, int((box[2] - box[0]) * sc)), max(1, int((box[3] - box[1]) * sc))),
                                               Image.LANCZOS if zs["z"] < 3 else Image.BILINEAR)
                zs.update(W=W, H=H, s0=s0)
                img = ImageTk.PhotoImage(im)
            elif path and path.lower().endswith((".png", ".gif")):
                img = tk.PhotoImage(file=path)
                f = max(1, math.ceil(max(img.width() / cw, img.height() / ch)))
                img = img.subsample(f, f)
        except Exception:
            img = None
        if img:
            self._imgrefs[key] = img
            canvas.create_image(cw // 2, ch // 2, image=img)
            if zs and zs["z"] > 1.001:
                canvas.create_rectangle(4, 4, 52, 22, fill="#101828", outline="")
                canvas.create_text(28, 13, text=f"{zs['z'] * 100:.0f}%", fill="white", font=("TkDefaultFont", 8))
        else:
            canvas.create_text(cw // 2, ch // 2, text="No picture", fill=MUTED)

    def attach_zoom(self, canvas, key, redraw, viewer=True):
        """Scroll wheel zooms the photo (around the pointer), drag moves it, double-click opens it big."""
        def zoom(e, notch):
            zs = getattr(self, "_zoom", {}).get(key)
            if not zs or "W" not in zs:
                return
            cw, ch = int(canvas["width"]), int(canvas["height"])
            old = zs["z"]
            new = min(8.0, max(1.0, old * (1.25 if notch > 0 else 0.8)))
            if new == old:
                return
            # keep the spot under the pointer in place
            sc = zs["s0"] * old
            W, H = zs["W"], zs["H"]
            vw, vh = min(W, cw / sc), min(H, ch / sc)
            px = zs["cx"] * W - vw / 2 + (e.x - (cw - min(cw, W * sc)) / 2) / sc
            py = zs["cy"] * H - vh / 2 + (e.y - (ch - min(ch, H * sc)) / 2) / sc
            sc2 = zs["s0"] * new
            vw2, vh2 = min(W, cw / sc2), min(H, ch / sc2)
            fx, fy = e.x / cw, e.y / ch
            zs["z"] = new
            zs["cx"] = (px - vw2 * (fx - 0.5)) / W
            zs["cy"] = (py - vh2 * (fy - 0.5)) / H
            redraw()

        def wheel(e):
            zoom(e, 1 if e.delta > 0 else -1)
            return "break"
        canvas.bind("<MouseWheel>", wheel)
        canvas.bind("<Button-4>", lambda e: (zoom(e, 1), "break")[1])
        canvas.bind("<Button-5>", lambda e: (zoom(e, -1), "break")[1])
        drag = {}

        def press(e):
            drag.clear()
            tags = canvas.gettags("current")
            if any(t.endswith(("_prev", "_next")) or t.startswith("arr") for t in tags):
                return
            drag.update(x=e.x, y=e.y)

        def move(e):
            zs = getattr(self, "_zoom", {}).get(key)
            if not drag or not zs or zs["z"] <= 1.001:
                return
            sc = zs["s0"] * zs["z"]
            zs["cx"] -= (e.x - drag["x"]) / sc / zs["W"]
            zs["cy"] -= (e.y - drag["y"]) / sc / zs["H"]
            drag.update(x=e.x, y=e.y)
            canvas.configure(cursor="fleur")
            redraw()
        canvas.bind("<ButtonPress-1>", press, add="+")
        canvas.bind("<B1-Motion>", move, add="+")
        canvas.bind("<ButtonRelease-1>", lambda e: canvas.configure(cursor=""), add="+")
        def dbl(e):
            # quick clicks on ◀ ▶ count as a double-click: those should just keep flipping, not open the big view
            hit = canvas.find_overlapping(e.x - 2, e.y - 2, e.x + 2, e.y + 2)
            if any(t.endswith(("_prev", "_next")) or t.startswith("arr") for i in hit for t in canvas.gettags(i)):
                return "break"
            self.view_photo(key)
        if viewer:
            canvas.bind("<Double-Button-1>", dbl)

    def view_photo(self, key):
        """Big window for the photo that's showing, with the same zoom."""
        cache = getattr(self, "_zcache", {}).get(key)
        if not cache:
            return
        w = tk.Toplevel(self); w.title("Photo - scroll to zoom, drag to move"); w.configure(bg=PANEL)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        cv = tk.Canvas(w, width=min(1100, sw - 120), height=min(800, sh - 160), bg="#0d1220", highlightthickness=0)
        cv.pack(padx=10, pady=10)
        tk.Label(w, text="Scroll the wheel to zoom in and out · drag to move around · Esc to close", bg=PANEL, fg=MUTED).pack(pady=(0, 10))
        vkey = f"view_{key}"
        src, im = cache
        self.__dict__.setdefault("_zoom", {}).pop(vkey, None)

        def redraw():
            self._show_on(cv, vkey, pil=im)
        self.attach_zoom(cv, vkey, redraw, viewer=False)
        cv.bind("<Double-Button-1>", lambda e: (self._zoom.pop(vkey, None), redraw()))
        w.bind("<Escape>", lambda e: w.destroy())
        redraw()

    # ------------------------------------------------ autosave
    def _draft_vars(self):
        d = {k: v for k, v in self.v.items()}
        d.update({"mode": self.mode, "quick_gb": self.quick_gb, "passes": self.passes})
        return d

    def save_draft(self, *_):
        if not getattr(self, "_draft_ready", False):
            return
        try:
            d = {k: v.get() for k, v in self._draft_vars().items()}
            d.update({"color": self.color, "color_user": getattr(self, "_color_user", False), "photos": self.photos,
                      "iops": self.do_iops.get(), "cleanup": self.do_clean.get(), "saved": datetime.datetime.now().isoformat()})
            os.makedirs(CATALOG_DIR, exist_ok=True)
            tmp = DRAFT_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=1)
            os.replace(tmp, DRAFT_PATH)
        except Exception:
            pass

    def load_draft(self):
        try:
            with open(DRAFT_PATH, encoding="utf-8") as f:
                d = json.load(f)
            for k, var in self._draft_vars().items():
                if k in d and d[k] not in (None, ""):
                    var.set(d[k])
            if d.get("color"):
                self.color = d["color"]; self._color_user = d.get("color_user", False)
                self.color_btn.configure(bg=self.color, activebackground=self.color)
            self.photos = [p for p in d.get("photos", []) if os.path.exists(p)]
            self.photo_src = self.photos[-1] if self.photos else None
            self.do_iops.set(d.get("iops", True)); self.do_clean.set(d.get("cleanup", True))
            if any(d.get(k) for k in ("nickname", "brand", "model", "labeled_gb")) or self.photos:
                self.phase_lbl.configure(text="Welcome back - your unfinished card details were restored")
        except Exception:
            pass
        for var in self._draft_vars().values():
            var.trace_add("write", self.save_draft)
        self._draft_ready = True
        self.update_art()

    def clear_draft(self):
        try:
            os.remove(DRAFT_PATH)
        except OSError:
            pass

    # ------------------------------------------------ picture gallery (◀ ▶)
    def _gallery(self, canvas, key, items):
        """items: file paths and/or PIL images. Draws the current one with ◀ ▶ buttons."""
        self.__dict__.setdefault("_gitems", {})[key] = (canvas, items)
        if key not in self.__dict__.setdefault("_zbound", set()):
            self._zbound.add(key)
            self.attach_zoom(canvas, key, lambda k=key: self._gallery(*self._gitems[k][:1], k, self._gitems[k][1]))
        if not items:
            self._show_on(canvas, key)
            return
        idx = self._gidx.get(key, 0) % len(items)
        self._gidx[key] = idx
        it = items[idx]
        if isinstance(it, str):
            self._show_on(canvas, key, path=it)
        else:
            self._show_on(canvas, key, pil=it)
        if len(items) < 2:
            return
        cw, ch = int(canvas["width"]), int(canvas["height"])
        for side, sym, x, d in (("prev", "◀", 3, -1), ("next", "▶", cw - 25, 1)):
            tag = f"{key}_{side}"
            canvas.create_rectangle(x, ch - 25, x + 22, ch - 3, fill="#101828", outline="#4ea1ff", width=1, tags=tag)
            cx, cy = x + 11, ch - 14
            pts = (cx + 4, cy - 6, cx + 4, cy + 6, cx - 5, cy) if d < 0 else (cx - 4, cy - 6, cx - 4, cy + 6, cx + 5, cy)
            canvas.create_polygon(*pts, fill="white", outline="", tags=tag)
            canvas.tag_bind(tag, "<Button-1>", lambda e, k=key, dd=d: self._gstep(k, dd))
            canvas.tag_bind(tag, "<Enter>", lambda e, c=canvas: c.configure(cursor="hand2"))
            canvas.tag_bind(tag, "<Leave>", lambda e, c=canvas: c.configure(cursor=""))
        canvas.create_rectangle(cw // 2 - 20, ch - 23, cw // 2 + 20, ch - 5, fill="#101828", outline="")
        canvas.create_text(cw // 2, ch - 14, text=f"{idx + 1}/{len(items)}", fill="white", font=("TkDefaultFont", 8))

    def _gstep(self, key, d):
        self._gidx[key] = self._gidx.get(key, 0) + d
        if key == "pic":
            self.update_art()
        else:
            self.show_entry(keep=True)

    def _pic_items(self):
        items = [p for p in self.photos if os.path.exists(p)]
        if HAVE_PIL:
            items.append(make_card_art(self.meta(), scale=0.5))
        return items

    def update_art(self):
        self._art_job = None
        self._gallery(self.pic_canvas, "pic", self._pic_items())
        self.save_draft()

    def _add_photo_path(self, p):
        self.photos.append(p)
        self.photo_src = p
        self._gidx["pic"] = len(self.photos) - 1
        self.update_art()
        self.scan(auto=True)

    # ------------------------------------------------------------ remembered typing
    def suggestions(self, key, brand=""):
        """Things typed before (most used first), plus common names."""
        counts = {}
        try:
            for r in self.catalog.all():
                v = (r[key] or "").strip()
                if v and (key != "model" or not brand or (r["brand"] or "").strip().lower() == brand.strip().lower()):
                    counts[v] = counts.get(v, 0) + 1
        except Exception:
            pass
        out = sorted(counts, key=lambda v: (-counts[v], v.lower()))
        extra = {"brand": [b for b, _ in LABEL_BRANDS], "model": LABEL_MODELS, "bought_at": STORES}.get(key, [])
        low = {v.lower() for v in out}
        return out + [v for v in extra if v.lower() not in low]

    def remember_entry(self, parent, var, key, width=20, brand_var=None):
        """An entry box that offers what you've typed before, and finishes words as you type."""
        cb = ttk.Combobox(parent, textvariable=var, width=width - 3)

        def values():
            return self.suggestions(key, brand_var.get() if brand_var is not None else "")
        cb.configure(postcommand=lambda: cb.configure(values=values()))

        def typed(e):
            if e.keysym in ("BackSpace", "Delete", "Left", "Right", "Up", "Down", "Home", "End", "Return", "Tab",
                            "Escape", "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R"):
                return
            text = cb.get()
            if not text or cb.index("insert") != len(text):
                return
            for v in values():
                if v.lower().startswith(text.lower()) and len(v) > len(text):
                    cb.set(v)
                    cb.icursor(len(text)); cb.selection_range(len(text), "end")
                    break
        cb.bind("<KeyRelease>", typed, add="+")
        return cb

    def price_entry(self, parent, var, width=20):
        e = ttk.Entry(parent, textvariable=var, width=width)
        e.bind("<FocusOut>", lambda ev: var.set(fmt_price(var.get())))
        return e

    # ------------------------------------------------------------ crop
    def crop_photo(self, path, parent=None):
        """Opens a crop/rotate window. Returns the path of the new picture, or None if cancelled."""
        if not (HAVE_PIL and ImageTk):
            messagebox.showinfo(APP, "Cropping needs Pillow with Tk support.", parent=parent); return None
        try:
            orig = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        except Exception as e:
            messagebox.showerror(APP, f"Couldn't open that picture: {e}", parent=parent); return None
        st = {"im": orig, "sel": None, "start": None, "out": None}
        w = tk.Toplevel(parent or self); w.title("Crop photo"); w.configure(bg=PANEL); w.transient(parent or self)
        tk.Label(w, text="✂ The box shows where the card was found. Adjust it if needed (drag the corners or the box), then press Crop.", bg=PANEL, fg=FG,
                 font=("TkDefaultFont", 13, "bold"), anchor="w").pack(fill="x", padx=16, pady=(12, 6))
        CW, CH = 760, 560
        cv = tk.Canvas(w, width=CW, height=CH, bg="#0d1220", highlightthickness=0, cursor="crosshair"); cv.pack(padx=16)
        view = {}

        def show():
            im = st["im"]
            sc = min(CW / im.width, CH / im.height)
            dw, dh = max(1, int(im.width * sc)), max(1, int(im.height * sc))
            view.update(sc=sc, ox=(CW - dw) // 2, oy=(CH - dh) // 2, dw=dw, dh=dh)
            view["tk"] = ImageTk.PhotoImage(im.resize((dw, dh)))
            cv.delete("all")
            cv.create_image(view["ox"], view["oy"], image=view["tk"], anchor="nw")
            draw_sel()

        def clamp(x, y):
            return (min(max(x, view["ox"]), view["ox"] + view["dw"]), min(max(y, view["oy"]), view["oy"] + view["dh"]))

        def draw_sel():
            cv.delete("sel")
            if not st["sel"]:
                info.configure(text=f"{st['im'].width} × {st['im'].height} pixels  ·  no box yet (Crop keeps the whole picture)")
                return
            x0, y0, x1, y1 = st["sel"]
            L, T, R, B = view["ox"], view["oy"], view["ox"] + view["dw"], view["oy"] + view["dh"]
            for r in ((L, T, R, y0), (L, y1, R, B), (L, y0, x0, y1), (x1, y0, R, y1)):     # dim outside
                cv.create_rectangle(*r, fill="#000000", stipple="gray50", outline="", tags="sel")
            cv.create_rectangle(x0, y0, x1, y1, outline="#4ea1ff", width=2, tags="sel")
            for hx, hy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                cv.create_rectangle(hx - 5, hy - 5, hx + 5, hy + 5, fill="#4ea1ff", outline="white", tags="sel")
            bx = box_px()
            info.configure(text=f"Crop: {bx[2] - bx[0]} × {bx[3] - bx[1]} pixels")

        def box_px():
            x0, y0, x1, y1 = st["sel"]
            sc, ox, oy = view["sc"], view["ox"], view["oy"]
            return (int((x0 - ox) / sc), int((y0 - oy) / sc), int(round((x1 - ox) / sc)), int(round((y1 - oy) / sc)))

        def press(e):
            x, y = clamp(e.x, e.y)
            if st["sel"]:                                   # grab a corner to resize
                x0, y0, x1, y1 = st["sel"]
                for cx, cy, ax, ay in ((x0, y0, x1, y1), (x1, y0, x0, y1), (x0, y1, x1, y0), (x1, y1, x0, y0)):
                    if abs(e.x - cx) < 12 and abs(e.y - cy) < 12:
                        st["start"] = (ax, ay); return
                if x0 < e.x < x1 and y0 < e.y < y1:         # drag the whole box
                    st["start"] = ("move", e.x, e.y, st["sel"]); return
            st["start"] = (x, y); st["sel"] = None

        def drag(e):
            s0 = st["start"]
            if not s0:
                return
            if s0[0] == "move":
                _, mx, my, (x0, y0, x1, y1) = s0
                dx = min(max(e.x - mx, view["ox"] - x0), view["ox"] + view["dw"] - x1)
                dy = min(max(e.y - my, view["oy"] - y0), view["oy"] + view["dh"] - y1)
                st["sel"] = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
            else:
                x, y = clamp(e.x, e.y)
                st["sel"] = (min(s0[0], x), min(s0[1], y), max(s0[0], x), max(s0[1], y))
            draw_sel()

        def release(e):
            st["start"] = None
            if st["sel"] and (st["sel"][2] - st["sel"][0] < 8 or st["sel"][3] - st["sel"][1] < 8):
                st["sel"] = None
            draw_sel()
        cv.bind("<ButtonPress-1>", press); cv.bind("<B1-Motion>", drag); cv.bind("<ButtonRelease-1>", release)
        info = tk.Label(w, text="", bg=PANEL, fg=MUTED, anchor="w"); info.pack(fill="x", padx=16, pady=(6, 0))
        bf = tk.Frame(w, bg=PANEL); bf.pack(fill="x", padx=16, pady=(8, 14))

        def rotate(deg):
            st["im"] = st["im"].rotate(deg, expand=True); st["sel"] = None; show(); auto(quiet=True)

        def reset():
            st["im"] = orig; st["sel"] = None; show()

        def auto(quiet=False):
            box = auto_crop_box(st["im"])
            if not box:
                if not quiet:
                    messagebox.showinfo(APP, "Couldn't find the card in this photo. Drag a box around it instead.\n\n"
                                             "Tip: a plain background that's a different color than the card works best.", parent=w)
                st["sel"] = None; draw_sel(); return
            sc, ox, oy = view["sc"], view["ox"], view["oy"]
            st["sel"] = (ox + box[0] * sc, oy + box[1] * sc, ox + box[2] * sc, oy + box[3] * sc)
            draw_sel()

        def done():
            im = st["im"]
            if st["sel"]:
                im = im.crop(box_px())
            out = os.path.join(PHOTO_DIR, f"{datetime.datetime.now():%Y%m%d_%H%M%S_%f}_crop.jpg")
            try:
                im.save(out, quality=92)
            except Exception as e:
                messagebox.showerror(APP, f"Couldn't save: {e}", parent=w); return
            st["out"] = out
            w.destroy()
        ttk.Button(bf, text="⟲ Rotate left", command=lambda: rotate(90)).pack(side="left")
        ttk.Button(bf, text="⟳ Rotate right", command=lambda: rotate(-90)).pack(side="left", padx=6)
        ttk.Button(bf, text="↺ Reset", command=reset).pack(side="left")
        ttk.Button(bf, text="✨ Auto crop", command=auto).pack(side="left", padx=6)
        ttk.Button(bf, text="✂ Crop & save", style="Go.TButton", command=done).pack(side="right")
        ttk.Button(bf, text="Cancel", command=w.destroy).pack(side="right", padx=8)
        w.bind("<Return>", lambda e: done()); w.bind("<Escape>", lambda e: w.destroy())
        show()
        auto(quiet=True)
        try:
            w.grab_set()
        except Exception:
            pass
        w.wait_window()
        return st["out"]

    def crop_test_photo(self):
        if not self.photos:
            messagebox.showinfo(APP, "Add a photo first, then you can crop it."); return
        i = min(self._gidx.get("pic", 0), len(self.photos) - 1)
        new = self.crop_photo(self.photos[i])
        if new:
            self.photos[i] = new; self.photo_src = new
            self.update_art(); self.save_draft()

    def add_photo(self):
        ps = filedialog.askopenfilenames(title="Photos of the SD card (pick one or more)",
                                         filetypes=[("Pictures", "*.jpg *.jpeg *.png *.gif *.bmp *.webp *.heic"), ("All", "*.*")])
        for p in ps:
            self.photos.append(p)
        if ps:
            self.photo_src = ps[-1]
            self._gidx["pic"] = len(self.photos) - 1
            self.update_art()
            self.scan(auto=True)

    def clear_photo(self):
        i = self._gidx.get("pic", 0)
        if self.photos and i < len(self.photos):
            self.photos.pop(i)              # remove the photo being shown
        elif self.photos:
            self.photos.pop()
        self.photo_src = self.photos[-1] if self.photos else None
        self._gidx["pic"] = max(0, min(i, len(self.photos) - 1))
        self.update_art()

    def webcam(self):
        try:
            import cv2
        except Exception:
            messagebox.showinfo(APP, "Webcam needs OpenCV.\n\nInstall it with:\n  pip install opencv-python\n\n"
                                     "(Or just take a picture with your phone and use 'Add photo…'.)")
            return
        cam = cv2.VideoCapture(0)
        if not cam.isOpened():
            messagebox.showerror(APP, "No webcam found.")
            return
        ok, frame = False, None
        for _ in range(15):
            ok, frame = cam.read()
        cam.release()
        if not ok:
            messagebox.showerror(APP, "Could not read from the webcam.")
            return
        p = os.path.join(PHOTO_DIR, f"webcam_{int(time.time())}.png")
        cv2.imwrite(p, frame)
        self._add_photo_path(p)

    # ----------------------------------------------------------- Pi SD slot tab
    def _build_pi(self):
        t = self.tab_pi
        t.columnconfigure(0, weight=1)
        box = ttk.Frame(t, style="Panel.TFrame", padding=16); box.grid(row=0, column=0, sticky="nsew"); t.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        tk.Label(box, text=f"🍓 {pi_model() or 'Raspberry Pi'}", bg=PANEL, fg=FG, font=("TkDefaultFont", 15, "bold"),
                 anchor="w").grid(row=0, column=0, sticky="we")
        self.pi_boot = tk.Label(box, text="", bg=PANEL, fg=MUTED, anchor="w", justify="left", font=("TkDefaultFont", 11))
        self.pi_boot.grid(row=1, column=0, sticky="we", pady=(2, 10))
        # --- wizard (shown when the Pi runs from the SD card)
        self.pi_wiz = tk.Frame(box, bg="#1a2440", padx=16, pady=14, highlightbackground="#3b5d99", highlightthickness=1)
        if pi_supports_tryboot():
            ram = tk.Frame(self.pi_wiz, bg="#12321f", padx=14, pady=12, highlightbackground="#34d07a", highlightthickness=1)
            ram.pack(fill="x", pady=(0, 14))
            tk.Label(ram, text="🧠 Easiest: RAM test mode (no USB reader needed)", bg="#12321f", fg="#7dffb2",
                     font=("TkDefaultFont", 13, "bold"), anchor="w").pack(fill="x")
            tk.Label(ram, justify="left", anchor="w", bg="#12321f", fg="#d4f5e2", font=("TkDefaultFont", 11), wraplength=1040, text=(
                "The Pi restarts into a small tester that runs completely from memory, so you can take the boot card out and "
                "test other cards in the built-in slot. It's all on screen with big pictures: insert a card, it gets erased and "
                "every bit tested, swap in the next one. When you're done, put your boot card back: results are saved onto it "
                "and the Pi restarts into your normal system, where they show up in your catalog.\n"
                "Your boot card is recognized by its chip serial and is never touched. If anything goes wrong, just unplug the "
                "power and plug it back in: the Pi starts normally.")).pack(fill="x", pady=(6, 8))
            rr = tk.Frame(ram, bg="#12321f"); rr.pack(fill="x")
            self.ram_btn = ttk.Button(rr, text="🧠 Restart into RAM test mode", style="Go.TButton", command=self.pi_ram_mode)
            self.ram_btn.pack(side="left")
            self.ram_lbl = tk.Label(rr, text="", bg="#12321f", fg="#d4f5e2", font=("TkDefaultFont", 11))
            self.ram_lbl.pack(side="left", padx=10)
            tk.Label(self.pi_wiz, text="Or move the system to USB for good:", bg="#1a2440", fg=MUTED,
                     font=("TkDefaultFont", 11, "bold"), anchor="w").pack(fill="x")
        tk.Label(self.pi_wiz, text="Free up the SD slot so you can test cards in it", bg="#1a2440", fg=FG,
                 font=("TkDefaultFont", 13, "bold"), anchor="w").pack(fill="x")
        tk.Label(self.pi_wiz, justify="left", anchor="w", bg="#1a2440", fg="#c9d6ea", font=("TkDefaultFont", 11), wraplength=1040, text=(
            "Right now this Pi runs from its SD card, so the slot is busy. Move the system to a USB drive (stick or SSD) once:\n\n"
            "  1.  Plug in a USB drive at least as big as what's used on your SD card. It will be erased.\n"
            "  2.  Press 'Copy this Pi to USB'. In SD Card Copier, copy FROM the SD card TO the USB drive.\n"
            "  3.  Press 'Boot from USB first' so the Pi always starts from the USB drive.\n"
            "  4.  Shut down, take the SD card out, and power on. The Pi now runs from USB.\n"
            "  5.  Open this tab again. The SD slot is now a test slot, and each card's chip serial can be read.\n\n"
            "Pi 4, Pi 400, Pi 5 and Pi 500 can all boot from USB.\n\n"
            "Also easy: plug in a cheap USB SD card reader and test cards in it on the 'Test a card' tab, "
            "with no need to move anything. (Only the built-in slot shows the chip serial, though.)")).pack(fill="x", pady=(6, 10))
        tk.Label(self.pi_wiz, justify="left", anchor="w", bg="#3a1218", fg="#ffb0b0", font=("TkDefaultFont", 11, "bold"), padx=10, pady=8,
                 wraplength=1020,
                 text="⚠ Never pull out the SD card the Pi is running from while it's on, even for a moment. The system keeps "
                      "reading and writing it, so the Pi freezes or crashes, and the card can get corrupted. "
                      "Shut down first.").pack(fill="x", pady=(0, 10))
        row = tk.Frame(self.pi_wiz, bg="#1a2440"); row.pack(fill="x")
        ttk.Button(row, text="💾 Copy this Pi to USB (SD Card Copier)", style="Go.TButton", command=self.pi_clone).pack(side="left")
        ttk.Button(row, text="⚙ Boot from USB first", command=self.pi_boot_usb).pack(side="left", padx=8)
        ttk.Button(row, text="⏻ Shut down", command=self.pi_shutdown).pack(side="left")
        # --- slot panel (shown when the slot is free)
        self.pi_slot = tk.Frame(box, bg=PANEL)
        self.pi_big = tk.Label(self.pi_slot, text="", bg="#0d1220", fg=FG, font=("TkDefaultFont", 17, "bold"), pady=18, padx=16, anchor="w", justify="left")
        self.pi_big.pack(fill="x")
        self.pi_info = tk.Label(self.pi_slot, text="", bg=PANEL, fg="#c9d6ea", font=("TkDefaultFont", 11), anchor="w", justify="left")
        self.pi_info.pack(fill="x", pady=8)
        br = tk.Frame(self.pi_slot, bg=PANEL); br.pack(fill="x", pady=(4, 8))
        self.pi_use = ttk.Button(br, text="▶ Use this card for the test", style="Go.TButton", command=lambda: self.pi_use_card(start=False))
        self.pi_use.pack(side="left")
        self.pi_fmt = ttk.Button(br, text="🧹 Format for testing (erases card)", command=self.pi_format)
        self.pi_fmt.pack(side="left", padx=8)
        self.pi_ej = ttk.Button(br, text="⏏ Eject", command=self.pi_eject)
        self.pi_ej.pack(side="left")
        self.pi_wipe = ttk.Button(br, text="🧨 Wipe & test every bit", style="Stop.TButton",
                                  command=lambda: self.start_destructive(dev=self._pi_state.get("dev")))
        self.pi_wipe.pack(side="left", padx=8)
        self.pi_auto = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.pi_slot, text="Batch mode: auto-start a FULL test whenever a card is inserted (then swap in the next card)",
                        variable=self.pi_auto).pack(anchor="w", pady=(4, 8))
        tk.Label(self.pi_slot, text="Cards seen this session:", bg=PANEL, fg=MUTED, anchor="w").pack(fill="x")
        self.pi_log = tk.Text(self.pi_slot, height=9, bg="#0d1220", fg=FG, relief="flat", padx=8, pady=6)
        self.pi_log.pack(fill="both", expand=True)
        self._pi_sig = None
        self._pi_state = {}
        self.after(800, self.pi_poll)

    def pi_poll(self):
        try:
            st = sd_slot_state()
        except Exception as e:
            st = {"present": False, "busy": False, "root": "?", "err": str(e)}
        self._pi_state = st
        sig = json.dumps({k: st.get(k) for k in ("busy", "present", "sd_cid", "size", "parts")}, sort_keys=True, default=str)
        if sig != self._pi_sig:
            prev = self._pi_sig
            self._pi_sig = sig
            self.pi_render(st, newly_inserted=bool(prev) and st.get("present") and '"present": true' not in (prev or ""))
        self.after(1500, self.pi_poll)

    def pi_render(self, st, newly_inserted=False):
        root = st.get("root") or "?"
        where = "the SD card" if root.startswith("mmcblk") else "an NVMe SSD" if root.startswith("nvme") else f"a USB drive ({root})"
        if st.get("busy"):
            self.pi_boot.configure(text=f"Running from: {where}  ⚠  The SD slot holds the system, so it can't be used for testing.", fg=ORANGE)
            self.pi_slot.grid_forget(); self.pi_wiz.grid(row=2, column=0, sticky="we")
            return
        self.pi_boot.configure(text=f"Running from: {where}  ✔  The SD slot is free to use as a test slot.", fg=GREEN)
        self.pi_wiz.grid_forget(); self.pi_slot.grid(row=2, column=0, sticky="nsew")
        if not st.get("present"):
            self.pi_big.configure(text="⬇  Insert an SD card into the Pi's slot", fg=ACC)
            self.pi_info.configure(text="The card is detected automatically. Its chip serial, maker and manufacture date are read straight from the card.")
            for b in (self.pi_use, self.pi_fmt, self.pi_ej, self.pi_wipe):
                b.state(["disabled"])
            return
        part = slot_test_partition(st)
        name = st.get("sd_name") or "SD card"
        self.pi_big.configure(text=f"💾  {st.get('manufacturer', '?')}  '{name}'  ·  {human(st['size'])}  (label size about {std_size_gb(st['size'])} GB)", fg=FG)
        lines = [f"Chip serial: {st.get('sd_serial') or '?'}    Made: {st.get('sd_date') or '?'}    OEM: {st.get('sd_oemid') or '?'}    "
                 f"Rev: hw {st.get('sd_hwrev') or '?'} / fw {st.get('sd_fwrev') or '?'}",
                 f"CID: {st.get('sd_cid') or 'not readable'}"]
        if "Unknown" in st.get("manufacturer", ""):
            lines.append("⚠ Unknown chip maker. That's common on no-name and counterfeit cards.")
        if st.get("parts"):
            lines.append("Partitions: " + ",  ".join(f"{os.path.basename(p['dev'])} {p['fs'] or 'no file system'} {human(p['size'])}"
                                                     + (f" → {p['mount']}" if p["mount"] else "") for p in st["parts"]))
        else:
            lines.append("No partitions. Use 'Format for testing' to prepare it.")
        if not part:
            lines.append("No usable file system on this card. 'Format for testing' will prepare it (erases the card).")
        self.pi_info.configure(text="\n".join(lines))
        self.pi_use.state(["!disabled"] if part else ["disabled"])
        for b in (self.pi_fmt, self.pi_ej, self.pi_wipe):
            b.state(["!disabled"])
        if newly_inserted:
            self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  inserted  {st.get('manufacturer', '?')} '{name}' "
                                      f"{human(st['size'])}  serial {st.get('sd_serial', '?')}\n")
            self.pi_log.see("end")
            self.bell()
            if self.pi_auto.get() and part and not (self.engine and self.engine.is_alive()):
                self.after(1500, lambda: self.pi_use_card(start=True))

    def pi_use_card(self, start=False):
        st = sd_slot_state()
        if st.get("busy") or not st.get("present") or st.get("is_root"):
            messagebox.showerror(APP, "That SD card is the one the Pi is running from. It can't be tested.")
            return
        part = slot_test_partition(st)
        if not part:
            messagebox.showinfo(APP, "This card has no usable file system. Use 'Format for testing' first.")
            return
        mnt = part["mount"]
        if not mnt:
            code, out = run_cmd(["udisksctl", "mount", "-b", part["dev"]], timeout=30)
            m = re.search(r" at (/\S.*?)\.?$", out.strip())
            mnt = m.group(1).strip() if (code == 0 and m) else ""
            if not mnt:
                messagebox.showerror(APP, f"Couldn't open the card:\n{out}")
                return
        if not os.access(mnt, os.W_OK):
            messagebox.showinfo(APP, f"The card is open at {mnt}, but this user can't write to it "
                                     "(common with Linux-formatted cards). Use 'Format for testing' to prepare it.")
            return
        self.refresh_drives()
        vals = list(self.drive_cb["values"])
        match = next((d for d, p in self.drives if p == mnt), None)
        if not match:
            vals.append(mnt); self.drive_cb["values"] = vals; match = mnt
        self.drive_var.set(match)
        for k in ("nickname", "brand", "model", "notes"):
            if k in ("nickname", "model", "notes"):
                self.v[k].set("")
        self.v["brand"].set(""); self.v["labeled_gb"].set(""); self.v["claimed_class"].set("Unknown")
        self.v["claimed_app"].set(APP_OPTIONS[0]); self.photos = []; self.photo_src = None; self._color_user = False
        self.on_drive()
        self.nb.select(self.tab_test)
        self.scan(auto=True)
        self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  ready for testing at {mnt}\n"); self.pi_log.see("end")
        if start:
            self.after(4000, self._pi_autostart)

    def _pi_autostart(self):
        if getattr(self, "_scanning", False):
            self.after(1000, self._pi_autostart); return
        self.mode.set("full")
        self.start()

    def pi_format(self):
        st = sd_slot_state()
        if st.get("busy") or not st.get("present") or st.get("is_root") or not st.get("dev", "").startswith("/dev/mmcblk"):
            messagebox.showerror(APP, "No test card in the slot (or it's the system card). Nothing was changed.")
            return
        w = tk.Toplevel(self); w.title("Format for testing"); w.configure(bg=PANEL); w.grab_set()
        tk.Label(w, bg=PANEL, fg=FG, justify="left", font=("TkDefaultFont", 11), text=(
            f"This ERASES EVERYTHING on the card in the SD slot:\n\n   {st.get('manufacturer', '?')} '{st.get('sd_name', '')}'  "
            f"{human(st['size'])}  ({st['dev']})\n\nIt makes one FAT32 partition named SDTEST, ready for testing.\n\n"
            "Type ERASE to confirm:")).pack(padx=20, pady=(16, 6), anchor="w")
        e = ttk.Entry(w, width=20); e.pack(padx=20, anchor="w"); e.focus()

        def go():
            if e.get().strip() != "ERASE":
                messagebox.showinfo(APP, "Type ERASE (in capitals) to confirm.", parent=w); return
            w.destroy()
            self.pi_format_run(st)
        r = tk.Frame(w, bg=PANEL); r.pack(padx=20, pady=16, anchor="e")
        ttk.Button(r, text="Cancel", command=w.destroy).pack(side="right")
        ttk.Button(r, text="Erase and format", style="Stop.TButton", command=go).pack(side="right", padx=8)

    def pi_format_run(self, st):
        dev = st["dev"]
        disk = os.path.basename(dev)
        script = (f"set -e; if findmnt -n -o SOURCE / | grep -q '{disk}'; then echo 'refusing: system disk'; exit 9; fi; "
                  f"for p in {dev}p*; do umount \"$p\" 2>/dev/null || true; done; "
                  f"parted -s {dev} mklabel msdos mkpart primary fat32 1MiB 100%; partprobe {dev} || true; udevadm settle || true; "
                  f"sleep 1; mkfs.vfat -F 32 -n SDTEST {dev}p1")
        self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  formatting {dev}… (enter your password if asked)\n"); self.pi_log.see("end")

        def work():
            code, out = run_cmd(["pkexec", "sh", "-c", script], timeout=600)
            self.q.put({"type": "pi_fmt", "code": code, "out": out})
        threading.Thread(target=work, daemon=True).start()

    def pi_eject(self):
        st = sd_slot_state()
        msgs = []
        for p in st.get("parts", []):
            if p["mount"]:
                code, out = run_cmd(["udisksctl", "unmount", "-b", p["dev"]], timeout=30)
                if code:
                    msgs.append(out)
        if msgs:
            messagebox.showerror(APP, "Couldn't close the card:\n" + "\n".join(msgs))
        else:
            self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  ejected - you can take the card out\n"); self.pi_log.see("end")
            messagebox.showinfo(APP, "Safe to remove the card now.")

    def import_ram(self):
        try:
            new = import_ram_results(self.catalog)
        except Exception:
            new = []
        if new:
            self.refresh_catalog(select=new[-1])
            self.nb.select(self.tab_cat)
            messagebox.showinfo(APP, f"Added {len(new)} card test(s) from RAM test mode to your catalog.\n\n"
                                     "Pick one and press '✏ Edit details & photos' to add pictures, the label info, where you "
                                     "bought it and notes. Then you can share it with the public database (⬆ Share).")

    def pi_ram_mode(self):
        st = sd_slot_state()
        bd = boot_dir()
        if not (st.get("present") and st.get("is_root") and st.get("sd_cid")) or not bd:
            messagebox.showerror(APP, "RAM test mode needs this Pi to be running from its SD card (with its boot files in "
                                      "/boot/firmware), so the boot card can be recognized.")
            return
        w = tk.Toplevel(self); w.title("RAM test mode"); w.configure(bg=PANEL); w.resizable(False, False); w.transient(self)
        tk.Label(w, text="🧠 Restart into RAM test mode?", bg=PANEL, fg=FG, font=("TkDefaultFont", 15, "bold")).pack(anchor="w", padx=20, pady=(16, 6))
        tk.Label(w, bg=PANEL, fg="#c9d6ea", justify="left", wraplength=620, font=("TkDefaultFont", 11), text=(
            "What happens:\n"
            "  1.  Save your work. The Pi restarts into the tester, which runs from memory.\n"
            "  2.  When the screen says so, take out your boot card.\n"
            "  3.  Insert a card. It's erased and every single bit tested, with the result on screen.\n"
            "  4.  Swap in the next card as many times as you like.\n"
            "  5.  Put your boot card back: results are saved and the Pi restarts normally.\n\n"
            "Erasing only removes the data on the cards you insert; it doesn't harm them. Your boot card is never erased.\n"
            "No keyboard or mouse needed in RAM mode. Unplugging the power always gets you back to normal.")).pack(anchor="w", padx=20)
        o = tk.Frame(w, bg=PANEL); o.pack(anchor="w", padx=20, pady=10)
        tk.Label(o, text="Passes per card:", bg=PANEL, fg=FG).pack(side="left")
        passes = tk.IntVar(value=1)
        ttk.Spinbox(o, from_=1, to=5, width=4, textvariable=passes, state="readonly").pack(side="left", padx=6)
        fmt = tk.BooleanVar(value=True)
        ttk.Checkbutton(o, text="Format each card afterwards so it's ready to use", variable=fmt).pack(side="left", padx=12)
        b = tk.Frame(w, bg=PANEL); b.pack(fill="x", padx=20, pady=(4, 16))

        def go():
            w.destroy()
            self.ram_btn.configure(state="disabled")
            self.ram_lbl.configure(text="Building the RAM tester…")
            threading.Thread(target=self._ram_prepare, args=(st, bd, passes.get(), fmt.get()), daemon=True).start()
        ttk.Button(b, text="🧠 Restart into RAM test mode", style="Go.TButton", command=go).pack(side="right")
        ttk.Button(b, text="Cancel", command=w.destroy).pack(side="right", padx=8)

    def _ram_prepare(self, st, bd, passes, fmt):
        def ui(fn):
            self.after(0, fn)
        try:
            tmp = tempfile.mkdtemp(prefix="sdv_ram_")
            img = os.path.join(tmp, RAM_IMG)
            size = build_ram_image(img, log=lambda m: ui(lambda: self.ram_lbl.configure(text=m)))
            free = shutil.disk_usage(bd).free
            if free < size + 2_000_000:
                raise RuntimeError(f"The boot partition needs {human(size + 2_000_000)} free but has {human(free)}.")
            with open(os.path.join(bd, "config.txt")) as f:
                cfg = f.read()
            for name, text in (("tryboot.txt", make_tryboot_txt(cfg)), (RAM_CMDLINE, RAM_CMDLINE_TEXT),
                               (RAM_SETTINGS, json.dumps({"boot_cid": st["sd_cid"].lower(), "passes": passes, "format": fmt,
                                                          "started": time.time()}))):
                with open(os.path.join(tmp, name), "w") as f:
                    f.write(text)
            script = (f'set -e; cd "{bd}"; [ -f tryboot.txt ] && ! grep -q "Modern Day SD Card Validator" tryboot.txt && '
                      f'cp tryboot.txt tryboot.txt.sdv-backup || true; '
                      f'cp "{tmp}/{RAM_IMG}" "{tmp}/{RAM_CMDLINE}" "{tmp}/{RAM_SETTINGS}" "{tmp}/tryboot.txt" .; sync; '
                      f'reboot "0 tryboot"')
            ui(lambda: self.ram_lbl.configure(text="Restarting… (enter your password if asked)"))
            self.save_draft()
            code, out = run_cmd(["pkexec", "sh", "-c", script], timeout=300)
            if code != 0:
                raise RuntimeError(out[-400:] or "Permission was refused.")
        except Exception as e:
            err = str(e)
            ui(lambda: (self.ram_lbl.configure(text=""), self.ram_btn.configure(state="normal"),
                        messagebox.showerror(APP, f"Couldn't start RAM test mode:\n{err}")))

    def pi_clone(self):
        for cmd in (["piclone"], ["sudo", "-n", "piclone"]):
            if shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd); return
                except Exception:
                    pass
        if messagebox.askyesno(APP, "SD Card Copier isn't installed. Install it now?\n\n(runs: sudo apt install piclone)"):
            code, out = run_cmd(["pkexec", "apt-get", "install", "-y", "piclone"], timeout=900)
            if code == 0 and shutil.which("piclone"):
                subprocess.Popen(["piclone"])
            else:
                messagebox.showerror(APP, f"Couldn't install it:\n{out[-400:]}\n\nYou can also use Raspberry Pi Imager to put a fresh "
                                          "system on the USB drive.")

    def pi_boot_usb(self):
        if not messagebox.askyesno(APP, "Set this Pi to start from USB first (and from the SD card only if no USB system is found)?\n\n"
                                        "This changes the Pi's boot order setting (runs: raspi-config nonint do_boot_order B2)."):
            return
        code, out = run_cmd(["pkexec", "raspi-config", "nonint", "do_boot_order", "B2"], timeout=120)
        if code == 0:
            messagebox.showinfo(APP, "Done. The Pi will start from USB first. It takes effect after a reboot.")
        else:
            messagebox.showerror(APP, f"Couldn't change the boot order:\n{out[-400:]}\n\nYou can do it yourself: "
                                      "sudo raspi-config → Advanced Options → Boot Order → NVMe/USB Boot.")

    def pi_shutdown(self):
        if messagebox.askyesno(APP, "Shut down the Pi now? Then take out the SD card and power it back on."):
            run_cmd(["systemctl", "poweroff"], timeout=10)

    # ----------------------------------------------------------- phone
    def phone_photo(self):
        try:
            url = self.bridge.start()
        except Exception as e:
            messagebox.showerror(APP, f"Couldn't start the phone link: {e}")
            return
        if getattr(self, "phone_win", None) and self.phone_win.winfo_exists():
            self.phone_win.lift(); return
        w = tk.Toplevel(self); w.title("Use your phone"); w.configure(bg=PANEL); w.resizable(False, False)
        self.phone_win = w
        tk.Label(w, text="📱 Scan this with your phone's camera", bg=PANEL, fg=FG, font=("TkDefaultFont", 14, "bold")).pack(padx=20, pady=(16, 4))
        tk.Label(w, text="Then take a photo of the SD card label. It comes straight back here.", bg=PANEL, fg=MUTED).pack(padx=20)
        img = qr_image(url)
        if img is not None and ImageTk:
            self._imgrefs["qr"] = ImageTk.PhotoImage(img.resize((300, 300), Image.NEAREST))
            tk.Label(w, image=self._imgrefs["qr"], bg="white").pack(padx=20, pady=12)
        else:
            tk.Label(w, text="(Install the 'qrcode' package to show a QR code: pip install qrcode)\nOr type this address on your phone:",
                     bg=PANEL, fg=ORANGE).pack(padx=20, pady=10)
        e = tk.Entry(w, width=42, justify="center", bg="#0d1220", fg=FG, relief="flat", readonlybackground="#0d1220")
        e.insert(0, url); e.configure(state="readonly"); e.pack(padx=20, pady=(0, 6))
        tk.Label(w, text="Your phone must be on the same Wi-Fi as this computer.\n"
                         "If Windows asks about the firewall, allow private networks.", bg=PANEL, fg=MUTED, justify="center").pack(padx=20)
        self.phone_status = tk.Label(w, text="Waiting for your phone…", bg=PANEL, fg=ACC, font=("TkDefaultFont", 11, "bold"))
        self.phone_status.pack(pady=10)

        def close():
            self.bridge.stop(); w.destroy(); self.phone_win = None
        ttk.Button(w, text="Done", command=close).pack(pady=(0, 14))
        w.protocol("WM_DELETE_WINDOW", close)

    # ----------------------------------------------------------- updates
    def update_app(self, ask=True):
        if getattr(self, "_updating", False):
            return
        self._updating = True
        if ask:
            self.upd_btn.configure(text="Checking…", state="disabled")

        def work():
            try:
                ver, text = check_update()
                self.q.put({"type": "update", "ask": ask, "ver": ver, "text": text})
            except Exception as e:
                self.q.put({"type": "update", "ask": ask, "error": str(e)})
        threading.Thread(target=work, daemon=True).start()

    def _update_result(self, m):
        self._updating = False
        self.upd_btn.configure(state="normal", text="⟳ Check for updates")
        if m.get("error"):
            if m["ask"]:
                messagebox.showerror(APP, f"Couldn't check for updates:\n{m['error']}")
            return
        newer = vtuple(m["ver"]) > vtuple(VERSION)
        if not newer:
            self.ver_lbl.configure(text=f"Version {VERSION} · up to date")
            if m["ask"]:
                messagebox.showinfo(APP, f"You have the newest version ({VERSION}).")
            return
        self.ver_lbl.configure(text=f"Version {VERSION} · {m['ver']} available!", foreground=ORANGE)
        self.upd_btn.configure(text=f"⬆ Update to {m['ver']}", style="Go.TButton",
                               command=lambda: self._do_update(m))
        if m["ask"]:
            self._do_update(m)

    def _do_update(self, m):
        if self.engine and self.engine.is_alive():
            messagebox.showinfo(APP, "Please wait until the test finishes, then update.")
            return
        if not messagebox.askyesno(APP, f"Version {m['ver']} is available (you have {VERSION}).\n\nUpdate now? "
                                        "Your card catalog and settings are kept."):
            return
        try:
            me = install_update(m["text"])
        except Exception as e:
            messagebox.showerror(APP, f"Update failed, nothing was changed:\n{e}")
            return
        if messagebox.askyesno(APP, f"Updated to {m['ver']}! Restart the app now?"):
            self.bridge.stop()
            self.destroy()
            try:
                if IS_WIN:
                    subprocess.Popen([sys.executable, me], cwd=os.path.dirname(me), creationflags=0x00000008)
                else:
                    subprocess.Popen([sys.executable, me], cwd=os.path.dirname(me), start_new_session=True)
            finally:
                os._exit(0)

    # ----------------------------------------------------------- scan
    def scan(self, auto=False):
        if getattr(self, "_scanning", False) or (self.engine and self.engine.is_alive()):
            return
        p = self.target_path()
        if p and (not os.path.isdir(p) or is_system_disk(p)):
            p = None
        photo = self.photo_src
        if not p and not photo:
            if not auto:
                messagebox.showinfo(APP, "Pick the SD card at the top (and/or add a photo of its label), then press Scan.")
            return
        self._scanning = True
        self.scan_btn.configure(state="disabled", text="Scanning…")
        self.phase_lbl.configure(text="Scanning the card…")
        self.result_txt.delete("1.0", "end")
        self.result_txt.insert("end", "🔍 Scanning…\n", "big")
        self.result_txt.insert("end", "Reading the card's chip and disk info" + (", reading the label photo" if photo else "")
                               + " and checking the community database.\n", "muted")

        def work():
            try:
                res = deep_scan(p, photo)
            except Exception as e:
                res = ({}, [f"Scan problem: {e}"])
            self.q.put({"type": "scan", "found": res[0], "lines": res[1]})
        threading.Thread(target=work, daemon=True).start()

    def apply_scan(self, found, lines):
        self._scanning = False
        self.scan_btn.configure(state="normal", text="🔍 Scan card")
        self.phase_lbl.configure(text="Scan done - check the details, then press Start")
        filled = []
        for k in ("nickname", "brand", "model"):
            if found.get(k) and not self.v[k].get().strip():
                self.v[k].set(found[k]); filled.append(k)
        if found.get("labeled_gb"):
            cur = self.v["labeled_gb"].get().strip()
            if not cur or cur == getattr(self, "_auto_gb", None):
                self.v["labeled_gb"].set(f"{found['labeled_gb']:g}"); self._auto_gb = f"{found['labeled_gb']:g}"; filled.append("size")
        if found.get("claimed_class") and self.v["claimed_class"].get() == "Unknown":
            self.v["claimed_class"].set(found["claimed_class"]); filled.append("speed mark")
        if found.get("claimed_app") and self.v["claimed_app"].get() not in ("A1", "A2"):
            self.v["claimed_app"].set(found["claimed_app"]); filled.append("app class")
        if found.get("color") and not getattr(self, "_color_user", False):
            self.color = found["color"]; self.color_btn.configure(bg=self.color, activebackground=self.color); filled.append("color")
        extra = []
        if found.get("used_for"):
            extra.append("used for " + found["used_for"])
        if found.get("label_speed"):
            extra.append(f"label says up to {found['label_speed']} MB/s")
        if extra and not self.v["notes"].get().strip():
            self.v["notes"].set("; ".join(extra)); filled.append("notes")
        if found.get("_info"):
            self.cur_info = found["_info"]
        tx = self.result_txt
        tx.delete("1.0", "end")
        tx.insert("end", "🔍 Scan results\n", "big")
        for ln in lines:
            tag = "bad" if ("FAKE" in ln or "⚠" in ln) else "muted" if ln.startswith(("Community: no", "Chip ID (CID): not")) else ""
            tx.insert("end", "• " + ln + "\n", tag)
        tx.insert("end", "\n")
        if filled:
            tx.insert("end", "Filled in: " + ", ".join(filled) + ". ", "good")
        tx.insert("end", "Fields you already typed were left alone. Check them against the label, then press Start.\n", "muted")
        self.schedule_art()

    # ----------------------------------------------------------- run
    def start(self):
        if self.do_destroy.get():
            return self.start_destructive(path=self.target_path())
        p = self.target_path()
        if not p or not os.path.isdir(p):
            messagebox.showerror(APP, "Pick the SD card first.")
            return
        if is_system_disk(p):
            messagebox.showerror(APP, "That is your system disk (where the operating system lives).\n\n"
                                      "Put the SD card in a card reader and pick it instead.")
            return
        try:
            passes = max(1, int(self.passes.get()))
        except ValueError:
            passes = 1
        opts = {"passes": passes, "iops": self.do_iops.get(), "cleanup": self.do_clean.get()}
        if self.mode.get() == "quick":
            try:
                opts["limit_bytes"] = int(float(self.quick_gb.get()) * 1e9)
            except ValueError:
                opts["limit_bytes"] = int(4e9)
        if not os.access(p, os.W_OK):
            messagebox.showerror(APP, "Can't write to that card. Is the lock switch on the side of the card pushed down?")
            return
        self.run_meta = self.meta()
        self.run_info = card_info(p)
        self.run_target = p
        self.run_opts = opts
        self.w_pts, self.r_pts, self.bad_pts = [], [], []
        self.errors = 0
        self.t_start = time.time()
        self.result_txt.delete("1.0", "end")
        self.result_txt.insert("end", f"Testing {p} …\n", "big")
        self.result_txt.insert("end", "You can keep using the computer. Don't pull the card out until it's done.\n", "muted")
        self.report_btn.configure(state="disabled")
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.engine = TestEngine(p, opts, self.q)
        self.engine.start()

    def stop(self):
        if self.engine and self.engine.is_alive():
            self.engine.stop()
            self.phase_lbl.configure(text="Stopping…")

    # ----------------------------------------------------------- destructive test
    def _destroy_toggled(self):
        self.safe_note.configure(text=("⚠ All data on the card will be erased (the card isn't harmed).\n100% of it gets tested. You'll type ERASE first."
                                       if self.do_destroy.get() else
                                       "Your files on the card are not touched.\nOnly free space is used for test files."),
                                 foreground=RED if self.do_destroy.get() else MUTED)
        if self.do_destroy.get():
            messagebox.showwarning(APP, "Destructive full-card test: maximum validation\n\n"
                                        "• 'Destructive' only means the DATA on the card is erased: your files and its partitions.\n"
                                        "• It does NOT harm the card. Writing it once is normal use, just like filling it with photos.\n"
                                        "• In return, 100% of the card, every single bit, is written and checked. That's the most\n"
                                        "  thorough test there is, and the only kind accepted by the public database.\n"
                                        "• Copy off anything you want to keep first.\n"
                                        "• Needs admin rights (password / Windows approval).\n"
                                        "• Afterwards the card is formatted again (named SDTEST), ready to use.\n\n"
                                        "You'll see the card's details and type ERASE before anything happens.")

    def start_destructive(self, path=None, dev=None):
        if self.engine and self.engine.is_alive():
            return
        try:
            tgt = destructive_target(path=path, dev=dev)
        except Exception as e:
            messagebox.showerror(APP, f"Can't run a destructive test on that:\n\n{e}")
            return
        w = tk.Toplevel(self); w.title("Erase and test the whole card"); w.configure(bg=PANEL); w.grab_set()
        tk.Label(w, bg=PANEL, fg=FG, justify="left", font=("TkDefaultFont", 11), text=(
            f"⚠ This ERASES ALL DATA on:\n\n     {tgt['name']}   ·   {human(tgt['size'])}   ({tgt['dev']})\n\n"
            "The card itself is not harmed. Every bit of it is written and checked (100% validation),\n"
            "then it's formatted again (SDTEST), ready to use.\n"
            "Make sure this is the right card, and that you've copied off anything you want to keep.\n\nType ERASE to confirm:")).pack(padx=20, pady=(16, 6), anchor="w")
        e = ttk.Entry(w, width=20); e.pack(padx=20, anchor="w"); e.focus()
        fmt = tk.BooleanVar(value=True)
        tk.Checkbutton(w, text="Format the card again when done", variable=fmt, bg=PANEL, fg=FG, selectcolor="#0d1220",
                       activebackground=PANEL).pack(padx=20, pady=(8, 0), anchor="w")

        def go():
            if e.get().strip() != "ERASE":
                messagebox.showinfo(APP, "Type ERASE (in capitals) to confirm.", parent=w); return
            w.destroy()
            self._launch_raw(tgt, fmt.get())
        r = tk.Frame(w, bg=PANEL); r.pack(padx=20, pady=16, anchor="e")
        ttk.Button(r, text="Cancel", command=w.destroy).pack(side="right")
        ttk.Button(r, text="Erase and test", style="Stop.TButton", command=go).pack(side="right", padx=8)

    def _launch_raw(self, tgt, fmt):
        try:
            passes = max(1, int(self.passes.get()))
        except ValueError:
            passes = 1
        import tempfile
        prog = os.path.join(tempfile.gettempdir(), f"sdv_raw_{int(time.time())}.jsonl")
        open(prog, "w").close()
        try:
            os.chmod(prog, 0o666)
        except Exception:
            pass
        me = os.path.abspath(__file__)
        args = ["--raw-test", tgt["dev"], "--progress", prog, "--passes", str(passes), "--size", str(tgt["size"])]
        if not fmt:
            args.append("--no-format")
        if tgt.get("disk_num") is not None:
            args += ["--win-disk", str(tgt["disk_num"])]
        job = RawJob(prog)
        try:
            if IS_WIN:
                py = sys.executable.replace("pythonw.exe", "python.exe")
                params = " ".join(f'"{a}"' for a in [me] + args)
                rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", py, params, os.path.dirname(me), 0)
                if rc <= 32:
                    raise RuntimeError("Windows didn't allow admin rights.")
            else:
                if not shutil.which("pkexec"):
                    raise RuntimeError("pkexec isn't installed (sudo apt install policykit-1).")
                job.proc = subprocess.Popen(["pkexec", sys.executable, me] + args)
        except Exception as ex:
            messagebox.showerror(APP, f"Couldn't start the admin helper:\n{ex}")
            return
        p = self.target_path() or tgt["dev"]
        self.run_meta = self.meta()
        self.run_info = card_info(p) if p and os.path.isdir(p) else {}
        self.run_info.update({"device": tgt["dev"]})
        if not self.run_info.get("sd_cid") and getattr(self, "_pi_state", {}).get("dev") == tgt["dev"]:
            self.run_info.update({k: v for k, v in self._pi_state.items() if k.startswith("sd_") or k == "manufacturer"})
        self.run_target = p
        self.w_pts, self.r_pts, self.bad_pts = [], [], []
        self.errors = 0
        self.t_start = time.time()
        self.result_txt.delete("1.0", "end")
        self.result_txt.insert("end", f"🧨 Destructive test of {tgt['name']} ({human(tgt['size'])})\n", "big")
        self.result_txt.insert("end", "Approve the admin request (password / Windows prompt) to begin.\n", "muted")
        self.report_btn.configure(state="disabled")
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.phase_lbl.configure(text="Waiting for admin approval…")
        self.engine = job
        threading.Thread(target=self._tail_raw, args=(job,), daemon=True).start()

    def _tail_raw(self, job):
        pos, buf, started, t0 = 0, "", False, time.time()
        while True:
            try:
                with open(job.progress, encoding="utf-8") as f:
                    f.seek(pos); chunk = f.read(); pos = f.tell()
            except Exception:
                chunk = ""
            buf += chunk
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                try:
                    m = json.loads(line)
                except Exception:
                    continue
                started = True
                if m.get("type") == "note":
                    m = {"type": "progress_note", "msg": m.get("msg", "")}
                self.q.put(m)
                if m.get("type") in ("done", "error"):
                    job.done = True
                    return
            died = job.proc is not None and job.proc.poll() is not None
            if (died and not started) or (not started and IS_WIN and time.time() - t0 > 180):
                job.done = True
                self.q.put({"type": "error", "msg": "The destructive test didn't start (admin permission not given?)."})
                return
            if died and started:
                time.sleep(1)
                if job.done:
                    return
                if pos == os.path.getsize(job.progress):
                    job.done = True
                    self.q.put({"type": "error", "msg": "The admin helper stopped unexpectedly."})
                    return
            time.sleep(0.3)

    def poll(self):
        """Handles messages from background work. One bad message must never stop the others."""
        try:
            for _ in range(200):
                try:
                    m = self.q.get_nowait()
                except queue.Empty:
                    break
                try:
                    self.handle(m)
                except Exception:
                    err = traceback.format_exc()
                    try:
                        os.makedirs(CATALOG_DIR, exist_ok=True)
                        with open(os.path.join(CATALOG_DIR, "error_log.txt"), "a", encoding="utf-8") as f:
                            f.write(f"--- {datetime.datetime.now():%Y-%m-%d %H:%M:%S} v{VERSION} ({m.get('type')})\n{err}\n")
                    except Exception:
                        pass
                    if m.get("type") == "public":
                        self._syncing = False
        finally:
            self.after(150, self.poll)

    def handle(self, m):
        t = m["type"]
        if t == "progress_note":
            self.phase_lbl.configure(text=m["msg"])
        elif t == "scan":
            self.apply_scan(m["found"], m["lines"])
        elif t == "phone_opened":
            if getattr(self, "phone_status", None):
                self.phone_status.configure(text="📱 Phone connected - take the photo on your phone")
        elif t == "phone_photo" and getattr(self, "_edit_photo_cb", None):
            try:
                self._edit_photo_cb(m["path"])
                self.phone_status.configure(text="✅ Photo received! Added to the card you're editing.")
            except Exception:
                self._edit_photo_cb = None
        elif t == "phone_photo":
            self.photos.append(m["path"]); self.photo_src = m["path"]
            self._gidx["pic"] = len(self.photos) - 1
            self.update_art()
            if getattr(self, "phone_win", None):
                try:
                    self.phone_status.configure(text="✅ Photo received! Scanning it… (you can send another)")
                except Exception:
                    pass
            self.deiconify(); self.lift()
            self.scan(auto=True)
        elif t == "update":
            self._update_result(m)
        elif t == "public":
            self._public_result(m)
        elif t == "pi_fmt":
            self._pi_sig = None
            if m["code"] == 0:
                self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  formatted ✔ - ready\n")
                self.after(2500, lambda: self.pi_use_card(start=self.pi_auto.get()))
            else:
                self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  format failed\n")
                messagebox.showerror(APP, "Formatting didn't work:\n" + m["out"][-500:])
            self.pi_log.see("end")
        elif t == "plan":
            self.plan = m["plan"]
            self.result_txt.insert("end", f"Will write and verify {human(m['plan'])} "
                                          f"({m['passes']} pass{'es' if m['passes'] > 1 else ''}).\n", "muted")
        elif t == "pass":
            self.w_pts, self.r_pts, self.bad_pts = [], [], []
            self.draw_graph()
        elif t == "progress":
            self.phase_lbl.configure(text=m["phase"])
            frac = m["done"] / max(1, m["total"])
            self.pbar["value"] = frac * 1000
            if m["kind"] in ("w", "r"):
                self.live["speed"].configure(text=f"{m['speed']:.1f} MB/s", fg=ACC if m["kind"] == "w" else GREEN)
                (self.w_pts if m["kind"] == "w" else self.r_pts).append((m["pos"], m["speed"]))
                self.draw_graph(incremental=True)
            else:
                self.live["speed"].configure(text="4K test", fg=ORANGE)
            self.live["done"].configure(text=f"{frac * 100:.1f} %")
            el = time.time() - self.t_start
            if frac > 0.003:
                left = el / frac - el
                self.live["eta"].configure(text=str(datetime.timedelta(seconds=int(left))))
        elif t == "bad":
            self.errors += 1
            self.bad_pts.append(m["pos"])
            self.live["errors"].configure(text=f"{self.errors} MiB", fg=RED)
            if self.errors == 1:
                self.result_txt.insert("end", f"⚠ First bad data found at {human(m['pos'])} ({m['kind']}).\n", "bad")
        elif t == "error":
            self.finish_ui()
            self.phase_lbl.configure(text="Error")
            self.result_txt.insert("end", f"\nTest stopped with an error:\n{m['msg']}\n", "bad")
            try:
                meta = getattr(self, "run_meta", None) or self.meta()
                rid = self.catalog.add({"tested_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                                        **{k: meta.get(k) for k in ("nickname", "brand", "model", "labeled_gb", "claimed_class",
                                                                    "claimed_app", "color", "notes", "bought_at", "price")},
                                        "verdict": "ERROR - " + m["msg"][:120], "grade": "?", "full_test": 0,
                                        "photos_json": json.dumps(self.photos), "photo_path": self.photos[0] if self.photos else None,
                                        "host": f"{platform.node()} ({platform.system()} {platform.machine()})"})
                self.refresh_catalog(select=rid)
                self.result_txt.insert("end", f"Saved to the catalog as #{rid} so nothing is lost.\n", "muted")
            except Exception:
                pass
            messagebox.showerror(APP, m["msg"])
        elif t == "done":
            self.finish_ui()
            self.complete(m["result"])

    def finish_ui(self):
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")

    def draw_graph(self, incremental=False):
        c = self.graph
        w, h = c.winfo_width(), c.winfo_height()
        if w < 50:
            return
        if incremental and getattr(self, "_last_draw", 0) > time.time() - 0.5:
            return
        self._last_draw = time.time()
        c.delete("all")
        pl, pb, pt, pr = 48, 26, 12, 12
        vals = [v for _, v in self.w_pts] + [v for _, v in self.r_pts]
        top = max(10, math.ceil((max(vals) if vals else 10) / 10) * 10)
        plan = max(self.plan, 1)
        X = lambda p: pl + (w - pl - pr) * p / plan
        Y = lambda v: pt + (h - pt - pb) * (1 - v / top)
        for i in range(6):
            v = top * i / 5
            c.create_line(pl, Y(v), w - pr, Y(v), fill="#1d2636")
            c.create_text(pl - 6, Y(v), text=f"{v:.0f}", fill=MUTED, anchor="e", font=("TkDefaultFont", 8))
            p = plan * i / 5
            c.create_text(X(p), h - 12, text=human(p, 0), fill=MUTED, font=("TkDefaultFont", 8))
        for p in self.bad_pts[-3000:]:
            x = X(p)
            c.create_line(x, pt, x, h - pb, fill="#7a2020")
        for pts, col in ((self.w_pts, ACC), (self.r_pts, GREEN)):
            if len(pts) > 1:
                step = max(1, len(pts) // 1200)
                flat = []
                for p, v in pts[::step]:
                    flat += [X(p), Y(v)]
                c.create_line(*flat, fill=col, width=2)
        c.create_text(pl + 8, pt + 8, text="● write", fill=ACC, anchor="w")
        c.create_text(pl + 75, pt + 8, text="● read", fill=GREEN, anchor="w")
        c.create_text(w - pr, pt + 8, text="MB/s across the card", fill=MUTED, anchor="e")

    def complete(self, res):
        meta, info = self.run_meta, self.run_info
        rid, row, verdict, grade, score, notes = record_test(self.catalog, res, meta, info, self.photos)
        report = row["report_path"]
        iops = res.get("iops") or {}
        self.last_report = report
        self.last_rid = rid
        self.report_btn.configure(state="normal")
        self.share_btn.configure(state="normal" if shareable(res) else "disabled")
        self.refresh_catalog(select=rid)

        # summary
        tx = self.result_txt
        tx.delete("1.0", "end")
        tag = "bad" if grade == "F" else "good" if grade in ("A", "B") else "warn"
        tx.insert("end", f"{verdict}\n", ("big", tag))
        tx.insert("end", f"Grade {grade}" + (f"  (score {score}/100)" if score is not None else "") + "\n\n", tag)
        for n in notes:
            tx.insert("end", "• " + n + "\n")
        W, R = res["write"], res["read"]
        tx.insert("end", "\n")
        lines = [("Card shows as", f"{human(res['fs_total'])}  ({human(res['fs_free_start'])} free)"),
                 ("Verified good", human(res["verified_bytes"])),
                 ("Bad data", f"{res['bad_chunks']} MiB, {res['bit_errors']:,} bit errors"),
                 ("Write", f"avg {W['avg']:.1f} MB/s   sustained {W['sustained']:.1f}   min {W['min']:.1f}   max {W['max']:.1f}"),
                 ("Read", f"avg {R['avg']:.1f} MB/s   min {R['min']:.1f}   max {R['max']:.1f}"),
                 ("Measured class", row["speed_rating"]),
                 ("4K random", f"read {iops['read']:.0f} / write {iops['write']:.0f} IOPS → {iops['rating']}" if iops else "not tested"),
                 ("Time", str(datetime.timedelta(seconds=int(res.get('duration', 0)))))]
        if res.get("fake"):
            lines.insert(1, ("REAL capacity", f"about {human(res['real_capacity'])}"))
        for k, v in lines:
            tx.insert("end", f"{k:<16}", "muted"); tx.insert("end", v + "\n")
        if not res.get("direct_io"):
            tx.insert("end", "\nNote: this file system didn't allow bypassing the cache; speeds may read high.\n", "warn")
        tx.insert("end", f"\nSaved to catalog (#{rid}) with report and picture.\n", "muted")
        if shareable(res):
            if self.auto_share.get():
                tx.insert("end", "Opening the public database share page in your browser - press 'Create' there to add it.\n", "good")
                self.after(1500, lambda: self.share(rid))
            else:
                tx.insert("end", "Destructive whole-card test - you can share it with the public database (button below).\n", "muted")
        else:
            tx.insert("end", "Only destructive whole-card tests can be shared with the public database.\n", "muted")
        self.phase_lbl.configure(text="Done – " + verdict.split(" - ")[0])
        self.pbar["value"] = 1000
        self.live["eta"].configure(text="0:00:00")
        self.photo_src = None
        self.photos = []
        self._gidx["pic"] = 0
        self.update_art()
        self.clear_draft()
        if getattr(self, "pi_auto", None) is not None and self.pi_auto.get():
            self.pi_log.insert("end", f"{datetime.datetime.now():%H:%M}  done: {verdict}. Eject, then insert the next card.\n")
            self.pi_log.see("end")
            self.after(500, lambda: self.nb.select(self.tab_pi))
        self.bell()

    # ------------------------------------------------------- catalog
    def refresh_catalog(self, select=None):
        self.tree.delete(*self.tree.get_children())
        if getattr(self, "view", None) is not None and self.view.get() == "public":
            q = self.search.get().strip().lower()
            rows = [(i, r) for i, r in enumerate(self.public)
                    if not q or q in " ".join(str(r.get(k, "")) for k in ("brand", "model", "verdict", "bought_at", "submitted_by")).lower()]
            for i, r in rows:
                tag = "F" if r.get("grade") == "F" else "ok" if r.get("grade") in ("A", "B") else ""
                self.tree.insert("", "end", iid=f"p{i}", tags=(tag,), values=(
                    r.get("tested_on", ""), r.get("grade", ""), "@" + str(r.get("submitted_by", "")), r.get("brand", ""),
                    f"{float(r.get('labeled_gb') or 0):g} GB", f"{float(r.get('verified_gb') or 0):.1f} GB",
                    f"{float(r.get('write_avg') or 0):.1f}", f"{float(r.get('read_avg') or 0):.1f}",
                    str(r.get("speed_rating", "")).split(" /")[0], r.get("verdict", "")))
            self.cat_count.configure(text=f"{len(rows)} public result{'s' if len(rows) != 1 else ''}"
                                     + ("" if self.public else " (press ⟳ Sync now)"))
            return
        rows = self.catalog.all(self.search.get().strip())
        for r in rows:
            tag = "F" if r["grade"] == "F" else "ok" if r["grade"] in ("A", "B") else ""
            self.tree.insert("", "end", iid=str(r["id"]), tags=(tag,), values=(
                r["tested_at"], r["grade"] or "", r["nickname"] or "", r["brand"] or "", f"{r['labeled_gb']:g} GB" if r["labeled_gb"] else "?",
                human(r["verified_bytes"]), f"{(r['write_avg'] or 0):.1f}", f"{(r['read_avg'] or 0):.1f}",
                (r["speed_rating"] or "").split(" /")[0], r["verdict"] or ""))
        self.cat_count.configure(text=f"{len(rows)} test{'s' if len(rows) != 1 else ''}")
        if select:
            self.tree.selection_set(str(select)); self.tree.see(str(select))

    def sel(self):
        s = self.tree.selection()
        if not s or s[0].startswith("p"):
            return None
        return self.catalog.get(int(s[0]))

    def sel_public(self):
        s = self.tree.selection()
        if s and s[0].startswith("p"):
            i = int(s[0][1:])
            return self.public[i] if i < len(self.public) else None
        return None

    def show_public(self, r):
        meta = {k: r.get(k) for k in ("brand", "model", "claimed_class", "claimed_app", "color")}
        meta["labeled_gb"] = float(r.get("labeled_gb") or 0)
        art = make_card_art(meta, r.get("verdict"), r.get("grade"), scale=0.5) if HAVE_PIL else None
        self._gidx["det"] = 0
        self._gallery(self.det_img, "det", [art] if art is not None else [])
        t = self.det_txt
        t.delete("1.0", "end")
        t.insert("end", f"🌐 {r.get('brand', '')} {r.get('model', '')} {float(r.get('labeled_gb') or 0):g} GB\n")
        t.insert("end", f"{r.get('verdict', '')}  ·  Grade {r.get('grade', '')}\n\n")
        for k, v in (("Shared by", "@" + str(r.get("submitted_by", ""))), ("Tested", r.get("tested_on", "")),
                     ("Label", f"{r.get('claimed_class', '')} {r.get('claimed_app', '')}"),
                     ("Shows as", f"{r.get('shows_gb', '')} GB"), ("Verified", f"{r.get('verified_gb', '')} GB"),
                     ("Real size", f"{r.get('real_gb')} GB (FAKE)" if r.get("fake") else "as labeled"),
                     ("Write", f"{r.get('write_avg')} MB/s (sust. {r.get('write_sustained')})"), ("Read", f"{r.get('read_avg')} MB/s"),
                     ("Class", r.get("speed_rating", "")), ("App", r.get("app_rating", "")),
                     ("Bought", f"{r.get('bought_at') or '-'} {r.get('price') or ''}"), ("Tested with", r.get("source") or "app"),
                     ("Same card as before", "yes" if r.get("card_uid") and sum(1 for x in self.public if x.get("card_uid") == r.get("card_uid")) > 1 else "-")):
            t.insert("end", f"{k}: {v}\n")
        t.insert("end", "\nDouble-click to open its page on The Flash Standard.\n")

    # ------------------------------------------------ public database sync
    def sync_public(self, silent=True):
        if not silent:
            self._sync_loud = True                      # the person asked: always show them the result
        if getattr(self, "_syncing", False) and time.time() - getattr(self, "_sync_started", 0) < 30:
            self.sync_lbl.configure(text="☁ Syncing… (already on it)")
            return                                      # the sync already running will report back
        self._syncing = True
        self._sync_started = time.time()
        self.sync_lbl.configure(text="☁ Syncing…")
        self.configure(cursor="watch") if not silent else None

        def work():
            import urllib.request
            try:
                req = urllib.request.Request(COMMUNITY_PAGE + "cards.json?t=" + str(int(time.time())), headers={"User-Agent": APP})
                with urllib.request.urlopen(req, timeout=12) as r:
                    rows = json.loads(r.read().decode("utf-8"))
                self.q.put({"type": "public", "rows": rows if isinstance(rows, list) else [], "silent": silent})
            except Exception as e:
                self.q.put({"type": "public", "error": str(e), "silent": silent})
        threading.Thread(target=work, daemon=True).start()

    def _public_result(self, m):
        self._syncing = False
        self.configure(cursor="")
        if getattr(self, "_sync_loud", False):
            m = dict(m, silent=False)
            self._sync_loud = False
        if m.get("error"):
            self.sync_lbl.configure(text="☁ Couldn't reach the public database")
            if not m["silent"]:
                messagebox.showerror(APP, f"Couldn't sync with the public database:\n{m['error']}")
            return
        self.public = m["rows"]
        ids = {r.get("test_id") for r in self.public if r.get("test_id")}
        marked = 0
        for r in self.catalog.all():
            if r["test_id"] and r["test_id"] in ids and r["shared"] != "✓ in public database":
                self.catalog.update(r["id"], shared="✓ in public database"); marked += 1
            elif r["test_id"] and r["test_id"] not in ids and (r["shared"] or "").startswith(("✓", "removal sent")):
                self.catalog.update(r["id"], shared="removed from public database")
        pending = self.pending_shares()
        self.sync_lbl.configure(text=f"☁ Public database: {len(self.public)} cards · synced {datetime.datetime.now():%H:%M}"
                                     + (f" · {marked} of yours confirmed" if marked else ""))
        if pending and self.auto_share.get():
            self.pending_btn.configure(text=f"⬆ Share {len(pending)} new")
            self.pending_btn.pack(side="left")
        else:
            self.pending_btn.pack_forget()
        self.refresh_catalog()
        if not m["silent"]:
            removed = sum(1 for r in self.catalog.all() if (r["shared"] or "") == "removed from public database")
            messagebox.showinfo(APP, f"Synced! The public database has {len(self.public)} card result(s)."
                                     + (f"\n{marked} of your tests confirmed in it." if marked else "")
                                     + (f"\n{removed} of your tests are marked as removed from it." if removed else "")
                                     + (f"\n{len(pending)} of your full tests aren't in it yet." if pending else ""))

    def pending_shares(self):
        out = []
        for r in self.catalog.all():
            if not r["full_test"] or (r["shared"] or "").startswith(("✓", "removal", "removed")):
                continue
            try:
                if not shareable(json.loads(r["result_json"] or "{}")):
                    continue
            except Exception:
                continue
            out.append(r)
        return out

    def share_pending(self):
        pend = [r for r in self.pending_shares() if not r["shared"]] or self.pending_shares()
        if not pend:
            return
        if not messagebox.askyesno(APP, f"Share {len(pend)} full test(s) with the public database?\n\n"
                                        "Your browser opens one ready-made post per test. Press 'Create' on each.\n"
                                        "No names, serial numbers or photos are sent."):
            return
        for n, r in enumerate(pend[:10]):
            self.after(n * 1500, lambda rid=r["id"]: self.share(rid))
        if len(pend) > 10:
            messagebox.showinfo(APP, "Opening the first 10 now. Press the button again for the rest.")

    def show_entry(self, keep=False):
        pr = self.sel_public()
        if pr is not None:
            if not keep:
                self.show_public(pr)
            return
        r = self.sel()
        if not r:
            return
        if not keep and getattr(self, "_det_rid", None) != r["id"]:
            self._gidx["det"] = 0
        self._det_rid = r["id"]
        items = row_photos(r) + ([r["art_path"]] if r["art_path"] and os.path.exists(r["art_path"]) else [])
        self._gallery(self.det_img, "det", items)
        if keep:
            return
        t = self.det_txt
        t.delete("1.0", "end")
        t.insert("end", f"{r['nickname'] or r['brand'] or 'Card'}\n")
        t.insert("end", f"{r['verdict']}  ·  Grade {r['grade']}\n\n")
        for k, v in (("Brand", f"{r['brand'] or ''} {r['model'] or ''}"), ("Label", f"{(r['labeled_gb'] or 0):g} GB {r['claimed_class'] or ''} {r['claimed_app'] or ''}"),
                     ("Verified", human(r["verified_bytes"])), ("Bad", f"{r['bad_mib']} MiB"),
                     ("Write", f"{(r['write_avg'] or 0):.1f} MB/s (sust. {(r['write_sustained'] or 0):.1f})"),
                     ("Read", f"{(r['read_avg'] or 0):.1f} MB/s"), ("Class", r["speed_rating"]), ("App", r["app_rating"]),
                     ("Maker", r["manufacturer"] or "-"), ("Bought", f"{r['bought_at'] or '-'} {r['price'] or ''}"),
                     ("Card ID", (f"{r['card_uid'][:24]}… ({'chip serial' if r['uid_source'] == 'chip' else 'volume serial'})" if r["card_uid"] else "not available")),
                     ("Tested", r["tested_at"]), ("Full test", "yes" if r["full_test"] else "no (quick)"),
                     ("Shared", r["shared"] or "no"), ("Notes", r["notes"] or "")):
            t.insert("end", f"{k}: {v}\n")
        hist = self.catalog.history(r["nickname"] or "", r["cid"] or "", r["card_uid"] or "")
        if len(hist) > 1:
            t.insert("end", f"\nTested {len(hist)} times:\n")
            for h in hist:
                t.insert("end", f"  {h['tested_at']}  {h['grade']}  W {(h['write_avg'] or 0):.0f} R {(h['read_avg'] or 0):.0f}\n")

    def edit_entry(self):
        r = self.sel()
        if not r:
            messagebox.showinfo(APP, "Pick a card in the list first (under My cards).")
            return
        r = dict(r); rid = r["id"]
        w = tk.Toplevel(self); w.title("Edit card"); w.configure(bg=PANEL); w.transient(self)
        w.columnconfigure(1, weight=1)
        tk.Label(w, text=f"✏ {r['nickname'] or r['brand'] or 'Card'}", bg=PANEL, fg=FG, font=("TkDefaultFont", 14, "bold"),
                 anchor="w").grid(row=0, column=0, columnspan=2, sticky="we", padx=16, pady=(14, 2))
        tk.Label(w, text=f"Tested {r['tested_at']}  ·  {r['verdict']}  ·  test results can't be changed, only the card's details.",
                 bg=PANEL, fg=MUTED, anchor="w", wraplength=760, justify="left").grid(row=1, column=0, columnspan=2, sticky="we", padx=16)
        # ---- photos (left)
        pf = tk.Frame(w, bg=PANEL); pf.grid(row=2, column=0, sticky="n", padx=(16, 8), pady=10)
        cv = tk.Canvas(pf, width=260, height=320, bg="#0d1220", highlightthickness=0); cv.pack()
        keep = list(row_photos(r)); new = []
        idx = {"i": 0}
        refs = {}

        def items():
            return keep + new

        def draw():
            cv.delete("all")
            its = items()
            if not its:
                cv.create_text(130, 160, text="No photos yet.\nAdd one below.", fill=MUTED, justify="center")
                return
            idx["i"] %= len(its)
            self._show_on(cv, "edit", path=its[idx["i"]])
            cv.create_text(130, 312, text=f"{idx['i'] + 1} / {len(its)}", fill=MUTED)
            if len(its) > 1:
                for x, d in ((14, -1), (246, 1)):
                    pts = (x - 8 * d, 150, x + 6 * d, 138, x + 6 * d, 162)
                    tag = f"arr{d}"
                    cv.create_polygon(*pts, fill="#ffffff", outline="", tags=tag)
                    cv.tag_bind(tag, "<Button-1>", lambda e, d=d: (idx.update(i=idx["i"] + d), draw()))

        def add_files():
            ps = filedialog.askopenfilenames(parent=w, title="Photos of the SD card",
                                             filetypes=[("Pictures", "*.jpg *.jpeg *.png *.gif *.bmp *.webp *.heic"), ("All", "*.*")])
            for p in ps:
                new.append(p)
            if ps:
                idx["i"] = len(items()) - 1; draw()

        def add_phone_path(p):
            new.append(p); idx["i"] = len(items()) - 1; draw(); w.lift()

        def from_phone():
            self._edit_photo_cb = add_phone_path
            self.phone_photo()

        def remove():
            its = items()
            if not its:
                return
            p = its[idx["i"]]
            (keep if p in keep else new).remove(p)
            draw()

        def read_label():
            its = items()
            if not its:
                messagebox.showinfo(APP, "Add a photo of the label first.", parent=w); return
            p = its[idx["i"]]
            text, note = ocr_photo(p)
            found = parse_label_text(text) if text else {}
            col = photo_color(p)
            got = []
            for k in ("brand", "model"):
                if found.get(k) and not V[k].get().strip():
                    V[k].set(found[k]); got.append(k)
            if found.get("labeled_gb"):
                V["labeled_gb"].set(f"{found['labeled_gb']:g}"); got.append("size")
            if found.get("claimed_class") and V["claimed_class"].get() in ("", "Unknown"):
                V["claimed_class"].set(found["claimed_class"]); got.append("speed mark")
            if found.get("claimed_app") and not V["claimed_app"].get():
                V["claimed_app"].set(found["claimed_app"]); got.append("A1/A2")
            if col:
                color["c"] = col; cbtn.configure(bg=col); got.append("color")
            messagebox.showinfo(APP, ("Filled in: " + ", ".join(got)) if got else (note or "Couldn't read the label in that photo."), parent=w)
        self.attach_zoom(cv, "edit", lambda: draw())
        rowb = tk.Frame(pf, bg=PANEL); rowb.pack(fill="x", pady=(8, 0))
        ttk.Button(rowb, text="📁 Add photo", command=add_files).pack(side="left", fill="x", expand=True)
        ttk.Button(rowb, text="📱 From phone", command=from_phone).pack(side="left", fill="x", expand=True, padx=4)
        rowc = tk.Frame(pf, bg=PANEL); rowc.pack(fill="x", pady=(4, 0))
        def crop():
            its = items()
            if not its:
                messagebox.showinfo(APP, "Add a photo first.", parent=w); return
            p = its[idx["i"]]
            out = self.crop_photo(p, parent=w)
            if out:
                lst = keep if p in keep else new
                lst[lst.index(p)] = out
                draw()
        ttk.Button(rowc, text="✂ Crop", command=crop).pack(side="left", fill="x", expand=True, padx=(0, 4))
        ttk.Button(rowc, text="🔍 Read label", command=read_label).pack(side="left", fill="x", expand=True)
        ttk.Button(rowc, text="🗑 Remove", command=remove).pack(side="left", fill="x", expand=True, padx=4)
        # ---- details (right)
        ff = tk.Frame(w, bg=PANEL); ff.grid(row=2, column=1, sticky="new", padx=(8, 16), pady=10)
        V = {}
        fields = (("Nickname", "nickname"), ("Brand", "brand"), ("Model / line", "model"), ("Size on label (GB)", "labeled_gb"),
                  ("Bought at", "bought_at"), ("Price paid", "price"))
        for i, (txt, k) in enumerate(fields):
            tk.Label(ff, text=txt, bg=PANEL, fg=FG, anchor="w").grid(row=i, column=0, sticky="w", pady=3)
            val = r.get(k)
            V[k] = tk.StringVar(value=(f"{val:g}" if k == "labeled_gb" and val else (val or "")))
            if k in ("brand", "model", "bought_at"):
                e = self.remember_entry(ff, V[k], k, 34, brand_var=V.get("brand") if k == "model" else None)
            elif k == "price":
                e = self.price_entry(ff, V[k], 34)
            else:
                e = ttk.Entry(ff, textvariable=V[k], width=34)
            e.grid(row=i, column=1, sticky="we", pady=3)
        n = len(fields)
        tk.Label(ff, text="Label speed", bg=PANEL, fg=FG, anchor="w").grid(row=n, column=0, sticky="w", pady=3)
        V["claimed_class"] = tk.StringVar(value=r.get("claimed_class") or "Unknown")
        ttk.Combobox(ff, textvariable=V["claimed_class"], values=CLAIM_OPTIONS, state="readonly", width=18).grid(row=n, column=1, sticky="w")
        tk.Label(ff, text="App class", bg=PANEL, fg=FG, anchor="w").grid(row=n + 1, column=0, sticky="w", pady=3)
        V["claimed_app"] = tk.StringVar(value=r.get("claimed_app") or "")
        ttk.Combobox(ff, textvariable=V["claimed_app"], values=APP_OPTIONS, state="readonly", width=18).grid(row=n + 1, column=1, sticky="w")
        tk.Label(ff, text="Card color", bg=PANEL, fg=FG, anchor="w").grid(row=n + 2, column=0, sticky="w", pady=3)
        color = {"c": r.get("color") or "#1f2a44"}

        def pick():
            from tkinter import colorchooser
            c = colorchooser.askcolor(color["c"], parent=w)[1]
            if c:
                color["c"] = c; cbtn.configure(bg=c)
        cbtn = tk.Button(ff, text="      ", bg=color["c"], relief="flat", width=6, command=pick); cbtn.grid(row=n + 2, column=1, sticky="w", pady=3)
        tk.Label(ff, text="Notes", bg=PANEL, fg=FG, anchor="nw").grid(row=n + 3, column=0, sticky="nw", pady=3)
        notes = tk.Text(ff, width=34, height=5, bg="#0d1220", fg=FG, insertbackground=FG, relief="flat", wrap="word")
        notes.insert("1.0", r.get("notes") or ""); notes.grid(row=n + 3, column=1, sticky="we", pady=3)
        ff.columnconfigure(1, weight=1)
        bf = tk.Frame(w, bg=PANEL); bf.grid(row=3, column=0, columnspan=2, sticky="we", padx=16, pady=(4, 16))

        def close():
            self._edit_photo_cb = None
            w.destroy()

        def save():
            try:
                gb = float(V["labeled_gb"].get().replace(",", ".").lower().replace("gb", "").strip() or 0)
            except ValueError:
                messagebox.showerror(APP, "The size on the label should be a number, like 64.", parent=w); return
            app = V["claimed_app"].get()
            f = {k: V[k].get().strip() for k in ("nickname", "brand", "model", "bought_at", "price", "claimed_class")}
            f["price"] = fmt_price(f["price"])
            f.update(labeled_gb=gb, claimed_app=app if app in ("A1", "A2") else "", color=color["c"],
                     notes=notes.get("1.0", "end").strip())
            try:
                update_record(self.catalog, rid, f, new_photos=list(new), photos_keep=list(keep))
            except Exception as e:
                messagebox.showerror(APP, f"Couldn't save: {e}", parent=w); return
            close()
            self.refresh_catalog(select=rid)
            self.show_entry()
            if new and (r.get("shared") or "").startswith("✓") and messagebox.askyesno(
                    APP, "This card is in the public database. Send the new photos there too?"):
                self.share(rid)
        ttk.Button(bf, text="💾 Save", style="Go.TButton", command=save).pack(side="right")
        ttk.Button(bf, text="Cancel", command=close).pack(side="right", padx=8)
        w.protocol("WM_DELETE_WINDOW", close)
        draw()

    def open_entry_report(self):
        pr = self.sel_public()
        if pr is not None:
            key = "|".join([str(pr.get("brand", "")).strip().lower(), str(pr.get("model", "")).strip().lower(),
                            f"{float(pr.get('labeled_gb') or 0):g}"])
            webbrowser.open(COMMUNITY_PAGE + "#card=" + urllib.parse.quote(key))
            return
        r = self.sel()
        if r and r["report_path"] and os.path.exists(r["report_path"]):
            open_path(r["report_path"])

    def delete_entry(self):
        ids = [int(i) for i in self.tree.selection() if not i.startswith("p")]
        if not ids:
            messagebox.showinfo(APP, "Pick one or more of your cards in the list first (Ctrl-click or Shift-click to pick several).")
            return
        rows = [self.catalog.get(i) for i in ids]
        rows = [r for r in rows if r]
        pub_ids = {p.get("test_id") for p in (getattr(self, "public", None) or [])}
        shared = [r for r in rows if r["test_id"] and ((r["shared"] or "") or r["test_id"] in pub_ids)]
        w = tk.Toplevel(self); w.title("Delete"); w.configure(bg=PANEL); w.transient(self); w.resizable(False, False)
        what = (f"{rows[0]['nickname'] or rows[0]['brand'] or 'this card'}" if len(rows) == 1 else f"{len(rows)} tests")
        tk.Label(w, text=f"🗑 Delete {what}?", bg=PANEL, fg=FG, font=("TkDefaultFont", 14, "bold"), anchor="w").pack(fill="x", padx=18, pady=(14, 8))
        local = tk.BooleanVar(value=True)
        public = tk.BooleanVar(value=False)
        ttk.Checkbutton(w, text="Delete from my catalog on this computer (with its report and pictures)", variable=local).pack(anchor="w", padx=18)
        if shared:
            ttk.Checkbutton(w, text=f"Also remove {'it' if len(shared) == 1 else f'{len(shared)} shared tests'} from the public database "
                                    "(The Flash Standard)", variable=public).pack(anchor="w", padx=18, pady=(6, 0))
            tk.Label(w, text="Your browser opens a ready-made post; press Create. Only the database owner can remove cards: "
                             "the owner's removals happen in a minute or two, anyone else's become a request for the owner to review.",
                     bg=PANEL, fg=MUTED, anchor="w", wraplength=520, justify="left").pack(fill="x", padx=40)
        tk.Label(w, text="This can't be undone.", bg=PANEL, fg="#ff9a9a", anchor="w").pack(fill="x", padx=18, pady=(10, 0))
        b = tk.Frame(w, bg=PANEL); b.pack(fill="x", padx=18, pady=(10, 16))

        def go():
            if not local.get() and not public.get():
                w.destroy(); return
            if public.get() and shared:
                webbrowser.open(removal_url(shared))
                if not local.get():
                    for r in shared:
                        self.catalog.update(r["id"], shared="removal sent " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
            if local.get():
                for r in rows:
                    self.catalog.delete(r["id"])
                self.det_txt.delete("1.0", "end"); self.det_img.delete("all")
            w.destroy()
            self.refresh_catalog()
        ttk.Button(b, text="🗑 Delete", style="Stop.TButton", command=go).pack(side="right")
        ttk.Button(b, text="Cancel", command=w.destroy).pack(side="right", padx=8)
        w.bind("<Escape>", lambda e: w.destroy())

    def retest(self):
        r = self.sel()
        if not r:
            return
        for k in ("nickname", "brand", "model", "notes", "bought_at", "price"):
            self.v[k].set(r[k] or "")
        self.v["labeled_gb"].set(f"{r['labeled_gb']:g}" if r["labeled_gb"] else "")
        self.v["claimed_class"].set(r["claimed_class"] or "Unknown")
        self.v["claimed_app"].set(r["claimed_app"] or APP_OPTIONS[0])
        if r["color"]:
            self.color = r["color"]; self.color_btn.configure(bg=self.color)
        self.photos = row_photos(r)
        self.photo_src = self.photos[-1] if self.photos else None
        self._gidx["pic"] = 0
        self.update_art()
        self.nb.select(self.tab_test)

    def export_csv(self):
        p = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="sd_card_catalog.csv",
                                         filetypes=[("CSV", "*.csv")])
        if p:
            self.catalog.export_csv(p)
            messagebox.showinfo(APP, f"Saved {p}")

    def on_close(self):
        if self.engine and self.engine.is_alive():
            if not messagebox.askyesno(APP, "A test is running. Stop it and quit?"):
                return
            self.engine.stop()
            self.engine.join(timeout=8)
            try:                                   # save the partial result before closing
                while True:
                    m = self.q.get_nowait()
                    if m["type"] in ("done", "error"):
                        self.handle(m) if m["type"] == "done" else None
            except queue.Empty:
                pass
            except Exception:
                pass
        self.save_draft()
        self.bridge.stop()
        self.destroy()


# --------------------------------------------------------------------------
def cli_test(path, gb):
    """python flashproof.py --selftest <folder> [GB]  – quick engine check without GUI"""
    q = queue.Queue()
    eng = TestEngine(path, {"limit_bytes": int(gb * 1e9), "passes": 1, "iops": True, "cleanup": True}, q)
    eng.start()
    while True:
        m = q.get()
        if m["type"] == "progress":
            print(f"\r{m['phase']:<28} {m['speed']:7.1f} MB/s  {m['done'] / max(1, m['total']) * 100:5.1f}%", end="")
        elif m["type"] in ("done", "error"):
            print()
            if m["type"] == "error":
                print(m["tb"]); return 1
            r = m["result"]
            print(judge(r, {}))
            print(json.dumps({k: v for k, v in r.items() if "samples" not in k}, indent=1, default=str))
            return 0


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--ram-sim":
        ram_mode_main(sim=sys.argv[2])
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "--raw-test":
        a = sys.argv[1:]
        opt = lambda k, d=None: a[a.index(k) + 1] if k in a else d
        raw_test_main(a[1], opt("--progress"), passes=int(opt("--passes", 1)), fmt="--no-format" not in a,
                      size=int(opt("--size", 0)), disk_num=int(opt("--win-disk")) if "--win-disk" in a else None)
        sys.exit(0)
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        sys.exit(cli_test(sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 0.2))
    if tk is None:
        print("Tkinter is missing. On Raspberry Pi: sudo apt install python3-tk")
        sys.exit(1)
    App().mainloop()
