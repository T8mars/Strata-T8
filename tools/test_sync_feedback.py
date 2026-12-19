"""Keep preflight diagnostics and tested Git history without workflow-write tokens."""
import hashlib
import json
import subprocess
import unittest
from unittest import mock

from tools import sync_upstream as sync
from tools import test_sync_upstream as fixtures


class StatusPreflight(unittest.TestCase):
    def test_crashed_status_rechecks_the_real_worktree_result(self):
        cmd = ['git', 'status', '--porcelain']
        dirty = subprocess.CompletedProcess(cmd, 0, ' M draft.txt\n', '')
        for code in (3221225477, -1073741819):
            with self.subTest(code=code), mock.patch.object(sync.subprocess, 'run', side_effect=[
                    subprocess.CalledProcessError(code, cmd), dirty]) as run:
                self.assertIs(sync.git('.', 'status', '--porcelain'), dirty)
                self.assertEqual(run.call_count, 2)
                self.assertIn('--no-optional-locks', run.call_args.args[0])

    def test_retry_is_bounded_and_does_not_replay_mutations_or_git_errors(self):
        for args, code, expected in [(('status', '--porcelain'), 3221225477, 2),
                                     (('status', '--porcelain'), 128, 1),
                                     (('fetch', 'origin'), 3221225477, 1),
                                     (('merge', '--abort'), 3221225477, 1)]:
            with self.subTest(args=args, code=code), mock.patch.object(sync.subprocess, 'run',
                    side_effect=subprocess.CalledProcessError(code, args)) as run:
                with self.assertRaises(subprocess.CalledProcessError):
                    sync.git('.', *args)
                self.assertEqual(run.call_count, expected)


