"""Loopback model settings and an owned lazy server for the portable launcher."""
from __future__ import annotations

import hmac
import copy
import hashlib
import html
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import socketserver
import subprocess
import sys
import shutil
import tempfile
import threading
import time
from strata_control.childenv import quiet_crash_env
from urllib.parse import urlsplit
import webbrowser
from serve import api_access
from tools import portable_deepseek as deepseek

ROOT = Path(__file__).resolve().parents[1]
BODY_LIMIT = 16 * 1024
LOG_LIMIT = 16 * 1024
UI_PORTS = range(17880, 17912)
UPDATE_READY_SECONDS = 12


class SetupError(ValueError):
    pass


class _PortInUse(SetupError):
    pass


# Browser launches must apply the same model options as headless launches.
_MODEL_OPTIONS = ('data_dir', 'context', 'backend', 'vision', 'native_video', 'speed',
                  'runtime_lane', 'qwen4_mtp', 'qwen4_loop', 'glimmer_draft', 'comfy_port')


def wait_update_helper(process, receipt, nonce, root):
    """A spawned PowerShell process is not proof that its script loaded successfully."""
    deadline = time.monotonic() + UPDATE_READY_SECONDS
    while time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            raise SetupError(f'更新程序提前退出（代码 {code}）。启动器保持打开，请运行 UPDATE-PORTABLE.bat 查看错误。')
        try:
            if receipt.stat().st_size > 16384:
                raise SetupError('更新程序的启动回执无效。')
            status = json.loads(receipt.read_text('utf-8-sig'))
        except FileNotFoundError:
            time.sleep(.05)
            continue
        if (not isinstance(status, dict) or status.get('nonce') != nonce
                or status.get('app_root') != str(root) or status.get('parent_id') != os.getpid()):
            raise SetupError('更新程序的启动回执与当前整合包不匹配。')
        if status.get('state') != 'waiting_parent':
            raise SetupError('更新程序未能就绪：'+str(status.get('error') or status.get('state')))
        return
    raise SetupError('更新程序在 12 秒内未就绪，启动器保持打开。请运行 UPDATE-PORTABLE.bat 查看错误。')


def free_port(preferred=8080, *, strict=False, exclude=()):
    ports = [preferred] if strict else list(dict.fromkeys([preferred, *range(8080, 8113)]))
    for port in ports:
        if port in exclude:
            continue
        try:
            with socket.socket() as sock:
                if os.name == 'nt':
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind(('127.0.0.1', port))
            return port
        except OSError:
            continue
    raise SetupError(f'端口 {preferred} 正在使用，请选择其他端口。')


def json_reply(port, path, *, headers=None, timeout=2):
    connection = HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        connection.request('GET', path, headers=headers or {})
        response = connection.getresponse()
        data = response.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024 or response.status != 200:
            raise SetupError('服务尚未就绪。')
        value = json.loads(data)
        if not isinstance(value, dict):
            raise SetupError('服务没有返回有效状态。')
        return value
    finally:
        connection.close()


def _regular(path, root):
    root = root.resolve()
    original = Path(path)
    resolved = original.resolve()
    if not resolved.is_relative_to(root):
        raise SetupError('程序配置路径超出了整合包目录。')
    for component in [original, *original.parents]:
        if component == root.parent:
            break
        if component.is_symlink() or getattr(component, 'is_junction', lambda: False)():
            raise SetupError('程序配置不能通过链接指向其他目录。')
    return resolved


def _q4_preferences(portable, path, model):
    # Only restore choices for this exact model and folder; never inherit
    # another model's native opt-in, or reveal any of its settings to the UI.
    # A discovery-only adapter can inspect weights without a settings store.
    if not all(callable(getattr(portable, key, None)) for key in ('config_path', 'read_config')):
        return {}
    name = model['model_name']
    try:
        cfg_file = portable.config_path({'portable_config': 'strata-' + name + '.json'})
        if not cfg_file.is_file():
            return {}
        cfg = portable.read_config(cfg_file)
        from tools.portable_shape_launch import saved_qwen4_options
        return saved_qwen4_options(path, model, cfg)
    except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError):
        return {}


def _deepseek_preferences(portable, path, model):
    """Only expose choices from the selected pack's own validated profile."""
    if not model.get('pack_dir') or not model.get('model_name'):
        return {}
    try:
        name = deepseek.profile_name(path, model.get('ds_release'), model['model_name'])
        profile = portable.config_path({'portable_config': name})
        if not profile.is_file():
            return {}
        config = portable.read_config(profile)
        if not deepseek.matches_config(model, config):
            return {}
        args = config.get('args', [])
        limit = model.get('context_limit', deepseek.MAX_CONTEXT)
        default = min(deepseek.DEFAULT_CONTEXT, limit)
        context = int(deepseek._option(args, '--max-context') or default)
        return {'context': context if 512 <= context <= limit else default,
                'vision': 'gpu' if deepseek.vision_enabled(args) else 'no',
                'speed': deepseek.saved_speed(args)}
    except (AttributeError, OSError, ValueError, KeyError, TypeError, RuntimeError):
        return {}


def model_summary(data, portable):
    path = deepseek.selected_root(data)
    chosen=False
    if path.is_file():
        from tools.portable_shape_models import definitions
        chosen=any(x['family']=='glimmer' and path.name.casefold()==x['entry'].casefold() for x in definitions())
    if not chosen and path.suffix.lower()=='.gguf' and path.is_file():
        raise SetupError('请选择 1214 模型包中 weights 下的主 GGUF。仅有 GGUF 不够，还需要根目录索引和配套权重。')
    if not chosen and not path.is_dir():
        raise SetupError('这个模型目录不存在，请重新选择。')
    if (path/'portable-model.json').is_file() and (path/'portable-model.json').stat().st_size > 1024 * 1024:
        raise SetupError('模型清单过大，请使用完整的正规模型包。')
    try:
        model = portable.model_delivery(path)
    except (OSError, ValueError, RuntimeError, RecursionError) as error:
        from tools.portable_deepseek import RawCheckpointError
        if isinstance(error, RawCheckpointError):
            raise SetupError(str(error)) from error
        if not (path/'portable-model.json').is_file() and not (path/'ds4.txt').is_file() and 'Model delivery missing' in str(error):
            raise SetupError('未找到完整模型。请选择 Strata-data 根目录，或直接选择含完整新版 GGUF/.strata 模型文件的文件夹。') from error
        raise SetupError(f'模型文件不完整或不兼容：{error}') from error
    from tools.portable_qwen4_temporal_runtime import NATIVE_MODELS
    label = model.get('model_name')
    if label in NATIVE_MODELS or model['family']=='glimmer':
        label = model.get('title') or label
    if model.get('repository') == 'SC117/Qwen3.8-Flash-Next-GSQ-RCO-abliterated-GGUF':
        label = f"SC117 Uncensored · {model['model']}"
    if not isinstance(label, str) or not label.strip() or len(label) > 200:
        label = f"{model['family'].upper()} · {model['model']}"
    return {'path': str(path), 'family': model['family'], 'quantization': model['model'],
            **({'glimmer':model['format'], 'glimmer_entry':model['entry'],
                'draft_available':model['format']=='comfy' or model.get('draft_available',False),
                'vision_bundle':model.get('vision_bundle',False)}
               if model['family']=='glimmer' else {}),
            'label': label, 'api_model_id': portable.model_api_id(model), 'shape_engine': bool(model.get('t8_shape_engine')),
            'bytes': sum(e['size'] for e in model.get('files', [])), 'complete': True,
            **({'local_weights':bool(model.get('local_weights')), 'dspark_available':bool(model.get('dspark_available')),'ds_release':model.get('ds_release','1017'),
                'deepseek_saved':_deepseek_preferences(portable, path, model),
                'context_limit':model.get('context_limit', deepseek.MAX_CONTEXT),
                'turbo_available':deepseek.turbo_capable(model),
                'smart_available':(deepseek.smart_capable(model) and (portable.ROOT/deepseek.smart.ENGINE).is_file()
                                   and (portable.ROOT/deepseek.QUALITY_PROFILE).is_file()),
                'quality_available':(deepseek.turbo_capable(model) and (portable.ROOT/deepseek.SPRINT_ENGINE).is_file()
                                     and (portable.ROOT/deepseek.QUALITY_PROFILE).is_file())}
               if model['family']=='deepseek41' else {}),
            'text_only': model.get('text_only', False), 'vision_available': model.get('vision_available', False),
            **({'vision_issue': model['vision_issue']} if model.get('vision_issue') else {}),
            'qwen4_temporal': model.get('model_name') in NATIVE_MODELS and bool(model.get('vision_available')),
            **(_q4_preferences(portable, path, model)
               if model.get('family') == 'qwen4-35b-a3b' and model.get('model_name') else {}),
            'qwen4_sidecars': model.get('qwen4_sidecars', False)}


