"""/healthz: answers liveness/readiness probes without a login and whatever Host header the probe sends."""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "GUI"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "webgui.settings")

import django

django.setup()

from django.test import Client, override_settings


@pytest.fixture
def auth_on(monkeypatch):
    monkeypatch.setenv("VIBRAVID_USERNAME", "admin")
    monkeypatch.setenv("VIBRAVID_PASSWORD", "s3cret")


@override_settings(ALLOWED_HOSTS=["vibravid.example"])
def test_healthz_ok_with_login_and_unknown_host(auth_on):
    # A kubelet probe sends the pod IP as Host, which is never in ALLOWED_HOSTS.
    response = Client().get("/healthz", HTTP_HOST="10.42.0.17:8000")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@override_settings(ALLOWED_HOSTS=["vibravid.example"])
def test_healthz_trailing_slash_and_head(auth_on):
    client = Client()
    assert client.get("/healthz/", HTTP_HOST="10.42.0.17").status_code == 200
    assert client.head("/healthz", HTTP_HOST="10.42.0.17").status_code == 200


@override_settings(ALLOWED_HOSTS=["vibravid.example"])
def test_other_paths_still_check_host(auth_on):
    assert Client().get("/settings/", HTTP_HOST="10.42.0.17").status_code == 400


def test_healthz_rejects_writes(auth_on):
    assert Client().post("/healthz", HTTP_HOST="127.0.0.1").status_code == 405
