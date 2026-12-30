"""Run with: python3 -m unittest (from this folder)."""
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

import simlauncher as s

SPECTRE, ADS, NGSPICE = list(s.SIMULATORS)


class Base(unittest.TestCase):
    def setUp(self):
        # Spaces, quotes and $ in paths must survive the trip through bash.
        self.dir = os.path.join(tempfile.mkdtemp(), "it's a $HOME dir")
        os.mkdir(self.dir)
        self.addCleanup(shutil.rmtree, os.path.dirname(self.dir))
        self.netlist = self.put("amp.scs", "// test\n")

    def put(self, name, text, mode=0o644):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def fake(self, name="fake", extra="", code=0):
        """A stand-in simulator that prints its arguments, one per line."""
        return self.put(name, "#!/bin/bash\n{}\nprintf 'ARG:%s\\n' \"$@\"\nexit {}\n".format(
            extra, code), 0o755)

    def run_script(self, sim, env=None, **values):
        text = s.build_script(sim, dict(s.defaults(sim), netlist=self.netlist, **values))
        path = os.path.join(self.dir, "run.sh")
        s.write_script(path, text)
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)
        r = subprocess.run(["bash", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding="utf-8", env=env)
        r.args_seen = [l[4:] for l in r.stdout.splitlines() if l.startswith("ARG:")]
        return r

    def command(self, sim, **values):
        return [a for _, args in s.build_args(
            sim, dict(s.defaults(sim), netlist=self.netlist, **values)) for a in args]


class TestCommand(Base):
    def test_spectre_defaults(self):
        self.assertEqual(self.command(SPECTRE),
                         [self.netlist, "-raw", "psf", "+log", "spectre.out"])

    def test_engine_and_accuracy(self):
        tail = lambda **v: self.command(SPECTRE, raw="", log="", **v)[1:]
        self.assertEqual(tail(errpreset="liberal"), ["+errpreset=liberal"])
        self.assertEqual(tail(engine="+aps"), ["+aps"])
        self.assertEqual(tail(engine="++aps", errpreset="moderate"), ["++aps=moderate"])
        # Spectre X ignores errpreset; the others ignore the X level.
        self.assertEqual(tail(engine="x", preset="ax", errpreset="liberal"), ["+preset=ax"])
        self.assertEqual(tail(engine="+aps", preset="cx", postl="off"), ["+aps"])

    def test_bad_input(self):
        for bad in (dict(threads="four"), dict(threads="0"), dict(extra='"open'),
                    dict(raw="a\nrm x"), dict(netlist="")):
            with self.assertRaises(s.InputError):
                s.build_args(SPECTRE, dict(s.defaults(SPECTRE), **dict(dict(netlist="a"), **bad)))

    def test_output_cannot_overwrite_netlist(self):
        for key in ("raw", "log"):
            for sim in s.SIMULATORS:
                with self.assertRaises(s.InputError):
                    self.command(sim, **{key: "amp.scs"})

    def test_every_choice_default_is_valid(self):
        for sim in s.SIMULATORS.values():
            for o in sim["options"]:
                if o.choices:
                    self.assertIn(o.default, [c[0] for c in o.choices])


class TestScript(Base):
    def test_arguments_reach_simulator_exactly(self):
        v = dict(raw="out $(touch pwned); `x`", include=["/a b", "/c'd"], threads="4",
                 extra="-x 'two words'", engine="x", postl="off", escchars=True)
        r = self.run_script(SPECTRE, executable=self.fake(), **v)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(r.args_seen, self.command(SPECTRE, **v))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "pwned")))

    def test_exit_status(self):
        self.assertEqual(self.run_script(SPECTRE, executable=self.fake(code=3)).returncode, 3)
        # Through tee as well.
        r = self.run_script(NGSPICE, executable=self.fake(code=4), log="run.log")
        self.assertEqual(r.returncode, 4)
        self.assertTrue(os.path.getsize(os.path.join(self.dir, "run.log")))

    def test_missing_program(self):
        r = self.run_script(SPECTRE, executable="no_such_simulator")
        self.assertEqual(r.returncode, 127)
        self.assertIn("Simulator not found", r.stdout)

    def test_bash_setup(self):
        setup = self.put("setup.sh", "export LIC=bash_ok\n")
        r = self.run_script(SPECTRE, setup=setup, executable=self.fake(extra="echo $LIC"))
        self.assertIn("bash_ok", r.stdout)

    @unittest.skipUnless(shutil.which("csh"), "csh not installed")
    def test_csh_setup(self):
        setup = self.put("lab.cshrc", "setenv LIC csh_ok\n")
        r = self.run_script(SPECTRE, setup=setup, executable=self.fake(extra="echo $LIC"))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("csh_ok", r.stdout)
        self.assertEqual(r.args_seen, self.command(SPECTRE))

    def test_ads_environment(self):
        root = os.path.join(self.dir, "ADS")
        self.fake("ADS/bin/hpeesofsim", extra='echo "LIB=$LD_LIBRARY_PATH"')
        r = self.run_script(ADS, hpeesof_dir=root, raw="out.ds")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(r.args_seen, ["-r", "out.ds", self.netlist])
        self.assertIn("LIB=" + root + "/lib/linux_x86_64:", r.stdout)

    @unittest.skipUnless(shutil.which("ngspice"), "ngspice not installed")
    def test_real_ngspice(self):
        self.netlist = self.put("rc.cir", "RC\nV1 in 0 1\nR1 in out 1k\nC1 out 0 1n\n"
                                          ".tran 10n 5u uic\n.end\n")
        r = self.run_script(NGSPICE, log="run.log")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(os.path.getsize(os.path.join(self.dir, "output.raw")))


