# -*- coding: utf-8 -*-
"""デスクトップランチャー v3.5 — カードの並べ替え（ドラッグ・右クリック）・種類の切り替え（Webアプリ↔Webページ）"""

import sys, os, io, json, csv, base64, ctypes, datetime, threading, subprocess, shutil, socket, time
from pathlib import Path
import webview

# ── パス定数 ──────────────────────────────────────────────────────────────────
# アプリの場所は毎回 main.py のあるフォルダから決める（フォルダを移しても動く）
APP_DIR        = Path(__file__).resolve().parent
MAIN_PY        = APP_DIR / "main.py"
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
_APPDATA       = Path(os.environ.get("APPDATA") or (Path.home() / "AppData/Roaming"))
START_MENU_DIR = _APPDATA / "Microsoft/Windows/Start Menu/Programs"
STARTUP_DIR    = START_MENU_DIR / "Startup"
TASKBAR_DIR    = _APPDATA / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
LNK_NAME       = "デスクトップランチャー.lnk"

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
    if isinstance(d.get("kinds"), dict):
        new_kinds = {}
        for p, k in d["kinds"].items():
            np = path_map.get(p, p)
            if np != p:
                changed = True
            new_kinds[np] = k
        d["kinds"] = new_kinds
    if "order" in d:
        new_order = []
        for p in d.get("order") or []:
            np = path_map.get(p, p)
            if np != p:
                changed = True
            new_order.append(np)
        d["order"] = new_order
    return changed

# ── カードの並び順 ────────────────────────────────────────────────────────────
#  settings["order"] にパスの並びを保存する。並びにないもの（新しく増えたもの）は
#  元の順番のまま最後に付く。並びにあっても今は無いもの（デスクトップから消えた
#  もの・非表示にしたもの）は、表示のときに飛ばすだけ。
def _clean_order(order) -> list:
    """文字列だけ・重複なしの並びにする。"""
    out, seen = [], set()
    if not isinstance(order, list):
        return out
    for p in order:
        if isinstance(p, str) and p and p not in seen:
            seen.add(p)
            out.append(p)
    return out

def _apply_order(items: list, order: list) -> list:
    """items を order の順に並べる。order に無いものは元の順で最後へ。"""
    pos = {p: i for i, p in enumerate(_clean_order(order))}
    n = len(pos)
    return [it for _, it in sorted(enumerate(items),
                                   key=lambda t: (pos.get(t[1].get("path"), n), t[0]))]

# ── カードの種類（アプリ / Webページ / フォルダ / ファイル） ─────────────────────
#  ふだんは自動で決める。持ち主が決めたものだけ settings["kinds"] = {パス: 種類} に
#  保存する（Webアプリを「アプリ」にしたいときなど）。
KINDS     = ("app", "web", "dir", "file")
_APP_EXTS = {".exe", ".lnk", ".bat", ".cmd"}

def _is_url(path: str) -> bool:
    return isinstance(path, str) and (path.startswith("http://") or path.startswith("https://"))

def _auto_kind(item: dict) -> str:
    """これまでの絞り込みと同じ決め方（フォルダ → URL → アプリの拡張子 → ファイル）。"""
    if item.get("is_dir"):
        return "dir"
    if _is_url(item.get("path", "")):
        return "web"
    if item.get("ext", "") in _APP_EXTS:
        return "app"
    return "file"

def _clean_kinds(kinds) -> dict:
    if not isinstance(kinds, dict):
        return {}
    return {p: k for p, k in kinds.items() if isinstance(p, str) and p and k in KINDS}

def _merge_order(new_paths, old_order) -> list:
    """画面から届いた並びを優先し、届かなかった古い並びの分は後ろに残す。"""
    new = _clean_order(new_paths)
    s = set(new)
    return new + [p for p in _clean_order(old_order) if p not in s]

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

# ── 動作ログ ─────────────────────────────────────────────────────────────────
APP_LOG = DATA_DIR / "launcher.log"

