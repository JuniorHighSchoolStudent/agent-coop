"""Audit documentation links, headings, coverage, and code bindings."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path
from urllib.parse import unquote

from .collaboration_doc_governance import DocGovernanceError, validate_roadmap_items

_FENCE_RE = re.compile(r'^\s{0,3}(```|~~~)')
_HEADING_RE = re.compile(r'^\s{0,3}#{1,6}\s+(.+?)\s*#*$')
_LINK_RE = re.compile(r'!?\[[^\]]*\]\(([^)]+)\)')
_SCHEME_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.-]*:')
_HREF_RE = re.compile(r'href="([^"]+)"')
_SRC_RE = re.compile(r'src="([^"]+)"')
_ROADMAP_COLUMNS = ('roadmap_item_id', 'work_ref', 'coverage', 'depends_on', 'requirement')
_EMPTY_DEPENDS = frozenset({'', '-', '—', 'none', 'None'})
_BINDING_TEXT_FIELDS = ('doc_slot', 'path', 'owner_role', 'doc_sha256', 'bound_code_digest')


def slugify_gfm_heading(heading_text):
    raw = re.sub(r'`([^`]*)`', r'\1', heading_text).strip().lower()
    raw = re.sub(r'[^\w\u4e00-\u9fff\- ]+', '', raw, flags=re.UNICODE)
    return re.sub(r'\s+', '-', raw).strip('-')


def extract_markdown_headings(md_text):
    slugs, seen, in_fence = set(), {}, False
    for line in md_text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        match = None if in_fence else _HEADING_RE.match(line)
        if match is None:
            continue
        base = slugify_gfm_heading(match.group(1))
        count = seen.get(base, 0)
        seen[base] = count + 1
        slugs.add(base if count == 0 else f'{base}-{count}')
    return slugs


def _strip_fences(md_text):
    kept, in_fence = [], False
    for line in md_text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append(line)
    return '\n'.join(kept)


def _clean_cell(value):
    return value.strip().strip('`').strip()


def _norm_header(value):
    return value.strip().strip('`').replace(' ', '')


def _split_row(line):
    text = line.strip()
    if text.startswith('|'):
        text = text[1:]
    if text.endswith('|'):
        text = text[:-1]
    return [cell.strip() for cell in text.split('|')]


def _parse_depends(cell):
    clean = _clean_cell(cell)
    if clean in _EMPTY_DEPENDS:
        return []
    return [dep.strip().strip('`') for dep in clean.split(',') if dep.strip().strip('`')]


def _table_blocks(md_text):
    blocks, current, in_fence = [], [], False
    for line in md_text.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            current = []
            continue
        stripped = line.strip()
        if not in_fence and stripped.startswith('|') and '|' in stripped[1:]:
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _roadmap_rows(md_text):
    for block in _table_blocks(md_text):
        header = [_norm_header(cell) for cell in _split_row(block[0])]
        if not set(_ROADMAP_COLUMNS) <= set(header) or len(block) < 2:
            continue
        idx = {name: header.index(name) for name in _ROADMAP_COLUMNS}
        rows = []
        for line in block[2:]:
            cells = _split_row(line)
            if len(cells) <= max(idx.values()):
                continue
            rows.append({
                'roadmap_item_id': _clean_cell(cells[idx['roadmap_item_id']]),
                'work_ref': _clean_cell(cells[idx['work_ref']]),
                'coverage': _clean_cell(cells[idx['coverage']]),
                'depends_on': _parse_depends(cells[idx['depends_on']]),
                'requirement': cells[idx['requirement']].strip(),
            })
        return rows
    return None


def extract_roadmap_items_from_markdown(md_text):
    rows = _roadmap_rows(md_text)
    if rows is None:
        raise DocGovernanceError('missing_roadmap_slice_table')
    return validate_roadmap_items(rows)


def compute_code_binding_digest(root, bound_code_paths):
    valid = (isinstance(bound_code_paths, Sequence) and not isinstance(bound_code_paths, (str, bytes))
             and bool(bound_code_paths))
    if not valid or any(not isinstance(rel, str) or not rel.strip() for rel in bound_code_paths):
        raise DocGovernanceError('invalid_bound_code_paths')
    root = Path(root)
    entries = []
    for rel in sorted(set(bound_code_paths)):
        path = Path(rel)
        if path.is_absolute() or '..' in path.parts or not (root / rel).is_file():
            raise DocGovernanceError('missing_bound_code_path', str(rel))
        entries.append([rel, hashlib.sha256((root / rel).read_bytes()).hexdigest()])
    encoded = json.dumps(entries, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _iter_files(root, suffix):
    for path in sorted(root.rglob(f'*{suffix}')):
        if not path.is_file():
            continue
        if any(part.startswith('.') for part in path.relative_to(root).parts):
            continue
        yield path


def _anchor_ok(target, frag, cache):
    key, needle = target.resolve(), frag.lower()
    if target.suffix == '.md' and target.is_file():
        if key not in cache:
            cache[key] = extract_markdown_headings(target.read_text(encoding='utf-8', errors='replace'))
        return needle in cache[key]
    if target.suffix == '.html' and target.is_file():
        lowered = target.read_text(encoding='utf-8', errors='replace').lower()
        return f'id="{needle}"' in lowered or f"id='{needle}'" in lowered
    return False


def _md_refs(md_path, text, cache):
    links = anchors = 0
    failures = []
    for match in _LINK_RE.finditer(_strip_fences(text)):
        raw = match.group(1).strip()
        if _SCHEME_RE.match(raw):
            continue
        links += 1
        path_part, _, frag = raw.strip('<>').partition('#')
        path_part, frag = unquote(path_part), unquote(frag)
        target = md_path if not path_part else (md_path.parent / path_part).resolve(strict=False)
        if not target.exists():
            failures.append(f'missing_link_target:{md_path.name}->{raw}')
            continue
        if frag:
            anchors += 1
            if not _anchor_ok(target, frag, cache):
                failures.append(f'missing_link_anchor:{md_path.name}->{raw}')
    return links, anchors, failures


def _html_refs(html_path, text, cache):
    checked = anchors = 0
    failures = []
    for regex in (_HREF_RE, _SRC_RE):
        for match in regex.finditer(text):
            ref = match.group(1).strip()
            if _SCHEME_RE.match(ref) or ref.startswith('//'):
                continue
            checked += 1
            path_part, _, frag = ref.partition('#')
            path_part, frag = unquote(path_part), unquote(frag)
            if not path_part:
                if frag:
                    anchors += 1
                    lowered = text.lower()
                    if f'id="{frag.lower()}"' not in lowered and f"id='{frag.lower()}'" not in lowered:
                        failures.append(f'missing_html_id:{html_path.name}->{ref}')
                continue
            target = (html_path.parent / path_part).resolve(strict=False)
            if not target.exists():
                failures.append(f'missing_html_target:{html_path.name}->{ref}')
                continue
            if frag:
                anchors += 1
                if not _anchor_ok(target, frag, cache):
                    failures.append(f'missing_html_anchor:{html_path.name}->{ref}')
    return checked, anchors, failures


def _design_ref_failures(root, ref, cache):
    path_part, _, frag = str(ref).strip().partition('#')
    path_part, frag = unquote(path_part), unquote(frag)
    target = (root / path_part).resolve(strict=False)
    if not target.is_file():
        return [f'missing_design_ref:{ref}']
    if frag and not _anchor_ok(target, frag, cache):
        return [f'missing_design_ref_anchor:{ref}']
    return []


def audit_links_anchors_and_assets(root, *, design_refs=()):
    root = Path(root).resolve()
    cache, failures = {}, []
    md_cnt = anc_cnt = html_cnt = svg_cnt = 0
    for md_path in _iter_files(root, '.md'):
        checked, anchors, bad = _md_refs(md_path, md_path.read_text(encoding='utf-8', errors='replace'), cache)
        md_cnt, anc_cnt, failures = md_cnt + checked, anc_cnt + anchors, failures + bad
    for html_path in _iter_files(root, '.html'):
        checked, anchors, bad = _html_refs(html_path, html_path.read_text(encoding='utf-8', errors='replace'), cache)
        html_cnt, anc_cnt, failures = html_cnt + checked, anc_cnt + anchors, failures + bad
    for svg_path in _iter_files(root, '.svg'):
        svg_cnt += 1
        try:
            ET.parse(svg_path)
        except ET.ParseError as exc:
            failures.append(f'invalid_svg:{svg_path.name}:{exc}')
    for ref in design_refs:
        failures.extend(_design_ref_failures(root, ref, cache))
    return {'ok': not failures, 'markdown_links_checked': md_cnt, 'anchors_checked': anc_cnt,
            'html_refs_checked': html_cnt, 'svgs_parsed': svg_cnt,
            'design_refs_checked': len(design_refs), 'failures': failures}


def audit_cli_doc_coverage(root, cli_subcommands, *, doc_rel_path='README.md'):
    doc_path = Path(root) / doc_rel_path
    if not doc_path.is_file():
        raise DocGovernanceError('missing_navigation_doc', doc_rel_path)
    text = doc_path.read_text(encoding='utf-8', errors='replace')
    documented, undocumented = [], []
    for cmd in cli_subcommands:
        if f'`{cmd}`' in text or f'agent_coop {cmd}' in text:
            documented.append(cmd)
        else:
            undocumented.append(cmd)
    return {'ok': not undocumented, 'documented': documented, 'undocumented': undocumented}


def _validate_binding(doc):
    if not isinstance(doc, Mapping):
        raise DocGovernanceError('invalid_bindings_manifest')
    if any(not isinstance(doc.get(key), str) or not doc[key].strip() for key in _BINDING_TEXT_FIELDS):
        raise DocGovernanceError('invalid_bindings_manifest')
    for key in ('required_headings', 'bound_code_paths'):
        value = doc.get(key)
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or any(
                not isinstance(item, str) for item in value):
            raise DocGovernanceError('invalid_bindings_manifest')
    return doc


def _binding_violations(root, doc):
    slot = doc['doc_slot']
    doc_path = root / doc['path']
    if not doc_path.is_file():
        return [{'doc_slot': slot, 'code': 'missing_governed_doc'}]
    violations = []
    data = doc_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != doc['doc_sha256']:
        violations.append({'doc_slot': slot, 'code': 'doc_sha_drift'})
    if doc_path.suffix == '.md':
        slugs = extract_markdown_headings(data.decode('utf-8', 'replace'))
        if any(slugify_gfm_heading(heading) not in slugs for heading in doc['required_headings']):
            violations.append({'doc_slot': slot, 'code': 'missing_required_heading'})
    try:
        digest = compute_code_binding_digest(root, doc['bound_code_paths'])
    except DocGovernanceError:
        digest = None
    if digest != doc['bound_code_digest']:
        violations.append({'doc_slot': slot, 'code': 'stale_doc_for_code_change'})
    return violations


def audit_code_doc_bindings(root, bindings_manifest):
    if not isinstance(bindings_manifest, Mapping):
        raise DocGovernanceError('invalid_bindings_manifest')
    if bindings_manifest.get('schema') != 'governed-doc-code-bindings/1':
        raise DocGovernanceError('invalid_bindings_manifest')
    docs = bindings_manifest.get('documents')
    if not isinstance(docs, Sequence) or isinstance(docs, (str, bytes)) or not docs:
        raise DocGovernanceError('invalid_bindings_manifest')
    root = Path(root)
    violations = []
    for raw in docs:
        violations.extend(_binding_violations(root, _validate_binding(raw)))
    return {'aligned': not violations, 'checked_documents': len(docs), 'violations': violations}
