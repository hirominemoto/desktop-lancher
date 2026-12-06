# -*- coding: utf-8 -*-
"""デスクトップランチャー v4.0 — 見直し版

ランチャー（デスクトップ＋追加したアイテム）・作業タイマー・日報を 1 画面で。

大事な決まり（v4.0 で固まる不具合を直したときの約束）:
  * LauncherAPI（画面から呼ぶ関数の入れ物）には、公開の「値」を置かない。
    pywebview は起動時に js_api の公開属性をすべてたどるので、ウィンドウなどを
    公開で持たせると、ウィンドウの中身（WinForms の部品）まで別スレッドから
    深さ 1000 近くたどってしまい、画面が「応答なし」になる。状態はすべて _ 付き。
  * 画面の初期化は、画面側（JS）が pywebviewready を受けて自分で始める。
    Python から evaluate_js で起こさない。
  * 画面のスレッドで重い処理・待ち合わせをしない。外部コマンドには必ず timeout。
"""

import sys, os, io, re, json, csv, base64, ctypes, datetime, threading, subprocess, shutil, socket, time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import updater                     # 最新版への更新（同じフォルダの updater.py）

_T0 = time.perf_counter()          # 起動からの経過時間（ログ用）

# ── パス定数 ──────────────────────────────────────────────────────────────────
# アプリの場所は毎回 main.py のあるフォルダから決める（フォルダを移しても動く）
APP_DIR        = Path(__file__).resolve().parent
MAIN_PY        = APP_DIR / "main.py"
DATA_DIR       = APP_DIR / "data"
LOGS_DIR       = DATA_DIR / "logs"
NIPPO_DIR      = APP_DIR / "日報"
SETTINGS       = DATA_DIR / "settings.json"
APP_LOG        = DATA_DIR / "launcher.log"
PID_FILE       = DATA_DIR / "instance.pid"
UI_HTML        = APP_DIR / "ui" / "index.html"
THEMES_DIR     = APP_DIR / "ui" / "themes"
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
NIPPO_TIMEOUT  = 120               # claude -p の待ち時間（秒）
_NO_WINDOW     = 0x08000000        # CREATE_NO_WINDOW（黒い窓を出さない）


def _ensure_dirs():
    for d in (DATA_DIR, LOGS_DIR, NIPPO_DIR):
        d.mkdir(parents=True, exist_ok=True)


# ── 動作ログ ─────────────────────────────────────────────────────────────────
_log_lock = threading.Lock()

def _log(msg: str):
    """data\\launcher.log に記録する（調査用。失敗しても無視）。"""
    try:
        with _log_lock:
            if APP_LOG.exists() and APP_LOG.stat().st_size > 300_000:
                APP_LOG.write_text("", encoding="utf-8")
            now = datetime.datetime.now()
            with open(APP_LOG, "a", encoding="utf-8") as fp:
                fp.write(f"{now:%Y-%m-%d %H:%M:%S}.{now.microsecond // 1000:03d} "
                         f"[pid {os.getpid()}] {msg}\n")
    except Exception:
        pass

def _stage(name: str):
    """起動の段階を、起動からの秒数つきで記録する。"""
    _log(f"stage {name} (+{time.perf_counter() - _T0:.2f}s)")

def _dump_threads(reason: str):
    """固まったときの調査用に、全スレッドのいまの場所をログに書く。"""
    try:
        import faulthandler
        with _log_lock, open(APP_LOG, "a", encoding="utf-8") as fp:
            fp.write(f"--- thread dump: {reason} ---\n")
            fp.flush()
            faulthandler.dump_traceback(file=fp, all_threads=True)
            fp.write("--- end of dump ---\n")
    except Exception:
        pass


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


# ── パス・URL ────────────────────────────────────────────────────────────────
def _is_url(path) -> bool:
    return isinstance(path, str) and (path.startswith("http://") or path.startswith("https://"))

def _clean_path(path: str) -> str:
    """「パスのコピー」で付く引用符（ASCII/全角/カーリー）と空白を外し、%VAR% を展開する。"""
    p = (path or "").strip()
    for q_open, q_close in [('"', '"'), ("'", "'"), ('“', '”'), ('„', '”'), ('＂', '＂')]:
        if len(p) >= 2 and p.startswith(q_open) and p.endswith(q_close):
            p = p[len(q_open):-len(q_close)].strip()
            break
    return os.path.expandvars(p)

def _same_path(a: str, b: str) -> bool:
    if _is_url(a) or _is_url(b):
        return a == b
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))

def _default_label(path: str) -> str:
    if _is_url(path):
        u = urlparse(path)
        return u.netloc or path
    p = Path(path)
    return (p.stem if p.suffix else p.name) or path

