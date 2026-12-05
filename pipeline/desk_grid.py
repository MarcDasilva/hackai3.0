"""The research run on the DESKTOP's screen: one console per agent in a grid, five a side, the main agent
in the middle column, each printing the work as it happens. Windows, stdlib only.

    python desk_grid.py --serve 41235      # on the desktop, in the INTERACTIVE session (see below)
    python desk_grid.py --tail <file>      # what each console runs: follows one agent's log in colour

The pipeline (graph.py --events, with DESK_GRID=host:41235) sends it the same JSON event lines the web
page gets. Processes started over SSH on Windows live in a hidden session and cannot open windows on
the screen, so the server is started by a scheduled task marked interactive (schtasks /IT):

    schtasks /Create /TN ProspectGrid /TR "python \\"C:\\Users\\John Doe\\hackai3.0\\desk_grid.py\\" --serve 41235" /SC ONCE /ST 00:00 /IT /F
    schtasks /Run /TN ProspectGrid

A new run (an `agents` event) closes the previous run's consoles and opens fresh ones.
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

PORT_DEFAULT = 41235
LOGDIR = os.path.join(tempfile.gettempdir(), "prospect-grid")
ORANGE, BLUE, GREY, BOLD, RESET = "\x1b[38;5;208m", "\x1b[38;5;75m", "\x1b[38;5;245m", "\x1b[1m", "\x1b[0m"
# The web page's ten characters, in the same order, so the grid and the page agree on who is who.
NAMES = ["The Professor", "The Scholar", "The Explorer", "The Thinker", "The Maker", "The Guide", "The Analyst",
         "The Connector", "The Newcomer", "The Veteran"]


# --- the consoles ------------------------------------------------------------------------------

def vt_on():
    """Windows consoles only honour colour escapes once virtual terminal processing is switched on."""
    k = ctypes.windll.kernel32
    h = k.GetStdHandle(-11)
    mode = ctypes.c_uint()
    if k.GetConsoleMode(h, ctypes.byref(mode)):
        k.SetConsoleMode(h, mode.value | 0x0004)


class _Font(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("nFont", ctypes.c_ulong), ("dwFontSize", ctypes.c_short * 2),
                ("FontFamily", ctypes.c_uint), ("FontWeight", ctypes.c_uint), ("FaceName", ctypes.c_wchar * 32)]


def big_font(height=24):
    """Default console text is unreadable on a 5120-wide screen from across a room."""
    k = ctypes.windll.kernel32
    f = _Font()
    f.cbSize = ctypes.sizeof(_Font)
    f.nFont = 0
    f.dwFontSize[0], f.dwFontSize[1] = 0, height
    f.FontFamily, f.FontWeight, f.FaceName = 54, 400, "Consolas"
    k.SetCurrentConsoleFontEx(k.GetStdHandle(-11), False, ctypes.byref(f))


def tail(path: str):
    try:
        vt_on()
        big_font()
    except Exception as ex:   # colour and size are optional; the lines are not
        print("plain console:", ex)
    pos = 0
    while True:
        try:
            with open(path, encoding="utf-8") as f:
                f.seek(pos)
                chunk = f.read()
                pos = f.tell()
        except FileNotFoundError:
            chunk = ""
        if chunk:
            sys.stdout.write(chunk)
            sys.stdout.flush()
        time.sleep(0.2)


class Grid:
    """Opens, places and feeds the consoles. Window positions come from the screen size: three columns,
    five rows; the main agent takes the middle column top to bottom."""

    def __init__(self):
        os.makedirs(LOGDIR, exist_ok=True)
        self.procs: list[subprocess.Popen] = []
        self.files: dict = {}
        self.boxes: dict = {}
        u = ctypes.windll.user32
        u.SetProcessDPIAware()
        self.sw, self.sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)

    def close(self):
        # Consoles a previous server instance opened carry the same titles; sweep them too.
        for t in ["Main agent*"] + [f"{i}. *" for i in range(1, 11)]:
            subprocess.run(["taskkill", "/F", "/FI", f"WINDOWTITLE eq {t}"], capture_output=True)
        for p in self.procs:
            try:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
            except Exception:
                pass
        self.procs.clear()
        self.files.clear()
        self.boxes.clear()

    def open(self, key, title, col, row, rows=5):
        path = os.path.join(LOGDIR, f"{key}.log")
        open(path, "w", encoding="utf-8").close()
        self.files[key] = path
        w, h = self.sw // 3, self.sh // rows
        x, y = col * w, row * h
        # One string, not a list: Popen's list quoting hands cmd backslash-escaped quotes it cannot run.
        # /c, so a console goes away with its tail: a /k host left behind matched the next run's title.
        cmd = f'cmd /c title {title} & "{sys.executable}" "{os.path.abspath(__file__)}" --tail "{path}"'
        p = subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_CONSOLE, cwd=LOGDIR)
        self.procs.append(p)
        self.place(p.pid, x, y, w, h)
        self.boxes[p.pid] = (x, y, w, h)
        self.write(key, f"{BOLD}{title}{RESET}\n")

    def replace_all(self):
        """A second pass: the first console after a close() can take seconds to appear and miss its slot."""
        for pid, (x, y, w, h) in self.boxes.items():
            self.place(pid, x, y, w, h, tries=5)

    def place(self, pid, x, y, w, h, tries=100):
        """Find the console by the pid of the cmd we started: titles are shared with any stale window."""
        u = ctypes.windll.user32
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        found = []

        def cb(hwnd, _):
            owner = ctypes.c_ulong()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid and u.IsWindowVisible(hwnd):
                found.append(hwnd)
            return True

        for _ in range(tries):
            u.EnumWindows(proto(cb), 0)
            if found:
                u.MoveWindow(found[0], x, y, w, h, True)
                return
            time.sleep(0.1)

    def write(self, key, line):
        path = self.files.get(key)
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line if line.endswith("\n") else line + "\n")


# --- events -> lines ---------------------------------------------------------------------------

def line_for(ev: dict) -> str:
    t = ev.get("type")
    if t == "tool":
        name, ms = ev.get("name", ""), ev.get("ms")
        when = f" {GREY}{ms / 1000:.1f}s{RESET}" if ms is not None else ""
        if name == "openalex.works.search":
            body = f"\"{ev.get('input')}\" · {ev.get('works')} papers · {ev.get('new_authors')} authors"
        elif name == "openalex.authors":
            body = f"{ev.get('input')} -> {ev.get('active')} active, {ev.get('dropped')} dropped"
        elif name == "judge":
            body = f"{ev.get('input')} · {'fits' if ev.get('fit') else 'no'} · {ev.get('why')}"
        elif name == "openalex.works.author":
            body = f"{ev.get('input')} · {ev.get('papers')} recent papers" + (f" · {ev['role']}" if ev.get("role") else "")
        elif name == "web.read":
            body = f"{ev.get('input')} · {ev.get('chars')} chars"
        else:
            body = str(ev.get("input", ""))
        return f"{ORANGE}{name.split('.')[-1]:<8}{RESET} {body}{when}"
    if t == "finding":
        p = ev["person"]
        return f"{BLUE}{'sent':<8}{RESET} {BOLD}{p['name']}{RESET} · {p.get('institution') or ''}" + (f"\n         {GREY}{ev['why']}{RESET}" if ev.get("why") else "")
    if t == "agent_done":
        return f"\n{BOLD}done{RESET}     {ev.get('summary', '')}\n"
    if t == "enriched":
        bits = [b for b in (ev.get("role"), ev.get("openings") and "hiring", ev.get("upcoming_talk")) if b]
        return f"{ORANGE}{'read':<8}{RESET} {ev.get('name')}" + (f" · {' · '.join(bits)}" if bits else "")
    if t == "queries":
        return f"{BOLD}plan{RESET}     {len(ev['queries'])} queries · goal {ev.get('goal_type')} · stage {ev.get('stage')}\n" + "\n".join(f"         {GREY}{q}{RESET}" for q in ev["queries"])
    if t == "candidates":
        return f"\n{BOLD}found{RESET}    {len(ev['people'])} researchers sent in by the agents"
    if t == "embed":
        return f"{BLUE}{'embed':<8}{RESET} {ev.get('model', '').split('/')[-1]} · {ev.get('texts')} texts ({ev.get('stage')})"
    if t == "ranked":
        return f"\n{BOLD}ranked{RESET}\n" + "\n".join(f"  {i + 1:>2}. {p['name']:<28} {GREY}{p.get('institution') or ''}{RESET}  {p['score']:.2f}" for i, p in enumerate(ev["people"]))
    if t == "pitched":
        return f"\n{BLUE}{'pitch':<8}{RESET} {BOLD}{ev.get('who')}{RESET}\n         {ev.get('why')}\n         {GREY}{ev.get('way_in')}{RESET}"
    if t == "node":
        return f"{GREY}-- {ev.get('name')} --{RESET}"
    if t == "done":
        return f"\n{BOLD}saved{RESET}    {ev.get('written')} rows · ${ev.get('spent_usd')}\n"
    return ""


def serve(port: int):
    grid = Grid()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(2)
    print(f"desk_grid listening on {port}; screen {grid.sw}x{grid.sh}", flush=True)
    while True:
        conn, addr = srv.accept()
        print("run from", addr, flush=True)
        with conn, conn.makefile("r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                raw = raw.strip()
                if not raw.startswith("{"):
                    continue
                try:
                    ev = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "agents":
                    grid.close()
                    grid.open("main", "Main agent  -  Prospect", 1, 0, rows=1)   # not "Prospect...": the server's own window starts with that
                    half = (len(ev["agents"]) + 1) // 2
                    for a in ev["agents"]:
                        i = a["agent"]
                        grid.open(f"agent{i}", f"{i + 1}. {a['label']}  -  {NAMES[i % len(NAMES)]}", 0 if i < half else 2, i if i < half else i - half)
                        grid.write(f"agent{i}", f"{GREY}{a['query']}{RESET}\n")
                    grid.replace_all()
                    continue
                line = line_for(ev)
                if not line:
                    continue
                key = f"agent{ev['agent']}" if ev.get("agent") is not None and ev.get("type") != "pitched" else "main"
                grid.write(key, line)


if __name__ == "__main__":
    if "--tail" in sys.argv:
        tail(sys.argv[sys.argv.index("--tail") + 1])
    else:
        serve(int(sys.argv[sys.argv.index("--serve") + 1]) if "--serve" in sys.argv else PORT_DEFAULT)
