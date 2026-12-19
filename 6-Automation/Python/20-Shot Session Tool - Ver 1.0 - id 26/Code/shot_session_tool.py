"""
Shot / Session Log Builder
--------------------------
1) Choose the database file (.accdb / .mdb via pyodbc, or .db / .sqlite)
2) Choose a table  -> schema + data preview are shown
3) Create shots; every shot can have many sessions
4) The log text (in your exact format) is generated and can be copied / saved

The database is opened READ-ONLY, nothing is ever written to it.
Shots/sessions are saved in a small JSON file next to the database.

Requirements:  pip install pyodbc      (only for .accdb/.mdb, Windows)
               + Microsoft Access Database Engine (same bitness as Python)
"""
import calendar
import json
import re
import sqlite3
import tkinter as tk
from datetime import date, datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import pyodbc
except ImportError:
    pyodbc = None

DT_FORMATS = ["%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M %p", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M"]
RESULTS = ["Success", "Failed", "Partial", "Cancelled"]
PERSONS_TABLE_HINT = "persons"      # table name searched for the people list
PERSON_ID_COL = "ID"
PERSON_NAME_COL = "Name_En"
PEOPLE_FILE = Path.home() / ".shot_session_people.json"   # remembered AssignedTo / AssignedBy


def load_people():
    try:
        data = json.loads(PEOPLE_FILE.read_text(encoding="utf-8"))
        return [x for x in data if isinstance(x, str)]
    except Exception:
        return []


def save_people(people):
    try:
        PEOPLE_FILE.write_text(json.dumps(people, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# ----------------------------------------------------------------- helpers
def parse_dt(text):
    text = " ".join(text.split())
    for f in DT_FORMATS:
        try:
            return datetime.strptime(text, f)
        except ValueError:
            pass
    raise ValueError(f"Cannot read date/time: '{text}'\nUse e.g.  7/11/2026 1:00:00 PM")


def fmt_dt(dt):
    return f"{dt.month}/{dt.day}/{dt.year} {dt.hour % 12 or 12}:{dt:%M:%S} {'AM' if dt.hour < 12 else 'PM'}"


def fmt_date(d):
    return f"{d.month}/{d.day}/{d.year}" if d else ""


def cell_text(v):
    return "" if v is None else str(v)


def to_date(v):
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    token = str(v).strip().split(" ")[0].split("T")[0]
    for f in ("%m/%d/%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(token, f).date()
        except ValueError:
            pass
    return None


def fmt_duration(start, end):
    minutes = int((end - start).total_seconds() // 60)
    return f"{minutes // 60}h {minutes % 60:02d}m"


def parse_ranges(text):
    out = []
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        if ":" in part:
            a, b = part.split(":", 1)
            out.append((int(a), int(b)))
        else:
            out.append((int(part), int(part)))
    if not out:
        raise ValueError("ID range is empty (example: 73:88)")
    return out


def compress_ids(ids):
    ids = sorted(set(ids))
    parts, start, prev = [], None, None
    for i in ids:
        if start is None:
            start = prev = i
        elif i == prev + 1:
            prev = i
        else:
            parts.append((start, prev))
            start = prev = i
    if start is not None:
        parts.append((start, prev))
    return ",".join(str(a) if a == b else f"{a}:{b}" for a, b in parts)


def person_text(person):
    return (f"[Data Path: Persons Table -> ID Column: {person['id']}, "
            f"{PERSON_NAME_COL} Column: {person['name']}]")


def split_person(text):
    m = re.match(r"\s*(\d+)\s*-\s*(.+?)\s*$", text)
    if not m:
        raise ValueError("Person must look like:  1 - Motasem Essam")
    return {"id": int(m.group(1)), "name": m.group(2)}


# ---------------------------------------------------------------- database
class DB:
    def __init__(self, path):
        self.path = Path(path)
        ext = self.path.suffix.lower()
        if ext in (".accdb", ".mdb"):
            if pyodbc is None:
                raise RuntimeError("pyodbc is not installed.\nRun:  pip install pyodbc")
            self.kind = "access"
            self.con = pyodbc.connect(
                r"DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};"
                f"DBQ={self.path};", readonly=True)
        else:
            self.kind = "sqlite"
            self.con = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)

    def tables(self):
        cur = self.con.cursor()
        if self.kind == "access":
            return sorted(r.table_name for r in cur.tables(tableType="TABLE"))
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        return sorted(r[0] for r in cur.fetchall())

    def columns(self, table):
        cur = self.con.cursor()
        if self.kind == "access":
            return [(r.column_name, r.type_name) for r in cur.columns(table=table)]
        cur.execute(f"PRAGMA table_info([{table}])")
        return [(r[1], r[2] or "") for r in cur.fetchall()]

    def rows(self, table, limit=2000):
        cur = self.con.cursor()
        cur.execute(f"SELECT * FROM [{table}]")
        names = [d[0] for d in cur.description]
        return names, [tuple(r) for r in cur.fetchmany(limit)]

    def count(self, table, id_col, ranges, status_col=None, status_val=None):
        cond = " OR ".join(f"([{id_col}] BETWEEN ? AND ?)" for _ in ranges)
        params = [v for r in ranges for v in r]
        sql = f"SELECT COUNT(*) FROM [{table}] WHERE ({cond})"
        if status_col and status_val:
            sql += f" AND [{status_col}] = ?"
            params.append(status_val)
        cur = self.con.cursor()
        cur.execute(sql, params)
        return int(cur.fetchone()[0])

    def column_values(self, table, id_col, col):
        cur = self.con.cursor()
        cur.execute(f"SELECT [{id_col}], [{col}] FROM [{table}]")
        return [(int(r[0]), r[1]) for r in cur.fetchall()]

    def persons(self):
        try:
            name = next(t for t in self.tables() if PERSONS_TABLE_HINT in t.lower())
            cur = self.con.cursor()
            cur.execute(f"SELECT [{PERSON_ID_COL}], [{PERSON_NAME_COL}] FROM [{name}] "
                        f"ORDER BY [{PERSON_ID_COL}]")
            return [f"{r[0]} - {r[1]}" for r in cur.fetchall()]
        except Exception:
            return []



# ------------------------------------------------------ date/time picker
class DateTimePopup(tk.Toplevel):
    """Calendar + time chooser. Result: datetime or None."""

    def __init__(self, parent, cur, with_time=True):
        super().__init__(parent)
        self.title("Pick date & time" if with_time else "Pick date")
        self.transient(parent)
        self.resizable(False, False)
        self.result = None
        self.year, self.month, self.day = cur.year, cur.month, cur.day

        head = ttk.Frame(self)
        head.pack(pady=6)
        ttk.Button(head, text="«", width=3, command=lambda: self.shift(-12)).pack(side="left")
        ttk.Button(head, text="‹", width=3, command=lambda: self.shift(-1)).pack(side="left")
        self.title_lbl = ttk.Label(head, width=18, anchor="center", font=("Segoe UI", 10, "bold"))
        self.title_lbl.pack(side="left", padx=4)
        ttk.Button(head, text="›", width=3, command=lambda: self.shift(1)).pack(side="left")
        ttk.Button(head, text="»", width=3, command=lambda: self.shift(12)).pack(side="left")

        self.days = ttk.Frame(self)
        self.days.pack(padx=8)

        t = ttk.Frame(self)
        t.pack(pady=8)
        self.h = tk.StringVar(value=str(cur.hour % 12 or 12))
        self.m = tk.StringVar(value=f"{cur.minute:02d}")
        self.s = tk.StringVar(value=f"{cur.second:02d}")
        self.ap = tk.StringVar(value="AM" if cur.hour < 12 else "PM")
        ttk.Label(t, text="Time:").pack(side="left", padx=4)
        ttk.Spinbox(t, from_=1, to=12, width=3, wrap=True, textvariable=self.h).pack(side="left")
        ttk.Label(t, text=":").pack(side="left")
        ttk.Spinbox(t, from_=0, to=59, width=3, wrap=True, format="%02.0f", textvariable=self.m).pack(side="left")
        ttk.Label(t, text=":").pack(side="left")
        ttk.Spinbox(t, from_=0, to=59, width=3, wrap=True, format="%02.0f", textvariable=self.s).pack(side="left")
        ttk.Combobox(t, values=["AM", "PM"], width=4, state="readonly",
                     textvariable=self.ap).pack(side="left", padx=6)

        if not with_time:
            t.pack_forget()
        b = ttk.Frame(self)
        b.pack(pady=(0, 8))
        ttk.Button(b, text="OK", command=self.ok).pack(side="left", padx=6)
        ttk.Button(b, text="Cancel", command=self.destroy).pack(side="left", padx=6)

        self.draw()
        self.grab_set()
        self.wait_window()

    def shift(self, months):
        idx = self.year * 12 + (self.month - 1) + months
        self.year, self.month = idx // 12, idx % 12 + 1
        self.day = min(self.day, calendar.monthrange(self.year, self.month)[1])
        self.draw()

    def choose(self, day):
        self.day = day
        self.draw()

    def draw(self):
        for w in self.days.winfo_children():
            w.destroy()
        self.title_lbl.config(text=f"{calendar.month_name[self.month]} {self.year}")
        for c, name in enumerate(["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"]):
            ttk.Label(self.days, text=name, width=4, anchor="center").grid(row=0, column=c)
        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(self.year, self.month)
        for r, week in enumerate(weeks, start=1):
            for c, d in enumerate(week):
                if d == 0:
                    continue
                sel = d == self.day
                tk.Button(self.days, text=str(d), width=3, relief="sunken" if sel else "flat",
                          bg="#2f6fed" if sel else "#f0f0f0", fg="white" if sel else "black",
                          command=lambda d=d: self.choose(d)).grid(row=r, column=c, padx=1, pady=1)

    def ok(self):
        try:
            hour = int(self.h.get()) % 12 + (12 if self.ap.get() == "PM" else 0)
            self.result = datetime(self.year, self.month, self.day, hour,
                                   int(self.m.get()), int(self.s.get()))
        except ValueError:
            messagebox.showerror("Time", "Hour, minute and second must be valid numbers.", parent=self)
            return
        self.destroy()


class TimeField(ttk.Frame):
    """Time-only chooser: hour, minute, AM/PM (+ Now)."""

    def __init__(self, parent, on_change):
        super().__init__(parent)
        self.h, self.m, self.ap = tk.StringVar(value="1"), tk.StringVar(value="00"), tk.StringVar(value="PM")
        self.sp_h = ttk.Spinbox(self, from_=1, to=12, width=3, wrap=True, textvariable=self.h)
        self.sp_m = ttk.Spinbox(self, from_=0, to=59, width=3, wrap=True, format="%02.0f", textvariable=self.m)
        self.cb = ttk.Combobox(self, values=["AM", "PM"], width=4, state="readonly", textvariable=self.ap)
        self.now_btn = ttk.Button(self, text="Now", width=5, command=lambda: self.set(datetime.now()))
        self.sp_h.pack(side="left")
        ttk.Label(self, text=":").pack(side="left")
        self.sp_m.pack(side="left")
        self.cb.pack(side="left", padx=4)
        self.now_btn.pack(side="left", padx=3)
        for var in (self.h, self.m, self.ap):
            var.trace_add("write", lambda *_: on_change())

    def set(self, dt):
        self.h.set(str(dt.hour % 12 or 12))
        self.m.set(f"{dt.minute:02d}")
        self.ap.set("AM" if dt.hour < 12 else "PM")

    def hm(self):
        hour, minute = int(self.h.get()), int(self.m.get())
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            raise ValueError("Hour must be 1-12 and minute 0-59.")
        return hour % 12 + (12 if self.ap.get() == "PM" else 0), minute

    def set_enabled(self, enabled):
        self.sp_h.config(state="normal" if enabled else "disabled")
        self.sp_m.config(state="normal" if enabled else "disabled")
        self.cb.config(state="readonly" if enabled else "disabled")
        self.now_btn.config(state="normal" if enabled else "disabled")


# ------------------------------------------------------------ session form
class SessionDialog(tk.Toplevel):
    def __init__(self, app, data):
        super().__init__(app.root)
        self.app, self.result = app, None
        self.title("Session")
        self.transient(app.root)
        self.geometry("1200x850")
        self.minsize(900, 650)
        self.resizable(True, True)
        self.columnconfigure(1, weight=1)
        self.columnconfigure(2, weight=1)
        persons = app.people_choices()
        col_names = [c for c, _ in app.columns]

        keys = ["shot", "session", "result", "start", "end", "to", "by",
                "range", "status_col", "status_val", "total"]
        self.v = {k: tk.StringVar(value=str(data.get(k, ""))) for k in keys}
        self.mode = tk.StringVar(value="pick")
        self.sdate = tk.StringVar()
        self.summary = tk.StringVar()
        self.dh, self.dm = tk.StringVar(value="1"), tk.StringVar(value="00")
        self.pick_col = tk.StringVar(value=data.get("picker_field", ""))
        self.pick_val = tk.StringVar(value=data.get("picker_value", ""))
        self.limit = tk.StringVar()
        self.field_map, self.store_date_map, self.found = {}, {}, []
        self.found_dates = {}
        self.topic_name_map, self.subfield_name_map = {}, {}

        r = 0

        def label(text, row):
            ttk.Label(self, text=text).grid(row=row, column=0, sticky="w", padx=8, pady=3)

        def entry(key, row, width=40):
            w = ttk.Entry(self, textvariable=self.v[key], width=width)
            w.grid(row=row, column=1, columnspan=2, padx=4, pady=3, sticky="w")
            return w

        label("Shot number", r); entry("shot", r); r += 1
        label("Session number", r); entry("session", r); r += 1
        label("Result", r)
        ttk.Combobox(self, textvariable=self.v["result"], values=RESULTS, state="readonly",
                     width=38).grid(row=r, column=1, columnspan=2, padx=4, pady=3, sticky="w")
        r += 1

        # ================= STEP 1: choose IDs =================
        box = ttk.LabelFrame(self, text="Step 1 - Choose IDs by field value")
        box.grid(row=r, column=0, columnspan=3, padx=8, pady=6, sticky="nsew")
        self.rowconfigure(r, weight=1)
        box.rowconfigure(2, weight=1)
        opt_cols = [""] + col_names
        ttk.Label(box, text="Field").grid(row=0, column=0, padx=4, pady=3, sticky="w")
        cb = ttk.Combobox(box, textvariable=self.pick_col, values=opt_cols, state="readonly", width=22)
        cb.grid(row=0, column=1, padx=4)
        cb.bind("<<ComboboxSelected>>", self.load_field_values)
        ttk.Label(box, text="Value").grid(row=0, column=2, padx=4, sticky="w")
        self.val_combo = ttk.Combobox(box, textvariable=self.pick_val, state="readonly", width=22)
        self.val_combo.grid(row=0, column=3, padx=4)
        self.val_combo.bind("<<ComboboxSelected>>", self.find_ids)

        ttk.Label(box, text="Only inside IDs (optional)").grid(row=1, column=0, columnspan=2,
                                                               padx=4, pady=3, sticky="w")
        ttk.Entry(box, textvariable=self.limit, width=16).grid(row=1, column=2, padx=4, sticky="w")
        ttk.Button(box, text="Find IDs", command=self.find_ids).grid(row=1, column=3, padx=4, sticky="e")

        lf = ttk.Frame(box)
        lf.grid(row=2, column=0, columnspan=4, padx=4, pady=4, sticky="nsew")
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.found_list = ttk.Treeview(
            lf, columns=("id", "topic", "date", "field", "subfield"),
            show="headings", selectmode="extended", height=8)
        for column, title, width, minimum in (
                ("id", "ID", 70, 55),
                ("topic", "TopicName", 240, 120),
                ("date", "StoreDate", 110, 95),
                ("field", "Field", 180, 100),
                ("subfield", "SubFieldName", 300, 150)):
            self.found_list.heading(column, text=title)
            self.found_list.column(column, width=width, minwidth=minimum,
                                   anchor="center" if column in ("id", "date") else "w",
                                   stretch=column not in ("id", "date"))
        self.found_list.grid(row=0, column=0, sticky="nsew")
        self.found_list.bind("<MouseWheel>", self.scroll_found_vertical)
        self.found_list.bind("<Button-4>", self.scroll_found_vertical)
        self.found_list.bind("<Button-5>", self.scroll_found_vertical)
        yscroll = ttk.Scrollbar(lf, orient="vertical", command=self.found_list.yview)
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll = ttk.Scrollbar(lf, orient="horizontal", command=self.found_list.xview)
        xscroll.grid(row=1, column=0, sticky="ew")
        self.found_list.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)

        bf = ttk.Frame(box)
        bf.grid(row=3, column=0, columnspan=4, pady=(0, 4))
        ttk.Button(bf, text="Select date group", command=self.select_all_in_date_group
                   ).pack(side="left", padx=4)
        ttk.Button(bf, text="Select none", command=self.clear_found_selection
                   ).pack(side="left", padx=4)
        ttk.Button(bf, text="Use selected IDs", command=self.use_selected).pack(side="left", padx=4)
        self.found_lbl = ttk.Label(bf, text="")
        self.found_lbl.pack(side="left", padx=8)
        r += 1

        label("ID range  (73:88  or  73:88,95)", r); entry("range", r); r += 1
        label("Status column", r)
        ttk.Combobox(self, textvariable=self.v["status_col"], values=col_names, width=38
                     ).grid(row=r, column=1, columnspan=2, padx=4, pady=3, sticky="w")
        r += 1
        label("Status value", r); entry("status_val", r); r += 1
        label("Total rows", r)
        ttk.Entry(self, textvariable=self.v["total"], width=14).grid(row=r, column=1, padx=4, sticky="w")
        ttk.Button(self, text="Count from DB", command=self.recount).grid(row=r, column=2, padx=4, sticky="w")
        r += 1

        # ================= STEP 2: time =================
        tbox = ttk.LabelFrame(self, text="Step 2 - Time")
        tbox.grid(row=r, column=0, columnspan=3, padx=8, pady=6, sticky="ew")
        tr = 0
        ttk.Label(tbox, text="Date").grid(row=tr, column=0, sticky="w", padx=6, pady=3)
        df = ttk.Frame(tbox)
        df.grid(row=tr, column=1, sticky="w")
        ttk.Entry(df, textvariable=self.sdate, width=14, state="readonly").pack(side="left")
        ttk.Button(df, text="Pick...", width=7, command=self.pick_session_date).pack(side="left", padx=4)
        ttk.Label(df, text="(from selected IDs' StoreDate; Pick to change)").pack(side="left")
        tr += 1

        ttk.Label(tbox, text="Start time").grid(row=tr, column=0, sticky="w", padx=6, pady=3)
        self.t_start = TimeField(tbox, self.update_times)
        self.t_start.grid(row=tr, column=1, sticky="w")
        tr += 1

        ttk.Label(tbox, text="End is set by").grid(row=tr, column=0, sticky="w", padx=6, pady=3)
        mf = ttk.Frame(tbox)
        mf.grid(row=tr, column=1, sticky="w")
        ttk.Radiobutton(mf, text="Start + interval", value="interval", variable=self.mode,
                        command=self.mode_changed).pack(side="left")
        ttk.Radiobutton(mf, text="Picking End time", value="pick", variable=self.mode,
                        command=self.mode_changed).pack(side="left", padx=10)
        tr += 1

        ttk.Label(tbox, text="Interval").grid(row=tr, column=0, sticky="w", padx=6, pady=3)
        iv = ttk.Frame(tbox)
        iv.grid(row=tr, column=1, sticky="w")
        self.sp_h = ttk.Spinbox(iv, from_=0, to=99, width=4, wrap=True, textvariable=self.dh)
        self.sp_m = ttk.Spinbox(iv, from_=0, to=59, increment=5, width=4, wrap=True,
                                format="%02.0f", textvariable=self.dm)
        self.sp_h.pack(side="left"); ttk.Label(iv, text="h  ").pack(side="left")
        self.sp_m.pack(side="left"); ttk.Label(iv, text="m").pack(side="left")
        tr += 1

        ttk.Label(tbox, text="End time").grid(row=tr, column=0, sticky="w", padx=6, pady=3)
        self.t_end = TimeField(tbox, self.update_times)
        self.t_end.grid(row=tr, column=1, sticky="w")
        tr += 1

        ttk.Label(tbox, text="Logged as").grid(row=tr, column=0, sticky="w", padx=6, pady=3)
        ttk.Entry(tbox, textvariable=self.summary, width=62, state="readonly"
                  ).grid(row=tr, column=1, sticky="w", pady=3)
        r += 1

        # existing session -> fill the time widgets
        try:
            st, en = parse_dt(self.v["start"].get()), parse_dt(self.v["end"].get())
            self.sdate.set(fmt_date(st.date()))
            self.t_start.set(st)
            self.t_end.set(en)
            secs = (en - st).total_seconds()
            self.dh.set(str(int(secs // 3600)))
            self.dm.set(f"{int(secs % 3600 // 60):02d}")
        except ValueError:
            self.t_start.set(datetime(2000, 1, 1, 13, 0))
            self.t_end.set(datetime(2000, 1, 1, 14, 0))
        for var in (self.dh, self.dm, self.sdate):
            var.trace_add("write", lambda *_: self.update_times())
        self.mode.set("interval" if not self.v["start"].get() else "pick")
        self.mode_changed()

        # ---- people
        self.person_combos = []
        for text, key in (("Assigned To  (ID - Name)", "to"), ("Assigned By  (ID - Name)", "by")):
            label(text, r)
            pcb = ttk.Combobox(self, textvariable=self.v[key], values=persons, width=32)
            pcb.grid(row=r, column=1, padx=4, pady=3, sticky="w")
            ttk.Button(self, text="Forget", width=7,
                       command=lambda k=key: self.forget(k)).grid(row=r, column=2, padx=4, sticky="w")
            self.person_combos.append(pcb)
            r += 1

        btns = ttk.Frame(self)
        btns.grid(row=r, column=0, columnspan=3, pady=10)
        ttk.Button(btns, text="OK", command=self.ok).pack(side="left", padx=6)
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="left", padx=6)

        if self.pick_col.get():
            self.load_field_values()
            if self.field_map and self.pick_val.get():
                self.find_ids()
        self.grab_set()
        self.wait_window()

    # ---- remembered people
    def forget(self, key):
        text = self.v[key].get().strip()
        if text in self.app.saved_people:
            self.app.saved_people.remove(text)
            save_people(self.app.saved_people)
        choices = self.app.people_choices()
        for pcb in self.person_combos:
            pcb["values"] = choices
        self.v[key].set("")

    # ---- time helpers
    def pick_session_date(self):
        try:
            cur = datetime.strptime(self.sdate.get(), "%m/%d/%Y")
        except ValueError:
            cur = datetime.now()
        dlg = DateTimePopup(self, cur, with_time=False)
        if dlg.result:
            self.sdate.set(fmt_date(dlg.result.date()))

    def mode_changed(self):
        interval = self.mode.get() == "interval"
        self.t_end.set_enabled(not interval)
        for sp in (self.sp_h, self.sp_m):
            sp.config(state="normal" if interval else "disabled")
        self.update_times()

    def update_times(self, *_):
        if getattr(self, "_busy", False):
            return
        try:
            day = datetime.strptime(self.sdate.get(), "%m/%d/%Y")
            h, m = self.t_start.hm()
            start = day.replace(hour=h, minute=m)
            if self.mode.get() == "interval":
                end = start + timedelta(hours=int(self.dh.get()), minutes=int(self.dm.get()))
            else:
                eh, em = self.t_end.hm()
                end = day.replace(hour=eh, minute=em)
        except (ValueError, AttributeError):
            self.summary.set("")
            return
        self.v["start"].set(fmt_dt(start))
        self.v["end"].set(fmt_dt(end))
        if self.mode.get() == "interval":
            self._busy = True           # t_end.set() fires its own change callbacks
            try:
                self.t_end.set(end)
            finally:
                self._busy = False
        self.summary.set(f"{fmt_dt(start)} -> {fmt_dt(end)}"
                         + (f"   ({fmt_duration(start, end)})" if end > start else "   (end is not after start!)"))

    # ---- id picker helpers
    def fetch_map(self, col):
        try:
            return dict(self.app.column_values(col))
        except Exception as e:
            messagebox.showerror("Cannot read field", str(e), parent=self)
            return {}

    def scroll_found_vertical(self, event):
        if event.num == 4:
            amount = -1
        elif event.num == 5:
            amount = 1
        else:
            amount = -1 if event.delta > 0 else 1
        self.found_list.yview_scroll(amount, "units")
        return "break"

    def load_field_values(self, *_):
        col = self.pick_col.get()
        previous_value = self.pick_val.get()
        self.field_map = self.fetch_map(col) if col else {}
        vals = sorted({cell_text(v) for v in self.field_map.values()})
        self.val_combo["values"] = vals
        self.pick_val.set(previous_value if previous_value in vals else (vals[0] if vals else ""))
        self.found_list.heading("field", text=col or "Field")

    def find_ids(self):
        fcol = self.pick_col.get()
        limit_text = self.limit.get().strip()
        if not (fcol or limit_text):
            messagebox.showinfo("Choose IDs", "Choose a field value or an ID limit first.",
                                parent=self)
            return
        try:
            limit = parse_ranges(limit_text) if limit_text else None
            if fcol:
                universe = self.field_map.keys()
            else:
                universe = [i for i, _ in self.app.column_values(self.app.idcol_var.get())]
            used_ranges = self.app.used_id_ranges(
                int(self.v["shot"].get()), int(self.v["session"].get()))
            self.store_date_map = self.fetch_map("StoreDate")
            if not self.store_date_map:
                messagebox.showerror("Choose IDs", "The selected table has no readable StoreDate values.",
                                     parent=self)
                return
            available_columns = {name for name, _ in self.app.columns}
            self.topic_name_map = self.fetch_map("TopicName") if "TopicName" in available_columns else {}
            self.subfield_name_map = self.fetch_map("SubFieldName") if "SubFieldName" in available_columns else {}
        except Exception as e:
            messagebox.showerror("Choose IDs", str(e), parent=self)
            return
        matching = []
        for i in sorted(universe):
            if limit and not any(a <= i <= b for a, b in limit):
                continue
            if fcol and cell_text(self.field_map.get(i)) != self.pick_val.get():
                continue
            if any(min(a, b) <= i <= max(a, b) for a, b in used_ranges):
                continue
            matching.append(i)
        undated = [i for i in matching if not to_date(self.store_date_map.get(i))]
        found = [i for i in matching if to_date(self.store_date_map.get(i))]
        found.sort(key=lambda i: (to_date(self.store_date_map[i]), i))
        self.found = found
        self.found_dates = {i: to_date(self.store_date_map[i]) for i in found}
        existing_items = self.found_list.get_children()
        if existing_items:
            self.found_list.delete(*existing_items)
        for i in found:
            field_value = cell_text(self.field_map.get(i)) if fcol else ""
            self.found_list.insert(
                "", "end", iid=str(i),
                values=(i, cell_text(self.topic_name_map.get(i)),
                        fmt_date(self.found_dates[i]), field_value,
                        cell_text(self.subfield_name_map.get(i))))
        if found:
            first_date = self.found_dates[found[0]]
            self.found_list.selection_set(
                *(str(i) for i in found if self.found_dates[i] == first_date))
        groups = len(set(self.found_dates.values()))
        self.found_lbl.config(
            text=f"{len(found)} found in {groups} StoreDate groups; select IDs from one date")
        if undated:
            messagebox.showwarning(
                "Choose IDs",
                f"{len(undated)} matching IDs have no readable StoreDate and were omitted.",
                parent=self)
        if not found:
            if not undated:
                messagebox.showinfo("Choose IDs", "No unused rows match.", parent=self)

    def select_all_in_date_group(self):
        selected = self.found_list.selection()
        date_group = self.found_dates[int(selected[0])] if selected else (
            self.found_dates[self.found[0]] if self.found else None)
        self.clear_found_selection()
        if date_group is None:
            return
        date_group_ids = [str(i) for i in self.found if self.found_dates[i] == date_group]
        if date_group_ids:
            self.found_list.selection_set(*date_group_ids)

    def clear_found_selection(self):
        selected = self.found_list.selection()
        if selected:
            self.found_list.selection_remove(*selected)

    def use_selected(self):
        ids = [int(item) for item in self.found_list.selection()]
        if not ids:
            messagebox.showinfo("Choose IDs", "Click Find IDs, then select at least one ID.", parent=self)
            return
        dates = {self.found_dates[i] for i in ids}
        if len(dates) != 1:
            messagebox.showerror("Choose IDs", "Select IDs from one StoreDate group per session.", parent=self)
            return
        self.v["range"].set(compress_ids(ids))
        self.v["total"].set(str(len(ids)))
        self.sdate.set(fmt_date(next(iter(dates))))
        if self.pick_col.get():
            self.v["status_col"].set(self.pick_col.get())
            self.v["status_val"].set(self.pick_val.get())
        else:
            self.v["status_col"].set("")
            self.v["status_val"].set("")
        self.found_lbl.config(text=f"{len(ids)} IDs used -> {self.v['range'].get()}")

    def recount(self):
        try:
            n = self.app.count_rows(self.v["range"].get(), self.v["status_col"].get(),
                                    self.v["status_val"].get())
            self.v["total"].set(str(n))
        except Exception as e:
            messagebox.showerror("Count failed", str(e), parent=self)

    def ok(self):
        self.update_times()
        v = {k: x.get().strip() for k, x in self.v.items()}
        try:
            shot, session = int(v["shot"]), int(v["session"])
            if not self.sdate.get():
                raise ValueError("Choose the session date with Pick...")
            st, en = parse_dt(v["start"]), parse_dt(v["end"])
            if en <= st:
                raise ValueError("End must be after Start.")
            to, by = split_person(v["to"]), split_person(v["by"])
            ranges = parse_ranges(v["range"])
            used_ranges = self.app.used_id_ranges(shot, session)
            if any(max(min(a, b), min(c, d)) <= min(max(a, b), max(c, d))
                   for a, b in ranges for c, d in used_ranges):
                raise ValueError("One or more IDs are already used by another session in this shot.")
            if not v["total"]:
                self.recount()
                v["total"] = self.v["total"].get().strip()
            total = int(v["total"])
        except Exception as e:
            messagebox.showerror("Check the form", str(e), parent=self)
            return
        self.app.remember_person(to)
        self.app.remember_person(by)
        self.result = {
            "shot": shot, "session": session, "result": v["result"] or "Success",
            "start": fmt_dt(st), "end": fmt_dt(en), "to": to, "by": by,
            "range": v["range"], "status_col": v["status_col"],
            "status_val": v["status_val"], "total": total,
            "picker_field": self.pick_col.get().strip(),
            "picker_value": self.pick_val.get().strip(),
        }
        self.destroy()


# --------------------------------------------------------------------- app
class App:
    def __init__(self, root):
        self.root = root
        root.title("Shot / Session Log Builder")
        root.geometry("1500x820")
        self.db = None
        self.table = None
        self.columns = []
        self.persons = []           # from the database Persons table
        self.saved_people = load_people()   # typed before, remembered
        self.sessions = []          # list of dicts
        self.build_ui()

    # ---------- UI
    def build_ui(self):
        top = ttk.LabelFrame(self.root, text="1) Database  ->  2) Table")
        top.pack(fill="x", padx=8, pady=6)
        self.path_var = tk.StringVar()
        self.table_var = tk.StringVar()
        self.dbname_var = tk.StringVar()
        self.tname_var = tk.StringVar()
        self.idcol_var = tk.StringVar(value="ID")

        ttk.Label(top, text="Database file").grid(row=0, column=0, padx=6, pady=4, sticky="w")
        ttk.Entry(top, textvariable=self.path_var, width=70).grid(row=0, column=1, padx=4)
        ttk.Button(top, text="Browse...", command=self.browse).grid(row=0, column=2, padx=4)
        ttk.Button(top, text="Open", command=self.open_db).grid(row=0, column=3, padx=4)

        ttk.Label(top, text="Table").grid(row=1, column=0, padx=6, pady=4, sticky="w")
        self.table_combo = ttk.Combobox(top, textvariable=self.table_var, width=67, state="readonly")
        self.table_combo.grid(row=1, column=1, padx=4)
        ttk.Button(top, text="Load table", command=self.load_table).grid(row=1, column=2, padx=4)
        ttk.Label(top, text="ID column").grid(row=1, column=3, sticky="e")
        ttk.Entry(top, textvariable=self.idcol_var, width=10).grid(row=1, column=4, padx=4)

        ttk.Label(top, text="Name shown in log:  Database").grid(row=2, column=0, columnspan=1, padx=6, sticky="w")
        ttk.Entry(top, textvariable=self.dbname_var, width=30).grid(row=2, column=1, sticky="w", padx=4)
        ttk.Label(top, text="Table").grid(row=2, column=2, sticky="e")
        ttk.Entry(top, textvariable=self.tname_var, width=30).grid(row=2, column=3, columnspan=2, padx=4, pady=4)
        for var in (self.dbname_var, self.tname_var):
            var.trace_add("write", lambda *_: self.refresh_output())

        pan = ttk.PanedWindow(self.root, orient="horizontal")
        pan.pack(fill="both", expand=True, padx=8, pady=4)

        # left: schema + data
        left = ttk.Notebook(pan)
        pan.add(left, weight=1)
        f1 = ttk.Frame(left)
        left.add(f1, text="Schema")
        self.schema = ttk.Treeview(f1, columns=("name", "type"), show="headings")
        self.schema.heading("name", text="Column")
        self.schema.heading("type", text="Type")
        self.schema.column("name", width=220)
        self.schema.column("type", width=120)
        self.schema.pack(fill="both", expand=True)

        f2 = ttk.Frame(left)
        left.add(f2, text="Data (select rows)")
        bar = ttk.Frame(f2)
        bar.pack(fill="x")
        ttk.Button(bar, text="New session from selected rows",
                   command=self.session_from_selection).pack(side="left", padx=4, pady=3)
        self.data = ttk.Treeview(f2, show="headings", selectmode="extended")
        xs = ttk.Scrollbar(f2, orient="horizontal", command=self.data.xview)
        ys = ttk.Scrollbar(f2, orient="vertical", command=self.data.yview)
        self.data.configure(xscrollcommand=xs.set, yscrollcommand=ys.set)
        xs.pack(side="bottom", fill="x")
        ys.pack(side="right", fill="y")
        self.data.pack(fill="both", expand=True)

        # right: shots + output
        right = ttk.Frame(pan)
        pan.add(right, weight=1)
        sb = ttk.Frame(right)
        sb.pack(fill="x")
        for text, cmd in [("New shot", self.new_shot), ("Add session to shot", self.add_session),
                          ("Edit", self.edit_session), ("Delete", self.delete_session)]:
            ttk.Button(sb, text=text, command=cmd).pack(side="left", padx=3, pady=3)

        self.tree = ttk.Treeview(right, columns=("res", "time", "range", "rows"), height=9)
        self.tree.heading("#0", text="Shot / Session")
        for c, t, w in [("res", "Result", 70), ("time", "Total time", 80),
                        ("range", "ID range", 100), ("rows", "Rows", 50)]:
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center")
        self.tree.column("#0", width=160)
        self.tree.pack(fill="x")
        self.tree.bind("<Double-1>", lambda e: self.edit_session())

        ob = ttk.Frame(right)
        ob.pack(fill="x", pady=(8, 0))
        ttk.Label(ob, text="Generated log").pack(side="left")
        ttk.Button(ob, text="Copy", command=self.copy_output).pack(side="right", padx=3)
        ttk.Button(ob, text="Save .txt", command=self.save_output).pack(side="right", padx=3)
        self.out = tk.Text(right, wrap="none", font=("Consolas", 10))
        self.out.pack(fill="both", expand=True)

    # ---------- database / table
    def browse(self):
        p = filedialog.askopenfilename(
            title="Choose database",
            filetypes=[("Databases", "*.accdb *.mdb *.db *.sqlite *.sqlite3"), ("All files", "*.*")])
        if p:
            self.path_var.set(p)
            self.open_db()

    def open_db(self):
        try:
            self.db = DB(self.path_var.get())
            tables = self.db.tables()
        except Exception as e:
            messagebox.showerror("Cannot open database", str(e))
            return
        self.persons = self.db.persons()
        self.table_combo["values"] = tables
        self.dbname_var.set(self.db.path.stem)
        if tables:
            self.table_combo.current(0)

    def load_table(self):
        if not self.db or not self.table_var.get():
            messagebox.showinfo("Table", "Open a database and choose a table first.")
            return
        self.table = self.table_var.get()
        try:
            self.columns = self.db.columns(self.table)
            names, rows = self.db.rows(self.table)
        except Exception as e:
            messagebox.showerror("Cannot read table", str(e))
            return
        self.tname_var.set(self.table if self.table.lower().endswith("table") else f"{self.table} Table")

        self.schema.delete(*self.schema.get_children())
        for c, t in self.columns:
            self.schema.insert("", "end", values=(c, t))

        self.data.delete(*self.data.get_children())
        self.data["columns"] = names
        for n in names:
            self.data.heading(n, text=n)
            self.data.column(n, width=110, stretch=False)
        for r in rows:
            self.data.insert("", "end", values=[str(x).replace("\n", " ")[:80] if x is not None else "" for x in r])
        self.load_sessions()

    def count_rows(self, range_text, status_col, status_val):
        if not self.db or not self.table:
            raise RuntimeError("Load a table first.")
        return self.db.count(self.table, self.idcol_var.get(), parse_ranges(range_text),
                             status_col, status_val)

    def people_choices(self):
        return list(self.persons) + [p for p in self.saved_people if p not in self.persons]

    def remember_person(self, person):
        text = f"{person['id']} - {person['name']}"
        if text not in self.persons and text not in self.saved_people:
            self.saved_people.append(text)
            save_people(self.saved_people)

    def column_values(self, col):
        if not self.db or not self.table:
            raise RuntimeError("Load a table first.")
        return self.db.column_values(self.table, self.idcol_var.get(), col)

    def used_id_ranges(self, shot, current_session):
        used = []
        for existing in self.sessions:
            if existing["shot"] == shot and existing["session"] != current_session:
                used.extend(parse_ranges(existing["range"]))
        return used

    # ---------- persistence
    def store_path(self):
        return self.db.path.with_name(f"{self.db.path.stem}__{self.table}__shots.json")

    def load_sessions(self):
        try:
            self.sessions = json.loads(self.store_path().read_text(encoding="utf-8"))
        except Exception:
            self.sessions = []
        self.refresh()

    def save_sessions(self):
        if self.db and self.table:
            self.store_path().write_text(json.dumps(self.sessions, indent=2, ensure_ascii=False),
                                         encoding="utf-8")

    # ---------- shots / sessions
    def selected_key(self):
        sel = self.tree.selection()
        if not sel:
            return None
        parts = sel[0].split("-")
        return int(parts[0][1:]), (int(parts[1]) if len(parts) > 1 else None)

    def defaults(self, shot, session, prefill=None):
        previous = next((s for s in reversed(self.sessions) if s["shot"] == shot), None)
        last = previous or (self.sessions[-1] if self.sessions else None)
        status_col = "TopicStatus" if any(c == "TopicStatus" for c, _ in self.columns) else ""
        picker_field = previous.get("picker_field", "") if previous else ""
        picker_value = previous.get("picker_value", "") if previous else ""
        if previous and "picker_field" not in previous and previous.get("status_col") != "TopicStatus":
            picker_field = previous.get("status_col", "")
            picker_value = previous.get("status_val", "")
        d = {"shot": shot, "session": session, "result": "Success",
             "start": "", "end": "", "status_col": status_col, "status_val": "Created",
             "range": prefill or "", "to": "", "by": "",
             "picker_field": picker_field, "picker_value": picker_value}
        if last:
            d["to"] = f"{last['to']['id']} - {last['to']['name']}"
            d["by"] = f"{last['by']['id']} - {last['by']['name']}"
            d["status_col"] = last["status_col"] or status_col
            d["status_val"] = last["status_val"] or "Created"
        return d

    def need_table(self):
        if not (self.db and self.table):
            messagebox.showinfo("Table", "Open a database and load a table first.")
            return False
        return True

    def add_entry(self, data):
        dlg = SessionDialog(self, data)
        if dlg.result:
            self.sessions.append(dlg.result)
            self.save_sessions()
            self.refresh()

    def new_shot(self, prefill=None):
        if not self.need_table():
            return
        shot = max((s["shot"] for s in self.sessions), default=0) + 1
        self.add_entry(self.defaults(shot, 1, prefill))

    def add_session(self, prefill=None):
        if not self.need_table():
            return
        key = self.selected_key()
        if not key:
            messagebox.showinfo("Shot", "Select a shot (or one of its sessions) first.")
            return
        shot = key[0]
        n = max((s["session"] for s in self.sessions if s["shot"] == shot), default=0) + 1
        self.add_entry(self.defaults(shot, n, prefill))

    def session_from_selection(self):
        if not self.need_table():
            return
        names = list(self.data["columns"])
        idc = self.idcol_var.get()
        if idc not in names:
            messagebox.showerror("ID column", f"Column '{idc}' not found.")
            return
        i = names.index(idc)
        ids = [int(self.data.item(it)["values"][i]) for it in self.data.selection()]
        if not ids:
            messagebox.showinfo("Rows", "Select rows in the data grid first.")
            return
        rng = compress_ids(ids)
        if self.selected_key():
            self.add_session(rng)
        else:
            self.new_shot(rng)

    def edit_session(self):
        key = self.selected_key()
        if not key or key[1] is None:
            return
        s = next(x for x in self.sessions if x["shot"] == key[0] and x["session"] == key[1])
        d = dict(s, to=f"{s['to']['id']} - {s['to']['name']}",
                 by=f"{s['by']['id']} - {s['by']['name']}")
        dlg = SessionDialog(self, d)
        if dlg.result:
            self.sessions[self.sessions.index(s)] = dlg.result
            self.save_sessions()
            self.refresh()

    def delete_session(self):
        key = self.selected_key()
        if not key:
            return
        if key[1] is None:
            if not messagebox.askyesno("Delete", f"Delete shot {key[0]} and all its sessions?"):
                return
            self.sessions = [s for s in self.sessions if s["shot"] != key[0]]
        else:
            if not messagebox.askyesno("Delete", f"Delete session {key[1]} of shot {key[0]}?"):
                return
            self.sessions = [s for s in self.sessions if not (s["shot"] == key[0] and s["session"] == key[1])]
        self.save_sessions()
        self.refresh()

    # ---------- output
    def session_text(self, s, first):
        st, en = parse_dt(s["start"]), parse_dt(s["end"])
        mark = "▶ " if first else ""
        status = f", {s['status_col']} Column: {s['status_val']}" if s["status_col"] and s["status_val"] else ""
        return (
            f"- shot number: {s['shot']} - session number: {s['session']}_{s['result']} - "
            f"[{mark}{fmt_dt(st)} -> {fmt_dt(en)}] -> \n"
            f"   AssignedTo: {person_text(s['to'])} ->\n"
            f"   AssignedBy: {person_text(s['by'])} ->\n"
            f"   Total Time {fmt_duration(st, en)}\n"
            f"   (Data Path: {self.dbname_var.get()} -> {self.tname_var.get()} -> "
            f"ID Column: {s['range']}{status} -> #Total Rows: {s['total']})"
        )

    def task_total_text(self, groups):
        def summarize(group):
            seconds = sum(
                (parse_dt(s["end"]) - parse_dt(s["start"])).total_seconds()
                for s in group)
            minutes = int(seconds // 60)
            duration = f"{minutes // 60}h {minutes % 60:02d}m"
            rows = sum(int(s["total"]) for s in group)
            return len(group), rows, duration

        all_sessions = [s for group in groups.values() for s in group]
        sessions_count, total_rows, total_duration = summarize(all_sessions)
        if len(groups) == 1:
            shot_label = f"shot number: {next(iter(groups))}"
        else:
            shot_label = f"shots number: {len(groups)}"
        lines = [
            "TASKLOGTOTAL",
            f"- Task Total: {shot_label} - sessions number: {sessions_count} -> "
            f"[Data Path: {self.dbname_var.get()} -> {self.tname_var.get()} -> "
            f"#Total Rows: {total_rows}] -> Total Time: {total_duration}",
        ]
        for shot, group in groups.items():
            count, rows, duration = summarize(group)
            lines.append(
                f"   * shot number {shot}: sessions number: {count} -> "
                f"[Data Path: {self.dbname_var.get()} -> {self.tname_var.get()} -> "
                f"#Total Rows: {rows}] -> Total Time: {duration}")
        return "\n".join(lines)

    def refresh_output(self):
        blocks = []
        groups = {
            shot: sorted((s for s in self.sessions if s["shot"] == shot),
                         key=lambda x: x["session"])
            for shot in sorted({s["shot"] for s in self.sessions})
        }
        for shot, group in groups.items():
            for i, s in enumerate(group):
                blocks.append(self.session_text(s, i == 0))
        if groups:
            blocks.append(self.task_total_text(groups))
        self.out.delete("1.0", "end")
        self.out.insert("1.0", "\n".join(blocks))

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for shot in sorted({s["shot"] for s in self.sessions}):
            self.tree.insert("", "end", iid=f"s{shot}", text=f"Shot {shot}", open=True)
            for s in sorted((x for x in self.sessions if x["shot"] == shot), key=lambda x: x["session"]):
                dur = fmt_duration(parse_dt(s["start"]), parse_dt(s["end"]))
                self.tree.insert(f"s{shot}", "end", iid=f"s{shot}-{s['session']}",
                                 text=f"Session {s['session']}",
                                 values=(s["result"], dur, s["range"], s["total"]))
        self.refresh_output()

    def copy_output(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.out.get("1.0", "end").rstrip())

    def save_output(self):
        p = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text", "*.txt")])
        if p:
            Path(p).write_text(self.out.get("1.0", "end").rstrip() + "\n", encoding="utf-8")


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
