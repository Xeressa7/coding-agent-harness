"""Which model providers are connected, as plain data (pure).

A provider is reached one of three ways: a browser login (ChatGPT), an API key (most of them) or
a local server (Ollama, LM Studio). This module only reads the state, never a key's value: the
window shows "connected" or not, and where the connection comes from.
"""

from dataclasses import dataclass

from openhood.llm.credentials import key_source
from openhood.llm.providers import PROVIDERS, Provider, readiness


@dataclass(frozen=True)
class Link:
    name: str
    label: str
    kind: str  # "login" | "key" | "local"
    ready: bool
    source: str  # "login" | "file" | "env" | "local" | "" (not connected)


def kind_of(provider: Provider) -> str:
    if provider.local:
        return "local"
    return "key" if provider.api_key_env else "login"


def link(provider: Provider) -> Link:
    kind = kind_of(provider)
    ready, _ = readiness(provider)
    if kind == "key" and provider.api_key_env:
        source = key_source(provider.api_key_env) or ""
    elif kind == "login":
        source = "login" if ready else ""
    else:
        source = "local"
    return Link(provider.name, provider.label, kind, ready, source)


def links() -> list[Link]:
    return [link(provider) for provider in PROVIDERS.values()]
