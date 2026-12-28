"""Generate Cerberus's 2048x2048 emissive atlas (work/skinassets/T_Cerberus_E.png).

Matches the exact 1024x1024 quadrant layout produced by emotes/scripts/build_skins.py
for T_Cerberus.png so UV coordinates align pixel-for-pixel in Blender and UE4.20:

  Tile 0 (Body)    -> Blender y=0..1024,    x=0..1024    (PNG bottom-left,  rows 1024..2048, cols 0..1024)
  Tile 1 (Head)    -> Blender y=0..1024,    x=1024..2048 (PNG bottom-right, rows 1024..2048, cols 1024..2048)
  Tile 2 (FaceAcc) -> Blender y=1024..2048, x=0..1024    (PNG top-left,     rows 0..1024,    cols 0..1024)
  Tile 3 (Unused)  -> Blender y=1024..2048, x=1024..2048 (PNG top-right,    rows 0..1024,    cols 1024..2048) = black
"""

from pathlib import Path
import sys
import numpy as np
from PIL import Image

TILE_SIZE = 1024
ATLAS_SIZE = 2048

# Exact discovery order in Cerberus.fbx when iterated by build_skins.py:
#   MI_GateHound_Spectral_Body    -> Body    (tile 0)
#   MI_GateHound_Spectral_Head    -> Head    (tile 1)
#   MI_GateHound_Spectral_Eyes    -> Head    (tile 1, UV u=[0.593..0.720], v=[0.666..0.776])
#   MI_GateHound_Spectral_FaceAcc -> FaceAcc (tile 2)
#   M_MED_GateHound_Spectral_Tail -> Body    (tile 0)
TILE_ORDER = ("Body", "Head", "FaceAcc")


def _load_rgb(path: Path) -> np.ndarray:
    img = Image.open(path).convert("RGB").resize((TILE_SIZE, TILE_SIZE), Image.LANCZOS)
    return np.asarray(img, dtype=np.float32) / 255.0


def build_tile_emissive(src_dir: Path, part: str) -> tuple[np.ndarray, dict]:
    """Build a 1024x1024 uint8 RGB emissive tile for Body, Head, or FaceAcc."""
    d_rgb = _load_rgb(src_dir / f"T_GateHound_Spectral_{part}_D.png")
    e_rgb = _load_rgb(src_dir / f"T_GateHound_Spectral_{part}_E.png")
    m_path = src_dir / f"T_GateHound_Spectral_{part}_M.png"
    m_rgb = _load_rgb(m_path) if m_path.exists() else None

    # 1. Primary mask from official Fortnite _E.png emissive map.
    #    Official _E peaks around 0.859 (219/255) on spectral surfaces and is 0 on dark armor.
    e_raw = e_rgb.max(axis=2)
    e_mask = np.clip((e_raw - 0.02) / (0.86 - 0.02), 0.0, 1.0)
    # Lift midtones so spectral ribs/veins/tail wisps stay vivid after sRGB->linear in UE4.
    e_mask = np.where(e_mask > 0.0, np.power(e_mask, 0.75), 0.0)

    # 2. Secondary spectral cyan/blue mask from _D.png so any translucent spectral teal
    #    highlights are also captured, while dark grey/slate armor (low cyan saturation)
    #    and gold trim (R > B) stay strictly 0.0.
    r, g, b = d_rgb[:, :, 0], d_rgb[:, :, 1], d_rgb[:, :, 2]
    mx = np.maximum(np.maximum(r, g), b)
    cyan_chroma = np.minimum(g, b) - r
    cyan_sat = cyan_chroma / np.maximum(mx, 1e-4)
    d_mask = (
        np.clip((cyan_sat - 0.30) / 0.35, 0.0, 1.0)
        * np.clip((np.maximum(g, b) - 0.22) / 0.22, 0.0, 1.0)
    )

    mask = np.maximum(e_mask, d_mask * 0.90)

    # 3. Part-specific spectral sculpting:
    #    - FaceAcc is 100% spectral flame/mane tufts; official _E is flat (93,219,186).
    #      Keep every flame glowing brightly (>=0.78) and drive incandescent flame cores
    #      to 1.0 using FaceAcc_M (R=core, G=tuft gradient) so flames have fiery depth.
    if part == "FaceAcc" and m_rgb is not None:
        core = np.clip(0.55 * m_rgb[:, :, 0] + 0.45 * m_rgb[:, :, 1], 0.0, 1.0)
        mask = np.clip(0.78 + 0.22 * np.power(core, 0.70), 0.0, 1.0)

    #    - Head eyes UV patch (u=[0.593..0.720], v=[0.666..0.776] -> PNG y=[0.224..0.334]):
    #      Ensure spectral eyes hit full incandescent core (1.0) with a soft feathered falloff.
    hot_boost = np.zeros_like(mask)
    if part == "Head":
        yy, xx = np.mgrid[0:TILE_SIZE, 0:TILE_SIZE]
        cy, cx = 0.279 * TILE_SIZE, 0.6565 * TILE_SIZE
        ry, rx = 0.058 * TILE_SIZE, 0.066 * TILE_SIZE
        dist = np.sqrt(((yy - cy) / ry) ** 2 + ((xx - cx) / rx) ** 2)
        eye_glow = np.clip((1.15 - dist) / 0.35, 0.0, 1.0)
        mask = np.maximum(mask, eye_glow)
        hot_boost = 0.18 * eye_glow

    # Clean threshold so dark armor stays exact RGB (0, 0, 0) with zero glow bleed.
    active = mask >= 0.015
    m = np.where(active, mask, 0.0)

    # 4. Vivid electric spectral cyan-blue color ramp (linear-bright in UE4.20 sRGB->linear):
    #    - Edges / soft wisps: deep electric cyan-blue
    #    - Main spectral body/flames: intense neon cyan-blue (G~230-255, B=255)
    #    - Peak cores / eyes: incandescent electric cyan-white (128..165, 255, 255)
    out = np.zeros((TILE_SIZE, TILE_SIZE, 3), dtype=np.float32)
    out[:, :, 0] = np.clip(0.06 * m + 0.44 * np.power(m, 3.0) + hot_boost, 0.0, 1.0)
    out[:, :, 1] = np.clip(0.82 * np.power(m, 0.85) + 0.18 * (m * m), 0.0, 1.0)
    out[:, :, 2] = np.clip(np.power(m, 0.72), 0.0, 1.0)
    out[~active] = 0.0

    tile_u8 = np.rint(out * 255.0).astype(np.uint8)
    stats = {
        "part": part,
        "emissive_pct": float(active.mean() * 100.0),
        "bright_pct": float((tile_u8.max(axis=2) >= 180).mean() * 100.0),
        "zero_pct": float((tile_u8.max(axis=2) == 0).mean() * 100.0),
        "mean_active_rgb": [round(float(v), 1) for v in tile_u8[active].mean(axis=0)] if active.any() else [0.0, 0.0, 0.0],
        "max_rgb": [int(v) for v in tile_u8.max(axis=(0, 1))],
    }
    return tile_u8, stats


