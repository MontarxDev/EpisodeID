"""Regression tests for dialogue-led matching and file-handling safety."""

from __future__ import annotations

from pathlib import Path

import pytest

from episodeid.config import Settings
from episodeid.extractor import (
    detect_multipart,
    discover_disc_folders,
    sample_dialogue,
    season_hint_from_path,
)
from episodeid.matcher import reassign_sequential_disc
from episodeid.models import Episode, MatchResult, RenamePlanRow, SeriesInfo
from episodeid.renamer import (
    apply_global_unique_assignment,
    apply_renames,
    build_plan_row,
    undo_last,
)


def _eps(start: int, end: int, season: int = 1) -> list[Episode]:
    return [Episode(season, e, f"Title {e}") for e in range(start, end + 1)]


def _results(paths: list[Path]) -> list[MatchResult]:
    return [MatchResult(path=p, sample_quality=90) for p in paths]


def test_reversed_disc_follows_dialogue_and_real_confidence():
    """Track order must not override a clear dialogue match or inflate confidence."""
    episodes = _eps(1, 3)
    paths = [Path("D1_t01.mkv"), Path("D2_t02.mkv"), Path("D3_t03.mkv")]
    # Layout slot scores 40; the reversed episode scores 90.
    matrix = [
        [40.0, 40.0, 90.0],
        [40.0, 90.0, 40.0],
        [90.0, 40.0, 40.0],
    ]
    out = reassign_sequential_disc(
        _results(paths), episodes, paths, matrix, order_penalty=20.0
    )
    assert [r.episode for r in out] == [3, 2, 1]
    assert out[0].confidence == 90.0
    assert out[0].low_confidence is False
    row = build_plan_row(
        out[0],
        series_name="Show",
        scan_root=Path("/library"),
        move_to_season=False,
        create_series_subfolder=False,
    )
    assert row.selected is True
    assert row.confidence == 90.0


def test_order_penalty_blocks_weak_swap_and_does_not_autoselect():
    """A large order penalty keeps layout; confidence stays the dialogue score."""
    episodes = _eps(1, 2)
    paths = [Path("D1_t01.mkv"), Path("D2_t02.mkv")]
    matrix = [
        [40.0, 90.0],
        [90.0, 40.0],
    ]
    swapped = reassign_sequential_disc(
        _results(paths), episodes, paths, matrix, order_penalty=20.0
    )
    assert [r.episode for r in swapped] == [2, 1]
    assert swapped[0].confidence == 90.0

    held = reassign_sequential_disc(
        _results(paths), episodes, paths, matrix, order_penalty=100.0
    )
    assert [r.episode for r in held] == [1, 2]
    assert held[0].confidence == 40.0
    assert held[0].low_confidence is True
    row = build_plan_row(
        held[0],
        series_name="Show",
        scan_root=Path("/library"),
        move_to_season=False,
        create_series_subfolder=False,
    )
    assert row.selected is False


def test_weak_sequential_confidence_is_not_blended_up():
    episodes = _eps(1, 4)
    paths = [Path(f"D{i}_t0{i}.mkv") for i in range(1, 4)]
    matrix = [[30.0] * len(episodes) for _ in paths]
    for i in range(3):
        matrix[i][i] = 50.0
    out = reassign_sequential_disc(
        _results(paths), episodes, paths, matrix, order_penalty=20.0
    )
    assert out[0].episode == 1
    assert out[0].confidence == 50.0
    assert out[0].low_confidence is True
    row = build_plan_row(
        out[0],
        series_name="Show",
        scan_root=Path("/library"),
        move_to_season=False,
        create_series_subfolder=False,
    )
    assert row.selected is False


def test_disc_folders_sort_naturally(tmp_path: Path):
    for name in ("S1_D10", "S1_D1", "S1_D11", "S1_D2"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "a.mkv").write_bytes(b"x")
    names = [p.name for p in discover_disc_folders(tmp_path)]
    assert names == ["S1_D1", "S1_D2", "S1_D10", "S1_D11"]


def test_ds9_folder_is_not_season_nine():
    assert season_hint_from_path(Path("/media/DS9/ep.mkv")) is None
    assert season_hint_from_path(Path("/media/Star Trek DS9/ep.mkv")) is None
    assert season_hint_from_path(Path("/media/Lost S03/ep.mkv")) == 3
    assert season_hint_from_path(Path("/media/SHOW_S1_D10/a.mkv")) == 1
    assert season_hint_from_path(Path("/media/SHOW_S10_D2/a.mkv")) == 10
    assert season_hint_from_path(Path("/media/Season 03/ep.mkv")) == 3


def test_disc_track_names_are_not_multipart():
    assert detect_multipart("DISC1_t01.mkv") is None
    assert detect_multipart("cd1.mkv") is None
    assert detect_multipart("CD01_t02.mkv") is None
    assert detect_multipart("Show - S01E01 - Title - Part 2.mkv") == 2
    assert detect_multipart("Show.S01E01.CD1.mkv") == 1
    assert detect_multipart("episode.part3.mkv") == 3
    assert detect_multipart("S01E05.cd2.mkv") == 2


