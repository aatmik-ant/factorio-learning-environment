-- notes: persistent scratchpad that survives context compaction.
-- Stored in global.agent_notes so it persists for the entire game session.

global.actions.notes = function(player_index, action, text)
    if global.agent_notes == nil then
        global.agent_notes = {}
    end

    if action == "read" then
        if #global.agent_notes == 0 then
            return "(notes empty)"
        end
        local lines = {}
        for i, note in ipairs(global.agent_notes) do
            table.insert(lines, i .. ". " .. note)
        end
        return table.concat(lines, "\n")

    elseif action == "write" then
        if text and text ~= "" then
            table.insert(global.agent_notes, text)
            return "wrote note #" .. #global.agent_notes

        end
        return "error: empty text"

    elseif action == "clear" then
        global.agent_notes = {}
        return "notes cleared"

    elseif action == "replace" then
        -- Replace all notes with single text block (useful for rewriting plan)
        global.agent_notes = {text or ""}
        return "notes replaced"

    else
        return "error: unknown action '" .. tostring(action) .. "'"
    end
end
