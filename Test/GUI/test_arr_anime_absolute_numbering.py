# ruff: noqa: E402

"""Anime listed by the provider as one absolute-numbered title, partial catalogues and lookalike titles."""

import copy
import os
import sys
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parents[2]
for p in (str(repo_root), str(repo_root / "GUI")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "webgui.settings")

import django

django.setup()

import pytest

from searchapp import api as searchapp_api
from searchapp import views
from searchapp.api.base import Entries, Episode, Season
from searchapp.arr.downloader_service import ArrDownloaderService
from VibraVid.utils.media import anime_id_map


def _record(tmdb, season=None, offset=None):
    both = lambda value: None if value is None else {"tvdb": value, "tmdb": value}  # noqa: E731
    return {"themoviedb_id": {"tv": tmdb}, "imdb_id": None, "season": both(season), "episode_offset": both(offset)}


CROSSWALK = {
    21: _record(37854),                 # One Piece: one title, absolute numbering
    918: _record(57041),                # Gintama: seasons 1-4 in one title...
    9969: _record(57041, 5),            # ...then "Gintama 2" is season 5
    50265: _record(120089, 1),          # SPY x FAMILY
    50602: _record(120089, 1, 12),      # SPY x FAMILY Part 2
    16498: _record(1429, 1),            # Attack on Titan
}


def _entry(name, mal_id, numbers):
    """A provider title; ``numbers`` are the episode numbers it prints, or how many from 1."""
    numbers = [str(n) for n in (range(1, numbers + 1) if isinstance(numbers, int) else numbers)]
    return Entries(id=mal_id, name=name, slug=name, type="TV", year="2000", raw_data={"mal_id": mal_id, "episodes_count": 0, "numbers": numbers})


class FakeApi:
    base_url = "https://provider.example"

    def __init__(self, results):
        self.results = results

    def search(self, _query):
        return copy.deepcopy(self.results)  # every search builds new results

    def resolve_tmdb_id(self, item):
        record = CROSSWALK.get(item.raw_data.get("mal_id"))
        return record and record["themoviedb_id"]["tv"]

    def get_series_metadata(self, item):
        count = len(item.raw_data["numbers"])
        return [Season(number=1, episodes=[Episode(number=n, name=str(n)) for n in range(1, count + 1)])] if count else None

    def get_cached_scraper(self, item):
        return SimpleNamespace(get_episodes=lambda: [SimpleNamespace(number=n) for n in item.raw_data["numbers"]])


@pytest.fixture
def search(monkeypatch):
    monkeypatch.setattr(anime_id_map, "lookup", lambda mal_id=None, anilist_id=None: CROSSWALK.get(mal_id))
    monkeypatch.setattr(ArrDownloaderService, "_strict_tmdb_matching_enabled", classmethod(lambda cls: True))

    svc = ArrDownloaderService(SimpleNamespace(), None)

    def run(results, title, tmdb, season, episode, absolute, provider="animeunity"):
        monkeypatch.setattr(searchapp_api, "get_api", lambda _name: FakeApi(results))
        payload = svc._search_and_build_payload(
            title, provider, tmdb_id=tmdb, season_number=season, episode_number=episode, absolute_number=absolute,
        )
        return payload and (payload["name"], payload.get("_provider_local_episode"), payload.get("_provider_file_numbering"))

    return run


@pytest.mark.parametrize("provider", ["animeunity", "animeworld"])
def test_later_season_of_a_single_absolute_title(search, provider):
    results = [_entry("One Piece", 21, 1160)]
    assert search(results, "One Piece", 37854, 21, 9, 900, provider) == ("One Piece", 900, (1, 900))


def test_dub_without_the_episode_leaves_the_place_to_the_sub(search):
    results = [_entry("One Piece", 21, 1160), _entry("One Piece (ITA)", 21, 600)]
    assert search(results, "One Piece", 37854, 21, 9, 900) == ("One Piece", 900, (1, 900))
    assert search(results, "One Piece", 37854, 11, 1, 227) == ("One Piece (ITA)", 227, (1, 227))


