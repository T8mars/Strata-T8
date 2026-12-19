"""Recovery identity and late cancellation checks without real inference models."""
from contextlib import contextmanager
import io
from pathlib import Path
import threading
import unittest
from unittest import mock

from serve import test_asr_lifecycle as speech_fixture
from serve import test_media_jobs as media_fixture
from serve import test_video_recovery_026 as recovery_fixture
from serve import media_jobs


class VisionRecoveryIdentity(unittest.TestCase):
    setUp = recovery_fixture.RecoveryContext.setUp
    signature = recovery_fixture.RecoveryContext.signature
    write = recovery_fixture.RecoveryContext.write

    def test_visual_encoder_and_projector_replacement_invalidates_checkpoint(self):
        from types import SimpleNamespace
        executable = self.write('vision/strata-vision.exe', b'encoder')
        projector = self.write('vision/mmproj.gguf', b'projector')
        model = self.write('vision/tokenizer.gguf', b'model')
        self.service.vision = SimpleNamespace(
            spawn=([str(executable), '--mmproj', str(projector), '--model', str(model)], None, None),
            dir=self.root)
        for path in (executable, projector, model):
            with self.subTest(asset=path.name):
                before = self.signature()
                path.write_bytes(path.read_bytes() + b'changed')
                original = Path.read_bytes
                def read(candidate):
                    self.assertNotEqual(candidate, path, 'recovery must not hash large vision weights')
                    return original(candidate)
                with mock.patch.object(Path, 'read_bytes', read):
                    self.assertNotEqual(before, self.signature())

    def test_visual_reader_arguments_change_but_load_state_does_not(self):
        from types import SimpleNamespace
        self.service.vision = SimpleNamespace(
            spawn=(['reader', '--max-tokens', '300'], None, None), dir=self.root)
        before = self.signature()
        self.service.vision.native_video = True
        self.service.vision.stopped = False
        self.assertEqual(before, self.signature())
        self.service.vision.spawn[0][-1] = '1024'
        self.assertNotEqual(before, self.signature())

    def test_automatic_fallback_keeps_identity_but_replaced_reader_does_not(self):
        from serve.server import Vision
        executable = self.write('vision/gpu-reader.exe', b'gpu')
        fallback = self.write('vision/cpu-reader.exe', b'cpu')
        projector = self.write('vision/mmproj.gguf', b'projector')
        model = self.write('vision/tokenizer.gguf', b'model')
        arguments = lambda cfg: [str(executable if cfg.get('gpu') else fallback),
                                '--mmproj', str(projector), '--model', str(model)]
        with mock.patch('serve.server.vision_reader.cpu_fallback', return_value={'gpu':False}), \
                mock.patch.object(Vision, 'reader_args', side_effect=arguments), \
                mock.patch.object(Vision, 'work_dir', return_value=self.root):
            self.service.vision = Vision({'gpu':True}, lazy=True)
        before = self.signature()
        self.service.vision.spawn, self.service.vision.fallback = self.service.vision.fallback, None
        self.assertEqual(before, self.signature())
        for path in (executable, fallback, projector, model):
            with self.subTest(asset=path.name):
                before = self.signature()
                path.write_bytes(path.read_bytes() + b'changed')
                self.assertNotEqual(before, self.signature())


