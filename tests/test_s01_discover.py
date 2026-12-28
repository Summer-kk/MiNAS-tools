"""s01_discover 的离线单测：证书定位与 CN 解析、服务器名探测、地址候选。"""
import ssl
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from fixtures import fake_cert                                        # noqa: E402
from minas_root.discover import cert as s01_01_cert, server_name as s01_02_server_name, host as s01_03_host


class CertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_identity_from_cn(self):
        cert, _key, _ca = fake_cert.make(self.dir)
        self.assertEqual(s01_01_cert.identity(cert), (fake_cert.UID, fake_cert.DID))

    def test_bundles_requires_key_and_ca(self):
        fake_cert.make(self.dir)
        self.assertEqual(len(s01_01_cert.bundles(self.dir)), 1)
        other = self.dir / "broken"
        fake_cert.make(other, uid="7654321", did="ffeeddccbbaa", with_key=False)
        self.assertEqual(s01_01_cert.bundles(other), [])

    def test_find_dir_explicit_ok(self):
        fake_cert.make(self.dir)
        self.assertEqual(s01_01_cert.find_dir(self.dir), self.dir)

    def test_find_dir_explicit_missing_raises(self):
        with self.assertRaises(FileNotFoundError):
            s01_01_cert.find_dir(self.dir / "not-there")

    def test_find_dir_returns_none_when_nothing_found(self):
        original = s01_01_cert.candidate_dirs
        s01_01_cert.candidate_dirs = lambda: [self.dir / "a", self.dir / "b"]
        try:
            self.assertIsNone(s01_01_cert.find_dir())
        finally:
            s01_01_cert.candidate_dirs = original


class ServerNameTest(unittest.TestCase):
    def setUp(self):
        self.original = s01_02_server_name._try

    def tearDown(self):
        s01_02_server_name._try = self.original

    def test_uses_first_candidate_that_passes(self):
        def only_zero(host, name, context, timeout):
            if not name.endswith(".0"):
                raise ssl.SSLError("hostname mismatch")
            return None

        s01_02_server_name._try = only_zero
        name, attempts = s01_02_server_name.discover("h", "nas.1.abc", lambda: object())
        self.assertEqual(name, "nas.1.abc.0")
        self.assertEqual(attempts[-1][1], "通过")

    def test_records_every_failure_reason(self):
        def always_fail(host, name, context, timeout):
            raise ssl.SSLCertVerificationError(1, "Basic Constraints of CA cert not marked critical")

        s01_02_server_name._try = always_fail
        name, attempts = s01_02_server_name.discover("h", "nas.1.abc", lambda: object())
        self.assertIsNone(name)
        self.assertEqual(len(attempts), len(s01_02_server_name.ROLE_SUFFIXES))
        self.assertIn("Basic Constraints", s01_02_server_name.summary(attempts))

    def test_refused_is_described_in_chinese(self):
        self.assertIn("拒绝连接", s01_02_server_name.describe(ConnectionRefusedError()))


class HostTest(unittest.TestCase):
    SAMPLE = (
        "接口: 192.168.1.20 --- 0x5\n"
        "  192.168.1.1           aa-bb-cc-dd-ee-ff     动态\n"
        "  192.168.1.5           aa-bb-cc-dd-ee-00     动态\n"
        "? (10.0.0.2) at 11:22:33:44:55:66 on en0 ifscope [ethernet]\n"
        "  8.8.8.8               aa-bb-cc-dd-ee-11     动态\n"
        "  224.0.0.251           aa-bb-cc-dd-ee-22     动态\n"
    )

    def test_arp_addresses_keeps_only_private_and_dedups(self):
        self.assertEqual(s01_03_host.arp_addresses(self.SAMPLE),
                         ["192.168.1.1", "192.168.1.5", "10.0.0.2"])

    def test_candidates_put_explicit_first(self):
        original = s01_03_host.arp_addresses
        s01_03_host.arp_addresses = lambda text=None: ["192.168.1.9"]
        try:
            self.assertEqual(s01_03_host.candidates("10.1.1.1"),
                             ["10.1.1.1", "192.168.1.9"])
        finally:
            s01_03_host.arp_addresses = original

    def test_reachable_rejects_closed_port(self):
        self.assertFalse(s01_03_host.reachable("127.0.0.1", port=9, timeout=0.3))


if __name__ == "__main__":
    unittest.main()
