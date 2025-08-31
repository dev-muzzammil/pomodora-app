#!/usr/bin/env python3
"""
Spartan Productivity — Pomodoro + Task Manager (Phase 2)

Single-file app:
- Clock + Pomodoro timer
- Task manager (SQLite): add/edit/delete/complete tasks
- Link Pomodoro focused session to selected task
- Session logging (SQLite) per task
- Settings saved in config.json
- Portable: DB and config stored next to exe/script
"""

import os
import sys
import json
import csv
import threading
import sqlite3
from datetime import datetime, date
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog

# Optional integrations
try:
    from plyer import notification
except Exception:
    notification = None

try:
    from playsound import playsound
except Exception:
    playsound = None

# -------------------- Paths & config --------------------
APP_NAME = "SpartanTasksPomodoro"
USER_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
CONFIG_FILE = os.path.join(USER_DIR, "config.json")
DB_FILE = os.path.join(USER_DIR, "data.db")

DEFAULT_CONFIG = {
    "focus_minutes": 25,
    "short_break": 5,
    "long_break": 15,
    "cycles_before_long_break": 4,
    "use_notifications": True,
    "use_sound": True,
    "sound_path": "alert.mp3",
    "always_on_top": False
}

def ensure_config():
    cfg = DEFAULT_CONFIG.copy()
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    cfg.update(data)
        except Exception:
            pass
    else:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    sp = cfg.get("sound_path") or ""
    if sp and not os.path.isabs(sp):
        cfg["sound_path"] = os.path.join(USER_DIR, sp)
    return cfg

def save_config(cfg):
    to_save = cfg.copy()
    # make sound_path relative if inside USER_DIR
    try:
        sp = to_save.get("sound_path","")
        if sp and os.path.isabs(sp) and sp.startswith(USER_DIR):
            to_save["sound_path"] = os.path.relpath(sp, USER_DIR)
    except Exception:
        pass
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(to_save, f, indent=2)

# -------------------- DB layer --------------------
class DB:
    def __init__(self, path):
        self.path = path
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self._ensure_schema()

    def _ensure_schema(self):
        c = self.conn.cursor()
        c.execute("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            notes TEXT,
            priority TEXT DEFAULT 'Normal',
            status TEXT DEFAULT 'todo',
            pomodoros INTEGER DEFAULT 0,
            created_at TEXT
        )""")
        c.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER,
            session_type TEXT,
            planned_minutes INTEGER,
            actual_seconds INTEGER,
            note TEXT,
            timestamp TEXT
        )""")
        self.conn.commit()

    # Task operations
    def add_task(self, title, notes="", priority="Normal"):
        now = datetime.now().isoformat(timespec="seconds")
        c = self.conn.cursor()
        c.execute("INSERT INTO tasks(title, notes, priority, status, pomodoros, created_at) VALUES (?,?,?,?,?,?)",
                (title, notes, priority, "todo", 0, now))
        self.conn.commit()
        return c.lastrowid

    def update_task(self, task_id, title, notes, priority, status):
        c = self.conn.cursor()
        c.execute("UPDATE tasks SET title=?, notes=?, priority=?, status=? WHERE id=?",
                (title, notes, priority, status, task_id))
        self.conn.commit()

    def delete_task(self, task_id):
        c = self.conn.cursor()
        c.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.conn.commit()

    def list_tasks(self, order_by="id"):
        c = self.conn.cursor()
        q = f"SELECT id, title, notes, priority, status, pomodoros, created_at FROM tasks ORDER BY {order_by}"
        return c.execute(q).fetchall()

    def get_task(self, task_id):
        c = self.conn.cursor()
        return c.execute("SELECT id, title, notes, priority, status, pomodoros FROM tasks WHERE id=?", (task_id,)).fetchone()

    def inc_pomodoro(self, task_id):
        c = self.conn.cursor()
        c.execute("UPDATE tasks SET pomodoros = pomodoros + 1 WHERE id=?", (task_id,))
        self.conn.commit()

    # Session logging
    def log_session(self, task_id, session_type, planned_minutes, actual_seconds, note=""):
        ts = datetime.now().isoformat(timespec="seconds")
        c = self.conn.cursor()
        c.execute("INSERT INTO sessions(task_id, session_type, planned_minutes, actual_seconds, note, timestamp) VALUES (?,?,?,?,?,?)",
                (task_id, session_type, planned_minutes, actual_seconds, note, ts))
        self.conn.commit()

    def sessions_today(self):
        today = date.today().isoformat()
        c = self.conn.cursor()
        rows = c.execute("SELECT session_type, planned_minutes, actual_seconds, timestamp FROM sessions WHERE timestamp LIKE ?",
                        (today + "%",)).fetchall()
        return rows

    def close(self):
        self.conn.close()

