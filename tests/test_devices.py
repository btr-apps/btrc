"""Each device of tests/devices runs one small program: with arguments and a file, and it gives back an exit status, the
output and a file.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_devices
"""

import contextlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from btrc.build import packed
from btrc.store import Store, write
from patience import connection_of
from tests.devices import DEVICES, Missing, available, device, end_all_of, run_on, suite, windows
from tests.devices.android import PHONES, Emulator

HERE = Path(__file__).parent / "devices"
PROGRAM, RANDOM, BROUGHT = HERE / "program", HERE / "random", HERE / "brought"


# Each prints the number of a process that it started, or that this one started, and waits.
CHILD = """import subprocess, time
from tests.devices import suite
suite.end_with_runner()
print(subprocess.Popen(["sleep", "90"]).pid, flush=True)
time.sleep(90)
"""
# A test that waits for a program as long as that runs, and then for ever, or with an argument for one that does nothing.
WAITS = """import pathlib, subprocess, sys, threading
from tests.devices import suite
suite.WAITING, suite.SILENT, suite.LOOK = 2, 6, 0.2
suite.Lines.started = pathlib.Path("/none/started")
threading.Thread(target=suite.end_when_waiting, daemon=True).start()
subprocess.Popen(["sleep", "4"]).wait()
print("its program has ended", flush=True)
threading.Event().wait() if len(sys.argv) < 2 else subprocess.Popen(["sleep", "20"], stdout=-3, stderr=-3).wait()
"""
RUNNER = f"import sys, time; from tests.devices import suite; suite.child([sys.executable, '-c', {CHILD!r}]); time.sleep(90)"
SCRATCH = """import subprocess, sys, time
from tests.devices import suite
with suite.scratch() as folder:
    with folder() as own:
        own.joinpath("big").write_text("text")
        suite.RUNNING.add(suite.child([sys.executable, "-c", "import time; time.sleep(90)", own]).pid)
        print(own, flush=True)
        time.sleep(90)
"""
STORE = """import os, time, shared_store
from concurrent.futures import ProcessPoolExecutor
if __name__ == "__main__":
    print(ProcessPoolExecutor(2, initializer=shared_store.leave_with_parent).submit(os.getpid).result(), flush=True)
    time.sleep(90)
"""


# A program that the device doesn't get to run, one that takes too long, and one that waits longer than its limit for its place there.
UNSETTLED = """import subprocess, sys, unittest
from pathlib import Path
from unittest import mock
from tests.devices import suite
class Kinds(unittest.TestCase):
    def start(self, code, limit):
        suite.Lines.started.write_bytes(suite.Lines.started.read_bytes() + b".")
        subprocess.run([sys.executable, "-c", code], check=True, timeout=limit)
    def test_no_place(self):
        self.start(f"open('{suite.Lines.started}.unsettled', 'w').write('no place'); raise SystemExit({suite.UNSETTLED})", 5)
    def test_too_long(self):
        self.start("import time; time.sleep(60)", 5)
    def test_waits(self):
        self.start("import os, time; from tests.devices import preparing\\nwith preparing(): time.sleep(8)", 5)
suite.PATIENCE = 5
suite.be_patient(["tests.test_devices"])
suite.Lines.started = Path(sys.argv[1])
unittest.main(argv=["kinds"], testRunner=unittest.TextTestRunner(resultclass=suite.Lines))
"""


# A round of four classes: one that ends before its second test, one that has moved, one with nothing for the phone, and one that waits.
ROUND = """import json, sys
from unittest import mock
from tests.devices import suite
ALL = {f"tests.test_a.{kind}": {f"tests.test_a.{kind}.test_{each}" for each in (1, 2)} for kind in ("Ends", "Moved", "Nothing", "Waits")}
SAYS = {"store": "", "tests.test_a.Ends": "print('RESULT', json.dumps(['passed', 'tests.test_a.Ends.test_1', '']))",
    "tests.test_a.Waits": sys.argv[1]}
child = suite.child
suite.child = lambda command, *words, **options: child([sys.executable, "-c", "import json, time; " + SAYS["store" if command[4] == "store" else command[-1]]], *words, **options)
suite.device = lambda name: mock.Mock(missing=lambda: "")
suite.started = suite.kept = lambda here: None
suite.lacking = lambda: ""
suite.classes = lambda names: ALL
suite.packages = lambda: {"A": [each.removeprefix("tests.") for each in sorted(ALL["tests.test_a.Moved"])]}
(suite.HOME / "logs/phone").mkdir(parents=True, exist_ok=True)
(suite.HOME / "logs/phone/here.json").write_text(json.dumps({"tests.test_a.Nothing": suite.digest("tests.test_a.Nothing")}))
raise SystemExit(suite.main(["phone", "1"]))
"""


