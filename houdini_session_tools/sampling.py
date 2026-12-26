"""Temporary frame/parameter inspection, with restoration even on failure."""
import contextlib
import math



@contextlib.contextmanager
def temporary_state(hou, overrides):
    saved = []
    # Validate everything before changing the scene. Use component paths for tuples.
    for path, value in (overrides or {}).items():
        if not path.startswith("/"):
            raise ValueError("Parameter override paths must be absolute: " + path)
        parm = hou.parm(path)
        if parm is None:
            raise ValueError("Parameter not found: " + path)
        if not isinstance(value, (str, int, float, bool)) or isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Overrides must be finite scalar values: " + path)
        if parm.isLocked() or parm.isMultiParmParent():
            raise ValueError("Cannot temporarily override locked/multiparm control: " + path)
        original = parm.rawValue() if parm.parmTemplate().type() == hou.parmTemplateType.String else parm.eval()
        saved.append((parm, original, parm.keyframes(), value))
    frame, mode = hou.frame(), hou.updateModeSetting()
    selected = tuple(hou.selectedNodes())
    from .artist_context import preserve_artist_context
    with preserve_artist_context(hou), hou.undos.disabler():
        try:
            hou.setUpdateMode(hou.updateMode.Manual)
            for parm, original, keys, value in saved:
                parm.deleteAllKeyframes()
                parm.set(value, follow_parm_reference=False)
            # Wrangle internals can return empty data in Manual mode even with force=True.
            hou.setUpdateMode(hou.updateMode.AutoUpdate)
            yield
        finally:
            failures = []
            hou.setUpdateMode(hou.updateMode.Manual)
            for parm, original, keys, value in reversed(saved):
                try:
                    parm.deleteAllKeyframes()
                    if keys:
                        parm.setKeyframes(keys)
                    else:
                        parm.set(original, follow_parm_reference=False)
                except Exception as error:
                    failures.append(str(error))
            for restore in (lambda: hou.setFrame(frame), lambda: hou.setUpdateMode(mode)):
                try:
                    restore()
                except Exception as error:
                    failures.append(str(error))
            if tuple(hou.selectedNodes()) != selected:
                for node in hou.selectedNodes():
                    node.setSelected(False)
                for node in selected:
                    node.setSelected(True)
            if failures:
                raise RuntimeError("State restoration failed: " + "; ".join(failures))

