"""Bounded HTTP/1.1 loopback server for the offline fixture."""

import contextlib
import http.server
import re
import threading


def incoming(headers, source):
    limit = 256 * 1024
    encoding = headers.get("Transfer-Encoding", "").lower()
    if not encoding:
        size = int(headers.get("Content-Length", "0"))
        if not 0 <= size <= limit:
            raise ValueError("request length outside fixture limits")
        data = source.read(size)
        if len(data) != size:
            raise ValueError("truncated body")
        return data or None
    if encoding != "chunked" or "Content-Length" in headers:
        raise ValueError("unexpected framing")
    chunks = []
    while len(chunks) < 1024:
        line = source.readline(32)
        if not re.fullmatch(rb"[0-9a-fA-F]+\r\n", line):
            raise ValueError("invalid chunk length")
        size = int(line, 16)
        if not size:
            if source.read(2) != b"\r\n":
                raise ValueError("unexpected trailers")
            return chunks
        if size > limit:
            raise ValueError("request length outside fixture limits")
        data = source.read(size)
        if len(data) != size or source.read(2) != b"\r\n":
            raise ValueError("truncated chunk")
        chunks.append(data)
        limit -= size
    raise ValueError("too many chunks")


@contextlib.contextmanager
def relay(ctx, plane):
    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def handle_call(self):
            try:
                self.connection.settimeout(45)
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower()
                    not in {"connection", "host", "content-length", "transfer-encoding"}
                }
                data = incoming(self.headers, self.rfile)
                code, body, out = ctx.dispatch(plane, self.command, self.path, data, headers)
                self.send_response(code)
                for h, v in out:
                    if h.lower() not in {"server", "date"}:
                        self.send_header(h, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as exc:
                ctx.errors.append(
                    [plane, type(exc).__name__, self.command, self.path.split("?")[0]]
                )
                self.send_error(502)

        do_GET = do_POST = do_DELETE = handle_call

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as srv:
        thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield srv.server_port
        finally:
            srv.shutdown()
            thread.join(5)
