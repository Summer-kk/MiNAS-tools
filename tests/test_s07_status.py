"""test_s07_status — 体检判定、基线与脱敏的离线单测（不联网）。"""
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


from minas_root.shell import raw as c04_01_raw
from minas_root.transport import guard as c02_05_guard
from minas_root.status import collect as s07_01_collect
from minas_root.status import report as s07_02_report

RISK, WARN, SKIP, OK, INFO = (s07_02_report.RISK, s07_02_report.WARN,
                              s07_02_report.SKIP, s07_02_report.OK, s07_02_report.INFO)

IDENTITY = {"uid": "1234567890", "did": "b694ae4af65d45eb", "host": "192.168.1.100",
            "server_name": "nas.1234567890.b694ae4af65d45eb.0", "webdav_user": "u1234567890"}

ROOT_OPEN = {"alive": True, "SOCAT": "2", "PORTS": "*:22 0.0.0.0:9302 0.0.0.0:2323 127.0.0.1:5000",
             "AK_DROPBEAR": "1", "AK_HOME": "1", "ROOTHOME": "/home/rootx",
             "ROOTSHELL": "/usr/sbin/mi-shell", "FAILED": "2", "FAILEDNAMES": "ecryptfs.service weston.service",
             "DISK": "/dev/mapper/data_sec|100G|95G|5G|95%|/data;/dev/sda|3T|1T|2T|33%|/nas/pool0",
             "UNAME": "Linux 6.6.35", "UPTIME": "3 days", "MEM": "900/3800MB", "DOCKER": "none"}

WEBDAV = {"pool": "pool0", "plugins": ["baidupan", "thirddockstore"],
          "src_entries": ["baidupan", "thirddockstore"],
          "src_probes": {"baidupan": 200, "thirddockstore": 404},
          "leftover_backups": [], "staging_present": False, "writable": None}

API = {"version": "1.0.10.499", "power": "on", "apps_installed": 3, "errors": []}


def facts(root=ROOT_OPEN, webdav=None, api=None):
    return {"identity": IDENTITY, "api": api or API,
            "webdav": dict(WEBDAV, **(webdav or {})), "root": root}


def levels(report):
    return {check["id"]: check["level"] for check in report["checks"]}


class BuildTests(unittest.TestCase):
    def test_root_channel_missing_marks_skip_not_ok(self):
        marks = levels(s07_02_report.build(facts(root=None)))
        for cid in ("socat", "ssh_22", "disk", "failed_units", "ports_risk", "root_home"):
            self.assertEqual(marks[cid], SKIP)
        self.assertNotIn(RISK, marks.values())

    def test_open_root_shell_is_a_risk(self):
        marks = levels(s07_02_report.build(facts()))
        self.assertEqual(marks["socat"], RISK)

    def test_root_shell_flag_follows_the_port_not_the_process_count(self):
        # socat 会 fork 出子进程，进程数不可靠；判定只看 2323 是否在监听
        root = dict(ROOT_OPEN, SOCAT="0", PORTS="*:22 0.0.0.0:2323")
        self.assertEqual(levels(s07_02_report.build(facts(root=root)))["socat"], RISK)
        root = dict(ROOT_OPEN, SOCAT="9", PORTS="*:22 127.0.0.1:5000")
        self.assertEqual(levels(s07_02_report.build(facts(root=root)))["socat"], OK)

    def test_missing_ports_with_alive_root_is_not_a_false_negative(self):
        # ss 没采到监听列表时不能把「没采到」当成「没有监听」：
        # 2323 通道已连通拿到 root 数据必须判 RISK，22 有公钥判 WARN，监听面标未取得
        root = dict(ROOT_OPEN, PORTS="", alive=True)
        report = s07_02_report.build(facts(root=root))
        marks = levels(report)
        self.assertEqual(marks["socat"], RISK)
        self.assertEqual(marks["ssh_22"], WARN)
        self.assertEqual(marks["ports_risk"], SKIP)
        details = {check["id"]: check["detail"] for check in report["checks"]}
        self.assertIn("2323 已连通", details["socat"])
        self.assertIn("监听：未取得", details["ssh_22"])
        self.assertIn("未取得 ss 监听列表", details["ports_risk"])

    def test_missing_ports_without_keys_marks_ssh_skip_not_ok(self):
        root = dict(ROOT_OPEN, PORTS="", AK_DROPBEAR="0", AK_HOME="0", alive=True)
        marks = levels(s07_02_report.build(facts(root=root)))
        self.assertEqual(marks["socat"], RISK)
        self.assertEqual(marks["ssh_22"], SKIP)
        self.assertEqual(marks["ports_risk"], SKIP)

    def test_exposed_plugin_backend_is_a_risk(self):
        marks = levels(s07_02_report.build(facts()))
        self.assertEqual(marks["ports_risk"], RISK)          # 0.0.0.0:9302

    def test_loopback_only_backend_is_ok(self):
        root = dict(ROOT_OPEN, PORTS="127.0.0.1:9301 127.0.0.1:9302 *:22")
        marks = levels(s07_02_report.build(facts(root=root)))
        self.assertEqual(marks["ports_risk"], OK)

    def test_full_disk_and_failed_units_warn(self):
        marks = levels(s07_02_report.build(facts()))
        self.assertEqual(marks["disk"], WARN)                 # 95%
        self.assertEqual(marks["failed_units"], WARN)         # 2
        self.assertEqual(marks["root_home"], WARN)            # /home/rootx

    def test_writable_plugin_dir_is_a_risk(self):
        marks = levels(s07_02_report.build(facts(webdav={"writable": True})))
        self.assertEqual(marks["pluginsrc_writable"], RISK)

    def test_readonly_plugin_dir_is_ok(self):
        marks = levels(s07_02_report.build(facts(webdav={"writable": False})))
        self.assertEqual(marks["pluginsrc_writable"], OK)

    def test_unknown_writability_is_skip(self):
        marks = levels(s07_02_report.build(facts()))
        self.assertEqual(marks["pluginsrc_writable"], SKIP)

    def test_leftovers_and_staging_warn(self):
        marks = levels(s07_02_report.build(
            facts(webdav={"leftover_backups": ["pluginsrc_bak_1_ab"], "staging_present": True})))
        self.assertEqual(marks["leftover_backups"], WARN)
        self.assertEqual(marks["staging"], WARN)

    def test_verdict_counts_risks(self):
        report = s07_02_report.build(facts())
        self.assertIn("风险", report["verdict"])

    def test_clean_device_says_no_problem(self):
        root = dict(ROOT_OPEN, SOCAT="0", FAILED="0", ROOTHOME="/root", AK_DROPBEAR="0",
                    AK_HOME="0", PORTS="127.0.0.1:5000",
                    DISK="/dev/mapper/data_sec|100G|10G|90G|10%|/data")
        report = s07_02_report.build(facts(root=root, webdav={"writable": False}))
        self.assertEqual(report["verdict"], "未发现异常", levels(report))

    def test_malformed_count_fields_do_not_crash(self):
        root = dict(ROOT_OPEN, AK_DROPBEAR="0 0", AK_HOME="", FAILED="bad")
        report = s07_02_report.build(facts(root=root))
        marks = levels(report)
        self.assertEqual(marks["ssh_22"], INFO)      # 22 在监听、公钥按 0 计
        self.assertEqual(marks["failed_units"], OK)  # FAILED 解析失败按 0 计

    def test_as_int_extracts_first_integer_and_falls_back(self):
        self.assertEqual(s07_02_report._as_int("0 0"), 0)
        self.assertEqual(s07_02_report._as_int("12"), 12)
        self.assertEqual(s07_02_report._as_int("bad"), 0)
        self.assertEqual(s07_02_report._as_int("bad", default=7), 7)
        self.assertEqual(s07_02_report._as_int(None), 0)


