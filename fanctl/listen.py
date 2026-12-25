"""The web server's sockets: TCP, with HTTPS when it is set up, and a local Unix socket for the command
line. They start after the control loops and apart from them: an address that is not there yet is tried
again, and never replaced by a wider one."""

import logging
import os
import socket
import socketserver
import ssl
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("fanctl.listen")


class BoundedServer(ThreadingHTTPServer):
    """A thread per request, but never more than MAX_REQUESTS at once: a flood of slow or idle
    connections waits its turn instead of using up threads and memory."""
    MAX_REQUESTS = 64
    WAIT = 10  # seconds a request waits for a free slot
    request_queue_size = 64  # connections the kernel holds before accept(); a proxy opens many at once
    daemon_threads = True
    context = None  # HTTPS
    local = False

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.slots = threading.BoundedSemaphore(self.MAX_REQUESTS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(timeout=self.WAIT):  # busy: refuse this one rather than queue forever
            try:  # with an answer: a silently closed connection reaches the browser as a proxy's 502
                request.settimeout(1)
                request.recv(65536)  # the request itself: closing with it unread would reset the connection
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                b"Retry-After: 5\r\nConnection: close\r\n\r\n"
                                b'{"error": "too many requests at once; try again in a moment"}')
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            if self.context:  # here, not at accept: a client that never says hello holds up nobody else
                request = self.secure(request)
                if request is None:
                    return
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def secure(self, request):
        try:
            request.settimeout(10)
            if request.recv(1, socket.MSG_PEEK) not in (b"\x16", b""):  # plain HTTP: someone typed the address without https
                self.to_https(request)
                return None
            return self.context.wrap_socket(request, server_side=True)
        except (OSError, ValueError):  # ssl.SSLError is an OSError: a browser that does not trust the certificate yet
            self.shutdown_request(request)
            return None

    def to_https(self, request):
        head = request.recv(8192).decode("latin-1")
        lines = head.split("\r\n")
        host = next((ln.split(":", 1)[1].strip() for ln in lines[1:] if ln.lower().startswith("host:")), "")
        path = lines[0].split(" ")[1] if lines[0].count(" ") == 2 else "/"
        if path == "/livez":  # a health check on this machine, which has no reason to know the certificate
            request.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 3\r\nConnection: close\r\n\r\nok\n")
            return self.shutdown_request(request)
        ok = host and path.startswith("/") and all(c.isalnum() or c in ".-:[]" for c in host) and path.isprintable()
        answer = f"HTTP/1.0 307 Temporary Redirect\r\nLocation: https://{host}{path}\r\n" if ok else "HTTP/1.0 400 Bad Request\r\n"
        request.sendall((answer + "Content-Length: 0\r\nConnection: close\r\n\r\n").encode("latin-1"))
        self.shutdown_request(request)

    def handle_error(self, request, client_address):
        log.debug("a connection from %s ended early", client_address)


class LocalServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """The same pages and API on a Unix socket: who may open it (its owner and group) is an admin here."""
    daemon_threads = True
    local = True

    def get_request(self):
        request, _ = super().get_request()
        return request, ("local", 0)

    def handle_error(self, request, client_address):
        pass


def tls_context(cert, key):
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    c.minimum_version = ssl.TLSVersion.TLSv1_2
    c.load_cert_chain(cert, key)
    return c


def serve_local(path, handler):
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        umask = os.umask(0o117)
        try:
            server = LocalServer(str(path), handler)
        finally:
            os.umask(umask)
    except OSError as e:
        log.error("no local socket at %s: %s", path, e.strerror or e)
        return None
    threading.Thread(target=server.serve_forever, daemon=True, name="local-web").start()
    return server


def serve(bind, port, handler, context=None, stop=None):
    """Listen for as long as the program runs. An address that cannot be used is tried again every few seconds."""
    said = None
    while not (stop and stop.is_set()):
        try:
            server = BoundedServer((bind, port), handler)
        except OSError as e:
            if said != str(e):
                said = str(e)
                log.error("cannot listen on %s:%s (%s); the fans are looked after all the same, trying again", bind, port, e.strerror or e)
            time.sleep(5)
            continue
        server.context = context
        log.info("listening on %s://%s:%s", "https" if context else "http", bind, port)
        said = None
        server.serve_forever()
