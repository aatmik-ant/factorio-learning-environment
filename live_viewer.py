"""Live Factorio factory viewer — redesigned for actual debuggability.

Focus: make it obvious AT A GLANCE whether the run is progressing or stuck.

Key additions vs previous version:
- Iteration timeline bar (last 50 iters color-coded by success/error/throughput)
- Error log pane (all errors from recent iterations, not just last)
- Factory health score (working vs broken machines as a ratio)
- Recipe chain progress (which intermediates are flowing, which are 0)
- Token cost tracker (if eval log is accessible)
- Hot-reload of agent notes (so you see what Claude is remembering)
"""

import io
import json
import re
import struct
import socket
import time
import threading
from collections import deque
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

from PIL import Image, ImageDraw

# ── Shared state ─────────────────────────────────────────────────────
latest_image_bytes = None
latest_status = {
    "iteration": "?", "version": "?",
    "task_entity": "?", "quota": 0, "throughput": 0,
    "elapsed": "?", "entities": 0,
    "power_gen": None,
    "entity_statuses": {}, "production_in": {}, "production_out": {},
    "inventory": {},
}
latest_logs = {"response": "", "program": "", "observation": "", "raw_output": ""}
throughput_history = []   # [{iter, throughput, had_error}]
error_ring = deque(maxlen=20)  # recent errors with iter numbers
agent_notes = ""
token_stats = {"total_in": 0, "total_out": 0, "cache_read": 0, "cache_write": 0, "compactions": 0}
lock = threading.Lock()

RCON_PORT = 27000
RCON_PASS = "factorio"
LOG_DIR = Path(".fle/trajectory_logs")
# Task output logs — scan these for token stats
TASK_LOG_DIR = Path("/private/tmp/claude-502/-Users-aatmik-code-notebooks-factorio/tasks")


# Persistent RCON connection — reuse a single socket across all queries instead
# of opening ~12 new connections every 10s. Box64 (ARM emulation) can crash
# under heavy socket churn over long uptimes (see crash at 54k connections / 79h).
_rcon_sock = None
_rcon_lock = threading.Lock()
_rcon_req_id = 2

def _rcon_connect(host="127.0.0.1", port=RCON_PORT, password=RCON_PASS):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(5)
    sock.connect((host, port))
    _rcon_send(sock, 1, 3, password)
    _rcon_recv(sock)
    return sock

def rcon_command(cmd, host="127.0.0.1", port=RCON_PORT, password=RCON_PASS):
    global _rcon_sock, _rcon_req_id
    with _rcon_lock:
        for attempt in range(2):  # try once, reconnect on failure
            try:
                if _rcon_sock is None:
                    _rcon_sock = _rcon_connect(host, port, password)
                _rcon_req_id += 1
                _rcon_send(_rcon_sock, _rcon_req_id, 2, cmd)
                return _rcon_recv(_rcon_sock)
            except Exception as e:
                # Stale socket — close and retry once with fresh connection
                try:
                    if _rcon_sock:
                        _rcon_sock.close()
                except Exception:
                    pass
                _rcon_sock = None
                if attempt == 1:
                    return f"ERROR: {e}"
        return "ERROR: unreachable"


def _rcon_send(sock, req_id, pkt_type, body):
    payload = body.encode("utf-8") + b"\x00\x00"
    sock.sendall(struct.pack("<iii", len(payload) + 8, req_id, pkt_type) + payload)


def _rcon_recv(sock):
    header = b""
    while len(header) < 4:
        header += sock.recv(4 - len(header))
    (length,) = struct.unpack("<i", header)
    data = b""
    while len(data) < length:
        data += sock.recv(length - len(data))
    return data[8:-2].decode("utf-8", errors="replace")


# ── Grid renderer ────────────────────────────────────────────────────

