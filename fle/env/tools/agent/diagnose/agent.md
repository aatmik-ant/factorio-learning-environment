# diagnose

Diagnose why an entity isn't working. Returns structured problems and actionable fixes instead of forcing you to guess from status codes.

## Usage

```python
result = diagnose(entity_or_position)
print(result["problems"])  # ["MISSING_INGREDIENTS: iron-plate (need 5, have 0)"]
print(result["fixes"])     # ["Check inserters feeding this machine..."]
```

## What it checks

- **Power**: connected to grid? grid has generation? low power?
- **Fuel**: burner machines empty?
- **Recipe**: assembler has no recipe set?
- **Ingredients**: which specific items/fluids are missing, with counts
- **Output**: output full? which fluid outputs are backing up?
- **Fluids**: per-fluidbox connectivity, which fluid expected vs present
- **Inserters**: what's at pickup/drop positions (or NOTHING)
- **Drills**: ore under drill? drop position blocked?

## Example

```python
# Refinery showing FULL_OUTPUT but you can't figure out why
refinery = get_entity(Prototype.OilRefinery, Position(x=44.5, y=44.5))
d = diagnose(refinery)
for p in d["problems"]:
    print(p)
# FLUID_OUTPUT_FULL: light-oil (90/100)
# → Now you know exactly which output to drain
```
