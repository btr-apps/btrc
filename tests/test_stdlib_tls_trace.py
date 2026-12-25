"""The handshake that RFC 8448 traces, byte by byte: `Library.Net`'s key schedule and records against the values it prints.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_stdlib_tls_trace
"""

from __future__ import annotations

import subprocess

from test_net_limits import KILL_AFTER, LimitsTestCase

# RFC 8448 section 3, "Simple 1-RTT Handshake", with TLS_AES_128_GCM_SHA256 and X25519.
CLIENT_KEY = "49af42ba7f7994852d713ef2784bcbcaa7911de26adc5642cb634540e7ea5005"
SERVER_KEY = "b1580eeadf6dd589b8ef4f2d5652578cc810e9980191ec8d058308cea216a21e"
CLIENT_HELLO = (
    "010000c00303cb34ecb1e78163ba1c38c6dacb196a6dffa21a8d9912ec18a2ef6283024dece7000006130113031302010000910000000b0009000006736572766572ff01"
    "000100000a00140012001d0017001800190100010101020103010400230000003300260024001d002099381de560e4bd43d23d8e435a7dbafeb3c06e51c13cae4d541369"
    "1e529aaf2c002b0003020304000d0020001e040305030603020308040805080604010501060102010402050206020202002d00020101001c00024001")
SERVER_HELLO = (
    "020000560303a6af06a4121860dc5e6e60249cd34c95930c8ac5cb1434dac155772ed3e2692800130100002e00330024001d0020c9828876112095fe66762bdbf7c672e1"
    "56d6cc253b833df1dd69b1b04e751f0f002b00020304")