CELL = 14
COLORS = {
    "iron-ore": (106, 135, 183), "copper-ore": (204, 113, 62), "coal": (40, 40, 40),
    "stone": (180, 160, 120), "crude-oil": (30, 30, 30), "water": (40, 90, 180),
    "character": (255, 220, 0),
    "electric-mining-drill": (100, 180, 255), "burner-mining-drill": (80, 140, 200),
    "stone-furnace": (160, 140, 100), "electric-furnace": (120, 120, 180),
    "steel-furnace": (140, 140, 140), "assembling-machine": (60, 160, 60),
    "boiler": (200, 80, 60), "steam-engine": (220, 180, 50),
    "offshore-pump": (60, 140, 200), "inserter": (220, 200, 60),
    "transport-belt": (210, 190, 50), "small-electric-pole": (140, 100, 60),
    "medium-electric-pole": (160, 120, 70), "big-electric-pole": (180, 140, 80),
    "pipe": (80, 80, 120), "wooden-chest": (140, 100, 40),
    "iron-chest": (140, 150, 160), "lab": (180, 180, 220), "radar": (60, 180, 60),
    "oil-refinery": (180, 100, 180), "chemical-plant": (140, 80, 160),
    "pumpjack": (100, 80, 60), "storage-tank": (100, 120, 140),
    "rocket-silo": (255, 100, 100),
}
RESOURCES = {"iron-ore", "copper-ore", "coal", "stone", "crude-oil"}
BG = (30, 30, 36)


def render_from_rcon():
    lua = '/silent-command local t={} local s=game.surfaces[1] local c={x=0,y=0} if global.agent_characters and global.agent_characters[1] and global.agent_characters[1].valid then c=global.agent_characters[1].position; table.insert(t,{name="character",x=math.floor(c.x),y=math.floor(c.y)}) end local ents=s.find_entities_filtered{area={{c.x-60,c.y-60},{c.x+60,c.y+60}}} for _,e in pairs(ents) do if e.valid then table.insert(t,{name=e.name,x=math.floor(e.position.x),y=math.floor(e.position.y)}) end end rcon.print(game.table_to_json(t))'
    raw = rcon_command(lua)
    if raw.startswith("ERROR") or not raw.strip():
        return None
    try:
        entities = json.loads(raw)
    except json.JSONDecodeError:
        return None

    if not entities:
        entities = []

    xs = [e["x"] for e in entities] if entities else [0]
    ys = [e["y"] for e in entities] if entities else [0]
    min_x, max_x = min(xs) - 2, max(xs) + 2
    min_y, max_y = min(ys) - 2, max(ys) + 2
    w, h = max_x - min_x + 1, max_y - min_y + 1
    img = Image.new("RGB", (w * CELL, h * CELL), BG)
    draw = ImageDraw.Draw(img)

    for gx in range(w + 1):
        draw.line([(gx * CELL, 0), (gx * CELL, h * CELL)], fill=(40, 40, 46))
    for gy in range(h + 1):
        draw.line([(0, gy * CELL), (w * CELL, gy * CELL)], fill=(40, 40, 46))

    building_count = 0
    for e in entities:
        px, py = (e["x"] - min_x) * CELL, (e["y"] - min_y) * CELL
        name = e["name"]
        color = next((c for k, c in COLORS.items() if k in name), (100, 100, 100))

        if name == "character":
            cx, cy = px + CELL // 2, py + CELL // 2
            draw.line([(cx - 5, cy), (cx + 5, cy)], fill=(255, 255, 0), width=2)
            draw.line([(cx, cy - 5), (cx, cy + 5)], fill=(255, 255, 0), width=2)
        elif name in RESOURCES:
            cx, cy = px + CELL // 2, py + CELL // 2
            draw.polygon([(cx, cy - 3), (cx + 3, cy), (cx, cy + 3), (cx - 3, cy)], fill=color)
        else:
            draw.rectangle([px + 1, py + 1, px + CELL - 2, py + CELL - 2], fill=color, outline=(200, 200, 200))
            building_count += 1

    with lock:
        latest_status["entities"] = building_count

    return img


