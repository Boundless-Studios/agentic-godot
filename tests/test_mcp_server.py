"""Tests for the MCP server inspect tool — JSON-or-text response handling."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("mcp")  # mcp_server requires the optional [mcp] extra

from godot_loop import mcp_server  # noqa: E402


class _FakeResponse:
    """Minimal stand-in for requests.Response — body is JSON-parsed iff valid."""

    def __init__(self, body: str, *, status_code: int = 200) -> None:
        self.text = body
        self._body = body
        self.status_code = status_code

    def json(self) -> object:
        return json.loads(self._body)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _patch_inspector(monkeypatch: pytest.MonkeyPatch, response: _FakeResponse) -> list[str]:
    """Stub _inspector_base + requests.get; return list capturing urls hit."""
    urls: list[str] = []

    def fake_get(url: str, timeout: float = 10.0) -> _FakeResponse:
        urls.append(url)
        return response

    monkeypatch.setattr(mcp_server, "_inspector_base", lambda: "http://127.0.0.1:9999")
    monkeypatch.setattr(mcp_server.requests, "get", fake_get)
    return urls


def test_inspect_returns_parsed_json(monkeypatch: pytest.MonkeyPatch) -> None:
    urls = _patch_inspector(monkeypatch, _FakeResponse('{"available": true, "cards": []}'))

    result = mcp_server._do_inspect("/cards")

    assert urls == ["http://127.0.0.1:9999/cards"]
    assert result == {"available": True, "cards": []}


def test_inspect_falls_back_to_text_on_non_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """/healthz returns 'ok\\n' — must not blow up the tool."""
    _patch_inspector(monkeypatch, _FakeResponse("ok\n"))

    assert mcp_server._do_inspect("/healthz") == {"text": "ok\n"}


def test_inspect_normalizes_endpoint_without_leading_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    urls = _patch_inspector(monkeypatch, _FakeResponse('{"ok": 1}'))

    mcp_server._do_inspect("scene")

    assert urls == ["http://127.0.0.1:9999/scene"]


# ---------------------------------------------------------------------------
# BOU-891: editor-less MCP harness — tests for the new tool surface.
# These tests are written FIRST (RED) and prove the tools wire to the right
# inspector routes / subprocess args before any implementation lands.
# ---------------------------------------------------------------------------


def test_press_button_hits_inspector_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """press_button(node_path=...) GETs /press_button?path=<urlencoded path>."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse('{"ok": true, "node": "/root/Main/Btn", "method": "signal"}'),
    )

    result = mcp_server.press_button(node_path="/root/Main/Btn")

    assert len(urls) == 1
    assert urls[0].startswith("http://127.0.0.1:9999/press_button")
    # NodePath must be URL-encoded so '/' survives as %2F
    assert "path=%2Froot%2FMain%2FBtn" in urls[0]
    assert result == {"ok": True, "node": "/root/Main/Btn", "method": "signal"}


def test_get_state_hits_state_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_state() GETs /state — the project-registered inspector provider."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse('{"available": true, "round": 2, "active_combatant_id": "c1"}'),
    )

    result = mcp_server.get_state()

    assert urls == ["http://127.0.0.1:9999/state"]
    assert result["round"] == 2
    assert result["active_combatant_id"] == "c1"


def test_get_scene_tree_hits_scene_tree_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_scene_tree() GETs /scene_tree — the new built-in route rooted at current_scene."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse('{"available": true, "root": {"name": "CombatScene", "type": "Node"}}'),
    )

    result = mcp_server.get_scene_tree()

    assert urls == ["http://127.0.0.1:9999/scene_tree"]
    assert result["root"]["name"] == "CombatScene"


def test_scene_accepts_explicit_depth(monkeypatch: pytest.MonkeyPatch) -> None:
    """scene(depth=N) forwards the recursion cap to the inspector."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse('{"available": true, "depth": 24, "root": {"name": "root"}}'),
    )

    result = mcp_server.scene(depth=24)

    assert urls == ["http://127.0.0.1:9999/scene?depth=24"]
    assert result["depth"] == 24


def test_get_scene_tree_accepts_explicit_depth(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_scene_tree(depth=N) forwards the recursion cap to the inspector."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse('{"available": true, "depth": 24, "root": {"name": "Main"}}'),
    )

    result = mcp_server.get_scene_tree(depth=24)

    assert urls == ["http://127.0.0.1:9999/scene_tree?depth=24"]
    assert result["depth"] == 24


def test_find_node_uses_deeper_default_scene_dump(monkeypatch: pytest.MonkeyPatch) -> None:
    """find_node() requests a scene dump deep enough for nested real-game UI."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse(
            json.dumps(
                {
                    "available": True,
                    "root": {
                        "name": "root",
                        "children": [
                            {
                                "name": "Start New Campaign",
                                "global_pos": {"x": 10, "y": 20},
                                "size": {"x": 80, "y": 30},
                            }
                        ],
                    },
                }
            ),
        ),
    )

    result = mcp_server.find_node("Start New Campaign")

    assert urls == ["http://127.0.0.1:9999/scene?depth=32"]
    assert result is not None
    assert result["center"] == {"x": 50.0, "y": 35.0}


