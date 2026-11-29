"""Catch tools that are registered but can never run.

`manage_triggers` raised `NameError` on **every** call and had never worked:
`_loom_bridge/registry.py` imported the three trigger *ToolSpecs* but not their
handler functions, while the wrappers in `build_tool_registry` called
`handle_trigger_info` / `handle_trigger` / `handle_delete_trigger` and were
registered in `_TOOL_TABLE`. Python resolves module globals lazily, so
`build_tool_registry` succeeded and the break surfaced only when the model
actually called one of them. `tests/test_trigger_tool.py` imports the handlers
*directly*, so it stayed green; and of the tests that call
`build_tool_registry`, none dispatches a `_TOOL_TABLE` entry.

The check is static, by design. Actually invoking every registered tool would
launch Chrome, shell out, write to the vault and block on HITL — so a smoke
test that dispatches them is not viable. Instead this walks the **bytecode** of
the nested wrappers and asserts that every name they load as a global is
resolvable. A handler imported in the enclosing scope compiles to a closure
load (`LOAD_DEREF`) and is invisible here; a missing one compiles to
`LOAD_GLOBAL` and is caught.

This is cheap insurance for any refactor that moves imports around.
"""

from __future__ import annotations

import builtins
import dis
import types

from nexus.agent._loom_bridge import registry as registry_mod


def _nested_codes(code: types.CodeType) -> list[types.CodeType]:
    """Every code object reachable from ``code``, including ``code`` itself."""
    out = [code]
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            out.extend(_nested_codes(const))
    return out


def test_registry_wrappers_have_no_unresolvable_globals() -> None:
    module_globals = vars(registry_mod)
    builtin_names = set(dir(builtins))

    offenders: list[str] = []
    for code in _nested_codes(registry_mod.build_tool_registry.__code__):
        for instr in dis.get_instructions(code):
            if instr.opname != "LOAD_GLOBAL":
                continue
            name = instr.argval
            if not isinstance(name, str):
                continue
            if name in module_globals or name in builtin_names:
                continue
            offenders.append(f"{code.co_name} -> {name}")

    assert not offenders, (
        "build_tool_registry loads names that resolve to nothing — these raise "
        "NameError when the model calls the tool. Usually a handler whose "
        "import line was never updated:\n  " + "\n  ".join(sorted(set(offenders)))
    )


def test_every_registered_handler_is_callable(tmp_path) -> None:
    """Each registered handler must expose loom's ToolHandler shape.

    Guards the other half of the contract: a spec registered against something
    that is not dispatchable at all. Built with a throwaway skills dir so this
    never touches the real ``~/.nexus``.
    """
    reg = registry_mod.build_tool_registry(
        skill_registry=_StubSkillRegistry(tmp_path / "skills"),
        handlers=registry_mod.AgentHandlers(),
    )
    table = getattr(reg, "_handlers", {})
    assert table, "build_tool_registry registered nothing"

    for name, handler in table.items():
        spec = getattr(handler, "tool", None)
        assert spec is not None, f"{name}: handler exposes no .tool spec"
        assert getattr(spec, "name", None) == name, (
            f"{name}: registered under a key that differs from spec.name "
            f"({spec.name!r}) — dispatch keys on spec.name, so one of them is dead"
        )
        assert callable(getattr(handler, "invoke", None)), (
            f"{name}: handler has no callable invoke()"
        )


class _StubSkillRegistry:
    """Minimal stand-in: build_tool_registry only reads these during setup.

    ``_dir`` is read by ``SkillManager.__init__`` (``skills/manager.py:34``),
    so it must be a real directory rather than a sentinel.
    """

    def __init__(self, skills_dir) -> None:  # noqa: ANN001 - test stub
        skills_dir.mkdir(parents=True, exist_ok=True)
        self._dir = skills_dir

    def descriptions(self) -> dict[str, str]:
        return {}

    def get(self, name: str):  # noqa: ANN201 - test stub
        return None

    def reload(self) -> None:
        return None

    @property
    def skills(self) -> dict:
        return {}