def query_rcon_stats():
    """Power, entity statuses, and agent notes via RCON."""
    # Power generation
    lua_power = '/silent-command local s=game.surfaces[1] local gen=0 for _,e in pairs(s.find_entities_filtered{type={"generator","solar-panel"}}) do if e.valid and e.energy_generated_last_tick then gen=gen+e.energy_generated_last_tick end end rcon.print(gen)'
    raw = rcon_command(lua_power)
    power_gen = None
    try:
        if not raw.startswith("ERROR"):
            power_gen = float(raw.strip())
    except Exception:
        pass

    # Entity statuses
    lua_status = '/silent-command local s=game.surfaces[1] local counts={} for _,e in pairs(s.find_entities_filtered{type={"assembling-machine","mining-drill","furnace","chemical-plant","oil-refinery","pumpjack","boiler"}}) do if e.valid and e.status then local n=tostring(e.status) counts[n]=(counts[n] or 0)+1 end end rcon.print(game.table_to_json(counts))'
    raw_status = rcon_command(lua_status)
    statuses = {}
    try:
        if not raw_status.startswith("ERROR") and raw_status.strip():
            raw_counts = json.loads(raw_status)
            STATUS_NAMES = {
                "1": "working", "2": "normal", "3": "no_power", "4": "low_power",
                "5": "no_fuel", "12": "disabled_by_script", "13": "marked_for_deconstruction",
                "14": "no_recipe", "15": "no_ingredients", "19": "fluid_shortage",
                "20": "full_output", "21": "item_full", "22": "item_shortage",
                "23": "missing_fluid", "24": "missing_science", "25": "waiting_source",
                "26": "waiting_space", "27": "item_output_full", "28": "full_burnt",
                "36": "no_research", "37": "no_input_fluid", "38": "no_minable",
                "39": "low_input_fluid", "43": "not_connected", "44": "no_ammo",
            }
            for k, v in raw_counts.items():
                name = STATUS_NAMES.get(str(k), f"status_{k}")
                statuses[name] = v
    except Exception:
        pass

    # Total production stats — what's been made over the ENTIRE game
    # This is the "recipe chain progress" view. Key items for rocket launch:
    lua_prod = (
        '/silent-command local stats=game.forces.player.item_production_statistics '
        'local keys={"iron-plate","copper-plate","steel-plate","electronic-circuit","advanced-circuit",'
        '"processing-unit","plastic-bar","sulfur","battery","speed-module","low-density-structure",'
        '"rocket-fuel","rocket-control-unit","solar-panel","accumulator","radar","satellite",'
        '"solid-fuel","engine-unit","electric-engine-unit","flying-robot-frame",'
        '"utility-science-pack","space-science-pack"} '
        'local t={} for _,k in ipairs(keys) do local c=stats.get_output_count(k) if c>0 then t[k]=c end end '
        'rcon.print(game.table_to_json(t))'
    )
    raw_prod = rcon_command(lua_prod)
    totals = {}
    try:
        if not raw_prod.startswith("ERROR") and raw_prod.strip():
            totals = json.loads(raw_prod)
    except Exception:
        pass

    # Also fetch which recipes are set on assemblers — tells you what's being automated
    lua_recipes = (
        '/silent-command local s=game.surfaces[1] local counts={} '
        'for _,e in pairs(s.find_entities_filtered{type={"assembling-machine"}}) do '
        'if e.valid then local r=e.get_recipe() if r then counts[r.name]=(counts[r.name] or 0)+1 end end end '
        'rcon.print(game.table_to_json(counts))'
    )
    raw_recipes = rcon_command(lua_recipes)
    recipes = {}
    try:
        if not raw_recipes.startswith("ERROR") and raw_recipes.strip():
            recipes = json.loads(raw_recipes)
    except Exception:
        pass

    # Agent notes (the scratchpad)
    notes = ""
    try:
        raw_notes = rcon_command('/sc if global.agent_notes then local t={} for i,n in ipairs(global.agent_notes) do table.insert(t,i..". "..n) end rcon.print(table.concat(t,"\\n")) else rcon.print("") end')
        if not raw_notes.startswith("ERROR"):
            notes = raw_notes.strip()
    except Exception:
        pass

    with lock:
        if power_gen is not None:
            latest_status["power_gen"] = round(power_gen / 1000, 1)
        latest_status["entity_statuses"] = statuses
        global agent_notes
        agent_notes = notes
        latest_status["production_totals"] = totals
        latest_status["active_recipes"] = recipes


# ── Observation parsing ──────────────────────────────────────────────

