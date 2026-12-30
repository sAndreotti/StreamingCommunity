# 05.10.26
# ruff: noqa: E402

"""``/api/bot/*`` (the bridge used by the Telegram bot) and the ARR webhooks: shared-secret handling and input validation."""

import json
import logging
import os
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUI_DIR = ROOT / "GUI"
for path in (ROOT, GUI_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "webgui.settings")

import django

django.setup()

import pytest
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from searchapp import api_bot
from searchapp.arr import arr_service
from searchapp.models import ArrMediaRequest, ArrWebhookEvent

SECRET = "s3cret-token"
HEADER = api_bot.BOT_TOKEN_HEADER
# --- /api/bot/*: shared secret --------------------------------------------------------------------------------------------
BOT_GET = ["/api/bot/sites/", "/api/bot/status/", "/api/bot/logs/", "/api/bot/requests/"]
BOT_POST = ["/api/bot/search/", "/api/bot/seasons/", "/api/bot/download/", "/api/bot/cancel/"]
WEBHOOKS = [
    ("/api/arr/webhook/seerr/", "seerr", "enable_seerr_webhook"),
    ("/api/arr/webhook/sonarr/", "sonarr_webhook", "enable_sonarr_webhook"),
    ("/api/arr/webhook/radarr/", "radarr_webhook", "enable_radarr_webhook"),
]


@pytest.fixture(scope="module")
def client():
    call_command("migrate", verbosity=0)
    return Client(HTTP_HOST="localhost")


def _post(client, url, body, **headers):
    return client.post(url, data=json.dumps(body), content_type="application/json", **headers)


@pytest.mark.parametrize("url", BOT_GET)
def test_bot_get_endpoints_are_open_when_no_secret_is_configured(client, monkeypatch, url):
    monkeypatch.delenv("VIBRAVID_BOT_SECRET", raising=False)

    assert client.get(url).status_code == 200


@pytest.mark.parametrize("url", BOT_GET)
def test_bot_get_endpoints_need_the_secret_when_one_is_configured(client, monkeypatch, url):
    monkeypatch.setenv("VIBRAVID_BOT_SECRET", SECRET)

    assert client.get(url).status_code == 403
    assert client.get(url, headers={HEADER: "wrong"}).status_code == 403
    assert client.get(url, headers={HEADER: SECRET}).status_code == 200


@pytest.mark.parametrize("url", BOT_POST)
def test_bot_post_endpoints_need_the_secret_when_one_is_configured(client, monkeypatch, url):
    monkeypatch.setenv("VIBRAVID_BOT_SECRET", SECRET)

    assert _post(client, url, {}).status_code == 403
    assert _post(client, url, {}, headers={HEADER: "wrong"}).status_code == 403
    assert _post(client, url, {}, headers={HEADER: SECRET}).status_code == 400  # authorized, but the body is empty


@pytest.mark.parametrize(
    "url, message",
    [
        ("/api/bot/search/", "query mancante"),
        ("/api/bot/seasons/", "parametri mancanti"),
        ("/api/bot/download/", "parametri mancanti"),
        ("/api/bot/cancel/", "download_id o series_name mancante"),
    ],
)
def test_bot_post_endpoints_validate_their_input(client, monkeypatch, url, message):
    monkeypatch.delenv("VIBRAVID_BOT_SECRET", raising=False)
    response = _post(client, url, {})

    assert response.status_code == 400
    assert response.json() == {"error": message}


@pytest.mark.parametrize("url", BOT_POST)
def test_bot_post_endpoints_treat_a_body_that_is_not_json_as_empty(client, monkeypatch, url):
    monkeypatch.delenv("VIBRAVID_BOT_SECRET", raising=False)
    response = client.post(url, data="not json", content_type="application/json")

    assert response.status_code == 400


@pytest.mark.parametrize("url", BOT_GET)
def test_bot_get_endpoints_refuse_post(client, monkeypatch, url):
    monkeypatch.delenv("VIBRAVID_BOT_SECRET", raising=False)

    assert _post(client, url, {}).status_code == 405


# --- /api/bot/requests/ -----------------------------------------------------------------------------------------------------
REQUESTS_URL = "/api/bot/requests/"
ITEM_KEYS = {
    "id", "title", "content_type", "arr_source", "arr_id", "tmdb_id", "tvdb_id", "imdb_id", "season_number",
    "episode_number", "year", "provider", "status", "sync_source", "created_at", "updated_at", "last_synced_at",
    "last_webhook_at", "last_error",
}


