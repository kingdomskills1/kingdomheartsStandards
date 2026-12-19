"""
GitHub Push & Download (GUI)
  Tab 1 "Push Service"     - resumable git push (v2: browser sign-in)
  Tab 2 "Download Service" - download public files / folders from GitHub links

Resume: unpushed commits are pushed in small chunks. Whatever reached the
server stays there, and the next run continues from the first missing commit.

Sign-in: the "Sign in with browser" button opens GitHub in your browser
through Git Credential Manager (included with Git for Windows). After you
approve, the login is saved in Windows Credential Manager, so later pushes
(from this program or any git tool) need no password. This program never
stores your password or token itself. Multiple GitHub usernames can be saved
and selected for pushes. Sign-in does not test repository permissions; access
is checked when you push.
After a successful push, the selected account is remembered as that repository's
default account.

Requirements: Python 3.8+ (tkinter included) and Git for Windows in PATH.
"""
import json
import os
import queue
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk

CFG = os.path.join(os.path.expanduser("~"), ".resumable_push.json")
NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
UNITS = {"bytes": 1, "B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3}
PROG = re.compile(
    r"Writing objects:\s+(\d+)%.*?,\s*([\d.]+)\s*(bytes|B|KiB|MiB|GiB)"
    r"(?:\s*\|\s*([\d.]+)\s*(bytes|B|KiB|MiB|GiB)/s)?")


def git(repo, *args):
    r = subprocess.run(
        ["git", "-C", repo, *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", creationflags=NOWIN, env=ENV)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


class CountingProxy:
    """Tiny local HTTPS-tunnel proxy (127.0.0.1 only). Git sends its push through it, and it
    counts the real bytes sent to the server (up) and received from it (down)."""

    def __init__(self):
        self.up = 0
        self.down = 0
        self.closed = False
        self.lock = threading.Lock()
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.closed = True
        try:
            self.srv.close()
        except OSError:
            pass

    def _accept(self):
        while not self.closed:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _add(self, up, n):
        with self.lock:
            if up:
                self.up += n
            else:
                self.down += n

    def _pipe(self, a, b, up):
        try:
            while True:
                d = a.recv(65536)
                if not d:
                    break
                b.sendall(d)  # blocks while the network is slow, so the count follows the real upload
                self._add(up, len(d))
        except OSError:
            pass
        finally:
            try:
                b.shutdown(socket.SHUT_WR)
            except OSError:
                pass

    def _handle(self, c):
        s = None
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = c.recv(4096)
                if not chunk or len(data) > 65536:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            parts = head.split(b"\r\n")[0].decode("latin-1").split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                c.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            host, _, port = parts[1].rpartition(":")
            s = socket.create_connection((host.strip("[]"), int(port)), timeout=30)
            s.settimeout(None)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            except OSError:
                pass
            c.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                s.sendall(rest)
                self._add(True, len(rest))
            t = threading.Thread(target=self._pipe, args=(s, c, False), daemon=True)
            t.start()
            self._pipe(c, s, True)
            t.join(timeout=60)
        except Exception:
            try:
                c.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except OSError:
                pass
        finally:
            for x in (c, s):
                try:
                    if x:
                        x.close()
                except OSError:
                    pass


# ======================================================================
#  Download service
# ======================================================================
DL_CFG = os.path.join(os.path.expanduser("~"), ".resumable_push_download.json")
API = "https://api.github.com"
UA = {"User-Agent": "ResumablePushDownloader/1.0", "Accept": "application/vnd.github+json"}


def lp(path):
    """Long-path-safe path (Windows limits normal paths to 260 characters)."""
    if os.name == "nt":
        path = os.path.abspath(path)
        if not path.startswith("\\\\?\\"):
            path = "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path
    return path


def safe_name(name):
    s = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).rstrip(" .")
    return s or "_"


def parse_github_url(url):
    """-> (owner, repo, kind, rest). kind: 'blob' | 'tree' | 'raw'. rest = segments after it
    (branch + path, not yet split, because branch names may contain '/')."""
    u = urllib.parse.urlparse(url.strip())
    if u.netloc.lower() not in ("github.com", "www.github.com"):
        raise ValueError(f"Not a github.com link: {url}")
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    if len(parts) < 2:
        raise ValueError("Link must look like https://github.com/owner/repo/blob/branch/path")
    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if len(parts) == 2:
        return owner, repo, "tree", []          # whole repository (default branch)
    if parts[2] not in ("blob", "tree", "raw") or len(parts) < 4:
        raise ValueError("Link must contain /blob/... (file) or /tree/... (folder)")
    return owner, repo, parts[2], parts[3:]


class GitHubDownloader:
    """No UI code here. log(text) and progress(done_bytes, total_bytes, files_done, files_total, speed)
    are callbacks."""

    def __init__(self, log, progress, token=""):
        self.log, self.progress, self.token = log, progress, token.strip()
        self.stop = False
        self.done = 0
        self.total = 0
        self.files_done = 0
        self.files_total = 0
        self._t = time.time()
        self._b = 0
        self._transferred = 0
        self._speed = 0.0

    # ----- API -----
    def _request(self, url, extra=None):
        h = dict(UA)
        if self.token and url.startswith(API):
            h["Authorization"] = "Bearer " + self.token
        h.update(extra or {})
        return urllib.request.Request(url, headers=h)

    def api_contents(self, owner, repo, path, ref):
        url = f"{API}/repos/{owner}/{repo}/contents/{urllib.parse.quote(path, safe='/')}"
        if ref:
            url += "?ref=" + urllib.parse.quote(ref, safe="")
        try:
            with urllib.request.urlopen(self._request(url), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 403 and e.headers.get("X-RateLimit-Remaining") == "0":
                raise RuntimeError("GitHub API rate limit reached (60 requests/hour without a token). "
                                   "Wait a while, or paste a GitHub token in the Token box.") from None
            raise

    def resolve(self, owner, repo, kind, rest):
        """Split branch/path (branch names may contain '/') by trying each possible split."""
        if not rest:
            return None, "", self.api_contents(owner, repo, "", None)
        for i in range(1, len(rest) + 1):
            ref, path = "/".join(rest[:i]), "/".join(rest[i:])
            if kind != "tree" and not path:
                break
            try:
                return ref, path, self.api_contents(owner, repo, path, ref)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    continue
                raise
        raise ValueError("Could not find this file/folder. Check that the repository is public "
                         "and the link is correct.")

    def walk(self, owner, repo, ref, listing, local_dir, items):
        for it in listing:
            if self.stop:
                return
            name = safe_name(it["name"])
            if it["type"] == "file" and it.get("download_url"):
                items.append((it["download_url"], os.path.join(local_dir, name), it.get("size", 0)))
            elif it["type"] == "dir":
                self.log(f"Reading folder: {it['path']}")
                self.walk(owner, repo, ref, self.api_contents(owner, repo, it["path"], ref),
                          os.path.join(local_dir, name), items)
            else:
                self.log(f"Skipped (not a normal file): {it['path']}")

    def plan(self, links, dest):
        items = []
        for link in links:
            if self.stop:
                break
            owner, repo, kind, rest = parse_github_url(link)
            ref, path, data = self.resolve(owner, repo, kind, rest)
            if isinstance(data, dict):
                if data.get("type") != "file" or not data.get("download_url"):
                    raise ValueError(f"Cannot download this item: {link}")
                items.append((data["download_url"], os.path.join(dest, safe_name(data["name"])),
                              data.get("size", 0)))
            else:
                base = safe_name(path.split("/")[-1] if path else repo)
                self.walk(owner, repo, ref, data, os.path.join(dest, base), items)
        return items

    # ----- download -----
    def _tick(self, force=False):
        now = time.time()
        if force or now - self._t >= 0.5:
            dt = max(now - self._t, 1e-6)
            if dt >= 0.5:
                inst = (self._transferred - self._b) / dt
                self._speed = inst if self._speed == 0 else self._speed * 0.7 + inst * 0.3
                self._t, self._b = now, self._transferred
            self.progress(self.done, self.total, self.files_done, self.files_total, self._speed)

    def fetch_file(self, url, dest, size):
        d = lp(dest)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        if os.path.isfile(d) and os.path.getsize(d) == size:
            self.done += size
            return "skipped"
        part = d + ".part"
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have > size:
            os.remove(part)
            have = 0
        if have == size and size > 0:
            os.replace(part, d)
            self.done += size
            return "ok"
        extra = {"Range": f"bytes={have}-"} if have else {}
        with urllib.request.urlopen(self._request(url, extra), timeout=30) as r:
            if have and r.status != 206:
                have = 0                       # server ignored Range: start over
            else:
                self.done += have
            with open(part, "ab" if have else "wb") as fh:
                while True:
                    if self.stop:
                        return "stopped"
                    b = r.read(65536)
                    if not b:
                        break
                    fh.write(b)
                    self.done += len(b)
                    self._transferred += len(b)
                    self._tick()
        os.replace(part, d)
        return "ok"

    def run(self, links, dest):
        self.log("Reading the link(s) from GitHub…")
        items = self.plan(links, dest)
        if self.stop:
            self.log("Stopped.")
            return
        if not items:
            self.log("Nothing to download (empty folder).")
            return
        self.total = sum(s for _, _, s in items)
        self.files_total = len(items)
        self.log(f"{len(items)} file(s), {self.total / 1048576:.1f} MB. Downloading to: {dest}")
        self._t, self._b = time.time(), 0
        failed = []
        for url, local, size in items:
            if self.stop:
                break
            rel = os.path.relpath(local, dest)
            result = None
            for attempt in range(1, 4):
                before = self.done
                try:
                    result = self.fetch_file(url, local, size)
                    break
                except Exception as e:
                    self.done = before          # the next try resumes from the .part file
                    self.log(f"  {rel}: {e} (try {attempt}/3)")
                    time.sleep(2 * attempt)
            if result == "stopped":
                break
            if result is None:
                failed.append(rel)
                continue
            self.files_done += 1
            self.log(("Skipped (already there): " if result == "skipped" else "Downloaded: ") + rel)
            self._tick(True)
        self._tick(True)
        if self.stop:
            self.log("Stopped. Press Download again to continue; finished files are skipped "
                     "and partial files resume.")
        elif failed:
            self.log(f"Finished with {len(failed)} failed file(s). Press Download again to retry them:")
            for f in failed:
                self.log("  " + f)
        else:
            self.log("All files downloaded.")


class DownloadTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=10)
        self.q = queue.Queue()
        self.dl = None
        self.url_text = None
        self.dest = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Downloads"))
        self.token = tk.StringVar()
        self.info = tk.StringVar(value="Paste GitHub link(s), choose a folder, press Download.")
        self._build()
        self._load()
        self.after(100, self._poll)

    def _build(self):
        self.columnconfigure(1, weight=1)
        ttk.Label(self, text="GitHub link(s)\n(one per line:\nfile /blob/… or\nfolder /tree/…)").grid(
            row=0, column=0, sticky="nw")
        self.url_text = tk.Text(self, height=5, wrap="none")
        self.url_text.grid(row=0, column=1, columnspan=2, sticky="we", padx=5)

        ttk.Label(self, text="Save to folder").grid(row=1, column=0, sticky="w", pady=6)
        ttk.Entry(self, textvariable=self.dest).grid(row=1, column=1, sticky="we", padx=5)
        ttk.Button(self, text="Browse…", command=self.browse).grid(row=1, column=2)

        ttk.Label(self, text="Token (optional)").grid(row=2, column=0, sticky="w")
        ttk.Entry(self, textvariable=self.token, show="*", width=40).grid(row=2, column=1, sticky="w", padx=5)
        ttk.Label(self, text="only needed if GitHub says 'rate limit'").grid(row=2, column=2, sticky="w")

        bar = ttk.Frame(self)
        bar.grid(row=3, column=0, columnspan=3, sticky="w", pady=8)
        self.b_go = ttk.Button(bar, text="Download", command=self.start)
        self.b_stop = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.b_open = ttk.Button(bar, text="Open folder", command=self.open_folder)
        self.b_clear = ttk.Button(bar, text="Clear log", command=self.clear_log)
        for b in (self.b_go, self.b_stop, self.b_open, self.b_clear):
            b.pack(side="left", padx=3)

        self.pb = ttk.Progressbar(self, mode="determinate", maximum=100)
        self.pb.grid(row=4, column=0, columnspan=3, sticky="we")
        ttk.Label(self, textvariable=self.info, font=("Segoe UI", 11, "bold")).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=4)
        self.logbox = scrolledtext.ScrolledText(self, height=14, state="disabled")
        self.logbox.grid(row=6, column=0, columnspan=3, sticky="nsew")
        self.rowconfigure(6, weight=1)

    def _load(self):
        try:
            with open(DL_CFG, encoding="utf-8") as fh:
                d = json.load(fh)
            self.dest.set(d.get("dest", self.dest.get()))
            self.url_text.insert("1.0", d.get("links", ""))
        except Exception:
            pass

    def _save(self):
        try:
            with open(DL_CFG, "w", encoding="utf-8") as fh:   # the token is never saved
                json.dump({"dest": self.dest.get(), "links": self.url_text.get("1.0", "end").strip()}, fh)
        except Exception:
            pass

    def log(self, text):
        self.logbox.config(state="normal")
        self.logbox.insert("end", text + "\n")
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    def clear_log(self):
        self.logbox.config(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.config(state="disabled")

    def _poll(self):
        try:
            while True:
                kind, *rest = self.q.get_nowait()
                if kind == "log":
                    self.log(rest[0])
                elif kind == "prog":
                    done, total, fd, ft, speed = rest
                    mb = 1048576
                    if total:
                        self.pb["value"] = min(done * 100 / total, 100 if fd >= ft else 99)
                    txt = f"{fd}/{ft} files   |   {done / mb:.1f} of {total / mb:.1f} MB"
                    if speed:
                        txt += f"   |   {speed / mb:.2f} MB/s"
                        if total > done:
                            eta = int((total - done) / speed)
                            txt += f"   |   about {eta // 60}m {eta % 60}s left"
                    self.info.set(txt)
                elif kind == "done":
                    self.b_go.config(state="normal")
                    self.b_stop.config(state="disabled")
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def browse(self):
        p = filedialog.askdirectory()
        if p:
            self.dest.set(p)

    def open_folder(self):
        p = self.dest.get().strip()
        if not os.path.isdir(p):
            return
        try:
            if os.name == "nt":
                os.startfile(p)
            else:
                subprocess.Popen(["xdg-open", p])
        except Exception:
            pass

    def start(self):
        links = [l.strip() for l in self.url_text.get("1.0", "end").splitlines() if l.strip()]
        dest = self.dest.get().strip()
        if not links:
            messagebox.showerror("Error", "Paste at least one GitHub link.")
            return
        if not dest:
            messagebox.showerror("Error", "Choose a folder to save into.")
            return
        self._save()
        self.pb["value"] = 0
        self.info.set("Starting…")
        self.dl = GitHubDownloader(lambda t: self.q.put(("log", t)),
                                   lambda *a: self.q.put(("prog", *a)), self.token.get())
        self.b_go.config(state="disabled")
        self.b_stop.config(state="normal")

        def work():
            try:
                self.dl.run(links, dest)
            except urllib.error.HTTPError as e:
                self.q.put(("log", f"ERROR: GitHub answered {e.code} {e.reason}. "
                                   "Is the repository public and the link correct?"))
            except Exception as e:
                self.q.put(("log", f"ERROR: {e}"))
            finally:
                self.q.put(("done",))
        threading.Thread(target=work, daemon=True).start()

    def stop(self):
        if self.dl:
            self.dl.stop = True
            self.info.set("Stopping…")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("GitHub Push & Download")
        self.geometry("900x720")
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True)
        self.q = queue.Queue()
        self.proc = None
        self.thread = None
        self.pause_flag = False
        self.kill_flag = False
        self.auth_error = False
        self.denied_user = ""
        self.total_bytes = None
        self.sent_done = 0
        self.cur_bytes = 0
        self.chunk_pct = 0
        self.chunk_i, self.chunk_n = 0, 0
        self.push_started = time.time()
        self.meter = None
        self.pushing = False
        self.proxy_error = False
        self.base_up = 0
        self.last_up = 0
        self.t_start = time.time()
        self.speeds = deque(maxlen=90)
        self.speed_ema = 0.0
        self.est_chunk = 0
        self.accounts = []
        self.account_labels = {}
        self.repo_accounts = {}
        self.repos = []
        self._build()
        self._load()
        self.after(100, self._poll)
        self.after(1000, self._tick)

    # ---------- UI ----------
    def _build(self):
        f = ttk.Frame(self.nb, padding=10)
        self.nb.add(f, text="Push Service")
        self.dl_tab = DownloadTab(self.nb)
        self.nb.add(self.dl_tab, text="Download Service")
        f.columnconfigure(1, weight=1)

        self.repo = tk.StringVar()
        self.remote = tk.StringVar(value="origin")
        self.branch = tk.StringVar()
        self.user = tk.StringVar()
        self.chunk = tk.IntVar(value=1)
        self.minutes = tk.IntVar(value=0)
        self.http11 = tk.BooleanVar(value=True)

        ttk.Label(f, text="Repository folder").grid(row=0, column=0, sticky="w")
        self.repo_selector = ttk.Combobox(
            f, textvariable=self.repo, values=self.repos, width=50)
        self.repo_selector.grid(row=0, column=1, sticky="we", padx=5)
        self.repo_selector.bind("<<ComboboxSelected>>", self.select_repo)
        ttk.Button(f, text="Browse…", command=self.browse).grid(row=0, column=2)
        self.b_changes = ttk.Button(f, text="Review changes…", command=self.review_changes)
        self.b_changes.grid(row=0, column=3, padx=4)

        ttk.Label(f, text="Remote").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(f, textvariable=self.remote, width=20).grid(row=1, column=1, sticky="w", padx=5)

        ttk.Label(f, text="Branch").grid(row=2, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.branch, width=30).grid(row=2, column=1, sticky="w", padx=5)
        ttk.Button(f, text="Detect", command=self.detect).grid(row=2, column=2)

        ttk.Label(f, text="Account for push").grid(row=3, column=0, sticky="w", pady=3)
        self.account_selector = ttk.Combobox(
            f, textvariable=self.user, values=self.accounts, width=27, state="readonly")
        self.account_selector.grid(row=3, column=1, sticky="w", padx=5)
        self.account_selector.bind("<<ComboboxSelected>>", self.select_account)
        ttk.Label(f, text="(sign in to add accounts)").grid(
            row=3, column=2, sticky="w")

        ttk.Label(f, text="Commits per chunk").grid(row=4, column=0, sticky="w")
        ttk.Spinbox(f, from_=1, to=1000, textvariable=self.chunk, width=8).grid(row=4, column=1, sticky="w", padx=5)

        ttk.Label(f, text="Run for (minutes, 0 = no limit)").grid(row=5, column=0, sticky="w", pady=3)
        ttk.Spinbox(f, from_=0, to=1440, textvariable=self.minutes, width=8).grid(row=5, column=1, sticky="w", padx=5)

        opts = ttk.Frame(f)
        opts.grid(row=6, column=0, columnspan=3, sticky="w")
        self.live = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="Use HTTP/1.1 (more stable on slow connections)",
                        variable=self.http11).pack(side="left")
        ttk.Checkbutton(opts, text="   Live upload meter (real network speed)",
                        variable=self.live).pack(side="left")

        auth = ttk.LabelFrame(f, text="Sign-in")
        auth.grid(row=7, column=0, columnspan=3, sticky="we", pady=6)
        self.b_signin = ttk.Button(auth, text="Sign in with browser", command=self.signin)
        self.b_rename = ttk.Button(
            auth, text="Rename selected account", command=self.rename_account, state="disabled")
        self.b_forget = ttk.Button(
            auth, text="Remove selected account", command=self.forget, state="disabled")
        self.b_test = ttk.Button(auth, text="Test push access", command=self.test_access)
        for b in (self.b_signin, self.b_rename, self.b_forget, self.b_test):
            b.pack(side="left", padx=4, pady=4)
        self.split_mb = tk.IntVar(value=10)
        ttk.Label(auth, text="   Max size per part (MB):").pack(side="left")
        ttk.Spinbox(auth, from_=1, to=500, textvariable=self.split_mb, width=5).pack(side="left", padx=3)
        self.b_split = ttk.Button(auth, text="Split big commit…", command=self.split)
        self.b_split.pack(side="left", padx=4, pady=4)

        bar = ttk.Frame(f)
        bar.grid(row=8, column=0, columnspan=3, sticky="we", pady=4)
        self.b_start = ttk.Button(bar, text="Start / Resume", command=self.start)
        self.b_pause = ttk.Button(bar, text="Pause (after current chunk)", command=self.pause, state="disabled")
        self.b_stop = ttk.Button(bar, text="Stop now", command=self.stop_now, state="disabled")
        self.b_check = ttk.Button(bar, text="Check status", command=self.check)
        self.b_clear = ttk.Button(bar, text="Clear log", command=self.clear_log)
        for b in (self.b_start, self.b_pause, self.b_stop, self.b_check, self.b_clear):
            b.pack(side="left", padx=3)

        self.pb = ttk.Progressbar(f, mode="determinate", maximum=100)
        self.pb.grid(row=9, column=0, columnspan=3, sticky="we")
        self.up = tk.StringVar(value="Uploaded: 0 MB")
        ttk.Label(f, textvariable=self.up, font=("Segoe UI", 11, "bold")).grid(
            row=10, column=0, columnspan=3, sticky="w", pady=(4, 0))
        self.graph = tk.Canvas(f, height=64, highlightthickness=1, highlightbackground="#bbbbbb")
        self.graph.grid(row=11, column=0, columnspan=3, sticky="we", pady=3)
        self.status = tk.StringVar(value="Ready.")
        ttk.Label(f, textvariable=self.status).grid(row=12, column=0, columnspan=3, sticky="w", pady=3)

        self.logbox = scrolledtext.ScrolledText(f, height=12, state="disabled")
        self.logbox.grid(row=13, column=0, columnspan=3, sticky="nsew")
        f.rowconfigure(13, weight=1)

        self.idle_buttons = (self.b_start, self.b_check, self.b_signin, self.b_test,
                             self.b_split, self.b_changes)

    def _busy(self, busy, can_pause=False):
        for b in self.idle_buttons:
            b.config(state="disabled" if busy else "normal")
        self.b_pause.config(state="normal" if busy and can_pause else "disabled")
        self.b_stop.config(state="normal" if busy else "disabled")
        self.b_rename.config(state="disabled" if busy or not self.accounts else "normal")
        self.b_forget.config(state="disabled" if busy or not self.accounts else "normal")
        self.account_selector.config(state="disabled" if busy else "readonly")
        self.repo_selector.config(state="disabled" if busy else "normal")

    def _load(self):
        try:
            with open(CFG, encoding="utf-8") as fh:
                d = json.load(fh)
            self.repo.set(d.get("repo", ""))
            saved_repos = d.get("repos", [])
            if isinstance(saved_repos, list):
                seen_repos = set()
                for repo in saved_repos:
                    if not isinstance(repo, str) or not repo.strip():
                        continue
                    saved_repo = os.path.abspath(repo.strip())
                    key = os.path.normcase(saved_repo)
                    if key not in seen_repos:
                        self.repos.append(saved_repo)
                        seen_repos.add(key)
            current_repo = self.repo.get().strip()
            if current_repo:
                current_repo = os.path.abspath(current_repo)
                known = {os.path.normcase(repo) for repo in self.repos}
                if os.path.normcase(current_repo) not in known:
                    self.repos.append(current_repo)
            self.repo_selector["values"] = self.repos
            self.remote.set(d.get("remote", "origin"))
            self.branch.set(d.get("branch", ""))
            selected_user = d.get("user", "")
            saved_accounts = d.get("accounts")
            if isinstance(saved_accounts, list):
                self.accounts = list(dict.fromkeys(
                    account.strip() for account in saved_accounts
                    if isinstance(account, str) and account.strip()))
            else:
                current_user = selected_user.strip() if isinstance(selected_user, str) else ""
                if current_user:
                    self.accounts.append(current_user)
            saved_labels = d.get("account_labels", {})
            if isinstance(saved_labels, dict):
                self.account_labels = {
                    account: label.strip()
                    for account, label in saved_labels.items()
                    if account in self.accounts and isinstance(label, str) and label.strip()
                    and label.strip() != account
                }
            saved_repo_accounts = d.get("repo_accounts", {})
            if isinstance(saved_repo_accounts, dict):
                self.repo_accounts = {
                    self._repo_key(repo): username.strip()
                    for repo, username in saved_repo_accounts.items()
                    if isinstance(repo, str) and repo.strip()
                    and isinstance(username, str) and username.strip()
                }
            self.account_selector["values"] = self._account_values()
            repo_account = self.repo_accounts.get(self._repo_key(self.repo.get()))
            if repo_account in self.accounts:
                selected_user = repo_account
            if not isinstance(selected_user, str) or selected_user not in self.accounts:
                selected_user = self.accounts[0] if self.accounts else ""
            self.user.set(self._account_label(selected_user) if selected_user else "")
            self.b_rename.config(state="normal" if self.accounts else "disabled")
            self.b_forget.config(state="normal" if self.accounts else "disabled")
            self.chunk.set(d.get("chunk", 1))
            self.minutes.set(d.get("minutes", 0))
            self.http11.set(d.get("http11", True))
        except Exception:
            pass

    def _save(self):
        try:
            with open(CFG, "w", encoding="utf-8") as fh:
                json.dump({"repo": self.repo.get(), "remote": self.remote.get(),
                           "repos": self.repos,
                           "branch": self.branch.get(), "user": self._selected_account(),
                           "accounts": self.accounts,
                           "account_labels": self.account_labels,
                           "repo_accounts": self.repo_accounts,
                           "chunk": self.chunk.get(), "minutes": self.minutes.get(),
                           "http11": self.http11.get()}, fh)
        except (OSError, TypeError, ValueError) as e:
            self.log(f"ERROR: Could not save settings: {e}")
            self.status.set("Could not save settings.")

    def log(self, text):
        self.logbox.config(state="normal")
        self.logbox.insert("end", text + "\n")
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    def clear_log(self):
        self.logbox.config(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.config(state="disabled")

    def _account_label(self, username):
        return self.account_labels.get(username, username)

    def _account_values(self):
        return [self._account_label(username) for username in self.accounts]

    def _selected_account(self):
        selected_label = self.user.get().strip()
        for username in self.accounts:
            if self._account_label(username) == selected_label:
                return username
        return ""

    @staticmethod
    def _repo_key(repo):
        repo = repo.strip()
        return os.path.normcase(os.path.abspath(repo)) if repo else ""

    def _select_repo_account(self):
        username = self.repo_accounts.get(self._repo_key(self.repo.get()))
        if username in self.accounts:
            self.user.set(self._account_label(username))

    def select_account(self, _event=None):
        username = self._selected_account()
        if not username:
            return
        self.status.set(f"Pushes will use '{self._account_label(username)}' ({username}).")
        self._save()

    def _poll(self):
        try:
            while True:
                kind, *rest = self.q.get_nowait()
                if kind == "log":
                    self.log(rest[0])
                elif kind == "status":
                    self.status.set(rest[0])
                elif kind == "accounts":
                    current_account = self._selected_account()
                    self.accounts = rest[0]
                    self.account_labels = {
                        account: label for account, label in self.account_labels.items()
                        if account in self.accounts
                    }
                    selected = rest[1]
                    self.account_selector["values"] = self._account_values()
                    if selected not in self.accounts:
                        selected = current_account if current_account in self.accounts else ""
                    if not selected and self.accounts:
                        selected = self.accounts[0]
                    self.user.set(self._account_label(selected) if selected else "")
                    self.b_rename.config(state="normal" if self.accounts else "disabled")
                    self.b_forget.config(state="normal" if self.accounts else "disabled")
                    self._save()
                elif kind == "repo_account":
                    repo, username = rest
                    if username in self.accounts:
                        self.repo_accounts[self._repo_key(repo)] = username
                        self._save()
                        self.log(f"Saved '{username}' as the default push account for this repository.")
                elif kind == "progress":
                    self.pb["maximum"] = max(rest[1], 1)
                    self.pb["value"] = rest[0]
                elif kind == "bytes":
                    self._show_bytes(*rest)
                elif kind == "done":
                    self._busy(False)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    # ---------- actions ----------
    def browse(self):
        p = filedialog.askdirectory()
        if p:
            self.repo.set(p)
            self.select_repo()

    def select_repo(self, _event=None):
        self.branch.set("")
        rc, out, _ = git(self.repo.get().strip(), "remote")
        remotes = out.splitlines() if rc == 0 else []
        remote = "origin"
        if remotes and "origin" not in remotes:
            remote = remotes[0]
        self.remote.set(remote)
        self._select_repo_account()
        self.detect()
        self._save()

    def review_changes(self):
        if not self._validate():
            return
        repo = self.repo.get().strip()
        self._remember_repo(repo)
        self._save()

        window = tk.Toplevel(self)
        window.title("Review repository changes")
        window.geometry("1050x650")
        window.transient(self)
        window.grab_set()

        tabs = ttk.Notebook(window)
        tabs.pack(fill="both", expand=True)
        content = ttk.Frame(tabs, padding=8)
        history_tab = ttk.Frame(tabs, padding=8)
        tabs.add(content, text="Changes")
        tabs.add(history_tab, text="History")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)

        panes = ttk.Panedwindow(content, orient="horizontal")
        panes.grid(row=0, column=0, sticky="nsew")
        file_frame = ttk.Frame(panes)
        preview_frame = ttk.Frame(panes)
        panes.add(file_frame, weight=1)
        panes.add(preview_frame, weight=2)
        file_frame.rowconfigure(0, weight=1)
        file_frame.columnconfigure(0, weight=1)
        preview_frame.rowconfigure(1, weight=1)
        preview_frame.columnconfigure(0, weight=1)

        tree = ttk.Treeview(
            file_frame, columns=("status", "path"), show="headings", selectmode="extended")
        tree.heading("status", text="Status")
        tree.heading("path", text="Changed file")
        tree.column("status", width=95, stretch=False)
        tree.column("path", width=380)
        tree.grid(row=0, column=0, sticky="nsew")
        tree_scroll = ttk.Scrollbar(file_frame, orient="vertical", command=tree.yview)
        tree_scroll.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=tree_scroll.set)

        ttk.Label(preview_frame, text="Diff preview").grid(row=0, column=0, sticky="w")
        preview = scrolledtext.ScrolledText(preview_frame, wrap="word", state="disabled")
        preview.grid(row=1, column=0, sticky="nsew")
        window.change_records = {}
        window.change_tree = tree
        window.change_preview = preview
        tree.bind("<<TreeviewSelect>>", lambda _event: self._preview_change(window))

        controls = ttk.Frame(content)
        controls.grid(row=1, column=0, sticky="we", pady=(8, 0))
        ttk.Button(controls, text="Refresh", command=lambda: self._refresh_changes(window)).pack(
            side="left", padx=3)
        ttk.Button(controls, text="Select all", command=lambda: tree.selection_set(tree.get_children())).pack(
            side="left", padx=3)
        ttk.Button(
            controls, text="Clear selection", command=lambda: self._clear_change_selection(tree)).pack(
            side="left", padx=3)
        ttk.Button(
            controls, text="Stage & Commit selected…",
            command=lambda: self._commit_selected_changes(window)).pack(side="right", padx=3)

        history_tab.columnconfigure(0, weight=1)
        history_tab.rowconfigure(0, weight=1)
        history_panes = ttk.Panedwindow(history_tab, orient="horizontal")
        history_panes.grid(row=0, column=0, sticky="nsew")
        history_list = ttk.Frame(history_panes)
        history_preview_frame = ttk.Frame(history_panes)
        history_panes.add(history_list, weight=1)
        history_panes.add(history_preview_frame, weight=2)
        history_list.columnconfigure(0, weight=1)
        history_list.rowconfigure(0, weight=1)
        history_preview_frame.columnconfigure(0, weight=1)
        history_preview_frame.rowconfigure(1, weight=1)
        history_tree = ttk.Treeview(
            history_list, columns=("date", "commit", "subject"),
            show="headings", selectmode="browse")
        history_tree.heading("date", text="Date")
        history_tree.heading("commit", text="Commit")
        history_tree.heading("subject", text="Subject")
        history_tree.column("date", width=90, stretch=False)
        history_tree.column("commit", width=90, stretch=False)
        history_tree.column("subject", width=320)
        history_tree.grid(row=0, column=0, sticky="nsew")
        history_scroll = ttk.Scrollbar(history_list, orient="vertical", command=history_tree.yview)
        history_scroll.grid(row=0, column=1, sticky="ns")
        history_tree.configure(yscrollcommand=history_scroll.set)
        ttk.Label(history_preview_frame, text="Commit details").grid(
            row=0, column=0, sticky="w")
        history_preview = scrolledtext.ScrolledText(
            history_preview_frame, wrap="word", state="disabled")
        history_preview.grid(row=1, column=0, sticky="nsew")
        window.history_tree = history_tree
        window.history_preview = history_preview
        window.history_records = {}
        window.history_offset = 0
        window.history_loaded = False
        history_tree.bind(
            "<<TreeviewSelect>>", lambda _event: self._preview_history_commit(window))
        history_controls = ttk.Frame(history_tab)
        history_controls.grid(row=1, column=0, sticky="we", pady=(8, 0))
        ttk.Button(
            history_controls, text="Refresh history",
            command=lambda: self._load_history_page(window, reset=True)).pack(side="left", padx=3)
        window.load_older_button = ttk.Button(
            history_controls, text="Load older commits",
            command=lambda: self._load_history_page(window), state="disabled")
        window.load_older_button.pack(side="left", padx=3)
        window.copy_history_message_button = ttk.Button(
            history_controls, text="Copy commit message",
            command=lambda: self._copy_history_commit_message(window), state="disabled")
        window.copy_history_message_button.pack(side="right", padx=3)
        tabs.bind(
            "<<NotebookTabChanged>>",
            lambda _event: self._load_history_when_selected(window, tabs, history_tab))
        self._refresh_changes(window)

    def _read_changed_files(self, repo):
        result = subprocess.run(
            ["git", "-C", repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            capture_output=True, creationflags=NOWIN, env=ENV)
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(detail or "Could not read the repository's changed files.")

        entries = result.stdout.split(b"\0")
        records = []
        index = 0
        while index < len(entries) - 1:
            entry = entries[index]
            index += 1
            if len(entry) < 4:
                continue
            status = entry[:2].decode("ascii", "replace")
            path = os.fsdecode(entry[3:])
            paths = [path]
            if "R" in status or "C" in status:
                if index >= len(entries) - 1:
                    raise RuntimeError("Git returned an incomplete rename entry.")
                paths.append(os.fsdecode(entries[index]))
                index += 1
                display_path = f"{paths[1]} -> {paths[0]}"
            else:
                display_path = path
            records.append({"status": status, "paths": paths, "display_path": display_path})
        return records

    @staticmethod
    def _change_status_text(status):
        if status == "??":
            return "Untracked"
        if "U" in status:
            return "Conflict"
        if "R" in status:
            return "Renamed"
        if "C" in status:
            return "Copied"
        if "A" in status:
            return "Added"
        if "D" in status:
            return "Deleted"
        if "M" in status:
            return "Modified"
        return status

    def _refresh_changes(self, window):
        try:
            records = self._read_changed_files(self.repo.get().strip())
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            messagebox.showerror("Error", f"Could not read changed files: {e}", parent=window)
            return
        tree = window.change_tree
        tree.delete(*tree.get_children())
        window.change_records = {}
        for index, record in enumerate(records):
            item_id = str(index)
            window.change_records[item_id] = record
            tree.insert("", "end", iid=item_id, values=(
                self._change_status_text(record["status"]), record["display_path"]))
        self._set_preview(window, "No changed files." if not records else "")

    def _load_history_when_selected(self, window, tabs, history_tab):
        if tabs.select() == str(history_tab) and not window.history_loaded:
            self._load_history_page(window, reset=True)

    def _load_history_page(self, window, reset=False):
        offset = 0 if reset else window.history_offset
        try:
            records = self._read_commit_history(self.repo.get().strip(), offset, 100)
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            messagebox.showerror("Error", f"Could not read commit history: {e}", parent=window)
            return
        if reset:
            window.history_tree.delete(*window.history_tree.get_children())
            window.history_records = {}
            window.history_offset = 0
        for record in records:
            commit_hash = record["hash"]
            window.history_records[commit_hash] = record
            window.history_tree.insert("", "end", iid=commit_hash, values=(
                record["date"], record["short_hash"], record["subject"]))
        window.history_offset += len(records)
        window.history_loaded = True
        window.load_older_button.config(state="normal" if len(records) == 100 else "disabled")
        if reset:
            self._set_history_preview(
                window,
                "Select a commit to inspect its changes." if records
                else "This repository has no commits.")

    def _read_commit_history(self, repo, offset, limit):
        result = subprocess.run(
            ["git", "-C", repo, "log", f"--skip={offset}", f"--max-count={limit}",
             "--date=short", "--format=%H%x00%h%x00%ad%x00%s"],
            capture_output=True, creationflags=NOWIN, env=ENV)
        if result.returncode:
            detail = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(detail or "Git could not read commit history.")
        records = []
        for line in result.stdout.splitlines():
            fields = line.split(b"\0", 3)
            if len(fields) != 4:
                raise RuntimeError("Git returned an invalid commit history entry.")
            records.append({
                "hash": fields[0].decode("ascii"),
                "short_hash": fields[1].decode("ascii"),
                "date": fields[2].decode("ascii"),
                "subject": fields[3].decode("utf-8", "replace"),
            })
        return records

    def _preview_history_commit(self, window):
        selection = window.history_tree.selection()
        if not selection:
            window.copy_history_message_button.config(state="disabled")
            return
        window.copy_history_message_button.config(state="normal")
        commit_hash = selection[0]
        repo = self.repo.get().strip()
        rc, output, error = git(
            repo, "show", "--format=fuller", "--stat", "--patch",
            "--no-ext-diff", "--no-color", "--unified=3", commit_hash)
        if rc:
            self._set_history_preview(
                window, error or output or "Could not read this commit.")
            return
        if len(output) > 250000:
            output = output[:250000] + "\n[Commit diff preview truncated]"
        self._set_history_preview(window, output)

    def _copy_history_commit_message(self, window):
        selection = window.history_tree.selection()
        if not selection:
            return
        commit_hash = selection[0]
        try:
            result = subprocess.run(
                ["git", "-C", self.repo.get().strip(), "show", "-s", "--format=%B", commit_hash],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=NOWIN, env=ENV)
            if result.returncode:
                detail = result.stderr.strip()
                raise RuntimeError(detail or "Git could not read this commit message.")
            message = result.stdout.rstrip("\r\n")
            window.clipboard_clear()
            window.clipboard_append(message)
            window.update()
        except (OSError, subprocess.SubprocessError, RuntimeError, tk.TclError) as e:
            messagebox.showerror(
                "Error", f"Could not copy commit message: {e}", parent=window)
            return
        messagebox.showinfo(
            "Copied", "Commit message copied to the clipboard.", parent=window)

    @staticmethod
    def _set_history_preview(window, text):
        preview = window.history_preview
        preview.config(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", text)
        preview.config(state="disabled")

    @staticmethod
    def _clear_change_selection(tree):
        selected = tree.selection()
        if selected:
            tree.selection_remove(*selected)

    def _set_preview(self, window, text):
        preview = window.change_preview
        preview.config(state="normal")
        preview.delete("1.0", "end")
        preview.insert("1.0", text)
        preview.config(state="disabled")

    @staticmethod
    def _literal_pathspec(path):
        return f":(literal){path}"

    def _preview_change(self, window):
        selected = window.change_tree.selection()
        if not selected:
            return
        record = window.change_records[selected[0]]
        repo = self.repo.get().strip()
        preview_parts = []
        for path in record["paths"]:
            if record["status"] == "??":
                full_path = os.path.join(repo, path)
                try:
                    with open(full_path, "rb") as changed_file:
                        content = changed_file.read(200001)
                    if b"\0" in content:
                        preview_parts.append(f"{path}\n[Binary file; preview unavailable]")
                    else:
                        text = content[:200000].decode("utf-8", "replace")
                        if len(content) > 200000:
                            text += "\n[Preview truncated]"
                        preview_parts.append(f"+++ {path} (untracked) +++\n{text}")
                except OSError as e:
                    preview_parts.append(f"{path}\n[Could not read file: {e}]")
                continue
            for args in (("diff", "--cached"), ("diff",)):
                _, output, error = git(
                    repo, *args, "--no-ext-diff", "--unified=3", "--",
                    self._literal_pathspec(path))
                if output:
                    preview_parts.append(output)
                elif error:
                    preview_parts.append(error)
        self._set_preview(window, "\n".join(preview_parts) or "No text diff available for this file.")

    def _commit_selected_changes(self, window):
        selected = window.change_tree.selection()
        if not selected:
            messagebox.showwarning("No files selected", "Select one or more changed files first.", parent=window)
            return
        message = self._ask_commit_message(window)
        if message is None:
            return
        message = message.strip()
        if not message:
            messagebox.showerror("Error", "The commit message cannot be empty.", parent=window)
            return
        paths = []
        untracked_paths = []
        for item_id in selected:
            record = window.change_records[item_id]
            paths.extend(record["paths"])
            if record["status"] == "??":
                untracked_paths.extend(record["paths"])
        paths = list(dict.fromkeys(paths))
        untracked_paths = list(dict.fromkeys(untracked_paths))
        repo = self.repo.get().strip()
        if not self._validate():
            return
        self._remember_repo(repo)
        window.destroy()
        self._launch(
            lambda: self._commit_files(repo, paths, untracked_paths, message), validate=False)

    def _ask_commit_message(self, parent):
        dialog = tk.Toplevel(parent)
        dialog.title("Commit message")
        dialog.geometry("720x400")
        dialog.minsize(520, 300)
        dialog.transient(parent)
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(1, weight=1)

        ttk.Label(
            dialog,
            text="Enter a commit message, or load the last commit message to edit. "
            "Use Ctrl+Enter to submit."
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(12, 6))
        message_text = scrolledtext.ScrolledText(dialog, wrap="word", height=12)
        message_text.grid(row=1, column=0, sticky="nsew", padx=12, pady=6)
        buttons = ttk.Frame(dialog)
        buttons.grid(row=2, column=0, sticky="ew", padx=12, pady=(6, 12))

        result = {"message": None}

        def submit():
            result["message"] = message_text.get("1.0", "end-1c")
            dialog.destroy()

        def cancel():
            dialog.destroy()

        def submit_shortcut(_event):
            submit()
            return "break"

        ttk.Button(
            buttons, text="Load last commit message",
            command=lambda: self._load_last_commit_message(dialog, message_text)
        ).pack(side="left")
        ttk.Button(buttons, text="Cancel", command=cancel).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Use message", command=submit).pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        dialog.bind("<Escape>", lambda _event: cancel())
        message_text.bind("<Control-Return>", submit_shortcut)
        dialog.grab_set()
        message_text.focus_set()
        dialog.wait_window()
        if parent.winfo_exists():
            parent.grab_set()
        return result["message"]

    def _load_last_commit_message(self, parent, message_text):
        try:
            result = subprocess.run(
                ["git", "-C", self.repo.get().strip(), "log", "-1", "--format=%B"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=NOWIN, env=ENV)
            if result.returncode:
                detail = result.stderr.strip()
                raise RuntimeError(detail or "Git could not read the last commit message.")
            message = result.stdout.rstrip("\r\n")
            if not message:
                raise RuntimeError("The repository has no commit message to load.")
            message_text.delete("1.0", "end")
            message_text.insert("1.0", message)
            message_text.focus_set()
        except (OSError, subprocess.SubprocessError, RuntimeError, tk.TclError) as e:
            messagebox.showerror(
                "Error", f"Could not load the last commit message: {e}", parent=parent)

    def _commit_files(self, repo, paths, untracked_paths, message):
        if untracked_paths:
            pathspecs = [self._literal_pathspec(path) for path in untracked_paths]
            rc, output, error = git(repo, "add", "--", *pathspecs)
            if rc:
                raise RuntimeError(error or output or "Could not stage the selected new files.")
        pathspecs = [self._literal_pathspec(path) for path in paths]
        rc, output, error = git(repo, "commit", "--only", "-m", message, "--", *pathspecs)
        if rc:
            raise RuntimeError(error or output or "Could not commit the selected files.")
        self.q.put(("log", f"Created commit: {message}"))
        self.q.put(("status", "Commit created. Press Start / Resume to push it."))

    def _remember_repo(self, path):
        path = path.strip()
        if not path:
            return
        path = os.path.abspath(path)
        known = {os.path.normcase(repo) for repo in self.repos}
        if os.path.normcase(path) not in known:
            self.repos.append(path)
            self.repo_selector["values"] = self.repos

    def detect(self):
        rc, out, _ = git(self.repo.get(), "rev-parse", "--abbrev-ref", "HEAD")
        if rc == 0:
            self.branch.set(out)
            self._remember_repo(self.repo.get())
            self._save()

    def _validate(self):
        repo = self.repo.get().strip()
        if not repo or git(repo, "rev-parse", "--is-inside-work-tree")[0] != 0:
            messagebox.showerror("Error", "Choose a valid git repository folder.")
            return False
        if not self.branch.get().strip():
            self.detect()
        if not self.branch.get().strip():
            messagebox.showerror("Error", "Branch is empty.")
            return False
        return True

    def check(self):
        if not self._validate():
            return
        self._remember_repo(self.repo.get())
        self._save()
        n = len(self._pending())
        self.status.set(f"{n} commit(s) not on the server yet.")
        self.log(f"Status: {n} commit(s) still to push (last known server state; "
                 f"Start fetches and continues).")

    def _launch(self, target, can_pause=False, validate=True):
        if validate and not self._validate():
            return
        if validate:
            self._remember_repo(self.repo.get())
        self._save()
        self.pause_flag = self.kill_flag = False
        self.auth_error = False
        self._busy(True, can_pause)
        self.thread = threading.Thread(target=self._wrap(target), daemon=True)
        self.thread.start()

    def _wrap(self, target):
        def run():
            try:
                target()
            except Exception as e:
                self.q.put(("log", f"ERROR: {e}"))
            finally:
                self.q.put(("done",))
        return run

    def start(self):
        self._launch(self._run, can_pause=True)

    def signin(self):
        previous_accounts = tuple(self.accounts)
        self._launch(lambda: self._signin(previous_accounts), validate=False)

    def test_access(self):
        self._launch(self._test)

    def forget(self):
        username = self._selected_account()
        if username not in self.accounts:
            messagebox.showerror("Error", "Select a saved account from the dropdown first.")
            return
        display_name = self._account_label(username)
        try:
            self._forget_account(username)
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            messagebox.showerror("Error", f"Could not remove the saved login: {e}")
            return
        self.accounts = [account for account in self.accounts if account != username]
        self.account_labels.pop(username, None)
        self.account_selector["values"] = self._account_values()
        self.user.set(self._account_label(self.accounts[0]) if self.accounts else "")
        self.b_rename.config(state="normal" if self.accounts else "disabled")
        self.b_forget.config(state="normal" if self.accounts else "disabled")
        self._save()
        self.log(f"Saved GitHub login '{display_name}' ({username}) removed. Other accounts were kept.")
        self.status.set("Selected login removed.")

    def rename_account(self):
        username = self._selected_account()
        if username not in self.accounts:
            messagebox.showerror("Error", "Select a saved account from the dropdown first.")
            return
        display_name = simpledialog.askstring(
            "Rename account", f"Display name for GitHub account '{username}':",
            initialvalue=self._account_label(username), parent=self)
        if display_name is None:
            return
        display_name = display_name.strip()
        if not display_name:
            messagebox.showerror("Error", "The display name cannot be empty.")
            return
        if any(
            account != username
            and self._account_label(account).casefold() == display_name.casefold()
            for account in self.accounts
        ):
            messagebox.showerror("Error", "That display name is already in use.")
            return
        if display_name == username:
            self.account_labels.pop(username, None)
        else:
            self.account_labels[username] = display_name
        self.account_selector["values"] = self._account_values()
        self.user.set(self._account_label(username))
        self._save()
        self.log(f"Account '{username}' is now displayed as '{display_name}'. Credentials are unchanged.")
        self.status.set("Account display name updated.")

    def pause(self):
        self.pause_flag = True
        self.status.set("Will pause after the current chunk finishes…")

    def stop_now(self):
        self.kill_flag = True
        self.pause_flag = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    # ---------- credentials ----------
    def _base(self, proxy=False, username=None):
        base = ["git", "-C", self.repo.get().strip()]
        if proxy and self.meter is None:
            # no byte meter: use git's default (streaming) buffer so its "Writing objects"
            # percentage follows the real upload instead of jumping to 100% at once
            base += ["-c", "http.postBuffer=1048576"]
        else:
            base += ["-c", "http.postBuffer=524288000"]
        if proxy and self.meter is not None:
            base += ["-c", f"http.proxy=http://127.0.0.1:{self.meter.port}"]
        if self.http11.get():
            base += ["-c", "http.version=HTTP/1.1"]
        u = self._selected_account() if username is None else username.strip()
        if u:
            base += ["-c", f"credential.https://github.com.username={u}"]
        # make sure a credential helper (Git Credential Manager) is used
        if git(self.repo.get().strip(), "config", "--get", "credential.helper")[0] != 0 and os.name == "nt":
            base += ["-c", "credential.helper=manager"]
        return base

    def _forget_account(self, username):
        data = f"protocol=https\nhost=github.com\nusername={username}\n\n"
        result = subprocess.run(
            ["git", "credential", "reject"], input=data, text=True,
            capture_output=True, creationflags=NOWIN, env=ENV, timeout=30)
        if result.returncode:
            detail = result.stderr.strip() or f"git credential reject exited with code {result.returncode}"
            raise RuntimeError(detail)

    def _access_cmd(self, username=None):
        remote = self.remote.get().strip()
        branch = self.branch.get().strip()
        # --dry-run still contacts the server and needs WRITE access to succeed
        return self._base(username=username) + ["push", "--dry-run", remote, f"HEAD:refs/heads/{branch}"]

    def _list_github_accounts(self):
        result = subprocess.run(
            ["git", "credential-manager", "github", "list"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=NOWIN, env=ENV, timeout=30)
        if result.returncode:
            detail = result.stderr.strip() or f"Git Credential Manager exited with code {result.returncode}"
            raise RuntimeError(f"Could not list saved GitHub accounts: {detail}")
        return list(dict.fromkeys(
            account.strip() for account in result.stdout.splitlines() if account.strip()))

    def _signin(self, previous_accounts):
        self.q.put(("log", "Opening browser to add a GitHub account. Existing saved logins will be kept."))
        self.q.put(("status", "Waiting for GitHub sign-in…"))
        cmd = [
            "git", "-c", "credential.guiSoftwareRendering=true",
            "credential-manager", "github", "login", "--browser"]
        self.proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=NOWIN, env={**os.environ, "GIT_TERMINAL_PROMPT": "1"})
        output, _ = self.proc.communicate()
        if self.proc.returncode == 0:
            accounts = self._list_github_accounts()
            if not accounts:
                raise RuntimeError(
                    "Sign-in completed, but Git Credential Manager returned no saved GitHub accounts.")
            previous = {account.casefold() for account in previous_accounts}
            new_accounts = [account for account in accounts if account.casefold() not in previous]
            selected = new_accounts[0] if new_accounts else ""
            self.q.put(("accounts", accounts, selected))
            if selected:
                self.q.put(("log", f"Signed in as '{selected}'. The account was added to the account list."))
                self.q.put(("status", f"Signed in as {selected}."))
            else:
                self.q.put(("log", "Sign-in complete. Choose the GitHub account from the account list."))
                self.q.put(("status", "GitHub accounts updated."))
        else:
            for line in output.decode("utf-8", "replace").splitlines():
                if not line.startswith("password="):
                    self.q.put(("log", line))
            self.q.put(("log", "GitHub sign-in did not complete."))
            self.q.put(("status", "Sign-in failed."))

    def _test(self):
        self.q.put(("status", "Testing push access…"))
        rc = self._run_stream(self._access_cmd())
        if rc == 0:
            self.q.put(("log", "OK: you have push access with the saved login."))
            self.q.put(("status", "Push access OK."))
        else:
            self._explain_failure()

    def _explain_failure(self):
        if self.proxy_error and not self.auth_error:
            self.q.put(("log", "The live upload meter's local proxy caused a problem. Uncheck "
                               "'Live upload meter' and press Start / Resume again."))
            self.q.put(("status", "Proxy problem: turn off the live meter."))
            return
        if self.auth_error:
            who = f" (currently signed in as '{self.denied_user}')" if self.denied_user else ""
            self.q.put(("log", f"Permission denied{who}. GitHub denied this account access to the repository. "
                               "Choose another saved account or ask the owner to grant the required access."))
            self.q.put(("status", "Selected account lacks repository access."))
        else:
            self.q.put(("log", "Failed or interrupted. Press Start / Resume to continue."))
            self.q.put(("status", "Interrupted."))

    # ---------- git logic ----------
    def _pending(self):
        repo, remote, branch = self.repo.get().strip(), self.remote.get().strip(), self.branch.get().strip()
        ref = f"refs/remotes/{remote}/{branch}"
        if git(repo, "rev-parse", "--verify", "--quiet", ref)[0] == 0:
            args = ["rev-list", "--topo-order", "--reverse", f"{ref}..HEAD"]
        else:
            args = ["rev-list", "--topo-order", "--reverse", "HEAD", "--not", f"--remotes={remote}"]
        rc, out, _ = git(repo, *args)
        return out.split() if rc == 0 and out else []

    # ---------- split a big commit into smaller ones ----------
    def _split_plan(self, limit_mb):
        """Return ((batches, total_bytes), None) or (None, error_text).
        batches = list of (paths, size_bytes), each up to limit_mb (a bigger single file gets its own part)."""
        repo, remote, branch = self.repo.get().strip(), self.remote.get().strip(), self.branch.get().strip()
        ref = f"refs/remotes/{remote}/{branch}"
        if git(repo, "rev-parse", "--verify", "--quiet", ref)[0] != 0:
            return None, "The branch is not on the server yet. Click Start once so it can check the server, then try again."
        if git(repo, "merge-base", "--is-ancestor", ref, "HEAD")[0] != 0:
            return None, "Your branch and the server branch have diverged. Sync them in GitHub Desktop first."
        if git(repo, "status", "--porcelain", "--untracked-files=no")[1]:
            return None, "You have uncommitted changes. Commit or stash them first, then split."
        if not git(repo, "rev-list", f"{ref}..HEAD")[1]:
            return None, "Nothing to push, so there is nothing to split."

        r = subprocess.run(["git", "-C", repo, "diff", "--raw", "-z", "--no-abbrev", "--no-renames", ref, "HEAD"],
                           capture_output=True, creationflags=NOWIN, env=ENV)
        if r.returncode != 0:
            return None, "Could not read the changes: " + r.stderr.decode("utf-8", "replace").strip()
        parts = r.stdout.split(b"\0")
        items = []  # (path, sha or None)
        i = 0
        while i + 1 < len(parts):
            f = parts[i].decode("ascii", "replace").lstrip(":").split()
            path = parts[i + 1].decode("utf-8", "surrogateescape")
            status, dstmode, dstsha = f[4][0], f[1], f[3]
            items.append((path, None if status == "D" or dstmode == "160000" else dstsha))
            i += 2
        if not items:
            return None, "No file changes found."

        shas = sorted({s for _, s in items if s})
        sizes = {}
        if shas:
            c = subprocess.run(["git", "-C", repo, "cat-file", "--batch-check=%(objectname) %(objectsize)"],
                               input="\n".join(shas) + "\n", capture_output=True, text=True,
                               creationflags=NOWIN, env=ENV)
            for line in c.stdout.splitlines():
                sha, _, sz = line.partition(" ")
                if sz.isdigit():
                    sizes[sha] = int(sz)

        limit = int(limit_mb * 1024 * 1024)
        batches, cur, cur_size, total = [], [], 0, 0
        for path, sha in items:
            size = sizes.get(sha, 0) if sha else 0
            total += size
            if cur and cur_size + size > limit:
                batches.append((cur, cur_size))
                cur, cur_size = [], 0
            cur.append(path)
            cur_size += size
        if cur:
            batches.append((cur, cur_size))
        if len(batches) < 2:
            return None, f"Everything already fits in one part of {limit_mb:g} MB. Choose a smaller size."
        return (batches, total), None

    def split(self):
        if not self._validate():
            return
        try:
            mb = float(self.split_mb.get())
            if mb <= 0:
                raise ValueError
        except Exception:
            messagebox.showerror("Error", "Enter a size in MB (for example 10).")
            return
        plan, err = self._split_plan(mb)
        if err:
            self.log("Split: " + err)
            messagebox.showinfo("Split", err)
            return
        batches, total = plan
        limit = mb * 1024 * 1024
        too_big = sum(1 for _, s in batches if s > limit)
        text = (f"The unpushed changes ({total / 1048576:.1f} MB in "
                f"{sum(len(p) for p, _ in batches)} file(s)) will be split into {len(batches)} commits "
                f"of up to {mb:g} MB each.\n\n"
                "Your files stay exactly the same, but your original unpushed commits "
                "(and any merge commit) are replaced by these new parts.\n"
                "A backup branch is created first, so nothing is lost.")
        if too_big:
            text += (f"\n\n{too_big} part(s) are bigger than {mb:g} MB because a single file "
                     "cannot be split. They will be alone in their own commit.")
        text += "\n\nContinue?"
        if not messagebox.askyesno("Split big commit", text):
            return
        self._launch(lambda: self._split_apply(batches))

    def _split_apply(self, batches):
        repo, remote, branch = self.repo.get().strip(), self.remote.get().strip(), self.branch.get().strip()
        ref = f"refs/remotes/{remote}/{branch}"
        n = len(batches)
        base = git(repo, "rev-parse", ref)[1]
        subject = git(repo, "log", "-1", "--format=%s")[1] or "Upload"
        backup = "backup-before-split-" + time.strftime("%Y%m%d-%H%M%S")
        if git(repo, "branch", backup, "HEAD")[0] != 0:
            self.q.put(("log", "Could not create the backup branch. Nothing was changed."))
            return
        self.q.put(("log", f"Backup branch created: {backup} (you can delete it later)."))

        def restore(reason):
            git(repo, "reset", "-q", "--hard", backup)
            self.q.put(("log", f"{reason} Everything was restored to how it was before."))
            self.q.put(("status", "Split cancelled, nothing changed."))

        if git(repo, "reset", "-q", base)[0] != 0:
            restore("Could not prepare the split.")
            return
        for idx, (paths, size) in enumerate(batches, 1):
            if self.kill_flag:
                restore("Stopped.")
                return
            data = b"\0".join(p.encode("utf-8", "surrogateescape") for p in paths) + b"\0"
            a = subprocess.run(["git", "--literal-pathspecs", "-C", repo, "add", "-A",
                                "--pathspec-from-file=-", "--pathspec-file-nul"],
                               input=data, capture_output=True, creationflags=NOWIN, env=ENV)
            if a.returncode != 0:
                restore("Could not add files: " + a.stderr.decode("utf-8", "replace").strip())
                return
            c = subprocess.run(["git", "-C", repo, "commit", "-q", "-m", f"{subject} (part {idx}/{n})"],
                               capture_output=True, creationflags=NOWIN, env=ENV)
            if c.returncode != 0:
                restore("Could not commit: " + (c.stderr or c.stdout).decode("utf-8", "replace").strip())
                return
            self.q.put(("log", f"Part {idx}/{n}: {len(paths)} file(s), {size / 1048576:.1f} MB"))
            self.q.put(("status", f"Creating part {idx}/{n}…"))

        if git(repo, "diff", "--quiet", backup, "HEAD")[0] != 0:
            restore("Check failed: the result did not match your original files.")
            return
        self.q.put(("log", f"Done: {n} smaller commits created. Set 'Commits per chunk' to 1 "
                           "and click Start / Resume."))
        self.q.put(("status", f"Split into {n} commits. Ready to push."))

    def _tick(self):
        """Runs every second in the window: real upload speed from the counting proxy."""
        try:
            m = self.meter
            if m is not None and self.pushing:
                up = m.up
                sample = max(up - self.last_up, 0)
                self.speeds.append(sample)
                self.last_up = up
                # smoothed speed (used for "time left"); ignores the idle seconds before upload starts
                if self.speed_ema <= 0:
                    self.speed_ema = float(sample)
                else:
                    self.speed_ema = 0.8 * self.speed_ema + 0.2 * sample
                self._draw_graph()
                self._render(up - self.base_up, True)
        except Exception:
            pass
        self.after(1000, self._tick)

    @staticmethod
    def _fmt_eta(sec):
        sec = int(max(sec, 1))
        if sec >= 3600:
            return f"{sec // 3600}h {sec % 3600 // 60:02d}m"
        return f"{sec // 60}m {sec % 60:02d}s"

    def _chunk_expected(self):
        """Bytes this chunk needs on the wire. git's own 'Writing objects' size is the source:
        at 100% it is the exact pack size. git's PERCENT is never used as upload progress,
        because git reaches 100% as soon as the pack is in its buffer, long before it is sent."""
        if self.cur_bytes > 0:
            pct = max(self.chunk_pct, 1)
            pack = self.cur_bytes if self.chunk_pct >= 100 else self.cur_bytes * 100 / pct
        else:
            pack = self.est_chunk
        return int(pack * 1.01 + 2048) if pack else 0

    def _overall(self, sent_chunk, running):
        """-> (bytes done, bytes expected in total) for the whole push, from real bytes."""
        i, n = self.chunk_i, self.chunk_n
        if i <= 0 or n <= 0:
            return 0, 0
        if running:
            prev_avg = self.sent_done / (i - 1) if i > 1 else 0
            cur_total = max(self._chunk_expected() or prev_avg, sent_chunk)
            avg = (self.sent_done + cur_total) / i
            return self.sent_done + sent_chunk, self.sent_done + cur_total + (n - i) * avg
        avg = self.sent_done / i
        return self.sent_done, self.sent_done + (n - i) * avg

    def _render(self, sent_chunk, running, completed=False):
        mb = 1024 * 1024
        done, total = self._overall(sent_chunk, running)
        frac = 1.0 if completed else (min(done / total, 0.99) if total > 0 else 0.0)
        self.pb["value"] = frac * 100
        txt = f"Uploaded {done / mb:.2f} MB"
        if total > 0 and not completed:
            txt += f" of about {total / mb:.1f} MB"
        txt += f"   |   push progress {frac * 100:.0f}%"
        speed = self.speed_ema
        if running:
            txt += f"   |   now {speed / mb:.2f} MB/s ({speed * 8 / 1e6:.1f} Mbps)"
            exp = self._chunk_expected()
            if self.chunk_pct >= 100 and exp and sent_chunk >= exp * 0.995:
                txt += "   |   all data sent, waiting for GitHub to finish\u2026"
            elif total > done and speed > 1024:
                txt += f"   |   about {self._fmt_eta((total - done) / speed)} left"
            else:
                txt += "   |   calculating time left\u2026"
        if self.chunk_n:
            txt += f"   |   chunk {self.chunk_i}/{self.chunk_n}"
        el = int(time.time() - self.push_started)
        txt += f"   |   time {el // 60}:{el % 60:02d}"
        self.up.set(txt)

    def _show_bytes(self, sent, total, speed, ci, cn, chunk_pct, active, completed):
        if self.meter is not None and active:
            return  # the live meter updates this line every second
        if speed and not completed:
            self.speed_ema = float(speed)
        self._render(self.cur_bytes if active else 0, active, completed)

    def _draw_graph(self):
        c = self.graph
        c.delete("all")
        data = list(self.speeds)
        if not data:
            return
        w = max(c.winfo_width(), 300)
        h = int(c["height"])
        peak = max(max(data), 1)
        bw = w / self.speeds.maxlen
        for i, v in enumerate(data):
            x = w - (len(data) - i) * bw
            bh = v / peak * (h - 16)
            c.create_rectangle(x, h - bh, x + bw - 1, h, fill="#3b82f6", outline="")
        c.create_text(4, 2, anchor="nw", fill="#666666",
                      text=f"upload speed per second (last {len(data)} s)   peak {peak / 1048576:.2f} MB/s")

    def _emit_bytes(self, speed=0, completed=False):
        self.q.put(("bytes", self.sent_done + self.cur_bytes, self.total_bytes,
                    speed, self.chunk_i, self.chunk_n, self.chunk_pct, self.pushing, completed))

    def _progress(self, text):
        if "Writing objects" not in text:
            return
        m = PROG.search(text)
        if not m:
            return
        self.chunk_pct = int(m.group(1))
        self.cur_bytes = int(float(m.group(2)) * UNITS[m.group(3)])
        speed = int(float(m.group(4)) * UNITS[m.group(5)]) if m.group(4) else 0
        self._emit_bytes(speed)

    def _estimate_size(self, remote, branch):
        """Approximate size of everything still to upload (packs it locally, counts bytes)."""
        repo = self.repo.get().strip()
        ref = f"refs/remotes/{remote}/{branch}"
        if git(repo, "rev-parse", "--verify", "--quiet", ref)[0] == 0:
            rl = [f"{ref}..HEAD"]
        else:
            rl = ["HEAD", "--not", f"--remotes={remote}"]
        try:
            p1 = subprocess.Popen(["git", "-C", repo, "rev-list", "--objects", *rl],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=NOWIN, env=ENV)
            p2 = subprocess.Popen(["git", "-C", repo, "pack-objects", "--stdout", "-q"],
                                  stdin=p1.stdout, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=NOWIN, env=ENV)
            p1.stdout.close()
            self.proc = p2
            total = 0
            while True:
                b = p2.stdout.read(1 << 20)
                if not b:
                    break
                total += len(b)
                if self.kill_flag:
                    p2.kill()
                    p1.kill()
                    return None
            p2.wait()
            p1.wait()
            return total if p2.returncode == 0 and total > 0 else None
        except Exception:
            return None

    def _chunk_tips(self, commits, n):
        """Last commit of each chunk. GitHub only accepts a push if the pushed commit already
        contains everything on the server, so chunk ends that do not (this happens when your
        history has a merge with newer server commits) are merged into the next chunk."""
        repo, remote, branch = self.repo.get().strip(), self.remote.get().strip(), self.branch.get().strip()
        tips = [commits[min(i + n, len(commits)) - 1] for i in range(0, len(commits), n)]
        ref = f"refs/remotes/{remote}/{branch}"
        if git(repo, "rev-parse", "--verify", "--quiet", ref)[0] == 0:
            ok = [t for t in tips if git(repo, "merge-base", "--is-ancestor", ref, t)[0] == 0]
            head = git(repo, "rev-parse", "HEAD")[1]
            if not ok or ok[-1] != head:
                ok.append(head)
            if len(ok) < len(tips):
                self.q.put(("log", "Your history includes a merge with newer commits from GitHub, "
                                   "so some commits are sent together in one chunk."))
            tips = ok
        return tips

    def _scan(self, text):
        if "proxy" in text.lower():
            self.proxy_error = True
        m = re.search(r"denied to ([\w.-]+?)\.?$", text)
        if m:
            self.denied_user = m.group(1)
            self.auth_error = True
        if ("returned error: 403" in text or "Authentication failed" in text
                or "could not read Username" in text or "Permission to" in text):
            self.auth_error = True

    def _run_stream(self, cmd):
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     creationflags=NOWIN, env=ENV)
        buf = b""
        while True:
            ch = self.proc.stdout.read(1)
            if not ch:
                break
            if ch in (b"\r", b"\n"):
                text = buf.decode("utf-8", "replace").strip()
                buf = b""
                if text:
                    self._scan(text)
                    self._progress(text)
                    self.q.put(("status" if ch == b"\r" else "log", text))
            else:
                buf += ch
        if buf.strip():
            text = buf.decode("utf-8", "replace").strip()
            self._scan(text)
            self._progress(text)
            self.q.put(("log", text))
        return self.proc.wait()

    def _run(self):
        self.meter = None
        self.speeds.clear()
        self.speed_ema = 0.0
        self.est_chunk = 0
        if self.live.get():
            try:
                self.meter = CountingProxy()
            except Exception as e:
                self.q.put(("log", f"Live meter not available ({e}). Continuing without it."))
        try:
            self._run_inner()
        finally:
            self.pushing = False
            if self.meter is not None:
                self.meter.close()
                self.meter = None

    def _run_inner(self):
        remote, branch = self.remote.get().strip(), self.branch.get().strip()
        push_account = self._selected_account()
        repo_key = self._repo_key(self.repo.get())
        n = max(1, self.chunk.get())
        minutes = max(0, self.minutes.get())
        deadline = time.time() + minutes * 60 if minutes else None

        self.q.put(("status", "Checking what the server already has…"))
        fetch_rc = self._run_stream(self._base(username=push_account) + ["fetch", remote, branch])
        if self.kill_flag:
            self.q.put(("log", "Stopped."))
            return
        if fetch_rc != 0 and self.auth_error:
            self._explain_failure()
            return

        commits = self._pending()
        if not commits:
            self.q.put(("log", "Nothing to push. Everything is already on the server."))
            self.q.put(("status", "Up to date."))
            self.q.put(("progress", 1, 1))
            return

        tips = self._chunk_tips(commits, n)
        total = len(tips)
        self.q.put(("log", f"{len(commits)} commit(s) to push in {total} chunk(s) of up to {n}."))
        self.sent_done = 0
        self.cur_bytes = 0
        self.chunk_i, self.chunk_n = 0, total
        self.q.put(("status", "Calculating upload size…"))
        self.total_bytes = self._estimate_size(remote, branch)
        if self.kill_flag:
            self.q.put(("log", "Stopped."))
            return
        self.push_started = time.time()
        self.est_chunk = int(self.total_bytes // total) if self.total_bytes else 0
        if self.total_bytes:
            self.q.put(("log", f"Pre-push pack estimate: about {self.total_bytes / 1048576:.1f} MB "
                               "(actual push size may differ)."))
        self._emit_bytes()

        for i, tip in enumerate(tips, 1):
            if self.pause_flag:
                break
            if deadline and time.time() >= deadline:
                self.q.put(("log", f"Time limit of {minutes} min reached. Press Start later to continue."))
                self.q.put(("status", f"Paused at chunk {i - 1}/{total}."))
                return
            self.q.put(("log", f"--- Chunk {i}/{total} ({tip[:8]}) ---"))
            self.cur_bytes = 0
            self.chunk_pct = 0
            self.chunk_i = i
            self.auth_error = False
            self.proxy_error = False
            m = self.meter
            self.base_up = m.up if m else 0
            self.last_up = self.base_up
            self.t_start = time.time()
            self.pushing = True
            rc = self._run_stream(self._base(proxy=True, username=push_account) +
                                  ["push", "--progress", remote, f"{tip}:refs/heads/{branch}"])
            self.pushing = False
            real = (m.up - self.base_up) if m else self.cur_bytes
            if rc != 0:
                self.cur_bytes = 0  # the interrupted chunk is discarded by GitHub
                self._emit_bytes()
                self._explain_failure()
                return
            self.sent_done += real
            self.cur_bytes = 0
            self.chunk_pct = 100
            if i == total:
                self.total_bytes = self.sent_done
            self._emit_bytes(completed=(i == total))
            self.q.put(("status", f"Chunk {i}/{total} done."))

        if self.pause_flag:
            self.q.put(("log", "Paused. Press Start / Resume to continue."))
            self.q.put(("status", "Paused."))
        else:
            if push_account:
                self.q.put(("repo_account", repo_key, push_account))
            self.q.put(("log", "All commits pushed."))
            self.q.put(("status", "Finished."))


if __name__ == "__main__":
    App().mainloop()
