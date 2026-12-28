"""A real isolated Git history + signed release feed. No GitHub or model access."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from portable_vendor_sync import append_candidate, LOCK, rebase_video, _align_video_anchors
ROOT=Path(__file__).resolve().parents[1]


class VendorTest(unittest.TestCase):
    def test_standalone_sync_verifies_feed_without_pythonpath(self):
        # Isolated execution must not inherit the test runner's repo imports.
        probe = """
import runpy, sys
from pathlib import Path
entry = Path(sys.argv[1]).resolve()
runpy.run_path(str(entry))
from portable_feed_catalog import frozen
catalog = frozen()
from strata_control import signing
assert Path(signing.__file__).resolve() == entry.parents[1] / 'strata_control' / 'signing.py'
assert ('q4_lite', 'cuda', 'cuda13') in catalog
"""
        with tempfile.TemporaryDirectory() as work:
            result = subprocess.run([sys.executable, '-I', '-B', '-c', probe, ROOT/'tools/sync_upstream.py'],
                                    cwd=work, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_video_changes_survive_sync_and_conflicts_fail_closed(self):
        with tempfile.TemporaryDirectory() as work:
            p=Path(work)
            def git(*args):
                return subprocess.check_output(['git',*args],cwd=p).decode().strip()
            git('init','-q')
            git('config','core.autocrlf','false')
            git('config','user.email','fixture@invalid')
            git('config','user.name','fixture')
            name='terminal/serve/server.py'
            (p/name).parent.mkdir(parents=True)
            def tree(value):
                (p/name).write_bytes(value)
                git('add','.')
                return git('write-tree')
            a=tree(b'upstream A\n1\n2\n3\n4\nbase\n')
            b=tree(b'upstream A\n1\n2\n3\n4\nSQV1\n')
            c=tree(b'upstream B\n1\n2\n3\n4\nbase\n')
            self.assertEqual(rebase_video(p,a,b,c)[name],b'upstream B\n1\n2\n3\n4\nSQV1\n')
            conflict=tree(b'upstream B\n1\n2\n3\n4\nchanged\n')
            with self.assertRaisesRegex(ValueError,'conflict'):
                rebase_video(p,a,b,conflict)
            (p/'unreviewed').write_bytes(b'x')
            with self.assertRaisesRegex(ValueError,'Unexpected file'):
                rebase_video(p,a,tree((p/name).read_bytes()),c)

    def test_ready_and_cache_edits_keep_both_sides_and_reject_uncertain_anchors(self):
        ready = br'std::printf("READY %lld stop hold holdb\n", (long long) o.max_context);'
        sqv = (br'std::printf("READY %lld stop hold holdb%s\n", (long long) o.max_context, '
               br'o.qwen4_temporal ? " qwen4_temporal=1 sqv=1" : "");')
        engine = 'engine/src/program/generate.cpp'
        other = b'init_copy_stream();\n'
        self.assertEqual(_align_video_anchors(engine, other+ready, ready, sqv),
                         (other+sqv, sqv, sqv))
        cache = b'not (hasattr(self.vision, "all_cached") and self.vision.all_cached(images)):'
        strict = b'not self._vision_all_cached(images, strict=True):'
        server = 'terminal/serve/server.py'
        patch = b'if temporal or ' + cache
        self.assertEqual(_align_video_anchors(server, b'if '+strict, b'if '+cache, patch),
                         (b'if '+strict, b'if '+strict, b'if temporal or '+strict))
        for name, triple in [(engine,(ready*2,ready,sqv)), (engine,(ready,ready,sqv+b' '+ready)),
                             (server,(b'if '+strict*2,cache,patch)), (server,(b'if '+strict,cache,cache)),
                             ('elsewhere',(ready,ready,sqv))]:
            self.assertEqual(_align_video_anchors(name, *triple), triple)

    def test_docs_ahead_noop_fail_closed_and_legacy_preservation(self):
        for curated in (False, True):
            with self.subTest(curated=curated):
                self.check_sync(curated)

    def check_sync(self, curated):
        raw=(ROOT/'data/upstream-v0.2.26/strata-feed.json').read_bytes()
        sig=(ROOT/'data/upstream-v0.2.26/strata-feed.json.sig').read_bytes()
        with tempfile.TemporaryDirectory() as work:
            p=Path(work)
            def git(*a,data=None):
                return subprocess.check_output(['git',*a],cwd=p,input=data).decode().strip()
            git('init','-q','-b','upstream-fixture')
            for k,v in [('user.name','Fixture'),('user.email','fixture@invalid'),('core.autocrlf','false')]:git('config',k,v)
            (p/'README.md').write_bytes(b'stable\n');git('add','.');git('commit','-qm','stable')
            stable=git('rev-parse','HEAD');tree=git('rev-parse','HEAD^{tree}')
            (p/'README.md').write_bytes(b'future docs\n');git('commit','-qam','docs');new=git('rev-parse','HEAD')
            git('switch','--orphan','codex/fixture')
            git('read-tree','--prefix=vendor/strata/','-u',stable)
            old=dict(schema=1,repository='Niko1221/Strata',source_path='vendor/strata',source_commit=stable,source_tree=tree,
                     stable_tag='v0.2.26',stable_commit=stable,feed_sha256=hashlib.sha256(raw).hexdigest(),sequence=142)
            (p/LOCK).parent.mkdir();(p/LOCK).write_text(json.dumps(old),'utf8')
            (p/'deepseek-preserved.txt').write_bytes(b'legacy ABI and pins')
            (p/'vendor/sibling').write_bytes(b'independent snapshot')
            if curated:
                (p/'README-UPSTREAM.md').write_bytes(b'T8 portable docs\n')
            git('add','.');git('commit','-qm','portable');base=git('rev-parse','HEAD')
            noop=append_candidate(p,base,old,stable,stable,'v0.2.26',raw,sig,mode='release')
            self.assertFalse(noop['changed'])
            (p/'unsaved.txt').write_text('mine')
            with self.assertRaises(ValueError):append_candidate(p,base,old,new,stable,'v0.2.26',raw,sig,mode='main')
            self.assertEqual(git('rev-parse','HEAD'),base);(p/'unsaved.txt').unlink()
            with self.assertRaises(ValueError):append_candidate(p,base,old,new,stable,'v0.2.26',raw+b' ',sig,mode='main')
            self.assertEqual(git('rev-parse','HEAD'),base)
            result=append_candidate(p,base,old,new,stable,'v0.2.26',raw,sig,mode='main')
            self.assertTrue(result['changed']);self.assertEqual(git('rev-parse','HEAD:vendor/strata'),git('rev-parse',new+'^{tree}'))
            self.assertEqual((p/'deepseek-preserved.txt').read_bytes(),b'legacy ABI and pins')
            self.assertEqual((p/'vendor/sibling').read_bytes(),b'independent snapshot')
            self.assertEqual((p/'vendor/strata/README.md').read_bytes(), b'future docs\n')
            self.assertEqual((p/'README-UPSTREAM.md').read_bytes(), b'T8 portable docs\n' if curated else b'future docs\n')
            self.assertEqual(json.loads((p/LOCK).read_text())['stable_tag'],'v0.2.26')