def test_wait_for_route_returns_once_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    """wait_for_route polls until status==200, then returns ok=true."""
    monkeypatch.setattr(mcp_server, "_inspector_base", lambda: "http://127.0.0.1:9999")
    calls: list[str] = []

    # First two probes raise ConnectionError; third returns 200.
    responses = [
        ConnectionError("refused"),
        ConnectionError("refused"),
        _FakeResponse("ok\n"),
    ]

    def fake_get(url: str, timeout: float = 10.0) -> _FakeResponse:
        calls.append(url)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(mcp_server.requests, "get", fake_get)

    result = mcp_server.wait_for_route(
        path="/healthz",
        timeout_seconds=5.0,
        interval_seconds=0.01,
    )

    assert result["ok"] is True
    assert result["attempts"] >= 3
    assert all(u == "http://127.0.0.1:9999/healthz" for u in calls)


def test_wait_for_route_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """wait_for_route returns ok=false when the route never goes healthy."""
    monkeypatch.setattr(mcp_server, "_inspector_base", lambda: "http://127.0.0.1:9999")

    def always_fail(url: str, timeout: float = 10.0) -> _FakeResponse:
        raise ConnectionError("refused")

    monkeypatch.setattr(mcp_server.requests, "get", always_fail)

    result = mcp_server.wait_for_route(
        path="/state",
        timeout_seconds=0.1,
        interval_seconds=0.01,
    )

    assert result["ok"] is False
    assert result["attempts"] >= 1
    assert "last_error" in result or "last_status" in result


class _FakePopen:
    """Minimal subprocess.Popen stand-in used to verify the godot command line."""

    def __init__(self, argv: list[str], **_kwargs: object) -> None:
        self.argv = argv
        self.pid = 12345
        self._terminated = False
        self._wait_returns = 0

    def poll(self) -> int | None:
        return None if not self._terminated else self._wait_returns

    def terminate(self) -> None:
        self._terminated = True

    def kill(self) -> None:
        self._terminated = True

    def wait(self, timeout: float | None = None) -> int:
        self._terminated = True
        return self._wait_returns


def test_launch_runtime_invokes_godot_with_inspect_port_and_api_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """launch_runtime forks 'godot --path X -- --inspect-port=N --api-base=...' and waits for /healthz."""
    captured: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> _FakePopen:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _FakePopen(argv, **kwargs)

    monkeypatch.setattr(mcp_server.subprocess, "Popen", fake_popen)
    # /healthz becomes reachable immediately
    monkeypatch.setattr(
        mcp_server,
        "wait_for_route",
        lambda path, timeout_seconds=30.0, interval_seconds=0.2: {
            "ok": True,
            "elapsed_seconds": 0.01,
            "attempts": 1,
            "last_status": 200,
        },
    )

    result = mcp_server.launch_runtime(
        repo_path="/some/godot/project",
        api_base="http://127.0.0.1:8090",
        mode="combat",
        inspect_port=9876,
    )

    argv = captured["argv"]
    assert isinstance(argv, list)
    # First element is the godot binary (path or "godot")
    assert "godot" in argv[0] or argv[0].endswith("godot")
    assert "--path" in argv
    assert "/some/godot/project" in argv
    # Project-side args follow `--`
    sep = argv.index("--")
    project_args = argv[sep + 1 :]
    assert any(a.startswith("--inspect-port=") and a.endswith("9876") for a in project_args)
    assert any(a.startswith("--api-base=") for a in project_args)
    assert any(a.startswith("--mode=") and a.endswith("combat") for a in project_args)

    assert result["pid"] == 12345
    assert result["healthy"] is True
    assert result["inspect_port"] == 9876