def _row(path: str, episode: int, conf: float, flags: list[str]) -> RenamePlanRow:
    return RenamePlanRow(
        path=Path(path),
        original_name=Path(path).name,
        season=1,
        episode=episode,
        official_title=f"Ep {episode}",
        confidence=conf,
        proposed_name=f"Show - S01E{episode:02d} - Title.mkv",
        target_dir=Path("/out/Season 01"),
        selected=True,
        flags=list(flags),
    )


def test_multipart_parts_pass_global_duplicate_check():
    rows = [
        _row("/a/p1.mkv", 4, 80, ["multipart", "multipart:1"]),
        _row("/a/p2.mkv", 4, 78, ["multipart", "multipart:2"]),
    ]
    rows[0].proposed_name = "Show - S01E04 - Title - Part 1.mkv"
    rows[1].proposed_name = "Show - S01E04 - Title - Part 2.mkv"
    apply_global_unique_assignment(rows)
    assert all(r.selected for r in rows)
    assert all("duplicate_global" not in r.flags for r in rows)
    # Re-tick part 2 and run the same check Apply uses.
    rows[1].selected = False
    rows[1].flags.append("duplicate_global")
    rows[1].selected = True
    apply_global_unique_assignment(rows)
    assert rows[1].selected is True
    assert "duplicate_global" not in rows[1].flags


def test_plain_duplicates_still_demoted_when_parts_are_present():
    rows = [
        _row("/a/p1.mkv", 4, 80, ["multipart", "multipart:1"]),
        _row("/a/p2.mkv", 4, 78, ["multipart", "multipart:2"]),
        _row("/b/full1.mkv", 5, 90, []),
        _row("/c/full2.mkv", 5, 70, []),
    ]
    apply_global_unique_assignment(rows)
    assert rows[0].selected and rows[1].selected
    assert "duplicate_global" not in rows[0].flags
    assert rows[2].selected
    assert rows[3].selected is False
    assert "duplicate_global" in rows[3].flags


def _srt(early: str, late: str) -> str:
    return (
        "1\n00:01:00,000 --> 00:01:02,000\n"
        f"{early}\n\n"
        "2\n00:30:00,000 --> 00:30:02,000\n"
        f"{late}\n"
    )


def test_sidecar_srt_respects_time_window(tmp_path: Path):
    video = tmp_path / "mega.mkv"
    video.write_bytes(b"not a real video")
    srt = tmp_path / "mega.srt"
    early = "The early window dialogue mentions the first story"
    late = "The later window dialogue mentions the second story"
    srt.write_text(_srt(early, late), encoding="utf-8")

    head = sample_dialogue(
        video,
        offset_minutes=0.0,
        scan_duration_minutes=3.0,
        adaptive=False,
    )
    tail = sample_dialogue(
        video,
        offset_minutes=29.0,
        scan_duration_minutes=2.0,
        adaptive=False,
    )
    head_text = " ".join(head.lines)
    tail_text = " ".join(tail.lines)
    assert "first story" in head_text
    assert "second story" not in head_text
    assert "second story" in tail_text
    assert "first story" not in tail_text
    assert head_text != tail_text


def test_rename_moves_sidecar_srt_and_undo_restores_it(tmp_path: Path):
    src = tmp_path / "track.mkv"
    src.write_bytes(b"video")
    srt = tmp_path / "track.en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello from the sidecar\n", encoding="utf-8")
    unrelated = tmp_path / "track2.srt"
    unrelated.write_text("1\n00:00:01,000 --> 00:00:02,000\nDifferent file\n", encoding="utf-8")
    result = MatchResult(
        path=src,
        season=1,
        episode=1,
        title="Ambush",
        confidence=88,
        low_confidence=False,
    )
    row = build_plan_row(
        result,
        series_name="Show",
        scan_root=tmp_path,
        move_to_season=True,
        create_series_subfolder=False,
    )
    undo = tmp_path / "undo"
    ok, err = apply_renames([row], undo_dir=undo)
    assert not err
    dest = tmp_path / "Season 01" / row.proposed_name
    sidecar_dest = dest.with_name(dest.stem + ".en.srt")
    assert dest.exists()
    assert sidecar_dest.exists()
    assert not src.exists()
    assert not srt.exists()
    assert unrelated.exists()
    assert unrelated.parent == tmp_path
    assert any(item.get("type") == "sidecar" for item in ok)

    restored, uerr = undo_last(undo)
    assert not uerr
    assert src.exists()
    assert srt.exists()
    assert unrelated.exists()
    assert not dest.exists()
    assert not sidecar_dest.exists()
    assert restored


