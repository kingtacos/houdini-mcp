"""Focused error checks without a Houdini import or a network connection."""
import os
os.environ.setdefault('HOUDINI_SESSION_LEGACY_EDIT_TOOLS', '1')  # regression checks exercise retired edit tools
import asyncio
import io
import json
import queue
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import bridge, client, server
from houdini_session_tools.errors import BridgeError
from mcp.types import CallToolResult


def check_bridge_client():
    class FailedOperations:
        def dispatch(self, method, params):
            raise ValueError('Missing node')
    live=bridge.Bridge.__new__(bridge.Bridge)
    live.jobs=queue.Queue();live.deferred_save=live.deferred_capture=None
    live.processing=False;live.operations=FailedOperations()
    job=bridge.Job({'method':'inspect_node','params':{'path':'/missing'}})
    live.jobs.put(job);live.process_jobs()
    assert job.done.is_set()
    assert job.response['error']=={'type':'ValueError','message':'Missing node','method':'inspect_node'}
    handler=bridge.RequestHandler.__new__(bridge.RequestHandler)
    handler.connection=SimpleNamespace(settimeout=lambda value:None)
    handler.server=SimpleNamespace(bridge=SimpleNamespace(token='fixture'))
    handler.rfile=io.BytesIO(b'{"token":"wrong","method":"get_context"}\n')
    handler.wfile=io.BytesIO();handler.handle()
    assert json.loads(handler.wfile.getvalue())['error']['type']=='PermissionError'

    class Connection:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def sendall(self,data):pass
        def makefile(self,mode):return io.BytesIO(json.dumps(job.response).encode()+b'\n')
    with tempfile.TemporaryDirectory() as folder:
        session=Path(folder)/'session.json'
        session.write_text(json.dumps({'host':'127.0.0.1','port':12345,'token':'fixture'}))
        with patch.object(client,'session_file',return_value=session),patch.object(client.socket,'create_connection',return_value=Connection()):
            try:
                client.call('inspect_node',path='/missing')
                raise AssertionError('Bridge error swallowed')
            except BridgeError as error:
                assert all(error.details[key] == value for key,value in job.response['error'].items())
                assert error.details['timings']['execution_seconds'] >= 0


async def check_mcp():
    tools=await server.mcp.list_tools()
    assert {'inspect_nodes','inspect_frames','inspect_snippets','edit_snippets','compare_frames'} <= {t.name for t in tools}
    schemas = {tool.name: tool.inputSchema['properties'] for tool in tools}
    assert {'viewport_only','viewer','frame'} <= schemas['capture_houdini'].keys()
    assert {'cook_paths','edits'} <= schemas['edit_snippets'].keys()
    with patch.object(server,'bridge_call',side_effect=BridgeError({'type':'ValueError','message':'Missing node','method':'inspect_node'})):
        tool=server.mcp._tool_manager.get_tool('inspect_node')
        result=await tool.run({'path':'/missing'},convert_result=True)
        assert isinstance(result,CallToolResult) and result.isError
        assert result.structuredContent==json.loads(result.content[0].text)
        assert result.structuredContent['error']['type']=='ValueError'
    with patch.object(server,'bridge_call',side_effect=RuntimeError('Offline')):
        result=server.call('get_context')
        assert result.isError and result.structuredContent['error']['message']=='Offline'
    diagnostics = {'type':'SnippetCookError', 'message':'Snippet validation failed',
                   'diagnostics':[{'path':'/obj/test', 'errors':['Invalid VEX'], 'warnings':[]}],
                   'source_restored':True}
    with patch.object(server,'bridge_call',side_effect=BridgeError(diagnostics)):
        result=await server.mcp._tool_manager.get_tool('edit_snippets').run(
            {'edits':[{'path':'/obj/test','code':'bad','expected_revision':'fixture'}]}, convert_result=True)
        assert result.isError and result.structuredContent['error']['diagnostics']==diagnostics['diagnostics']


if __name__=='__main__':
    check_bridge_client();asyncio.run(check_mcp())
    print('Passed: bridge/authentication/client errors, MCP compile diagnostics, offline errors and required tool schemas.')