# -------------------- Helpers --------------------
def play_sound_threaded(cfg):
    if not cfg.get("use_sound", True):
        return
    sp = cfg.get("sound_path","")
    if playsound and sp and os.path.isfile(sp):
        def _p(): 
            try: playsound(sp)
            except Exception: pass
        t = threading.Thread(target=_p, daemon=True)
        t.start()
    else:
        # fallback beep
        sys.stdout.write("\a"); sys.stdout.flush()

def notify(cfg, title, message):
    if not cfg.get("use_notifications", True):
        return
    if notification:
        try:
            notification.notify(title=title, message=message, timeout=4)
        except Exception:
            pass

def fmt_hms(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    if h:
        return f"{h}h {m}m {s}s"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"

# -------------------- UI App --------------------
class SpartanTasksPomodoroApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Spartan — Tasks & Pomodoro")
        self.root.configure(bg="#111111")
        self.root.minsize(760, 420)
        self.cfg = ensure_config()
        self.db = DB(DB_FILE)

        # Pomodoro state
        self.session_type = "Focus"
        self.remaining = 0
        self.running = False
        self.start_dt = None
        self.cycles = 0
        self.current_task_id = None

        # Build UI
        self._build_menu()
        self._build_header()
        self._build_main_panes()
        self._build_bottom_bar()

        self.reload_settings()
        self.set_session("Focus")
        self.update_clock()
        self.refresh_task_list()
        self.center_window()

        # keyboard bindings
        self.root.bind("<space>", lambda e: self.start_timer() if not self.running else self.pause_timer())
        self.root.bind("<Escape>", lambda e: self.reset_timer())

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        app_menu = tk.Menu(menubar, tearoff=0)
        app_menu.add_command(label="Settings", command=self.open_settings)
        app_menu.add_command(label="Reload Config", command=self.reload_settings)
        app_menu.add_separator()
        app_menu.add_command(label="Exit", command=self.quit_app)
        menubar.add_cascade(label="App", menu=app_menu)
        self.root.config(menu=menubar)

    def _build_header(self):
        frame = tk.Frame(self.root, bg="#111111")
        frame.pack(fill="x", pady=(10,4))
        self.clock_label = tk.Label(frame, text="", font=("Consolas", 28, "bold"), fg="#00d9ff", bg="#111111")
        self.clock_label.pack(side="left", padx=12)
        self.info_label = tk.Label(frame, text="", font=("Segoe UI", 10), fg="#cccccc", bg="#111111")
        self.info_label.pack(side="right", padx=12)

    def _build_main_panes(self):
        main = tk.Frame(self.root, bg="#111111")
        main.pack(fill="both", expand=True, padx=10)

        # Left: tasks
        left = tk.Frame(main, bg="#0f0f0f", bd=1, relief="sunken")
        left.pack(side="left", fill="both", expand=True, padx=(0,8), pady=6)

        # Task controls
        tc = tk.Frame(left, bg="#0f0f0f")
        tc.pack(fill="x", pady=6, padx=6)
        ttk.Button(tc, text="Add Task", command=self.add_task_dialog).pack(side="left", padx=4)
        ttk.Button(tc, text="Edit Task", command=self.edit_task_dialog).pack(side="left", padx=4)
        ttk.Button(tc, text="Delete Task", command=self.delete_task).pack(side="left", padx=4)
        ttk.Button(tc, text="Mark Done", command=self.mark_done).pack(side="left", padx=4)

        # Task list (treeview)
        columns = ("id","title","priority","status","pomodoros")
        self.task_tree = ttk.Treeview(left, columns=columns, show="headings", selectmode="browse")
        self.task_tree.heading("id", text="ID"); self.task_tree.column("id", width=36, anchor="center")
        self.task_tree.heading("title", text="Title"); self.task_tree.column("title", width=240)
        self.task_tree.heading("priority", text="Priority"); self.task_tree.column("priority", width=80, anchor="center")
        self.task_tree.heading("status", text="Status"); self.task_tree.column("status", width=80, anchor="center")
        self.task_tree.heading("pomodoros", text="Pomodoros"); self.task_tree.column("pomodoros", width=80, anchor="center")
        self.task_tree.pack(fill="both", expand=True, padx=6, pady=(0,8))
        self.task_tree.bind("<<TreeviewSelect>>", lambda e: self.on_task_select())

        # Right: Pomodoro & Details
        right = tk.Frame(main, bg="#111111")
        right.pack(side="right", fill="y", padx=(8,0))

        # Big Timer & clock
        self.timer_label = tk.Label(right, text="00:00", font=("Consolas", 48, "bold"), fg="#b8ff2e", bg="#111111")
        self.timer_label.pack(padx=10, pady=(8,6))
        # Session type label
        self.session_label = tk.Label(right, text="Focus", font=("Segoe UI", 14), fg="#ffffff", bg="#111111")
        self.session_label.pack()

        # Control buttons
        btn_frame = tk.Frame(right, bg="#111111")
        btn_frame.pack(pady=8)
        self.btn_start = ttk.Button(btn_frame, text="▶ Start", command=self.start_timer, width=10)
        self.btn_pause = ttk.Button(btn_frame, text="⏸ Pause", command=self.pause_timer, width=10)
        self.btn_reset = ttk.Button(btn_frame, text="🔄 Reset", command=self.reset_timer, width=10)
        self.btn_skip  = ttk.Button(btn_frame, text="⏭ Skip",  command=self.skip_session, width=10)
        self.btn_extend= ttk.Button(btn_frame, text="➕ Extend", command=self.extend_session, width=10)

        self.btn_start.grid(row=0, column=0, padx=4, pady=2)
        self.btn_pause.grid(row=0, column=1, padx=4, pady=2)
        self.btn_reset.grid(row=1, column=0, padx=4, pady=2)
        self.btn_skip.grid(row=1, column=1, padx=4, pady=2)
        self.btn_extend.grid(row=2, column=0, columnspan=2, padx=4, pady=6)

        # Task detail area
        det = tk.LabelFrame(right, text="Selected Task", bg="#111111", fg="#ffffff")
        det.pack(fill="x", padx=8, pady=(12,6))
        self.detail_title = tk.Label(det, text="—", font=("Segoe UI", 12, "bold"), bg="#111111", fg="#e6e6e6")
        self.detail_title.pack(anchor="w", padx=6, pady=(6,0))
        self.detail_meta = tk.Label(det, text="", font=("Segoe UI", 10), bg="#111111", fg="#cfcfcf")
        self.detail_meta.pack(anchor="w", padx=6, pady=(2,6))
        self.detail_notes = tk.Label(det, text="", wraplength=260, justify="left", bg="#111111", fg="#dcdcdc")
        self.detail_notes.pack(anchor="w", padx=6, pady=(0,8))

    def _build_bottom_bar(self):
        frm = tk.Frame(self.root, bg="#0b0b0b")
        frm.pack(fill="x")
        self.bottom_label = tk.Label(frm, text="", font=("Segoe UI", 10), fg="#d0d0d0", bg="#0b0b0b")
        self.bottom_label.pack(side="left", padx=10, pady=6)
        ttk.Button(frm, text="Refresh Tasks", command=self.refresh_task_list).pack(side="right", padx=8, pady=6)

    # -------------------- Core controls --------------------
    def center_window(self):
        self.root.update_idletasks()
        w = self.root.winfo_width()
        h = self.root.winfo_height()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 6
        self.root.geometry(f"+{x}+{y}")

    def update_clock(self):
        self.clock_label.config(text=datetime.now().strftime("%H:%M:%S"))
        self.root.after(1000, self.update_clock)

    def reload_settings(self):
        self.cfg = ensure_config()
        # enforce always_on_top
        self.root.attributes("-topmost", bool(self.cfg.get("always_on_top", False)))
        self.refresh_info()

    def set_session(self, kind: str):
        self.session_type = kind
        if kind == "Focus":
            self.remaining = int(self.cfg.get("focus_minutes", 25)) * 60
        elif kind == "Short Break":
            self.remaining = int(self.cfg.get("short_break", 5)) * 60
        else:
            self.remaining = int(self.cfg.get("long_break", 15)) * 60
        self.start_dt = datetime.now()
        self.session_label.config(text=f"{kind}")
        self.update_timer_label()

    def start_timer(self):
        if not self.running:
            self.running = True
            self.start_dt = datetime.now()
            self.session_label.config(text=f"{self.session_type} — running")
            self._tick()

    def pause_timer(self):
        if self.running:
            self.running = False
            self.session_label.config(text="Paused")

    def reset_timer(self):
        self.running = False
        self.set_session("Focus")

    def extend_session(self):
        extra = simpledialog.askinteger("Extend", "Add minutes:", initialvalue=5, minvalue=1, maxvalue=180)
        if extra:
            self.remaining += int(extra) * 60
            self.update_timer_label()

    def skip_session(self):
        # log partial if running
        if self.running:
            actual = int((datetime.now() - (self.start_dt or datetime.now())).total_seconds())
            planned = self._planned_minutes_for(self.session_type)
            self.db.log_session(self.current_task_id, self.session_type, planned, actual, "skipped")
        self.running = False
        self._advance_session()
        self.start_timer()

    def _tick(self):
        if not self.running:
            return
        if self.remaining > 0:
            self.remaining -= 1
            self.update_timer_label()
            self.root.after(1000, self._tick)
        else:
            # session complete
            actual = int((datetime.now() - (self.start_dt or datetime.now())).total_seconds())
            planned = self._planned_minutes_for(self.session_type)
            # Log session (link to task if present)
            self.db.log_session(self.current_task_id, self.session_type, planned, actual, "completed")
            if self.session_type == "Focus" and self.current_task_id:
                self.db.inc_pomodoro(self.current_task_id)
            notify(self.cfg, f"{self.session_type} complete", "Good job — next step ready.")
            play_sound_threaded(self.cfg)
            self._advance_session()
            self.refresh_task_list()
            self.start_timer()

    def _advance_session(self):
        if self.session_type == "Focus":
            self.cycles += 1
            if self.cycles % int(self.cfg.get("cycles_before_long_break", 4)) == 0:
                self.set_session("Long Break")
            else:
                self.set_session("Short Break")
        else:
            self.set_session("Focus")

    def update_timer_label(self):
        m, s = divmod(max(0, self.remaining), 60)
        self.timer_label.config(text=f"{m:02}:{s:02}")

    def _planned_minutes_for(self, kind):
        return int(self.cfg.get("focus_minutes") if kind == "Focus"
                else self.cfg.get("short_break") if kind == "Short Break"
                else self.cfg.get("long_break"))

    # -------------------- Task CRUD --------------------
    def refresh_task_list(self):
        # clear tree
        for r in self.task_tree.get_children():
            self.task_tree.delete(r)
        rows = self.db.list_tasks(order_by="id DESC")
        for row in rows:
            tid, title, notes, priority, status, pomos, created = row
            self.task_tree.insert("", "end", values=(tid, title, priority, status, pomos))
        self.refresh_info()
        self.clear_task_details()

    def on_task_select(self):
        sel = self.task_tree.selection()
        if not sel:
            self.current_task_id = None
            self.clear_task_details()
            return
        vals = self.task_tree.item(sel[0], "values")
        if not vals:
            self.current_task_id = None
            return
        tid = int(vals[0])
        self.current_task_id = tid
        t = self.db.get_task(tid)
        if t:
            _, title, notes, priority, status, pomos = t
            self.detail_title.config(text=title)
            self.detail_meta.config(text=f"Priority: {priority} | Status: {status} | Pomodoros: {pomos}")
            self.detail_notes.config(text=notes or "—")

    def clear_task_details(self):
        self.detail_title.config(text="—")
        self.detail_meta.config(text="")
        self.detail_notes.config(text="")

    def add_task_dialog(self):
        dlg = TaskDialog(self.root, "Add Task")
        self.root.wait_window(dlg.top)
        if dlg.result:
            title, notes, priority = dlg.result
            self.db.add_task(title, notes, priority)
            self.refresh_task_list()

    def edit_task_dialog(self):
        if not self.current_task_id:
            messagebox.showinfo("Edit Task", "Select a task first.")
            return
        row = self.db.get_task(self.current_task_id)
        if not row:
            messagebox.showerror("Edit Task", "Task not found.")
            return
        _, title, notes, priority, status, pomos = row
        dlg = TaskDialog(self.root, "Edit Task", title=title, notes=notes, priority=priority, status=status)
        self.root.wait_window(dlg.top)
        if dlg.result:
            title, notes, priority, status = dlg.result_full
            self.db.update_task(self.current_task_id, title, notes, priority, status)
            self.refresh_task_list()

    def delete_task(self):
        if not self.current_task_id:
            messagebox.showinfo("Delete Task", "Select a task first.")
            return
        if messagebox.askyesno("Delete Task", "Delete selected task?"):
            self.db.delete_task(self.current_task_id)
            self.current_task_id = None
            self.refresh_task_list()

    def mark_done(self):
        if not self.current_task_id:
            messagebox.showinfo("Mark Done", "Select a task first.")
            return
        t = self.db.get_task(self.current_task_id)
        if not t:
            return
        title = t[1]
        if messagebox.askyesno("Mark Done", f"Mark '{title}' as done?"):
            self.db.update_task(self.current_task_id, title, t[2] or "", t[3], "done")
            self.refresh_task_list()

    # -------------------- Settings UI --------------------
    def open_settings(self):
        top = tk.Toplevel(self.root)
        top.title("Settings")
        top.transient(self.root)
        top.grab_set()
        pad = dict(padx=8, pady=6)

        def labeled_spin(frm, label, val):
            lbl = ttk.Label(frm, text=label, width=22)
            lbl.pack(side="left")
            v = tk.IntVar(value=val)
            sp = ttk.Spinbox(frm, from_=1, to=240, textvariable=v, width=6)
            sp.pack(side="left", padx=6)
            ttk.Label(frm, text="minutes").pack(side="left")
            return v

        f1 = ttk.Frame(top); f1.pack(fill="x", **pad)
        fvar = labeled_spin(f1, "Focus duration", int(self.cfg.get("focus_minutes",25)))
        f2 = ttk.Frame(top); f2.pack(fill="x", **pad)
        svar = labeled_spin(f2, "Short break", int(self.cfg.get("short_break",5)))
        f3 = ttk.Frame(top); f3.pack(fill="x", **pad)
        lvar = labeled_spin(f3, "Long break", int(self.cfg.get("long_break",15)))

        cfrm = ttk.Frame(top); cfrm.pack(fill="x", **pad)
        ttk.Label(cfrm, text="Cycles before long break", width=22).pack(side="left")
        cycles_var = tk.IntVar(value=int(self.cfg.get("cycles_before_long_break",4)))
        ttk.Spinbox(cfrm, from_=1, to=12, textvariable=cycles_var, width=6).pack(side="left")

        tog = ttk.Frame(top); tog.pack(fill="x", **pad)
        notif_var = tk.BooleanVar(value=bool(self.cfg.get("use_notifications", True)))
        sound_var = tk.BooleanVar(value=bool(self.cfg.get("use_sound", True)))
        aot_var   = tk.BooleanVar(value=bool(self.cfg.get("always_on_top", False)))
        ttk.Checkbutton(tog, text="Notifications", variable=notif_var).grid(row=0, column=0, padx=6)
        ttk.Checkbutton(tog, text="Sound", variable=sound_var).grid(row=0, column=1, padx=6)
        ttk.Checkbutton(tog, text="Always on top", variable=aot_var).grid(row=0, column=2, padx=6)

        # sound path
        spf = ttk.Frame(top); spf.pack(fill="x", **pad)
        ttk.Label(spf, text="Sound file", width=22).pack(side="left")
        sp_var = tk.StringVar(value=self.cfg.get("sound_path",""))
        ent = ttk.Entry(spf, textvariable=sp_var, width=36)
        ent.pack(side="left", padx=6)
        def browse_sound():
            p = filedialog.askopenfilename(title="Select sound", filetypes=[("Audio","*.mp3 *.wav"),("All","*.*")], initialdir=USER_DIR)
            if p: sp_var.set(p)
        ttk.Button(spf, text="Browse", command=browse_sound).pack(side="left", padx=6)

        act = ttk.Frame(top); act.pack(fill="x", **pad)
        def on_save():
            self.cfg["focus_minutes"] = int(fvar.get())
            self.cfg["short_break"] = int(svar.get())
            self.cfg["long_break"] = int(lvar.get())
            self.cfg["cycles_before_long_break"] = int(cycles_var.get())
            self.cfg["use_notifications"] = bool(notif_var.get())
            self.cfg["use_sound"] = bool(sound_var.get())
            self.cfg["always_on_top"] = bool(aot_var.get())
            self.cfg["sound_path"] = sp_var.get()
            save_config(self.cfg)
            self.reload_settings()
            messagebox.showinfo("Saved", "Settings updated.")
            top.destroy()
        ttk.Button(act, text="Save", command=on_save).pack(side="right", padx=6)
        ttk.Button(act, text="Cancel", command=top.destroy).pack(side="right")

    # -------------------- Info / stats --------------------
    def refresh_info(self):
        # counts
        rows = self.db.list_tasks(order_by="id")
        total = len(rows)
        done = sum(1 for r in rows if r[4] == "done")
        cycles_today = sum(1 for s in self.db.sessions_today() if s[0].lower()=="focus")
        focus_secs_today = sum(int(s[2]) for s in self.db.sessions_today() if s[0].lower()=="focus")
        info = f"Tasks: {total} | Done: {done} | Pomodoros today: {cycles_today} | Focus today: {fmt_hms(focus_secs_today)}"
        self.bottom_label.config(text=info)

    def quit_app(self):
        if self.running and self.start_dt:
            actual = int((datetime.now() - self.start_dt).total_seconds())
            planned = self._planned_minutes_for(self.session_type)
            self.db.log_session(self.current_task_id, self.session_type, planned, actual, "quit")
        try:
            self.db.close()
        except Exception:
            pass
        self.root.destroy()

# -------------------- Task dialog --------------------
class TaskDialog:
    def __init__(self, parent, title, title_val="", notes="", priority="Normal", status="todo"):
        self.result = None
        self.result_full = None
        top = self.top = tk.Toplevel(parent)
        top.title(title)
        top.transient(parent)
        top.grab_set()
        pad = dict(padx=8, pady=6)

        ttk.Label(top, text="Title:").pack(anchor="w", **pad)
        self.ent_title = ttk.Entry(top, width=50)
        self.ent_title.pack(fill="x", padx=8)
        self.ent_title.insert(0, title_val)

        ttk.Label(top, text="Notes:").pack(anchor="w", **pad)
        self.txt_notes = tk.Text(top, height=6, width=50)
        self.txt_notes.pack(padx=8); self.txt_notes.insert("1.0", notes)

        frm = ttk.Frame(top); frm.pack(fill="x", **pad)
        ttk.Label(frm, text="Priority:", width=12).pack(side="left")
        self.pr_var = tk.StringVar(value=priority)
        ttk.Combobox(frm, values=["Low", "Normal", "High"], textvariable=self.pr_var, width=12).pack(side="left", padx=6)
        ttk.Label(frm, text="Status:", width=8).pack(side="left", padx=(12,0))
        self.st_var = tk.StringVar(value=status)
        ttk.Combobox(frm, values=["todo", "in-progress", "done"], textvariable=self.st_var, width=12).pack(side="left", padx=6)

        act = ttk.Frame(top); act.pack(fill="x", **pad)
        ttk.Button(act, text="Save", command=self.on_save).pack(side="right", padx=6)
        ttk.Button(act, text="Cancel", command=top.destroy).pack(side="right")

    def on_save(self):
        title = self.ent_title.get().strip()
        notes = self.txt_notes.get("1.0", "end").strip()
        if not title:
            messagebox.showwarning("Task", "Title is required.")
            return
        priority = self.pr_var.get()
        status = self.st_var.get()
        # result: for add we return (title, notes, priority)
        # for edit we return full (title, notes, priority, status)
        self.result = (title, notes, priority)
        self.result_full = (title, notes, priority, status)
        self.top.destroy()

# -------------------- Entrypoint --------------------
def main():
    root = tk.Tk()
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except Exception:
        pass
    app = SpartanTasksPomodoroApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()