class UploadCancellation(unittest.TestCase):
    def test_inline_and_reused_video_report_the_same_disconnect(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from serve.portable_media import media_post

        class RequestCancelled(Exception):
            pass

        handler = SimpleNamespace(_watch_client=lambda signal: signal.set())
        store = SimpleNamespace(source=lambda *_: nullcontext((b'a', None)))
        for payload in ({'data':'YQ=='}, {'source_id':'a'*32}):
            with self.subTest(source=next(iter(payload))), self.assertRaises(RequestCancelled), \
                    mock.patch('subprocess.Popen', side_effect=AssertionError('started a decoder')):
                media_post(handler, '/v1/video/sample', payload, SimpleNamespace(vision=True),
                           None, store, RequestCancelled)


class LocalReadCancellation(unittest.TestCase):
    def test_stop_while_opening_local_media_is_cancelled_not_failed(self):
        from serve.asr.manager import AsrManager
        import tempfile
        cancel = threading.Event()
        original = Path.open
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'local.media'
            source.write_bytes(b'video')
            worker = AsrManager(Path(directory))
            def stop_on_open(path, *args, **kwargs):
                file = original(path, *args, **kwargs)
                if path == source and args == ('rb',):
                    cancel.set()
                return file
            with mock.patch.object(Path, 'open', stop_on_open), mock.patch('subprocess.Popen') as start:
                with self.assertRaises(InterruptedError):
                    worker.transcribe(source, cancel=cancel)
            start.assert_not_called()
            self.assertEqual(worker.progress()['phase'], 'cancelled')
            self.assertFalse(worker.lock.locked())


class SpeechLateCancellation(unittest.TestCase):
    setUp = speech_fixture.OwnedWorker.setUp
    write_worker = speech_fixture.OwnedWorker.write_worker
    complete_worker = speech_fixture.OwnedWorker.complete_worker

    def test_cancel_at_empty_audio_return_does_not_report_completed(self):
        for status in ('no_track', 'silence'):
            with self.subTest(status=status):
                cancel = threading.Event()
                def extracted(*args, **kwargs):
                    cancel.set()
                    return {'status':status, 'pcm':None, 'window_start_s':0, 'window_end_s':2}
                with mock.patch('serve.media_jobs.extract_audio', side_effect=extracted):
                    with self.assertRaises(InterruptedError):
                        self.manager.transcribe(io.BytesIO(b'fixture'), cancel=cancel)
                self.assertEqual(self.manager.progress()['phase'], 'cancelled')

    def test_late_cancel_at_silent_result_validation(self):
        from serve.asr import manager
        original = manager.transcript
        cancel = threading.Event()
        def validate(value):
            result = original(value)
            cancel.set()
            return result
        empty = dict(status='no_track', pcm=None, window_start_s=0, window_end_s=1)
        with mock.patch('serve.media_jobs.extract_audio', return_value=empty), \
                mock.patch.object(manager, 'transcript', side_effect=validate):
            with self.assertRaises(InterruptedError):
                self.manager.transcribe(io.BytesIO(b'fixture'), cancel=cancel)
        self.assertEqual(self.manager.progress()['phase'], 'cancelled')

    def test_stop_at_cuda_lease_does_not_evict_chat_or_vision(self):
        from types import SimpleNamespace
        from serve.asr import manager, integration
        cancel = threading.Event()
        @contextmanager
        def stop_on_lease(identity):
            cancel.set()
            yield
        service = SimpleNamespace(engine=SimpleNamespace(batch=0, unload=mock.Mock()),
                                  vision=SimpleNamespace(unload=mock.Mock()), fifo=threading.Lock(),
                                  status={}, status_lock=threading.Lock())
        with (mock.patch.object(manager.config, 'load', return_value={**manager.config.DEFAULTS, 'device':'cuda'}),
              mock.patch.object(manager, 'resource_lease', side_effect=stop_on_lease),
              mock.patch('subprocess.Popen') as start):
            with self.assertRaises(InterruptedError):
                self.manager.transcribe(io.BytesIO(b'clip'), cancel=cancel, gpu_scope=lambda: integration.gpu_scope(service))
        start.assert_not_called()
        service.engine.unload.assert_not_called()
        service.vision.unload.assert_not_called()
        self.assertEqual(self.manager.progress()['phase'], 'cancelled')
        self.assertFalse(self.manager.lock.locked())

    def test_cancel_after_job_write_does_not_spawn_worker(self):
        from serve.asr import manager
        self.complete_worker()
        cancel = threading.Event()
        original = manager.atomic_json
        def write(path, value, **kwargs):
            original(path, value, **kwargs)
            if path.name == 'job.json':
                cancel.set()
        with mock.patch.object(manager, 'atomic_json', side_effect=write), \
                mock.patch('subprocess.Popen', side_effect=AssertionError('worker started after Stop')):
            with self.assertRaises(InterruptedError):
                self.manager.transcribe(io.BytesIO(b'fixture'), cancel=cancel)
        self.assertEqual(self.manager.progress()['phase'], 'cancelled')
        self.assertFalse(self.manager.lock.locked())

    def test_stop_during_cache_write_cleans_temp_and_allows_retry(self):
        from serve.asr import manager
        self.complete_worker()
        cancel = threading.Event()
        original = manager.atomic_json
        def write(path, value, **kwargs):
            if path.parent.name == '.asr-cache':
                cancel.set()
            original(path, value, **kwargs)
        with mock.patch.object(manager, 'atomic_json', side_effect=write):
            with self.assertRaises(InterruptedError):
                self.manager.transcribe(io.BytesIO(b'fixture'), cancel=cancel)
        self.assertEqual(self.manager.progress()['phase'], 'cancelled')
        self.assertEqual(list((self.root / '.asr-cache').iterdir()), [])
        self.assertFalse(self.manager.transcribe(io.BytesIO(b'fixture'))['cache_hit'])
        self.assertTrue(self.manager.transcribe(io.BytesIO(b'fixture'))['cache_hit'])

    def test_device_lease_does_not_grow_with_use(self):
        from serve.asr.manager import resource_lease
        for _ in range(8):
            with resource_lease('test-audio'):
                with self.assertRaisesRegex(RuntimeError, 'owns this device'):
                    with resource_lease('test-audio'):
                        self.fail('overlapping lease')
        locks = list((self.root / 'appdata' / 'Strata' / 'asr-leases').glob('*.lock'))
        self.assertEqual([p.stat().st_size for p in locks], [1])

    def test_cancel_during_cached_transcript_read_does_not_report_completed(self):
        self.complete_worker()
        self.manager.transcribe(io.BytesIO(b'fixture'))
        cancel = threading.Event()
        original = Path.open
        def read(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if path.parent.resolve() == (self.root/'.asr-cache').resolve() and stream.mode == 'rb':
                @contextmanager
                def cancel_after_read():
                    with stream:
                        yield stream
                    cancel.set()
                return cancel_after_read()
            return stream
        with mock.patch.object(Path, 'open', read), \
                mock.patch('subprocess.Popen', side_effect=AssertionError('no new worker on a cancelled cache hit')):
            with self.assertRaises(InterruptedError):
                self.manager.transcribe(io.BytesIO(b'fixture'), cancel=cancel)
        self.assertEqual(self.manager.progress()['phase'], 'cancelled')
        self.assertTrue(cancel.is_set())


class DecodeLateCancellation(unittest.TestCase):
    setUp = media_fixture.IsolatedMedia.setUp

    def test_cancel_during_video_result_validation_does_not_return_frames(self):
        from tools import strata_video
        cancel = threading.Event()
        validate = strata_video.validate_manifest
        def checked(*args, **kwargs):
            result = validate(*args, **kwargs)
            cancel.set()
            return result
        with mock.patch.object(strata_video, 'validate_manifest', side_effect=checked):
            with self.assertRaises(InterruptedError):
                media_jobs.sample_video(self.data, self.options, cancel)

    def test_cancel_during_audio_result_read_does_not_return_pcm(self):
        from serve.test_asr import AudioClock
        cancel = threading.Event()
        read = media_jobs._audio_result
        def checked(*args, **kwargs):
            result = read(*args, **kwargs)
            cancel.set()
            return result
        with mock.patch.object(media_jobs, '_audio_result', side_effect=checked):
            with self.assertRaises(InterruptedError):
                media_jobs.extract_audio(AudioClock().wav(), start_s=0, end_s=1, cancel=cancel)


if __name__ == '__main__':
    unittest.main()
