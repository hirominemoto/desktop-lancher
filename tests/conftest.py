# -*- coding: utf-8 -*-
"""テスト共通の準備。

すべてのテストで自動的に:
  * データ・日報・ログ・設定・ショートカットの置き場所を一時フォルダに向ける
    （持ち主の data\\ 日報\\ スタートメニューには一切書かない）
  * os.startfile / webbrowser.open / subprocess.run / subprocess.Popen / MessageBox を
    偽物にする（ファイル・ブラウザ・PowerShell・claude を本当に動かさない）
"""
import os
import sys
import subprocess
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main  # noqa: E402

REAL_RUN, REAL_POPEN = subprocess.run, subprocess.Popen   # 一時フォルダの中だけで本物を使うテスト用


class Sandbox:
    """1 つのテスト用の一時環境。"""

    def __init__(self, root: Path):
        self.root = root
        self.app = root / "app"
        self.data = self.app / "data"
        self.logs = self.data / "logs"
        self.nippo = self.app / "日報"
        self.settings = self.data / "settings.json"
        self.desk = root / "Desktop"
        self.pub = root / "PublicDesktop"
        self.sm = root / "StartMenu" / "Programs"
        self.su = self.sm / "Startup"
        self.tb = root / "TaskBar"
        for d in (self.data, self.logs, self.nippo, self.desk, self.pub, self.sm):
            d.mkdir(parents=True, exist_ok=True)
        self.startfile = mock.MagicMock(name="os.startfile")
        self.browser = mock.MagicMock(name="webbrowser.open")
        self.run = mock.MagicMock(name="subprocess.run", side_effect=self._no_run)
        self.msgbox = mock.MagicMock(name="_msgbox", return_value=7)  # IDNO

    @staticmethod
    def _no_run(*a, **k):
        raise AssertionError(f"テスト中に本物のコマンドを動かそうとした: {a!r}")

    def api(self):
        return main.LauncherAPI()


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    sb = Sandbox(tmp_path)
    m = main
    for name, val in {
        "APP_DIR": sb.app, "MAIN_PY": sb.app / "main.py", "DATA_DIR": sb.data,
        "LOGS_DIR": sb.logs, "NIPPO_DIR": sb.nippo, "SETTINGS": sb.settings,
        "APP_LOG": sb.data / "launcher.log", "PID_FILE": sb.data / "instance.pid",
        "ICO_PATH": sb.app / "launcher.ico",
        "DESKTOP_PATHS": [(sb.desk, ""), (sb.pub, "共有")],
        "START_MENU_DIR": sb.sm, "STARTUP_DIR": sb.su, "TASKBAR_DIR": sb.tb,
        "CLAUDE": tmp_path / "no-claude" / "claude.exe",
        "MUTEX_NAME": f"Local\\DesktopLauncher-test-{os.getpid()}-{id(sb)}",
    }.items():
        monkeypatch.setattr(m, name, val)
    monkeypatch.setattr(m.os, "startfile", sb.startfile, raising=False)
    monkeypatch.setattr("webbrowser.open", sb.browser)
    monkeypatch.setattr(subprocess, "run", sb.run)
    monkeypatch.setattr(subprocess, "Popen", mock.MagicMock(side_effect=Sandbox._no_run))
    monkeypatch.setattr(m, "_msgbox", sb.msgbox)
    yield sb


@pytest.fixture
def real_settings_copy(tmp_path):
    """持ち主の設定の『コピー』（環境変数 LAUNCHER_SETTINGS_COPY で場所を渡す）。
    無ければそのテストは飛ばす。リポジトリには個人データを入れない。"""
    p = os.environ.get("LAUNCHER_SETTINGS_COPY")
    if not p or not Path(p).exists():
        pytest.skip("LAUNCHER_SETTINGS_COPY が無い（持ち主のパソコンだけで動くテスト）")
    return Path(p)
