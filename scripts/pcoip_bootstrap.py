"""Set up the PCoIP studio transport once, from the Mac, over the relay.

Needs: studio Houdini running this Session Tools version (Update Session Tools)
with **Session Tools → Start Backup Relay** clicked, and a Rust PCoIP session with Sound > MCP Bridge,
Uncompressed Audio and Use Microphone on.

1. The Mac's bridge token (.runtime/pcoip.json; created if missing).
2. Over the relay: any agent started the earlier way (module pcoip_mcp_bridge)
   is stopped, the same token is saved in the workstation's .runtime/pcoip.json
   (owner-only) and the PCoIP relay is started there, as Start PCoIP Relay does.
3. A ping over PCoIP.
4. Only then the studio transport is set to `pcoip`; on any failure it stays
   as it was. Afterwards Start PCoIP Relay on the workstation is enough; the
   relay is not needed again unless chosen (scripts/studio_transport.py relay).

    .venv/bin/python scripts/pcoip_bootstrap.py
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import pcoip  # noqa: E402
from houdini_session_tools.relay import call as relay_call  # noqa: E402

STUDIO = r'''
import sys
from pathlib import Path
try:
    import houdini_session_tools
    from houdini_session_tools import pcoip_agent
except ImportError:
    result = {'error': 'This workstation runs a Session Tools version without the PCoIP relay: click Update Session Tools there first.'}
else:
    previous = sys.modules.get('pcoip_mcp_bridge')
    if previous is not None and hasattr(previous, 'stop'):
        previous.stop()
    pcoip_agent.save_token(TOKEN)
    root = str(Path(houdini_session_tools.__file__).resolve().parents[1])
    status = pcoip_agent.start(root)
    result = {'running': status['running'], 'route': status['route'], 'agent': status['agent'],
              'stopped_previous_agent': previous is not None}
'''


def main():
    token = pcoip.token()
    print('1. Mac bridge token ready')
    response = relay_call('execute_python', code='TOKEN = %r\n' % token + STUDIO,
                          label='Start the PCoIP relay (Session Tools)', read_only=False, preserve_context=True)
    payload = response
    while isinstance(payload, dict) and 'result' in payload and 'running' not in payload and 'error' not in payload:
        payload = payload['result']
    if not isinstance(payload, dict) or 'error' in payload or not payload.get('running'):
        print('2. Workstation: failed:', json.dumps(payload, default=str)[:400])
        return 1
    print('2. Workstation: PCoIP relay started (agent %s, route %s%s)' % (
        payload['agent'], payload['route'], ', earlier agent stopped' if payload['stopped_previous_agent'] else ''))
    if not pcoip.link_up():
        print('3. No Rust PCoIP relay socket: connect the session with Sound > MCP Bridge on, then run this again')
        return 1
    started = time.monotonic()
    for attempt in range(3):
        try:
            pong = pcoip.ping(timeout=15)
            break
        except Exception as error:
            last = error
    else:
        print('3. No answer over PCoIP (%s). Check Uncompressed Audio and Use Microphone in Rust PCoIP.' % last)
        return 1
    print('3. Ping over PCoIP: %.2f s (agent %s, %s)' % (time.monotonic() - started, pong.get('agent'), pong.get('route')))
    pcoip.set_transport('pcoip')
    print('4. Studio transport: pcoip (switch back with scripts/studio_transport.py relay)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
