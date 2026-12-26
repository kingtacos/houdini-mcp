"""Fresh-callback save scheduling and cancellation tests. No Houdini/network needed."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import queue
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from houdini_session_tools.bridge import Bridge, Job
from houdini_session_tools.scene_save import save_scene
from houdini_session_tools.errors import error_details


def check():
    callbacks, calls = [], []
    ui = SimpleNamespace(addEventLoopCallback=callbacks.append, removeEventLoopCallback=callbacks.remove)
    bridge = Bridge.__new__(Bridge)
    bridge.hou = SimpleNamespace(ui=ui); bridge.jobs = queue.Queue()
    bridge.deferred_save = bridge.deferred_capture = None
    bridge.processing = False
    bridge.operations = SimpleNamespace(dispatch=lambda method, params: calls.append(method) or {'saved':True})
    save = Job({'method':'save_scene'}); following = Job({'method':'edit_snippets'})
    bridge.jobs.put(save); bridge.jobs.put(following)
    bridge.process_jobs(); assert not calls and len(callbacks) == 1
    bridge.process_jobs(); assert not calls
    callbacks[0](); assert calls == ['save_scene'] and save.done.is_set() and not callbacks
    bridge.process_jobs(); assert calls == ['save_scene','edit_snippets']
    expired = Job({'method':'save_scene'}); bridge.jobs.put(expired); bridge.process_jobs()
    expired.cancelled = True; callbacks[0]()
    assert expired.done.is_set() and expired.response['ok'] is False and len(calls) == 2
    with tempfile.TemporaryDirectory() as temporary:
        file = Path(temporary) / 'check.hipnc'
        hip = SimpleNamespace(isNewFile=lambda:True,isLoadingHipFile=lambda:False,isShuttingDown=lambda:False,path=lambda:str(file))
        def native_save(**kwargs):
            assert kwargs['save_to_recent_files'] is False
            file.write_bytes(b'fixture')
        hip.save = native_save
        hip.eventCallbacks = lambda: []
        hda = SimpleNamespace(loadedFiles=lambda: ['Embedded', '/var/tmp/tmpx/rig.hda', '/gone/old.hda'])
        ops = SimpleNamespace(hou=SimpleNamespace(hipFile=hip, hda=hda))
        assert save_scene(ops,str(file))['bytes'] == 7
        def fail(**kwargs):
            print('Warning: could not save definition', file=sys.stderr)
            raise RuntimeError('native failure')
        hip.save = fail
        try: save_scene(ops,str(file))
        except RuntimeError as error:
            context = error_details(error)['save_context']
            assert context['parent_exists'] and context['file_changed'] is False
            assert 'could not save definition' in context['houdini_output']
            assert context['libraries_missing'] == ['/var/tmp/tmpx/rig.hda', '/gone/old.hda']
            assert context['libraries_temporary'] == ['/var/tmp/tmpx/rig.hda']
        else: raise AssertionError('Save failed silently')
    return {'passed':True,'checks':['fresh UI callback','queued edits held','cancelled save not executed','recent files off','save failure diagnostics','printed output, libraries (F94)']}


if __name__ == '__main__': print(check())
