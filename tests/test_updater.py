# -*- coding: utf-8 -*-
"""最新版への更新（updater.py）と、その画面側（main.py）のテスト。

いちばん大事なこと: 更新しても、戻しても、data\\ と 日報\\ の中身は 1 バイトも変わらない。
GitHub・ランチャーの起動は偽物にする（ネットにも本物のプロセスにも触らない）。
"""
import io
import json
import zipfile
from pathlib import Path

import pytest

import main
import updater


def J(s):
    return json.loads(s)


def make_zip(files: dict, top="desktop-lancher-abc") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for rel, data in files.items():
            z.writestr(f"{top}/{rel}" if top else rel, data)
    return buf.getvalue()


RELEASE = {
    "main.py": "print('new main')\n",
    "updater.py": "print('new updater')\n",
    "ui/index.html": "<html>new</html>",
    "ui/themes/xmas.html": "<style>new</style>",
    "README.md": "new readme",
    "tests/test_x.py": "def test(): pass\n",
}


@pytest.fixture
def app(tmp_path):
    """いまの版のランチャーと、持ち主のデータが入ったフォルダ。"""
    a = tmp_path / "デスクトップランチャー"
    old = {
        "main.py": "print('old main')\n",
        "updater.py": "print('old updater')\n",
        "ui/index.html": "<html>old</html>",
        "old_only.txt": "old",
        "data/settings.json": '{"items": [1, 2, 3]}',
        "data/logs/2026-12-01.csv": "記録",
        "data/update.log": "",
        "日報/2026-12-01_日報.md": "# 日報",
        ".git/HEAD": "ref: refs/heads/main",
        "メモ.csv": "x",
    }
    for rel, data in old.items():
        p = a / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")
    return a


def snapshot(folder: Path, sub: str) -> dict:
    d = folder / sub
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def user_data(a: Path) -> dict:
    out = {**snapshot(a, "日報"), **snapshot(a, ".git")}
    out.update({k: v for k, v in snapshot(a, "data").items()
                if not k.startswith("data/update")})   # 更新の記録は data に書いてよい
    out["メモ.csv"] = (a / "メモ.csv").read_bytes()
    return out


class FakeProc:
    def __init__(self):
        self.killed = False
    def poll(self):
        return None
    def kill(self):
        self.killed = True


def fakes(ready_ok=True, zip_bytes=None):
    calls = {"launch": 0, "pip": 0}
    proc = FakeProc()
    def launch(app_dir):
        calls["launch"] += 1
        return proc
    def pip(app_dir):
        calls["pip"] += 1
    kw = dict(fetch=lambda: {"sha": "abc123", "message": "新しい機能を追加\n詳しく"},
              download=lambda sha: zip_bytes if zip_bytes is not None else make_zip(RELEASE),
              launch=launch, ready=lambda token, d, p: ready_ok,
              closed=lambda pid: True, pip=pip, say=lambda m: None)
    return kw, calls, proc


# ── 守るもの ─────────────────────────────────────────────────────────────────
class TestProtected:
    @pytest.mark.parametrize("rel", ["data/settings.json", "data", "日報/x.md", "更新の控え/a/b",
                                     ".git/config", "DATA/x", "a/__pycache__/m.pyc", "x.csv",
                                     "../evil.py", "", "venv/x"])
    def test_protected(self, rel):
        assert updater.is_protected(rel)

    @pytest.mark.parametrize("rel", ["main.py", "ui/index.html", "README.md", "tests/test_core.py",
                                     "デスクトップランチャーを起動.bat"])
    def test_not_protected(self, rel):
        assert not updater.is_protected(rel)

    def test_release_never_contains_user_data(self, tmp_path):
        z = make_zip({**RELEASE, "data/settings.json": "{}", "日報/a.md": "x"})
        src = updater.extract_release(z, tmp_path / "x")
        files = updater.release_files(src)
        assert "main.py" in files
        assert not [f for f in files if f.startswith(("data/", "日報/"))]


