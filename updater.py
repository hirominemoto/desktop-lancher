# -*- coding: utf-8 -*-
"""デスクトップランチャー: 最新版への更新と、前の版への戻し。

ランチャーの設定の「最新版に更新」ボタン（または「ランチャーを更新.bat」）から動く。
  1. GitHub から最新版の zip を取ってきて、中身を確かめる
  2. いまの版のプログラムを「更新の控え\\日時\\」に控える
  3. プログラムだけを入れ替える（data\\ と 日報\\ には絶対に触らない）
  4. 新しい版を起動し、画面の準備ができたか確かめる
  5. 失敗したら、控えから元の版に戻して起動し直す

git は使わない（フォルダが git の管理下でも、そうでなくても同じように動く）。
"""
import sys, os, io, json, shutil, zipfile, tempfile, datetime, time, subprocess, threading, socket
import py_compile
import urllib.request
from pathlib import Path

REPO        = "hirominemoto/desktop-lancher"
BRANCH      = "main"
APP_DIR     = Path(__file__).resolve().parent
DATA_DIR    = APP_DIR / "data"
BACKUP_NAME = "更新の控え"
STATE_FILE  = DATA_DIR / "update_state.json"     # いま入っている版（sha）と、入れたファイルの一覧
RESULT_FILE = DATA_DIR / "update_result.json"    # 最後の更新の結果（次の起動のときに画面で知らせる）
PENDING     = DATA_DIR / "update_pending.json"   # 新しい版が「画面の準備ができた」と書きに来る目印
UPDATE_LOG  = DATA_DIR / "update.log"
KEEP_BACKUPS = 3
SINGLETON_PORT = 54_321
READY_TIMEOUT  = 90         # 新しい版の画面の準備を待つ秒数
_NO_WINDOW  = 0x08000000

# 更新で絶対に触らない名前（フォルダの一番上）。持ち主のデータと、控え・git の管理情報。
PROTECTED_TOP = {"data", "日報", BACKUP_NAME, ".git", "venv", ".venv"}
# 入れ替え対象にしないもの（どの階層でも）
SKIP_PARTS    = {"__pycache__", ".pytest_cache", "node_modules"}


# ── 記録 ─────────────────────────────────────────────────────────────────────
def log(msg: str, app_dir: Path = None):
    d = (Path(app_dir) if app_dir else APP_DIR) / "data"
    try:
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "update.log", "a", encoding="utf-8") as fp:
            fp.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} [pid {os.getpid()}] {msg}\n")
    except Exception:
        pass