def _log(msg: str):
    """起動・終了などを data\\launcher.log に記録する（調査用。失敗しても無視）。"""
    try:
        if APP_LOG.exists() and APP_LOG.stat().st_size > 200_000:
            APP_LOG.write_text("", encoding="utf-8")
        with open(APP_LOG, "a", encoding="utf-8") as fp:
            fp.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} "
                     f"[pid {os.getpid()}] {msg}\n")
    except Exception:
        pass

# ── シングルインスタンス ─────────────────────────────────────────────────────
#  1) 名前付きミューテックスで「もう動いているか」を判定（プロセスが消えれば
#     Windows が自動で解放するので、古い状態が残らない）
#  2) TCP ポートで「前に出して」を伝え、返事 ok が来るかで応答の有無を確かめる
MUTEX_NAME = "Local\\DesktopLauncher-hirominemoto"
PID_FILE   = DATA_DIR / "instance.pid"
_ERROR_ALREADY_EXISTS = 183

def _send_show(port: int = SINGLETON_PORT, timeout: float = 5.0) -> bool:
    """動作中のランチャーに「表示して」を送る。ok の返事が来たら True。"""
    try:
        # 起動したばかりのこちら側が前面に出す権利を持つので、相手に譲る
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY
    except Exception:
        pass
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as c:
            c.settimeout(timeout)
            c.sendall(b"show")
            return c.recv(16) == b"ok"
    except Exception:
        return False

class SingleInstance:
    """多重起動防止。acquire() は 'primary' / 'notified' / 'stale' を返す。

    primary  : 自分が最初のインスタンス（ポートで待ち受け開始済み）
    notified : 既に動いているランチャーが応答し、ウィンドウを前に出した
    stale    : 動いているはずのランチャーが応答しない（固まっている・古い版など）
    """

    def __init__(self, port: int = SINGLETON_PORT, mutex_name: str = MUTEX_NAME,
                 on_show=None, pid_file: Path | None = PID_FILE):
        self.port       = port
        self.mutex_name = mutex_name
        self.on_show    = on_show
        self.pid_file   = pid_file
        self._mutex     = None
        self._srv: socket.socket | None = None
        self._closed    = False

    # ミューテックス
    def _create_mutex(self) -> bool:
        """作成できたら True、既に誰かが持っていたら False。"""
        self._release_mutex()
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype  = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        h = k32.CreateMutexW(None, False, self.mutex_name)
        err = ctypes.get_last_error()
        self._mutex = h
        return not (h and err == _ERROR_ALREADY_EXISTS)

    def _release_mutex(self):
        if self._mutex:
            try:
                k32 = ctypes.WinDLL("kernel32")
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle(self._mutex)
            except Exception:
                pass
            self._mutex = None

    def _bind(self) -> bool:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        except (AttributeError, OSError):
            pass
        try:
            srv.bind(("127.0.0.1", self.port))
        except OSError:
            srv.close()
            return False
        srv.listen(4)
        self._srv = srv
        return True

    def acquire(self) -> str:
        first = self._create_mutex()
        bound = False
        if first:
            for _ in range(8):              # 終了直後の再起動などでポートが一瞬ふさがっている場合
                if self._bind():
                    bound = True
                    break
                time.sleep(0.25)
        if first and bound:
            self._closed = False
            threading.Thread(target=self._listen, daemon=True,
                             name="singleton-listener").start()
            self._write_pid()
            return "primary"
        # 他のランチャーが動いている（ミューテックスあり or ポート使用中）
        self._release_mutex()
        return "notified" if _send_show(self.port) else "stale"

    def _listen(self):
        srv = self._srv
        while not self._closed:
            try:
                conn, _ = srv.accept()
            except OSError:
                break                       # close() された
            try:
                with conn:
                    conn.settimeout(2)
                    msg = conn.recv(16)
                    if msg == b"show":
                        # ウィンドウ側が固まっていたら ok を返さない（＝応答なし扱い）
                        done = threading.Event()
                        def _do():
                            try:
                                if self.on_show:
                                    self.on_show()
                            finally:
                                done.set()
                        threading.Thread(target=_do, daemon=True).start()
                        conn.sendall(b"ok" if done.wait(3) else b"busy")
                    elif msg == b"ping":
                        conn.sendall(b"ok")
            except Exception:
                continue

    def _write_pid(self):
        if self.pid_file:
            try:
                self.pid_file.write_text(str(os.getpid()), encoding="utf-8")
            except Exception:
                pass

    def close(self):
        """待ち受けソケット・ミューテックス・PIDファイルを片付ける（何度呼んでもよい）。"""
        self._closed = True
        if self._srv:
            try:
                self._srv.close()
            except Exception:
                pass
            self._srv = None
        self._release_mutex()
        if self.pid_file:
            try:
                if self.pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    self.pid_file.unlink()
            except Exception:
                pass

    # 応答しないインスタンスの特定
    def find_owner_pid(self) -> int | None:
        """ポートを握っているプロセス、なければ PID ファイルのプロセス。"""
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 text=True, creationflags=_NO_WINDOW).stdout
            for line in out.splitlines():
                parts = line.split()
                if (len(parts) >= 5 and parts[1] == f"127.0.0.1:{self.port}"
                        and parts[3].upper() == "LISTENING"):
                    return int(parts[4])
        except Exception:
            pass
        if self.pid_file:
            try:
                return int(self.pid_file.read_text(encoding="utf-8").strip())
            except Exception:
                pass
        return None

