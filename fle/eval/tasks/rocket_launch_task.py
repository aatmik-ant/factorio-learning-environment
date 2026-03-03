"""
Rocket launch task — the ultimate Factorio challenge.

Success = launch a rocket with a satellite to produce space science packs.
Uses the throughput framework with space-science-pack as the target entity:
launching a rocket with a satellite produces 1000 space-science-packs at once,
so quota=1 means "launch one rocket".
"""

from typing import Any, Dict

from fle.env import FactorioInstance
from fle.commons.constants import REWARD_OVERRIDE_KEY
from fle.eval.tasks.throughput_task import ThroughputTask
from fle.env.utils.achievements import eval_program_with_achievements
from fle.agents import TaskResponse

# Rocket-ready starting inventory — generous materials but no pre-built intermediates.
# The challenge is the full production chain for rocket parts (100 each of rocket-fuel,
# rocket-control-unit, low-density-structure) plus the satellite.
ROCKET_LAUNCH_STARTING_INVENTORY = {
    # CRITICAL — listed first so it doesn't get truncated by slot limit
    "rocket-silo": 1,
    "assembling-machine-2": 30,
    "assembling-machine-3": 10,
    "oil-refinery": 5,
    "chemical-plant": 15,
    "pumpjack": 15,
    "storage-tank": 20,
    # Power
    "boiler": 4,
    "steam-engine": 8,
    "offshore-pump": 2,
    "coal": 500,
    # Mining & smelting (trim sizes to fit slots)
    "electric-mining-drill": 50,
    "electric-furnace": 30,
    "steel-furnace": 10,
    # Logistics
    "transport-belt": 500,
    "underground-belt": 100,
    "splitter": 50,
    "inserter": 100,
    "fast-inserter": 50,
    "long-handed-inserter": 50,
    "iron-chest": 30,
    "medium-electric-pole": 500,
    "big-electric-pole": 50,
    # Fluid handling
    "pipe": 500,
    "pipe-to-ground": 100,
    "pump": 10,
    # Agent must build:
    #   - 1000 rocket-fuel (10 solid-fuel + 10 light-oil each)
    #   - 1000 rocket-control-unit (1 processing-unit + 1 speed-module each)
    #   - 1000 low-density-structure (20 copper + 2 steel + 5 plastic each)
    #   - 1 satellite (accumulators + solar panels + processing units + LDS + radar + fuel)
}

ROCKET_INSTRUCTIONS = """Your goal is to launch a rocket into space.

A rocket launch requires:
1. Place the rocket-silo (you have 1 in inventory)
2. Feed it 100 rocket-parts (each part = 10 rocket-fuel + 10 rocket-control-unit + 10 low-density-structure)
3. Insert a satellite as payload (satellite = 100 accumulator + 5 low-density-structure + 100 processing-unit + 5 radar + 50 rocket-fuel + 100 solar-panel)
4. Call launch_rocket(silo) when silo status is WAITING_TO_LAUNCH_ROCKET

Launching with a satellite produces 1000 space-science-pack. This is the success condition.

Sub-components you'll need to automate:
- rocket-fuel (10 solid-fuel + 10 light-oil, made in assembling machine)
- rocket-control-unit (1 processing-unit + 1 speed-module)
- speed-module (5 advanced-circuit + 5 electronic-circuit)
- low-density-structure (20 copper-plate + 2 steel-plate + 5 plastic-bar)
- processing-unit (20 electronic-circuit + 2 advanced-circuit + 5 sulfuric-acid)
- Plus all the oil processing, circuits, batteries, etc.

This is the hardest task in Factorio. Plan carefully and build incrementally."""


