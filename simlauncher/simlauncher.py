#!/usr/bin/env python3
"""Sim Launcher: a small GUI that explains simulator options, runs the
simulator, and saves the run as a commented shell script.

Needs only Python 3.6+ with Tk. To add an option or a simulator, edit the
SIMULATORS table; the form, help text, command and script all come from it.
Then run "simlauncher.py --update-html" to copy the table to the web version.
"""
import json
import os
import queue
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading

SETTINGS_FILE = os.path.expanduser("~/.config/simlauncher.json")


# --------------------------------------------------------------------------
# Option tables
# --------------------------------------------------------------------------

class Opt:
    """One form field.

    kind:    file, dir, save, text, int, bool, choice or dirs (list of folders)
    args:    list of command-line arguments, with {} where the value goes
             (repeated per folder for dirs), or "split" for free text
    choices: for kind choice, a list of (value, label, explanation)
    when:    (other_key, allowed_values); the field is ignored otherwise
    """

    def __init__(self, key, label, kind, help, args=None, default="",
                 choices=None, when=None, group="Basic", required=False):
        self.key, self.label, self.kind, self.help = key, label, kind, help
        self.args, self.choices, self.when = args, choices, when
        self.group, self.required = group, required
        self.default = {"bool": False, "dirs": []}.get(kind, "") if default == "" else default


def common(executable, setup_hint):
    """Fields every simulator needs that are not simulator arguments."""
    return [
        Opt("workdir", "Working folder", "dir",
            "The folder the simulator runs in. Relative paths, both here and "
            "inside the netlist, start from it.\n\n"
            "Leave empty to use the folder that holds the netlist."),
        Opt("setup", "Setup file", "file",
            "A shell file to source first, so that the simulator and its "
            "license are found. " + setup_hint + "\n\n"
            "Leave empty if the simulator already works in the terminal you "
            "use.\n\n"
            "C-shell files (name ending in csh or cshrc) are supported.",
            group="Environment"),
        Opt("executable", "Program", "file",
            "The simulator program: a name to look up in PATH, or a full path "
            "to pin a particular version.",
            default=executable, group="Environment"),
    ]


EXTRA = Opt("extra", "Extra arguments", "text",
            "Anything this form does not cover, typed as you would in a "
            "terminal. Use quotes around values with spaces.",
            args="split", group="Advanced")

ACCURACY = [
    ("", "From the netlist", "Leave it to the netlist's own settings."),
    ("liberal", "liberal (fast)", "Loose tolerances. For quick functional checks."),
    ("moderate", "moderate (normal)", "The usual starting point."),
    ("conservative", "conservative (accurate)",
     "Tight tolerances, slower. For sensitive analog circuits and for "
     "checking whether a moderate result can be trusted."),
]

X_LEVELS = [
    ("cx", "cx (most accurate)", "Reference accuracy, slowest."),
    ("ax", "ax (accurate)", "For precision analog and RF."),
    ("mx", "mx (balanced)", "Start here for a new testbench."),
    ("lx", "lx (fast)", "Larger circuits where some accuracy can go."),
    ("vx", "vx (fastest)", "Functional verification of large circuits."),
]