# ── ダウンロードしたものを確かめる ───────────────────────────────────────────
class TestExtract:
    def test_ok(self, tmp_path):
        src = updater.extract_release(make_zip(RELEASE), tmp_path / "x")
        assert (src / "main.py").read_text() == "print('new main')\n"

    def test_missing_main(self, tmp_path):
        files = dict(RELEASE); files.pop("main.py")
        with pytest.raises(updater.UpdateError, match="main.py"):
            updater.extract_release(make_zip(files), tmp_path / "x")

    def test_syntax_error(self, tmp_path):
        with pytest.raises(updater.UpdateError, match="書き間違い"):
            updater.extract_release(make_zip({**RELEASE, "main.py": "def (:\n"}), tmp_path / "x")

    def test_broken_zip(self, tmp_path):
        with pytest.raises(updater.UpdateError, match="壊れて"):
            updater.extract_release(b"not a zip", tmp_path / "x")

    def test_zip_slip(self, tmp_path):
        z = make_zip({**RELEASE, "../../evil.txt": "x"}, top="")
        with pytest.raises(updater.UpdateError):
            updater.extract_release(z, tmp_path / "x" / "y")
        assert not (tmp_path / "evil.txt").exists()


# ── 入れ替えと戻し ───────────────────────────────────────────────────────────
class TestApplyRestore:
    def test_apply_then_restore_keeps_user_data(self, app, tmp_path):
        before_data = user_data(app)
        before_prog = {k: (app / k).read_bytes() for k in ("main.py", "updater.py", "ui/index.html", "old_only.txt")}
        src = updater.extract_release(make_zip(RELEASE), tmp_path / "x")
        bdir = updater.apply_release(src, app, "abc123")
        assert (app / "main.py").read_text() == "print('new main')\n"
        assert (app / "ui/themes/xmas.html").exists()
        assert (app / "old_only.txt").exists()          # 一覧に無い古いファイルは最初は消さない
        assert user_data(app) == before_data
        assert bdir.parent.name == "更新の控え"
        st = json.loads((app / "data/update_state.json").read_text(encoding="utf-8"))
        assert st["sha"] == "abc123" and "main.py" in st["files"]

        updater.restore_backup(bdir, app)
        for k, v in before_prog.items():
            assert (app / k).read_bytes() == v
        assert not (app / "ui/themes/xmas.html").exists()
        assert not (app / "README.md").exists()
        assert not (app / "data/update_state.json").exists()
        assert user_data(app) == before_data

    def test_second_update_removes_files_dropped_upstream(self, app, tmp_path):
        updater.apply_release(updater.extract_release(make_zip(RELEASE), tmp_path / "a"), app, "s1", stamp="1")
        files = dict(RELEASE); files.pop("README.md")
        b2 = updater.apply_release(updater.extract_release(make_zip(files), tmp_path / "b"), app, "s2", stamp="2")
        assert not (app / "README.md").exists()
        updater.restore_backup(b2, app)
        assert (app / "README.md").read_text() == "new readme"
        st = json.loads((app / "data/update_state.json").read_text(encoding="utf-8"))
        assert st["sha"] == "s1"

    def test_prune_keeps_newest_three(self, app, tmp_path):
        src = updater.extract_release(make_zip(RELEASE), tmp_path / "a")
        for i in range(5):
            updater.apply_release(src, app, f"s{i}", stamp=f"2026-12-0{i + 1}_000000")
        updater.prune_backups(app)
        assert [b.name[:10] for b in updater.list_backups(app)] == ["2026-12-05", "2026-12-04", "2026-12-03"]


