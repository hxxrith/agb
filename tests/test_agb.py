"""Unit tests for agb (Agent Bridge)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agb.actions import (
    _escape_android_input_text,
    get_app_logs,
    hide_keyboard,
    open_target,
    run_doctor,
    run_script,
    scroll_until,
    swipe,
    tap,
    type_text,
)
from agb.adb import AdbError, parse_devices_output
from agb.annotate import save_screenshot
from agb.cli import _extract_global_flags, main
from agb.headless import get_active_display_id, parse_displays_output
from agb.mcp_server import TOOLS, handle_message, serve_stdio
from agb.ocr import detect_captcha, inspect_screen, parse_indra_json
from agb.popup import detect_popup, dismiss_popups
from agb.ui import (
    capture_snapshot,
    find_elements,
    load_snapshot,
    parse_ui_xml,
    resolve_target,
    save_snapshot,
)
from agb.wifi import (
    load_last_endpoint,
    normalize_endpoint,
    parse_wlan_ip,
    wifi_connect,
    wifi_disconnect,
    wifi_pair,
)

SAMPLE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[0,0][720,1544]">
    <node index="1" text="Search settings" resource-id="com.android.settings:id/search_bar" class="android.widget.EditText" package="com.android.settings" content-desc="Search" checkable="false" checked="false" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" long-clickable="true" password="false" selected="false" bounds="[40,100][680,180]" />
    <node index="2" text="Network &amp; internet" resource-id="android:id/title" class="android.widget.TextView" package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="true" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[40,220][680,300]" />
    <node index="3" text="Wi-Fi, mobile, hotspot" resource-id="android:id/summary" class="android.widget.TextView" package="com.android.settings" content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[40,300][680,350]" />
    <node index="4" text="" resource-id="com.android.settings:id/wifi_switch" class="android.widget.Switch" package="com.android.settings" content-desc="Wi-Fi toggle" checkable="true" checked="true" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[600,400][700,460]" />
  </node>
</hierarchy>
"""


@pytest.fixture(autouse=True)
def _isolate_agb_cache(monkeypatch, tmp_path):
    """Prevent active live headless/snapshot cache in ~/.agb/cache from leaking into unit tests."""
    from agb import actions as _actions

    _actions._SCREEN_SIZE_CACHE.clear()
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path / "agb_cache"))
    monkeypatch.delenv("AGB_DISPLAY", raising=False)


def test_parse_devices_output():
    raw = """List of devices attached
ZH95Z9VGIVBIVOMR       device product:1904 model:vivo_1904 device:1904 transport_id:97
emulator-5554          offline
"""
    devs = parse_devices_output(raw)
    assert len(devs) == 2
    assert devs[0].serial == "ZH95Z9VGIVBIVOMR"
    assert devs[0].state == "device"
    assert devs[0].model == "vivo_1904"
    assert devs[1].serial == "emulator-5554"
    assert devs[1].state == "offline"


def test_parse_ui_xml_roles_and_filtering():
    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1")
    assert snap.package == "com.android.settings"
    # FrameLayout excluded by default; 4 meaningful nodes included
    assert len(snap.elements) == 4
    assert snap.elements[0].ref == "@e1"
    assert snap.elements[0].role == "input"
    assert snap.elements[0].center == (360, 140)
    assert snap.elements[3].role == "switch"
    assert snap.elements[3].checked is True

    snap_i = parse_ui_xml(SAMPLE_XML, serial="DEV1", interactive_only=True)
    assert len(snap_i.elements) == 3  # summary TextView excluded

    snap_all = parse_ui_xml(SAMPLE_XML, serial="DEV1", include_all=True)
    assert len(snap_all.elements) == 5  # FrameLayout included


def test_find_elements_modes():
    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1")
    assert find_elements(snap, "@e2")[0].text == "Network & internet"
    assert find_elements(snap, "id:search_bar")[0].ref == "@e1"
    assert find_elements(snap, "desc:Wi-Fi toggle")[0].ref == "@e4"
    assert find_elements(snap, "role:input")[0].ref == "@e1"
    assert find_elements(snap, "network")[0].ref == "@e2"


def test_snapshot_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1")
    save_snapshot(snap)
    loaded = load_snapshot("DEV1")
    assert loaded is not None
    assert loaded.serial == "DEV1"
    assert len(loaded.elements) == 4
    assert loaded.by_ref("@e4").checked is True


def test_resolve_target_coords_and_ref(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1")
    save_snapshot(snap)

    fake_adb = MagicMock()
    fake_adb.resolve_serial.return_value = "DEV1"
    fake_fc = MagicMock(serial="DEV1")
    monkeypatch.setattr("agb.ui.ensure_fast_client", lambda adb: fake_fc)

    x, y, el = resolve_target(fake_adb, "120,340")
    assert (x, y, el) == (120, 340, None)

    x, y, el = resolve_target(fake_adb, "@e1")
    assert (x, y) == (360, 140)
    assert el is not None and el.short_id == "search_bar"


def test_escape_android_input_text():
    assert _escape_android_input_text("hello world") == "hello%sworld"
    assert _escape_android_input_text("a&b;c") == r"a\&b\;c"


def test_swipe_and_scroll_semantics(monkeypatch):
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.device_info.return_value = {"displayWidth": 1000, "displayHeight": 2000}
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)

    res_swipe = swipe(fake_adb, "up", duration_ms=300, distance=0.5, scroll_semantics=False)
    assert res_swipe["from"] == [500, 1500]
    assert res_swipe["to"] == [500, 500]
    assert fake_fc.swipe.called

    # scroll down drags finger UP (y decreases) while staying clear of sticky header/footer bars
    res_scroll = swipe(fake_adb, "down", duration_ms=350, distance=0.5, scroll_semantics=True)
    assert res_scroll["from"][1] > res_scroll["to"][1]
    assert 200 <= res_scroll["to"][1] < res_scroll["from"][1] <= 1600