class DiffTests(unittest.TestCase):
    def test_detects_nested_change(self):
        before = facts()
        after = facts(root=dict(ROOT_OPEN, ROOTHOME="/root"))
        changes = s07_02_report.diff(before, after)
        self.assertTrue(any("root.ROOTHOME" in line for line in changes), changes)

    def test_ignores_volatile_fields(self):
        before = s07_02_report.public(facts())     # 基线文件本身是脱敏后的
        after = facts(root=dict(ROOT_OPEN, UPTIME="5 days", MEM="1200/3800MB",
                                DISK="/dev/x 1G 1G 0 100% /data", SOCAT="7"),
                      webdav={"writable": None})
        self.assertEqual(s07_02_report.diff(before, after), [])

    def test_identity_is_not_reported_as_change(self):
        # 现值未脱敏、基线已脱敏，比较时必须先对齐，否则每次都报「身份变了」
        before = s07_02_report.public(facts())
        self.assertEqual(s07_02_report.diff(before, facts()), [])

    def test_lists_compare_by_value(self):
        changes = s07_02_report.diff(facts(), facts(webdav={"plugins": ["baidupan"]}))
        self.assertTrue(any("webdav.plugins" in line for line in changes), changes)


class PublicTests(unittest.TestCase):
    def test_masks_identity(self):
        masked = s07_02_report.public(facts())["identity"]
        self.assertEqual(masked["server_name"], "nas.….….0")
        self.assertEqual(masked["host"], "192.168.1.…")
        self.assertEqual(len(masked["did"]), 8)

    def test_save_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "results" / "status.json"
            s07_02_report.save(path, facts())
            self.assertTrue(path.is_file())
            loaded = s07_02_report.load(path)
            self.assertEqual(loaded["identity"]["server_name"], "nas.….….0")
            self.assertEqual(s07_02_report.load(Path(tmp) / "missing.json"), None)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["api"]["version"],
                             "1.0.10.499")


