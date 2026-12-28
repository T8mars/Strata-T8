"""Optional Muse-Glimmer W4A8 CPU server. Own interpreter, CPU, loopback only.

Run explicitly, with a trusted ComfyUI source directory and a locally built
AVX-VNNI kernel. No ComfyUI server, shared queue, custom nodes or downloads.
"""
from __future__ import annotations

import argparse
import ctypes
import functools
import json
import os
from pathlib import Path
import socket
import struct
import sys
import time
import webbrowser
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
from tools.glimmer_policy import Boundary, Planner, Stream, TurnSlot, prefix_length
from tools.glimmer_w4 import Accelerated, Kernels
from tools.portable_comfy_server import handler
from tools.portable_glimmer import checked, stamp

CONTEXT = 4096
RESERVE = 16


def performance_mask(data, allowed, limit):
    """Pick one logical processor from each available high-performance core."""
    classes = {}
    pos = 0
    while pos < len(data):
        if len(data) - pos < 8:
            return 0
        size, kind = struct.unpack_from('<II', data, pos)
        if size < 8 or size > len(data) - pos:
            return 0
        if kind == 0 and size >= 20:
            group, logical, core, _, _, efficiency, flags = struct.unpack_from('<H6B', data, pos + 12)
            if group != 0 or logical >= 64:
                return 0  # Multi-group systems keep the OS scheduler.
            cls = classes.setdefault(efficiency, {})
            bit = 1 << logical
            if (allowed & bit) and not (flags & 2 and not flags & 4):
                cls.setdefault(core, bit)
        pos += size
    if len(classes) < 2 or len(classes[max(classes)]) < 4:
        return 0
    return sum(list(classes[max(classes)].values())[:limit])


def performance_cores(limit):
    """Opt-in. Affect only this private process, never other running programs."""
    if sys.platform != 'win32':
        return limit
    try:
        dll = ctypes.windll.kernel32
        dll.GetCurrentProcess.restype = ctypes.c_void_p
        process = ctypes.c_void_p(dll.GetCurrentProcess())
        allowed, system = ctypes.c_size_t(), ctypes.c_size_t()
        if not dll.GetProcessAffinityMask(process, ctypes.byref(allowed), ctypes.byref(system)):
            return limit
        size = ctypes.c_uint32()
        dll.GetSystemCpuSetInformation(None, 0, ctypes.byref(size), process, 0)
        if not 20 <= size.value <= 1024**2:
            return limit
        data = ctypes.create_string_buffer(size.value)
        if dll.GetSystemCpuSetInformation(data, size, ctypes.byref(size), process, 0):
            mask = performance_mask(data.raw[:size.value], allowed.value, limit)
            if mask and dll.SetProcessAffinityMask(process, ctypes.c_size_t(mask)):
                print(f'CPU: {mask.bit_count()} performance cores for this process only', flush=True)
                return mask.bit_count()
    except (AttributeError, OSError):
        pass
    return limit


def memory_check():
    if sys.platform == 'win32':
        # MEMORYSTATUSEX: DWORD length, load; DWORDLONG totalPhys, availPhys, ...
        data = ctypes.create_string_buffer(64)
        struct.pack_into('<I', data, 0, 64)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(data):
            if struct.unpack_from('<Q', data.raw, 16)[0] < 32 * 1024**3:
                raise RuntimeError('可用系统内存不足 32 GiB，请先保存工作并释放内存。')


