"""Source adapters expose just the rows and destinations visible to the current principal."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    key: str
    label: str
    path: str = ""


@dataclass(frozen=True)
class Edge:
    module: str
    key: str
    title: str
    path: str
    reason: str
    targets: list[Target]
    version: object
    auto: bool = False
    reviewer: bool = False
    kind: str = "关联"
    native: bool = False