SIMULATORS = {
    "Cadence Spectre": {
        "program": "spectre",
        "help_args": ["-h"],
        "options": [
            Opt("netlist", "Netlist", "file",
                "The circuit to simulate, usually a .scs file. ADE writes one "
                "called input.scs in the run's netlist folder.\n\n"
                "The analyses (dc, ac, tran, ...) are inside this file. The "
                "options here only control how it is run.",
                args=["{}"], required=True),
            Opt("raw", "Results folder", "save",
                "Where waveforms are written. Open this folder in ViVA.\n\n"
                "Use a different name for each run you want to keep: results "
                "already there can be overwritten.",
                args=["-raw", "{}"], default="psf"),
            Opt("format", "Results format", "choice",
                "The file format of the waveforms. Pick it by what will read "
                "the results.",
                args=["-format", "{}"],
                choices=[
                    ("", "Simulator default", "Do not pass -format."),
                    ("psfxl", "psfxl (large results)",
                     "Compressed, quick to open in ViVA. Best for long transients."),
                    ("psfbin", "psfbin (binary)",
                     "The classic Cadence binary format, read by ViVA and OCEAN."),
                    ("psfascii", "psfascii (text)",
                     "Readable text, easy to parse in Python. Files get large."),
                    ("nutbin", "nutbin (SPICE binary)",
                     "SPICE3 raw format, for non-Cadence viewers."),
                    ("nutascii", "nutascii (SPICE text)",
                     "SPICE3 raw format as text."),
                ]),
            Opt("log", "Log file", "save",
                "A copy of the simulator's messages. They are also shown on "
                "screen while it runs. Read it first when a run fails.\n\n"
                "Leave empty for no log file.",
                args=["+log", "{}"], default="spectre.out"),

            Opt("engine", "Solver", "choice",
                "Which solver runs the circuit. They read the same netlist but "
                "differ in speed, capacity and license cost.",
                choices=[
                    ("", "Spectre (baseline)", "The standard solver. Good for small circuits."),
                    ("+aps", "APS", "Accelerated Parallel Simulator. Similar "
                     "accuracy, faster on medium and large circuits."),
                    ("++aps", "Fast APS", "Faster than APS, with a different "
                     "time-step control. Compare against APS once."),
                    ("x", "Spectre X", "The newest solver, for large and "
                     "post-layout circuits. Pick a level below."),
                ], group="Speed and accuracy"),
            Opt("errpreset", "Accuracy", "choice",
                "One setting that adjusts the tolerances together. Not used by "
                "Spectre X, which has its own levels.",
                choices=ACCURACY, when=("engine", ("", "+aps", "++aps")),
                group="Speed and accuracy"),
            Opt("preset", "Spectre X level", "choice",
                "The trade between accuracy and speed in Spectre X.",
                args=["+preset={}"], choices=X_LEVELS, default="mx",
                when=("engine", ("x",)), group="Speed and accuracy"),
            Opt("postl", "Parasitic reduction", "choice",
                "How hard Spectre X simplifies extracted R and C in a "
                "post-layout netlist.",
                args=["+postlpreset={}"],
                choices=[("", "Automatic", "Follow the Spectre X level."),
                         ("off", "off", "Keep every parasitic. Slowest.")] + X_LEVELS,
                when=("engine", ("x",)), group="Speed and accuracy"),
            Opt("threads", "Threads", "int",
                "How many CPU threads to use. Leave empty to let the simulator "
                "decide.\n\n"
                "Extra threads help large circuits. For small ones they are "
                "ignored or make the run slower. On a shared server, do not "
                "ask for every core.",
                args=["+mt={}"], group="Speed and accuracy"),

            Opt("lqtimeout", "Wait for license (s)", "int",
                "If no license is free, wait this many seconds instead of "
                "failing at once. ADE typically uses 900.\n\n"
                "0 waits forever. Empty does not wait.",
                args=["+lqtimeout", "{}"], group="Advanced"),
            Opt("include", "Include folders", "dirs",
                "Folders to search for files named in the netlist's include "
                "statements. Add your PDK model folder here if Spectre cannot "
                "find a model file.",
                args=["-I{}"], group="Advanced"),
            Opt("maxw", "Max repeats: warnings", "int",
                "Show each kind of warning at most this many times. ADE uses 5. "
                "Empty uses the simulator's default.",
                args=["-maxw", "{}"], group="Advanced"),
            Opt("maxn", "Max repeats: notices", "int",
                "Show each kind of notice at most this many times. ADE uses 5. "
                "Empty uses the simulator's default.",
                args=["-maxn", "{}"], group="Advanced"),
            Opt("escchars", "Allow escaped characters", "bool",
                "Accept backslash-escaped characters in names and paths. ADE "
                "always passes this, so turn it on for ADE netlists that fail "
                "on a backslash.",
                args=["+escchars"], group="Advanced"),
            Opt("ahdllibdir", "Verilog-A cache", "dir",
                "Folder for compiled Verilog-A models. Reusing one folder "
                "avoids recompiling them on every run.",
                args=["-ahdllibdir", "{}"], group="Advanced"),
            EXTRA,
        ] + common("spectre", "Usually your lab's Cadence setup file."),
    },

    "Keysight ADS": {
        "program": "hpeesofsim",
        "help_args": None,
        "options": [
            Opt("netlist", "Netlist", "file",
                "The circuit in ADS netlist format. ADS writes it as "
                "netlist.log in the workspace folder each time you simulate a "
                "schematic.\n\n"
                "This is not the Spectre format: a .scs file will not run "
                "directly.",
                required=True),
            Opt("raw", "Dataset file", "save",
                "Where results are written. Use a .ds name inside the "
                "workspace's data folder to open it in an ADS Data Display.\n\n"
                "Leave empty to use the name set in the netlist.",
                args=["-r", "{}"]),
            Opt("log", "Log file", "save",
                "A copy of the simulator's messages. They are also shown on "
                "screen while it runs.\n\nDo not call it netlist.log: that is the "
                "netlist. Leave empty for no log file.",
                default="simulation.log"),
            Opt("hpeesof_dir", "ADS install folder", "dir",
                "The ADS installation (HPEESOF_DIR). It contains bin, lib and "
                "circuit folders. The script sets the program and library "
                "paths from it.\n\n"
                "Leave empty if HPEESOF_DIR is already set.",
                group="Environment"),
            EXTRA,
        ] + common("hpeesofsim", "Often not needed for ADS."),
    },

    "ngspice (free)": {
        "program": "ngspice",
        "help_args": ["--help"],
        "options": [
            Opt("netlist", "Netlist", "file",
                "The circuit in SPICE format (.cir, .sp). The first line is "
                "always treated as a title.",
                required=True),
            Opt("batch", "Batch mode", "bool",
                "Run the analyses in the file and exit. Keep this on: without "
                "it ngspice waits for typed commands.",
                args=["-b"], default=True),
            Opt("raw", "Results file", "save",
                "Where waveforms are written, in SPICE raw format. When set, "
                "ngspice does not print .print and .plot tables.",
                args=["-r", "{}"], default="output.raw"),
            Opt("log", "Log file", "save",
                "A copy of the simulator's messages. They are also shown on "
                "screen while it runs. Leave empty for no log file."),
            Opt("noinit", "Ignore .spiceinit", "bool",
                "Skip your personal and local start-up file, so that others "
                "get the same result from the same netlist.",
                args=["-n"], group="Advanced"),
            EXTRA,
        ] + common("ngspice", "Rarely needed for ngspice."),
    },
}


