"""Run with: python3 -m unittest (from this folder)."""
import os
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


if __name__ == "__main__":
    unittest.main()
