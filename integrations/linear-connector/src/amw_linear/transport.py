"""GraphQL transport abstractions. Production wiring is out of Tranche 1 scope.

Unit tests inject :class:`RecordingTransport` and never open a network socket.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from .graphql import GraphQLRequest


class GraphQLTransport(Protocol):
    def execute(self, request: GraphQLRequest) -> dict[str, Any]:
        """Execute one GraphQL operation and return the parsed JSON body."""


@dataclass
class RecordingTransport:
    """In-memory transport for unit tests (zero network I/O)."""

    responses: list[dict[str, Any]] = field(default_factory=list)
    calls: list[GraphQLRequest] = field(default_factory=list)
    _index: int = 0

    def queue(self, response: dict[str, Any]) -> None:
        self.responses.append(response)

    def execute(self, request: GraphQLRequest) -> dict[str, Any]:
        self.calls.append(request)
        if self._index >= len(self.responses):
            raise RuntimeError("RecordingTransport has no queued response; refuse live network")
        response = self.responses[self._index]
        self._index += 1
        return response


@dataclass(frozen=True, slots=True)
class ForbiddenLiveTransport:
    """Hard fence: any execute attempt fails closed without network I/O."""

    def execute(self, request: GraphQLRequest) -> dict[str, Any]:
        raise RuntimeError(
            "live Linear GraphQL transport is disabled in this scaffold; "
            f"refused operation {request.operation_name}"
        )
