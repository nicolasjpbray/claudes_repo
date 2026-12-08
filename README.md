# Minecraft Builder agent

A Claude Managed Agent that designs and generates custom **Minecraft Java Edition** builds,
terrain and maps. It writes a Python generator for each build, renders previews and reviews them
itself, revises, and then delivers:

| Format | Use it with |
|---|---|
| `.schem` | WorldEdit / FAWE / Axiom (`//schem load`, `//paste`) |
| `.litematic` | Litematica |
| `.nbt` structure | Structure blocks, `/place template` |
| `.mcfunction` / datapack `.zip` | Any world: `/function <ns>:build` |
| World save | The world you upload, returned with the build installed as a datapack |
| Live RCON build | Your running server: you approve every batch of commands |

Anthropic hosts the agent loop and a sandbox container for each session; nothing needs to run on
your side except the small runner script. Managed Agents is in **beta**. You pay for session
runtime on top of tokens, and session history is kept until you delete it.

## How it fits together

```
agents/minecraft-builder.md          agent config (Claude Opus 5.5, system prompt, tools)
environments/minecraft-builder.yaml  sandbox: Python + nbtlib, litemapy, pillow, numpy, opensimplex
skills/minecraft-build-kit/          skill loaded into every session
  SKILL.md                           workflow, formats, versions, design guidance
  scripts/mcbuild.py                 voxel toolkit + exporters + preview renderer
runner/run_build.py                  starts a session, streams progress, handles RCON, downloads files
runner/rcon.py                       RCON client (runs on YOUR machine; the password never enters the sandbox)
tests/                               offline tests (kit round-trips, RCON, event loop)
```

* **Graded deliverable by default.** The runner starts each session with an *outcome*: a starter
  rubric (`starter_rubric()` in `runner/run_build.py`) that an independent grader checks after each
  attempt; the agent keeps revising until the rubric passes or `--max-iterations` is reached. Tune
  the rubric to your own quality bar. `--chat` switches to a back-and-forth conversation.
* **Self-review.** The kit renders top / south / east / isometric views plus a slice-by-slice
  "blueprint" sheet, which the agent opens and critiques before finishing.
* **Safety rails.**
  - Sandbox networking is `limited`: only package registries are reachable, and web search and web fetch are off.
  - The sandbox's built-in tools use the `auto` permission policy. Anything the server can't judge is passed to you to approve.
  - RCON runs only on your machine. Every batch is shown to you first, and admin commands (`op`, `ban`, `stop`, `whitelist`, ...) are always refused.
  - Each session has a hard spend cap (`--budget`, default $15).

## Setup

1. **Credentials.** Run `ant auth login` (browser sign-in to a Claude Console account; this is
   separate from claude.ai), or set `ANTHROPIC_API_KEY`.
   If you drive this from Claude Code and it warns that its own `/login` is expiring or has ended,
   run `/login` first. Otherwise Claude Code may switch to this Console sign-in without asking,
   which sends the conversation to that Console organization and bills it there.
2. **Install** the [`ant` CLI](https://github.com/anthropics/anthropic-cli/releases) (1.30.0 or
   later) and the runner's dependency:
   ```sh
   pip install -r requirements.txt
   ```
3. **Create the agent, environment and skill** (once; re-run after you edit any of them):
   ```sh
   ant apply --dry-run -v agents/minecraft-builder.md environments/minecraft-builder.yaml   # review the plan
   ant apply agents/minecraft-builder.md environments/minecraft-builder.yaml                # create
   ```
   `ant apply` also uploads `skills/minecraft-build-kit` because the agent file references it.
   It writes the resource IDs to `claude-lock.json`; commit that file so later runs update the
   same agent instead of creating a new one. The runner reads the IDs from it, or from
   `MC_AGENT_ID` / `MC_ENVIRONMENT_ID`.

## Usage

```sh
# Schematic files
python runner/run_build.py "A two-storey spruce-and-cobblestone cottage, 15x13, with a fenced \
  flower garden and a lantern-lit porch" --formats schem,litematic --mc-version 1.21.4

# From a reference image, extending an existing schematic
python runner/run_build.py "Add a matching east wing to this manor, in the style of the photo" \
  --attach manor.schem --attach reference.jpg --formats schem

# Whole map, built into your world save as a datapack
python runner/run_build.py "Sky-island adventure map: 3 floating islands linked by a parkour \
  route, a start platform at 0 120 0, and a treasure vault on the last island" \
  --world ~/.minecraft/saves/SkyMap --formats world,datapack

# Live on your server (enable-rcon=true in server.properties)
MC_RCON_PASSWORD=... python runner/run_build.py \
  "Build a 9x9 market stall with its south-west corner at 120 70 -40, entrance facing east" \
  --rcon localhost:25575 --formats rcon

# Design it together
python runner/run_build.py --chat "Help me plan a medieval castle town"
```

Files land in `builds/<session_id>/`: the requested formats, `previews/`, a `*_manifest.json`,
the agent's generator script `build_<name>.py` (re-run it yourself to tweak parameters), and the
placement instructions are in the agent's final message. Each run prints a Console link so you can
watch the session live.

### Placing the outputs

* **.schem**: copy it to `plugins/WorldEdit/schematics/` (or `config/worldedit/schematics/`), then `//schem load <name>` and `//paste -a`.
* **.litematic**: copy it to `.minecraft/schematics/` and load it in Litematica.
* **Datapack zip**:
  1. Put it in `<world>/datapacks/` and run `/reload`.
  2. Stand at the build's minimum (north-west, bottom) corner.
  3. Run `/function <ns>:forceload_area`, then `/function <ns>:build`.
* **World zip**: unzip it into `.minecraft/saves/`, open the world, and run the build function as the agent's report describes.

## Versions

The kit knows data versions and pack formats for 1.20.1-1.21.8 (default **1.21.4**). For newer
releases, tell the agent the version's data version and datapack format, or add them to
`VERSIONS` in `skills/minecraft-build-kit/scripts/mcbuild.py` and run `ant apply` again.

## Customizing

* **Model / effort**: `model` in `agents/minecraft-builder.md` (`claude-opus-5-5`, effort `high`).
  Use `claude-fable-5-2` for very large, long-horizon map projects.
* **Web references**: web search and web fetch are off. To let the agent look up block lists or
  styles, set `web_fetch` / `web_search` to `enabled: true`. Under `limited` networking, also list
  the sites in the environment's `allowed_hosts` (for example `minecraft.wiki`) and in the tool's
  `allowed_domains`.
* **Big maps**: you can turn on `multiagent` workflows on the agent so that districts or islands
  are generated in parallel. Every helper agent uses tokens, so raise `--budget` to match.
* **Rubric**: edit `starter_rubric()` in the runner, for example to require a block-count limit, a
  palette, or redstone that works.

## Tests

```sh
pip install pytest nbtlib litemapy pillow numpy
python -m pytest -q tests
```

The tests run offline. They check that `.schem`, `.nbt` and `.litematic` exports read back to the
same blocks, that the `/fill` compression covers every block exactly once, datapack layout and
splitting, rotate/mirror property fixes, the RCON client against a fake server, the
command blocklist, and the runner's event loop.