def discover_models(root, portable, *, pending=None):
    candidates, seen, results = [], set(), []
    saved = None
    try:
        saved = portable.read_state().get('portable_data_dir')
        if saved:
            path = Path(saved)
            candidates.append(path if path.is_absolute() else root/path)
    except (OSError, ValueError, RuntimeError):
        pass
    # Look only beside this installation and its ancestors, never walk a drive.
    for parent in [root, *list(root.parents)[:3]]:
        candidates.append(parent/'Strata-data')
        try:
            candidates.extend(sorted(parent.glob('Strata-data*'))[:32])
        except OSError:
            continue
    # User-chosen shape folders need no legacy portable-model.json. Limit discovery
    # to conventional model libraries and the existing selection's siblings.
    from itertools import islice
    libraries=[parent/'Strata-models' for parent in (root,*list(root.parents)[:3])]
    if saved and candidates and candidates[0].parent.name.casefold() in ('models','strata-models'):
        libraries.insert(0,candidates[0].parent)
    for library in dict.fromkeys(libraries):
        try:
            if library.is_dir() and not library.is_symlink():
                candidates.extend(p for p in islice(library.iterdir(),64) if p.is_dir())
        except OSError:
            continue
    for path in candidates[:256]:
        key = os.path.normcase(str(path.resolve()))
        if key in seen:
            continue
        seen.add(key)
        if path.is_dir() or (path.is_file() and path.suffix.lower() in ('.gguf','.safetensors')):
            try:
                if (pending is not None and (path/'model.safetensors.index.json').is_file()
                        and not (path/'ds4.txt').is_file() and not (path/'portable-model.json').is_file()):
                    from tools.portable_deepseek import raw_progress
                    progress = raw_progress(path)
                    if progress:
                        pending.append(progress)
                        continue
                results.append(model_summary(path, portable))
            except (OSError, ValueError, RuntimeError):
                continue
    return results