def test_extract_global_flags():
    serial, as_json, rest = _extract_global_flags(["snapshot", "--json", "-s", "ABC"])
    assert serial == "ABC"
    assert as_json is True
    assert rest == ["snapshot"]

    # Passthrough after `adb` must NOT strip flags
    serial2, as_json2, rest2 = _extract_global_flags(["-s", "ABC", "adb", "shell", "-x", "--json"])
    assert serial2 == "ABC"
    assert as_json2 is False
    assert rest2 == ["adb", "shell", "-x", "--json"]


def test_annotated_screenshot(tmp_path, monkeypatch):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (720, 1544), color=(30, 30, 30)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.screenshot_bytes.return_value = png_bytes
    monkeypatch.setattr("agb.annotate.ensure_fast_client", lambda adb: fake_fc)

    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1")
    out_file = tmp_path / "shot.png"
    info = save_screenshot(
        fake_adb,
        out_path=out_file,
        annotate_snapshot=snap,
        interactive_only=True,
        max_width=360,
    )
    assert out_file.is_file()
    assert info["annotated"] is True
    assert info["annotated_elements"] == 3
    assert info["width"] == 360


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "agb 0.11.0" in capsys.readouterr().out


def test_popup_detect_shopee_banner():
    xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="" resource-id="com.shopee.my:id/cart_btn" class="android.widget.ImageView" package="com.shopee.my" content-desc="" clickable="true" bounds="[536,70][628,150]" />
  <node text="" resource-id="com.shopee.my:id/popup_banner_image" class="android.widget.ImageView" package="com.shopee.my" content-desc="" clickable="true" bounds="[80,374][640,1070]" />
  <node text="" resource-id="" class="android.view.View" package="com.shopee.my" content-desc="" clickable="true" bounds="[592,358][656,422]" />
</hierarchy>"""
    snap = parse_ui_xml(xml, serial="DEV1")
    cand = detect_popup(snap)
    assert cand is not None
    assert cand.kind == "popup_banner"
    assert cand.element.center == (624, 390)


def test_popup_no_false_positive_on_home_without_banner():
    xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="" resource-id="com.shopee.my:id/cart_btn" class="android.widget.ImageView" package="com.shopee.my" content-desc="" clickable="true" bounds="[536,70][628,150]" />
  <node text="" resource-id="" class="android.view.ViewGroup" package="com.shopee.my" content-desc="home_square_icon_wellness_club" clickable="true" bounds="[641,294][704,468]" />
  <node text="Wellness Club" resource-id="com.shopee.my:id/title" class="android.widget.TextView" package="com.shopee.my" content-desc="" clickable="false" bounds="[649,406][704,452]" />
</hierarchy>"""
    snap = parse_ui_xml(xml, serial="DEV1")
    assert detect_popup(snap) is None


def test_popup_detect_modal_ok_and_permission_guard():
    modal_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="Sorry, this product is too popular and currently out of stock" resource-id="" class="android.widget.TextView" package="com.shopee.my" content-desc="" clickable="false" bounds="[95,693][625,756]" />
  <node text="OK" resource-id="" class="android.widget.TextView" package="com.shopee.my" content-desc="" clickable="true" bounds="[338,825][383,865]" />
</hierarchy>"""
    cand = detect_popup(parse_ui_xml(modal_xml, serial="DEV1"))
    assert cand is not None
    assert cand.kind == "dialog_button"
    assert cand.element.text == "OK"

    perm_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="Allow Shopee to access your location?" resource-id="com.android.permissioncontroller:id/permission_message" class="android.widget.TextView" package="com.android.permissioncontroller" content-desc="" clickable="false" bounds="[40,500][680,600]" />
  <node text="While using the app" resource-id="com.android.permissioncontroller:id/permission_allow_foreground_only_button" class="android.widget.Button" package="com.android.permissioncontroller" content-desc="" clickable="true" bounds="[40,700][680,780]" />
</hierarchy>"""
    perm_snap = parse_ui_xml(perm_xml, serial="DEV1")
    assert detect_popup(perm_snap, allow_permissions=False) is None
    cand_allow = detect_popup(perm_snap, allow_permissions=True)
    assert cand_allow is not None
    assert cand_allow.kind == "permission"


