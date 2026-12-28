"""Small, request-local policy for the optional CPU runner. No torch or model import."""
from __future__ import annotations

from collections import deque
import math
import threading
import time
from statistics import median


class TurnSlot:
    """One opt-in prompt prefix in RAM. The caller owns inference; idle expiry
    and manual eviction can also run on the server thread. No text on disk.
    """
    TTL = 300

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._entry = self._active = None

    @staticmethod
    def valid(key):
        return isinstance(key, str) and len(key) == 32 and all(x in '0123456789abcdef' for x in key)

    def remember(self, key, prefix, state):
        if not self.valid(key):
            raise ValueError('Invalid glimmer_cache_id')
        with self._lock:
            if self._active == key:  # a matching forget may have arrived during prefill
                self._entry = (key, self.clock() + self.TTL, tuple(prefix), state)
            self._active = None

    def take(self, key):
        # Never expose a different chat's KV, even for identical prompts.
        with self._lock:
            self._active = key
            entry, self._entry = self._entry, None
            if entry and entry[0] == key and self.clock() < entry[1]:
                return entry[2:]

    def finish(self):
        with self._lock:
            self._active = None

    def expire(self, key=None):
        with self._lock:
            if key is not None and self._active == key:
                self._active = None
            item = self._entry
            if item and (item[0] == key or self.clock() >= item[1]):
                self._entry = None


class Planner:
    """Choose only between target-only and target-verified decoding.

    Observe the target, not the question or the language. The initial token
    includes prefill, so it cannot be used to estimate the cost of decoding.
    At most one experiment per answer; a paid-for failed probe stays committed.
    """
    MODES = ('off', 'auto', 'on')

    def __init__(self, mode, compatible, max_rows=8):
        if mode not in self.MODES:
            raise ValueError('glimmer_draft must be off, auto or on')
        self.width = 8
        self.allow_wide = max_rows >= 16
        self.mode = mode
        self.available = bool(compatible)
        self.draft = bool(compatible and mode == 'on')
        self.can_try = bool(compatible and mode == 'auto')
        self.reason = ('disabled' if mode == 'off' else 'incompatible' if not compatible
                       else 'requested' if self.draft else 'measuring')
        self._confidence = deque(maxlen=8)
        self._base = deque(maxlen=7)
        self._window = deque(maxlen=4)
        self._last = None
        self._trial_start = None
        self.base_s = None
        self.batches = 0
        self.verified_tokens = 0

    @staticmethod
    def confident(probs, remaining):
        # A deliberately conservative gate for CPU verification of eight rows.
        # This affects only whether to speculate, never which token is returned.
        return (remaining >= 12 and len(probs) >= 6
                and all(0 <= p <= 1 for p in probs)
                and sum(probs) >= .92 * len(probs)
                and probs[-1] >= .90
                and sum(p >= .94 for p in probs) >= len(probs) - 2)

    @staticmethod
    def beneficial(tokens, seconds, base_s, batches):
        return (batches > 0 and tokens >= batches * 2 and math.isfinite(seconds)
                and math.isfinite(base_s) and 0 < seconds < .94 * base_s * tokens)

    def ordinary(self, now, probability, remaining, *, echo=False):
        """Return True to stop at a committed boundary and resume in draft mode."""
        if not self.can_try:
            return False
        if self._last is not None and now > self._last:
            self._base.append(now - self._last)
        self._last = now
        # Echoing a supplied preamble is a poor predictor of how the new
        # content after it will decode. Require fresh confidence after a copy.
        if echo:
            self._confidence.clear()
            self.reason = 'echo'
            return False
        if probability is not None:
            self._confidence.append(probability)
        if len(self._base) >= 5 and self.confident(self._confidence, remaining):
            # Wide verification costs more, especially after a mismatch.
            # Reserve it for sustained, very predictable, longer sequences.
            if (self.allow_wide and remaining >= 56 and min(self._confidence) >= .95
                    and sum(self._confidence) >= .985 * len(self._confidence)):
                self.width = 16
            self.base_s = median(self._base)
            self._trial_start = now
            self.can_try = False
            self.draft = True
            self.reason = 'trial'
            return True
        if len(self._base) >= 5:
            self.reason = 'low_confidence'
        return False

    def verified(self, now, count, *, final=False):
        """Called only after a draft forward and full target verification."""
        self.batches += 1
        self.verified_tokens += count
        if self.mode == 'on':
            self.reason = 'forced'
            return False
        elapsed = now - self._trial_start
        self._trial_start = now
        self._window.append((count, elapsed))
        size = len(self._window)
        committed = sum(n for n, _ in self._window)
        # Don't repeat two consecutive completely rejected draft blocks.
        if size == 1 or (size == 2 and committed > 2):
            return False
        cost = sum(t for _, t in self._window)
        if not self.beneficial(committed, cost, self.base_s, size):
            # A clipped last block cannot trigger a switch that never ran.
            if final:
                self.reason = 'finished'
                return False
            self.reason = 'slow_draft'
            self.draft = False
            return True
        self.reason = 'profitable'
        return False

    def missing(self):
        self.draft = self.can_try = False
        self.reason = 'not_executed'

    def snapshot(self, final=False):
        reason = self.reason
        if final and not self.batches and reason in ('requested', 'trial', 'measuring'):
            reason = 'short'
        if reason in ('slow_draft', 'not_executed', 'incompatible'):
            actual = 'fallback'
        elif self.batches:
            actual = 'verified'
        else:
            actual = 'regular'
        return dict(requested=self.mode, actual=actual, reason=reason, compatible=self.available,
                    verified_batches=self.batches, verified_tokens=self.verified_tokens,
                    verification_rows=self.width if self.batches else 0)


class Boundary:
    """An extra stop condition, armed only after the model commits output.

    A DFlash verifier examines the original stop IDs *inside* a draft block.
    Never arm this flag until its post-commit callback. The generator then
    checkpoints KV, including the pending ID, as on any ordinary completion.
    """
    def __init__(self, stops):
        self.stops = frozenset(stops)
        self.pause = False

    def __contains__(self, token):
        return self.pause or token in self.stops


class Stream:
    """Cumulative UTF-8 decoder: never emit half a character or send an ID twice."""
    def __init__(self, emit):
        self.emit = emit
        self.text = ''

    def push(self, decoded, final=False):
        text = decoded if final else decoded.rstrip('\ufffd')
        if not text.startswith(self.text):
            raise ValueError('Decoded token prefix changed; restart this request')
        if len(text) > len(self.text):
            self.emit(text[len(self.text):])
            self.text = text


def prefix_length(previous, current, metadata, window, reserve=16):
    """Limit reuse to an exact, still-contiguous prefix. Always prefill >=1 token."""
    length = metadata.get('length')
    layers = metadata.get('caches')
    if (type(length) is not int or not 0 < length < window - reserve
            or metadata.get('position') != length or metadata.get('ring_extra') != reserve
            or not isinstance(layers, list) or not layers
            or not all(layer == {'index': length} for layer in layers)):
        return 0
    count = 0
    for a, b in zip(previous, current[:-1]):
        if a != b or count >= length:
            break
        count += 1
    return count