# --------------------------------------------------------------------------
# Values -> command and script (no GUI code here)
# --------------------------------------------------------------------------

class InputError(ValueError):
    """A problem with what was typed in, to show to the user."""


def defaults(sim):
    return {o.key: list(o.default) if isinstance(o.default, list) else o.default
            for o in SIMULATORS[sim]["options"]}


def is_active(opt, values):
    return opt.when is None or values.get(opt.when[0]) in opt.when[1]


def clean(sim, values):
    """Check the values and return a normalized copy."""
    out = {}
    for opt in SIMULATORS[sim]["options"]:
        v = values.get(opt.key, opt.default)
        if isinstance(v, str):
            v = v.strip()
            if "\n" in v or "\r" in v:
                raise InputError(opt.label + " must be a single line.")
            if opt.kind in ("file", "dir", "save"):
                v = os.path.expanduser(v)
        elif opt.kind == "dirs":
            v = [os.path.expanduser(d) for d in v]
        if opt.kind == "int" and v:
            if not re.match(r"[0-9]+\Z", v):
                raise InputError(opt.label + " must be a whole number.")
            if opt.key == "threads" and int(v) == 0:
                raise InputError("Threads must be at least 1, or empty.")
        if opt.required and not v:
            raise InputError(opt.label + " is required.")
        out[opt.key] = v
    out["executable"] = out["executable"] or SIMULATORS[sim]["program"]
    if out["netlist"]:
        out["netlist"] = os.path.abspath(os.path.join(out["workdir"], out["netlist"]))
        out["workdir"] = os.path.abspath(out["workdir"] or os.path.dirname(out["netlist"]))
    # ADS netlists are called netlist.log, so this mistake is easy to make.
    for opt in SIMULATORS[sim]["options"]:
        if opt.kind == "save" and out[opt.key] and out["netlist"] and \
                os.path.realpath(os.path.join(out["workdir"], out[opt.key])) == \
                os.path.realpath(out["netlist"]):
            raise InputError(opt.label + " would overwrite the netlist.")
    if out["setup"]:
        out["setup"] = os.path.abspath(out["setup"])
    return out


def expand(opt, value):
    if opt.args == "split":
        return shlex.split(value)
    items = value if isinstance(value, list) else [value]
    return [a.replace("{}", str(i)) for i in items for a in opt.args]


def build_args(sim, values):
    """Return [(option, [arguments])] for the options that are in use."""
    v = clean(sim, values)
    result = []
    for opt in SIMULATORS[sim]["options"]:
        value = v[opt.key]
        if not is_active(opt, v) or value in ("", False, []):
            continue
        if opt.key == "engine":
            if value == "x":
                continue                       # the level option says it all
            args = [value + ("=" + v["errpreset"] if v["errpreset"] else "")]
        elif opt.key == "errpreset":
            if v["engine"]:
                continue                       # already part of +aps=...
            args = ["+errpreset=" + value]
        elif opt.args:
            try:
                args = expand(opt, value)
            except ValueError as e:
                raise InputError("{}: {}.".format(opt.label, e))
        else:
            continue
        if args:
            result.append((opt, args))
    if sim != "Cadence Spectre":               # these take the netlist last
        netlist = next(o for o in SIMULATORS[sim]["options"] if o.key == "netlist")
        result.append((netlist, [v["netlist"]]))
    return result


def command_line(sim, values):
    v = clean(sim, values)
    words = [v["executable"]]
    for _, args in build_args(sim, values):
        words += args
    return " ".join(shlex.quote(w) for w in words)


