# TTS Asset Manager

Prepare [Tabletop Simulator](https://www.tabletopsimulator.com/) save files from local image assets — no need to open TTS during prototyping.

## What it does

1. Reads images from a local folder and classifies them by filename convention
2. Composes deck sprite sheets automatically
3. Resizes oversized images and re-compresses them losslessly before upload
4. Uploads assets to GitHub Pages (content-addressed, cache-safe)
5. Generates a `.json` save file ready to load in TTS
6. Copies the save directly to your TTS saves folder
7. Syncs the save to GitHub so teammates can pull the latest version

## Asset naming conventions

| File | Type |
|------|------|
| `d_<deck>_<card>.png` | Card in a deck |
| `d_<deck>_back.png` | Back image for a deck |
| `db_<deck>_<card>.png` | Unique back for card `d_<deck>_<card>.png` |
| `c_<name>_a.png` / `c_<name>_b.png` | Standalone card (front / back) |
| `t_<name>_a.png` / `t_<name>_b.png` | Tile (front / back) |
| `to_<name>.png` | Token |

Cards within a deck are sorted alphabetically and composed into a sprite sheet automatically.

By default every card in a deck shares the `d_<deck>_back.png` image. If any card has its own
`db_<deck>_<card>.png`, the deck switches to unique backs: a second sprite sheet of backs is
composed with the same grid. Cards without their own back use `d_<deck>_back.png` (or are left
blank if the deck has no shared back).

## Setup

**1. Clone and install**

```bash
git clone https://github.com/flipper83/ttsAssetManager.git
cd ttsAssetManager
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[gui]"
```

**2. Launch the GUI**

```bash
tts-manager-gui
```

**3. Configure GitHub (Settings dialog)**

Open **File → Settings** and fill in:

- **GitHub token** — [Personal access token](https://github.com/settings/tokens) with `repo` scope
- **GitHub owner** — your GitHub username
- **GitHub repo** — a public repo for your assets (e.g. `my-tts-assets`)
- **TTS saves folder** — auto-detected, or set manually

> `config.json` is gitignored — your token stays local.

**4. Create a game**

Click **+ New Game** and provide:

- **Game name** — display name (e.g. `My Game`)
- **Assets folder** — local folder containing your images
- **GitHub subfolder** — auto-derived from the name (e.g. `my-game`)

## Usage

### Upload & update

| Button | Action |
|--------|--------|
| **Upload All** | Full upload — uploads everything and generates the save |
| **Update** | Incremental — only uploads changed or new files |
| **Pull** | Download the latest save from GitHub to your TTS folder |

The asset tree shows the sync status of each asset at a glance:

| Icon | Color | Meaning |
|------|-------|---------|
| `+` | Green | New — never uploaded |
| `↑` | Orange | Modified — uploaded but changed locally |
| `✓` | Gray | Up to date |

### Table editor

Click **▦ Table** (or `Ctrl+T`) to open a 2D top-down view of the game's local save — the one
in your TTS saves folder — and rearrange it without launching Tabletop Simulator.

- Real images for cards, decks (top card, with a card count), tiles and tokens; anything else
  (dice, models, bags…) is drawn as a labelled placeholder in its own colour
- Scroll or pinch to zoom, drag the background (or two-finger scroll) to pan, `Ctrl+0` to fit
- **Snap points & zones** (`Z`) toggles global snap points and hand/scripting zones

Editing works like Keynote or Photoshop:

- **Move**: drag. Selected objects move together; `Cmd`-click adds or removes from the selection.
- **Smart guides**: while dragging, edges and centres snap to other objects, to equal spacing
  between neighbours, and to the grid lines (every unit when zoomed in, every 5 when zoomed out).
  Toggle them with **📐 Guides** (`G`), or hold `Cmd` while dragging to ignore them.
- **Scale**: drag a corner handle (the opposite corner stays put; hold `Alt` to scale from the
  centre). Scale is always uniform, as in TTS.
- **Rotate**: drag the round handle above the object — 15° steps, hold `Shift` to rotate freely.
- **Nudge**: arrow keys move 0.1 units, `Shift`+arrow 1 unit.

| Action | Shortcut |
|--------|----------|
| Rotate 15° left / right | `Q` / `E` |
| Flip | `F` |
| Scale up / down | `+` / `-` |
| Lock / unlock | `L` — locked objects can't be moved, rotated or scaled until unlocked |
| Guides on / off | `G` |
| Save | `Ctrl+S` |
| Reload from disk (discards edits) | `Ctrl+R` |

The properties panel edits position, rotation (snapped to 15°), uniform scale, face down and
locked for the selected object. Objects dropped onto others are raised to rest on top of them.

Saving writes only the objects you changed and keeps a timestamped backup of the previous save
in `processed/<game>/backups/` (last 20). TTS doesn't reload saves by itself: load the game
again in TTS to see the changes — and if TTS saves the game first, it overwrites them. If the
save changes on disk while you have unsaved edits, the editor asks before overwriting. Use
**Update** in the main window to share the new layout.

### Team workflow

1. **Person A** creates the game, uploads assets, and shares the save URL  
   (shown in the log after upload, e.g. `https://owner.github.io/repo/saves/my-game.json`)
2. **Person B** clicks **↓ Join Game**, pastes that URL, and pulls the latest save
3. Before uploading, the app warns if someone else has pushed changes since your last sync

## How updates work

Each uploaded asset gets a short content hash in its filename (`token_abc12345.png`). When a file changes, the hash changes and TTS downloads the new version automatically — no stale cache issues. Old versions are deleted from GitHub.

Before upload, individual images are downscaled if their longest side exceeds 2048px, and deck sprite sheets if theirs exceeds 4096px; all images are then re-saved with lossless PNG/JPEG/WebP optimization. This keeps upload sizes down without visibly affecting quality. Your local source files are never modified.

## Development

```bash
# Install with dev dependencies
pip install -e ".[dev]"

# Run tests
pytest

# Lint
ruff check src tests
ruff format src tests
```

## Requirements

- Python 3.11+
- A GitHub account with a public repo for assets
- Tabletop Simulator (to load the generated save)
