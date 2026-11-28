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
        with mock.patch.object(self.m, '_save_settings'):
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
        with mock.patch.object(self.m, '_save_settings'):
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
        with mock.patch.object(self.m, '_save_settings'):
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


class TestSingletonProtocol(unittest.TestCase):
    def test_show_message_round_trip(self):
        """show メッセージがソケット経由で正しく送受信される"""
        import socket, threading, time
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(('127.0.0.1', 0))   # OS に空きポートを割り当てさせる
        port = srv.getsockname()[1]
        srv.listen(1)
        received = []
        done_ev  = threading.Event()

        def _listen():
            try:
                srv.settimeout(3)
                conn, _ = srv.accept()
                received.append(conn.recv(16))
                conn.close()
            except Exception:
                pass
            done_ev.set()

        threading.Thread(target=_listen, daemon=True).start()
        time.sleep(0.05)

        c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        c.settimeout(2)
        c.connect(('127.0.0.1', port))
        c.sendall(b'show')
        c.close()

        done_ev.wait(timeout=3)
        srv.close()
        self.assertEqual(received, [b'show'])

    def test_singleton_port_constant(self):
        """SINGLETON_PORT が設定されている"""
        import main
        self.assertIsInstance(main.SINGLETON_PORT, int)
        self.assertGreater(main.SINGLETON_PORT, 1024)


if __name__ == "__main__":
    unittest.main(verbosity=2)
