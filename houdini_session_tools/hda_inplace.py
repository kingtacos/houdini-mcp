"""Guarded in-place HDA edits for execute_python scripts (artist rule 2026-11-09: interface and fix changes
go straight into the node's current version, backed up, without asking).

A helper, not an MCP tool: scripts keep writing ordinary hou code for the change itself, and this module
does the routine around it every time, so a check can't be forgotten:

    from houdini_session_tools.hda_inplace import inplace_edit, set_folder
    with inplace_edit('/obj/rig', expect_type='studio::rig::1.0', expect_library=LIB,
                      allow_published=True) as h:
        group = h.definition_group()
        ...change group...
        h.write_definition(group)          # queued; also h.write_node(group), h.save_contents()
    result = h.report

What it guarantees:
- type and library are checked on entry and again right before the write (the node's type can change
  between calls: 2026-10-14). A /publish/ library needs allow_published=True, so saving into a published
  version is always an explicit choice.
- nothing is written inside the with block: writes are queued and run on a clean exit, definition last.
  An exception in the block writes nothing.
- the library is backed up to .runtime/revert/ before the first write. If a write fails, the backup is
  copied back and the library reloaded ("rollback" is the file, not undo: a library write is not undone).
- after the write nothing raises (F96): post-checks are collected in report['warnings'].
- report: backup, interface changes (controls added/removed, defaults changed), node values changed,
  extraFileOptions restored, lock state before/after (relocked when the write unlocked it and
  relock=True).
- dry_run=True runs the block and reports what the queued writes would change, writing nothing.

Also: snapshot_values/diff_values, find_references, set_folder (Simple/Collapsible, open by default via the
group_default tag; FolderParmTemplate.setDefaultValue is not saved for collapsible folders).
"""
import os
import re
import shutil
import time
from pathlib import Path

from .hda_save import REVERT, interface_changes


def _hou():
    import hou
    return hou


# ---------------------------------------------------------------- values

def snapshot_values(node):
    """{parm name: stored value or (expression, language)}; folders skipped. Cheap: nothing cooks."""
    hou = _hou()
    out = {}
    for parm in node.parms():
        template = parm.parmTemplate()
        if template.type() in (hou.parmTemplateType.Folder, hou.parmTemplateType.FolderSet):
            continue
        try:
            out[parm.name()] = ('expr', parm.expression(), str(parm.expressionLanguage()))
            continue
        except hou.OperationFailed:
            pass
        if parm.keyframes():
            out[parm.name()] = ('keys', len(parm.keyframes()))
        elif template.type() == hou.parmTemplateType.String:
            out[parm.name()] = parm.unexpandedString()
        else:
            value = parm.eval()
            if hasattr(value, 'keys') and hasattr(value, 'values') and hasattr(value, 'basis'):
                # hou.Ramp compares by identity; compare its contents.
                value = ('ramp', tuple(value.keys()), tuple(map(str, value.values())),
                         tuple(str(b) for b in value.basis()))
            out[parm.name()] = value
    return out


def diff_values(before, after):
    """[{parm, before, after}] for parms whose stored value changed, appeared or disappeared."""
    rows = []
    for name in sorted(set(before) | set(after)):
        if before.get(name, '<missing>') != after.get(name, '<missing>'):
            rows.append({'parm': name, 'before': before.get(name, '<missing>'),
                         'after': after.get(name, '<missing>')})
    return rows


# ---------------------------------------------------------------- references

def find_references(root, pattern, limit=200):
    """Nodes under root whose name matches pattern (regex, case-insensitive), and every expression or
    string parameter under root that mentions one of those names. For renames and deletions."""
    hou = _hou()
    root = hou.node(root) if isinstance(root, str) else root
    matcher = re.compile(pattern, re.I)
    nodes = [n for n in root.allSubChildren() if matcher.search(n.name())]
    names = sorted({n.name() for n in nodes}, key=len, reverse=True)
    refs = []
    if names:
        mention = re.compile('|'.join(re.escape(n) for n in names))
        for node in [root] + list(root.allSubChildren()):
            for parm in node.parms():
                texts = []
                try:
                    texts.append(('expression', parm.expression()))
                except hou.OperationFailed:
                    pass
                if parm.parmTemplate().type() == hou.parmTemplateType.String:
                    try:
                        texts.append(('string', parm.unexpandedString()))
                    except hou.OperationFailed:
                        pass
                for kind, text in texts:
                    found = sorted(set(mention.findall(text or '')))
                    if found:
                        refs.append({'node': node.path(), 'parm': parm.name(), 'kind': kind, 'names': found})
                        if len(refs) >= limit:
                            return {'nodes': [n.path() for n in nodes], 'references': refs, 'truncated': True}
    return {'nodes': [n.path() for n in nodes], 'references': refs, 'truncated': False}