class RocketLaunchTask(ThroughputTask):
    def __init__(
        self,
        trajectory_length,
        goal_description: str,
        task_key: str,
        throughput_entity,
        quota: int,
        holdout_wait_period: int,
        pre_holdout_wait_period: int = 0,
        agent_instructions=None,
    ):
        # Don't call super().__init__ because it uses LAB_PLAY inventory.
        # Instead, replicate with our custom inventory.
        from fle.eval.tasks import TaskABC
        full_goal = goal_description + f"\n{ROCKET_INSTRUCTIONS}"
        TaskABC.__init__(
            self,
            trajectory_length,
            starting_inventory=ROCKET_LAUNCH_STARTING_INVENTORY,
            goal_description=full_goal,
            task_key=task_key,
            all_technology_reserached=True,
            agent_instructions=agent_instructions,
        )
        self.throughput_entity = throughput_entity
        self.quota = quota
        self.holdout_wait_period = holdout_wait_period
        self.starting_game_state = None
        self.pre_holdout_wait_period = pre_holdout_wait_period
        self.throughput_key = (
            f"{throughput_entity} achieved throughput per {holdout_wait_period} seconds"
        )

    def verify(
        self, score: float, instance: FactorioInstance, step_statistics: Dict
    ) -> TaskResponse:
        """Check for rocket launch via space-science-pack production OR silo.launch_count.

        Also report rocket_parts progress so the agent knows how close it is.
        """
        # Run the standard throughput check (catches space-science-pack production)
        max_achieved_throughput = 0
        max_achievements = None
        while True:
            result_list, result, error, achievements = eval_program_with_achievements(
                program=f"sleep({self.holdout_wait_period})", instance=instance
            )
            if max_achievements is None:
                max_achievements = achievements
            dynamic_achievements = achievements["dynamic"]
            target_throughput = dynamic_achievements.get(self.throughput_entity, 0)
            if target_throughput > max_achieved_throughput:
                max_achieved_throughput = target_throughput
                max_achievements = achievements
            else:
                break

        # Query silo state for progress reporting. Use a separate one-shot RCON
        # socket instead of instance.rcon_client to avoid ClientBusy lock contention
        # (instance.rcon_client's lock can get stuck if a prior call timed out).
        rocket_parts = 0
        launch_count = 0
        try:
            import socket, struct
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(3)
            sock.connect((instance.address, instance.tcp_port))
            # auth
            pw = getattr(instance.rcon_client, '_password', 'factorio')
            payload = pw.encode() + b'\x00\x00'
            sock.sendall(struct.pack('<iii', len(payload)+8, 1, 3) + payload)
            hdr = b''
            while len(hdr) < 4: hdr += sock.recv(4-len(hdr))
            (ln,) = struct.unpack('<i', hdr)
            buf = b''
            while len(buf) < ln: buf += sock.recv(ln-len(buf))
            # command — use rockets_launched (reliable attribute) not products_finished
            cmd = ('/sc local s=game.surfaces[1] for _,e in pairs(s.find_entities_filtered{name="rocket-silo"}) do '
                   'if e.valid then rcon.print(e.rocket_parts .. "|" .. (e.products_finished or 0)) return end end '
                   'rcon.print("0|0")')
            payload = cmd.encode() + b'\x00\x00'
            sock.sendall(struct.pack('<iii', len(payload)+8, 2, 2) + payload)
            hdr = b''
            while len(hdr) < 4: hdr += sock.recv(4-len(hdr))
            (ln,) = struct.unpack('<i', hdr)
            buf = b''
            while len(buf) < ln: buf += sock.recv(ln-len(buf))
            resp = buf[8:-2].decode('utf-8', errors='replace')
            sock.close()
            if resp and '|' in resp:
                parts, launches = resp.strip().split('|')
                rocket_parts = int(parts)
                launch_count = int(launches)
        except Exception:
            pass

        success = max_achieved_throughput >= self.quota or launch_count > 0
        return TaskResponse(
            success=success,
            meta={
                self.throughput_key: max_achieved_throughput,
                REWARD_OVERRIDE_KEY: max(max_achieved_throughput, rocket_parts),
                "rocket_parts": rocket_parts,
                "launch_count": launch_count,
            },
        )

    def enhance_response_with_task_output(
        self, response: str, task_response: TaskResponse
    ) -> str:
        rocket_parts = task_response.meta.get("rocket_parts", 0)
        launch_count = task_response.meta.get("launch_count", 0)
        throughput = task_response.meta.get(self.throughput_key, 0)

        if launch_count > 0:
            response += f"\n\n🚀 ROCKET LAUNCHED! Launch count: {launch_count}. Task complete!"
        elif rocket_parts > 0:
            response += f"\n\nRocket silo progress: {rocket_parts}/100 rocket parts assembled."
        else:
            response += "\n\nNo rocket silo placed yet, or silo has 0 rocket parts."

        if throughput > 0:
            response += f"\n\nSpace science packs produced: {throughput}"

        return response

    def _to_dict(self) -> Dict[str, Any]:
        return {
            "task": self.goal_description,
            "throughput_entity": self.throughput_entity,
            "quota": self.quota,
            "trajectory_length": self.trajectory_length,
            "starting_inventory": self.starting_inventory,
            "initial_state": None,
        }
