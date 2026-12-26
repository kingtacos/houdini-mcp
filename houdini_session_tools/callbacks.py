"""Parameter script callbacks for edits (F65). HOM Parm.set does not run them, as in the UI.

Parm.pressButton() runs any parameter's callback the way Houdini does (Python or Hscript),
with the node as the current node and the usual kwargs, so callbacks written against
hou.pwd() or hou.phm() behave as they do for an artist."""


def callback_code(hou, parm):
    """The callback source of a parameter, or None when it has none."""
    try:
        code = parm.parmTemplate().scriptCallback()
    except Exception:
        return None
    return code or None


def run(hou, parm):
    """Run the parameter's own callback. Returns a short status."""
    if callback_code(hou, parm) is None:
        return 'no callback'
    parm.pressButton()
    return 'ran'
