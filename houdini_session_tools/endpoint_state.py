"""Native static endpoint handles for assets with manual start/end vector controls."""
SOURCE = '''import hou

class State:
    def __init__(self, state_name, scene_viewer):
        self.scene_viewer = scene_viewer
        self.node = None
        self.callback = self.on_node_parameters

    def update_handles(self):
        if self.node is None:
            return
        start_mode = self.node.parm("start_mode")
        end_mode = self.node.parm("end_mode")
        self.scene_viewer.showHandle("start", start_mode is None or start_mode.evalAsString() == "custom")
        self.scene_viewer.showHandle("end", end_mode is None or end_mode.evalAsString() == "manual")

    def onEnter(self, kwargs):
        self.node = kwargs["node"]
        self.node.addEventCallback((hou.nodeEventType.ParmTupleChanged,), self.callback)
        self.update_handles()

    def onExit(self, kwargs):
        if self.node is not None:
            try:
                self.node.removeEventCallback((hou.nodeEventType.ParmTupleChanged,), self.callback)
            except hou.ObjectWasDeleted:
                pass
        self.node = None

    def on_node_parameters(self, **kwargs):
        self.update_handles()

    def onResume(self, kwargs):
        self.update_handles()

    def onParmChangeEvent(self, kwargs):
        self.update_handles()


def createViewerStateTemplate():
    node_type = kwargs["type"]
    template = hou.ViewerStateTemplate(node_type.name(), node_type.description(), node_type.category())
    template.bindFactory(State)
    template.bindIcon(node_type.icon())
    template.bindHandleStatic("xform", "start", [("start_posx", "tx"), ("start_posy", "ty"), ("start_posz", "tz")])
    template.bindHandleStatic("xform", "end", [("end_posx", "tx"), ("end_posy", "ty"), ("end_posz", "tz")])
    return template
'''


def add(definition):
    """Author on a reviewed/staged definition, never implicitly overwrite a state."""
    if 'ViewerStateModule' in definition.sections():
        raise ValueError('Asset already has a viewer state; review it before replacing')
    group = definition.parmTemplateGroup()
    for name in ('start_pos','end_pos'):
        parm = group.find(name)
        if parm is None or parm.numComponents() != 3:
            raise ValueError('Endpoint handle requires vector control: ' + name)
    definition.addSection('ViewerStateModule', SOURCE)
    definition.setExtraFileOption('ViewerStateModule/IsPython',True)
    definition.addSection('DefaultState',definition.nodeTypeName())
    install = 'import hou\nimport viewerstate.utils\nif hou.isUIAvailable():\n    if hou.ui.isRegisteredViewerState(kwargs["type"].name()):\n        hou.ui.unregisterViewerState(kwargs["type"].name())\n    viewerstate.utils.register_pystate_embedded(kwargs["type"])\n'
    uninstall = 'import hou\nif hou.isUIAvailable() and hou.ui.isRegisteredViewerState(kwargs["type"].name()):\n    hou.ui.unregisterViewerState(kwargs["type"].name())\n'
    definition.addSection('ViewerStateInstall',install)
    definition.addSection('ViewerStateUninstall',uninstall)
    definition.setExtraFileOption('ViewerStateInstall/IsPython',True)
    definition.setExtraFileOption('ViewerStateUninstall/IsPython',True)