class SyncFeedback(unittest.TestCase):
    setUp=fixtures.UpstreamSync.setUp
    tearDown=fixtures.UpstreamSync.tearDown
    git=fixtures.UpstreamSync.git
    identity=fixtures.UpstreamSync.identity
    commit=fixtures.UpstreamSync.commit

    def test_collapsed_ignored_tree_keeps_unrelated_files_and_rejects_real_collision(self):
        (self.repo/'.gitignore').write_text('cache/\n')
        self.commit(self.repo,'ignore a large cache')
        local=self.repo/'cache/old/sub/model.bin'
        local.parent.mkdir(parents=True);local.write_bytes(b'private')
        (self.up/'cache').mkdir()
        (self.up/'cache/new.py').write_text('upstream')
        self.commit(self.up,'a new file in a directory with unrelated ignored data')
        self.git(self.repo,'fetch',str(self.up),'main')
        head=self.git(self.up,'rev-parse','HEAD')
        with mock.patch.object(sync,'git',wraps=sync.git) as calls:
            self.assertEqual(sync.ignored_collisions(self.repo,head),[])
        listings=[call.args[1:] for call in calls.call_args_list if 'ls-files' in call.args]
        self.assertTrue(listings)
        self.assertTrue(all('--directory' in args for args in listings))
        (self.repo/'cache/new.py').write_text('private local file')
        self.assertIn('cache/new.py',sync.ignored_collisions(self.repo,head))
        self.assertEqual(local.read_bytes(),b'private')

    def test_collapsed_ignored_directory_cannot_be_replaced_by_incoming_file(self):
        (self.repo/'.gitignore').write_text('cache/\n')
        self.commit(self.repo,'ignore empty cache')
        (self.repo/'cache').mkdir()
        (self.up/'cache').write_text('incoming file')
        self.commit(self.up,'replace cache directory')
        self.git(self.repo,'fetch',str(self.up),'main')
        collisions=sync.ignored_collisions(self.repo,self.git(self.up,'rev-parse','HEAD'))
        self.assertIn('cache/',collisions)

    def prepare(self):
        (self.repo/'.gitignore').write_text('.portable-build/\n')
        meta=json.loads((self.repo/'meta.json').read_bytes())
        meta['upstream_repository']='fixture/upstream'
        (self.repo/'meta.json').write_text(json.dumps(meta))
        self.commit(self.repo,'ignore export and record upstream')
        return self.git(self.repo,'rev-parse','HEAD')

    def test_asset_preflight_failure_replaces_stale_conflict_report(self):
        base=self.prepare()
        directory=self.repo/'.portable-build';directory.mkdir()
        (directory/'upstream-conflict.json').write_text('{"branch":"old-branch"}')
        release={'tag_name':'v0.2.9','assets':[]}
        with mock.patch.object(sync,'ROOT',self.repo),mock.patch('sys.argv',['sync_upstream.py']),mock.patch.object(sync.subprocess,'check_output',return_value=json.dumps(release)):
            with self.assertRaisesRegex(ValueError,'missing Windows components'):sync.main()
        report=json.loads((directory/'upstream-conflict.json').read_bytes())
        self.assertEqual(report['stage'],'release_assets')
        self.assertEqual(report['base_commit'],base)
        self.assertIsNone(report['branch'])
        self.assertEqual(self.git(self.repo,'rev-parse','HEAD'),base)

    def test_release_api_timeout_is_reported_without_changing_checkout(self):
        base=self.prepare()
        with mock.patch.object(sync,'ROOT',self.repo),mock.patch('sys.argv',['sync_upstream.py']),mock.patch.object(sync.subprocess,'check_output',side_effect=subprocess.TimeoutExpired('gh',60)):
            with self.assertRaises(subprocess.TimeoutExpired):sync.main()
        report=json.loads((self.repo/'.portable-build/upstream-conflict.json').read_bytes())
        self.assertEqual(report['stage'],'release_metadata')
        self.assertEqual(self.git(self.repo,'rev-parse','HEAD'),base)

    def test_workflow_candidate_bundle_imports_exact_history_without_updating_stable(self):
        base=self.prepare()
        consumer=self.base/'consumer'
        self.git(self.base,'clone',str(self.repo),str(consumer))
        workflow=self.repo/'.github/workflows/review.yml';workflow.parent.mkdir(parents=True)
        workflow.write_text('name: reviewed workflow\n')
        self.commit(self.repo,'candidate with workflow change')
        head=self.git(self.repo,'rev-parse','HEAD')
        result=sync.export_candidate(self.repo,base)
        bundle=self.repo/'.portable-build/upstream-candidate.bundle'
        self.assertEqual(hashlib.sha256(bundle.read_bytes()).hexdigest(),result['sha256'])
        self.assertTrue(result['workflow_changes'])
        self.assertFalse(result['stable_branch_updated'])
        self.git(consumer,'fetch',str(bundle),'HEAD:refs/heads/review')
        self.assertEqual(self.git(consumer,'rev-parse','review'),head)
        self.assertEqual(self.git(consumer,'rev-parse','HEAD'),base)
        self.assertEqual(self.git(consumer,'show','review:.github/workflows/review.yml'),'name: reviewed workflow')

    def test_private_path_in_removed_history_is_not_exported(self):
        base=self.prepare()
        (self.repo/'roadmap.md').write_text('private sentinel')
        self.commit(self.repo,'private planning must never be bundled')
        (self.repo/'roadmap.md').unlink();self.commit(self.repo,'remove private planning')
        with self.assertRaisesRegex(RuntimeError,'history contains private'):sync.export_candidate(self.repo,base)
        self.assertFalse((self.repo/'.portable-build/upstream-candidate.bundle').exists())

    def test_reverted_workflow_in_candidate_history_still_requires_review(self):
        base=self.prepare()
        workflow=self.repo/'.github/workflows/review.yml';workflow.parent.mkdir(parents=True)
        workflow.write_text('name: temporary workflow\n');self.commit(self.repo,'add workflow')
        workflow.unlink();self.commit(self.repo,'remove workflow')
        self.assertFalse(self.git(self.repo,'diff','--name-only',base,'HEAD','--','.github/workflows'))
        self.assertTrue(sync.export_candidate(self.repo,base)['workflow_changes'])

    def test_dirty_candidate_or_unknown_base_is_rejected(self):
        base=self.prepare()
        with self.assertRaises(ValueError):sync.export_candidate(self.repo,'main')
        (self.repo/'app.py').write_text('uncommitted local change')
        with self.assertRaisesRegex(RuntimeError,'clean checkout'):sync.export_candidate(self.repo,base)


if __name__=='__main__':unittest.main()
