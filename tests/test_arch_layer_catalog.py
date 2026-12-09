import tempfile
import unittest
from pathlib import Path

from agent_coop.arch_layer_catalog import (
    ARCHITECTURE_LAYERS,
    all_architecture_design_refs,
    audit_architecture_catalog_and_imports,
    classify_module_name,
)


class ArchitectureCatalogTests(unittest.TestCase):
    def test_real_repository(self):
        root = Path(__file__).resolve().parent.parent
        result = audit_architecture_catalog_and_imports(root)
        self.assertTrue(result['aligned'], result)
        self.assertEqual(result['unmapped_modules'], [])
        self.assertEqual(result['dependency_violations'], [])
        self.assertGreaterEqual(result['total_modules'], 196)
        self.assertEqual(sum(layer['module_count'] for layer in result['layers']),
                         result['total_modules'])

    def test_unmapped_module(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / 'agent_coop'
            package.mkdir()
            (package / 'mystery_orphan.py').write_text('', encoding='utf-8')
            result = audit_architecture_catalog_and_imports(directory)
        self.assertFalse(result['aligned'])
        self.assertIn('agent_coop/mystery_orphan.py', result['unmapped_modules'])

    def test_core_imports_outer_interface(self):
        imports = ('from . import cli\n', 'from agent_coop.web import serve\n',
                   'import agent_coop.sample\n')
        for statement, target in zip(imports, ('cli', 'web', 'sample')):
            with self.subTest(statement=statement), tempfile.TemporaryDirectory() as directory:
                package = Path(directory) / 'agent_coop'
                package.mkdir()
                (package / 'store.py').write_text(statement, encoding='utf-8')
                result = audit_architecture_catalog_and_imports(directory)
                self.assertFalse(result['aligned'])
                self.assertIn({
                    'importer': 'agent_coop/store.py',
                    'imported': f'agent_coop/{target}.py',
                    'code': 'core_imports_outer_interface',
                }, result['dependency_violations'])

    def test_empty_package(self):
        with tempfile.TemporaryDirectory() as directory:
            result = audit_architecture_catalog_and_imports(directory)
            self.assertEqual(result, {
                'aligned': False, 'total_modules': 0, 'unmapped_modules': [],
                'dependency_violations': [{'code': 'missing_package_dir'}],
                'layers': [],
            })
            (Path(directory) / 'agent_coop').mkdir()
            self.assertEqual(audit_architecture_catalog_and_imports(directory), result)

    def test_classification_and_references(self):
        self.assertEqual(classify_module_name('family_alpha_adapter'),
                         ARCHITECTURE_LAYERS[0]['layer_id'])
        self.assertEqual(classify_module_name('resource_pool'),
                         ARCHITECTURE_LAYERS[4]['layer_id'])
        self.assertEqual(classify_module_name('verification'),
                         ARCHITECTURE_LAYERS[5]['layer_id'])
        self.assertIsNone(classify_module_name('unrecognized'))
        refs = {ref for layer in ARCHITECTURE_LAYERS for ref in layer['design_refs']}
        self.assertEqual(all_architecture_design_refs(), tuple(sorted(refs)))

    def test_outer_imports_and_external_imports_are_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            package = Path(directory) / 'agent_coop'
            package.mkdir()
            (package / 'cli.py').write_text('from . import web\n', encoding='utf-8')
            (package / 'store.py').write_text('import web\n', encoding='utf-8')
            result = audit_architecture_catalog_and_imports(directory)
        self.assertTrue(result['aligned'], result)
        self.assertEqual(result['dependency_violations'], [])


if __name__ == '__main__':
    unittest.main()
