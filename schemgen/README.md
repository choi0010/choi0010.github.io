# SchemGen

A web page that draws a schematic from a Spectre, SPICE or ADS netlist. Open `index.html` in a
browser. There is nothing to install, and the netlist never leaves the page.

1. Paste a netlist and press **Draw**.
2. Drag parts and ports to adjust the drawing. `M` mirrors, `R` rotates or flips, `Ctrl+Z` undoes.
3. Export as **schemdraw** (.py), **SVG**, **PNG** or **CircuiTikZ** (.tex).

"Connections checked" below the drawing means that the connections were read back from the
drawn lines and compared with the netlist.

## Editing the schemdraw file

Every part is a variable with named pins (`M1.drain`, `L1.start`), and comments say what it does.
Wires are written in terms of those pins, so changing a part's `.at((x, y))` also moves its label
and the ends of its wires. The classes at the top hold the shape of each symbol.

The preview, SVG, PNG and schemdraw output share one set of symbols, drawn from scratch in the
proportions of XCircuit's analog library. CircuiTikZ uses that package's own symbols for most parts.

## What it draws

- MOSFETs, resistors, capacitors, varactors, inductors, transmission lines, transformers, and
  current and voltage sources. Anything else is listed under "Lines not drawn".
- ADS netlists (`type:name nodes key=value unit`, `define` ... `end`): R, C, L, DC_Block, DC_Feed, V_Source, I_Source,
  Port, TLIN and similar lines, CLIN and similar coupled lines, TF, Mutual, and transistors by model name.
  The terminal order of CLIN and TF is an assumption, and a note says so.
- Transformers: Spectre `transformer`, or two inductors joined by `mutual_inductor` or a SPICE `K` line.
  An arrow between the coils shows `k`, or `M` worked out from `k` and both inductances ("Coupling").
  Coils that share a net, or couple to more than one other coil, stay separate inductors with an
  arrow between them if there is a clear line from one to the other.
- Transmission lines: Spectre `tline` and SPICE `T`.
- Differential lines: a `tline` with two different return nets, or a model named like `diff_line`.
- Coupled lines: HSPICE `W` with two conductors, Spectre `mtline`, or a model named like `coupled_line`.
  Except for `W`, the terminal order is an assumption (in1 in2 out1 out2, with any return node after
  each pair), and a note says so.
- Process models such as `spiral_std` or `mimcap_rf` are recognized by name. Correct a wrong guess
  under "Model types".
- Subcircuits are expanded in small circuits and drawn as blocks in large ones (more than
  16 parts, or more than two kinds of subcircuit).
  The symbol (box, amplifier, inverter, buffer, mixer, oscillator) and the side of each pin are
  guessed from names and contents. All of this can be changed under "Subcircuits". Subcircuits
  without a definition are drawn as blocks if they have more than four pins.

## Limits

- Automatic layout works best up to about 15 transistors.
- Bodies are not drawn. A note lists those not tied to the supply, ground or source.
- Sources and `port`s from a net to ground are treated as a test bench and become ports or supplies.
- The layout is lost when the page is closed, so export first.

Tests: `node --test`