_NO_WINDOW = 0x08000000   # CREATE_NO_WINDOW

def _process_cmdline(pid: int) -> str:
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=15, creationflags=_NO_WINDOW)
        return r.stdout.strip()
    except Exception:
        return ""

def _is_launcher_process(pid: int | None) -> bool:
    """そのプロセスが本当にこのランチャー(main.py)か。違うものは絶対に止めない。"""
    if not pid or pid == os.getpid():
        return False
    return "main.py" in _process_cmdline(pid)

def _kill_process(pid: int) -> bool:
    r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                       capture_output=True, text=True, creationflags=_NO_WINDOW)
    return r.returncode == 0

def _msgbox(text: str, flags: int) -> int:
    # MB_SETFOREGROUND | MB_TOPMOST
    return ctypes.windll.user32.MessageBoxW(None, text, "デスクトップランチャー",
                                            flags | 0x10000 | 0x40000)

def _handle_stale(inst: SingleInstance) -> bool:
    """応答しないランチャーがいるとき。持ち主に説明し、了承があれば止めて取り直す。
    True = 自分が primary になれた。"""
    pid = inst.find_owner_pid()
    _log(f"stale instance detected (pid={pid})")
    if not _is_launcher_process(pid):
        _msgbox("デスクトップランチャーは既に動いているようですが、応答がありません。\n\n"
                "タスクバー右下のトレイアイコンから「終了」するか、\n"
                "パソコンを再起動してから、もう一度開いてください。",
                0x30)                                    # MB_OK | MB_ICONWARNING
        return False
    ans = _msgbox("前に起動したデスクトップランチャー（古い版の可能性があります）が\n"
                  f"応答しません（プロセス番号 {pid}）。\n\n"
                  "［はい］ … 古いランチャーを止めて、新しく開き直します\n"
                  "［いいえ］… 何もしないで閉じます\n\n"
                  "※ 設定やお気に入りは消えません。",
                  0x04 | 0x30)                           # MB_YESNO | MB_ICONWARNING
    if ans != 6:                                         # IDYES
        return False
    _kill_process(pid)
    _log(f"killed stale instance pid={pid}")
    for _ in range(20):
        time.sleep(0.25)
        state = inst.acquire()
        if state == "primary":
            return True
        if state == "notified":      # 別の正常なランチャーが前に出た
            return False
    _msgbox("古いランチャーを止められませんでした。\nパソコンを再起動してから開いてください。", 0x10)
    return False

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
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return False
    return r.returncode == 0