def test_dismiss_popups_dry_run(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="Skip Ad" resource-id="com.demo:id/btn_skip" class="android.widget.Button" package="com.demo" content-desc="" clickable="true" bounds="[500,50][680,110]" />
</hierarchy>"""
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.dump_hierarchy.return_value = xml
    monkeypatch.setattr("agb.popup.ensure_fast_client", lambda adb: fake_fc)

    res = dismiss_popups(fake_adb, dry_run=True)
    assert res["count"] == 1
    assert res["dismissed"][0]["tapped"] is False
    assert not fake_fc.click.called


def test_parse_ui_xml_filters_systemui_and_keyboard_by_default():
    xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="23:10" resource-id="com.android.systemui:id/clock" class="android.widget.TextView" package="com.android.systemui" content-desc="" clickable="false" bounds="[120,0][193,56]" />
  <node text="q" resource-id="com.google.android.inputmethod.latin:id/key" class="android.widget.TextView" package="com.google.android.inputmethod.latin" content-desc="q" clickable="true" bounds="[14,1134][83,1235]" />
  <node text="Siblings S&amp;S" resource-id="com.whatsapp:id/name" class="android.widget.TextView" package="com.whatsapp" content-desc="" clickable="true" bounds="[144,274][447,316]" />
</hierarchy>"""
    snap = parse_ui_xml(xml, serial="DEV1")
    assert snap.package == "com.whatsapp"
    assert len(snap.elements) == 1
    assert snap.elements[0].text == "Siblings S&S"

    snap_all = parse_ui_xml(xml, serial="DEV1", include_all=True)
    assert len(snap_all.elements) == 3


def test_parse_ui_xml_tail_preserves_refs():
    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1", max_elements=2, tail=True)
    assert len(snap.elements) == 2
    assert [e.ref for e in snap.elements] == ["@e3", "@e4"]


def test_hide_keyboard_only_when_visible(monkeypatch):
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)

    fake_adb.shell.return_value = "mInputShown=false"
    res_closed = hide_keyboard(fake_adb)
    assert res_closed["hidden"] is False
    assert not fake_fc.press_key_code.called

    fake_adb.shell.return_value = "mInputShown=true"
    res_open = hide_keyboard(fake_adb)
    assert res_open["hidden"] is True
    fake_fc.press_key_code.assert_called_once_with(4)


def test_scroll_until_finds_on_second_scroll(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    xml_page1 = """<?xml version='1.0' encoding='UTF-8'?><hierarchy rotation="0">
      <node text="Item A" resource-id="" class="android.widget.TextView" package="com.demo" content-desc="" clickable="true" bounds="[40,300][680,400]" />
    </hierarchy>"""
    xml_page2 = """<?xml version='1.0' encoding='UTF-8'?><hierarchy rotation="0">
      <node text="Target Item" resource-id="" class="android.widget.TextView" package="com.demo" content-desc="" clickable="true" bounds="[40,300][680,400]" />
    </hierarchy>"""

    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.device_info.return_value = {"displayWidth": 720, "displayHeight": 1544}
    fake_fc.dump_hierarchy.side_effect = [xml_page1, xml_page2]
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)
    monkeypatch.setattr("agb.ui.ensure_fast_client", lambda adb: fake_fc)

    res = scroll_until(fake_adb, "Target Item", max_scrolls=5, delay=0)
    assert res["found"] is True
    assert res["scrolls"] == 1
    assert res["element"]["text"] == "Target Item"
    assert fake_fc.swipe.call_count == 1


def test_run_script_stdin_and_do_chaining(monkeypatch, capsys):
    fake_adb = MagicMock()
    monkeypatch.setattr("sys.stdin", io.StringIO('[{"action": "sleep", "seconds": 0}]'))
    res = run_script(fake_adb, "-")
    assert res["script"] == "<stdin>"
    assert res["completed"] == 1

    # Test `agb do` rejects nested `do`
    rc = main(["do", "do state"])
    assert rc == 2


def test_wifi_ip_and_endpoint_helpers():
    route_out = "192.168.1.0/24 dev wlan0 proto kernel scope link src 192.168.1.42"
    assert parse_wlan_ip(route_out) == "192.168.1.42"

    addr_out = "inet 10.0.0.15/24 brd 10.0.0.255 scope global wlan0"
    assert parse_wlan_ip(addr_out) == "10.0.0.15"

    assert normalize_endpoint("192.168.1.42") == "192.168.1.42:5555"
    assert normalize_endpoint("192.168.1.42:41235") == "192.168.1.42:41235"


def test_wifi_connect_pair_disconnect(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))

    fake_adb = MagicMock()
    fake_adb._run.return_value = MagicMock(returncode=0, stdout="connected to 192.168.1.42:5555", stderr="")

    res = wifi_connect(fake_adb, "192.168.1.42")
    assert res["endpoint"] == "192.168.1.42:5555"
    assert load_last_endpoint() == "192.168.1.42:5555"

    # Reconnect without args uses cached endpoint
    res2 = wifi_connect(fake_adb, None)
    assert res2["endpoint"] == "192.168.1.42:5555"

    # Pair requires explicit host:port
    with pytest.raises(AdbError):
        wifi_pair(fake_adb, "192.168.1.42", "123456")

    fake_adb._run.return_value = MagicMock(returncode=0, stdout="Successfully paired to 192.168.1.42:37123", stderr="")
    res_p = wifi_pair(fake_adb, "192.168.1.42:37123", "123456")
    assert res_p["endpoint"] == "192.168.1.42:37123"

    fake_adb._run.return_value = MagicMock(returncode=0, stdout="disconnected everything", stderr="")
    res_d = wifi_disconnect(fake_adb, None)
    assert res_d["endpoint"] == "all"


