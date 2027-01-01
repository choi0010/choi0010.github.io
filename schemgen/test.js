// Run with: node --test
const test = require("node:test"), assert = require("node:assert"), fs = require("fs"), path = require("path");
const page = fs.readFileSync(path.join(__dirname, "index.html"), "utf8");
const logic = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const L = new Function(logic + "; return { parseNetlist, elaborate, place, route, verify, toSvg, toSchemdraw, toCircuitikz, pinPos, bounds, overlaps, SAMPLES };")();

const load = (text, cell = 0, options) => { const p = L.parseNetlist(text); return L.elaborate(p, p.cells[cell], options); };
const draw = (text, ...rest) => { const c = L.place(load(text, ...rest)); return [c, L.route(c)]; };
const pins = c => Object.fromEntries(c.devs.map(d => [d.name, d.kind + " " + Object.values(d.pins).join(" ")]));
const at = (c, name) => c.devs.find(d => d.name === name);

test("every sample is drawn correctly, without falling back to name tags", () => {
  for (const [name, text] of Object.entries(L.SAMPLES)) {
    const cells = L.parseNetlist(text).cells, [c, d] = draw(text, cells.length - 1);
    assert.deepEqual(L.verify(c, d), [], name);
    assert.deepEqual(d.failed, [], name);
    assert.deepEqual(c.skipped, [], name);
    for (const f of [L.toSvg, L.toSchemdraw, L.toCircuitikz]) assert.ok(!/NaN|undefined/.test(f(c, d, { showValues: true })), name);
  }
});

test("5T OTA follows the usual layout", () => {
  const [c] = draw(L.SAMPLES["5T OTA"]);
  const m = n => at(c, "M" + n);
  assert.equal(m(1).x, m(3).x); assert.equal(m(2).x, m(4).x);
  assert.equal(m(5).x * 2, m(1).x + m(2).x);
  assert.ok(m(3).y > m(1).y && m(1).y > m(5).y && m(3).y === m(4).y);
  assert.deepEqual([1, 2, 3, 4, 5].map(n => m(n).mirror), [false, true, true, false, false]);
  assert.deepEqual([...c.ports].sort(), ["vb", "vinn", "vinp", "vout"]);
});

test("RF circuits follow the usual layout", () => {
  const [lna] = draw(L.SAMPLES["RF: cascode LNA"]), at1 = n => at(lna, n);
  assert.deepEqual(new Set(["Ls", "M1", "M2", "Ld"].map(n => at1(n).x)).size, 1);
  assert.ok(at1("Cin").x < at1("Lg").x && at1("Lg").x < at1("M1").x && at1("Cin").y === at1("M1").y);
  assert.ok(at1("Cout").x > at1("M2").x);
  const [mix] = draw(L.SAMPLES["RF: Gilbert mixer"]), x = n => at(mix, n).x;
  assert.ok(x("M3") < x("M4") && x("M4") < x("M5") && x("M5") < x("M6"));
  assert.equal(x("RL1"), x("M3")); assert.equal(x("RL2"), x("M6")); assert.equal(x("M0") * 2, x("M1") + x("M2"));
  const [vco] = draw(L.SAMPLES["RF: LC VCO"]);
  assert.equal(at(vco, "L1").x * 2, at(vco, "M1").x + at(vco, "M2").x);
});

test("loads are mirror images with equal leads, and cross-coupled gates meet in an X", () => {
  const [c, d] = draw(L.SAMPLES["RF: NMOS LC VCO"]), [l1, l2] = ["L1", "L2"].map(n => at(c, n));
  assert.deepEqual([l1.y === l2.y, !!l1.mirror, !!l2.mirror], [true, true, false]);
  assert.deepEqual(["C1", "C2"].map(n => !!at(c, n).mirror), [true, false]);
  const port = c.portDevs.find(p => p.name === "on"), rail = d.rails[0].y;
  assert.equal(rail - (l1.y + 2), (l1.y - 2) - port.y);
  const slanted = d.segs.filter(s => s.a[0] !== s.b[0] && s.a[1] !== s.b[1]);
  assert.equal(slanted.length, 2);
  for (const s of slanted) assert.equal(Math.abs(s.a[0] - s.b[0]), Math.abs(s.a[1] - s.b[1]));
});

