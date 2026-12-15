"""The machine-readable protocol (protocol/openskydive-protocol.v1.json) against
the Python brain and the Swift client. No sockets, no models, no OS input.

- the schema is valid and every example validates;
- the brain receives exactly the client-to-brain events and emits exactly the
  brain-to-client events, with keyword fields the spec knows;
- every text frame a fake dry-run session emits validates;
- Protocol.swift declares the same events, and its Codable fields agree with
  the spec (names, JSON types, and what may be missing or null).
"""

import ast
import asyncio
import json
import re
from io import BytesIO
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from PIL import Image

import openskydive
from openskydive.config import Config
from openskydive.server import session as session_mod
from openskydive.server.session import HEADER, MODES, Session

SPEC_NAME = "protocol/openskydive-protocol.v1.json"
C2B, B2C = "client-to-brain", "brain-to-client"


def repo_root() -> Path:
    for p in Path(__file__).resolve().parents:
        if (p / SPEC_NAME).is_file():
            return p
    raise AssertionError(f"{SPEC_NAME} not found above {__file__}")


ROOT = repo_root()
SPEC = json.loads((ROOT / SPEC_NAME).read_text(encoding="utf-8"))
DEFS = SPEC["$defs"]
VALIDATOR = Draft202012Validator(SPEC)
PKG = Path(openskydive.__file__).resolve().parent


def events(direction: str) -> dict[str, str]:
    """event name -> $defs name, for one direction."""
    out = {}
    for name, d in DEFS.items():
        if d.get("x-direction") == direction:
            for ev in d.get("x-events", []):
                out[ev] = name
    return out


def envelope(kind: str, data: dict) -> dict:
    env = {"type": kind, "data": data}
    if kind in events(B2C):
        env.update(id="evt_1", session="s_1", ts=0.5)
    return env


def errors(env: dict) -> list[str]:
    return [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in VALIDATOR.iter_errors(env)]


# ------------------------------------------------------------------ the spec itself
def test_schema_is_valid_and_examples_validate():
    Draft202012Validator.check_schema(SPEC)
    checked = 0
    for name, d in DEFS.items():
        part = Draft202012Validator({"$defs": DEFS, "$ref": f"#/$defs/{name}"})
        for example in d.get("examples", []):
            assert not list(part.iter_errors(example)), (name, example)
        for ev in d.get("x-events", []):
            for example in d.get("examples", []):
                assert not errors(envelope(ev, example)), (name, ev, errors(envelope(ev, example)))
                checked += 1
    assert checked >= 30


def test_envelope_enum_and_dispatch_cover_every_event_once():
    c2b, b2c = events(C2B), events(B2C)
    assert not set(c2b) & set(b2c)
    names = set(c2b) | set(b2c)
    assert set(DEFS["Envelope"]["properties"]["type"]["enum"]) == names
    routed: dict[str, str] = {}
    for rule in DEFS["Envelope"]["allOf"]:
        cond = rule["if"]["properties"]["type"]
        target = rule["then"]["properties"]["data"]["$ref"].rsplit("/", 1)[-1]
        for ev in cond.get("enum", [cond.get("const")]):
            assert ev not in routed, f"{ev} routed twice"
            routed[ev] = target
            brain = rule["then"].get("$ref") == "#/$defs/BrainEnvelope"
            assert brain == (ev in b2c), f"{ev}: BrainEnvelope only for brain-to-client events"
    assert routed == {**c2b, **b2c}


def test_bad_frames_are_rejected():
    assert errors(envelope("session.create", {"mode": "turbo", "modes": []}))
    assert errors(envelope("computer.commands", {"cmds": [{"line": "click 1 2"}]}))  # no cmd_id
    assert errors({"type": "say", "data": {"text": "hi"}})  # brain frames carry id, session, ts
    assert errors(
        envelope(
            "ax.elements",
            {
                "table": "t",
                "frame_seq": 1,
                "frame": [1, 1],
                "elements": [{"role": "button", "x": 0, "y": 0, "w": 1, "h": 1}] * 151,
            },
        )
    )
    assert errors({"type": "unknown.event", "data": {}})


