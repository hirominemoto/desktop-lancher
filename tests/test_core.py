# -*- coding: utf-8 -*-
"""デスクトップランチャー: 機能ごとの回帰テスト（Python 側）。

すべて一時フォルダ＋偽物（conftest.py）で動く。持ち主のファイル・画面には何もしない。
見出しの番号は features.md（機能一覧）の番号に対応する。
"""
import csv
import ctypes
import datetime
import json
import os
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from unittest import mock

import pytest

import main

REAL_DESKTOP_DEFAULT = Path(r"C:\Users\hirom\OneDrive\Desktop")


def J(s):
    return json.loads(s)


def make(p: Path, data=b"x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def set_hidden(p: Path, system=False):
    ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x2 | (0x4 if system else 0))


def paths(api):
    return [i["path"] for i in J(api.get_items())]


def by_path(api):
    return {i["path"]: i for i in J(api.get_items())}


# ══════════════════════════════════════════════════════════════════════════════
#  A. ランチャー
# ══════════════════════════════════════════════════════════════════════════════
class TestDesktopItems:
    """A1 デスクトップ（OneDrive＋共有）を一覧に出す・A2 隠し/システム/~$/desktop.ini を除く"""

    def test_default_desktops_are_onedrive_and_public_only(self):
        src = (Path(main.__file__)).read_text(encoding="utf-8")
        assert main.DESKTOP == REAL_DESKTOP_DEFAULT
        assert main.DESKTOP2 == Path(r"C:\Users\Public\Desktop")
        assert 'Path(r"C:\\Users\\hirom\\Desktop")' not in src   # 古いローカルのデスクトップは見ない

    def test_both_desktops_listed_with_shared_badge(self, sandbox):
        make(sandbox.desk / "台帳.xlsx"); (sandbox.desk / "資料").mkdir()
        make(sandbox.pub / "Zoom.lnk")
        items = by_path(sandbox.api())
        assert items[str(sandbox.desk / "台帳.xlsx")]["label"] == "台帳"
        assert items[str(sandbox.desk / "資料")]["is_dir"] is True
        assert items[str(sandbox.pub / "Zoom.lnk")]["badge"] == "共有"
        assert items[str(sandbox.pub / "Zoom.lnk")]["kind"] == "app"

    def test_folders_first_then_files(self, sandbox):
        make(sandbox.desk / "a.txt"); (sandbox.desk / "zz").mkdir()
        assert [Path(p).name for p in paths(sandbox.api())] == ["zz", "a.txt"]

    def test_same_name_on_both_desktops_once(self, sandbox):
        make(sandbox.desk / "同じ.lnk"); make(sandbox.pub / "同じ.lnk")
        assert len(paths(sandbox.api())) == 1

    @pytest.mark.parametrize("name", ["desktop.ini", "Thumbs.db", "~$台帳.xlsx"])
    def test_junk_files_skipped(self, sandbox, name):
        make(sandbox.desk / name); make(sandbox.desk / "普通.txt")
        assert [Path(p).name for p in paths(sandbox.api())] == ["普通.txt"]

    def test_hidden_and_system_attribute_skipped(self, sandbox):
        h = make(sandbox.desk / "隠し.txt"); set_hidden(h)
        s = make(sandbox.desk / "システム.txt"); set_hidden(s, system=True)
        make(sandbox.desk / "見える.txt")
        assert [Path(p).name for p in paths(sandbox.api())] == ["見える.txt"]

    def test_refresh_picks_up_new_desktop_items(self, sandbox):
        """A13 ↻ 更新: もう一度 get_items するとデスクトップの新しいものが出る"""
        api = sandbox.api()
        assert paths(api) == []
        make(sandbox.desk / "新しい.pdf")
        assert paths(api) == [str(sandbox.desk / "新しい.pdf")]

    def test_custom_folder_icon_flag(self, sandbox):
        """A14 持ち主が色を変えたフォルダ（desktop.ini に IconResource）"""
        f = sandbox.desk / "色つき"; f.mkdir()
        ini = make(f / "desktop.ini", "[.ShellClassInfo]\r\nIconResource=C:\\x.ico,0\r\n".encode("utf-16"))
        set_hidden(ini, system=True)
        assert by_path(sandbox.api())[str(f)]["custom_icon"] is True


class TestAddItem:
    """A3 アプリ・ファイル・フォルダ・URL を追加（引用符あり/なし・参照…）"""

    @pytest.mark.parametrize("q", ['"{}"', "'{}'", "“{}”", "＂{}＂", "  {}  ", "{}"])
    def test_paste_path_with_or_without_quotes(self, sandbox, tmp_path, q):
        f = make(tmp_path / "ほか" / "請求書.xlsx")
        api = sandbox.api()
        r = J(api.add_custom_item("", q.format(f)))
        assert r["ok"], r
        it = by_path(api)[str(f)]
        assert it["label"] == "請求書" and it["kind"] == "file" and it["ext"] == ".xlsx"

    def test_env_var_expanded(self, sandbox, tmp_path, monkeypatch):
        f = make(tmp_path / "e" / "a.txt")
        monkeypatch.setenv("LAUNCHER_T", str(tmp_path / "e"))
        assert J(sandbox.api().add_custom_item("", "%LAUNCHER_T%\\a.txt"))["ok"]

    def test_url_added_as_web_page(self, sandbox):
        api = sandbox.api()
        assert J(api.add_custom_item("", "https://example.com/app/"))["ok"]
        it = by_path(api)["https://example.com/app/"]
        assert it["label"] == "example.com" and it["kind"] == "web"

    def test_folder_added_is_folder(self, sandbox, tmp_path):
        """（直した不具合）追加したフォルダが『ファイル』になっていた"""
        d = tmp_path / "共有資料"; d.mkdir()
        api = sandbox.api()
        assert J(api.add_custom_item("資料", str(d)))["ok"]
        it = by_path(api)[str(d)]
        assert it["is_dir"] and it["kind"] == "dir" and it["label"] == "資料"

    def test_old_saved_folder_item_shown_as_folder(self, sandbox, tmp_path):
        d = tmp_path / "202701"; d.mkdir()
        sandbox.settings.write_text(json.dumps({"custom_items": [
            {"label": "202701", "path": str(d), "source": "custom", "badge": "",
             "is_dir": False, "ext": "", "custom_icon": False}]}), encoding="utf-8")
        assert by_path(sandbox.api())[str(d)]["kind"] == "dir"

    def test_missing_path_rejected(self, sandbox):
        r = J(sandbox.api().add_custom_item("", r"C:\存在しない\x.xlsx"))
        assert not r["ok"] and "見つかりません" in r["error"]

    def test_empty_rejected(self, sandbox):
        assert not J(sandbox.api().add_custom_item("", "  "))["ok"]

    def test_duplicate_rejected(self, sandbox):
        api = sandbox.api()
        assert J(api.add_custom_item("", "https://a.example/"))["ok"]
        assert not J(api.add_custom_item("", "https://a.example/"))["ok"]
        assert paths(api).count("https://a.example/") == 1

    def test_desktop_item_not_added_twice(self, sandbox):
        f = make(sandbox.desk / "台帳.xlsx")
        api = sandbox.api()
        assert not J(api.add_custom_item("", str(f)))["ok"]

    def test_old_duplicate_custom_of_desktop_shown_once(self, sandbox):
        f = make(sandbox.desk / "台帳.xlsx")
        sandbox.settings.write_text(json.dumps({"custom_items": [{"label": "x", "path": str(f)}]}),
                                    encoding="utf-8")
        assert paths(sandbox.api()) == [str(f)]

    def test_adding_hidden_desktop_item_restores_it(self, sandbox):
        f = make(sandbox.desk / "台帳.xlsx")
        api = sandbox.api()
        api.remove_item(str(f))
        assert paths(api) == []
        r = J(api.add_custom_item("", f'"{f}"'))
        assert r["ok"] and r["restored"]
        assert paths(api) == [str(f)]

    def test_add_with_kind(self, sandbox):
        api = sandbox.api()
        assert J(api.add_custom_item("経費", "https://keihi.example/", "app"))["ok"]
        it = by_path(api)["https://keihi.example/"]
        assert it["kind"] == "app" and it["kind_custom"]

    def test_browse_file_and_folder(self, sandbox):
        """参照…（ダイアログは偽物）"""
        api = sandbox.api()
        api._window = mock.Mock()
        api._window.create_file_dialog.return_value = [r"C:\x\a.xlsx"]
        assert J(api.browse_path()) == {"path": r"C:\x\a.xlsx"}
        api._window.create_file_dialog.return_value = None
        assert J(api.browse_folder()) == {"path": None}
        import webview
        kinds = [c.args[0] for c in api._window.create_file_dialog.call_args_list]
        assert kinds == [webview.FileDialog.OPEN, webview.FileDialog.FOLDER]
        api._window.create_file_dialog.side_effect = RuntimeError("x")
        assert J(api.browse_path())["error"] == "x"