test("transmission lines and transformers", () => {
  const c = load("simulator lang=spectre\nT1 (a 0 b 0) tline z0=50 nl=0.25\nT2 (a x b y) tline z0=50\nT3 (a 0 c 0) transformer n1=1 n2=2\nL1 (d 0) inductor l=1n\nL2 (e 0) inductor l=1n\nK1 mutual_inductor coupling=0.8 ind1=L1 ind2=L2");
  assert.deepEqual(c.devs.map(d => d.name + " " + d.kind), ["T1 tl", "T2 xfmr", "T3 xfmr", "K1 xfmr"]);
  assert.deepEqual([c.skipped, c.devs[1].line], [[], "dtl"]);   // T2 has two different return nets
  assert.deepEqual(c.devs[3].coils, ["L1", "L2"]);
  const s = load("* title\nT1 a 0 b 0 Z0=50 TD=10p\nL1 a b 1n\nL2 b c 1n\nK1 L1 L2 0.5");
  assert.deepEqual([s.devs.map(d => d.kind), s.loneCouplings], [["tl", "ind", "ind"], ["K1"]]);
});

test("drains, sources, supplies and grounds are all one lead away from the transistor", () => {
  const [c, d] = draw(L.SAMPLES["5T OTA"]), m = n => at(c, "M" + n);
  const level = net => d.segs.filter(s => s.net === net && s.a[1] === s.b[1]).map(s => s.a[1]);
  const source = m(1).pins.s, out = c.portDevs.find(p => p.name === "vout");
  assert.ok(level(source).every(y => y === m(1).y - 2));          // the line between the sources
  assert.deepEqual([out.y, m(4).y - 2], [m(2).y + 2, m(2).y + 2]); // the output node
  assert.deepEqual([d.rails[0].y, d.grounds[0].y], [m(3).y + 2, m(5).y - 2]);
});

test("coupled and differential lines", () => {
  const c = load("simulator lang=spectre\nW1 (a b 0 c d 0) mtline len=1m\nX1 (a b c d) coupled_ms_line\nX2 (a b c d 0) diff_line_rf\nW2 (a 0 b 0) mtline\nT1 (a b c d) tline");
  assert.deepEqual(c.devs.map(d => d.line || d.kind), ["cpl", "cpl", "dtl", "tl", "dtl"]);
  for (const d of c.devs) if (d.line) assert.deepEqual(d.pins, { p: "a", n: "c", p2: "b", n2: "d" });
  assert.deepEqual(c.assumed.map(n => n.split(" ")[0]), ["W1", "X1", "X2"]);
  const s = load("* title\nW1 a b 0 c d 0 RLGCMODEL=m N=2 L=1m\nW2 a 0 b 0 RLGCMODEL=m N=1 L=1m");
  assert.deepEqual([s.devs.map(d => d.line || d.kind), s.assumed, s.skipped], [["cpl", "tl"], [], []]);
  const [e, d] = draw(L.SAMPLES["RF: driver with differential line"]);
  assert.match(L.toSchemdraw(e, d), /T1 = LinePair\("right", side="up", kind="differential"\)/);
});

test("every joint has a dot, and the outputs of a mixer cross in an X", () => {
  const [c, d] = draw(L.SAMPLES["RF: PA with transmission lines"]), [x, y] = L.pinPos(at(c, "T4")).p;
  assert.ok(d.dots.some(q => q.x === x && q.y === y));             // three pins meet, without any wire
  const count = s => s.split("elm.Dot()").length - 1;
  assert.equal(count(L.toSchemdraw(c, d)), d.dots.length);
  assert.equal(L.toCircuitikz(c, d).split("\\node[circ]").length - 1, d.dots.length);
  const [m, dm] = draw(L.SAMPLES["RF: Gilbert mixer"]);
  assert.equal(dm.segs.filter(s => s.a[0] !== s.b[0] && s.a[1] !== s.b[1]).length, 2);
  const out = ["ifp", "ifn"].map(n => m.portDevs.find(p => p.name === n));
  assert.equal(out[0].y, out[1].y);
});

