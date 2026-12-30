# Sim Launcher

A small window for running Cadence Spectre, Keysight ADS or ngspice from a
netlist. Click any option to see what it does and what it adds to the command.

```bash
python3 simlauncher.py
```

It needs Python 3.6 or newer with Tk, on the Linux machine where the simulator
is installed (a VNC or `ssh -X` session is fine). If Tk is missing:
`sudo dnf install python3-tkinter` or `sudo apt install python3-tk`.

1. Choose the simulator and the netlist.
2. If the simulator is not in your PATH, set **Setup file** to your lab's setup
   script. Both bash and csh files work.
3. Press **Run**, or **Save script...** for a commented bash script. Run uses
   the same script that Save writes.

**Simulator's own help** shows the options of the version you have installed.
Trust it over this app if they differ. Settings are kept in
`~/.config/simlauncher.json`.

## Web version

`index.html` has the same options and writes the same scripts, with nothing to
install. A web page cannot start programs, so download the script and run it on
the simulator machine: `bash run_spectre.sh`.

## Notes

The app sets command-line options only. Analyses (`tran`, `ac`, ...) and
netlist options (`reltol`, `gmin`, ...) stay in the netlist.

To add an option or a simulator, edit the `SIMULATORS` table in
`simlauncher.py`, then run `python3 simlauncher.py --update-html` to copy it to
the web version. Tests: `python3 -m unittest`.
