"""Bound concurrent HTTPS requests to local SixCount services."""

from http.server import ThreadingHTTPServer
from threading import BoundedSemaphore


class BoundedTLSServer(ThreadingHTTPServer):
    def __init__(self, address, handler, tls):
        self.tls = tls
        self.capacity = BoundedSemaphore(24)
        super().__init__(address, handler)

    def get_request(self):
        connection, address = super().get_request()
        try:
            connection.settimeout(10)
            return self.tls.wrap_socket(connection, server_side=True, do_handshake_on_connect=False), address
        except OSError:
            connection.close()
            raise

    def process_request(self, request, address):
        if not self.capacity.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.capacity.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.capacity.release()