def test_animeunity_ids_come_from_the_detail_page(search, monkeypatch):
    """The AnimeUnity search API does not return MAL/AniList ids any more; only series pages are read, once each."""
    from VibraVid.services.animeunity.scrapper import ScrapeSerieAnime

    pages = []
    monkeypatch.setattr(ScrapeSerieAnime, "__init__", lambda self, url: None)
    monkeypatch.setattr(ScrapeSerieAnime, "setup", lambda self, version, media_id, series_name: setattr(self, "media_id", media_id))
    monkeypatch.setattr(ScrapeSerieAnime, "get_external_ids", lambda self: pages.append(self.media_id) or (self.media_id, None))
    results = [_entry("Spy x Family", 50265, 12), _entry("Spy x Family Part 2", 50602, 13), _entry("Spy x Family Movie", 1, 1)]
    results[2].type = "movie"
    for result in results:
        result.raw_data["mal_id"] = None

    assert search(results, "SPY x FAMILY", 120089, 1, 13, 13) == ("Spy x Family Part 2", 1, (1, 13))
    assert search(results, "SPY x FAMILY", 120089, 1, 14, 14) == ("Spy x Family Part 2", 2, (1, 14))
    assert sorted(pages) == [50265, 50602]


def test_provider_list_with_a_gap(search):
    """AnimeWorld selects by position, AnimeUnity by number: a missing 907 moves every later position by one."""
    results = [_entry("One Piece", 21, [n for n in range(1, 1161) if n != 907])]
    assert search(results, "One Piece", 37854, 21, 17, 908, "animeworld") == ("One Piece", 907, (1, 907))
    assert search(results, "One Piece", 37854, 21, 17, 908, "animeunity") == ("One Piece", 908, (1, 908))
    assert search(results, "One Piece", 37854, 21, 16, 907, "animeworld") is None


def test_absolute_number_beyond_the_title_is_not_downloaded(search):
    assert search([_entry("Attack on Titan", 16498, 25)], "Attack on Titan", 1429, 2, 1, 26) is None


def test_absolute_title_needs_the_absolute_number_from_sonarr(search):
    assert search([_entry("One Piece", 21, 1160)], "One Piece", 37854, 21, 9, None) is None


def test_absolute_numbering_only_for_the_title_of_the_show(search):
    """A spin-off of the same TMDB show without a season must not be read as the whole show."""
    assert search([_entry("One Piece in Love", 21, 1160)], "One Piece", 37854, 21, 9, 900) is None


def test_crosswalk_season_wins_over_the_number_in_the_name(search):
    results = [_entry("Gintama", 918, 201), _entry("Gintama 2", 9969, 51)]
    assert search(results, "Gintama", 57041, 5, 3, 204) == ("Gintama 2", 3, (5, 3))
    assert search(results, "Gintama", 57041, 2, 1, 50) == ("Gintama", 50, (1, 50))


@pytest.mark.parametrize("title", ["SPY x FAMILY", "SPY×FAMILY"])  # noqa: RUF001
def test_second_part_of_the_first_season(search, title):
    results = [_entry("Spy x Family", 50265, 12), _entry("Spy x Family Part 2", 50602, 13)]
    assert search(results, title, 120089, 1, 13, 13) == ("Spy x Family Part 2", 1, (1, 13))
    assert search(results, title, 120089, 1, 5, 5) == ("Spy x Family", None, None)


def test_title_unknown_to_the_crosswalk_still_matches_by_name(search, monkeypatch):
    monkeypatch.setattr(FakeApi, "resolve_tmdb_id", lambda self, item: 555)
    assert search([_entry("New Show 2", 777, 12)], "New Show", 555, 2, 3, 15) == ("New Show 2", None, None)


def test_lookalike_title_is_not_plausible():
    plausible = ArrDownloaderService._titles_plausible
    assert not plausible("Dragon Ball Super", "Dragon Ball")
    assert plausible("Dragon Ball Super", "Dragon Ball Super (ITA)")


