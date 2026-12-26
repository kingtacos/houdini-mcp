"""Small native network-box edits. No geometry cooks or node deletion."""


def snapshot(network):
    return [{'name': b.name(), 'label': b.comment(), 'position': list(b.position()),
             'size': list(b.size()), 'color': list(b.color().rgb()),
             'members': sorted(item.path() for item in b.items())}
            for b in network.networkBoxes()] if network.isNetwork() else []


def apply(ops, edit):
    network = ops.node(edit['path'])
    if not network.isNetwork():
        raise ValueError('Box owner must be a network: ' + network.path())
    name, operation = edit['name'], edit['op']
    box = next((b for b in network.networkBoxes() if b.name() == name), None)
    if operation == 'box_create':
        if box is not None:
            raise ValueError('Network box already exists: ' + name)
        box = network.createNetworkBox(name)
    elif box is None:
        raise ValueError('Network box not found: ' + name)
    if operation == 'box_delete':
        box.destroy(destroy_contents=False)
        return
    for field, setter in [('label', box.setComment), ('color', lambda v: box.setColor(ops.hou.Color(v))),
                          ('position', lambda v: box.setPosition(ops.hou.Vector2(v))),
                          ('size', lambda v: box.setSize(ops.hou.Vector2(v)))]:
        if field in edit:
            setter(edit[field])
    if 'members' in edit:
        members = []
        for path in edit['members']:
            member = network.node(path) if not path.startswith('/') else ops.node(path)
            if member is None or member.parent() != network:
                raise ValueError('Box members must be nodes in the owning network: ' + path)
            members.append(member)
        mode = edit.get('mode', 'add')
        if mode == 'set':
            for item in box.items():
                box.removeItem(item)
        elif mode not in ('add', 'remove'):
            raise ValueError('Box membership mode must be add, remove or set')
        for member in members:
            if mode == 'remove':
                if member in box.items():
                    box.removeItem(member)
            else:
                box.addItem(member)
    if operation == 'box_fit' or edit.get('fit', operation == 'box_create'):
        box.fitAroundContents()
