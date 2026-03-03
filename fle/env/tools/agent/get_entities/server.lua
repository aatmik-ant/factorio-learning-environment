global.actions.get_entities = function(player_index, radius, entity_names_json, position_x, position_y)
    local player = global.agent_characters[player_index]
    -- Guard against dead/invalid player character
    if not player or not player.valid then
        -- Try to find any player character on the surface as fallback
        local s = game.surfaces[1]
        local chars = s.find_entities_filtered{name="character", force="player", limit=1}
        if #chars > 0 and chars[1].valid then
            player = chars[1]
            global.agent_characters[player_index] = player
        else
            -- Respawn at origin
            player = s.create_entity{name="character", position={0,0}, force="player"}
            global.agent_characters[player_index] = player
        end
    end
    local position
    if position_x and position_y then
        position = {x = tonumber(position_x), y = tonumber(position_y)}
    else
        position = player.position
    end

    radius = tonumber(radius) or 5
    local entity_names = game.json_to_table(entity_names_json) or {}
    local area = {
        {position.x - radius, position.y - radius},
        {position.x + radius, position.y + radius}
    }

    local filter = {}
    if entity_names and #entity_names > 0 then
        filter = {name = entity_names}
    end

    local entities

    if #entity_names > 0 then
        entities = player.surface.find_entities_filtered{area = area, force = player.force, filter=filter}
    else
        entities = player.surface.find_entities_filtered{area = area, force = player.force}
    end

    local result = {}
    for _, entity in ipairs(entities) do
        if entity.valid and entity.name ~= 'character' and entity.name ~= 'entity-ghost' then
            local ok, serialized = pcall(global.utils.serialize_entity, entity)
            if ok then
                table.insert(result, serialized)
            end
        end
    end
    return dump(result)
end