def choice_text(opt, value):
    for val, label, why in opt.choices or []:
        if val == value:
            return "{}: {}".format(label, why)
    return ""


def build_script(sim, values, only_args=None):
    """Return a commented bash script. only_args replaces the whole command
    (used to ask the simulator for its own help)."""
    if only_args is not None:
        values = dict(values, netlist=values.get("netlist") or "/")
    v = clean(sim, values)
    q = shlex.quote
    out = ["#!/usr/bin/env bash",
           "# {} run, written by Sim Launcher.".format(sim),
           "# Usage: bash this_script.sh",
           ""]

    if v["setup"]:
        out.append("# --- Environment setup " + "-" * 50)
        if v["setup"].endswith("csh") or v["setup"].endswith("cshrc"):
            out += ["# This is a C-shell file, which bash cannot read. Source it in csh, then",
                    "# start this script again with the resulting environment.",
                    "SETUP=" + q(v["setup"]),
                    'if [ -z "$SIMLAUNCHER_ENV" ]; then',
                    '  [ -r "$SETUP" ] || { echo "Setup file not found: $SETUP" >&2; exit 1; }',
                    "  command -v csh >/dev/null || { echo 'csh is not installed.' >&2; exit 1; }",
                    "  export SIMLAUNCHER_ENV=1",
                    '  export SIMLAUNCHER_SETUP="$SETUP"',
                    '  export SIMLAUNCHER_SCRIPT="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"',
                    "  exec csh -f -c 'source \"$SIMLAUNCHER_SETUP\"; exec bash \"$SIMLAUNCHER_SCRIPT\"'",
                    "fi",
                    "unset SIMLAUNCHER_ENV SIMLAUNCHER_SETUP SIMLAUNCHER_SCRIPT", ""]
        else:
            out += ["SETUP=" + q(v["setup"]),
                    '[ -r "$SETUP" ] || { echo "Setup file not found: $SETUP" >&2; exit 1; }',
                    'source "$SETUP"', ""]

    if sim == "Keysight ADS":
        out.append("# --- ADS paths " + "-" * 58)
        if v["hpeesof_dir"]:
            out.append("export HPEESOF_DIR=" + q(os.path.abspath(v["hpeesof_dir"])))
        out += ['if [ -z "$HPEESOF_DIR" ]; then',
                '  echo "Set the ADS install folder (HPEESOF_DIR)." >&2; exit 1',
                "fi",
                'export COMPL_DIR="${COMPL_DIR:-$HPEESOF_DIR}"',
                'export SIMARCH="${SIMARCH:-linux_x86_64}"',
                'export PATH="$HPEESOF_DIR/bin/$SIMARCH:$HPEESOF_DIR/bin:$PATH"',
                "# ADS loads its own shared libraries from these folders.",
                'ADS_LIBS="$HPEESOF_DIR/lib/$SIMARCH:$HPEESOF_DIR/circuit/lib.$SIMARCH'
                ':$HPEESOF_DIR/adsptolemy/lib.$SIMARCH:$HPEESOF_DIR/bin"',
                'export LD_LIBRARY_PATH="$ADS_LIBS${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"',
                ""]

    out += ["# --- Simulator " + "-" * 58,
            "SIMULATOR=" + q(v["executable"]),
            'if ! command -v "$SIMULATOR" >/dev/null; then',
            '  echo "Simulator not found: $SIMULATOR (check the program and setup file)" >&2',
            "  exit 127",
            "fi", ""]
    if only_args is not None:
        out.append('exec "$SIMULATOR" ' + " ".join(q(a) for a in only_args))
        return "\n".join(out) + "\n"

    out += ["# --- Input " + "-" * 62,
            "WORKDIR=" + q(v["workdir"]),
            "NETLIST=" + q(v["netlist"]),
            'cd "$WORKDIR" || exit 1',
            '[ -r "$NETLIST" ] || { echo "Netlist not found: $NETLIST" >&2; exit 1; }',
            "",
            "# --- Options " + "-" * 60,
            "ARGS=()"]
    for opt, args in build_args(sim, values):
        out.append("")
        out.append("# {}. {}".format(opt.label, opt.help.split("\n\n")[0]))
        if opt.choices:
            out.append("#   " + choice_text(opt, v[opt.key]))
        if opt.key == "engine" and v["errpreset"]:
            acc = next(o for o in SIMULATORS[sim]["options"] if o.key == "errpreset")
            out.append("#   Accuracy, " + choice_text(acc, v["errpreset"]))
        if opt.key == "netlist":
            out.append('ARGS+=("$NETLIST")')
        else:
            out.append("ARGS+=({})".format(" ".join(q(a) for a in args)))

    out += ["", "# --- Run " + "-" * 64,
            'printf "Running:"; printf " %q" "$SIMULATOR" "${ARGS[@]}"; echo',
            "START=$SECONDS"]
    if v.get("log") and sim != "Cadence Spectre":
        out += ["# tee shows the messages and saves a copy.",
                '"$SIMULATOR" "${ARGS[@]}" 2>&1 | tee ' + q(os.path.join(v["workdir"], v["log"])),
                "STATUS=${PIPESTATUS[0]}"]
    else:
        out += ['"$SIMULATOR" "${ARGS[@]}"', "STATUS=$?"]
    out += ['echo "Finished in $((SECONDS - START)) s with exit status $STATUS"',
            'exit "$STATUS"']
    return "\n".join(out) + "\n"


