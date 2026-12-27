"""`NowPlaying`: what the system shows of a player, and what its keys do.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_now_playing.py
"""

from __future__ import annotations

import base64
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from btrc.build import build

from tests import native_sdks, real_headers, web_chrome
from tests.test_audio_graph import ROOT, manifest
from tests.test_system_dbus import private_bus
from tests.test_web_page import PageTest

STORE = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(STORE.cleanup)


def png(width: int, height: int) -> bytes:
    """A red picture."""
    def part(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) + part(
        b"IDAT", zlib.compress((b"\0" + b"\xff\0\0" * width) * height)) + part(b"IEND", b"")


APP = """import Library.Audio.NowPlaying.{NowPlaying, NowPlayingSystem, Track};
import Library.Audio.Playback;
import Library.Commands.{Command, Commands};
import Library.Core.Concurrency.MainQueue;
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;

/// Plays without a sound: its place only changes when somebody goes somewhere.
class Silent implements IPlayback {
	private const State<bool> plays = State(false);
	private const State<i64> went = State(0);
	private const f64 length;
	f64 place = 0.0;

	Silent(f64 length) { self.length = length; }

	public bool isPlaying { get => self.plays.value; }
	public IValue<f64> seconds { get => SilentPlace(self); }
	public f64 duration { get => self.length; }
	public i64 jumps { get => self.went.value; }
	public void play() { self.plays.value = true; }
	public void pause() { self.plays.value = false; }
	void goTo(f64 seconds) {
		self.place = seconds;
		self.went.value = self.went.peek() + 1;
	}
}

class SilentPlace implements IValue<f64> {
	private const Silent owner;

	SilentPlace(Silent owner) { self.owner = owner; }

	public f64 value { get => self.owner.place; set { self.owner.goTo(value); } }
	public f64 peek() { return self.owner.place; }
}

/// Lets the main thread take what waits, until `isSo`.
void until(string what, Function<bool()> isSo) {
	i64 end = Clock.monotonicNanos() + 30000000000;
	while (!isSo()) {
		if (Clock.monotonicNanos() > end) { throw StateError(f"it never came: {what}"); }
		MainThread.waitForValues(2000000);
	}
}

/// An album with a command for the next song and one for the song before.
class Album {
	const Commands commands = Commands();
	const Vector<string> titles;
	const State<i64> number = State(0);
	const State<bool> isOpen = State(true);
	const Silent player = Silent(562.0);
	Command? next = null;
	Command? previous = null;

	Album(Vector<string> titles) {
		self.titles = titles;
		self.next = self.commands.action("song.next", "Next Song", () => { @weak(self)?.go(1); }, isEnabled = () => @weak(self)?.has(1) == true);
		self.previous = self.commands.action("song.previous", "Previous Song", () => { @weak(self)?.go(-1); }, isEnabled = () => @weak(self)?.has(-1) == true);
	}

	bool has(i64 step) {
		i64 wanted = self.number.value + step;
		return wanted >= 0 && wanted < self.titles.length;
	}

	void go(i64 step) {
		self.number.value += step;
		self.player.goTo(0.0);
	}

	Track? track() {
		return self.isOpen.value ? Track(self.player, self.titles[self.number.value], artist = "Miles Davis", album = "Kind of Blue") : null;
	}
}
"""


