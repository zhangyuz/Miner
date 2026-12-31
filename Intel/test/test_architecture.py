from __future__ import annotations

import ast
import io
import re
import tokenize
import unittest
from graphlib import TopologicalSorter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {'.'.join(path.relative_to(ROOT).with_suffix('').parts).removesuffix('.__init__'): path
         for path in (ROOT / 'intel').rglob('*.py') if path.name != '_version.py'}
LAYERS = (
    ('contracts', 'config', 'feeds', 'fetch', 'market_time', 'redact'),
    ('originals', 'timetable'),
    ('store',),
    ('mail', 'sources', 'llm'),
    ('backup', 'health', 'ingest', 'process'),
    ('scoring',),
    ('themes', 'evaluate'),
    ('deliver',),
    ('tasks',),
    ('runtime', 'rebuild_vectors'),
)
MAX_MODULE_LINES = 500
MAX_FUNCTION_LINES = 45
MAX_COMMENT_SHARE = 0.01
LOCAL_TIME = re.compile(r'datetime\.(now\(\s*\)|utcnow\(|today\()|date\.today\(')


def imports_of(tree: ast.Module) -> set[str]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            out |= {name if (name := f'{node.module}.{alias.name}') in FILES else node.module for alias in node.names}
    return out & set(FILES)


def comment_lines(source: str, tree: ast.Module) -> int:
    docstrings = [node.body[0] for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and ast.get_docstring(node)]
    comments = [token for token in tokenize.generate_tokens(io.StringIO(source).readline)
                if token.type == tokenize.COMMENT and 'pylint:' not in token.string]
    return len(comments) + sum(node.end_lineno - node.lineno + 1 for node in docstrings)


class ArchitectureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = {name: path.read_text(encoding='utf-8') for name, path in FILES.items()}
        cls.trees = {name: ast.parse(source) for name, source in cls.sources.items()}
        cls.imports = {name: imports_of(tree) for name, tree in cls.trees.items()}

    def test_a_package_imports_only_from_the_layers_below(self):
        layer = {package: level for level, packages in enumerate(LAYERS) for package in packages}
        for name in FILES:
            package = name.split('.')[1] if '.' in name else None
            if package is None:
                continue
            for used in self.imports[name]:
                other = used.split('.')[1]
                self.assertTrue(other == package or layer[other] < layer[package], f'{name} imports {used}')

    def test_no_import_is_relative(self):
        relative = [name for name, tree in self.trees.items() for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.level]
        self.assertEqual(relative, [])

    def test_modules_do_not_import_each_other_in_a_circle(self):
        TopologicalSorter(self.imports).prepare()

    def test_modules_and_functions_stay_small(self):
        large = [name for name, source in self.sources.items() if source.count('\n') > MAX_MODULE_LINES]
        long = [f'{name}.{node.name}' for name, tree in self.trees.items() for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.end_lineno - node.lineno >= MAX_FUNCTION_LINES]
        self.assertEqual((large, long), ([], []))

    def test_the_code_explains_itself(self):
        comments = sum(comment_lines(source, self.trees[name]) for name, source in self.sources.items())
        self.assertLessEqual(comments, MAX_COMMENT_SHARE * self.lines(FILES.values()))

    def test_the_tests_are_not_longer_than_the_code(self):
        self.assertLessEqual(self.lines((ROOT / 'test').rglob('*.py')), self.lines(FILES.values()))

    def test_no_module_asks_for_the_local_time(self):
        self.assertEqual([name for name, source in self.sources.items() if LOCAL_TIME.search(source)], [])

    @staticmethod
    def lines(paths) -> int:
        return sum(path.read_text(encoding='utf-8').count('\n') for path in paths)


if __name__ == '__main__':
    unittest.main()
