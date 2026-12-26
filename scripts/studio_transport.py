"""Show or switch the studio transport: `pcoip` (the Rust PCoIP relay) or `relay`.

Applies to the next studio command without restarting anything; a command
already sent finishes on its transport.

    python3 scripts/studio_transport.py [pcoip|relay]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from houdini_session_tools import pcoip  # noqa: E402

if __name__ == '__main__':
    if sys.argv[1:] and sys.argv[1] not in pcoip.TRANSPORTS:
        print(__doc__)
        sys.exit(2)
    if sys.argv[1:]:
        pcoip.set_transport(sys.argv[1])
    heard = pcoip.last_heard()
    print(json.dumps({'transport': pcoip.transport(), 'pcoip_link': pcoip.link_up(),
                      'agent_last_heard_seconds': None if heard == float('inf') else round(heard, 1)}))
