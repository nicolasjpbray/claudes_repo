#!/usr/bin/env python3
"""Run the Minecraft Builder managed agent: start a session, stream progress, answer RCON tool
calls on this machine, and download the finished files.

Examples
  python runner/run_build.py "A cozy two-storey spruce cottage with a flower garden, 15x13" \
      --formats schem,litematic --mc-version 1.21.4

  python runner/run_build.py "Floating sky-island adventure map with 3 islands and a parkour route" \
      --world ~/.minecraft/saves/MyMap --formats datapack

  MC_RCON_PASSWORD=... python runner/run_build.py "Build a 9x9 market stall at 120 70 -40, facing east" \
      --rcon localhost:25575 --formats rcon

  python runner/run_build.py --chat "Let's design a castle together"      # conversational mode

Setup: `ant apply agents/minecraft-builder.md environments/minecraft-builder.yaml` once (see README).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import anthropic

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rcon import Rcon, RconError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "claude-lock.json"
FORMATS = {"schem", "litematic", "nbt", "mcfunction", "datapack", "world", "rcon"}
MAX_RCON_BATCH = 500
# Commands the runner never forwards, whatever the agent asks (matched on the first word).
FORBIDDEN_RCON = {"op", "deop", "ban", "ban-ip", "pardon", "pardon-ip", "whitelist", "stop", "kick",
                  "save-off", "reload", "transfer", "debug", "jfr", "perf"}


def parse_target(target: str) -> tuple[str, int]:
    host, _, port = target.rpartition(":") if ":" in target else (target, "", "")
    return host, int(port or 25575)


# ------------------------------------------------------------------------------------------------
# Config
# ------------------------------------------------------------------------------------------------

def load_ids() -> tuple[str, str]:
    agent_id = os.getenv("MC_AGENT_ID")
    env_id = os.getenv("MC_ENVIRONMENT_ID")
    if (not agent_id or not env_id) and LOCK.exists():
        res = json.loads(LOCK.read_text()).get("resources", {})
        agent_id = agent_id or res.get("./agents/minecraft-builder.md", {}).get("id")
        env_id = env_id or res.get("./environments/minecraft-builder.yaml", {}).get("id")
    if not agent_id or not env_id:
        sys.exit("No agent/environment IDs. Run `ant apply agents/minecraft-builder.md "
                 "environments/minecraft-builder.yaml` from the project root first, or set "
                 "MC_AGENT_ID and MC_ENVIRONMENT_ID.")
    return agent_id, env_id


def interactive() -> bool:
    return sys.stdin.isatty()


# ------------------------------------------------------------------------------------------------
# Inputs
# ------------------------------------------------------------------------------------------------

def upload_inputs(client: anthropic.Anthropic, attachments: list[str], world: str | None) -> tuple[list, list[str]]:
    """Upload reference files and an optional world save; return (resources, notes for the prompt)."""
    resources, notes = [], []
    for path in attachments:
        p = Path(path).expanduser()
        if not p.is_file():
            sys.exit(f"Attachment not found: {p}")
        with p.open("rb") as f:
            up = client.beta.files.upload(file=(p.name, f))
        resources.append({"type": "file", "file_id": up.id, "mount_path": f"/{p.name}"})
        notes.append(f"/mnt/session/uploads/{p.name}")
        print(f"  uploaded {p.name}")
    if world:
        w = Path(world).expanduser()
        if w.is_dir():
            if not (w / "level.dat").exists():
                sys.exit(f"{w} does not look like a world folder (no level.dat)")
            tmp = Path(tempfile.mkdtemp()) / f"{w.name}.zip"
            print(f"  zipping world {w.name} ...")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                for f in w.rglob("*"):
                    if f.is_file() and f.name != "session.lock":
                        zf.write(f, Path(w.name) / f.relative_to(w))
            w = tmp
        elif w.suffix != ".zip":
            sys.exit("--world must be a world folder or a .zip of one")
        with w.open("rb") as f:
            up = client.beta.files.upload(file=(w.name, f))
        resources.append({"type": "file", "file_id": up.id, "mount_path": f"/{w.name}"})
        notes.append(f"/mnt/session/uploads/{w.name} (world save, zipped)")
        print(f"  uploaded world {w.name}")
    return resources, notes


# ------------------------------------------------------------------------------------------------
# Kickoff
# ------------------------------------------------------------------------------------------------

def brief(prompt: str, formats: list[str], mc_version: str | None, inputs: list[str], rcon_on: bool) -> str:
    lines = [prompt.strip(), "", "Delivery details:"]
    lines.append(f"- Minecraft Java Edition version: {mc_version or 'not specified (use 1.21.4 and say so)'}")
    lines.append(f"- Output formats: {', '.join(formats)}")
    if inputs:
        lines.append("- Attached inputs: " + "; ".join(inputs))
    if "world" in formats:
        lines.append("- Return the edited world as /mnt/session/outputs/<world>_built.zip")
    if "rcon" in formats:
        lines.append("- Build it live on my server with the rcon tool" if rcon_on
                     else "- (rcon requested but no server is connected: deliver a datapack instead)")
    return "\n".join(lines)


def starter_rubric(formats: list[str], rcon_on: bool) -> str:
    """Starter rubric - tune the criteria to your own quality bar."""
    files = {
        "schem": "a Sponge `.schem` file",
        "litematic": "a `.litematic` file",
        "nbt": "a vanilla structure `.nbt` file",
        "mcfunction": "a `.mcfunction` file",
        "datapack": "a datapack `.zip` with `pack.mcmeta` and a `build` function",
        "world": "the world save zipped as `<world>_built.zip` with the build installed as a datapack in its `datapacks/` folder",
    }
    crit = [f"- `/mnt/session/outputs/` contains {files[f]}" for f in formats if f in files]
    if "rcon" in formats and rcon_on:
        crit.append("- The build was placed on the live server with the rcon tool, inside the agreed area, "
                    "and no RCON response reports an error that was left unfixed")
    crit += [
        "- The build matches every explicit requirement in the brief (size, style, features, materials); "
        "any requirement that could not be met is called out in the final report",
        "- Preview PNGs (top, south, east, iso, layers) exist in `/mnt/session/outputs/previews/` and were "
        "inspected; the final report mentions at least one issue found and fixed from them, or states none were found",
        "- `floating_blocks()` returns no unintended floating blocks; walls and roofs have no unintended holes",
        "- Every block id and block-state property is valid for the target Minecraft version",
        "- The design has depth and detail: no large flat single-block surfaces without trim, inset or texture variation",
        "- Interiors and paths are reachable on foot (doors, stairs or ladders at every level change)",
        "- The generator script `build_<name>.py` and `*_manifest.json` are in `/mnt/session/outputs/`",
        "- The final report gives dimensions, block count, palette, and step-by-step placement instructions for each file",
    ]
    return "# Minecraft build rubric (starter - tune the criteria)\n" + "\n".join(crit) + "\n"


# ------------------------------------------------------------------------------------------------
# Tool handling
# ------------------------------------------------------------------------------------------------

class RconBridge:
    def __init__(self, target: str | None):
        self.target = target
        self.approve_all = False

    def handle(self, tool_input: dict) -> tuple[str, bool]:
        """Return (result text, is_error)."""
        if not self.target:
            return "No Minecraft server is connected to this session. Deliver files instead.", True
        cmds = [str(c).strip().lstrip("/") for c in tool_input.get("commands", []) if str(c).strip()]
        purpose = tool_input.get("purpose", "")
        if not cmds:
            return "No commands given.", True
        if len(cmds) > MAX_RCON_BATCH:
            return f"Batch too large ({len(cmds)}); send at most {MAX_RCON_BATCH} commands per call.", True
        blocked = [c for c in cmds if c.split()[0].lower() in FORBIDDEN_RCON]
        if blocked:
            return f"Refused by the runner: these commands are not allowed: {blocked[:5]}", True

        print(f"\n\033[1m[rcon] {len(cmds)} command(s): {purpose}\033[0m")
        for c in cmds[:12]:
            print(f"    {c}")
        if len(cmds) > 12:
            print(f"    ... and {len(cmds) - 12} more")
        if not self.approve_all:
            if not interactive():
                return "The user is not available to approve RCON commands; nothing was sent.", True
            ans = input("  Send to server? [y]es / [n]o / [a]ll remaining batches / or type a reason to reject: ").strip()
            if ans.lower() in ("a", "all"):
                self.approve_all = True
            elif ans.lower() not in ("y", "yes"):
                reason = ans if ans.lower() not in ("n", "no", "") else "no reason given"
                return f"The user rejected this batch: {reason}", True

        host, port = parse_target(self.target)
        out, errors = [], 0
        try:
            with Rcon(host, port, os.getenv("MC_RCON_PASSWORD", "")) as r:
                for c in cmds:
                    try:
                        resp = r.command(c)
                    except RconError as e:
                        resp = f"ERROR: {e}"
                    if any(k in resp.lower() for k in ("unknown", "incorrect", "error", "expected", "invalid", "not loaded")):
                        errors += 1
                    out.append(f"> {c}\n{resp}")
                    time.sleep(0.005)
        except (OSError, RconError) as e:
            return f"Could not reach the server at {self.target}: {e}", True
        print(f"  sent {len(cmds)} command(s), {errors} with error-looking responses")
        text = "\n".join(out)
        if len(text) > 20_000:
            text = text[:20_000] + f"\n... (truncated; {errors} error-looking responses in total)"
        return text, False


def confirm_tool(event) -> bool:
    """A server-side tool call the auto policy could not judge. Ask the user; deny if unattended."""
    if not interactive():
        return False
    preview = json.dumps(event.input)[:400]
    ans = input(f"\n[approve] {event.name} {preview}\n  Allow? [y/N]: ").strip().lower()
    return ans in ("y", "yes")


# ------------------------------------------------------------------------------------------------
# Event loop
# ------------------------------------------------------------------------------------------------

def handle_event(client, session_id: str, event, rcon: RconBridge) -> None:
    t = event.type
    if t == "agent.message":
        for block in event.content:
            if block.type == "text":
                print(block.text, end="", flush=True)
        print()
    elif t == "agent.tool_use":
        summary = event.input.get("command") or event.input.get("file_path") or event.input.get("path") or ""
        print(f"\033[2m  [{event.name}] {str(summary)[:140]}\033[0m")
        if getattr(event, "evaluated_permission", None) == "ask":
            ok = confirm_tool(event)
            client.beta.sessions.events.send(session_id=session_id, events=[{
                "type": "user.tool_confirmation", "tool_use_id": event.id,
                "result": "allow" if ok else "deny",
                **({} if ok else {"deny_message": "The user did not approve this call."}),
            }])
    elif t == "agent.custom_tool_use":
        if event.name == "rcon":
            text, is_err = rcon.handle(event.input)
        else:
            text, is_err = f"Unknown tool {event.name}", True
        client.beta.sessions.events.send(session_id=session_id, events=[{
            "type": "user.custom_tool_result", "custom_tool_use_id": event.id,
            "content": [{"type": "text", "text": text}], "is_error": is_err,
        }])
    elif t == "span.outcome_evaluation_end":
        print(f"\n\033[1m[grader] iteration {event.iteration}: {event.result}\033[0m\n  {event.explanation[:600]}\n")
    elif t == "session.error":
        print(f"\n[session error] {getattr(event, 'error', event)}")


def is_done(event) -> bool:
    if event.type == "session.status_terminated":
        return True
    if event.type == "session.status_idle":
        reason = event.stop_reason.type
        if reason == "budget_reached":
            print("\n[budget] Session paused at its budget. Raise it in the Console or with sessions.update to continue.")
        return reason != "requires_action"
    return False


def drive(client, session_id: str, rcon: RconBridge, send_first: list | None = None) -> None:
    """Stream until the session is idle (not waiting on us). Reconnects without losing events."""
    seen: set[str] = set()
    first = True
    while True:
        try:
            with client.beta.sessions.events.stream(session_id=session_id) as stream:
                if first and send_first:
                    client.beta.sessions.events.send(session_id=session_id, events=send_first)
                if not first:  # catch up on what we missed while disconnected
                    for ev in client.beta.sessions.events.list(session_id=session_id):
                        if ev.id not in seen:
                            seen.add(ev.id)
                            handle_event(client, session_id, ev, rcon)
                first = False
                for ev in stream:
                    if ev.id not in seen:
                        seen.add(ev.id)
                        handle_event(client, session_id, ev, rcon)
                    if is_done(ev):
                        return
        except (anthropic.APIConnectionError, anthropic.APITimeoutError) as e:
            print(f"\n[stream dropped: {e.__class__.__name__}; reconnecting]")
            time.sleep(2)


def download_outputs(client, session_id: str, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for attempt in range(4):
        files = list(client.beta.files.list(scope_id=session_id, betas=["managed-agents-2026-04-01"]))
        if files:
            break
        time.sleep(2)
    saved = []
    for f in files:
        dest = out_dir / f.filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        client.beta.files.download(f.id).write_to_file(dest)
        saved.append(dest)
    return saved


# ------------------------------------------------------------------------------------------------
# Main
# ------------------------------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("prompt", nargs="?", help="What to build (or use --prompt-file)")
    ap.add_argument("--prompt-file")
    ap.add_argument("--formats", default="schem",
                    help=f"Comma-separated: {','.join(sorted(FORMATS))} (default: schem)")
    ap.add_argument("--mc-version", help="Minecraft Java version, e.g. 1.21.4")
    ap.add_argument("--attach", action="append", default=[], help="Reference image / schematic to upload (repeatable)")
    ap.add_argument("--world", help="World save folder or .zip to build into")
    ap.add_argument("--rcon", metavar="HOST:PORT", help="Live server for RCON builds (password from MC_RCON_PASSWORD)")
    ap.add_argument("--budget", type=float, default=15.0, help="Hard session spend cap in USD (default 15)")
    ap.add_argument("--max-iterations", type=int, default=4, help="Grader revision rounds (1-20, default 4)")
    ap.add_argument("--chat", action="store_true", help="Conversational mode instead of a graded deliverable")
    ap.add_argument("--out", default="builds", help="Where to save the outputs (default ./builds/<session>)")
    args = ap.parse_args()

    prompt = Path(args.prompt_file).read_text() if args.prompt_file else args.prompt
    if not prompt:
        ap.error("give a prompt or --prompt-file")
    formats = [f.strip() for f in args.formats.split(",") if f.strip()]
    bad = set(formats) - FORMATS
    if bad:
        ap.error(f"unknown formats: {', '.join(sorted(bad))}")
    if "world" in formats and not args.world:
        ap.error("--formats world needs --world PATH")
    if args.rcon and not os.getenv("MC_RCON_PASSWORD"):
        ap.error("set MC_RCON_PASSWORD for --rcon")
    if "rcon" in formats and not args.rcon:
        ap.error("--formats rcon needs --rcon HOST:PORT")

    client = anthropic.Anthropic()
    agent_id, env_id = load_ids()
    print("Preparing inputs ...")
    resources, inputs = upload_inputs(client, args.attach, args.world)

    session = client.beta.sessions.create(
        agent=agent_id,
        environment_id=env_id,
        title=prompt.strip().splitlines()[0][:80],
        resources=resources,
        budget={"type": "limit", "max_list_cost": {"amount": str(int(round(args.budget * 100))), "currency": "USD"}},
    )
    print(f"Session {session.id}\nWatch live: https://platform.claude.com/workspaces/default/sessions/{session.id}\n")

    rcon = RconBridge(args.rcon)
    if args.rcon:  # fail fast on a bad address/password before spending tokens
        try:
            with Rcon(*parse_target(args.rcon), os.environ["MC_RCON_PASSWORD"]) as r:
                print(f"RCON ok: {r.command('list')}")
        except (OSError, RconError) as e:
            sys.exit(f"RCON check failed: {e}")

    text = brief(prompt, formats, args.mc_version, inputs, bool(args.rcon))
    if args.chat:
        kickoff = [{"type": "user.message", "content": [{"type": "text", "text": text}]}]
    else:
        kickoff = [{"type": "user.define_outcome", "description": text,
                    "rubric": {"type": "text", "content": starter_rubric(formats, bool(args.rcon))},
                    "max_iterations": max(1, min(20, args.max_iterations))}]
    drive(client, session.id, rcon, send_first=kickoff)

    while args.chat and interactive():
        try:
            msg = input("\nyou> ").strip()
        except EOFError:
            break
        if not msg or msg.lower() in ("quit", "exit", "done"):
            break
        drive(client, session.id, rcon,
              send_first=[{"type": "user.message", "content": [{"type": "text", "text": msg}]}])

    out_dir = Path(args.out) / session.id
    saved = download_outputs(client, session.id, out_dir)
    if saved:
        print(f"\nSaved {len(saved)} file(s) to {out_dir}/")
        for p in saved:
            print(f"  {p.relative_to(out_dir)}")
    else:
        print("\nNo output files were produced. Open the session in the Console to see what happened.")
    s = client.beta.sessions.retrieve(session.id)
    usage = getattr(s, "usage", None)
    cost = getattr(usage, "list_cost", None) if usage is not None else None
    if cost is not None:
        print(f"Session list cost: ${int(cost.amount) / 100:.2f} {cost.currency}")


if __name__ == "__main__":
    main()
