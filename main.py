# -*- coding: utf-8 -*-
"""デスクトップランチャー - メインアプリ"""

import os
import sys
import json
import csv
import subprocess
import threading
import time
import datetime
import shutil
import webbrowser
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from pathlib import Path

# --- パス定義 ---
APP_DIR = Path(__file__).parent.resolve()
DATA_DIR = APP_DIR / "data"
LOGS_DIR = DATA_DIR / "logs"
NIPPO_DIR = APP_DIR / "日報"
SETTINGS_FILE = DATA_DIR / "settings.json"
CLAUDE_EXE = Path(r"C:\Users\hirom\.local\bin\claude.exe")

for d in [DATA_DIR, LOGS_DIR, NIPPO_DIR]:
    d.mkdir(parents=True, exist_ok=True)

DESKTOP_PATHS = [
    Path(r"C:\Users\hirom\OneDrive\Desktop"),
    Path(r"C:\Users\Public\Desktop"),
]

# --- 設定管理 ---
DEFAULT_SETTINGS = {
    "custom_items": [],   # {"label": str, "path": str}
    "recent_tasks": [],
}

def load_settings():
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)

def save_settings(s):
    SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")

# --- デスクトップアイテム取得 ---
def get_desktop_items():
    items = []
    for desktop in DESKTOP_PATHS:
        if not desktop.exists():
            continue
        for p in sorted(desktop.iterdir()):
            if p.name.startswith("."):
                continue
            items.append({"label": p.stem if p.suffix else p.name, "path": str(p)})
    return items

# --- CSV ログ ---
CSV_HEADER = ["開始", "終了", "分", "タスク", "メモ"]

def today_csv():
    return LOGS_DIR / f"{datetime.date.today()}.csv"

def read_today_records():
    f = today_csv()
    if not f.exists():
        return []
    rows = []
    with open(f, encoding="utf-8-sig", newline="") as fp:
        for row in csv.DictReader(fp):
            rows.append(row)
    return rows

