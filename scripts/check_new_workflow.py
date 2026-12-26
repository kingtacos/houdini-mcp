"""Focused protocol/patch guards. No Houdini, network writes or image capture."""
import base64, hashlib, json, sys, unittest, zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import rig, rig_delta
from houdini_session_tools.operations import Operations
from houdini_session_tools.client import call_connection
from houdini_session_tools.remote import RemoteAgent

class Checks(unittest.TestCase):
    def test_forward_patch_with_add_delete_and_keys(self):
        base={'schema':1,'version':'v1','nodes':{'.':{'type':'subnet'},'A':{'parameters':{'gain':{'raw':1}},'inputs':[]},'OLD':{}}}
        desired={'schema':1,'version':'v1','nodes':{'.':{'type':'subnet'},'A':{'parameters':{'gain':{'keys':['keyframe']}},'inputs':[]},'NEW':{'inputs':[{'source':'$RIG/A','input':0,'output':0}]}}}
        delta={'schema':1,'base_version':'v1','base_revision':rig.digest(base['nodes']),
               'revision':rig.digest(desired['nodes']),
               'changes':[{k:v for k,v in row.items() if k!='before'} for row in rig.changes(base['nodes'],desired['nodes'],('nodes',))]}
        blob=zlib.compress(rig.encoded(delta));packet={'data':base64.b64encode(blob).decode(),'sha256':hashlib.sha256(blob).hexdigest()}
        self.assertEqual(rig_delta.apply_changes(base,rig_delta.decode_packet(packet)),desired)
        self.assertIn('OLD',base['nodes'])
        with self.assertRaises(ValueError):rig_delta.apply_changes(dict(base,version='v2'),delta)
        packet['sha256']='bad'
        with self.assertRaises(ValueError):rig_delta.decode_packet(packet)
        delta['changes'].append({'location':['nodes','../outside'],'kind':'added','after':{}})
        with self.assertRaises(ValueError):rig_delta.apply_changes(base,delta)
    def test_studio_capture_blocked_before_transport_or_hom(self):
        with patch('houdini_session_tools.relay.call') as remote:
            with self.assertRaises(PermissionError):call_connection('studio','capture_houdini')
            remote.assert_not_called()
        ops=Operations(None,'.');ops.is_studio=True
        with self.assertRaises(PermissionError):ops.dispatch('capture_houdini',{})
        with self.assertRaises(PermissionError):ops.capture_houdini()
    def test_six_hour_idle_timeout_no_poll_renewal(self):
        clock=[0.0];calls=[]
        class FakeRelay:
            def __init__(self,config):pass
            def request(self,action,**kwargs):
                calls.append(action)
                if action=='poll':clock[0]=21601;return {'job':None}
                return {}
        bridge=SimpleNamespace(operations=SimpleNamespace())
        with patch('houdini_session_tools.remote.Relay',FakeRelay),patch('houdini_session_tools.remote.time.monotonic',lambda:clock[0]):
            agent=RemoteAgent(bridge,{})
            agent.stopped.wait=lambda _:None
            agent.run()
        self.assertTrue(agent.stopped.is_set());self.assertIn('timeout',agent.status)
        self.assertEqual(calls,['start','poll','stop'])
        self.assertTrue(bridge.operations.is_studio)
    def test_hard_timeout_even_with_recent_command(self):
        with patch('houdini_session_tools.remote.Relay'),patch('houdini_session_tools.remote.time.monotonic',return_value=0):
            agent=RemoteAgent(SimpleNamespace(operations=SimpleNamespace()),{})
        agent.last_command_at=21600
        with patch('houdini_session_tools.remote.time.monotonic',return_value=21601):agent.run()
        self.assertTrue(agent.stopped.is_set())
if __name__=='__main__':unittest.main()