class TestDevices(unittest.TestCase):
    def test_a_round_names_every_test(self):
        with tempfile.TemporaryDirectory() as home:
            begin = lambda waits: subprocess.Popen([sys.executable, "-c", ROUND, waits], stdout=subprocess.PIPE, stderr=subprocess.PIPE,  # noqa: E731
                                                   text=True, env={**os.environ, "BTRC_DEVICES_HOME": home, "TMPDIR": home})
            rows = lambda text: {test.removeprefix("tests.test_a."): (how, why) for how, test, why in (  # noqa: E731
                line.split("\t") for line in text.splitlines() if "\t" in line)}
            wanted = {f"{kind}.test_{each}": line for kind, line in (("Moved", ("skipped", suite.MOVED)), ("Nothing", ("here", suite.AS_BEFORE)))
                      for each in (1, 2)} | {"Ends.test_1": ("passed", ""), "Ends.test_2": ("not run", "its class ended before it")}
            table = Path(home, "logs/phone/round.tsv")
            with begin("print('RESULT', json.dumps(['skipped', 'setUpClass (tests.test_a.Waits)', 'no screen']))") as whole:
                said, errors = whole.communicate(timeout=60)
                self.assertEqual(rows(said), wanted | {"setUpClass (tests.test_a.Waits)": ("skipped", "no screen")} | {
                    f"Waits.test_{each}": ("skipped", "setUpClass (tests.test_a.Waits) skipped: no screen") for each in (1, 2)}, errors)
                self.assertEqual((whole.returncode, rows(table.read_text())), (1, rows(said)))
                self.assertIn("1 passed, 2 here, 0 FAILED, 0 can't, 5 skipped, 0 unsettled, 1 not run", said)
            with begin("time.sleep(90)") as stopped:
                while "Ends.test_1" not in stopped.stdout.readline():
                    self.assertIsNone(stopped.poll())
                stopped.terminate()
                stopped.communicate(timeout=60)
            self.assertEqual(rows(table.read_text()), wanted | {f"Waits.test_{each}": ("not run", "the round was stopped before it") for each in (1, 2)})

    def test_what_a_device_had_no_time_for_is_unsettled(self):
        with tempfile.TemporaryDirectory() as folder:
            (started := Path(folder, "started")).touch()
            said = subprocess.run([sys.executable, "-c", UNSETTLED, started], capture_output=True, text=True,
                                  env={**os.environ, "BTRC_DEVICES_STARTED": str(started)})
            found = {test.rpartition(".")[2]: (how, why) for how, test, why in (
                json.loads(line[7:]) for line in said.stdout.splitlines() if line.startswith("RESULT "))}
            self.assertEqual({test: how for test, (how, _) in found.items()}, {
                "test_no_place": "unsettled", "test_too_long": "unsettled", "test_waits": "passed"}, said.stderr)
            self.assertEqual(found["test_no_place"][1], "no place")

    def test_a_device_that_goes_away_settles_nothing(self):
        lost, silent = ConnectionResetError("the way is gone"), RuntimeError("no answer for 10 minutes")
        for ends, there, wanted in ((0, False, 0), (3, True, 3), (3, False, suite.UNSETTLED), (3, silent, suite.UNSETTLED),
                                    (lost, True, lost), (lost, False, suite.UNSETTLED), (suite.Unsettled("no place"), True, suite.UNSETTLED)):
            with (self.subTest(ends=ends, there=there), tempfile.TemporaryDirectory() as folder,
                  mock.patch.dict(os.environ, {"BTRC_DEVICES_STARTED": f"{folder}/started"}), mock.patch.object(suite, "device") as known,
                  contextlib.redirect_stderr(io.StringIO())):
                known().shares_files, known().run.side_effect, known().running.side_effect = True, [ends], [there]
                try:
                    found = suite.program("phone", "Program", [])
                except ConnectionResetError as error:
                    found = error
                self.assertEqual(found, wanted)
                said = Path(folder, "started.unsettled")
                self.assertEqual(said.exists() and said.read_text(), wanted == suite.UNSETTLED and (
                    "no place" if there is True else "phone went away while it ran this program"))

    def test_a_wait_for_nothing_ends(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            failing = subprocess.Popen([sys.executable, "-c", "raise SystemExit('no port')"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            with self.assertRaisesRegex(AssertionError, "It ended with 1 and said '' and 'no port"):
                connection_of(failing, listener, 60)
        for more in ([], ["on a program that does nothing"]):
            waits = subprocess.run([sys.executable, "-c", WAITS, *more], capture_output=True, text=True, timeout=50)
            self.assertEqual((waits.returncode, waits.stdout), (suite.WAITED, "its program has ended\n"))
            self.assertIn("in <module>", waits.stderr)

    def test_a_tool_in_the_store_is_there_whole_or_not_at_all(self):
        with tempfile.TemporaryDirectory() as folder:
            store, tools, there = Store(Path(folder)), Path(folder, "tools"), []
            for name in ("ours", "used", "old"):
                for part in ("Tool/Main.btrc", "Tool/build/Tool"):
                    (file := tools / name / part).parent.mkdir(parents=True, exist_ok=True)
                    file.write_text(name)
                    os.utime(file, (0, 0))
                os.utime(tools / name, None if name == "used" else (0, 0))  # as `tool` does when something needs it
            ours = {file for file in (tools / "ours").rglob("*") if file.is_file()}
            write(store.root / "swept", packed(1))
            delete = Path.unlink

            def look(file, *words, **options):
                there.append({each.name for each in tools.glob("[!.]*")})
                delete(file, *words, **options)
            with mock.patch.object(Path, "unlink", look):
                suite.clear(store, ours)
                self.assertEqual(there, [], "there was room for all")
                with mock.patch.object(suite, "ROOM", 0):
                    suite.clear(store, ours)
            self.assertEqual(there, [{"ours", "used"}] * 2)
            self.assertEqual({name: sum(file.is_file() for file in (tools / name).rglob("*")) for name in os.listdir(tools)}, {"ours": 2, "used": 2})

    def test_the_last_program_that_uses_a_port_closes_its_way(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(windows, "ssh") as ssh:
            asked = lambda: [each.args[2] for each in ssh.call_args_list if "-R" in each.args]  # noqa: E731
            here = windows.DEVICE("windows")
            here.home = Path(folder)
            server, client = (here.reaching({("tcp", 7), ("udp", 8)}) for _ in range(2))
            with client:
                with server:
                    self.assertEqual(asked(), ["forward"])
                self.assertEqual(asked(), ["forward"], "the client still needs it")
            self.assertEqual(asked(), ["forward", "cancel"])
            with here.reaching({("tcp", 7)}):
                self.assertEqual(asked(), ["forward", "cancel", "forward"])

    def test_what_runs_from_a_folder_ends_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as room, contextlib.ExitStack() as opened:
            (folder := Path(room, "1")).mkdir()
            inside, beside, about = (opened.enter_context(subprocess.Popen(["sh", "-c", "sleep 90; :", str(word)]))
                                     for word in (folder / "x", f"{folder}1/x", folder))
            opened.callback(lambda: [each.kill() for each in (inside, beside, about)])
            end_all_of(folder)
            self.assertEqual((inside.wait(30), beside.poll(), about.poll()), (-signal.SIGKILL, None, None))
        for each in ("", "/", "/tmp", "x/y/z", Path.home(), Path.home().parent):
            with self.subTest(each), self.assertRaises(ValueError):
                end_all_of(each)

    def test_a_runner_that_is_killed_leaves_nothing_behind(self):
        for name, script in (("a class of tests", RUNNER), ("a worker that fills the store", STORE)):
            with self.subTest(name), subprocess.Popen(
                    [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as runner:
                number = runner.stdout.readline().strip()
                self.assertTrue(number)
                runner.kill()
                end = time.monotonic() + 30
                while subprocess.run(["ps", "-p", number, "-o", "stat="], capture_output=True, text=True).stdout.strip(" \nZ"):
                    self.assertLess(time.monotonic(), end, f"{name} still runs")
                    time.sleep(0.05)

    def test_a_runner_leaves_a_folder_whose_name_another_one_has_now(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(suite, "HOME", Path(home)), mock.patch.object(tempfile, "tempdir", home):
            with suite.scratch() as folder:
                with folder() as own:
                    self.assertTrue(own.is_dir())
                self.assertFalse(own.exists())
                own.mkdir()
            self.assertTrue(own.exists())

    def test_a_runner_that_is_stopped_leaves_no_files(self):
        with tempfile.TemporaryDirectory() as home:
            def begin():
                started = subprocess.Popen([sys.executable, "-c", SCRATCH], stdout=subprocess.PIPE, text=True, env={
                    **os.environ, "BTRC_DEVICES_HOME": home, "TMPDIR": home})
                return started, Path(started.stdout.readline().strip())
            first, left = begin()
            with first:
                first.terminate()
                self.assertEqual(first.wait(60), 128 + signal.SIGTERM)
            self.assertFalse(left.exists())
            killed, left = begin()
            with killed:
                killed.kill()
            (old := left / "old").touch()
            last, own = begin()  # which can have the same name
            with last:
                last.terminate()
            self.assertFalse(old.exists())
            self.assertEqual((own.exists(), list(Path(home, "folders").iterdir())), (False, []))

    def test_a_program_on_each_device(self):
        with tempfile.TemporaryDirectory(prefix="btrc-devices-") as folder:
            given = Path(folder, "given.txt")
            given.write_text("ä file")
            for name in DEVICES:
                with self.subTest(name):
                    here = device(name)
                    if why := here.missing():
                        self.skipTest(f"no {name} here: {why}")
                    said = run_on(name, PROGRAM, ["ä", "two words"])
                    self.assertEqual((said.exit, sorted(said.output.splitlines())), (7, ["an error line", "argument two words", "argument ä"]))
                    said = run_on(name, PROGRAM, [given.name], files=[given])
                    self.assertEqual(sorted(said.output.splitlines()), ["an error line", "argument given.txt", "given ä file"])
                    self.assertEqual((said.exit, said.files), (7, {"left.txt": "ä file and left".encode()}))

    def test_random_numbers_of_each_system(self):
        for name in DEVICES:
            with self.subTest(name):
                if why := device(name).missing():
                    self.skipTest(f"no {name} here: {why}")
                draws = [draw for _ in range(2) for draw in run_on(name, RANDOM).output.split()]
                self.assertEqual([len(draw) for draw in draws], [64] * 8)
                self.assertEqual(len(set(draws)), 8, draws)
                self.assertTrue(all(len(set(bytes.fromhex(draw))) > 16 for draw in draws), draws)

    def test_an_app_has_the_files_that_it_brings(self):
        for name in DEVICES:
            with self.subTest(name):
                if why := device(name).missing():
                    self.skipTest(f"no {name} here: {why}")
                if device(name).target == "android":
                    self.skipTest("this app has no window, and tests/test_ui_android.py reads the files of one that has")
                if name == "chrome-one-thread":
                    self.skipTest("App.file doesn't open files there yet")
                self.assertEqual(run_on(name, BROUGHT).output.splitlines(), ["one file", "a file in a folder", "loaded: one file"])

    def test_a_device_that_is_missing_is_an_error(self):
        for name in DEVICES:
            if not available(name):
                with self.assertRaisesRegex(Missing, f"no {name} here: ."):
                    run_on(name, PROGRAM)

    @unittest.skipUnless(Path("/proc").exists(), "the only device of a Mac is the simulator, whose programs are processes of the Mac")
    def test_a_process_number_of_a_device_ends_nothing_here(self):
        with mock.patch.multiple(os, kill=os.kill, killpg=os.killpg), subprocess.Popen(["sleep", "60"], start_new_session=True) as own:
            # One that has lost its parent.
            other = subprocess.run(["sh", "-c", "sleep 60 > /dev/null 2>&1 & echo $!"], capture_output=True, text=True, check=True).stdout
            suite.spare_others("toaster")
            for number in (int(other), os.getppid(), 1, 0, -1, -own.pid):
                with self.subTest(number), self.assertRaisesRegex(RuntimeError, f"didn't start process {number}: is it a number from toaster"):
                    os.kill(number, signal.SIGKILL if number == int(other) else 0)
            self.assertTrue(Path("/proc", other.strip()).exists())
            os.killpg(own.pid, signal.SIGKILL)
            self.assertEqual(own.wait(60), -signal.SIGKILL)
        os.kill(int(other), signal.SIGKILL)

    def test_only_what_an_app_asks_for_can_be_refused(self):
        for name, package, word, has in (("android", "ui_ios", "camera", "nothing, and the device can refuse microphone, camera, photos"),
                                         ("iphone", "audio_session", "camera", "microphone, and the device can refuse microphone, photos, location$"),
                                         ("linux-arm64", "audio_session", "microphone", "microphone, and the device can refuse nothing")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, rf"no to '{word}' on {name}: \[app.asks\] has {has}"):
                run_on(name, Path(__file__).parent / package, refuses=[word])

    @unittest.skipUnless(sys.platform == "linux", "the emulator runs on Linux")
    def test_a_phone_that_starts_a_program_in_its_own_place_is_still_there(self):
        # In that moment Linux says that the process has no words at all.
        with tempfile.TemporaryDirectory() as raw:
            kept, script, words = Path(raw) / "pid", Path(raw) / "steps.sh", ["-avd", "android", str(PHONES["android"][1])]
            script.write_text('n=$1; shift; if [ $n -gt 0 ]; then exec /bin/sh "$0" $((n - 1)) "$@"; fi; : > "$0.done"; read end')
            with subprocess.Popen(["/bin/sh", script, "1000", *words], stdin=subprocess.PIPE) as started:
                kept.write_text(str(started.pid))
                phone, looks = Emulator("android"), 0
                while not script.with_suffix(".sh.done").exists():
                    self.assertTrue(phone.booting(kept), f"gone at look {looks}")
                    looks += 1
                self.assertGreater(looks, 100)
            self.assertFalse(phone.booting(kept))

    def test_a_device_that_nobody_knows(self):
        with self.assertRaisesRegex(ValueError, "there's no device 'toaster'"):
            run_on("toaster", PROGRAM)


if __name__ == "__main__":
    unittest.main()
