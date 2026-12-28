"""c03_payload 的离线单测：payload 内容、公钥校验、完成标记判定。"""
import sys
import unittest
from pathlib import Path


from minas_root.payload import root_payload as payload

PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPn4testfakekeytestfakekeytestfakeke test@pc"


class PayloadTest(unittest.TestCase):
    def test_contains_port_key_and_marker_path(self):
        text = payload.build(PUBKEY, 2323, "/home/u1/pool0/data/minas-root-tool/done")
        self.assertIn("TCP-LISTEN:2323", text)
        self.assertIn(PUBKEY, text)
        self.assertIn("/home/u1/pool0/data/minas-root-tool/done", text)
        self.assertIn("authorized_keys", text)
        self.assertIn("ok uid=0", text)

    def test_default_home_is_not_renamed_upfront(self):
        text = payload.build(PUBKEY, 2324, "/x/done")
        self.assertIn('RH=/home/rootx', text)      # 仅作为不可写时的兜底
        self.assertNotIn("RH=/home/rootx\n", text.split("if !")[0])

    def test_rejects_bad_public_keys(self):
        for bad in ("", "just-a-key", "ssh-ed25519 AAA\ninjected", "ssh-ed25519 'quoted'",
                    "ssh-ed25519 AAA\rbad"):
            with self.assertRaises(ValueError):
                payload.build(bad, 2323, "/x/done")

    def test_rejects_bad_port_and_path(self):
        for port in (0, 70000, "2323"):
            with self.assertRaises(ValueError):
                payload.build(PUBKEY, port, "/x/done")
        for path in ("relative/done", "/x/done;rm", "/x/done $(id)"):
            with self.assertRaises(ValueError):
                payload.build(PUBKEY, 2323, path)

    def test_marker_ok(self):
        self.assertTrue(payload.marker_ok("ok uid=0 home=/home/rootx\n"))
        self.assertFalse(payload.marker_ok("uid=0"))
        self.assertFalse(payload.marker_ok(""))


if __name__ == "__main__":
    unittest.main()
