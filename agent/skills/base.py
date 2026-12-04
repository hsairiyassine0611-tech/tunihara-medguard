from abc import ABC, abstractmethod


class BaseAgentSkill(ABC):
    """A reusable unit of domain logic the agent's nodes call. Pure Python: no DB, no network, easy to test."""

    skill_name: str = ""

    @abstractmethod
    def execute(self, *args, **kwargs) -> dict:
        """Run the skill and return a JSON-serialisable dict (it is stored in the agent trace)."""
