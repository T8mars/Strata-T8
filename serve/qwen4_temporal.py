"""Native Qwen4 media, contract SQV1. JSON clients cannot manufacture a TemporalPair."""
from __future__ import annotations
import hashlib
import struct

API_ID = 'qwen4-35b-a3b-openuncensored-q4_k_m'
SQV1 = 0x31565153
WIDTH = 2048
VIDEO_PAD = 248057


def _read_grid(path, rows, limit):
    with path.open('rb') as stream:
        header = stream.read(20)
    if len(header) != 20:
        raise ValueError('Qwen4 temporal encoder returned an invalid SQV1 grid')
    magic, written, nx, ny, width = struct.unpack('<5i', header)
    if (magic != SQV1 or width != WIDTH or written != rows or not 1 <= rows <= limit
            or min(nx, ny) < 1 or rows != nx * ny or path.stat().st_size != 20 + 4 * WIDTH * rows):
        raise ValueError('Qwen4 temporal encoder returned an invalid SQV1 grid')
    return nx, ny


def _remember_grid(reader, rows, nx, ny):
    reader.last_qwen4_grid = {"protocol":"SQV1","input_frames":2,"grid_thw":[1,ny*2,nx*2],
                              "tokens":rows,"embedding_width":WIDTH}


class TemporalPair(str):
    """An internal image slot for the chat renderer, replaced by real video tokens before inference."""
    def __new__(cls, first, second):
        # The order matters. A still image, AB and BA must have three distinct cache keys.
        h = hashlib.sha256(b'Strata-Qwen4-SQV1\0')
        for frame in (first, second):
            h.update(len(frame).to_bytes(8,'little')); h.update(frame)
        key = h.hexdigest()[:32]
        obj = super().__new__(cls, 'data:application/x-strata-qwen4-pair,'+key)
        obj.first, obj.second, obj.key = first, second, key
        return obj

    def encode_native(self, reader, timeout):
        with reader.lock:
            if reader._ensure_dir() and reader.alive():
                reader.restart()
            if not reader.alive() or not getattr(reader, 'qwen4_temporal', False):
                raise ValueError('Qwen4 native-video reader did not negotiate SQV1/2048')
            limit = reader.max_tokens or 16384
            if self.key in reader.cache:
                item = reader.cache.pop(self.key)
                try:
                    nx, ny = _read_grid(*item, limit)
                except (ValueError, OSError):
                    pass  # Missing or incomplete scratch entry: encode it again.
                else:
                    reader.cache[self.key] = item
                    _remember_grid(reader, item[1], nx, ny)
                    return item
            left, right, out = (reader.dir/(self.key+s) for s in ('.a.png','.b.png','.sqv'))
            try:
                left.write_bytes(self.first); right.write_bytes(self.second)
                reader.proc.stdin.write(f'ENCV "{left.name}" "{right.name}" "{out.name}"\n')
                reader.proc.stdin.flush()
                words = reader._readline(timeout, 'Qwen4 temporal encoder timed out').strip().split()
                if len(words) != 5 or words[0] != 'OK':
                    raise ValueError('Qwen4 temporal encode failed: '+' '.join(words)[:240])
                rows, nx, ny = map(int,words[1:4])
                if _read_grid(out, rows, limit) != (nx, ny):
                    raise ValueError('Qwen4 temporal encoder returned an invalid SQV1 grid')
                _remember_grid(reader, rows, nx, ny)
                reader.cache[self.key] = (out,rows)
                return out,rows
            except (RuntimeError, BrokenPipeError, TimeoutError):
                # Do not reuse a stream with an outstanding/unread reply.
                reader.unload()
                out.unlink(missing_ok=True)
                raise
            except Exception:
                out.unlink(missing_ok=True)
                raise
            finally:
                left.unlink(missing_ok=True); right.unlink(missing_ok=True)


def native_items(part, load_image):
    from .video import expand_videos
    # Existing decoder imposes the byte/pixel budgets, normalizes orientation and
    # dimensions, keeps frame order and duplicates only the odd tail.
    result = expand_videos([{'role':'user','content':[part]}],load_image,lambda:None)
    pairs = result[0]['content'][0]['pairs']
    items = []
    for pair in pairs:
        # The decoder already calculated the relative midpoint from source PTS.
        # Reuse it instead of subtracting an absolute origin again near a rounding boundary.
        stamp = pair['timestamp_s']
        items.extend([{'type':'text','text':f'<{stamp:.1f} seconds>'},
                      {'type':'image_url','image_url':{'url':TemporalPair(*pair['pair'])}}])
    return items