def _read_url_file(path: str) -> str:
    """インターネットショートカット（.url）の URL= を読む。"""
    raw = Path(path).read_bytes()[:65536]
    for enc in ("utf-8-sig", "cp932", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    for line in text.splitlines():
        if line.strip().lower().startswith("url="):
            return line.split("=", 1)[1].strip()
    return ""

def _is_local_path(path: str) -> bool:
    """ドライブ文字つきのパス（ネットワークの \\\\server は stat しない＝待たされない）。"""
    return len(path) >= 3 and path[1:3] == ":\\"


# ── 設定 ──────────────────────────────────────────────────────────────────────
#  settings.json の中身（ここが唯一の置き場所）
#    custom_items   : 追加したアイテム [{label, path}, ...]（古い版の項目が残っていても無視）
#    hidden_desktop : 「ランチャーから外す」したデスクトップのアイテムのパス（ファイルは残る）
#    pinned         : お気に入りのパス
#    order          : カードの並び（パス）。無いものは最後、今は無いものは飛ばす
#    kinds          : 持ち主が決めた種類 {パス: app/web/dir/file}
#    labels         : デスクトップのアイテムの表示名の変更 {パス: 名前}
#    recent_tasks / hotkey / startup
#    theme          : 着せ替え（THEMES のどれか。無ければ standard）
KINDS     = ("app", "web", "dir", "file")
_APP_EXTS = {".exe", ".lnk", ".bat", ".cmd"}
# 着せ替え: 名前 → 起動した瞬間のウィンドウの地の色（画面が出るまでのちらつき防止）。
# standard 以外は ui/themes/<名前>.html が部品（CSS と、名前・絵などの小さな JS）。
THEMES    = {"standard": "#d8c8f5", "cockpit": "#1c2226", "xmas": "#0c2a1e", "edo": "#1f3a5a"}

def _default_settings() -> dict:
    return {"custom_items": [], "pinned": [], "recent_tasks": [], "hidden_desktop": [],
            "order": [], "kinds": {}, "labels": {}}

def _str_list(v) -> list:
    out, seen = [], set()
    if not isinstance(v, list):
        return out
    for p in v:
        if isinstance(p, str) and p and p not in seen:
            seen.add(p)
            out.append(p)
    return out

_clean_order = _str_list

def _clean_kinds(kinds) -> dict:
    if not isinstance(kinds, dict):
        return {}
    return {p: k for p, k in kinds.items() if isinstance(p, str) and p and k in KINDS}

def _clean_labels(labels) -> dict:
    if not isinstance(labels, dict):
        return {}
    return {p: l.strip() for p, l in labels.items()
            if isinstance(p, str) and p and isinstance(l, str) and l.strip()}

def _migrate_settings_paths(d: dict) -> bool:
    """保存済みの引用符つきパスを直し、pinned/kinds/order/labels も同じに付け替える。
    変更があれば True。"""
    changed = False
    path_map: dict = {}
    new_items = []
    for item in d.get("custom_items", []) or []:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            changed = True
            continue
        item = dict(item)
        old = item["path"]
        new = _clean_path(old)
        if new != old:
            path_map[old] = new
            changed = True
        item["path"] = new
        new_items.append(item)
    d["custom_items"] = new_items
    for key in ("pinned", "order", "hidden_desktop"):
        if isinstance(d.get(key), list):
            lst = []
            for p in d.get(key) or []:
                np = path_map.get(p, p)
                changed |= (np != p)
                lst.append(np)
            d[key] = lst
    for key in ("kinds", "labels"):
        if isinstance(d.get(key), dict):
            nd = {}
            for p, v in d[key].items():
                np = path_map.get(p, p)
                changed |= (np != p)
                nd[np] = v
            d[key] = nd
    return changed

def _normalize_settings(d: dict) -> dict:
    out = _default_settings()
    out.update({k: v for k, v in d.items()})
    out["custom_items"] = [
        i for i in out.get("custom_items") or []
        if isinstance(i, dict) and isinstance(i.get("path"), str) and i["path"]
        and (_is_url(i["path"]) or not _should_skip(Path(i["path"])))]
    for i in out["custom_items"]:
        if not isinstance(i.get("label"), str) or not i["label"].strip():
            i["label"] = _default_label(i["path"])
    out["pinned"]         = _str_list(out.get("pinned"))
    out["hidden_desktop"] = _str_list(out.get("hidden_desktop"))
    out["order"]          = _str_list(out.get("order"))
    out["recent_tasks"]   = _str_list(out.get("recent_tasks"))[:20]
    out["kinds"]          = _clean_kinds(out.get("kinds"))
    out["labels"]         = _clean_labels(out.get("labels"))
    if not isinstance(out.get("hotkey"), str) or not out["hotkey"].strip():
        out.pop("hotkey", None)
    out["startup"] = bool(out.get("startup", False))
    if not isinstance(out.get("theme"), str) or out["theme"] not in THEMES:
        out.pop("theme", None)
    return out

def _load_settings() -> dict:
    if not SETTINGS.exists():
        return _default_settings()
    try:
        d = json.loads(SETTINGS.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            raise ValueError("settings.json is not an object")
    except Exception as e:
        # 壊れたファイルを上書きしない：横に控えを残してから空の設定で始める
        bak = SETTINGS.with_name(f"settings.broken-{datetime.datetime.now():%Y%m%d-%H%M%S}.json")
        try:
            shutil.copy2(SETTINGS, bak)
        except Exception:
            pass
        _log(f"settings.json could not be read ({e}); copy kept as {bak.name}")
        return _default_settings()
    changed = _migrate_settings_paths(d)
    d = _normalize_settings(d)
    if changed:
        _save_settings(d)
    return d

def _save_settings(d: dict):
    """途中で止まっても壊れないよう、一時ファイルに書いてから置き換える。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_name(SETTINGS.name + ".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, SETTINGS)


# ── 画面の HTML（着せ替えの部品を差し込む） ─────────────────────────────────────
def _page_html(theme: str | None = None) -> tuple:
    """ui/index.html に ui/themes/*.html を差し込み、選んだ着せ替えの印を付けて返す。
    (HTML, 実際に使う着せ替えの名前) を返す。部品が読めない着せ替えは飛ばすだけで、
    ランチャーは標準の見た目で動く。"""
    parts, loaded = [], {"standard"}
    for name in THEMES:
        if name == "standard":
            continue
        try:
            parts.append((THEMES_DIR / f"{name}.html").read_text(encoding="utf-8"))
            loaded.add(name)
        except Exception as e:
            _log(f"theme {name} could not be read: {e}")
    if theme not in loaded:
        theme = "standard"
    html = UI_HTML.read_text(encoding="utf-8").replace("<!--THEMES-->", "\n".join(parts), 1)
    return html.replace('<html lang="ja">', f'<html lang="ja" data-theme="{theme}">', 1), theme


# ── カードの並び順・種類 ────────────────────────────────────────────────────────
def _apply_order(items: list, order: list) -> list:
    """items を order の順に並べる。order に無いものは元の順で最後へ。"""
    pos = {p: i for i, p in enumerate(_clean_order(order))}
    n = len(pos)
    return [it for _, it in sorted(enumerate(items),
                                   key=lambda t: (pos.get(t[1].get("path"), n), t[0]))]

def _merge_order(new_paths, old_order) -> list:
    """画面から届いた並びを優先し、届かなかった古い並びの分は後ろに残す。"""
    new = _clean_order(new_paths)
    s = set(new)
    return new + [p for p in _clean_order(old_order) if p not in s]

def _auto_kind(item: dict) -> str:
    """フォルダ → URL → アプリの拡張子 → ファイル。"""
    if item.get("is_dir"):
        return "dir"
    if _is_url(item.get("path", "")):
        return "web"
    if item.get("ext", "") in _APP_EXTS:
        return "app"
    return "file"


# ── デスクトップアイテム ──────────────────────────────────────────────────────
def _folder_has_custom_icon(folder: Path) -> bool:
    ini = folder / "desktop.ini"
    try:
        if not ini.exists():
            return False
        t = ini.read_bytes().decode("utf-8", errors="ignore")
        if "\x00" in t:
            t = ini.read_bytes().decode("utf-16", errors="ignore")
        return "IconResource" in t or "IconFile" in t
    except Exception:
        return False

def get_desktop_items() -> list:
    items, seen = [], set()
    for dp, badge in DESKTOP_PATHS:
        try:
            entries = list(Path(dp).iterdir())
        except Exception:
            continue
        for p in sorted(entries, key=lambda x: (x.is_file(), x.name.lower())):
            if _should_skip(p):
                continue
            key = p.name.lower()
            if key in seen:
                continue
            seen.add(key)
            is_dir = p.is_dir()
            items.append({
                "label": p.stem if (p.suffix and not is_dir) else p.name,
                "path": str(p),
                "badge": badge,
                "source": "desktop",
                "is_dir": is_dir,
                "ext": "" if is_dir else p.suffix.lower(),
                "custom_icon": is_dir and _folder_has_custom_icon(p),
            })
    return items

def _custom_item_view(item: dict) -> dict:
    """追加したアイテムの表示用データ。フォルダかどうかは毎回その場で調べる。"""
    path = item["path"]
    if _is_url(path):
        is_dir, ext = False, ""
    else:
        is_dir = bool(item.get("is_dir"))
        if _is_local_path(path):
            try:
                is_dir = os.path.isdir(path)
            except Exception:
                pass
        ext = "" if is_dir else Path(path).suffix.lower()
    return {"label": item.get("label") or _default_label(path), "path": path,
            "badge": "", "source": "custom", "is_dir": is_dir, "ext": ext,
            "custom_icon": is_dir and _is_local_path(path) and _folder_has_custom_icon(Path(path))}


# ── アイコン抽出 (ctypes → base64 PNG) ───────────────────────────────────────
class _SHFI(ctypes.Structure):
    _fields_ = [("hIcon", ctypes.c_void_p), ("iIcon", ctypes.c_int),
                ("dwAttributes", ctypes.c_uint32),
                ("szDisplayName", ctypes.c_wchar * 260),
                ("szTypeName", ctypes.c_wchar * 80)]

class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]

def _shell_icon_b64(path: str, sz: int = 48):
    """Windows のアイコン（持ち主が色を変えたフォルダも）を PNG にする。読むだけ。"""
    try:
        from PIL import Image
    except ImportError:
        return None
    ole32 = ctypes.windll.ole32
    co = ole32.CoInitializeEx(None, 0x2)          # SHGetFileInfo の前提（STA）
    shfi = _SHFI()
    try:
        res = ctypes.windll.shell32.SHGetFileInfoW(
            path, 0, ctypes.byref(shfi), ctypes.sizeof(shfi), 0x100)
        if not res or not shfi.hIcon:
            return None
        hdc = hdc_mem = hbm = None
        try:
            hdc     = ctypes.windll.user32.GetDC(None)
            hdc_mem = ctypes.windll.gdi32.CreateCompatibleDC(hdc)
            bih = _BITMAPINFOHEADER(biSize=40, biWidth=sz, biHeight=-sz, biPlanes=1, biBitCount=32)
            bits = ctypes.c_void_p()
            hbm = ctypes.windll.gdi32.CreateDIBSection(hdc, ctypes.byref(bih), 0,
                                                       ctypes.byref(bits), None, 0)
            ctypes.windll.gdi32.SelectObject(hdc_mem, hbm)
            ctypes.windll.user32.DrawIconEx(hdc_mem, 0, 0, ctypes.c_void_p(shfi.hIcon),
                                            sz, sz, 0, None, 0x0003)
            raw = bytearray(sz * sz * 4)
            ctypes.windll.gdi32.GetBitmapBits(hbm, len(raw),
                                              (ctypes.c_byte * len(raw)).from_buffer(raw))
            raw[0::4], raw[2::4] = raw[2::4], raw[0::4]      # BGRA → RGBA
            img = Image.frombytes("RGBA", (sz, sz), bytes(raw))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return base64.b64encode(buf.getvalue()).decode()
        except Exception:
            return None
        finally:
            ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(shfi.hIcon))
            if hbm:     ctypes.windll.gdi32.DeleteObject(hbm)
            if hdc_mem: ctypes.windll.gdi32.DeleteDC(hdc_mem)
            if hdc:     ctypes.windll.user32.ReleaseDC(None, hdc)
    finally:
        if co in (0, 1):
            ole32.CoUninitialize()

def _dominant_hex(b64_png: str):
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(base64.b64decode(b64_png))).convert("RGBA").resize((16, 16))
        counts: dict = {}
        for r, g, b, a in img.getdata():
            if a < 60: continue
            if max(r, g, b) > 240 and min(r, g, b) > 215: continue
            if max(r, g, b) < 30: continue
            k = (r // 32 * 32, g // 32 * 32, b // 32 * 32)
            counts[k] = counts.get(k, 0) + 1
        if not counts:
            return None
        best = max(counts, key=lambda k: counts[k])
        return "#{:02X}{:02X}{:02X}".format(*best)
    except Exception:
        return None


# ── 作業記録 CSV（data\logs\YYYY-MM-DD.csv, UTF-8 BOM） ────────────────────────
CSV_FIELDS = ["開始", "終了", "分", "タスク", "メモ"]
_rec_lock = threading.RLock()

def today_csv(day: datetime.date | None = None) -> Path:
    return LOGS_DIR / f"{day or datetime.date.today()}.csv"

def read_records(day=None) -> list:
    f = today_csv(day)
    if not f.exists():
        return []
    with _rec_lock, open(f, encoding="utf-8-sig", newline="") as fp:
        return [{k: (r.get(k) or "") for k in CSV_FIELDS} for r in csv.DictReader(fp)]

def _write_all(rows: list, day=None):
    with _rec_lock:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        f = today_csv(day)
        tmp = f.with_name(f.name + ".tmp")
        with open(tmp, "w", encoding="utf-8-sig", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
            w.writeheader()
            w.writerows(rows)
        os.replace(tmp, f)

def append_start_record(task: str, start: datetime.datetime | None = None):
    """開始したその時に 1 行書く（終了・分は空）。落ちても記録が残る。"""
    start = start or datetime.datetime.now()
    with _rec_lock:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        f = today_csv(start.date())
        write_hdr = not f.exists()
        with open(f, "a", encoding="utf-8-sig", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=CSV_FIELDS)
            if write_hdr:
                w.writeheader()
            w.writerow({"開始": start.strftime("%H:%M:%S"), "終了": "", "分": "",
                        "タスク": task, "メモ": ""})

def _minutes(start: datetime.datetime, end: datetime.datetime) -> str:
    return str(max(0, int((end - start).total_seconds() // 60)))

def _parse_hms(s) -> datetime.time | None:
    """「9:05」「09:05:30」などの時刻を読む。読めなければ None。"""
    if not isinstance(s, str):
        return None
    parts = s.strip().replace("：", ":").split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() and len(p) <= 2 for p in parts):
        return None
    h, m, sec = int(parts[0]), int(parts[1]), int(parts[2]) if len(parts) == 3 else 0
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= sec < 60):
        return None
    return datetime.time(h, m, sec)

def _now() -> datetime.datetime:
    """いまの時刻（テストで差しかえられるように 1 か所にまとめる）。"""
    return datetime.datetime.now()

def _overlaps(rows: list, i: int, running_start: str | None = None,
              now: datetime.time | None = None) -> list:
    """rows[i] と時間が重なっている記録のタスク名。
    計測中の記録（開始が running_start で終了が空）は、いま（now）まで続いているものとして数える。"""
    def span(r):
        a, b = _parse_hms(r["開始"]), _parse_hms(r["終了"])
        if a and not b and running_start and r["開始"] == running_start and now:
            b = now
        return (a, b) if a and b else None
    me = span(rows[i])
    if not me:
        return []
    return [r["タスク"] for j, r in enumerate(rows)
            if j != i and (o := span(r)) and o[0] < me[1] and me[0] < o[1]]

def finish_record(task: str, start: datetime.datetime, end: datetime.datetime, memo: str = ""):
    """開始時刻が同じ未完了の行を仕上げる（タスク名を途中で直しても見つかる）。"""
    day = start.date()
    with _rec_lock:
        rows = read_records(day)
        st = start.strftime("%H:%M:%S")
        cands = [r for r in rows if r["終了"] == "" and r["開始"] == st]
        cands = [r for r in cands if r["タスク"] == task] or cands
        if not cands:
            cands = [r for r in rows if r["終了"] == "" and r["タスク"] == task]
        if cands:
            r = cands[-1]
            r["終了"] = end.strftime("%H:%M:%S")
            r["分"] = _minutes(start, end)
            if memo:
                r["メモ"] = memo
            _write_all(rows, day)
            return
        rows.append({"開始": st, "終了": end.strftime("%H:%M:%S"), "分": _minutes(start, end),
                     "タスク": task, "メモ": memo})
        _write_all(rows, day)

def find_unfinished(skip_start: str | None = None):
    for i, r in enumerate(read_records()):
        if r["終了"] == "" and r["開始"] != skip_start:
            return i, r
    return None, None

def close_unfinished(idx: int, end: datetime.datetime | None = None):
    with _rec_lock:
        rows = read_records()
        end = end or datetime.datetime.now()
        r = rows[idx]
        r["終了"] = end.strftime("%H:%M:%S")
        try:
            start = datetime.datetime.combine(datetime.date.today(),
                                              datetime.time.fromisoformat(r["開始"]))
            r["分"] = _minutes(start, end)
        except Exception:
            r["分"] = "0"
        _write_all(rows)

def daily_total_minutes() -> int:
    total = 0
    for r in read_records():
        try:
            total += int(r.get("分") or 0)
        except ValueError:
            pass
    return total

def task_totals(records: list) -> list:
    """タスク別の合計分（多い順）。[(タスク, 分), ...]"""
    totals: dict = {}
    for r in records:
        try:
            m = int(r.get("分") or 0)
        except ValueError:
            m = 0
        t = r.get("タスク", "") or "（名前なし）"
        totals[t] = totals.get(t, 0) + m
    return sorted(totals.items(), key=lambda x: -x[1])


# ── 日報 ──────────────────────────────────────────────────────────────────────
def nippo_path(day: datetime.date | None = None) -> Path:
    return NIPPO_DIR / f"{day or datetime.date.today()}_日報.md"

def _build_nippo_text(records: list, today: str | None = None) -> str:
    today = today or str(datetime.date.today())
    lines = [f"# {today} 日報", "", "## タスク別合計"]
    tt = task_totals(records)
    if not tt:
        lines.append("- （記録なし）")
    for t, m in tt:
        lines.append(f"- {t}: {m}分")
    lines += ["", "## タイムライン"]
    for r in records:
        end = r.get("終了") or "（進行中）"
        memo = r.get("メモ", "")
        lines.append(f"- {r.get('開始', '')}〜{end}（{r.get('分') or 0}分）: {r.get('タスク', '')}"
                     + (f"　{memo}" if memo else ""))
    return "\n".join(lines)

def _run_claude(prompt: str):
    """claude -p を呼ぶ。(本文, エラー) を返す。黒い窓は出さない・必ず時間切れあり。"""
    if not CLAUDE.exists():
        return None, f"claude.exe が見つかりません: {CLAUDE}"
    try:
        r = subprocess.run([str(CLAUDE), "-p", prompt], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=NIPPO_TIMEOUT,
                           stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, f"タイムアウト（{NIPPO_TIMEOUT}秒）"
    except Exception as e:
        return None, str(e)
    if r.returncode == 0 and (r.stdout or "").strip():
        return r.stdout.strip(), None
    return None, ((r.stderr or "").strip()[:200] or f"終了コード {r.returncode}")

def _task_groups(records: list) -> list:
    """記録をタスクごとにまとめる（最初に出てきた順）。
    [{"task", "minutes", "count", "spans": ["09:00〜10:30", ...], "memos": [...], "running"}]"""
    groups: dict = {}
    for r in sorted(records, key=lambda x: x.get("開始", "")):
        t = (r.get("タスク") or "").strip() or "（名前なし）"
        g = groups.setdefault(t, {"task": t, "minutes": 0, "count": 0, "spans": [],
                                  "memos": [], "running": False})
        try:
            g["minutes"] += int(r.get("分") or 0)
        except ValueError:
            pass
        g["count"] += 1
        st, en = (r.get("開始") or "")[:5], (r.get("終了") or "")[:5]
        g["spans"].append(f"{st}〜{en or '（進行中）'}")
        if not en:
            g["running"] = True
        memo = (r.get("メモ") or "").strip()
        if memo and memo not in g["memos"]:
            g["memos"].append(memo)
    return list(groups.values())

def _fmt_min(m: int) -> str:
    h, mm = divmod(int(m), 60)
    return f"{h}時間{mm}分" if h and mm else f"{h}時間" if h else f"{mm}分"

def _nippo_prompt(records: list, day: str) -> str:
    """claude に渡す依頼文。記録はタスクごとにまとめて渡し、「文章で」書いてもらう。"""
    lines = []
    for g in _task_groups(records):
        lines.append(f"- タスク「{g['task']}」 合計{g['minutes']}分（{g['count']}回: {'、'.join(g['spans'])}）"
                     + (f" メモ: {' / '.join(g['memos'])}" if g["memos"] else "")
                     + ("（まだ作業中）" if g["running"] else ""))
    total = sum(g["minutes"] for g in _task_groups(records))
    return (
        f"あなたは日報を書くアシスタントです。以下は{day}の作業記録です（タスクごとにまとめ済み、合計{total}分）。\n\n"
        + "\n".join(lines) + "\n\n"
        "この記録から、上司や同僚が読んで「今日何をしたのか」がひと目で伝わる日報を、日本語で書いてください。\n"
        "書き方:\n"
        "- 記録を時刻順に並べ直すのではなく、関連する作業（同じ案件・同じ目的・似た名前のタスクなど）を"
        "2〜5 個ほどのまとまりにまとめる\n"
        "- まとまりごとに、何のために何をして、どこまで進んだのかを 1〜3 文の自然な文章で書く。"
        "メモの内容は文章に織り込む。かかった時間はまとまりの見出しに「（約1時間30分）」のように添える\n"
        "- 開始・終了の時刻や「09:00〜」のような羅列、記録の表はそのまま書き写さない\n"
        "- 記録やメモに無いこと（成果・数字・相手の名前・感想など）は想像で足さない。分からないことは書かない\n"
        "- 出力は Markdown の本文だけ。前置きやあいさつ、「以下が日報です」などは書かない\n\n"
        "形:\n"
        "## 今日のまとめ\n（今日の仕事の全体を 2〜3 文で）\n\n"
        "## 取り組んだこと\n### （まとまりの名前）（約○時間○分）\n（文章）\n\n"
        "## 次にやること\n（メモから次の作業が読み取れるときだけ。無ければこの見出しごと省く）"
    )

def _fallback_nippo_body(records: list) -> str:
    """claude が使えないときの本文。タスクごとにまとめて、短い文章にする。"""
    groups = _task_groups(records)
    if not groups:
        return "## 取り組んだこと\n記録はありません。"
    total = sum(g["minutes"] for g in groups)
    names = "、".join(f"「{g['task']}」" for g in groups[:4]) + ("など" if len(groups) > 4 else "")
    out = ["## 今日のまとめ",
           f"今日は{names}に取り組みました（合計{_fmt_min(total)}）。", "", "## 取り組んだこと"]
    for g in groups:
        if g["running"] and not g["minutes"]:
            sent = f"「{g['task']}」を進めています（作業中）。"
        else:
            sent = f"「{g['task']}」に{_fmt_min(g['minutes'])}取り組みました"
            sent += f"（{g['count']}回に分けて作業）。" if g["count"] > 1 else "。"
            if g["running"]:
                sent += "この作業はまだ続いています。"
        if g["memos"]:
            sent += "主な内容: " + "／".join(m.rstrip("。") for m in g["memos"]) + "。"
        out += [f"### {g['task']}（{_fmt_min(g['minutes'])}）", sent, ""]
    return "\n".join(out).rstrip()

def _nippo_totals(records: list) -> str:
    """日報の最後に付ける、タスク別の時間（参考）。"""
    lines = ["## 参考: タスク別の作業時間"]
    tt = task_totals(records)
    if not tt:
        lines.append("- （記録なし）")
    for t, m in tt:
        lines.append(f"- {t}: {m}分")
    lines.append(f"- 合計: {sum(m for _, m in tt)}分")
    return "\n".join(lines)

def make_nippo_file(records: list, out: Path, day: str | None = None) -> dict:
    """日報を作って保存する。記録の羅列ではなく、関連する作業をまとめた文章にする。
    claude が失敗したら、タスクごとにまとめた簡単な文章で保存する。"""
    day = day or str(datetime.date.today())
    text, err = _run_claude(_nippo_prompt(records, day)) if records else (None, "記録がありません")
    if text:
        content = f"# {day} 日報\n\n{text}\n\n---\n\n{_nippo_totals(records)}\n"
    else:
        content = (f"# {day} 日報\n\n{_fallback_nippo_body(records)}\n\n---\n\n{_nippo_totals(records)}\n\n"
                   f"*(Claude AI による生成失敗: {err})*\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return {"text": content, "file": str(out), "fallback": not text, "error": err}


# ── シングルインスタンス ─────────────────────────────────────────────────────
#  1) 名前付きミューテックスで「もう動いているか」を判定
#  2) TCP ポートで「前に出して」を伝え、返事 ok が来るかで応答の有無を確かめる
MUTEX_NAME = "Local\\DesktopLauncher-hirominemoto"
_ERROR_ALREADY_EXISTS = 183

def _send_show(port: int = SINGLETON_PORT, timeout: float = 5.0) -> bool:
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # 前面に出す権利を相手に譲る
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
    """多重起動防止。acquire() は 'primary' / 'notified' / 'stale' を返す。"""

    def __init__(self, port: int = SINGLETON_PORT, mutex_name: str = MUTEX_NAME,
                 on_show=None, pid_file: Path | None = None, on_quit=None):
        self.port       = port
        self.mutex_name = mutex_name
        self.on_show    = on_show
        self.on_quit    = on_quit
        self.pid_file   = pid_file if pid_file is not None else PID_FILE
        self._mutex     = None
        self._srv: socket.socket | None = None
        self._closed    = False

    def _create_mutex(self) -> bool:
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
            for _ in range(8):              # 終了直後の再起動でポートが一瞬ふさがっている場合
                if self._bind():
                    bound = True
                    break
                time.sleep(0.25)
        if first and bound:
            self._closed = False
            threading.Thread(target=self._listen, daemon=True, name="singleton-listener").start()
            self._write_pid()
            return "primary"
        self._release_mutex()
        return "notified" if _send_show(self.port) else "stale"

    def _listen(self):
        srv = self._srv
        while not self._closed:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            try:
                with conn:
                    conn.settimeout(2)
                    msg = conn.recv(16)
                    if msg == b"show":
                        done = threading.Event()
                        def _do():
                            try:
                                if self.on_show:
                                    self.on_show()
                            except Exception as e:
                                _log(f"on_show failed: {e}")
                            finally:
                                done.set()
                        threading.Thread(target=_do, daemon=True).start()
                        conn.sendall(b"ok" if done.wait(3) else b"busy")
                    elif msg == b"ping":
                        conn.sendall(b"ok")
                    elif msg == b"quit" and self.on_quit:
                        # 「ランチャーを更新.bat」から更新するとき、動いているランチャーに終わってもらう。
                        # 作業タイマーが動いているときは断る（記録を勝手に止めない）
                        conn.sendall(b"ok" if self.on_quit() else b"busy")
            except Exception:
                continue

    def _write_pid(self):
        if self.pid_file:
            try:
                self.pid_file.write_text(str(os.getpid()), encoding="utf-8")
            except Exception:
                pass

    def close(self):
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

    def find_owner_pid(self) -> int | None:
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 text=True, timeout=10, creationflags=_NO_WINDOW).stdout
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

def _process_cmdline(pid: int) -> str:
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=15, creationflags=_NO_WINDOW)
        return r.stdout.strip()
    except Exception:
        return ""

def _is_launcher_process(pid) -> bool:
    """そのプロセスが本当にこのランチャー(main.py)か。違うものは絶対に止めない。"""
    if not pid or pid == os.getpid():
        return False
    return "main.py" in _process_cmdline(pid)

def _kill_process(pid: int) -> bool:
    try:
        r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                           capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW)
        return r.returncode == 0
    except Exception:
        return False

def _msgbox(text: str, flags: int) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, "デスクトップランチャー",
                                            flags | 0x10000 | 0x40000)

def _handle_stale(inst: SingleInstance) -> bool:
    """応答しないランチャーがいるとき。持ち主の了承があれば止めて取り直す。"""
    pid = inst.find_owner_pid()
    _log(f"stale instance detected (pid={pid})")
    if not _is_launcher_process(pid):
        _msgbox("デスクトップランチャーは既に動いているようですが、応答がありません。\n\n"
                "タスクバー右下のトレイアイコンから「終了」するか、\n"
                "パソコンを再起動してから、もう一度開いてください。", 0x30)
        return False
    ans = _msgbox("前に起動したデスクトップランチャーが応答しません"
                  f"（プロセス番号 {pid}）。\n\n"
                  "［はい］ … 前のランチャーを止めて、新しく開き直します\n"
                  "［いいえ］… 何もしないで閉じます\n\n"
                  "※ 設定やお気に入りは消えません。", 0x04 | 0x30)
    if ans != 6:
        return False
    _kill_process(pid)
    _log(f"killed stale instance pid={pid}")
    for _ in range(20):
        time.sleep(0.25)
        state = inst.acquire()
        if state == "primary":
            return True
        if state == "notified":
            return False
    _msgbox("前のランチャーを止められませんでした。\nパソコンを再起動してから開いてください。", 0x10)
    return False


# ── ショートカット ─────────────────────────────────────────────────────────────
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
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=30, creationflags=_NO_WINDOW)
    except Exception:
        return False
    return r.returncode == 0

def _find_pyw() -> str:
    p = shutil.which("pyw")
    if p:
        return p
    cand = Path(sys.executable).with_name("pythonw.exe")
    return str(cand) if cand.exists() else "pyw.exe"

def _lnk_args(app_dir: Path = None) -> tuple:
    app_dir = Path(app_dir) if app_dir else APP_DIR
    ico_path = app_dir / "launcher.ico"
    pyw  = _find_pyw()
    args = f'"{app_dir / "main.py"}"'
    work = str(app_dir)
    ico  = f"{ico_path},0" if ico_path.exists() else ""
    return pyw, args, work, ico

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
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=30, creationflags=_NO_WINDOW)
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
    name = Path(info.get("path", "")).name
    if name == LNK_NAME or (info.get("desc") or "") == "デスクトップランチャー":
        return True
    args = (info.get("args") or "").strip().strip('"')
    return ("デスクトップランチャー" in args) and args.lower().endswith("main.py")

def _lnk_needs_repair(info: dict, app_dir: Path = None) -> bool:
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
    return not target or not Path(target).exists()

def _launcher_lnk_candidates(start_menu_dir: Path = None, startup_dir: Path = None,
                             taskbar_dir: Path = None) -> list:
    sm = Path(start_menu_dir or START_MENU_DIR)
    su = Path(startup_dir or STARTUP_DIR)
    tb = Path(taskbar_dir or TASKBAR_DIR)
    out = [p for p in (sm / LNK_NAME, su / LNK_NAME) if p.exists()]
    try:
        if tb.is_dir():
            out += sorted(tb.glob("*.lnk"))
    except Exception:
        pass
    return out

def _repair_shortcuts(app_dir: Path = None, start_menu_dir: Path = None,
                      startup_dir: Path = None, taskbar_dir: Path = None,
                      reader=None, writer=None) -> list:
    """スタートメニュー・スタートアップ・タスクバーのピン留めが別の場所の main.py を
    指していたら今のフォルダに直す。無いショートカットは作らない。"""
    app_dir = Path(app_dir) if app_dir else APP_DIR
    reader = reader or _read_lnks
    writer = writer or _create_lnk
    fixed = []
    for info in reader(_launcher_lnk_candidates(start_menu_dir, startup_dir, taskbar_dir)):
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
    try:
        (STARTUP_DIR / LNK_NAME).unlink(missing_ok=True)
        return True
    except Exception:
        return False

def _create_start_menu_lnk() -> bool:
    START_MENU_DIR.mkdir(parents=True, exist_ok=True)
    pyw, args, work, ico = _lnk_args()
    return _create_lnk(START_MENU_DIR / LNK_NAME, pyw, args, work, ico)

def _ensure_ico():
    if ICO_PATH.exists():
        return
    try:
        from PIL import Image, ImageDraw
        sizes, frames = [16, 32, 48, 64, 128, 256], []
        for sz in sizes:
            img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            m = max(1, sz // 10)
            d.ellipse([m, m, sz - m - 1, sz - m - 1], fill=(124, 95, 200, 255))
            r = sz // 5; c = sz // 2
            d.ellipse([c - r, c - r, c + r, c + r], fill=(255, 255, 255, 220))
            frames.append(img)
        frames[0].save(str(ICO_PATH), format="ICO", append_images=frames[1:],
                       sizes=[(s, s) for s in sizes])
    except Exception as e:
        _log(f"ico: {e}")


# ── ウィンドウ表示・終了 ───────────────────────────────────────────────────────
def _show_window(api):
    """非表示・最小化から戻して前面に出す。画面がまだ出来ていなければ何もしない
    （起動中に 2 回目の起動が来ても待たない＝起動途中の画面とぶつからない）。"""
    w = api._window
    if not w or api._quitting:
        return
    if not api._shown.is_set():
        _log("show requested while starting: window will appear by itself")
        return
    w.show()
    if api._minimized:
        w.restore()
        api._minimized = False
    api._win_visible = True

def _toggle_window(api):
    if not api._window or api._quitting or not api._shown.is_set():
        return
    if api._win_visible:
        api._window.hide()
        api._win_visible = False
    else:
        _show_window(api)

def _quit_app(api, reason: str = ""):
    """本当に終了する（何度呼んでもよい）。最後は必ずプロセスを終わらせる。"""
    with api._quit_lock:
        if api._quitting:
            return
        api._quitting = True
    _log(f"quit requested ({reason})")
    wd = threading.Timer(5.0, lambda: (_log("quit watchdog: os._exit"), os._exit(0)))
    wd.daemon = True
    wd.start()
    _cleanup(api)
    if api._window:
        try:
            api._window.destroy()
        except Exception as e:
            _log(f"destroy failed: {e}")

def _quit_for_updater(api) -> bool:
    """更新係からの「終わって」。作業タイマーが動いていたら断る。"""
    if api._timer_on:
        _log("updater asked to quit, but the work timer is running: refused")
        return False
    threading.Thread(target=_quit_app, args=(api, "updater"), daemon=True).start()
    return True

def _cleanup(api):
    """ウィンドウ以外の後片付け。"""
    if api._timer_on:
        try:
            api.stop_timer("（ランチャー終了時に自動停止）")
        except Exception as e:
            _log(f"stop_timer at quit failed: {e}")
    h, api._hotkey_obj = api._hotkey_obj, None
    if h:
        try:
            h.stop()
        except Exception:
            pass
    icon, api._tray_icon = api._tray_icon, None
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


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)

def _err(msg: str) -> str:
    return _j({"ok": False, "error": msg})


# ── 更新 ──────────────────────────────────────────────────────────────────────
def _update_info() -> dict:
    st = updater._read_json(DATA_DIR / "update_state.json", {}) or {}
    backups = updater.list_backups(APP_DIR)
    return {"sha": st.get("sha"), "installed": (st.get("installed") or "")[:16].replace("T", " "),
            "can_rollback": bool(backups),
            "backup_date": backups[0].name[:16].replace("_", " ") if backups else ""}

def _mark_update_ready(error=None):
    """更新係が新しい版を起動したとき、「画面の準備ができた」（または失敗した）と知らせる。"""
    p = DATA_DIR / "update_pending.json"
    try:
        st = updater._read_json(p)
        if st and st.get("token") and not st.get("ok") and not st.get("error"):
            if error:
                updater._write_json(p, {**st, "error": str(error)[:300]})
                _log(f"update: ui init failed: {error}")
            else:
                updater._write_json(p, {**st, "ok": True})
                _log("update: marked ui ready")
    except Exception as e:
        _log(f"mark update ready failed: {e}")


# ── 画面から呼ぶ関数（JS API） ────────────────────────────────────────────────
class LauncherAPI:
    """公開（_ なし）にしてよいのはメソッドだけ。値は必ず _ 付きにする（先頭の説明を参照）。"""

    def __init__(self):
        _ensure_dirs()
        self._lock          = threading.RLock()     # 設定の読み書き
        self._settings      = _load_settings()
        self._window        = None
        self._shown         = threading.Event()
        self._ui_ready      = threading.Event()
        self._timer_on      = False
        self._timer_start: datetime.datetime | None = None
        self._timer_task    = ""
        self._uf_idx, self._uf_rec = find_unfinished()
        self._hotkey_active = None
        self._hotkey_error  = None
        self._hotkey_obj    = None
        self._win_visible   = True
        self._minimized     = False
        self._tray_icon     = None
        self._singleton     = None
        self._quitting      = False
        self._quit_lock     = threading.Lock()
        self._nippo         = {"state": "idle"}
        self._nippo_lock    = threading.Lock()

    def _save(self) -> str | None:
        """設定を保存。失敗したら日本語のエラー文を返す。"""
        try:
            _save_settings(self._settings)
            return None
        except Exception as e:
            _log(f"save settings failed: {e}")
            return f"保存できませんでした: {e}"

    def _on_hotkey(self):
        _toggle_window(self)

    # ── 起動 ──────────────────────────────────────────────────────────────────
    def ui_ready(self, info=None):
        """画面の初期化が終わったら JS から呼ばれる（起動時間の記録）。"""
        self._ui_ready.set()
        _stage(f"ui ready {json.dumps(info, ensure_ascii=False) if info else ''}".strip())
        _mark_update_ready((info or {}).get("error") if isinstance(info, dict) else None)
        return "ok"

    # ── アイテム ──────────────────────────────────────────────────────────────
    def get_items(self):
        with self._lock:
            s = self._settings
            hidden = set(s["hidden_desktop"])
            pinned = set(s["pinned"])
            kinds, labels = s["kinds"], s["labels"]
            custom = [dict(i) for i in s["custom_items"]]
            order = list(s["order"])
        desktop = [d for d in get_desktop_items() if d["path"] not in hidden]
        dpaths = [d["path"] for d in desktop]
        result = []
        for it in desktop:
            if it["path"] in labels:
                it["label"] = labels[it["path"]]
            result.append(it)
        for c in custom:
            if any(_same_path(c["path"], p) for p in dpaths):
                continue                       # デスクトップにもあるものは 1 枚だけ
            result.append(_custom_item_view(c))
        for d in result:
            d["pinned"] = d["path"] in pinned
            d["kind_auto"] = _auto_kind(d)
            d["kind"] = kinds.get(d["path"], d["kind_auto"])
            d["kind_custom"] = d["path"] in kinds
        return _j(_apply_order(result, order))

    def get_icons(self, paths):
        """アイコンをまとめて返す {パス: {icon, color}}。URL はアイコンなし。"""
        out = {}
        for p in paths if isinstance(paths, list) else []:
            if not isinstance(p, str) or not p or _is_url(p):
                continue
            b64 = _shell_icon_b64(p)
            if b64:
                out[p] = {"icon": b64, "color": _dominant_hex(b64)}
        return _j(out)

    def get_icon(self, path: str):
        return _j(json.loads(self.get_icons([path])).get(path, {"icon": None, "color": None}))

    def open_item(self, path):
        path = (path or "").strip() if isinstance(path, str) else ""
        if path.strip("\\/. ") == "" or (len(path) <= 3 and path[1:2] == ":"):
            return _j({"error": f"開けないパスです:「{path}」"})
        try:
            if _is_url(path):
                import webbrowser
                webbrowser.open(path)
                return _j({"ok": True})
            if not os.path.exists(path):
                return _j({"error": f"ファイルが見つかりません:\n{path}"})
            os.startfile(path)
            return _j({"ok": True})
        except Exception as e:
            return _j({"error": str(e)})

    def add_custom_item(self, label, path, kind=None):
        path = _clean_path(path if isinstance(path, str) else "")
        label = (label or "").strip() if isinstance(label, str) else ""
        if not path:
            return _err("パスまたは URL を入れてください")
        if not _is_url(path):
            if not os.path.exists(path):
                return _err(f"見つかりません:\n{path}")
        with self._lock:
            s = self._settings
            if any(_same_path(i["path"], path) for i in s["custom_items"]):
                return _err("もう追加されています")
            hid = [h for h in s["hidden_desktop"] if _same_path(h, path)]
            if hid:                             # 外したデスクトップのアイテム → 戻す
                s["hidden_desktop"] = [h for h in s["hidden_desktop"] if h not in hid]
                if label:
                    s["labels"][hid[0]] = label
                if kind in KINDS:
                    s["kinds"][hid[0]] = kind
                e = self._save()
                return _err(e) if e else _j({"ok": True, "path": hid[0], "restored": True})
            if any(_same_path(d["path"], path) for d in get_desktop_items()):
                return _err("デスクトップにあるので、もう一覧に出ています")
            s["custom_items"].append({"label": label or _default_label(path), "path": path})
            if kind in KINDS:
                s["kinds"][path] = kind
            e = self._save()
        if e:
            return _err(e)
        _log(f"add_custom_item: {path}")
        return _j({"ok": True, "path": path})

    def rename_item(self, path, label):
        """表示名を変える。空にすると元の名前に戻す。ファイル名は変えない。"""
        if not isinstance(path, str) or not path:
            return _err("カードが見つかりません")
        label = (label or "").strip() if isinstance(label, str) else ""
        with self._lock:
            s = self._settings
            custom = [i for i in s["custom_items"] if i["path"] == path]
            if custom:
                custom[0]["label"] = label or _default_label(path)
                new = custom[0]["label"]
            else:
                if label:
                    s["labels"][path] = label
                else:
                    s["labels"].pop(path, None)
                new = label or _default_label(path)
            e = self._save()
        return _err(e) if e else _j({"ok": True, "label": new})

    def save_order(self, paths, path=None, pinned=None):
        """カードの並び順を保存。path と pinned があればお気に入りも切り替える。"""
        if not isinstance(paths, list):
            return _err("並び順の形がおかしいです")
        with self._lock:
            s = self._settings
            s["order"] = _merge_order(paths, s["order"])
            if isinstance(path, str) and path and isinstance(pinned, bool):
                if pinned and path not in s["pinned"]:
                    s["pinned"].append(path)
                elif not pinned:
                    s["pinned"] = [p for p in s["pinned"] if p != path]
            e = self._save()
        return _err(e) if e else _j({"ok": True})

    def set_kind(self, path, kind=None):
        """カードの種類を決める。kind が空なら自動に戻す。"""
        if not isinstance(path, str) or not path:
            return _err("カードが見つかりません")
        if kind and kind not in KINDS:
            return _err(f"知らない種類です: {kind}")
        with self._lock:
            kinds = self._settings["kinds"]
            if kind:
                kinds[path] = kind
            else:
                kinds.pop(path, None)
            e = self._save()
            res = {"ok": True, "kind": kinds.get(path), "custom": path in kinds}
        return _err(e) if e else _j(res)

    def toggle_favorite(self, path):
        if not isinstance(path, str) or not path:
            return _err("カードが見つかりません")
        with self._lock:
            pl = self._settings["pinned"]
            if path in pl:
                pl.remove(path)
                now = False
            else:
                pl.append(path)
                now = True
            e = self._save()
        return _err(e) if e else _j({"ok": True, "pinned": now})

    def remove_item(self, path):
        """ランチャーから外す。追加したものは一覧から消し、デスクトップのものは
        非表示にするだけ（ファイル自体には一切さわらない）。"""
        if not isinstance(path, str) or not path:
            return _err("カードが見つかりません")
        with self._lock:
            s = self._settings
            if any(i["path"] == path for i in s["custom_items"]):
                s["custom_items"] = [i for i in s["custom_items"] if i["path"] != path]
                s["kinds"].pop(path, None)
                kind = "custom"
            else:
                if path not in s["hidden_desktop"]:
                    s["hidden_desktop"].append(path)
                kind = "hidden"
            s["pinned"] = [p for p in s["pinned"] if p != path]
            s["order"]  = [p for p in s["order"] if p != path]
            e = self._save()
        if e:
            return _err(e)
        _log(f"remove_item {kind}: {path}")
        return _j({"ok": True, "kind": kind})

    # ── リンク先（右クリック →「リンク先を確認・編集」） ──────────────────────
    def get_item_info(self, path):
        """カードに登録されている URL・パスと、ショートカットならそのリンク先を返す。
        追加したアイテムだけが編集できる（デスクトップのものはファイルそのものなので変えない）。"""
        if not isinstance(path, str) or not path:
            return _err("カードが見つかりません")
        with self._lock:
            s = self._settings
            custom = next((i for i in s["custom_items"] if i["path"] == path), None)
            label = custom["label"] if custom else (s["labels"].get(path) or _default_label(path))
        is_url = _is_url(path)
        info = {"ok": True, "path": path, "label": label, "is_url": is_url,
                "source": "custom" if custom else "desktop", "editable": bool(custom),
                "exists": True if is_url else (os.path.exists(path) if _is_local_path(path) else None),
                "target": "", "target_kind": "", "args": ""}
        ext = "" if is_url else Path(path).suffix.lower()
        try:
            if ext == ".url" and info["exists"]:
                info["target"], info["target_kind"] = _read_url_file(path), "url"
            elif ext == ".lnk" and info["exists"]:
                lnk = (_read_lnks([path]) or [{}])[0]
                info["target"], info["args"] = lnk.get("target") or "", lnk.get("args") or ""
                info["target_kind"] = "lnk"
        except Exception as e:
            _log(f"get_item_info target failed: {e}")
        return _j(info)

    def update_item_path(self, path, new_path):
        """追加したアイテムの URL・パスを変える。お気に入り・並び・種類はそのまま引き継ぐ。"""
        if not isinstance(path, str) or not path:
            return _err("カードが見つかりません")
        new = _clean_path(new_path if isinstance(new_path, str) else "")
        if not new:
            return _err("パスまたは URL を入れてください")
        if new == path:
            return _j({"ok": True, "path": path, "changed": False})
        if not _is_url(new) and not os.path.exists(new):
            return _err(f"見つかりません:\n{new}")
        with self._lock:
            s = self._settings
            item = next((i for i in s["custom_items"] if i["path"] == path), None)
            if not item:
                return _err("デスクトップのアイテムは、ここでは場所を変えられません")
            if any(i is not item and _same_path(i["path"], new) for i in s["custom_items"]):
                return _err("その URL・パスは、もう別のカードで追加されています")
        if not _same_path(path, new) and any(_same_path(d["path"], new) for d in get_desktop_items()):
            return _err("デスクトップにあるので、もう一覧に出ています")
        with self._lock:
            s = self._settings
            item = next((i for i in s["custom_items"] if i["path"] == path), None)
            if not item:
                return _err("カードが見つかりません")
            if item.get("label") == _default_label(path):    # 名前を変えていなければ新しい名前に
                item["label"] = _default_label(new)
            item["path"] = new
            item.pop("is_dir", None)
            s["pinned"] = [new if p == path else p for p in s["pinned"]]
            s["order"]  = [new if p == path else p for p in s["order"]]
            if path in s["kinds"]:
                s["kinds"][new] = s["kinds"].pop(path)
            e = self._save()
            label = item["label"]
        if e:
            return _err(e)
        _log(f"update_item_path: {path} -> {new}")
        return _j({"ok": True, "path": new, "label": label, "changed": True})

    def get_hidden_items(self):
        with self._lock:
            hidden = list(self._settings["hidden_desktop"])
            labels = dict(self._settings["labels"])
        return _j([{"path": p, "label": labels.get(p) or _default_label(p),
                    "exists": os.path.exists(p)} for p in hidden])

    def unhide_item(self, path):
        with self._lock:
            s = self._settings
            if path not in s["hidden_desktop"]:
                return _err("見つかりません")
            s["hidden_desktop"] = [p for p in s["hidden_desktop"] if p != path]
            e = self._save()
        if e:
            return _err(e)
        _log(f"unhide_item: {path}")
        return _j({"ok": True})

    def browse_path(self):
        return self._dialog("file")

    def browse_folder(self):
        return self._dialog("folder")

    def _dialog(self, what: str):
        try:
            import webview
            kind = webview.FileDialog.OPEN if what == "file" else webview.FileDialog.FOLDER
            result = self._window.create_file_dialog(kind, allow_multiple=False)
            if result:
                return _j({"path": result[0]})
        except Exception as e:
            return _j({"path": None, "error": str(e)})
        return _j({"path": None})

    # ── タイマー ──────────────────────────────────────────────────────────────
    def start_timer(self, task):
        task = (task or "").strip() if isinstance(task, str) else ""
        with self._lock:                        # 計測は同時に 1 つだけ
            if self._timer_on:
                return _j({"error": "タイマーは動いています。先に停止してください"})
            self._timer_task  = task or "作業"
            self._timer_start = datetime.datetime.now().replace(microsecond=0)
            append_start_record(self._timer_task, self._timer_start)
            self._timer_on = True
            recent = [t for t in self._settings["recent_tasks"] if t != self._timer_task]
            self._settings["recent_tasks"] = ([self._timer_task] + recent)[:20]
            self._save()
        return _j({"started": True, "task": self._timer_task,
                   "recent": self._settings["recent_tasks"]})

    def stop_timer(self, memo: str = ""):
        with self._lock:
            if not self._timer_on:
                return _j({"error": "タイマーは止まっています"})
            end = datetime.datetime.now().replace(microsecond=0)
            finish_record(self._timer_task, self._timer_start, end,
                          (memo or "").strip() if isinstance(memo, str) else "")
            elapsed = int((end - self._timer_start).total_seconds())
            self._timer_on, self._timer_start, self._timer_task = False, None, ""
        return _j({"stopped": True, "elapsed": elapsed, "total": daily_total_minutes()})

    def get_timer_state(self):
        elapsed = 0
        if self._timer_on and self._timer_start:
            elapsed = int((datetime.datetime.now() - self._timer_start).total_seconds())
        return _j({"running": self._timer_on, "task": self._timer_task,
                   "elapsed": elapsed, "total": daily_total_minutes()})

    def get_today_records(self):
        recs = read_records()
        run = self._timer_start.strftime("%H:%M:%S") if self._timer_on else None
        return _j({"records": [dict(r, idx=i, running=(r["終了"] == "" and r["開始"] == run))
                               for i, r in enumerate(recs)],
                   "totals": task_totals(recs), "total": daily_total_minutes()})

    def get_recent_tasks(self):
        return _j(self._settings["recent_tasks"])

    def _check_row(self, rows, idx, start, task):
        if not isinstance(idx, int) or not (0 <= idx < len(rows)):
            return "記録が見つかりません。記録を開き直してください"
        if rows[idx]["開始"] != start or rows[idx]["タスク"] != task:
            return "記録が変わっています。記録を開き直してください"
        return None

    def update_record(self, idx, start, task, new_task, new_memo, new_start=None, new_end=None):
        """記録を直す（idx と 開始・タスクで同じ行か確かめる）。
        new_start / new_end を渡すと時刻も直し、分を計算し直す（None ならそのまま）。
        合計はいつも記録から数え直すので、ここで分を直せば合計も合う。"""
        new_task = (new_task or "").strip() if isinstance(new_task, str) else ""
        if not new_task:
            return _err("タスク名が空です")
        warning = None
        # CSV の書きかえとタイマーの状態の書きかえを 1 つのまとまりにする。
        # ロックの順番は start_timer / stop_timer と同じ「self._lock → _rec_lock」
        with self._lock, _rec_lock:
            run_st = (self._timer_start.strftime("%H:%M:%S")
                      if self._timer_on and self._timer_start else None)
            rows = read_records()
            e = self._check_row(rows, idx, start, task)
            if e:
                return _err(e)
            r = rows[idx]
            running = bool(run_st and r["終了"] == "" and r["開始"] == run_st)
            times_given = new_start is not None or new_end is not None
            if times_given:
                st = _parse_hms(new_start) if new_start is not None else _parse_hms(r["開始"])
                if st is None:
                    return _err("開始時刻の形がおかしいです（例: 9:05）")
                end_s = r["終了"] if new_end is None else (new_end or "").strip()
                et = None
                if end_s:
                    if running:
                        return _err("計測中の記録の終了時刻は、停止してから直してください")
                    et = _parse_hms(end_s)
                    if et is None:
                        return _err("終了時刻の形がおかしいです（例: 17:30）")
                elif r["終了"]:
                    return _err("終了時刻を入れてください")
                now = _now().replace(microsecond=0)
                today = now.date()
                st_dt = datetime.datetime.combine(today, st)
                if et is not None and datetime.datetime.combine(today, et) < st_dt:
                    return _err("終了は開始より後にしてください（日をまたぐ作業は、日ごとに分けて記録してください）")
                if st_dt > now or (et is not None and datetime.datetime.combine(today, et) > now):
                    return _err(f"今（{now:%H:%M}）より後の時刻は入れられません")
                st_s = st.strftime("%H:%M:%S")
                if st_s != r["開始"] and any(j != idx and x["開始"] == st_s for j, x in enumerate(rows)):
                    return _err(f"開始 {st_s} の記録がもうあります。1 秒でもずらしてください")
                r["開始"] = st_s
                if et is not None:
                    r["終了"] = et.strftime("%H:%M:%S")
                    r["分"] = _minutes(st_dt, datetime.datetime.combine(today, et))
            r["タスク"] = new_task
            r["メモ"] = (new_memo or "").strip() if isinstance(new_memo, str) else ""
            if times_given:
                # 計測中の記録の開始を直したときは、直した後の開始で「計測中」を見分ける
                ov = _overlaps(rows, idx, r["開始"] if running else run_st,
                               _now().time().replace(microsecond=0))
                if ov:
                    warning = "「" + "」「".join(dict.fromkeys(ov)) + "」と時間が重なっています"
                rows.sort(key=lambda x: x["開始"])     # 時刻を直したら時間順に並べ直す
            _write_all(rows)
            uf = self._uf_rec
            if uf and uf["開始"] == start and uf["タスク"] == task:   # 起動時の「止め忘れ」の案内もそろえる
                if r["終了"]:
                    self._uf_idx = self._uf_rec = None
                else:
                    self._uf_rec = dict(r)
                    self._uf_idx = rows.index(r)
            if running:                         # CSV と同じロックの中でタイマーも直す（停止と混ざらない）
                self._timer_task = new_task
                self._timer_start = datetime.datetime.combine(datetime.date.today(),
                                                              _parse_hms(r["開始"]))
        res = {"ok": True}
        if warning:
            res["warning"] = warning
        return _j(res)

    def delete_record(self, idx, start, task):
        with _rec_lock:
            rows = read_records()
            e = self._check_row(rows, idx, start, task)
            if e:
                return _err(e)
            if self._timer_on and rows[idx]["終了"] == "" and \
                    rows[idx]["開始"] == self._timer_start.strftime("%H:%M:%S"):
                return _err("計測中の記録は、停止してから消してください")
            rows.pop(idx)
            _write_all(rows)
        return _j({"ok": True})

    # ── 未完了記録（前回の起動で止め忘れたもの） ────────────────────────────────
    def get_unfinished(self):
        if self._uf_idx is not None:
            return _j({"found": True, "record": self._uf_rec})
        return _j({"found": False})

    def handle_unfinished(self, action):
        """close = 今の時刻で終了 / keep = そのまま残す / delete = 記録を消す
        記録の位置は ✏ で時刻を直すと変わるので、開始とタスクで探し直す。"""
        idx, rec = self._uf_idx, self._uf_rec
        self._uf_idx = self._uf_rec = None
        if idx is None or action not in ("close", "delete"):
            return _j({"ok": True})
        with _rec_lock:
            rows = read_records()
            hit = [i for i, r in enumerate(rows)
                   if r["開始"] == rec["開始"] and r["タスク"] == rec["タスク"]]
            if not hit:
                return _err("記録が変わっていたので、何もしませんでした")
            i = hit[0]
            if rows[i]["終了"]:
                return _j({"ok": True, "already": True,
                           "message": "その記録はもう終了時刻が入っていたので、そのままにしました"})
            if action == "close":
                close_unfinished(i)
            else:
                rows.pop(i)
                _write_all(rows)
        return _j({"ok": True})

    # ── 日報 ──────────────────────────────────────────────────────────────────
    def start_nippo(self, overwrite=False):
        """日報づくりを裏で始める。すでにファイルがあれば、まず確認を返す。"""
        out = nippo_path()
        with self._nippo_lock:
            if self._nippo.get("state") == "running":
                return _j({"ok": True, "running": True})
            if out.exists() and not overwrite:
                return _j({"ok": False, "exists": True, "file": str(out), "name": out.name})
            self._nippo = {"state": "running", "file": str(out)}
        records = read_records()
        threading.Thread(target=self._nippo_worker, args=(records, out),
                         daemon=True, name="nippo").start()
        return _j({"ok": True, "running": True})

    def _nippo_worker(self, records, out):
        try:
            res = make_nippo_file(records, out)
            res["state"] = "done"
            _log(f"nippo saved: {out.name} (fallback={res['fallback']})")
            try:
                os.startfile(str(out))          # 持ち主が「日報」を押したときだけ開く
            except Exception as e:
                res["open_error"] = str(e)
        except Exception as e:
            res = {"state": "error", "error": str(e), "file": str(out)}
            _log(f"nippo failed: {e}")
        with self._nippo_lock:
            self._nippo = res

    def get_nippo_status(self):
        with self._nippo_lock:
            st = dict(self._nippo)
            if st.get("state") in ("done", "error"):
                self._nippo = {"state": "idle"}
        return _j(st)

    # ── 設定・終了 ────────────────────────────────────────────────────────────
    def get_settings(self):
        return _j({
            "hotkey":         self._settings.get("hotkey", DEFAULT_HOTKEY),
            "hotkey_active":  self._hotkey_active,
            "hotkey_error":   self._hotkey_error,
            "startup":        self._settings.get("startup", False),
            "startup_exists": (STARTUP_DIR / LNK_NAME).exists(),
            "hidden_count":   len(self._settings["hidden_desktop"]),
            "theme":          self._settings.get("theme", "standard"),
        })

    def set_theme(self, theme):
        """着せ替えを保存する（画面はもう切り替わっている。次の起動からもこの見た目）。"""
        if not isinstance(theme, str) or theme not in THEMES:
            return _err(f"知らない着せ替えです: {theme}")
        with self._lock:
            self._settings["theme"] = theme
            e = self._save()
        return _err(e) if e else _j({"ok": True, "theme": theme})

    def save_hotkey(self, hotkey):
        hotkey = (hotkey or "").strip() if isinstance(hotkey, str) else ""
        if not hotkey:
            return _j({"error": "ホットキーが空です"})
        try:
            from pynput import keyboard
            keyboard.HotKey.parse(hotkey)
        except ImportError:
            pass
        except Exception as e:
            return _j({"error": f"ホットキーの書き方が違います（例: <ctrl>+<shift>+<space>）: {e}"})
        with self._lock:
            self._settings["hotkey"] = hotkey
            e = self._save()
        if e:
            return _j({"error": e})
        old, self._hotkey_obj = self._hotkey_obj, None
        if old:
            try:
                old.stop()
            except Exception:
                pass
        self._hotkey_active = None
        threading.Thread(target=_run_hotkey, args=(self,), daemon=True, name="hotkey").start()
        return _j({"ok": True})

    def set_startup(self, enabled):
        enabled = bool(enabled)
        ok = _create_startup_lnk() if enabled else _remove_startup_lnk()
        if ok:
            with self._lock:
                self._settings["startup"] = enabled
                self._save()
        return _j({"ok": ok, "startup": self._settings.get("startup", False)})

    def create_start_menu_shortcut(self):
        return _j({"ok": _create_start_menu_lnk()})

    def quit_app(self):
        """設定の「終了」ボタンから。JS への返事を先に返してから終了する。"""
        threading.Thread(target=_quit_app, args=(self, "ui"), daemon=True).start()
        return "ok"

    # ── 更新 ──────────────────────────────────────────────────────────────────
    def get_update_info(self):
        """いま入っている版と、前の版に戻せるか。"""
        return _j(_update_info())

    def check_update(self):
        """GitHub に新しい版があるか確かめる（数秒かかる）。"""
        info = _update_info()
        try:
            latest = updater.fetch_latest(timeout=10)
        except Exception as e:
            _log(f"update check failed: {e}")
            return _j({**info, "ok": False,
                       "error": "最新版を確かめられませんでした（インターネットにつながっているか確かめてください）"})
        self._latest = latest
        lines = [l for l in latest["message"].splitlines() if l.strip()]
        return _j({**info, "ok": True,
                   "latest_sha": latest["sha"], "latest_date": latest["date"][:10],
                   "latest_about": lines[0] if lines else "",
                   "available": latest["sha"] != info.get("sha")})

    def start_update(self, sha=None):
        """更新係（updater.py）を起動して、ランチャーは終わる。更新係が入れ替えて開き直す。"""
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{7,40}", sha):
            return _err("先に「更新を確認」を押してください")
        return self._spawn_updater(["--sha", sha], "update")

    def start_rollback(self):
        if not updater.list_backups(APP_DIR):
            return _err("戻せる前の版がありません")
        return self._spawn_updater(["--rollback"], "rollback")

    def _spawn_updater(self, args, reason):
        if self._timer_on:
            return _err("作業タイマーが動いています。止めてから更新してください")
        try:
            subprocess.Popen([updater._pythonw(), str(APP_DIR / "updater.py"),
                              "--wait-pid", str(os.getpid()), *args],
                             cwd=str(APP_DIR), close_fds=True,
                             creationflags=0x00000008 | 0x00000200)   # 切り離して動かす
        except Exception as e:
            _log(f"updater spawn failed: {e}")
            return _err(f"更新を始められませんでした: {e}")
        _log(f"updater started ({reason}) {args}")
        threading.Timer(0.5, _quit_app, args=(self, reason)).start()
        return _j({"ok": True})

    def get_update_result(self):
        """前回の更新の結果（一度だけ返す）。"""
        r = updater._read_json(DATA_DIR / "update_result.json")
        if r:
            try:
                (DATA_DIR / "update_result.json").unlink()
            except Exception:
                pass
        return _j(r or {})


# ── ホットキー ────────────────────────────────────────────────────────────────
def _run_hotkey(api):
    try:
        from pynput import keyboard
    except ImportError as e:
        api._hotkey_error = f"pynput: {e}"
        return
    if api._quitting:
        return
    hotkey_str = api._settings.get("hotkey", DEFAULT_HOTKEY)
    try:
        h = keyboard.GlobalHotKeys({hotkey_str: lambda: api._on_hotkey()})
        api._hotkey_obj = h
        h.start()
        api._hotkey_active, api._hotkey_error = hotkey_str, None
        _stage(f"hotkey registered {hotkey_str}")
        h.join()
    except Exception as e:
        api._hotkey_obj, api._hotkey_active, api._hotkey_error = None, None, str(e)
        _log(f"hotkey failed: {e}")


# ── トレイアイコン ─────────────────────────────────────────────────────────────
def _tray_image():
    from PIL import Image, ImageDraw
    sz = 64
    img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([2, 2, sz - 3, sz - 3], fill=(124, 95, 200, 255))
    d.ellipse([10, 10, sz - 11, sz - 11], fill=(160, 130, 230, 255))
    r = 10; c = sz // 2
    d.ellipse([c - r, c - r, c + r, c + r], fill=(255, 255, 255, 240))
    return img

def _tray_menu(api):
    import pystray
    return pystray.Menu(
        # default=True … トレイアイコンの左クリックでこれが動く（表示/非表示の切り替え）
        pystray.MenuItem("表示/非表示", lambda icon, item: _toggle_window(api), default=True),
        pystray.MenuItem("終了", lambda icon, item: _quit_app(api, "tray")),
    )

def _run_tray(api):
    try:
        import pystray
        icon = pystray.Icon("desktop-launcher", _tray_image(), "デスクトップランチャー",
                            _tray_menu(api))
        api._tray_icon = icon
        icon.run_detached()
        _stage("tray started")
    except Exception as e:
        _log(f"tray failed: {e}")


# ── エントリポイント ──────────────────────────────────────────────────────────
def main():
    _ensure_dirs()
    _stage("process start")
    _ensure_ico()
    api = LauncherAPI()
    _stage("settings loaded")

    inst = SingleInstance(on_show=lambda: _show_window(api),
                          on_quit=lambda: _quit_for_updater(api))
    state = inst.acquire()
    if state == "notified":
        _log("already running: brought existing window forward, exiting")
        os._exit(0)
    if state == "stale" and not _handle_stale(inst):
        os._exit(0)
    api._singleton = inst
    _log(f"started (primary) {sys.executable} {__file__}")

    import webview
    _stage("webview imported")
    html, theme = _page_html(api._settings.get("theme"))
    window = webview.create_window(
        title="デスクトップランチャー",
        html=html,
        js_api=api,
        width=960, height=720, min_size=(720, 500),
        background_color=THEMES[theme],
        easy_drag=False,
    )
    api._window = window

    def _on_closing():
        if api._quitting:
            return True              # 本当の終了 → 閉じてよい
        api._win_visible = False     # × → トレイに隠すだけ
        window.hide()
        return False

    def _on_shown():
        api._shown.set()
        _stage("window shown")

    def _on_loaded():
        _stage("page loaded (js api ready)")
        def _later():
            time.sleep(3)            # 起動が落ち着いてから
            try:
                _repair_shortcuts()
                if not (START_MENU_DIR / LNK_NAME).exists():
                    _create_start_menu_lnk()
            except Exception as e:
                _log(f"shortcut repair error: {e}")
        threading.Thread(target=_later, daemon=True, name="shortcuts").start()

    def _on_minimized():
        api._minimized = True

    def _on_restored():
        api._minimized = False

    def _startup_watch():
        if not api._ui_ready.wait(30) and not api._quitting:
            _log("ui not ready 30s after start")
            _dump_threads("ui not ready after 30s")

    window.events.closing   += _on_closing
    window.events.shown     += _on_shown
    window.events.loaded    += _on_loaded
    window.events.minimized += _on_minimized
    window.events.restored  += _on_restored

    threading.Thread(target=_run_tray,   args=(api,), daemon=True, name="tray").start()
    threading.Thread(target=_run_hotkey, args=(api,), daemon=True, name="hotkey").start()
    threading.Thread(target=_startup_watch, daemon=True, name="startup-watch").start()

    _stage("webview start")
    try:
        webview.start(debug=False)
    finally:
        api._quitting = True
        _cleanup(api)
        _log("exited")
        os._exit(0)


if __name__ == "__main__":
    main()
