"""What an edit invalidated, and what cooking it actually cost. Measured, never estimated.

invalidation: nodes near the edit that were cooked before the change and need to cook after
it (Houdini's own dirty state; nothing cooks to find out). cook_cost: cook the dirty
upstream of chosen nodes one at a time, upstream first, timing each node's own cook.
Work pulled through references rather than wires (object merges, ch() reads) is
attributed to the node that pulls it; a For-Each end node includes its loop body.
"""
import time

SCAN_LIMIT = 5000
MANAGERS = {'/obj', '/out', '/stage', '/mat', '/ch', '/shop', '/img', '/tasks', '/'}


def scope(hou, nodes):
    """Nodes whose dirty state an edit to these nodes can change, without scanning the scene."""
    found = {}
    for node in nodes:
        parent = node.parent()
        candidates = [node] + list(node.allSubChildren())
        if parent is not None and parent.path() not in MANAGERS:
            candidates += list(parent.allSubChildren())
        elif parent is not None:
            candidates += list(parent.children())
        for item in candidates:
            found.setdefault(item.sessionId(), item)
            if len(found) >= SCAN_LIMIT:
                return list(found.values()), True
    return list(found.values()), False


def clean_nodes(nodes):
    clean = {}
    for node in nodes:
        try:
            if not node.needsToCook():
                clean[node.sessionId()] = node
        except Exception:
            continue
    return clean


def invalidated(hou, before, scanned, truncated, root=None):
    rows = []
    for node in before.values():
        try:
            if node.needsToCook():
                rows.append(node.path())
        except Exception:
            continue  # deleted by the edit
    rows.sort()
    prefix = (root.rstrip('/') + '/') if root else None
    shown = [path[len(prefix):] if prefix and path.startswith(prefix) else path for path in rows[:25]]
    report = {'count': len(rows), 'nodes': shown, 'scanned': scanned}
    if truncated:
        report['scan_truncated'] = True
    return report


def _upstream(node, force, order, seen):
    """Depth-first over wired inputs; dirty (or all, when forced) nodes, upstream first."""
    key = node.sessionId()
    if key in seen:
        return
    seen.add(key)
    for source in node.inputs():
        if source is not None:
            _upstream(source, force, order, seen)
    if force or node.needsToCook():
        order.append(node)


def cook_cost(operations, paths, force=False, top=15, step_frames=0):
    """Cook the dirty (or, with force, the whole wired) upstream of each path, timing each node.

    step_frames > 0 also times real timeline steps (T40): set each following frame and cook
    the targets normally, as playback would. Forced per-node figures overstate playback cost
    because they recook nodes Houdini would reuse, so the two are reported separately.
    """
    hou = operations.hou
    if not 1 <= len(paths) <= 10:
        raise ValueError('Supply 1–10 nodes to measure')
    if type(step_frames) is not int or not 0 <= step_frames <= 30:
        raise ValueError('step_frames must be 0–30')
    targets = [operations.node(path) for path in paths]
    order, seen = [], set()
    for node in targets:
        _upstream(node, force, order, seen)
    if len(order) > 2000:
        raise ValueError('More than 2000 nodes would cook; measure a narrower node')
    rows, errors = [], []
    frame = hou.frame()
    started = time.monotonic()
    for node in order:
        node_started = time.monotonic()
        try:
            node.cook(force=force)
        except hou.OperationFailed as error:
            errors.append({'path': node.path(), 'error': str(error)[:300]})
        rows.append((time.monotonic() - node_started, node.path()))
    total = time.monotonic() - started
    rows.sort(reverse=True)
    result = {'mode': 'forced_cook' if force else 'dirty_cook',
              'total_seconds': round(total, 4), 'cooked': len(order), 'forced': bool(force),
              'slowest': [{'path': path, 'seconds': round(seconds, 4)} for seconds, path in rows[:top]],
              'frame': frame, 'errors': errors[:10]}
    if force:
        result['note'] = ('Forced cooks recook every wired upstream node, including ones playback '
                          'would reuse; use step_frames for what a timeline step costs.')
    if step_frames:
        steps = []
        for offset in range(1, step_frames + 1):
            step_started = time.monotonic()
            hou.setFrame(frame + offset)
            for node in targets:
                try:
                    node.cook(force=False)
                except hou.OperationFailed as error:
                    errors.append({'path': node.path(), 'frame': frame + offset, 'error': str(error)[:300]})
            steps.append(time.monotonic() - step_started)
        result['real_step'] = {
            'frames': [frame + 1, frame + step_frames], 'seconds': [round(value, 4) for value in steps],
            'mean_seconds': round(sum(steps) / len(steps), 4), 'max_seconds': round(max(steps), 4),
            'note': 'Frame change plus a normal cook of the given nodes, as a timeline step; '
                    'excludes viewport drawing. The frame is restored afterwards.'}
        result['errors'] = errors[:10]
    return result
