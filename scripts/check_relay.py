"""Exercise the real local Worker and polling thread without touching an artist scene.
Run after `wrangler dev --local --port 8787`, with relay/.dev.vars in place.
"""
import json
import queue
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools.relay import Relay
from houdini_session_tools.remote import RemoteAgent
from houdini_session_tools.bridge import Bridge
from houdini_session_tools.errors import BridgeError

root = Path(__file__).resolve().parents[1]
secrets = dict(line.split('=', 1) for line in (root / 'relay/.dev.vars').read_text().splitlines() if '=' in line)
base = {'url':'http://127.0.0.1:8787', 'session':'fixture-' + uuid.uuid4().hex}
controller = Relay({**base, 'token':secrets['CONTROLLER_TOKEN']})
ui_thread = threading.get_ident()
class Operations:
    def dispatch(self, method, params):
        assert threading.get_ident() == ui_thread, 'Operation escaped the UI queue'
        if method == 'fail':
            raise ValueError('Deliberate fixture failure')
        return {'value': params.get('value'), 'method':method}
bridge = Bridge.__new__(Bridge)
bridge.jobs = queue.Queue(maxsize=32)
bridge.operations = Operations()
bridge.processing = False
bridge.deferred_save = bridge.deferred_capture = None
agent = RemoteAgent(bridge, {**base, 'token':secrets['AGENT_TOKEN']})
agent.thread.start()

def wait_result(request_id):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        bridge.process_jobs()
        result = controller.request('result', id=request_id)
        if result['status'] == 'complete':
            return result['response']
        time.sleep(0.1)
    raise AssertionError('Timed out: ' + request_id + '; ' + agent.status)

try:
    deadline = time.monotonic() + 10
    while not controller.request('status')['online']:
        assert time.monotonic() < deadline, agent.status
        time.sleep(0.1)
    for request_id, method in [('edit','execute_python'), ('error','fail')]:
        controller.request('submit', id=request_id, instance=agent.instance, method=method, params={'value':42})
        response = wait_result(request_id)
        if method == 'fail':
            assert response['error']['type'] == 'ValueError'
        else:
            assert response['result']['value'] == 42
    # Reusing an ID returns the old result; no repeated dispatch.
    controller.request('submit', id='edit', instance=agent.instance, method='execute_python', params={'value':99})
    assert wait_result('edit')['result']['value'] == 42
    try:
        controller.request('poll', instance=agent.instance)
        raise AssertionError('Wrong role authenticated')
    except BridgeError:
        pass
finally:
    agent.stop()
    agent.thread.join(12)
    assert not agent.thread.is_alive(), 'Agent did not stop'
assert not controller.request('status')['online']
print('Passed: real Worker + SQLite Durable Object + Python poller, UI queue, errors, deduplication, role authentication and Stop.')
