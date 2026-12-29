"""Private NGINX auth_request gate for one stateless service. Run beside the proxy."""

import argparse
import logging
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

if __package__:
    from .bumblecd import Client, NoRedirect
else:
    from bumblecd import Client, NoRedirect


class Gate:
    def __init__(self, client, service, url):
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.fragment or parts.query or "\\" in url or service <= 0):
            raise ValueError("Provide a fixed, private HTTP readiness URL and service ID.")
        self.client, self.service, self.url = client, service, url
        self.last = float("-inf")
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.ready = threading.Event()
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def wait(self, timeout=120):
        with self.lock:
            self.last = time.monotonic()
            self.wake.set()
        return self.ready.wait(timeout)

    def probe(self):
        try:
            with self.opener.open(Request(self.url), timeout=2) as response:
                return 200 <= response.status < 300
        except OSError:
            return False

    def run(self, stop=None):
        stop = stop or threading.Event()
        due, previous = 0, None
        while not stop.is_set():
            self.wake.clear()
            with self.lock:
                now = time.monotonic()
                active = now - self.last < 150
            if not active:
                self.ready.clear()
            if previous != active or now >= due:
                try:
                    self.client.signal(self.service, "custom", int(active))
                    previous, due = active, now + 20
                except (OSError, ValueError):
                    logging.warning("Demand reporting failed for service %s", self.service)
                    stop.wait(2)
                    continue
            if active:
                (self.ready.set if self.probe() else self.ready.clear)()
                stop.wait(1)
            else:
                self.wake.wait(20)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        allowed = self.path == "/wake" and self.server.gate.wait()
        self.send_response_only(204 if allowed else 403)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", type=int, required=True)
    parser.add_argument("--ready", required=True)
    parser.add_argument("--port", type=int, default=9091)
    args = parser.parse_args()
    gate = Gate(Client.from_environment(), args.service, args.ready)

    class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
        daemon_threads = True
        slots = threading.BoundedSemaphore(64)

        def process_request(self, request, client_address):
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            request.settimeout(5)
            super().process_request(request, client_address)

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    with Server(("127.0.0.1", args.port), Handler) as server:
        server.gate = gate
        threading.Thread(target=gate.run, daemon=True).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