class NowPlayingTests(unittest.TestCase):
    def run_app(self, code: str, env: dict[str, str] | None = None) -> list[str]:
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw)
            (package / "btrc.toml").write_text(manifest(
                "App", "Library.Core", "Library.Audio", "Library.Audio.NowPlaying", "Library.Commands", "Library.System", "Library.System.DBus"))
            uses, own = [line for line in code.splitlines() if line.startswith("import ")], [line for line in code.splitlines() if not line.startswith("import ")]
            (package / "Main.btrc").write_text("\n".join([*uses, APP, *own]))
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            done = subprocess.run([built.executable], check=False, capture_output=True, text=True, timeout=120, env={**os.environ, "BTRC_REPORT": "fail", **(env or {})})
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            return done.stdout.splitlines()

    def test_the_system_follows_the_app_and_its_keys_run_the_apps_commands(self):
        self.assertEqual(self.run_app("""
void main() {
	Album album = Album(["So What", "Blue in Green"]);
	VirtualNowPlaying system = VirtualNowPlaying();
	NowPlaying? shown = NowPlaying(album.commands, () => album.track(), next = album.next, previous = album.previous, system = system);
	Function<string()> told = () => {
		ShownTrack? track = system.track;
		return track == null ? "nothing" : f"{track.title} {track.isPlaying ? "plays" : "waits"} at {track.seconds} next {track.canGoNext} back {track.canGoBack}";
	};
	Function<void(string, PlayingWish, Function<bool()>)> press = (what, wish, isSo) => {
		system.press(wish);
		until(what, isSo);
		until(what, () => MainThread.takeAll() == 0);
		Console.print(f"{what}: {told()}");
	};
	Console.print(told());
	album.player.play();
	until("the track", () => system.track != null);
	Console.print(told());
	Function<bool(bool)> plays = (wanted) => { ShownTrack? track = system.track; return track != null && track.isPlaying == wanted; };
	Function<bool(f64)> isAt = (wanted) => { ShownTrack? track = system.track; return track != null && track.seconds == wanted; };
	Function<bool(string)> isCalled = (wanted) => { ShownTrack? track = system.track; return track != null && track.title == wanted; };
	press("pause", PlayingWish.Pause, () => plays(false));
	press("toggle", PlayingWish.Toggle, () => plays(true));
	press("go to", PlayingWish.GoTo(100.0), () => isAt(100.0));
	press("go by", PlayingWish.GoBy(-30.0), () => isAt(70.0));
	press("next", PlayingWish.Next, () => isCalled("Blue in Green"));
	system.press(PlayingWish.Next); // The command can't run, so nothing happens.
	press("previous", PlayingWish.Previous, () => isCalled("So What"));
	press("stop", PlayingWish.Stop, () => plays(false));
	album.isOpen.value = false;
	until("the end", () => system.track == null);
	album.isOpen.value = true;
	MainThread.waitForValues(20000000);
	Console.print(told()); // Nothing has played since.
	album.player.play();
	until("the track", () => system.track != null);
	shown = null;
	Console.print(told());
}
"""), ["nothing", "So What plays at 0 next true back false", "pause: So What waits at 0 next true back false",
       "toggle: So What plays at 0 next true back false", "go to: So What plays at 100 next true back false",
       "go by: So What plays at 70 next true back false", "next: Blue in Green plays at 0 next false back true",
       "previous: So What plays at 0 next true back false", "stop: So What waits at 0 next true back false", "nothing", "nothing"])

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("dbus-daemon"), "needs a system with dbus-daemon")
    def test_a_linux_desktop_finds_the_player_and_controls_it(self):
        # What a desktop does is done here by another connection to a bus of the test's own.
        with tempfile.TemporaryDirectory() as raw:
            _, address = private_bus(self, Path(raw))
            lines = self.run_app("""
import Library.System.DBus.{DBusConnection, DBusValue};
import Library.System.{Path, Process};

const string PLACE = "/org/mpris/MediaPlayer2";
const string PLAYER = "org.mpris.MediaPlayer2.Player";

/// The other side, which waits for its answers on a thread of its own as another program would.
class Desktop {
	private const DBusConnection bus = DBusConnection.session();
	private const string name;

	Desktop(string name) { self.name = name; }

	@send DBusValue get(string interfaceName, string property) {
		return self.bus.call(self.name, PLACE, "org.freedesktop.DBus.Properties", "Get", [DBusValue.text(interfaceName), DBusValue.text(property)], answers = "v")[0].inside();
	}

	@send void press(string method, @exclusive Vector<DBusValue> values = []) {
		self.bus.call(self.name, PLACE, PLAYER, method, values);
	}

	@send string shown() {
		DBusValue track = self.get(PLAYER, "Metadata");
		return f"{track.find("xesam:title")?.asText() || ""} {self.get(PLAYER, "PlaybackStatus").asText() || ""} at {self.get(PLAYER, "Position").asInteger() || -1} next {self.get(PLAYER, "CanGoNext").asFlag() == true} back {self.get(PLAYER, "CanGoPrevious").asFlag() == true}";
	}
}

void main() {
	Album album = Album(["So What", "Blue in Green"]);
	NowPlaying? shown = NowPlaying(album.commands, () => album.track(), next = album.next, previous = album.previous);
	string name = f"org.mpris.MediaPlayer2.{Path.fileName(Process.executablePath())}";
	DBusConnection bus = DBusConnection.session();
	Function<bool()> isThere = () => bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner", [DBusValue.text(name)], answers = "b")[0].asFlag() == true;
	Console.print(isThere());
	album.player.play();
	until("the player", isThere);
	album.player.pause(); // So that the place stands still.
	Desktop desktop = Desktop(name);
	until("the pause", () => desktop.shown().contains("Paused"));
	Console.print(desktop.shown());
	DBusValue track = desktop.get(PLAYER, "Metadata");
	Console.print(f"{(track.find("xesam:artist") || track).type} {track.find("xesam:album")?.asText() || ""} {track.find("mpris:length")?.asInteger() || 0}");
	desktop.press("SetPosition", [track.find("mpris:trackid") || DBusValue.path("/"), DBusValue.i64(100000000)]);
	until("the place", () => desktop.shown().contains("at 100000000"));
	desktop.press("SetPosition", [DBusValue.path("/some/other/track"), DBusValue.i64(5000000)]); // Nothing happens.
	desktop.press("Seek", [DBusValue.i64(-30000000)]);
	until("the jump back", () => desktop.shown().contains("at 70000000"));
	desktop.press("Next");
	until("the next song", () => desktop.shown().startsWith("Blue in Green"));
	Console.print(desktop.shown());
	desktop.press("Previous");
	until("the song before", () => desktop.shown().startsWith("So What"));
	desktop.press("Seek", [DBusValue.i64(600000000)]); // Past the end is the next one.
	until("the next song", () => desktop.shown().startsWith("Blue in Green"));
	desktop.press("PlayPause");
	until("the music", () => album.player.isPlaying);
	Console.print(f"{desktop.get("org.mpris.MediaPlayer2", "Identity").asText() == Path.fileName(Process.executablePath())}");
	shown = null;
	until("the end", () => !isThere());
}
""", {"DBUS_SESSION_BUS_ADDRESS": address, "XDG_RUNTIME_DIR": raw})
        self.assertEqual(lines, ["false", "So What Paused at 0 next true back false", "as Kind of Blue 562000000",
                                 "Blue in Green Paused at 0 next false back true", "true"])