def _find_pyw() -> str:
    p = shutil.which("pyw")
    if p:
        return p
    for base in [Path(sys.executable).parent]:
        for f in base.glob("pyw.exe"):
            return str(f)
    return "pyw.exe"

def _lnk_args(app_dir: Path = None) -> tuple:
    app_dir = Path(app_dir) if app_dir else APP_DIR
    ico_path = app_dir / "launcher.ico"
    pyw  = _find_pyw()
    args = f'"{app_dir / "main.py"}"'
    work = str(app_dir)
    ico  = f"{ico_path},0" if ico_path.exists() else ""
    return pyw, args, work, ico

# ── ショートカットの自動修復（フォルダを移したとき用） ───────────────────────
def _read_lnks(paths: list) -> list:
    """ショートカットの中身を読む。[{path,target,args,work,icon,desc}, ...]"""
    paths = [str(p) for p in paths]
    if not paths:
        return []
    arr = ",".join(f"'{_ps_escape(p)}'" for p in paths)
    ps = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$r = @(foreach ($p in @({arr})) {{ $s = $ws.CreateShortcut($p); "
        "[pscustomobject]@{path=$p; target=$s.TargetPath; args=$s.Arguments; "
        "work=$s.WorkingDirectory; icon=$s.IconLocation; desc=$s.Description} }); "
        "ConvertTo-Json -InputObject $r -Compress"
    )
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = r.stdout.decode("utf-8", errors="replace").strip()
        if r.returncode != 0 or not out:
            return []
        data = json.loads(out)
        return data if isinstance(data, list) else [data]
    except Exception as e:
        _log(f"read lnk failed: {e}")
        return []

def _norm(p: str) -> str:
    p = (p or "").strip().strip('"').strip()
    return os.path.normcase(os.path.normpath(p)) if p else ""

def _is_launcher_lnk(info: dict) -> bool:
    """このランチャー（どこかの main.py）を起動するショートカットか。"""
    name = Path(info.get("path", "")).name
    if name == LNK_NAME or (info.get("desc") or "") == "デスクトップランチャー":
        return True
    args = (info.get("args") or "").strip().strip('"')
    return ("デスクトップランチャー" in args) and args.lower().endswith("main.py")

def _lnk_needs_repair(info: dict, app_dir: Path = None) -> bool:
    """今のフォルダ以外を指していれば True。"""
    app_dir = Path(app_dir) if app_dir else APP_DIR
    if _norm(info.get("args")) != _norm(str(app_dir / "main.py")):
        return True
    if _norm(info.get("work")) != _norm(str(app_dir)):
        return True
    ico = app_dir / "launcher.ico"
    if ico.exists():
        icon = (info.get("icon") or "").rsplit(",", 1)[0]
        if _norm(icon) != _norm(str(ico)):
            return True
    target = info.get("target") or ""
    if not target or not Path(target).exists():
        return True
    return False

def _launcher_lnk_candidates(start_menu_dir: Path = None, startup_dir: Path = None,
                             taskbar_dir: Path = None) -> list:
    """今あるランチャー用ショートカットの候補（新しくは作らない）。"""
    sm = Path(start_menu_dir or START_MENU_DIR)
    su = Path(startup_dir or STARTUP_DIR)
    tb = Path(taskbar_dir or TASKBAR_DIR)
    out = [p for p in (sm / LNK_NAME, su / LNK_NAME) if p.exists()]
    try:
        if tb.is_dir():
            out += sorted(tb.glob("*.lnk"))     # 中身を読んでランチャーのものだけ直す
    except Exception:
        pass
    return out

def _repair_shortcuts(app_dir: Path = None, start_menu_dir: Path = None,
                      startup_dir: Path = None, taskbar_dir: Path = None,
                      reader=None, writer=None) -> list:
    """スタートメニュー・スタートアップ・タスクバーのピン留めが、別の場所の
    main.py を指していたら今のフォルダに直す。直したファイルの一覧を返す。
    無いショートカットは作らない（スタートアップを勝手に増やさない）。"""
    app_dir = Path(app_dir) if app_dir else APP_DIR
    reader = reader or _read_lnks
    writer = writer or _create_lnk
    paths = _launcher_lnk_candidates(start_menu_dir, startup_dir, taskbar_dir)
    fixed = []
    for info in reader(paths):
        if not _is_launcher_lnk(info) or not _lnk_needs_repair(info, app_dir):
            continue
        pyw, args, work, ico = _lnk_args(app_dir)
        old_target = info.get("target") or ""
        target = old_target if old_target and Path(old_target).exists() else pyw
        if writer(Path(info["path"]), target, args, work, ico):
            fixed.append(str(info["path"]))
            _log(f"shortcut repaired: {info['path']} (was {info.get('args')})")
        else:
            _log(f"shortcut repair failed: {info['path']}")
    return fixed

def _create_startup_lnk() -> bool:
    STARTUP_DIR.mkdir(parents=True, exist_ok=True)
    pyw, args, work, ico = _lnk_args()
    return _create_lnk(STARTUP_DIR / LNK_NAME, pyw, args, work, ico)

def _remove_startup_lnk() -> bool:
    p = STARTUP_DIR / LNK_NAME
    try:
        p.unlink(missing_ok=True)
        return True
    except Exception:
        return False

def _create_start_menu_lnk() -> bool:
    START_MENU_DIR.mkdir(parents=True, exist_ok=True)
    pyw, args, work, ico = _lnk_args()
    return _create_lnk(START_MENU_DIR / LNK_NAME, pyw, args, work, ico)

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
            d["order"] = _clean_order(d.get("order", []))
            d["kinds"] = _clean_kinds(d.get("kinds", {}))
            return d
        except Exception:
            pass
    return {"custom_items": [], "pinned": [], "recent_tasks": [], "hidden_desktop": [],
            "order": [], "kinds": {}}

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

# ── ウィンドウ表示 ────────────────────────────────────────────────────────────
def _show_window(api):
    """非表示・最小化から戻して前面に出す。"""
    w = api.window
    if not w or api._quitting:
        return
    w.show()
    if api._minimized:
        w.restore()
        api._minimized = False
    api._win_visible = True

def _toggle_window(api):
    if not api.window or api._quitting:
        return
    if api._win_visible:
        api.window.hide()
        api._win_visible = False
    else:
        _show_window(api)

# ── 終了 ──────────────────────────────────────────────────────────────────────
def _quit_app(api, reason: str = ""):
    """本当に終了する。トレイ・ホットキー・待ち受けソケットを止めてから
    ウィンドウを閉じ、最後は必ずプロセスを終わらせる（何度呼んでもよい）。"""
    with api._quit_lock:
        if api._quitting:
            return
        api._quitting = True
    _log(f"quit requested ({reason})")
    # 何かが引っかかっても 5 秒後には必ず終わる
    wd = threading.Timer(5.0, lambda: (_log("quit watchdog: os._exit"), os._exit(0)))
    wd.daemon = True
    wd.start()
    _cleanup(api)
    if api.window:
        try:
            api.window.destroy()     # closing で _quitting を見て閉じるのを許可
        except Exception as e:
            _log(f"destroy failed: {e}")
    # webview.start() が戻れば、メイン側でも os._exit する

def _cleanup(api):
    """ウィンドウ以外の後片付け。"""
    if api._timer_on:
        try:
            api.stop_timer("（ランチャー終了時に自動停止）")
        except Exception as e:
            _log(f"stop_timer at quit failed: {e}")
    h = api._hotkey_obj
    api._hotkey_obj = None
    if h:
        try:
            h.stop()
        except Exception:
            pass
    icon = api._tray_icon
    api._tray_icon = None
    if icon:
        try:
            icon.stop()
        except Exception:
            pass
    if api._singleton:
        try:
            api._singleton.close()
        except Exception:
            pass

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
        self._minimized     = False
        self._tray_icon     = None
        self._singleton: "SingleInstance | None" = None
        self._quitting      = False
        self._quit_lock     = threading.Lock()

    def _on_hotkey(self):
        _toggle_window(self)

    # ── アイテム ──────────────────────────────────────────────────────────────
    def get_items(self):
        desktop = get_desktop_items()
        custom  = self._settings.get("custom_items", [])
        hidden  = set(self._settings.get("hidden_desktop", []))
        pinned  = set(self._settings.get("pinned", []))
        kinds   = _clean_kinds(self._settings.get("kinds", {}))
        result  = []
        for it in desktop + custom:
            if it.get("source") == "desktop" and it["path"] in hidden:
                continue
            d = dict(it)
            d["pinned"] = d["path"] in pinned
            d["kind_auto"] = _auto_kind(d)
            d["kind"] = kinds.get(d["path"], d["kind_auto"])
            d["kind_custom"] = d["path"] in kinds
            result.append(d)
        result = _apply_order(result, self._settings.get("order", []))
        return json.dumps(result, ensure_ascii=False)

    def save_order(self, paths, path=None, pinned=None):
        """カードの並び順を保存する。path と pinned があれば、そのカードの
        お気に入りも同時に切り替える（区切りをまたいでドラッグしたとき）。"""
        if not isinstance(paths, list):
            return json.dumps({"ok": False, "error": "並び順の形がおかしいです"},
                              ensure_ascii=False)
        self._settings["order"] = _merge_order(paths, self._settings.get("order", []))
        if isinstance(path, str) and path and isinstance(pinned, bool):
            pl = self._settings.setdefault("pinned", [])
            if pinned and path not in pl:
                pl.append(path)
            elif not pinned and path in pl:
                self._settings["pinned"] = [p for p in pl if p != path]
        try:
            _save_settings(self._settings)
        except Exception as e:
            _log(f"save_order failed: {e}")
            return json.dumps({"ok": False, "error": f"保存できませんでした: {e}"},
                              ensure_ascii=False)
        return json.dumps({"ok": True})

    def get_icon(self, path: str):
        b64 = _shell_icon_b64(path)
        if b64:
            return json.dumps({"icon": b64, "color": _dominant_hex(b64)})
        return json.dumps({"icon": None, "color": None})

    def open_item(self, path: str):
        path = (path or "").strip()
        if path.strip("\\/. ") == "" or (len(path) <= 3 and path[1:2] == ":"):
            # 空・"\\"・"/"・"." やドライブ直下だけのパスはシェルに渡さない
            return json.dumps({"error": f"開けないパスです:「{path}」"}, ensure_ascii=False)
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

    def add_custom_item(self, label: str, path: str, is_web: bool = False, kind=None):
        path   = _clean_path(path)
        is_web = path.startswith("http://") or path.startswith("https://")
        item   = {"label": label.strip() or Path(path).stem, "path": path,
                  "source": "custom", "badge": "", "is_dir": False,
                  "ext": "" if is_web else Path(path).suffix.lower(),
                  "custom_icon": False}
        self._settings.setdefault("custom_items", []).append(item)
        if kind in KINDS:                       # 追加の画面で種類を選んだときだけ保存
            self._settings.setdefault("kinds", {})[path] = kind
        _save_settings(self._settings)
        return "ok"

    def set_kind(self, path: str, kind=None):
        """カードの種類を決める。kind が空なら自動に戻す。"""
        if not isinstance(path, str) or not path:
            return json.dumps({"ok": False, "error": "カードが見つかりません"}, ensure_ascii=False)
        kinds = self._settings.setdefault("kinds", {})
        if kind in KINDS:
            kinds[path] = kind
        elif not kind:
            kinds.pop(path, None)
        else:
            return json.dumps({"ok": False, "error": f"知らない種類です: {kind}"},
                              ensure_ascii=False)
        try:
            _save_settings(self._settings)
        except Exception as e:
            _log(f"set_kind failed: {e}")
            return json.dumps({"ok": False, "error": f"保存できませんでした: {e}"},
                              ensure_ascii=False)
        return json.dumps({"ok": True, "kind": kinds.get(path), "custom": path in kinds})

    def remove_item(self, path: str):
        """ランチャーから外す。追加したアイテムは一覧から削除、デスクトップの
        アイテムは非表示にするだけ（ファイル自体には一切さわらない）。"""
        custom     = self._settings.get("custom_items", [])
        was_custom = any(i["path"] == path for i in custom)
        if was_custom:
            self._settings["custom_items"] = [i for i in custom if i["path"] != path]
            kind = "custom"
        else:
            hidden = self._settings.setdefault("hidden_desktop", [])
            if path not in hidden:
                hidden.append(path)
            kind = "hidden"
        pinned = self._settings.get("pinned", [])
        if path in pinned:
            self._settings["pinned"] = [p for p in pinned if p != path]
        order = self._settings.get("order", [])
        if path in order:
            self._settings["order"] = [p for p in order if p != path]
        if kind == "custom":
            self._settings.get("kinds", {}).pop(path, None)
        try:
            _save_settings(self._settings)
        except Exception as e:
            _log(f"remove_item save failed: {e}")
            return json.dumps({"ok": False, "error": f"保存できませんでした: {e}"},
                              ensure_ascii=False)
        _log(f"remove_item {kind}: {path}")
        return json.dumps({"ok": True, "kind": kind})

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

    def quit_app(self):
        """画面の「終了」ボタンから。JS への返事を先に返してから終了する。"""
        threading.Thread(target=_quit_app, args=(self, "ui"), daemon=True).start()
        return "ok"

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
            "startup_exists": (STARTUP_DIR / LNK_NAME).exists(),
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
    if api._quitting:
        return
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
            _quit_app(api, "tray")

        menu = pystray.Menu(
            pystray.MenuItem("表示/非表示", on_toggle, default=True),
            pystray.MenuItem("終了", on_quit),
        )
        icon = pystray.Icon("desktop-launcher", img, "デスクトップランチャー", menu)
        api._tray_icon = icon
        icon.run_detached()
    except Exception as e:
        print(f"[tray] {e}", file=sys.stderr)

# ── エントリポイント ──────────────────────────────────────────────────────────
def main():
    _ensure_ico()
    api = LauncherAPI()

    inst = SingleInstance(on_show=lambda: _show_window(api))
    state = inst.acquire()
    if state == "notified":
        _log("already running: brought existing window forward, exiting")
        os._exit(0)
    if state == "stale" and not _handle_stale(inst):
        os._exit(0)
    api._singleton = inst
    _log(f"started (primary) {sys.executable} {__file__}")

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
    api.window = window

    def _on_closing():
        if api._quitting:
            return True              # 本当の終了 → 閉じてよい
        # × ボタン → トレイに隠すだけ（プロセスは 1 つのまま）
        api._win_visible = False
        window.hide()
        return False

    def _on_loaded():
        window.evaluate_js("initApp()")
        def _fix_lnks():
            try:
                _repair_shortcuts()      # 移動後でも、今のフォルダを指すように直す
            except Exception as e:
                _log(f"shortcut repair error: {e}")
            if not (START_MENU_DIR / LNK_NAME).exists():
                _create_start_menu_lnk()
        threading.Thread(target=_fix_lnks, daemon=True).start()

    def _on_minimized():
        api._minimized = True

    def _on_restored():
        api._minimized = False

    window.events.closing   += _on_closing
    window.events.loaded    += _on_loaded
    window.events.minimized += _on_minimized
    window.events.restored  += _on_restored

    threading.Thread(target=_run_tray,   args=(window, api), daemon=True).start()
    threading.Thread(target=_run_hotkey, args=(window, api), daemon=True).start()

    try:
        webview.start(debug=False)
    finally:
        api._quitting = True
        _cleanup(api)
        _log("exited")
        os._exit(0)


if __name__ == "__main__":
    main()
