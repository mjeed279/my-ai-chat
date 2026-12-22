import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "vault/runner"))
import guard  # noqa: E402


def resolver(*ips):
    return mock.patch.object(guard.socket, "getaddrinfo", lambda h, p, **k: [(0, 0, 0, "", (ip, p)) for ip in ips])


class Guard(unittest.TestCase):
    def test_private_and_mixed_answers_are_refused(self):
        for ips in (["127.0.0.1"], ["10.1.2.3"], ["192.168.1.1"], ["172.16.0.1"], ["169.254.169.254"], ["100.64.0.1"], ["0.0.0.0"], ["224.0.0.1"], ["::1"], ["fe80::1"], ["fd00::1"],
                    ["::ffff:127.0.0.1"], ["64:ff9b::7f00:1"], ["2002:7f00:1::"], ["93.184.215.14", "10.0.0.1"]):  # last: DNS rebinding
            with resolver(*ips), self.assertRaises(PermissionError, msg=ips):
                guard.public_address("site.example", 443)
        with resolver("93.184.215.14"):
            self.assertEqual(guard.public_address("site.example", 443), ["93.184.215.14"])
            with self.assertRaises(PermissionError):
                guard.public_address("site.example", 22)

    def test_live_proxy_blocks_internal_connect_and_get(self):
        s = guard.serve("127.0.0.1", 0)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        for line in ("CONNECT 127.0.0.1:443 HTTP/1.1", "CONNECT localhost:443 HTTP/1.1", "GET http://169.254.169.254/latest/ HTTP/1.1", "GET http://[::1]/ HTTP/1.1", "GET file:///etc/passwd HTTP/1.1"):
            with socket.create_connection(s.server_address) as c:
                c.sendall((line + "\r\nHost: x\r\n\r\n").encode())
                self.assertTrue(c.recv(100).startswith(b"HTTP/1.1 403"), line)
        s.shutdown()
        s.server_close()


if __name__ == "__main__":
    unittest.main()
