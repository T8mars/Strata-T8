"""Private, CPU-only W4A8 projection for the pinned Muse-Glimmer checkpoint.

Imported only by the optional standalone runner, never by the regular server.
The caller serializes execution. No state or files in a shared ComfyUI are edited.
"""
from __future__ import annotations

import contextlib
import ctypes
import functools
import hashlib
from pathlib import Path
import threading
import time


class Kernels:
    def __init__(self, library, expected_sha256, threads):
        path = Path(library).resolve(strict=True)
        if (not 1 <= threads <= 20 or path.stat().st_size > 4 * 1024 * 1024
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256):
            raise ValueError('Check thread count and the locally built kernel SHA256')
        self.native = ctypes.CDLL(str(path))
        if self.native.use_vnni() != 1:
            raise ValueError('This optional runner requires AVX2 and AVX-VNNI')
        self.short = self.native.run_fp32
        self.short.argtypes = [ctypes.c_void_p] * 7 + [ctypes.c_int] * 5
        self.short.restype = ctypes.c_int
        self.long = self.native.run_vnni
        self.long.argtypes = [ctypes.c_void_p] * 6 + [ctypes.c_int] * 6
        self.long.restype = ctypes.c_int
        self.threads = threads
        self.scratch = None

    def prepare(self):
        import torch
        from comfy_kitchen.backends.eager import quantization
        self.torch = torch
        self.q = quantization
        self.scratch = torch.empty(12 * 1024**2, device='cpu', dtype=torch.int8)
        self.h = quantization._build_hadamard(256, device=torch.device('cpu'), dtype=torch.float32)
        self.grid = torch.arange(256, dtype=torch.uint8).view(torch.float8_e4m3fn).float().view(256, 1)

    def matrix(self, codes, rel, codebook, channels):
        """Validate immutable layout before taking any native pointers."""
        torch = self.torch
        if (codes.ndim != 2 or codes.dtype != torch.int8
                or rel.dtype != torch.float8_e4m3fn or codebook.numel() != 16
                or any(v.device.type != 'cpu' or not v.is_contiguous() or v.layout != torch.strided
                       for v in (codes, rel, codebook, channels))):
            raise ValueError('Unsupported CPU W4A8 tensor layout')
        n, half = codes.shape
        k = half * 2
        if (not 4 <= n <= 262144 or n % 4 or not 256 <= k <= 32768 or k % 256
                or rel.shape != (n, k // 16) or channels.numel() != n):
            raise ValueError('Unexpected W4A8 dimensions')
        # Eager reference: decode each FP8 byte, multiply by the 16-entry
        # codebook, round to even, clamp. One 4 KiB LUT per matrix.
        lut = (self.grid * codebook.float().reshape(1, 16)).round().clamp_(-127, 127).to(torch.int8).contiguous()
        return codes, rel, lut, channels.float().reshape(1, n).contiguous(), k, n

    def linear(self, prepared, x):
        torch = self.torch
        codes, rel, lut, channel, k, n = prepared
        if (x.device.type != 'cpu' or x.dtype != torch.float32 or x.ndim < 2 or x.shape[-1] != k
                or x.numel() == 0 or torch.is_grad_enabled()):
            raise ValueError('Expected nonempty CPU FP32 inference activations')
        shape = (*x.shape[:-1], n)
        rows = x.reshape(-1, k)
        if rows.size(0) > 256:
            return torch.cat([self.linear(prepared, part) for part in rows.split(192)]).reshape(shape)
        m = rows.size(0)
        z = self.q._rotate_activation(rows, self.h, 256).reshape(m, k).contiguous()
        tmp = self.scratch
        if m <= 8:
            output = torch.empty((m, n), dtype=torch.float32, device='cpu')
            rc = self.short(z.data_ptr(), codes.data_ptr(), rel.data_ptr(), lut.data_ptr(),
                            channel.data_ptr(), output.data_ptr(), tmp.data_ptr(),
                            m, k, n, self.threads, tmp.numel())
        else:
            activation, scale = self.q.quantize_int8_rowwise(z)
            activation = activation.contiguous()
            if (activation.dtype != torch.int8 or activation.shape != (m, k)
                    or activation.device.type != 'cpu'):
                raise ValueError('Invalid activation quantization')
            acc = torch.empty((m, n), dtype=torch.int32, device='cpu')
            rc = self.long(activation.data_ptr(), codes.data_ptr(), rel.data_ptr(), lut.data_ptr(),
                           acc.data_ptr(), tmp.data_ptr(), m, k, n, self.threads, tmp.numel(), 9)
            if not rc:
                output = acc.float() * (scale.float() * channel)
        if rc:
            raise RuntimeError(f'W4A8 kernel rejected the input ({rc})')
        return output.reshape(shape)


def prepare_selector(torch, model):
    """Promote only the two FP16/BF16 selectors; no cast of the main weights."""
    draft = getattr(model, 'dflash', None)
    selector = getattr(draft, 'candidate_selector', None)
    if selector is None or not hasattr(model, '_dflash_dtype_compatible'):
        return False
    replacements = []
    for key in ('predecessor_codebook', 'successor_codebook'):
        layer = getattr(selector, key, None)
        old = getattr(layer, 'weight', None)
        if (not isinstance(old, torch.Tensor) or old.device.type != 'cpu'
                or old.dtype not in (torch.float32, torch.bfloat16, torch.float16)):
            return False
        if old.dtype != torch.float32:
            new = old.detach().float()
            if not torch.equal(new.to(old.dtype), old):
                return False
            replacements.append((layer, old, torch.nn.Parameter(new, requires_grad=False)))
    for layer, _, new in replacements:
        layer.weight = new
    if model._dflash_dtype_compatible(draft, torch.float32):
        return True
    for layer, old, _ in replacements:
        layer.weight = old
    return False


class Accelerated:
    """Operate only on the CLIP owned by this private, single-flight process."""
    def __init__(self, model, kernels):
        import torch
        self.model = model
        self.head = model.model.lm_head
        self.torch = torch
        self.kernels = kernels
        self.probe = False
        self.confidence = None
        self.draft_calls = 0
        self.calls = 0
        self.heartbeat = None
        layers = []
        for layer in model.modules():
            if getattr(layer, 'quant_format', None) != 'asym_w4a8_int8':
                continue
            w = layer.weight
            p = w._params
            if (layer.bias is not None or p.transposed or p.mma_packed or p.correction is not None
                    or p.codebook is None or p.group_size != 16 or p.convrot_groupsize != 256
                    or layer.weight_function or layer.bias_function):
                raise ValueError('This checkpoint has an unsupported projection or adapter')
            matrix = kernels.matrix(w._qdata, p.scale, p.codebook, p.s_channel)
            layers.append((layer, w, matrix))
        if len(layers) != 452 or not any(layer is self.head for layer, _, _ in layers):
            raise ValueError('Expected the pinned 452-layer W4A8 layout, including the output projection')
        for layer, weight, matrix in layers:
            layer.forward = functools.partial(self._linear, layer, weight, matrix)
        model._logits = self._logits
        self.available = prepare_selector(torch, model)
        if self.available:
            model.dflash.register_forward_hook(self._observed)

    def _linear(self, layer, weight, matrix, x):
        if self.heartbeat and time.monotonic() >= self.pulse:
            self.heartbeat()
            self.pulse = time.monotonic() + 1.5
        if layer.weight is not weight:
            raise RuntimeError('CPU projection changed; reload the standalone runner')
        result = self.kernels.linear(matrix, x)
        self.calls += 1
        return result

    def _logits(self, x):
        c = self.model.model.config
        y = self.head(x) * c.output_multiplier
        y = self.torch.tanh(y / c.final_logit_softcapping) * c.final_logit_softcapping
        if self.probe and y.shape[-2] == 1:
            self.confidence = self.torch.softmax(y[0, -1], dim=-1).max().item()
        return y

    def _observed(self, *unused):
        self.draft_calls += 1

    @contextlib.contextmanager
    def projection(self, draft):
        # ComfyUI's drafter calls functional.linear on the raw head rather
        # than head.forward. Only that call needs the unscaled W4 projection.
        if not draft:
            yield
            return
        import comfy.ops
        original = comfy.ops.CastBiasWeightContext
        head, torch = self.head, self.torch
        owner = threading.get_ident()

        class RawHead:
            @classmethod
            def __torch_function__(cls, function, types, args=(), kwargs=None):
                if function is not torch.nn.functional.linear or len(args) != 2 or kwargs:
                    raise RuntimeError('Unsupported DFlash projection')
                return head(args[0])

        def context(*args, **kwargs):
            if (threading.get_ident() == owner and len(args) > 1
                    and args[0] is head and args[1].device.type == 'cpu'):
                return contextlib.nullcontext((RawHead(), None))
            return original(*args, **kwargs)

        comfy.ops.CastBiasWeightContext = context
        try:
            yield
        finally:
            comfy.ops.CastBiasWeightContext = original