class TestWebPage(Base):
    """index.html must produce the same scripts as simlauncher.py."""
    page = os.path.join(os.path.dirname(os.path.abspath(s.__file__)), "index.html")

    def js(self, cases):
        with open(self.page, encoding="utf-8") as f:
            table, logic = re.findall(r"<script>(.*?)</script>", f.read(), re.S)[:2]
        path = self.put("t.js", logic.replace('"use strict";', "") + table + """
            const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
            console.log(JSON.stringify(cases.map(([sim, v]) => {
              try { return [commandLine(sim, v), buildScript(sim, v)]; }
              catch (e) { if (!(e instanceof InputError)) throw e; return e.message; } })));""")
        r = subprocess.run(["node", path], input=json.dumps(cases), encoding="utf-8",
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_option_table_is_current(self):
        copy = shutil.copy(self.page, self.dir)
        self.assertFalse(s.update_html(copy), "run: python3 simlauncher.py --update-html")

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_same_scripts(self):
        cases = []
        for sim, info in s.SIMULATORS.items():
            base = dict(s.defaults(sim), netlist=self.netlist)
            cases.append((sim, base))
            for o in info["options"]:
                tries = {"choice": [c[0] for c in o.choices or []], "bool": [True, False],
                         "int": ["4", "0", "x", ""], "dirs": [["/a b", "/c'd"]],
                         "text": ["-x 'a b' \"c\\\"d\" e\\ f \"\" $1", '"open', "a\\"]}.get(
                             o.kind, ["/x/it's $HOME", "/x/a.cshrc", "/x/../y/./b", ""])
                for value in tries:
                    cases.append((sim, dict(base, **{o.key: value})))
        for engine in ("", "+aps", "++aps", "x"):
            for acc in ("", "liberal"):
                cases.append((SPECTRE, dict(s.defaults(SPECTRE), netlist="/n.scs", engine=engine,
                                            errpreset=acc, postl="off")))
        cases += [(sim, dict(s.defaults(sim), netlist=self.netlist, log="amp.scs"))
                  for sim in s.SIMULATORS]
        for (sim, v), got in zip(cases, self.js(cases)):
            try:
                want = [s.command_line(sim, v), s.build_script(sim, v)]
            except s.InputError as e:
                want = str(e)
            self.assertEqual(got, want, (sim, v))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_home_folder(self):
        v = dict(s.defaults(SPECTRE), netlist="~/my amp/amp.scs", raw="~/out", include=["~/m"],
                 executable=self.fake())
        path = self.put("run.sh", self.js([(SPECTRE, v)])[0][1])
        self.put("my amp/amp.scs", "//\n")
        out = subprocess.run(["bash", path], env=dict(os.environ, HOME=self.dir),
                             stdout=subprocess.PIPE, encoding="utf-8").stdout
        for arg in ("/my amp/amp.scs", "/out", "/m"):
            self.assertIn(self.dir + arg + "\n", out)
        self.assertNotIn("~", out)


if __name__ == "__main__":
    unittest.main()