# ---------------------------------------------------------------- folders

def set_folder(group, name, folder_type=None, open=None, label=None):
    """Change a folder in a ParmTemplateGroup in place. folder_type: 'simple'|'collapsible'|'tabs';
    open: True/False for a collapsible folder's default state (the group_default tag, which is what
    Houdini saves). Returns the group."""
    hou = _hou()
    folder = group.find(name)
    if folder is None or folder.type() != hou.parmTemplateType.Folder:
        raise ValueError('set_folder: no folder %r in this interface' % name)
    kinds = {'simple': hou.folderType.Simple, 'collapsible': hou.folderType.Collapsible,
             'tabs': hou.folderType.Tabs}
    if folder_type is not None:
        if folder_type not in kinds:
            raise ValueError('set_folder: folder_type is one of %s' % ', '.join(kinds))
        folder.setFolderType(kinds[folder_type])
    if label is not None:
        folder.setLabel(label)
    tags = dict(folder.tags())
    if folder.folderType() == hou.folderType.Collapsible:
        tags['group_type'] = 'collapsible'
        if open is not None:
            if open:
                tags['group_default'] = '1'
            else:
                tags.pop('group_default', None)
    else:
        tags.pop('group_default', None)
        if folder_type == 'simple':
            tags['group_type'] = 'simple'
    folder.setTags(tags)
    group.replace(name, folder)
    return group


def open_folders(node, names):
    """Open collapsible folders on one node (Houdini keeps open/closed per node, in its folder parm)."""
    done = {}
    for name in names:
        parm = node.parm(name)
        if parm is not None:
            parm.set(1)
            done[name] = parm.eval()
    return done


# ---------------------------------------------------------------- guarded edit

