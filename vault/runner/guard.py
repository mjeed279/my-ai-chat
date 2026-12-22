"""Egress proxy: the only way out for Cobalt, yt-dlp and FFmpeg.

It resolves each host itself, refuses any address that is not public, and connects to the address
it checked, so DNS rebinding and redirects cannot reach the home network or cloud metadata.
"""
import ipaddress
import select
import socket
import socketserver
import urllib.parse

PORTS = {80, 443}


def public_address(host, port):
    if port not in PORTS:
        raise PermissionError("port")
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips = [i[4][0].split("%")[0] for i in infos]
    for ip in ips:
        a = ipaddress.ip_address(ip)
        a = getattr(a, "ipv4_mapped", None) or getattr(a, "sixtofour", None) or a
        if not a.is_global or a.is_multicast or (a.version == 6 and a in ipaddress.ip_network("64:ff9b::/96")):
            raise PermissionError("private address")
    if not ips:
        raise OSError("no address")
    return ips


def connect(host, port):
    err = None
    for ip in sorted(public_address(host, port), key=lambda x: ":" in x):  # IPv4 first
        try:
            return socket.create_connection((ip, port), timeout=20)
        except OSError as e:
            err = e
    raise err


class Handler(socketserver.StreamRequestHandler):
    timeout = 600

    def handle(self):
        try:
            method, target, _ = self.rfile.readline(65536).decode("latin1").split(" ", 2)
        except ValueError:
            return
        heads = []
        while (line := self.rfile.readline(65536)) not in (b"\r\n", b"\n", b""):
            if len(heads) > 200:
                return
            heads.append(line)
        try:
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                up = connect(host.strip("[]"), int(port))
                self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
            else:
                u = urllib.parse.urlsplit(target)
                if u.scheme != "http":
                    raise PermissionError("scheme")
                up = connect(u.hostname, u.port or 80)
                path = urllib.parse.urlunsplit(("", "", u.path or "/", u.query, ""))
                keep = [h for h in heads if not h.lower().startswith((b"proxy-", b"connection:"))]
                up.sendall(f"{method} {path} HTTP/1.1\r\n".encode("latin1") + b"".join(keep) + b"Connection: close\r\n\r\n")
        except PermissionError:
            self.wfile.write(b"HTTP/1.1 403 Blocked\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        except (OSError, ValueError, UnicodeError):
            self.wfile.write(b"HTTP/1.1 502 Unreachable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        self.pipe(up)

    def pipe(self, up):
        c = self.connection
        up.settimeout(None)
        c.settimeout(None)
        with up:
            pending = self.rfile.peek() if select.select([c], [], [], 0)[0] else b""
            if pending:
                up.sendall(self.rfile.read1(len(pending)))
            socks = [c, up]
            while True:
                ready = select.select(socks, [], [], 600)[0]
                if not ready:
                    return
                for s in ready:
                    try:
                        d = s.recv(262144)
                        if not d:
                            return
                        (up if s is c else c).sendall(d)
                    except OSError:
                        return


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def serve(host="0.0.0.0", port=3128):
    return Server((host, port), Handler)
