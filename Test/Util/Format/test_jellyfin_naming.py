"""[OUTPUT] colon_replacement / ascii_filenames / require_tmdb_id and the TMDB connection check."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import VibraVid.services._base.tv_display_manager as tdm
from VibraVid.core.ui.tracker import context_tracker
from VibraVid.provider.tmdb import TMDBClient
from VibraVid.utils import config_manager, os_manager
from VibraVid.utils.config import _MISSING


@pytest.fixture
def output_options(monkeypatch):
    """Set [OUTPUT] keys for one test; every other key keeps its real value."""
    overrides = {}
    real_get = config_manager.config.get

    def fake_get(section, key, data_type=str, default=_MISSING):
        if section == "OUTPUT" and key in overrides:
            return overrides[key]
        return real_get(section, key, data_type, default=default)

    monkeypatch.setattr(config_manager.config, "get", fake_get)
    return overrides


# ── colon and accents ────────────────────────────────────────────────────────
def test_default_keeps_historical_behaviour(output_options):
    assert os_manager.get_sanitize_file("Frieren: Oltre la fine del viaggio") == "Frieren Oltre la fine del viaggio"
    assert os_manager.get_sanitize_file("Perché sì") == "Perche si"


def test_colon_replacement_and_unicode(output_options):
    output_options.update({"colon_replacement": " - ", "ascii_filenames": False})
    assert os_manager.get_sanitize_file("Frieren: Oltre la fine del viaggio") == "Frieren - Oltre la fine del viaggio"
    assert os_manager.get_sanitize_file("Re:Zero") == "Re - Zero"
    assert os_manager.get_sanitize_file("Perché sì, L'attacco!") == "Perché sì, L'attacco!"
    assert os_manager.get_sanitize_file('a/b\\c*d?e"f<g>h|i') == "abcdefghi"


def test_sanitize_path_keeps_accents_and_replaces_colons(output_options):
    output_options.update({"colon_replacement": " - ", "ascii_filenames": False})
    got = os_manager.get_sanitize_path("/data/media/anime/Città: segreta (2020)/Season 01")
    assert got == "/data/media/anime/Città - segreta (2020)/Season 01"


def test_colon_inside_tokens_is_left_alone(output_options):
    output_options.update({"colon_replacement": " - "})
    # Not turned into "%(season - 02d)" (the sanitizer may still drop the colon, as it always did).
    assert " - " not in os_manager.get_sanitize_path("/x/Show S%(season:02d)")


# ── require_tmdb_id ──────────────────────────────────────────────────────────
@pytest.fixture
def no_tmdb_match(monkeypatch):
    monkeypatch.setattr(tdm.tmdb_client, "get_type_and_id_by_slug_year", lambda *a, **k: None)
    monkeypatch.setattr(context_tracker, "output_path", None, raising=False)


SERIES_FMT = "%(series_name) (%(series_year)) [tmdbid-%(tmdb_id)]/Season %(season:02d)/%(series_name) S%(season:02d)E%(episode:02d)"
MOVIE_FMT = "%(title_name) (%(title_year)) [tmdbid-%(tmdb_id)]/%(title_name) (%(title_year)) [tmdbid-%(tmdb_id)]"


def test_unresolved_id_stops_episode_when_required(monkeypatch, output_options, no_tmdb_match):
    output_options["require_tmdb_id"] = True
    monkeypatch.setattr(tdm, "EPISODE_FORMAT", SERIES_FMT)
    with pytest.raises(tdm.TMDBMatchError, match="Attacco"):
        tdm.map_episode_path("Attacco dei giganti 3 Parte 2", "2019", 1, 1, None)


def test_unresolved_id_stops_movie_when_required(monkeypatch, output_options, no_tmdb_match):
    output_options["require_tmdb_id"] = True
    monkeypatch.setattr(tdm, "MOVIE_FORMAT", MOVIE_FMT)
    with pytest.raises(tdm.TMDBMatchError):
        tdm.map_movie_path("Film Inesistente", "2020")


def test_unresolved_id_is_stripped_when_not_required(monkeypatch, output_options, no_tmdb_match):
    monkeypatch.setattr(tdm, "EPISODE_FORMAT", SERIES_FMT)
    components, _ = tdm.map_episode_path("Serie", "2020", 1, 1, None)
    assert "%(tmdb_id)" not in "/".join(components)


def test_arr_downloads_are_never_stopped(monkeypatch, output_options, no_tmdb_match):
    # Sonarr/Radarr choose the folder (forced output path) and rename on import.
    output_options["require_tmdb_id"] = True
    monkeypatch.setattr(context_tracker, "output_path", "/data/media/tv/Show/Season 01", raising=False)
    monkeypatch.setattr(tdm, "EPISODE_FORMAT", SERIES_FMT)
    tdm.map_episode_path("Serie", "2020", 1, 1, None)


def test_resolved_id_lands_in_folder(monkeypatch, output_options):
    output_options["require_tmdb_id"] = True
    monkeypatch.setattr(context_tracker, "output_path", None, raising=False)
    monkeypatch.setattr(tdm.tmdb_client, "get_type_and_id_by_slug_year", lambda *a, **k: {"type": "tv", "id": 1429})
    monkeypatch.setattr(tdm, "EPISODE_FORMAT", SERIES_FMT)
    components, filename = tdm.map_episode_path("L'attacco dei giganti", "2013", 3, 13, None)
    assert components[0] == "L'attacco dei giganti (2013) [tmdbid-1429]"
    assert components[1] == "Season 03"
    assert filename == "L'attacco dei giganti S03E13"


# ── TMDB connection check ────────────────────────────────────────────────────
class _Resp:
    def __init__(self, status):
        self.status_code = status


class _Client:
    def __init__(self, result):
        self.result = result

    def get(self, url, params=None):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _client_with(monkeypatch, result, key="k3y-secret"):
    client = TMDBClient(api_key=key)
    monkeypatch.setattr(client._session, "get", lambda: _Client(result))
    monkeypatch.setattr(client._session, "drop", lambda c: None, raising=False)
    return client


def test_check_connection_ok(monkeypatch):
    ok, message = _client_with(monkeypatch, _Resp(200)).check_connection()
    assert ok and "reachable" in message


def test_check_connection_rejected_key(monkeypatch):
    ok, message = _client_with(monkeypatch, _Resp(401)).check_connection()
    assert not ok and "401" in message


def test_check_connection_network_error_hides_key(monkeypatch):
    ok, message = _client_with(monkeypatch, OSError("timeout calling ...?api_key=k3y-secret")).check_connection()
    assert not ok and "k3y-secret" not in message and "unreachable" in message


def test_check_connection_without_key():
    ok, message = TMDBClient(api_key="").check_connection()
    assert not ok and "TMDB_API_KEY" in message


# ── manage.py tmdb_check ─────────────────────────────────────────────────────
def _call_tmdb_check(*args):
    import io
    import os

    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "GUI"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "webgui.settings")
    import django

    django.setup()
    from django.core.management import call_command

    out = io.StringIO()
    call_command("tmdb_check", *args, stdout=out)
    return out.getvalue()


def test_tmdb_check_reports_unreachable(monkeypatch):
    from django.core.management.base import CommandError

    monkeypatch.setattr(tdm.tmdb_client, "check_connection", lambda: (False, "TMDB_API_KEY is not set"))
    with pytest.raises(CommandError, match="TMDB_API_KEY"):
        _call_tmdb_check()


def test_tmdb_check_shows_match_and_folder(monkeypatch, output_options):
    output_options.update({"colon_replacement": " - ", "ascii_filenames": False})
    monkeypatch.setattr(tdm.tmdb_client, "check_connection", lambda: (True, "TMDB reachable, API key accepted"))
    monkeypatch.setattr(tdm.tmdb_client, "get_type_and_id_by_slug_year", lambda *a, **k: {"type": "tv", "id": 209867})
    monkeypatch.setattr(tdm.tmdb_client, "_make_request", lambda *a, **k: {"name": "Frieren", "first_air_date": "2023-09-29"})
    out = _call_tmdb_check("--tv", "Frieren: Oltre la fine del viaggio", "--year", "2023")
    assert "https://www.themoviedb.org/tv/209867" in out
    assert "Frieren - Oltre la fine del viaggio (2023) [tmdbid-209867]" in out


def test_tmdb_check_no_match(monkeypatch):
    from django.core.management.base import CommandError

    monkeypatch.setattr(tdm.tmdb_client, "check_connection", lambda: (True, "ok"))
    monkeypatch.setattr(tdm.tmdb_client, "get_type_and_id_by_slug_year", lambda *a, **k: None)
    with pytest.raises(CommandError, match="themoviedb.org/search/tv"):
        _call_tmdb_check("--tv", "L'attacco dei giganti 3 Parte 2", "--year", "2019")
