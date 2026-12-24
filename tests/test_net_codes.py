"""The numbers of TLS and the statuses of HTTP: each comes back as the value it was written for, no other number does, and the names are those
that the RFCs and Python's `http` module give.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_codes
"""

from __future__ import annotations

import http
import re
import subprocess
import unittest

from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_net_xplat import STDLIB

READERS = {"TlsCipherSuite": "tlsCipherSuiteFromWire", "TlsNamedGroup": "tlsNamedGroupFromWire",
           "TlsSignatureScheme": "tlsSignatureSchemeFromWire", "TlsAlertDescription": "tlsAlertFromWire"}


def values(enum: str) -> dict[str, int]:
    """The members of an enum and their numbers, from its source."""
    found = re.search(rf"enum {enum} : \w+ \{{(.*?)\}}", (STDLIB / "Net" / "TlsWireTable.btrc").read_text(), re.S)
    return {name: int(number, 0) for name, number in re.findall(r"(\w+) = (\w+)", found[1])}


class TestNetCodes(LimitsTestCase):
    def run_program(self, name: str, imports: str, body: str) -> list[str]:
        program = self.build(name, f"import Library.Net.{imports};\n\nvoid main() {{\n{body}}}\n")
        done = subprocess.run([program], capture_output=True, text=True, timeout=KILL_AFTER, check=True)
        return done.stdout.splitlines()

    def test_every_number_of_tls_comes_back(self) -> None:
        body = ""
        expected = []
        for enum, read in READERS.items():
            size = "u8" if enum == "TlsAlertDescription" else "u16"
            body += f"""	for (i64 i = 0; i <= {255 if size == "u8" else 65535}; i += 1) {{
		{enum}? found = {read}({size}(i));
		if (found != null) {{
			Console.print(f"{enum} {{i}} {{{size}(found)}}");
		}}
	}}
"""
            expected += [f"{enum} {number} {number}" for number in sorted(values(enum).values())]
        self.assertEqual(self.run_program("TlsNumbers", "TlsWireTable", body), expected)

    def test_an_alert_has_its_name_in_the_rfc(self) -> None:
        alerts = values("TlsAlertDescription")
        names = {number: re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower() for name, number in alerts.items()}
        lines = self.run_program("AlertNames", "TlsWireTable", "	for (i64 i = 0; i < 256; i += 1) {\n		Console.print(tlsAlertName(u8(i)));\n	}\n")
        self.assertEqual(lines, [names.get(number, "unknown_alert") for number in range(256)])

    # Today both are "unknown_alert", and an error from a peer that sends one says InternalError.
    @unittest.expectedFailure
    def test_every_alert_of_the_rfc_has_a_name(self) -> None:
        # RFC 8446, 6.2 and B.2.
        lines = self.run_program("MissingAlerts", "TlsWireTable", """	for code in [u8(113), u8(115)] {
		Console.print(f"{tlsAlertName(code)} {tlsAlertFromWire(code) != null}");
	}
""")
        self.assertEqual(lines, ["bad_certificate_status_response true", "unknown_psk_identity true"])

    def test_statuses_are_those_that_python_knows(self) -> None:
        known = {int(status): status.phrase for status in http.HTTPStatus}
        lines = self.run_program("Statuses", "HttpStatus", """	for (i64 i = -1; i <= 1000; i += 1) {
		Console.print(f"{HttpStatus.reasonPhrase(i32(i))} {u8(HttpStatus.category(i32(i)))}");
	}
""")
        self.assertEqual(lines, [f"{known.get(code, 'Unknown')} {code // 100 if code in known else 0}" for code in range(-1, 1001)])


class TestMediaTypes(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("MediaTypes", """import Library.Net.MimeType;

void main() {
	Console.print(MimeType.fromExtension(Runtime.arg(1)));
}
""")

    def type_of(self, extension: str) -> str:
        return subprocess.run([self.program, extension], capture_output=True, text=True, timeout=KILL_AFTER, check=True).stdout.strip()

    # Today it is audio/opus, which is for RTP.
    @unittest.expectedFailure
    def test_an_opus_file_is_ogg(self) -> None:
        self.assertEqual(self.type_of("opus"), "audio/ogg")  # RFC 7845, 9

    # Today it is video/x-matroska, which new systems should not use.
    @unittest.expectedFailure
    def test_matroska_has_its_registered_type(self) -> None:
        self.assertEqual(self.type_of("mkv"), "video/matroska")  # RFC 9559, 27.18.1

    # Today it is application/octet-stream, and only .exe has the type.
    @unittest.expectedFailure
    def test_a_library_of_windows_has_the_type_of_a_program(self) -> None:
        # https://www.iana.org/assignments/media-types/application/vnd.microsoft.portable-executable
        self.assertEqual(self.type_of("dll"), "application/vnd.microsoft.portable-executable")


if __name__ == "__main__":
    unittest.main()
