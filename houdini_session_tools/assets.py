"""Native HDA packages. Definitions and optional instance settings stay separate.

Export/load do not contact the network, save scenes or implicitly rewrite formats.
The explicit Mac compatibility helper is separate from normal package handling.
"""
import hashlib
import json
import re
import subprocess
import tempfile
import uuid
from pathlib import Path, PurePosixPath


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False).encode('utf-8')


def definition_state(definition):
    """Content identity excludes library location and modification time."""
    return {
        'category': definition.nodeTypeCategory().name(),
        'type_name': definition.nodeTypeName(),
        'description': definition.description(), 'version': definition.version(),
        'icon': definition.icon(), 'comment': definition.comment(),
        'extra_info': definition.extraInfo(), 'user_info': definition.userInfo(),
        'min_inputs': definition.minNumInputs(), 'max_inputs': definition.maxNumInputs(),
        'max_outputs': definition.maxNumOutputs(),
        'sections': {name: sha(section.binaryContents())
                     for name, section in sorted(definition.sections().items())},
    }


def definition_revision(definition):
    return sha(encoded(definition_state(definition)))


def inspect_definition(ops, path, sections=None):
    definition = ops.node(path).type().definition()
    if definition is None:
        node = ops.node(path)
        if node.type().name() != 'subnet' or sections:
            raise ValueError('Expected an HDA instance or a native subnet without sections')
        return {'kind':'subnet', 'path':path, 'revision':authoring_revision(ops, node),
                'descendants':len(node.allSubChildren(recurse_in_locked_nodes=False))}
    result = definition_state(definition)
    result.update(revision=definition_revision(definition), library=definition.libraryFilePath(),
                  matches_definition=ops.node(path).matchesCurrentDefinition())
    if sections:
        if len(sections) > 12:
            raise ValueError('Request at most 12 text sections')
        result['text'] = {}
        for name in sections:
            if name not in definition.sections():
                raise ValueError('Missing asset section: ' + name)
            contents = definition.sections()[name].binaryContents()
            if len(contents) > 64000:
                raise ValueError('Section too large for text inspection: ' + name)
            result['text'][name] = contents.decode('utf-8')
    return result


def instance_settings(node):
    """Authored keys/raw values, never today's evaluated animation values."""
    settings = {}
    for parm in node.parms():
        keys = parm.keyframes()
        if keys:
            settings[parm.name()] = {'keys': [key.asCode(save_keys_in_frames=True) for key in keys]}
        else:
            # Data/dictionary parameters have no useful rawValue.
            kind = parm.parmTemplate().type().name()
            settings[parm.name()] = ({'data': parm.eval()} if kind == 'Data'
                                     else {'raw': parm.rawValue()})
    def normalize(value):
        if isinstance(value, str):
            return re.sub(re.escape(node.path()) + r'(?=$|[/\s\"\'])', lambda match:'$RIG', value)
        if isinstance(value, dict):
            return {key:normalize(item) for key,item in value.items()}
        if isinstance(value, (list, tuple)):
            return [normalize(item) for item in value]
        return value
    return normalize(settings)


def native_suffix(hou):
    category = str(hou.licenseCategory()).lower()
    return '.hdanc' if 'apprentice' in category else '.hdalc' if 'indie' in category else '.hda'


