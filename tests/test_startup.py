# -*- coding: utf-8 -*-
"""起動まわりの回帰テスト（固まる不具合の再発防止）。

固まった原因: pywebview は起動時に js_api の公開属性をすべてたどる。v3.0〜v3.5 は
LauncherAPI.window（ウィンドウ）を公開で持っていたため、window.native（WinForms のフォーム）
→ AccessibilityObject → … と深さ 1000 近くまで別スレッドからたどり、画面のスレッドと
取り合いになって「応答なし」になっていた。
ここでは pywebview 本物の inject_pywebview を、画面を出さずに動かして確かめる。
"""
import json
import os
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

import main

webview = pytest.importorskip("webview")
import webview.util as wutil  # noqa: E402

_REAL_CREATE = webview.create_window

PUBLIC_METHODS = sorted(n for n in dir(main.LauncherAPI)
                        if not n.startswith("_") and callable(getattr(main.LauncherAPI, n)))


def exposed_functions(js_api, native=None, timeout=20):
    """pywebview が画面（JS）に見せる関数の一覧を、本物の処理で作らせて取り出す。"""
    w = webview.create_window("probe", html="<p>x</p>", js_api=js_api)
    try:
        if native is not None:
            w.native = native
        if hasattr(js_api, "_window"):
            js_api._window = w
        captured, done = [], threading.Event()
        def fake_run_js(code):
            captured.append(code)
            if len(captured) == 2:
                done.set()
        w.run_js = fake_run_js
        w.js_api_endpoint = None          # 本物では画面の部品が入れる値
        _, finish = wutil.load_js_files(w, "edgechromium")
        pre, post = finish.split("%(functions)s")
        t = time.perf_counter()
        wutil.inject_pywebview("edgechromium", w)
        assert done.wait(timeout), "pywebview の関数一覧づくりが終わらない"
        took = time.perf_counter() - t
        body = captured[1]
        funcs = json.loads(body[len(pre):len(body) - len(post)])
        return sorted(f["func"] for f in funcs), took
    finally:
        if w in webview.windows:
            webview.windows.remove(w)


def winforms_form():
    """本物の WinForms フォーム（表示しない＝画面には何も出ない）。"""
    clr = pytest.importorskip("clr")
    clr.AddReference("System.Windows.Forms")
    import System.Windows.Forms as WinForms
    return WinForms.Form()


class TestJsApiSurface:
    def test_only_methods_exposed_even_with_real_native_window(self, sandbox):
        api = sandbox.api()
        form = winforms_form()
        try:
            names, took = exposed_functions(api, native=form)
        finally:
            form.Dispose()
        assert names == PUBLIC_METHODS
        assert not any("." in n for n in names), names[:5]       # 入れ子（window.native…）なし
        assert took < 2.0

    def test_api_has_no_public_values(self, sandbox):
        api = sandbox.api()
        api._window = mock.Mock()
        bad = [n for n in dir(api) if not n.startswith("_") and not callable(getattr(api, n))]
        assert bad == []

    def test_detector_catches_old_public_window(self, sandbox):
        """念のため: 昔の形（公開の window）なら、このテストの仕組みで漏れを見つけられること"""
        class OldStyle:
            def __init__(self):
                self.window = None
            def hello(self):
                return 1
        old = OldStyle()
        form = winforms_form()
        try:
            w = webview.create_window("probe-old", html="<p>x</p>", js_api=old)
            old.window = w
            w.native = form
            captured, done = [], threading.Event()
            w.run_js = lambda c: (captured.append(c), len(captured) == 2 and done.set())
            w.js_api_endpoint = None
            wutil.inject_pywebview("edgechromium", w)
            finished = done.wait(20)
            # 昔の形では、ウィンドウの中身（window.native…）まで漏れるか、20 秒たっても終わらない
            assert (not finished) or ("window.native" in captured[1])
        finally:
            form.Dispose()
            if w in webview.windows:
                webview.windows.remove(w)