# ── 全体の流れ ───────────────────────────────────────────────────────────────
class TestRunUpdate:
    def test_success(self, app):
        before = user_data(app)
        kw, calls, _ = fakes(ready_ok=True)
        r = updater.run_update(app, pid=123, **kw)
        assert r["ok"] and r["about"] == "新しい機能を追加"
        assert (app / "main.py").read_text() == "print('new main')\n"
        assert user_data(app) == before
        assert calls["launch"] == 1
        assert len(updater.list_backups(app)) == 1
        assert not (app / "data/update_pending.json").exists()
        assert json.loads((app / "data/update_result.json").read_text(encoding="utf-8"))["ok"]

    def test_new_version_does_not_start_rolls_back(self, app):
        before = user_data(app)
        old_main = (app / "main.py").read_bytes()
        kw, calls, proc = fakes(ready_ok=False)
        r = updater.run_update(app, pid=123, **kw)
        assert not r["ok"] and "元の版に戻しました" in r["message"]
        assert (app / "main.py").read_bytes() == old_main
        assert not (app / "README.md").exists()
        assert user_data(app) == before
        assert proc.killed
        assert calls["launch"] == 2                     # 新しい版 → だめ → 元の版を開き直す
        assert updater.list_backups(app) == []

    def test_download_fails_changes_nothing(self, app):
        old_main = (app / "main.py").read_bytes()
        kw, calls, _ = fakes()
        kw["download"] = lambda sha: (_ for _ in ()).throw(OSError("network down"))
        r = updater.run_update(app, **kw)
        assert not r["ok"]
        assert (app / "main.py").read_bytes() == old_main
        assert calls["launch"] == 1                     # ランチャーは開き直す
        assert not (app / "更新の控え").exists() or updater.list_backups(app) == []

    def test_launcher_does_not_close_changes_nothing(self, app):
        old_main = (app / "main.py").read_bytes()
        kw, calls, _ = fakes()
        kw["closed"] = lambda pid: False
        r = updater.run_update(app, **kw)
        assert not r["ok"] and "何も変えていません" in r["message"]
        assert (app / "main.py").read_bytes() == old_main

    def test_timer_running_changes_nothing(self, app):
        old_main = (app / "main.py").read_bytes()
        kw, calls, _ = fakes()
        def closed(pid):
            raise updater.UpdateError(updater.TIMER_MESSAGE)
        kw["closed"] = closed
        r = updater.run_update(app, **kw)
        assert not r["ok"] and "作業タイマー" in r["message"]
        assert (app / "main.py").read_bytes() == old_main
        assert updater.list_backups(app) == []

    def test_requirements_change_runs_pip(self, app):
        kw, calls, _ = fakes(zip_bytes=make_zip({**RELEASE, "requirements.txt": "pywebview>=6\n"}))
        assert updater.run_update(app, **kw)["ok"]
        assert calls["pip"] == 1

    def test_pip_failure_rolls_back(self, app):
        old_main = (app / "main.py").read_bytes()
        kw, calls, _ = fakes(zip_bytes=make_zip({**RELEASE, "requirements.txt": "x\n"}))
        kw["pip"] = lambda d: (_ for _ in ()).throw(updater.UpdateError("pip だめ"))
        r = updater.run_update(app, **kw)
        assert not r["ok"]
        assert (app / "main.py").read_bytes() == old_main
        assert not (app / "requirements.txt").exists()

    def test_rollback_command(self, app):
        before = user_data(app)
        old_main = (app / "main.py").read_bytes()
        kw, _, _ = fakes()
        updater.run_update(app, **kw)
        launched = []
        r = updater.run_rollback(app, say=lambda m: None, launch=lambda d: launched.append(d),
                                 closed=lambda pid: True)
        assert r["ok"]
        assert (app / "main.py").read_bytes() == old_main
        assert user_data(app) == before
        assert launched
        r2 = updater.run_rollback(app, say=lambda m: None, launch=lambda d: None, closed=lambda pid: True)
        assert not r2["ok"] and "ありません" in r2["message"]


# ── 同時に 2 つ動かさない ─────────────────────────────────────────────────────
class TestLock:
    def test_second_update_waits_its_turn(self, app):
        assert updater.acquire_lock(app)                 # 1 つ目が動いている最中
        old_main = (app / "main.py").read_bytes()
        kw, calls, _ = fakes()
        r = updater.run_update(app, **kw)
        assert not r["ok"] and "ほかの更新" in r["message"]
        assert (app / "main.py").read_bytes() == old_main
        assert calls["launch"] == 0
        r2 = updater.run_rollback(app, say=lambda m: None, launch=lambda d: None, closed=lambda p: True)
        assert not r2["ok"] and "ほかの更新" in r2["message"]
        updater.release_lock(app)
        assert updater.run_update(app, **fakes()[0])["ok"]

    def test_lock_held_by_another_process(self, app):
        import subprocess as sp, sys, textwrap
        code = textwrap.dedent(f"""
            import sys, time; sys.path.insert(0, {str(Path(updater.__file__).parent)!r})
            import updater; from pathlib import Path
            assert updater.acquire_lock(Path({str(app)!r})); print("held", flush=True); time.sleep(30)
        """)
        from conftest import REAL_POPEN
        p = REAL_POPEN([sys.executable, "-c", code], stdout=sp.PIPE, text=True)
        try:
            assert p.stdout.readline().strip() == "held"
            assert not updater.acquire_lock(app)
        finally:
            p.kill(); p.wait()
        assert updater.acquire_lock(app)                 # 落ちた更新係のロックは OS が外す
        updater.release_lock(app)

    def test_leftover_lock_file_is_not_a_lock(self, app):
        (app / "data/update.lock").write_text("old", encoding="utf-8")
        assert updater.acquire_lock(app)
        updater.release_lock(app)

    def test_lock_released_after_failure(self, app):
        kw, _, _ = fakes(ready_ok=False)
        updater.run_update(app, **kw)
        assert updater.acquire_lock(app)
        updater.release_lock(app)