class TestOpenItem:
    """A4 既定のアプリで開く（本物は開かない）"""

    def test_file_and_folder_open_with_startfile(self, sandbox):
        f = make(sandbox.desk / "台帳.xlsx"); d = sandbox.desk / "資料"; d.mkdir()
        api = sandbox.api()
        assert J(api.open_item(str(f))) == {"ok": True}
        assert J(api.open_item(str(d))) == {"ok": True}
        assert [c.args[0] for c in sandbox.startfile.call_args_list] == [str(f), str(d)]

    def test_url_opens_browser(self, sandbox):
        assert J(sandbox.api().open_item("https://example.com/")) == {"ok": True}
        sandbox.browser.assert_called_once_with("https://example.com/")
        sandbox.startfile.assert_not_called()

    def test_missing_reports_error(self, sandbox):
        assert "見つかりません" in J(sandbox.api().open_item(r"C:\無い\x.xlsx"))["error"]
        sandbox.startfile.assert_not_called()

    @pytest.mark.parametrize("bad", ["", "  ", "\\", "\\\\", "/", ".", "C:", "C:\\", None, 5])
    def test_root_like_paths_rejected(self, sandbox, bad):
        assert "error" in J(sandbox.api().open_item(bad))
        sandbox.startfile.assert_not_called()


class TestRemoveItem:
    """A5 ランチャーから外す（デスクトップのものは隠すだけ・消さない）"""

    def test_desktop_item_hidden_file_kept(self, sandbox):
        f = make(sandbox.desk / "大事.xlsx")
        api = sandbox.api()
        api.toggle_favorite(str(f))
        r = J(api.remove_item(str(f)))
        assert r == {"ok": True, "kind": "hidden"}
        assert f.exists()
        assert paths(api) == []
        s = J(sandbox.settings.read_text(encoding="utf-8"))
        assert s["hidden_desktop"] == [str(f)] and str(f) not in s["pinned"]

    def test_custom_item_removed_with_pin_order_kind(self, sandbox):
        api = sandbox.api()
        api.add_custom_item("", "https://x.example/", "app")
        api.toggle_favorite("https://x.example/")
        api.save_order(["https://x.example/"])
        assert J(api.remove_item("https://x.example/"))["kind"] == "custom"
        s = J(sandbox.settings.read_text(encoding="utf-8"))
        assert s["custom_items"] == [] and s["pinned"] == [] and s["order"] == [] and s["kinds"] == {}

    def test_hidden_list_and_unhide(self, sandbox):
        f = make(sandbox.desk / "a.txt")
        api = sandbox.api()
        api.remove_item(str(f)); api.remove_item(str(f))
        h = J(api.get_hidden_items())
        assert h == [{"path": str(f), "label": "a", "exists": True}]
        assert J(api.unhide_item(str(f)))["ok"]
        assert paths(api) == [str(f)] and J(api.get_hidden_items()) == []
        assert not J(api.unhide_item(str(f)))["ok"]

    def test_save_error_reported(self, sandbox):
        api = sandbox.api()
        with mock.patch.object(main, "_save_settings", side_effect=OSError("disk full")):
            r = J(api.remove_item("https://x/"))
        assert not r["ok"] and "disk full" in r["error"]


class TestRename:
    """A6 名前を変える（v1 にあり、v3 で無くなっていた）"""

    def test_rename_desktop_item_persists_file_untouched(self, sandbox):
        f = make(sandbox.desk / "keiri_2026_v3.xlsx")
        api = sandbox.api()
        r = J(api.rename_item(str(f), "  経理  "))
        assert r == {"ok": True, "label": "経理"}
        assert f.exists() and f.name == "keiri_2026_v3.xlsx"
        assert by_path(sandbox.api())[str(f)]["label"] == "経理"      # 再起動後も
        assert J(api.rename_item(str(f), ""))["label"] == "keiri_2026_v3"   # 空 → 元に戻す
        assert by_path(sandbox.api())[str(f)]["label"] == "keiri_2026_v3"

    def test_rename_custom_item(self, sandbox):
        api = sandbox.api()
        api.add_custom_item("", "https://x.example/")
        api.rename_item("https://x.example/", "経費アプリ")
        assert by_path(sandbox.api())["https://x.example/"]["label"] == "経費アプリ"
        assert "labels" in J(sandbox.settings.read_text(encoding="utf-8"))

    def test_rename_bad_input(self, sandbox):
        assert not J(sandbox.api().rename_item("", "x"))["ok"]


class TestOrderAndFavorites:
    """A7 並べ替え（ドラッグ・左へ/右へ/先頭へ/最後へ）・A8 お気に入り"""

    def _three(self, sandbox):
        for n in ("a.txt", "b.txt", "c.txt"):
            make(sandbox.desk / n)
        return [str(sandbox.desk / n) for n in ("a.txt", "b.txt", "c.txt")]

    def test_save_order_persists_after_restart(self, sandbox):
        a, b, c = self._three(sandbox)
        api = sandbox.api()
        assert J(api.save_order([c, a, b])) == {"ok": True}
        assert paths(sandbox.api()) == [c, a, b]

    def test_new_items_go_last_missing_skipped(self, sandbox):
        a, b, c = self._three(sandbox)
        api = sandbox.api()
        api.save_order([c, b, a])
        make(sandbox.desk / "0new.txt")
        Path(b).unlink()
        assert paths(api) == [c, a, str(sandbox.desk / "0new.txt")]
        make(Path(b))                                   # 戻ってきたら元の場所へ
        assert paths(api)[:3] == [c, b, a]

    def test_partial_order_keeps_unsent(self, sandbox):
        a, b, c = self._three(sandbox)
        api = sandbox.api()
        api.save_order([c, b, a])
        api.save_order([a, c])                         # 絞り込み中（b は隠れている）
        assert J(sandbox.settings.read_text(encoding="utf-8"))["order"] == [a, c, b]

    def test_drag_between_sections_changes_pin(self, sandbox):
        a, b, c = self._three(sandbox)
        api = sandbox.api()
        api.save_order([b, a, c], b, True)
        assert by_path(api)[b]["pinned"]
        api.save_order([a, b, c], b, False)
        assert not by_path(api)[b]["pinned"]

    def test_bad_order_input(self, sandbox):
        assert not J(sandbox.api().save_order("x"))["ok"]

    def test_toggle_favorite_persists(self, sandbox):
        a, *_ = self._three(sandbox)
        api = sandbox.api()
        assert J(api.toggle_favorite(a)) == {"ok": True, "pinned": True}
        assert by_path(sandbox.api())[a]["pinned"]
        assert J(api.toggle_favorite(a))["pinned"] is False

    def test_parallel_saves_do_not_corrupt(self, sandbox):
        """画面からの呼び出しは別々のスレッドで同時に来る。設定ファイルが壊れないこと"""
        api = sandbox.api()
        ps = [f"https://x{i}.example/" for i in range(40)]
        ts = [threading.Thread(target=api.toggle_favorite, args=(p,)) for p in ps]
        [t.start() for t in ts]; [t.join() for t in ts]
        assert sorted(J(sandbox.settings.read_text(encoding="utf-8"))["pinned"]) == sorted(ps)


class TestKinds:
    """A9 絞り込み（アプリ/フォルダ/ファイル/Webページ）と カードごとの種類・Web 印"""

    def test_auto_kind_rules(self):
        k = main._auto_kind
        assert k({"is_dir": True, "path": "x"}) == "dir"
        assert k({"path": "https://a"}) == "web"
        for e in (".exe", ".lnk", ".bat", ".cmd"):
            assert k({"path": "x" + e, "ext": e}) == "app"
        assert k({"path": "a.xlsx", "ext": ".xlsx"}) == "file"

    def test_set_kind_web_app_and_back(self, sandbox):
        api = sandbox.api()
        api.add_custom_item("", "https://keihi.example/")
        assert J(api.set_kind("https://keihi.example/", "app")) == {"ok": True, "kind": "app", "custom": True}
        assert by_path(sandbox.api())["https://keihi.example/"]["kind"] == "app"
        assert J(api.set_kind("https://keihi.example/", None))["custom"] is False
        assert by_path(api)["https://keihi.example/"]["kind"] == "web"

    def test_bad_kind_rejected(self, sandbox):
        api = sandbox.api()
        assert not J(api.set_kind("https://x/", "music"))["ok"]
        assert not J(api.set_kind("", "app"))["ok"]

    def test_garbage_kinds_in_file_ignored(self, sandbox):
        sandbox.settings.write_text(json.dumps({"kinds": {"a": "app", "b": "zzz", "": "app", "c": 1}}),
                                    encoding="utf-8")
        assert sandbox.api()._settings["kinds"] == {"a": "app"}