def _read_json(p: Path, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default

def _write_json(p: Path, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# ── どのファイルを入れ替えてよいか ───────────────────────────────────────────
def is_protected(rel: str) -> bool:
    """rel は "/" 区切りの相対パス。持ち主のデータ・控え・git は True。"""
    parts = [x for x in rel.replace("\\", "/").split("/") if x not in ("", ".")]
    if not parts or ".." in parts:
        return True
    if parts[0].lower() in {n.lower() for n in PROTECTED_TOP}:
        return True
    if any(x in SKIP_PARTS for x in parts):
        return True
    name = parts[-1].lower()
    if name.endswith(".csv") or name.endswith(".pyc") or name.endswith(".lnk"):
        return True
    return False


# ── GitHub ───────────────────────────────────────────────────────────────────
def _http_get(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "desktop-launcher-updater",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()

def fetch_latest(timeout: float = 15) -> dict:
    """GitHub の最新版の情報。{"sha", "date", "message"}。"""
    raw = _http_get(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}", timeout)
    c = json.loads(raw.decode("utf-8"))
    commit = c.get("commit") or {}
    return {"sha": c["sha"],
            "date": ((commit.get("committer") or {}).get("date") or ""),
            "message": (commit.get("message") or "").strip()}

def download_zip(sha: str) -> bytes:
    return _http_get(f"https://codeload.github.com/{REPO}/zip/{sha}", timeout=120)


# ── zip を確かめて取り出す ────────────────────────────────────────────────────
class UpdateError(Exception):
    pass

def extract_release(zip_bytes: bytes, dest: Path) -> Path:
    """zip を dest に取り出し、中身が本当にランチャーかを確かめて、そのフォルダを返す。"""
    dest = Path(dest)
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        raise UpdateError("ダウンロードしたファイルが壊れていました")
    root = dest.resolve()
    for info in zf.infolist():
        target = (dest / info.filename).resolve()
        if root != target and root not in target.parents:
            raise UpdateError("ダウンロードしたファイルの中身がおかしいので中止しました")
    zf.extractall(dest)
    tops = [p for p in dest.iterdir() if p.is_dir()]
    src = tops[0] if len(tops) == 1 else dest
    for need in ("main.py", "updater.py", "ui/index.html"):
        if not (src / need).is_file():
            raise UpdateError(f"新しい版に {need} が見つからないので中止しました")
    for py in src.rglob("*.py"):
        rel = py.relative_to(src).as_posix()
        if is_protected(rel) or rel.startswith("tests/"):
            continue
        try:
            py_compile.compile(str(py), doraise=True,
                               cfile=str(Path(tempfile.gettempdir()) / "launcher_check.pyc"))
        except py_compile.PyCompileError as e:
            raise UpdateError(f"新しい版の {rel} に書き間違いがあるので中止しました: {e.msg}")
    return src

def release_files(src: Path) -> list:
    """新しい版で入れ替えるファイル（相対パス、"/" 区切り）。"""
    out = []
    for p in Path(src).rglob("*"):
        if p.is_file():
            rel = p.relative_to(src).as_posix()
            if not is_protected(rel):
                out.append(rel)
    return sorted(out)


# ── 入れ替え・控え・戻し ─────────────────────────────────────────────────────
def _backups_dir(app_dir: Path) -> Path:
    return Path(app_dir) / BACKUP_NAME

def list_backups(app_dir: Path = None) -> list:
    """控えの一覧（新しい順）。中身のそろっているものだけ。"""
    d = _backups_dir(app_dir or APP_DIR)
    if not d.is_dir():
        return []
    out = [p for p in d.iterdir() if p.is_dir() and (p / "manifest.json").is_file()]
    return sorted(out, key=lambda p: p.name, reverse=True)

def apply_release(src: Path, app_dir: Path, new_sha: str, stamp: str = None) -> Path:
    """src の中身を app_dir に入れる。入れる前に、変わるファイルを控える。控えのフォルダを返す。
    途中で失敗したら、その場で元に戻してから UpdateError を出す。"""
    app_dir = Path(app_dir)
    src = Path(src)
    state = _read_json(app_dir / "data" / "update_state.json", {}) or {}
    new_files = release_files(src)
    old_files = [f for f in (state.get("files") or []) if not is_protected(f)]
    removed = [f for f in old_files if f not in set(new_files) and (app_dir / f).is_file()]

    stamp = stamp or datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    bdir = _backups_dir(app_dir) / stamp
    n = 1
    while bdir.exists():
        n += 1
        bdir = _backups_dir(app_dir) / f"{stamp}_{n}"
    files_dir = bdir / "files"
    files_dir.mkdir(parents=True)

    overwritten, created = [], []
    for rel in new_files + removed:
        cur = app_dir / rel
        if cur.is_file():
            (files_dir / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cur, files_dir / rel)
            overwritten.append(rel)
        else:
            created.append(rel)
    manifest = {"made": stamp, "sha_before": state.get("sha"), "sha_after": new_sha,
                "files_before": state.get("files"),
                "overwritten": overwritten, "created": created}
    _write_json(bdir / "manifest.json", manifest)

    try:
        for rel in new_files:
            dst = app_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".new")
            shutil.copy2(src / rel, tmp)
            os.replace(tmp, dst)
        for rel in removed:
            try:
                (app_dir / rel).unlink()
            except FileNotFoundError:
                pass
        _write_json(app_dir / "data" / "update_state.json",
                    {"sha": new_sha, "files": new_files,
                     "installed": datetime.datetime.now().isoformat(timespec="seconds")})
    except Exception as e:
        restore_backup(bdir, app_dir)
        raise UpdateError(f"ファイルを入れ替えられなかったので元に戻しました: {e}")
    return bdir

def restore_backup(bdir: Path, app_dir: Path):
    """控え bdir の時点のプログラムに戻す（data\\ と 日報\\ には触らない）。"""
    bdir, app_dir = Path(bdir), Path(app_dir)
    m = _read_json(bdir / "manifest.json")
    if not m:
        raise UpdateError("控えが壊れているので戻せませんでした")
    for rel in m.get("overwritten", []):
        if is_protected(rel):
            continue
        dst = app_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".old")
        shutil.copy2(bdir / "files" / rel, tmp)
        os.replace(tmp, dst)
    for rel in m.get("created", []):
        if is_protected(rel):
            continue
        try:
            (app_dir / rel).unlink()
        except FileNotFoundError:
            pass
    state_path = app_dir / "data" / "update_state.json"
    if m.get("sha_before"):
        _write_json(state_path, {"sha": m["sha_before"], "files": m.get("files_before") or [],
                                 "installed": datetime.datetime.now().isoformat(timespec="seconds")})
    else:
        try:
            state_path.unlink()
        except FileNotFoundError:
            pass

def prune_backups(app_dir: Path, keep: int = KEEP_BACKUPS):
    for old in list_backups(app_dir)[keep:]:
        shutil.rmtree(old, ignore_errors=True)


# ── ランチャーの起動・終了 ────────────────────────────────────────────────────
def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"],
                               capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW)
            return str(int(pid)) in r.stdout
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False