test("wires along the signal path of an LNA and a PA look equally long", () => {
  // Visible length from the body of a part to the next node, port or body, in half units.
  const body = { cap: 0.1875, ind: 1.3, res: 1.125 };
  for (const [name, path, gateNet] of [["RF: cascode LNA", ["Cin", "Lg"], "ng"], ["RF: power amplifier", ["Cin"], "g"]]) {
    const [c] = draw(L.SAMPLES[name]), m = at(c, "M1"), parts = path.map(n => at(c, n));
    const node = L.pinPos(at(c, "Rb")), x = Object.entries(at(c, "Rb").pins).find(([, n]) => n === gateNet)[0];
    const from = (d, x) => Math.abs(d.x - x) - body[d.kind], toNode = from(parts[parts.length - 1], node[x][0]);
    const port = c.portDevs.find(p => p.name === "rfin"), toPort = from(parts[0], port.x), toGate = m.x - 1.375 - node[x][0];
    for (const v of [toNode, toPort, toGate]) assert.ok(v > 1.5 && v < 2, `${name} ${v}`);
  }
});

test("stages of a cascade share a row, also with degeneration in only one of them", () => {
  const [c] = draw(`subckt t (in out vb1 vb2 vdd)
L1 (in g1) inductor l=1n
R1 (vb1 g1) resistor r=5k
M1 (d1 g1 s1 0) nch w=1u l=60n
Ls (s1 0) inductor l=100p
Ld1 (vdd d1) inductor l=1n
C2 (d1 g2) capacitor c=1p
R2 (vb2 g2) resistor r=5k
M2 (d2 g2 0 0) nch w=1u l=60n
Ld2 (vdd d2) inductor l=1n
C3 (d2 out) capacitor c=1p
ends t`);
  assert.equal(at(c, "M1").y, at(c, "M2").y);
  for (const [m, l] of [["M1", "Ld1"], ["M2", "Ld2"]]) assert.equal(at(c, l).y - at(c, m).y, 4);   // pin to pin
});

test("ADS netlists", () => {
  const p = L.parseNetlist(L.SAMPLES["ADS: two-stage LNA"]), c = L.elaborate(p, p.cells[0]);
  assert.deepEqual(p.cells.map(q => q.name), ["(top level)", "stage"]);
  assert.deepEqual([c.skipped, c.hidden, c.power], [[], ["Term1", "Term2", "SRC1", "SRC2", "SRC3"], ["vdd"]]);
  assert.deepEqual(pins(c)["X1.M1"], "nmos n2 X1.g X1.s");
  const value = Object.fromEntries(c.devs.map(d => [d.name, d.value]));
  assert.deepEqual([value.C1, value["X1.Lg"], value["X1.Rb"], value["X1.M1"]], ["1p", "1.2n", "5k", "40u/60n"]);
  const q = load('define t ( a b c d vdd )\nmymod:M1 a b 0 0 W=1 um L=60 nm\nL:L1 a vdd L=1 nH\nL:L2 c 0 L=4 nH\nMutual:K1 K=0.5 M= Inductor1="L1" Inductor2="L2"\nTLIN:TL1 b d Z=50.0 Ohm E=90 F=28 GHz\nCLIN:CL1 a b c d Ze=60 Ohm\nend t\nmodel mymod MOSFET NMOS=no PMOS=yes');
  assert.deepEqual(q.devs.map(d => [d.name, d.line || d.kind].join(" ")), ["M1 pmos", "K1 xfmr", "TL1 tl", "CL1 cpl"]);
  assert.deepEqual([q.devs[1].k, q.devs[2].value], ["0.5", "50\u03a9, 90 deg"]);
});

