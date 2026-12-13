import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import portable
from tools import portable_shape_launch as shape

class UpgradeProbe(unittest.TestCase):
    def test_old_signed_runtime_and_run_config_are_reused_for_app_update(self):
        with tempfile.TemporaryDirectory() as location:
            d=Path(location); cfg=d/'strata-saved.json'; statefile=d/'portable-settings.json'
            model=d/'模型目录'
            model.mkdir()
            state={'portable_data_dir':str(model),'portable_config':cfg.name,
                   'portable_fingerprint':{'version':'0.2.26-t8.2','data':str(model)}}
            after={'version':'0.2.30-t8.1','data':str(model)}
            old={'t8_runtime':'strata-0.2.26','t8_shape':'q4_lite','t8_component_sha256':'a'*64,'backend':'cuda',
                 'port':8012,'args':['--max-context','8192','--kv','int8'],'model_name':'saved-local-qwen4',
                 'sampling':{'temperature':0.25},'vision':{'qwen4_temporal':True},'host':'0.0.0.0','api_key':'fixture-only'}
            portable.save_json(cfg,old); portable.save_json(statefile,state); prior=cfg.read_bytes()
            with patch.object(portable,'ROOT',d),patch.object(portable,'STATE',statefile), \
                 patch.object(portable,'read_config',side_effect=lambda p: portable.read_json(p)), \
                 patch.object(portable,'model_delivery',return_value={'family':'qwen4'}) as discover, \
                 patch.object(shape,'verify_saved_runtime',create=True) as validate, \
                 patch.object(shape,'configure_shape',side_effect=RuntimeError('Required new signed engine is not installed')) as rebuild:
                portable.refresh_updated_config(cfg,state,after)
                validate.assert_called_once()
                discover.assert_not_called()
                rebuild.assert_not_called()
            self.assertEqual(cfg.read_bytes(),prior)
            self.assertEqual(portable.read_json(statefile)['portable_fingerprint'],after)

    def test_failed_runtime_check_does_not_commit_state_or_replace_cfg(self):
        with tempfile.TemporaryDirectory() as location:
            d=Path(location); cfg=d/'existing.json'; statefile=d/'portable-settings.json'
            state={'portable_fingerprint':{'version':'0.2.26-t8.2'}}
            portable.save_json(cfg,{'t8_runtime':shape.RUNTIME}); portable.save_json(statefile,state)
            original=(cfg.read_bytes(),statefile.read_bytes())
            with patch.object(portable,'ROOT',d),patch.object(portable,'STATE',statefile), \
                 patch.object(portable,'read_config',side_effect=portable.read_json), \
                 patch.object(shape,'verify_saved_runtime',side_effect=ValueError('signed engine missing')):
                with self.assertRaisesRegex(RuntimeError,'无需重新下载模型'):
                    portable.refresh_updated_config(cfg,state,{'version':'0.2.30-t8.1'})
            self.assertEqual((cfg.read_bytes(),statefile.read_bytes()),original)
            self.assertEqual(state['portable_fingerprint']['version'],'0.2.26-t8.2')

    def test_known_older_pin_kept_but_not_offered_for_fresh_install(self):
        from tools.portable_feed_catalog import frozen, saved_component
        app=Path(portable.__file__).resolve().parent
        current=frozen(app)[('q4_lite','cuda','cuda13')]
        historic=json.loads((app/'data/upstream-v0.2.26/strata-feed.json').read_bytes())
        p=next(r for r in historic['shape_engines']['packages'] if r['shape']=='q4_lite'
               and r['platform']=='windows-x86_64' and r['variant']=='cuda13')
        self.assertNotEqual(p['sha256'],current['sha256'])
        self.assertEqual(saved_component(app,p['sha256'],'q4_lite','cuda')['version'],p['version'])
        with self.assertRaises(ValueError):
            saved_component(app,p['sha256'],'q4_lite','hip')

    def test_pin_selection_preserves_both_generations_and_rejects_partial_files(self):
        from tools.portable_shape_models import inspect
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); name='Model.strata'
            row={'entry':name,'files':[{'file':name,'size':11,'sha256':'b'*64}],
                 'primary_versions':{'v3':{'file':name,'size':15,'sha256':'a'*64}},
                 'shape':'q4_lite','model_name':'unchanged-id'}
            for size,generation,sha in ((11,'v2','b'*64),(15,'v3','a'*64)):
                path=root/name
                path.write_bytes(b'x'*size)
                result=inspect(root,rows=[row])
                self.assertEqual(result['model_file_version'],generation)
                self.assertEqual(result['files'][0]['sha256'],sha)
                self.assertEqual(result['model_name'],'unchanged-id')
                self.assertEqual(path.read_bytes(),b'x'*size)
            (root/name).write_bytes(b'partial')
            with self.assertRaisesRegex(ValueError,'Incomplete'):
                inspect(root,rows=[row])


if __name__=='__main__': unittest.main()