def test_launch_runtime_pre_dash_args_go_before_double_dash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pre_dash_args must land BEFORE `--` so Godot consumes them, not the project."""
    captured: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> _FakePopen:
        captured["argv"] = argv
        return _FakePopen(argv, **kwargs)

    monkeypatch.setattr(mcp_server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        mcp_server,
        "wait_for_route",
        lambda path, timeout_seconds=30.0, interval_seconds=0.2: {
            "ok": True, "elapsed_seconds": 0.0, "attempts": 1, "last_status": 200,
        },
    )

    mcp_server.launch_runtime(
        repo_path="/x",
        inspect_port=9000,
        pre_dash_args=["--script", "smoke.gd"],
    )

    argv = captured["argv"]
    assert isinstance(argv, list)
    sep = argv.index("--")
    pre = argv[:sep]
    post = argv[sep + 1:]
    assert "--script" in pre
    assert "smoke.gd" in pre
    # And --inspect-port stays on the project side.
    assert any(a.startswith("--inspect-port=") for a in post)
    assert not any(a.startswith("--inspect-port=") for a in pre)


def test_kill_runtime_terminates_launched_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """kill_runtime terminates the previously-launched process."""
    fake = _FakePopen(["godot", "--path", "/x"], )

    def fake_popen(argv: list[str], **kwargs: object) -> _FakePopen:
        return fake

    monkeypatch.setattr(mcp_server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        mcp_server,
        "wait_for_route",
        lambda path, timeout_seconds=30.0, interval_seconds=0.2: {
            "ok": True, "elapsed_seconds": 0.0, "attempts": 1, "last_status": 200,
        },
    )

    mcp_server.launch_runtime(repo_path="/x", inspect_port=9999)
    result = mcp_server.kill_runtime()

    assert fake._terminated is True
    assert result["ok"] is True
    assert result["pid"] == 12345


# ---------------------------------------------------------------------------
# feat/signal-emit-node-properties — signal_emit + node_properties + first-class
# launch_runtime args (access_token / target_campaign_id).
# ---------------------------------------------------------------------------


def _patch_inspector_post(
    monkeypatch: pytest.MonkeyPatch, response: _FakeResponse,
) -> list[tuple[str, dict]]:
    """Stub requests.post; return list capturing (url, json_payload) hits."""
    posts: list[tuple[str, dict]] = []

    def fake_post(url: str, json: dict, timeout: float = 5.0) -> _FakeResponse:
        posts.append((url, json))
        return response

    monkeypatch.setattr(mcp_server, "_inspector_base", lambda: "http://127.0.0.1:9999")
    monkeypatch.setattr(mcp_server.requests, "post", fake_post)
    return posts


def test_signal_emit_posts_path_signal_and_args(monkeypatch: pytest.MonkeyPatch) -> None:
    """signal_emit POSTs {path, signal, args} to /emit_signal."""
    posts = _patch_inspector_post(
        monkeypatch,
        _FakeResponse('{"ok": true, "path": "/root/Menu/Card", "signal": "selected", "args_count": 1}'),
    )

    result = mcp_server.signal_emit(
        node_path="/root/Menu/Card",
        signal_name="selected",
        args=["item-42"],
    )

    assert posts == [(
        "http://127.0.0.1:9999/emit_signal",
        {"path": "/root/Menu/Card", "signal": "selected", "args": ["item-42"]},
    )]
    assert result["ok"] is True
    assert result["signal"] == "selected"


def test_signal_emit_omitting_args_sends_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """signal_emit with no args still sends args=[] so the server has a stable shape."""
    posts = _patch_inspector_post(
        monkeypatch,
        _FakeResponse('{"ok": true, "args_count": 0}'),
    )

    mcp_server.signal_emit(node_path="/root/A/B", signal_name="ready")

    assert posts[0][1] == {"path": "/root/A/B", "signal": "ready", "args": []}


def test_node_properties_hits_inspector_route_with_path_and_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """node_properties GETs /node_properties?path=...&names=... with URL-encoded path."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse(
            '{"ok": true, "path": "/root/GameState", "type": "Node",'
            ' "properties": {"current_phase": "ready", "is_paused": false}}'
        ),
    )

    result = mcp_server.node_properties(
        node_path="/root/GameState",
        names=["current_phase", "is_paused"],
    )

    assert len(urls) == 1
    url = urls[0]
    assert url.startswith("http://127.0.0.1:9999/node_properties")
    assert "path=%2Froot%2FGameState" in url
    assert "names=current_phase%2Cis_paused" in url or "names=current_phase,is_paused" in url
    assert result["properties"]["current_phase"] == "ready"
    assert result["properties"]["is_paused"] is False


def test_node_properties_without_names_omits_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """node_properties(node_path=...) with no names sends names= (empty) so server returns all exports."""
    urls = _patch_inspector(
        monkeypatch,
        _FakeResponse('{"ok": true, "properties": {}}'),
    )

    mcp_server.node_properties(node_path="/root/Store")

    assert len(urls) == 1
    # Empty names param signals "all exported properties" to the server.
    assert "names=" in urls[0]