class ModelSetup:
    def __init__(self, root=ROOT, options=None):
        import portable
        self.root, self.portable, self.options = Path(root).resolve(), portable, options
        if self.root != portable.ROOT.resolve():
            raise SetupError('模型设置必须从当前程序目录启动。')
        self.version = json.loads((self.root/'meta.json').read_text(encoding='utf-8'))['version']
        self.token = secrets.token_urlsafe(32)
        self.instance_id = secrets.token_hex(16)
        self.lock = threading.RLock()
        self.folder_lock = threading.Lock()
        self.closed = threading.Event()
        self.http = None
        self.url = None
        self.process = None
        self.configure_process = None
        self.backend_id = None
        self.backend_port = None
        self.backend_config = None
        self.backend_model_id = None
        self.backend_api_key_required = None
        self.log = None
        self.job = {'state': 'idle', 'message': '选择模型目录后即可开始。', 'error': None}
        self.update = {'state': 'unchecked', 'current': self.version, 'latest': None, 'available': False, 'checked_at': None,
                       'supported': os.name == 'nt' and (self.root/'PACKAGE-MANIFEST.json').is_file() and not (self.root/'.git').exists(),
                       'message': '启动时自动检查新版本；离线仍可使用。'}
        self.model = None
        self.current_error = None
        # The detached helper survives the old page. Bring its failure back to the
        # restarted settings page without trusting arbitrary files or a foreign install.
        try:
            receipt = _regular(self.root/'.portable-update/gui-result.json', self.root)
            if receipt.is_file() and receipt.stat().st_size <= 16384:
                result = json.loads(receipt.read_text('utf-8-sig'))
                if isinstance(result,dict) and result.get('app_root') == str(self.root) and result.get('state') == 'error':
                    detail = result.get('error')
                    if isinstance(detail,str):
                        self.job = {'state':'error','message':'更新未完成，可重试；详细进度见 logs/update-helper.log。','error':detail[:4000]}
        except (OSError, ValueError, RuntimeError):
            pass
        self.requested = getattr(options, 'data_dir', None)
        self.current_config = None
        self.saved_folder = None
        self.prepared_model = None
        self.job_log = None
        try:
            state = portable.read_state()
            cfg = portable.config_path(state)
            if cfg.is_file() or self.requested:
                self.model = model_summary(portable.data_path(self.requested), portable)
            if cfg.is_file():
                if state.get('portable_data_dir'):
                    self.saved_folder = (self.root / state['portable_data_dir']).resolve()
                portable.read_config(cfg)
                self.current_config = cfg
        except (OSError, ValueError, RuntimeError) as error:
            self.current_error = str(error)

    def set_job(self, state, message, error=None):
        with self.lock:
            self.job = {'state': state, 'message': message, 'error': error}

    def _job_failed(self, message, detail, backend):
        # Failing to schedule work or install an engine does not stop the
        # current service. Keep its chat/API links, alongside the warning.
        with self.lock:
            if (backend is not None and self.process is backend and backend.poll() is None
                    and self.backend_port and self.backend_model_id and not self.closed.is_set()):
                self.set_job('ready', message + ' 原服务仍可使用。', detail)
            else:
                self.set_job('error', message, detail)

    def _start_job(self, target, args=()):
        backend = self.process
        try:
            threading.Thread(target=target, args=args, daemon=True).start()
        except (OSError, RuntimeError, MemoryError) as error:
            message = '无法启动后台任务，请释放系统资源后重试。'
            self._job_failed(message, str(error), backend)
            raise SetupError(message) from error

    def _options(self, data):
        allowed = {'path', 'port', 'context', 'vision', 'native_video', 'backend', 'speed','runtime_lane','qwen4_mtp','qwen4_loop','glimmer_draft','comfy_port'}
        if not isinstance(data, dict) or set(data)-allowed:
            raise SetupError('无效的模型设置。')
        path = data.get('path')
        if not isinstance(path, str) or not path.strip() or len(path) > 4096 or any(ord(c) < 32 for c in path):
            raise SetupError('请选择模型目录。')
        port = data.get('port', 8080)
        context = data.get('context', 32768)
        if type(port) is not int or not 1 <= port <= 65535:
            raise SetupError('服务端口必须在 1–65535 之间。')
        if type(context) is not int or not 512 <= context <= 131072:
            raise SetupError('上下文长度必须在 512–131072 之间。')
        vision = data.get('vision', 'no')
        backend = data.get('backend', 'auto')
        native = data.get('native_video', False)
        if vision not in ('auto', 'no', 'gpu', 'cpu') or backend not in ('auto', 'cuda', 'hip') or type(native) is not bool:
            raise SetupError('无效的运行设置。')
        summary = model_summary(path.strip().strip('"'), self.portable)
        if summary['family'] == 'deepseek41':
            limit = summary.get('context_limit', deepseek.MAX_CONTEXT)
            if 'context' not in data:
                context = summary.get('deepseek_saved', {}).get('context', min(deepseek.DEFAULT_CONTEXT, limit))
            if context > limit:
                raise SetupError(f'当前 DeepSeek 模型包最多支持 {limit} 个上下文 token，请降低后再保存。')
        if 'comfy_port' in data and summary.get('glimmer')!='comfy':
            raise SetupError('只有 ComfyUI 单文件需要填写本机端口。')
        if 'glimmer_draft' in data and (not summary.get('glimmer') or data['glimmer_draft'] not in ('on','off')):
            raise SetupError('无效的 Muse-Glimmer 草稿设置。')
        if summary.get('glimmer'):
            if 'context' not in data:context=4096
            if data.get('glimmer_draft')=='on' and not summary['draft_available']:
                raise SetupError('缺少匹配的本地 DFlash Q4_K_M 文件。')
            if summary['glimmer']=='comfy':
                from tools.portable_glimmer import probe
                cp=data.get('comfy_port',8188)
                if cp==port or context>32768:
                    raise SetupError('请分开设置聊天和 ComfyUI 端口，上下文预算最高 32768。')
                try:
                    probe(cp,summary['glimmer_entry'],data.get('glimmer_draft')=='on')
                except (ValueError,TypeError,AttributeError) as exc:
                    raise SetupError(str(exc)) from exc
        for option in ('qwen4_mtp','qwen4_loop'):
            if option in data and (summary['family']!='qwen4-35b-a3b' or data[option] not in ('on','off')):
                raise SetupError('Qwen4 扩展仅适用于对应的本地模型。')
        if summary.get('qwen4_sidecars') is False and any(data.get(k)=='on' for k in ('qwen4_mtp','qwen4_loop')):
            raise SetupError('此模型不支持 MTP 或 Loop，请关闭后再保存。')
        if summary.get('shape_engine') and summary.get('text_only') and vision not in ('no','auto'):
            raise SetupError('此模型仅支持文本，请关闭视觉。')
        if data.get('qwen4_mtp')=='on' and data.get('qwen4_loop')=='on':
            raise SetupError('此 Windows 引擎不能同时启用 MTP 和 Loop。')
        if 'runtime_lane' in data and (data['runtime_lane'] not in ('compat','standard') or summary['family'] not in ('qwen','qwen36')
                or data['runtime_lane']=='standard' and native):
            raise SetupError('新版通用引擎仅供常规 Qwen；原生时序视频需要兼容引擎。')
        if summary['family'] == 'deepseek41' and backend == 'hip':
            raise SetupError('此整合包的 DeepSeek 需要 NVIDIA CUDA 后端。')
        if native and ((summary['family'] != 'qwen' and not summary.get('qwen4_temporal')) or backend == 'hip'):
            raise SetupError('原生视频需要 Qwen NVIDIA 配置；DeepSeek 仅可在启用视觉后使用抽帧模式。')
        if 'speed' in data and (summary['family'] != 'deepseek41' or not isinstance(data['speed'],str)
                                or data['speed'] not in deepseek.SPEEDS):
            raise SetupError('无效的 DeepSeek 速度模式。')
        if data.get('speed') in ('dspark', *deepseek.PROFILE_MODES) and not summary.get('dspark_available'):
            raise SetupError('当前模型缺少匹配的 DSpark 草稿组件。')
        if data.get('speed') in deepseek.PROFILE_MODES:
            if not summary.get('turbo_available'):
                raise SetupError('加速档仅适用于带 DSpark 的 OpenUncensored 1214。')
            try:
                if data['speed'] in deepseek.REDUCED_MODES:
                    # Validate the profile and model before allowing a stop/switch.
                    deepseek.build_config(self.portable, summary['path'], context, backend, vision, speed=data['speed'])
                if data['speed'] in deepseek.LOCAL_MODES:
                    if vision == 'gpu' or not summary.get(data['speed'] + '_available'):
                        raise SetupError('该档位需要本地加速引擎，仅支持文本；需要视觉时请选择完整质量。')
                    # Validate the saved GPU and custom flags before stopping the running model.
                    deepseek.build_config(self.portable, summary['path'], context, backend, vision, speed=data['speed'])
            except (OSError, RuntimeError) as exc:
                raise SetupError(str(exc)) from exc
        if native and vision == 'no':
            raise SetupError('原生视频需要先启用视觉。')
        if native and summary.get('qwen4_temporal'):
            if vision not in ('auto', 'cpu'):
                raise SetupError('此 Qwen4 的原生视频需要 CPU 视觉编码器。')
            from tools.portable_shape_launch import preflight_temporal
            try:
                delivery = self.portable.model_delivery(Path(summary['path']))
                preflight_temporal(self.portable, Path(summary['path']), delivery, backend)
            except (OSError, ValueError, RuntimeError) as exc:
                raise SetupError('无法启用此 Qwen4 的原生视频，当前服务未停止。\n' + str(exc)) from exc
        shape_picture = summary.get('shape_engine') and summary.get('vision_available') and vision in ('cpu','auto')
        ds_pictures = summary['family'] == 'deepseek41' and summary.get('vision_available') and vision == 'gpu'
        if vision not in ('no', 'auto') and not shape_picture and not ds_pictures and (summary['family'] != 'qwen' or backend == 'hip'):
            raise SetupError('此视觉权重用于 Qwen NVIDIA 配置，请改用文本模式。')
        if vision not in ('no', 'auto') and not shape_picture and not ds_pictures and not self.vision_available():
            raise SetupError('此版本未附视觉权重，请选择文本模式或安装 VisionReady 版。')
        return {**data, 'path': summary['path'], 'port': port, 'context': context,
                'vision': vision, 'backend': backend, 'native_video': native}, summary

    def vision_available(self):
        try:
            catalog = json.loads((self.root/'vision/catalog.json').read_text(encoding='utf-8'))
            return (self.root/'vision/weights'/catalog['file']).is_file()
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def defaults(self):
        cfg = {}
        if self.current_config:
            try:
                cfg = self.portable.read_config(self.current_config)
            except (OSError, ValueError, RuntimeError):
                pass
        model = self.model or {}
        q4 = model.get('family') == 'qwen4-35b-a3b'
        # An explicit --data-dir switch can still have the previous folder's
        # config. Keep service settings, not another model's opt-ins.
        switching = self.requested and model.get('path') and (
            self.saved_folder != Path(model['path']) or cfg.get('model_name') != model.get('api_model_id'))
        new_q4 = q4 and switching
        new_ds = model.get('family') == 'deepseek41' and switching
        preferred = getattr(self.options, 'port', None) or cfg.get('port', 8080)
        try:
            port = self.backend_port or free_port(preferred, exclude=[self.http.server_port] if self.http else [])
        except SetupError:
            port = preferred
        ds_default = min(deepseek.DEFAULT_CONTEXT, model.get('context_limit', deepseek.MAX_CONTEXT))
        context = getattr(self.options, 'context', None) or (ds_default if model.get('family') == 'deepseek41' else 32768)
        args = cfg.get('args', [])
        if not getattr(self.options, 'context', None):
            for index, arg in enumerate(args):
                value = (args[index+1] if arg in ('--max-context','--ctx') and index+1 < len(args) else
                         arg.partition('=')[2] if arg.startswith('--max-context=') else None)
                if value is not None:
                    try:
                        context = int(value)
                    except ValueError:
                        pass
        vision = getattr(self.options, 'vision', None)
        if vision is None:
            vision = ('gpu' if cfg['vision'].get('gpu', True) else 'cpu') if cfg.get('vision') else ('auto' if self.vision_available() else 'no')
            # Changing context alone must not enable the bundled reader for a saved text-only model.
            saved_qwen = (model.get('family') == 'qwen' and not switching and cfg.get('model_name')
                          and cfg['model_name'] == model.get('api_model_id')
                          and not getattr(self.options, 'native_video', None)
                          and not getattr(self.options, 'vision_tokens', None))
            if cfg and not cfg.get('vision') and (cfg.get('t8_shape') == 'q4_lite' or saved_qwen):
                vision = 'no'
        native_arg = getattr(self.options, 'native_video', None)
        from tools.portable_qwen4_temporal_runtime import NATIVE_MODELS
        current_vision = cfg.get('vision') or {}
        native = bool(current_vision.get('native_video') or (
            cfg.get('model_name') in NATIVE_MODELS
            and current_vision.get('qwen4_temporal')))
        backend = getattr(self.options, 'backend', None) or cfg.get('backend', 'auto')
        if (self.model or {}).get('family') == 'deepseek41':
            # A newly selected pack can still have the previous Qwen config.
            # Adapt inherited defaults; explicit incompatible choices must fail.
            if getattr(self.options, 'vision', None) is None:
                vision = 'gpu' if cfg.get('arch') == 'deepseek41' and deepseek.vision_enabled(args) else 'no'
            if native_arg is None:
                native = False
            if getattr(self.options, 'backend', None) is None:
                backend = 'cuda'
            if getattr(self.options, 'context', None) is None and cfg.get('arch') != 'deepseek41':
                context = ds_default
        if new_q4:
            mode = model.get('qwen4_saved_mode', 'frames')
            native = mode == 'native' and bool(model.get('qwen4_temporal'))
            if getattr(self.options, 'vision', None) is None:
                vision = 'cpu' if model.get('vision_available') and mode != 'text' else 'no'
            if getattr(self.options, 'context', None) is None:
                context = model.get('qwen4_saved_context', 32768)
            if getattr(self.options, 'backend', None) is None:
                backend = 'auto'
        # Only inherit settings the new family/backend can use. Explicit
        # incompatible flags must still be reported by _options.
        if getattr(self.options, 'vision', None) is None and model:
            if model.get('shape_engine') and not q4:
                if vision in ('gpu', 'cpu'):
                    vision = 'cpu' if model.get('vision_available') else 'no'
            elif model.get('family') == 'qwen36' or (model.get('family') == 'qwen' and backend == 'hip'):
                vision = 'no'
        extras = {}
        if model.get('glimmer'):
            if switching and not getattr(self.options,'context',None):context=4096
            if getattr(self.options,'vision',None) is None:
                vision='cpu' if not switching and cfg.get('glimmer_mmproj') else 'no'
            extras['glimmer_draft']='on' if not switching and (cfg.get('glimmer_draft') or cfg.get('comfy_draft')) else 'off'
            if model['glimmer']=='comfy':
                extras['comfy_port']=cfg.get('comfy_port',8188)
                backend='auto'
        if q4:
            from tools.portable_shape_launch import qwen4_sidecar_options
            keys = ('mtp', 'loop')
            saved = {k: model.get('qwen4_saved_' + k) if new_q4 else cfg.get('qwen4_' + k) for k in keys}
            explicit = {k: getattr(self.options, 'qwen4_' + k, None) for k in keys}
            for key, value in qwen4_sidecar_options(saved, explicit).items():
                extras['qwen4_' + key] = value
        if not model.get('shape_engine') and model.get('family') in ('qwen','qwen36'):
            extras['runtime_lane'] = 'standard' if cfg.get('t8_legacy_delivery') else 'compat'
        # Forward explicit choices even on incompatible models so _options
        # reports the mismatch rather than silently accepting a different mode.
        for key in ('runtime_lane', 'qwen4_mtp', 'qwen4_loop','glimmer_draft','comfy_port'):
            value = getattr(self.options, key, None)
            if value is not None:
                extras[key] = value
        if native_arg is None and (vision == 'no' or backend == 'hip' or extras.get('runtime_lane') == 'standard'
                or (model and model.get('family') != 'qwen' and not model.get('qwen4_temporal'))):
            native = False
        speed = deepseek.saved_speed(args)
        if new_ds:
            saved = model.get('deepseek_saved', {})
            speed = saved.get('speed', 'full')
            if getattr(self.options, 'context', None) is None:
                context = saved.get('context', ds_default)
            if getattr(self.options, 'vision', None) is None:
                vision = saved.get('vision', 'no')
        if getattr(self.options, 'speed', None) in deepseek.SPEEDS:
            speed = self.options.speed
        return {'path': self.requested or (self.model or {}).get('path', ''), 'port': port,
                'context': context, 'vision': vision, 'native_video': native,
                **({'speed':speed} if (self.model or {}).get('family') == 'deepseek41'
                   or getattr(self.options, 'speed', None) is not None else {}),
                **extras,
                'backend': backend,
                **({'native_video': native_arg} if native_arg is not None else {})}

    def snapshot(self):
        with self.lock:
            running = self.process is not None and self.process.poll() is None
            if self.process is not None and not running and self.job['state'] == 'ready':
                self.job = {'state': 'error', 'message': '服务已退出，请重新启动。', 'error': '服务进程已结束。'}
            connection = None
            network_error = None
            try:
                network = self.network_settings()
            except (OSError, ValueError, RuntimeError) as error:
                # A config can be temporarily unavailable while a model is being
                # switched. Keep status readable; writes/startup still require the
                # real configuration and never use this display-only fallback.
                fallback = self.backend_config or {}
                network = {'scope':'lan' if fallback.get('host') == '0.0.0.0' and fallback.get('api_key') else 'local',
                           'api_key':fallback.get('api_key','')}
                network_error = str(error)
            if running and self.job['state'] == 'ready' and self.backend_port and self.backend_model_id:
                base = f'http://127.0.0.1:{self.backend_port}/v1'
                connection = {'model_id': self.backend_model_id, 'base_url': base, 'models_url': base+'/models',
                              'api_key_required': (bool((self.backend_config or {}).get('api_key'))
                                                   if self.backend_api_key_required is None else self.backend_api_key_required),
                              'lan_base_urls': [f'http://{ip}:{self.backend_port}/v1' for ip in api_access.ipv4_addresses()]
                                  if network['scope'] == 'lan' and (self.backend_config or {}).get('host') == '0.0.0.0' else []}
            log_tail = ''
            if self.job_log is not None:
                try:
                    log_tail = self._tail(self.job_log)
                except OSError:
                    pass  # A rotated or unreadable log must not break status polling.
            return {'version': self.version, 'app_root': str(self.root), 'instance_id': self.instance_id,
                    'job': dict(self.job), 'model': self.model,
                    'configured': self.current_config is not None, 'running': running,
                    'chat_url': f'http://127.0.0.1:{self.backend_port}/' if running and self.job['state'] == 'ready' else None,
                    'context_explicit': getattr(self.options, 'context', None) is not None,
                    'defaults': self.defaults(), 'vision_available': self.vision_available(),
                    'folder_picker': os.name == 'nt', 'configuration_error': self.current_error or network_error,
                    'prepared_model': self.prepared_model,
                    'api_connection': connection,
                    'network': api_access.public(network),
                    'update': dict(self.update),
                    'log_tail': log_tail}

    def _spawn(self, args, log):
        from serve.winjob import contain
        process = subprocess.Popen(args, cwd=self.root, stdout=log, stderr=subprocess.STDOUT,
                                   env=quiet_crash_env({**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}),
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        contain(process)
        return process

    def _log_path(self, name):
        directory = _regular(self.root/'.portable-ui', self.root)
        directory.mkdir(exist_ok=True)
        return _regular(directory/name, self.root)

    def _tail(self, path):
        with Path(path).open('rb') as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size-LOG_LIMIT))
            return f.read(LOG_LIMIT).decode('utf-8', 'replace')

    def network_settings(self):
        with self.lock:
            saved = self.portable.read_state().get('portable_api')
            if saved is not None:
                return api_access.normalize(saved)
            config = self.portable.read_config(self.current_config) if self.current_config else {}
            return api_access.load(self.portable,config)

    def _snapshots(self, *files):
        snapshots = []
        for file in dict.fromkeys(files):
            if file is None:
                continue
            path = _regular(file, self.root)
            if path.exists():
                snapshots.append((path, path.read_bytes(), path.stat().st_mode))
            else:
                snapshots.append((path, None, None))
        return snapshots

    def _switch_snapshots(self, summary):
        # The importer can finish and overwrite B before B's health check fails.
        # Snapshot both profiles (and the legacy run script), not just active A.
        if summary.get('shape_engine'):
            name = 'strata-' + summary['api_model_id'] + '.json'
            targets = [self.portable.config_path({'portable_config': name})]
        elif summary['family'] == 'deepseek41':
            name = deepseek.profile_name(summary['path'], summary.get('ds_release'), summary['api_model_id'])
            targets = [self.portable.config_path({'portable_config': name})]
        else:
            _, config, script = self.portable.legacy_profile_paths(summary['family'], summary['quantization'])
            targets = [config, script]
        return self._snapshots(self.current_config, self.portable.STATE, *targets)

    def _recover_service_change(self, original, snapshots, error, *, subject):
        still_running = original is not None and self.process is original and original.poll() is None
        stop_error = None
        if original is not None and not still_running:
            try:
                self.stop_backend()
            except (OSError, subprocess.SubprocessError) as failed:
                stop_error = str(failed)
        try:
            with self.lock:
                for path, previous, mode in snapshots:
                    _regular(path, self.root)
                    if previous is None:
                        path.unlink(missing_ok=True)
                    elif not path.exists() or path.read_bytes() != previous:
                        self.portable.atomic_bytes(path, previous)
                    if mode is not None and os.name != 'nt' and path.stat().st_mode != mode:
                        path.chmod(mode)
        except (OSError, SetupError) as failed:
            self.set_job('error', f'{subject}失败，请检查配置文件。', f'{error}\n配置恢复失败：{failed}')
            return
        if stop_error is not None:
            self.set_job('error', '原设置已保留，但未能确认新服务停止。', f'{error}\n停止服务失败：{stop_error}')
            return
        if original is None or self.closed.is_set():
            self.set_job('error', f'{subject}未应用，原设置已保留。', str(error))
            return
        ready_notice = (f'{subject}未应用，原服务仍可使用。', str(error))
        if not still_running:
            try:
                # Publish the recovery warning in the initial ready state;
                # an intermediate clean "ready" could redirect a waiting page.
                self._start_backend(ready_notice=ready_notice)
            except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as failed:
                detail = f'{error}\n原服务重启失败：{failed}'
                try:
                    self.stop_backend()
                except (OSError, subprocess.SubprocessError) as stop_failed:
                    detail += f'\n停止重启进程失败：{stop_failed}'
                self.set_job('error', '原设置已保留，但原服务未能重启，可手动重试。', detail)
                return
        elif not self.closed.is_set():
            self.set_job('ready', *ready_notice)

    def save_network(self,data):
        with self.lock:
            if self.closed.is_set() or self.job['state'] in ('preparing','configuring','starting','stopping','updating'):
                raise SetupError('请先完成当前操作。')
            settings = api_access.normalize(data,self.network_settings())
            original = self.process if self.process is not None and self.process.poll() is None else None
            state_path = self.portable.STATE
            path = self.current_config
            snapshots = self._snapshots(state_path, path)
            self.job={'state':'configuring','message':'正在保存 API 访问设置；已运行的服务将自动重启…','error':None}
        def work():
            try:
                if original is not None:self.stop_backend()
                if self.closed.is_set():return
                with self.lock:
                    state=self.portable.read_state();state['portable_api']=settings
                    self.portable.save_json(state_path,state)
                    if path:
                        config=self.portable.read_config(path)
                        self.portable.save_json(path,api_access.apply(config,settings))
                if original is not None and not self.closed.is_set():self._start_backend()
                else:self.set_job('idle','API 访问设置已保存，启动模型服务后生效。')
            except Exception as error:
                self._recover_service_change(original, snapshots, error, subject='API 设置')
        self._start_job(work)

    def begin(self, data=None, *, existing=False, launch=False):
        if existing:
            if self.current_config is None:
                raise SetupError('请先设置模型目录。')
            normalized, summary = None, self.model
        else:
            normalized, summary = self._options(data)
        with self.lock:
            if self.closed.is_set():
                raise SetupError('启动器正在关闭。')
            if self.job['state'] in ('preparing', 'configuring', 'starting', 'stopping', 'updating'):
                raise SetupError('正在处理上一次操作，请稍候。')
            if existing and self.process is not None and self.process.poll() is None:
                return
            running = self.process is not None and self.process.poll() is None
            if not existing and not (running and normalized['port'] == self.backend_port):
                free_port(normalized['port'], strict=True, exclude=[self.http.server_port])
            self.job = {'state': 'starting' if existing else 'configuring', 'message': '正在启动服务…' if existing else ('正在检查新配置并切换模型…' if running else '正在检查并保存模型配置…'), 'error': None}
            self._start_job(self._configure_and_start, (normalized, summary, launch))

    def _configure_and_start(self, data, summary, launch=False):
        protected_backend = None
        previous_profile = None
        try:
            if data is not None:
                from tools.portable_qwen4_temporal_runtime import NATIVE_MODELS
                active = self.process is not None and self.process.poll() is None
                same_port = active and data['port'] == self.backend_port
                owned_port = same_port and getattr(self.options, 'port', None) is None
                keep_serving = active and (summary.get('api_model_id') in NATIVE_MODELS or bool(summary.get('glimmer')))
                if active:
                    protected_backend = self.process
                    snapshots = self._switch_snapshots(summary)
                    previous_profile = (self.current_config, self.model, self.current_error, self.requested, self.options)
                if keep_serving:
                    # Pinned models prepare offline. Other importers still get
                    # exclusive access to runtime resources, but can now roll back.
                    port = data['port'] if same_port else free_port(
                        data['port'], strict=True, exclude=[self.http.server_port])
                else:
                    self.stop_backend()
                    # Windows can retain closed connections on the old port.
                    port = free_port(data['port'], strict=not owned_port, exclude=[self.http.server_port])
                command = [sys.executable, '-X', 'utf8', '-u', str(self.root/'portable.py'), 'import',
                           '--data-dir', data['path'], '--port', str(port), '--context', str(data['context']),
                           '--native-video' if data['native_video'] else '--no-native-video']
                # A form selection of "auto" is explicit, unlike an omitted CLI
                # flag which preserves this model's previous text-only setting.
                if (data['vision'] != 'auto' or summary.get('shape_engine')
                        or (summary.get('family') == 'qwen' and self.vision_available())):
                    command += ['--vision', data['vision']]
                if data['backend'] != 'auto':
                    command += ['--backend', data['backend']]
                if 'comfy_port' in data:command+=['--comfy-port',str(data['comfy_port'])]
                for opt in ('qwen4_mtp','qwen4_loop','glimmer_draft'):
                    if opt in data:command+=['--'+opt.replace('_','-'),data[opt]]
                if data.get('runtime_lane'):
                    command+=['--runtime-lane',data['runtime_lane']]
                if data.get('speed'):
                    command += ['--speed', data['speed']]
                tokens = getattr(self.options, 'vision_tokens', None)
                if tokens is not None:
                    command += ['--vision-tokens', str(tokens)]
                logpath = self._log_path('configure.log')
                self.job_log = logpath
                with logpath.open('wb') as output:
                    with self.lock:
                        if self.closed.is_set():
                            return
                        process = self.configure_process = self._spawn(command, output)
                    try:
                        code = process.wait()
                    finally:
                        with self.lock:self.configure_process = None
                if code:
                    raise SetupError('配置未完成，原有设置已保留。\n'+self._tail(logpath))
                candidate = self.portable.config_path(self.portable.read_state())
                self.portable.read_config(candidate)
                if keep_serving:
                    self.stop_backend()
                self.current_config = candidate
                self.model, self.current_error = summary, None
                self.requested = None
                if not launch and self.options is not None:
                    # A saved web form supersedes initial model/port flags.
                    # Keep unrelated launcher controls and hidden token budgets.
                    options = copy.copy(self.options)
                    for name in (*_MODEL_OPTIONS, 'port'):
                        setattr(options, name, None)
                    self.options = options
            if self.closed.is_set():
                return
            self._start_backend()
            if data is not None and self.backend_port != data['port']:
                with self.lock:
                    if self.job['state'] == 'ready':
                        self.set_job('ready', f"服务已就绪。原端口 {data['port']} 暂不可用，已切换到 {self.backend_port}；外部客户端请使用下方最新 API 地址。")
        except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
            if previous_profile is not None:
                with self.lock:
                    self.current_config, self.model, self.current_error, self.requested, self.options = previous_profile
                self._recover_service_change(protected_backend, snapshots, error, subject='新模型')
                return
            if protected_backend is not None:
                # Reading the backup failed before anything stopped or changed.
                self.set_job('ready', '无法备份原配置，未切换模型。', str(error))
                return
            try:
                self.stop_backend()
            except (OSError, subprocess.SubprocessError) as failed:
                self.set_job('error', '未能确认服务停止，请重试停止服务后再切换模型。', f'{error}\n停止服务失败：{failed}')
            else:
                self.set_job('error', '请修正设置后重试。', str(error))

    def engine_plan(self, data):
        if not isinstance(data,dict) or set(data)!={'path','backend'} or not isinstance(data['path'],str) or not 0<len(data['path'])<=4096 or data['backend'] not in ('auto','cuda','hip'):
            raise SetupError('请选择模型目录和显卡后端。')
        from tools.portable_shape_launch import hardware
        from tools.portable_feed_catalog import frozen
        folder=Path(data['path']).expanduser().resolve()
        model=self.portable.model_delivery(folder)
        if model.get('shape')=='comfy_glimmer':
            raise SetupError('此文件由本机 ComfyUI 加载，无需安装 Strata 引擎。')
        if not model.get('t8_shape_engine'):
            if model['family'] not in ('qwen','qwen36'):
                raise SetupError('此模型使用包内基础引擎，无需下载。')
            model={**model,'shape':'engine'}
        item,_,_=hardware(data['backend'],model,self.portable.fingerprint(folder),frozen(self.root))
        plan={k:item.get(k) for k in ('name','shape','backend','variant','size','sha256','url','installed_bytes')}
        if model.get('legacy31'):plan['legacy31']=True
        return plan

    def prepare_engine(self, data):
        if not isinstance(data,dict) or set(data)!={'path','backend','accept','sha256','archive'} or data['accept'] is not True:
            raise SetupError('请先核对引擎和大小，再确认安装。')
        plan=self.engine_plan({k:data[k] for k in ('path','backend')})
        if data['sha256']!=plan['sha256']:
            raise SetupError('引擎选择已变化，请重新检查。')
        raw=data['archive']
        if not isinstance(raw,str) or len(raw)>4096 or any(ord(c)<32 for c in raw):
            raise SetupError('本地引擎压缩包路径无效。')
        args=[sys.executable,'-I','-B','-X','utf8','-u',str(self.root/'tools/portable_shape_component.py'),
              'install' if raw else 'download','--shape',plan['shape'],'--backend',plan['backend']]
        if plan.get('legacy31'):args.append('--legacy31')
        if plan['variant']:args+=['--variant',plan['variant']]
        else:args+=['--variant','']
        if raw:
            archive=Path(raw.strip().strip('"')).expanduser()
            if not archive.is_absolute() or not archive.name.endswith('.tar.gz') or not archive.is_file():
                raise SetupError('请选择本地 .tar.gz 引擎包。')
            args+=['--archive',str(archive)]
        with self.lock:
            if self.closed.is_set() or self.job['state'] in ('preparing','configuring','starting','stopping','updating'):
                raise SetupError('请先完成当前操作，再安装引擎。')
            # Both job types end in 'prepared'. Only a model download may select a folder.
            self.prepared_model = None
            self.set_job('preparing','正在校验并安装 '+plan['name']+'，仅安装引擎，不下载模型。')
            self._start_job(self._install_engine,(args,))

    def _install_engine(self,args):
        backend = self.process
        try:
            logpath=self._log_path('component.log')
            self.job_log=logpath
            with logpath.open('wb') as output:
                with self.lock:
                    if self.closed.is_set():return
                    process=self.configure_process=self._spawn(args,output)
                try:code=process.wait()
                finally:
                    with self.lock:self.configure_process=None
            if self.closed.is_set():return
            if code:raise SetupError('请查看 logs/component.log；可重试或导入同一版本的离线引擎包。')
            self.set_job('ready' if self.process and self.process.poll() is None else 'prepared','引擎已校验。保存所选模型即可启动或切换。')
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as e:
            self._job_failed('引擎安装未完成。', str(e), backend)

    def prepare(self, data):
        if (not isinstance(data, dict) or set(data) != {'path', 'accept_download'}
                or data['accept_download'] is not True):
            raise SetupError('请先确认下载流量。已有完整模型时直接选择目录即可。')
        raw = data.get('path')
        if not isinstance(raw, str) or not raw.strip().strip('"') or len(raw) > 4096 or any(ord(c) < 32 for c in raw):
            raise SetupError('请选择模型保存目录。')
        original = Path(raw.strip().strip('"')).expanduser()
        if original.is_symlink() or getattr(original, 'is_junction', lambda: False)():
            raise SetupError('模型准备目录不能通过链接指向其他位置。')
        path = original.resolve()
        component = path.relative_to(self.root).parts[0].lower() if path != self.root and path.is_relative_to(self.root) else ''
        if path == self.root or component.startswith('engine-') or component in {
                'runtime','engine','serve','tools','vision','data','docs','licenses','ref','third_party','.git','.github','.portable-ui'}:
            raise SetupError('请为模型选择独立文件夹，例如 Strata-data。')
        catalog_path = self.root/'model-sources.json'
        catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
        marker = path/'.strata-model-preparation.json'
        expected = {'repository': catalog['repository'], 'catalog_sha256': hashlib.sha256(catalog_path.read_bytes()).hexdigest()}
        if marker.is_symlink() or getattr(marker, 'is_junction', lambda: False)():
            raise SetupError('模型准备标记不能指向其他文件。')
        if (path/'portable-model.json').is_file():
            if (path/'portable-model.json').stat().st_size > 1024 * 1024:
                raise SetupError('模型清单过大，请选择正规模型目录。')
            descriptor = self.portable.read_json(path/'portable-model.json')
            if not isinstance(descriptor, dict) or descriptor.get('repository') != catalog['repository'] or descriptor.get('model') != 'IQ3_S':
                raise SetupError('此目录已用于其他模型。请为官方 IQ3_S 选择新目录，避免混用模型。')
        elif marker.is_file():
            if marker.stat().st_size > 1024 * 1024:
                raise SetupError('模型准备标记过大，请选择新目录。')
            if self.portable.read_json(marker) != expected:
                raise SetupError('此目录的模型准备来源不同，请选择新目录。')
        elif path.exists():
            top = {p.name for p in path.iterdir()}
            gguf = path/'models/IQ3_S'
            allowed = {entry['file'] for entry in catalog['files']}
            if (top and (top != {'models'} or not gguf.is_dir()
                         or {p.name for p in (path/'models').iterdir()} != {'IQ3_S'}
                         or any(p.name not in allowed for p in gguf.iterdir()))):
                raise SetupError('这个目录包含其他文件。请选择空模型目录，或只含官方 models/IQ3_S GGUF 的目录。')
        with self.lock:
            if self.closed.is_set() or self.job['state'] in ('preparing','configuring','starting','stopping','updating') or (self.process and self.process.poll() is None):
                raise SetupError('请先完成当前操作或停止当前服务。')
            path.mkdir(parents=True, exist_ok=True)
            self.portable.save_json(marker, expected)
            self.job = {'state':'preparing','message':'正在下载缺少的官方模型文件并准备索引，请保持启动窗口开启。','error':None}
            self._start_job(self._prepare_model, (path,))

    def _prepare_model(self, path):
        try:
            logpath = self._log_path('prepare.log')
            self.job_log = logpath
            with logpath.open('wb') as output:
                with self.lock:
                    if self.closed.is_set():
                        return
                    self.configure_process = self._spawn([sys.executable,'-X','utf8','-u',
                         str(self.root/'tools/prepare_portable_model.py'),'--data-dir',str(path),'--yes'],output)
                    process = self.configure_process
                code = process.wait()
                with self.lock:
                    self.configure_process = None
            if self.closed.is_set():
                return
            if code:
                raise SetupError('模型准备未完成。可保留已有文件，重试后会复用已校验的文件。\n'+self._tail(logpath))
            self.prepared_model = model_summary(path,self.portable)
            self.set_job('prepared','模型已准备好，请保存设置并进入。')
        except (OSError,ValueError,RuntimeError,KeyError) as error:
            self.set_job('error','模型准备未完成。',str(error))

    def _start_backend(self, *, ready_notice=None):
        config = self.portable.read_config(self.current_config)
        original = config
        data = self.portable.data_path(self.requested)
        if config.get('arch') == 'deepseek41' or (data/'ds4.txt').is_file():
            from tools.portable_deepseek import matches_config
            try:
                config = deepseek.upgrade_retired(original, self.root)
                deepseek.check_saved_speed(self.portable, config)
            except (OSError, RuntimeError) as exc:
                raise SetupError(str(exc)) from exc
            if not matches_config(self.portable.model_delivery(data), config):
                raise SetupError('模型目录与保存的 DeepSeek 版本或 API ID 不一致，请重新选择模型并保存。')
        current = self.portable.fingerprint(data)
        state = self.portable.read_state()
        if not self.portable.same_machine(state.get('portable_fingerprint'), current):
            raise SetupError('程序位置、模型或硬件已变化，请重新保存模型设置。')
        if config.get('arch') == 'deepseek41' and config is not original:
            # Persist only after model identity and machine checks. The launch reads this file.
            with self.lock:
                self.portable.save_json(self.current_config, config)
        if state['portable_fingerprint'].get('version') != current['version'] or state['portable_fingerprint'].get('edition') != current.get('edition'):
            with self.lock:
                self.portable.refresh_updated_config(self.current_config, state, current)
                config = self.portable.read_config(self.current_config)
        settings = self.network_settings()
        host = '0.0.0.0' if settings['scope']=='lan' else '127.0.0.1'
        preferred = getattr(self.options, 'port', None) or config.get('port', 8080)
        strict = getattr(self.options, 'port', None) is not None
        exclude = [self.http.server_port]
        if 'portable_api' in state:
            config = api_access.apply(config, settings)
        if host != '127.0.0.1' and not config.get('api_key'):
            raise SetupError('局域网服务必须设置 API Key。')
        # A successful probe does not reserve the socket until the child binds.
        # Retry once on a confirmed collision only, never on an explicit port.
        for attempt in range(2):
            self.backend_port = free_port(preferred, strict=strict, exclude=exclude)
            if self.backend_port != config.get('port', 8080) or 'portable_api' in state:
                config['port'] = self.backend_port
                with self.lock:
                    self.portable.save_json(self.current_config, config)
            notice = ready_notice
            if not notice and self.backend_port != preferred:
                notice = (f'服务已就绪。原端口 {preferred} 暂不可用，已切换到 {self.backend_port}；外部客户端请使用下方最新 API 地址。', None)
            try:
                return self._launch_backend(config, state, host, notice)
            except _PortInUse:
                if strict or attempt or self.closed.is_set():
                    raise
                exclude.append(self.backend_port)
                self.stop_backend()

    def _launch_backend(self, config, state, host, ready_notice):
        self.backend_config = config
        self.backend_api_key_required = None
        self.backend_model_id = None
        self.backend_id = secrets.token_hex(16)
        self.set_job('starting', '正在启动本地服务，模型将在首次请求时加载…')
        from tools.portable_shape_launch import server_entry
        command = [sys.executable, '-X', 'utf8', '-u', str(server_entry(self.root,config)), '--engine', 'strata',
                   '--config', str(self.current_config), '--host', host, '--port', str(self.backend_port), '--lazy']
        self.log = self._log_path('server.log').open('wb')
        environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'STRATA_PORTABLE_UI_URL': self.url,
                       'STRATA_PORTABLE_MODEL_LABEL': (self.model or {}).get('label', ''),
                       'STRATA_PORTABLE_UI_ID': self.backend_id}
        if 'portable_api' in state:
            environment.pop('STRATA_API_KEY',None)
        from serve.winjob import contain
        with self.lock:
            if self.closed.is_set():
                self.log.close()
                self.log = None
                return
            self.process = subprocess.Popen(command, cwd=self.root, stdout=self.log, stderr=subprocess.STDOUT,
                         env=quiet_crash_env(environment),
                         creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            contain(self.process)
            process = self.process
        deadline = time.monotonic()+90
        while not self.closed.is_set() and time.monotonic() < deadline:
            if process.poll() is not None:
                tail = self._tail(self._log_path('server.log'))
                if (f'port {self.backend_port} is already in use -' in tail or
                        ('server_bind' in tail and any(code in tail for code in
                            ('[WinError 10048]', '[Errno 98]', '[Errno 48]')))):
                    raise _PortInUse('服务端口已被占用。\n' + tail)
                raise SetupError('服务未能启动。\n' + tail)
            try:
                status = json_reply(self.backend_port, '/health')
                if status.get('service') == 'strata' and status.get('portable_launcher_instance') == self.backend_id:
                    if type(status.get('api_key')) is bool:
                        self.backend_api_key_required = status['api_key']
                    name = status.get('model', config.get('model_name', 'qwen3.8-flash-next'))
                    if isinstance(name, str) and name.strip() and len(name) <= 200 and not any(ord(c) < 32 or ord(c) == 127 for c in name):
                        self.backend_model_id = name
                    self.set_job('ready', *(ready_notice or ('服务已就绪，可以进入聊天。', None)))
                    return
            except (OSError, HTTPException, ValueError, RuntimeError):
                # A truncated HTTP response during startup is not a ready peer.
                pass
            self.closed.wait(.2)
        if not self.closed.is_set():
            raise SetupError('服务启动超时，请查看页面中的日志后重试。')

    def check_updates(self):
        with self.lock:
            if self.closed.is_set() or self.job['state'] == 'updating' or self.update['state'] == 'checking':
                return
            self.update.update(state='checking', latest=None, available=False, checked_at=None, message='正在检查新版本…')

        def finish(latest=None, newer=False):
            stamp = time.strftime('%Y-%m-%d %H:%M:%S')
            message = ('暂时无法检查更新，离线使用不受影响。' if latest is None else
                       f'发现新版本 {latest}。' if newer else '当前已是最新版本。')
            with self.lock:
                self.update.update(state='error' if latest is None else 'ready', latest=latest,
                                   available=newer, checked_at=stamp, message=f'{message} 检查时间：{stamp}')
            try:
                print(f'[Update] {stamp} {message}', flush=True)
            except (OSError, ValueError):
                pass  # The console may already have been closed.

        def work():
            try:
                from tools.portable_update import latest_release
                from tools.portable_version import version_key, archive_name
                release = latest_release('T8mars/Strata-T8', timeout=5)
                latest = release['tag_name'].removeprefix('v')
                newer = version_key(latest) > version_key(self.version)
                meta = json.loads((self.root/'meta.json').read_text(encoding='utf-8'))
                asset = archive_name(latest, meta.get('edition', 'Portable-NoModels'))
                names = {item.get('name') for item in release.get('assets', []) if isinstance(item, dict)}
                from tools.component_updates import index_name
                component=index_name(latest,meta.get('edition','Portable-NoModels'))
                if newer and not ({asset, asset+'.sha256'}.issubset(names) or {component,component+'.sha256'}.issubset(names)):
                    raise SetupError('新版缺少当前发行类型的 ZIP 或校验文件，请稍后重试。')
            except (OSError, HTTPException, ValueError, RuntimeError, KeyError, TypeError, AttributeError, MemoryError):
                # IncompleteRead is not an OSError. Never leave a failed response
                # stuck in 'checking', which also disables manual retry.
                finish()
            else:
                finish(latest, newer)
        try:
            threading.Thread(target=work, daemon=True).start()
        except (OSError, RuntimeError, MemoryError):
            finish()

    def begin_update(self, restore_id=None):
        with self.lock:
            if self.closed.is_set() or self.job['state'] in ('preparing','configuring','starting','stopping','updating'):
                raise SetupError('当前操作尚未完成，请稍候。')
            if not self.update['supported']:
                raise SetupError('一键更新适用于 Windows 解压版；源码仓库请使用 Git 更新。')
            if restore_id is not None:
                if not isinstance(restore_id,str) or len(restore_id)!=32 or any(c not in '0123456789abcdef' for c in restore_id):
                    raise SetupError('无效的回退版本。')
            elif self.update['state'] != 'ready' or not self.update['available']:
                raise SetupError('请先检查更新，确认有可用的新版本。')
            original = self.process if self.job['state'] == 'ready' else None
            self.job = {'state': 'updating', 'message': '正在启动更新程序，确认就绪后才停止当前服务…', 'error': None}
        def work():
            helper_process = None
            # After a stop attempt, a live process alone no longer proves readiness.
            untouched = original
            try:
                if restore_id is not None:
                    from tools.portable_restore import read_receipt
                    self.set_job('updating','正在校验回退备份，校验完成后才停止当前服务…')
                    read_receipt(self.root,restore_id)
                    if self.closed.is_set():return
                source = _regular(self.root/'tools/gui_portable_update.ps1', self.root)
                temporary = Path(tempfile.mkdtemp(prefix='Strata-T8-ui-update-')).resolve()
                if temporary.is_relative_to(self.root):
                    raise SetupError('更新工作目录必须位于程序目录外。')
                helper = temporary/'update.ps1'
                shutil.copy2(source, helper)
                nonce = secrets.token_hex(16)
                receipt = temporary/'status.json'
                log = _regular(self.root/'logs/update-helper.log', self.root)
                log.parent.mkdir(parents=True, exist_ok=True)
                # This helper must survive this launcher; do not put it in the
                # owned backend's kill-on-close Job Object.
                arguments=['powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(helper),
                           '-AppRoot',str(self.root),'-ParentId',str(os.getpid()),'-UIPort',str(self.http.server_port),
                           '-StatusFile',str(receipt),'-HandoffNonce',nonce,'-LogPath',str(log)]
                if restore_id is not None:arguments.extend(['-RestoreId',restore_id])
                # A native EXE proxy also holds a managed file open. Wait for
                # this actual parent, never an arbitrary environment-supplied PID.
                import psutil
                try:
                    parent = psutil.Process(os.getpid()).parent()
                    if parent and Path(parent.exe()).resolve() == self.root/'Strata-T8.exe':
                        arguments.extend(['-LauncherId',str(parent.pid)])
                except (OSError,psutil.Error):
                    pass
                helper_process = subprocess.Popen(arguments,
                    cwd=temporary, env=quiet_crash_env(dict(os.environ)), creationflags=getattr(subprocess,'CREATE_NEW_CONSOLE',0))
                wait_update_helper(helper_process, receipt, nonce, self.root)
                self.set_job('updating', '更新程序已就绪，正在停止当前服务；下载进度见更新窗口和 logs/update-helper.log。')
                untouched = None
                self.stop_backend()
                self.closed.set()
            except Exception as error:
                if helper_process is not None and helper_process.poll() is None:
                    try:
                        helper_process.terminate()
                        helper_process.wait(timeout=3)
                    except (OSError, subprocess.SubprocessError):
                        pass
                message = '回退未启动，请检查备份后重试。' if restore_id is not None else '更新未启动，请重试或运行 UPDATE-PORTABLE.bat。'
                self._job_failed(message, str(error), untouched)
        self._start_job(work)

    def stop_backend(self):
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        with self.lock:
            self.process = None
            if self.log:
                self.log.close()
                self.log = None

    def stop(self):
        with self.lock:
            if self.job['state'] in ('preparing', 'configuring', 'starting', 'stopping', 'updating'):
                raise SetupError('当前操作尚未完成，请稍候。')
            self.job = {'state': 'stopping', 'message': '正在停止当前服务…', 'error': None}
        def work():
            try:
                self.stop_backend()
            except (OSError, subprocess.SubprocessError) as error:
                self.set_job('error', '服务未能停止，请重试；当前服务记录已保留。', str(error))
            else:
                self.set_job('idle', '服务已停止，可以重新设置模型。')
        self._start_job(work)

    def close(self):
        self.closed.set()
        with self.lock:
            process = self.configure_process
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        self.stop_backend()


def choose_folder(*, gguf=False):
    if os.name != 'nt':
        raise SetupError('请在输入框填写模型目录。')
    # Fixed code, no interpolation of a path or other request text into a shell.
    script = """[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '选择模型根目录，DeepSeek 1214 也可选择 weights 目录'
$dialog.ShowNewFolderButton = $false
try { if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Write($dialog.SelectedPath) } }
finally { $dialog.Dispose() }
"""
    if gguf:
        script = """[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = '选择 Muse-Glimmer 单文件或 DeepSeek 1214 模型包的主 GGUF'
$dialog.Filter = 'Muse-Glimmer / DeepSeek (*.safetensors;*.gguf)|*.safetensors;*.gguf'
$dialog.CheckFileExists = $true
try { if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Write($dialog.FileName) } }
finally { $dialog.Dispose() }
"""
    from serve.winjob import contain
    process = subprocess.Popen(['powershell.exe', '-NoProfile', '-STA', '-Command', script], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=quiet_crash_env(dict(os.environ)),
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    contain(process)
    try:
        output, error = process.communicate(timeout=300)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise SetupError('目录选择已超时，请重新打开或手动填写路径。')
    if process.returncode:
        raise SetupError('无法打开目录选择窗口，请手动填写路径。')
    return output.decode('utf-8-sig').strip()


def handler(app):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.0'

        def log_message(self, *args):
            pass

        def _send(self, status, body, kind='application/json; charset=utf-8'):
            if status >= 400:
                self._discard_request_body()
            data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8') if isinstance(body, dict) else body
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def _guard(self, *, token=False):
            valid = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            if len(self.headers.get_all('Host', [])) != 1 or self.headers.get('Host') not in valid:
                self._reject({'error': '仅允许本机访问模型设置。'})
                return False
            origin = self.headers.get('Origin')
            if len(self.headers.get_all('Origin', [])) > 1 or (origin is not None and origin not in {'http://'+h for h in valid}):
                self._reject({'error': '请从本地模型设置页面操作。'})
                return False
            if token and (len(self.headers.get_all('X-Strata-Setup-Token', [])) != 1 or not hmac.compare_digest(self.headers.get('X-Strata-Setup-Token', '').encode('utf-8'), app.token.encode('ascii'))):
                self._reject({'error': '页面会话已失效，请刷新后再试。'})
                return False
            return True

        def _reject(self, body):
            self._send(403,body)

        def _discard_request_body(self):
            # An unread POST body can reset the TCP connection on Windows before
            # the browser receives the 403. Consume only a small, bounded body;
            # never parse it or let a stalled sender delay rejection indefinitely.
            length = self.headers.get('Content-Length', '')
            if self.command == 'POST' and not getattr(self, '_request_body_read', False):
                deadline = time.monotonic() + .25
                bounded_length = (self.headers.get('Transfer-Encoding') is None
                                  and len(self.headers.get_all('Content-Length', [])) == 1
                                  and len(length) <= 8 and length.isascii() and length.isdigit())
                remaining = min(int(length), BODY_LIMIT) if bounded_length else BODY_LIMIT
                try:
                    while remaining and time.monotonic() < deadline:
                        self.connection.settimeout(max(.001, deadline-time.monotonic()))
                        chunk = self.rfile.read1(min(remaining, 4096))
                        if not chunk:break
                        remaining -= len(chunk)
                except OSError:
                    pass

        def do_GET(self):
            if not self._guard():
                return
            path = urlsplit(self.path).path
            if path == '/api/identity':
                self._send(200, {'service': 'strata-portable-ui', 'app_root': str(app.root),
                                 'version': app.version, 'instance_id': app.instance_id})
                return
            if path == '/':
                body = (app.root/'serve/web/portable-setup.html').read_text(encoding='utf-8')
                body = body.replace('@@TOKEN@@', html.escape(app.token, quote=True)).replace('@@VERSION@@', html.escape(app.version))
                self._send(200, body.encode('utf-8'), 'text/html; charset=utf-8')
                return
            assets = {'/setup.css': ('portable-setup.css', 'text/css; charset=utf-8'),
                      '/setup.js': ('portable-setup.js', 'text/javascript; charset=utf-8')}
            if path in assets:
                name, kind = assets[path]
                self._send(200, (app.root/'serve/web'/name).read_bytes(), kind)
                return
            if path in ('/api/status', '/api/models'):
                if not self._guard(token=True):
                    return
                try:
                    if path == '/api/status':
                        body = app.snapshot()
                    else:
                        pending = []
                        body = {'models': discover_models(app.root, app.portable, pending=pending),
                                'pending': pending}
                    self._send(200, body)
                except (OSError, ValueError, RuntimeError) as error:
                    self._send(400, {'error': str(error)})
                return
            if path == '/api/asr/settings':
                if not self._guard(token=True):
                    return
                from serve.asr import config as asr_config
                try:
                    self._send(200, {'settings':asr_config.load(app.root), 'capabilities':asr_config.availability(app.root)})
                except (OSError, ValueError) as error:
                    self._send(400, {'error':str(error)})
                return
            self._send(404, {'error': '页面不存在。'})

        def do_POST(self):
            if not self._guard(token=True):
                return
            if self.headers.get('Transfer-Encoding') is not None:
                self._send(400, {'error': '无效的请求长度。'})
                return
            length = self.headers.get('Content-Length', '')
            limit = 65536 if urlsplit(self.path).path == '/api/asr/settings' else BODY_LIMIT
            if len(self.headers.get_all('Content-Length', [])) != 1 or not length.isascii() or not length.isdigit() or len(length) > 8 or int(length) > limit:
                self._send(413, {'error': '请求过大或缺少长度。'})
                return
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                self._send(415, {'error': '请使用模型设置页面提交。'})
                return
            try:
                from tools.portable_update import update_json
                self.connection.settimeout(5)
                raw = self.rfile.read(int(length))
                self._request_body_read = True
                if len(raw) != int(length):
                    raise SetupError('请求内容不完整。')
                data = update_json(raw)
                if not isinstance(data, dict):
                    raise SetupError('无效的设置内容。')
                path = urlsplit(self.path).path
                if path == '/api/check':
                    if set(data) != {'path'} or not isinstance(data['path'], str) or not data['path'].strip().strip('"') or len(data['path']) > 4096 or any(ord(c) < 32 for c in data['path']):
                        raise SetupError('请选择有效的模型目录。')
                    self._send(200, {'model': model_summary(data['path'].strip().strip('"'), app.portable)})
                elif path == '/api/import':
                    app.begin(data)
                    self._send(202, {'accepted': True})
                elif path == '/api/engine/plan':
                    self._send(200, app.engine_plan(data))
                elif path == '/api/engine/install':
                    app.prepare_engine(data); self._send(202, {'accepted':True})
                elif path == '/api/prepare':
                    app.prepare(data)
                    self._send(202, {'accepted': True})
                elif path == '/api/start' and not data:
                    app.begin(existing=True)
                    self._send(202, {'accepted': True})
                elif path == '/api/stop' and not data:
                    app.stop()
                    self._send(202, {'accepted': True})
                elif path == '/api/asr/settings':
                    from serve.asr import config as asr_config
                    with app.lock:
                        if app.closed.is_set() or app.job['state'] == 'updating':
                            raise SetupError('更新或关闭期间不能修改语音设置，请稍后重试。')
                        self._send(200, {'settings':asr_config.save(app.root, data), 'capabilities':asr_config.availability(app.root)})
                elif path == '/api/network':
                    app.save_network(data)
                    self._send(202, {'accepted': True})
                elif path == '/api/update/check' and not data:
                    app.check_updates()
                    self._send(202, {'accepted': True})
                elif path == '/api/update/start' and not data:
                    app.begin_update()
                    self._send(202, {'accepted': True})
                elif path == '/api/update/backups' and not data:
                    from tools.portable_restore import list_backups
                    self._send(200,list_backups(app.root))
                elif path == '/api/update/restore' and set(data)=={'id'}:
                    if not isinstance(data['id'],str):raise SetupError('无效的回退版本。')
                    app.begin_update(restore_id=data['id'])
                    self._send(202,{'accepted':True})
                elif path in ('/api/browse','/api/browse-deepseek') and not data:
                    if not app.folder_lock.acquire(blocking=False):
                        raise SetupError('目录选择窗口已打开，请先完成选择。')
                    try:
                        self._send(200, {'path': choose_folder(gguf=True) if path=='/api/browse-deepseek' else choose_folder()})
                    finally:
                        app.folder_lock.release()
                else:
                    self._send(404, {'error': '操作不存在。'})
            except (OSError, ValueError, RuntimeError) as error:
                self._send(400, {'error': str(error)})
    return Handler


class _LoopbackServer(ThreadingHTTPServer):
    # As in serve.server.Server, a second Windows listener must not steal
    # requests from the running UI (including the update handoff).
    allow_reuse_address = os.name != 'nt'

    def server_bind(self):
        # HTTPServer resolves the host name here. A numeric loopback address
        # needs no network and must still start if reverse DNS is unavailable.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def create_server(app, port=0):
    http = _LoopbackServer(('127.0.0.1', port), handler(app))
    http.daemon_threads = True
    app.http, app.url = http, f'http://127.0.0.1:{http.server_port}/'
    return http


def recheck_running_ui(port):
    """Ask the resident UI to check, with the same loopback and CSRF guards as the button."""
    # Do not use a proxy, follow redirects, pass a model API key, or use a URL from the peer.
    connection = HTTPConnection('127.0.0.1', port, timeout=.75)
    try:
        connection.request('GET', '/')
        page = connection.getresponse()
        if page.status != 200:
            return False
        match = re.search(rb'<meta name="strata-setup-token" content="([A-Za-z0-9_-]{43})"', page.read(65536))
        if not match:
            return False
    finally:
        connection.close()
    connection = HTTPConnection('127.0.0.1', port, timeout=.75)
    try:
        connection.request('POST', '/api/update/check', body=b'{}', headers={
            'Content-Type': 'application/json', 'X-Strata-Setup-Token': match[1].decode('ascii')})
        return connection.getresponse().status == 202
    finally:
        connection.close()


def run(options):
    app = ModelSetup(options=options)
    requested = getattr(options, 'ui_port', None)
    explicit = any(getattr(options, name, None) is not None for name in
                   (*_MODEL_OPTIONS, 'vision_tokens'))
    http = None
    for port in ([requested] if requested else UI_PORTS):
        try:
            existing = json_reply(port, '/api/identity', timeout=.15)
        except (OSError, HTTPException, ValueError, RuntimeError):
            existing = None
        if (isinstance(existing, dict) and existing.get('service') == 'strata-portable-ui'
                and existing.get('app_root') == str(app.root) and existing.get('version') == app.version):
            if explicit or getattr(options, 'port', None) is not None:
                raise SetupError(f'模型设置已运行：http://127.0.0.1:{port}/。本次命令参数未应用。请在该页面修改设置，或关闭已有启动器后重试。')
            try:
                requested_check = recheck_running_ui(port)
            except (OSError, HTTPException, ValueError):
                requested_check = False
            if not requested_check:
                print('[Update] 未能通知已有启动器检查版本，可在模型设置页手动重试。', flush=True)
            if not options.no_browser:
                webbrowser.open(f'http://127.0.0.1:{port}/'+('?enter=1' if options.action == 'start' else ''))
            print(f'模型设置已运行：http://127.0.0.1:{port}/', flush=True)
            return 0
        try:
            http = create_server(app, port)
            break
        except OSError:
            continue
    if http is None:
        raise SetupError('模型设置端口被占用，请用 --ui-port 指定一个空闲端口。')
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    app.check_updates()
    print(f'模型设置：{app.url}', flush=True)
    print('在网页中选择模型并启动。关闭此窗口会停止本启动器的服务。', flush=True)
    # Queue the requested configuration before ?enter=1 can ask to start the
    # previously saved profile. A first launch can also supply its own folder.
    if options.action == 'start' and (app.current_config is not None or (app.requested and app.model)):
        try:
            if explicit:
                app.begin(app.defaults(), launch=True)
            else:
                app.begin(existing=True)
        except (OSError, ValueError, RuntimeError) as error:
            app.set_job('error', '请重新保存模型设置。', str(error))
    if not options.no_browser:
        webbrowser.open(app.url+('?enter=1' if options.action == 'start' else ''))
    def stop_signal(signum, frame):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, stop_signal)
        while not app.closed.wait(.25):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)
    return 0