class TestStartupSequence:
    """main() の起動の流れ（webview は偽物。画面は出さない）"""

    def test_startup_fast_no_evaluate_js_and_stages_logged(self, sandbox, monkeypatch):
        for i in range(300):
            (sandbox.desk / f"ファイル{i:03}.xlsx").write_bytes(b"x")
        sandbox.settings.write_text(json.dumps({"custom_items": [
            {"label": f"web{i}", "path": f"https://w{i}.example/"} for i in range(40)]}),
            encoding="utf-8")

        created = {}

        def fake_create_window(**kw):
            w = _REAL_CREATE(**kw)
            w.evaluate_js = mock.Mock(name="evaluate_js")
            w.show = mock.Mock(); w.hide = mock.Mock(); w.destroy = mock.Mock()
            created["w"] = w
            return w

        def fake_start(**kw):
            w = created["w"]
            api = w._js_api
            t = time.perf_counter()
            w.events.shown.set()
            w.events.loaded.set()
            # 画面（JS）の initApp と同じ呼び出し
            json.loads(api.get_unfinished()); json.loads(api.get_recent_tasks())
            items = json.loads(api.get_items())
            json.loads(api.get_settings()); json.loads(api.get_timer_state())
            api.ui_ready({"count": len(items)})
            created["ui_seconds"] = time.perf_counter() - t
            created["count"] = len(items)
            time.sleep(0.2)

        class Exit(Exception):
            pass

        monkeypatch.setattr(webview, "create_window", fake_create_window)
        monkeypatch.setattr(webview, "start", fake_start)
        monkeypatch.setattr(main.os, "_exit", mock.Mock(side_effect=Exit))
        monkeypatch.setattr(main, "_run_tray", mock.Mock())
        monkeypatch.setattr(main, "_run_hotkey", mock.Mock())
        monkeypatch.setattr(main, "_repair_shortcuts", mock.Mock(return_value=[]))
        port = __import__("test_core").free_port()
        real_si = main.SingleInstance
        monkeypatch.setattr(main, "SingleInstance",
                            lambda on_show=None: real_si(port=port, on_show=on_show))
        t0 = time.perf_counter()
        with pytest.raises(Exit):
            main.main()
        total = time.perf_counter() - t0
        w = created["w"]
        w.evaluate_js.assert_not_called()            # 初期化は JS 側から。Python から起こさない
        assert created["count"] == 340
        assert created["ui_seconds"] < 3.0, created
        assert total < 5.0
        log = main.APP_LOG.read_text(encoding="utf-8")
        order = ["stage process start", "stage settings loaded", "started (primary)",
                 "stage webview start", "stage window shown", "stage page loaded", "stage ui ready",
                 "exited"]
        pos = [log.index(s) for s in order]
        assert pos == sorted(pos), log

    def test_closing_hides_instead_of_quitting(self, sandbox, monkeypatch):
        handlers = {}

        def fake_create_window(**kw):
            w = _REAL_CREATE(**kw)
            w.hide = mock.Mock()
            handlers["w"] = w
            return w

        def fake_start(**kw):
            w = handlers["w"]
            handlers["closing"] = [f() for f in w.events.closing._items]
            w._js_api._quitting = True
            handlers["closing_quit"] = [f() for f in w.events.closing._items]

        class Exit(Exception):
            pass
        monkeypatch.setattr(webview, "create_window", fake_create_window)
        monkeypatch.setattr(webview, "start", fake_start)
        monkeypatch.setattr(main.os, "_exit", mock.Mock(side_effect=Exit))
        monkeypatch.setattr(main, "_run_tray", mock.Mock())
        monkeypatch.setattr(main, "_run_hotkey", mock.Mock())
        port = __import__("test_core").free_port()
        real_si = main.SingleInstance
        monkeypatch.setattr(main, "SingleInstance",
                            lambda on_show=None: real_si(port=port, on_show=on_show))
        with pytest.raises(Exit):
            main.main()
        assert handlers["closing"] == [False]         # × → 閉じない（隠すだけ）
        handlers["w"].hide.assert_called_once()
        assert handlers["closing_quit"] == [True]     # 本当の終了のときは閉じる

    def test_window_opens_in_the_saved_theme(self, sandbox, monkeypatch):
        """選んだ着せ替えは、起動した瞬間から（ウィンドウの地の色も HTML も）その見た目で開く"""
        sandbox.settings.write_text(json.dumps({"theme": "edo"}), encoding="utf-8")
        seen, made = {}, []

        class Exit(Exception):
            pass

        def fake_create_window(**kw):
            seen.update(kw)
            raise Exit

        port = __import__("test_core").free_port()
        real_si = main.SingleInstance

        def single(on_show=None):
            # mutex_name もテスト用の名前で（持ち主のランチャーが動いていてもぶつからない）
            made.append(real_si(port=port, mutex_name=main.MUTEX_NAME, on_show=on_show))
            return made[-1]

        monkeypatch.setattr(webview, "create_window", fake_create_window)
        monkeypatch.setattr(main, "SingleInstance", single)
        try:
            with pytest.raises(Exit):
                main.main()
        finally:
            for inst in made:
                inst.close()
        assert seen["background_color"] == main.THEMES["edo"]
        assert '<html lang="ja" data-theme="edo">' in seen["html"]
        assert 'html[data-theme="edo"]' in seen["html"]

    def test_second_instance_exits_quickly(self, sandbox, monkeypatch):
        class Exit(Exception):
            pass
        monkeypatch.setattr(main.os, "_exit", mock.Mock(side_effect=Exit))
        inst = mock.Mock(); inst.acquire.return_value = "notified"
        monkeypatch.setattr(main, "SingleInstance", lambda on_show=None: inst)
        t = time.perf_counter()
        with pytest.raises(Exit):
            main.main()
        assert time.perf_counter() - t < 2.0
        assert "brought existing window forward" in main.APP_LOG.read_text(encoding="utf-8")


class TestRealDataStartup:
    """持ち主のパソコンだけ: 本物のデスクトップ（読むだけ）＋設定のコピーで起動の重さを測る"""

    def test_real_desktop_and_settings_copy_fast(self, sandbox, real_settings_copy, monkeypatch):
        if os.environ.get("LAUNCHER_REAL_DESKTOP") != "1":
            pytest.skip("LAUNCHER_REAL_DESKTOP=1 のときだけ")
        monkeypatch.setattr(main, "DESKTOP_PATHS", [(main.DESKTOP, ""), (main.DESKTOP2, "共有")])
        sandbox.settings.write_bytes(real_settings_copy.read_bytes())
        t = time.perf_counter()
        api = main.LauncherAPI()
        items = json.loads(api.get_items())
        t_items = time.perf_counter() - t
        icons = json.loads(api.get_icons([i["path"] for i in items]))
        t_all = time.perf_counter() - t
        print(f"\n[real] items={len(items)} get_items={t_items:.2f}s icons={len(icons)} all={t_all:.2f}s")
        assert len(items) > 0
        assert t_items < 2.0
        assert t_all < 8.0
