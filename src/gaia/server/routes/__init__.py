"""FastAPI route modules."""

from . import (
    agents,
    audio,
    chat,
    documents,
    dreaming,
    idle_cognition,
    kernel,
    memory,
    metacognition,
    models,
    organism,
    research,
    security,
    self_model,
    tools,
    voice,
    workspaces,
)

ROUTERS = [
    chat.router,
    voice.router,
    audio.router,
    documents.router,
    agents.router,
    memory.router,
    organism.router,
    research.router,
    models.router,
    tools.router,
    workspaces.router,
    security.router,
    self_model.router,
    metacognition.router,
    dreaming.router,
    idle_cognition.router,
    kernel.router,
]

__all__ = ["ROUTERS"]
