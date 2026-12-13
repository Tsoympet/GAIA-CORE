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
    research,
    security,
    self_model,
    skills,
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
    research.router,
    models.router,
    tools.router,
    skills.router,
    workspaces.router,
    security.router,
    self_model.router,
    metacognition.router,
    dreaming.router,
    idle_cognition.router,
    kernel.router,
]

__all__ = ["ROUTERS"]
