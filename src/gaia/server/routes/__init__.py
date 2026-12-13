"""FastAPI route modules."""

from . import (
    agents,
    audio,
    chat,
    dreaming,
    idle_cognition,
    kernel,
    memory,
    metacognition,
    models,
    organism,
    projects,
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
    agents.router,
    memory.router,
    organism.router,
    models.router,
    tools.router,
    workspaces.router,
    projects.router,
    security.router,
    self_model.router,
    metacognition.router,
    dreaming.router,
    idle_cognition.router,
    kernel.router,
]

__all__ = ["ROUTERS"]