WINDOWS_APP = """
import Library.System.{File, Path, Process};

void main() {
	Album album = Album(["So What", "Blue in Green"]);
	string folder = Path.parent(Process.executablePath());
	MemoryRange<u8> cover = File.readBytes(Path.join(folder, "cover.png"));
	NowPlaying? shown = NowPlaying(album.commands, () => {
		Track? track = album.track();
		return track == null ? null : Track(track.playback, track.title, artist = track.artist, album = track.album, cover = cover);
	}, next = album.next, previous = album.previous);
	album.player.play();
	string said = "";
	MainQueue<string> answers = MainQueue<string>((text) => { said = text; });
	MainSender<string> sender = answers.sender;
	Map<string, string> names = {"PLAYER": Path.fileName(Process.executablePath())};
	Task<void> remote = spawn(() => {
		ProcessOutput done = Process.run("powershell", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", Path.join(folder, "remote.ps1")], env = names);
		sender.send(done.stdout + done.stderr);
	});
	// The other program ends with the player, once it plays the second song.
	i64 end = Clock.monotonicNanos() + 200000000000;
	while (said == "" && Clock.monotonicNanos() < end) {
		MainThread.waitForValues(20000000);
		if (album.number.value == 1 && album.player.isPlaying) { shown = null; }
	}
	Console.print(said.trim());
	Console.print(f"'{shown?.failure || ""}'");
}
"""