class InplaceEdit:
    def __init__(self, path, expect_type, expect_library, allow_published=False, dry_run=False, relock=True):
        self.path, self.expect_type, self.expect_library = path, expect_type, expect_library
        self.allow_published, self.dry_run, self.relock = allow_published, dry_run, relock
        self._queue = []
        self.report = {'path': path, 'dry_run': dry_run, 'written': False, 'warnings': []}

    # -- checks
    def _check(self):
        hou = _hou()
        node = hou.node(self.path)
        if node is None:
            raise ValueError('inplace_edit: no node at %s' % self.path)
        definition = node.type().definition()
        if definition is None:
            raise ValueError('inplace_edit: %s is not an HDA instance' % self.path)
        if node.type().name() != self.expect_type:
            raise ValueError('inplace_edit: %s is %s, not %s; nothing written'
                             % (self.path, node.type().name(), self.expect_type))
        library = definition.libraryFilePath()
        if os.path.realpath(library) != os.path.realpath(self.expect_library):
            raise ValueError('inplace_edit: %s uses %s, not %s; nothing written'
                             % (self.path, library, self.expect_library))
        if '/publish/' in os.path.realpath(library) + '/' and not self.allow_published:
            raise ValueError('inplace_edit: %s is a published library; pass allow_published=True for an '
                             'authorized in-place save' % library)
        if not os.access(library, os.W_OK):
            raise ValueError('inplace_edit: %s is not writable' % library)
        return node, definition, library

    def __enter__(self):
        self.node, self.definition, self.library = self._check()
        self._values = snapshot_values(self.node)
        self._group = self.definition.parmTemplateGroup()
        self._options = dict(self.definition.extraFileOptions())
        self._nodes = sorted(x.path()[len(self.node.path()):] for x in self.node.allSubChildren())
        self.report.update(type=self.expect_type, library=self.library, locked_before=self.node.isLockedHDA())
        return self

    # -- what scripts use
    def definition_group(self):
        return self.definition.parmTemplateGroup()

    def node_group(self):
        return self.node.parmTemplateGroup()

    def write_node(self, group):
        """Queue the node's own interface (its spares/layout) to be set."""
        self._queue.append(('node', group))

    def write_definition(self, group):
        """Queue the definition's interface to be written (last, after node and contents)."""
        self._queue.append(('definition', group))

    def save_contents(self, relock=True):
        """Queue updateFromNode: the unlocked instance's contents become the definition's. With relock (default)
        the node is matched to the saved definition afterwards and its node list compared with the one before:
        report['nodes_lost'] / ['nodes_gained'] (a contents save once dropped a whole material network)."""
        self._queue.append(('contents', None))
        self._relock_contents = relock

    # -- the write
    def __exit__(self, kind, error, trace):
        if kind is not None:
            self.report['error'] = '%s: %s' % (kind.__name__, error)
            return False  # nothing was written; re-raise
        order = {'node': 0, 'contents': 1, 'definition': 2}
        queue = sorted(self._queue, key=lambda item: order[item[0]])
        self.report['queued'] = [step for step, _ in queue]
        new_group = next((g for step, g in reversed(queue) if step == 'definition'), None)
        if new_group is not None:
            self.report['interface'] = interface_changes(self._group, new_group)
        if self.dry_run or not queue:
            return False
        self._check()   # again, right before writing
        REVERT.mkdir(parents=True, exist_ok=True)
        backup = REVERT / ('%s-%s.hda' % (Path(self.library).stem, time.strftime('%Y%m%d-%H%M%S')))
        shutil.copy2(self.library, backup)
        self.report['backup'] = str(backup)
        try:
            for step, group in queue:
                if step == 'node':
                    self.node.setParmTemplateGroup(group)
                elif step == 'contents':
                    if self.node.isLockedHDA():
                        raise RuntimeError('save_contents: the node is locked; unlock it first')
                    self.definition.updateFromNode(self.node)
                    if new_group is None and self.definition.parmTemplateGroup().asDialogScript() \
                            != self._group.asDialogScript():
                        # updateFromNode must not change the interface or defaults on its own.
                        self.definition.setParmTemplateGroup(self._group)
                        self.report['warnings'].append('contents save changed the interface; restored')
                else:
                    self.definition.setParmTemplateGroup(group)
            self.report['written'] = True
        except Exception as failure:      # put the file back; the library is not covered by undo
            self.report['error'] = '%s: %s' % (type(failure).__name__, failure)
            try:
                shutil.copy2(backup, self.library)
                _hou().hda.reloadFile(self.library)
                self.report['restored_from_backup'] = True
            except Exception as restore_error:
                self.report['restored_from_backup'] = False
                self.report['warnings'].append('restore failed: %s' % restore_error)
            raise
        # From here on nothing raises (F96).
        self._after()
        return False

    def _after(self):
        report = self.report
        try:
            after = dict(self.definition.extraFileOptions())
            restored = []
            for name, value in self._options.items():
                if after.get(name) != value:
                    self.definition.setExtraFileOption(name, value)
                    restored.append(name)
            report['extra_file_options_restored'] = restored
        except Exception as error:
            report['warnings'].append('extraFileOptions check failed: %s' % error)
        try:
            report['values_changed'] = diff_values(self._values, snapshot_values(self.node))
        except Exception as error:
            report['warnings'].append('value check failed: %s' % error)
        if 'contents' in report.get('queued', []) and getattr(self, '_relock_contents', False):
            try:
                self.node.matchCurrentDefinition()
                after = sorted(x.path()[len(self.node.path()):] for x in self.node.allSubChildren())
                report['nodes_lost'] = sorted(set(self._nodes) - set(after))[:50]
                report['nodes_gained'] = sorted(set(after) - set(self._nodes))[:50]
                if report['nodes_lost']:
                    report['warnings'].append('the saved definition is missing %d node(s) the instance had; '
                                              'restore from %s' % (len(set(self._nodes) - set(after)),
                                                                   report.get('backup')))
            except Exception as error:
                report['warnings'].append('node comparison failed: %s' % error)
        try:
            locked = self.node.isLockedHDA()
            if report['locked_before'] and not locked and self.relock:
                self.node.matchCurrentDefinition()
                report['relocked'] = self.node.isLockedHDA()
            report['locked_after'] = self.node.isLockedHDA()
        except Exception as error:
            report['warnings'].append('lock check failed: %s' % error)


def inplace_edit(path, expect_type, expect_library, allow_published=False, dry_run=False, relock=True):
    """See the module docstring."""
    return InplaceEdit(path, expect_type, expect_library, allow_published, dry_run, relock)