# ── _process_serie_item ──────────────────────────────────────────────────

class FakeSonarr:
    def is_episode_in_queue(self, _id):
        return False

    def series_exists(self, _id):
        return True

    def command_rescan_series(self, _id):
        pass

    def command_rename_series(self, _id):
        pass

    def get_episode(self, _id):
        return {"absoluteEpisodeNumber": 900}


def _process(monkeypatch, tmp_path, search_provider, order, has_season=(), absolute=900):
    """Run S21E09 through the flow; ``search_provider(provider, kwargs)`` is the payload of one provider."""
    svc = ArrDownloaderService(FakeSonarr(), None)
    folder = tmp_path / "Season 21"
    folder.mkdir()
    for name, value in {
        "_resolve_request_tmdb_id": lambda *a, **k: 37854,
        "_strict_tmdb_matching_enabled": lambda *a, **k: False,
        "_resolve_sonarr_title": lambda *a, **k: ["One Piece"],
        "_is_sonarr_episode_still_monitored": lambda *a, **k: True,
        "_provider_order": lambda primary: list(order),
        "_search_and_build_payload": lambda title, provider, **kwargs: search_provider(provider, kwargs),
        "_auto_map_by_episode_names": lambda *a, **k: None,
        "_provider_lacks_season": lambda provider, *a: provider not in has_season,
        "_sonarr_season_folder": lambda *a, **k: "Season 21",
        "_translate_path": lambda path, reverse=False: path,
        "_wait_episode_has_file": lambda *a, **k: True,
        "_warn_if_sonarr_rename_disabled": lambda *a, **k: None,
        "_provider_season_selector": lambda provider, payload, season: str(season),
    }.items():
        monkeypatch.setattr(svc, name, value)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    downloads = []

    def fake_download(**kwargs):
        downloads.append((kwargs["site"], kwargs["season"], kwargs["episodes"]))
        name = f"One Piece S{int(kwargs['season']):02d}E{int(kwargs['episodes']):02d}.mkv"
        (Path(kwargs["output_path"]) / name).write_bytes(b"x")
        future = Future()
        future.set_result(True)
        return future

    monkeypatch.setattr(views, "_run_download_in_thread", fake_download)
    episode = {"episodeNumber": 9, "id": 99}
    if absolute:
        episode["absoluteEpisodeNumber"] = absolute
    serie = {"id": 1, "title": "One Piece", "path": str(tmp_path), "seasons": [{"number": 21, "episodes": [episode]}]}
    return svc, svc._process_serie_item(serie), downloads, sorted(f.name for f in folder.iterdir())


@pytest.mark.parametrize("absolute", [900, None])
def test_absolute_download_is_renamed_to_sonarr_numbering(monkeypatch, tmp_path, absolute):
    def provider(_name, kwargs):
        assert kwargs["absolute_number"] == 900  # from the item, else asked to Sonarr
        return {"name": "One Piece", "_provider_local_episode": 900, "_provider_file_numbering": (1, 900)}

    _, ok, downloads, files = _process(monkeypatch, tmp_path, provider, ["animeunity"], absolute=absolute)
    assert ok is True
    assert downloads == [("animeunity", "1", "900")]
    assert files == ["One Piece S21E09.mkv"]


def test_provider_without_the_season_leaves_the_place_to_the_next(monkeypatch, tmp_path):
    svc, ok, downloads, _ = _process(
        monkeypatch, tmp_path, lambda name, _: {"name": name}, ["mediasetinfinity", "raiplay"], has_season=("raiplay",)
    )
    assert ok is True and svc.last_error is None
    assert downloads == [("raiplay", "21", "9")]


def test_no_provider_has_the_season(monkeypatch, tmp_path):
    svc, ok, downloads, _ = _process(monkeypatch, tmp_path, lambda name, _: {"name": name}, ["mediasetinfinity", "raiplay"])
    assert ok is False and downloads == []
    assert svc.last_error == "season_not_available"
