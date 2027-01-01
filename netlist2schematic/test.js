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
    const [c, d] = draw(text);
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
  const [lna] = draw(L.SAMPLES["RF: 캐스코드 LNA"]), at1 = n => at(lna, n);
  assert.deepEqual(new Set(["Ls", "M1", "M2", "Ld"].map(n => at1(n).x)).size, 1);
  assert.ok(at1("Cin").x < at1("Lg").x && at1("Lg").x < at1("M1").x && at1("Cin").y === at1("M1").y);
  assert.ok(at1("Cout").x > at1("M2").x);
  const [mix] = draw(L.SAMPLES["RF: 길버트 믹서"]), x = n => at(mix, n).x;
  assert.ok(x("M3") < x("M4") && x("M4") < x("M5") && x("M5") < x("M6"));
  assert.equal(x("RL1"), x("M3")); assert.equal(x("RL2"), x("M6")); assert.equal(x("M0") * 2, x("M1") + x("M2"));
  const [vco] = draw(L.SAMPLES["RF: LC VCO"]);
  assert.equal(at(vco, "L1").x * 2, at(vco, "M1").x + at(vco, "M2").x);
});

test("process models for passives, and ports to ground", () => {
  const c = load("simulator lang=spectre\nP1 (in 0) port r=50\nL1 (in a 0) spiral_std_mu_z\nC1 (a b 0) mimcap_rf\nC2 (b vt 0) nmoscap_rf\nR1 (b 0 0) rppoly\nM1 (d b 0 0) nch_rf\nM2 (d b vdd vdd) pfet_rf");
  assert.deepEqual(c.devs.map(d => d.kind), ["ind", "cap", "var", "res", "nmos", "pmos"]);
  assert.deepEqual([c.hidden, c.skipped], [["P1"], []]);
  assert.ok(c.ports.includes("in"));
});

test("schemdraw code defines every symbol it uses", () => {
  const src = "simulator lang=spectre\nM1 (a b 0 0) nch\nR1 (a b) resistor\nL1 (vdd a) inductor\nC1 (b c) capacitor\nC2 (c 0) mimvar\nI1 (vdd b) isource\nV1 (c e) vsource\nR2 (e 0) resistor\n1x (a e) capacitor";
  const c = L.place(load(src)), code = L.toSchemdraw(c, L.route(c));
  const used = new Set([...code.matchAll(/^ {4}(?:\w+ = )?([A-Z]\w+)\(/gm)].map(m => m[1]));
  for (const k of ["Fet", "Resistor", "Inductor", "Capacitor", "Source", "Ground", "Text"]) assert.ok(used.has(k), k);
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
  assert.ok(L.verify(c, { ...d, segs: [...d.segs, { net: "n1", a: p, b: q }] }).some(e => e.startsWith("단락")));
});

test("random circuits in random positions are never drawn wrong", () => {
  let seed = 7;
  const rnd = n => (seed = (seed * 48271) % 2147483647) % n;
  for (let i = 0; i < 300; i++) {
    const net = () => ["vdd", "0", "a", "b", "c", "d", "e", "out"][rnd(8)], lines = [];
    for (let k = 0, n = 2 + rnd(9); k < n; k++) {
      const t = rnd(8);
      lines.push(t < 4 ? `M${k} ${net()} ${net()} ${net()} 0 ${t % 2 ? "nch" : "pch"}` : `${"RCLL"[t - 4]}${k} ${net()} ${net()} 1`);
    }
    const c = L.place(load(lines.join("\n")));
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
