# -*- coding: utf-8 -*-
"""デスクトップランチャー 自動テスト（一時フォルダを使用・実データを変更しない）"""

import sys
import os
import csv
import datetime
import json
import tempfile
import shutil
from pathlib import Path
import unittest

# テスト用の一時フォルダを使うためにモジュールのパスをセット
sys.path.insert(0, str(Path(__file__).parent))

# --- テスト用ヘルパー（main.pyの関数を一時フォルダ向けにオーバーライド） ---
class LogTestHelper:
    def __init__(self, tmpdir):
        self.tmpdir = Path(tmpdir)
        self.logs_dir = self.tmpdir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)

    def today_csv(self):
        return self.logs_dir / f"{datetime.date.today()}.csv"

    def read_records(self):
        f = self.today_csv()
        if not f.exists():
            return []
        rows = []
        with open(f, encoding="utf-8-sig", newline="") as fp:
            for row in csv.DictReader(fp):
                rows.append(row)
        return rows

    def write_all(self, rows):
        f = self.today_csv()
        with open(f, "w", encoding="utf-8-sig", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=["開始","終了","分","タスク","メモ"])
            w.writeheader()
            w.writerows(rows)

    def append_start(self, task):
        f = self.today_csv()
        write_header = not f.exists()
        with open(f, "a", encoding="utf-8-sig", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=["開始","終了","分","タスク","メモ"])
            if write_header:
                w.writeheader()
            w.writerow({"開始": datetime.datetime.now().strftime("%H:%M:%S"),
                        "終了": "", "分": "", "タスク": task, "メモ": ""})

    def finish_record(self, task, start, end, memo=""):
        rows = self.read_records()
        for r in reversed(rows):
            if r.get("タスク") == task and r.get("終了","") == "":
                r["終了"] = end.strftime("%H:%M:%S")
                mins = int((end - start).total_seconds() / 60)
                r["分"] = str(mins)
                r["メモ"] = memo
                self.write_all(rows)
                return
        # フォールバック
        f = self.today_csv()
        write_header = not f.exists()
        with open(f, "a", encoding="utf-8-sig", newline="") as fp:
            w = csv.DictWriter(fp, fieldnames=["開始","終了","分","タスク","メモ"])
            if write_header:
                w.writeheader()
            mins = int((end - start).total_seconds() / 60)
            w.writerow({"開始": start.strftime("%H:%M:%S"),
                        "終了": end.strftime("%H:%M:%S"),
                        "分": str(mins), "タスク": task, "メモ": memo})

    def find_unfinished(self):
        for i, r in enumerate(self.read_records()):
            if r.get("終了","") == "":
                return i, r
        return None, None

    def close_unfinished(self, idx):
        rows = self.read_records()
        end = datetime.datetime.now()
        r = rows[idx]
        r["終了"] = end.strftime("%H:%M:%S")
        try:
            start = datetime.datetime.combine(datetime.date.today(),
                        datetime.time.fromisoformat(r["開始"]))
            r["分"] = str(int((end - start).total_seconds() / 60))
        except Exception:
            r["分"] = "0"
        self.write_all(rows)


