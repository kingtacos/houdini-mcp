"""Normalize explicit native menu tokens at the HOM assignment boundary."""


def parameter_value(hou, parm, value):
    """Map ordinal IntParmTemplate tokens using the parameter's current live menu."""
    if not isinstance(value, str):
        return value
    template = parm.parmTemplate()
    if template.type() != hou.parmTemplateType.Int or template.menuUseToken():
        return value
    # A plain integer string is left to HOM. Script/native menus may have no
    # template items; use these only to identify menus, never to pick an index.
    if not (template.menuItems() or template.itemGeneratorScript() or parm.isDynamicMenu()):
        return value
    items = tuple(parm.menuItems())
    matches = [index for index, token in enumerate(items) if token == value]
    if len(matches) != 1:
        reason = 'Unknown' if not matches else 'Ambiguous'
        raise ValueError('%s menu token %r for %s; use a current native menu token' %
                         (reason, value, parm.path()))
    return matches[0]