def test_media_header_and_modes_match_the_brain():
    media = SPEC["x-media"]
    assert media["header_struct"] == HEADER.format
    assert media["header_bytes"] == HEADER.size
    assert set(SPEC["x-modes"]) == MODES
    assert SPEC["x-default-mode"] == "dry-run"


# ------------------------------------------------------------------ Python brain (static)
def _const(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def received_by_brain() -> set[str]:
    tree = ast.parse(Path(session_mod.__file__).read_text(encoding="utf-8"))
    got: set[str] = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "receive":
            for node in ast.walk(fn):
                if isinstance(node, ast.MatchValue) and _const(node.value):
                    got.add(node.value.value)
    hub = ast.parse((PKG / "server" / "__init__.py").read_text(encoding="utf-8"))
    for node in ast.walk(hub):
        if isinstance(node, ast.Compare) and any(_const(c) == "session.create" for c in node.comparators):
            got.add("session.create")
    return got


def emitted_by_brain() -> dict[str, list[tuple[str, set[str] | None]]]:
    """event -> [(where, keyword names or None when **kwargs hide them)]."""
    out: dict[str, list] = {}
    for path in sorted(PKG.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == "emit" and node.args:
                kind = _const(node.args[0])
            elif node.func.attr == "request" and len(node.args) >= 2:
                kind = _const(node.args[1])
            else:
                continue
            if kind is None:
                continue
            names = None if any(k.arg is None for k in node.keywords) else {k.arg for k in node.keywords}
            out.setdefault(kind, []).append((f"{path.relative_to(PKG)}:{node.lineno}", names))
    return out


def test_brain_receives_exactly_the_client_events():
    assert received_by_brain() == set(events(C2B))


def test_brain_emits_exactly_the_brain_events_with_known_fields():
    emitted = emitted_by_brain()
    assert set(emitted) == set(events(B2C))
    for kind, sites in emitted.items():
        schema = DEFS[events(B2C)[kind]]
        props, required = set(schema["properties"]), set(schema.get("required", []))
        for where, names in sites:
            if names is None:
                continue
            assert names <= props, f"{where}: {kind} sends {sorted(names - props)} not in the spec"
            assert required <= names, f"{where}: {kind} misses required {sorted(required - names)}"


# ------------------------------------------------------------------ Python brain (live, fake provider)
class FakeWS:
    """Collects what the brain sends; no network."""

    def __init__(self):
        self.text: list[dict] = []
        self.queue: asyncio.Queue = asyncio.Queue()

    async def send(self, msg):
        if isinstance(msg, str):
            event = json.loads(msg)
            self.text.append(event)
            await self.queue.put(event)


def jpeg(w=128, h=96, color="white") -> bytes:
    buf = BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG")
    return buf.getvalue()


async def client_says(s: Session, kind: str, sent: list, **data):
    env = {"type": kind, "id": f"evt_c{len(sent)}", "session": s.id, "ts": 0.1, "data": data}
    assert not errors(env), (kind, errors(env))
    sent.append(env)
    await s.receive(json.dumps(env))


async def drive(s: Session, ws: FakeWS, sent: list, done) -> None:
    """Answer the brain like a dry-run client until `done(event)`."""
    async with asyncio.timeout(15):
        while True:
            ev = await ws.queue.get()
            d = ev["data"]
            if ev["type"] == "computer.commands":
                results = [
                    dict(cmd_id=c["cmd_id"], ok=True, at=1.0, observed={"via": "dry-run", "planned": []})
                    for c in d["cmds"]
                ]
                await client_says(s, "computer.command.results", sent, results=results)
            elif ev["type"] == "confirm.request":
                await client_says(s, "confirm.reply", sent, confirm_id=d["confirm_id"], approved=False)
            elif ev["type"] == "ax.query":
                await client_says(s, "ax.result", sent, query_id=d["query_id"], app=None, elements=[])
            if done(ev):
                return


# A deleting combo the session's own gate confirms: cmd+delete (Move to
# Trash) under the macOS key names; on a Windows brain `delete` is forward
# delete, and Shift+Delete (permanent delete) is the one that asks.
DELETING_COMBOS = ("press cmd+delete", "press shift+del")


def confirmed_combo(session) -> str:
    from openskydive.commands import parse_line
    from openskydive.server.dispatch import WireGate

    gate = WireGate(session, None)
    for line in DELETING_COMBOS:
        verdict = gate.rule_check(parse_line(line))
        if verdict is not None and verdict.action == "confirm":
            return line
    raise AssertionError(f"the gate confirms none of {DELETING_COMBOS} on {gate.platform}")


@pytest.mark.parametrize("brain_os", ["darwin", "win32"])
def test_every_frame_of_a_fake_dry_run_session_validates(brain_os, monkeypatch):
    # Both key-name rules run on every host: the Windows one as a brain on
    # Windows sees it (key names and the gate follow the brain's OS when the
    # client names no platform).
    from types import SimpleNamespace

    from openskydive import platforms
    from openskydive.act import keys

    for module in (keys, platforms):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform=brain_os))
    used = []

    async def run():
        ws = FakeWS()
        s = Session(Config(provider="fake:demo", decider="fake", stt="fake:search"), ws)
        sent: list = []
        create = DEFS["SessionCreate"]["examples"][0]
        assert not errors(envelope("session.create", create))
        await s.create(create)
        s.media(HEADER.pack(1, 0.5, 17) + jpeg())
        await client_says(
            s, "media.frame.meta", sent, seq=17, width=128, height=96, display=1, scale=2.0, changed_rect=[]
        )
        await client_says(s, "client.state", sent, held=[], frontmost_app=None, pointer={"x": 10, "y": 10})
        await client_says(s, "input.text.append", sent, text="show me a dry run")
        await drive(s, ws, sent, lambda ev: ev["type"] == "task.updated" and ev["data"]["state"] in ("done", "stopped"))
        # A gated action in background mode for a target-bound client: confirm.request, then denial.
        # (Deleting asks; holding keys no longer does.)
        s.mode, s.modes, s.target_app = "background", {"dry-run", "background"}, "FixtureApp"
        used.append(confirmed_combo(s))
        work = asyncio.create_task(s.call("act", lines=[used[-1]]))
        await drive(s, ws, sent, lambda ev: ev["type"] == "confirm.request")
        await asyncio.wait_for(work, 15)
        await client_says(
            s,
            "ax.elements",
            sent,
            table="t1",
            frame_seq=17,
            frame=[128, 96],
            elements=[{"n": 1, "role": "button", "title": "Search", "x": 10, "y": 10, "w": 20, "h": 10}],
        )
        await client_says(s, "computer.input.nack", sent, scope="escape", cmd_ids=[], released=[])
        await s.close()
        return ws.text

    frames = asyncio.run(run())
    kinds = {f["type"] for f in frames}
    assert {
        "session.created",
        "computer.label.updated",
        "computer.commands",
        "task.updated",
        "say",
        "computer.safety.started",
        "computer.safety.finished",
        "clock.report",
        "confirm.request",
    } <= kinds
    bad = [(f["type"], errors(f)) for f in frames if errors(f)]
    assert not bad, bad
    assert used == [{"darwin": "press cmd+delete", "win32": "press shift+del"}[brain_os]], used


