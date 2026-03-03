-- diagnose: explain why an entity isn't working.
-- Returns a structured diagnosis the agent can act on directly instead of guessing
-- from status codes.

global.actions.diagnose = function(player_index, x, y)
    local player = global.agent_characters[player_index]
    if not player or not player.valid then
        return game.table_to_json({ok=false, error="invalid player"})
    end

    local surface = player.surface
    local pos = {x=tonumber(x), y=tonumber(y)}

    -- Find entity at position (small radius for floating-point tolerance)
    local ents = surface.find_entities_filtered{
        area = {{pos.x-0.6, pos.y-0.6}, {pos.x+0.6, pos.y+0.6}},
        force = player.force
    }
    local e = nil
    for _, cand in ipairs(ents) do
        if cand.valid and cand.name ~= "character" and cand.name ~= "entity-ghost" then
            e = cand
            break
        end
    end
    if not e then
        return game.table_to_json({ok=false, error="no entity at position"})
    end

    local d = {
        ok = true,
        name = e.name,
        type = e.type,
        position = {x=e.position.x, y=e.position.y},
        status = e.status,
        status_name = "unknown",
        problems = {},
        fixes = {},
    }

    -- Status → name
    local s = e.status
    if s then
        for name, val in pairs(defines.entity_status) do
            if val == s then d.status_name = name; break end
        end
    end

    -- ── Electricity check ─────────────────────────────────────────
    if e.electric_buffer_size and e.electric_buffer_size > 0 then
        local connected = e.is_connected_to_electric_network()
        if not connected then
            table.insert(d.problems, "NOT_CONNECTED_TO_POWER_GRID")
            table.insert(d.fixes, "Place a medium-electric-pole within 3.5 tiles of this entity and connect it to an existing powered pole.")
        elseif e.energy == 0 then
            table.insert(d.problems, "CONNECTED_BUT_NO_POWER_FLOWING")
            table.insert(d.fixes, "Entity is on a grid with no generation. Check boilers (need fuel+water) and steam engines (need steam).")
        elseif s == defines.entity_status.low_power then
            table.insert(d.problems, "LOW_POWER")
            table.insert(d.fixes, "Grid is under-supplied. Add more boilers+steam engines or refuel existing boilers.")
        end
    end

    -- ── Fuel check (burner machines) ──────────────────────────────
    if e.burner then
        local fuel_inv = e.get_fuel_inventory()
        if fuel_inv and fuel_inv.is_empty() then
            table.insert(d.problems, "NO_FUEL")
            table.insert(d.fixes, "Insert coal or other fuel: insert_item(Prototype.Coal, entity, quantity=50)")
        end
    end

    -- ── Recipe check (assemblers) ─────────────────────────────────
    if e.type == "assembling-machine" then
        local recipe = e.get_recipe()
        if not recipe then
            table.insert(d.problems, "NO_RECIPE_SET")
            table.insert(d.fixes, "set_entity_recipe(entity, Prototype.YourTargetItem) or RecipeName.YourRecipe")
        else
            d.recipe = recipe.name
            -- Check ingredient shortage
            if s == defines.entity_status.item_ingredient_shortage or
               s == defines.entity_status.fluid_ingredient_shortage then
                local input_inv = e.get_inventory(defines.inventory.assembling_machine_input)
                local missing = {}
                for _, ing in pairs(recipe.ingredients) do
                    if ing.type == "item" then
                        local have = input_inv and input_inv.get_item_count(ing.name) or 0
                        if have < ing.amount then
                            table.insert(missing, ing.name .. " (need " .. ing.amount .. ", have " .. have .. ")")
                        end
                    else
                        -- fluid — check fluidboxes
                        local have = 0
                        for i=1,#e.fluidbox do
                            local fb = e.fluidbox[i]
                            if fb and fb.name == ing.name then have = have + fb.amount end
                        end
                        if have < ing.amount then
                            table.insert(missing, ing.name .. " FLUID (need " .. ing.amount .. ", have " .. math.floor(have) .. ")")
                        end
                    end
                end
                if #missing > 0 then
                    table.insert(d.problems, "MISSING_INGREDIENTS: " .. table.concat(missing, ", "))
                    table.insert(d.fixes, "Check inserters feeding this machine. If fluid missing, check pipe connections to the correct input port.")
                end
            end
            -- Output full
            if s == defines.entity_status.full_output or
               s == defines.entity_status.item_output_full then
                table.insert(d.problems, "OUTPUT_FULL")
                table.insert(d.fixes, "Add an output inserter to extract products, or connect a chest/belt to receive them.")
            end
        end
    end

    -- ── Fluid connectivity check (pipes, pumps, boilers, etc) ────
    if e.fluidbox and #e.fluidbox > 0 then
        d.fluid_status = {}
        for i=1,#e.fluidbox do
            local fb = e.fluidbox[i]
            local proto = e.fluidbox.get_prototype(i)
            local conn = e.fluidbox.get_connections(i)
            local filter = e.fluidbox.get_filter(i)
            local info = {
                index = i,
                fluid = fb and fb.name or "empty",
                amount = fb and math.floor(fb.amount) or 0,
                production_type = proto and proto.production_type or "?",
                connected_to = #conn,
                expected_fluid = filter and filter.name or nil,
            }
            table.insert(d.fluid_status, info)
            if proto and proto.production_type == "input" and not fb then
                table.insert(d.problems, "FLUID_INPUT_EMPTY at fluidbox " .. i ..
                    (filter and (" (expects " .. filter.name .. ")") or ""))
                if #conn == 0 then
                    table.insert(d.fixes, "Fluidbox " .. i .. " has NO pipe connected. Check connection point.")
                else
                    table.insert(d.fixes, "Pipe is connected but no fluid arriving. Check upstream source is producing " ..
                        (filter and filter.name or "the right fluid") .. ".")
                end
            end
        end
    end

    -- ── Inserter check ────────────────────────────────────────────
    if e.type == "inserter" then
        local pickup = surface.find_entities_filtered{
            area = {{e.pickup_position.x-0.5, e.pickup_position.y-0.5},
                    {e.pickup_position.x+0.5, e.pickup_position.y+0.5}},
            force = player.force
        }
        local drop = surface.find_entities_filtered{
            area = {{e.drop_position.x-0.5, e.drop_position.y-0.5},
                    {e.drop_position.x+0.5, e.drop_position.y+0.5}},
            force = player.force
        }
        d.inserter_info = {
            pickup_position = {x=e.pickup_position.x, y=e.pickup_position.y},
            drop_position = {x=e.drop_position.x, y=e.drop_position.y},
            pickup_target = (#pickup > 0 and pickup[1].valid and pickup[1].name) or "NOTHING",
            drop_target = (#drop > 0 and drop[1].valid and drop[1].name) or "NOTHING",
        }
        if d.inserter_info.pickup_target == "NOTHING" then
            table.insert(d.problems, "INSERTER_PICKUP_EMPTY")
            table.insert(d.fixes, "Nothing at pickup position " .. e.pickup_position.x .. "," .. e.pickup_position.y ..
                ". Rotate inserter or move source entity.")
        end
        if d.inserter_info.drop_target == "NOTHING" then
            table.insert(d.problems, "INSERTER_DROP_EMPTY")
            table.insert(d.fixes, "Nothing at drop position " .. e.drop_position.x .. "," .. e.drop_position.y ..
                ". Rotate inserter or move target entity.")
        end
    end

    -- ── Mining drill check ────────────────────────────────────────
    if e.type == "mining-drill" then
        if e.mining_target == nil then
            table.insert(d.problems, "NO_ORE_UNDER_DRILL")
            table.insert(d.fixes, "Drill not positioned over a resource patch. Use nearest(Resource.X) to find ore.")
        end
        if s == defines.entity_status.waiting_for_space_in_destination then
            table.insert(d.problems, "DRILL_OUTPUT_BLOCKED")
            table.insert(d.fixes, "Drop position " .. e.drop_position.x .. "," .. e.drop_position.y ..
                " is blocked or full. Add/empty a belt or chest there.")
        end
    end

    -- ── Oil refinery / chemical plant fluid output check ─────────
    if (e.type == "assembling-machine" or e.name == "oil-refinery") and
       s == defines.entity_status.full_output then
        local blocked_outputs = {}
        for i=1,#e.fluidbox do
            local fb = e.fluidbox[i]
            local proto = e.fluidbox.get_prototype(i)
            if proto and proto.production_type == "output" and fb then
                local cap = e.fluidbox.get_capacity(i)
                if fb.amount >= cap * 0.99 then
                    table.insert(blocked_outputs, fb.name .. " (" .. math.floor(fb.amount) .. "/" .. cap .. ")")
                end
            end
        end
        if #blocked_outputs > 0 then
            table.insert(d.problems, "FLUID_OUTPUT_FULL: " .. table.concat(blocked_outputs, ", "))
            table.insert(d.fixes, "Output fluid has nowhere to go. Add storage tanks or consumers. For oil refinery: crack excess light/heavy oil.")
        end
    end

    if #d.problems == 0 then
        table.insert(d.problems, "NO_OBVIOUS_PROBLEM (status=" .. d.status_name .. ")")
    end

    return game.table_to_json(d)
end