def parse_observation(obs_text):
    data = {
        "throughput": 0, "task_entity": "?", "quota": 0,
        "elapsed": "?", "production_in": {}, "production_out": {},
        "raw_output": "", "inventory": {},
        "errors": [],  # extracted from raw output
        "rocket_parts": 0, "launch_count": 0,
    }

    m = re.search(r"- ([\w-]+) achieved throughput per 60 seconds: (\d+)", obs_text)
    if m:
        data["task_entity"] = m.group(1)
        data["throughput"] = int(m.group(2))

    m = re.search(r"- rocket_parts: (\d+)", obs_text)
    if m:
        data["rocket_parts"] = int(m.group(1))
    m = re.search(r"- launch_count: (\d+)", obs_text)
    if m:
        data["launch_count"] = int(m.group(1))

    m = re.search(r"produces (\d+) [\w-]+ per 60", obs_text)
    if m:
        data["quota"] = int(m.group(1))

    m = re.search(r"Elapsed Time: ([\d:]+)", obs_text)
    if m:
        data["elapsed"] = m.group(1)

    out_match = re.search(r"#### Outputs\n(.*?)(?=\n####|\n###|\Z)", obs_text, re.DOTALL)
    if out_match:
        for line in out_match.group(1).strip().split("\n"):
            m = re.match(r"- ([\w-]+): ([\d.]+)", line.strip())
            if m:
                data["production_out"][m.group(1)] = float(m.group(2))

    in_match = re.search(r"#### Inputs\n(.*?)(?=\n####|\n###|\Z)", obs_text, re.DOTALL)
    if in_match:
        for line in in_match.group(1).strip().split("\n"):
            m = re.match(r"- ([\w-]+): ([\d.]+)", line.strip())
            if m:
                data["production_in"][m.group(1)] = float(m.group(2))

    raw_match = re.search(r"### Raw Output\n```\n(.*?)\n```", obs_text, re.DOTALL)
    if raw_match:
        data["raw_output"] = raw_match.group(1).strip()
    else:
        raw_match = re.search(r"### Raw Output(.*?)$", obs_text, re.DOTALL)
        if raw_match:
            data["raw_output"] = raw_match.group(1).strip().strip("`").strip()

    # Extract errors from raw output
    for line in data["raw_output"].split("\n"):
        if re.search(r"Error|Exception|failed|FAILED|Could not", line, re.IGNORECASE):
            data["errors"].append(line.strip())

    inv_match = re.search(r"### Inventory\n(.*?)(?=\n###|\Z)", obs_text, re.DOTALL)
    if inv_match:
        for line in inv_match.group(1).strip().split("\n"):
            m = re.match(r"- ([\w-]+): (\d+)", line.strip())
            if m:
                data["inventory"][m.group(1)] = int(m.group(2))

    return data


# ── Watchers ─────────────────────────────────────────────────────────

