"""Tiny on-disk fixtures for incomplete sidecar model deliveries."""
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from serve.portable_ui import model_summary
from tools import portable_shape_models as models, portable_shape_worker as worker

MAIN=b'GGUFmain'
Q4=b'GGUFpreferred'
Q8=b'GGUFalternate'
VISION=b'GGUFprojector'


def slot(name,data):
    return {'file':name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}


class ShapeSidecars(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory(prefix='Strata sidecar fixture ')
        self.addCleanup(temporary.cleanup)
        self.folder=Path(temporary.name).resolve()
        self.primary=slot('model.gguf',MAIN)
        self.q4=slot('model-ple-q4.gguf',Q4)
        self.q8=slot('model-ple-q8.gguf',Q8)
        self.vision=slot('projector.gguf',VISION)
        self.row={'entry':self.primary['file'],'files':[self.primary,self.q4],'ple_alternative':self.q8,
                  'vision':self.vision,'family':'qwen4-35b-a3b','shape':'q4_lite',
                  'model':'fixture','model_name':'Fixture'}
        self.write(self.primary,MAIN)

    def write(self,spec,body):
        path=self.folder/spec['file']
        path.write_bytes(body)
        return path

    def inspect(self):
        return models.inspect(self.folder,rows=[self.row])

    def test_nineteenth_incomplete_preferred_ple_can_use_complete_alternate(self):
        preferred=self.write(self.q4,Q4[:4])
        self.write(self.q8,Q8)
        result=self.inspect()
        self.assertEqual(result['ple'],'q8')
        self.assertEqual(result['files'],[self.primary,self.q8])
        self.assertEqual(preferred.read_bytes(),Q4[:4])

    def test_nineteenth_wrong_preferred_gguf_header_uses_complete_alternate(self):
        self.write(self.q4,b'BAD!'+Q4[4:])
        self.write(self.q8,Q8)
        self.assertEqual(self.inspect()['ple'],'q8')

    def test_nineteenth_both_complete_tables_keep_the_preferred_q4(self):
        self.write(self.q4,Q4)
        self.write(self.q8,Q8)
        result=self.inspect()
        self.assertEqual(result['ple'],'q4')
        self.assertEqual(result['files'],[self.primary,self.q4])

    def test_nineteenth_two_invalid_tables_report_both_alternatives(self):
        self.write(self.q4,Q4[:4])
        self.write(self.q8,b'BAD!'+Q8[4:])
        with self.assertRaisesRegex(ValueError,'model-ple-q4[.]gguf.*model-ple-q8[.]gguf'):
            self.inspect()

    def test_nineteenth_complete_alternate_never_hides_a_broken_main_file(self):
        self.write(self.primary,b'NOPE'+MAIN[4:])
        self.write(self.q8,Q8)
        with self.assertRaisesRegex(ValueError,'Not a GGUF file: model[.]gguf'):
            self.inspect()

    def test_nineteenth_bad_optional_projector_does_not_hide_a_text_model(self):
        self.write(self.q4,Q4)
        self.write(self.vision,b'GGUF')
        result=self.inspect()
        self.assertTrue(result['text_only'])
        self.assertFalse(result['vision_available'])
        self.assertIn('projector.gguf',result['vision_issue'])
        self.assertEqual(result['files'],[self.primary,self.q4])

    def test_nineteenth_absent_optional_projector_is_not_an_error_but_valid_one_enables_vision(self):
        self.write(self.q4,Q4)
        absent=self.inspect()
        self.assertTrue(absent['text_only'])
        self.assertNotIn('vision_issue',absent)
        self.write(self.vision,VISION)
        ready=self.inspect()
        self.assertFalse(ready['text_only'])
        self.assertTrue(ready['vision_available'])

    def test_nineteenth_fallback_worker_hashes_only_selected_ple_and_rejects_a_changed_digest(self):
        self.write(self.q4,Q4[:4])
        alternate=self.write(self.q8,Q8)
        result=self.inspect()
        cache=self.folder/'fixture-cache'
        cache.mkdir()
        worker.check_files(self.folder,result,cache,False)
        receipt=json.loads((cache/'inputs.json').read_text(encoding='utf8'))
        self.assertEqual(set(receipt),{self.primary['sha256'],self.q8['sha256']})
        alternate.write_bytes(Q8[:-1]+b'X')
        with self.assertRaisesRegex(ValueError,'SHA256 mismatch.*model-ple-q8'):
            worker.check_files(self.folder,result,cache,False)

    def test_nineteenth_portable_model_card_reports_text_only_with_the_projector_reason(self):
        self.write(self.q4,Q4[:4])
        self.write(self.q8,Q8)
        self.write(self.vision,b'NOPE'+VISION[4:])
        portable=SimpleNamespace(model_delivery=lambda path:models.inspect(path,rows=[self.row]),
                                 model_api_id=lambda model:model['model_name'])
        card=model_summary(self.folder,portable)
        self.assertEqual(card['api_model_id'],'Fixture')
        self.assertTrue(card['complete'])
        self.assertTrue(card['text_only'])
        self.assertFalse(card['vision_available'])
        self.assertIn('Not a GGUF file: projector.gguf',card['vision_issue'])
        self.assertEqual(card['bytes'],len(MAIN)+len(Q8))
