"""Layer permissions for one dispatch and render a worker's settings file.

Layers, lowest first: engine baseline → workspace → repo → profile (its `extends` chain applied). Every rule keeps
the layer it came from, so `foreman explain` can say why a rule is in force. Deny wins: a rule denied in any layer
is removed from allow and ask.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from importlib.resources import files

from .config import Workspace

KINDS = ("allow", "ask", "deny")
SHELLS = ("Bash", "PowerShell")


def baseline() -> dict:
    return tomllib.loads(files("foreman").joinpath("baseline.toml").read_text(encoding="utf-8"))


def expand(block: dict | None) -> dict[str, list[str]]:
    """A `permissions` table → {kind: [rules]}, with `<kind>_commands` expanded to every shell tool."""
    block = block or {}
    out: dict[str, list[str]] = {k: [] for k in KINDS}
    for kind in KINDS:
        for rule in block.get(kind, []):
            if rule not in out[kind]:
                out[kind].append(rule)
        for cmd in block.get(f"{kind}_commands", []):
            for shell in SHELLS:
                rule = f"{shell}({cmd})"
                if rule not in out[kind]:
                    out[kind].append(rule)
    return out


@dataclass
class Merged:
    rules: dict[str, list[tuple[str, str]]] = field(default_factory=lambda: {k: [] for k in KINDS})
    overridden: list[tuple[str, str, str]] = field(default_factory=list)  # (kind, rule, source) dropped by a deny

    def lists(self) -> dict[str, list[str]]:
        return {k: [r for r, _ in v] for k, v in self.rules.items()}


def layers(ws: Workspace, repo_name: str, profile_name: str | None = None) -> list[tuple[str, dict]]:
    repo = ws.repos[repo_name]
    profile_name = profile_name or repo.data.get("profile") or ws.default_profile
    prof = ws.resolved_profile(profile_name)
    chain = " < ".join(prof["_chain"])
    return [
        ("engine baseline", baseline().get("permissions", {})),
        ("workspace.toml", ws.data.get("permissions", {})),
        (f"repos/{repo_name}.toml", repo.data.get("permissions", {})),
        (f"profiles/{profile_name}.toml ({chain})", prof.get("permissions", {})),
    ]


def merge(stack: list[tuple[str, dict]]) -> Merged:
    m = Merged()
    seen: dict[str, set[str]] = {k: set() for k in KINDS}
    for source, block in stack:
        for kind, rules in expand(block).items():
            for rule in rules:
                if rule not in seen[kind]:
                    seen[kind].add(rule)
                    m.rules[kind].append((rule, source))
    denied = seen["deny"]
    for kind in ("allow", "ask"):
        kept = []
        for rule, source in m.rules[kind]:
            if rule in denied:
                m.overridden.append((kind, rule, source))
            else:
                kept.append((rule, source))
        m.rules[kind] = kept
    return m


def worker_settings(ws: Workspace, repo_name: str, profile_name: str | None = None,
                    task_id: str | None = None) -> dict:
    """The settings.json a worker is started with (`claude --settings <file>`)."""
    repo = ws.repos[repo_name]
    profile_name = profile_name or repo.data.get("profile") or ws.default_profile
    prof = ws.resolved_profile(profile_name)
    merged = merge(layers(ws, repo_name, profile_name))
    permissions: dict = {k: v for k, v in merged.lists().items() if v}
    if prof.get("permission_mode"):
        permissions["defaultMode"] = prof["permission_mode"]
    env = {
        "FOREMAN_ROLE": prof.get("role", "worker"),
        "FOREMAN_WORKSPACE": str(ws.root),
        "FOREMAN_REPO": repo_name,
        "FOREMAN_PROFILE": profile_name,
    }
    if task_id:
        env["FOREMAN_TASK"] = task_id
    env.update(repo.data.get("env", {}))
    settings: dict = {"permissions": permissions, "env": env}
    if prof.get("model"):
        settings["model"] = prof["model"]
    return settings
