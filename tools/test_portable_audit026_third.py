"""Third audit: cross-family defaults and explicit launcher intent."""
from types import SimpleNamespace
import unittest
from unittest import mock

import portable
from serve import portable_ui as ui
from tools import test_portable_ui as fixture


class LauncherSettings(unittest.TestCase):
    setUp = fixture.SetupPage.setUp
    tearDown = fixture.SetupPage.tearDown

    def saved_qwen(self):
        cfg = self.root/'strata-qwen.json'
        portable.save_json(cfg, {'args':['--max-context', '32768'], 'backend':'cuda',
                                 'vision':{'gpu':True, 'native_video':True}})
        self.app.current_config = cfg
        self.app.model = {'family':'deepseek41', 'path':str(self.root.parent/'ds-pack')}
        self.app.options = SimpleNamespace(data_dir=self.app.model['path'])

    def test_new_deepseek_path_does_not_inherit_incompatible_qwen_settings(self):
        self.saved_qwen()
        with mock.patch.object(ui, 'model_summary', return_value=self.app.model):
            accepted, _ = self.app._options(self.app.defaults())
        self.assertEqual(accepted['vision'], 'no')
        self.assertFalse(accepted['native_video'])
        self.assertEqual(accepted['backend'], 'cuda')
        self.assertLessEqual(accepted['context'], 8192)

    def test_explicit_unsupported_deepseek_options_fail_before_stopping_service(self):
        self.saved_qwen()
        for options in ({'vision':'gpu'}, {'native_video':True}, {'backend':'hip'}):
            with self.subTest(options=options):
                self.app.options = SimpleNamespace(vision='no', native_video=False, backend='cuda')
                for name, value in options.items():
                    setattr(self.app.options, name, value)
                self.app.set_job('idle', 'fixture')
                with mock.patch.object(ui, 'model_summary', return_value=self.app.model), \
                        mock.patch.object(self.app, 'stop_backend') as stop, \
                        mock.patch.object(ui.threading, 'Thread') as worker:
                    with self.assertRaises(ui.SetupError):
                        self.app.begin(self.app.defaults())
                    stop.assert_not_called()
                    worker.assert_not_called()
                    self.assertEqual(self.app.job['state'], 'idle')

    def test_explicit_deepseek_folder_uses_only_its_own_verified_profile(self):
        from tools import portable_deepseek as ds
        name = 'deepseek-v4.1-flash-1214-openuncensored'
        a, b = self.root/'A', self.root/'B'
        a.mkdir()
        b.mkdir()
        def save(folder, context, experts, vision):
            cfg = dict(arch='deepseek41', deepseek_release='1214', model_name=name,
                       tokenizer=str(folder/'tokenizer'), api_key='not-for-discovery',
                       args=['--pack',str(folder),'--max-context='+str(context),
                             '--experts',str(experts),'--vision',vision,'--dspark','none'])
            path = self.root/ds.profile_name(folder, '1214', name)
            portable.save_json(path, cfg)
            return path
        target = dict(family='deepseek41', model='native', model_name=name, pack_dir=str(b),
                      ds_release='1214', vision_available=True, dspark_available=False)
        self.app.current_config = save(a, 2048, 5, 'on')
        self.app.saved_folder = a
        self.app.requested = str(b)
        def choices():
            with mock.patch.object(portable, 'model_delivery', return_value=target):
                self.app.model = ui.model_summary(b, portable)
            self.assertNotIn('not-for-discovery', str(self.app.model))
            defaults = self.app.defaults()
            return defaults['context'], defaults['vision'], defaults['speed']
        self.assertEqual(choices(), (8192,'no','full'))
        path = save(b, 4096, 6, 'off')
        self.assertEqual(choices(), (4096,'no','full'))
        portable.save_json(path, portable.read_config(self.app.current_config))
        self.assertEqual(choices(), (8192,'no','full'))
        self.app.options = SimpleNamespace(context=1024, vision='gpu', speed='faster')
        self.assertEqual(choices(), (1024,'gpu','faster'))

    def test_inherited_native_cannot_block_text_hip_standard_or_qwen36(self):
        self.saved_qwen()
        for family, opts, vision in [('qwen', {'vision':'no'}, 'no'), ('qwen', {'backend':'hip'}, 'no'),
                                     ('qwen', {'runtime_lane':'standard'}, 'gpu'), ('qwen36', {}, 'no')]:
            self.app.options = SimpleNamespace(**opts)
            self.app.model['family'] = family
            with (self.subTest(family=family, opts=opts), mock.patch.object(self.app, 'vision_available', return_value=True),
                  mock.patch.object(ui, 'model_summary', return_value=self.app.model)):
                accepted, _ = self.app._options(self.app.defaults())
                self.assertFalse(accepted['native_video'])
                self.assertEqual(accepted['vision'], vision)
                self.app.options.native_video = True
                with self.assertRaises(ui.SetupError):
                    self.app._options(self.app.defaults())

    def test_shape_reader_accepts_only_compatible_inherited_vision(self):
        self.saved_qwen()
        self.app.options = SimpleNamespace()
        for available in (True, False):
            self.app.model.update(family='qwen36', shape_engine=True,
                                  text_only=not available, vision_available=available)
            with self.subTest(available=available), mock.patch.object(ui, 'model_summary', return_value=self.app.model):
                accepted, _ = self.app._options(self.app.defaults())
                self.assertFalse(accepted['native_video'])
                self.assertEqual(accepted['vision'], 'cpu' if available else 'no')

    def test_explicit_qwen4_sidecar_replaces_only_the_other_saved_choice(self):
        self.app.model = dict(family='qwen4-35b-a3b', path=str(self.root/'A'), qwen4_sidecars=True, shape_engine=True)
        self.app.current_config = self.root/'strata-a.json'
        for key, other in [('qwen4_loop', 'qwen4_mtp'), ('qwen4_mtp', 'qwen4_loop')]:
            portable.save_json(self.app.current_config, {'args':[], other:str(self.root/'A'/other)})
            with self.subTest(key=key), mock.patch.object(ui, 'model_summary', return_value=self.app.model):
                self.app.options = SimpleNamespace(**{key:'on'})
                opts, _ = self.app._options(self.app.defaults())
                self.assertEqual((opts[key],opts[other]), ('on','off'))
                setattr(self.app.options, other, 'on')
                with self.assertRaisesRegex(ui.SetupError, 'MTP.*Loop'):
                    self.app._options(self.app.defaults())

    def test_form_auto_vision_is_explicit_when_bundled_reader_exists(self):
        data = dict(path=str(self.root/'A'), port=8080, native_video=False, backend='cuda',
                    vision='auto', context=32768)
        for available in (True, False):
            with (self.subTest(available=available), mock.patch.object(ui, 'free_port', return_value=8080),
                  mock.patch.object(self.app, 'vision_available', return_value=available),
                  mock.patch.object(self.app, '_spawn', return_value=mock.Mock(wait=lambda:1)) as spawn):
                self.app._configure_and_start(data, dict(family='qwen'))
                cmd = spawn.call_args.args[0]
                self.assertEqual('--vision' in cmd, available)
                if available:
                    self.assertEqual(cmd[cmd.index('--vision')+1], 'auto')

    def test_legacy_vision_auto_resolves_before_calling_encoder(self):
        import prepare_portable_vision as vision
        cfg = self.root/'strata-qwen.json'
        (self.root/'vision').mkdir()
        portable.save_json(self.root/'vision/profile-template.json', {'vision':{}})
        (self.root/'strata-vision.exe').touch()
        argv = ['portable.py', 'start', '--no-browser', '--vision', 'auto']
        with (mock.patch('sys.argv', argv), mock.patch.object(portable.os, 'chdir'),
              mock.patch.object(portable.threading, 'Thread'), mock.patch.object(portable, 'isolate_setup'),
              mock.patch.object(portable, 'data_path'), mock.patch.object(portable, 'environment_check'),
              mock.patch.object(portable, 'configured_engine', return_value=self.root),
              mock.patch.object(portable, 'model_delivery', return_value=dict(family='qwen')),
              mock.patch.object(vision, 'verify', return_value=self.root/'fixture.gguf'),
              mock.patch.object(vision, 'catalog', return_value=dict(family='qwen')),
              mock.patch('tools.portable_shape_launch.server_entry', return_value='mock'),
              mock.patch.object(portable.subprocess, 'call', return_value=0)):
            for capacity, reserve, gpu in [(32, [], True), (32, ['--vram-reserve-mib', '700'], True), (16, [], False)]:
                self.fingerprint['gpu'] = [dict(index=0, vram_gb=capacity)]
                portable.save_json(portable.STATE, dict(portable_fingerprint=self.fingerprint, portable_config=cfg.name))
                portable.save_json(cfg, dict(backend='cuda', args=['--native','main.gguf']+reserve))
                self.assertEqual(portable.main(), 0)
                self.assertIs(portable.read_config(cfg)['vision']['gpu'], gpu)

    def test_non_temporal_qwen4_remembers_text_or_frames_but_never_native(self):
        from tools import portable_shape_launch as launch
        name = 'qwen4-35b-a3b-ud-q4_k_xl'
        data = self.root/'model'
        model = dict(model_name=name, shape='q4_lite', format='gguf')
        cfg = dict(model_name=name, args=['--ple-gguf', str(data/'ple.gguf'), '--qwen4-video'])
        def mode():
            return launch.saved_qwen4_options(data, model, cfg).get('qwen4_saved_mode')
        self.assertEqual(mode(), 'text')
        cfg['vision'] = dict(mmproj=str(data/'vision.gguf'), qwen4_temporal=True)
        self.assertEqual(mode(), 'frames')
        cfg['vision']['mmproj'] = str(self.root/'other'/'vision.gguf')
        self.assertIsNone(mode())
        cfg['args'][1] = str(self.root/'other'/'ple.gguf')
        cfg.pop('vision')
        self.assertIsNone(mode())

    def test_qwen4_context_only_keeps_same_pack_text_mode_when_legacy_reader_exists(self):
        from pathlib import Path
        from tools import portable_shape_launch as launch
        data = self.root/'model'
        data.mkdir()
        (self.root/'vision/weights').mkdir(parents=True)
        (self.root/'vision/weights/test').touch()
        portable.save_json(self.root/'vision/catalog.json', {'file':'test'})
        self.fingerprint.update(data=str(data), edition='VisionReady-NoMainModel')
        name = sorted(launch.NATIVE_MODELS)[0]
        cfg = self.root/f'strata-{name}.json'
        model = dict(shape='q4_lite', family='qwen4-35b-a3b', model_name=name, t8_shape_engine=True,
                     vision_available=True, format='gguf')
        def worker(cmd, **kw):
            portable.save_json(Path(cmd[cmd.index('--output')+1]),
                               dict(args=[], model_name=name, t8_component_sha256='fixture'))
        with (mock.patch.object(portable.os, 'chdir'), mock.patch.object(portable, 'environment_check'),
              mock.patch.object(portable, 'isolate_setup'), mock.patch.object(portable, 'data_path', return_value=data),
              mock.patch.object(portable, 'model_delivery', return_value=model), mock.patch.object(launch, 'frozen'),
              mock.patch.object(launch, 'hardware', return_value=(dict(backend='cuda', sha256='fixture'), {}, None)),
              mock.patch.object(launch.subprocess, 'run', side_effect=worker) as run):
            for flags, expected in [([], False), (['--vision', 'auto'], True), (['--vision', 'cpu'], True)]:
                portable.save_json(portable.STATE, dict(portable_fingerprint=self.fingerprint, portable_config=cfg.name))
                portable.save_json(cfg, dict(args=['--ple-gguf',str(data/'ple.gguf')], model_name=name,
                                             t8_shape='q4_lite', t8_runtime=launch.RUNTIME))
                with mock.patch('sys.argv', ['portable.py','configure','--context','8192'] + flags):
                    self.assertEqual(portable.main(), 0)
                    self.assertEqual('--vision' in run.call_args.args[0], expected)

    def test_qwen_text_only_context_change_preserves_mode_in_gui_and_cli(self):
        cfg = self.root/'strata-Q.json'
        portable.save_json(cfg, dict(backend='cuda', model_name='Q', args=['--max-context', '32768']))
        self.app.current_config = cfg
        self.app.model = dict(family='qwen', api_model_id='Q', path=self.fingerprint['data'])
        (self.root/'vision/weights').mkdir(parents=True)
        (self.root/'vision/weights/test').touch()
        portable.save_json(self.root/'vision/catalog.json', {'file':'test'})
        self.fingerprint['edition'] = 'VisionReady-NoMainModel'
        portable.save_json(portable.STATE, dict(portable_config=cfg.name, portable_fingerprint=self.fingerprint))
        with (mock.patch.object(self.app, 'vision_available', return_value=True),
              mock.patch.object(portable.os, 'chdir'), mock.patch.object(portable, 'environment_check'),
              mock.patch.object(portable, 'isolate_setup'), mock.patch.object(portable, 'data_path'),
              mock.patch.object(portable, 'model_delivery', return_value=dict(family='qwen', model_name='Q')),
              mock.patch.object(portable, 'configure', return_value=(0, cfg)) as configure):
            for given, expected in ((None, 'no'), ('auto', 'auto'), ('gpu', 'gpu')):
                self.app.options = SimpleNamespace(vision=given, context=8192)
                self.assertEqual(self.app.defaults()['vision'], expected)
                argv = ['portable.py', 'configure', '--context', '8192']
                with mock.patch('sys.argv', argv + (['--vision', given] if given else [])):
                    self.assertEqual(portable.main(), 0)
                    self.assertEqual(configure.call_args.args[3], expected)
            self.app.options = SimpleNamespace()
            self.app.model['api_model_id'] = 'another'
            self.assertEqual(self.app.defaults()['vision'], 'auto')
            self.fingerprint['data'] += '-other'
            with mock.patch('sys.argv', argv):
                self.assertEqual(portable.main(), 0)
                self.assertEqual(configure.call_args.args[3], 'auto')

    def test_qwen_saved_options_are_preserved(self):
        self.saved_qwen()
        self.app.model['family'] = 'qwen'
        self.app.options = SimpleNamespace()
        result = self.app.defaults()
        self.assertEqual(result['context'], 32768)
        self.assertEqual(result['backend'], 'cuda')
        self.assertEqual(result['vision'], 'gpu')
        self.assertTrue(result['native_video'])

    def test_explicit_folder_does_not_inherit_active_native_or_mtp(self):
        cfg = self.root/'strata-active.json'
        name = 'qwen4-35b-a3b-openuncensored-q4_k_m'
        a, b = self.root/'A', self.root/'B'
        portable.save_json(cfg, dict(args=['--ple-gguf',str(a/'main.gguf'),'--qwen4-video'],
                                     model_name=name, qwen4_mtp=str(a/'mtp'),
                                     vision=dict(gpu=False,qwen4_temporal=True,mmproj=str(a/'mm.gguf'))))
        self.app.current_config = cfg
        self.app.saved_folder = a
        self.app.requested = str(b)
        self.app.model = dict(family='qwen4-35b-a3b', path=str(b), api_model_id=name, shape_engine=True,
                              qwen4_temporal=True, vision_available=True)
        defaults = self.app.defaults()
        self.assertFalse(defaults['native_video'])
        self.assertEqual(defaults['qwen4_mtp'], 'off')
        self.assertEqual(defaults['vision'], 'cpu')
        self.app.model['qwen4_saved_mode'] = 'native'
        self.assertTrue(self.app.defaults()['native_video'])
        self.app.options = SimpleNamespace(vision='no')
        self.assertFalse(self.app.defaults()['native_video'])

    def existing_identity(self):
        return {'service':'strata-portable-ui', 'app_root':str(self.app.root), 'version':self.app.version}

    def test_existing_launcher_cannot_silently_ignore_new_options(self):
        for override in ({'data_dir':'different-model'}, {'context':2048}, {'speed':'faster'},
                         {'port':8099}, {'native_video':False}, {'vision_tokens':1024},
                         {'qwen4_mtp':'off'}, {'qwen4_loop':'on'}, {'runtime_lane':'compat'}):
            with self.subTest(override=override), \
                    mock.patch.object(ui, 'ModelSetup', return_value=self.app), \
                    mock.patch.object(ui, 'json_reply', return_value=self.existing_identity()), \
                    mock.patch.object(ui, 'create_server') as create, \
                    mock.patch.object(ui.webbrowser, 'open') as browser:
                with self.assertRaisesRegex(ui.SetupError, '已运行'):
                    ui.run(SimpleNamespace(action='start', no_browser=False, **override))
                create.assert_not_called()
                browser.assert_not_called()

    def test_plain_second_launch_reuses_current_settings_page(self):
        with mock.patch.object(ui, 'ModelSetup', return_value=self.app), \
                mock.patch.object(ui, 'json_reply', return_value=self.existing_identity()), \
                mock.patch.object(ui, 'create_server') as create, \
                mock.patch.object(ui.webbrowser, 'open') as browser:
            self.assertEqual(ui.run(SimpleNamespace(action='start', no_browser=False)), 0)
            create.assert_not_called()
            browser.assert_called_once()
            self.assertTrue(browser.call_args.args[0].endswith('?enter=1'))


if __name__ == '__main__':
    unittest.main()