def author_subnet(ops, path, type_name, output_file, expected_revision, description=None):
    """Author a new definition on a disposable native copy, retaining the subnet.

    Native asCode is used only to populate the initial definition. Subsequent
    distribution and edits use native HDA libraries, not Python reconstruction.
    """
    source = ops.node(path)
    if source.type().name() != 'subnet' or authoring_revision(ops, source) != expected_revision:
        raise ValueError('Expected an unchanged native subnet')
    if not type_name or hou_type_exists(ops.hou, source.type().category(), type_name):
        raise ValueError('Use a new namespaced asset type/version')
    file = Path(output_file)
    if not file.is_absolute() or file.exists() or file.suffix != native_suffix(ops.hou):
        raise ValueError('Supply a new absolute native asset filename for this session')
    if source.networkBoxes() or source.stickyNotes():
        raise ValueError('Root-level boxes/notes need explicit migration; nested presentation is retained')
    if source.inputConnections():
        raise ValueError('Initial authoring currently supports subnets without external input wires')
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary, definition = None, None
    try:
        temporary = source.parent().createNode('subnet', '__asset_author_' + uuid.uuid4().hex[:8], run_init_scripts=False)
        if hasattr(temporary, 'setDisplayFlag'):
            temporary.setDisplayFlag(False)
        temporary = temporary.createDigitalAsset(name=type_name, hda_file_name=str(file),
            description=description or source.name(), ignore_external_references=True, create_backup=False)
        temporary.allowEditingOfContents()
        definition = temporary.type().definition()
        definition.setParmTemplateGroup(source.parmTemplateGroup())
        temporary.setParmTemplateGroup(source.parmTemplateGroup())
        for child in source.children():
            code = child.asCode(recurse=True, save_keys_in_frames=True,
                                save_box_membership=True, function_name='populate_asset')
            namespace = {'hou': ops.hou}
            exec(compile(code, '<native-asset-author>', 'exec'), namespace)
            namespace['populate_asset'](temporary)
        # Native asCode can unlock nested assets while populating their contents.
        # Restore the source's definition-matching state, without discarding edits
        # from source instances that were already unlocked.
        for child in source.allSubChildren(recurse_in_locked_nodes=False):
            if child.type().definition() is not None and child.matchesCurrentDefinition():
                copied = temporary.node(child.path()[len(source.path()) + 1:])
                if copied is not None and not copied.matchesCurrentDefinition():
                    copied.matchCurrentDefinition()
        # Retarget internal absolute references to relative paths per owner.
        # External object/camera/cache paths remain explicit instance dependencies.
        for child in (temporary,) + tuple(temporary.allSubChildren(recurse_in_locked_nodes=False)):
            for parm in child.parms():
                raw = parm.rawValue()
                if not parm.keyframes() and isinstance(raw, str) and source.path() in raw:
                    pattern = re.escape(source.path()) + r'(?=$|[/\s\"\'])'
                    parm.set(re.sub(pattern, lambda match:child.relativePathTo(temporary), raw), follow_parm_reference=False)
        from .rig_delta import restore_parameters
        restore_parameters(ops.hou, temporary, instance_settings(source), temporary.path())
        for key, value in source.userDataDict().items():
            temporary.setUserData(key, value)
        definition.updateFromNode(temporary)
        options = definition.options()
        options.setSaveSpareParms(True)
        definition.save(str(file), template_node=temporary, options=options, create_backup=False)
        result = {'file': str(file), 'type_name': type_name,
                  'revision': definition_revision(definition),
                  'authored_descendants': len(temporary.allSubChildren(recurse_in_locked_nodes=False)),
                  'source_descendants': len(source.allSubChildren(recurse_in_locked_nodes=False)),
                  'source_unchanged': authoring_revision(ops, source) == expected_revision}
        if not result['source_unchanged']:
            raise ValueError('Source changed during authoring')
        return result
    except Exception:
        file.unlink(missing_ok=True)
        raise
    finally:
        if temporary is not None:
            temporary.destroy()
        if file.exists() or definition is not None:
            if str(file) in ops.hou.hda.loadedFiles():
                ops.hou.hda.uninstallFile(str(file))


def hou_type_exists(hou, category, type_name):
    return hou.nodeType(category, type_name) is not None


def authoring_revision(ops, node):
    from .rig import snapshot
    return sha(encoded({'network':snapshot(ops, node.path())['nodes'],
                        'definitions':[definition_revision(d) for d in custom_dependencies(ops.hou, node).values()]}))


def custom_dependencies(hou, node):
    """Bundle referenced definitions outside the installed Houdini distribution."""
    hfs = Path(hou.getenv('HFS')).resolve()
    definitions = {}
    for child in (node,) + tuple(node.allSubChildren()):
        definition = child.type().definition()
        if definition is None:
            continue
        library = definition.libraryFilePath()
        if library != 'Embedded' and Path(library).resolve().is_relative_to(hfs):
            continue
        key = (definition.nodeTypeCategory().name(), definition.nodeTypeName())
        old = definitions.get(key)
        if old and definition_revision(old) != definition_revision(definition):
            raise ValueError('Conflicting dependency definitions: ' + key[1])
        definitions[key] = definition
    return definitions


