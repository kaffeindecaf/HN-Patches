"""Canonical campaign, boundary, item, world-object, and modifier data for Kaffeins Patches.

Defines all 15 QA boundaries from CAMPAIGN-QA.md, progression prerequisites,
replicated objective items (including Act 1 Red Key), shared doors/locks/valves/
boards/switches/moving props, Fear Supermarket cart slots and required checkout set,
cutscene/transition barrier rules, player abilities, and Neighbor modifier bounds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Protocol, project, and target retail build metadata.
PROJECT_ID = "kaffeins-patches"
PROTOCOL_VERSION = "2.0.0"
SUPPORTED_PROTOCOLS: tuple[str, ...] = ("2.0.0", "1.0.0")
MOD_VERSION = "0.2.0"
TARGET_STEAM_APP_ID = 521890
TARGET_STEAM_BUILD_ID = "4340169"
DEFAULT_REGION = "global"
SUPPORTED_REGIONS: tuple[str, ...] = (
    "global",
    "na-east",
    "na-west",
    "eu-west",
    "eu-central",
    "ap-east",
    "sa",
    "lan",
)

# Valid acts selectable at session creation.
VALID_ACTS: tuple[int, ...] = (1, 2, 3)

# Canonical item lifecycle states. Visibility is derived purely from state + owner.
ITEM_STATES: tuple[str, ...] = (
    "world",
    "carried",
    "placed",
    "consumed",
    "hidden_story",
)

# Canonical Neighbor modifier safe bounds and presets.
NEIGHBOR_SPEED_PRESETS: dict[str, float] = {
    "slower": 0.75,
    "default": 1.0,
    "faster": 1.35,
}
NEIGHBOR_MODIFIER_BOUNDS: dict[str, tuple[float, float]] = {
    "speed_multiplier": (0.5, 2.0),
    "detection_range": (0.5, 2.0),
    "reaction_time": (0.5, 2.0),
    "chase_persistence": (0.5, 2.0),
}
DEFAULT_NEIGHBOR_MODIFIERS: dict[str, Any] = {
    "speed_preset": "default",
    "speed_multiplier": 1.0,
    "second_neighbor_enabled": False,
    "detection_range": 1.0,
    "reaction_time": 1.0,
    "chase_persistence": 1.0,
}

# Finale phase requirements.
FINALE_1_REQUIRED_HITS = 3
FINALE_2_REQUIRED_DEFENSE_PHASES = 4

# Fear Supermarket canonical cart configuration.
SUPERMARKET_CART_MAX_SLOTS = 8
SUPERMARKET_REQUIRED_ITEMS: frozenset[str] = frozenset(
    {
        "cart_milk",
        "cart_cereal",
        "cart_bread",
        "cart_soup",
        "cart_apple",
    }
)


@dataclass(frozen=True)
class AbilitySpec:
    ability_id: str
    name: str
    granted_by_boundary: str
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ability_id": self.ability_id,
            "name": self.name,
            "granted_by_boundary": self.granted_by_boundary,
            "description": self.description,
        }


ABILITY_SPECS: dict[str, AbilitySpec] = {
    "crouch_concealment": AbilitySpec(
        ability_id="crouch_concealment",
        name="Crouch Concealment",
        granted_by_boundary="F-MARKET",
        description="Crouching hides the player from the Neighbor and The Thing.",
    ),
    "shove": AbilitySpec(
        ability_id="shove",
        name="Shove",
        granted_by_boundary="F-SCHOOL",
        description="Push away the Neighbor to break free during Act 3 basement holds.",
    ),
    "double_jump": AbilitySpec(
        ability_id="double_jump",
        name="Double Jump",
        granted_by_boundary="F-DARK",
        description="Perform a second jump in mid-air to reach elevated ledges and Finale routes.",
    ),
}
VALID_ABILITIES: frozenset[str] = frozenset(ABILITY_SPECS.keys())


@dataclass(frozen=True)
class BoundarySpec:
    boundary_id: str
    act: int
    order: int
    title: str
    zone: str
    description: str
    default_objective: str
    safe_spawn: str
    prerequisites: tuple[str, ...] = ()
    required_abilities: tuple[str, ...] = ()
    grants_ability: str | None = None
    next_act: int | None = None
    next_boundary: str | None = None
    is_cutscene: bool = False
    is_minigame: bool = False
    trigger_rule: str = "first_trigger_commits_once"  # or "explicit_barrier"
    barrier_mode: str = "all_connected_ready"  # "all_connected_ready" | "first_trigger_sync_all" | "checkpoint_only"
    wait_timeout_seconds: float = 15.0
    late_join_policy: str = "immediate"  # "immediate" | "queue_until_complete"
    requires_story_neighbor_only: bool = True
    supports_second_neighbor: bool = False
    supports_personal_recovery: bool = True
    global_reset_only: bool = False
    irreversible: bool = True
    unlocks_objects: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "boundary_id": self.boundary_id,
            "act": self.act,
            "order": self.order,
            "title": self.title,
            "zone": self.zone,
            "description": self.description,
            "default_objective": self.default_objective,
            "safe_spawn": self.safe_spawn,
            "prerequisites": list(self.prerequisites),
            "required_abilities": list(self.required_abilities),
            "grants_ability": self.grants_ability,
            "next_act": self.next_act,
            "next_boundary": self.next_boundary,
            "is_cutscene": self.is_cutscene,
            "is_minigame": self.is_minigame,
            "trigger_rule": self.trigger_rule,
            "barrier_mode": self.barrier_mode,
            "wait_timeout_seconds": self.wait_timeout_seconds,
            "late_join_policy": self.late_join_policy,
            "requires_story_neighbor_only": self.requires_story_neighbor_only,
            "supports_second_neighbor": self.supports_second_neighbor,
            "supports_personal_recovery": self.supports_personal_recovery,
            "global_reset_only": self.global_reset_only,
            "irreversible": self.irreversible,
            "unlocks_objects": list(self.unlocks_objects),
        }


BOUNDARY_LIST: tuple[BoundarySpec, ...] = (
    BoundarySpec(
        boundary_id="A1-INTRO",
        act=1,
        order=1,
        title="Act 1 Intro",
        zone="act1_street",
        description="Ball chase, window incident, scripted capture, and return of control across the street.",
        default_objective="Investigate the Neighbor's house and locate the basement key.",
        safe_spawn="spawn_a1_street_home",
        prerequisites=(),
        next_boundary="A1-DOOR",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=15.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
    ),
    BoundarySpec(
        boundary_id="A1-DOOR",
        act=1,
        order=2,
        title="Act 1 Basement Door",
        zone="act1_house",
        description="Red key ownership and unlocking the basement entrance.",
        default_objective="Find the Red Key and unlock the basement door.",
        safe_spawn="spawn_a1_house_front",
        prerequisites=("A1-INTRO",),
        next_boundary="A1-BASE",
        is_cutscene=False,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="checkpoint_only",
        wait_timeout_seconds=10.0,
        late_join_policy="immediate",
        requires_story_neighbor_only=False,
        supports_second_neighbor=True,
        unlocks_objects=("door_a1_basement", "padlock_a1_basement"),
    ),
    BoundarySpec(
        boundary_id="A1-BASE",
        act=1,
        order=3,
        title="Act 1 Basement Entry",
        zone="act1_basement",
        description="Initial basement entry and the washing-machine passage into the deeper rooms.",
        default_objective="Navigate through the washing-machine passage into the deeper basement.",
        safe_spawn="spawn_a1_basement_entry",
        prerequisites=("A1-DOOR",),
        next_boundary="A1-EXIT",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("passage_a1_washing_machine",),
    ),
    BoundarySpec(
        boundary_id="A1-EXIT",
        act=1,
        order=4,
        title="Act 1 Basement Exit",
        zone="act1_basement",
        description="Basement puzzle state, EXIT-door sequence, chase, and scripted transition to Act 2.",
        default_objective="Open the EXIT door and survive the basement chase into Act 2.",
        safe_spawn="spawn_a2_basement_cell",
        prerequisites=("A1-BASE",),
        next_act=2,
        next_boundary="A2-INTRO",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("door_a1_basement_exit",),
    ),
    BoundarySpec(
        boundary_id="A2-INTRO",
        act=2,
        order=5,
        title="Act 2 Basement Wake-up",
        zone="act2_basement",
        description="Basement wake-up, helper opening the room, vent, and exterior hatch.",
        default_objective="Escape the basement cell through the vent and exterior hatch.",
        safe_spawn="spawn_a2_yard_hatch",
        prerequisites=(),
        next_boundary="A2-ROUTES",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=15.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("door_a2_basement_cell", "vent_a2_basement", "hatch_a2_exterior"),
    ),
    BoundarySpec(
        boundary_id="A2-ROUTES",
        act=2,
        order=6,
        title="Act 2 Escape Routes",
        zone="act2_enclosure",
        description="Exterior routes through the gate, boarded opening, or trampoline with shared valves, pool, and ladders.",
        default_objective="Complete an escape route (gate, boards, or trampoline) to leave the enclosure.",
        safe_spawn="spawn_a2_yard_exterior",
        prerequisites=("A2-INTRO",),
        next_boundary="A2-EXIT",
        is_cutscene=False,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="checkpoint_only",
        wait_timeout_seconds=10.0,
        late_join_policy="immediate",
        requires_story_neighbor_only=False,
        supports_second_neighbor=True,
    ),
    BoundarySpec(
        boundary_id="A2-EXIT",
        act=2,
        order=7,
        title="Act 2 Enclosure Exit",
        zone="act2_enclosure",
        description="Leaving the enclosure and advancing to the adult introduction in Act 3.",
        default_objective="Escape the yard enclosure and advance to Act 3.",
        safe_spawn="spawn_a3_apartment",
        prerequisites=("A2-ROUTES",),
        next_act=3,
        next_boundary="A3-INTRO",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
    ),
    BoundarySpec(
        boundary_id="A3-INTRO",
        act=3,
        order=8,
        title="Act 3 Adult Return",
        zone="act3_apartment",
        description="Adult apartment, move back to the neighborhood, and the change to the explorable house.",
        default_objective="Return to the old neighborhood and enter the Neighbor's house.",
        safe_spawn="spawn_a3_house_street",
        prerequisites=(),
        next_boundary="A3-HOUSE",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
    ),
    BoundarySpec(
        boundary_id="A3-HOUSE",
        act=3,
        order=9,
        title="Act 3 Main House",
        zone="act3_house",
        description="Main house traversal and basement prerequisites including access card, crowbar, switches, and Fear Room access.",
        default_objective="Complete the three Fear Rooms and unlock the Act 3 basement.",
        safe_spawn="spawn_a3_house_porch",
        prerequisites=("A3-INTRO",),
        next_boundary="A3-BASE",
        is_cutscene=False,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="checkpoint_only",
        wait_timeout_seconds=10.0,
        late_join_policy="immediate",
        requires_story_neighbor_only=False,
        supports_second_neighbor=True,
    ),
    BoundarySpec(
        boundary_id="F-MARKET",
        act=3,
        order=10,
        title="Fear Supermarket",
        zone="fear_supermarket",
        description="Fill the shopping cart with the required items, pass checkout, and earn Crouch Concealment.",
        default_objective="Fill the cart with the 5 required grocery items and clear checkout.",
        safe_spawn="spawn_f_market_entry",
        prerequisites=("A3-HOUSE",),
        grants_ability="crouch_concealment",
        next_boundary="A3-HOUSE",
        is_cutscene=False,
        is_minigame=True,
        trigger_rule="explicit_barrier",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=15.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
    ),
    BoundarySpec(
        boundary_id="F-SCHOOL",
        act=3,
        order=11,
        title="Fear School",
        zone="fear_school",
        description="Bell phases, mannequin behavior, lockers, exit encounter, and the Shove ability.",
        default_objective="Use lockers during bell phases, reach the school exit, and earn Shove.",
        safe_spawn="spawn_f_school_entry",
        prerequisites=("A3-HOUSE",),
        grants_ability="shove",
        next_boundary="A3-HOUSE",
        is_cutscene=False,
        is_minigame=True,
        trigger_rule="explicit_barrier",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=15.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("door_f_school_exit",),
    ),
    BoundarySpec(
        boundary_id="F-DARK",
        act=3,
        order=12,
        title="Fear Darkness",
        zone="fear_darkness",
        description="Pantry platforming, moving props and switches, exit, and the Double Jump ability.",
        default_objective="Traverse the pantry platforms, reach the exit, and earn Double Jump.",
        safe_spawn="spawn_f_dark_entry",
        prerequisites=("A3-HOUSE",),
        grants_ability="double_jump",
        next_boundary="A3-HOUSE",
        is_cutscene=False,
        is_minigame=True,
        trigger_rule="explicit_barrier",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=15.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("door_f_dark_exit",),
    ),
    BoundarySpec(
        boundary_id="A3-BASE",
        act=3,
        order=13,
        title="Act 3 Basement",
        zone="act3_basement",
        description="Basement entry, The Thing encounter, fence traversal, Neighbor hold/shove, and exit into Finale.",
        default_objective="Use all three Fear Room abilities to traverse the Act 3 basement into the Finale.",
        safe_spawn="spawn_a3_basement_entry",
        prerequisites=("A3-HOUSE", "F-MARKET", "F-SCHOOL", "F-DARK"),
        required_abilities=("crouch_concealment", "shove", "double_jump"),
        next_boundary="FINALE-1",
        is_cutscene=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("fence_a3_basement", "door_a3_finale_exit"),
    ),
    BoundarySpec(
        boundary_id="FINALE-1",
        act=3,
        order=14,
        title="Finale Part 1: Giant Neighbor",
        zone="finale_giant",
        description="Giant Neighbor arena, interactive devices, hit progression, and entry into the upper house.",
        default_objective="Activate arena devices to stagger the Giant Neighbor and enter the house on his back.",
        safe_spawn="spawn_finale_arena",
        prerequisites=("A3-BASE",),
        required_abilities=("double_jump",),
        next_boundary="FINALE-2",
        is_cutscene=True,
        is_minigame=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("entrance_finale_upper_house",),
    ),
    BoundarySpec(
        boundary_id="FINALE-2",
        act=3,
        order=15,
        title="Finale Part 2: Protect Young Nicky",
        zone="finale_house",
        description="Protect young Nicky from The Thing, advance through defense phases, and open the closing door.",
        default_objective="Defend young Nicky across all attack phases and open the final door.",
        safe_spawn="spawn_finale_house_interior",
        prerequisites=("FINALE-1",),
        next_boundary=None,
        is_cutscene=True,
        is_minigame=True,
        trigger_rule="first_trigger_commits_once",
        barrier_mode="all_connected_ready",
        wait_timeout_seconds=20.0,
        late_join_policy="queue_until_complete",
        requires_story_neighbor_only=True,
        supports_second_neighbor=False,
        unlocks_objects=("door_finale_closing",),
    ),
)

BOUNDARIES: dict[str, BoundarySpec] = {spec.boundary_id: spec for spec in BOUNDARY_LIST}
ACT_INITIAL_BOUNDARY: dict[int, str] = {
    1: "A1-INTRO",
    2: "A2-INTRO",
    3: "A3-INTRO",
}
ACT_INITIAL_SPAWN: dict[int, str] = {
    1: "spawn_a1_street_home",
    2: "spawn_a2_basement_cell",
    3: "spawn_a3_apartment",
}
ACT_BOUNDARIES: dict[int, tuple[str, ...]] = {
    act: tuple(spec.boundary_id for spec in BOUNDARY_LIST if spec.act == act)
    for act in VALID_ACTS
}


@dataclass(frozen=True)
class ItemSpec:
    item_id: str
    name: str
    act: int
    zone: str
    default_location: str
    fallback_spawn: str
    objective_critical: bool = False
    consumable: bool = False
    initial_state: str = "world"
    target_object_id: str | None = None
    supermarket_item: bool = False
    required_for_checkout: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "name": self.name,
            "act": self.act,
            "zone": self.zone,
            "default_location": self.default_location,
            "fallback_spawn": self.fallback_spawn,
            "objective_critical": self.objective_critical,
            "consumable": self.consumable,
            "initial_state": self.initial_state,
            "target_object_id": self.target_object_id,
            "supermarket_item": self.supermarket_item,
            "required_for_checkout": self.required_for_checkout,
        }


ITEM_LIST: tuple[ItemSpec, ...] = (
    # Act 1 items (including canonical Act 1 Red Key)
    ItemSpec(
        item_id="item_a1_red_key",
        name="Act 1 Red Key",
        act=1,
        zone="act1_house",
        default_location="act1_house_red_key_spawn",
        fallback_spawn="act1_house_front_porch",
        objective_critical=True,
        consumable=True,
        target_object_id="door_a1_basement",
    ),
    ItemSpec(
        item_id="item_a1_car_key",
        name="Car Key",
        act=1,
        zone="act1_house",
        default_location="act1_house_upstairs_table",
        fallback_spawn="act1_house_front_porch",
        objective_critical=False,
        consumable=True,
    ),
    ItemSpec(
        item_id="item_a1_magnet",
        name="Magnet",
        act=1,
        zone="act1_house",
        default_location="act1_house_garage_shelf",
        fallback_spawn="act1_house_front_porch",
        objective_critical=False,
        consumable=False,
    ),
    ItemSpec(
        item_id="item_a1_wrench",
        name="Wrench",
        act=1,
        zone="act1_house",
        default_location="act1_house_utility_room",
        fallback_spawn="act1_house_front_porch",
        objective_critical=False,
        consumable=False,
    ),
    ItemSpec(
        item_id="item_a1_lockpick",
        name="Lockpick",
        act=1,
        zone="act1_house",
        default_location="act1_house_study_desk",
        fallback_spawn="act1_house_front_porch",
        objective_critical=False,
        consumable=True,
    ),
    # Act 2 items
    ItemSpec(
        item_id="item_a2_wrench",
        name="Act 2 Wrench",
        act=2,
        zone="act2_enclosure",
        default_location="act2_basement_shelf",
        fallback_spawn="act2_yard_hatch",
        objective_critical=True,
        consumable=False,
    ),
    ItemSpec(
        item_id="item_a2_crowbar",
        name="Act 2 Crowbar",
        act=2,
        zone="act2_enclosure",
        default_location="act2_boiler_room",
        fallback_spawn="act2_yard_hatch",
        objective_critical=True,
        consumable=False,
        target_object_id="boards_a2_fence",
    ),
    ItemSpec(
        item_id="item_a2_gate_key",
        name="Act 2 Gate Key",
        act=2,
        zone="act2_enclosure",
        default_location="act2_dollhouse_room",
        fallback_spawn="act2_yard_hatch",
        objective_critical=True,
        consumable=True,
        target_object_id="door_a2_exit_gate",
    ),
    ItemSpec(
        item_id="item_a2_valve_wheel",
        name="Pool Valve Wheel",
        act=2,
        zone="act2_enclosure",
        default_location="act2_house_bathroom",
        fallback_spawn="act2_yard_hatch",
        objective_critical=True,
        consumable=False,
        target_object_id="valve_a2_pool",
    ),
    ItemSpec(
        item_id="item_a2_shovel",
        name="Shovel",
        act=2,
        zone="act2_enclosure",
        default_location="act2_yard_shed",
        fallback_spawn="act2_yard_hatch",
        objective_critical=False,
        consumable=False,
    ),
    # Act 3 items
    ItemSpec(
        item_id="item_a3_access_card",
        name="Basement Access Card",
        act=3,
        zone="act3_house",
        default_location="act3_house_mill_room",
        fallback_spawn="act3_house_porch",
        objective_critical=True,
        consumable=False,
        target_object_id="door_a3_basement_card",
    ),
    ItemSpec(
        item_id="item_a3_crowbar",
        name="Act 3 Crowbar",
        act=3,
        zone="act3_house",
        default_location="act3_house_track_room",
        fallback_spawn="act3_house_porch",
        objective_critical=True,
        consumable=False,
        target_object_id="boards_a3_basement",
    ),
    ItemSpec(
        item_id="item_a3_red_key",
        name="Act 3 Red Key",
        act=3,
        zone="act3_house",
        default_location="act3_house_frozen_room",
        fallback_spawn="act3_house_porch",
        objective_critical=True,
        consumable=True,
        target_object_id="door_f_market_entry",
    ),
    ItemSpec(
        item_id="item_a3_green_key",
        name="Act 3 Green Key",
        act=3,
        zone="act3_house",
        default_location="act3_house_classroom_hall",
        fallback_spawn="act3_house_porch",
        objective_critical=True,
        consumable=True,
        target_object_id="door_f_school_entry",
    ),
    ItemSpec(
        item_id="item_a3_umbrella",
        name="Umbrella",
        act=3,
        zone="act3_house",
        default_location="act3_house_closet",
        fallback_spawn="act3_house_porch",
        objective_critical=False,
        consumable=False,
    ),
    # Fear Supermarket cart items (5 required + 3 decoys)
    ItemSpec(
        item_id="cart_milk",
        name="Milk Carton",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_dairy",
        fallback_spawn="f_market_aisle_dairy",
        supermarket_item=True,
        required_for_checkout=True,
    ),
    ItemSpec(
        item_id="cart_cereal",
        name="Cereal Box",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_breakfast",
        fallback_spawn="f_market_aisle_breakfast",
        supermarket_item=True,
        required_for_checkout=True,
    ),
    ItemSpec(
        item_id="cart_bread",
        name="Bread Loaf",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_bakery",
        fallback_spawn="f_market_aisle_bakery",
        supermarket_item=True,
        required_for_checkout=True,
    ),
    ItemSpec(
        item_id="cart_soup",
        name="Soup Can",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_canned",
        fallback_spawn="f_market_aisle_canned",
        supermarket_item=True,
        required_for_checkout=True,
    ),
    ItemSpec(
        item_id="cart_apple",
        name="Apple Basket",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_produce",
        fallback_spawn="f_market_aisle_produce",
        supermarket_item=True,
        required_for_checkout=True,
    ),
    ItemSpec(
        item_id="cart_shoe",
        name="Old Shoe",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_misc",
        fallback_spawn="f_market_aisle_misc",
        supermarket_item=True,
        required_for_checkout=False,
    ),
    ItemSpec(
        item_id="cart_paint",
        name="Paint Can",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_hardware",
        fallback_spawn="f_market_aisle_hardware",
        supermarket_item=True,
        required_for_checkout=False,
    ),
    ItemSpec(
        item_id="cart_tv",
        name="Mini TV",
        act=3,
        zone="fear_supermarket",
        default_location="f_market_aisle_electronics",
        fallback_spawn="f_market_aisle_electronics",
        supermarket_item=True,
        required_for_checkout=False,
    ),
)

ITEM_SPECS: dict[str, ItemSpec] = {spec.item_id: spec for spec in ITEM_LIST}
SUPERMARKET_ITEM_IDS: frozenset[str] = frozenset(
    spec.item_id for spec in ITEM_LIST if spec.supermarket_item
)


@dataclass(frozen=True)
class WorldObjectSpec:
    object_id: str
    kind: str  # door | lock | boards | valve | switch | ladder | moving_prop | water_zone | locker | finale_device
    name: str
    act: int
    zone: str
    initial_locked: bool = False
    initial_open: bool = False
    initial_activated: bool = False
    initial_intact: bool = True
    initial_water_level: float = 0.0
    initial_position: str = "default"
    required_item_id: str | None = None
    route_id: str | None = None
    linked_water_zone: str | None = None

    def initial_state_dict(self) -> dict[str, Any]:
        return {
            "object_id": self.object_id,
            "kind": self.kind,
            "name": self.name,
            "act": self.act,
            "zone": self.zone,
            "locked": self.initial_locked,
            "open": self.initial_open,
            "activated": self.initial_activated,
            "intact": self.initial_intact,
            "water_level": self.initial_water_level,
            "position": self.initial_position,
            "required_item_id": self.required_item_id,
            "route_id": self.route_id,
            "linked_water_zone": self.linked_water_zone,
            "occupant_player_id": None,
            "uses": 0,
            "revision": 0,
        }


WORLD_OBJECT_LIST: tuple[WorldObjectSpec, ...] = (
    # Act 1 world objects
    WorldObjectSpec(
        object_id="door_a1_basement",
        kind="door",
        name="Act 1 Basement Door",
        act=1,
        zone="act1_house",
        initial_locked=True,
        required_item_id="item_a1_red_key",
    ),
    WorldObjectSpec(
        object_id="padlock_a1_basement",
        kind="lock",
        name="Act 1 Basement Red Padlock",
        act=1,
        zone="act1_house",
        initial_locked=True,
        required_item_id="item_a1_red_key",
    ),
    WorldObjectSpec(
        object_id="passage_a1_washing_machine",
        kind="door",
        name="Washing Machine Passage",
        act=1,
        zone="act1_basement",
    ),
    WorldObjectSpec(
        object_id="switch_a1_basement_gate",
        kind="switch",
        name="Act 1 Basement Gate Switch",
        act=1,
        zone="act1_basement",
    ),
    WorldObjectSpec(
        object_id="door_a1_basement_exit",
        kind="door",
        name="Act 1 Basement EXIT Door",
        act=1,
        zone="act1_basement",
        initial_locked=True,
    ),
    WorldObjectSpec(
        object_id="water_a1_flooded_room",
        kind="water_zone",
        name="Act 1 Flooded Room Water",
        act=1,
        zone="act1_house",
        initial_water_level=1.0,
    ),
    # Act 2 world objects & alternate routes
    WorldObjectSpec(
        object_id="door_a2_basement_cell",
        kind="door",
        name="Act 2 Basement Cell Door",
        act=2,
        zone="act2_basement",
        initial_locked=True,
    ),
    WorldObjectSpec(
        object_id="vent_a2_basement",
        kind="door",
        name="Act 2 Basement Vent",
        act=2,
        zone="act2_basement",
    ),
    WorldObjectSpec(
        object_id="hatch_a2_exterior",
        kind="door",
        name="Act 2 Exterior Hatch",
        act=2,
        zone="act2_enclosure",
        initial_locked=True,
    ),
    WorldObjectSpec(
        object_id="valve_a2_boiler",
        kind="valve",
        name="Act 2 Boiler Valve",
        act=2,
        zone="act2_enclosure",
    ),
    WorldObjectSpec(
        object_id="valve_a2_pool",
        kind="valve",
        name="Act 2 Pool Drain Valve",
        act=2,
        zone="act2_enclosure",
        required_item_id="item_a2_valve_wheel",
        linked_water_zone="pool_a2_water",
    ),
    WorldObjectSpec(
        object_id="pool_a2_water",
        kind="water_zone",
        name="Act 2 Swimming Pool",
        act=2,
        zone="act2_enclosure",
        initial_water_level=1.0,
    ),
    WorldObjectSpec(
        object_id="ladder_a2_roof",
        kind="ladder",
        name="Act 2 Roof Shortcut Ladder",
        act=2,
        zone="act2_enclosure",
    ),
    WorldObjectSpec(
        object_id="dollhouse_a2_toilet",
        kind="switch",
        name="Act 2 Dollhouse Interaction",
        act=2,
        zone="act2_enclosure",
    ),
    WorldObjectSpec(
        object_id="door_a2_exit_gate",
        kind="door",
        name="Act 2 Escape Gate",
        act=2,
        zone="act2_enclosure",
        initial_locked=True,
        required_item_id="item_a2_gate_key",
        route_id="route_a2_gate",
    ),
    WorldObjectSpec(
        object_id="boards_a2_fence",
        kind="boards",
        name="Act 2 Boarded Fence Opening",
        act=2,
        zone="act2_enclosure",
        initial_intact=True,
        required_item_id="item_a2_crowbar",
        route_id="route_a2_boards",
    ),
    WorldObjectSpec(
        object_id="prop_a2_trampoline",
        kind="moving_prop",
        name="Act 2 Trampoline Escape Setup",
        act=2,
        zone="act2_enclosure",
        initial_position="yard_center",
        route_id="route_a2_trampoline",
    ),
    # Act 3 main house, Fear rooms, basement, and Finale objects
    WorldObjectSpec(
        object_id="door_a3_basement_card",
        kind="door",
        name="Act 3 Basement Keycard Lock",
        act=3,
        zone="act3_house",
        initial_locked=True,
        required_item_id="item_a3_access_card",
    ),
    WorldObjectSpec(
        object_id="boards_a3_basement",
        kind="boards",
        name="Act 3 Basement Door Boards",
        act=3,
        zone="act3_house",
        initial_intact=True,
        required_item_id="item_a3_crowbar",
    ),
    WorldObjectSpec(
        object_id="switch_a3_power_main",
        kind="switch",
        name="Act 3 Main House Power Switch",
        act=3,
        zone="act3_house",
    ),
    WorldObjectSpec(
        object_id="platform_a3_tram",
        kind="moving_prop",
        name="Act 3 House Moving Tram",
        act=3,
        zone="act3_house",
        initial_position="station_1",
    ),
    WorldObjectSpec(
        object_id="pool_a3_shark",
        kind="water_zone",
        name="Act 3 Flooded Shark Room",
        act=3,
        zone="act3_house",
        initial_water_level=1.0,
    ),
    WorldObjectSpec(
        object_id="door_f_market_entry",
        kind="door",
        name="Fear Supermarket Door",
        act=3,
        zone="act3_house",
        initial_locked=True,
        required_item_id="item_a3_red_key",
    ),
    WorldObjectSpec(
        object_id="door_f_school_entry",
        kind="door",
        name="Fear School Door",
        act=3,
        zone="act3_house",
        initial_locked=True,
        required_item_id="item_a3_green_key",
    ),
    WorldObjectSpec(
        object_id="door_f_dark_entry",
        kind="door",
        name="Fear Darkness Door",
        act=3,
        zone="act3_house",
    ),
    # Fear School objects (supports N simultaneous locker users)
    WorldObjectSpec(
        object_id="bell_f_school",
        kind="switch",
        name="Fear School Bell Phase",
        act=3,
        zone="fear_school",
    ),
    WorldObjectSpec(
        object_id="locker_f_school_1",
        kind="locker",
        name="School Locker 1",
        act=3,
        zone="fear_school",
    ),
    WorldObjectSpec(
        object_id="locker_f_school_2",
        kind="locker",
        name="School Locker 2",
        act=3,
        zone="fear_school",
    ),
    WorldObjectSpec(
        object_id="locker_f_school_3",
        kind="locker",
        name="School Locker 3",
        act=3,
        zone="fear_school",
    ),
    WorldObjectSpec(
        object_id="locker_f_school_4",
        kind="locker",
        name="School Locker 4",
        act=3,
        zone="fear_school",
    ),
    WorldObjectSpec(
        object_id="door_f_school_exit",
        kind="door",
        name="Fear School Exit Door",
        act=3,
        zone="fear_school",
        initial_locked=True,
    ),
    # Fear Darkness objects
    WorldObjectSpec(
        object_id="switch_f_dark_bridge",
        kind="switch",
        name="Fear Darkness Pantry Switch",
        act=3,
        zone="fear_darkness",
    ),
    WorldObjectSpec(
        object_id="platform_f_dark_pantry",
        kind="moving_prop",
        name="Fear Darkness Moving Platform",
        act=3,
        zone="fear_darkness",
        initial_position="pantry_start",
    ),
    WorldObjectSpec(
        object_id="door_f_dark_exit",
        kind="door",
        name="Fear Darkness Exit Door",
        act=3,
        zone="fear_darkness",
    ),
    # Act 3 Basement objects
    WorldObjectSpec(
        object_id="fence_a3_basement",
        kind="door",
        name="Act 3 Basement Fence Gate",
        act=3,
        zone="act3_basement",
    ),
    WorldObjectSpec(
        object_id="door_a3_finale_exit",
        kind="door",
        name="Act 3 Basement Finale Exit",
        act=3,
        zone="act3_basement",
    ),
    # Finale 1 & 2 objects
    WorldObjectSpec(
        object_id="device_finale_umbrella_launcher",
        kind="finale_device",
        name="Finale Umbrella Launcher",
        act=3,
        zone="finale_giant",
    ),
    WorldObjectSpec(
        object_id="device_finale_switch_left",
        kind="finale_device",
        name="Finale Left Arena Switch",
        act=3,
        zone="finale_giant",
    ),
    WorldObjectSpec(
        object_id="device_finale_switch_right",
        kind="finale_device",
        name="Finale Right Arena Switch",
        act=3,
        zone="finale_giant",
    ),
    WorldObjectSpec(
        object_id="entrance_finale_upper_house",
        kind="door",
        name="Giant Neighbor Upper House Entrance",
        act=3,
        zone="finale_giant",
        initial_locked=True,
    ),
    WorldObjectSpec(
        object_id="door_finale_closing",
        kind="door",
        name="Finale Closing Door",
        act=3,
        zone="finale_house",
        initial_locked=True,
    ),
)

WORLD_OBJECT_SPECS: dict[str, WorldObjectSpec] = {
    spec.object_id: spec for spec in WORLD_OBJECT_LIST
}
ACT2_ESCAPE_ROUTES: tuple[str, ...] = (
    "route_a2_gate",
    "route_a2_boards",
    "route_a2_trampoline",
)
WATER_ZONES: frozenset[str] = frozenset(
    spec.object_id for spec in WORLD_OBJECT_LIST if spec.kind == "water_zone"
)


def get_boundary(boundary_id: str) -> BoundarySpec | None:
    return BOUNDARIES.get(boundary_id)


def boundaries_for_act(act: int) -> tuple[BoundarySpec, ...]:
    return tuple(spec for spec in BOUNDARY_LIST if spec.act == act)


def items_for_act(act: int) -> tuple[ItemSpec, ...]:
    return tuple(spec for spec in ITEM_LIST if spec.act == act)


def world_objects_for_act(act: int) -> tuple[WorldObjectSpec, ...]:
    return tuple(spec for spec in WORLD_OBJECT_LIST if spec.act == act)


def catalog_summary() -> dict[str, Any]:
    """Return a JSON-serializable overview of campaign boundaries, items, and abilities."""
    return {
        "project_id": PROJECT_ID,
        "protocol_version": PROTOCOL_VERSION,
        "supported_protocols": list(SUPPORTED_PROTOCOLS),
        "mod_version": MOD_VERSION,
        "steam_app_id": TARGET_STEAM_APP_ID,
        "steam_build_id": TARGET_STEAM_BUILD_ID,
        "regions": list(SUPPORTED_REGIONS),
        "acts": list(VALID_ACTS),
        "boundaries": [spec.to_dict() for spec in BOUNDARY_LIST],
        "abilities": {key: spec.to_dict() for key, spec in ABILITY_SPECS.items()},
        "supermarket_required_items": sorted(SUPERMARKET_REQUIRED_ITEMS),
        "supermarket_all_items": sorted(SUPERMARKET_ITEM_IDS),
        "neighbor_modifier_bounds": {
            key: list(bounds) for key, bounds in NEIGHBOR_MODIFIER_BOUNDS.items()
        },
        "neighbor_speed_presets": dict(NEIGHBOR_SPEED_PRESETS),
        "finale_1_required_hits": FINALE_1_REQUIRED_HITS,
        "finale_2_required_defense_phases": FINALE_2_REQUIRED_DEFENSE_PHASES,
    }
