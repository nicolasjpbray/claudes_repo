"""RCON client + runner bridge tests against an in-process fake server."""
import os, socket, struct, sys, threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "runner"))
from rcon import Rcon, RconError
import run_build


def fake_server(password="pw"):
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    received = []

    def recv_packet(c):
        n = struct.unpack("<i", c.recv(4))[0]
        data = b""
        while len(data) < n:
            data += c.recv(n - len(data))
        rid, t = struct.unpack("<ii", data[:8])
        return rid, t, data[8:-2].decode()

    def send_packet(c, rid, t, body):
        p = struct.pack("<ii", rid, t) + body.encode() + b"\0\0"
        c.sendall(struct.pack("<i", len(p)) + p)

    def run():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            rid, t, body = recv_packet(c)
            if body != password:
                send_packet(c, -1, 2, ""); c.close(); continue
            send_packet(c, rid, 2, "")
            try:
                while True:
                    rid, t, body = recv_packet(c)
                    received.append(body)
                    reply = "Unknown or incomplete command" if body.startswith("bogus") else f"ok:{body}"
                    send_packet(c, rid, 0, reply)
            except (struct.error, OSError):
                c.close()

    threading.Thread(target=run, daemon=True).start()
    return srv, received


def test_login_and_commands():
    srv, got = fake_server()
    with Rcon("127.0.0.1", srv.getsockname()[1], "pw") as r:
        assert r.command("/list") == "ok:list"
    assert got == ["list"]


def test_bad_password():
    srv, _ = fake_server()
    try:
        Rcon("127.0.0.1", srv.getsockname()[1], "nope").connect()
        assert False, "should fail"
    except RconError:
        pass


def test_bridge_blocks_dangerous_and_reports_errors(monkeypatch=None):
    srv, got = fake_server()
    os.environ["MC_RCON_PASSWORD"] = "pw"
    b = run_build.RconBridge(f"127.0.0.1:{srv.getsockname()[1]}")
    b.approve_all = True  # skip the interactive prompt
    text, err = b.handle({"commands": ["op Steve", "fill 0 0 0 1 1 1 stone"], "purpose": "x"})
    assert err and "not allowed" in text and got == []
    text, err = b.handle({"commands": ["stopsound @a", "fill 0 64 0 3 64 3 minecraft:stone", "bogus"], "purpose": "x"})
    assert not err and "ok:fill 0 64 0 3 64 3 minecraft:stone" in text and "Unknown" in text
    assert got == ["stopsound @a", "fill 0 64 0 3 64 3 minecraft:stone", "bogus"]


def test_bridge_without_server_and_unattended():
    t, e = run_build.RconBridge(None).handle({"commands": ["list"], "purpose": "x"})
    assert e and "No Minecraft server" in t
    b = run_build.RconBridge("127.0.0.1:1")  # not approve_all and stdin is not a tty under test
    if not sys.stdin.isatty():
        t, e = b.handle({"commands": ["list"], "purpose": "x"})
        assert e and "not available to approve" in t


def test_rubric_and_brief():
    r = run_build.starter_rubric(["schem", "datapack", "rcon"], rcon_on=True)
    assert ".schem" in r and "datapack" in r and "rcon tool" in r
    assert "1.21.4" in run_build.brief("castle", ["schem"], None, [], False)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
