"""The research run on the DESKTOP's screen: one console per agent in a grid, five a side, the main agent
in the middle column, each printing the work as it happens. Windows, stdlib only.

    python desk_grid.py --serve 41235      # on the desktop, in the INTERACTIVE session (see below)
    python desk_grid.py --tail <file> --box x y w h   # what each console runs: follows one log, places itself
    python desk_grid.py --where            # debug: every visible window and its rectangle

The pipeline (graph.py --events, with DESK_GRID=ssh://192.168.150.183:41235 in frontend/.env.local) sends
it the same JSON event lines the web page gets, through `ssh -W`: the desktop's firewall blocks inbound
Python, SSH is already allowed. Processes started over SSH on Windows live in a hidden session and cannot
open windows on the screen, so the server runs from a scheduled task marked interactive. On the desktop,
`C:\\Users\\John Doe\\hackai3.0\\grid.local.cmd` starts it minimised; the tasks exist already:

    schtasks /Run /TN ProspectGrid     # start (or restart after a reboot); ProspectShot screenshots, ProspectWhere lists windows

The first `agents` event of a run closes the previous run's consoles and opens fresh ones; a second re-briefs them. Consoles size and place
THEMSELVES after setting their font (conhost undoes outside moves), inside the work area above the
taskbar (a taller request is clamped and dropped at the cascade position).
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


def fit(x, y, w, h, font=24):
    """Size and place THIS console: a console resizes itself when its font changes, so anything the
    server did from outside was undone a moment later. Cells first (mode con), then pixels."""
    k, u = ctypes.windll.kernel32, ctypes.windll.user32
    cols, lines = max(40, w // (font // 2) - 2), max(8, (h - 60) // font - 2)
    os.system(f"mode con: cols={cols} lines={lines}")
    hwnd = k.GetConsoleWindow()
    # conhost re-places a tall console on its own a moment after the buffer changes; keep moving it
    # back for a few seconds so the last word is ours.
    for _ in range(10):
        u.MoveWindow(hwnd, x, y, w, h, True)
        time.sleep(0.4)


def tail(path: str, box=None):
    try:
        vt_on()
        big_font()
        if box:
            fit(*box)
    except Exception as ex:   # colour, size and place are optional; the lines are not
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
        u = ctypes.windll.user32
        u.SetProcessDPIAware()

        class R(ctypes.Structure):
            _fields_ = [(k, ctypes.c_long) for k in ("l", "t", "r", "b")]
        # The WORK area, not the screen: a console asked to be taller than the space above the taskbar is
        # clamped by conhost and dropped back at the cascade position, ignoring every MoveWindow.
        r = R()
        u.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)   # SPI_GETWORKAREA
        self.sx, self.sy = r.l, r.t
        self.sw, self.sh = (r.r - r.l) or u.GetSystemMetrics(0), (r.b - r.t) or u.GetSystemMetrics(1)

    def close(self):
        # Every tail, including ones a previous server instance opened: taskkill's WINDOWTITLE filter missed
        # them, the command line is unambiguous. The server's own line has no --tail, so it survives.
        subprocess.run(["wmic", "process", "where", "commandline like '%desk_grid.py%--tail%'", "call", "terminate"], capture_output=True)
        for p in self.procs:
            try:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
            except Exception:
                pass
        self.procs.clear()
        self.files.clear()

    def open(self, key, title, col, row, rows=5):
        path = os.path.join(LOGDIR, f"{key}.log")
        open(path, "w", encoding="utf-8").close()
        self.files[key] = path
        w, h = self.sw // 3, self.sh // rows
        x, y = self.sx + col * w, self.sy + row * h
        # One string, not a list: Popen's list quoting hands cmd backslash-escaped quotes it cannot run.
        # /c, so a console goes away with its tail: a /k host left behind matched the next run's title.
        cmd = f'cmd /c title {title} & "{sys.executable}" "{os.path.abspath(__file__)}" --tail "{path}" --box {x} {y} {w} {h}'
        p = subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_CONSOLE, cwd=LOGDIR)
        self.procs.append(p)
        self.write(key, f"{BOLD}{title}{RESET}\n")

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
        opened = False   # consoles open on the FIRST agents event of a run; later ones only re-brief them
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
                    # graph.py sends agents TWICE: ten placeholders the instant it starts, so the consoles are on
                    # screen while the models load and the plan is written, then the real briefs. Reopening on the
                    # second would blank the grid mid-run, so the second only writes the brief into each console.
                    if not opened:
                        grid.close()
                        grid.open("main", "Main agent  -  Prospect", 1, 0, rows=1)   # not "Prospect...": the server's own window starts with that
                        half = (len(ev["agents"]) + 1) // 2
                        for a in ev["agents"]:
                            i = a["agent"]
                            grid.open(f"agent{i}", f"{i + 1}. {a['label']}  -  {NAMES[i % len(NAMES)]}", 0 if i < half else 2, i if i < half else i - half)
                            if a.get("query"):
                                grid.write(f"agent{i}", f"{GREY}{a['query']}{RESET}\n")
                        opened = True
                    else:
                        for a in ev["agents"]:
                            grid.write(f"agent{a['agent']}", f"{BOLD}{a['label']}{RESET}\n{GREY}{a.get('query', '')}{RESET}\n")
                    continue
                line = line_for(ev)
                if not line:
                    continue
                key = f"agent{ev['agent']}" if ev.get("agent") is not None and ev.get("type") != "pitched" else "main"
                grid.write(key, line)


def where():
    """Debug: every visible top-level window's title and rectangle (run inside the interactive session)."""
    u = ctypes.windll.user32
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    class R(ctypes.Structure):
        _fields_ = [(k, ctypes.c_long) for k in ("l", "t", "r", "b")]

    def cb(hwnd, _):
        n = u.GetWindowTextLengthW(hwnd)
        if n and u.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            r = R()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            print(f"{r.l:>6}{r.t:>6}{r.r - r.l:>6}{r.b - r.t:>6}  {buf.value[:70]}")
        return True
    u.EnumWindows(proto(cb), 0)


if __name__ == "__main__":
    if "--where" in sys.argv:
        where()
        sys.exit(0)
    if "--tail" in sys.argv:
        box = [int(v) for v in sys.argv[sys.argv.index("--box") + 1:sys.argv.index("--box") + 5]] if "--box" in sys.argv else None
        tail(sys.argv[sys.argv.index("--tail") + 1], box)
    else:
        serve(int(sys.argv[sys.argv.index("--serve") + 1]) if "--serve" in sys.argv else PORT_DEFAULT)
