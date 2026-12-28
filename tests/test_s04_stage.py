"""test_s04_stage — payload/cgi 打包与暂存路径的离线单测（不联网）。"""
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


from minas_root.payload import root_payload as c03_01_root_payload, cgi as c03_02_cgi, sshkey as c03_03_sshkey
from minas_root import stage as s04_01_stage

PUBKEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKq test@host"


class CgiTests(unittest.TestCase):
    def test_build_embeds_work_dir_and_keeps_python_percent(self):
        text = c03_02_cgi.build("/home/u1/pool0/data/minas-root")
        self.assertIn('D="/home/u1/pool0/data/minas-root"', text)
        self.assertIn("sh %s/r 2>&1", text)          # 模板里的 %s 不能被格式化吃掉
        self.assertNotIn("@WORK@", text)
        self.assertNotIn("%(tag)s", text)
        self.assertTrue(text.startswith("#!/bin/bash"))

    def test_build_rejects_unsafe_path(self):
        for bad in ("/home/u1/$HOME", "/home/u1/a b", "relative/path", ""):
            with self.assertRaises(ValueError):
                c03_02_cgi.build(bad)

    def test_work_real_maps_webdav_root_to_home(self):
        self.assertEqual(c03_02_cgi.work_real("u1234567890", "pool0"),
                         "/home/u1234567890/pool0/data/minas-root")
        with self.assertRaises(ValueError):
            c03_02_cgi.work_real("../../etc", "pool0")
        with self.assertRaises(ValueError):
            c03_02_cgi.work_real("u1", "../pool0")

    def test_zip_member_is_executable(self):
        data = c03_02_cgi.build_zip("baidupan", "#!/bin/bash\necho hi\n")
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as archive:
            info = archive.infolist()[0]
            self.assertEqual(info.filename, "ui/baidupan.cgi")   # 解压后正好落在 <插件>/ui/
            self.assertEqual(info.create_system, 3)
            self.assertEqual((info.external_attr >> 16) & 0o777, 0o755)

    def test_archive_name_is_the_plugin_dir(self):
        self.assertEqual(c03_02_cgi.archive_name("baidupan"), "baidupan.zip")
        self.assertEqual(c03_02_cgi.pluginsrc_real("u1234567890", "pool0"),
                         "/home/u1234567890/pool0/plugin/pluginsrc")
        with self.assertRaises(ValueError):
            c03_02_cgi.pluginsrc_real("../x", "pool0")

    def test_zip_rejects_bad_plugin_name(self):
        with self.assertRaises(ValueError):
            c03_02_cgi.build_zip("../evil", "x")

    def test_parse_output(self):
        text = ("stage1_uid=1000\nstage1_user=admin\nsu_exit=0\nsu_output='ok'\n"
                "done=ok uid=0 home=/root\n")
        fields = c03_02_cgi.parse_output(text.replace("\n", "\r\n"))
        self.assertEqual(fields["stage1_uid"], "1000")
        self.assertEqual(fields["su_exit"], "0")
        self.assertTrue(fields["done"].startswith("ok uid=0"))


class SshKeyTests(unittest.TestCase):
    def test_uses_existing_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "id_ed25519_minas"
            key.write_text("PRIVATE", encoding="utf-8")
            key.with_name(key.name + ".pub").write_text(PUBKEY + "\n", encoding="utf-8")
            path, pub = c03_03_sshkey.ensure(key)
            self.assertEqual(path, key)
            self.assertEqual(pub, PUBKEY)

    def test_without_ssh_keygen_gives_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                c03_03_sshkey.ensure(Path(tmp) / "nope")
            self.assertIn("ssh-keygen", str(ctx.exception))


class StagePathTests(unittest.TestCase):
    def test_base_url_is_own_directory(self):
        self.assertEqual(s04_01_stage.base_url("pool0"), "/pool0/data/minas-root")

    def test_payload_and_cgi_agree_on_done_path(self):
        work = c03_02_cgi.work_real("u1", "pool0")
        payload = c03_01_root_payload.build(PUBKEY, 2323, work + "/done")
        self.assertIn('echo "ok uid=0 home=$RH" > %s/done' % work, payload)
        self.assertIn("socat TCP-LISTEN:2323", payload)
        self.assertIn("authorized_keys", payload)


if __name__ == "__main__":
    unittest.main()