def test_webview_opaque_detection():
    chrome_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node text="m.youtube.com" resource-id="com.android.chrome:id/url_bar" class="android.widget.EditText" package="com.android.chrome" content-desc="" clickable="true" bounds="[120,60][520,140]" />
  <node text="" resource-id="com.android.chrome:id/compositor_view_holder" class="android.webkit.WebView" package="com.android.chrome" content-desc="" clickable="false" bounds="[0,168][720,1544]" />
</hierarchy>"""
    snap = parse_ui_xml(chrome_xml, serial="DEV1")
    assert snap.webview_opaque is True

    native_snap = parse_ui_xml(SAMPLE_XML, serial="DEV1")
    assert native_snap.webview_opaque is False


def test_screenshot_with_coordinate_grid(tmp_path, monkeypatch):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (720, 1544), color=(20, 20, 20)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.screenshot_bytes.return_value = png_bytes
    monkeypatch.setattr("agb.annotate.ensure_fast_client", lambda adb: fake_fc)

    out_file = tmp_path / "grid.png"
    info = save_screenshot(fake_adb, out_path=out_file, grid=True, grid_step=120, max_width=360)
    assert out_file.is_file()
    assert info["grid"] is True
    assert info["device_size"] == [720, 1544]
    assert info["width"] == 360


def test_pause_command_in_do(monkeypatch, capsys):
    # Must work on machines/CI runners where `adb` is not installed on PATH.
    monkeypatch.setattr(
        "agb.adb.find_adb_binary",
        lambda: (_ for _ in ()).throw(AdbError("adb not found on PATH")),
    )
    rc = main(["do", "pause 0", "delay 0"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "paused 0s" in out


def test_parse_indra_json_filters_low_conf_and_status_bar():
    raw = json.dumps(
        {
            "file": "shot.png",
            "page": 0,
            "lines": [
                {"box": [20.0, 10.0, 120.0, 35.0], "text": "23:42", "conf": 0.99},
                {"box": [50.0, 200.0, 150.0, 230.0], "text": "noise", "conf": 0.20},
                {"box": [96.0, 520.0, 460.0, 560.0], "text": "KAMI IKUT NELAYAN", "conf": 0.99},
                {"box": [290.0, 750.0, 400.0, 780.0], "text": "Subscribed", "conf": 0.98},
            ],
        }
    )
    snap = parse_indra_json(raw, serial="DEV1", package="com.android.chrome")
    assert len(snap.elements) == 2
    assert snap.elements[0].ref == "@e1"
    assert snap.elements[0].role == "ocr"
    assert snap.elements[0].text == "KAMI IKUT NELAYAN"
    assert snap.elements[0].clickable is True
    assert snap.elements[1].text == "Subscribed"


def test_inspect_screen_uses_indra_ocr_for_opaque_webview(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    chrome_xml = """<?xml version='1.0' encoding='UTF-8'?><hierarchy rotation="0">
      <node text="m.youtube.com" resource-id="com.android.chrome:id/url_bar" class="android.widget.EditText" package="com.android.chrome" content-desc="" clickable="true" bounds="[120,60][520,140]" />
      <node text="" resource-id="com.android.chrome:id/web" class="android.webkit.WebView" package="com.android.chrome" content-desc="" clickable="false" bounds="[0,168][720,1544]" />
    </hierarchy>"""
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.dump_hierarchy.return_value = chrome_xml
    monkeypatch.setattr("agb.ocr.ensure_fast_client", lambda adb: fake_fc)
    monkeypatch.setattr("agb.ui.ensure_fast_client", lambda adb: fake_fc)

    ocr_snap = parse_indra_json(
        json.dumps({"lines": [{"box": [100, 400, 400, 450], "text": "Play Video", "conf": 0.98}]}),
        serial="DEV1",
        package="com.android.chrome",
    )
    monkeypatch.setattr("agb.ocr.run_indra_ocr", lambda *a, **kw: ocr_snap)

    res = inspect_screen(fake_adb)
    assert res["mode"] == "indra_ocr"
    assert res["snapshot"].elements[0].text == "Play Video"


def test_inspect_screen_falls_back_to_screenshot_when_ocr_fails(tmp_path, monkeypatch):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (720, 1544), color=(15, 15, 15)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.screenshot_bytes.return_value = png_bytes
    monkeypatch.setattr("agb.ocr.ensure_fast_client", lambda adb: fake_fc)
    monkeypatch.setattr("agb.annotate.ensure_fast_client", lambda adb: fake_fc)
    monkeypatch.setattr("agb.ocr.run_indra_ocr", MagicMock(side_effect=AdbError("indra-ocr missing")))

    res = inspect_screen(fake_adb, force_ocr=True)
    assert res["mode"] == "screenshot_fallback"
    assert "indra-ocr missing" in res["ocr_error"]
    assert res["fallback"]["grid"] is True
    assert Path(res["fallback"]["path"]).is_file()
    Path(res["fallback"]["path"]).unlink(missing_ok=True)


def test_parse_indra_json_rescaling():
    raw = json.dumps({"lines": [{"box": [50.0, 100.0, 200.0, 140.0], "text": "YouTube", "conf": 0.99}]})
    snap = parse_indra_json(raw, serial="DEV1", scale_x=2.0, scale_y=2.0)
    assert len(snap.elements) == 1
    assert snap.elements[0].bounds == (100, 200, 400, 280)
    assert snap.elements[0].center == (250, 240)


def test_mcp_initialize_and_tools_list():
    init_resp = handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    )
    assert init_resp["result"]["serverInfo"]["name"] == "agb"
    assert init_resp["result"]["serverInfo"]["version"] == "0.11.0"

    # Notification returns None
    assert handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    list_resp = handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = [t["name"] for t in list_resp["result"]["tools"]]
    assert len(names) == len(TOOLS) == 12
    assert {"agb_state", "agb_inspect", "agb_tap", "agb_type", "agb_dismiss", "agb_screenshot"} <= set(names)


def test_mcp_tool_call_tap_and_screenshot_image(tmp_path, monkeypatch):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (720, 1544), color=(10, 10, 10)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    fake_fc = MagicMock(serial="DEV1")
    fake_fc.screenshot_bytes.return_value = png_bytes
    monkeypatch.setattr("agb.mcp_server.AdbClient", lambda serial=None: MagicMock(resolve_serial=lambda: "DEV1"))
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)
    monkeypatch.setattr("agb.annotate.ensure_fast_client", lambda adb: fake_fc)

    tap_resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "agb_tap", "arguments": {"target": "360,800"}},
        }
    )
    assert tap_resp["result"]["isError"] is False
    fake_fc.click.assert_called_once_with(360, 800)

    shot_path = tmp_path / "mcp_shot.png"
    shot_resp = handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "agb_screenshot", "arguments": {"out": str(shot_path), "max_width": 360}},
        }
    )
    assert shot_resp["result"]["isError"] is False
    types = [c["type"] for c in shot_resp["result"]["content"]]
    assert types == ["text", "image"]
    assert shot_resp["result"]["content"][1]["mimeType"] == "image/png"


def test_mcp_serve_stdio_roundtrip():
    reqs = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "unknown/method"}),
        ]
    ) + "\n"
    out = io.StringIO()
    assert serve_stdio(io.StringIO(reqs), out) == 0
    lines = [json.loads(ln) for ln in out.getvalue().splitlines() if ln.strip()]
    assert len(lines) == 3
    assert lines[0]["id"] == 1 and lines[0]["result"]["serverInfo"]["name"] == "agb"
    assert lines[1]["id"] == 2 and lines[1]["result"] == {}
    assert lines[2]["id"] == 3 and lines[2]["error"]["code"] == -32601


def test_type_unicode_uses_rpc_set_text_and_clipboard_fallback(monkeypatch):
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.set_text.return_value = True
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)

    res = type_text(fake_adb, "Ok siap 🙌🔥")
    assert res["method"] == "rpc_set_text"
    fake_fc.set_text.assert_called_once_with("Ok siap 🙌🔥", {"focused": True})

    # When setText returns False, Unicode falls back to clipboard paste (KEYCODE_PASTE=279)
    fake_fc.reset_mock()
    fake_fc.set_text.return_value = False
    res2 = type_text(fake_adb, "Salam 🌙")
    assert res2["method"] == "clipboard_paste"
    fake_fc.set_clipboard.assert_called_once_with("Salam 🌙")
    fake_fc.press_key_code.assert_called_once_with(279)


def test_get_app_logs_filters_by_pid_and_grep():
    fake_adb = MagicMock()
    fake_adb.shell.side_effect = [
        "12345\n",
        "--------- beginning of main\n"
        "12-15 00:50:01.000 E/Shopee (12345): Network timeout\n"
        "12-15 00:50:02.000 W/Shopee (12345): Retry attempt 1\n"
        "12-15 00:50:03.000 E/Shopee (12345): NullPointerException\n",
    ]
    res = get_app_logs(fake_adb, package="com.shopee.my", level="W", grep="nullpointer", tail=10)
    assert res["pid"] == "12345"
    assert res["count"] == 1
    assert "NullPointerException" in res["lines"][0]


def test_run_doctor_reports_checks(monkeypatch):
    monkeypatch.setattr("agb.actions.find_adb_binary", lambda: "/usr/bin/adb")
    monkeypatch.setattr("agb.actions.find_u2_apk", lambda: Path("/tmp/u2.apk"))
    fake_client = MagicMock()
    fake_client.list_devices.return_value = []
    monkeypatch.setattr("agb.actions.AdbClient", lambda **kw: fake_client)
    monkeypatch.setattr("agb.actions.ping_ocr_server", lambda: (False, 0.0))
    monkeypatch.setattr("agb.actions.find_indra_ocr_binary", lambda: "/usr/bin/indra-ocr")
    monkeypatch.setattr("agb.actions.find_indra_python", lambda: None)

    res = run_doctor()
    assert res["healthy"] is True
    names = [c["name"] for c in res["checks"]]
    assert {"adb", "u2_apk", "device", "indra_ocr", "pillow"} <= set(names)


def test_capture_snapshot_retries_transient_empty_hierarchy(tmp_path, monkeypatch):
    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    empty_xml = "<?xml version='1.0' encoding='UTF-8'?><hierarchy rotation='0' />"
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.dump_hierarchy.side_effect = [empty_xml, SAMPLE_XML]
    monkeypatch.setattr("agb.ui.ensure_fast_client", lambda adb: fake_fc)

    snap = capture_snapshot(fake_adb, save=True)
    assert len(snap.elements) == 4
    assert fake_fc.dump_hierarchy.call_count == 2


def test_detect_captcha_flags_slider_puzzle():
    raw = json.dumps(
        {"lines": [{"box": [223, 706, 579, 728], "text": "Please slide to complete the puzzle", "conf": 1.0}]}
    )
    snap = parse_indra_json(raw, serial="DEV1", package="com.shopee.my")
    assert detect_captcha(snap) == "Please slide to complete the puzzle"
    assert detect_captcha(parse_ui_xml(SAMPLE_XML, serial="DEV1")) is None


def test_type_multichar_ascii_avoids_adb_drop(monkeypatch):
    fake_adb = MagicMock()
    fake_fc = MagicMock(serial="DEV1")
    fake_fc.set_text.return_value = False
    fake_fc.set_clipboard.return_value = True
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)

    res = type_text(fake_adb, "usb c cable")
    assert res["method"] == "clipboard_paste"
    fake_fc.set_clipboard.assert_called_once_with("usb c cable")
    fake_fc.press_key_code.assert_called_once_with(279)


def test_headless_parse_displays_output():
    raw = """
    mDisplayId=0
      DisplayDeviceInfo{"Built-in Screen": uniqueId="local:0", 720 x 1544, density 320}
    mDisplayId=2
      DisplayDeviceInfo{"scrcpy": uniqueId="virtual:com.genymobile.scrcpy", 720 x 1544, density 320}
    """
    displays = parse_displays_output(raw)
    assert len(displays) == 2
    assert displays[0]["display_id"] == 0 and displays[0]["virtual"] is False
    assert displays[1]["display_id"] == 2 and displays[1]["virtual"] is True
    assert displays[1]["name"] == "scrcpy"


def test_headless_display_routing_for_tap_and_open(monkeypatch):
    monkeypatch.setenv("AGB_DISPLAY", "2")
    assert get_active_display_id() == 2

    fake_adb = MagicMock()
    fake_adb._explicit_serial = "DEV1"
    res_tap = tap(fake_adb, "360,800")
    assert res_tap["display_id"] == 2
    fake_adb.shell.assert_called_with("input -d 2 tap 360 800")

    fake_adb.reset_mock()
    fake_adb.shell.side_effect = [
        "package:com.whatsapp\n",
        "priority=0\ncom.whatsapp/.Main\n",
        "Starting: Intent { cmp=com.whatsapp/.Main }\n",
    ]
    res_open = open_target(fake_adb, "whatsapp")
    assert res_open["display_id"] == 2
    assert res_open["component"] == "com.whatsapp/.Main"
    assert fake_adb.shell.call_args_list[-1][0][0] == "am start --display 2 -n com.whatsapp/.Main"


def test_headless_start_with_pc_window_and_show_attach(monkeypatch, tmp_path):
    from agb import headless as hl

    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(hl, "find_scrcpy_binary", lambda: "scrcpy")

    launched: list[list[str]] = []

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    pids = iter([1001, 2002])

    def fake_popen(cmd, **kwargs):
        launched.append(cmd)
        return _FakeProc(next(pids))

    monkeypatch.setattr(hl.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(hl, "_pid_alive", lambda pid: pid in (1001, 2002))
    killed: list[int] = []
    monkeypatch.setattr(hl, "_kill_pid", lambda pid: killed.append(pid))

    fake_adb = MagicMock()
    fake_adb.resolve_serial.return_value = "DEV_SHOW"

    # 1. Start hidden first, then attach PC preview via show_headless
    calls = {"n": 0}

    def fake_list_displays(_adb):
        calls["n"] += 1
        if calls["n"] == 1:
            return [{"display_id": 0, "name": "Built-in", "width": 720, "height": 1544, "dpi": 320, "virtual": False}]
        return [
            {"display_id": 0, "name": "Built-in", "width": 720, "height": 1544, "dpi": 320, "virtual": False},
            {"display_id": 1, "name": "scrcpy", "width": 720, "height": 1544, "dpi": 320, "virtual": True},
        ]

    monkeypatch.setattr(hl, "list_displays", fake_list_displays)

    res = hl.start_headless(fake_adb, show=False)
    assert res["status"] == "started"
    assert res["show"] is False
    assert "--no-window" in launched[0]
    assert "--max-fps=1" in launched[0]

    # Attach live PC preview window to existing display_id=1
    res_show = hl.show_headless(fake_adb, max_fps=30)
    assert res_show["status"] == "showing"
    assert res_show["viewer_pid"] == 2002
    assert "--display-id=1" in launched[1]
    assert "--no-window" not in launched[1]
    assert "--max-fps=30" in launched[1]

    st = hl.headless_status(fake_adb)
    assert st["active"] is True
    assert st["window"] is True
    assert st["viewer_pid"] == 2002

    hl.stop_headless(fake_adb)
    assert killed == [2002, 1001]


def test_headless_start_show_true_decouples_owner_and_viewer(monkeypatch, tmp_path):
    from agb import headless as hl

    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(hl, "find_scrcpy_binary", lambda: "scrcpy")

    launched: list[list[str]] = []

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return None

    pids = iter([3003, 4004])
    monkeypatch.setattr(hl.subprocess, "Popen", lambda cmd, **kw: (launched.append(cmd) or _FakeProc(next(pids))))
    monkeypatch.setattr(hl, "_pid_alive", lambda pid: pid in (3003, 4004))

    calls = {"n": 0}

    def fake_list_displays(_adb):
        calls["n"] += 1
        if calls["n"] == 1:
            return [{"display_id": 0, "name": "Built-in", "width": 720, "height": 1544, "dpi": 320, "virtual": False}]
        return [
            {"display_id": 0, "name": "Built-in", "width": 720, "height": 1544, "dpi": 320, "virtual": False},
            {"display_id": 2, "name": "scrcpy", "width": 720, "height": 1544, "dpi": 320, "virtual": True},
        ]

    monkeypatch.setattr(hl, "list_displays", fake_list_displays)

    fake_adb = MagicMock()
    fake_adb.resolve_serial.return_value = "DEV_WIN"

    res = hl.start_headless(fake_adb, show=True)
    assert res["status"] == "started"
    assert res["show"] is True
    assert res["display_id"] == 2
    assert res["pid"] == 3003
    assert res["viewer_pid"] == 4004
    # Owner is detached --no-window so closing PC viewer never kills the virtual display
    assert "--new-display=720x1544/320" in launched[0]
    assert "--no-window" in launched[0]
    # Viewer attaches separately to display 2 with a live window
    assert "--display-id=2" in launched[1]
    assert "--no-window" not in launched[1]
    assert "--max-fps=30" in launched[1]
    assert any(a.startswith("--window-title=") for a in launched[1])


def test_headless_dead_pid_refuses_fallback_to_display_0(monkeypatch, tmp_path):
    from agb import headless as hl

    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    meta_path = tmp_path / "DEV_DEAD.headless.json"
    meta_path.write_text(json.dumps({"serial": "DEV_DEAD", "display_id": 3, "pid": 99999}), encoding="utf-8")
    monkeypatch.setattr(hl, "_pid_alive", lambda pid: False)

    with pytest.raises(AdbError, match="refusing to fall back to main phone screen"):
        hl.get_active_display_id("DEV_DEAD")


def test_fast_dump_hierarchy_filters_by_display_id():
    from agb.fast import FastClient

    fc = FastClient("DEV1", 19999)
    multi_xml = (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        "<hierarchy rotation='0'>"
        "<node index='0' package='com.android.launcher' text='Home' bounds='[0,0][720,1544]' display-id='0'/>"
        "<node index='1' package='com.whatsapp' text='Chats' bounds='[0,0][720,1544]' display-id='2'/>"
        "</hierarchy>"
    )
    called_params = []
    fc.rpc = lambda method, params=None, timeout=10.0: (called_params.append(params) or multi_xml)

    filtered = fc.dump_hierarchy(display_id=2)
    assert called_params == [[False, 50]]
    assert "com.whatsapp" in filtered
    assert "com.android.launcher" not in filtered


def test_headless_type_uses_clipboard_paste_on_virtual_display(monkeypatch):
    monkeypatch.setenv("AGB_DISPLAY", "3")
    fake_adb = MagicMock()
    fake_adb._explicit_serial = "192.168.117.124:5555"
    fake_fc = MagicMock(serial="192.168.117.124:5555")
    fake_fc.set_clipboard.return_value = True
    monkeypatch.setattr("agb.actions.ensure_fast_client", lambda adb: fake_fc)

    res = type_text(fake_adb, "nike official")
    assert res["method"] == "clipboard_paste"
    fake_fc.set_clipboard.assert_called_once_with("nike official")
    fake_adb.shell.assert_called_with("input -d 3 keyevent 279")


def test_detect_captcha_from_activity_and_truncated_snapshot():
    from agb.ocr import detect_captcha_from_activity

    fake_adb = MagicMock()
    fake_adb.shell.return_value = "mCurrentFocus=Window{abc u0 com.shopee.my/com.shopee.app.ui.webview.VerificationActivity}"
    assert detect_captcha_from_activity(fake_adb) == "activity:Verification"

    snap = parse_ui_xml(SAMPLE_XML, serial="DEV1", max_elements=2, tail=False)
    assert snap.truncated is True
    assert snap.total_elements > 2
    assert len(snap.elements) == 2


def test_find_cached_skips_adb_lookup(monkeypatch, tmp_path, capsys):
    snap = parse_ui_xml(SAMPLE_XML, serial="DEV_CACHED")
    save_snapshot(snap)
    monkeypatch.setattr(
        "agb.adb.find_adb_binary",
        lambda: (_ for _ in ()).throw(AdbError("adb should not be invoked for --cached")),
    )
    rc = main(["find", "Wi-Fi", "--cached"])
    assert rc == 0
    assert "Wi-Fi" in capsys.readouterr().out


def test_swipe_uses_headless_meta_size_without_rpc(monkeypatch, tmp_path):
    from agb import headless as hl

    meta_path = tmp_path / "agb_cache" / "DEV_HL.headless.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(
        json.dumps({"serial": "DEV_HL", "display_id": 5, "pid": 5555, "size": "720x1544", "dpi": 320}),
        encoding="utf-8",
    )
    monkeypatch.setattr(hl, "_pid_alive", lambda pid: pid == 5555)
    monkeypatch.setattr(
        "agb.actions.ensure_fast_client",
        lambda adb: (_ for _ in ()).throw(AssertionError("should not call RPC for headless swipe size")),
    )

    fake_adb = MagicMock()
    fake_adb._explicit_serial = "DEV_HL"
    res = swipe(fake_adb, "down", scroll_semantics=True)
    assert res["display_id"] == 5
    fake_adb.shell.assert_called_once()
    assert fake_adb.shell.call_args[0][0].startswith("input -d 5 swipe 360 ")


def test_keep_awake_on_off_and_status():
    from agb.actions import get_keep_awake_status, set_keep_awake

    fake_adb = MagicMock()
    r_on = set_keep_awake(fake_adb, enabled=True, wake=True)
    assert r_on["enabled"] is True
    cmds = [c[0][0] for c in fake_adb.shell.call_args_list]
    assert "svc power stayon true" in cmds
    assert "input keyevent 224" in cmds

    fake_adb.reset_mock()
    r_off = set_keep_awake(fake_adb, enabled=False)
    assert r_off["enabled"] is False
    fake_adb.shell.assert_called_once_with("svc power stayon false", check=False)

    fake_adb.reset_mock()
    fake_adb.shell.return_value = "STAYON=7\n  mWakefulness=Awake\n  mStayOn=true\n"
    st = get_keep_awake_status(fake_adb)
    assert st["enabled"] is True
    assert st["stay_on_setting"] == 7
    assert st["wakefulness"] == "Awake"


def test_fast_client_adb_socket_tunnel():
    import re
    import socket
    import threading
    from agb.fast import FastClient

    seen_cmds = []

    def _recv_exact(conn, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    adb_port = srv.getsockname()[1]
    srv.listen(4)

    def _serve():
        for _ in range(2):
            conn, _ = srv.accept()
            try:
                for _ in range(2):
                    hdr = _recv_exact(conn, 4)
                    length = int(hdr.decode("ascii"), 16)
                    cmd = _recv_exact(conn, length).decode("utf-8")
                    seen_cmds.append(cmd)
                    conn.sendall(b"OKAY")
                req = bytearray()
                while b"\r\n\r\n" not in req:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    req.extend(chunk)
                head, _, rest = bytes(req).partition(b"\r\n\r\n")
                m = re.search(rb"Content-Length:\s*(\d+)", head, re.IGNORECASE)
                if m:
                    need = int(m.group(1)) - len(rest)
                    if need > 0:
                        _recv_exact(conn, need)
                if head.startswith(b"GET /ping"):
                    body = b"pong"
                else:
                    body = b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + body
                )
                conn.sendall(resp)
            finally:
                conn.close()
        srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()

    fc = FastClient(serial="TESTSER123", device_port=9008, transport="adb", adb_host="127.0.0.1", adb_port=adb_port)
    ok, ms = fc.ping(timeout=2.0)
    assert ok is True
    assert ms >= 0.0
    res = fc.rpc("deviceInfo", [], timeout=2.0)
    assert res == {"ok": True}
    t.join(timeout=3.0)
    assert seen_cmds == [
        "host:transport:TESTSER123",
        "tcp:9008",
        "host:transport:TESTSER123",
        "tcp:9008",
    ]


def test_start_daemon_opens_no_tcp_forward_port(monkeypatch, tmp_path):
    from agb import fast

    monkeypatch.setenv("AGB_CACHE_DIR", str(tmp_path))
    raw_calls = []

    fake_adb = MagicMock()
    fake_adb.resolve_serial.return_value = "SERIAL_NO_PORT"
    fake_adb.raw.side_effect = lambda args, timeout=10.0: (
        raw_calls.append(list(args)) or MagicMock(returncode=0, stdout="", stderr="")
    )
    monkeypatch.setattr(fast.FastClient, "ping", lambda self, timeout=0.5: (True, 1.5))

    res = fast.start_daemon(fake_adb)
    assert res["status"] == "already_running"
    assert res["transport"] == "adb"
    assert res["local_port"] is None
    assert not any(c[:1] == ["forward"] and "--remove" not in c for c in raw_calls)
    assert any(c[:2] == ["forward", "--remove"] for c in raw_calls)