def write_all_records(rows):
    f = today_csv()
    with open(f, "w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_HEADER)
        w.writeheader()
        w.writerows(rows)

def append_start_record(task):
    """開始行を即座に書く（終了・分は空）"""
    f = today_csv()
    write_header = not f.exists()
    with open(f, "a", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_HEADER)
        if write_header:
            w.writeheader()
        w.writerow({"開始": datetime.datetime.now().strftime("%H:%M:%S"),
                    "終了": "", "分": "", "タスク": task, "メモ": ""})

def find_unfinished():
    """終了が空の行を返す"""
    rows = read_today_records()
    for i, r in enumerate(rows):
        if r.get("終了", "") == "":
            return i, r
    return None, None

def close_unfinished(idx, end_time=None):
    rows = read_today_records()
    if idx >= len(rows):
        return
    if end_time is None:
        end_time = datetime.datetime.now()
    r = rows[idx]
    r["終了"] = end_time.strftime("%H:%M:%S")
    try:
        start = datetime.datetime.combine(datetime.date.today(),
                    datetime.time.fromisoformat(r["開始"]))
        mins = int((end_time - start).total_seconds() / 60)
        r["分"] = str(mins)
    except Exception:
        r["分"] = ""
    write_all_records(rows)

def finish_record(task, start_time, end_time, memo=""):
    """既存の未完行を完成させる（append_start_record後に呼ぶ）"""
    rows = read_today_records()
    for i in range(len(rows) - 1, -1, -1):
        r = rows[i]
        if r.get("タスク") == task and r.get("終了", "") == "":
            r["終了"] = end_time.strftime("%H:%M:%S")
            try:
                mins = int((end_time - start_time).total_seconds() / 60)
                r["分"] = str(mins)
            except Exception:
                r["分"] = ""
            r["メモ"] = memo
            write_all_records(rows)
            return
    # 見つからなければ新規追加
    f = today_csv()
    write_header = not f.exists()
    with open(f, "a", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=CSV_HEADER)
        if write_header:
            w.writeheader()
        mins = int((end_time - start_time).total_seconds() / 60)
        w.writerow({"開始": start_time.strftime("%H:%M:%S"),
                    "終了": end_time.strftime("%H:%M:%S"),
                    "分": str(mins), "タスク": task, "メモ": memo})

# --- トレイアイコン ---
_tray = None

def create_tray_icon(app):
    from PIL import Image, ImageDraw
    import pystray

    def make_icon():
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rectangle([4, 4, 60, 60], fill="#2563eb")
        d.text((16, 18), "L", fill="white")
        return img

    def on_show(icon, item):
        app.show_window()

    def on_quit(icon, item):
        icon.stop()
        app.root.after(0, app.root.destroy)

    menu = pystray.Menu(
        pystray.MenuItem("表示", on_show, default=True),
        pystray.MenuItem("終了", on_quit),
    )
    icon = pystray.Icon("デスクトップランチャー", make_icon(), "デスクトップランチャー", menu)
    return icon


# ===== メインアプリ =====
class App:
    def __init__(self):
        self.settings = load_settings()
        self.root = tk.Tk()
        self.root.title("デスクトップランチャー")
        self.root.geometry("800x600")
        self.root.minsize(600, 400)

        # タイマー状態
        self.timer_running = False
        self.timer_task = ""
        self.timer_start = None
        self._timer_job = None
        self._unfinished_idx = None

        self._build_ui()
        self._setup_tray()
        self._setup_hotkey()

        # ウィンドウを閉じる/最小化 → トレイへ
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Unmap>", self._on_unmap)

        # 未完了記録チェック
        self.root.after(500, self._check_unfinished)

    # ----- UI 構築 -----
    def _build_ui(self):
        nb = ttk.Notebook(self.root)
        nb.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        self.tab_launcher = ttk.Frame(nb)
        self.tab_timer    = ttk.Frame(nb)
        nb.add(self.tab_launcher, text="🚀 ランチャー")
        nb.add(self.tab_timer,    text="⏱ 作業タイマー")

        self._build_launcher(self.tab_launcher)
        self._build_timer(self.tab_timer)

        # ステータスバー
        sb = tk.Frame(self.root, bd=1, relief=tk.SUNKEN)
        sb.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_var = tk.StringVar(value="Ctrl+Alt+Space でウィンドウを表示/非表示")
        tk.Label(sb, textvariable=self.status_var, anchor=tk.W, padx=4).pack(side=tk.LEFT)

    # ----- ランチャータブ -----
    def _build_launcher(self, parent):
        top = tk.Frame(parent)
        top.pack(fill=tk.X, padx=6, pady=4)
        tk.Label(top, text="🔍").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_launcher_list())
        tk.Entry(top, textvariable=self.search_var, width=30).pack(side=tk.LEFT, padx=4)
        tk.Button(top, text="↻ 更新", command=self._refresh_launcher_list).pack(side=tk.LEFT, padx=2)
        tk.Button(top, text="＋ 追加", command=self._add_item).pack(side=tk.LEFT, padx=2)
        tk.Button(top, text="✏ 名前変更", command=self._rename_item).pack(side=tk.LEFT, padx=2)
        tk.Button(top, text="✕ 削除", command=self._remove_item).pack(side=tk.LEFT, padx=2)
        tk.Button(top, text="↑", command=lambda: self._move_item(-1)).pack(side=tk.LEFT, padx=1)
        tk.Button(top, text="↓", command=lambda: self._move_item(1)).pack(side=tk.LEFT, padx=1)

        frame = tk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        sb = ttk.Scrollbar(frame)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.launcher_list = tk.Listbox(frame, yscrollcommand=sb.set,
                                        font=("Yu Gothic UI", 11), selectmode=tk.SINGLE,
                                        activestyle="dotbox", height=20)
        self.launcher_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.config(command=self.launcher_list.yview)
        self.launcher_list.bind("<Double-Button-1>", lambda e: self._open_item())
        self.launcher_list.bind("<Return>", lambda e: self._open_item())

        tk.Button(parent, text="▶ 開く", command=self._open_item,
                  font=("Yu Gothic UI", 10), bg="#2563eb", fg="white",
                  padx=10).pack(pady=4)

        self._all_items = []
        self._refresh_launcher_list()

    def _get_all_items(self):
        desktop = get_desktop_items()
        custom = self.settings.get("custom_items", [])
        # デスクトップ既存アイテムの重複を除く
        desktop_paths = {i["path"] for i in custom}
        merged = list(custom)
        for d in desktop:
            if d["path"] not in desktop_paths:
                merged.append(d)
        return merged

    def _refresh_launcher_list(self):
        self._all_items = self._get_all_items()
        q = self.search_var.get().lower()
        self.launcher_list.delete(0, tk.END)
        self._filtered_items = []
        for item in self._all_items:
            if q in item["label"].lower() or q in item["path"].lower():
                self._filtered_items.append(item)
                icon = "⭐" if item in self.settings.get("custom_items", []) else "📄"
                p = Path(item["path"])
                if p.is_dir():
                    icon = "📁"
                elif item["path"].startswith("http"):
                    icon = "🌐"
                elif p.suffix == ".lnk":
                    icon = "🔗"
                self.launcher_list.insert(tk.END, f"{icon} {item['label']}")

    def _selected_item(self):
        sel = self.launcher_list.curselection()
        if not sel:
            return None
        return self._filtered_items[sel[0]]

    def _open_item(self):
        item = self._selected_item()
        if not item:
            return
        path = item["path"]
        try:
            if path.startswith("http"):
                webbrowser.open(path)
            else:
                os.startfile(path)
        except Exception as e:
            messagebox.showerror("エラー", f"開けませんでした:\n{e}")

    def _add_item(self):
        from tkinter import filedialog
        # まずURLか問う
        ans = messagebox.askyesnocancel("追加", "URLを追加しますか？\n「いいえ」でファイル/フォルダを選択します。")
        if ans is None:
            return
        if ans:
            url = simpledialog.askstring("URL追加", "URLを入力してください:")
            if not url:
                return
            label = simpledialog.askstring("ラベル", "表示名を入力してください:", initialvalue=url)
            if not label:
                return
            self.settings.setdefault("custom_items", []).append({"label": label, "path": url})
        else:
            path = filedialog.askopenfilename(title="ファイルを選択")
            if not path:
                path = filedialog.askdirectory(title="フォルダを選択")
            if not path:
                return
            label = simpledialog.askstring("ラベル", "表示名:", initialvalue=Path(path).stem)
            if not label:
                return
            self.settings.setdefault("custom_items", []).append({"label": label, "path": path})
        save_settings(self.settings)
        self._refresh_launcher_list()

    def _rename_item(self):
        item = self._selected_item()
        if not item:
            return
        new_label = simpledialog.askstring("名前変更", "新しい表示名:", initialvalue=item["label"])
        if not new_label:
            return
        customs = self.settings.get("custom_items", [])
        for c in customs:
            if c["path"] == item["path"]:
                c["label"] = new_label
                save_settings(self.settings)
                self._refresh_launcher_list()
                return
        # カスタムにない場合は追加
        customs.append({"label": new_label, "path": item["path"]})
        save_settings(self.settings)
        self._refresh_launcher_list()

    def _remove_item(self):
        item = self._selected_item()
        if not item:
            return
        if not messagebox.askyesno("削除確認", f"「{item['label']}」をランチャーから削除しますか？\n（実際のファイルは削除されません）"):
            return
        customs = self.settings.get("custom_items", [])
        self.settings["custom_items"] = [c for c in customs if c["path"] != item["path"]]
        save_settings(self.settings)
        self._refresh_launcher_list()

    def _move_item(self, direction):
        item = self._selected_item()
        if not item:
            return
        customs = self.settings.get("custom_items", [])
        for i, c in enumerate(customs):
            if c["path"] == item["path"]:
                j = i + direction
                if 0 <= j < len(customs):
                    customs[i], customs[j] = customs[j], customs[i]
                    save_settings(self.settings)
                    self._refresh_launcher_list()
                return

    # ----- タイマータブ -----
    def _build_timer(self, parent):
        # タスク入力
        top = tk.Frame(parent)
        top.pack(fill=tk.X, padx=8, pady=6)
        tk.Label(top, text="タスク名:", font=("Yu Gothic UI", 10)).pack(side=tk.LEFT)
        self.task_var = tk.StringVar()
        self.task_entry = ttk.Combobox(top, textvariable=self.task_var, width=30,
                                       values=self.settings.get("recent_tasks", []))
        self.task_entry.pack(side=tk.LEFT, padx=6)

        self.start_btn = tk.Button(top, text="▶ 開始", command=self._start_timer,
                                   bg="#16a34a", fg="white", font=("Yu Gothic UI", 10), padx=8)
        self.start_btn.pack(side=tk.LEFT, padx=4)
        self.stop_btn = tk.Button(top, text="■ 停止", command=self._stop_timer,
                                  bg="#dc2626", fg="white", font=("Yu Gothic UI", 10), padx=8,
                                  state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=4)

        # 経過時間
        self.elapsed_var = tk.StringVar(value="00:00:00")
        tk.Label(parent, textvariable=self.elapsed_var,
                 font=("Yu Gothic UI", 28, "bold"), fg="#1d4ed8").pack(pady=4)
        self.running_task_var = tk.StringVar(value="")
        tk.Label(parent, textvariable=self.running_task_var,
                 font=("Yu Gothic UI", 10), fg="#6b7280").pack()

        # 日報ボタン
        nippo_frame = tk.Frame(parent)
        nippo_frame.pack(fill=tk.X, padx=8, pady=2)
        tk.Button(nippo_frame, text="📝 日報を作成", command=self._make_nippo,
                  bg="#7c3aed", fg="white", font=("Yu Gothic UI", 10), padx=10).pack(side=tk.LEFT)
        self.nippo_status = tk.StringVar(value="")
        tk.Label(nippo_frame, textvariable=self.nippo_status,
                 font=("Yu Gothic UI", 9), fg="#6b7280").pack(side=tk.LEFT, padx=8)

        # 本日の記録
        tk.Label(parent, text="─── 本日の記録 ───",
                 font=("Yu Gothic UI", 9), fg="#9ca3af").pack(pady=(8, 2))

        rec_frame = tk.Frame(parent)
        rec_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        sb2 = ttk.Scrollbar(rec_frame)
        sb2.pack(side=tk.RIGHT, fill=tk.Y)
        cols = ("開始", "終了", "分", "タスク", "メモ")
        self.rec_tree = ttk.Treeview(rec_frame, columns=cols, show="headings",
                                     yscrollcommand=sb2.set, height=8)
        for c in cols:
            w = 80 if c in ("開始", "終了", "分") else (200 if c == "タスク" else 160)
            self.rec_tree.heading(c, text=c)
            self.rec_tree.column(c, width=w, anchor=tk.CENTER if c != "タスク" and c != "メモ" else tk.W)
        self.rec_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb2.config(command=self.rec_tree.yview)

        btn_row = tk.Frame(parent)
        btn_row.pack(fill=tk.X, padx=8, pady=2)
        tk.Button(btn_row, text="✏ 記録を修正", command=self._edit_record).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_row, text="✕ 記録を削除", command=self._delete_record).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_row, text="↻ 更新", command=self._refresh_records).pack(side=tk.LEFT, padx=2)

        self.total_var = tk.StringVar(value="本日の合計: 0分")
        tk.Label(parent, textvariable=self.total_var,
                 font=("Yu Gothic UI", 10, "bold"), anchor=tk.W).pack(fill=tk.X, padx=8, pady=2)

        self._refresh_records()

    def _start_timer(self):
        task = self.task_var.get().strip()
        if not task:
            messagebox.showwarning("入力エラー", "タスク名を入力してください。")
            return
        if self.timer_running:
            self._stop_timer_internal()
        self.timer_task = task
        self.timer_start = datetime.datetime.now()
        self.timer_running = True
        append_start_record(task)
        # 最近タスクを更新
        recents = self.settings.get("recent_tasks", [])
        if task in recents:
            recents.remove(task)
        recents.insert(0, task)
        self.settings["recent_tasks"] = recents[:20]
        save_settings(self.settings)
        self.task_entry["values"] = recents
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self.running_task_var.set(f"実行中: {task}")
        self._tick()

    def _tick(self):
        if self.timer_running:
            elapsed = datetime.datetime.now() - self.timer_start
            h, rem = divmod(int(elapsed.total_seconds()), 3600)
            m, s = divmod(rem, 60)
            self.elapsed_var.set(f"{h:02d}:{m:02d}:{s:02d}")
            self._timer_job = self.root.after(1000, self._tick)

    def _stop_timer(self):
        memo = simpledialog.askstring("メモ", "このタスクのメモ（任意）:", initialvalue="") or ""
        self._stop_timer_internal(memo)

    def _stop_timer_internal(self, memo=""):
        if not self.timer_running:
            return
        end = datetime.datetime.now()
        finish_record(self.timer_task, self.timer_start, end, memo)
        self.timer_running = False
        if self._timer_job:
            self.root.after_cancel(self._timer_job)
        self.elapsed_var.set("00:00:00")
        self.running_task_var.set("")
        self.start_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        self._refresh_records()

    def _refresh_records(self):
        for row in self.rec_tree.get_children():
            self.rec_tree.delete(row)
        records = read_today_records()
        total = 0
        for r in records:
            tag = "unfinished" if r.get("終了", "") == "" else ""
            self.rec_tree.insert("", tk.END,
                values=(r.get("開始",""), r.get("終了",""), r.get("分",""),
                        r.get("タスク",""), r.get("メモ","")), tags=(tag,))
            try:
                total += int(r.get("分", 0) or 0)
            except ValueError:
                pass
        self.rec_tree.tag_configure("unfinished", background="#fef3c7")
        self.total_var.set(f"本日の合計: {total}分")

    def _edit_record(self):
        sel = self.rec_tree.selection()
        if not sel:
            return
        idx = self.rec_tree.index(sel[0])
        rows = read_today_records()
        if idx >= len(rows):
            return
        r = rows[idx]
        new_task = simpledialog.askstring("タスク修正", "タスク名:", initialvalue=r.get("タスク",""))
        if new_task is not None:
            r["タスク"] = new_task
        new_memo = simpledialog.askstring("メモ修正", "メモ:", initialvalue=r.get("メモ",""))
        if new_memo is not None:
            r["メモ"] = new_memo
        write_all_records(rows)
        self._refresh_records()

    def _delete_record(self):
        sel = self.rec_tree.selection()
        if not sel:
            return
        idx = self.rec_tree.index(sel[0])
        rows = read_today_records()
        if idx >= len(rows):
            return
        if not messagebox.askyesno("削除確認", f"記録「{rows[idx].get('タスク','')}」を削除しますか？"):
            return
        rows.pop(idx)
        write_all_records(rows)
        self._refresh_records()

    # ----- 未完了記録チェック -----
    def _check_unfinished(self):
        idx, rec = find_unfinished()
        if rec is None:
            return
        self._unfinished_idx = idx
        task = rec.get("タスク", "")
        start = rec.get("開始", "")
        ans = messagebox.askyesnocancel(
            "未完了の記録",
            f"前回の起動で記録が終了していません。\n\nタスク: {task}\n開始: {start}\n\n"
            "「はい」→ 今の時刻で終了\n「いいえ」→ そのまま残す\n「キャンセル」→ 削除")
        if ans is True:
            close_unfinished(idx)
        elif ans is None:
            rows = read_today_records()
            rows.pop(idx)
            write_all_records(rows)
        self._refresh_records()

    # ----- 日報 -----
    def _make_nippo(self):
        records = read_today_records()
        today = datetime.date.today().isoformat()
        out_path = NIPPO_DIR / f"{today}_日報.md"
        if out_path.exists():
            if not messagebox.askyesno("上書き確認", f"{out_path.name} が既にあります。上書きしますか？"):
                return
        self.nippo_status.set("作成中…")
        self.root.update_idletasks()
        threading.Thread(target=self._run_nippo, args=(records, today, out_path), daemon=True).start()

    def _build_nippo_text(self, records, today):
        lines = [f"# {today} 日報", ""]
        task_totals = {}
        timeline = []
        for r in records:
            t = r.get("タスク", "")
            try:
                mins = int(r.get("分", 0) or 0)
            except ValueError:
                mins = 0
            task_totals[t] = task_totals.get(t, 0) + mins
            end = r.get("終了", "(未完了)")
            memo = r.get("メモ", "")
            timeline.append(f"- {r.get('開始','')}〜{end}（{mins}分）: {t}" +
                             (f"　{memo}" if memo else ""))
        lines.append("## タスク別合計")
        for t, m in sorted(task_totals.items(), key=lambda x: -x[1]):
            lines.append(f"- {t}: {m}分")
        lines += ["", "## タイムライン"] + timeline
        return "\n".join(lines)

    def _run_nippo(self, records, today, out_path):
        summary_text = self._build_nippo_text(records, today)
        prompt = (f"以下は{today}の作業記録です。\n\n"
                  f"{summary_text}\n\n"
                  "この記録を元に、簡潔な日本語の日報を書いてください。"
                  "今日の作業内容・成果・課題をまとめてください。")
        result_text = None
        error_msg = None

        if CLAUDE_EXE.exists():
            try:
                proc = subprocess.run(
                    [str(CLAUDE_EXE), "-p", prompt],
                    capture_output=True, text=True, encoding="utf-8",
                    timeout=120
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    result_text = proc.stdout.strip()
                else:
                    error_msg = proc.stderr.strip() or f"終了コード {proc.returncode}"
            except subprocess.TimeoutExpired:
                error_msg = "タイムアウト（120秒）"
            except Exception as e:
                error_msg = str(e)
        else:
            error_msg = f"claude.exe が見つかりません: {CLAUDE_EXE}"

        if result_text:
            content = f"# {today} 日報\n\n{result_text}\n\n---\n\n{summary_text}\n"
        else:
            content = f"{summary_text}\n\n---\n*(Claude AI による生成失敗: {error_msg})*\n"

        out_path.write_text(content, encoding="utf-8")
        self.root.after(0, lambda: self._nippo_done(out_path, error_msg))

    def _nippo_done(self, out_path, error_msg):
        if error_msg:
            self.nippo_status.set(f"⚠ 要約のみ保存 ({error_msg[:40]})")
        else:
            self.nippo_status.set("✓ 日報を保存しました")
        try:
            os.startfile(str(out_path))
        except Exception:
            pass

    # ----- トレイ / ホットキー -----
    def _setup_tray(self):
        self._tray_icon = create_tray_icon(self)
        t = threading.Thread(target=self._tray_icon.run, daemon=True)
        t.start()

    def _setup_hotkey(self):
        from pynput import keyboard
        def on_activate():
            self.root.after(0, self.toggle_window)
        hotkey = keyboard.GlobalHotKeys({"<ctrl>+<alt>+<space>": on_activate})
        hotkey.daemon = True
        hotkey.start()

    def _on_unmap(self, event):
        if event.widget == self.root and self.root.state() == "iconic":
            self.root.after(10, self.hide_to_tray)

    def hide_to_tray(self):
        self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def toggle_window(self):
        if self.root.state() == "withdrawn":
            self.show_window()
        else:
            self.hide_to_tray()

    def run(self):
        self.root.mainloop()
        # mainloop終了後にトレイを止める
        try:
            self._tray_icon.stop()
        except Exception:
            pass


if __name__ == "__main__":
    app = App()
    app.run()