# What another program sees of the player, and what it does with it: Windows shows that program the same as its own controls get.
REMOTE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Get-Answer($operation, $type) { $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation)); [void]$task.Wait(20000); $task.Result }
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStreamWithContentType, Windows.Storage.Streams, ContentType = WindowsRuntime]
$manager = Get-Answer ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
function Get-Track($session) { Get-Answer ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]) }
$name = $env:PLAYER + '*'
function Find-Session { $manager.GetSessions() | Where-Object { $_.SourceAppUserModelId -like $name } | Select-Object -First 1 }
function Wait-For($what, $isSo) { for ($i = 0; $i -lt 300; $i++) { if (& $isSo) { return }; Start-Sleep -Milliseconds 100 }; "it never came: $what"; exit 1 }
Wait-For 'the player' { $script:session = Find-Session; $session -and (Get-Track $session).Title -eq 'So What' -and $session.GetPlaybackInfo().PlaybackStatus -eq 'Playing' }
$track = Get-Track $session
$place = $session.GetTimelineProperties()
"$($track.Title), $($track.Artist), $($track.AlbumTitle), $($place.EndTime.TotalSeconds) s"
"picture of $((Get-Answer ($track.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])).Size) bytes"
$can = $session.GetPlaybackInfo().Controls
"next $($can.IsNextEnabled) back $($can.IsPreviousEnabled)"
$first = $place.LastUpdatedTime
Wait-For 'the place again' { $session.GetTimelineProperties().LastUpdatedTime -gt $first }
$null = Get-Answer ($session.TryPauseAsync()) ([bool])
Wait-For 'the pause' { $session.GetPlaybackInfo().PlaybackStatus -eq 'Paused' }
$null = Get-Answer ($session.TryChangePlaybackPositionAsync(1000000000)) ([bool])
Wait-For 'the place' { $session.GetTimelineProperties().Position.TotalSeconds -eq 100 }
$null = Get-Answer ($session.TrySkipNextAsync()) ([bool])
Wait-For 'the next song' { (Get-Track $session).Title -eq 'Blue in Green' }
Wait-For 'its keys' { $can = $session.GetPlaybackInfo().Controls; -not $can.IsNextEnabled -and $can.IsPreviousEnabled }
$null = Get-Answer ($session.TryPlayAsync()) ([bool])
Wait-For 'the end' { -not (Find-Session) }
'gone'
"""


@unittest.skipUnless(real_headers.REAL_WINDOWS, "needs Windows, which a `wine` first on PATH stands for")
class WindowsTests(unittest.TestCase):
    def test_another_program_finds_the_player_and_controls_it(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw).resolve()
            package = folder / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest(
                "App", "Library.Core", "Library.Audio", "Library.Audio.NowPlaying", "Library.Commands", "Library.System"))
            uses, own = [line for line in WINDOWS_APP.splitlines() if line.startswith("import ")], [line for line in WINDOWS_APP.splitlines() if not line.startswith("import ")]
            (package / "Main.btrc").write_text("\n".join([*uses, APP, *own]))
            with real_headers.system("windows", self) as windows:
                compiler = native_sdks._script(folder / "cc", windows.compiler)
                with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler)}):
                    built = build(package, folder / "store", target="windows")
            self.assertEqual(built.diagnostics, [])
            place = Path(built.executable).parent
            (place / "cover.png").write_bytes(png(60, 40))
            (place / "remote.ps1").write_text(REMOTE)
            done = subprocess.run([real_headers.wine(), built.executable], check=False, cwd=place, capture_output=True, text=True, timeout=400)
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        self.assertEqual(done.stdout.splitlines(), [
            "So What, Miles Davis, Kind of Blue, 562 s", f"picture of {len(png(60, 40))} bytes", "next True back False", "gone", "''"])


# A page is a player for the browser only while it's heard, so this one hums as long as its song plays.
PAGE = """import Library.Audio.Devices.{AudioBlock, AudioEngine, AudioStream, AudioStreamControls};
import Library.Core.Bytes.Base64;
import Library.UI.View.{UI, View, Window};

