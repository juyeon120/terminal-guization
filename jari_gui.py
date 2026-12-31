"""jari 창: 폴더 지도를 트리로 보고, 고른 폴더를 바로 Claude·탐색기·터미널로 연다. `jari gui` 로 실행한다.

찾기·정리·되돌리기는 모두 jari.py 의 것을 그대로 쓴다. 여기에는 화면만 있다.
"""
import argparse
import contextlib
import ctypes
import io
import os
import queue
import re
import subprocess
import sys
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import jari

FONT = "맑은 고딕"
BG, PANEL, LINE, TEXT, MUTED, ACCENT, SELECT = "#f4f5f7", "#ffffff", "#dfe2e7", "#1f2328", "#6b7280", "#2f6feb", "#dbe7ff"
GROUP_COLOR = {"dev": "#3b82f6", "system": "#8b5cf6", "chat": "#10b981", "동기화 폴더": "#f59e0b",
               "작업 폴더 밖": "#ef4444", "최상위 (자리 없음)": "#ef4444"}
GROUP_LABEL = {"dev": "dev · 개발", "system": "system · PC 설정", "chat": "chat · 대화·조사", "downloads": "downloads · 받은 파일",
               "tmp": "tmp · 임시", "archive": "archive · 보관"}
WSL_COLOR = "#e0662f"
OPEN_FIRST = {"dev", "system", "chat", "작업 폴더 밖", "최상위 (자리 없음)"}
SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16">{}</svg>'
FOLDER = SVG.format('<path fill="{0}" d="M1 4a1.5 1.5 0 0 1 1.5-1.5h3.6l1.6 1.8h5.8A1.5 1.5 0 0 1 15 5.800v6.200a1.500 1.500 0 0 1-1.500 1.500h-11A1.500 1.500 0 0 1 1 12z"/>')
FILE = SVG.format('<path fill="#fff" stroke="#9aa3af" d="M3.500 1.500h6l3 3v10h-9z"/><path fill="none" stroke="#9aa3af" d="M9.500 1.500v3h3"/>')
CHAT = SVG.format('<path fill="#d97757" d="M3 2.500h10A1.500 1.500 0 0 1 14.500 4v6A1.500 1.500 0 0 1 13 11.500H8L4.500 14.500v-3H3A1.500 1.500 0 0 1 1.500 10V4A1.500 1.500 0 0 1 3 2.500z"/>')
# 두 번 눌렀을 때 바로 여는 파일. 나머지는 실행될 수 있어서 탐색기에서 위치만 보여준다
VIEW_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".html", ".xlsx", ".docx", ".pptx", ".csv", ".mp4", ".mp3"}
MAX_CHILDREN = 300
RELOAD_AFTER = 60       # 이만큼(초) 지난 뒤 창으로 돌아오면 다시 읽는다


# ---------- 바깥 프로그램 열기 ----------

WINDOWS = Path(os.environ.get("SystemRoot", r"C:\Windows"))