class TestIcons:
    """A10 本物のアイコン（読むだけ）"""

    def test_icons_for_files_none_for_urls(self, sandbox):
        f = make(sandbox.desk / "a.txt"); d = sandbox.desk / "f"; d.mkdir()
        r = J(sandbox.api().get_icons([str(f), str(d), "https://x/", 5, ""]))
        assert set(r) == {str(f), str(d)}
        import base64
        assert base64.b64decode(r[str(f)]["icon"])[:4] == b"\x89PNG"

    def test_single_icon_api(self, sandbox):
        assert J(sandbox.api().get_icon("https://x/")) == {"icon": None, "color": None}


# ══════════════════════════════════════════════════════════════════════════════
#  B. 設定ファイル・データの安全
# ══════════════════════════════════════════════════════════════════════════════
class TestSettingsData:
    def test_old_v34_settings_keep_everything(self, sandbox, tmp_path):
        d = tmp_path / "202701"; d.mkdir()
        f = make(sandbox.desk / "台帳.xlsx")
        old = {
            "custom_items": [
                {"label": "経費", "path": "https://keihi.example/", "source": "custom", "badge": "",
                 "is_dir": False, "ext": "", "custom_icon": False},
                {"label": "フォルダ", "path": f'"{d}"', "source": "custom", "badge": "",
                 "is_dir": False, "ext": "", "custom_icon": False}],
            "pinned": ["https://keihi.example/", f'"{d}"', str(f)],
            "recent_tasks": ["会議"], "startup": True, "hotkey": "<ctrl>+<shift>+<space>",
            "hidden_desktop": [str(sandbox.desk / "外した.xlsx")],
        }
        sandbox.settings.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        api = sandbox.api()
        s = api._settings
        assert [i["path"] for i in s["custom_items"]] == ["https://keihi.example/", str(d)]
        assert s["pinned"] == ["https://keihi.example/", str(d), str(f)]
        assert s["hidden_desktop"] == [str(sandbox.desk / "外した.xlsx")]
        assert s["recent_tasks"] == ["会議"] and s["startup"] is True
        assert s["order"] == [] and s["kinds"] == {} and s["labels"] == {}
        items = by_path(api)
        assert all(items[p]["pinned"] for p in s["pinned"])
        saved = J(sandbox.settings.read_text(encoding="utf-8"))   # 引用符の修正は保存される
        assert saved["pinned"][1] == str(d)

    def test_broken_settings_backed_up_not_overwritten(self, sandbox):
        sandbox.settings.write_text("{ 壊れている", encoding="utf-8")
        api = sandbox.api()
        backups = list(sandbox.data.glob("settings.broken-*.json"))
        assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == "{ 壊れている"
        assert api._settings["custom_items"] == []

    def test_bad_custom_item_entries_dropped_not_fatal(self, sandbox):
        sandbox.settings.write_text(json.dumps({"custom_items": [{"label": "x"}, "junk", None,
                                                                 {"path": "https://ok/"}],
                                                "pinned": "x"}), encoding="utf-8")
        s = sandbox.api()._settings
        assert [i["path"] for i in s["custom_items"]] == ["https://ok/"]
        assert s["custom_items"][0]["label"] == "ok" and s["pinned"] == []

    def test_save_is_atomic(self, sandbox):
        api = sandbox.api()
        api.toggle_favorite("https://x/")
        assert not list(sandbox.data.glob("*.tmp"))
        J(sandbox.settings.read_text(encoding="utf-8"))

    def test_real_settings_copy_loads_everything(self, sandbox, real_settings_copy):
        """持ち主の設定のコピーで: 追加アイテム・お気に入り・並び・種類・外したもの が残る"""
        orig = J(real_settings_copy.read_text(encoding="utf-8"))
        sandbox.settings.write_bytes(real_settings_copy.read_bytes())
        s = sandbox.api()._settings
        clean = lambda p: main._clean_path(p)
        assert [i["path"] for i in s["custom_items"]] == \
            [clean(i["path"]) for i in orig.get("custom_items", [])]
        assert [i["label"] for i in s["custom_items"]] == [i["label"] for i in orig.get("custom_items", [])]
        assert s["pinned"] == [clean(p) for p in orig.get("pinned", [])]
        assert s["hidden_desktop"] == orig.get("hidden_desktop", [])
        assert s["order"] == [clean(p) for p in orig.get("order", [])]
        assert s["kinds"] == {clean(p): k for p, k in (orig.get("kinds") or {}).items()}
        assert s["recent_tasks"] == orig.get("recent_tasks", [])
        assert s.get("hotkey", main.DEFAULT_HOTKEY) == orig.get("hotkey", main.DEFAULT_HOTKEY)
        assert s["startup"] == orig.get("startup", False)

    def test_gitignore_keeps_personal_data_out(self):
        gi = (Path(main.__file__).parent / ".gitignore").read_text(encoding="utf-8").splitlines()
        assert "data/" in gi and "日報/" in gi


# ══════════════════════════════════════════════════════════════════════════════
#  C. 最小化・トレイ・ホットキー・多重起動・終了・自動起動・ショートカット
# ══════════════════════════════════════════════════════════════════════════════
def ready_api(sandbox):
    api = sandbox.api()
    api._window = mock.Mock()
    api._shown.set()
    return api


class TestWindowToggle:
    def test_hotkey_toggle_hides_and_shows(self, sandbox):
        api = ready_api(sandbox)
        main._toggle_window(api)
        api._window.hide.assert_called_once()
        assert api._win_visible is False
        main._toggle_window(api)
        api._window.show.assert_called_once()
        assert api._win_visible is True

    def test_show_restores_minimized(self, sandbox):
        api = ready_api(sandbox)
        api._minimized = True
        main._show_window(api)
        api._window.restore.assert_called_once()

    def test_show_while_starting_does_not_wait(self, sandbox):
        """起動途中（画面がまだ出ていない）に 2 回目の起動が来ても待たない・触らない"""
        api = sandbox.api()
        api._window = mock.Mock()
        t = time.perf_counter()
        main._show_window(api); main._toggle_window(api)
        assert time.perf_counter() - t < 0.2
        api._window.show.assert_not_called(); api._window.hide.assert_not_called()

    def test_ignored_while_quitting(self, sandbox):
        api = ready_api(sandbox)
        api._quitting = True; api._win_visible = False
        main._toggle_window(api)
        api._window.show.assert_not_called()

    def test_tray_menu_left_click_toggles_and_quit(self, sandbox):
        api = ready_api(sandbox)
        menu = list(main._tray_menu(api).items)
        assert [m.text for m in menu] == ["表示/非表示", "終了"]
        assert menu[0].default is True              # 左クリック = 表示/非表示
        with mock.patch.object(main, "_toggle_window") as tog, mock.patch.object(main, "_quit_app") as q:
            menu[0](mock.Mock()); menu[1](mock.Mock())
        tog.assert_called_once_with(api)
        q.assert_called_once_with(api, "tray")

    def test_tray_image_builds(self):
        assert main._tray_image().size == (64, 64)


class TestHotkey:
    def test_default_hotkey(self):
        assert main.DEFAULT_HOTKEY == "<ctrl>+<shift>+<space>"

    def test_get_settings_shows_default(self, sandbox):
        assert J(sandbox.api().get_settings())["hotkey"] == "<ctrl>+<shift>+<space>"

    def test_save_valid_hotkey_restarts_listener(self, sandbox):
        api = sandbox.api()
        old = mock.Mock(); api._hotkey_obj = old
        with mock.patch.object(main, "_run_hotkey") as run:
            assert J(api.save_hotkey(" <ctrl>+<alt>+l ")) == {"ok": True}
            time.sleep(0.1)
        old.stop.assert_called_once()
        run.assert_called_once_with(api)
        assert J(sandbox.settings.read_text(encoding="utf-8"))["hotkey"] == "<ctrl>+<alt>+l"

    @pytest.mark.parametrize("bad", ["", "   ", "<ctrl>+<nokey>", "ctrl++"])
    def test_invalid_hotkey_rejected_with_message(self, sandbox, bad):
        r = J(sandbox.api().save_hotkey(bad))
        assert "error" in r
        assert not sandbox.settings.exists() or "hotkey" not in J(sandbox.settings.read_text(encoding="utf-8"))

    def test_registration_failure_is_shown(self, sandbox):
        api = sandbox.api()
        from pynput import keyboard
        with mock.patch.object(keyboard, "GlobalHotKeys", side_effect=ValueError("使用中")):
            main._run_hotkey(api)
        s = J(api.get_settings())
        assert s["hotkey_error"] == "使用中" and s["hotkey_active"] is None

    def test_registration_success_is_shown(self, sandbox):
        api = sandbox.api()
        from pynput import keyboard
        fake = mock.Mock()
        with mock.patch.object(keyboard, "GlobalHotKeys", return_value=fake) as G:
            main._run_hotkey(api)
        G.assert_called_once()
        fake.start.assert_called_once(); fake.join.assert_called_once()
        assert J(api.get_settings())["hotkey_active"] == main.DEFAULT_HOTKEY
        cb = list(G.call_args.args[0].values())[0]
        with mock.patch.object(main, "_toggle_window") as tog:
            cb()
        tog.assert_called_once_with(api)


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


