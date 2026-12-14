import datetime as dt
import os

import pytest
from bs4 import BeautifulSoup

from ukhe import engine as E

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture_text(name: str) -> str:
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def soup(name: str) -> BeautifulSoup:
    return BeautifulSoup(fixture_text(name), "lxml")


@pytest.fixture
def src():
    return E.Source(Organisation="Test Society", Organisation_URL="https://example.org", County="Dorset",
                    Default_town="Cerne Abbas", Default_postcode="DT2 7GY")


@pytest.fixture
def today(monkeypatch):
    """Pin 'today' so the fixtures' dates stay in the future whatever day the tests run."""
    def set_today(d=dt.date(2026, 10, 1)):
        monkeypatch.setattr(E, "TODAY", d)
        return d
    set_today()
    return set_today


@pytest.fixture
def geo(tmp_path):
    """A geocoder that never goes online, with the fixtures' postcodes already known."""
    g = E.Geocoder(str(tmp_path / "pc.json"), enabled=False)
    g.cache.update({"DT2 7GY": {"lat": 50.81, "lon": -2.48, "town": "Cerne Abbas", "district": "Dorset"},
                    "DT1 1HF": {"lat": 50.71, "lon": -2.44, "town": "Dorchester", "district": "Dorset"},
                    "TQ12 3BW": {"lat": 50.55, "lon": -3.61, "town": "Kingsteignton", "district": "Teignbridge"}})
    return g
