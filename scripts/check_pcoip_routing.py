"""Offline check of the studio transport switch in client.py (2026-10-12), with
the loop check's stand-ins (Rust PCoIP socket, agent, bridge) and a recording
stand-in for the relay. Never touches .runtime.
- unset or `relay`: studio commands go by relay, as before;
- `pcoip`: never the relay; no PCoIP link, or an agent silent for 60 s that does
  not answer a ping, raises NotReady with nothing sent either way;
- the switch is read per command; connection='local' never uses either;
- request_status asks the transport a timed-out id went out on; in `pcoip` an
  unknown id is asked over PCoIP only (never the internet relay).

    python3 scripts/check_pcoip_routing.py
"""
import os
import queue
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_pcoip_loop as loop  # noqa: E402  (isolates every file in a temp folder)
from houdini_session_tools import client, pcoip as mac, pcoip_agent as agent_module, relay  # noqa: E402

RELAY = []


def relay_call(method, **params):
    RELAY.append(method)
    if params.get("relay_timeout"):
        error = TimeoutError("relay stand-in timed out")
        error.request_id = "relay-id-timeout"
        raise error
    return {"via": "relay", "method": method}


def relay_status(request_id):
    RELAY.append("request_status")
    return {"request_id": request_id, "status": "complete", "via": "relay"}


relay.call = relay_call
relay.request_status = relay_status


class Recorder:
    def __init__(self):
        self.chunks = queue.Queue()

    def read(self):
        try:
            return self.chunks.get(timeout=0.01)
        except queue.Empty:
            return b""

    def stop(self):
        pass


def not_ready(function, *args, **params):
    try:
        function(*args, **params)
    except mac.NotReady as error:
        return str(error)
    raise AssertionError("expected NotReady")


def main():
    loop.isolate()
    assert mac.transport() == "relay", "unset: the relay, as before"
    assert client.call_connection("studio", "edit", edits=[])["via"] == "relay" and RELAY == ["edit"]
    print("unset: studio by relay, as before")
    # Local never uses either transport (it fails here: no local Houdini).
    RELAY.clear()
    mac.set_transport("pcoip")
    try:
        client.call_connection("local", "get_context")
    except RuntimeError as error:
        assert "local" in str(error).lower() or "offline" in str(error).lower(), error
    assert not RELAY and not os.path.exists(mac.TX)
    print("connection='local': neither relay nor PCoIP")
    # pcoip, no link.
    message = not_ready(client.call_connection, "studio", "edit", edits=[])
    assert not RELAY and not os.path.exists(mac.TX)
    print("pcoip, no session: NotReady, nothing sent (%s...)" % message[:58])

    rec = Recorder()
    app = loop.App(rec, use_socket=True)
    agent = agent_module.Agent(mac.token(), bridge=loop.Bridge(), job_class=loop.Job, recorder=rec, player=app,
                               workdir=tempfile.mkdtemp(prefix="pcoip-routing-"))
    agent.start()
    try:
        # The app says it cannot send (the workstation is not recording): refused, nothing sent.
        app.return_state = "off not-started"
        message = not_ready(client.call_connection, "studio", "edit", edits=[])
        assert "not recording" in message and not RELAY and agent.counts["commands"] == 0, message
        print("pcoip, app reports return off: NotReady with its reason (%s...)" % message[:56])
        app.return_state = "on"
        assert client.call_connection("studio", "get_context")["method"] == "get_context"
        assert client.call_connection("studio", "edit", edits=[])["method"] == "edit" and not RELAY
        print("pcoip, session up: read and edit over PCoIP")
        mac.set_transport("relay")
        assert client.call_connection("studio", "get_context")["via"] == "relay"
        mac.set_transport("pcoip")
        assert client.call_connection("studio", "get_context")["method"] == "get_context"
        print("the switch applies to the next command")
        mac.set_transport("relay")
        try:
            client.call_connection("studio", "edit", relay_timeout=True)
        except TimeoutError:
            pass
        mac.set_transport("pcoip")
        RELAY.clear()
        assert client.request_status("relay-id-timeout", "studio")["via"] == "relay" and RELAY == ["request_status"]
        rid, _ = mac.submit("edit", {"edits": []})
        time.sleep(0.5)
        RELAY.clear()
        assert client.request_status(rid, "studio")["status"] in ("queued", "running", "complete")
        assert client.request_status("never-seen-0001", "studio")["status"] == "unknown" and not RELAY
        print("request_status: by the id's transport; unknown ids over PCoIP only in pcoip mode")
        agent.stop()
        os.utime(mac.AGENT, (time.time() - 120, time.time() - 120))
        RELAY.clear()
        message = not_ready(client.call_connection, "studio", "edit", edits=[])
        assert not RELAY and "not answering" in message, (RELAY, message)
        print("pcoip, agent silent: NotReady before sending (%s...)" % message[:50])
    finally:
        agent.stop()
    print("ok")


if __name__ == "__main__":
    main()
