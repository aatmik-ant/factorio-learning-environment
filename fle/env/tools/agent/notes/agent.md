# notes

Persistent scratchpad. Survives context compaction. Use this to remember your plan, key positions, and TODOs across hundreds of iterations.

## Why this exists

Your conversation history gets compacted when it grows large. The compaction summary might lose details like "the battery plant is at (82.5, 7.5)" or "I already tried connecting water at y=30 and it failed." Write those to `notes()` so you can always retrieve them.

## Usage

```python
# Read all notes (do this at start of complex steps)
print(notes())

# Append a note
notes("write", "Rocket silo placed at (100, 100)")
notes("write", "TODO: build speed-module assembler — need 500 for rocket control units")

# Rewrite all notes (useful for updating your master plan)
notes("replace", """
MASTER PLAN:
1. [DONE] Power + iron/copper smelting
2. [DONE] Oil refinery at (44.5, 44.5) — Advanced Oil Processing
3. [IN PROGRESS] Rocket fuel assemblers at (60, 50)
4. [TODO] Speed module assembler
5. [TODO] Feed silo, launch

KEY POSITIONS:
- Silo: (100, 100)
- Sulfuric acid tank: (75, 45)
- Main power grid poles: (18.5, 59.5) chain
""")

# Clear everything
notes("clear")
```

## Best practice

At the start of each step after a context reset (you'll notice — previous turns will be summarized), do:
```python
print("=== MY NOTES ===")
print(notes())
```
