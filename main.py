# -*- coding: utf-8 -*-
"""デスクトップランチャー v3.1 — シングルインスタンス・ホットキー設定・自動起動"""

import sys, os, io, json, csv, base64, ctypes, datetime, threading, subprocess, shutil, socket
from pathlib import Path
import webview

# ── パス定数 ──────────────────────────────────────────────────────────────────
APP_DIR        = Path(__file__).parent
DATA_DIR       = APP_DIR / "data"
LOGS_DIR       = DATA_DIR / "logs"
NIPPO_DIR      = APP_DIR / "日報"
SETTINGS       = DATA_DIR / "settings.json"
UI_HTML        = APP_DIR / "ui" / "index.html"
ICO_PATH       = APP_DIR / "launcher.ico"
CLAUDE         = Path(r"C:\Users\hirom\.local\bin\claude.exe")
DESKTOP        = Path(r"C:\Users\hirom\OneDrive\Desktop")
DESKTOP2       = Path(r"C:\Users\Public\Desktop")
DESKTOP_PATHS  = [(DESKTOP, ""), (DESKTOP2, "共有")]
STARTUP_DIR    = Path.home() / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup"
START_MENU_DIR = Path.home() / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs"

SINGLETON_PORT = 54_321
DEFAULT_HOTKEY = "<ctrl>+<shift>+<space>"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)
NIPPO_DIR.mkdir(parents=True, exist_ok=True)

# ── 隠しファイルフィルタ ──────────────────────────────────────────────────────
_ATTR_HIDDEN = 0x2
_ATTR_SYSTEM = 0x4
_SKIP_NAMES  = {"desktop.ini", "thumbs.db"}

def _should_skip(p: Path) -> bool:
    if p.name.lower() in _SKIP_NAMES or p.name.startswith("~$"):
        return True
    try:
        a = p.stat().st_file_attributes
        if a & (_ATTR_HIDDEN | _ATTR_SYSTEM):
            return True
    except Exception:
        pass
    return False

# ── パスのクリーニング ──────────────────────────────────────────────────────────
def _clean_path(path: str) -> str:
    """引用符・空白・環境変数を処理してパスを正規化する"""
    p = path.strip()
    for q_open, q_close in [('"', '"'), ("'", "'"),
                             ('“', '”'), ('„', '”'),
                             ('＂', '＂')]:
        if len(p) >= 2 and p.startswith(q_open) and p.endswith(q_close):
            p = p[len(q_open):-len(q_close)].strip()
            break
    return os.path.expandvars(p)

def _migrate_settings_paths(d: dict) -> bool:
    """settings に保存された引用符つきパスを修正する。変更があれば True を返す。"""
    changed = False
    path_map: dict = {}
    new_items = []
    for item in d.get("custom_items", []):
        item = dict(item)
        old = item.get("path", "")
        new = _clean_path(old)
        if new != old:
            path_map[old] = new
            changed = True
        item["path"] = new
        is_web = new.startswith("http://") or new.startswith("https://")
        new_ext = "" if is_web else Path(new).suffix.lower()
        if item.get("ext", "") != new_ext:
            item["ext"] = new_ext
            changed = True
        new_items.append(item)
    d["custom_items"] = new_items
    new_pinned = []
    for p in d.get("pinned", []):
        np = path_map.get(p, p)
        if np != p:
            changed = True
        new_pinned.append(np)
    d["pinned"] = new_pinned
    return changed

# ── ICO 生成 ─────────────────────────────────────────────────────────────────
def _ensure_ico():
    if ICO_PATH.exists():
        return
    try:
        from PIL import Image, ImageDraw
        sizes  = [16, 32, 48, 64, 128, 256]
        frames = []
        for sz in sizes:
            img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
            d   = ImageDraw.Draw(img)
            m   = max(1, sz // 10)
            d.ellipse([m, m, sz - m - 1, sz - m - 1], fill=(124, 95, 200, 255))
            r  = sz // 5
            cx = cy = sz // 2
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 220))
            frames.append(img)
        frames[0].save(str(ICO_PATH), format="ICO",
                       append_images=frames[1:],
                       sizes=[(s, s) for s in sizes])
    except Exception as e:
        print(f"[ico] {e}", file=sys.stderr)