@pytest.fixture
def arr_requests(client, monkeypatch):
    """Two Radarr movies and one Sonarr episode; ``updated_at`` order is Dune, Dark, Alien (newest first)."""
    monkeypatch.delenv("VIBRAVID_BOT_SECRET", raising=False)
    ArrMediaRequest.objects.all().delete()
    ArrWebhookEvent.objects.all().delete()
    now = timezone.now()
    rows = {
        "dune": ArrMediaRequest.objects.create(
            title="Dune", content_type="movie", arr_source="radarr", arr_id=1, tmdb_id="438631", status="completed"),
        "alien": ArrMediaRequest.objects.create(
            title="Alien", content_type="movie", arr_source="radarr", arr_id=2, tmdb_id="348", status="failed"),
        "dark": ArrMediaRequest.objects.create(
            title="Dark", content_type="serie", arr_source="sonarr", arr_id=1, tmdb_id="70523", tvdb_id="334824",
            season_number=1, episode_number=2, status="pending", last_synced_at=now),
    }
    for age, name in enumerate(["dune", "dark", "alien"]):
        # update() bypasses auto_now
        ArrMediaRequest.objects.filter(pk=rows[name].pk).update(updated_at=now - timedelta(hours=age))
    yield rows
    ArrMediaRequest.objects.all().delete()
    ArrWebhookEvent.objects.all().delete()


def _titles(client, **params):
    response = client.get(REQUESTS_URL, params)
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == len(data["items"])
    return [item["title"] for item in data["items"]]


def _last_errors(client):
    return {item["title"]: item["last_error"] for item in client.get(REQUESTS_URL).json()["items"]}


def test_bot_requests_are_sorted_by_last_update(client, arr_requests):
    assert _titles(client) == ["Dune", "Dark", "Alien"]


@pytest.mark.parametrize(
    "params, expected",
    [
        ({"title": "dUn"}, ["Dune"]),
        ({"title": "nothing"}, []),
        ({"status": "failed"}, ["Alien"]),
        ({"source": "sonarr"}, ["Dark"]),
        ({"source": "radarr"}, ["Dune", "Alien"]),
        ({"tmdb_id": "348"}, ["Alien"]),
        ({"tmdb_id": "34"}, []),
        ({"tvdb_id": "334824"}, ["Dark"]),
        ({"source": "radarr", "status": "completed"}, ["Dune"]),
    ],
)
def test_bot_requests_filters(client, arr_requests, params, expected):
    assert _titles(client, **params) == expected


@pytest.mark.parametrize("name, allowed", [("status", ArrMediaRequest.Status.values), ("source", ["sonarr", "radarr"])])
def test_bot_requests_reject_an_unknown_choice(client, arr_requests, name, allowed):
    response = client.get(REQUESTS_URL, {name: "bogus"})

    assert response.status_code == 400
    assert name in response.json()["error"]
    assert all(value in response.json()["error"] for value in allowed)


def test_bot_requests_item_fields(client, arr_requests):
    item = client.get(REQUESTS_URL, {"title": "Dark"}).json()["items"][0]

    assert set(item) == ITEM_KEYS
    assert (item["season_number"], item["episode_number"], item["arr_id"]) == (1, 2, 1)
    for name in ("created_at", "updated_at", "last_synced_at"):
        assert parse_datetime(item[name]).tzinfo is not None
    assert item["last_webhook_at"] is None


def test_bot_requests_limit_is_capped_and_count_is_the_filtered_total(client, arr_requests):
    ArrMediaRequest.objects.bulk_create(
        ArrMediaRequest(title=f"Bulk {n}", content_type="movie", arr_source="radarr", arr_id=100 + n) for n in range(205)
    )

    for params, size in (({}, 50), ({"limit": 2}, 2), ({"limit": 200}, 200), ({"limit": 1000}, 200), ({"limit": "x"}, 50),
                         ({"limit": 0}, 1), ({"limit": -5}, 1)):
        data = client.get(REQUESTS_URL, {"title": "Bulk", **params}).json()
        assert (data["count"], len(data["items"])) == (205, size), params


def _event(age_minutes, **fields):
    event = ArrWebhookEvent.objects.create(raw_payload={}, **{"event_type": "GRAB", **fields})
    ArrWebhookEvent.objects.filter(pk=event.pk).update(received_at=timezone.now() - timedelta(minutes=age_minutes))


def test_bot_requests_last_error_is_that_of_the_newest_event_of_the_movie(client, arr_requests):
    _event(10, source="radarr", arr_item_id=1, error="old")
    _event(5, source="radarr", arr_item_id=1, error="new")
    assert _last_errors(client) == {"Dune": "new", "Alien": None, "Dark": None}

    _event(1, source="radarr", arr_item_id=1)  # the newest event went fine
    assert _last_errors(client)["Dune"] is None


def test_bot_requests_last_error_covers_seerr_events_of_a_movie(client, arr_requests):
    _event(5, source="seerr", media_type="movie", tmdb_id="348", error="seerr failed")
    _event(4, source="seerr", media_type="tv", tmdb_id="438631", error="a series that shares the movie's TMDB number")

    assert _last_errors(client) == {"Dune": None, "Alien": "seerr failed", "Dark": None}


