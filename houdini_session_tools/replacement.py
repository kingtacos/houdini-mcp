"""Explicit native node replacement; no guessed parameter or connection mappings."""


def parameter_state(hou, parameter):
    template = parameter.parmTemplate()
    supported = (hou.parmTemplateType.Float, hou.parmTemplateType.Int,
                 hou.parmTemplateType.String, hou.parmTemplateType.Toggle, hou.parmTemplateType.Menu)
    if template.type() not in supported or parameter.parentMultiParm() is not None:
        raise ValueError('Replacement supports ordinary scalar/vector controls only: ' + parameter.path())
    keys = parameter.keyframes()
    return {'keys': keys, 'value': parameter.rawValue() if
            template.type() == hou.parmTemplateType.String else parameter.eval(),
            'locked': parameter.isLocked(), 'before': parameter.keyframeExtrapolation(True) if keys else None,
            'after': parameter.keyframeExtrapolation(False) if keys else None}


def replace_node(operations, node, edit):
    hou = operations.hou
    if node.isInsideLockedHDA():
        raise ValueError('Cannot replace a node inside a locked asset')
    category = node.type().category()
    target_type = hou.nodeType(category, edit['type'])
    if target_type is None:
        raise ValueError('Unknown node type in this context: ' + edit['type'])
    if target_type == node.type():
        raise ValueError('Node already has this type; use ordinary parameter edits')
    if node.children() and not edit.get('discard_contents', False):
        raise ValueError('Replacement would discard children; explicitly set discard_contents=True')
    names = edit.get('preserve_controls', [])
    if len(names) != len(set(names)):
        raise ValueError('Duplicate preserved controls')
    from .controls import require_spare
    templates, states, mappings = [], {}, {}
    for name in names:
        require_spare(node, name)
        if target_type.parmTemplateGroup().find(name) is not None:
            raise ValueError('Preserved control collides with a native parameter: ' + name)
        template = node.parmTemplateGroup().find(name)
        if template is None or node.parmTuple(name) is None:
            raise ValueError('Preserve a complete ordinary control tuple: ' + name)
        templates.append(template)
        mappings[name] = name
    for source, target in edit.get('parameter_map', {}).items():
        if source in mappings or target in mappings.values():
            raise ValueError('Duplicate preserved/mapped parameter: ' + source)
        mappings[source] = target
    if len(set(mappings.values())) != len(mappings):
        raise ValueError('Parameter mappings must have unique destinations')
    for source, target in mappings.items():
        parameter = node.parmTuple(source)
        if parameter is None:
            raise ValueError('Unknown source parameter tuple: ' + source)
        states[target] = (parameter.parmTemplate(), [parameter_state(hou, p) for p in parameter])

    inputs = [(c.inputIndex(), c.inputItem(), c.outputIndex()) for c in node.inputConnections()]
    old_spares = {p.tuple().name() for p in node.spareParms()}
    outputs = [(c.outputNode(), c.inputIndex(), c.outputIndex()) for c in node.outputConnections()]
    input_map = {int(a): b for a, b in edit.get('input_map', {}).items()}
    if any(a < 0 or not isinstance(b, int) or b < 0 for a, b in input_map.items()):
        raise ValueError('Input mappings must use nonnegative indices')
    if set(input_map) - {index for index, _, _ in inputs}:
        raise ValueError('Input mappings must identify connected inputs')
    destinations = [input_map.get(index, index) for index, _, _ in inputs]
    if len(destinations) != len(set(destinations)) or any(i >= target_type.maxNumInputs() for i in destinations):
        raise ValueError('Replacement has incompatible or duplicate input destinations')
    if any(output >= target_type.maxNumOutputs() for _, _, output in outputs):
        raise ValueError('Replacement cannot preserve an output connection')

    new = node.changeNodeType(edit['type'], keep_name=True, keep_parms=False, keep_network_contents=False)
    group = new.parmTemplateGroup()
    remaining_spares = {p.tuple().name() for p in new.spareParms()}
    # HOM can retain spare templates even when keep_parms=False.
    for name in old_spares & remaining_spares:
        if group.find(name) is not None:
            group.remove(name)
    for template in templates:
        if group.find(template.name()) is not None:
            raise ValueError('Preserved control collides with a native parameter: ' + template.name())
        group.append(template)
    new.setParmTemplateGroup(group)
    for target, (template, values) in states.items():
        destination = new.parmTuple(target)
        if destination is None or destination.parmTemplate().type() != template.type() or len(destination) != len(values):
            raise ValueError('Incompatible destination parameter tuple: ' + target)
        if hasattr(template, 'menuItems') and template.menuItems() != destination.parmTemplate().menuItems():
            raise ValueError('Mapped menus must have identical choices: ' + target)
        for parameter, state in zip(destination, values):
            parameter.lock(False)
            parameter.deleteAllKeyframes()
            if state['keys']:
                parameter.setKeyframes(state['keys'])
                parameter.setKeyframeExtrapolation(True, state['before'])
                parameter.setKeyframeExtrapolation(False, state['after'])
            else:
                parameter.set(state['value'], follow_parm_reference=False)
            parameter.lock(state['locked'])
    for connection in tuple(new.inputConnections()):
        new.setInput(connection.inputIndex(), None)
    for (index, source, output), destination in zip(inputs, destinations):
        new.setInput(destination, source, output)
    for target, index, output in outputs:
        target.setInput(index, new, output)
    return new