def _port_reply(msg: bytes, timeout=3.0) -> bytes:
    try:
        with socket.create_connection(("127.0.0.1", SINGLETON_PORT), timeout=timeout) as c:
            c.settimeout(timeout)
            c.sendall(msg)
            return c.recv(16)
    except Exception:
        return b""

def _port_says(msg: bytes, timeout=3.0) -> bool:
    return _port_reply(msg, timeout) == b"ok"

TIMER_MESSAGE = ("作業タイマーが動いているので、更新をやめました（何も変えていません）。"
                 "タイマーを止めてから、もう一度試してください")

def wait_launcher_closed(pid: int = None, timeout: float = 30) -> bool:
    """ランチャーが終わるのを待つ。pid が無ければ（手動で更新したとき）、終了をお願いしてから待つ。"""
    if not pid and _port_says(b"ping"):
        if _port_reply(b"quit") == b"busy":
            raise UpdateError(TIMER_MESSAGE)
    end = time.time() + timeout
    while time.time() < end:
        if (pid and not _pid_alive(pid)) or (not pid and not _port_says(b"ping", 1.0)):
            time.sleep(1.0)            # ファイルを放すまで少し待つ
            return True
        time.sleep(0.5)
    return False

def _pythonw() -> str:
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)

def start_launcher(app_dir: Path) -> subprocess.Popen:
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen([_pythonw(), str(Path(app_dir) / "main.py")], cwd=str(app_dir),
                            creationflags=flags, close_fds=True)

def wait_ready(token: str, app_dir: Path, proc=None, timeout: float = READY_TIMEOUT) -> bool:
    """新しい版の画面の準備ができたか（main.py が PENDING に ok を書く）。"""
    pending = Path(app_dir) / "data" / "update_pending.json"
    end = time.time() + timeout
    while time.time() < end:
        st = _read_json(pending, {}) or {}
        if st.get("token") == token and st.get("ok"):
            return True
        if st.get("token") == token and st.get("error"):
            return False                 # 画面の準備で失敗した
        if proc is not None and proc.poll() is not None:
            return False                 # すぐ落ちた
        time.sleep(0.5)
    return False

def _kill(proc):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=15, creationflags=_NO_WINDOW)
        else:
            proc.kill()
    except Exception:
        pass

def _pip_install(app_dir: Path):
    exe = Path(sys.executable).with_name("python.exe")
    exe = exe if exe.exists() else Path(sys.executable)
    r = subprocess.run([str(exe), "-m", "pip", "install", "-r", str(Path(app_dir) / "requirements.txt")],
                       capture_output=True, text=True, timeout=600,
                       creationflags=_NO_WINDOW if os.name == "nt" else 0)
    if r.returncode != 0:
        raise UpdateError("必要な部品を入れられませんでした: " + (r.stderr or r.stdout)[-300:])


