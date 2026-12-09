from types import SimpleNamespace

import pytest

from arc_cua.backends import macos_app
from arc_cua.errors import UnsupportedDesktopAction
from arc_cua.models import Bounds


class Ref:
    def __init__(self, name, **attributes):
        self.name = name
        self.attributes = attributes


@pytest.fixture
def fake_ax(monkeypatch):
    """AX attributes come from Ref objects; ids from a dict; frames from AXFrame."""
    ids = {}
    monkeypatch.setattr(macos_app, "_attr", lambda ref, name: ref.attributes.get(name))
    monkeypatch.setattr(macos_app.background, "window_id", lambda ref: ids.get(ref.name))
    monkeypatch.setattr(macos_app, "_ax_frame", lambda ref: ref.attributes.get("AXFrame"))
    return ids


def test_ax_windows_are_found_by_their_window_id(fake_ax):
    first, second = Ref("first"), Ref("second")
    fake_ax.update(first=10, second=20)
    app = Ref("app", AXWindows=[first, second])
    assert macos_app.find_ax_window(app, 20, info=lambda wid: None) is second
    assert macos_app.find_ax_window(app, 30, info=lambda wid: None) is None


def test_a_window_without_an_id_is_matched_by_frame_and_title(fake_ax):
    frame = Bounds(100, 50, 400, 300)
    known = Ref("known")
    fake_ax.update(known=10)
    unidentified = Ref("new", AXFrame=Bounds(100.4, 50, 400, 300), AXTitle="Report")
    elsewhere = Ref("other", AXFrame=Bounds(600, 50, 400, 300), AXTitle="Report")
    app = Ref("app", AXWindows=[known, elsewhere, unidentified])
    info = {20: {"bounds": frame, "title": "Report"}}.get
    assert macos_app.find_ax_window(app, 20, info=info) is unidentified
    # Same frame, different title: not the same window.
    retitled = {20: {"bounds": frame, "title": "Draft"}}.get
    assert macos_app.find_ax_window(app, 20, info=retitled) is None


def _app_with(windows, sheets=()):
    app = object.__new__(macos_app.MacOSApp)
    app.name, app.pid = "Form", 123
    app.windows = lambda: list(windows)
    app.attached_windows = lambda wid: list(sheets)
    app.check_running = lambda: None
    app.key_window = lambda: windows[0]
    return app


def window(wid, x, y, w=300, h=200):
    return SimpleNamespace(window_id=wid, title=f"w{wid}", bounds=Bounds(x, y, w, h))


def test_input_goes_to_the_target_window_not_the_one_on_top(monkeypatch):
    monkeypatch.setattr(macos_app, "window_server_info", lambda wid: {"title": ""})
    front, target = window(1, 0, 0), window(2, 0, 0)  # Same place; 1 is on top.
    app = _app_with([front, target])
    assert app._input_window(2, (50, 50)) is target
    assert app._input_window(None, (50, 50)) is front


def test_a_sheet_on_the_target_window_takes_its_input(monkeypatch):
    monkeypatch.setattr(macos_app, "window_server_info", lambda wid: {"title": ""})
    target, sheet = window(2, 0, 0, 400, 300), window(3, 100, 0, 200, 120)
    app = _app_with([sheet, target], sheets=[sheet])
    assert app._input_window(2, (150, 50)) is sheet  # On the sheet.
    assert app._input_window(2, (20, 250)) is target  # Beside it, on the window.
    assert app._input_window(2) is sheet  # Keys go to the sheet.
    with pytest.raises(UnsupportedDesktopAction, match="outside"):
        app._input_window(2, (900, 900))


def _hit_test(monkeypatch, roles_by_x):
    """AXUIElementCopyElementAtPosition finds the element whose role is given for that x."""
    import ApplicationServices as AS

    def at(app, x, y, _):
        role = roles_by_x.get(round(x))
        return (0, Ref("hit", AXRole=role)) if role else (-25200, None)

    monkeypatch.setattr(AS, "AXUIElementCopyElementAtPosition", at)
    monkeypatch.setattr(macos_app, "_attr", lambda ref, name: ref.attributes.get(name))


def test_a_restored_window_is_focused_by_clicking_an_inert_spot(monkeypatch):
    # The middle of the title bar holds a toolbar button; 40% across is the window frame.
    _hit_test(monkeypatch, {150: "AXButton", 140: "AXWindow"})
    assert macos_app._inert_point(None, Bounds(100, 50, 100, 80)) == (140, 55)


def test_text_is_clicked_only_when_it_is_the_windows_own_title(monkeypatch):
    import ApplicationServices as AS

    window = Ref("window", AXRole="AXWindow")
    link = Ref("link", AXRole="AXLink")
    elements = {150: Ref("link text", AXRole="AXStaticText", AXParent=link),
                140: Ref("title", AXRole="AXStaticText", AXParent=window)}
    monkeypatch.setattr(AS, "AXUIElementCopyElementAtPosition",
                        lambda app, x, y, _: (0, elements[round(x)]) if round(x) in elements else (-25200, None))
    monkeypatch.setattr(macos_app, "_attr", lambda ref, name: ref.attributes.get(name))
    assert macos_app._inert_point(None, Bounds(100, 50, 100, 80)) == (140, 55)


def test_with_no_inert_spot_nothing_is_clicked(monkeypatch):
    _hit_test(monkeypatch, {x: "AXTextField" for x in range(100, 201)})
    assert macos_app._inert_point(None, Bounds(100, 50, 100, 80)) is None


class Instance:
    """The two NSRunningApplication calls ``_live_instances`` makes."""

    def __init__(self, pid: int, terminated: bool = False) -> None:
        self.pid, self.terminated = pid, terminated

    def processIdentifier(self) -> int:
        return self.pid

    def isTerminated(self) -> bool:
        return self.terminated


def test_a_terminating_instance_is_not_the_running_app():
    # A quitting app is still listed for a moment, often with pid 0: taking it would
    # build MacOSApp(0) and fail with "pid must be a positive integer".
    quitting, live = Instance(0, terminated=True), Instance(4242)
    assert macos_app._live_instances([quitting, live]) == [live]


def test_an_instance_that_is_terminating_is_skipped_even_with_a_pid():
    closing, live = Instance(4242, terminated=True), Instance(5151)
    assert macos_app._live_instances([closing, live]) == [live]