def write_script(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o755)


def update_html(path):
    """Copy the option table into the web page, between its two markers."""
    table = {name: dict(sim, options=[vars(o) for o in sim["options"]])
             for name, sim in SIMULATORS.items()}
    data = json.dumps(table, indent=1).replace("<", "\\u003c")
    with open(path, encoding="utf-8") as f:
        page = f.read()
    start, end = "/* OPTIONS START */", "/* OPTIONS END */"
    head, rest = page.split(start)
    new = head + start + "\nconst SIMULATORS = " + data + ";\n" + end + rest.split(end)[1]
    if new != page:
        with open(path, "w", encoding="utf-8") as f:
            f.write(new)
    return new != page


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------

def run_gui():
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
        from tkinter.scrolledtext import ScrolledText
    except ImportError:
        sys.exit("Python's Tk module is missing. Install it with, for example:\n"
                 "  RHEL/Rocky:     sudo dnf install python3-tkinter\n"
                 "  Ubuntu/Debian:  sudo apt install python3-tk")

    class App:
        def __init__(self, root):
            self.root = root
            self.proc = None
            self.queue = queue.Queue()
            self.saved = self.load_settings()
            self.sim = None
            self.vars, self.widgets = {}, {}

            root.title("Sim Launcher")
            w = min(1120, root.winfo_screenwidth() - 40)
            h = min(860, root.winfo_screenheight() - 80)
            root.geometry("{}x{}".format(w, h))
            root.minsize(760, 520)
            style = ttk.Style()
            style.theme_use("clam")
            self.bg = style.lookup("TFrame", "background")
            style.configure("Group.TLabel", font=("TkDefaultFont", 11, "bold"))
            style.configure("Run.TButton", font=("TkDefaultFont", 10, "bold"))

            # Pack the bottom bar first so a short window never hides it.
            bar = ttk.Frame(root, padding=(10, 6))
            bar.pack(side="bottom", fill="x")
            self.run_btn = ttk.Button(bar, text="Run", style="Run.TButton", command=self.run)
            self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
            save_btn = ttk.Button(bar, text="Save script...", command=self.save_script)
            view_btn = ttk.Button(bar, text="View script", command=self.view_script)
            self.help_btn = ttk.Button(bar, text="Simulator's own help", command=self.sim_help)
            for b in (self.run_btn, self.stop_btn, save_btn, view_btn, self.help_btn):
                b.pack(side="left", padx=(0, 6))
            self.status = ttk.Label(bar, text="Ready")
            self.status.pack(side="right")

            top = ttk.Frame(root, padding=(10, 10, 10, 6))
            top.pack(fill="x")
            ttk.Label(top, text="Simulator", style="Group.TLabel").pack(side="left")
            self.sim_box = ttk.Combobox(top, values=list(SIMULATORS), state="readonly", width=24)
            self.sim_box.pack(side="left", padx=10)
            self.sim_box.bind("<<ComboboxSelected>>", lambda e: self.show_sim(self.sim_box.get()))
            ttk.Button(top, text="Reset to defaults", command=self.reset).pack(side="right")

            rows = ttk.PanedWindow(root, orient="vertical")
            rows.pack(fill="both", expand=True, padx=10)
            cols = ttk.PanedWindow(rows, orient="horizontal")
            rows.add(cols, weight=3)

            left = ttk.Frame(cols)
            cols.add(left, weight=3)
            self.canvas = tk.Canvas(left, highlightthickness=0, background=self.bg, width=600)
            scroll = ttk.Scrollbar(left, command=self.canvas.yview)
            self.canvas.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            self.canvas.pack(side="left", fill="both", expand=True)
            self.form = None
            self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure("form", width=e.width))
            for seq, step in (("<Button-4>", -2), ("<Button-5>", 2)):
                root.bind_all(seq, lambda e, s=step: self.wheel(e, s))
            root.bind_all("<MouseWheel>", lambda e: self.wheel(e, -2 if e.delta > 0 else 2))

            right = ttk.LabelFrame(cols, text="What this option does", padding=6)
            cols.add(right, weight=2)
            self.help = tk.Text(right, wrap="word", width=40, relief="flat", padx=8, pady=6,
                                background="#ffffff", foreground="#1d2733",
                                font="TkDefaultFont", state="disabled")
            self.help.pack(fill="both", expand=True)
            self.help.tag_configure("title", font=("TkDefaultFont", 13, "bold"), spacing3=6)
            self.help.tag_configure("bold", font=("TkDefaultFont", 10, "bold"), spacing1=6)
            self.help.tag_configure("now", foreground="#0b5cad",
                                    font=("TkDefaultFont", 10, "bold"), spacing1=6)
            self.help.tag_configure("code", font="TkFixedFont", foreground="#0b5cad")

            lower = ttk.Frame(rows)
            rows.add(lower, weight=2)
            ttk.Label(lower, text="Command", style="Group.TLabel").pack(anchor="w", pady=(8, 2))
            self.cmd = tk.Text(lower, height=3, wrap="word", font="TkFixedFont", padx=6, pady=4,
                               background="#ffffff", foreground="#1d2733", state="disabled")
            self.cmd.pack(fill="x")
            ttk.Label(lower, text="Output", style="Group.TLabel").pack(anchor="w", pady=(8, 2))
            self.output = ScrolledText(lower, height=9, font="TkFixedFont", padx=6, pady=4,
                                       background="#17202b", foreground="#e4eaf0", state="disabled")
            self.output.pack(fill="both", expand=True)

            root.protocol("WM_DELETE_WINDOW", self.close)
            first = self.saved.get("simulator")
            self.show_sim(first if first in SIMULATORS else list(SIMULATORS)[0])
            self.poll()

        # ---- settings ----
        def load_settings(self):
            try:
                with open(SETTINGS_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

        def store(self):
            if self.sim:
                self.saved[self.sim] = self.values()
                self.saved["simulator"] = self.sim

        def save_settings(self):
            self.store()
            try:
                os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
                with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                    json.dump(self.saved, f, indent=2)
            except OSError as e:
                print("Could not save settings:", e, file=sys.stderr)

        # ---- form ----
        def show_sim(self, sim, keep=True):
            if keep:
                self.store()
            self.sim = None                    # ignore change events while building
            self.sim_box.set(sim)
            if self.form:
                self.form.destroy()
            self.form = ttk.Frame(self.canvas, padding=(0, 0, 10, 10))
            self.canvas.delete("form")
            self.canvas.create_window(0, 0, anchor="nw", window=self.form, tags="form",
                                      width=self.canvas.winfo_width())
            self.form.bind("<Configure>", lambda e: self.canvas.configure(
                scrollregion=self.canvas.bbox("all")))
            self.form.columnconfigure(1, weight=1)
            self.canvas.yview_moveto(0)
            self.vars, self.widgets = {}, {}

            values = defaults(sim)
            stored = self.saved.get(sim)
            if isinstance(stored, dict):
                values.update({k: s for k, s in stored.items()
                               if k in values and type(s) is type(values[k])})
            opts = SIMULATORS[sim]["options"]
            row = 0
            for group in ("Basic", "Speed and accuracy", "Environment", "Advanced"):
                members = [o for o in opts if o.group == group]
                if members:
                    ttk.Label(self.form, text=group, style="Group.TLabel").grid(
                        row=row, column=0, columnspan=3, sticky="w", pady=(10, 4))
                    row += 1
                for opt in members:
                    self.add_field(opt, values[opt.key], row)
                    row += 1
            self.sim = sim
            self.help_btn.configure(
                state="normal" if SIMULATORS[sim]["help_args"] and not self.proc else "disabled")
            self.changed()
            self.explain(opts[0])

        def add_field(self, opt, value, row):
            label = ttk.Label(self.form, text=opt.label + (" *" if opt.required else ""))
            label.grid(row=row, column=0, sticky="w", padx=(8, 10), pady=4)
            box = ttk.Frame(self.form)
            box.grid(row=row, column=1, sticky="ew", pady=2)
            box.columnconfigure(0, weight=1)
            parts = []

            if opt.kind == "bool":
                var = tk.BooleanVar(value=value)
                parts.append(ttk.Checkbutton(box, variable=var, text="On"))
            elif opt.kind == "choice":
                labels = {c[0]: c[1] for c in opt.choices}
                var = tk.StringVar(value=labels.get(value, labels.get(opt.default)))
                parts.append(ttk.Combobox(box, textvariable=var, state="readonly",
                                          values=[c[1] for c in opt.choices]))
            elif opt.kind == "int":
                var = tk.StringVar(value=value)
                low = 1 if opt.key == "threads" else 0
                parts.append(ttk.Spinbox(box, textvariable=var, from_=low, to=99999, width=10)
                             if hasattr(ttk, "Spinbox") else
                             tk.Spinbox(box, textvariable=var, from_=low, to=99999, width=10))
                var.set(value)
            elif opt.kind == "dirs":
                var = tk.Variable(value=tuple(value))
                lst = tk.Listbox(box, listvariable=var, height=3, activestyle="none",
                                 exportselection=False)
                side = ttk.Frame(box)
                add = ttk.Button(side, text="Add...", command=lambda: self.add_dir(var))
                rem = ttk.Button(side, text="Remove", command=lambda: self.remove_dir(var, lst))
                add.pack(fill="x")
                rem.pack(fill="x", pady=(2, 0))
                side.grid(row=0, column=1, padx=(4, 0))
                parts += [lst, add, rem]
            else:
                var = tk.StringVar(value=value)
                parts.append(ttk.Entry(box, textvariable=var))
                if opt.kind in ("file", "dir", "save"):
                    b = ttk.Button(box, text="Browse...", command=lambda: self.browse(opt, var))
                    b.grid(row=0, column=1, padx=(4, 0))
                    parts.append(b)
            parts[0].grid(row=0, column=0, sticky="w" if opt.kind in ("int", "bool") else "ew")

            for w in parts:
                w.bind("<FocusIn>", lambda e: self.explain(opt), add="+")
                w.bind("<Button-1>", lambda e: self.explain(opt), add="+")
            label.bind("<Button-1>", lambda e: self.explain(opt))
            if opt.kind == "choice":
                parts[0].bind("<<ComboboxSelected>>", lambda e: self.explain(opt), add="+")
            self.vars[opt.key] = var
            self.widgets[opt.key] = (label, parts)
            var.trace_add("write", self.changed) if hasattr(var, "trace_add") \
                else var.trace("w", self.changed)

        def wheel(self, event, step):
            w = event.widget
            # Scroll the form only when the pointer is over it.
            if isinstance(w, tk.Widget) and str(w).startswith(str(self.canvas)):
                if w.winfo_class() not in ("Listbox", "TCombobox", "TSpinbox"):
                    self.canvas.yview_scroll(step, "units")

        def browse(self, opt, var):
            now = os.path.expanduser(var.get())
            folder = os.path.dirname(now) if os.path.isabs(now) else ""
            if not os.path.isdir(folder):
                folder = os.path.dirname(self.vars["netlist"].get()) or os.getcwd()
            if opt.kind == "dir":
                path = filedialog.askdirectory(initialdir=folder, title=opt.label)
            elif opt.kind == "save":
                path = filedialog.asksaveasfilename(initialdir=folder, title=opt.label,
                                                    confirmoverwrite=False)
            else:
                path = filedialog.askopenfilename(initialdir=folder, title=opt.label)
            if path:
                var.set(path)

        def add_dir(self, var):
            path = filedialog.askdirectory(title="Add folder")
            if path:
                var.set(tuple(var.get() or ()) + (path,))

        def remove_dir(self, var, lst):
            drop = set(lst.curselection())
            var.set(tuple(d for i, d in enumerate(var.get() or ()) if i not in drop))

        def reset(self):
            if messagebox.askyesno("Reset", "Reset all {} options to their defaults?".format(self.sim)):
                sim = self.sim
                self.saved.pop(sim, None)
                self.show_sim(sim, keep=False)

        def values(self):
            out = {}
            for opt in SIMULATORS[self.sim]["options"]:
                v = self.vars[opt.key].get()
                if opt.kind == "choice":
                    v = next(c[0] for c in opt.choices if c[1] == v)
                elif opt.kind == "dirs":
                    v = list(v or ())
                out[opt.key] = v
            return out

        # ---- display ----
        def set_text(self, widget, *pieces):
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            for piece in pieces:
                widget.insert("end", *piece)
            widget.configure(state="disabled")

        def explain(self, opt):
            if not self.sim:
                return
            values = self.values()
            pieces = [(opt.label + "\n", "title"), (opt.help + "\n",)]
            if not is_active(opt, values):
                other = next(o for o in SIMULATORS[self.sim]["options"] if o.key == opt.when[0])
                pieces.append(("\nNot used with the current {} setting.\n".format(other.label), "bold"))
            try:
                for used, args in build_args(self.sim, values):
                    if used is opt:
                        pieces += [("\nAdds to the command\n", "bold"),
                                   (" ".join(shlex.quote(a) for a in args) + "\n", "code")]
            except InputError:
                pass
            for val, label, why in opt.choices or []:
                chosen = val == values[opt.key]
                pieces += [("\n" + label + ("  (selected)" if chosen else "") + "\n",
                            "now" if chosen else "bold"), (why + "\n",)]
            self.set_text(self.help, *pieces)

        def changed(self, *_):
            if not self.sim:
                return
            values = self.values()
            for opt in SIMULATORS[self.sim]["options"]:
                if opt.when:
                    on = is_active(opt, values)
                    label, parts = self.widgets[opt.key]
                    label.configure(state="normal" if on else "disabled")
                    parts[0].configure(state="readonly" if on else "disabled")
            try:
                text = command_line(self.sim, values)
            except InputError as e:
                text = str(e)
            self.set_text(self.cmd, (text,))

        def write(self, text):
            self.output.configure(state="normal")
            at_end = self.output.yview()[1] >= 0.999
            self.output.insert("end", text)
            # Keep very long logs from slowing the window down.
            extra = int(self.output.index("end-1c").split(".")[0]) - 20000
            if extra > 0:
                self.output.delete("1.0", "{}.0".format(extra + 1))
            if at_end:
                self.output.see("end")
            self.output.configure(state="disabled")

        # ---- actions ----
        def script(self):
            try:
                return build_script(self.sim, self.values())
            except InputError as e:
                messagebox.showerror("Check the options", str(e))

        def view_script(self):
            text = self.script()
            if text:
                win = tk.Toplevel(self.root)
                win.title("Script preview")
                win.geometry("860x640")
                box = ScrolledText(win, font="TkFixedFont", wrap="none", padx=8, pady=6)
                box.pack(fill="both", expand=True)
                box.insert("1.0", text)
                box.configure(state="disabled")

        def save_script(self):
            text = self.script()
            if not text:
                return
            v = clean(self.sim, self.values())
            path = filedialog.asksaveasfilename(
                title="Save script", initialdir=v["workdir"], defaultextension=".sh",
                initialfile="run_" + os.path.basename(v["executable"]) + ".sh",
                filetypes=[("Shell script", "*.sh"), ("All files", "*")])
            if path:
                try:
                    write_script(path, text)
                    self.status.configure(text="Saved " + path)
                except OSError as e:
                    messagebox.showerror("Could not save", str(e))

        def run(self):
            text = self.script()
            if text:
                v = clean(self.sim, self.values())
                if not os.path.isfile(v["netlist"]):
                    messagebox.showerror("Netlist not found", v["netlist"])
                    return
                self.save_settings()
                self.start(text)

        def sim_help(self):
            try:
                self.start(build_script(self.sim, self.values(),
                                        SIMULATORS[self.sim]["help_args"]))
            except InputError as e:
                messagebox.showerror("Check the options", str(e))

        def start(self, text):
            if self.proc:
                return
            self.set_text(self.output)
            fd, path = tempfile.mkstemp(prefix="simlauncher_", suffix=".sh")
            os.close(fd)
            write_script(path, text)
            try:
                # A new session, so that Stop reaches the simulator's children.
                self.proc = subprocess.Popen(
                    ["bash", path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                    start_new_session=True)
            except OSError as e:
                os.unlink(path)
                messagebox.showerror("Could not start", str(e))
                return
            self.stopped = False
            self.run_btn.configure(state="disabled")
            self.help_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
            self.status.configure(text="Running...")
            threading.Thread(target=self.reader, args=(self.proc, path), daemon=True).start()

        def reader(self, proc, path):
            for line in proc.stdout:
                self.queue.put(line)
            proc.wait()
            try:
                os.unlink(path)
            except OSError:
                pass
            self.queue.put(proc.returncode)

        def poll(self):
            lines, code = [], None
            try:
                while len(lines) < 5000 and code is None:
                    item = self.queue.get_nowait()
                    if isinstance(item, str):
                        lines.append(item)
                    else:
                        code = item
            except queue.Empty:
                pass
            if lines:
                self.write("".join(lines))
            if code is not None:
                self.proc = None
                self.run_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                if SIMULATORS[self.sim]["help_args"]:
                    self.help_btn.configure(state="normal")
                self.status.configure(text="Stopped" if self.stopped else
                                      "Finished" if code == 0 else
                                      "Failed (exit status {})".format(code))
            self.root.after(100, self.poll)

        def signal(self, proc, sig):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    pass

        def stop(self):
            proc = self.proc
            if proc:
                self.stopped = True
                self.status.configure(text="Stopping...")
                self.signal(proc, signal.SIGTERM)
                self.root.after(5000, lambda: self.signal(proc, signal.SIGKILL))

        def close(self):
            if self.proc:
                if not messagebox.askyesno("Simulation running", "Stop the simulation and quit?"):
                    return
                if self.proc:
                    self.signal(self.proc, signal.SIGTERM)
            self.save_settings()
            self.root.destroy()

    root = tk.Tk()
    app = App(root)
    return root, app


if __name__ == "__main__":
    if sys.argv[1:] == ["--update-html"]:
        page = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
        print("Updated" if update_html(page) else "Already up to date")
    else:
        run_gui()[0].mainloop()
