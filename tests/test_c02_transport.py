"""c02_transport 的离线单测：chunked 解码、响应切分、读空连接、TLS 诊断行。"""
import socket
import sys
import unittest
from pathlib import Path


from minas_root.transport import tls as c02_01_tls, http_client as c02_02_http


class HttpParseTest(unittest.TestCase):
    def test_dechunk_multiple_chunks(self):
        body = b"3\r\nabc\r\n4\r\ndefg\r\n0\r\n\r\n"
        self.assertEqual(c02_02_http.dechunk(body), b"abcdefg")

    def test_dechunk_rejects_truncated_body(self):
        with self.assertRaises(OSError):
            c02_02_http.dechunk(b"10\r\nabc")

    def test_split_response_with_chunked_body(self):
        raw = (b"HTTP/1.1 207 Multi-Status\r\n"
               b"Transfer-Encoding: chunked\r\n\r\n"
               b"3\r\nabc\r\n0\r\n\r\n")
        code, head, body = c02_02_http.split_response(raw)
        self.assertEqual(code, 207)
        self.assertIn(b"chunked", head.lower())
        self.assertEqual(body, b"abc")

    def test_split_rejects_incomplete_response(self):
        with self.assertRaises(OSError):
            c02_02_http.split_response(b"HTTP/1.1 200 OK")

    def test_read_all_stops_when_peer_closes(self):
        reader, writer = socket.socketpair()
        try:
            writer.sendall(b"hello")
            writer.shutdown(socket.SHUT_WR)
            self.assertEqual(c02_02_http.read_all(reader, 1.0), b"hello")
        finally:
            reader.close()
            writer.close()


class TlsTest(unittest.TestCase):
    def test_describe_reports_runtime_facts(self):
        text = c02_01_tls.describe()
        for token in ("python=", "openssl=", "strict="):
            self.assertIn(token, text)

    def test_make_context_fails_cleanly_without_files(self):
        with self.assertRaises(OSError):
            c02_01_tls.make_context("no-such-ca.pem", "no-cert.pem", "no-key.pem")


if __name__ == "__main__":
    unittest.main()