# ── シングルインスタンス ─────────────────────────────────────────────────────
def _ensure_singleton(window_ref: list) -> bool:
    """True = 最初のインスタンス。False = 既に動作中（show を送信して終了）。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    try:
        srv.bind(("127.0.0.1", SINGLETON_PORT))
    except OSError:
        try:
            c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            c.settimeout(2)
            c.connect(("127.0.0.1", SINGLETON_PORT))
            c.sendall(b"show")
            c.close()
        except Exception:
            pass
        return False
    srv.listen(1)

    def _listen():
        while True:
            try:
                conn, _ = srv.accept()
                msg = conn.recv(16)
                conn.close()
                w = window_ref[0]
                if msg == b"show" and w:
                    w.show()
            except Exception:
                break

    threading.Thread(target=_listen, daemon=True).start()
    return True

# ── ショートカット作成 ─────────────────────────────────────────────────────────
def _ps_escape(s: str) -> str:
    return s.replace("'", "''")

def _create_lnk(lnk_path: Path, target: str, args: str = "",
                working_dir: str = "", icon_loc: str = "") -> bool:
    ps = (
        f"$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{_ps_escape(str(lnk_path))}'); "
        f"$s.TargetPath = '{_ps_escape(target)}'; "
        f"$s.Arguments = '{_ps_escape(args)}'; "
        f"$s.WorkingDirectory = '{_ps_escape(working_dir)}'; "
        f"$s.IconLocation = '{_ps_escape(icon_loc)}'; "
        f"$s.Description = 'デスクトップランチャー'; "
        f"$s.Save()"
    )
    r = subprocess.run(["powershell", "-Command", ps],
                       capture_output=True, text=True)
    return r.returncode == 0

def _find_pyw() -> str:
    p = shutil.which("pyw")
    if p:
        return p
    for base in [Path(sys.executable).parent]:
        for f in base.glob("pyw.exe"):
            return str(f)
    return "pyw.exe"

def _lnk_args() -> tuple:
    pyw  = _find_pyw()
    args = f'"{APP_DIR / "main.py"}"'
    work = str(APP_DIR)
    ico  = f"{ICO_PATH},0" if ICO_PATH.exists() else ""
    return pyw, args, work, ico

def _create_startup_lnk() -> bool:
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    pyw, args, work, ico = _lnk_args()
    return _create_lnk(STARTUP_DIR / "デスクトップランチャー.lnk", pyw, args, work, ico)

def _remove_startup_lnk() -> bool:
    p = STARTUP_DIR / "デスクトップランチャー.lnk"
    try:
        p.unlink(missing_ok=True)
        return True
    except Exception:
        return False

def _create_start_menu_lnk() -> bool:
    START_MENU_DIR.mkdir(parents=True, exist_ok=True)
    pyw, args, work, ico = _lnk_args()
    return _create_lnk(START_MENU_DIR / "デスクトップランチャー.lnk", pyw, args, work, ico)

# ── 設定 ──────────────────────────────────────────────────────────────────────
def _load_settings() -> dict:
    if SETTINGS.exists():
        try:
            d = json.loads(SETTINGS.read_text(encoding="utf-8"))
            if _migrate_settings_paths(d):
                _save_settings(d)
            d["custom_items"] = [i for i in d.get("custom_items", [])
                                 if not _should_skip(Path(i["path"]))]
            d.setdefault("pinned", [])
            d["pinned"] = [x for x in d["pinned"] if not _should_skip(Path(x))]
            d.setdefault("recent_tasks", [])
            d.setdefault("hidden_desktop", [])
            return d
        except Exception:
            pass
    return {"custom_items": [], "pinned": [], "recent_tasks": [], "hidden_desktop": []}

def _save_settings(d: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

# ── デスクトップアイテム ──────────────────────────────────────────────────────
def _folder_has_custom_icon(folder: Path) -> bool:
    ini = folder / "desktop.ini"
    if not ini.exists():
        return False
    try:
        t = ini.read_bytes().decode("utf-8", errors="ignore")
        return "IconResource" in t or "IconFile" in t
    except Exception:
        return False

def get_desktop_items() -> list:
    items, seen = [], set()
    for dp, badge in DESKTOP_PATHS:
        if not dp.exists():
            continue
        for p in sorted(dp.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
            if _should_skip(p):
                continue
            key = p.name.lower()
            if key in seen:
                continue
            seen.add(key)
            items.append({
                "label": p.stem if p.suffix else p.name,
                "path": str(p),
                "badge": badge,
                "source": "desktop",
                "is_dir": p.is_dir(),
                "ext": p.suffix.lower(),
                "custom_icon": p.is_dir() and _folder_has_custom_icon(p),
            })
    return items

# ── アイコン抽出 (ctypes → base64 PNG) ───────────────────────────────────────
class _SHFI(ctypes.Structure):
    _fields_ = [("hIcon", ctypes.c_void_p), ("iIcon", ctypes.c_int),
                ("dwAttributes", ctypes.c_uint32),
                ("szDisplayName", ctypes.c_wchar * 260),
                ("szTypeName", ctypes.c_wchar * 80)]

class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize",ctypes.c_uint32),("biWidth",ctypes.c_int32),
                ("biHeight",ctypes.c_int32),("biPlanes",ctypes.c_uint16),
                ("biBitCount",ctypes.c_uint16),("biCompression",ctypes.c_uint32),
                ("biSizeImage",ctypes.c_uint32),("biXPelsPerMeter",ctypes.c_int32),
                ("biYPelsPerMeter",ctypes.c_int32),("biClrUsed",ctypes.c_uint32),
                ("biClrImportant",ctypes.c_uint32)]

def _shell_icon_b64(path: str, sz: int = 48) -> str | None:
    try:
        from PIL import Image
    except ImportError:
        return None
    shfi = _SHFI()
    res  = ctypes.windll.shell32.SHGetFileInfoW(
        path, 0, ctypes.byref(shfi), ctypes.sizeof(shfi), 0x100)
    if not res or not shfi.hIcon:
        return None
    hdc = hdc_mem = hbm = None
    try:
        hdc     = ctypes.windll.user32.GetDC(None)
        hdc_mem = ctypes.windll.gdi32.CreateCompatibleDC(hdc)
        bih = _BITMAPINFOHEADER(biSize=40, biWidth=sz, biHeight=-sz,
                                biPlanes=1, biBitCount=32)
        ppvBits = ctypes.c_void_p()
        hbm = ctypes.windll.gdi32.CreateDIBSection(hdc, ctypes.byref(bih), 0,
                                                    ctypes.byref(ppvBits), None, 0)
        ctypes.windll.gdi32.SelectObject(hdc_mem, hbm)
        ctypes.windll.user32.DrawIconEx(hdc_mem, 0, 0, shfi.hIcon, sz, sz, 0, None, 0x0003)
        raw = bytearray(sz * sz * 4)
        ctypes.windll.gdi32.GetBitmapBits(hbm, len(raw),
                                           (ctypes.c_byte * len(raw)).from_buffer(raw))
        for i in range(0, len(raw), 4):
            raw[i], raw[i+2] = raw[i+2], raw[i]
        img = Image.frombytes("RGBA", (sz, sz), bytes(raw))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None
    finally:
        ctypes.windll.user32.DestroyIcon(shfi.hIcon)
        if hbm:    ctypes.windll.gdi32.DeleteObject(hbm)
        if hdc_mem: ctypes.windll.gdi32.DeleteDC(hdc_mem)
        if hdc:    ctypes.windll.user32.ReleaseDC(None, hdc)

def _dominant_hex(b64_png: str) -> str | None:
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(base64.b64decode(b64_png))).convert("RGBA").resize((16, 16))
        counts: dict = {}
        for r, g, b, a in img.getdata():
            if a < 60: continue
            if max(r,g,b) > 240 and min(r,g,b) > 215: continue
            if max(r,g,b) < 30: continue
            k = (r//32*32, g//32*32, b//32*32)
            counts[k] = counts.get(k, 0) + 1
        if not counts:
            return None
        best = max(counts, key=lambda k: counts[k])
        return "#{:02X}{:02X}{:02X}".format(*best)
    except Exception:
        return None

# ── CSV ログ ──────────────────────────────────────────────────────────────────
CSV_FIELDS = ["開始", "終了", "分", "タスク", "メモ"]

def today_csv():
    return LOGS_DIR / f"{datetime.date.today()}.csv"

def read_records() -> list:
    f = today_csv()
    if not f.exists():
        return []
    with open(f, encoding="utf-8-sig", newline="") as fp:
        return list(csv.DictReader(fp))

def _write_all(rows: list):
    with open(today_csv(), "w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)

def append_start_record(task: str):
    f = today_csv()
    write_hdr = not f.exists()
    with open(f, "a", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
        if write_hdr:
            w.writeheader()
        w.writerow({"開始": datetime.datetime.now().strftime("%H:%M:%S"),
                    "終了": "", "分": "", "タスク": task, "メモ": ""})

def finish_record(task: str, start: datetime.datetime,
                  end: datetime.datetime, memo: str = ""):
    rows = read_records()
    for r in reversed(rows):
        if r.get("タスク") == task and r.get("終了", "") == "":
            r["終了"] = end.strftime("%H:%M:%S")
            r["分"]   = str(int((end - start).total_seconds() / 60))
            r["メモ"] = memo
            _write_all(rows)
            return
    f = today_csv()
    write_hdr = not f.exists()
    with open(f, "a", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
        if write_hdr:
            w.writeheader()
        w.writerow({"開始": start.strftime("%H:%M:%S"), "終了": end.strftime("%H:%M:%S"),
                    "分": str(int((end - start).total_seconds() / 60)),
                    "タスク": task, "メモ": memo})

def find_unfinished():
    for i, r in enumerate(read_records()):
        if r.get("終了", "") == "":
            return i, r
    return None, None

def close_unfinished(idx: int):
    rows = read_records()
    end  = datetime.datetime.now()
    r    = rows[idx]
    r["終了"] = end.strftime("%H:%M:%S")
    try:
        start = datetime.datetime.combine(datetime.date.today(),
                    datetime.time.fromisoformat(r["開始"]))
        r["分"] = str(int((end - start).total_seconds() / 60))
    except Exception:
        r["分"] = "0"
    _write_all(rows)

def daily_total_minutes() -> int:
    return sum(int(r.get("分", 0) or 0) for r in read_records())

def _build_nippo_text(records: list) -> str:
    today = str(datetime.date.today())
    lines = [f"# {today} 日報", ""]
    totals: dict = {}
    for r in records:
        t = r.get("タスク", "")
        totals[t] = totals.get(t, 0) + int(r.get("分", 0) or 0)
    lines.append("## タスク別合計")
    for t, m in sorted(totals.items(), key=lambda x: -x[1]):
        lines.append(f"- {t}: {m}分")
    lines.append("\n## 詳細")
    for r in records:
        lines.append(f"- {r.get('開始','')}〜{r.get('終了','')}  "
                     f"{r.get('タスク','')}  {r.get('メモ','')}")
    return "\n".join(lines)

# ── ウィンドウ表示トグル ──────────────────────────────────────────────────────
def _toggle_window(api):
    if not api.window:
        return
    if api._win_visible:
        api.window.hide()
        api._win_visible = False
    else:
        api.window.show()
        api._win_visible = True

# ── JS API ────────────────────────────────────────────────────────────────────
class LauncherAPI:
    def __init__(self):
        self.window = None
        self._settings = _load_settings()
        self._timer_on    = False
        self._timer_start: datetime.datetime | None = None
        self._timer_task  = ""
        self._uf_idx, self._uf_rec = find_unfinished()
        self._hotkey_active: str | None = None
        self._hotkey_error:  str | None = None
        self._hotkey_obj    = None
        self._win_visible   = True

    def _on_hotkey(self):
        _toggle_window(self)

    # ── アイテム ──────────────────────────────────────────────────────────────
    def get_items(self):
        desktop = get_desktop_items()
        custom  = self._settings.get("custom_items", [])
        hidden  = set(self._settings.get("hidden_desktop", []))
        pinned  = set(self._settings.get("pinned", []))
        result  = []
        for it in desktop + custom:
            if it.get("source") == "desktop" and it["path"] in hidden:
                continue
            d = dict(it)
            d["pinned"] = d["path"] in pinned
            result.append(d)
        return json.dumps(result, ensure_ascii=False)

    def get_icon(self, path: str):
        b64 = _shell_icon_b64(path)
        if b64:
            return json.dumps({"icon": b64, "color": _dominant_hex(b64)})
        return json.dumps({"icon": None, "color": None})

    def open_item(self, path: str):
        try:
            if path.startswith("http://") or path.startswith("https://"):
                import webbrowser
                webbrowser.open(path)
                return json.dumps({"ok": True})
            p = Path(path)
            if not p.exists():
                return json.dumps(
                    {"error": f"ファイルが見つかりません:\n{path}"}, ensure_ascii=False)
            os.startfile(str(p))
            return json.dumps({"ok": True})
        except Exception as e:
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    def add_custom_item(self, label: str, path: str, is_web: bool = False):
        path   = _clean_path(path)
        is_web = path.startswith("http://") or path.startswith("https://")
        item   = {"label": label.strip() or Path(path).stem, "path": path,
                  "source": "custom", "badge": "", "is_dir": False,
                  "ext": "" if is_web else Path(path).suffix.lower(),
                  "custom_icon": False}
        self._settings.setdefault("custom_items", []).append(item)
        _save_settings(self._settings)
        return "ok"

    def remove_item(self, path: str):
        custom    = self._settings.get("custom_items", [])
        was_custom = any(i["path"] == path for i in custom)
        if was_custom:
            self._settings["custom_items"] = [i for i in custom if i["path"] != path]
        else:
            hidden = self._settings.setdefault("hidden_desktop", [])
            if path not in hidden:
                hidden.append(path)
        _save_settings(self._settings)
        return "ok"

    def browse_path(self) -> str:
        try:
            result = self.window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False)
            if result:
                return json.dumps({"path": result[0]}, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"path": None, "error": str(e)}, ensure_ascii=False)
        return json.dumps({"path": None})

    def browse_folder(self) -> str:
        try:
            result = self.window.create_file_dialog(webview.FOLDER_DIALOG, allow_multiple=False)
            if result:
                return json.dumps({"path": result[0]}, ensure_ascii=False)
        except Exception as e:
            return json.dumps({"path": None, "error": str(e)}, ensure_ascii=False)
        return json.dumps({"path": None})

    def toggle_favorite(self, path: str):
        pinned = self._settings.setdefault("pinned", [])
        if path in pinned:
            pinned.remove(path)
            is_now = False
        else:
            pinned.append(path)
            is_now = True
        _save_settings(self._settings)
        return json.dumps({"pinned": is_now})

    # ── タイマー ──────────────────────────────────────────────────────────────
    def start_timer(self, task: str):
        if self._timer_on:
            return json.dumps({"error": "already running"})
        self._timer_task  = task.strip() or "作業"
        self._timer_start = datetime.datetime.now()
        self._timer_on    = True
        append_start_record(self._timer_task)
        recent = self._settings.setdefault("recent_tasks", [])
        if self._timer_task in recent:
            recent.remove(self._timer_task)
        recent.insert(0, self._timer_task)
        self._settings["recent_tasks"] = recent[:20]
        _save_settings(self._settings)
        return json.dumps({"started": True, "task": self._timer_task})

    def stop_timer(self, memo: str = ""):
        if not self._timer_on:
            return json.dumps({"error": "not running"})
        end     = datetime.datetime.now()
        finish_record(self._timer_task, self._timer_start, end, memo)
        elapsed = int((end - self._timer_start).total_seconds())
        self._timer_on    = False
        self._timer_start = None
        self._timer_task  = ""
        return json.dumps({"stopped": True, "elapsed": elapsed,
                           "total": daily_total_minutes()})

    def get_timer_state(self):
        elapsed = 0
        if self._timer_on and self._timer_start:
            elapsed = int((datetime.datetime.now() - self._timer_start).total_seconds())
        return json.dumps({"running": self._timer_on, "task": self._timer_task,
                           "elapsed": elapsed, "total": daily_total_minutes()})

    def get_today_records(self):
        return json.dumps(read_records(), ensure_ascii=False)

    def get_recent_tasks(self):
        return json.dumps(self._settings.get("recent_tasks", []))

    # ── 未完了記録 ────────────────────────────────────────────────────────────
    def get_unfinished(self):
        if self._uf_idx is not None:
            return json.dumps({"found": True, "record": self._uf_rec})
        return json.dumps({"found": False})

    def handle_unfinished(self, action: str):
        if self._uf_idx is not None and action == "close":
            close_unfinished(self._uf_idx)
        self._uf_idx = self._uf_rec = None
        return "ok"

    # ── 日報 ──────────────────────────────────────────────────────────────────
    def make_nippo(self):
        records = read_records()
        text    = _build_nippo_text(records)
        if CLAUDE.exists():
            try:
                r = subprocess.run(
                    [str(CLAUDE), "-p",
                     f"以下の作業記録をもとに日報文を作成してください:\n{text}"],
                    capture_output=True, text=True, encoding="utf-8", timeout=60)
                if r.returncode == 0 and r.stdout.strip():
                    text = r.stdout.strip()
            except Exception:
                pass
        NIPPO_DIR.mkdir(parents=True, exist_ok=True)
        fname = NIPPO_DIR / f"{datetime.date.today()}.md"
        fname.write_text(text, encoding="utf-8")
        return json.dumps({"text": text, "file": str(fname)}, ensure_ascii=False)

    def hide_window(self):
        if self.window:
            self.window.hide()
            self._win_visible = False
        return "ok"

    # ── 設定 ──────────────────────────────────────────────────────────────────
    def get_settings(self):
        return json.dumps({
            "hotkey":         self._settings.get("hotkey", DEFAULT_HOTKEY),
            "hotkey_active":  self._hotkey_active,
            "hotkey_error":   self._hotkey_error,
            "startup":        self._settings.get("startup", False),
            "startup_exists": (STARTUP_DIR / "デスクトップランチャー.lnk").exists(),
        }, ensure_ascii=False)

    def save_hotkey(self, hotkey: str):
        hotkey = hotkey.strip()
        if not hotkey:
            return json.dumps({"error": "ホットキーが空です"})
        self._settings["hotkey"] = hotkey
        _save_settings(self._settings)
        if self._hotkey_obj:
            try:
                self._hotkey_obj.stop()
            except Exception:
                pass
            self._hotkey_obj = None
        threading.Thread(target=_run_hotkey, args=(self.window, self),
                         daemon=True).start()
        return json.dumps({"ok": True})

    def set_startup(self, enabled: bool):
        if enabled:
            ok = _create_startup_lnk()
        else:
            ok = _remove_startup_lnk()
        if ok:
            self._settings["startup"] = enabled
            _save_settings(self._settings)
        return json.dumps({"ok": ok, "startup": self._settings.get("startup", False)})

    def create_start_menu_shortcut(self):
        ok = _create_start_menu_lnk()
        return json.dumps({"ok": ok})


# ── ホットキー ────────────────────────────────────────────────────────────────
def _run_hotkey(window, api):
    try:
        from pynput import keyboard
    except ImportError as e:
        api._hotkey_error = f"pynput: {e}"
        return
    hotkey_str = api._settings.get("hotkey", DEFAULT_HOTKEY)
    try:
        h = keyboard.GlobalHotKeys({hotkey_str: lambda: api._on_hotkey()})
        api._hotkey_obj    = h
        api._hotkey_active = hotkey_str
        api._hotkey_error  = None
        h.start()
        h.join()
    except Exception as e:
        api._hotkey_obj    = None
        api._hotkey_active = None
        api._hotkey_error  = str(e)
        print(f"[hotkey] {e}", file=sys.stderr)

# ── トレイアイコン ─────────────────────────────────────────────────────────────
def _run_tray(window, api):
    try:
        import pystray
        from PIL import Image, ImageDraw
        sz  = 64
        img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        d   = ImageDraw.Draw(img)
        d.ellipse([2, 2, sz - 3, sz - 3], fill=(124, 95, 200, 255))
        d.ellipse([10, 10, sz - 11, sz - 11], fill=(160, 130, 230, 255))
        r  = 10; cx = cy = sz // 2
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 255, 255, 240))

        def on_toggle(icon, item):
            _toggle_window(api)

        def on_quit(icon, item):
            icon.stop()
            if api.window:
                api.window.destroy()

        menu = pystray.Menu(
            pystray.MenuItem("表示/非表示", on_toggle, default=True),
            pystray.MenuItem("終了", on_quit),
        )
        icon = pystray.Icon("desktop-launcher", img, "デスクトップランチャー", menu)
        icon.run_detached()
    except Exception as e:
        print(f"[tray] {e}", file=sys.stderr)

# ── エントリポイント ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    _ensure_ico()

    api        = LauncherAPI()
    window_ref = [None]

    if not _ensure_singleton(window_ref):
        sys.exit(0)   # 既に動作中 — show を送信して終了

    html_content = UI_HTML.read_text(encoding="utf-8")

    window = webview.create_window(
        title="デスクトップランチャー",
        html=html_content,
        js_api=api,
        width=960,
        height=720,
        min_size=(720, 500),
        background_color="#d8c8f5",
        easy_drag=False,
    )
    api.window    = window
    window_ref[0] = window

    def _on_closing():
        api._win_visible = False
        window.hide()
        return False

    def _on_loaded():
        window.evaluate_js("initApp()")
        sm = START_MENU_DIR / "デスクトップランチャー.lnk"
        if not sm.exists():
            threading.Thread(target=_create_start_menu_lnk, daemon=True).start()

    window.events.closing += _on_closing
    window.events.loaded  += _on_loaded

    threading.Thread(target=_run_tray,   args=(window, api), daemon=True).start()
    threading.Thread(target=_run_hotkey, args=(window, api), daemon=True).start()

    webview.start(debug=False)
