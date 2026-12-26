"""save_local_hda: save a localized HDA copy's definition from its instance, and only a localized copy.

For revision runs (Rigs AGENTS.md 2d0f586, artist 2026-10-27): asset-level rig changes (controls, elements,
interface, defaults) happen only in a copy made by localize_hda; the studio HDA is never saved over or
published by a run. This op writes the copy's definition: the interface (the node's parm template group) and
the contents (updateFromNode).

Guards, all before anything is written (a library write is not undone by a scene rollback, F92):
- the node's definition library is one localize_hda recorded (.runtime/localized_hdas.json), in the temp_hda
  namespace, never under a /publish/ folder, existing and writable. On 2026-10-14 a definition edit wrote
  into a published library after the node's type had changed between calls; the library is read at the
  moment of saving and checked again just before the write.
- the library is backed up to .runtime/revert/ first; extraFileOptions are kept (restored after the write).
It reports the controls added, removed and with changed defaults, and the nodes inside. It never runs the
post-publish fixer and never captures the node's current values as defaults.
"""
import os
import shutil
import time
from pathlib import Path

REVERT = Path(__file__).resolve().parents[1] / '.runtime' / 'revert'


def _templates(group):
    out = {}

    def walk(entries):
        for template in entries:
            kind = str(template.type()).split('.')[-1]
            if kind in ('Folder', 'FolderSet'):
                walk(template.parmTemplates())
                continue
            if kind in ('Separator', 'Label'):
                continue
            default = template.defaultValue() if hasattr(template, 'defaultValue') else None
            out[template.name()] = {'label': template.label(), 'type': kind,
                                    'default': list(default) if isinstance(default, tuple) else default}
    walk(group.entries())
    return out


def interface_changes(old_group, new_group):
    old, new = _templates(old_group), _templates(new_group)
    return {'added': sorted(set(new) - set(old)), 'removed': sorted(set(old) - set(new)),
            'defaults': [{'parm': name, 'before': old[name]['default'], 'after': new[name]['default']}
                         for name in sorted(set(old) & set(new)) if old[name]['default'] != new[name]['default']]}


def check_library(definition, records, temp_namespace='temp_hda'):
    """The library this save may write, or ValueError saying why not."""
    library = definition.libraryFilePath()
    real = os.path.realpath(library)
    if '/publish/' in real + '/':
        raise ValueError('save_local_hda: %s is a published library; runs never save over it.' % library)
    if definition.nodeType().nameComponents()[1] != temp_namespace:
        raise ValueError('save_local_hda: %s is not a localized type (namespace %s); run localize_hda first.'
                         % (definition.nodeType().name(), temp_namespace))
    if real not in records:
        raise ValueError('save_local_hda: %s is not a copy localize_hda made; run localize_hda on the node first.'
                         % library)
    if not os.path.isfile(real) or not os.access(real, os.W_OK):
        raise ValueError('save_local_hda: %s is missing or not writable.' % library)
    return real


def save(hou, path, records, temp_namespace='temp_hda'):
    node = hou.node(path)
    if node is None:
        raise ValueError('No node at %s.' % path)
    definition = node.type().definition()
    if definition is None:
        raise ValueError('%s is not an HDA instance.' % path)
    library = check_library(definition, records, temp_namespace)
    old_group, new_group = definition.parmTemplateGroup(), node.parmTemplateGroup()
    changes = interface_changes(old_group, new_group)
    inside = sorted(child.name() for child in node.children())
    options = dict(definition.extraFileOptions())
    REVERT.mkdir(parents=True, exist_ok=True)
    backup = REVERT / ('%s-%s.hda' % (Path(library).stem, time.strftime('%Y%m%d-%H%M%S')))
    shutil.copy2(library, backup)
    # Checked again at the last moment: the node's type must still be this copy's.
    current = node.type().definition()
    if current is None or os.path.realpath(current.libraryFilePath()) != library:
        raise RuntimeError('save_local_hda: the node changed library before the write; nothing was written.')
    definition.setParmTemplateGroup(new_group)
    definition.updateFromNode(node)
    after = definition.extraFileOptions()
    restored = []
    for name, value in options.items():
        if after.get(name) != value:
            definition.setExtraFileOption(name, value)
            restored.append(name)
    return {'path': node.path(), 'type': node.type().name(), 'library': library, 'backup': str(backup),
            'interface': changes, 'nodes_inside': inside, 'extra_file_options_restored': restored}
