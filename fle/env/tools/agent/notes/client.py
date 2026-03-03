from fle.env.tools import Tool


class Notes(Tool):
    def __init__(self, connection, game_state):
        super().__init__(connection, game_state)

    def __call__(self, action: str = "read", text: str = "") -> str:
        """
        Persistent scratchpad that survives context compaction.
        Stored in the game's global state so it persists across your entire session.

        :param action: "read" (default), "write", "replace", or "clear"
        :param text: text to write (for write/replace actions)
        :return: notes content (for read) or confirmation message

        Examples:
            notes()  # read all notes
            notes("write", "USP assemblers at y=31, x=-12.5/-5.5/7.5")
            notes("write", "TODO: route sulfuric acid to battery plant at (82.5, 7.5)")
            notes("replace", "NEW PLAN: 1) fix power, 2) build LDS line, 3) launch")
            notes("clear")
        """
        # slpp's lua.encode doesn't escape newlines/control chars — a literal \n in
        # the text would produce an unterminated Lua string, crashing the RCON parser
        # and potentially the whole Factorio server. Flatten to single lines.
        safe_text = (text or "").replace("\n", " | ").replace("\r", "").replace('"', "'")
        response, _ = self.execute(self.player_index, action, safe_text)
        return str(response)