class TestSingleInstance:
    @pytest.fixture
    def make_inst(self):
        port, mutex, made = free_port(), "Local\\DesktopLauncher-test-" + uuid.uuid4().hex, []
        def _m(on_show=None):
            i = main.SingleInstance(port=port, mutex_name=mutex, on_show=on_show, pid_file=None)
            made.append(i)
            return i
        yield _m
        for i in made:
            i.close()

    def test_first_is_primary(self, make_inst):
        assert make_inst().acquire() == "primary"

    def test_second_start_brings_first_forward(self, make_inst):
        shown = threading.Event()
        assert make_inst(on_show=shown.set).acquire() == "primary"
        assert make_inst().acquire() == "notified"
        assert shown.wait(2)

    def test_second_start_during_first_startup_is_quick_ok(self, make_inst, sandbox):
        """起動直後（画面がまだ出来ていない）に 2 回目が来ても『応答なし』にならない"""
        api = sandbox.api(); api._window = mock.Mock()        # まだ shown になっていない
        assert make_inst(on_show=lambda: main._show_window(api)).acquire() == "primary"
        t = time.perf_counter()
        assert make_inst().acquire() == "notified"
        assert time.perf_counter() - t < 1.5
        api._window.show.assert_not_called()

    def test_hung_instance_is_stale(self, make_inst):
        assert make_inst(on_show=lambda: time.sleep(6)).acquire() == "primary"
        assert make_inst().acquire() == "stale"

    def test_close_releases_everything(self, make_inst):
        a = make_inst(); assert a.acquire() == "primary"
        a.close(); a.close()
        assert make_inst().acquire() == "primary"

    def test_pid_file_written_and_removed(self, sandbox):
        i = main.SingleInstance(port=free_port(), mutex_name="Local\\DL-t-" + uuid.uuid4().hex)
        assert i.acquire() == "primary"
        assert main.PID_FILE.read_text(encoding="utf-8") == str(os.getpid())
        i.close()
        assert not main.PID_FILE.exists()

    def test_never_kill_self_or_unknown(self, sandbox):
        assert main._is_launcher_process(os.getpid()) is False
        assert main._is_launcher_process(None) is False
        sandbox.run.side_effect = None
        sandbox.run.return_value = mock.Mock(stdout="C:\\x\\notepad.exe", returncode=0)
        assert main._is_launcher_process(1234) is False

    def test_stale_other_program_not_killed(self, sandbox):
        inst = mock.Mock(); inst.find_owner_pid.return_value = 4321
        with mock.patch.object(main, "_is_launcher_process", return_value=False), \
             mock.patch.object(main, "_kill_process") as kill:
            assert main._handle_stale(inst) is False
        kill.assert_not_called()
        sandbox.msgbox.assert_called_once()

    def test_stale_launcher_killed_only_after_yes(self, sandbox):
        inst = mock.Mock(); inst.find_owner_pid.return_value = 4321
        inst.acquire.return_value = "primary"
        with mock.patch.object(main, "_is_launcher_process", return_value=True), \
             mock.patch.object(main, "_kill_process") as kill:
            sandbox.msgbox.return_value = 7                   # いいえ
            assert main._handle_stale(inst) is False
            kill.assert_not_called()
            sandbox.msgbox.return_value = 6                   # はい
            assert main._handle_stale(inst) is True
            kill.assert_called_once_with(4321)

    def test_shell_calls_have_timeouts(self, sandbox):
        sandbox.run.side_effect = None
        sandbox.run.return_value = mock.Mock(stdout="", returncode=0)
        main.SingleInstance(pid_file=None).find_owner_pid()
        main._process_cmdline(1); main._kill_process(1)
        main._create_lnk(sandbox.sm / "x.lnk", "a"); main._read_lnks([sandbox.sm / "x.lnk"])
        for c in sandbox.run.call_args_list:
            assert c.kwargs.get("timeout"), c
            assert c.kwargs.get("creationflags") == main._NO_WINDOW, c


class TestQuit:
    def _api(self, sandbox):
        api = ready_api(sandbox)
        api._hotkey_obj, api._tray_icon, api._singleton = mock.Mock(), mock.Mock(), mock.Mock()
        return api

    def test_quit_stops_everything_and_arms_watchdog(self, sandbox):
        api = self._api(sandbox)
        hot, tray, single = api._hotkey_obj, api._tray_icon, api._singleton
        with mock.patch.object(main.threading, "Timer") as T:
            main._quit_app(api, "test")
            main._quit_app(api, "again")
        hot.stop.assert_called_once(); tray.stop.assert_called_once()
        single.close.assert_called_once(); api._window.destroy.assert_called_once()
        T.return_value.start.assert_called_once()

    def test_quit_stops_running_timer_and_records_it(self, sandbox):
        api = self._api(sandbox)
        api.start_timer("会議")
        with mock.patch.object(main.threading, "Timer"):
            main._quit_app(api, "test")
        r = main.read_records()[0]
        assert r["終了"] and "自動停止" in r["メモ"]

    def test_quit_button_returns_at_once(self, sandbox):
        api = self._api(sandbox)
        with mock.patch.object(main, "_quit_app", side_effect=lambda *a: time.sleep(1)) as q:
            t = time.perf_counter()
            assert api.quit_app() == "ok"
            assert time.perf_counter() - t < 0.3
            time.sleep(0.1)
        q.assert_called_once_with(api, "ui")