# ── 同時に 2 つ動かさない ─────────────────────────────────────────────────────
_locks = {}                 # app_dir → 開いたままのロックファイル

def acquire_lock(app_dir: Path) -> bool:
    """更新・戻しは 1 つずつ。data\\update.lock を OS の排他ロックでつかめたら自分の番。
    更新係が落ちても OS がロックを外すので、残った印を消す必要はない。"""
    key = str(Path(app_dir).resolve())
    if key in _locks:
        return False
    lock = Path(app_dir) / "data" / "update.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fp.seek(0)
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fp.close()
        return False
    _locks[key] = fp
    return True

def release_lock(app_dir: Path):
    fp = _locks.pop(str(Path(app_dir).resolve()), None)
    if not fp:
        return
    try:
        if os.name == "nt":
            import msvcrt
            fp.seek(0)
            msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    fp.close()

BUSY_MESSAGE = "ほかの更新がまだ動いています。終わってからもう一度試してください"


# ── 全体の流れ ───────────────────────────────────────────────────────────────
def run_update(app_dir: Path, pid: int = None, target_sha: str = None, say=print, **kw) -> dict:
    """更新する。結果 {"ok", "message", ...} を返し、RESULT_FILE にも書く。"""
    app_dir = Path(app_dir)
    if not acquire_lock(app_dir):
        say(BUSY_MESSAGE)
        return {"ok": False, "kind": "update", "message": BUSY_MESSAGE}
    try:
        return _run_update(app_dir, pid, target_sha, say, **kw)
    finally:
        release_lock(app_dir)

def _run_update(app_dir: Path, pid, target_sha, say, fetch=fetch_latest, download=download_zip,
                launch=start_launcher, ready=wait_ready, closed=wait_launcher_closed,
                pip=_pip_install) -> dict:
    result = {"ok": False, "kind": "update", "when": datetime.datetime.now().isoformat(timespec="seconds")}
    bdir = None
    try:
        say("最新版を確認しています…")
        latest = fetch() if not target_sha else {"sha": target_sha, "message": ""}
        sha = latest["sha"]
        result["sha"] = sha
        result["about"] = (latest.get("message") or "").splitlines()[0] if latest.get("message") else ""
        say("最新版をダウンロードしています…")
        blob = download(sha)
        with tempfile.TemporaryDirectory(prefix="launcher_update_") as tmp:
            src = extract_release(blob, Path(tmp))
            say("ランチャーが終わるのを待っています…")
            if not closed(pid):
                raise UpdateError("ランチャーが終わらなかったので、更新をやめました（何も変えていません）。"
                                  "トレイアイコンの「終了」で閉じてから、もう一度試してください")
            old_req = (app_dir / "requirements.txt").read_bytes() if (app_dir / "requirements.txt").exists() else b""
            say("今の版を控えて、入れ替えています…")
            bdir = apply_release(src, app_dir, sha)
            log(f"applied {sha} (backup {bdir.name})", app_dir)
        new_req = (app_dir / "requirements.txt").read_bytes() if (app_dir / "requirements.txt").exists() else b""
        if new_req != old_req:
            say("必要な部品を入れています（少し時間がかかります）…")
            pip(app_dir)
        token = f"{sha}-{time.time():.0f}"
        _write_json(app_dir / "data" / "update_pending.json", {"token": token, "ok": False})
        say("新しい版を起動しています…")
        proc = launch(app_dir)
        if not ready(token, app_dir, proc):
            if proc is not None:
                _kill(proc)
            raise UpdateError("新しい版がうまく起動しなかったので、元の版に戻しました")
        prune_backups(app_dir)
        result.update(ok=True, message="最新版に更新しました")
        log(f"update ok {sha}", app_dir)
    except Exception as e:
        msg = str(e) if isinstance(e, UpdateError) else f"更新中に問題が起きました: {e}"
        log(f"update failed: {e!r}", app_dir)
        if bdir is not None:
            try:
                restore_backup(bdir, app_dir)
                shutil.rmtree(bdir, ignore_errors=True)
                log("rolled back", app_dir)
                if "元の版に戻しました" not in msg:
                    msg += "（元の版に戻しました）"
            except Exception as e2:
                log(f"rollback failed: {e2!r}", app_dir)
                msg += f"／元に戻すのにも失敗しました。「{BACKUP_NAME}」フォルダに前の版が残っています"
        result.update(ok=False, message=msg)
        try:
            launch(app_dir)               # どの場合も、ランチャーは開き直す
        except Exception:
            pass
    finally:
        try:
            (app_dir / "data" / "update_pending.json").unlink()
        except Exception:
            pass
    _write_json(app_dir / "data" / "update_result.json", result)
    say(result["message"])
    return result

