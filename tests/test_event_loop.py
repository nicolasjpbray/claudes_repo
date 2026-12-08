"""Event-loop test with a mocked Managed Agents client (no network, no API key)."""
import os, sys
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "runner"))
import run_build


class FakeStream:
    def __init__(self, events): self.events = events
    def __enter__(self): return iter(self.events)
    def __exit__(self, *a): return False


class FakeClient:
    def __init__(self, events):
        self.sent = []
        ev = NS(stream=lambda session_id: FakeStream(events), send=lambda session_id, events: self.sent.extend(events),
                list=lambda session_id: [])
        self.beta = NS(sessions=NS(events=ev))


def test_drive_answers_tools_and_stops_on_idle():
    events = [
        NS(id="1", type="agent.message", content=[NS(type="text", text="Planning the tower...")]),
        NS(id="2", type="agent.custom_tool_use", name="rcon", input={"commands": ["list"], "purpose": "check"}),
        NS(id="3", type="agent.tool_use", name="bash", input={"command": "curl evil"}, evaluated_permission="ask"),
        NS(id="4", type="session.status_idle", stop_reason=NS(type="requires_action")),  # must NOT stop here
        NS(id="5", type="span.outcome_evaluation_end", iteration=0, result="satisfied", explanation="All criteria met"),
        NS(id="6", type="session.status_idle", stop_reason=NS(type="end_turn")),
        NS(id="7", type="agent.message", content=[NS(type="text", text="never reached")]),
    ]
    c = FakeClient(events)
    run_build.drive(c, "sesn_x", run_build.RconBridge(None), send_first=[{"type": "user.message"}])
    kinds = [e["type"] for e in c.sent]
    assert kinds == ["user.message", "user.custom_tool_result", "user.tool_confirmation"]
    assert c.sent[1]["is_error"] is True                      # no server connected
    if not sys.stdin.isatty():
        assert c.sent[2]["result"] == "deny"                  # unattended -> deny


if __name__ == "__main__":
    test_drive_answers_tools_and_stops_on_idle(); print("ok")
