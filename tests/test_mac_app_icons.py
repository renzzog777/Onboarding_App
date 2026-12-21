"""Apps Version Control: optional app icons, normalized to one size."""
import io
import os

import pytest
from PIL import Image

import app as app_module
import database as db
import mac_app_icons
from test_mac_apps import add_app, app_id, clean, it  # noqa: F401  (clean is autouse)


def image_bytes(size=(100, 50), fmt="PNG", mode="RGBA", color=(200, 30, 30, 255), pad=0):
    im = Image.new(mode, (size[0] + 2 * pad, size[1] + 2 * pad), (0, 0, 0, 0) if mode == "RGBA" else "white")
    im.paste(Image.new(mode, size, color if mode == "RGBA" else color[:3]), (pad, pad))
    out = io.BytesIO()
    im.save(out, fmt, **({"sizes": [size]} if fmt == "ICO" else {}))
    return out.getvalue()


def opened(png):
    return Image.open(io.BytesIO(png))


@pytest.mark.parametrize("fmt,mode", [("PNG", "RGBA"), ("JPEG", "RGB"), ("GIF", "RGB"), ("WEBP", "RGBA"),
                                      ("BMP", "RGB"), ("ICO", "RGBA")])
def test_every_format_comes_out_256_png(fmt, mode):
    im = opened(mac_app_icons.normalize(image_bytes((64, 64), fmt, mode)))
    assert im.format == "PNG" and im.size == (256, 256) and im.mode == "RGBA"


def test_macos_icns():
    im = Image.new("RGBA", (512, 512), (20, 120, 220, 255))
    out = io.BytesIO()
    im.save(out, "ICNS")
    assert opened(mac_app_icons.normalize(out.getvalue())).size == (256, 256)


def test_trims_transparent_edges_and_keeps_proportions():
    small_padded = opened(mac_app_icons.normalize(image_bytes((40, 20), pad=30)))
    big = opened(mac_app_icons.normalize(image_bytes((1000, 500))))
    for im in (small_padded, big):  # both fill the full width, centred, transparent above and below
        assert im.getchannel("A").getbbox() == (0, 64, 256, 192)
        assert im.getpixel((128, 128)) == (200, 30, 30, 255) and im.getpixel((128, 10))[3] == 0


@pytest.mark.parametrize("data,message", [
    (b"", "Choose an image"),
    (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "not an image"),
    (b"x" * (5 * 1024 * 1024 + 1), "over 5 MB"),
    (image_bytes((10, 10), color=(0, 0, 0, 0)), "completely transparent"),
])
def test_bad_uploads_are_refused(data, message):
    with pytest.raises(mac_app_icons.IconError, match=message):
        mac_app_icons.normalize(data)


def icon_at(i):
    with db.get_conn() as conn:
        return conn.execute("SELECT icon_at FROM mac_apps WHERE id = ?", (i,)).fetchone()["icon_at"]


def test_upload_replace_remove_and_delete(it):
    add_app(it)
    i = app_id()
    page = it.get(f"/it/apps/{i}").data.decode()
    assert 'app-icon-blank" aria-hidden="true">M</span>' in page and "Upload icon" in page
    assert it.get(f"/it/apps/{i}/icon.png").status_code == 404

    r = it.post(f"/it/apps/{i}/icon", data={"icon": (io.BytesIO(image_bytes((300, 300), "JPEG", "RGB")), "teams.jpg")},
                content_type="multipart/form-data")
    assert r.status_code == 302 and icon_at(i)
    png = it.get(f"/it/apps/{i}/icon.png")
    assert png.mimetype == "image/png" and opened(png.data).size == (256, 256)
    for url in (f"/it/apps/{i}", "/it/apps", f"/it/apps/{i}/timeline"):
        assert f"/it/apps/{i}/icon.png?v=" in it.get(url).data.decode()

    first = icon_at(i)
    bad = it.post(f"/it/apps/{i}/icon", data={"icon": (io.BytesIO(b"not an image"), "x.png")},
                  content_type="multipart/form-data")
    assert bad.status_code == 400 and "Icon: That file is not an image" in bad.data.decode() and icon_at(i) == first

    it.post(f"/it/apps/{i}/icon", data={"icon": (io.BytesIO(image_bytes()), "new.png")}, content_type="multipart/form-data")
    with db.get_conn() as conn:
        log = [r["message"] for r in conn.execute("SELECT message FROM mac_app_log WHERE app_id = ? ORDER BY id", (i,))]
    assert "Icon uploaded" in log and "Icon replaced" in log

    it.post(f"/it/apps/{i}/icon/delete")
    assert icon_at(i) == "" and not os.path.exists(mac_app_icons.path(i))
    assert it.get(f"/it/apps/{i}/icon.png").status_code == 404

    it.post(f"/it/apps/{i}/icon", data={"icon": (io.BytesIO(image_bytes()), "a.png")}, content_type="multipart/form-data")
    it.post(f"/it/apps/{i}/delete")
    assert not os.path.exists(mac_app_icons.path(i))
    assert app_module.app.test_client().get(f"/it/apps/{i}/icon.png").status_code == 302  # IT login needed


def test_icon_on_add_app(it):
    r = add_app(it, name="Zoom", icon=(io.BytesIO(image_bytes()), "zoom.png"))
    assert r.status_code == 302 and icon_at(app_id("Zoom"))
    r = add_app(it, name="Slack", icon=(io.BytesIO(b"nope"), "slack.png"))
    assert r.status_code == 400 and "Icon: That file is not an image" in r.data.decode()
    with db.get_conn() as conn:
        assert conn.execute("SELECT 1 FROM mac_apps WHERE name = 'Slack'").fetchone() is None
    assert add_app(it, name="Okta", icon=(io.BytesIO(b""), "")).status_code == 302 and icon_at(app_id("Okta")) == ""
