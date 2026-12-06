# -*- coding: utf-8 -*-
"""画面テスト用の「中継役」。

jsdom の中の画面（ui/index.html）からの API 呼び出しを、本物の LauncherAPI に渡して答える。
1 行 1 つの JSON（標準入力）で受け取り、1 行 1 つの JSON（標準出力）で返す。

安全のため:
  * データ・設定・日報・ショートカットはすべて一時フォルダ
  * os.startfile / webbrowser / claude / PowerShell / ファイル選択 / 終了 は偽物（呼ばれたことだけ記録）
  * real モードでも本物のデスクトップは「読むだけ」。設定は渡されたコピーを一時フォルダに複製して使う

使い方:  py bridge.py fixture        … 架空のアイテムだけ（リポジトリにあるのはこれ）
         py bridge.py real <設定のコピー>  … 持ち主のパソコン用（本物のデスクトップを読む）
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import main  # noqa: E402

MODE = sys.argv[1] if len(sys.argv) > 1 else "fixture"
TMP = Path(tempfile.mkdtemp(prefix="launcher-ui-"))
APP = TMP / "app"
DESK, PUB = TMP / "Desktop", TMP / "PublicDesktop"
SM = TMP / "StartMenu" / "Programs"
for d in (APP / "data" / "logs", APP / "日報", DESK, PUB, SM):
    d.mkdir(parents=True, exist_ok=True)

calls = []           # 偽物が呼ばれた記録
cfg = {"claude": "ok", "claude_delay": 0.3, "dialog": None}
_out_lock = threading.Lock()


def record(kind, *args):
    calls.append({"kind": kind, "args": [str(a) for a in args]})


# ── 場所を一時フォルダへ ──────────────────────────────────────────────────────
main.APP_DIR = APP
main.MAIN_PY = APP / "main.py"
main.DATA_DIR = APP / "data"
main.LOGS_DIR = APP / "data" / "logs"
main.NIPPO_DIR = APP / "日報"
main.SETTINGS = APP / "data" / "settings.json"
main.APP_LOG = APP / "data" / "launcher.log"
main.PID_FILE = APP / "data" / "instance.pid"
main.ICO_PATH = APP / "launcher.ico"
main.START_MENU_DIR = SM
main.STARTUP_DIR = SM / "Startup"
main.TASKBAR_DIR = TMP / "TaskBar"
main.CLAUDE = TMP / "bin" / "claude.exe"
main.CLAUDE.parent.mkdir(parents=True)
main.CLAUDE.write_bytes(b"fake")

if MODE == "real":
    copy = Path(sys.argv[2])
    shutil.copy2(copy, main.SETTINGS)                      # コピーのさらにコピーを使う
    main.DESKTOP_PATHS = [(main.DESKTOP, ""), (main.DESKTOP2, "共有")]   # 読むだけ
else:
    main.DESKTOP_PATHS = [(DESK, ""), (PUB, "共有")]
    for name in ("台帳.xlsx", "メモ.txt", "Zoom.lnk", "請求書.pdf"):
        (DESK / name).write_bytes(b"x")
    (DESK / "資料").mkdir()
    (PUB / "共有アプリ.lnk").write_bytes(b"x")
    (TMP / "ほか").mkdir()
    (TMP / "ほか" / "見積書.xlsx").write_bytes(b"x")
    main.SETTINGS.write_text(json.dumps({
        "custom_items": [
            {"label": "経費アプリ", "path": "https://keihi.example/"},
            {"label": "社内ポータル", "path": "https://portal.example/"},
        ],
        "pinned": ["https://keihi.example/", str(DESK / "台帳.xlsx")],
        "recent_tasks": ["会議", "資料作成"],
        "hidden_desktop": [],
    }, ensure_ascii=False), encoding="utf-8")
    if os.environ.get("BRIDGE_UNFINISHED") == "1":
        main._write_all([{"開始": "08:00:00", "終了": "", "分": "", "タスク": "落ちた作業", "メモ": ""}])


# ── 偽物 ─────────────────────────────────────────────────────────────────────
def fake_run(args, *a, **k):
    if args and str(args[0]) == str(main.CLAUDE):
        record("claude", *args[:2])
        time.sleep(cfg["claude_delay"])
        if cfg["claude"] == "ok":
            return mock.Mock(returncode=0, stdout="（Claude が書いた日報の本文）", stderr="")
        return mock.Mock(returncode=1, stdout="", stderr="claude failed (test)")
    record("run", *args[:3])
    return mock.Mock(returncode=0, stdout="", stderr="")


def fake_lnk(path, target, args="", work="", icon=""):
    record("lnk", path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(b"lnk")
    return True


def fake_hotkey(api):
    api._hotkey_active, api._hotkey_error = api._settings.get("hotkey", main.DEFAULT_HOTKEY), None


class FakeWindow:
    def create_file_dialog(self, kind, allow_multiple=False):
        record("dialog", int(kind))
        return [cfg["dialog"]] if cfg["dialog"] else None
    def show(self): record("show")
    def hide(self): record("hide")
    def restore(self): record("restore")
    def destroy(self): record("destroy")


# 記録の時刻は「今より後」を入れられないので、画面テストの「今」は 23:30 にしておく
_late = datetime.datetime.combine(datetime.date.today(), datetime.time(23, 30))
main._now = lambda: max(_late, datetime.datetime.now())
main.os.startfile = lambda p: record("startfile", p)
import webbrowser  # noqa: E402
webbrowser.open = lambda u, *a, **k: record("browser", u)
subprocess.run = fake_run
def fake_popen(args, *a, **k):
    if any(str(x).endswith("updater.py") for x in args):     # 更新係の起動は記録だけ
        record("updater", *args[2:])
        return mock.Mock(pid=4242)
    raise AssertionError("Popen not allowed in UI tests")


subprocess.Popen = fake_popen
cfg["latest"] = {"sha": "0123abcd", "date": "2026-12-07T01:00:00Z", "message": "更新ボタンを追加\n\n本文"}


def fake_fetch_latest(timeout=10):
    if cfg["latest"] is None:
        raise OSError("offline (test)")
    return cfg["latest"]


main.updater.fetch_latest = fake_fetch_latest
main._create_lnk = fake_lnk
main._msgbox = lambda *a: record("msgbox", *a) or 7
main._run_hotkey = fake_hotkey
main._quit_app = lambda api, reason="": record("quit", reason)

api = main.LauncherAPI()
api._window = FakeWindow()
api._shown.set()
fake_hotkey(api)


def special(method, args):
    if method == "__calls":
        return calls
    if method == "__clear_calls":
        calls.clear(); return True
    if method == "__set":
        cfg.update(args[0]); return cfg
    if method == "__settings":
        return json.loads(main.SETTINGS.read_text(encoding="utf-8"))
    if method == "__records":
        return main.read_records()
    if method == "__write_records":
        main._write_all(args[0]); return True
    if method == "__info":
        return {"tmp": str(TMP), "desk": str(DESK), "pub": str(PUB), "other": str(TMP / "ほか"),
                "nippo": str(main.nippo_path()), "startup_lnk": str(main.STARTUP_DIR / main.LNK_NAME),
                "mode": MODE}
    if method == "__exists":
        return os.path.exists(args[0])
    if method == "__write":
        Path(args[0]).write_text(args[1], encoding="utf-8"); return True
    if method == "__read":
        return Path(args[0]).read_text(encoding="utf-8")
    if method == "__page":      # 着せ替えの部品を差し込んだ画面（本物の main._page_html）
        return main._page_html(args[0] if args else api._settings.get("theme"))[0]
    if method == "__log":
        return main.APP_LOG.read_text(encoding="utf-8") if main.APP_LOG.exists() else ""
    raise ValueError(f"unknown special {method}")


def handle(req):
    rid, method, args = req.get("id"), req.get("method"), req.get("args") or []
    try:
        if method.startswith("__"):
            res = special(method, args)
        else:
            if method.startswith("_") or not hasattr(api, method):
                raise AttributeError(f"{method}() does not exist")
            res = getattr(api, method)(*args)
        msg = {"id": rid, "result": res}
    except Exception as e:
        msg = {"id": rid, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
    line = json.dumps(msg, ensure_ascii=False)
    with _out_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def serve():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        if req.get("method") == "__exit":
            break
        # pywebview と同じく 1 呼び出し 1 スレッド（同時に来ても大丈夫か確かめる）
        threading.Thread(target=handle, args=(req,), daemon=True).start()
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    serve()