def terminal_command(path, claude=None, distro=None):
    """path 에서 터미널을 여는 명령. claude 는 None(터미널만), ""(새 대화), 또는 이어 할 대화 id.

    WSL 안의 폴더이거나 distro 를 주면 그 WSL 의 셸로 연다.
    """
    if claude and not re.fullmatch(r"\w[\w-]*", claude):
        raise ValueError(f"대화 id 가 이상합니다: {claude}")
    run = f"claude --resume {claude}" if claude else "claude"
    wt = jari.find_tool("wt")
    if (inside := jari.wsl_split(path)) or distro:
        # --cd 는 리눅스 경로와 C:\ 경로를 모두 받는다. wt 는 ; 를 탭 나누기로 읽으므로 명령에는 쓰지 않는다
        name, folder = inside or (distro, str(path))
        shell = [jari.wsl_exe(), "-d", name, "--cd", folder.replace(";", "\\;") if wt else folder]
        if claude is not None:      # 로그인 셸이라야 ~/.local/bin 의 claude 를 찾는다. 끝나면 셸이 남는다
            shell += ["--exec", "bash", "-lic", f"{run} || true && exec bash -li"]
        return [wt, *shell] if wt else shell
    shell = [jari.find_tool("pwsh") or str(WINDOWS / "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoExit"]
    if claude is not None:
        shell += ["-Command", run]
    return [wt, "-d", str(path).replace(";", "\\;"), *shell] if wt else shell


def open_terminal(path, claude=None, distro=None):
    cmd = terminal_command(path, claude, distro)
    subprocess.Popen(cmd, cwd=None if distro or jari.wsl_split(path) else path, creationflags=0 if cmd[0].lower().endswith("wt.exe") else subprocess.CREATE_NEW_CONSOLE)


def open_explorer(path):
    exe = WINDOWS / "explorer.exe"
    subprocess.Popen(f'"{exe}" "{path}"' if path.is_dir() else f'"{exe}" /select,"{path}"')


def file_action(path):
    ext = path.suffix.lower()
    if ext in VIEW_EXT:
        return "view"
    if ext in jari.TEXT_EXT | jari.CODE_EXT or path.name.lower() in (".gitignore", ".env.example", "license", "dockerfile", "makefile"):
        return "text"
    return "reveal"


def open_file(path):
    act = file_action(path)
    if act == "view":
        os.startfile(path)
    elif act == "text":
        subprocess.Popen([str(WINDOWS / "System32/notepad.exe"), str(path)])
    else:
        open_explorer(path)


# ---------- 트리에 넣을 것 ----------

class Node:
    def __init__(self, kind, path=None, unit=None, about="", used=0, session=None, said=None, distro=None):
        self.kind = kind            # group / unit / dir / file / session / wsl(읽지 못한 배포판)
        self.path, self.unit, self.about, self.used = path, unit, about, used
        self.session, self.said, self.distro = session, said, distro


def tree_rows(root, groups, notes={}):
    """묶음마다 (부모 id, id, 이름, Node) 를 부모가 먼저 오게 만든다. 여러 겹 아래의 폴더는 중간 폴더도 넣는다."""
    out, seen = [], set()
    for g, rows in groups:
        gid = "group:" + g
        out.append(("", gid, f"{GROUP_LABEL.get(g, g)}  ({len(rows)})", Node("group", root if g.startswith("WSL") else root / g if g in jari.ROLES else None)))
        for used, u, about in rows:
            if root not in u.path.parents:
                out.append((gid, str(u.path), str(u.path), Node("unit", u.path, u, about, used)))
                continue
            parts = u.path.relative_to(root).parts
            if u.role == "wsl":         # 역할 폴더가 없으니 맨 위 폴더부터 보여준다
                parts = (root.name, *parts)
            nested = len(parts) > 1
            parent, at = gid, root if u.role == "wsl" else root / parts[0] if nested else root
            for name in parts[1:-1] if nested else ():
                at = at / name
                if str(at) not in seen:
                    seen.add(str(at))
                    out.append((parent, str(at), name, Node("dir", at, used=used, about=notes.get(at.relative_to(root).as_posix(), ""))))
                parent = str(at)
            seen.add(str(u.path))
            out.append((parent, str(u.path), parts[-1], Node("unit", u.path, u, about, used)))
    return out


def folder_children(path):
    """폴더 바로 아래 항목(폴더 먼저)과, 너무 많아 뺀 개수."""
    kids = [k for k in jari.listdir(path) if k.name not in jari.SKIP]
    kids.sort(key=lambda k: not k.is_dir())
    return kids[:MAX_CHILDREN], max(0, len(kids) - MAX_CHILDREN)


# ---------- 작업 폴더 고르기 ----------

def pick_wsl_root(parent, distro):
    """이 배포판에서 보여줄 작업 폴더를 고르게 하고 기억한다. 취소하면 None."""
    while True:
        chosen = filedialog.askdirectory(parent=parent, title=f"WSL · {distro.name} 작업 폴더 고르기", mustexist=True,
                                         initialdir=str(distro.root if distro.root.is_dir() else distro.home))
        if not chosen:
            return None
        root = Path(chosen)
        inside = jari.wsl_split(root)
        reason = jari.unsafe_root(root) if inside and inside[0] == distro.name else f"WSL · {distro.name} 안의 폴더를 골라 주세요."
        if reason:
            messagebox.showwarning("자리", reason, parent=parent)
            continue
        jari.save_wsl_root(distro.name, root)
        return root


def pick_root(parent, start):
    """폴더를 고르게 하고 기억한다. 취소하면 None."""
    while True:
        chosen = filedialog.askdirectory(parent=parent, title="작업 폴더 고르기", mustexist=True, initialdir=str(start))
        if not chosen:
            return None
        root = Path(chosen).resolve()
        if reason := jari.unsafe_root(root):
            messagebox.showwarning("자리", reason, parent=parent)
            continue
        if not jari.wsl_split(root) and not any((root / r).is_dir() for r in jari.ROLES) and messagebox.askyesno(
                "자리", f"{root}\n\n이 안에 역할 폴더({', '.join(jari.ROLES)})를 만들까요?\n있던 파일은 그대로 둡니다. "
                "만들지 않으면 폴더를 볼 수는 있지만 알맞은 자리로 옮겨 주지는 못합니다.", parent=parent):
            make_roles(root)
        jari.save_root(root)
        return root


def make_roles(root):
    for r in jari.ROLES:
        (root / r).mkdir(parents=True, exist_ok=True)


def first_root(root):
    """작업 폴더가 아직 없을 때: 새로 만들거나 있는 폴더를 고른다. 취소하면 None."""
    top = tk.Tk()
    top.withdraw()
    try:
        answer = messagebox.askyesnocancel(
            "자리", f"작업 폴더를 정해 주세요.\n\n예: {root} 를 새로 만듭니다\n아니요: 쓰던 폴더를 고릅니다", parent=top)
        if answer is None:
            return None
        if not answer:
            return pick_root(top, Path.home())
        make_roles(root)
        jari.save_root(root)
        return root
    finally:
        top.destroy()


# ---------- 창 ----------

class App(tk.Tk):
    def __init__(self, root):
        super().__init__()
        self.root_dir = root
        self.ws, self.sessions, self.groups, self.planner = None, [], [], None
        self.wsl, self.wake, self.known = {}, set(), set()      # 배포판 이름 -> (Distro, Workspace, 대화, 묶음)
        self.nodes, self.checked, self.choices = {}, set(), {}
        self.kept, self.kept_choice, self.searching = set(), (), False
        self.loading = self.again = self.working = self.away = False
        self.loaded_at = 0
        self.pool, self.results = ThreadPoolExecutor(1), queue.Queue()
        self.k = self.winfo_fpixels("1i") / 96
        self.title("자리 (jari)")
        self.geometry(f"{self.px(1180)}x{self.px(760)}")
        self.minsize(self.px(820), self.px(480))
        self.configure(bg=BG)
        self._style()
        self._icons()
        self._build()
        self.after(40, self._poll)
        self.reload()

    def px(self, n):
        return round(n * self.k)

    def report_callback_exception(self, exc, val, tb):
        messagebox.showerror("자리", f"{exc.__name__}: {val}", parent=self)

    def _style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure(".", font=(FONT, 10), background=BG, foreground=TEXT, bordercolor=LINE, lightcolor=BG, darkcolor=BG)
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, rowheight=self.px(27), borderwidth=0)
        st.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", TEXT)])
        st.configure("Treeview.Heading", background=BG, foreground=MUTED, relief="flat", padding=self.px(5), font=(FONT, 9))
        st.map("Treeview.Heading", background=[("active", BG)])
        st.configure("TNotebook", borderwidth=0, tabmargins=(self.px(12), self.px(8), 0, 0))
        st.configure("TNotebook.Tab", padding=(self.px(16), self.px(6)), background=BG, foreground=MUTED, borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", PANEL)], foreground=[("selected", TEXT)],
               padding=[("selected", (self.px(16), self.px(6)))], expand=[("selected", (0, 0, 0, 0))])
        for o in ("Vertical", "Horizontal"):        # 화살표 없는 얇은 스크롤바
            st.layout(f"{o}.TScrollbar", [(f"{o}.Scrollbar.trough", {"sticky": "nswe", "children": [
                (f"{o}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
        st.configure("TScrollbar", background="#c3c8d0", troughcolor=PANEL, bordercolor=PANEL, lightcolor="#c3c8d0",
                     darkcolor="#c3c8d0", gripcount=0, arrowsize=self.px(11), relief="flat")
        st.map("TScrollbar", background=[("disabled", PANEL), ("active", "#9aa3af")], lightcolor=[("disabled", PANEL)], darkcolor=[("disabled", PANEL)])
        st.configure("TButton", background=PANEL, relief="solid", bordercolor="#cfd4dc", lightcolor=PANEL, darkcolor=PANEL, borderwidth=1, padding=(self.px(12), self.px(6)))
        st.map("TButton", background=[("disabled", BG), ("active", "#eceff3")], foreground=[("disabled", "#a5abb5")])
        st.configure("Main.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT, font=(FONT, 10, "bold"))
        st.map("Main.TButton", background=[("disabled", "#b9c8e8"), ("active", "#1f5bd1")], foreground=[("disabled", "#ffffff")],
               **{c: [("disabled", "#b9c8e8")] for c in ("bordercolor", "lightcolor", "darkcolor")})
        st.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)])
        st.configure("TEntry", fieldbackground=PANEL, padding=self.px(6))
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("Panel.TLabel", background=PANEL)
        st.configure("Muted.TLabel", background=PANEL, foreground=MUTED, font=(FONT, 9))
        st.configure("Title.TLabel", background=PANEL, font=(FONT, 14, "bold"))
        st.configure("Status.TLabel", foreground=MUTED, font=(FONT, 9))

    def _icons(self):
        def svg(text, size=17):
            return tk.PhotoImage(master=self, data=text, format=f"svg -scaletowidth {self.px(size)}")
        self.folder = {g: svg(FOLDER.replace("{0}", c)) for g, c in {**GROUP_COLOR, "WSL": WSL_COLOR, "": "#9aa3af"}.items()}
        self.file_icon, self.chat_icon = svg(FILE), svg(CHAT)
        self.app_icon = svg(FOLDER.replace("{0}", ACCENT), 48)
        self.iconphoto(True, self.app_icon)

    def _build(self):
        top = ttk.Frame(self, padding=(self.px(12), self.px(12), self.px(12), 0))
        top.pack(fill="x")
        ttk.Label(top, text="찾기").pack(side="left", padx=(0, self.px(8)))
        self.query = tk.StringVar()
        self.entry = ttk.Entry(top, textvariable=self.query, font=(FONT, 11))
        self.entry.pack(side="left", fill="x", expand=True)
        ttk.Button(top, text="새로 고침", command=self.reload).pack(side="left", padx=(self.px(8), 0))
        ttk.Button(top, text="폴더 바꾸기", command=self._change_root).pack(side="left", padx=(self.px(8), 0))
        self.status = ttk.Label(self, style="Status.TLabel", padding=(self.px(14), self.px(5)))
        self.status.pack(side="bottom", fill="x")
        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True)
        self._build_map()
        self._build_tidy()

        self._typing = None
        self.query.trace_add("write", self._typed)
        self.bind("<Control-f>", lambda e: (self.tabs.select(0), self.entry.focus_set(), self.entry.select_range(0, "end")))
        self.bind("<F5>", lambda e: self.reload())
        self.bind("<Escape>", lambda e: self.query.set(""))
        self.bind("<FocusOut>", lambda e: self.after_idle(self._went_away))
        self.bind("<FocusIn>", self._came_back)
        self.entry.bind("<Down>", lambda e: self._focus_first())
        self.entry.focus_set()

    def _tree(self, parent, **kw):
        box = ttk.Frame(parent, style="Panel.TFrame")
        tree = ttk.Treeview(box, selectmode="browse", **kw)
        bar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return box, tree

    def _build_map(self):
        panes = tk.PanedWindow(self.tabs, orient="horizontal", bg=LINE, sashwidth=self.px(5), bd=0)
        self.tabs.add(panes, text="지도")
        box, self.tree = self._tree(panes, columns=("used", "about"))
        self.tree.heading("#0", text="폴더", anchor="w")
        self.tree.heading("used", text="마지막 사용", anchor="w")
        self.tree.heading("about", text="설명", anchor="w")
        self.tree.column("#0", width=self.px(290), minwidth=self.px(180), stretch=False)
        self.tree.column("used", width=self.px(90), minwidth=self.px(70), stretch=False)
        self.tree.column("about", width=self.px(380), minwidth=self.px(100))
        self.tree.tag_configure("group", font=(FONT, 10, "bold"))
        self.tree.tag_configure("dim", foreground=MUTED)
        panes.add(box, stretch="always", minsize=self.px(420))

        side = ttk.Frame(panes, style="Panel.TFrame", padding=self.px(16))
        panes.add(side, stretch="never", width=self.px(370), minsize=self.px(300))
        self.d_title = ttk.Label(side, style="Title.TLabel")
        self.d_about = ttk.Label(side, style="Panel.TLabel")
        self.d_meta = ttk.Label(side, style="Muted.TLabel")
        for w in (self.d_title, self.d_about, self.d_meta):
            w.pack(fill="x", pady=(0, self.px(8)))
        self.d_buttons = ttk.Frame(side, style="Panel.TFrame")
        self.d_buttons.pack(fill="x", pady=(self.px(4), self.px(14)))
        self.d_buttons.columnconfigure((0, 1), weight=1, uniform="b")
        self.d_talks_label = ttk.Label(side, style="Muted.TLabel", text="Claude 대화 (두 번 누르면 이어 하기)")
        self.d_talks_box, self.d_talks = self._tree(side, columns=("when",), show="tree")
        self.d_talks.column("#0", width=self.px(240))
        self.d_talks.column("when", width=self.px(70), stretch=False, anchor="e")
        side.bind("<Configure>", lambda e: [w.configure(wraplength=max(120, e.width - self.px(36)))
                                            for w in (self.d_title, self.d_about, self.d_meta)])

        self.menu = tk.Menu(self, tearoff=0, font=(FONT, 10))
        self.tree.bind("<<TreeviewOpen>>", lambda e: self._fill(self.tree.focus()))
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._show_detail())
        self.tree.bind("<Double-1>", self._double)
        self.tree.bind("<Return>", self._enter)
        self.tree.bind("<Button-3>", self._context)
        self.d_talks.bind("<Double-1>", lambda e: self._resume(self.d_talks.identify_row(e.y)))
        self.d_talks.bind("<Return>", lambda e: self._resume(self.d_talks.focus()))

    def _build_tidy(self):
        page = ttk.Frame(self.tabs, style="Panel.TFrame", padding=self.px(14))
        self.tabs.add(page, text="정리")
        ttk.Label(page, style="Muted.TLabel", text="누르면 체크됩니다. 정리한 것은 지우지 않고 보관함으로 옮기므로 되돌릴 수 있습니다.").pack(fill="x")
        bar = ttk.Frame(page, style="Panel.TFrame")
        bar.pack(side="bottom", fill="x", pady=(self.px(12), 0))
        self.b_tidy = ttk.Button(bar, text="체크한 것 정리", style="Main.TButton", command=self._tidy)
        self.b_undo = ttk.Button(bar, text="마지막 정리 되돌리기", command=self._undo)
        self.b_tidy.pack(side="left")
        self.b_undo.pack(side="left", padx=self.px(8))
        self.t_why = ttk.Label(page, style="Panel.TLabel", justify="left")
        self.t_why.pack(side="bottom", fill="x", pady=(self.px(10), 0))
        box, self.plan = self._tree(page, columns=("level", "size"))
        self.plan.heading("#0", text="정리할 것", anchor="w")
        self.plan.heading("level", text="", anchor="w")
        self.plan.heading("size", text="크기", anchor="e")
        self.plan.column("#0", width=self.px(700))
        self.plan.column("level", width=self.px(110), stretch=False)
        self.plan.column("size", width=self.px(90), stretch=False, anchor="e")
        self.plan.tag_configure("group", font=(FONT, 10, "bold"))
        box.pack(fill="both", expand=True, pady=(self.px(8), 0))
        page.bind("<Configure>", lambda e: self.t_why.configure(wraplength=max(200, e.width - self.px(40))))
        self.plan.bind("<<TreeviewSelect>>", lambda e: self._show_why())
        self.plan.bind("<ButtonRelease-1>", lambda e: self._toggle(self.plan.identify_row(e.y)))
        self.plan.bind("<space>", lambda e: self._toggle(self.plan.focus()))

    # ----- 뒤에서 돌리기 -----

    def job(self, fn, done):
        """fn 을 다른 스레드에서 돌리고 끝나면 done(결과, 오류) 를 화면 스레드에서 부른다."""
        def work():
            try:
                self.results.put((done, fn(), None))
            except Exception as e:
                self.results.put((done, None, e))
        self.pool.submit(work)

    def _poll(self):
        try:
            while True:
                done, value, error = self.results.get_nowait()
                done(value, error)
        except queue.Empty:
            pass
        finally:
            self.after(40, self._poll)

    def reload(self):
        if self.loading:
            self.again = True       # 읽는 중에 바뀐 것이 있으니 끝나면 한 번 더
            return
        self.loading, self.again = True, False
        self.status["text"] = "읽는 중…"

        def scan():
            ws = jari.Workspace(self.root_dir).scan()
            sessions = jari.load_sessions(ws)
            return ws, sessions, jari.map_groups(ws, sessions)
        self.job(scan, self._loaded)

    def _loaded(self, value, error):
        self.loaded_at = time.time()
        if error:
            self.loading = False
            self.status["text"] = f"읽지 못했습니다: {error}"
            return
        ws, talks, self.groups = value
        self.ws, self.own_talks = ws, talks
        self._merge_talks()
        self.draw()
        self.status["text"] = "나머지를 읽는 중…"
        wake = set(self.wake)

        def wsl():
            return [(d, area, t, jari.map_groups(area, t) if area else []) for d, area, t in jari.load_wsl(ws, wake)]
        # WSL 은 읽는 데 몇 초 걸려서 Windows 쪽을 먼저 보여준 뒤에 읽는다
        self.job(wsl, lambda value, error: self._wsl_loaded(value, error, wake))

    def _merge_talks(self):
        self.sessions = sorted([*self.own_talks, *(s for _, _, talks, _ in self.wsl.values() for s in talks)], key=lambda s: -s.ts)

    def _wsl_loaded(self, value, error, wake):
        if not error:
            # 그사이 저절로 꺼진 WSL 은 마지막으로 읽은 모습을 그대로 둔다
            self.wsl = {d.name: self.wsl[d.name] if not d.home and d.name in self.wsl else (d, area, talks, groups)
                        for d, area, talks, groups in value}
            self.wake -= wake
            self._merge_talks()
            self.draw()
        ws, sessions = self.ws, self.sessions
        self.job(lambda: jari.Planner(ws, sessions).run(), lambda planner, e: self._planned(planner, e, error))

    def _planned(self, planner, error, wsl_error=None):
        self.loading = False
        self.planner = planner
        areas = "".join(f"   ·   WSL {n} 폴더 {len(a.units)}개" for n, (_, a, _, _) in self.wsl.items() if a)
        self.status["text"] = (f"정리할 것을 검사하지 못했습니다: {error}" if error else
                               f"{self.root_dir}   ·   폴더 {len(self.ws.units)}개{areas}   ·   대화 {len(self.sessions)}개" +
                               (f"   ·   WSL 을 읽지 못했습니다: {wsl_error}" if wsl_error else ""))
        self.draw_plan()
        if self.again:
            self.reload()

    def _change_root(self):
        if self.loading or self.working:
            self.status["text"] = "읽는 중입니다. 끝난 뒤 다시 눌러 주세요."
            return
        self.working = True         # 고르는 동안 정리나 새로 고침이 시작되지 않게
        try:
            root = pick_root(self, self.root_dir)
        finally:
            self.working = False
        if root and root != self.root_dir:
            os.chdir(root)
            self.root_dir, self.nodes, self.choices, self.kept, self.kept_choice = root, {}, {}, set(), ()
            self.wsl, self.known = {}, set()
            self.tree.delete(*self.tree.get_children())
            self.reload()

    def _went_away(self):
        with contextlib.suppress(KeyError):     # 메뉴가 떠 있을 때 Tk 가 내는 오류
            self.away = self.away or self.focus_get() is None

    def _came_back(self, e):
        if self.away and self.ws and not self.working and time.time() - self.loaded_at > RELOAD_AFTER:
            self.reload()
        self.away = False

    # ----- 지도 -----

    def _typed(self, *_):
        if self._typing:
            self.after_cancel(self._typing)
        self._typing = self.after(180, lambda: (self.tabs.select(0), self.draw()))

    def draw(self):
        if not self.ws:
            return
        words = self.query.get().split()
        tree = self.tree
        opened = {i for i in self.nodes if tree.exists(i) and tree.item(i, "open")}
        was_search, self.searching = self.searching, bool(words)
        chosen, top = tree.selection(), tree.yview()[0]
        if not words and was_search:        # 찾기를 끝내면 찾기 전에 펼치고 골라 둔 모습으로
            opened, chosen = self.kept, chosen or self.kept_choice
        elif words and not was_search:
            self.kept, self.kept_choice = opened, chosen
        tree.delete(*tree.get_children())
        self.nodes = {}

        matched, talks, groups = {}, [], self.groups
        if words:
            hits, talks = jari.search(self.ws, self.sessions, words)
            for _, area, _, _ in self.wsl.values():
                hits += jari.search(area, [], words)[0] if area else []
            matched = {u.path: names for u, names in hits}
        areas = [(self.ws, groups), *((area, g) for _, area, _, g in self.wsl.values() if area)]
        if words:
            areas = [(ws, [(g, keep) for g, rows in groups if (keep := [r for r in rows if r[1].path in matched])]) for ws, groups in areas]
        for parent, iid, text, node in [row for ws, groups in areas for row in tree_rows(ws.root, groups, ws.notes)]:
            g = self._group_of(parent or iid)
            tags = ("group",) if node.kind == "group" else ("dim",) if node.used and time.time() - node.used > 60 * 86400 else ()
            fresh = node.kind == "group" and iid not in self.known and (iid[6:] in OPEN_FIRST or iid.startswith("group:WSL"))
            self._insert(parent, iid, text, node, self._icon(g), tags, opened=bool(words) and node.kind != "unit" or fresh)
            if names := matched.get(node.path) if node.kind == "unit" else None:
                for r in names[:20]:
                    self._insert(iid, str(node.path / r), r, Node("file", node.path / r), self.file_icon)
                tree.item(iid, open=len(names) <= 5)
            elif node.kind == "unit" and (node.unit.files or node.unit.dirs):
                tree.insert(iid, "end", iid="more:" + iid)
        if talks:
            self._insert("", "group:talks", f"Claude 대화  ({len(talks)})", Node("group"), self.chat_icon, ("group",), True)
            for s, said in talks[:50]:
                about = "나: " + " ".join(said.split()) if said else ""
                self._insert("group:talks", "talk:" + s.id, s.title, Node("session", s.cwd, about=about, used=s.ts, session=s, said=said),
                             self.chat_icon)
        if not words:
            self.known |= {i for i in self.nodes if i.startswith("group:")}
            for d, area, _, _ in self.wsl.values():
                if not d.home or not area and not d.root.is_dir():
                    about = "작업 폴더를 찾지 못했습니다. 보여줄 폴더를 골라 주세요." if d.home else "꺼져 있어 읽지 않았습니다. 켜면 폴더와 대화가 여기에 나옵니다."
                    self._insert("", "wsl:" + d.name, f"WSL · {d.name}", Node("wsl", about=about, distro=d), self._icon("WSL"), ("group",))
        if words and not self.nodes:
            tree.insert("", "end", text="찾지 못했습니다. 더 짧은 단어로 찾아 보세요.", tags=("dim",))
        if not words:
            for iid in sorted(opened, key=len):         # 부모가 먼저
                if tree.exists(iid):
                    self._fill(iid)
                    tree.item(iid, open=True)
            if not was_search:
                tree.yview_moveto(top)
        if chosen and tree.exists(chosen[0]):
            tree.selection_set(chosen[0])
            tree.focus(chosen[0])
            if was_search and not words:
                tree.see(chosen[0])
        self._show_detail()

    def _icon(self, group):
        return self.folder.get("WSL" if group.startswith("WSL") else group, self.folder[""])

    def _group_of(self, iid):
        while self.tree.exists(iid) and (up := self.tree.parent(iid)):
            iid = up
        return iid.removeprefix("group:")

    def _insert(self, parent, iid, text, node, icon, tags=(), opened=False):
        if self.tree.exists(iid):
            return
        self.nodes[iid] = node
        used = jari.ago(node.used) if node.used else ""
        self.tree.insert(parent, "end", iid=iid, text=" " + text, image=icon, tags=tags, open=opened,
                         values=(used, " ".join(node.about.replace("`", "").split())))

    def _fill(self, iid):
        """처음 펼칠 때 폴더 안을 읽어 넣는다."""
        if not self.tree.exists("more:" + iid):
            return
        self.tree.delete("more:" + iid)
        kids, hidden = folder_children(self.nodes[iid].path)
        icon = self._icon(self._group_of(iid))
        for p in kids:
            try:
                st = p.stat()
            except OSError:
                continue
            if p.is_dir():
                self._insert(iid, str(p), p.name, Node("dir", p), icon)
                if not jari.is_link(p):
                    self.tree.insert(str(p), "end", iid="more:" + str(p))
            else:
                self._insert(iid, str(p), p.name, Node("file", p, about=jari.human(st.st_size), used=st.st_mtime), self.file_icon, ("dim",))
        if hidden:
            self.tree.insert(iid, "end", text=f"… {hidden}개 더 있음 (탐색기에서 보세요)", tags=("dim",))

    def _focus_first(self):
        if kids := self.tree.get_children():
            first = next(iter(self.tree.get_children(kids[0])), kids[0])
            self.tree.focus_set()
            self.tree.focus(first)
            self.tree.selection_set(first)

    def current(self):
        sel = self.tree.selection()
        return self.nodes.get(sel[0]) if sel else None

    def actions(self, node):
        """고른 것에 할 수 있는 일. 첫 번째가 대표 동작."""
        if node and node.kind == "wsl":
            d = node.distro
            return [("폴더 고르기", lambda: self._pick_wsl(d)) if d.home else ("WSL 켜고 읽기", lambda: self._wake(d.name))]
        if not node or not node.path or not node.path.exists():
            return []
        p = node.path
        copy = ("경로 복사", lambda: self._copy(p))
        if node.kind == "file":
            show = ("탐색기에서 보기", lambda: open_explorer(p))
            return [show, copy] if file_action(p) == "reveal" else [("파일 열기", lambda: open_file(p)), show, copy]
        explorer = ("탐색기", lambda: open_explorer(p))
        if node.kind == "session":
            return [("이 대화 이어 하기", lambda: open_terminal(p, node.session.id, node.session.distro)), explorer,
                    ("터미널", lambda: open_terminal(p, distro=node.session.distro)), copy]
        area = next((d for d, a, _, _ in self.wsl.values() if a and a.root == p), None) if node.kind == "group" else None
        return [("터미널 열기  (Enter)", lambda: open_terminal(p)), ("Claude 새로 시작", lambda: open_terminal(p, "")), explorer, copy,
                *([("WSL 폴더 바꾸기", lambda: self._pick_wsl(area))] if area else [])]

    def _wake(self, name):
        self.wake.add(name)
        self.reload()
        self.status["text"] = f"WSL · {name} 을 켜는 중…"

    def _pick_wsl(self, distro):
        if self.loading or self.working:
            self.status["text"] = "읽는 중입니다. 끝난 뒤 다시 눌러 주세요."
            return
        self.working = True
        try:
            root = pick_wsl_root(self, distro)
        finally:
            self.working = False
        if root:
            self.reload()

    def _copy(self, path):
        self.clipboard_clear()
        self.clipboard_append(jari.shown(path))
        self.status["text"] = f"복사했습니다: {jari.shown(path)}"

    def _show_detail(self):
        node = self.current()
        for w in self.d_buttons.winfo_children():
            w.destroy()
        self.d_talks.delete(*self.d_talks.get_children())
        self.d_talks_label.pack_forget()
        self.d_talks_box.pack_forget()
        if not node or not (node.path or node.about):
            self.d_title["text"] = ""
            self.d_about["text"] = "왼쪽에서 폴더를 고르면 설명, 지난 Claude 대화, 여는 버튼이 여기에 나옵니다.\n\n폴더를 두 번 누르면 펼쳐지고, 고른 폴더에서 Enter 를 누르면 터미널이 열립니다." if self.ws else ""
            self.d_meta["text"] = ""
            return
        self.d_title["text"] = node.session.title if node.session else f"WSL · {node.distro.name}" if node.distro else node.path.name
        self.d_about["text"] = node.about.replace("`", "")[:600]
        meta = [jari.shown(node.path)] if node.path else []
        if node.session and node.session.distro:
            meta.append(f"WSL · {node.session.distro} 에서 나눈 대화")
        if node.path and not node.path.exists():
            meta.append("지금은 없는 폴더라 이어 할 수 없습니다.")
        if node.used:
            meta.append(f"마지막 사용 {jari.ago(node.used)}  ({time.strftime('%Y-%m-%d %H:%M', time.localtime(node.used))})")
        if node.unit:
            meta.append(f"파일 {len(node.unit.files):,}개  ·  {jari.human(node.unit.size)}")
            if node.unit.role == "wsl":
                meta.append("WSL 안의 폴더: 터미널과 Claude 가 WSL 에서 열립니다. 정리는 WSL 의 jari 명령으로 합니다.")
            elif node.unit.readonly:
                meta.append("다른 PC와 동기화됨: 여기서 고치거나 지우면 그 PC에도 반영됩니다.")
        self.d_meta["text"] = "\n".join(meta)
        for n, (text, run) in enumerate(self.actions(node)):
            b = ttk.Button(self.d_buttons, text=text, command=run, style="TButton" if n else "Main.TButton")
            if n:
                b.grid(row=1 + (n - 1) // 2, column=(n - 1) % 2, sticky="ew", padx=self.px(2), pady=self.px(2))
            else:
                b.grid(row=0, column=0, columnspan=2, sticky="ew", padx=self.px(2), pady=(0, self.px(4)))
        if node.kind in ("unit", "dir", "group"):
            talks = [s for s in self.sessions if jari.inside(s.cwd, node.path)]
            for s in talks:
                self.d_talks.insert("", "end", iid=s.id, text=" " + s.title, image=self.chat_icon, values=(jari.ago(s.ts),))
            if talks:
                self.d_talks_label.pack(fill="x", pady=(0, self.px(4)))
                self.d_talks_box.pack(fill="both", expand=True)

    def _resume(self, sid):
        if s := next((s for s in self.sessions if s.id == sid), None):
            if s.cwd.exists():
                open_terminal(s.cwd, s.id, s.distro)
            else:
                messagebox.showinfo("자리", f"지금은 없는 폴더라 이어 할 수 없습니다.\n{jari.shown(s.cwd)}", parent=self)

    def _run_first(self, iid, kinds):
        node = self.nodes.get(iid)
        if node and node.kind in kinds and (acts := self.actions(node)):
            acts[0][1]()
            return "break"

    def _double(self, e):
        """폴더는 Tk 기본 동작대로 펼치고 접는다."""
        return self._run_first(self.tree.identify_row(e.y), ("file", "session"))

    def _enter(self, e):
        return self._run_first(self.tree.focus(), ("file", "session", "unit", "dir", "group", "wsl"))

    def _context(self, e):
        iid = self.tree.identify_row(e.y)
        if not self.nodes.get(iid):
            return
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self.menu.delete(0, "end")
        for text, run in self.actions(self.nodes[iid]):
            self.menu.add_command(label=text, command=run)
        if self.menu.index("end") is not None:
            self.menu.tk_popup(e.x_root, e.y_root)

    # ----- 정리 -----

    def draw_plan(self):
        self.plan.delete(*self.plan.get_children())
        self.checked = set()
        self.t_why["text"] = ""
        items = self.planner.items if self.planner else []
        for n, it in enumerate(items):
            safe = it["level"] == "safe"
            self.plan.insert("", "end", iid=str(n), text="", values=("확실함" if safe else "확인 필요", jari.human(it["size"]) if it["size"] else ""))
            if self.choices.get(it["title"], safe):      # 다시 검사해도 직접 바꾼 체크는 그대로 둔다
                self.checked.add(n)
            self._mark(n)
        if not items:
            self.plan.insert("", "end", text="정리할 것이 없습니다." if self.planner else "검사하지 못했습니다.")
        if self.planner and self.planner.notices:
            self.plan.insert("", "end", iid="notices", text="직접 봐야 할 것 (자동으로 건드리지 않음)", open=True, tags=("group",))
            for n, text in enumerate(self.planner.notices):
                self.plan.insert("notices", "end", iid=f"notice:{n}", text=text)
        self.tabs.tab(1, text=f"정리 ({len(items)})" if items else "정리")
        self._buttons()

    def _mark(self, n):
        self.plan.item(str(n), text=("☑  " if n in self.checked else "☐  ") + self.planner.items[n]["title"])

    def _toggle(self, iid):
        if iid.isdigit() and not self.working:
            self.checked ^= {int(iid)}
            self.choices[self.planner.items[int(iid)]["title"]] = int(iid) in self.checked
            self._mark(int(iid))
            self._buttons()

    def _show_why(self):
        iid = next(iter(self.plan.selection()), "")
        self.t_why["text"] = ("\n".join("· " + w for w in self.planner.items[int(iid)]["why"]) if iid.isdigit() else
                              self.planner.notices[int(iid[7:])] if iid.startswith("notice:") else "")

    def _buttons(self):
        undoable = any((self.root_dir / jari.STATE / "journal").glob("*.jsonl"))
        self.b_tidy["text"] = f"체크한 것 정리 ({len(self.checked)})" if self.checked else "체크한 것 정리"
        self.b_tidy.state(["!disabled" if self.checked and not self.working else "disabled"])
        self.b_undo.state(["!disabled" if undoable and not self.working else "disabled"])

    def _tidy(self):
        if self.loading or self.working:        # 다시 검사하는 중이면 목록이 곧 바뀐다
            return
        chosen = [self.planner.items[n] for n in sorted(self.checked)]
        names = "\n".join("· " + i["title"] for i in chosen[:12]) + (f"\n외 {len(chosen) - 12}개" if len(chosen) > 12 else "")
        if not chosen or not self._ask("정리", f"{len(chosen)}개를 정리할까요?\n\n{names}\n\n나중에 되돌릴 수 있습니다."):
            return
        ws = self.ws

        def work():
            run, done = jari.Runner(ws), 0
            for it in chosen:
                print(it["title"])
                done += run.apply(it)
            return done
        self._change(work, lambda done: f"{len(chosen)}개 중 {done}개 정리했습니다.", lambda done: done < len(chosen))

    def _undo(self):
        if self.loading or self.working:
            return
        last = max((self.root_dir / jari.STATE / "journal").glob("*.jsonl"), default=None)
        if not last:
            return
        t = last.stem
        when = f"{t[:4]}-{t[4:6]}-{t[6:8]} {t[9:11]}:{t[11:13]}"
        if self._ask("되돌리기", f"{when} 에 한 정리를 되돌릴까요?"):
            ws = self.ws
            self._change(lambda: jari.cmd_undo(ws, None), lambda _: "", lambda _: True)

    def _ask(self, title, text):
        self.working = True         # 묻는 동안 목록이 바뀌지 않게
        try:
            return messagebox.askokcancel(title, text, parent=self)
        finally:
            self.working = False

    def _change(self, work, summary, verbose):
        """파일을 옮기는 일. jari.py 가 화면에 찍는 말은 모아서 끝난 뒤 보여준다."""
        self.working = True
        self._buttons()
        self.status["text"] = "정리하는 중…"

        def quiet():
            with contextlib.redirect_stdout(io.StringIO()) as out:
                value = work()
            return value, out.getvalue().strip()

        def done(result, error):
            self.working = False
            if error:
                messagebox.showerror("자리", str(error), parent=self)
            else:
                value, said = result
                messagebox.showinfo("자리", "\n\n".join(x for x in (summary(value), said if verbose(value) else "") if x), parent=self)
            self.reload()
        self.job(quiet, done)


def main():
    ap = argparse.ArgumentParser(prog="jari gui")
    ap.add_argument("--root")
    root = jari.find_root(ap.parse_args().root)
    if tk.TkVersion < 9:
        tk.Tk().withdraw()
        messagebox.showerror("자리", "이 Python 에는 Tk 9 가 없어 창을 열 수 없습니다. Python 3.14 이상으로 실행하거나 Jari.exe 를 써 주세요.")
        return
    if os.name == "nt":
        with contextlib.suppress(OSError, AttributeError):
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("jari.gui")
    if (not root.is_dir() or jari.unsafe_root(root)) and not (root := first_root(Path.home() / "workspace")):
        return
    os.chdir(root)              # 실행한 폴더를 붙잡고 있으면 그 폴더를 옮기지 못한다
    app = App(root)
    if getattr(sys, "frozen", False):
        clean_env()
    app.mainloop()


def clean_env():
    """exe 로 묶을 때 들어온 설정이 여기서 여는 터미널과 Claude 에 넘어가지 않게 한다."""
    for k in [k for k in os.environ if k in ("TCL_LIBRARY", "TK_LIBRARY") or k.startswith("_PYI_")]:
        del os.environ[k]
    ctypes.windll.kernel32.SetDllDirectoryW(None)


if __name__ == "__main__":
    main()
