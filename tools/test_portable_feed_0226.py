import unittest
from pathlib import Path
from tools import portable_feed_catalog as cat

class FrozenFeed(unittest.TestCase):
    def test_carried_and_shape_packages(self):
        d=cat.ROOT/'data'/('upstream-'+cat.TAG)
        c=cat.load_verified((d/'strata-feed.json').read_bytes(),(d/'strata-feed.json.sig').read_bytes(),cat.TAG)
        self.assertEqual(len(c),30)
        self.assertEqual(cat.select(c,'dsv41','cuda','cuda13')['source_tag'],'v0.2.13')
        self.assertEqual(cat.select(c,'engine','hip','rdna3')['version'],'0.1.73')
        self.assertEqual(cat.select(c,'hy4','cuda','cuda13')['source_tag'],'v0.2.21')
        self.assertEqual(cat.select(c,'q4_lite','cuda','cuda13',arch='sm_89',driver='616.56')['version'],'0.1.74')
        self.assertEqual(cat.select(c,'ling32','hip')['source_tag'],'v0.2.25')
        self.assertEqual(cat.select(c,'inkling2','sycl')['version'],'0.1.73')
        for params in [dict(shape='q4_lite',backend='sycl'),dict(shape='q4_lite',backend='cuda',variant='cuda13',arch='sm_61'),dict(shape='q4_lite',backend='cuda',variant='cuda13',driver='570.01')]:
            with self.assertRaises(ValueError):cat.select(c,**params)
    def test_dual_generation_q4_retains_only_the_reviewed_build(self):
        catalog = cat.frozen()
        for key in cat._REVIEWED_Q4:
            old = catalog[key]
            new = dict(old, version='0.1.84', min_runtime='0.1.81', sha256='a'*64)
            for pair in ([old, new], [new, old]):
                self.assertIs(cat._one_package(key, pair), old)
            for invalid in ([old, old], [old, new, new], [old, dict(new, version=old['version'])],
                            [dict(old, sha256='b'*64), new], [old, dict(new, min_runtime=None)]):
                with self.assertRaisesRegex(ValueError, 'Ambiguous engine'):
                    cat._one_package(key, invalid)
            with self.assertRaisesRegex(ValueError, 'Ambiguous engine'):
                cat._one_package(('engine', 'cuda', 'cuda13'), [old, new])

    def test_unversioned_intel_exception_is_archive_specific(self):
        key = ('q4_lite', 'sycl', '')
        old = cat.frozen()[key]
        new = dict(old, version='0.1.94', sha256=cat._Q4_SYCL_0194)
        self.assertIs(cat._one_package(key, [new, old]), old)
        for row in (dict(new, version='0.1.95'), dict(new, sha256='f'*64)):
            with self.assertRaisesRegex(ValueError, 'Ambiguous engine'):
                cat._one_package(key, [old, row])

    def test_tampering_wrong_release_and_rollback(self):
        d=cat.ROOT/'data'/('upstream-'+cat.TAG);raw=(d/'strata-feed.json').read_bytes();sig=(d/'strata-feed.json.sig').read_bytes()
        for body,tag,n in [(raw+b' ',cat.TAG,140),(raw,'v0.2.25',140),(raw,cat.TAG,143)]:
            with self.assertRaises(ValueError):cat.load_verified(body,sig,tag,minimum_sequence=n)
