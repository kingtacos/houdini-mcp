"""Offline checks for the edit tool's unlock op (hda_lock) and its promise: no edit op writes an HDA
definition (artist decision 2026-10-16). No Houdini. Run: python3 scripts/check_hda_unlock.py"""
import ast
import inspect
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from houdini_session_tools import hda_lock      # noqa: E402

# Modules the edit tool's operations run (apply_edits and what its ops call).
EDIT_MODULES = ('hda_lock', 'controls', 'replacement', 'interface_state', 'network_boxes', 'edit_nodes',
                'parameter_values', 'callbacks', 'snippets')
DEFINITION_WRITES = re.compile(r'updateFromNode|definition\(\)\.(save|setParmTemplateGroup|setExtraFileOption|'
                               r'addSection|setOptions)|\bdefinition\.(save|setParmTemplateGroup|'
                               r'setExtraFileOption|addSection|setOptions)\(|installFile|copyToHDAFile')


def code_only(source):
    """source without docstrings or comments (they may name what the code must not do)."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        body = getattr(node, 'body', None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(getattr(body[0], 'value', None), ast.Constant) and isinstance(body[0].value.value, str):
            body[0] = ast.Pass()
    return ast.unparse(tree)


class Type:
    def __init__(self, hda):
        self._hda = hda

    def definition(self):
        return object() if self._hda else None


class Node:
    def __init__(self, path, hda=True, locked=True, parent=None):
        self._path, self._type, self.locked, self._parent = path, Type(hda), locked, parent
        self.unlocked = 0

    def path(self):
        return self._path

    def type(self):
        return self._type

    def parent(self):
        return self._parent

    def isLockedHDA(self):
        return self.locked

    def allowEditingOfContents(self):
        self.locked = False
        self.unlocked += 1


class UnlockChecks(unittest.TestCase):
    def test_unlocks_a_locked_instance_once(self):
        obj = Node('/obj', hda=False)
        rig = Node('/obj/boosters_ironman_01', parent=obj)
        self.assertTrue(hda_lock.unlock(rig))
        self.assertFalse(hda_lock.unlock(rig))                  # already editable: nothing to do
        self.assertEqual(rig.unlocked, 1)

    def test_refuses_a_node_that_is_not_an_hda(self):
        with self.assertRaisesRegex(ValueError, 'not an HDA instance'):
            hda_lock.unlock(Node('/obj/geo1', hda=False, parent=Node('/obj', hda=False)))

    def test_nested_hda_needs_its_locked_parent_unlocked_first(self):
        obj = Node('/obj', hda=False)
        outer = Node('/obj/rig', parent=obj)
        inner = Node('/obj/rig/inner', parent=outer)
        with self.assertRaisesRegex(ValueError, 'inside the locked HDA /obj/rig'):
            hda_lock.unlock(inner)
        hda_lock.unlock(outer)
        self.assertTrue(hda_lock.unlock(inner))


class NoDefinitionWrites(unittest.TestCase):
    def test_edit_code_never_writes_a_definition(self):
        from houdini_session_tools import operations
        tree = ast.parse(inspect.getsource(operations))
        apply_edits = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'apply_edits')
        sources = {'operations.apply_edits': ast.unparse(apply_edits)}
        for name in EDIT_MODULES:
            path = ROOT / 'houdini_session_tools' / (name + '.py')
            if path.exists():
                sources[name] = code_only(path.read_text())
        found = {name: DEFINITION_WRITES.findall(src) for name, src in sources.items() if DEFINITION_WRITES.search(src)}
        self.assertEqual(found, {})

    def test_add_controls_writes_the_instance_not_the_definition(self):
        from houdini_session_tools import operations
        src = inspect.getsource(operations.Operations.add_controls)
        self.assertNotRegex(src, r'definition\(\)')


if __name__ == '__main__':
    unittest.main(verbosity=1)