RECORDS = (  # in the order in which each side sends them, after the hellos
    # the server's flight
    "17030302a2d1ff334a56f5bff6594a07cc87b580233f500f45e489e7f33af35edf7869fcf40aa40aa2b8ea73f848a7ca07612ef9f945cb960b4068905123ea78b111b429"
    "ba9191cd05d2a389280f526134aadc7fc78c4b729df828b5ecf7b13bd9aefb0e57f271585b8ea9bb355c7c79020716cfb9b1183ef3ab20e37d57a6b9d7477609aee6e122"
    "a4cf51427325250c7d0e509289444c9b3a648f1d71035d2ed65b0e3cdd0cbae8bf2d0b227812cbb360987255cc744110c453baa4fcd610928d809810e4b7ed1a8fd991f0"
    "6aa6248204797e36a6a73b70a2559c09ead686945ba246ab66e5edd8044b4c6de3fcf2a89441ac66272fd8fb330ef8190579b3684596c960bd596eea520a56a8d650f563"
    "aad27409960dca63d3e688611ea5e22f4415cf9538d51a200c27034272968a264ed6540c84838d89f72c24461aad6d26f59ecaba9acbbb317b66d902f4f292a36ac1b639"
    "c637ce343117b659622245317b49eeda0c6258f100d7d961ffb138647e92ea330faeea6dfa31c7a84dc3bd7e1b7a6c7178af36879018e3f252107f243d243dc7339d5684"
    "c8b0378bf30244da8c87c843f5e56eb4c5e8280a2b48052cf93b16499a66db7cca71e4599426f7d461e66f99882bd89fc50800becca62d6c74116dbd2972fda1fa80f85d"
    "f881edbe5a37668936b335583b599186dc5c6918a396fa48a181d6b6fa4f9d62d513afbb992f2b992f67f8afe67f76913fa388cb5630c8ca01e0c65d11c66a1e2ac4c859"
    "77b7c7a6999bbf10dc35ae69f5515614636c0b9b68c19ed2e31c0b3b66763038ebba42f3b38edc0399f3a9f23faa63978c317fc9fa66a73f60f0504de93b5b845e275592"
    "c12335ee340bbc4fddd502784016e4b3be7ef04dda49f4b440a30cb5d2af939828fd4ae3794e44f94df5a631ede42c1719bfdabf0253fe5175be898e750edc53370d2b",
    # the client's Finished
    "170303003575ec4dc238cce60b298044a71e219c56cc77b0517fe9b93c7a4bfc44d87f38f80338ac98fc46deb384bd1caeacab6867d726c40546",
    # the session ticket
    "17030300de3a6b8f90414a97d6959c3487680de5134a2b240e6cffac116e95d41d6af8f6b580dcf3d11d63c758db289a015940252f55713e061dc13e078891a38efbcf57"
    "53ad8ef170ad3c7353d16d9da773b9ca7f2b9fa1b6c0d4a3d03f75e09c30ba1e62972ac46f75f7b981be63439b2999ce13064615139891d5e4c5b406f16e3fc181a77ca4"
    "75840025db2f0a77f81b5ab05b94c01346755f69232c86519d86cbeeac87aac347d143f9605d64f650db4d023e70e952ca49fe5137121c74bc2697687e248746d6df3530"
    "05f3bce18696129c8153556b3b6c6779b37bf15985684f",
    # the client's data
    "1703030043a23f7054b62c94d0affafe8228ba55cbefacea42f914aa66bcab3f2b9819a8a5b46b395bd54a9a20441e2b62974e1f5a6292a2977014bd1e3deae63aeebb21"
    "694915e4",
    # the server's data
    "17030300432e937e11ef4ac740e538ad36005fc4a46932fc3225d05f82aa1b36e30efaf97d90e6dffc602dcb501a59a8fcc49c4bf2e5f0a21c0047c2abf332540dd032e1"
    "67c2955d",
    # the client's alert
    "1703030013c9872760655666b74d7ff1153efd6db6d0b0e3",
    # the server's alert
    "1703030013b58fd67166ebf599d24720cfbe7efa7a8864a9",
)
EXPECTED = (
    ("client handshake traffic secret", "b3eddb126e067f35a780b3abf45e2d8f3b1a950738f52e9600746a0e27a55a21"),
    ("server handshake traffic secret", "b67b7d690cc16c4e75e54213cb2d37b4e9c912bcded9105d42befd59d391ad38"),
    ("server flight", "22 657 bytes, sealed alike"),
    ("server finished", "9b9b141d906337fbd2cbdce71df4deda4ab42c309572cb7fffee5454b78f0718"),
    ("server finished, computed", "9b9b141d906337fbd2cbdce71df4deda4ab42c309572cb7fffee5454b78f0718"),
    ("client application traffic secret", "9e40646ce79a7f9dc05af8889bce6552875afa0b06df0087f792ebb7c17504a5"),
    ("server application traffic secret", "a11af9f05531f856ad47116b45a950328204b4f44bfb6b3a4b4f1f3fcb631643"),
    ("exporter master secret", "fe22f881176eda18eb8f44529e6792c50c9a3f89452f68d8ae311b4309d3cf50"),
    ("client flight", "22 36 bytes, sealed alike"),
    ("client finished", "a8ec436d677634ae525ac1fcebe11a039ec17694fac6e98527b642f2edd5ce61"),
    ("client finished, computed", "a8ec436d677634ae525ac1fcebe11a039ec17694fac6e98527b642f2edd5ce61"),
    ("resumption master secret", "7df235f2031d2a051287d02b0241b0bfdaf86cc856231f2d5aba46c434ec196c"),
    ("resumption secret", "4ecd0eb6ec3b4d87f5d6028f922ca4c5851a277fd41311c9e62d2c9492e1c4f3"),
    ("session ticket", "22 205 bytes, sealed alike"),
    ("client data", "23 50 bytes, sealed alike"),
    ("server data", "23 50 bytes, sealed alike"),
    ("client alert", "21 2 bytes, sealed alike"),
    ("server alert", "21 2 bytes, sealed alike"),
)
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.{ByteWriter, Hex};
import Library.Crypto.{ConstantTime, Digest, Errors, SHA256, X25519};
import Library.Net.{TLSKeySchedule, TLSWireTable, TLSWireTypes};

void show(string what, MemoryRange<u8> value) {
	Console.print(f"{what}: {Hex.encode(value)}");
}

/// The two ends of one direction of the connection.
class Direction {
	private TLSRecordCipher sender;
	private TLSRecordCipher receiver;

	Direction(MemoryRange<u8> secret) {
		self.sender = TLSRecordCipher(TLSCipherSuite.Aes128GcmSha256, secret);
		self.receiver = TLSRecordCipher(TLSCipherSuite.Aes128GcmSha256, secret);
	}

