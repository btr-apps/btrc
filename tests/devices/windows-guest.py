"""A throwaway copy of the Windows 11 guest on the Linux PC, for tests.
    python3 -B windows-guest.py start <folder> [<width>x<height>]    starts it and waits until its desktop is there; it runs until
                                                   `stop`. Its display has this size, or 1280x800. Windows can't change that later.
    python3 -B windows-guest.py stop <folder>      shuts it down and removes the folder
    <folder>/bin/wine <program> [arguments]        runs a program for Windows in it, as Wine would run it here
    bash <folder>/bin/windows-live.sh once <files> <seconds> <command>    runs PowerShell's command in a copy of these files,
                                                   which is what BTRC_WINDOWS_LIVE names for tests/test_dxil.py
Put <folder>/bin first on PATH and the tests that use Wine run on real Windows. The program gets the files that stand beside it
or in the current folder, and the ones that it leaves there come back. The original disk in ~/.cache/btrc/windows-vm is only
read: the guest writes to an overlay in <folder>. It has no network but the way in, and no sound comes out of it."""
import ctypes, io, json, os, re, shlex, shutil, socket, subprocess, sys, tarfile, tempfile, time, uuid
from pathlib import Path, PureWindowsPath

STORE, BASE = Path("/nix/store"), Path.home() / ".cache/btrc/windows-vm"
LIMIT = int(os.environ.get("BTRC_WINE_LIMIT", "1800"))  # how many seconds a program may take before `wine` ends it with an error
BIG = 64 << 20  # a larger file beside a program isn't sent unless the program is it


def ssh_words(home: Path) -> list[str]:
    port = json.loads((home / "guest.json").read_text())["port"]
    return ["-F", "/dev/null", "-i", str(home / "ssh-key"), "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new", "-o", "ConnectTimeout=5", "-o", f"UserKnownHostsFile={home / 'hosts'}", "-o", "LogLevel=ERROR",
            "-o", "ControlMaster=auto", "-o", f"ControlPath={home / 'way'}", "-o", "ControlPersist=60", "-p", str(port), "btrc@127.0.0.1"]


def end_with_us() -> None:
    """Has Linux end this child when the script ends, however that happens: a client that outlives a stopped run keeps a session."""
    ctypes.CDLL(None).prctl(1, 9, 0, 0, 0)  # PR_SET_PDEATHSIG, SIGKILL


def ssh(home: Path, line: str, wait: float = 60, **more) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", *ssh_words(home), line], capture_output=True, timeout=wait, preexec_fn=end_with_us, **more)