# ── 画面側（main.py） ─────────────────────────────────────────────────────────
class TestMainSide:
    def test_ui_ready_marks_pending(self, sandbox):
        p = sandbox.data / "update_pending.json"
        p.write_text(json.dumps({"token": "t1", "ok": False}), encoding="utf-8")
        sandbox.api().ui_ready({})
        assert json.loads(p.read_text(encoding="utf-8")) == {"token": "t1", "ok": True}

    def test_ui_init_error_is_not_ready(self, sandbox):
        p = sandbox.data / "update_pending.json"
        p.write_text(json.dumps({"token": "t1", "ok": False}), encoding="utf-8")
        sandbox.api().ui_ready({"error": "get_items failed"})
        st = json.loads(p.read_text(encoding="utf-8"))
        assert not st["ok"] and "get_items" in st["error"]
        assert updater.wait_ready("t1", sandbox.app, timeout=2) is False

    def test_updater_quit_refused_while_timer_runs(self, sandbox, monkeypatch):
        api = sandbox.api()
        quits = []
        monkeypatch.setattr(main, "_quit_app", lambda a, reason="": quits.append(reason))
        api._timer_on = True
        assert main._quit_for_updater(api) is False
        api._timer_on = False
        assert main._quit_for_updater(api) is True
        import time; time.sleep(0.2)
        assert quits == ["updater"]

    def test_ui_ready_without_pending_writes_nothing(self, sandbox):
        sandbox.api().ui_ready({})
        assert not (sandbox.data / "update_pending.json").exists()

    def test_check_update(self, sandbox, monkeypatch):
        (sandbox.data / "update_state.json").write_text(json.dumps({"sha": "old"}), encoding="utf-8")
        monkeypatch.setattr(updater, "fetch_latest", lambda timeout=10: {
            "sha": "new", "date": "2026-12-07T01:00:00Z", "message": "更新ボタンを追加\n\n本文"})
        r = J(sandbox.api().check_update())
        assert r["ok"] and r["available"] and r["latest_sha"] == "new"
        assert r["latest_about"] == "更新ボタンを追加" and r["latest_date"] == "2026-12-07"

    def test_check_update_latest(self, sandbox, monkeypatch):
        (sandbox.data / "update_state.json").write_text(json.dumps({"sha": "same"}), encoding="utf-8")
        monkeypatch.setattr(updater, "fetch_latest", lambda timeout=10: {"sha": "same", "date": "", "message": ""})
        assert J(sandbox.api().check_update())["available"] is False

    def test_check_update_offline(self, sandbox, monkeypatch):
        def boom(timeout=10):
            raise OSError("offline")
        monkeypatch.setattr(updater, "fetch_latest", boom)
        r = J(sandbox.api().check_update())
        assert not r["ok"] and "インターネット" in r["error"]

    @pytest.mark.parametrize("sha", [None, "", "abc", "--rollback", "0123abcd; del"])
    def test_start_update_needs_valid_sha(self, sandbox, sha):
        assert not J(sandbox.api().start_update(sha))["ok"]

    def test_start_rollback_without_backup(self, sandbox):
        assert "ありません" in J(sandbox.api().start_rollback())["error"]

    def test_update_result_shown_once(self, sandbox):
        (sandbox.data / "update_result.json").write_text(
            json.dumps({"ok": True, "message": "最新版に更新しました"}), encoding="utf-8")
        api = sandbox.api()
        assert J(api.get_update_result())["message"] == "最新版に更新しました"
        assert J(api.get_update_result()) == {}

    def test_update_info(self, sandbox):
        info = J(sandbox.api().get_update_info())
        assert info["sha"] is None and info["can_rollback"] is False