	/// Opens the record in argument `index` and seals its content again, which must give the same record.
	MemoryRange<u8> pass(string what, i64 index) {
		MemoryRange<u8> sealed = Hex.decode(Runtime.arg(index));
		MemoryRange<u8> opened = Hex.decode(Runtime.arg(index));
		var (kind, content) = self.receiver.open(opened);
		MemoryRange<u8> again = MemoryRange.allocate<u8>(sealed.length);
		again.copyRange(5, content, 0, content.length);
		TLSContentType contentType = kind == 21 ? TLSContentType.Alert : kind == 22 ? TLSContentType.Handshake : TLSContentType.ApplicationData;
		MemoryRange<u8> record = self.sender.seal(contentType, again, content.length);
		bool alike = record.length == sealed.length && ConstantTime.equals(again, sealed);
		Console.print(f"{what}: {kind} {content.length} bytes, {alike ? "sealed alike" : "sealed otherwise"}");
		return content;
	}
}

void main() {
	HashAlgorithm hash = HashAlgorithm.SHA256;
	MemoryRange<u8> clientKey = Hex.decode(Runtime.arg(1));
	MemoryRange<u8> serverKey = Hex.decode(Runtime.arg(2));
	ByteWriter transcript = ByteWriter(1024);
	transcript.writeBytes(Hex.decode(Runtime.arg(3)));
	transcript.writeBytes(Hex.decode(Runtime.arg(4)));
	MemoryRange<u8> shared = X25519.scalarMult(clientKey, X25519.publicKey(serverKey));
	TLSKeySchedule schedule = TLSKeySchedule(TLSCipherSuite.Aes128GcmSha256);
	try {
		var (clientHandshake, serverHandshake) = schedule.deriveHandshakeSecrets(shared, SHA256.hash(transcript.toMemoryRange()));
		show("client handshake traffic secret", clientHandshake);
		show("server handshake traffic secret", serverHandshake);
		MemoryRange<u8> flight = Direction(serverHandshake).pass("server flight", 5);
		transcript.writeBytes(flight.subrange(0, flight.length - 36));
		show("server finished", flight.sliceFrom(flight.length - 32));
		show("server finished, computed", TLSKeySchedule.computeFinishedVerifyData(hash, serverHandshake, SHA256.hash(transcript.toMemoryRange())));
		transcript.writeBytes(flight.sliceFrom(flight.length - 36));
		MemoryRange<u8> untilServerFinished = SHA256.hash(transcript.toMemoryRange());
		var (clientData, serverData, exporter) = schedule.deriveApplicationSecretsWithExporter(untilServerFinished);
		show("client application traffic secret", clientData);
		show("server application traffic secret", serverData);
		show("exporter master secret", exporter);
		MemoryRange<u8> finished = Direction(clientHandshake).pass("client flight", 6);
		show("client finished", finished.sliceFrom(4));
		show("client finished, computed", TLSKeySchedule.computeFinishedVerifyData(hash, clientHandshake, untilServerFinished));
		transcript.writeBytes(finished);
		MemoryRange<u8> resumption = schedule.deriveResumptionMasterSecret(SHA256.hash(transcript.toMemoryRange()));
		show("resumption master secret", resumption);
		show("resumption secret", TLSKeySchedule.hkdfExpandLabel(hash, resumption, "resumption", MemoryRange.allocate<u8>(2), 32));
		Direction fromClient = Direction(clientData);
		Direction fromServer = Direction(serverData);
		fromServer.pass("session ticket", 7);
		fromClient.pass("client data", 8);
		fromServer.pass("server data", 9);
		fromClient.pass("client alert", 10);
		fromServer.pass("server alert", 11);
	} finally {
		schedule.close();
	}
}
"""


class TestTrace(LimitsTestCase):
    maxDiff = None

    def test_every_secret_and_record_is_the_one_in_the_rfc(self) -> None:
        executable = self.build("Trace", PROGRAM)
        done = subprocess.run([executable, CLIENT_KEY, SERVER_KEY, CLIENT_HELLO, SERVER_HELLO, *RECORDS],
                              capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual(done.stdout.splitlines(), [f"{what}: {value}" for what, value in EXPECTED], done.stderr)
