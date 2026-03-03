import json
from typing import Union

from fle.env.entities import Position, Entity
from fle.env.tools import Tool


class Diagnose(Tool):
    def __init__(self, connection, game_state):
        super().__init__(connection, game_state)

    def __call__(self, target: Union[Position, Entity]) -> dict:
        """
        Diagnose why an entity isn't working. Returns structured problems + fixes.

        :param target: Position or Entity to diagnose
        :return: dict with keys:
            - problems: list of problem descriptions (e.g. "NO_RECIPE_SET", "MISSING_INGREDIENTS: iron-plate (need 5, have 0)")
            - fixes: list of actionable fix suggestions
            - status_name: human-readable entity status
            - fluid_status: per-fluidbox connectivity info (if applicable)
            - inserter_info: pickup/drop targets (if inserter)
        """
        if isinstance(target, Position):
            x, y = target.x, target.y
        elif hasattr(target, "position"):
            x, y = target.position.x, target.position.y
        else:
            raise ValueError("diagnose() needs a Position or an Entity with .position")

        response, _ = self.execute(self.player_index, x, y)

        if isinstance(response, str):
            try:
                return json.loads(response)
            except json.JSONDecodeError:
                return {"ok": False, "error": f"bad response: {response[:200]}"}
        return response
