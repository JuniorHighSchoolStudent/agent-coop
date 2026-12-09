"""Contract tests for the doc truth auditor."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from agent_coop.collaboration_doc_governance import DocGovernanceError
from agent_coop.doc_truth_auditor import (
    audit_cli_doc_coverage,
    audit_code_doc_bindings,
    audit_links_anchors_and_assets,
    compute_code_binding_digest,
    extract_markdown_headings,
    extract_roadmap_items_from_markdown,
    slugify_gfm_heading,
)

HEADER = '| roadmap_item_id | work_ref | coverage | depends_on | requirement |\n'
SEPARATOR = '| --- | --- | --- | --- | --- |\n'


def _table(rows):
    body = ''.join(f'| {rid} | {work} | {coverage} | {deps} | {req} |\n'
                   for rid, work, coverage, deps, req in rows)
    return HEADER + SEPARATOR + body


class SlugTests(unittest.TestCase):
    def test_inline_code_and_punctuation(self):
        self.assertEqual(slugify_gfm_heading('  `Flow` Gate: v1.0 (draft)! '),
                         'flow-gate-v10-draft')

    def test_cjk_headings(self):
        self.assertEqual(slugify_gfm_heading('架构 对齐（已完成）'), '架构-对齐已完成')

    def test_duplicate_suffixes_and_fences(self):
        md = '# Intro\n## Intro\n### Intro\n```\n# Hidden\n```\n## 中文 标题\n'
        self.assertEqual(extract_markdown_headings(md),
                         {'intro', 'intro-1', 'intro-2', '中文-标题'})

    def test_tilde_fence_skipped(self):
        self.assertEqual(extract_markdown_headings('~~~\n# Hidden\n~~~\n# Shown\n'), {'shown'})


class RoadmapTests(unittest.TestCase):
    def test_valid_dag(self):
        md = _table([('R-1', 'work-1', 'full_item', '-', '建立基线'),
                     ('R-2', 'work-2', 'bounded_component', '`R-1`', ' 扩展切片 ')])
        rows = extract_roadmap_items_from_markdown(md)
        self.assertEqual([row['roadmap_item_id'] for row in rows], ['R-1', 'R-2'])
        self.assertEqual(rows[0]['depends_on'], [])
        self.assertEqual(rows[1]['depends_on'], ['R-1'])
        self.assertEqual(rows[1]['requirement'], '扩展切片')

    def test_multiple_depends(self):
        md = _table([('R-1', 'w-1', 'full_item', '-', 'a'),
                     ('R-2', 'w-2', 'full_item', '-', 'b'),
                     ('R-3', 'w-3', 'full_item', '`R-1`, `R-2`', 'c')])
        self.assertEqual(extract_roadmap_items_from_markdown(md)[2]['depends_on'], ['R-1', 'R-2'])

    def test_missing_table(self):
        with self.assertRaises(DocGovernanceError) as ctx:
            extract_roadmap_items_from_markdown('# nothing here\n')
        self.assertEqual(ctx.exception.code, 'missing_roadmap_slice_table')

    def test_table_inside_fence_ignored(self):
        with self.assertRaises(DocGovernanceError):
            extract_roadmap_items_from_markdown('```\n' + _table([]) + '```\n')

    def test_cycle_rejected(self):
        md = _table([('R-1', 'w-1', 'full_item', 'R-2', 'a'),
                     ('R-2', 'w-2', 'full_item', 'R-1', 'b')])
        with self.assertRaises(DocGovernanceError) as ctx:
            extract_roadmap_items_from_markdown(md)
        self.assertEqual(ctx.exception.code, 'cyclic_roadmap_dependency')

    def test_unknown_dependency_rejected(self):
        md = _table([('R-1', 'w-1', 'full_item', 'R-9', 'a')])
        with self.assertRaises(DocGovernanceError) as ctx:
            extract_roadmap_items_from_markdown(md)
        self.assertEqual(ctx.exception.code, 'unknown_roadmap_dependency')


class _TempRoot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def write_bytes(self, rel, data):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class LinkAuditTests(_TempRoot):
    def test_all_valid(self):
        self.write('index.md', '# Home\n## 章节\n\n[ok](#home) [ok2](guide.md#setup)\n'
                                '![img](pic.svg)\n```\n[bad](missing.md)\n```\n')
        self.write('guide.md', '# Guide\n## Setup\n')
        self.write('pic.svg', '<svg xmlns="http://www.w3.org/2000/svg"></svg>')
        self.write('page.html', '<a href="guide.md#setup">g</a><img src="pic.svg">\n')
        report = audit_links_anchors_and_assets(self.root)
        self.assertTrue(report['ok'], report['failures'])
        self.assertEqual(report['markdown_links_checked'], 3)
        self.assertEqual(report['anchors_checked'], 3)
        self.assertEqual(report['svgs_parsed'], 1)
        self.assertEqual(report['failures'], [])

    def test_broken_anchors_files_and_svg(self):
        self.write('index.md', '# Home\n[bad](#nope) [bad2](guide.md#absent) ![m](missing.png)\n')
        self.write('guide.md', '# Guide\n')
        self.write('page.html', '<a href="#ghost">x</a><img src="nope.png">'
                                '<a href="guide.md#absent">y</a>\n')
        self.write('broken.svg', '<svg><oops></svg>')
        report = audit_links_anchors_and_assets(self.root, design_refs=('guide.md#absent', 'nope.md'))
        joined = ' '.join(report['failures'])
        self.assertFalse(report['ok'])
        self.assertIn('missing_link_anchor', joined)
        self.assertIn('missing_link_target', joined)
        self.assertIn('missing_html_id', joined)
        self.assertIn('missing_html_target', joined)
        self.assertIn('invalid_svg', joined)
        self.assertIn('missing_design_ref_anchor', joined)
        self.assertIn('missing_design_ref:', joined)
        self.assertEqual(report['design_refs_checked'], 2)

    def test_hidden_paths_ignored(self):
        self.write('.hidden/secret.md', '[bad](missing.md)\n')
        self.write('ok.md', '# Ok\n')
        report = audit_links_anchors_and_assets(self.root)
        self.assertTrue(report['ok'], report['failures'])
        self.assertEqual(report['markdown_links_checked'], 0)

    def test_design_ref_valid(self):
        self.write('design/api.md', '## 接口 契约\n')
        self.write('index.md', '# Index\n')
        report = audit_links_anchors_and_assets(
            self.root, design_refs=('design/api.md#接口-契约',))
        self.assertTrue(report['ok'], report['failures'])
        self.assertEqual(report['design_refs_checked'], 1)


class CliCoverageTests(_TempRoot):
    def test_documentation_coverage(self):
        self.write('README.md', 'Run `alpha` or agent_coop beta.\n')
        report = audit_cli_doc_coverage(self.root, ['alpha', 'beta', 'gamma'])
        self.assertFalse(report['ok'])
        self.assertEqual(report['documented'], ['alpha', 'beta'])
        self.assertEqual(report['undocumented'], ['gamma'])

    def test_missing_doc(self):
        with self.assertRaises(DocGovernanceError) as ctx:
            audit_cli_doc_coverage(self.root, ['alpha'])
        self.assertEqual(ctx.exception.code, 'missing_navigation_doc')

    def test_custom_doc_path(self):
        self.write('docs/cli.md', '`alpha`\n`beta`\n')
        report = audit_cli_doc_coverage(self.root, ['alpha', 'beta'], doc_rel_path='docs/cli.md')
        self.assertTrue(report['ok'], report['undocumented'])


class BindingDigestTests(_TempRoot):
    def test_digest_stable_and_order_independent(self):
        self.write('src/a.py', 'A = 1\n')
        self.write('src/b.py', 'B = 2\n')
        first = compute_code_binding_digest(self.root, ['src/a.py', 'src/b.py'])
        second = compute_code_binding_digest(self.root, ['src/b.py', 'src/a.py', 'src/a.py'])
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_digest_changes_with_content(self):
        self.write('src/a.py', 'A = 1\n')
        first = compute_code_binding_digest(self.root, ['src/a.py'])
        self.write('src/a.py', 'A = 2\n')
        self.assertNotEqual(first, compute_code_binding_digest(self.root, ['src/a.py']))

    def test_invalid_inputs(self):
        with self.assertRaises(DocGovernanceError) as ctx:
            compute_code_binding_digest(self.root, 'src/a.py')
        self.assertEqual(ctx.exception.code, 'invalid_bound_code_paths')
        with self.assertRaises(DocGovernanceError) as ctx:
            compute_code_binding_digest(self.root, [])
        self.assertEqual(ctx.exception.code, 'invalid_bound_code_paths')

    def test_missing_or_escaping_path(self):
        with self.assertRaises(DocGovernanceError) as ctx:
            compute_code_binding_digest(self.root, ['src/none.py'])
        self.assertEqual(ctx.exception.code, 'missing_bound_code_path')
        with self.assertRaises(DocGovernanceError):
            compute_code_binding_digest(self.root, ['../escape.py'])
        with self.assertRaises(DocGovernanceError):
            compute_code_binding_digest(self.root, ['/absolute.py'])


class CodeBindingAuditTests(_TempRoot):
    def _manifest(self, doc_rel='docs/design.md', code_rel='src/mod.py', headings=('契约',)):
        doc_path = self.write(doc_rel, '# 设计\n## 契约\n')
        self.write(code_rel, 'VALUE = 1\n')
        return {'schema': 'governed-doc-code-bindings/1', 'documents': [{
            'doc_slot': 'design',
            'path': doc_rel,
            'owner_role': 'architect',
            'doc_sha256': hashlib.sha256(doc_path.read_bytes()).hexdigest(),
            'required_headings': list(headings),
            'bound_code_paths': [code_rel],
            'bound_code_digest': compute_code_binding_digest(self.root, [code_rel]),
        }]}

    def test_aligned_manifest(self):
        report = audit_code_doc_bindings(self.root, self._manifest())
        self.assertTrue(report['aligned'], report['violations'])
        self.assertEqual(report['checked_documents'], 1)
        self.assertEqual(report['violations'], [])

    def test_stale_doc_for_code_change(self):
        manifest = self._manifest()
        self.write('src/mod.py', 'VALUE = 2\n')
        report = audit_code_doc_bindings(self.root, manifest)
        self.assertFalse(report['aligned'])
        self.assertIn('stale_doc_for_code_change', [v['code'] for v in report['violations']])

    def test_doc_sha_drift_and_missing_heading(self):
        manifest = self._manifest(headings=('不存在的标题',))
        self.write('docs/design.md', '# 设计\n## 别的\n')
        codes = [v['code'] for v in audit_code_doc_bindings(self.root, manifest)['violations']]
        self.assertIn('doc_sha_drift', codes)
        self.assertIn('missing_required_heading', codes)

    def test_missing_governed_doc(self):
        manifest = self._manifest()
        (self.root / 'docs/design.md').unlink()
        report = audit_code_doc_bindings(self.root, manifest)
        self.assertFalse(report['aligned'])
        self.assertEqual(report['violations'][0]['code'], 'missing_governed_doc')

    def test_invalid_manifest(self):
        for bad in ({}, {'schema': 'other/1', 'documents': []},
                    {'schema': 'governed-doc-code-bindings/1', 'documents': []}):
            with self.assertRaises(DocGovernanceError) as ctx:
                audit_code_doc_bindings(self.root, bad)
            self.assertEqual(ctx.exception.code, 'invalid_bindings_manifest')


if __name__ == '__main__':
    unittest.main()