class Hum implements IAudioCallback {
	private f64 phase = 0.0;

	Hum() {}

	@dsp public void process(AudioBlock block) {
		Vector<MemoryRange<f32>> outputs = block.outputs;
		for (i64 i = 0; i < block.frames; i += 1) {
			self.phase += 110.0 / block.sampleRate;
			self.phase -= Math.floor(self.phase);
			for (i64 c = 0; c < outputs.length; c += 1) {
				MemoryRange<f32> samples = outputs[c];
				if (i < samples.length) { samples[i] = f32(0.1 * Math.sin(Math.tau() * self.phase)); }
			}
		}
	}
}

void main() {
	Album album = Album(["So What", "Blue in Green"]);
	AudioEngine audio = AudioEngine();
	AudioStreamControls sound = audio.open(AudioStreamConfig(AudioEndpoint()), Hum());
	MemoryRange<u8> cover = Base64.decode("COVER");
	NowPlaying shown = NowPlaying(album.commands, () => {
		Track? track = album.track();
		return track == null ? null : Track(track.playback, track.title, artist = track.artist, album = track.album, cover = cover);
	}, next = album.next, previous = album.previous);
	UI.run((commands) => {
		Command play = commands.action("play", "Play", () => {
			sound.start();
			album.player.play();
		});
		Command close = commands.action("close", "Close", () => { album.isOpen.value = false; });
		return [UI.window("Album", 400, 300).body(UI.column([
			UI.button(play), UI.button(close),
			UI.label(f"{album.titles[album.number.value]} {album.player.isPlaying ? "plays" : "waits"} after {album.player.jumps} jumps at {i64(album.player.place)}"),
			UI.label(shown.failure),
		]))];
	});
}
""".replace("COVER", base64.b64encode(png(60, 40)).decode())


@unittest.skipUnless(sys.platform == "linux" and shutil.which("dbus-daemon"), "needs a system with dbus-daemon")
class WebTests(PageTest):
    """Chrome tells a Linux desktop of a page that plays as any other player does, here on a bus of the test's own."""

    def ask(self, address: str, *given: str) -> str:
        done = subprocess.run(["dbus-send", f"--bus={address}", "--print-reply=literal", *given], check=False, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return " ".join(done.stdout.split())

    def test_the_browser_shows_what_a_page_plays_and_its_keys_run_the_apps_commands(self):
        uses, own = [line for line in PAGE.splitlines() if line.startswith("import ")], [line for line in PAGE.splitlines() if not line.startswith("import ")]
        program = self.program("Album", "\n".join([*uses, APP, *own]), "Library.Audio", "Library.Audio.Devices", "Library.Audio.NowPlaying",
                               "Library.Commands", "Library.UI")
        web_chrome.write_page(program, program.parent / "page")
        server = web_chrome.Server(program.parent / "page")
        self.addCleanup(server.close)
        _, address = private_bus(self, self.folder)
        with mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": address}):
            chrome = web_chrome.Chrome(400, 300, 1.0, 400)
        self.addCleanup(chrome.close)
        chrome.open(server.url)

        def shows(text: str) -> None:
            chrome.wait_for(f"document.body.innerText.includes({text!r})", 120)

        def players() -> list[str]:
            names = self.ask(address, "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.ListNames")
            return [each for each in names.split() if each.startswith("org.mpris.MediaPlayer2.")]

        def player(member: str, *given: str) -> str:
            return self.ask(address, f"--dest={players()[0]}", "/org/mpris/MediaPlayer2", member, *given)

        def until(what: str, is_so) -> None:
            for _ in range(200):
                if is_so():
                    return
                chrome.wait(0.1)
            self.fail(f"it never came: {what}")

        def facts() -> str:
            return player("org.freedesktop.DBus.Properties.GetAll", "string:org.mpris.MediaPlayer2.Player")

        shows("So What waits")
        self.assertEqual(players(), [])
        chrome.click(*chrome.center("button"))
        until("the player", players)
        until("the song", lambda: "xesam:title variant So What" in facts() and "mpris:artUrl" in facts())
        told = facts()
        for each in ("xesam:artist variant array [ Miles Davis ]", "xesam:album variant Kind of Blue", "mpris:length variant int64 562000000",
                     "PlaybackStatus variant Playing", "CanGoNext variant boolean true", "CanGoPrevious variant boolean false", "mpris:artUrl"):
            self.assertIn(each, told)
        player("org.mpris.MediaPlayer2.Player.Pause")
        shows("So What waits after 0 jumps")
        until("the pause", lambda: "PlaybackStatus variant Paused" in facts())
        player("org.mpris.MediaPlayer2.Player.Next")
        shows("Blue in Green waits after 1 jumps")
        until("the next song", lambda: "xesam:title variant Blue in Green" in facts())
        until("its keys", lambda: "CanGoNext variant boolean false" in facts() and "CanGoPrevious variant boolean true" in facts())
        track = facts().partition("mpris:trackid variant ")[2].split()[0]
        player("org.mpris.MediaPlayer2.Player.SetPosition", f"objpath:{track}", "int64:100000000")
        shows("Blue in Green waits after 2 jumps at 100")
        player("org.mpris.MediaPlayer2.Player.Play")
        shows("Blue in Green plays")
        chrome.click(*chrome.middle("[...document.querySelectorAll('button')].at(-1)", "Close"))
        chrome.wait_for("navigator.mediaSession.metadata === null && navigator.mediaSession.playbackState === 'none'")
        self.assertEqual(chrome.errors, [])


@unittest.skipUnless(sys.platform == "darwin", "MediaPlayer.framework is Apple's")
class CoverTests(unittest.TestCase):
    def test_the_system_gets_the_picture_of_a_track_as_often_as_it_asks(self):
        """Nothing goes to Control Center: the program asks the object that the system would get."""
        with tempfile.TemporaryDirectory() as raw:
            package = Path(raw) / "Audio" / "NowPlaying"
            shutil.copytree(ROOT / "stdlib" / "Audio", package.parent, ignore=shutil.ignore_patterns("build"))
            for file, old, new in (
                    (package / "btrc.toml", ', "Library.Audio.NowPlaying.Apple"', ""),
                    (package / "Apple" / "btrc.toml", '"MPMediaItemArtwork.alloc", ', '"MPMediaItemArtwork.alloc", "MPMediaItemArtwork.imageWithSize:", ')):
                text = file.read_text()
                self.assertEqual(text.count(old), 1, old)
                file.write_text(text.replace(old, new))
            with open(package / "btrc.toml", "a") as own:
                own.write('\n[dependencies]\n"Library.Audio.NowPlaying.Apple" = { path = "Apple" }\n')
            (Path(raw) / "cover.png").write_bytes(png(60, 40))
            (package / "Main.btrc").write_text("""import Library.Audio.NowPlaying.Apple.RawMediaPlayer;
import Library.Audio.NowPlaying.{AppleCover, PlatformPicture};
import Library.System.File;

string shown(AppleCover cover) {
	MediaRef? picture = MPMediaItemArtwork_imageWithSize(cover.artwork, CGSize(30.0, 20.0));
	return picture == null ? "nothing" : f"{widthOf(picture)} by {heightOf(picture)}";
}

void main(Vector<string> args) {
	AppleCover? cover = AppleCover.of(File.readBytes(args[1]));
	if (cover != null) {
		Console.print(shown(cover));
		Console.print(shown(cover));
	}
	Console.print(AppleCover.of(null) == null);
	Console.print(AppleCover.of(File.readBytes(args[2])) == null);
}
""")
            built = build(package, Path(STORE.name), jobs=2)
            self.assertEqual(built.diagnostics, [], built.diagnostics)
            done = subprocess.run([built.executable, Path(raw) / "cover.png", package / "btrc.toml"], check=False, capture_output=True, text=True, timeout=120)
            self.assertEqual((done.returncode, done.stderr, done.stdout.splitlines()),
                             (0, "", ["60.0 by 40.0", "60.0 by 40.0", "true", "true"]))


if __name__ == "__main__":
    unittest.main()
