"""Hold node identities while batch edits rename, replace or delete them."""


class EditNodes:
    def __init__(self, operations, paths):
        self.operations = operations
        self.nodes = {path: operations.hou.node(path) for path in paths if path}
        self.deleted = set()

    def get(self, path):
        node = self.nodes.get(path)
        if node is None:
            node = self.operations.node(path)
            self.nodes[path] = node
        # An old name must not silently refer to a different, newly created node.
        node.path()
        return node

    def created(self, path, node):
        if self.nodes.get(path) is None:
            self.nodes[path] = node

    def aliases(self, node):
        aliases = []
        for path, target in self.nodes.items():
            if target is not None:
                try:
                    if target == node:
                        aliases.append(path)
                except self.operations.hou.ObjectWasDeleted:
                    pass
        return aliases

    def replace(self, aliases, after):
        for path in aliases:
            self.nodes[path] = after

    def deleted_targets(self, node):
        for path, target in self.nodes.items():
            if target is not None:
                try:
                    if target == node:
                        self.deleted.add(path)
                    elif target.path().startswith(node.path() + '/'):
                        self.deleted.add(path)
                except self.operations.hou.ObjectWasDeleted:
                    pass

    def discarded_contents(self, node):
        prefix = node.path() + '/'
        for path, target in self.nodes.items():
            if target is not None:
                try:
                    if target.path().startswith(prefix):
                        self.deleted.add(path)
                except self.operations.hou.ObjectWasDeleted:
                    pass

    def cook_targets(self, paths):
        nodes, skipped = [], []
        for path in paths:
            if path in self.deleted:
                skipped.append({'path': path, 'reason': 'deleted by this batch'})
                continue
            node = self.get(path)
            if node not in nodes:
                nodes.append(node)
        return nodes, skipped