class TestStartupAndShortcuts:
    def test_autostart_on_off(self, sandbox):
        api = sandbox.api()
        def fake_lnk(path, *a):
            Path(path).parent.mkdir(parents=True, exist_ok=True); Path(path).write_bytes(b"l"); return True
        with mock.patch.object(main, "_create_lnk", side_effect=fake_lnk) as cl:
            assert J(api.set_startup(True)) == {"ok": True, "startup": True}
        assert cl.call_args.args[0] == sandbox.su / main.LNK_NAME
        s = J(api.get_settings())
        assert s["startup"] and s["startup_exists"]
        assert J(api.set_startup(False)) == {"ok": True, "startup": False}
        assert not (sandbox.su / main.LNK_NAME).exists()

    def test_autostart_failure_reported(self, sandbox):
        with mock.patch.object(main, "_create_lnk", return_value=False):
            assert J(sandbox.api().set_startup(True))["ok"] is False

    def test_start_menu_shortcut_with_icon(self, sandbox):
        make(main.ICO_PATH)
        with mock.patch.object(main, "_create_lnk", return_value=True) as cl:
            assert J(sandbox.api().create_start_menu_shortcut()) == {"ok": True}
        path, target, args, work, ico = cl.call_args.args
        assert path == sandbox.sm / main.LNK_NAME
        assert args == f'"{sandbox.app / "main.py"}"' and work == str(sandbox.app)
        assert ico == f"{sandbox.app / 'launcher.ico'},0"

    def test_paths_follow_main_py(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("main_fresh", main.__file__)
        src = Path(main.__file__).read_text(encoding="utf-8")
        assert "APP_DIR        = Path(__file__).resolve().parent" in src
        assert r"Desktop\デスクトップランチャー" not in src

    def test_bat_is_relative(self):
        bat = (Path(main.__file__).parent / "デスクトップランチャーを起動.bat").read_text(encoding="utf-8")
        assert "%~dp0" in bat and "C:\\" not in bat


class TestShortcutRepair:
    """フォルダを移したあとのショートカット自動修復（偽の読み書き）"""

    @pytest.fixture
    def env(self, tmp_path):
        class E: pass
        e = E()
        e.old = tmp_path / "旧" / "デスクトップランチャー"
        e.new = tmp_path / "新" / "★アプリ作成" / "デスクトップランチャー"
        e.new.mkdir(parents=True); make(e.new / "main.py"); make(e.new / "launcher.ico")
        e.sm = tmp_path / "P"; e.su = e.sm / "Startup"; e.tb = tmp_path / "TB"
        for d in (e.sm, e.su, e.tb):
            d.mkdir(parents=True, exist_ok=True)
        e.pyw = os.sys.executable
        e.store, e.writes = {}, []
        def add(path, app, desc="デスクトップランチャー", target=None):
            make(path, b"lnk")
            e.store[str(path)] = {"path": str(path), "target": target or e.pyw,
                                  "args": f'"{app / "main.py"}"', "work": str(app),
                                  "icon": f"{app / 'launcher.ico'},0", "desc": desc}
        def reader(ps):
            return [dict(e.store[str(p)]) for p in ps if str(p) in e.store]
        def writer(lnk, target, args="", work="", icon=""):
            e.writes.append(str(lnk)); e.store[str(lnk)].update(target=target, args=args, work=work, icon=icon)
            return True
        e.add = add
        e.repair = lambda: main._repair_shortcuts(e.new, e.sm, e.su, e.tb, reader=reader, writer=writer)
        return e

    def test_old_shortcuts_repaired(self, env):
        env.add(env.sm / main.LNK_NAME, env.old); env.add(env.su / main.LNK_NAME, env.old)
        assert len(env.repair()) == 2
        for info in env.store.values():
            assert info["args"] == f'"{env.new / "main.py"}"' and info["work"] == str(env.new)

    def test_correct_untouched_and_startup_not_created(self, env):
        env.add(env.sm / main.LNK_NAME, env.new)
        assert env.repair() == [] and env.writes == []
        assert not (env.su / main.LNK_NAME).exists()

    def test_taskbar_pin_found_by_description_others_untouched(self, env):
        env.add(env.tb / "ランチャー (2).lnk", env.old)
        make(env.tb / "Chrome.lnk")
        env.store[str(env.tb / "Chrome.lnk")] = {"path": str(env.tb / "Chrome.lnk"), "target": env.pyw,
                                                  "args": "--x", "work": "C:/C", "icon": "", "desc": ""}
        assert env.repair() == [str(env.tb / "ランチャー (2).lnk")]
        assert env.store[str(env.tb / "Chrome.lnk")]["args"] == "--x"

    def test_broken_target_replaced(self, env, tmp_path):
        env.add(env.sm / main.LNK_NAME, env.new, target=str(tmp_path / "nothing" / "pyw.exe"))
        env.repair()
        assert len(env.writes) == 1 and "nothing" not in env.store[env.writes[0]]["target"]

    def test_real_lnk_roundtrip_in_temp(self, env, monkeypatch):
        """本物の .lnk を一時フォルダだけに作って読み書き（PowerShell は窓なし・時間切れあり）"""
        from conftest import REAL_RUN, REAL_POPEN
        monkeypatch.setattr(subprocess, "run", REAL_RUN)
        monkeypatch.setattr(subprocess, "Popen", REAL_POPEN)
        lnk = env.sm / main.LNK_NAME
        assert main._create_lnk(lnk, env.pyw, f'"{env.old / "main.py"}"', str(env.old), "")
        assert main._repair_shortcuts(env.new, env.sm, env.su, env.tb) == [str(lnk)]
        info = main._read_lnks([lnk])[0]
        assert not main._lnk_needs_repair(info, env.new)


# ══════════════════════════════════════════════════════════════════════════════
#  D. 作業タイマー
# ══════════════════════════════════════════════════════════════════════════════
def csv_rows():
    with open(main.today_csv(), encoding="utf-8-sig", newline="") as fp:
        return list(csv.DictReader(fp))


class TestTimer:
    def test_start_writes_row_immediately_with_bom(self, sandbox):
        api = sandbox.api()
        r = J(api.start_timer("  企画書  "))
        assert r["started"] and r["task"] == "企画書"
        raw = main.today_csv().read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        assert main.today_csv().name == f"{datetime.date.today()}.csv"
        row = csv_rows()[0]
        assert row["タスク"] == "企画書" and row["開始"] and row["終了"] == ""

    def test_empty_task_named_sagyou(self, sandbox):
        assert J(sandbox.api().start_timer(""))["task"] == "作業"

    def test_one_at_a_time(self, sandbox):
        api = sandbox.api()
        api.start_timer("A")
        assert "error" in J(api.start_timer("B"))
        assert len(csv_rows()) == 1
        assert "error" in J(sandbox.api().stop_timer())          # 別の起動（止まっている）

    def test_stop_fills_end_minutes_memo(self, sandbox):
        api = sandbox.api()
        api.start_timer("A")
        api._timer_start -= datetime.timedelta(minutes=25)       # 25 分前に始めたことにする
        rows = main.read_records(); rows[0]["開始"] = api._timer_start.strftime("%H:%M:%S")
        main._write_all(rows)
        r = J(api.stop_timer(" メモです "))
        assert r["stopped"] and r["elapsed"] >= 25 * 60 and r["total"] == 25
        row = csv_rows()[0]
        assert row["分"] == "25" and row["メモ"] == "メモです" and row["終了"]

    def test_live_elapsed_and_total(self, sandbox):
        api = sandbox.api()
        api.start_timer("A")
        api._timer_start -= datetime.timedelta(seconds=90)
        s = J(api.get_timer_state())
        assert s["running"] and s["task"] == "A" and 89 <= s["elapsed"] <= 92

    def test_recent_tasks_suggestions(self, sandbox):
        api = sandbox.api()
        for t in ["A", "B", "A"] + [f"t{i}" for i in range(25)]:
            r = J(api.start_timer(t)); api.stop_timer()
        rec = J(sandbox.api().get_recent_tasks())
        assert len(rec) == 20 and rec[0] == "t24" and len(set(rec)) == 20
        assert r["recent"][0] == "t24"

    def test_task_totals_for_bars(self, sandbox):
        main._write_all([
            {"開始": "09:00:00", "終了": "10:00:00", "分": "60", "タスク": "A", "メモ": ""},
            {"開始": "10:00:00", "終了": "10:30:00", "分": "30", "タスク": "B", "メモ": ""},
            {"開始": "11:00:00", "終了": "11:45:00", "分": "45", "タスク": "A", "メモ": ""}])
        d = J(sandbox.api().get_today_records())
        assert d["totals"] == [["A", 105], ["B", 30]] and d["total"] == 135
        assert [r["idx"] for r in d["records"]] == [0, 1, 2]


class TestRecordsEdit:
    """D 記録ボタン: タスク名・メモを直す／記録を消す（v1 にあり、v3 で無くなっていた）"""

    def _rows(self):
        main._write_all([
            {"開始": "09:00:00", "終了": "10:00:00", "分": "60", "タスク": "A", "メモ": ""},
            {"開始": "10:00:00", "終了": "10:30:00", "分": "30", "タスク": "B", "メモ": "x"}])

    def test_update_task_and_memo(self, sandbox):
        self._rows()
        assert J(sandbox.api().update_record(1, "10:00:00", "B", " B2 ", " メモ ")) == {"ok": True}
        r = main.read_records()[1]
        assert r["タスク"] == "B2" and r["メモ"] == "メモ" and r["分"] == "30"

    def test_update_checks_same_row(self, sandbox):
        self._rows()
        api = sandbox.api()
        assert not J(api.update_record(1, "09:00:00", "B", "x", ""))["ok"]
        assert not J(api.update_record(7, "10:00:00", "B", "x", ""))["ok"]
        assert not J(api.update_record(1, "10:00:00", "B", "  ", ""))["ok"]

    def test_delete(self, sandbox):
        self._rows()
        assert J(sandbox.api().delete_record(0, "09:00:00", "A")) == {"ok": True}
        assert [r["タスク"] for r in main.read_records()] == ["B"]

    def test_running_row_rename_then_stop(self, sandbox):
        api = sandbox.api()
        api.start_timer("仮")
        st = api._timer_start.strftime("%H:%M:%S")
        d = J(api.get_today_records())
        assert d["records"][0]["running"] is True
        assert J(api.update_record(0, st, "仮", "本番", "メモ"))["ok"]
        assert not J(api.delete_record(0, st, "本番"))["ok"]     # 計測中は消せない
        api.stop_timer("")
        rows = main.read_records()
        assert len(rows) == 1 and rows[0]["タスク"] == "本番" and rows[0]["終了"] and rows[0]["メモ"] == "メモ"


class TestUnfinished:
    """D 前回の未完了記録を次の起動で直す（今の時刻で終了／そのまま／消す）"""

    def _open_row(self):
        main._write_all([
            {"開始": "09:00:00", "終了": "09:30:00", "分": "30", "タスク": "A", "メモ": ""},
            {"開始": "10:00:00", "終了": "", "分": "", "タスク": "落ちた", "メモ": ""}])

    def test_found_on_next_start(self, sandbox):
        self._open_row()
        r = J(sandbox.api().get_unfinished())
        assert r["found"] and r["record"]["タスク"] == "落ちた"

    def test_close(self, sandbox):
        self._open_row()
        api = sandbox.api()
        assert J(api.handle_unfinished("close"))["ok"]
        r = main.read_records()[1]
        assert r["終了"] and r["分"] != ""
        assert J(sandbox.api().get_unfinished())["found"] is False

    def test_keep(self, sandbox):
        self._open_row()
        api = sandbox.api()
        api.handle_unfinished("keep")
        assert main.read_records()[1]["終了"] == ""
        assert J(api.get_unfinished())["found"] is False          # この起動ではもう聞かない

    def test_delete(self, sandbox):
        self._open_row()
        sandbox.api().handle_unfinished("delete")
        assert [r["タスク"] for r in main.read_records()] == ["A"]

    def test_changed_file_not_touched(self, sandbox):
        self._open_row()
        api = sandbox.api()
        main._write_all(main.read_records()[:1])
        assert not J(api.handle_unfinished("delete"))["ok"]
        assert len(main.read_records()) == 1

    def test_none(self, sandbox):
        assert J(sandbox.api().get_unfinished()) == {"found": False}


# ══════════════════════════════════════════════════════════════════════════════
#  E. 日報
# ══════════════════════════════════════════════════════════════════════════════
def wait_nippo(api, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        st = J(api.get_nippo_status())
        if st["state"] != "running":
            return st
        time.sleep(0.05)
    raise AssertionError("日報が終わらない")


@pytest.fixture
def claude(sandbox, tmp_path, monkeypatch):
    exe = make(tmp_path / "bin" / "claude.exe")
    monkeypatch.setattr(main, "CLAUDE", exe)
    sandbox.run.side_effect = None
    sandbox.run.return_value = mock.Mock(returncode=0, stdout="今日は企画書を進めました。\n", stderr="")
    main._write_all([{"開始": "09:00:00", "終了": "10:30:00", "分": "90", "タスク": "企画書", "メモ": "ドラフト"}])
    return exe


class TestNippo:
    def test_claude_path(self):
        assert 'CLAUDE         = Path(r"C:\\Users\\hirom\\.local\\bin\\claude.exe")' in \
            Path(main.__file__).read_text(encoding="utf-8")

    def test_runs_in_background_saves_and_opens(self, sandbox, claude):
        api = sandbox.api()
        slow = sandbox.run.return_value
        sandbox.run.side_effect = lambda *a, **k: (time.sleep(0.5), slow)[1]
        t = time.perf_counter()
        assert J(api.start_nippo()) == {"ok": True, "running": True}
        assert time.perf_counter() - t < 0.3                 # 押した直後に戻る（作成中…）
        assert J(api.get_nippo_status())["state"] == "running"
        assert J(api.start_nippo())["running"]               # 2 回押しても 2 つ動かない
        st = wait_nippo(api)
        out = sandbox.nippo / f"{datetime.date.today()}_日報.md"
        assert st["state"] == "done" and st["file"] == str(out) and not st["fallback"]
        text = out.read_text(encoding="utf-8")
        assert "今日は企画書を進めました。" in text and "企画書: 90分" in text
        assert sandbox.run.call_count == 1
        args, kw = sandbox.run.call_args
        assert args[0][0] == str(claude) and args[0][1] == "-p" and "企画書" in args[0][2]
        assert kw["timeout"] == 120 and kw["creationflags"] == main._NO_WINDOW
        sandbox.startfile.assert_called_once_with(str(out))
        assert J(api.get_nippo_status())["state"] == "idle"

    def test_existing_file_asks_before_overwrite(self, sandbox, claude):
        out = make(sandbox.nippo / f"{datetime.date.today()}_日報.md", "前の日報".encode())
        api = sandbox.api()
        r = J(api.start_nippo())
        assert r["exists"] and r["name"] == out.name and not r["ok"]
        assert out.read_text(encoding="utf-8") == "前の日報"
        sandbox.run.assert_not_called()
        assert J(api.start_nippo(True))["ok"]
        wait_nippo(api)
        assert "今日は企画書" in out.read_text(encoding="utf-8")

    @pytest.mark.parametrize("how", ["missing", "fail", "timeout", "empty"])
    def test_fallback_summary_when_claude_fails(self, sandbox, claude, how, monkeypatch):
        if how == "missing":
            monkeypatch.setattr(main, "CLAUDE", Path(r"C:\無い\claude.exe"))
        elif how == "fail":
            sandbox.run.return_value = mock.Mock(returncode=1, stdout="", stderr="login required")
        elif how == "timeout":
            sandbox.run.side_effect = subprocess.TimeoutExpired("claude", 120)
        else:
            sandbox.run.return_value = mock.Mock(returncode=0, stdout="  ", stderr="")
        api = sandbox.api()
        api.start_nippo()
        st = wait_nippo(api)
        assert st["state"] == "done" and st["fallback"]
        text = Path(st["file"]).read_text(encoding="utf-8")
        assert "企画書: 90分" in text and "生成失敗" in text
        assert {"missing": "見つかりません", "fail": "login required",
                "timeout": "タイムアウト", "empty": "終了コード"}[how] in st["error"]
        sandbox.startfile.assert_called_once()

    def test_includes_running_record(self, sandbox):
        api = sandbox.api()
        api.start_timer("進行中の作業")
        assert "進行中の作業" in main._build_nippo_text(main.read_records())

    def test_not_opened_unless_button(self, sandbox, claude):
        """日報ファイルは「日報」を押したときだけ開く（起動しただけでは開かない）"""
        sandbox.api()
        sandbox.startfile.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
#  D. 着せ替え
# ══════════════════════════════════════════════════════════════════════════════
class TestThemes:
    """着せ替えの保存と、画面（ui/index.html）への部品（ui/themes/*.html）の差し込み"""

    def test_default_is_standard_and_choice_survives_restart(self, sandbox):
        api = sandbox.api()
        assert J(api.get_settings())["theme"] == "standard"
        assert J(api.set_theme("edo")) == {"ok": True, "theme": "edo"}
        assert json.loads(sandbox.settings.read_text(encoding="utf-8"))["theme"] == "edo"
        assert J(sandbox.api().get_settings())["theme"] == "edo"        # 起動し直しても同じ

    @pytest.mark.parametrize("bad", ["", "nazo", None, 3, "../edo"])
    def test_unknown_theme_rejected_and_not_saved(self, sandbox, bad):
        api = sandbox.api()
        r = J(api.set_theme(bad))
        assert r["ok"] is False and "着せ替え" in r["error"]
        assert J(api.get_settings())["theme"] == "standard"
        assert not sandbox.settings.exists()

    def test_unknown_theme_in_settings_falls_back_to_standard(self, sandbox):
        sandbox.settings.write_text(json.dumps({"theme": "nazo"}), encoding="utf-8")
        assert J(sandbox.api().get_settings())["theme"] == "standard"

    def test_every_theme_has_its_file(self):
        names = sorted(p.stem for p in main.THEMES_DIR.glob("*.html"))
        assert names == sorted(n for n in main.THEMES if n != "standard")

    def test_index_html_has_exactly_one_placeholder(self):
        """差し込む目印は 1 つだけ（説明文などに同じ文字を書かない）"""
        assert main.UI_HTML.read_text(encoding="utf-8").count("<!--THEMES-->") == 1

    @pytest.mark.parametrize("name", list(main.THEMES))
    def test_page_html_embeds_all_themes_and_marks_the_chosen_one(self, name):
        html, used = main._page_html(name)
        assert used == name
        assert f'<html lang="ja" data-theme="{name}">' in html
        assert "<!--THEMES-->" not in html
        for other in main.THEMES:
            if other != "standard":
                assert f'html[data-theme="{other}"]' in html                          # CSS
                assert f"LauncherThemes = window.LauncherThemes || {{}}).{other} = " in html   # 名前・絵

    def test_parts_come_before_the_main_script(self):
        """画面の JS は、起動した時点で着せ替えの一覧を読むので、部品が先に入っていること"""
        html, _ = main._page_html("standard")
        assert html.index("LauncherThemes || {}).edo") < html.index("const THEMES = {")

    def test_missing_theme_file_falls_back_and_keeps_the_rest(self, sandbox, tmp_path, monkeypatch):
        d = tmp_path / "themes"
        d.mkdir()
        (d / "edo.html").write_text('<style>html[data-theme="edo"]{}</style>', encoding="utf-8")
        monkeypatch.setattr(main, "THEMES_DIR", d)
        html, used = main._page_html("cockpit")          # 選んであった着せ替えの部品が無い
        assert used == "standard" and 'data-theme="standard"' in html
        assert 'html[data-theme="edo"]' in html and "<!--THEMES-->" not in html
        assert main._page_html("edo")[1] == "edo"
        assert "theme cockpit could not be read" in main.APP_LOG.read_text(encoding="utf-8")

    @pytest.mark.parametrize("name", [n for n in main.THEMES if n != "standard"])
    def test_theme_file_is_self_contained(self, name):
        """部品は index.html の中にそのまま入る。外のファイル・サイトを読みに行かないこと"""
        t = (main.THEMES_DIR / f"{name}.html").read_text(encoding="utf-8")
        assert "<!--THEMES-->" not in t
        assert "https://" not in t and "http://" not in t.replace("http://www.w3.org/", "")
        assert "@import" not in t and "<link" not in t and "src=" not in t
        assert t.count("<script>") == 1 and t.count("</script>") == 1
        assert t.count("<style>") == 1 and t.count("</style>") == 1


# ══════════════════════════════════════════════════════════════════════════════
#  G. 改善（記録の時刻を直す・まとめた日報・リンク先の確認と編集）
# ══════════════════════════════════════════════════════════════════════════════
class TestRecordTimeEdit:
    """記録の開始・終了を後から直す → 分と今日の合計が計算し直される"""

    @pytest.fixture(autouse=True)
    def _late_evening(self, monkeypatch):
        """「今より後の時刻は入れられない」ので、テストの中の「今」は 23:30 にしておく"""
        late = datetime.datetime.combine(datetime.date.today(), datetime.time(23, 30))
        monkeypatch.setattr(main, "_now", lambda: max(late, datetime.datetime.now()))

    def _rows(self):
        main._write_all([
            {"開始": "09:00:00", "終了": "10:00:00", "分": "60", "タスク": "A", "メモ": ""},
            {"開始": "10:00:00", "終了": "10:30:00", "分": "30", "タスク": "B", "メモ": "x"}])

    def test_change_start_and_end_recalculates(self, sandbox):
        self._rows()
        api = sandbox.api()
        assert J(api.update_record(0, "09:00:00", "A", "A", "", "08:15", "09:45:30")) == {"ok": True}
        r = main.read_records()[0]
        assert (r["開始"], r["終了"], r["分"]) == ("08:15:00", "09:45:30", "90")
        assert main.daily_total_minutes() == 120
        assert J(api.get_timer_state())["total"] == 120
        assert J(api.get_today_records())["totals"] == [["A", 90], ["B", 30]]

    def test_only_end_changes(self, sandbox):
        self._rows()
        assert J(sandbox.api().update_record(1, "10:00:00", "B", "B", "x", None, "11:10"))["ok"]
        assert main.read_records()[1]["分"] == "70"

    def test_without_times_keeps_times(self, sandbox):
        self._rows()
        assert J(sandbox.api().update_record(1, "10:00:00", "B", "B2", "x"))["ok"]
        r = main.read_records()[1]
        assert (r["開始"], r["終了"], r["分"]) == ("10:00:00", "10:30:00", "30")

    @pytest.mark.parametrize("st,en,msg", [
        ("10:00", "09:00", "開始より後"), ("25:00", None, "開始時刻"), ("9時", None, "開始時刻"),
        (None, "aa", "終了時刻"), (None, "", "終了時刻を入れて"), ("10:00", None, "もうあります")])
    def test_bad_times_rejected_and_nothing_changes(self, sandbox, st, en, msg):
        self._rows()
        before = main.read_records()
        r = J(sandbox.api().update_record(0, "09:00:00", "A", "A", "", st, en))
        assert not r["ok"] and msg in r["error"]
        assert main.read_records() == before

    def test_rows_resorted_and_overlap_warned(self, sandbox):
        self._rows()
        r = J(sandbox.api().update_record(1, "10:00:00", "B", "B", "x", "08:30", "09:15"))
        assert r["ok"] and "A" in r["warning"]
        assert [x["タスク"] for x in main.read_records()] == ["B", "A"]

    def test_unfinished_row_can_be_closed_with_end(self, sandbox):
        main._write_all([{"開始": "09:00:00", "終了": "", "分": "", "タスク": "落ちた", "メモ": ""}])
        api = sandbox.api()
        assert J(api.update_record(0, "09:00:00", "落ちた", "落ちた", "", None, "11:00"))["ok"]
        r = main.read_records()[0]
        assert (r["終了"], r["分"]) == ("11:00:00", "120")
        assert main.find_unfinished() == (None, None)

    def test_running_row_start_moves_timer(self, sandbox):
        api = sandbox.api()
        api.start_timer("計測")
        st = api._timer_start.strftime("%H:%M:%S")
        earlier = (api._timer_start - datetime.timedelta(minutes=5)).strftime("%H:%M:%S")
        if earlier > st:                                   # 0 時すぎに走ったときは試さない
            pytest.skip("日付をまたぐ")
        assert not J(api.update_record(0, st, "計測", "計測", "", None, "23:59"))["ok"]   # 終了は入れられない
        assert J(api.update_record(0, st, "計測", "計測", "", earlier, None))["ok"]
        assert J(api.get_timer_state())["elapsed"] >= 300
        api.stop_timer("")
        r = main.read_records()
        assert len(r) == 1 and r[0]["開始"] == earlier and int(r[0]["分"]) >= 5


    def test_stop_during_start_edit_uses_new_start(self, sandbox, monkeypatch):
        """計測中の開始を直している最中に停止されても、直した開始で分が計算される（Codex の指摘）"""
        import threading
        api = sandbox.api()
        api.start_timer("計測")
        st = api._timer_start.strftime("%H:%M:%S")
        earlier = (api._timer_start - datetime.timedelta(minutes=5)).strftime("%H:%M:%S")
        if earlier > st:
            pytest.skip("日付をまたぐ")
        real_write, th = main._write_all, []

        def slow_write(rows, day=None):
            if not th:                                  # update_record の書き込みの途中で停止を押す
                t = threading.Thread(target=api.stop_timer, args=("",))
                th.append(t)
                t.start()
                time.sleep(0.3)
            real_write(rows, day)
        monkeypatch.setattr(main, "_write_all", slow_write)
        assert J(api.update_record(0, st, "計測", "計測", "", earlier, None))["ok"]
        th[0].join(5)
        r = main.read_records()
        assert len(r) == 1 and r[0]["開始"] == earlier and r[0]["終了"] and int(r[0]["分"]) >= 5


class TestRecordEditReviewFixes:
    """2 回目のレビューの指摘: 計測中との重なり・未来の時刻・止め忘れの案内との食い違い"""

    def test_future_time_rejected(self, sandbox, monkeypatch):
        monkeypatch.setattr(main, "_now", lambda: datetime.datetime.combine(datetime.date.today(),
                                                                           datetime.time(12, 0)))
        main._write_all([{"開始": "09:00:00", "終了": "10:00:00", "分": "60", "タスク": "A", "メモ": ""}])
        api = sandbox.api()
        for st, en in [(None, "12:30"), ("12:10", "12:20")]:
            r = J(api.update_record(0, "09:00:00", "A", "A", "", st, en))
            assert not r["ok"] and "12:00" in r["error"] and "より後" in r["error"]
        assert main.read_records()[0]["終了"] == "10:00:00"
        assert J(api.update_record(0, "09:00:00", "A", "A", "", None, "11:59"))["ok"]

    def test_overlap_with_running_record_warned(self, sandbox, monkeypatch):
        today = datetime.date.today()
        monkeypatch.setattr(main, "_now", lambda: datetime.datetime.combine(today, datetime.time(12, 0)))
        api = sandbox.api()
        main._write_all([
            {"開始": "09:00:00", "終了": "", "分": "", "タスク": "計測中の作業", "メモ": ""},
            {"開始": "08:00:00", "終了": "08:30:00", "分": "30", "タスク": "B", "メモ": ""}])
        api._timer_on, api._timer_task = True, "計測中の作業"         # 9 時から計測中
        api._timer_start = datetime.datetime.combine(today, datetime.time(9, 0))
        r = J(api.update_record(1, "08:00:00", "B", "B", "", None, "10:00"))
        assert r["ok"] and "計測中の作業" in r.get("warning", "")
        r = J(api.update_record(0, "08:00:00", "B", "B", "", None, "08:45"))   # 時間順で B が先頭に
        assert r["ok"] and "warning" not in r

    def test_overlap_when_running_start_is_moved_back(self, sandbox, monkeypatch):
        """計測中の開始を前にずらして、終わった記録と重なったら知らせる（Codex の指摘）"""
        today = datetime.date.today()
        monkeypatch.setattr(main, "_now", lambda: datetime.datetime.combine(today, datetime.time(12, 0)))
        api = sandbox.api()
        main._write_all([
            {"開始": "09:00:00", "終了": "10:00:00", "分": "60", "タスク": "A", "メモ": ""},
            {"開始": "10:00:00", "終了": "", "分": "", "タスク": "計測中の作業", "メモ": ""}])
        api._timer_on, api._timer_task = True, "計測中の作業"
        api._timer_start = datetime.datetime.combine(today, datetime.time(10, 0))
        r = J(api.update_record(1, "10:00:00", "計測中の作業", "計測中の作業", "", "09:30", None))
        assert r["ok"] and "A" in r.get("warning", "")

    def _open(self):
        main._write_all([
            {"開始": "09:00:00", "終了": "09:30:00", "分": "30", "タスク": "A", "メモ": ""},
            {"開始": "10:00:00", "終了": "", "分": "", "タスク": "落ちた", "メモ": ""}])

    def test_fixed_unfinished_then_close_does_not_misfire(self, sandbox, monkeypatch):
        monkeypatch.setattr(main, "_now", lambda: datetime.datetime.combine(datetime.date.today(),
                                                                           datetime.time(23, 0)))
        self._open()
        api = sandbox.api()
        assert J(api.get_unfinished())["found"]
        assert J(api.update_record(1, "10:00:00", "落ちた", "落ちた", "", None, "11:00"))["ok"]
        assert J(api.get_unfinished()) == {"found": False}             # 直したら案内は出ない
        r = J(api.handle_unfinished("close"))
        assert r["ok"]
        assert main.read_records()[1]["終了"] == "11:00:00"           # 直した終了時刻のまま

    def test_unfinished_moved_by_time_edit_still_closes(self, sandbox, monkeypatch):
        monkeypatch.setattr(main, "_now", lambda: datetime.datetime.combine(datetime.date.today(),
                                                                           datetime.time(23, 0)))
        self._open()
        api = sandbox.api()
        assert J(api.update_record(0, "09:00:00", "A", "A", "", "10:30", "11:00"))["ok"]   # 並び順が入れかわる
        assert [r["タスク"] for r in main.read_records()] == ["落ちた", "A"]
        assert J(api.handle_unfinished("close"))["ok"]
        r = [x for x in main.read_records() if x["タスク"] == "落ちた"][0]
        assert r["終了"] != ""

    def test_already_finished_row_reports_instead_of_error(self, sandbox):
        self._open()
        api = sandbox.api()
        rows = main.read_records()
        rows[1]["終了"], rows[1]["分"] = "10:30:00", "30"
        main._write_all(rows)                                         # 別の方法で終了が入った
        r = J(api.handle_unfinished("close"))
        assert r["ok"] and r["already"] and "そのまま" in r["message"]
        assert main.read_records()[1]["終了"] == "10:30:00"


class TestNippoSummary:
    """日報は記録の羅列ではなく、タスクごとにまとめた文章にする"""

    RECS = [
        {"開始": "09:00:00", "終了": "10:30:00", "分": "90", "タスク": "企画書", "メモ": "構成案"},
        {"開始": "10:30:00", "終了": "11:00:00", "分": "30", "タスク": "メール", "メモ": ""},
        {"開始": "13:00:00", "終了": "14:00:00", "分": "60", "タスク": "企画書", "メモ": "意見を反映"}]

    def test_groups(self):
        g = main._task_groups(self.RECS)
        assert [x["task"] for x in g] == ["企画書", "メール"]
        assert g[0]["minutes"] == 150 and g[0]["count"] == 2 and g[0]["memos"] == ["構成案", "意見を反映"]

    def test_prompt_asks_for_prose_grouped(self):
        p = main._nippo_prompt(self.RECS, "2026-12-06")
        assert "企画書" in p and "合計150分" in p and "構成案 / 意見を反映" in p
        assert "まとまり" in p and "文章" in p and "想像で足さない" in p
        assert p.count("企画書") == 1                       # 同じタスクは 1 行にまとめて渡す

    def test_claude_output_without_timeline(self, sandbox, claude):
        out = sandbox.nippo / "x.md"
        res = main.make_nippo_file(main.read_records(), out, "2026-12-06")
        text = out.read_text(encoding="utf-8")
        assert not res["fallback"] and "今日は企画書を進めました。" in text
        assert "企画書: 90分" in text and "合計: 90分" in text
        assert "09:00:00〜" not in text and "タイムライン" not in text

    def test_fallback_is_grouped_sentences(self, sandbox, tmp_path):
        out = tmp_path / "n.md"
        res = main.make_nippo_file(self.RECS, out, "2026-12-06")
        text = out.read_text(encoding="utf-8")
        assert res["fallback"]
        assert "### 企画書（2時間30分）" in text and "2回に分けて作業" in text and "構成案／意見を反映" in text
        assert "今日は「企画書」、「メール」に取り組みました（合計3時間）" in text
        assert "09:00" not in text

    def test_no_records_does_not_call_claude(self, sandbox, claude, tmp_path):
        res = main.make_nippo_file([], tmp_path / "n.md", "2026-12-06")
        sandbox.run.assert_not_called()
        assert res["fallback"] and "記録はありません" in res["text"]


class TestItemPathInfo:
    """右クリック → リンク先を確認・コピー・編集"""

    def test_custom_item_info_and_edit_keeps_fav_order_kind(self, sandbox, tmp_path):
        a = make(tmp_path / "ほか" / "旧.xlsx")
        b = make(tmp_path / "ほか" / "新しい台帳.xlsx")
        api = sandbox.api()
        assert J(api.add_custom_item("", str(a), "file"))["ok"]
        api.toggle_favorite(str(a))
        api.save_order(["https://x.example/", str(a)])
        info = J(api.get_item_info(str(a)))
        assert info["editable"] and info["source"] == "custom" and info["path"] == str(a) and info["exists"] is not False
        r = J(api.update_item_path(str(a), f'"{b}"'))           # 引用符つきで貼っても OK
        assert r["ok"] and r["path"] == str(b) and r["label"] == "新しい台帳"
        s = json.loads(sandbox.settings.read_text(encoding="utf-8"))
        assert [i["path"] for i in s["custom_items"]] == [str(b)]
        assert s["pinned"] == [str(b)] and s["order"] == ["https://x.example/", str(b)] and s["kinds"] == {str(b): "file"}

    def test_renamed_label_is_kept_and_url_edit(self, sandbox):
        api = sandbox.api()
        api.add_custom_item("経費", "https://old.example/", None)
        r = J(api.update_item_path("https://old.example/", "https://new.example/app"))
        assert r["ok"] and r["label"] == "経費"
        assert J(api.get_item_info("https://new.example/app"))["is_url"]

    def test_edit_rejects_missing_duplicate_and_desktop(self, sandbox, tmp_path):
        d = make(sandbox.desk / "デスク.txt")
        a = make(tmp_path / "a.txt")
        api = sandbox.api()
        api.add_custom_item("", str(a), None)
        api.add_custom_item("", "https://dup.example/", None)
        assert "見つかりません" in J(api.update_item_path(str(a), str(tmp_path / "無い.txt")))["error"]
        assert "もう別のカード" in J(api.update_item_path(str(a), "https://dup.example/"))["error"]
        assert "デスクトップにある" in J(api.update_item_path(str(a), str(d)))["error"]
        assert "変えられません" in J(api.update_item_path(str(d), str(a)))["error"]
        assert not J(api.update_item_path(str(a), "  "))["ok"]
        info = J(api.get_item_info(str(d)))
        assert info["source"] == "desktop" and not info["editable"]

    def test_url_shortcut_target_shown(self, sandbox, monkeypatch):
        monkeypatch.setattr(main, "_is_local_path", lambda p: True)      # テストの一時フォルダは C:\ でないことがある
        u = make(sandbox.desk / "ポータル.url", b"[InternetShortcut]\r\nURL=https://portal.example/top\r\n")
        info = J(sandbox.api().get_item_info(str(u)))
        assert info["target_kind"] == "url" and info["target"] == "https://portal.example/top"

    def test_lnk_target_shown(self, sandbox, monkeypatch):
        l = make(sandbox.desk / "アプリ.lnk")
        monkeypatch.setattr(main, "_read_lnks", lambda ps: [{"path": ps[0], "target": r"C:\Apps\a.exe", "args": "--x"}])
        monkeypatch.setattr(main, "_is_local_path", lambda p: True)
        info = J(sandbox.api().get_item_info(str(l)))
        assert info["target_kind"] == "lnk" and info["target"] == r"C:\Apps\a.exe" and info["args"] == "--x"
