"""Guards of the read-only intel access (WP7.3/7.4).

1. Every view of ``dataminer.intel_read`` agrees with its ``intel.contracts`` model: same field names
   (except the declared OMITTED/DERIVED ones), same values after a round trip of fully populated
   contracts, optional where the contract is optional, same enum value sets and symbol rules.
2. minerservice and MinerMCP never import ``intel`` and the read modules never write.
3. The GitHub Pages export (Maintainer) cannot carry intel data.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import types
import unittest
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError

from intel import contracts as C
from _wp73 import REPO, TEST_ENV, import_safely, load_seed

ir = import_safely('dataminer.intel_read')
S = load_seed()

VIEWS: dict[type[BaseModel], type[BaseModel]] = {
    ir.ItemView: C.Item, ir.AnnotationView: C.Annotation, ir.TickerMentionView: C.TickerMention,
    ir.StoryView: C.Story, ir.ThemeView: C.Theme, ir.BasketMemberView: C.BasketMember,
    ir.LineageEventView: C.LineageEvent, ir.ThemeMetricView: C.ThemeMetric, ir.CallView: C.Call,
}
READ_MODULES = [REPO / 'DataMiner/dataminer/intel_read', REPO / 'MinerService/minerservice/api/v1/intel.py',
                REPO / 'MinerMCP/minermcp/intel_tools.py']
SERVICE_MODULES = ['dataminer.intel_read', 'minerservice.api.v1', 'minerservice.api.v1.intel',
                   'minermcp', 'minermcp.intel_tools']
WRITE_METHODS = frozenset({
    'insert_one', 'insert_many', 'update_one', 'update_many', 'replace_one', 'delete_one', 'delete_many',
    'bulk_write', 'find_one_and_update', 'find_one_and_replace', 'find_one_and_delete', 'create_index',
    'create_indexes', 'drop', 'drop_index', 'drop_indexes', 'drop_collection', 'drop_database', 'rename',
    'aggregate', 'save', 'insert', 'update', 'remove', 'command'})


def _full_contracts() -> list[BaseModel]:
    """The seed documents whose every optional field is populated."""
    docs = S.documents()
    pick = lambda name, key, value: next(d for d in docs[name] if d[key] == value)  # noqa: E731
    item = C.Item.model_validate(pick('intel_item', 'item_id', 'x:1001'))
    metric = C.ThemeMetric.model_validate(next(m for m in docs['intel_theme_metric']
                                               if m['rise_score'] == 0.72))
    call = C.Call.model_validate(next(c for c in docs['intel_call'] if c['graded_20d_at']))
    theme = C.Theme.model_validate(pick('intel_theme', 'theme_id', S.TH_AI))
    merged = C.Theme.model_validate(pick('intel_theme', 'theme_id', S.TH_OLD))
    return [item, item.ann, item.ann.tickers[0], C.Story.model_validate(pick('intel_story', 'story_id', S.ST_AI)),
            theme, merged, theme.basket[0], theme.lineage[0], metric, call]


_CONTRACT_OF = {view: contract for view, contract in VIEWS.items()}


def _shape(tp: Any) -> Any:
    """A comparable type shape: enums and literals are str, UtcDatetime/UtcTime are datetime, constrained
    aliases are their base type, views stand for the contract they mirror."""
    origin = get_origin(tp)
    if origin is Annotated:
        return _shape(get_args(tp)[0])
    if origin in (Union, types.UnionType):
        return ('union', frozenset(_shape(a) for a in get_args(tp)))
    if origin is Literal:
        return 'str' if all(isinstance(a, str) for a in get_args(tp)) else ('literal', get_args(tp))
    if origin in (list, dict, tuple):
        return (origin.__name__, *(_shape(a) for a in get_args(tp)))
    if tp is type(None):
        return 'none'
    if isinstance(tp, type) and issubclass(tp, Enum):
        return 'str'
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return ('model', _CONTRACT_OF.get(tp, tp).__name__)
    return getattr(tp, '__name__', repr(tp))


def _plain(value: Any) -> Any:
    """Comparable form: models to dicts, datetimes to naive UTC."""
    if isinstance(value, BaseModel):
        return {k: _plain(getattr(value, k)) for k in type(value).model_fields}
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _same(view_value: Any, contract_value: Any) -> bool:
    """Equal on every key the view keeps (nested views may omit contract keys)."""
    if isinstance(view_value, dict) and isinstance(contract_value, dict):
        return all(k in contract_value and _same(v, contract_value[k]) for k, v in view_value.items())
    if isinstance(view_value, list) and isinstance(contract_value, list):
        return len(view_value) == len(contract_value) and all(map(_same, view_value, contract_value))
    return view_value == contract_value


def _accepts_none(model: type[BaseModel], field: str) -> bool:
    info = model.model_fields[field]
    adapter = TypeAdapter(Annotated[info.annotation, *info.metadata] if info.metadata else info.annotation)
    try:
        adapter.validate_python(None)
        return True
    except ValidationError:
        return False


class ViewContractTest(unittest.TestCase):
    def test_views_cover_contract_fields(self):
        for view, contract in VIEWS.items():
            with self.subTest(view=view.__name__):
                fields, wanted = set(view.model_fields), set(contract.model_fields)
                self.assertFalse(view.DERIVED & wanted, 'a DERIVED field exists in the contract')
                self.assertLessEqual(view.OMITTED, wanted, 'OMITTED names a field the contract lacks')
                self.assertFalse(view.OMITTED & fields, 'a field is both kept and OMITTED')
                self.assertEqual((fields - view.DERIVED) | view.OMITTED, wanted,
                                 'contract and view disagree: add the field to the view or to OMITTED')

    def test_field_types_agree(self):
        for view, contract in VIEWS.items():
            for name, info in view.model_fields.items():
                if name in view.DERIVED:
                    continue
                with self.subTest(field=f'{view.__name__}.{name}'):
                    self.assertEqual(_shape(info.annotation), _shape(contract.model_fields[name].annotation))

    def test_views_round_trip_full_contracts(self):
        full = _full_contracts()
        self.assertEqual({type(o) for o in full}, set(VIEWS.values()))
        for obj in full:
            view = next(v for v, c in VIEWS.items() if c is type(obj))
            with self.subTest(view=view.__name__):
                stored = obj.model_dump(mode='python')          # what intel.store writes (enum values)
                stored['_id'] = 'mongo-object-id'
                parsed = view.model_validate(stored)
                for name in set(view.model_fields) - view.DERIVED:
                    self.assertTrue(_same(_plain(getattr(parsed, name)), _plain(getattr(obj, name))),
                                    f'{view.__name__}.{name} differs from the contract value')
                for name in view.model_fields:
                    if isinstance(getattr(parsed, name), datetime):
                        self.assertEqual(getattr(parsed, name).tzinfo, timezone.utc, name)

    def test_optional_contract_fields_optional_in_views(self):
        for view, contract in VIEWS.items():
            for name, info in contract.model_fields.items():
                if name not in view.model_fields:
                    continue
                vinfo = view.model_fields[name]
                with self.subTest(field=f'{view.__name__}.{name}'):
                    self.assertEqual(vinfo.is_required(), info.is_required())
                    if not info.is_required():
                        self.assertEqual(_plain(vinfo.get_default()), _plain(info.get_default()))
                    if _accepts_none(contract, name):
                        self.assertTrue(_accepts_none(view, name))

    def test_enum_values_and_ids(self):
        self.assertEqual(ir.KINDS, {e.value for e in C.ItemKind})
        self.assertEqual(ir.STAGES, {e.value for e in C.ThemeStage})
        self.assertEqual(ir.STATUSES, {e.value for e in C.ThemeStatus})
        self.assertEqual(ir.DIRECTIONS, {e.value for e in C.Direction})
        self.assertEqual(ir.PERIODS, {e.value for e in C.Period})
        for _ in range(20):
            self.assertTrue(ir.THEME_ID.fullmatch(C.new_theme_id()))
            self.assertTrue(ir.STORY_ID.fullmatch(C.new_story_id()))

    def test_symbol_normalisation_matches_contract(self):
        adapter = TypeAdapter(C.Symbol)
        for raw in [' $nvda ', 'brk.b', 'BRK-B', 'X', '$', '', 'TOOLONGSYM', '1ABC', 'a b', '$$SPY', 'ÄBC']:
            with self.subTest(raw=raw):
                try:
                    expected = adapter.validate_python(raw)
                except ValidationError:
                    expected = ValueError
                try:
                    got = ir.normalize_symbol(raw)
                except ir.InvalidQuery:
                    got = ValueError
                self.assertEqual(got, expected)


def _sources(path: Path) -> list[Path]:
    return sorted(path.glob('*.py')) if path.is_dir() else [path]


class DependencyAndWriteGuardTest(unittest.TestCase):
    def test_services_do_not_import_intel(self):
        for path in [p for module in READ_MODULES for p in _sources(module)]:
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module or ''] if isinstance(node, ast.ImportFrom) and not node.level else [])
                for name in names:
                    self.assertFalse(name == 'intel' or name.startswith('intel.'), f'{path.name} imports {name}')
        # Import every service module with ``intel`` unimportable.
        code = ('import importlib.abc, sys\n'
                'class Block(importlib.abc.MetaPathFinder):\n'
                '    def find_spec(self, name, path=None, target=None):\n'
                '        if name == "intel" or name.startswith("intel."):\n'
                '            raise ImportError("blocked: " + name)\n'
                'sys.meta_path.insert(0, Block())\n'
                f'for m in {SERVICE_MODULES!r}:\n'
                '    __import__(m)\n'
                'assert not [m for m in sys.modules if m == "intel" or m.startswith("intel.")]\n')
        packages = ['Detonator', 'DataMiner', 'MarketBreadth', 'MinerWorkers', 'BrowserScraper', 'MinerService',
                    'MinerMCP']
        env = {**os.environ, **TEST_ENV, 'PYTHONPATH': os.pathsep.join(str(REPO / p) for p in packages)}
        run = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, timeout=300,
                             cwd=str(REPO), check=False)
        self.assertEqual(run.returncode, 0, run.stderr[-3000:])

    def test_read_modules_never_write(self):
        for path in [p for module in READ_MODULES for p in _sources(module)]:
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, WRITE_METHODS, f'{path.name}:{node.lineno}')


class PagesExportTest(unittest.TestCase):
    """Maintainer pushes ``StkGuru/public/api/v1/data`` to the public repo hourly (GitHub Pages)."""
    EXPORTERS = {'_export_market_pe', '_export_market_breadth', '_export_ohlcvw', '_export_static_json'}
    DATA_DIRS = {'market_pe', 'mbs', 'ohlcvw', 'wedge_pop'}

    def test_exporters_are_pinned(self):
        source = REPO / 'Maintainer/maintainer/_ghpages_maintainer.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        methods = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name.startswith('_export')}
        self.assertEqual(methods, self.EXPORTERS, 'a new Pages exporter: check it carries no intel data, then pin it')

    def test_maintainer_never_mentions_intel(self):
        for path in sorted((REPO / 'Maintainer/maintainer').rglob('*.py')):
            self.assertNotIn('intel', path.read_text(encoding='utf-8').lower(), path.name)

    def test_public_tree_has_no_intel(self):
        data = REPO / 'StkGuru/public/api/v1/data'
        if data.is_dir():
            self.assertLessEqual({p.name for p in data.iterdir() if p.is_dir()}, self.DATA_DIRS)
        tracked = subprocess.run(['git', 'ls-files', 'StkGuru/public'], cwd=str(REPO), capture_output=True,
                                 text=True, check=True).stdout.splitlines()
        self.assertFalse([p for p in tracked if 'intel' in p.lower()])