def build_cerberus_emissive(root: Path | None = None) -> Path:
    root = root or Path(__file__).resolve().parents[2]
    src_dir = root / "work" / "skins" / "cerberus"
    out_path = root / "work" / "skinassets" / "T_Cerberus_E.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    atlas = np.zeros((ATLAS_SIZE, ATLAS_SIZE, 3), dtype=np.uint8)
    print(f"Building Cerberus emissive atlas from {src_dir}")

    for idx, part in enumerate(TILE_ORDER):
        tile_u8, stats = build_tile_emissive(src_dir, part)
        # Blender pixel origin is bottom-left (y=0 bottom), PNG origin is top-left (y=0 top).
        # build_skins.py places tile idx at Blender x=(idx%2)*1024, y=(idx//2)*1024:
        #   idx=0 -> PNG rows 1024..2048, cols 0..1024     (bottom-left)
        #   idx=1 -> PNG rows 1024..2048, cols 1024..2048  (bottom-right)
        #   idx=2 -> PNG rows 0..1024,    cols 0..1024     (top-left)
        png_x = (idx % 2) * TILE_SIZE
        png_y = (1 - idx // 2) * TILE_SIZE
        atlas[png_y : png_y + TILE_SIZE, png_x : png_x + TILE_SIZE] = tile_u8
        print(
            f"  Tile {idx} ({part:7s}) -> PNG[{png_y:4d}:{png_y+TILE_SIZE:4d}, {png_x:4d}:{png_x+TILE_SIZE:4d}] | "
            f"emissive={stats['emissive_pct']:6.2f}% bright(>=180)={stats['bright_pct']:6.2f}% "
            f"black={stats['zero_pct']:6.2f}% mean_rgb={stats['mean_active_rgb']} max_rgb={stats['max_rgb']}"
        )

    Image.fromarray(atlas, mode="RGB").save(out_path, optimize=True)
    overall_emissive = float((atlas.max(axis=2) > 0).mean() * 100.0)
    overall_bright = float((atlas.max(axis=2) >= 180).mean() * 100.0)
    print(
        f"Saved {out_path} ({ATLAS_SIZE}x{ATLAS_SIZE} RGB, {out_path.stat().st_size:,} bytes) | "
        f"overall emissive={overall_emissive:.2f}%, bright(>=180)={overall_bright:.2f}%"
    )
    return out_path


if __name__ == "__main__":
    root_arg = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    build_cerberus_emissive(root_arg)
