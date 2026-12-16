"""AssetManager.load_table / save_table against a local save in tmp_path (no network)."""

import json
from pathlib import Path

import pytest

from tts_manager.builder import build_card, build_token
from tts_manager.config import Config, GameConfig
from tts_manager.manager import AssetManager
from tts_manager.table import TableConflictError


@pytest.fixture
def manager(tmp_path: Path) -> AssetManager:
    saves = tmp_path / "Saves"
    saves.mkdir()
    save = {"SaveName": "G", "ObjectStates": [build_card("hero", 1, "u"), build_token("gem", "u")]}
    (saves / "G.json").write_text(json.dumps(save), encoding="utf-8")
    config = Config(github_token="t", github_owner="o", github_repo="r", tts_saves_path=str(saves))
    processed = tmp_path / "processed"
    return AssetManager(
        config,
        GameConfig(name="G", assets_folder=str(tmp_path)),
        skeleton_path=tmp_path / "skeleton.json",
        output_dir=tmp_path / "output",
        processed_dir=processed,
        state_file=processed / "state.json",
    )


def _saved(manager: AssetManager) -> dict:
    return json.loads(manager.table_save_path().read_text(encoding="utf-8"))  # type: ignore[union-attr]


def test_load_table_records_source_hash(manager: AssetManager) -> None:
    layout = manager.load_table()
    assert len(layout.items) == 2
    assert layout.source_hash == manager.table_save_hash()


def test_save_table_writes_edits_and_backup(manager: AssetManager, tmp_path: Path) -> None:
    original = manager.table_save_path().read_bytes()  # type: ignore[union-attr]
    layout = manager.load_table()
    item = layout.items[1]
    item.x = 5.0

    new_hash = manager.save_table([item], layout.source_hash)

    assert _saved(manager)["ObjectStates"][1]["Transform"]["posX"] == 5.0
    assert new_hash == manager.table_save_hash()
    backups = list((tmp_path / "processed" / "backups").glob("G-*.json"))
    assert len(backups) == 1 and backups[0].read_bytes() == original


def test_save_table_refuses_when_file_changed_on_disk(manager: AssetManager) -> None:
    layout = manager.load_table()
    path = manager.table_save_path()
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")  # type: ignore[union-attr]
    before = path.read_bytes()  # type: ignore[union-attr]
    layout.items[0].x = 9.0

    with pytest.raises(TableConflictError):
        manager.save_table([layout.items[0]], layout.source_hash)
    assert path.read_bytes() == before  # type: ignore[union-attr]

    manager.save_table([layout.items[0]], None)  # explicit overwrite
    assert _saved(manager)["ObjectStates"][0]["Transform"]["posX"] == 9.0


def test_save_table_keeps_a_bounded_number_of_backups(
    manager: AssetManager, tmp_path: Path
) -> None:
    manager.TABLE_BACKUPS_KEPT = 3  # type: ignore[misc]
    layout = manager.load_table()
    for i in range(5):
        layout.items[0].x = float(i)
        layout.source_hash = manager.save_table([layout.items[0]], layout.source_hash)
    assert len(list((tmp_path / "processed" / "backups").glob("G-*.json"))) == 3