def load_clip(comfy, model, work, threads):
    os.environ.update(CUDA_VISIBLE_DEVICES='-1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                      OMP_NUM_THREADS=str(threads), MKL_NUM_THREADS=str(threads), KMP_BLOCKTIME='0',
                      HF_HOME=str(work / 'hf'), TORCH_HOME=str(work / 'torch'))
    if not (comfy / 'comfy/text_encoders/muse_glimmer.py').is_file():
        raise ValueError('请指定带 Muse-Glimmer、DFlash 和 token_stream 的 ComfyUI 源码目录')
    sys.path.insert(0, str(comfy))
    saved = sys.argv
    try:
        sys.argv = ['glimmer-cpu', '--cpu', '--fp32-text-enc', '--disable-cuda-graphs',
                    '--disable-all-custom-nodes', '--offline', '--base-directory', str(work)]
        import comfy.options
        comfy.options.enable_args_parsing()
        import comfy.cli_args
        import comfy.model_management
        import comfy.sd
        import comfy.utils
        import torch
    finally:
        sys.argv = saved
    torch.set_num_threads(threads)
    if comfy.model_management.get_torch_device().type != 'cpu':
        raise RuntimeError('This launcher never uses CUDA')
    comfy.utils.set_progress_bar_enabled(False)
    with torch.inference_mode():
        clip = comfy.sd.load_clip(ckpt_paths=[str(model)], embedding_directory=[])
        clip.load_model(clip.tokenize('x'))
    return clip