test("coupling between coils is shown as k or M", () => {
  const text = L.SAMPLES["RF: PA with output balun"], [c, d] = draw(text), k1 = at(c, "K1");
  assert.ok(k1.arc);
  assert.match(L.toSvg(c, d), />k<\/tspan> = 0\.75/);
  c.coupling = "M";
  const m = L.toSvg(c, L.route(c));                                // 0.75 * sqrt(400p * 600p)
  assert.match(m, />M<\/tspan> = 367pH/);
  c.coupling = "off"; L.route(c);
  assert.equal(k1.arc, 0);
  const vco = L.SAMPLES["RF: NMOS LC VCO"].replace("M1 (", "K1 mutual_inductor coupling=0.3 ind1=L1 ind2=L2\nM1 (");
  const [v, dv] = draw(vco);                                       // coils that meet in vdd
  assert.deepEqual([dv.couplings.length, dv.hiddenCouplings.length], [1, 0]);
  assert.match(L.toSchemdraw(v, dv), /Coupling\(/);
});

test("subcircuits: drawn as blocks or expanded, with guessed and chosen symbols", () => {
  const ring = L.SAMPLES["Subcircuits: ring oscillator"], go = subs => load(ring, 1, { subs });
  assert.equal(go({}).devs.length, 6);
  const c = go({ inv: { draw: "block" } });
  assert.deepEqual(c.devs.map(d => d.kind + " " + d.shape), ["blk inv", "blk inv", "blk inv"]);
  assert.deepEqual(c.subs.inv.sides, { in: "left", out: "right", vdd: "hidden", gnd: "hidden" });
  const mine = L.place(go({ inv: { draw: "block", shape: "box", sides: { out: "up", vdd: "up" } } }));
  assert.deepEqual([mine.devs[0].shape, mine.subs.inv.sides.out, Object.keys(mine.devs[0].pins).length], ["box", "up", 3]);
  assert.deepEqual(L.verify(mine, L.route(mine)), []);
  const pll = L.parseNetlist(L.SAMPLES["Subcircuits: PLL"]);
  const p = L.elaborate(pll, pll.cells[pll.cells.length - 1], { subs: Object.fromEntries(["pfd", "cp", "vcoc", "div"].map(k => [k, { draw: "block" }])) });
  assert.equal(p.subs.vcoc.shape, "osc");
  assert.deepEqual(p.subs.pfd.sides, { ref: "left", fb: "left", up: "right", dn: "right", vdd: "hidden", vss: "hidden" });
  assert.deepEqual(load("simulator lang=spectre\nX1 (a b c d out) mystery").devs.map(d => d.kind), ["blk"]);
});

test("process models for passives, and ports to ground", () => {
  const c = load("simulator lang=spectre\nP1 (in 0) port r=50\nL1 (in a 0) spiral_std_mu_z\nC1 (a b 0) mimcap_rf\nC2 (b vt 0) nmoscap_rf\nR1 (b 0 0) rppoly\nM1 (d b 0 0) nch_rf\nM2 (d b vdd vdd) pfet_rf");
  assert.deepEqual(c.devs.map(d => d.kind), ["ind", "cap", "var", "res", "nmos", "pmos"]);
  assert.deepEqual([c.hidden, c.skipped], [["P1"], []]);
  assert.ok(c.ports.includes("in"));
});

test("schemdraw code defines every symbol it uses", () => {
  const src = "simulator lang=spectre\nM1 (a b 0 0) nch\nR1 (a b) resistor\nL1 (vdd a) inductor\nC1 (b c) capacitor\nC2 (c 0) mimvar\nI1 (vdd b) isource\nV1 (c e) vsource\nR2 (e 0) resistor\n1x (a e) capacitor\nT1 (a 0 f 0) tline\nT2 (f 0 g 0) transformer\nX1 (a b c g out) thing";
  const c = L.place(load(src)), code = L.toSchemdraw(c, L.route(c));
  const body = code.slice(code.indexOf("with schemdraw.Drawing"));
  const used = new Set([...body.matchAll(/^ {4}(?:\w+ = )?([A-Z]\w+)\(/gm)].map(m => m[1]));
  for (const k of ["Fet", "Resistor", "Inductor", "Capacitor", "Source", "Ground", "Wire", "TransmissionLine", "Transformer", "Block"]) assert.ok(used.has(k), k);
  for (const k of used) assert.ok(code.includes(`class ${k}(`), k);
});

test("Spectre and SPICE read the same", () => {
  const a = load("simulator lang=spectre\nM1 (d g \\\n s 0) nch w=1u \\\n l=60n // note\nR1 (d vdd) resistor r=1k\ntran1 tran stop=1n\nsw sweep param=x values=[1 2] {\n a1 ac start=1 stop=2\n}");
  const b = load("* title\nM1 D g s 0 nch W = 1u\n+ L=60n ; note\nr1 d vdd 1k\n.tran 1n 1u\n.end");
  assert.deepEqual(Object.values(pins(a)), ["nmos d g s", "res d vdd"]);
  assert.deepEqual(Object.values(pins(b)), ["nmos D g s", "res D vdd"]);
  assert.equal(a.devs[0].value, "1u/60n"); assert.equal(b.devs[0].value, "1u/60n"); assert.equal(b.devs[1].value, "1k");
  assert.deepEqual([...a.skipped, ...b.skipped], []);
});

test("subcircuits are expanded and transistor wrappers recognized", () => {
  const c = load(".subckt inv a y vdd vss\nXP y a vdd vdd sky130_fd_pr__pfet_01v8 W=2 L=0.15\nXN y a vss vss sky130_fd_pr__nfet_01v8 W=1 L=0.15\n.ends\nX1 in m vdd 0 inv\nX2 m out vdd 0 inv");
  assert.deepEqual(pins(c), { "X1.XP": "pmos m in vdd", "X1.XN": "nmos m in 0", "X2.XP": "pmos out m vdd", "X2.XN": "nmos out m 0" });
});

test("unknown lines are reported, not dropped silently", () => {
  assert.equal(load("simulator lang=spectre\nM1 (a b 0 0) nch\nQ1 (c b) weird\nD1 (a 0) diode").skipped.length, 2);
});

test("model type: .model card and user choice win over the name", () => {
  const net = "M1 a b 0 0 foo\nM2 a b vdd vdd bar\n.model foo pmos (level=1)";
  assert.deepEqual(load(net).models, { foo: "pmos", bar: "pmos" });
  assert.equal(load(net, 0, { models: { bar: "nmos" } }).models.bar, "nmos");
});

test("verify notices a cut wire, a short and a missing dot", () => {
  const [c, d] = draw(L.SAMPLES["5T OTA"]);
  assert.ok(L.verify(c, { ...d, segs: d.segs.slice(1) }).length);
  const [p, q] = ["M1", "M2"].map(n => L.pinPos(at(c, n)).d);
  assert.ok(L.verify(c, { ...d, segs: [...d.segs, { net: "n1", a: p, b: q }] }).some(e => e.startsWith("Short")));
});

test("random circuits in random positions are never drawn wrong", () => {
  let seed = 7;
  const rnd = n => (seed = (seed * 48271) % 2147483647) % n;
  for (let i = 0; i < 300; i++) {
    const net = () => ["vdd", "0", "a", "b", "c", "d", "e", "out"][rnd(8)], lines = [];
    for (let k = 0, n = 2 + rnd(9); k < n; k++) {
      const t = rnd(12);
      if (t > 7) lines.push([`T${k} ${net()} 0 ${net()} 0 Z0=50`, `XT${k} ${net()} ${net()} ${net()} ${net()} xfmr`, `X${k} ${net()} ${net()} ${net()} ${net()} ${net()} box`, `X${k} ${net()} ${net()} ${net()} ${net()} ${i % 2 ? "diff_line" : "coupled_line"}`][t - 8]);
      else lines.push(t < 4 ? `M${k} ${net()} ${net()} ${net()} 0 ${t % 2 ? "nch" : "pch"}` : `${"RCLL"[t - 4]}${k} ${net()} ${net()} 1`);
    }
    const c = L.place(load("* title\n" + lines.join("\n")));
    assert.deepEqual(L.verify(c, L.route(c)), [], "placed: " + lines.join("; "));
    const d = c.devs[rnd(c.devs.length)];
    d.x += rnd(13) - 6; d.y += rnd(13) - 6; d.mirror = !d.mirror; d.rot = rnd(4); d.flip = !rnd(3);
    const moved = L.route(c), errors = L.verify(c, moved);
    // Only stacking two parts on top of each other may short them.
    const all = [...c.devs, ...c.portDevs];
    const stacked = all.some(e => e !== d && L.overlaps(L.bounds(e), L.bounds(d), 1));
    if (errors.length) assert.ok(stacked, "moved: " + lines.join("; ") + errors);
  }
});
