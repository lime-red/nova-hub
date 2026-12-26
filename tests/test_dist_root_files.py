"""The hub serves the icons at the root of the build, and nothing else from there (#304)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
from main import app

PUBLIC = Path(__file__).parent.parent / "frontend" / "public"
SPA = b"<!DOCTYPE html><html><body><div id=app></div></body></html>"


@pytest.fixture
def dist(tmp_path, monkeypatch):
    """A build in tmp_path, laid out as Vite lays out frontend/public/ in dist."""
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_bytes(SPA)
    for name in main.DIST_ROOT_FILES:
        (root / name).write_bytes((PUBLIC / name).read_bytes())
    (tmp_path / "secret.txt").write_text("outside dist")
    (root / "robots.txt").write_text("in dist, not listed")
    monkeypatch.setattr(main, "FRONTEND_DIST", root)
    return root


def test_the_icons_exist_in_public():
    ico = (PUBLIC / "favicon.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00"  # ICO, type 1
    assert int.from_bytes(ico[4:6], "little") == 3  # 16, 32 and 48 px
    sizes = {ico[6 + 16 * i] for i in range(3)}
    assert sizes == {16, 32, 48}
    png = (PUBLIC / "apple-touch-icon.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert int.from_bytes(png[16:20], "big") == 180
    assert int.from_bytes(png[20:24], "big") == 180


def test_index_html_links_them():
    index = (PUBLIC.parent / "index.html").read_text()
    assert 'href="/favicon.ico"' in index
    assert 'href="/favicon.svg"' in index
    assert 'rel="apple-touch-icon" href="/apple-touch-icon.png"' in index
    assert "vite.svg" not in index


@pytest.mark.parametrize("name,media_type", [
    ("favicon.ico", "image/x-icon"),
    ("favicon.svg", "image/svg+xml"),
    ("apple-touch-icon.png", "image/png"),
])
def test_each_icon_is_served_with_its_bytes(dist, name, media_type):
    r = TestClient(app).get(f"/{name}")
    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == media_type
    assert r.content == (dist / name).read_bytes()


def test_spa_routes_still_get_the_spa(dist):
    r = TestClient(app).get("/leagues")
    assert r.status_code == 200
    assert r.content == SPA


def test_a_file_in_dist_but_not_listed_gets_the_spa(dist):
    assert TestClient(app).get("/robots.txt").content == SPA


@pytest.mark.parametrize("path", [
    "/../secret.txt",
    "/%2e%2e/secret.txt",
    "/favicon.ico/../../secret.txt",
    "/assets/..%2f..%2fsecret.txt",
])
def test_dot_dot_reaches_nothing_outside_dist(dist, path):
    r = TestClient(app).get(path)
    assert r.status_code in (200, 404)
    assert b"outside dist" not in r.content
    if r.status_code == 200:
        assert r.content == SPA


def test_a_missing_icon_is_a_404_not_the_spa(dist):
    (dist / "favicon.ico").unlink()
    r = TestClient(app).get("/favicon.ico")
    assert r.status_code == 404
    assert r.content != SPA
