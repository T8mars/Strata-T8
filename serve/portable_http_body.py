"""Bounded request reader shared by the T8 legacy and component handlers."""
import json
import re
import time

def _json_value(value):
    # Frontend/template walks use Python recursion; reject deeper data before loading.
    pending = [(value, 0)]
    while pending:
        node, depth = pending.pop()
        if isinstance(node, (dict, list)):
            if depth >= 128:
                raise ValueError('JSON nesting exceeds 128 levels')
            pending.extend((part, depth + 1) for part in (node.values() if isinstance(node, dict) else node))
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
    return value


class PortableBody:
    BODY_SECONDS = 30

    def _read_chunked(self, limit: int, keep: bool = True, deadline: float | None = None) -> bytes:
        """Decode a chunked body: at most `limit` bytes (BadBody 413 beyond it - the size is checked before a chunk
        is read, so a huge announced chunk is never allocated), BadBody 400 for a malformed one.  keep=False reads
        and drops it (the drain); `deadline` (monotonic) ends the read early."""
        def read_part(size):
            if deadline is not None:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    raise self.body_error(400, "the chunked request body timed out")
                self.connection.settimeout(wait)
            try:
                # read() can wait across arbitrarily many socket reads, each extending a socket timeout.
                return self.rfile.read1(size) if deadline is not None else self.rfile.read(size)
            except OSError:
                raise self.body_error(400, "the chunked request body timed out or ended early") from None

        def read_line(limit):
            if deadline is None:
                return self.rfile.readline(limit)
            line = bytearray()
            while len(line) < limit:
                byte = read_part(1)
                line.extend(byte)
                if not byte or byte == b"\n":
                    break
            return bytes(line)

        parts, total = [], 0
        while True:
            line = read_line(1025)
            if not line.endswith(b"\r\n"):
                raise self.body_error(400, "malformed chunked request body")
            size_text = line[:-2].split(b";", 1)[0]
            if not re.fullmatch(rb"[0-9a-fA-F]+", size_text):
                raise self.body_error(400, "malformed chunk size in the request body")
            size = int(size_text, 16)
            if size == 0:
                for _ in range(64):                       # the trailers, up to the blank line
                    trailer = read_line(8193)
                    if trailer == b"\r\n":
                        return b"".join(parts)
                    if (not trailer.endswith(b"\r\n") or b":" not in trailer
                            or len(trailer) > 8192):
                        raise self.body_error(400, "malformed chunked request trailers")
                raise self.body_error(400, "too many chunked request trailers")
            total += size
            if total > limit:
                self.close_connection = True
                raise self.body_error(413, f"the request body is larger than {limit >> 20} MiB")
            left = size
            while left > 0:
                piece = read_part(min(left, 1 << 20))
                if not piece:
                    raise self.body_error(400, "the chunked request body ended early")
                left -= len(piece)
                if keep:
                    parts.append(piece)
            ending = b""
            while len(ending) < 2:
                piece = read_part(2 - len(ending))
                if not piece:
                    break
                ending += piece
            if ending != b"\r\n":
                raise self.body_error(400, "malformed chunked request body")

    def _read_body(self, limit):
        """Reject ambiguous framing and consume a bounded body before any operation."""
        lengths = self.headers.get_all('Content-Length', [])
        encodings = self.headers.get_all('Transfer-Encoding', [])
        if len(lengths) > 1 or (encodings and (lengths or len(encodings) != 1
                or encodings[0].strip().lower() != 'chunked')):
            self._json(400, {'error': {'message': 'unsupported or ambiguous request framing'}})
            return None
        if encodings:
            timeout = self.connection.gettimeout()
            self.body_read = True
            try:
                return self._read_chunked(limit, deadline=time.monotonic() + self.BODY_SECONDS)
            except OSError:
                raise self.body_error(400, 'incomplete chunked request body') from None
            finally:
                self.connection.settimeout(timeout)
        try:
            raw = lengths[0] if lengths else '0'
            if not re.fullmatch(r'[0-9]+', raw.strip()):
                raise ValueError('invalid length')
            length = int(raw)
        except (ValueError, TypeError):
            self._json(400, {"error": {"message": "invalid Content-Length"}})
            return None
        if length > limit:
            self._json(413, {'error': {'message': f'request body is limited to {limit} bytes (STRATA_MAX_BODY_MIB configures inference requests)'}})
            return None
        timeout = self.connection.gettimeout()
        try:
            deadline = time.monotonic() + self.BODY_SECONDS
            parts, left = [], length
            while left:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('request body deadline exceeded')
                self.connection.settimeout(remaining)
                piece = self.rfile.read1(min(left, 1 << 20))
                if not piece:
                    break
                parts.append(piece)
                left -= len(piece)
            body = b''.join(parts)
        except OSError:
            body = None
        finally:
            self.connection.settimeout(timeout)
        self.body_read = True
        if body is None or len(body) != length:
            self._json(400, {'error': {'message': 'incomplete request body'}})
            return None
        return body

    def _request_json(self):
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError('duplicate JSON member')
                result[key] = value
            return result
        def constant(value):
            raise ValueError('nonfinite JSON number')
        try:
            value = json.loads(self.request_body or b'{}', object_pairs_hook=pairs, parse_constant=constant)
            # Also reject overflowing exponent numbers and unpaired escaped UTF-16 surrogates.
            return _json_value(value)
        except RecursionError:
            raise ValueError('request JSON is too deeply nested') from None