def log_watcher():
    last_seen_iter = None
    last_seen_version = None
    while True:
        try:
            if LOG_DIR.exists():
                def vnum(p):
                    m = re.match(r"v(\d+)", p.name)
                    return int(m.group(1)) if m else -1
                versions = sorted(
                    [d for d in LOG_DIR.iterdir() if d.is_dir()],
                    key=vnum, reverse=True
                )
                if versions:
                    v = versions[0]
                    if v.name != last_seen_version:
                        last_seen_version = v.name
                        last_seen_iter = None
                        with lock:
                            throughput_history.clear()
                            error_ring.clear()
                        # Backfill
                        obs_files = sorted(v.glob("*_observation.txt"))
                        for of in obs_files:
                            m = re.search(r"iter(\d+)_observation", of.name)
                            if not m:
                                continue
                            it = int(m.group(1))
                            try:
                                od = parse_observation(of.read_text(errors="replace"))
                                with lock:
                                    throughput_history.append({
                                        "iter": it,
                                        "throughput": od["throughput"],
                                        "had_error": len(od["errors"]) > 0,
                                        "rocket_parts": od.get("rocket_parts", 0),
                                    })
                                    for err in od["errors"][:2]:
                                        error_ring.append({"iter": it, "err": err[:200]})
                            except Exception:
                                pass
                        with lock:
                            throughput_history.sort(key=lambda x: x["iter"])
                            if throughput_history:
                                last_seen_iter = f"{v.name}:{throughput_history[-1]['iter']}"

                    programs = sorted(v.glob("*_program.py"), key=lambda p: p.stat().st_mtime)
                    if programs:
                        latest_prog = programs[-1]
                        stem = latest_prog.stem
                        parts = stem.split("_")
                        iter_num = ""
                        agent = ""
                        for p in parts:
                            if p.startswith("iter"):
                                iter_num = p.replace("iter", "")
                            if p.startswith("agent"):
                                agent = p

                        prog_text = latest_prog.read_text(errors="replace")
                        resp_file = v / f"{agent}_iter{iter_num}_response.txt"
                        resp_text = resp_file.read_text(errors="replace") if resp_file.exists() else ""
                        obs_file = v / f"{agent}_iter{iter_num}_observation.txt"
                        obs_text = obs_file.read_text(errors="replace") if obs_file.exists() else ""

                        obs_data = parse_observation(obs_text)

                        iter_key = f"{v.name}:{iter_num}"
                        if iter_key != last_seen_iter and iter_num:
                            last_seen_iter = iter_key
                            try:
                                with lock:
                                    throughput_history.append({
                                        "iter": int(iter_num),
                                        "throughput": obs_data["throughput"],
                                        "had_error": len(obs_data["errors"]) > 0,
                                        "rocket_parts": obs_data.get("rocket_parts", 0),
                                    })
                                    if len(throughput_history) > 300:
                                        throughput_history.pop(0)
                                    for err in obs_data["errors"][:2]:
                                        error_ring.append({"iter": int(iter_num), "err": err[:200]})
                            except ValueError:
                                pass

                        with lock:
                            latest_status["iteration"] = iter_num
                            latest_status["version"] = v.name
                            latest_status["task_entity"] = obs_data["task_entity"]
                            latest_status["quota"] = obs_data["quota"]
                            latest_status["throughput"] = obs_data["throughput"]
                            latest_status["elapsed"] = obs_data["elapsed"]
                            latest_status["production_in"] = obs_data["production_in"]
                            latest_status["production_out"] = obs_data["production_out"]
                            latest_status["inventory"] = obs_data["inventory"]
                            latest_status["rocket_parts"] = obs_data.get("rocket_parts", 0)
                            latest_status["launch_count"] = obs_data.get("launch_count", 0)
                            latest_logs["program"] = prog_text
                            latest_logs["response"] = resp_text
                            latest_logs["observation"] = obs_text
                            latest_logs["raw_output"] = obs_data["raw_output"]
        except Exception:
            pass
        time.sleep(2)


def token_watcher():
    """Parse token usage from task output logs."""
    while True:
        try:
            if TASK_LOG_DIR.exists():
                # Find the eval log (the one with "Anthropic API" lines)
                # — multiple processes write .output files, we want the eval specifically.
                logs = sorted(TASK_LOG_DIR.glob("*.output"), key=lambda p: p.stat().st_mtime, reverse=True)
                text = ""
                for lf in logs[:5]:  # check 5 most recent
                    content = lf.read_text(errors="replace")
                    if "Anthropic API" in content:
                        text = content
                        break
                if text:
                    total_in = sum(int(m) for m in re.findall(r"(\d+)in/", text))
                    total_out = sum(int(m) for m in re.findall(r"in/(\d+)out", text))
                    cache_read = sum(int(m) for m in re.findall(r"cache_read=(\d+)", text))
                    cache_write = sum(int(m) for m in re.findall(r"cache_write=(\d+)", text))
                    compactions = text.count("COMPACTION fired")
                    with lock:
                        token_stats.update({
                            "total_in": total_in, "total_out": total_out,
                            "cache_read": cache_read, "cache_write": cache_write,
                            "compactions": compactions,
                        })
        except Exception:
            pass
        time.sleep(10)


def render_loop():
    global latest_image_bytes
    print("Starting render loop...", flush=True)
    while True:
        try:
            img = render_from_rcon()
            if img:
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                with lock:
                    latest_image_bytes = buf.getvalue()
        except Exception as e:
            print(f"Render error: {e}", flush=True)
        time.sleep(4)


def rcon_stats_loop():
    while True:
        try:
            query_rcon_stats()
        except Exception:
            pass
        time.sleep(5)


# ── HTTP server ──────────────────────────────────────────────────────