class TestLogWriting(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.h = LogTestHelper(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_start_record_written_immediately(self):
        """append_startを呼んだ直後に開始行が存在する"""
        self.h.append_start("テスト作業A")
        rows = self.h.read_records()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["タスク"], "テスト作業A")
        self.assertEqual(rows[0]["終了"], "")  # まだ終了していない

    def test_finish_record_fills_end_and_minutes(self):
        """finish_recordで終了時刻と分が埋まる"""
        start = datetime.datetime.now() - datetime.timedelta(minutes=30)
        self.h.append_start("テスト作業B")
        end = datetime.datetime.now()
        self.h.finish_record("テスト作業B", start, end, "テストメモ")
        rows = self.h.read_records()
        self.assertNotEqual(rows[-1]["終了"], "")
        self.assertEqual(rows[-1]["メモ"], "テストメモ")
        mins = int(rows[-1]["分"])
        self.assertGreaterEqual(mins, 29)
        self.assertLessEqual(mins, 31)

    def test_csv_has_bom(self):
        """CSVファイルがUTF-8 BOMで始まる（Excelで開ける）"""
        self.h.append_start("BOMテスト")
        raw = self.h.today_csv().read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOMがない")

    def test_daily_total(self):
        """今日の合計分数が正しく計算できる"""
        base = datetime.datetime.now() - datetime.timedelta(hours=2)
        for i, name in enumerate(["タスク1", "タスク2", "タスク3"]):
            s = base + datetime.timedelta(minutes=i * 40)
            e = s + datetime.timedelta(minutes=30)
            self.h.append_start(name)
            self.h.finish_record(name, s, e)
        rows = self.h.read_records()
        total = sum(int(r.get("分",0) or 0) for r in rows)
        self.assertEqual(total, 90)

    def test_multiple_records_same_csv(self):
        """複数レコードが同じCSVに追記される"""
        for i in range(3):
            self.h.append_start(f"タスク{i}")
        rows = self.h.read_records()
        self.assertEqual(len(rows), 3)


class TestUnfinishedRecovery(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.h = LogTestHelper(self.tmpdir)

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_find_unfinished_detects_open_record(self):
        """終了が空の行をfind_unfinishedが検出する"""
        self.h.append_start("未完了タスク")
        idx, rec = self.h.find_unfinished()
        self.assertIsNotNone(idx)
        self.assertEqual(rec["タスク"], "未完了タスク")

    def test_find_unfinished_none_when_all_complete(self):
        """すべて完了しているときはNoneを返す"""
        s = datetime.datetime.now() - datetime.timedelta(minutes=10)
        e = datetime.datetime.now()
        self.h.append_start("完了タスク")
        self.h.finish_record("完了タスク", s, e)
        idx, rec = self.h.find_unfinished()
        self.assertIsNone(idx)

    def test_close_unfinished_fills_end(self):
        """close_unfinishedで終了時刻が埋まる"""
        self.h.append_start("クローズテスト")
        import time; time.sleep(1)
        idx, _ = self.h.find_unfinished()
        self.h.close_unfinished(idx)
        rows = self.h.read_records()
        self.assertNotEqual(rows[idx]["終了"], "")


class TestNippoFallback(unittest.TestCase):
    def test_fallback_summary_without_claude(self):
        """claudeがなくても要約テキストが生成できる"""
        from io import StringIO
        import contextlib

        # main.pyの_build_nippo_textと同等ロジックをここで再現
        records = [
            {"開始": "09:00:00", "終了": "10:30:00", "分": "90", "タスク": "企画書作成", "メモ": ""},
            {"開始": "10:30:00", "終了": "11:00:00", "分": "30", "タスク": "メール対応", "メモ": "重要"},
        ]
        today = "2026-11-28"
        lines = [f"# {today} 日報", ""]
        task_totals = {}
        for r in records:
            t = r.get("タスク","")
            task_totals[t] = task_totals.get(t, 0) + int(r.get("分", 0) or 0)
        lines.append("## タスク別合計")
        for t, m in sorted(task_totals.items(), key=lambda x: -x[1]):
            lines.append(f"- {t}: {m}分")
        summary = "\n".join(lines)
        self.assertIn("企画書作成: 90分", summary)
        self.assertIn("メール対応: 30分", summary)
        print("\n[NippoFallback] 生成されたサマリー:\n" + summary)


class TestHiddenFilter(unittest.TestCase):
    """hidden/system/~$ ファイルフィルタのテスト"""

    def _make_should_skip(self):
        """main.py の _should_skip ロジックをここで再実装（import不要）"""
        SKIP_NAMES = {"desktop.ini", "thumbs.db"}
        ATTR_HIDDEN = 0x2
        ATTR_SYSTEM = 0x4

        def should_skip(p: Path) -> bool:
            if p.name.lower() in SKIP_NAMES or p.name.startswith("~$"):
                return True
            # 属性チェック（Windowsのみ）
            try:
                a = p.stat().st_file_attributes
                if a & (ATTR_HIDDEN | ATTR_SYSTEM):
                    return True
            except AttributeError:
                pass  # Linux/Mac ではスキップ
            return False

        return should_skip

    def test_desktop_ini_skipped(self):
        """desktop.ini はスキップされる"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "desktop.ini"
            p.write_text("[.ShellClassInfo]")
            should_skip = self._make_should_skip()
            self.assertTrue(should_skip(p), "desktop.ini はスキップされるべき")

    def test_tilde_dollar_skipped(self):
        """~$ で始まるファイルはスキップされる"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "~$作業ファイル.docx"
            p.write_text("office lock")
            should_skip = self._make_should_skip()
            self.assertTrue(should_skip(p), "~$ ファイルはスキップされるべき")

    def test_thumbs_db_skipped(self):
        """thumbs.db はスキップされる"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "Thumbs.db"
            p.write_bytes(b"\x00\x01")
            should_skip = self._make_should_skip()
            self.assertTrue(should_skip(p), "Thumbs.db はスキップされるべき")

    def test_normal_file_not_skipped(self):
        """通常ファイルはスキップされない"""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "readme.txt"
            p.write_text("hello")
            should_skip = self._make_should_skip()
            self.assertFalse(should_skip(p), "通常ファイルはスキップされないべき")

    def test_clean_hidden_removes_items(self):
        """settings内の ~$ アイテムをclean_hiddenが除去する"""
        settings = {
            "custom_items": [
                {"label": "普通", "path": "C:\\normal.txt", "badge": ""},
                {"label": "Lock", "path": "C:\\~$work.docx",  "badge": ""},
            ],
            "pinned": ["C:\\normal.txt", "C:\\~$work.docx"],
            "recent_tasks": [],
        }
        SKIP_NAMES = {"desktop.ini", "thumbs.db"}
        def should_skip(p: Path) -> bool:
            return p.name.lower() in SKIP_NAMES or p.name.startswith("~$")

        settings["custom_items"] = [i for i in settings["custom_items"]
                                     if not should_skip(Path(i["path"]))]
        settings["pinned"] = [x for x in settings["pinned"]
                               if not should_skip(Path(x))]

        self.assertEqual(len(settings["custom_items"]), 1)
        self.assertEqual(settings["custom_items"][0]["label"], "普通")
        self.assertEqual(len(settings["pinned"]), 1)
        self.assertEqual(settings["pinned"][0], "C:\\normal.txt")


class TestPathCleaning(unittest.TestCase):
    """_clean_path と _migrate_settings_paths のテスト"""

    def setUp(self):
        import main as _m
        self.clean = _m._clean_path
        self.migrate = _m._migrate_settings_paths

    def test_double_quote_stripped(self):
        raw = '"C:\\Users\\hirom\\Desktop\\file.xlsx"'
        self.assertEqual(self.clean(raw), 'C:\\Users\\hirom\\Desktop\\file.xlsx')

    def test_single_quote_stripped(self):
        raw = "'C:\\Users\\hirom\\Desktop\\file.xlsx'"
        self.assertEqual(self.clean(raw), 'C:\\Users\\hirom\\Desktop\\file.xlsx')

    def test_whitespace_stripped(self):
        raw = '  C:\\Users\\hirom\\Desktop\\file.xlsx  '
        self.assertEqual(self.clean(raw), 'C:\\Users\\hirom\\Desktop\\file.xlsx')

    def test_no_quotes_unchanged(self):
        raw = 'C:\\Users\\hirom\\Desktop\\file.xlsx'
        self.assertEqual(self.clean(raw), raw)

    def test_url_unchanged(self):
        raw = 'https://example.com/page'
        self.assertEqual(self.clean(raw), raw)

    def test_migrate_fixes_quoted_paths(self):
        d = {
            "custom_items": [
                {"label": "Excel", "path": '"C:\\test\\file.xlsx"',
                 "ext": '.xlsx"', "source": "custom",
                 "badge": "", "is_dir": False, "custom_icon": False},
            ],
            "pinned": ['"C:\\test\\file.xlsx"'],
            "recent_tasks": [],
        }
        changed = self.migrate(d)
        self.assertTrue(changed)
        self.assertEqual(d["custom_items"][0]["path"], "C:\\test\\file.xlsx")
        self.assertEqual(d["custom_items"][0]["ext"], ".xlsx")
        self.assertEqual(d["pinned"][0], "C:\\test\\file.xlsx")

    def test_migrate_no_change_when_clean(self):
        d = {
            "custom_items": [
                {"label": "File", "path": "C:\\test\\file.xlsx",
                 "ext": ".xlsx", "source": "custom",
                 "badge": "", "is_dir": False, "custom_icon": False},
            ],
            "pinned": [],
            "recent_tasks": [],
        }
        changed = self.migrate(d)
        self.assertFalse(changed)


class TestItemDelete(unittest.TestCase):
    """remove_item のカスタム削除 / デスクトップ非表示テスト"""

    def setUp(self):
        import main as _m
        self.m = _m

    def _make_api(self, settings):
        api = self.m.LauncherAPI.__new__(self.m.LauncherAPI)
        api._settings = settings
        return api

    def test_custom_item_removed(self):
        settings = {
            "custom_items": [
                {"label": "A", "path": "C:\\a.txt", "source": "custom"},
                {"label": "B", "path": "C:\\b.txt", "source": "custom"},
            ],
            "pinned": [], "hidden_desktop": [],
        }
        import unittest.mock as mock
        with mock.patch.object(self.m, '_save_settings'), mock.patch.object(self.m, '_log'):
            api = self._make_api(settings)
            api.remove_item("C:\\a.txt")
        self.assertEqual(len(settings["custom_items"]), 1)
        self.assertEqual(settings["custom_items"][0]["path"], "C:\\b.txt")

    def test_desktop_item_added_to_hidden(self):
        settings = {
            "custom_items": [],
            "pinned": [], "hidden_desktop": [],
        }
        import unittest.mock as mock
        with mock.patch.object(self.m, '_save_settings'), mock.patch.object(self.m, '_log'):
            api = self._make_api(settings)
            api.remove_item("C:\\Users\\Public\\Desktop\\shortcut.lnk")
        self.assertIn("C:\\Users\\Public\\Desktop\\shortcut.lnk",
                      settings["hidden_desktop"])

    def test_desktop_item_not_duplicated_in_hidden(self):
        path = "C:\\Users\\Public\\Desktop\\shortcut.lnk"
        settings = {
            "custom_items": [],
            "pinned": [], "hidden_desktop": [path],
        }
        import unittest.mock as mock
        with mock.patch.object(self.m, '_save_settings'), mock.patch.object(self.m, '_log'):
            api = self._make_api(settings)
            api.remove_item(path)
        self.assertEqual(settings["hidden_desktop"].count(path), 1)


class TestDefaultHotkey(unittest.TestCase):
    def test_default_hotkey_not_ctrl_alt_space(self):
        """デフォルトホットキーは Claude デスクトップアプリと競合しない"""
        import main
        self.assertNotEqual(main.DEFAULT_HOTKEY, '<ctrl>+<alt>+<space>')

    def test_default_hotkey_value(self):
        import main
        self.assertEqual(main.DEFAULT_HOTKEY, '<ctrl>+<shift>+<space>')


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestSingleInstance(unittest.TestCase):
    """ミューテックス＋ポートによる多重起動防止（本物の設定・ポートは使わない）"""

    def setUp(self):
        import main, uuid
        self.m = main
        self.port = _free_port()
        self.mutex = "Local\\DesktopLauncher-test-" + uuid.uuid4().hex
        self.insts = []

    def tearDown(self):
        for i in self.insts:
            i.close()

    def _inst(self, on_show=None):
        i = self.m.SingleInstance(port=self.port, mutex_name=self.mutex,
                                  on_show=on_show, pid_file=None)
        self.insts.append(i)
        return i

    def test_first_is_primary(self):
        self.assertEqual(self._inst().acquire(), "primary")

    def test_second_start_brings_first_forward(self):
        """2回目の起動は既存ウィンドウを前に出すだけ（notified）"""
        import threading
        shown = threading.Event()
        self.assertEqual(self._inst(on_show=shown.set).acquire(), "primary")
        self.assertEqual(self._inst().acquire(), "notified")
        self.assertTrue(shown.wait(2))

    def test_hung_instance_is_stale(self):
        """ウィンドウ側が固まって応答しないときは stale と判定する"""
        import time
        self.assertEqual(self._inst(on_show=lambda: time.sleep(6)).acquire(), "primary")
        self.assertEqual(self._inst().acquire(), "stale")

    def test_foreign_port_holder_is_stale(self):
        """返事をしない古い版などがポートを持っているときも stale"""
        import socket
        srv = socket.socket()
        srv.bind(("127.0.0.1", self.port))
        srv.listen(1)
        try:
            self.assertEqual(self._inst().acquire(), "stale")
        finally:
            srv.close()

    def test_close_releases_everything(self):
        """終了処理のあとは次の起動が primary になれる"""
        a = self._inst()
        self.assertEqual(a.acquire(), "primary")
        a.close()
        self.assertEqual(self._inst().acquire(), "primary")

    def test_close_twice_is_safe(self):
        a = self._inst()
        a.acquire()
        a.close()
        a.close()

    def test_owner_pid_is_this_process(self):
        a = self._inst()
        a.acquire()
        self.assertEqual(a.find_owner_pid(), os.getpid())

    def test_never_kill_self_or_unknown(self):
        self.assertFalse(self.m._is_launcher_process(os.getpid()))
        self.assertFalse(self.m._is_launcher_process(None))

    def test_singleton_port_constant(self):
        self.assertIsInstance(self.m.SINGLETON_PORT, int)
        self.assertGreater(self.m.SINGLETON_PORT, 1024)


class TestQuit(unittest.TestCase):
    """終了で トレイ・ホットキー・ソケット・ウィンドウ がすべて止まる"""

    def setUp(self):
        import main
        import unittest.mock as mock
        self.m = main
        self.mock = mock
        api = main.LauncherAPI.__new__(main.LauncherAPI)
        api._quitting   = False
        api._quit_lock  = __import__("threading").Lock()
        api._timer_on   = False
        api._hotkey_obj = mock.Mock()
        api._tray_icon  = mock.Mock()
        api._singleton  = mock.Mock()
        api.window      = mock.Mock()
        self.api = api
        self.hot, self.tray, self.single, self.win = (
            api._hotkey_obj, api._tray_icon, api._singleton, api.window)

    def _quit(self):
        with self.mock.patch.object(self.m.threading, "Timer") as T,              self.mock.patch.object(self.m, "_log"):
            self.m._quit_app(self.api, "test")
        return T

    def test_quit_stops_everything(self):
        T = self._quit()
        self.hot.stop.assert_called_once()
        self.tray.stop.assert_called_once()
        self.single.close.assert_called_once()
        self.win.destroy.assert_called_once()
        self.assertTrue(self.api._quitting)
        T.return_value.start.assert_called_once()   # 最後の保険(os._exit)が仕掛けられる

    def test_quit_is_idempotent(self):
        self._quit()
        self._quit()
        self.win.destroy.assert_called_once()

    def test_quit_stops_running_timer(self):
        self.api._timer_on = True
        self.api.stop_timer = self.mock.Mock()
        self._quit()
        self.api.stop_timer.assert_called_once()

    def test_toggle_ignored_while_quitting(self):
        self.api._quitting = True
        self.api._win_visible = False
        self.m._toggle_window(self.api)
        self.win.show.assert_not_called()


class TestRemoveItemResult(unittest.TestCase):
    def setUp(self):
        import main
        import unittest.mock as mock
        self.m = main
        self.p = mock.patch.object(main, "_save_settings")
        self.p.start()
        self.l = mock.patch.object(main, "_log")
        self.l.start()

    def tearDown(self):
        self.p.stop()
        self.l.stop()

    def _api(self, settings):
        api = self.m.LauncherAPI.__new__(self.m.LauncherAPI)
        api._settings = settings
        return api

    def test_pinned_web_item_removed_and_unpinned(self):
        url = "https://example.com/app/"
        st = {"custom_items": [{"label": "W", "path": url, "source": "custom"}],
              "pinned": [url], "hidden_desktop": []}
        r = json.loads(self._api(st).remove_item(url))
        self.assertEqual(r, {"ok": True, "kind": "custom"})
        self.assertEqual(st["custom_items"], [])
        self.assertEqual(st["pinned"], [])

    def test_desktop_item_hidden_file_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "残すファイル.txt"
            f.write_text("x", encoding="utf-8")
            st = {"custom_items": [], "pinned": [str(f)], "hidden_desktop": []}
            r = json.loads(self._api(st).remove_item(str(f)))
            self.assertEqual(r["kind"], "hidden")
            self.assertIn(str(f), st["hidden_desktop"])
            self.assertEqual(st["pinned"], [])
            self.assertTrue(f.exists(), "デスクトップのファイルは消してはいけない")

    def test_save_error_reported(self):
        self.m._save_settings.side_effect = OSError("disk full")
        st = {"custom_items": [{"label": "A", "path": "C:\a.xlsx"}],
              "pinned": [], "hidden_desktop": []}
        r = json.loads(self._api(st).remove_item("C:\a.xlsx"))
        self.assertFalse(r["ok"])
        self.m._save_settings.side_effect = None


class TestOpenItem(unittest.TestCase):
    """開く処理。本物のファイル・ブラウザは絶対に開かない（すべてモック）"""

    def setUp(self):
        import main
        import unittest.mock as mock
        self.m = main
        self.sf = mock.patch.object(main.os, "startfile", create=True)
        self.startfile = self.sf.start()
        self.wb = mock.patch("webbrowser.open")
        self.web = self.wb.start()
        self.api = main.LauncherAPI.__new__(main.LauncherAPI)

    def tearDown(self):
        self.sf.stop()
        self.wb.stop()

    def test_root_like_paths_rejected(self):
        for bad in ["", "  ", "\\", "\\\\", "/", ".", "C:", "C:\\", None]:
            r = json.loads(self.api.open_item(bad))
            self.assertIn("error", r, repr(bad))
        self.startfile.assert_not_called()
        self.web.assert_not_called()

    def test_existing_file_opened_via_startfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "台帳.xlsx"
            f.write_bytes(b"x")
            r = json.loads(self.api.open_item(str(f)))
            self.assertEqual(r, {"ok": True})
            self.startfile.assert_called_once_with(str(f))

    def test_missing_file_reports_error(self):
        r = json.loads(self.api.open_item(r"C:\存在しない\x.xlsx"))
        self.assertIn("見つかりません", r["error"])
        self.startfile.assert_not_called()

    def test_url_goes_to_browser_mock(self):
        r = json.loads(self.api.open_item("https://example.com/"))
        self.assertEqual(r, {"ok": True})
        self.web.assert_called_once()

    def test_owner_excel_items_exist_and_would_open(self):
        """持ち主の設定にある Excel アイテムのパスが実在し、開く処理に渡る（モック）"""
        st = Path(__file__).parent / "data" / "settings.json"
        if not st.exists():
            self.skipTest("settings.json なし")
        d = json.loads(st.read_text(encoding="utf-8"))
        xl = [i["path"] for i in d.get("custom_items", [])
              if i.get("ext") in (".xlsx", ".xlsm", ".xls")]
        for p in xl:
            self.assertTrue(os.path.exists(p), p)
            self.assertEqual(json.loads(self.api.open_item(p)), {"ok": True})
        self.assertEqual(self.startfile.call_count, len(xl))



class TestAppPaths(unittest.TestCase):
    """アプリの場所はすべて main.py のフォルダから決まる"""

    def test_paths_follow_main_py(self):
        import main
        here = Path(main.__file__).resolve().parent
        self.assertEqual(main.APP_DIR, here)
        self.assertEqual(main.MAIN_PY, here / "main.py")
        for p in (main.DATA_DIR, main.LOGS_DIR, main.NIPPO_DIR, main.SETTINGS,
                  main.UI_HTML, main.ICO_PATH, main.PID_FILE, main.APP_LOG):
            self.assertTrue(Path(p).is_relative_to(here), p)

    def test_no_old_app_folder_in_code(self):
        src = (Path(__file__).parent / "main.py").read_text(encoding="utf-8")
        self.assertNotIn(r"Desktop\デスクトップランチャー", src)
        self.assertNotIn("Desktop/デスクトップランチャー", src)

    def test_lnk_args_use_given_folder(self):
        import main
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / "どこか" / "デスクトップランチャー"
            app.mkdir(parents=True)
            (app / "launcher.ico").write_bytes(b"x")
            _, args, work, ico = main._lnk_args(app)
            self.assertEqual(args, f'"{app / "main.py"}"')
            self.assertEqual(work, str(app))
            self.assertEqual(ico, f"{app / 'launcher.ico'},0")

    def test_bat_is_relative(self):
        bat = (Path(__file__).parent / "デスクトップランチャーを起動.bat").read_text(encoding="utf-8")
        self.assertIn("%~dp0", bat)
        self.assertNotIn("C:\\", bat)


class TestShortcutRepair(unittest.TestCase):
    """フォルダを移したあとのショートカット自動修復（一時フォルダ＋偽の読み書き）"""

    def setUp(self):
        import main
        self.m = main
        self._td = tempfile.TemporaryDirectory()
        root = Path(self._td.name)
        self.old_app = root / "旧" / "デスクトップランチャー"
        self.new_app = root / "新" / "★アプリ作成" / "デスクトップランチャー"
        self.new_app.mkdir(parents=True)
        (self.new_app / "main.py").write_text("", encoding="utf-8")
        (self.new_app / "launcher.ico").write_bytes(b"x")
        self.sm = root / "Programs"; self.su = self.sm / "Startup"
        self.tb = root / "TaskBar"
        for d in (self.sm, self.su, self.tb):
            d.mkdir(parents=True, exist_ok=True)
        self.pyw = sys.executable          # 実在する exe をターゲット代わりに使う
        self.store = {}                    # path -> info（偽のショートカット）
        self.writes = []

    def tearDown(self):
        self._td.cleanup()

    def _add(self, path, app_dir, desc="デスクトップランチャー", target=None):
        path.write_bytes(b"lnk")
        self.store[str(path)] = {
            "path": str(path), "target": target or self.pyw,
            "args": f'"{app_dir / "main.py"}"', "work": str(app_dir),
            "icon": f"{app_dir / 'launcher.ico'},0", "desc": desc}

    def _reader(self, paths):
        return [dict(self.store[str(p)]) for p in paths if str(p) in self.store]

    def _writer(self, lnk, target, args="", work="", icon=""):
        self.writes.append((str(lnk), target, args, work, icon))
        self.store[str(lnk)].update(target=target, args=args, work=work, icon=icon)
        return True

    def _repair(self):
        return self.m._repair_shortcuts(self.new_app, self.sm, self.su, self.tb,
                                        reader=self._reader, writer=self._writer)

    def test_old_shortcuts_are_repaired(self):
        self._add(self.sm / self.m.LNK_NAME, self.old_app)
        self._add(self.su / self.m.LNK_NAME, self.old_app)
        fixed = self._repair()
        self.assertEqual(len(fixed), 2)
        for info in self.store.values():
            self.assertEqual(info["args"], f'"{self.new_app / "main.py"}"')
            self.assertEqual(info["work"], str(self.new_app))
            self.assertEqual(info["icon"], f"{self.new_app / 'launcher.ico'},0")
            self.assertEqual(info["target"], self.pyw)   # 動く pyw はそのまま

    def test_correct_shortcuts_untouched(self):
        self._add(self.sm / self.m.LNK_NAME, self.new_app)
        self._add(self.su / self.m.LNK_NAME, self.new_app)
        self.assertEqual(self._repair(), [])
        self.assertEqual(self.writes, [])

    def test_missing_startup_not_created(self):
        self._add(self.sm / self.m.LNK_NAME, self.old_app)
        self._repair()
        self.assertFalse((self.su / self.m.LNK_NAME).exists())
        self.assertEqual([w[0] for w in self.writes], [str(self.sm / self.m.LNK_NAME)])

    def test_taskbar_pin_repaired_others_untouched(self):
        self._add(self.tb / "デスクトップランチャー.lnk", self.old_app)
        other = self.tb / "Google Chrome.lnk"
        other.write_bytes(b"lnk")
        self.store[str(other)] = {"path": str(other), "target": self.pyw,
                                  "args": "--x", "work": "C:/Chrome", "icon": "", "desc": ""}
        fixed = self._repair()
        self.assertEqual(fixed, [str(self.tb / "デスクトップランチャー.lnk")])
        self.assertEqual(self.store[str(other)]["args"], "--x")

    def test_renamed_taskbar_pin_found_by_description(self):
        self._add(self.tb / "ランチャー (2).lnk", self.old_app)
        self.assertEqual(len(self._repair()), 1)

    def test_broken_target_replaced(self):
        self._add(self.sm / self.m.LNK_NAME, self.new_app,
                  target=str(Path(self._td.name) / "nothing" / "pyw.exe"))
        self._repair()
        self.assertEqual(len(self.writes), 1)
        self.assertNotIn("nothing", self.writes[0][1])

    def test_case_and_quote_insensitive_match(self):
        self._add(self.sm / self.m.LNK_NAME, self.new_app)
        info = self.store[str(self.sm / self.m.LNK_NAME)]
        info["args"] = str(self.new_app / "main.py").upper()
        info["work"] = str(self.new_app).lower() + "\\"
        self.assertFalse(self.m._lnk_needs_repair(info, self.new_app))

    def test_real_lnk_roundtrip_in_temp(self):
        """本物の .lnk を一時フォルダだけに作って読み書き（画面には何も出ない）"""
        lnk = self.sm / self.m.LNK_NAME
        ok = self.m._create_lnk(lnk, self.pyw, f'"{self.old_app / "main.py"}"',
                                str(self.old_app), "")
        self.assertTrue(ok)
        fixed = self.m._repair_shortcuts(self.new_app, self.sm, self.su, self.tb)
        self.assertEqual(fixed, [str(lnk)])
        info = self.m._read_lnks([lnk])[0]
        self.assertEqual(info["args"], f'"{self.new_app / "main.py"}"')
        self.assertEqual(info["work"], str(self.new_app))
        self.assertFalse(self.m._lnk_needs_repair(info, self.new_app))


class _TempSettingsCase(unittest.TestCase):
    """一時フォルダのデスクトップ・設定ファイルを使う（本物の data\\settings.json には触らない）。"""
    FILES: tuple = ()
    DIRS: tuple = ()

    def setUp(self):
        import main
        import unittest.mock as mock
        self.m = main
        self.tmp = tempfile.mkdtemp()
        self.desk = Path(self.tmp) / "desk"
        self.desk.mkdir()
        for n in self.DIRS:
            (self.desk / n).mkdir()
        for n in self.FILES:
            (self.desk / n).write_text("x", encoding="utf-8")
        self.settings_file = Path(self.tmp) / "data" / "settings.json"
        self.patches = [
            mock.patch.object(main, "DESKTOP_PATHS", [(self.desk, "")]),
            mock.patch.object(main, "SETTINGS", self.settings_file),
            mock.patch.object(main, "DATA_DIR", self.settings_file.parent),
            mock.patch.object(main, "_log"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _p(self, name):
        return str(self.desk / name)

    def _api(self, settings=None):
        if settings is not None:
            self.m._save_settings(settings)
        api = self.m.LauncherAPI.__new__(self.m.LauncherAPI)
        api._settings = self.m._load_settings()
        return api

    def _paths(self, api):
        return [i["path"] for i in json.loads(api.get_items())]


class TestCardOrder(_TempSettingsCase):
    """カードの並び順（保存・読み込み・混ぜ方）"""
    FILES = ("a.txt", "b.txt", "c.txt")
    EMPTY = {"custom_items": [], "pinned": [], "hidden_desktop": []}

    def test_uses_temp_settings_only(self):
        real = Path(__file__).resolve().parent / "data" / "settings.json"
        self.assertNotEqual(self.m.SETTINGS, real)

    # 純粋な関数
    def test_apply_order_unknown_go_last_in_original_order(self):
        items = [{"path": p} for p in "abcde"]
        out = self.m._apply_order(items, ["d", "b"])
        self.assertEqual([i["path"] for i in out], ["d", "b", "a", "c", "e"])

    def test_apply_order_skips_missing(self):
        out = self.m._apply_order([{"path": "a"}, {"path": "b"}], ["gone", "b", "gone2", "a"])
        self.assertEqual([i["path"] for i in out], ["b", "a"])

    def test_apply_order_empty_keeps_today(self):
        items = [{"path": p} for p in "cab"]
        self.assertEqual(self.m._apply_order(items, []), items)

    def test_merge_order_keeps_unsent_old_entries(self):
        self.assertEqual(self.m._merge_order(["b", "a"], ["a", "x", "b", "y"]),
                         ["b", "a", "x", "y"])

    def test_clean_order_drops_junk_and_duplicates(self):
        self.assertEqual(self.m._clean_order(["a", 3, None, "", "a", "b"]), ["a", "b"])
        self.assertEqual(self.m._clean_order("abc"), [])

    # 保存と読み込み
    def test_old_settings_without_order_load_as_today(self):
        api = self._api(dict(self.EMPTY))
        self.assertEqual(api._settings["order"], [])
        self.assertEqual(self._paths(api), [self._p("a.txt"), self._p("b.txt"), self._p("c.txt")])

    def test_save_order_persists_after_restart(self):
        api = self._api(dict(self.EMPTY))
        want = [self._p("c.txt"), self._p("a.txt"), self._p("b.txt")]
        self.assertEqual(json.loads(api.save_order(want)), {"ok": True})
        self.assertEqual(self._paths(self._api()), want)          # 読み直し＝再起動
        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["order"], want)

    def test_new_desktop_item_goes_last(self):
        order = [self._p("c.txt"), self._p("b.txt"), self._p("a.txt")]
        api = self._api({**self.EMPTY, "order": order})
        (self.desk / "0new.txt").write_text("x", encoding="utf-8")   # 名前順なら先頭のもの
        self.assertEqual(self._paths(api), order + [self._p("0new.txt")])

    def test_new_custom_item_goes_last(self):
        api = self._api({**self.EMPTY, "order": [self._p("b.txt"), self._p("a.txt")]})
        api.add_custom_item("W", "https://example.com/")
        self.assertEqual(self._paths(api)[-1], "https://example.com/")

    def test_removed_desktop_item_skipped_then_back_in_place(self):
        order = [self._p("c.txt"), self._p("b.txt"), self._p("a.txt")]
        api = self._api({**self.EMPTY, "order": order})
        (self.desk / "b.txt").unlink()
        self.assertEqual(self._paths(api), [self._p("c.txt"), self._p("a.txt")])
        (self.desk / "b.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self._paths(api), order)

    def test_hidden_items_stay_hidden_and_order_kept(self):
        order = [self._p("c.txt"), self._p("b.txt"), self._p("a.txt")]
        api = self._api({**self.EMPTY, "order": order, "hidden_desktop": [self._p("b.txt")]})
        self.assertEqual(self._paths(api), [self._p("c.txt"), self._p("a.txt")])
        api.save_order([self._p("a.txt"), self._p("c.txt")])      # 見えている分だけ届く
        self.assertEqual(api._settings["order"],
                         [self._p("a.txt"), self._p("c.txt"), self._p("b.txt")])
        self.assertEqual(self._paths(api), [self._p("a.txt"), self._p("c.txt")])

    def test_system_files_still_skipped(self):
        (self.desk / "desktop.ini").write_text("x", encoding="utf-8")
        api = self._api({**self.EMPTY, "order": [self._p("desktop.ini"), self._p("a.txt")]})
        self.assertNotIn(self._p("desktop.ini"), self._paths(api))

    def test_quoted_paths_cleaned_in_order(self):
        url = "https://example.com/"
        api = self._api({"custom_items": [{"label": "W", "path": f'"{url}"', "source": "custom"}],
                         "pinned": [f'"{url}"'], "hidden_desktop": [],
                         "order": [f'"{url}"', self._p("a.txt")]})
        self.assertEqual(api._settings["order"], [url, self._p("a.txt")])
        self.assertEqual(self._paths(api)[:2], [url, self._p("a.txt")])

    def test_save_order_with_pin_change(self):
        api = self._api(dict(self.EMPTY))
        order = [self._p("b.txt"), self._p("a.txt"), self._p("c.txt")]
        api.save_order(order, self._p("b.txt"), True)
        self.assertEqual(api._settings["pinned"], [self._p("b.txt")])
        self.assertTrue(json.loads(api.get_items())[0]["pinned"])
        api.save_order(order, self._p("b.txt"), False)
        self.assertEqual(api._settings["pinned"], [])

    def test_save_order_bad_input(self):
        api = self._api(dict(self.EMPTY))
        self.assertFalse(json.loads(api.save_order("abc"))["ok"])
        self.assertEqual(api._settings["order"], [])

    def test_save_order_reports_save_error(self):
        import unittest.mock as mock
        api = self._api(dict(self.EMPTY))
        with mock.patch.object(self.m, "_save_settings", side_effect=OSError("disk full")):
            self.assertFalse(json.loads(api.save_order([self._p("a.txt")]))["ok"])

    def test_remove_item_drops_from_order(self):
        api = self._api({**self.EMPTY, "order": [self._p("b.txt"), self._p("a.txt")]})
        api.remove_item(self._p("b.txt"))
        self.assertEqual(api._settings["order"], [self._p("a.txt")])


class TestCardKind(_TempSettingsCase):
    """カードの種類（アプリ / Webページ / フォルダ / ファイル）"""
    FILES = ("表.xlsx", "アプリ.lnk")
    DIRS = ("フォルダ",)
    URL = "https://app.example/"

    def _custom(self, path=None, **extra):
        path = path or self.URL
        return {"custom_items": [{"label": "A", "path": path, "source": "custom", "ext": ""}],
                "pinned": [], "hidden_desktop": [], **extra}

    def _kinds(self, api):
        return {(i["path"] if i["path"].startswith("http") else Path(i["path"]).name):
                (i["kind"], i["kind_custom"]) for i in json.loads(api.get_items())}

    def test_auto_kind_same_as_before(self):
        ak = self.m._auto_kind
        self.assertEqual(ak({"is_dir": True, "path": "C:\\x"}), "dir")
        self.assertEqual(ak({"path": "https://a/", "ext": ""}), "web")
        self.assertEqual(ak({"path": "C:\\a.lnk", "ext": ".lnk"}), "app")
        self.assertEqual(ak({"path": "C:\\a.bat", "ext": ".bat"}), "app")
        self.assertEqual(ak({"path": "C:\\a.xlsx", "ext": ".xlsx"}), "file")

    def test_old_settings_keep_automatic_kinds(self):
        api = self._api(self._custom())
        self.assertEqual(api._settings["kinds"], {})
        k = self._kinds(api)
        self.assertEqual(k[self.URL], ("web", False), "勝手にアプリへ変えない")
        self.assertEqual(k["フォルダ"], ("dir", False))
        self.assertEqual(k["表.xlsx"], ("file", False))
        self.assertEqual(k["アプリ.lnk"], ("app", False))

    def test_set_kind_web_app_persists(self):
        api = self._api(self._custom())
        self.assertEqual(json.loads(api.set_kind(self.URL, "app")),
                         {"ok": True, "kind": "app", "custom": True})
        self.assertEqual(self._kinds(self._api())[self.URL], ("app", True))
        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["kinds"], {self.URL: "app"})

    def test_set_kind_back_to_auto(self):
        api = self._api(self._custom(kinds={self.URL: "app"}))
        self.assertFalse(json.loads(api.set_kind(self.URL, None))["custom"])
        self.assertEqual(self._kinds(api)[self.URL], ("web", False))
        self.assertEqual(api._settings["kinds"], {})

    def test_set_kind_rejects_unknown(self):
        api = self._api(self._custom())
        self.assertFalse(json.loads(api.set_kind("C:\\a", "game"))["ok"])
        self.assertFalse(json.loads(api.set_kind("", "app"))["ok"])
        self.assertEqual(api._settings["kinds"], {})

    def test_desktop_item_kind_can_change(self):
        api = self._api(self._custom())
        api.set_kind(self._p("表.xlsx"), "app")
        self.assertEqual(self._kinds(api)["表.xlsx"], ("app", True))

    def test_add_with_kind(self):
        api = self._api({"custom_items": [], "pinned": [], "hidden_desktop": []})
        api.add_custom_item("経費", "https://keihi.example/", True, "app")
        api.add_custom_item("ニュース", "https://news.example/", True, None)
        k = self._kinds(api)
        self.assertEqual(k["https://keihi.example/"], ("app", True))
        self.assertEqual(k["https://news.example/"], ("web", False))

    def test_bad_kinds_in_file_ignored(self):
        api = self._api(self._custom(kinds={"C:\\a": "game", "C:\\b": "app", "": "web"}))
        self.assertEqual(api._settings["kinds"], {"C:\\b": "app"})
        api2 = self._api(self._custom(kinds=["oops"]))
        self.assertEqual(api2._settings["kinds"], {})

    def test_quoted_path_migrates_kind(self):
        api = self._api(self._custom(path=f'"{self.URL}"', kinds={f'"{self.URL}"': "app"}))
        self.assertEqual(api._settings["kinds"], {self.URL: "app"})
        self.assertEqual(self._kinds(api)[self.URL], ("app", True))

    def test_remove_custom_item_drops_kind(self):
        api = self._api(self._custom(kinds={self.URL: "app"}))
        api.remove_item(self.URL)
        self.assertEqual(api._settings["kinds"], {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
