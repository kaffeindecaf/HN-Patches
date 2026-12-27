# Live campaign co-op playtest

Use [the portable instructions](steam/PLAY.txt) with the same build on all PCs.
Back up each player's saves. The companion doesn't copy or restore vanilla save files.
Choose the same ZIP for every player, start through Steam, and use Steam Matchmaking
or the direct Steam ID page. The old LAN browser has a different transport.

## What runs

The native listen-server trial crashed during an Act 1 join. For this playtest the
Steam co-op menu opens a local campaign world on each machine. The package uses the
installed Steam v139 API through the Python companion. It sends current positions
and changed objects plus periodic reliable full snapshots. The bridge validates
actor names, map choices, sender membership where configured, per-actor revisions,
pickup distance and ownership. Only the host chooses the map and supplies the
Neighbor pose, checkpoint and selected objective flags. This doesn't prevent a
modified client from lying about its position.

[coop.lua](loader/KaffeinsTitleMenu/Scripts/coop.lua) reads the live local pawn on
the game thread. Remote players are noncolliding skeletal mesh actors using the
local game's assets. They have no local inventory UI, water overlaps or camera.
Available compatible idle/run sequences are selected by movement. The mod samples
inventory slots and maps supported objects to their level and placed actor name.
A held object is hidden from other players. The host resolves competing claims
in [coop_sync.py](bridge/coop_sync.py). Guest door and lock changes depend on
the local game accepting the corresponding action. Door state doesn't guarantee
matching puzzle logic. The host redirects a free-roam Neighbor toward a nearer
visible guest using its AI controller. Guest copies still run native gameplay
logic, so perfect AI and catch agreement is outstanding.

## Teammate throws

Hard throws with synced props, including boxes and buckets, can knock a teammate
over. The thrower briefly keeps physics ownership. The host checks the prop's
path, awards at most one hit per throw, and releases only the target's selected
held item into the world. The target receives a brief knockback and camera tilt,
and observers see the player's avatar tip over. Slow drops, cutscene targets,
and the thrower are excluded. This does not reset the campaign checkpoint.

To playtest, equip a prop and have a teammate hold an item in an open area.
Throw hard at them, then check that they recover and can re-pick up that one
item. Swap host and guest roles. Repeat with a soft drop and an intentional miss.

Map transitions clear old actor revisions. A guest waits through its local
cinematic before following a different host map. Late joins wait for the host's
cinematic and can recover to a recent host position. Checkpoints are in-memory
positions and selected world state. The mod doesn't implement a full story save,
a synchronized cutscene timeline or a campaign-wide ready barrier.

## Evidence and remaining checks

Two separate retail processes ran with isolated user directories. A local
Python harness passed packets between the actual co-op sessions in memory.
It exercised Lua, the packet codec and world reconciliation. It did not
exercise Steam delivery between two accounts. The checks below span several
development iterations. Early trials hit a native join crash and UE4SS
lookup, callback and travel failures. The release uses game-thread polling,
level actor enumeration for avatars, and slower global lookup for streamed actors.

| Area | Observed in the lab | Still needed |
| --- | --- | --- |
| Movement | Both Act 2 processes reported visible remote meshes. A host displacement of 180 units changed the guest's remote X from about -1405 to -1225. | Visual animation quality, crouch, ladders, jitter and 3+ players. |
| Inventory | Inserted Act 1 yellow and red keys via the real inventory API. The guest reported both actors hidden after the intro. Also tested Act 2 blue key. | Natural pickup, guest drops, throws, simultaneous use, lock removal and recovery after disconnect. |
| Neighbor | Moving the guest near the Act 2 Neighbor produced a host AI path request result of 2. | Confirm pursuit around obstacles, retargeting, catches and scripted sequences. |
| Supermarket | Both processes indexed 135 goods. Moving one product into the host cart produced overlap on both machines. | Different players filling a moving cart, checkout and late join. |
| Travel | Scripted loads from Supermarket to basement to Act 2 reached both games. A repeated basement to Act 2 test restored both avatars after the guest intro. | Normal progression, full first basement cinematic, late joins at different objectives and later acts. |
| Water | Invoked SetUnderWater on the host. The host flag rose and cleared while the guest remained false. | See actual camera wobble during natural water entry, exit, respawn and pool drain. |

The portable bridge initialized the local Steam API under App 521890 and
completed a host start, tick and close. A real separate-account Steam session
and a continuous campaign are still unverified. Keep personal identifiers
and runtime files out of shared test reports.