class ViewerHandler(SimpleHTTPRequestHandler):
    def handle_one_request(self):
        # Wrap to prevent BrokenPipeError (client disconnect mid-write) from
        # propagating and killing the server. Just drop the connection silently.
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE_HTML.encode())
        elif self.path == "/viewer.js":
            js_path = Path(__file__).parent / "viewer.js"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.end_headers()
            self.wfile.write(js_path.read_bytes())
        elif self.path.startswith("/snapshot.png"):
            with lock:
                img = latest_image_bytes
            if img:
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(img)
            else:
                self.send_response(503)
                self.end_headers()
        elif self.path == "/api/state":
            with lock:
                data = {
                    "status": latest_status.copy(),
                    "response": latest_logs["response"],
                    "program": latest_logs["program"],
                    "raw_output": latest_logs["raw_output"],
                    "history": list(throughput_history),
                    "errors": list(error_ring),
                    "notes": agent_notes,
                    "tokens": token_stats.copy(),
                }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass


PAGE_HTML = """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>Claude Plays Factorio</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body { background: #0d1117; font-family: 'SF Mono','Fira Code','Consolas',monospace;
           color: #c9d1d9; overflow: hidden; font-size: 12px; }

    /* ── Header ─────────────────────────────────────────────────── */
    header { background: #161b22; border-bottom: 1px solid #30363d; padding: 8px 16px;
             display: flex; align-items: center; gap: 14px; flex-wrap: wrap; height: 38px; }
    header h1 { color: #f5a623; font-size: 15px; white-space: nowrap; margin-right: 8px; }
    .badge { background: #1f6feb33; color: #58a6ff; padding: 2px 10px; border-radius: 12px;
             font-size: 11px; border: 1px solid #1f6feb55; }
    .stat { color: #8b949e; font-size: 11px; }
    .stat b { color: #f5a623; }
    .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%;
           background: #3fb950; margin-right: 4px; animation: pulse 2s infinite; }
    @keyframes pulse { 50% { opacity: 0.3; } }

    /* ── Timeline bar ───────────────────────────────────────────── */
    .timeline { background: #161b22; border-bottom: 1px solid #30363d; padding: 4px 16px;
                height: 30px; display: flex; align-items: center; gap: 8px; }
    .timeline-label { color: #8b949e; font-size: 10px; min-width: 60px; }
    .timeline-bar { flex: 1; display: flex; gap: 1px; height: 18px; align-items: flex-end; }
    .tick { flex: 1; min-width: 2px; border-radius: 1px; transition: height 0.2s; }
    .tick.ok { background: #2d3640; }
    .tick.produced { background: #3fb950; }
    .tick.error { background: #f85149; }
    .tick:hover { filter: brightness(1.5); }

    /* ── Layout: 4-column grid ──────────────────────────────────── */
    .layout { display: grid;
              grid-template-columns: 1.4fr 1fr 1fr 0.8fr;
              grid-template-rows: 1fr 1fr;
              height: calc(100vh - 68px); gap: 1px; background: #30363d; }

    .panel { background: #0d1117; display: flex; flex-direction: column; overflow: hidden; }
    .panel-header { background: #161b22; padding: 4px 10px; font-size: 10px; color: #8b949e;
                    border-bottom: 1px solid #30363d; font-weight: 600;
                    text-transform: uppercase; letter-spacing: 0.5px; flex-shrink: 0;
                    display: flex; align-items: center; justify-content: space-between; }
    .panel-body { flex: 1; overflow: auto; padding: 8px 10px; font-size: 11px;
                  line-height: 1.45; white-space: pre-wrap; word-wrap: break-word; }

    /* Column 1: Map (spans 2 rows) */
    .map-panel { grid-row: 1 / 3; grid-column: 1; }
    .map-panel .panel-body { display: flex; align-items: center; justify-content: center;
                             padding: 4px; }
    .map-panel img { max-width: 100%; max-height: 100%; image-rendering: pixelated;
                     border: 1px solid #30363d; }

    /* Column 2: Code (top) + Agent Output (bottom) */
    .code-panel { grid-row: 1; grid-column: 2; }
    .output-panel { grid-row: 2; grid-column: 2; }

    /* Column 3: Stats + Progress */
    .progress-panel { grid-row: 1; grid-column: 3; }
    .stats-panel { grid-row: 2; grid-column: 3; }

    /* Column 4: Production chain + Notes */
    .chain-panel { grid-row: 1; grid-column: 4; }
    .notes-panel { grid-row: 2; grid-column: 4; }

    /* ── Progress bar ───────────────────────────────────────────── */
    .progress-wrap { background: #21262d; border-radius: 4px; height: 20px; margin: 6px 0;
                     overflow: hidden; position: relative; }
    .progress-bar { background: linear-gradient(90deg, #3fb950, #58a6ff); height: 100%;
                    transition: width 0.3s ease; }
    .progress-label { position: absolute; top: 0; left: 0; width: 100%; height: 100%;
                      display: flex; align-items: center; justify-content: center;
                      font-size: 10px; color: #fff; font-weight: 600;
                      text-shadow: 0 0 3px #000; }
    .chart { width: 100%; height: 60px; border: 1px solid #30363d; border-radius: 3px;
             background: #161b22; margin-top: 4px; }

    /* ── Stat sections ──────────────────────────────────────────── */
    .stat-section { margin-bottom: 10px; }
    .stat-section h3 { color: #58a6ff; font-size: 10px; text-transform: uppercase;
                       letter-spacing: 0.5px; margin-bottom: 4px;
                       border-bottom: 1px solid #30363d; padding-bottom: 3px; }
    .stat-row { display: flex; justify-content: space-between; padding: 1px 0;
                font-size: 10px; }
    .stat-row .k { color: #8b949e; }
    .stat-row .v { color: #c9d1d9; font-weight: 600; }
    .stat-row .v.good { color: #3fb950; }
    .stat-row .v.warn { color: #d29922; }
    .stat-row .v.bad { color: #f85149; }

    /* ── Health indicator ───────────────────────────────────────── */
    .health-bar { display: flex; height: 14px; border-radius: 3px; overflow: hidden;
                  margin: 4px 0 8px 0; }
    .health-seg { transition: flex 0.3s; }
    .health-good { background: #3fb950; }
    .health-warn { background: #d29922; }
    .health-bad { background: #f85149; }

    /* ── Code + error styling ───────────────────────────────────── */
    .comment { color: #8b949e; }
    .keyword { color: #ff7b72; }
    .thinking { color: #8b949e; border-left: 2px solid #30363d; padding-left: 8px;
                margin-bottom: 6px; font-size: 10px; }
    .error-line { color: #f85149; background: #f8514915; padding: 0 3px;
                  border-radius: 2px; display: block; }
    .success-line { color: #3fb950; }
    .warn-line { color: #d29922; }

    /* Production chain items — show totals and whether automated */
    .chain-item { display: flex; justify-content: space-between; align-items: center;
                  padding: 2px 4px; font-size: 10px; border-radius: 2px; margin-bottom: 1px; }
    .chain-item.made { background: #3fb95010; }
    .chain-item.zero { opacity: 0.4; }
    .chain-item .name { color: #c9d1d9; }
    .chain-item .count { color: #3fb950; font-weight: 600; }
    .chain-item .auto-badge { color: #58a6ff; font-size: 8px; background: #1f6feb33;
                              padding: 0 4px; border-radius: 6px; margin-left: 4px; }

    .notes-content { font-size: 10px; color: #a5d6ff; white-space: pre-wrap;
                     font-family: inherit; }
    .notes-empty { color: #484f58; font-style: italic; }

    .token-line { font-size: 9px; color: #8b949e; margin-top: 6px; }
    .token-line b { color: #d29922; }

    /* Scrollbar */
    ::-webkit-scrollbar { width: 5px; }
    ::-webkit-scrollbar-track { background: transparent; }
    ::-webkit-scrollbar-thumb { background: #30363d; border-radius: 3px; }
    ::-webkit-scrollbar-thumb:hover { background: #484f58; }
  </style>
</head>
<body>
  <header>
    <h1>Claude Plays Factorio</h1>
    <span class="badge"><span class="dot"></span><span id="live">connecting</span></span>
    <span class="stat">Step <b id="iter">?</b></span>
    <span class="stat"><b id="task-name">?</b> <b id="hdr-throughput">0</b>/<b id="hdr-quota">?</b></span>
    <span class="stat" id="rocket-stat" style="display:none">rocket <b id="rocket-parts">0</b>/100 parts</span>
    <span class="stat">Buildings <b id="ents">0</b></span>
    <span class="stat">Elapsed <b id="hdr-elapsed">?</b></span>
    <span class="stat" id="version"></span>
  </header>

  <!-- Iteration timeline: color-coded recent activity -->
  <div class="timeline">
    <span class="timeline-label">Last 60 iters:</span>
    <div class="timeline-bar" id="timeline"></div>
  </div>

  <div class="layout">
    <!-- Column 1: Map -->
    <div class="panel map-panel">
      <div class="panel-header"><span>Factory Map</span></div>
      <div class="panel-body"><img id="map" src="/snapshot.png" /></div>
    </div>

    <!-- Column 2: Code + Output -->
    <div class="panel code-panel">
      <div class="panel-header"><span>Thinking &amp; Code</span><span id="code-iter" style="color:#58a6ff"></span></div>
      <div class="panel-body" id="code-panel">...</div>
    </div>
    <div class="panel output-panel">
      <div class="panel-header"><span>Agent Output (stdout)</span></div>
      <div class="panel-body observation" id="obs-panel">...</div>
    </div>

    <!-- Column 3: Progress + Stats -->
    <div class="panel progress-panel">
      <div class="panel-header"><span>Task Progress</span></div>
      <div class="panel-body">
        <div class="stat-section">
          <div class="stat-row"><span class="k">Target</span><span class="v" id="s-target">?</span></div>
          <div class="stat-row"><span class="k">Current / Quota</span><span class="v" id="s-throughput">0/0</span></div>
          <div class="progress-wrap">
            <div class="progress-bar" id="s-progress" style="width:0%"></div>
            <div class="progress-label" id="s-progress-label">0%</div>
          </div>
          <canvas class="chart" id="tp-chart" width="260" height="60"></canvas>
        </div>

        <div class="stat-section">
          <h3>Factory Health</h3>
          <div class="health-bar" id="health-bar">
            <div class="health-seg health-good" style="flex:1"></div>
          </div>
          <div id="entity-statuses"></div>
        </div>

        <div class="stat-section">
          <h3>Production /60s</h3>
          <div id="prod-out"><span class="k">nothing</span></div>
        </div>
      </div>
    </div>
    <div class="panel stats-panel">
      <div class="panel-header"><span>Token Cost</span></div>
      <div class="panel-body">
        <div class="stat-section">
          <div class="stat-row"><span class="k">Input tokens</span><span class="v" id="tok-in">0</span></div>
          <div class="stat-row"><span class="k">Output tokens</span><span class="v" id="tok-out">0</span></div>
          <div class="stat-row"><span class="k">Cache reads</span><span class="v good" id="tok-cache-r">0</span></div>
          <div class="stat-row"><span class="k">Cache writes</span><span class="v" id="tok-cache-w">0</span></div>
          <div class="stat-row"><span class="k">Compactions</span><span class="v" id="tok-compact">0</span></div>
        </div>

        <div class="stat-section">
          <h3>Inventory Highlights</h3>
          <div id="inv-items"><span class="k">empty</span></div>
        </div>

        <div class="stat-section">
          <h3>Power</h3>
          <div class="stat-row"><span class="k">Generation</span><span class="v" id="s-power">?</span></div>
        </div>
      </div>
    </div>

    <!-- Column 4: Production chain + Notes -->
    <div class="panel chain-panel">
      <div class="panel-header"><span>Items Produced (total)</span></div>
      <div class="panel-body" id="chain-list"></div>
    </div>
    <div class="panel notes-panel">
      <div class="panel-header"><span>Agent Notes (scratchpad)</span></div>
      <div class="panel-body">
        <div class="notes-content" id="notes-content"><span class="notes-empty">no notes yet</span></div>
      </div>
    </div>
  </div>

  <script src="/viewer.js"></script>
</body>
</html>"""


if __name__ == "__main__":
    threading.Thread(target=render_loop, daemon=True).start()
    threading.Thread(target=log_watcher, daemon=True).start()
    threading.Thread(target=rcon_stats_loop, daemon=True).start()
    threading.Thread(target=token_watcher, daemon=True).start()

    print("Waiting for first render...", flush=True)
    for _ in range(15):
        time.sleep(1)
        with lock:
            if latest_image_bytes:
                break

    port = 8080
    server = HTTPServer(("127.0.0.1", port), ViewerHandler)
    print(f"\n  >>> Live viewer: http://localhost:{port} <<<\n", flush=True)
    server.serve_forever()