def test_hand_edited_name_cannot_escape_output_dir(tmp_path: Path):
    src = tmp_path / "library" / "D1_t01.mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"video")
    season = tmp_path / "library" / "Season 01"
    row = RenamePlanRow(
        path=src,
        original_name=src.name,
        season=1,
        episode=1,
        official_title="Ambush",
        confidence=90,
        proposed_name="../../escaped.mkv",
        target_dir=season,
        selected=True,
    )
    ok, err = apply_renames([row], undo_dir=tmp_path / "undo")
    outside = tmp_path / "escaped.mkv"
    assert not outside.exists()
    assert not err
    assert ok
    assert (season / "escaped.mkv").exists()
    assert not src.exists()
    assert row.proposed_name == "escaped.mkv"

    from episodeid.renamer import sanitize_proposed_filename

    assert sanitize_proposed_filename("..\\..\\escaped.mkv") == "escaped.mkv"
    assert sanitize_proposed_filename("foo/bar.mkv") == "bar.mkv"
    assert "/" not in sanitize_proposed_filename("../../nope.mkv")
    assert ".." != sanitize_proposed_filename("..")


def test_proposed_name_sanitized_at_edit_and_apply():
    # Read the source so this does not need a Qt display library.
    src = (Path(__file__).resolve().parents[1] / "episodeid/gui/main_window.py").read_text(
        encoding="utf-8"
    )
    edit = src.split("def _on_item_changed", 1)[1].split("\n    def ", 1)[0]
    apply = src.split("def apply_renames", 1)[1].split("\n    def ", 1)[0]
    assert "sanitize_proposed_filename" in edit
    assert "sanitize_proposed_filename" in apply


def test_retry_does_not_claim_episode_held_by_good_row(monkeypatch: pytest.MonkeyPatch):
    from episodeid.pipeline import retry_problem_rows

    episodes = _eps(1, 3)
    good = RenamePlanRow(
        path=Path("/disc/good.mkv"),
        original_name="good.mkv",
        season=1,
        episode=2,
        official_title="Title 2",
        confidence=92,
        proposed_name="Show - S01E02 - Title 2.mkv",
        target_dir=Path("/out/Season 01"),
        selected=True,
        flags=[],
    )
    problem = RenamePlanRow(
        path=Path("/disc/bad.mkv"),
        original_name="bad.mkv",
        season=None,
        episode=None,
        confidence=10,
        proposed_name="bad.mkv",
        target_dir=Path("/out"),
        selected=False,
        flags=["low_confidence"],
        sample_quality=80,
    )

    def fake_process(path, eps, settings, series, **kwargs):
        scores = [10.0, 95.0, 80.0]
        match = MatchResult(
            path=path,
            season=1,
            episode=2,
            title="Title 2",
            confidence=95,
            low_confidence=False,
            sample_quality=80,
        )
        return match, scores

    monkeypatch.setattr("episodeid.pipeline._process_one_file", fake_process)
    out = retry_problem_rows(
        [good, problem],
        folder=Path("/disc"),
        series=SeriesInfo(1, "Show"),
        episodes=episodes,
        settings=Settings(),
    )
    assert out[0].episode == 2
    assert out[0].selected is True
    assert out[1].episode != 2
    assert out[1].episode == 3
    assert out[1].selected is True


def test_retry_split_row_uses_time_range_and_keeps_split(monkeypatch: pytest.MonkeyPatch):
    from episodeid.pipeline import retry_problem_rows

    captured: dict = {}

    def fake_process(path, eps, settings, series, **kwargs):
        captured.update(kwargs)
        match = MatchResult(
            path=path,
            season=1,
            episode=1,
            title="Title 1",
            confidence=88,
            low_confidence=False,
            sample_quality=80,
        )
        return match, [88.0, 10.0]

    monkeypatch.setattr("episodeid.pipeline._process_one_file", fake_process)
    problem = RenamePlanRow(
        path=Path("/disc/mega.mkv"),
        original_name="mega.mkv [10.0–20.0m]",
        season=None,
        confidence=10,
        selected=False,
        flags=["low_confidence"],
        row_kind="split",
        split_start=600.0,
        split_end=1200.0,
        sample_quality=40,
    )
    out = retry_problem_rows(
        [problem],
        folder=Path("/disc"),
        series=SeriesInfo(1, "Show"),
        episodes=_eps(1, 2),
        settings=Settings(),
    )
    assert captured.get("sample_offset_minutes") == pytest.approx(10.0)
    assert captured.get("sample_duration_minutes") == pytest.approx(10.0)
    assert out[0].row_kind == "split"
    assert out[0].split_start == 600.0
    assert out[0].split_end == 1200.0
    assert out[0].episode == 1


def test_retry_problems_runs_off_the_gui_thread():
    root = Path(__file__).resolve().parents[1]
    window = (root / "episodeid/gui/main_window.py").read_text(encoding="utf-8")
    workers = (root / "episodeid/gui/workers.py").read_text(encoding="utf-8")
    retry = window.split("def retry_problems", 1)[1].split("\n    def ", 1)[0]
    assert "RetryWorker" in retry
    assert "QThread" in retry
    assert "retry_problem_rows(" not in retry
    assert "class RetryWorker" in workers
    assert "retry_problem_rows(" in workers