def test_launch_runtime_includes_access_token_when_provided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """access_token becomes --access-token=<value> after the `--` separator."""
    captured: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> _FakePopen:
        captured["argv"] = argv
        return _FakePopen(argv, **kwargs)

    monkeypatch.setattr(mcp_server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        mcp_server,
        "wait_for_route",
        lambda path, timeout_seconds=30.0, interval_seconds=0.2: {
            "ok": True, "elapsed_seconds": 0.0, "attempts": 1, "last_status": 200,
        },
    )

    mcp_server.launch_runtime(
        repo_path="/x",
        inspect_port=9000,
        access_token="eyJabc.def",
    )

    argv = captured["argv"]
    assert isinstance(argv, list)
    sep = argv.index("--")
    project_args = argv[sep + 1:]
    assert "--access-token=eyJabc.def" in project_args


def test_launch_runtime_omits_access_token_when_not_provided(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No access_token → --access-token flag absent from argv."""
    captured: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> _FakePopen:
        captured["argv"] = argv
        return _FakePopen(argv, **kwargs)

    monkeypatch.setattr(mcp_server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        mcp_server,
        "wait_for_route",
        lambda path, timeout_seconds=30.0, interval_seconds=0.2: {
            "ok": True, "elapsed_seconds": 0.0, "attempts": 1, "last_status": 200,
        },
    )

    mcp_server.launch_runtime(repo_path="/x", inspect_port=9000)

    argv = captured["argv"]
    assert not any(a.startswith("--access-token=") for a in argv)


# ---------------------------------------------------------------------------
# BOU-1636: text entry into LineEdit — type_text + key_press unicode passthrough.
# ---------------------------------------------------------------------------


def test_type_text_posts_one_key_pair_per_char_with_unicode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """type_text sends press+release per char, each carrying the char's codepoint."""
    posts = _patch_inspector_post(monkeypatch, _FakeResponse('{"ok": true}'))

    result = mcp_server.type_text("aB")

    # 2 chars × (press + release) = 4 posts, all to /input.
    assert [u for u, _ in posts] == ["http://127.0.0.1:9999/input"] * 4
    payloads = [p for _, p in posts]
    # 'a' → codepoint 97, pressed then released
    assert payloads[0] == {"type": "key", "keycode": 97, "unicode": 97, "pressed": True}
    assert payloads[1] == {"type": "key", "keycode": 97, "unicode": 97, "pressed": False}
    # 'B' → codepoint 66
    assert payloads[2] == {"type": "key", "keycode": 66, "unicode": 66, "pressed": True}
    assert payloads[3] == {"type": "key", "keycode": 66, "unicode": 66, "pressed": False}
    assert result == {"ok": True, "typed": "aB", "count": 2}


def test_type_text_sends_newline_as_enter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A '\\n' is sent as an Enter key (no unicode), not unicode 10 (which Godot drops)."""
    posts = _patch_inspector_post(monkeypatch, _FakeResponse('{"ok": true}'))

    mcp_server.type_text("a\nb")

    payloads = [p for _, p in posts]
    # 'a' press/release with unicode, then Enter press/release (no unicode), then 'b'.
    assert payloads[0] == {"type": "key", "keycode": 97, "unicode": 97, "pressed": True}
    assert payloads[2] == {"type": "key", "keycode": "Enter", "pressed": True}
    assert "unicode" not in payloads[2]
    assert payloads[3] == {"type": "key", "keycode": "Enter", "pressed": False}
    assert payloads[4] == {"type": "key", "keycode": 98, "unicode": 98, "pressed": True}


def test_type_text_sends_tab_as_tab_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A '\\t' is sent as a Tab key (no unicode); Godot drops unicode < 32."""
    posts = _patch_inspector_post(monkeypatch, _FakeResponse('{"ok": true}'))

    mcp_server.type_text("a\tb")

    payloads = [p for _, p in posts]
    assert payloads[0] == {"type": "key", "keycode": 97, "unicode": 97, "pressed": True}
    assert payloads[2] == {"type": "key", "keycode": "Tab", "pressed": True}
    assert "unicode" not in payloads[2]
    assert payloads[3] == {"type": "key", "keycode": "Tab", "pressed": False}
    assert payloads[4] == {"type": "key", "keycode": 98, "unicode": 98, "pressed": True}


def test_key_press_forwards_unicode_field(monkeypatch: pytest.MonkeyPatch) -> None:
    """key_press includes a `unicode` field so text controls can insert the char."""
    posts = _patch_inspector_post(monkeypatch, _FakeResponse('{"ok": true}'))

    mcp_server.key_press(keycode="A", unicode=97)

    # press + release both carry unicode=97.
    assert all(p["unicode"] == 97 for _, p in posts)
    assert posts[0][1]["pressed"] is True
    assert posts[1][1]["pressed"] is False


def test_key_press_defaults_unicode_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """Omitting unicode sends 0 so the runtime derives it from a printable keycode."""
    posts = _patch_inspector_post(monkeypatch, _FakeResponse('{"ok": true}'))

    mcp_server.key_press(keycode="Enter")

    assert all(p["unicode"] == 0 for _, p in posts)