def start(home: Path, size: str = "1280x800") -> int:
    width, height = map(int, size.split("x"))
    def newest(pattern: str) -> Path:
        return sorted(STORE.glob(pattern))[-1]

    qemu, tpm = newest("*-qemu-host-cpu-only-10.2.4/bin/qemu-system-x86_64"), newest("*-swtpm-0*/bin/swtpm")
    home.mkdir(parents=True)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    for name in ("firmware-variables.fd", "ssh-key"):
        shutil.copy2(BASE / name, home / name)
    shutil.copytree(BASE / "tpm", home / "tpm")
    subprocess.run([qemu.with_name("qemu-img"), "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", BASE / "disk.qcow2", home / "disk.qcow2"], check=True)
    log = (home / "log").open("w")
    security = subprocess.Popen([tpm, "socket", "--tpm2", "--terminate", "--tpmstate", f"dir={home / 'tpm'}", "--ctrl", f"type=unixio,path={home / 'tpm.sock'}"],
                                stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    while not (home / "tpm.sock").exists():
        time.sleep(0.1)
    machine = subprocess.Popen([
        qemu, "-name", "btrc-next-windows", "-machine", "q35,accel=kvm,smm=on", "-global", "driver=cfi.pflash01,property=secure,value=on",
        "-cpu", "host,hv_relaxed,hv_vapic,hv_spinlocks=0x1fff,hv_time", "-smp", "8", "-m", "12288M", "-rtc", "base=utc",
        "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={newest('*-OVMF-*-fd/FV/OVMF_CODE.ms.fd')}",
        "-drive", f"if=pflash,format=raw,unit=1,file={home / 'firmware-variables.fd'}",
        "-chardev", f"socket,id=tpm,path={home / 'tpm.sock'}", "-tpmdev", "emulator,id=tpm0,chardev=tpm", "-device", "tpm-tis,tpmdev=tpm0",
        "-drive", f"if=none,id=system,format=qcow2,discard=unmap,cache=unsafe,file={home / 'disk.qcow2'}", "-device", "ide-hd,drive=system,bus=ide.0,bootindex=1",
        "-netdev", f"user,id=network,restrict=on,hostfwd=tcp:127.0.0.1:{port}-:22", "-device", "e1000e,netdev=network", "-device", "qemu-xhci",
        "-device", "usb-tablet", "-audiodev", "none,id=quiet", "-device", "ich9-intel-hda", "-device", "hda-duplex,audiodev=quiet",
        "-vga", "none", "-device", f"VGA,xres={width},yres={height}", "-display", "none", "-monitor", f"unix:{home / 'monitor.sock'},server=on,wait=off"],
        stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    (home / "guest.json").write_text(json.dumps({"port": port, "machine": machine.pid, "tpm": security.pid}))
    (home / "bin").mkdir()
    for name, does in (("wine", f'exec {sys.executable} -B {shlex.quote(str(Path(__file__).resolve()))} run {shlex.quote(str(home))} "$@"'), ("wineserver", "exit 0"),
                       ("windows-live.sh", f'exec {sys.executable} -B {shlex.quote(str(Path(__file__).resolve()))} once {shlex.quote(str(home))} "$@"')):
        (home / "bin" / name).write_text(f"#!/bin/sh\n{does}\n")
        (home / "bin" / name).chmod(0o755)
    here = Path(__file__).resolve().parent
    subprocess.run([here / "cc-windows", here / "windows-console.c", "-o", home / "console.exe"], check=True)
    began = time.monotonic()
    while time.monotonic() - began < 300 and machine.poll() is None:
        try:
            if b"yes" in ssh(home, "if ((Test-Path C:\\btrc\\ready) -and (Get-Process explorer -ErrorAction SilentlyContinue)) { 'yes' }", 20).stdout:
                # Only a scheduled task gets to the desktop of the user who is logged on. This one stays and starts what `run` asks for.
                (home / "serve.ps1").write_text(SERVE)
                subprocess.run(["ssh", *ssh_words(home), "New-Item -ItemType Directory -Force C:\\n, C:\\btrc\\job | Out-Null; $input | Set-Content C:\\btrc\\job\\command.ps1; schtasks /run /tn btrc-job"],
                               input=SERVE.encode(), check=True, timeout=60, capture_output=True)
                while b"True" not in ssh(home, "Test-Path C:\\n\\serving").stdout:
                    time.sleep(1)
                print(f"the guest is up after {time.monotonic() - began:.0f} s: Windows {ssh(home, '[Environment]::OSVersion.Version.ToString()').stdout.decode().strip()}")
                return 0
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    stop(home)
    print("the guest didn't start")
    return 2


def copy(home: Path, source: str, target: str) -> None:
    """Copies one file; the side in the guest begins with `guest:`. A session that Windows leaves hanging is tried again."""
    words = [w.replace("guest:", "btrc@127.0.0.1:", 1) for w in (source, target)]
    options = ssh_words(home)[:-1]
    options[options.index("-p")] = "-P"
    for left in (2, 1, 0):
        try:
            subprocess.run(["scp", "-q", *options, *words], check=True, timeout=120, stdin=subprocess.DEVNULL, capture_output=True, preexec_fn=end_with_us)
            return
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            if not left:
                raise


# Each program is a folder in C:\n with the files `line` (a command line for cmd) and `go`. It gets `out`, `err` and then `exit`.
SERVE = r"""
Set-Content C:\n\serving 1
while ($true) {
    foreach ($go in Get-ChildItem C:\n\*\go -ErrorAction SilentlyContinue) {
        $at = $go.DirectoryName
        Remove-Item $go
        $start = New-Object System.Diagnostics.ProcessStartInfo 'cmd.exe', "/d /s /c `"$at\line.cmd`""
        $start.WorkingDirectory = "$at\work"
        $start.UseShellExecute = $false
        [System.Diagnostics.Process]::Start($start) | Out-Null
    }
    Start-Sleep -Milliseconds 50
}
"""


def run(home: Path, words: list[str]) -> int:
    """Runs what Wine would run: a program of ours, or `cmd` with its words. Its output and exit status are this one's."""
    here, name, program = Path.cwd(), uuid.uuid4().hex[:12], Path(words[0])
    ours = program.suffix.lower() == ".exe" and program.is_file()
    at = PureWindowsPath("C:/n") / name
    beside = program.resolve().parent if ours else here
    sent, box = {}, io.BytesIO()
    with tarfile.open(fileobj=box, mode="w") as pack:
        work = tarfile.TarInfo(f"{name}/work")  # also for a command that has no files beside it
        work.type, work.mode = tarfile.DIRTYPE, 0o755
        pack.addfile(work)
        for each in sorted(beside.rglob("*")) if beside not in (Path.home(), Path("/")) and beside.stat().st_uid == os.getuid() else []:
            inside = each.relative_to(beside)
            if each.is_file() and not each.is_symlink() and len(inside.parts) < 4 and (each.stat().st_size < BIG) and not {"store", "zig", "wine"} & set(inside.parts):
                pack.add(each, f"{name}/work/{inside}")
                sent[str(inside)] = (each.stat().st_mtime_ns, each.stat().st_size)
        does = subprocess.list2cmdline([str(at / "work" / program.name), *words[1:]]) if ours else " ".join(words)
        extra = [("line.txt", does.encode())] if sys.stdout.isatty() else []
        if extra:  # whoever has a terminal here gets a console there
            pack.add(home / "console.exe", f"{name}/console.exe")
            does = f'"{at}\\console.exe" "{at}\\line.txt"'
        elif ours:  # cmd reads an escaped quote as text, and passes it on
            does = re.sub(r'([()!^"<>&|])', r"^\1", does).replace("%", "%%")
        else:  # what redirects an output by itself does so inside the parentheses, and the rest comes out here
            does = f"({does})".replace("%", "%%")
        line = (f'@chcp 65001 > nul\r\n@{does} > "{at}\\out" 2> "{at}\\err"\r\n@(echo %errorlevel%)> "{at}\\exit.new"\r\n'
                f'@move /y "{at}\\exit.new" "{at}\\exit" > nul\r\n')
        for file, text in (*extra, ("line.cmd", line.encode())):
            info = tarfile.TarInfo(f"{name}/{file}")
            info.size = len(text)
            pack.addfile(info, io.BytesIO(text))
    with tempfile.TemporaryDirectory(prefix="win-") as td:
        (Path(td) / "sent").write_bytes(box.getvalue())
        copy(home, f"{td}/sent", f"guest:C:/n/{name}.tar")
        if b"True" not in ssh(home, f"tar -xf C:\\n\\{name}.tar -C C:\\n; if (Test-Path {at}\\line.cmd) {{ Set-Content {at}\\go 1 }}; Test-Path {at}\\work", 120).stdout:
            print("the files couldn't be unpacked in the guest", file=sys.stderr)
            return 1
        shell = f"Get-CimInstance Win32_Process -Filter \"Name='cmd.exe'\" | Where-Object CommandLine -like '*{name}\\line.cmd*'"
        until, status, gone = time.monotonic() + LIMIT, b"", 0  # how often in a row nobody ran the command or was about to
        while b"True" not in status:
            status = ssh(home, f"$n = 0; while (-not (Test-Path {at}\\exit) -and $n++ -lt 600) {{ Start-Sleep -Milliseconds 50 }}; "
                               f"$runs = @({shell}).Count + [int](Test-Path {at}\\go); \"$(Test-Path {at}\\exit) runs $runs\"", 90).stdout
            gone = gone + 1 if b"runs 0" in status else 0
            wrong = (f"the program wasn't done after {LIMIT} seconds (BTRC_WINE_LIMIT)" if time.monotonic() > until else
                     "the command ended its shell, so nobody knows its status" if gone > 1 else "")
            if wrong and b"True" not in status:
                ssh(home, f"{shell} | ForEach-Object {{ taskkill /F /T /PID $_.ProcessId }}; Remove-Item -Recurse -Force {at}, {at}.tar -ErrorAction SilentlyContinue; exit 0")
                print(f"wine: {wrong}", file=sys.stderr)
                return 124
        ssh(home, f"tar -cf C:\\n\\{name}.back -C {at} .; exit 0", 120)
        copy(home, f"guest:C:/n/{name}.back", f"{td}/back")
        came = (Path(td) / "back").read_bytes()
    files = {}
    with tarfile.open(fileobj=io.BytesIO(came)) as pack:
        for each in pack:
            if each.isfile():
                files[each.name.removeprefix("./")] = pack.extractfile(each).read()
    for path, data in files.items():
        inside = path.removeprefix("work/")
        if path.startswith("work/") and (inside not in sent or (beside / inside).read_bytes() != data):
            (beside / inside).parent.mkdir(parents=True, exist_ok=True)
            (beside / inside).write_bytes(data)
    ssh(home, f"Remove-Item -Recurse -Force {at}, {at}.tar, {at}.back -ErrorAction SilentlyContinue; exit 0")
    sys.stdout.buffer.write(files.get("out", b""))
    sys.stderr.buffer.write(files.get("err", b""))
    return int(files["exit"].strip() or b"0") & 0xFF


def once(home: Path, folder: Path, seconds: int, command: str) -> int:
    """Runs a command of PowerShell in a copy of the folder, without a desktop. What it prints is this one's output."""
    at, box = f"C:\\n\\{uuid.uuid4().hex[:12]}", io.BytesIO()
    with tarfile.open(fileobj=box, mode="w") as pack:
        pack.add(folder, ".")
        text = f"Set-Location {at}\n{command}\nexit $LASTEXITCODE\n".encode()
        info = tarfile.TarInfo("command.ps1")
        info.size = len(text)
        pack.addfile(info, io.BytesIO(text))
    subprocess.run(["ssh", *ssh_words(home), f"mkdir {at} | Out-Null; cmd /c tar -xf - -C {at}"], input=box.getvalue(), check=True, timeout=300, stdout=subprocess.DEVNULL, preexec_fn=end_with_us)
    ran = subprocess.run(["ssh", *ssh_words(home), f"powershell -NoProfile -ExecutionPolicy Bypass -File {at}\\command.ps1; exit $LASTEXITCODE"], timeout=seconds, stdin=subprocess.DEVNULL, preexec_fn=end_with_us)
    ssh(home, f"Remove-Item -Recurse -Force {at} -ErrorAction SilentlyContinue; exit 0")
    return ran.returncode


def stop(home: Path) -> int:
    told = json.loads((home / "guest.json").read_text())
    try:
        ssh(home, "shutdown /s /f /t 0", 20)
    except subprocess.TimeoutExpired:
        pass
    for _ in range(90):
        if not Path(f"/proc/{told['machine']}").exists():
            break
        time.sleep(1)
    for pid in (told["machine"], told["tpm"]):
        at = Path(f"/proc/{pid}/cmdline")
        if at.exists() and str(home).encode() in at.read_bytes():
            os.kill(pid, 15)
    time.sleep(1)
    if home.is_dir() and (home / "guest.json").is_file():
        shutil.rmtree(home)
    print("the guest is shut down")
    return 0


does, at = sys.argv[1], Path(sys.argv[2]).resolve()
sys.exit({"start": lambda home: start(home, *sys.argv[3:]), "stop": stop, "run": lambda home: run(home, sys.argv[3:]),
          "once": lambda home: once(home, Path(sys.argv[4]), int(sys.argv[5]), sys.argv[6])}[does](at))