def run_rollback(app_dir: Path, pid: int = None, say=print, **kw) -> dict:
    """いちばん新しい控えの版に戻す。"""
    app_dir = Path(app_dir)
    if not acquire_lock(app_dir):
        say(BUSY_MESSAGE)
        return {"ok": False, "kind": "rollback", "message": BUSY_MESSAGE}
    try:
        return _run_rollback(app_dir, pid, say, **kw)
    finally:
        release_lock(app_dir)

def _run_rollback(app_dir: Path, pid, say, launch=start_launcher, closed=wait_launcher_closed) -> dict:
    result = {"ok": False, "kind": "rollback", "when": datetime.datetime.now().isoformat(timespec="seconds")}
    try:
        backups = list_backups(app_dir)
        if not backups:
            raise UpdateError("戻せる前の版がありません")
        say("ランチャーが終わるのを待っています…")
        if not closed(pid):
            raise UpdateError("ランチャーが終わらなかったので、やめました（何も変えていません）")
        say("前の版に戻しています…")
        restore_backup(backups[0], app_dir)
        shutil.rmtree(backups[0], ignore_errors=True)
        result.update(ok=True, message="前の版に戻しました")
        log(f"rollback ok ({backups[0].name})", app_dir)
    except Exception as e:
        result.update(ok=False, message=str(e) if isinstance(e, UpdateError) else f"戻せませんでした: {e}")
        log(f"rollback failed: {e!r}", app_dir)
    _write_json(app_dir / "data" / "update_result.json", result)
    try:
        launch(app_dir)
    except Exception:
        pass
    say(result["message"])
    return result


# ── 小さな進み具合の窓 ───────────────────────────────────────────────────────
def _with_window(work):
    """「更新しています…」の小さな窓を出して work(say) を動かす。窓が出せなくても動く。"""
    try:
        import tkinter as tk
    except Exception:
        return work(lambda m: None)
    root = tk.Tk()
    root.title("デスクトップランチャーの更新")
    root.geometry("420x120")
    root.resizable(False, False)
    try:
        root.iconbitmap(str(APP_DIR / "launcher.ico"))
    except Exception:
        pass
    var = tk.StringVar(value="準備しています…")
    tk.Label(root, textvariable=var, font=("Yu Gothic UI", 11), wraplength=390,
             justify="left").pack(expand=True, fill="both", padx=16, pady=16)
    root.protocol("WM_DELETE_WINDOW", lambda: None)     # 途中で閉じさせない
    out = {}

    def say(m):
        root.after(0, var.set, m)

    def body():
        try:
            out["r"] = work(say)
        finally:
            root.after(2500 if out.get("r", {}).get("ok") else 6000, root.destroy)

    threading.Thread(target=body, daemon=True).start()
    root.mainloop()
    return out.get("r")

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait-pid", type=int, default=None)
    ap.add_argument("--sha", default=None)
    ap.add_argument("--rollback", action="store_true")
    a = ap.parse_args(argv)
    if a.rollback:
        _with_window(lambda say: run_rollback(APP_DIR, a.wait_pid, say=say))
    else:
        _with_window(lambda say: run_update(APP_DIR, a.wait_pid, a.sha, say=say))


if __name__ == "__main__":
    main()