# ------------------------------------------------------------------ Swift client (static)
def swift_source() -> str:
    for rel in ("app/Sources/OpenSkydiveCore/Protocol.swift", "clients/macos/Sources/OpenSkydiveCore/Protocol.swift"):
        if (ROOT / rel).is_file():
            return (ROOT / rel).read_text(encoding="utf-8")
    pytest.skip("Swift client not in this checkout")


def swift_event_names(src: str) -> dict[str, set[str]]:
    body = src[src.index("public enum EventType") :]
    body = body[: body.index("\n}")]
    out = {C2B: set(), B2C: set()}
    direction = None
    for line in body.splitlines():
        if "// client -> brain" in line:
            direction = C2B
        elif "// brain -> client" in line:
            direction = B2C
        m = re.search(r'static let \w+ = "([^"]+)"', line)
        if m:
            out[direction].add(m.group(1))
    return out


def _blocks(src: str):
    """Yield (struct name, body text with nested blocks reduced to {})."""
    src = re.sub(r"(?m)\s//.*$", "", src)
    for m in re.finditer(r"public struct (\w+)[^{\n]*\{", src):
        i, depth, top = m.end(), 1, []
        while depth:
            ch = src[i]
            if ch == "{":
                depth += 1
                if depth == 2:
                    top.append("{}")
            elif ch == "}":
                depth -= 1
            elif depth == 1:
                top.append(ch)
            i += 1
        yield m.group(1), "".join(top)