def export_package(ops, path, output_directory, expected_revision,
                   include_instance=True, include_instance_edits=False, expanded_source=True):
    """Stage native libraries without changing the source definition or node."""
    node = ops.node(path)
    definition = node.type().definition()
    if definition is None:
        raise ValueError('Author the subnet as an HDA first; export expects an HDA instance')
    if definition_revision(definition) != expected_revision:
        raise ValueError('Asset definition changed; inspect it again')
    if not node.matchesCurrentDefinition() and not include_instance_edits:
        raise ValueError('Unlocked instance has edits; explicitly include them or save its definition first')
    destination = Path(output_directory)
    if not destination.is_absolute() or destination.exists():
        raise ValueError('Output must be a new absolute directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    suffix = native_suffix(ops.hou)
    dependencies = custom_dependencies(ops.hou, node)
    key = (definition.nodeTypeCategory().name(), definition.nodeTypeName())
    dependencies.pop(key, None)
    for child in node.allSubChildren():
        d = child.type().definition()
        if d and (d.nodeTypeCategory().name(), d.nodeTypeName()) in dependencies and not child.matchesCurrentDefinition():
            raise ValueError('Save nested custom asset edits before packaging: ' + child.path())
    with tempfile.TemporaryDirectory(prefix='.asset-stage-', dir=str(destination.parent)) as temporary:
        folder = Path(temporary)
        libraries = folder / 'libraries'
        libraries.mkdir()
        records = []
        for index, dependency in enumerate(dependencies.values()):
            file = libraries / ('dependency-' + str(index) + suffix)
            dependency.copyToHDAFile(str(file))
            copied = ops.hou.hda.definitionsInFile(str(file))[0]
            records.append({'path': file.relative_to(folder).as_posix(),
                            'definition': definition_state(copied)})
        file = libraries / ('asset' + suffix)
        definition.copyToHDAFile(str(file))
        copied = ops.hou.hda.definitionsInFile(str(file))[0]
        if include_instance_edits:
            # Save into the staged copy; never update the installed source library.
            options = copied.options()
            options.setSaveSpareParms(True)
            copied.save(str(file), template_node=node, options=options, create_backup=False)
            copied = ops.hou.hda.definitionsInFile(str(file))[0]
        records.append({'path': file.relative_to(folder).as_posix(),
                        'definition': definition_state(copied)})
        if include_instance:
            (folder / 'instance.json').write_bytes(encoded(instance_settings(node)))
        review = []
        for record in records:
            d = ops.hou.hda.definitionsInFile(str(folder / record['path']))[0]
            text = {}
            for name, section in d.sections().items():
                if name in ('Contents', 'Contents.gz'):
                    continue
                try:
                    text[name] = section.binaryContents().decode('utf-8')
                except UnicodeDecodeError:
                    text[name] = {'sha256': sha(section.binaryContents()), 'binary': True}
            review.append({'definition':record['definition'], 'sections':text})
        (folder / 'source').mkdir(exist_ok=True)
        (folder / 'source' / 'definition_sections.json').write_bytes(encoded(review))
        if expanded_source:
            hotl = Path(ops.hou.getenv('HFS')) / 'bin' / ('hotl.exe' if __import__('os').name == 'nt' else 'hotl')
            for record in records:
                target = folder / 'source' / Path(record['path']).stem
                target.parent.mkdir(exist_ok=True)
                result = subprocess.run([str(hotl), '-X', str(target), str(folder / record['path'])],
                                        capture_output=True, timeout=60)
                if result.returncode:
                    # NC contents may not support hotl's deep expansion. Retain
                    # native archive sections and provide readable HOM source too.
                    import shutil
                    shutil.rmtree(target, ignore_errors=True)
                    shallow = subprocess.run([str(hotl), '-x', str(target), str(folder / record['path'])],
                                             capture_output=True, timeout=60)
                    if shallow.returncode:
                        raise RuntimeError('Native asset expansion failed: ' +
                                           shallow.stderr.decode(errors='replace')[-2000:])
                    record['source_mode'] = 'sections'
                    record['source_warning'] = result.stderr.decode(errors='replace')[-1000:]
                else:
                    record['source_mode'] = 'expanded_nodes'
            # Review source is never executed by the loader. Native libraries are
            # the authoritative definition, including scripts/handles/extra sections.
            (folder / 'source' / 'instance_network.py').write_text(
                node.asCode(brief=True, recurse=True, save_keys_in_frames=True, save_box_membership=True), encoding='utf-8')
        files = {file.relative_to(folder).as_posix(): sha(file.read_bytes())
                 for file in folder.rglob('*') if file.is_file() and file.relative_to(folder).parts[0] != 'source'}
        source_files = {file.relative_to(folder).as_posix(): sha(file.read_bytes())
                        for file in (folder / 'source').rglob('*') if file.is_file()}
        manifest = {'schema': 1, 'kind': 'houdini-asset-package',
                    'exported_with': ops.hou.applicationVersionString(),
                    'base_version': node.userData('houdini_effects_library_version'),
                    'base_revision': expected_revision, 'root': records[-1]['definition'],
                    'libraries': records, 'instance': 'instance.json' if include_instance else None,
                    'files': files, 'source_files': source_files,
                    'external_files': 'Not bundled: caches, textures, referenced objects and plugins'}
        (folder / 'asset.json').write_bytes(encoded(manifest))
        # Rename only after native export/expansion and manifest generation succeeded.
        if destination.exists():
            raise ValueError('Output appeared during export; nothing overwritten')
        folder.rename(destination)
    return {'directory': str(destination), 'revision': sha(encoded(manifest['root'])),
            'manifest_sha256': sha((destination / 'asset.json').read_bytes()),
            'libraries': len(records), 'files': len(files), 'published': False}


def validate_package(directory, expected_sha256):
    folder = Path(directory)
    if not folder.is_absolute() or not folder.is_dir() or folder.is_symlink():
        raise ValueError('Supply an absolute package directory')
    raw = (folder / 'asset.json').read_bytes()
    if sha(raw) != expected_sha256:
        raise ValueError('Asset manifest checksum mismatch')
    manifest = json.loads(raw)
    if manifest.get('schema') != 1 or manifest.get('kind') != 'houdini-asset-package':
        raise ValueError('Unsupported asset package')
    file_map = dict(manifest.get('source_files', {}), **manifest['files'])
    if not 1 <= len(manifest['libraries']) <= 128 or len(file_map) > 20000:
        raise ValueError('Asset package exceeds file/library limits')
    if manifest['root'] != manifest['libraries'][-1]['definition']:
        raise ValueError('Root definition must match the last library')
    for relative, checksum in file_map.items():
        path = PurePosixPath(relative)
        if path.is_absolute() or not path.parts or any(p in ('.', '..') for p in path.parts) or '\\' in relative:
            raise ValueError('Invalid package path')
        file = folder / relative
        if not file.resolve().is_relative_to(folder.resolve()) or file.is_symlink():
            raise ValueError('Package files must stay inside their directory')
        if sha(file.read_bytes()) != checksum:
            raise ValueError('Asset file checksum mismatch: ' + relative)
    for library in manifest['libraries']:
        if library['path'] not in manifest['files'] or Path(library['path']).suffix not in ('.hda', '.hdanc', '.hdalc'):
            raise ValueError('Unverified asset library')
    if manifest['instance'] is not None and manifest['instance'] not in manifest['files']:
        raise ValueError('Unverified instance settings')
    return folder, manifest


def convert_package(ops, directory, expected_sha256, output_directory):
    """Explicit local compatibility experiment; preserves the original package.

    Only the tested H21 NC packet layout is supported. The studio never needs
    this converter or any installed dependency; it receives native HDA files.
    """
    if getattr(ops, 'is_studio', False):
        raise PermissionError('Compatibility conversion runs on the Mac only')
    import shutil
    from .asset_format import convert
    source, manifest = validate_package(directory, expected_sha256)
    destination = Path(output_directory)
    if not destination.is_absolute() or destination.exists():
        raise ValueError('Output must be a new absolute package directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    hotl = Path(ops.hou.getenv('HFS')) / 'bin' / 'hotl'
    with tempfile.TemporaryDirectory(prefix='.asset-convert-', dir=str(destination.parent)) as temporary:
        staged = Path(temporary) / 'package'
        shutil.copytree(source, staged)
        for record in manifest['libraries']:
            original = staged / record['path']
            if original.suffix == '.hdalc':
                raise ValueError('Indie libraries are not supported by this compatibility experiment')
            if original.suffix == '.hdanc':
                candidate = original.with_suffix('.hda')
                convert(original, candidate, hotl)
                original.unlink()
                record['path'] = candidate.relative_to(staged).as_posix()
            else:
                candidate = original
            definitions = ops.hou.hda.definitionsInFile(str(candidate))
            if len(definitions) != 1:
                raise ValueError('Expected one definition per library')
            state = definition_state(definitions[0])
            old = dict(record['definition'])
            # Only the node archive is intentionally rewritten. Require all other
            # definition sections and public metadata to survive byte-for-byte.
            old['sections'] = {k:v for k,v in old['sections'].items() if k not in ('Contents', 'Contents.gz')}
            comparable = dict(state)
            comparable['sections'] = {k:v for k,v in comparable['sections'].items() if k not in ('Contents', 'Contents.gz')}
            if comparable != old:
                raise ValueError('Compatibility conversion changed definition metadata')
            record['definition'] = state
            if (staged / 'source').exists():
                expanded = staged / 'source' / candidate.stem
                shutil.rmtree(expanded, ignore_errors=True)
                result = subprocess.run([str(hotl), '-X', str(expanded), str(candidate)],
                                        capture_output=True, timeout=60)
                if result.returncode:
                    raise RuntimeError('Converted library failed native expansion: ' + result.stderr.decode(errors='replace')[-1000:])
                record['source_mode'] = 'expanded_nodes'
                record.pop('source_warning', None)
        manifest['root'] = manifest['libraries'][-1]['definition']
        manifest['compatibility_conversion'] = 'experimental-h21-nc-packet-layout'
        manifest['files'] = {file.relative_to(staged).as_posix():sha(file.read_bytes())
                             for file in staged.rglob('*') if file.is_file() and file != staged / 'asset.json'
                             and file.relative_to(staged).parts[0] != 'source'}
        manifest['source_files'] = {file.relative_to(staged).as_posix():sha(file.read_bytes())
                                    for file in (staged / 'source').rglob('*') if file.is_file()}
        (staged / 'asset.json').write_bytes(encoded(manifest))
        if destination.exists():
            raise ValueError('Output appeared during conversion')
        staged.rename(destination)
    return {'directory':str(destination), 'manifest_sha256':sha((destination / 'asset.json').read_bytes()),
            'revision':sha(encoded(manifest['root'])), 'published':False}


def load_package(ops, directory, expected_sha256, parent_path=None, node_name=None,
                 restore_instance=False, replace_definitions=False):
    # Defer viewport demand while creating/restoring a large native definition.
    # Restore the artist's update mode, selection/frame/navigation on all paths.
    from .artist_context import preserve_artist_context
    with preserve_artist_context(ops.hou):
        ops.hou.setUpdateMode(ops.hou.updateMode.Manual)
        return _load_package(ops, directory, expected_sha256, parent_path, node_name,
                             restore_instance, replace_definitions)


def _load_package(ops, directory, expected_sha256, parent_path=None, node_name=None,
                  restore_instance=False, replace_definitions=False):
    """Validate before installation. Conflicting installed versions require opt-in."""
    folder, manifest = validate_package(directory, expected_sha256)
    hou = ops.hou
    parent = ops.node(parent_path) if parent_path else None
    category = hou.nodeTypeCategories().get(manifest['root']['category'])
    if category is None or (parent and parent.childTypeCategory() != category):
        raise ValueError('Asset category does not match its destination network')
    if restore_instance and not manifest['instance']:
        raise ValueError('This package has no instance settings')
    # Verify actual definitions before executing installation events.
    conflicts, preferences = [], {}
    for record in manifest['libraries']:
        definitions = hou.hda.definitionsInFile(str(folder / record['path']))
        if len(definitions) != 1 or definition_state(definitions[0]) != record['definition']:
            raise ValueError('Library definition differs from its manifest')
        d = definitions[0]
        existing = hou.nodeType(d.nodeTypeCategory(), d.nodeTypeName())
        old = existing.definition() if existing else None
        if existing:
            for other in existing.allInstalledDefinitions():
                preferences[other] = other.isPreferred()
        if old and definition_revision(old) != definition_revision(d):
            conflicts.append(d.nodeTypeName())
    if conflicts and not replace_definitions:
        raise ValueError('Conflicting installed definitions; use a new version or explicitly replace: ' + ', '.join(conflicts))
    installed, created = [], None
    already_installed = set(hou.hda.loadedFiles())
    children_before = set(parent.children()) if parent else set()
    try:
        for record in manifest['libraries']:
            file = str(folder / record['path'])
            if file not in already_installed:
                hou.hda.installFile(file)
                installed.append(file)
            for d in hou.hda.definitionsInFile(file):
                d.setIsPreferred(True)
        if parent:
            created = parent.createNode(manifest['root']['type_name'], node_name,
                                        exact_type_name=True)
            if restore_instance:
                from .rig_delta import restore_parameters
                restore_parameters(hou, created, json.loads((folder / manifest['instance']).read_text()), created.path())
            if manifest.get('published_version'):
                created.setUserData('houdini_effects_library_version', manifest['published_version'])
                created.setUserData('houdini_effects_library_tool', manifest['tool_id'])
        return {'installed': True, 'type_name': manifest['root']['type_name'],
                'path': created.path() if created else None, 'instance_restored': bool(parent and restore_instance)}
    except Exception:
        if parent:
            # Native createNode may leave a partial node when matching fails.
            for child in set(parent.children()) - children_before:
                child.destroy()
        for file in reversed(installed):
            hou.hda.uninstallFile(file)
        for definition, preferred in preferences.items():
            definition.setIsPreferred(preferred)
        raise
