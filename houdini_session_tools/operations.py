"""Small HOM operations. This module is called only on Houdini's UI thread."""
import os
import re
import contextlib
import array
import hashlib
import io
import itertools
import json
import math
import time
import uuid
from pathlib import Path

from .parameter_values import parameter_value


def plain(value, depth=0, packed=False):
    """JSON-ready copy of a result. Relay replies keep 500 items per list/dict and 12 levels;
    packed replies (T51: PCoIP, see packed.py) keep everything and carry numeric arrays,
    array.array and bytes as Packed blocks."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if packed:
        from .packed import Packed
        block = Packed.from_value(value)
        if block is not None:
            return block
    if getattr(value, 'shape', None) == () and hasattr(value, 'item'):
        return value.item()            # numpy scalar
    if depth > (64 if packed else 12):
        return str(value)[:1000]
    limit = None if packed else 500
    if isinstance(value, dict):
        return {str(k): plain(v, depth + 1, packed) for k, v in itertools.islice(value.items(), limit)}
    try:
        return [plain(v, depth + 1, packed) for v in itertools.islice(iter(value), limit)]
    except TypeError:
        return str(value)


def parm_state(hou, parm):
    """Comparable value/expression/keyframe state for a Parm or ParmTuple."""
    parms = list(parm) if isinstance(parm, hou.ParmTuple) else [parm]
    state = []
    for item in parms:
        try:
            expression = item.expression()
        except hou.OperationFailed:
            expression = None
        try:
            raw = item.unexpandedString()
        except hou.OperationFailed:
            raw = None
        state.append((repr(item.eval()), raw, expression, len(item.keyframes())))
    return state

class LimitedOutput(io.StringIO):
    def __init__(self, limit=12000):
        super().__init__()
        self.limit = limit

    def write(self, text):
        super().write(text[:max(0, self.limit - self.tell())])
        return len(text)


PACKED_OUTPUT_LIMIT = 4 << 20   # printed output on packed replies; the reply's own ceiling is the agent's


class Operations:
    # 'limited' (relay, local) or 'packed' (T51: a PCoIP command that reads packed replies);
    # set per job by the bridge.
    reply_mode = 'limited'
    route = None                    # 'pcoip' for jobs that came over the PCoIP agent (T52)

    def __init__(self, hou, root):
        self.hou = hou
        self.root = Path(root)

    def dispatch(self, method, params):
        from .capture_policy import CAPTURES, check
        if method in CAPTURES:
            check(self, method)              # T52: studio stills over PCoIP only; no studio clips
        allowed = {"get_context", "inspect_network", "inspect_node", "inspect_geometry",
                   "get_diagnostics", "execute_python", "export_network", "save_scene", "undo_edit", "capture_houdini",
                   "inspect_nodes", "inspect_snippets", "search_snippets", "compare_frames", "capture_rig_baseline", "review_rig_changes",
                   "inspect_focus", "export_rig_delta", "rebuild_rig_delta", "confirm_mac_publication", "verify_mac_artifact", "capture_playblast_chunk",
                   "inspect_asset_definition", "export_asset_package", "load_asset_package", "author_subnet_asset",
                   "begin_asset_transfer", "read_asset_transfer", "discard_asset_transfer", "verify_asset_package",
                   "search_docs", "read_docs", "capture_nodegraph", "check_vex", "edit", "view_cop",
                   "probe", "check_controls", "rig_state", "cook_cost", "snapshot_network",
                   "network_layout", "pipeline_mods"}
        if method in allowed:
            return plain(getattr(self, method)(**params), packed=self.reply_mode == 'packed')
        from . import extensions
        ext_handlers, _ = extensions.operation_handlers()
        handler = ext_handlers.get(method)
        if handler is None:
            raise ValueError("Unknown operation: " + method)
        return plain(handler(self, **params), packed=self.reply_mode == 'packed')

    def node(self, path):
        node = self.hou.node(path)
        if node is None:
            raise ValueError(self.missing_node_message(path))
        return node

    def missing_node_message(self, path):
        """Say which part of the path is missing and the nearest names that do exist."""
        import difflib
        parts = [p for p in path.split('/') if p]
        for count in range(len(parts) - 1, -1, -1):
            parent = self.hou.node('/' + '/'.join(parts[:count]))
            if parent is not None:
                near = difflib.get_close_matches(parts[count], [c.name() for c in parent.children()], n=3)
                return 'Node not found: %s (no %s under %s%s)' % (
                    path, parts[count], parent.path(), '; did you mean ' + ', '.join(near) if near else '')
        return 'Node not found: ' + path

    def connections(self, node):
        return [{"input": c.inputIndex(), "source": c.inputItem().path(), "output": c.outputIndex()}
                for c in node.inputConnections()]

    def revision(self, node):
        from .revisions import revision
        return revision(self, node)

    def summary(self, node):
        data = {"path": node.path(), "type": node.type().name(), "inputs": self.connections(node),
                "position": list(node.position()), "color": list(node.color().rgb())}
        for flag, method in [("display", "isDisplayFlagSet"), ("render", "isRenderFlagSet"), ("bypassed", "isBypassed")]:
            if hasattr(node, method):
                data[flag] = getattr(node, method)()
        return data

    def get_context(self):
        hou = self.hou
        networks = []
        for pane in hou.ui.paneTabs():
            if pane.type() == hou.paneTabType.NetworkEditor:
                networks.append(pane.pwd().path())
        from .capture import scene_viewers
        viewers = [{'name': pane.name(), 'current': pane.isCurrentTab(),
                    'viewport': pane.curViewport().name(), 'path': pane.pwd().path()}
                   for pane in scene_viewers(hou)]
        return {"bridge_api_version": 4, "bridge_capabilities": sorted(__import__("houdini_session_tools.extensions", fromlist=["operation_handlers"]).operation_handlers()[1] | set(["combined_edits", "focused_inspection", "rig_delta", "network_boxes", "phase_timings", "artist_context", "offline_artifact_verification", "shape_comparison", "node_replacement", "identity_cook_targets", "matched_playblast", "native_asset_packages", "native_asset_mac_publication", "snippet_literals", "compact_results", "isolated_scene_save", "bundled_documentation", "nodegraph_capture", "vex_check", "unified_edit", "menu_controls", "result_scene", "unchanged_parameters", "pending_vex_check", "stable_revisions", "revision_diff", "interface_restore", "multiparm_controls", "callback_reporting", "invalidation_report", "cook_cost", "probe", "try_edit", "control_check", "rig_state", "read_only_context", "request_status", "undo_guard", "hash_compare", "real_step_timing", "full_asset_copy", "dry_run", "lock_changes", "file_changes"])),
                "studio_capture_allowed": __import__('houdini_session_tools.capture_policy', fromlist=['allowed']).allowed(self), "connection": "studio" if getattr(self, "is_studio", False) else "local",
                "houdini": hou.applicationVersionString(), "hip": hou.hipFile.path(),
                "unsaved_changes": hou.hipFile.hasUnsavedChanges(), "frame": hou.frame(), "fps": hou.fps(),
                "selected": [n.path() for n in hou.selectedNodes()], "open_networks": sorted(set(networks)),
                "viewers": viewers,
                "objects": [n.path() for n in self.node('/obj').children()]}





































    def pipeline_mods(self, enable=None, disable=None, reload=False):
        """Pipeline mods loaded in this Houdini: status, or turn some on/off (mod_loader)."""
        from . import mod_loader
        if enable or disable:
            return mod_loader.set_enabled(enable or (), disable or (), hou_module=self.hou)
        if reload:
            mod_loader.load_all(self.hou)
        return mod_loader.status()





    def inspect_network(self, path, depth=1, limit=150, offset=0):
        root = self.node(path)
        rows = []
        pending = [(root, 0)]
        while pending:
            node, level = pending.pop(0)
            rows.append(self.summary(node))
            if level < min(max(depth, 0), 3):
                pending.extend((child, level + 1) for child in node.children())
        boxes = [{"name": box.name(), "label": box.comment(),
                  "members": [item.path() if hasattr(item, 'path') else item.name() for item in box.items()]}
                 for box in root.networkBoxes()]
        limit = min(max(1, limit), 500)
        offset = max(0, offset)
        return {"nodes": rows[offset:offset + limit], "total": len(rows), "boxes": boxes, "revision": self.revision(root),
                "next_offset": offset + limit if offset + limit < len(rows) else None}

    def inspect_node(self, path, parameters=None, include_snippet=False, include_defaults=False,
                     limit=150, offset=0):
        from .inspection import inspect_parameters
        node = self.node(path)
        data = self.summary(node)
        data.update(inspect_parameters(self.hou, node, parameters, include_snippet,
                                       include_defaults, limit, offset))
        data.update(revision=self.revision(node), comment=node.comment())
        return data

    def snapshot_network(self, path, offset=0, max_chars=400000, revision_only=False):
        from .snapshot import snapshot_network
        return snapshot_network(self, path, offset, max_chars, revision_only)

    def search_docs(self, **params):
        from .documentation import search_docs
        return search_docs(self, **params)

    def read_docs(self, **params):
        from .documentation import read_docs
        return read_docs(self, **params)

    def inspect_nodes(self, paths, parameters=None):
        if not 1 <= len(paths) <= 50:
            raise ValueError("Supply 1–50 node paths")
        rows = []
        for path in paths:
            node = self.node(path)
            row = self.summary(node)
            row.update(revision=self.revision(node), errors=list(node.errors()), warnings=list(node.warnings()))
            if parameters is not None:
                inspection = self.inspect_node(path, parameters=parameters)
                row['parameters'] = [{key: value for key, value in parm.items()
                                      if key in {'name', 'value', 'expression', 'reference', 'value_error'}}
                                     for parm in inspection['parameters']]
                row['missing_parameters'] = inspection['missing_parameters']
                row['parameter_count'] = inspection['parameter_count']
                row['next_offset'] = inspection['next_offset']
            rows.append(row)
        return {'nodes': rows}

    def inspect_snippets(self, paths, include_controls=True):
        from .snippets import inspect_snippets
        return inspect_snippets(self, paths, include_controls)

    def compare_frames(self, pairs, frames, attributes=None, tolerance=1e-6, overrides=None, max_differences=20,
                       comparison_mode='exact', group_attribute='path', shape_samples=128, compact=False):
        from .comparison import compare_frames
        from .compact import comparison
        return comparison(compare_frames(self, pairs, frames, attributes, tolerance, overrides, max_differences,
                              comparison_mode, group_attribute, shape_samples), compact)

    def search_snippets(self, root, query, context_lines=2, limit=20, offset=0, scan_limit=500):
        from .snippets import search_snippets
        return search_snippets(self, root, query, context_lines, limit, offset, scan_limit)

    def inspect_geometry(self, path, attributes=None, samples=5, compact=False, digest=False, statistics=None):
        from .geometry_stats import attribute_statistics, validate_selectors
        validate_selectors(statistics)
        # Explicit geometry inspection can cook this node at the current frame.
        geometry = self.node(path).geometry()
        if geometry is None:
            raise ValueError("Node has no SOP geometry")
        selected = attributes if attributes is not None else ['P', 'uv', 'projection_uv', 'orient', 'pscale', 'beam_u', 'id', 'age']
        groups = [{"name": g.name(), "count": len(g.points()), "sample": [p.number() for p in g.points()[:5]]}
                  for g in geometry.pointGroups()]
        attribs = {}
        for kind, values in [('point', geometry.pointAttribs()), ('vertex', geometry.vertexAttribs()),
                             ('primitive', geometry.primAttribs()), ('detail', geometry.globalAttribs())]:
            attribs[kind] = ([a.name() for a in values] if compact else
                            [{"name": a.name(), "type": a.dataType().name(), "size": a.size()} for a in values])
        points = []
        for point in itertools.islice(geometry.iterPoints(), min(max(samples, 0), 20)):
            values = {name: plain(point.attribValue(name)) for name in selected if geometry.findPointAttrib(name)}
            points.append({"number": point.number(), "attributes": values})
        bounds = geometry.boundingBox()
        data = {"frame": self.hou.frame(), "points": geometry.intrinsicValue('pointcount'),
                "primitives": geometry.intrinsicValue('primitivecount'), "attributes": attribs,
                "point_groups": groups, "samples": points,
                "bounds": {"min": list(bounds.minvec()), "max": list(bounds.maxvec())} if geometry.intrinsicValue('pointcount') else None}
        if digest:
            positions = geometry.pointFloatAttribValues('P')
            finite = all(math.isfinite(value) for value in positions)
            data['finite_positions'] = finite
            data['position_hash'] = hashlib.sha256(array.array('d', positions).tobytes()).hexdigest()[:16]
            topology = hashlib.sha256()
            for primitive in geometry.prims():
                connectivity = (primitive.type().name(),
                                primitive.isClosed() if hasattr(primitive, 'isClosed') else None,
                                tuple(v.point().number() for v in primitive.vertices()))
                topology.update(repr(connectivity).encode())
            data['topology_hash'] = topology.hexdigest()[:16]
            if not finite:
                data['bounds'] = None
        if statistics is not None:
            data['statistics'] = attribute_statistics(geometry, statistics)
        return data

    def transaction(self, action, label, preserve_context=True):
        from .artist_context import preserve_artist_context
        previous = getattr(self, '_replacement_nodes', {})
        replacements = {}
        self._replacement_nodes = replacements
        try:
            with preserve_artist_context(self.hou, preserve_context, replacements):
                return self._transaction(action, label)
        finally:
            self._replacement_nodes = previous

    def _transaction(self, action, label):
        label = self.UNDO_PREFIX + label + ' [' + uuid.uuid4().hex[:6] + ']'
        try:
            with self.hou.undos.group(label):
                result = action()
        except Exception as error:
            labels = self.hou.undos.undoLabels()
            rolled_back = bool(labels and labels[0] == label)
            if rolled_back:
                self.hou.undos.performUndo()
            failure = RuntimeError(f'{str(error) or type(error).__name__}; changes rolled back: {rolled_back}')
            failure.rolled_back = rolled_back
            raise failure from error
        return {"result": result, "undo_label": label}

    def apply_edits(self, edits, expected_revisions=None, label='Edit network', cook_paths=None,
                    include_timing=False, started=None, run_callbacks=False, report_invalidation=False):
        timings = {}
        started = started if started is not None else time.monotonic()
        guard_started = time.monotonic()
        if not 1 <= len(edits) <= 200:
            raise ValueError('Supply between 1 and 200 edits')
        for path, revision in (expected_revisions or {}).items():
            live = self.node(path)
            if self.revision(live) != revision:
                from .revisions import describe_change
                raise ValueError('Node changed since inspection: %s (%s). Inspect it again for a fresh '
                                 'revision and retry.' % (path, describe_change(self, live, revision)))
        supported = {'create', 'set_parms', 'expression', 'snippet', 'connect', 'rename', 'replace_type', 'position',
                     'color', 'comment', 'display', 'render', 'delete', 'unlock', 'add_controls', 'move_controls', 'rename_folder',
                     'box_create', 'box_update', 'box_members', 'box_fit', 'box_delete'}
        for edit in edits:
            if edit['op'] not in supported:
                raise ValueError('Unsupported edit: ' + edit['op'])
            if edit['op'] == 'replace_type' and edit['path'] not in (expected_revisions or {}):
                raise ValueError('Node replacement requires a pre-edit revision: %s. Inspect the node and pass '
                                 'expected_revisions={"%s": <revision>}.' % (edit['path'], edit['path']))

        if (cook_paths or any(e['op'].startswith('box_') or e['op'] == 'replace_type' for e in edits)) and not self.hou.undos.areEnabled():
            raise ValueError('Combined structural edits require Houdini undo to be enabled')
        timings['guard_seconds'] = round(time.monotonic() - guard_started, 6)
        from .edit_nodes import EditNodes
        references = list(cook_paths or []) + [e.get(key) for e in edits for key in ('path', 'parent', 'source')]
        identities = EditNodes(self, references)

        unchanged = []
        callbacks = {}

        # F66: reshaping an interface can lose multiparm instances if the group is rolled back.
        # Snapshot existing nodes whose interface this batch edits, and verify them after a failure.
        interface_ops = {'add_controls', 'move_controls', 'rename_folder'}
        batch_created = {e['parent'].rstrip('/') + '/' + e['name'] for e in edits if e['op'] == 'create'}
        from .interface_state import snapshots, restore_all, annotate
        protected = snapshots(self, [e['path'] for e in edits
                                     if e['op'] in interface_ops and e['path'] not in batch_created
                                     and self.hou.node(e['path']) is not None])

        invalidation = {}
        if report_invalidation:
            from .cook_report import scope, clean_nodes
            touched = []
            for e in edits:
                node = self.hou.node(e.get('parent') if e['op'] == 'create' else e.get('path', ''))
                if node is not None:
                    touched.append(node)
            scanned, truncated = scope(self.hou, touched)
            invalidation.update(before=clean_nodes(scanned), scanned=len(scanned), truncated=truncated,
                                root=touched[0].parent().path() if touched and touched[0].parent() else None)

        def apply():
            changed = []
            deleted = []
            edit_started = time.monotonic()
            # Defer viewport demand until structural edits are complete.
            self.hou.setUpdateMode(self.hou.updateMode.Manual)
            for edit in edits:
                operation = edit['op']
                if operation.startswith('box_'):
                    from .network_boxes import apply as edit_box
                    edit_box(self, dict(edit, path=identities.get(edit['path']).path()))
                    changed.append(identities.get(edit['path']))
                    continue
                if operation == 'create':
                    parent = identities.get(edit['parent'])
                    if parent.node(edit['name']):
                        raise ValueError('Node already exists: ' + edit['name'])
                    node = parent.createNode(edit['type'], edit['name'])
                    identities.created(edit['parent'].rstrip('/') + '/' + edit['name'], node)
                else:
                    node = identities.get(edit['path'])
                changed.append(node)
                if operation == 'set_parms':
                    for name, value in edit['values'].items():
                        parm = node.parmTuple(name) if isinstance(value, list) else node.parm(name)
                        if parm is None:
                            import difflib
                            near = difflib.get_close_matches(name, [p.name() for p in node.parms()], n=3)
                            raise ValueError('Unknown parameter %s on %s%s' % (
                                name, node.path(), '; did you mean ' + ', '.join(near) if near else ''))
                        before = parm_state(self.hou, parm)
                        parm.set(parameter_value(self.hou, parm, tuple(value) if isinstance(value, list) else value))
                        if parm_state(self.hou, parm) == before:
                            unchanged.append({'path': node.path(), 'parameter': name})
                        else:
                            from .callbacks import callback_code
                            first = parm[0] if isinstance(value, list) else parm
                            if callback_code(self.hou, first) is not None:
                                callbacks[(node.path(), first.name())] = first
                elif operation == 'expression':
                    language = self.hou.exprLanguage.Python if edit.get('language') == 'python' else self.hou.exprLanguage.Hscript
                    node.parm(edit['parameter']).setExpression(edit['value'], language)
                elif operation == 'snippet':
                    parm = node.parm('snippet')
                    if parm is None or parm.isLocked() or parm.keyframes() or parm.getReferencedParm() != parm:
                        raise ValueError('Snippet must be an editable, unanimated local parameter: ' + node.path())
                    parm.set(edit['code'], follow_parm_reference=False)
                elif operation == 'connect':
                    source = identities.get(edit['source']) if edit.get('source') else None
                    node.setInput(edit['input'], source, edit.get('output', 0))
                elif operation == 'rename':
                    node.setName(edit['name'], unique_name=False)
                elif operation == 'replace_type':
                    from .replacement import replace_node
                    aliases = identities.aliases(node)
                    indices = []
                    for i, item in enumerate(changed):
                        try:
                            if item == node:
                                indices.append(i)
                        except self.hou.ObjectWasDeleted:
                            pass
                    session_id = node.sessionId()
                    if edit.get('discard_contents', False):
                        identities.discarded_contents(node)
                    context_ids = []
                    for key, item in self._replacement_nodes.items():
                        try:
                            if item == node:
                                context_ids.append(key)
                        except self.hou.ObjectWasDeleted:
                            pass
                    replacement = replace_node(self, node, edit)
                    identities.replace(aliases, replacement)
                    self._replacement_nodes[session_id] = replacement
                    for key in context_ids:
                        self._replacement_nodes[key] = replacement
                    for i in indices:
                        changed[i] = replacement
                elif operation == 'position':
                    node.setPosition(self.hou.Vector2(edit['value']))
                elif operation == 'color':
                    node.setColor(self.hou.Color(edit['value']))
                elif operation == 'comment':
                    node.setComment(edit['value'])
                elif operation == 'display':
                    node.setDisplayFlag(edit['value'])
                elif operation == 'render':
                    node.setRenderFlag(edit['value'])
                elif operation == 'unlock':
                    from .hda_lock import unlock
                    if not unlock(node):
                        unchanged.append({'path': node.path(), 'parameter': None, 'detail': 'already unlocked'})
                elif operation == 'delete':
                    identities.deleted_targets(node)
                    deleted.append(node.path())
                    node.destroy()
                elif operation == 'add_controls':
                    self.add_controls(node, edit['controls'], edit.get('folder'), edit.get('folder_style', 'tabs'))
                elif operation == 'move_controls':
                    from .controls import move_controls
                    move_controls(self.hou, node, edit['names'], edit['folder'], edit.get('create_folder', False),
                                  edit.get('folder_style', 'tabs'))
                elif operation == 'rename_folder':
                    from .controls import rename_folder
                    rename_folder(self.hou, node, edit['folder'], edit['label'])
            diagnostics = []
            if invalidation:
                # Measured before any validation cook: what this edit made dirty.
                from .cook_report import invalidated
                invalidation['report'] = invalidated(self.hou, invalidation['before'], invalidation['scanned'],
                                                     invalidation['truncated'], invalidation['root'])
            if run_callbacks:
                from .callbacks import run as run_callback
                for (path, name), parm in list(callbacks.items())[:50]:
                    callbacks[(path, name)] = run_callback(self.hou, parm)
            timings['edit_seconds'] = round(time.monotonic() - edit_started, 6)
            cook_started = time.monotonic()
            cook_nodes = []
            targets, skipped = identities.cook_targets(cook_paths or [])
            if cook_paths:
                from .sampling import temporary_state
                from .snippets import SnippetCookError
                with temporary_state(self.hou, {}):
                    for node in targets:
                        path = node.path()
                        node_started = time.monotonic()
                        try:
                            node.cook(force=True)
                            errors = list(node.errors())
                        except Exception as error:
                            errors = [str(error)]
                        if errors or node.warnings():
                            diagnostics.append({'path': path, 'errors': errors, 'warnings': list(node.warnings())})
                        cook_nodes.append({'path': path, 'seconds': round(time.monotonic() - node_started, 6)})
                timings['cook_seconds'] = round(time.monotonic() - cook_started, 6)
                timings['cook_nodes'] = cook_nodes
                if any(row['errors'] for row in diagnostics):
                    failure = SnippetCookError(diagnostics)
                    failure.timings = timings
                    raise failure
            else:
                timings['cook_seconds'] = 0.0
            result_started = time.monotonic()
            surviving = {}
            for node in changed:
                try:
                    surviving[node.path()] = node
                except self.hou.ObjectWasDeleted:
                    pass
            rows = [{"path": path, "revision": self.revision(node)} for path, node in sorted(surviving.items())]
            if include_timing:
                timings['result_seconds'] = round(time.monotonic() - result_started, 6)
                return {'nodes': rows, 'deleted_paths': deleted, 'diagnostics': diagnostics,
                        'validated_paths': [node.path() for node in targets], 'skipped_cook_targets': skipped,
                        'seconds': round(time.monotonic() - started, 3), 'timings': timings}
            return rows
        try:
            result = self.transaction(apply, label)
        except Exception as error:
            error.timings = timings
            if protected:
                annotate(error, restore_all(self, protected))
            raise
        result['timings'] = timings
        if invalidation.get('report'):
            result['invalidated'] = invalidation['report']
        if callbacks:
            # Parm.set does not run script callbacks (as in the UI, only a user action does).
            result['callbacks'] = [{'path': path, 'parameter': name,
                                    'status': parm if isinstance(parm, str) else 'not run; pass run_callbacks=True'}
                                   for (path, name), parm in list(callbacks.items())[:50]]
        if unchanged:
            # F54: assignments that left value, expression and keys exactly as they were.
            result['unchanged_parameters'] = unchanged
        return result

    def add_controls(self, node, controls, folder=None, folder_style='tabs'):
        from .controls import add_controls
        add_controls(self.hou, node, controls, folder, folder_style)

    def get_diagnostics(self, paths, cook=False):
        rows = []
        for path in paths[:100]:
            node = self.node(path)
            if cook:
                node.cook(force=True)
            rows.append({"path": path, "errors": node.errors(), "warnings": node.warnings()})
        return {"forced_cook": cook, "nodes": rows}

    def execute_python(self, code, label='Run Python', read_only=False, preserve_context=True,
                       protect_paths=None, dry_run=False):
        from . import extensions
        extensions.check_code_guards(code)
        if dry_run:
            from .dry_run import refuse_file_writes
            refuse_file_writes(code)
        packed = self.reply_mode == 'packed'
        output = LimitedOutput(PACKED_OUTPUT_LIMIT if packed else 12000)
        from .interface_state import snapshots, restore_all, annotate
        protected = snapshots(self, protect_paths or [], strict=True)
        # T41: scripts undo through session_undo, which never crosses an artist step.
        namespace = {'hou': self.hou, '__name__': '__session_tool__', 'session_undo': self.guarded_undo}
        def execute():
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                exec(compile(code, '<Houdini Session Tools>', 'exec'), namespace)
            result = plain(namespace.get('result'), packed=packed)
            if lock_before is not None:
                # F107: an HDA instance whose lock state the code changed, said out loud. Never raises:
                # this runs inside the undo group, after the script (F96).
                try:
                    from .hda_lock import lock_changes
                    from .write_watch import scan, file_changes
                    locks_after, _ = scan(self.hou)
                    changed = lock_changes(lock_before, locks_after)
                    if changed:
                        namespace['__lock_changes__'] = changed
                    written = file_changes(files_before or {})
                    if written:
                        namespace['__file_changes__'] = written
                except Exception:
                    pass
            if not packed:
                encoded = json.dumps(result, default=str)
                if len(encoded) > 50000:
                    result = {'truncated': True, 'preview': encoded[:50000]}
            return {'output': output.getvalue(), 'result': result}
        lock_before = files_before = None
        if not read_only:
            try:
                from .write_watch import scan
                lock_before, files_before = scan(self.hou)
            except Exception:
                lock_before = files_before = None
        if read_only:
            # F61: read-only code still gets its incidental frame/selection/view changes undone.
            from .artist_context import preserve_artist_context
            with preserve_artist_context(self.hou, preserve_context):
                return {'result': execute()}
        try:
            reply = self.transaction(execute, label, preserve_context)
        except Exception as error:
            if protected:
                annotate(error, restore_all(self, protected))
            raise
        if namespace.get('__lock_changes__'):
            reply['lock_changes'] = namespace['__lock_changes__']
        if namespace.get('__file_changes__'):
            reply['file_changes'] = namespace['__file_changes__']
        if dry_run:
            # Try mode: the scene change is undone; refuse_file_writes kept known file writes out of it.
            label = reply.pop('undo_label')
            labels = self.hou.undos.undoLabels()
            if labels and labels[0] == label:
                self.undo_edit(label)
                reply['dry_run'] = {'undone': True, 'label': label}
            else:
                reply['dry_run'] = {'undone': False, 'reason': 'the code left no undo step (no scene change)'}
            if reply.get('file_changes'):
                # Undo took back the scene, not these files: fail loudly.
                raise RuntimeError('dry_run: the scene change was undone, but the code wrote files that undo cannot '
                                   'restore: ' + ', '.join('%s (%s)' % (row['path'], row['change'])
                                                           for row in reply['file_changes']))
        return reply

    UNDO_PREFIX = 'Session Tools: '

    def undo_edit(self, expected_label):
        """T41: undo only the bridge's own step, and only when it is the next one."""
        if not str(expected_label).startswith(self.UNDO_PREFIX):
            raise ValueError('undo_edit only undoes Session Tools steps (labels starting "%s"); '
                             'artist steps are never undone by the bridge' % self.UNDO_PREFIX)
        labels = self.hou.undos.undoLabels()
        if not labels or labels[0] != expected_label:
            raise ValueError('The next undo step is %r, not %r. Something changed since that edit; '
                             'inspect before undoing' % (labels[0] if labels else None, expected_label))
        from .artist_context import preserve_artist_context
        with preserve_artist_context(self.hou):
            self.hou.undos.performUndo()
        return {'undone': expected_label}

    def guarded_undo(self, expected_label=None):
        """Script-side undo for execute_python: refuses anything but a Session Tools step."""
        labels = self.hou.undos.undoLabels()
        label = labels[0] if labels else None
        if label is None or not label.startswith(self.UNDO_PREFIX):
            raise ValueError('Refusing to undo %r: not a Session Tools step' % label)
        if expected_label is not None and label != expected_label:
            raise ValueError('Refusing to undo %r: expected %r' % (label, expected_label))
        self.hou.undos.performUndo()
        return label

    def export_network(self, path, output_file):
        output = Path(output_file).expanduser()
        if not output.is_absolute():
            raise ValueError('Use an absolute export path')
        code = self.node(path).asCode(brief=True, recurse=True, save_keys_in_frames=True,
                                      save_box_membership=True, function_name='build_network')
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text('import hou\n\n' + code, encoding='utf-8')
        return {'file': str(output), 'bytes': output.stat().st_size, 'sha256': hashlib.sha256(output.read_bytes()).hexdigest()}

    def save_scene(self, path=None, save_to_recent_files=False):
        from .scene_save import save_scene
        return save_scene(self, path, save_to_recent_files)

    def inspect_asset_definition(self, path, sections=None):
        from .assets import inspect_definition
        return inspect_definition(self, path, sections)

    def author_subnet_asset(self, path, type_name, output_file, expected_revision, description=None):
        from .assets import author_subnet
        from .artist_context import preserve_artist_context
        with preserve_artist_context(self.hou), self.hou.undos.disabler():
            return author_subnet(self, path, type_name, output_file, expected_revision, description)

    def export_asset_package(self, path, output_directory, expected_revision,
                             include_instance=True, include_instance_edits=False, expanded_source=True):
        from .assets import export_package
        return export_package(self, path, output_directory, expected_revision,
                              include_instance, include_instance_edits, expanded_source)

    def load_asset_package(self, directory, expected_sha256, parent_path=None, node_name=None,
                           restore_instance=False, replace_definitions=False):
        from .assets import load_package
        from .artist_context import preserve_artist_context
        label = self.UNDO_PREFIX + 'Load Asset Package [' + uuid.uuid4().hex[:6] + ']'
        with preserve_artist_context(self.hou), self.hou.undos.group(label):
            result = load_package(self, directory, expected_sha256, parent_path, node_name,
                                  restore_instance, replace_definitions)
        if isinstance(result, dict):
            result['undo_label'] = label
        return result

    def begin_asset_transfer(self, directory, expected_sha256, baseline):
        from .asset_transfer import begin
        return begin(self, directory, expected_sha256, baseline)

    def read_asset_transfer(self, transfer, index):
        from .asset_transfer import read
        return read(self, transfer, index)

    def discard_asset_transfer(self, transfer):
        from .asset_transfer import discard
        return discard(self, transfer)

    def verify_asset_package(self, directory, expected_sha256):
        from .asset_transfer import verify_native
        return verify_native(self, directory, expected_sha256)

    def capture_houdini(self, max_width=1280, viewport_only=True, viewer=None, frame=None, sop_path=None, frame_bounds=False):
        from .capture_policy import attach_image, check
        check(self, 'capture_houdini')
        if not isinstance(max_width, int) or not 320 <= max_width <= 3000:
            raise ValueError('max_width must be between 320 and 3000')
        if viewport_only:
            from .capture import capture_viewport
            return attach_image(self, capture_viewport(self, max_width, viewer, frame, sop_path, frame_bounds))
        if frame is not None or viewer is not None or sop_path is not None or frame_bounds:
            raise ValueError('frame, viewer and SOP overrides require viewport_only=True')
        output = self.root / '.runtime' / ('houdini-' + uuid.uuid4().hex[:12] + '.png')
        output.parent.mkdir(parents=True, exist_ok=True)
        from .window_capture import capture_window, save_image
        image, metadata = capture_window(self.hou.qt.mainWindow(), output)
        width, height = save_image(image, output, max_width)
        return attach_image(self, {'path': str(output), 'width': width, 'height': height,
                                   'frame': self.hou.frame(), 'method': metadata['method'], 'format': 'png'})

    def view_cop(self, path, output=0, frame=None, max_width=512, channels='rgb', exposure=0.0, image_format='jpeg'):
        """T66: a COP output as a small image plus its numbers (studio: PCoIP only, like capture_houdini)."""
        from .capture_policy import attach_image, check
        from .cop_view import view
        from . import private_temp
        check(self, 'view_cop')
        data, used, info = view(self.hou, path, output, frame, max_width, channels, exposure, image_format)
        target = private_temp.folder('cop_view') / ('cop-%s.%s' % (uuid.uuid4().hex[:12], 'jpg' if used == 'jpeg' else 'png'))
        target.write_bytes(data)
        return attach_image(self, dict(info, path=str(target), format=used))

    def network_layout(self, path):
        """T54: a network's items as data (positions, shapes, colours, flags, wiring); no cooks."""
        from .network_view import layout
        return layout(self, path)

    def capture_nodegraph(self, path=None, editor=None, max_width=2400, frame_all=True):
        from .capture_policy import check
        check(self, 'capture_nodegraph')
        raise RuntimeError('Dispatch capture_nodegraph through the local bridge so Houdini can repaint between stages')

    def capture_playblast_chunk(self, **params):
        from .playblast import capture_chunk
        return capture_chunk(self, **params)

    def capture_rig_baseline(self, path, reference_path=None):
        from .rig import capture_baseline
        return capture_baseline(self, path, reference_path)

    def review_rig_changes(self, path, main_path=None, limit=40, offset=0, node_paths=None, categories=None):
        from .rig import review
        return review(self, path, main_path, limit, offset, node_paths, categories)

    def check_vex(self, items):
        from .vex_check import check
        return check(self, items)

    def edit(self, edits, expected_revisions=None, cook=False, cook_paths=None, check_vex=True,
             label='Edit', compact=False, run_callbacks=False, probe=None, revert=False, measure_cook=None):
        """Unified edit (F58): network ops + literal source replacement, explicit cook choice."""
        if not 1 <= len(edits) <= 200:
            raise ValueError('Supply between 1 and 200 edits')
        expected_revisions = dict(expected_revisions or {})
        prepared = []
        for edit in edits:
            if edit['op'] != 'replace':
                prepared.append(edit)
                continue
            # Literal replacement becomes a snippet edit, after exact occurrence checks.
            node = self.node(edit['path'])
            parm = node.parm('snippet')
            if parm is None:
                raise ValueError('Node has no snippet parameter: ' + node.path())
            source = parm.rawValue()
            for replacement in edit['replacements']:
                find, new, count = replacement['find'], replacement['replace'], replacement['expected_count']
                if source.count(find) != count:
                    raise ValueError('Replacement occurrence count differs on %s: expected %d, found %d'
                                     % (node.path(), count, source.count(find)))
                source = source.replace(find, new)
            prepared.append({'op': 'snippet', 'path': edit['path'], 'code': source})
        snippets = [e for e in prepared if e['op'] == 'snippet']
        # F107: lock state of the edited nodes' enclosing assets, read now and again before applying.
        from .hda_lock import locked_ancestor
        locked_at_entry = {}
        for e in prepared:
            target = self.hou.node(e.get('path') or e.get('parent') or '')
            outer = locked_ancestor(target) if target is not None else None
            if outer is not None:
                locked_at_entry[outer.path()] = outer
        vex = None
        if check_vex and snippets:
            # Check proposed source before any mutation. Wrangles created in this batch are
            # compiled from their requested type (F67); other set_parms in the batch are applied
            # to the scratch copy so the run-over class matches what will exist.
            creates = {e['parent'].rstrip('/') + '/' + e['name']: e for e in prepared if e['op'] == 'create'}
            batch_parms = {}
            for e in prepared:
                if e['op'] == 'set_parms':
                    batch_parms.setdefault(e['path'], {}).update(e['values'])
            items = []
            for e in snippets:
                item = {'path': e['path'], 'code': e['code']}
                if batch_parms.get(e['path']):
                    item['parms'] = batch_parms[e['path']]
                if e['path'] in creates:
                    item['type'] = creates[e['path']]['type']
                items.append(item)
            from .vex_check import check, LIMIT
            vex = {'nodes': [], 'ok': True}
            for start in range(0, len(items), LIMIT):
                result = check(self, items[start:start + LIMIT])
                vex['nodes'] += result['nodes']
                vex['ok'] = vex['ok'] and result['ok']
            if not vex['ok']:
                failure = ValueError('VEX does not compile; nothing was changed: ' + '; '.join(
                    row['path'] + ': ' + ' | '.join(row['errors']) for row in vex['nodes'] if row.get('errors')))
                failure.diagnostics = vex['nodes']
                raise failure
        lock_flips = []
        for path, outer in locked_at_entry.items():
            try:
                if not outer.isLockedHDA():
                    lock_flips.append(path)
            except Exception:
                continue
        targets = None
        if cook:
            targets = list(dict.fromkeys(list(cook_paths or []) + [e['path'] for e in snippets]))
            if len(targets) > 50:
                raise ValueError('Validate at most 50 nodes')
        elif cook_paths:
            raise ValueError('cook_paths requires cook=True')
        from .probe import probe as run_probe, changes
        if probe is not None:
            probe = dict(probe)
            if not probe.get('paths') or not probe.get('frames') or not probe.get('measures'):
                raise ValueError('probe needs paths, frames and measures')
        # Try mode: remember pre-edit revisions so the revert can be verified.
        before_revisions = {}
        if revert:
            for e in prepared:
                path = e.get('path')
                if path and e['op'] != 'create' and self.hou.node(path) is not None:
                    before_revisions[path] = self.revision(self.hou.node(path))
        probe_before = run_probe(self, **probe) if probe is not None else None
        result = self.apply_edits(prepared, expected_revisions or None, label, cook_paths=targets,
                                  include_timing=bool(cook), run_callbacks=run_callbacks,
                                  report_invalidation=True)
        try:
            if vex is not None:
                result['vex_check'] = vex
            if lock_flips:
                result['unlocked_before_apply'] = lock_flips   # F107: unlocked by the pre-checks
            result['cooked'] = bool(cook)
            if measure_cook:
                from .cook_report import cook_cost
                result['cook_cost'] = cook_cost(self, measure_cook)
            if probe is not None:
                after = run_probe(self, **probe)
                result['probe'] = {'before': probe_before['rows'], 'after': after['rows'],
                                   'changed': changes(probe_before, after)}
        finally:
            if revert:
                self.undo_edit(result['undo_label'])
                created = [e['parent'].rstrip('/') + '/' + e['name'] for e in prepared if e['op'] == 'create']
                mismatch = [path for path, revision in before_revisions.items()
                            if self.hou.node(path) is None or self.revision(self.hou.node(path)) != revision]
                mismatch += [path for path in created if self.hou.node(path) is not None]
                result['reverted'] = not mismatch
                if mismatch:
                    result['revert_mismatch'] = mismatch
        return result

    def probe(self, **kwargs):
        from .probe import probe
        return probe(self, **kwargs)

    def check_controls(self, path):
        from .control_check import check
        return check(self, path)

    def rig_state(self, path, output_file=None):
        from .rig_state import summarize
        return summarize(self, path, output_file)

    def cook_cost(self, paths, force=False, step_frames=0):
        from .cook_report import cook_cost
        from .artist_context import preserve_artist_context
        with preserve_artist_context(self.hou):
            return cook_cost(self, paths, force, step_frames=step_frames)

    def inspect_focus(self, **kwargs):
        from .iteration import inspect_focus
        return inspect_focus(self, **kwargs)

    def export_rig_delta(self, **kwargs):
        from .rig_delta import export_delta
        return export_delta(self, **kwargs)

    def rebuild_rig_delta(self, **kwargs):
        from .rig_delta import rebuild_delta
        return rebuild_delta(self, **kwargs)

    def confirm_mac_publication(self, **kwargs):
        from .rig_delta import confirm_publication
        return confirm_publication(self, **kwargs)

    def verify_mac_artifact(self, **kwargs):
        from .mac_publishing import verify_local_artifact
        return verify_local_artifact(self, **kwargs)
