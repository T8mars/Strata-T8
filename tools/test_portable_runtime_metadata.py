"""Old updaters leave empty dist-info directories after a dependency upgrade."""
import importlib.metadata
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import portable


class RuntimeMetadata(unittest.TestCase):
    def test_empty_old_metadata_does_not_shadow_the_new_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            # sys.path defines precedence; directory enumeration order does not.
            (site/'old/pillow-12.3.0.dist-info/licenses').mkdir(parents=True)
            current = site/'pillow-13.0.0.dist-info'
            current.mkdir()
            (current/'METADATA').write_text('Name: pillow\nVersion: 13.0.0\n', encoding='utf-8')
            with mock.patch.object(sys, 'path', [str(site/'old'), str(site), *sys.path]):
                old = importlib.metadata.distribution('pillow').metadata
                self.assertFalse(old and old.get('Version'))
                self.assertEqual(portable.runtime_dependency_version('pillow'), '13.0.0')

    def test_wrong_name_or_missing_name_cannot_supply_the_version(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            previous = site/'old/pillow-12.3.0.dist-info'
            previous.mkdir(parents=True)
            current = site/'pillow-13.0.0.dist-info'
            current.mkdir()
            (current/'METADATA').write_text('Name: Pillow\nVersion: 13.0.0\n', encoding='utf-8')
            with mock.patch.object(sys, 'path', [str(site/'old'), str(site), *sys.path]):
                for header in ('Name: something-else\n', ''):
                    with self.subTest(header=header):
                        (previous/'METADATA').write_text(header+'Version: 12.3.0\n', encoding='utf-8')
                        self.assertEqual(portable.runtime_dependency_version('pillow'), '13.0.0')

    def test_absent_distribution_and_none_metadata_report_the_dependency(self):
        for records in ([], [mock.Mock(metadata=None)]):
            with self.subTest(records=records), mock.patch.object(importlib.metadata, 'distributions', return_value=records):
                with self.assertRaisesRegex(RuntimeError, 't8-missing-dependency'):
                    portable.runtime_dependency_version('t8-missing-dependency')

    def test_valid_old_metadata_is_still_reported_for_the_pin_check(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            for version in ('12.3.0', '13.0.0'):
                parent = site/'old' if version == '12.3.0' else site
                info = parent/f'pillow-{version}.dist-info'
                info.mkdir(parents=True)
                (info/'METADATA').write_text(f'Name: pillow\nVersion: {version}\n', encoding='utf-8')
            with mock.patch.object(sys, 'path', [str(site/'old'), str(site), *sys.path]):
                self.assertEqual(portable.runtime_dependency_version('pillow'), '12.3.0')

    def test_missing_metadata_reports_the_dependency_instead_of_a_none_type_error(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'t8_missing_dependency-1.0.dist-info').mkdir()
            with mock.patch.object(sys, 'path', [directory, *sys.path]):
                with self.assertRaisesRegex(RuntimeError, 't8-missing-dependency'):
                    portable.runtime_dependency_version('t8-missing-dependency')