def swift_structs(src: str) -> dict[str, dict[str, tuple[str, bool]]]:
    """struct -> field -> (Swift type without '?', optional). Computed properties skipped."""
    out = {}
    for name, body in _blocks(src):
        fields = {}
        for m in re.finditer(r"\bvar\s+(\w+)\s*:\s*([^\n;={]+?)\s*(\{\}|;|\n|$)", body):
            if m.group(3) == "{}":
                continue  # computed
            typ = m.group(2).strip()
            fields[m.group(1)] = (typ.rstrip("?"), typ.endswith("?"))
        out[name] = fields
    return out


SWIFT_JSON = {
    "String": "string",
    "Bool": "boolean",
    "Double": "number",
    "Int": "integer",
    "UInt32": "integer",
    "Int64": "integer",
    "NackScope": "string",
    "JSONValue": None,
}


def spec_types(prop: dict) -> set[str] | None:
    while "$ref" in prop:
        prop = DEFS[prop["$ref"].rsplit("/", 1)[-1]]
    if "enum" in prop:
        return {"string" if isinstance(v, str) else "null" for v in prop["enum"]}
    t = prop.get("type")
    if t is None:
        return None
    return {t} if isinstance(t, str) else set(t)


def compatible(swift: str, types: set[str] | None) -> bool:
    if types is None:
        return True
    if swift.startswith("["):
        return "array" in types
    js = SWIFT_JSON.get(swift, "object")
    if js is None:
        return True
    if js == "number":
        return bool({"number", "integer"} & types)
    return js in types


def test_swift_declares_the_same_events():
    names = swift_event_names(swift_source())
    assert names[C2B] == set(events(C2B))
    assert names[B2C] == set(events(B2C))


def test_swift_codable_fields_agree_with_the_spec():
    structs = swift_structs(swift_source())
    mapped = {d["x-swift"]: (n, d) for n, d in DEFS.items() if "x-swift" in d}
    assert len(mapped) >= 25
    for swift_name, (def_name, schema) in mapped.items():
        assert swift_name in structs, f"{swift_name} ({def_name}) missing from Protocol.swift"
        fields = structs[swift_name]
        props, required = schema["properties"], set(schema.get("required", []))
        for field, (typ, optional) in fields.items():
            assert field in props, f"{swift_name}.{field} is not in spec {def_name}"
            types = spec_types(props[field])
            assert compatible(typ, types), f"{swift_name}.{field}: Swift {typ} vs spec {types}"
            if schema["x-direction"] == B2C and not optional:
                # Swift fails to decode when a non-optional field is missing or null.
                assert field in required, f"{swift_name}.{field} is non-optional but optional in the spec"
                assert "null" not in (types or set()), f"{swift_name}.{field} is non-optional but the spec allows null"
        if schema["x-direction"] == C2B:
            always = {f for f, (_, opt) in fields.items() if not opt}
            assert required <= always, f"{swift_name} may omit required {sorted(required - always)}"