class Runner:
    """Used under the bridge's single-flight mutex; status reads see only snapshots."""
    turns = None

    def __init__(self, clip, kernels, path, mark, default, cache=True):
        import torch
        from comfy.model_state import ModelState
        from comfy.text_encoders.muse_glimmer import SPEC_ROWS
        from comfy.text_encoders.token_stream import stream_generated_tokens
        self.torch, self.state_type, self.observe = torch, ModelState, stream_generated_tokens
        self.max_rows = SPEC_ROWS
        self.clip, self.path, self.mark, self.default = clip, path, mark, default
        self.model = clip.cond_stage_model.muse_glimmer.transformer
        self._cache = None
        self.turns = TurnSlot() if cache else None
        self.template = []
        with torch.inference_mode():
            kernels.prepare()
            self.fast = Accelerated(self.model, kernels)
            if cache:
                # Cache the public built-in template, not questions, answers or a custom system prompt.
                for x, y in zip(self.tokenize('a'), self.tokenize('b')):
                    if x != y:
                        break
                    self.template.append(x)
        self.status = dict(Planner(default, self.fast.available).snapshot(), stage='idle',
                           reused_tokens=0, generated_tokens=0)

    def tokenize(self, prompt, system=''):
        rows = self.clip.tokenize(prompt, skip_template=False, thinking=False,
                                  system_prompt=system)['muse_glimmer']
        if len(rows) != 1 or not rows[0] or not all(isinstance(t[0], int) for t in rows[0]):
            raise ValueError('Only one text sequence is supported')
        return rows[0]

    def prepare(self, workflow, mode, *, session=None):
        if session is not None and (not self.turns or not self.turns.valid(session)):
            raise ValueError('Invalid or disabled glimmer_cache_id')
        if mode not in Planner.MODES:
            raise ValueError('glimmer_draft must be off, auto or on')
        if stamp(self.path) != self.mark:
            self._cache = None
            if self.turns:
                self.turns.take(None)
            raise ValueError('模型文件已改变，请重新启动并校验。')
        inputs = workflow['2']['inputs']
        row = self.tokenize(inputs['prompt'], inputs.get('system_prompt', ''))
        limit = min(CONTEXT - len(row), inputs['max_length'])
        if limit <= 0:
            raise ValueError(f'输入含模板共 {len(row)} tokens，当前上下文 {CONTEXT}，请缩短或新建对话。')
        return (row, limit, mode, session) if session else (row, limit, mode)

    @staticmethod
    def _trim(state, count):
        # KV entries at/after count are no longer valid; do not continue
        # sampling from the previous answer or inherit its penalties.
        meta = state.metadata
        meta.update(length=count, position=count, pending=[], penalty_tokens=[],
                    caches=[{'index': count} for _ in meta['caches']])

    def state(self, row, session=None):
        state, self._cache = self._cache, None
        entry = self.turns.take(session) if self.turns else None
        if entry:
            previous, state = entry
        else:
            previous = self.template
        if state is not None and previous:
            window = self.model.model.config.sliding_window
            count = prefix_length(previous, row, state.metadata, window, RESERVE)
            if count and (entry or count == len(previous)):
                self._trim(state, count)
                return state, count
        state = self.state_type()
        state.metadata.update(ring_extra=RESERVE, capacity=CONTEXT + RESERVE)
        return state, 0

    def run(self, prepared, tick, emit):
        row, limit, mode, *session = prepared
        planner = Planner(mode, self.fast.available, self.max_rows)
        if planner.can_try and limit < 18:
            planner.can_try = False
            planner.reason = 'short'
        self.status = dict(planner.snapshot(), stage='prefill', reused_tokens=0, generated_tokens=0)
        try:
            with self.torch.inference_mode():
                return self._generate(row, limit, planner, tick, emit, *session)
        except BaseException:
            self._cache = None
            self.status = dict(self.status, stage='aborted')
            raise
        finally:
            if self.turns:
                self.turns.finish()
            self.fast.probe = False
            self.fast.heartbeat = None

    def _generate(self, row, limit, planner, tick, emit, session=None):
        state, reused = self.state(row, session)
        # Avoid mistaking verbatim prompt echoes for predictable new content.
        source = [t[0] for t in row] if planner.can_try else []
        echoes = {tuple(source[i:i+5]) for i in range(len(source)-4)}
        response = Stream(emit)
        ids = []
        start = time.perf_counter()
        first = None
        native_start = self.fast.calls
        self.status = dict(self.status, reused_tokens=reused)
        self.fast.heartbeat = tick
        self.fast.pulse = time.monotonic() + 1.5
        for _ in range(3):  # target -> verified draft -> target, at most once
            draft = planner.draft
            self.fast.probe = planner.can_try and limit - len(ids) >= 18
            offset = len(ids)
            boundary = Boundary(self.model.model.config.stop_tokens)
            calls = self.fast.draft_calls
            seen = 0

            def committed(local):
                nonlocal calls, seen, first
                now = time.perf_counter()
                if first is None:
                    first = now
                if boundary.pause or len(local) <= seen:
                    raise RuntimeError('Incompatible token stream boundary')
                remaining = limit - offset - len(local)
                finished = local[-1] in boundary.stops or remaining == 0
                if draft:
                    if self.fast.draft_calls > calls:
                        boundary.pause = planner.verified(now, len(local) - seen, final=finished)
                    elif seen:
                        # An option in a request is not evidence that the drafter actually ran.
                        planner.missing()
                        boundary.pause = not finished
                elif self.fast.probe and not finished:
                    echo = len(local) >= 5 and tuple(local[-5:]) in echoes
                    boundary.pause = planner.ordinary(now, self.fast.confidence, remaining, echo=echo)
                calls, seen = self.fast.draft_calls, len(local)
                self.status = dict(planner.snapshot(), stage='decode', reused_tokens=reused,
                                   generated_tokens=offset + seen, native_calls=self.fast.calls-native_start)
                response.push(self.clip.decode(ids + local))

            tokens = {'muse_glimmer': [row[reused:] if not offset else []]}
            saved = self.model.generate
            self.model.generate = functools.partial(saved, stop_tokens=boundary)
            try:
                with self.fast.projection(draft), self.observe(committed):
                    more = self.clip.generate(tokens, do_sample=False, max_length=limit-offset,
                                              mtp=f'dflash{planner.width}' if draft else 'off', state=state)
            finally:
                self.model.generate = saved
            ids.extend(more)
            expected = len(row) + len(ids) - 1
            if (not more or len(more) != seen or len(ids) > limit
                    or state.metadata.get('length') != expected or state.metadata.get('position') != expected
                    or state.metadata.get('pending') != ids[-1:]):
                raise RuntimeError('Unexpected Muse-Glimmer checkpoint; cache discarded')
            if not boundary.pause:
                break
        else:
            raise RuntimeError('Too many mode changes; cache discarded')

        response.push(self.clip.decode(ids), final=True)
        if not response.text.strip():
            raise ValueError('模型未返回可显示的内容，请检查输入和剩余上下文。')
        finished = ids[-1] in boundary.stops
        if not finished and len(ids) != limit:
            raise RuntimeError('Unexpected early end of generation')
        if self.fast.calls == native_start:
            raise RuntimeError("No W4A8 projections observed")
        end = time.perf_counter()
        usage = dict(prompt_tokens=len(row), completion_tokens=len(ids), total_tokens=len(row)+len(ids))
        self.status = dict(planner.snapshot(True), stage='done', reused_tokens=reused,
                           generated_tokens=len(ids), seconds=round(end-start, 4),
                           native_calls=self.fast.calls-native_start,
                           first_update_s=round(first-start, 4),
                           steady_tps=round((len(ids)-1)/(end-first), 3) if len(ids)>1 and end>first else None)
        # No cross-chat token reuse. By default only the exact public
        # template may survive. In opt-in mode keep at most the previous
        # prompt, never sample from or replay a previously generated answer.
        window = self.model.model.config.sliding_window
        private = bool(session and self.turns)
        if expected < window - RESERVE and (private or self.template):
            previous = row[:-1] if private else self.template
            count = prefix_length(previous, row, state.metadata, window, RESERVE)
            if count and count == len(previous):
                self._trim(state, count)
                if private:
                    self.turns.remember(session, previous, state)
                else:
                    self._cache = state
        return dict(answer=response.text, usage=usage, finish_reason='stop' if finished else 'length',
                    glimmer_acceleration=self.status)


class PrivateServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comfy-root', required=True, type=Path)
    parser.add_argument('--model', required=True, type=Path)
    parser.add_argument('--work', required=True, type=Path)
    parser.add_argument('--library', required=True, type=Path)
    parser.add_argument('--library-sha256', required=True)
    parser.add_argument('--port', type=int, default=18296)
    parser.add_argument('--threads', type=int, choices=range(1, 21), default=8)
    parser.add_argument('--performance-cores', action='store_true')
    parser.add_argument('--draft', choices=Planner.MODES, default='auto')
    parser.add_argument('--no-prefix-cache', action='store_true')
    parser.add_argument('--open', action='store_true')
    opt = parser.parse_args()
    if sys.platform != 'win32' or not 1024 <= opt.port <= 65535:
        parser.error('Windows x64 only; use an unprivileged local port')
    rows = json.loads((ROOT / 'data/portable-glimmer.json').read_bytes())
    row = next(r for r in rows if r['model'] == 'w4a8')
    path = opt.model.resolve(strict=True)
    if path.name != row['entry'] or not path.is_file():
        parser.error('Select ' + row['entry'])
    with PrivateServer(('127.0.0.1', opt.port), None, bind_and_activate=False) as server:
        try:
            server.server_bind()  # Fail before allocating RAM if already running.
        except OSError as exc:
            parser.error(f'无法监听 127.0.0.1:{opt.port}，请检查是否重复启动或端口被占用。{exc}')
        memory_check()
        threads = performance_cores(opt.threads) if opt.performance_cores else opt.threads
        kernel = Kernels(opt.library, opt.library_sha256, threads)
        print('正在校验本地 W4A8 单文件，首次启动可能需要一些时间…', flush=True)
        mark = checked(path, row['files'][0], progress=lambda percent:
                       print(f'校验进度 {percent}%', flush=True))
        opt.work.mkdir(parents=True, exist_ok=True)
        print('正在载入 Muse-Glimmer，CPU 模式不占用显存…', flush=True)
        clip = load_clip(opt.comfy_root.resolve(strict=True), path, opt.work.resolve(), threads)
        runner = Runner(clip, kernel, path, mark, opt.draft, not opt.no_prefix_cache)
        if stamp(path) != mark:
            raise RuntimeError('Model changed during load')
        cfg = dict(model_name=row['model_name'], context=CONTEXT, comfy_name=path.name,
                   comfy_draft=opt.draft != 'off', port=opt.port)
        server.RequestHandlerClass = handler(cfg, runner=runner)
        if runner.turns:
            server.service_actions = runner.turns.expire
        server.server_activate()
        url = f'http://127.0.0.1:{opt.port}/'
        print('READY', url, 'draft compatible:', runner.fast.available, flush=True)
        if opt.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