def test_bot_requests_last_error_skips_events_that_were_never_attempted(client, arr_requests):
    _event(5, source="radarr", arr_item_id=1, error="real")
    _event(2, source="radarr", arr_item_id=1, event_type="TEST")
    _event(1, source="seerr", media_type="movie", tmdb_id="438631", ignored_by_priority=True)

    assert _last_errors(client)["Dune"] == "real"


def test_bot_requests_last_error_is_null_for_series(client, arr_requests):
    _event(1, source="sonarr", media_type="tv", arr_item_id=1, tmdb_id="70523", error="some other episode")

    assert _last_errors(client)["Dark"] is None


def test_bot_requests_only_read_the_database(client, arr_requests):
    with CaptureQueriesContext(connection) as queries:
        client.get(REQUESTS_URL)

    assert queries.captured_queries
    assert all(query["sql"].startswith("SELECT") for query in queries.captured_queries)


# --- ARR webhooks ------------------------------------------------------------------------------------------------------------

def _arr_config(monkeypatch, **overrides):
    config = {"enabled": True, "enable_seerr_webhook": True, "enable_sonarr_webhook": True, "enable_radarr_webhook": True}
    config.update(overrides)
    monkeypatch.setattr(arr_service, "_load_arr_config", lambda: config)


@pytest.mark.parametrize("url, section, flag", WEBHOOKS)
def test_webhook_is_ignored_when_arr_is_disabled(client, monkeypatch, url, section, flag):
    _arr_config(monkeypatch, enabled=False)
    response = _post(client, url, {})

    assert response.status_code == 200 and response.json()["status"] == "disabled"


@pytest.mark.parametrize("url, section, flag", WEBHOOKS)
def test_webhook_is_ignored_when_its_own_switch_is_off(client, monkeypatch, url, section, flag):
    _arr_config(monkeypatch, **{flag: False})
    response = _post(client, url, {})

    assert response.status_code == 200 and response.json()["status"] == "disabled"


@pytest.mark.parametrize("url, section, flag", WEBHOOKS)
def test_webhook_rejects_a_missing_or_wrong_token(client, monkeypatch, url, section, flag):
    _arr_config(monkeypatch, **{section: {"webhook_secret": SECRET}})

    assert _post(client, url, {}).status_code == 403
    assert _post(client, url, {}, headers={"X-Webhook-Token": "wrong"}).status_code == 403


@pytest.mark.parametrize("url, section, flag", WEBHOOKS)
def test_webhook_with_the_right_token_still_validates_the_body(client, monkeypatch, url, section, flag):
    _arr_config(monkeypatch, **{section: {"webhook_secret": SECRET}})
    response = client.post(url, data="not json", content_type="application/json", headers={"X-Webhook-Token": SECRET})

    assert response.status_code == 400
    assert response.json()["message"] == "Invalid JSON"


@pytest.mark.parametrize("url, section, flag", WEBHOOKS)
@pytest.mark.parametrize("valid_token", [False, True])
def test_webhook_does_not_log_auth_headers_or_raw_body(client, monkeypatch, caplog, url, section, flag, valid_token):
    secret = "webhook-secret-should-not-be-logged"
    supplied_token = secret if valid_token else "incorrect-token-should-not-be-logged"
    _arr_config(monkeypatch, **{section: {"webhook_secret": secret}})

    with caplog.at_level(logging.INFO, logger="searchapp.views.arr"):
        response = client.post(
            url,
            data="invalid-json-with-sensitive-body-value",
            content_type="application/json",
            headers={
                "X-Webhook-Token": supplied_token,
                "Authorization": "Bearer sensitive-authorization-value",
            },
        )

    assert response.status_code == (400 if valid_token else 403)
    for sensitive in (
        secret,
        supplied_token,
        "sensitive-authorization-value",
        "sensitive-body-value",
    ):
        assert sensitive not in caplog.text


@pytest.mark.parametrize("url, section, flag", WEBHOOKS)
def test_webhook_does_not_log_parsed_test_payload(client, monkeypatch, caplog, url, section, flag):
    secret = "webhook-secret-should-not-be-logged"
    _arr_config(monkeypatch, **{section: {"webhook_secret": secret}})
    payload = {
        "notification_type": "TEST_NOTIFICATION",
        "eventType": "Test",
        "media": {"media_type": "movie"},
        "series": {"id": 1},
        "movie": {"id": 1},
        "private": "sensitive-json-payload-value",
    }

    with caplog.at_level(logging.INFO, logger="searchapp.views.arr"):
        response = _post(client, url, payload, headers={"X-Webhook-Token": secret})

    assert response.status_code == 200
    assert secret not in caplog.text
    assert "sensitive-json-payload-value" not in caplog.text