class MarkerTests(unittest.TestCase):
    def test_last_occurrence_wins_over_echo(self):
        text = ("root@nas:/# echo __PORTS__=$(ss -ltn | awk '{print $4}')\n"
                "__PORTS__=$(ss -ltn | awk '{print $4}')\n"
                "__PORTS__=*:22 127.0.0.1:5000\n")
        self.assertEqual(c04_01_raw.markers(text)["PORTS"], "*:22 127.0.0.1:5000")

    def test_missing_keys_are_absent(self):
        self.assertEqual(c04_01_raw.markers("nothing here"), {})


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TimedSocket:
    """按 mock 时钟模拟 recv 超时的替身：每次 recv 推进到上次 settimeout 的时长。"""

    def __init__(self, clock, initial=b"root@nas:~# "):
        self.clock = clock
        self.initial = initial
        self.timeouts = []
        self.sent = []
        self.recv_calls = 0

    def settimeout(self, value):
        self.timeouts.append(value)

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        self.recv_calls += 1
        if self.initial:
            data, self.initial = self.initial, b""
            return data
        self.clock.now += self.timeouts[-1]
        raise socket.timeout("idle")

    def close(self):
        pass


class BareSocket:
    """没有 settimeout 的旧式替身，run() 必须仍能工作。"""

    def __init__(self):
        self.sent = []

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        return b""

    def close(self):
        pass


class RawRunTimeoutTests(unittest.TestCase):
    """c04_01_raw.run 每次 recv 前按剩余时间收紧超时，短 wait 不再白等 0.8 秒。"""

    def _run(self, sock, **kwargs):
        # 必须和 socket 共用同一个假时钟，否则 recv 推进的时间看不到，循环不会结束
        clock = getattr(sock, "clock", None) or FakeClock()
        connect = mock.Mock(return_value=sock)
        with mock.patch.object(c04_01_raw.socket, "create_connection", connect), \
                mock.patch.object(c04_01_raw.time, "time", clock.time), \
                mock.patch.object(c04_01_raw.time, "sleep", clock.sleep):
            out = c04_01_raw.run("h", 2323, ["echo hi"], **kwargs)
        return out, clock

    def test_short_wait_uses_remaining_time_not_fixed_0_8(self):
        clock = FakeClock()
        sock = TimedSocket(clock)
        out, clock = self._run(sock, wait=0.15)
        self.assertEqual(out.strip(), "root@nas:~#")
        self.assertEqual(sock.timeouts[0], 0.8)
        self.assertEqual(len(sock.timeouts), 2)
        self.assertAlmostEqual(sock.timeouts[1], 0.15, places=6)
        # 从发送到退出只等了 wait 那么多，而不是 0.8 秒
        elapsed = clock.now - 1000.4
        self.assertAlmostEqual(elapsed, 0.15, places=6)

    def test_wait_longer_than_cap_is_clamped_to_0_8(self):
        clock = FakeClock()
        sock = TimedSocket(clock)
        self._run(sock, wait=2.0)
        self.assertTrue(all(value <= 0.8 + 1e-9 for value in sock.timeouts))
        self.assertEqual(sock.timeouts[1], 0.8)
        self.assertGreater(sock.recv_calls, 2)

    def test_tiny_wait_uses_minimum_0_05(self):
        clock = FakeClock()
        sock = TimedSocket(clock)
        self._run(sock, wait=0.01)
        self.assertEqual(len(sock.timeouts), 2)
        self.assertAlmostEqual(sock.timeouts[1], 0.05, places=6)

    def test_zero_wait_breaks_before_recv(self):
        clock = FakeClock()
        sock = TimedSocket(clock)
        self._run(sock, wait=0.0)
        self.assertEqual(sock.timeouts, [0.8])
        self.assertEqual(sock.recv_calls, 1)      # 只有最初探测提示符那一次

    def test_hold_loop_also_uses_dynamic_timeout(self):
        clock = FakeClock()
        sock = TimedSocket(clock)
        self._run(sock, wait=0.0, hold=0.25)
        self.assertEqual(len(sock.timeouts), 2)
        self.assertAlmostEqual(sock.timeouts[1], 0.25, places=6)

    def test_socket_without_settimeout_still_works(self):
        sock = BareSocket()
        out, _clock = self._run(sock, wait=0.2)
        self.assertEqual(out, "")
        self.assertEqual(sock.sent, [b"echo hi\n"])


class RootCommandGuardTests(unittest.TestCase):
    """ROOT_COMMANDS 必须仍是只读命令，且计数字段只输出单一整数。"""

    def setUp(self):
        c02_05_guard.configure("readonly", pool="pool0")

    def tearDown(self):
        c02_05_guard.reset()

    def test_root_commands_pass_readonly_guard(self):
        for line in s07_01_collect.ROOT_COMMANDS:
            with self.subTest(line=line):
                c02_05_guard.check_shell([line])

    def test_key_count_commands_pipe_grep_into_wc(self):
        joined = "\n".join(s07_01_collect.ROOT_COMMANDS)
        self.assertNotIn("|| echo 0", joined)
        counted = [line for line in s07_01_collect.ROOT_COMMANDS if "__AK_" in line]
        self.assertEqual(len(counted), 2)
        for line in counted:
            self.assertIn("grep -F 'ssh-'", line)
            self.assertIn("| wc -l)", line)


if __name__ == "__main__":
    unittest.main()
