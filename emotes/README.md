# Active multiplayer dances

Billy Bounce uses the supplied animated Sketchfab rig and video. She Buggin uses two aligned cycles from the supplied video. Tracking from one camera estimates depth. The Blender sources and FBX exports use the KP_BillyBounce and KP_SheBuggin names.

Run scripts/track_reference.py, scripts/retarget.py and scripts/bake_reference.py in order. The bake runs in Blender. Import the FBXs as animations on /Game/Player/hands/player_body_Skeleton. Cook for WindowsNoEditor and mount both cooked assets under ../../../HelloNeighbor/Content/KPEmotes/ in native-menu/steam/KaffeinsEmotes_P.pak. The audio in native-menu/bridge/emotes uses 24 kHz mono PCM loops of 337/30 and 231/30 seconds.

## Archived prototype

The following files document the old experiments and are excluded from the playtest.

# Hello Neighbor 1 (UE 4.20.2) — Multiplayer Dance Emotes

Two original, full-body, seamlessly looping **30 FPS** dance animations built directly on the exact **638-bone** Hello Neighbor player skeleton (`/Game/Player/hands/player_body_Skeleton`, shared by both Adult `player_body` and Child `player_kid`), preserving every bone name, parent hierarchy, and bind pose.

## Emote Specifications

| Emote | Action / FBX Name | Inspired By | BPM | Musical Bars | Duration | FPS | Loop Frame Range | Root Motion |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Emote 1 — Bounce Groove** | `AN_Player_Emote_BounceGroove` | Elastic street-bounce hip-hop (`Billy_Bounce` energy + Track 2) | **85.5 BPM** (171 BPM double-time bounce) | 4 bars (16 beats) | **11.233 s** (audio loop `11.230 s`, +3 ms) | **30** | **1–337** (`337` frames; frame 338 == frame 1) | None (`0.00000 cm` drift) |
| **Emote 2 — Club Step** | `AN_Player_Emote_ClubStep` | Punchy compact club-step groove (`She_Bugging` energy + Track 1) | **124.7 BPM** | 4 bars (16 beats) | **7.700 s** (audio loop `7.700 s`, `0.0 ms` drift) | **30** | **1–231** (`231` frames; frame 232 == frame 1) | None (`0.00000 cm` drift) |

### Choreography Breakdown (Original, Distinct)
- **Bounce Groove (`AN_Player_Emote_BounceGroove`):**
  1. *Beats 1–4:* Grounded double-bounce step-touch (R/L) with diagonal opposite-arm pump and loose shoulder rolls.
  2. *Beats 5–8:* Heel-toe pivot groove with alternating single-leg side-kick & ankle flicks and alternating chest-level wrist wave.
  3. *Beats 9–12:* Low-stance pocket drop with crisp ribcage isolations (L/R) and rhythmic bent-elbow forearm pops.
  4. *Beats 13–16:* Cross-tap shuffle into a celebratory upward chest lift + open-hand spread, settling directly into Beat 1.
- **Club Step (`AN_Player_Emote_ClubStep`):**
  1. *Beats 1–4:* Crisp on-beat high-knee in-place march with tight alternating elbow-tuck shoulder pops and sharp chin nods.
  2. *Beats 5–8:* Syncopated double-tap hip sway (R-R, L-L) with snappy palm-out dismiss wrist flicks and counter-tilted shoulders.
  3. *Beats 9–12:* Athletic side-lunge attitude pose onto the right leg (trailing toe point) with double chest-pop accents on beats 10 & 11.
  4. *Beats 13–16:* Rapid alternating heel-bounce pivots back to center with a rising forearm roll landing cleanly on Beat 1.

## Deliverables

- **Editable Blender Projects (live IK/FK control rig + baked UE4 export armature in hidden collection):**
  - `emotes/HN_Emote_BounceGroove.blend`
  - `emotes/HN_Emote_ClubStep.blend`
- **UE 4.20.2 Animation-Only FBX Exports (638 bones exact, 0 meshes, all IK & DEF constraints baked, 0 scale curves, 30 FPS):**
  - `emotes/fbx/AN_Player_Emote_BounceGroove.fbx`
  - `emotes/fbx/AN_Player_Emote_ClubStep.fbx`
- **Front & Side 30 FPS Preview Videos (H.264/AAC, synced to uploaded music):**
  - `emotes/previews/AN_Player_Emote_BounceGroove_front.mp4`
  - `emotes/previews/AN_Player_Emote_BounceGroove_side.mp4`
  - `emotes/previews/AN_Player_Emote_ClubStep_front.mp4`
  - `emotes/previews/AN_Player_Emote_ClubStep_side.mp4`
- **Reproducible Generator Script & Extracted Skeleton Data:**
  - `emotes/scripts/build_hn_emotes.py`
  - `emotes/source_rig/player_body_bones.json` (extracted read-only from Mod Kit `/Game/Player/hands/player_body.uasset`)

## Importing into Hello Neighbor 1 / Unreal Engine 4.20.2

1. In the **Hello Neighbor Mod Kit** (UE 4.20), drag `AN_Player_Emote_BounceGroove.fbx` or `AN_Player_Emote_ClubStep.fbx` into your mod's Content folder (e.g. `Content/Emotes/`).
2. In the **FBX Import Options** dialog:
   - **Skeleton:** select `/Game/Player/hands/player_body_Skeleton` (shared by both Adult `player_body` and Child `player_kid`).
   - **Import Mesh:** `OFF` (animation-only).
   - **Animation Length:** `Exported Time`.
   - **Use Default Sample Rate:** `OFF`, **Custom Sample Rate:** `30`.
   - **Import Bone Tracks:** `ON`.
   - **Enable Root Motion:** `OFF` (in-place animations).
3. In the imported `AnimSequence`, enable **Looping** when playing in your emote montage/AnimBlueprint (or `PlayAnimation(anim, true)`).

## Re-Running the Generator Script

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" --background --python "emotes\scripts\build_hn_emotes.py" -- videos
```
