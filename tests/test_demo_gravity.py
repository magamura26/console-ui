"""
Gravity (demo/lab/gravity.py): a working form whose controls fall, bounce
and can be thrown. After a drop every control lands inside the yard and
none overlaps another; the controls take typing and clicks while they fly;
a drag throws; Tidy puts the form back; the same seed gives the same
heap; the page is silent once it is at rest and gives back what it took.

The clock is made up and moved by the test; nothing sleeps and nothing
reaches a terminal.
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))

try:
    import termios  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["termios"] = types.ModuleType("termios")
    sys.modules["tty"] = types.ModuleType("tty")

import demo  # noqa: E402
import demo_pagecheck as check  # noqa: E402
from console_ui import i18n  # noqa: E402
from console_ui.testing import Harness  # noqa: E402
from demo import nav  # noqa: E402
from demo.lab import gravity  # noqa: E402
from test_demo_idle import idle_run  # noqa: E402


def _frame(app):
    return Harness(app, size=(app.cols, app.rows)).frame()


def _hooks(app):
    return (app.after_draw, app.mouse_capture, app.key_capture, app.hover,
            tuple(app.nav.captures()))


def _rect(w):
    return w.x, w.y, w.w, w.h


def _apart(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay


class _Case(unittest.TestCase):
    def setUp(self):
        i18n.reset()
        self._env = os.environ.pop("CONUI_LANG", None)
        self.now = [0.0]

    def tearDown(self):
        i18n.reset()
        if self._env is not None:
            os.environ["CONUI_LANG"] = self._env

    def build(self, size=(100, 30)):
        """The page in front of a person (the entry has not played: the app
        was static while it mounted), on a clock the test moves."""
        app = demo.build(size[0], size[1], static=True, page="gravity")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        return app

    def arrive(self, size=(100, 30)):
        """The page opened from Home in a live app: the entry plays."""
        app = demo.build(size[0], size[1], static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        app.open("gravity")
        return app

    def wait(self, app, seconds, step=1.0 / 30.0):
        got = []
        end = self.now[0] + seconds
        while self.now[0] < end - 1e-9:
            self.now[0] = min(end, self.now[0] + step)
            got.append(app.on_tick())
        return got

    def page(self, app):
        return app.current_page()

    def assertSettled(self, app):
        page = self.page(app)
        yard = page.yard
        _frame(app)
        rects = [_rect(b.widget) for b in page.world().bodies]
        for b, r in zip(page.world().bodies, rects):
            self.assertTrue(check.inside(r, _rect(yard)), (b.key, r, _rect(yard)))
            self.assertLessEqual(r[1] + r[3], yard.y + yard.h - yard.ground(), b.key)
        for i, a in enumerate(rects):
            for j in range(i + 1, len(rects)):
                self.assertTrue(_apart(a, rects[j]), (page.world().bodies[i].key,
                                                       page.world().bodies[j].key, a, rects[j]))


# --------------------------------------------------------------------------- #
class WorldTests(_Case):
    def test_after_a_drop_everything_lies_inside_apart_and_still(self):
        for size in ((100, 30), (80, 24), (62, 18)):
            with self.subTest(size=size):
                app = self.build(size)
                page = self.page(app)
                world = page.world()
                self.assertFalse(world.awake)
                page.drop(app)
                self.assertTrue(world.awake)
                got = self.wait(app, 10.0)
                self.assertFalse(world.awake)
                self.assertEqual(got[-10:], [False] * 10)          # asleep: nothing moves
                self.assertTrue(any(not b.home() for b in world.bodies))
                self.assertSettled(app)

    def test_every_button_ends_at_rest(self):
        app = self.build()
        page = self.page(app)
        world = page.world()
        for act in (page.drop, page.shake, page.flip, page.drift, page.shake, page.tidy):
            with self.subTest(act=act.__name__):
                act(app)
                self.wait(app, 15.0)
                self.assertFalse(world.awake)
                self.assertSettled(app)

    def test_upside_down_lands_on_the_ceiling(self):
        app = self.build()
        page = self.page(app)
        page.flip(app)
        self.wait(app, 10.0)
        world = page.world()
        self.assertEqual(world.down, -1)
        self.assertIn(0, [b.cell()[1] for b in world.bodies])
        self.assertLess(sum(b.y for b in world.bodies) / len(world.bodies), world.H / 3.0)
        self.assertSettled(app)

    def test_tidy_returns_every_body_to_its_place(self):
        app = self.build()
        page = self.page(app)
        home = {b.key: _rect(b.widget) for b in page.world().bodies}
        page.shake(app)
        self.wait(app, 1.0)
        page.tidy(app)
        self.wait(app, 3.0)
        world = page.world()
        self.assertFalse(world.awake)
        _frame(app)
        self.assertEqual({b.key: _rect(b.widget) for b in world.bodies}, home)
        self.assertTrue(all(b.home() for b in world.bodies))

    def test_the_same_seed_gives_the_same_heap(self):
        heaps = []
        for _ in range(2):
            self.now[0] = 0.0
            app = self.build()
            page = self.page(app)
            page.drop(app)
            self.wait(app, 2.0)
            page.shake(app)
            self.wait(app, 10.0)
            heaps.append(page.world().cells())
        self.assertEqual(heaps[0], heaps[1])
        other = gravity.World(seed=gravity.SEED + 1)
        self.assertNotEqual(other.rng.random(), gravity.World().rng.random())

    def test_steps_are_fixed_and_capped(self):
        world = gravity.World()
        world.wake()
        self.assertTrue(world.advance(0.0))         # the time starts here
        self.assertEqual(world.steps, 0)
        world.advance(gravity.STEP * 2.5)
        self.assertEqual(world.steps, 2)
        world.advance(gravity.STEP * 2.5 + 5.0)     # a long pause: at most MAX_STEPS
        self.assertEqual(world.steps, 2 + gravity.MAX_STEPS)

    def test_a_ledge_holds_and_a_bounce_loses_speed(self):
        b = gravity.Body("x", types.SimpleNamespace(w=4, h=1))
        b.hx, b.hy = 3, 5
        world = gravity.World([b], W=20, H=12)
        world.place_all()
        world.land()
        seen = []
        for _ in range(60):
            world.step()
            seen.append(b.y)
        self.assertLessEqual(max(seen), 5.0 + 1e-9)            # never through its place
        self.assertEqual(b.y, 5.0)
        b.ledge = False
        b.vy = 30.0
        b.y = 9.0
        world.step()
        world.step()
        self.assertLess(b.vy, 0)                                # bounced off the floor
        self.assertLess(abs(b.vy), 30.0 * gravity.E + gravity.G * gravity.STEP * 3)


class EntryTests(_Case):
    def test_the_form_lands_on_entry_and_is_at_rest_within_1_5_s(self):
        for size in ((100, 30), (80, 24)):
            with self.subTest(size=size):
                self.now[0] = 0.0
                app = self.arrive(size)
                page = self.page(app)
                world = page.world()
                self.assertTrue(world.awake)
                first = {b.key: b.cell() for b in world.bodies}
                self.assertTrue(all(b.ledge for b in world.bodies))
                self.assertTrue(any(first[b.key][1] < b.hy for b in world.bodies))
                got = self.wait(app, 1.5)
                self.assertFalse(world.awake)
                self.assertEqual(got[-3:], [False] * 3)
                self.assertTrue(all(b.home() for b in world.bodies))
                self.assertSettled(app)
                # only the first time
                app.open("home")
                app.open("gravity")
                self.assertFalse(self.page(app).world().awake)

    def test_mid_way_the_controls_are_off_their_places(self):
        app = self.arrive()
        page = self.page(app)
        self.wait(app, 0.15)
        _frame(app)
        off = [b.key for b in page.world().bodies if _rect(b.widget)[1] != page.yard.y + b.hy]
        self.assertGreater(len(off), 3)

    def test_a_static_app_shows_the_form_in_place(self):
        app = demo.build(100, 30, static=True, page="gravity")
        frame = _frame(app)
        page = self.page(app)
        self.assertFalse(page.world().awake)
        self.assertTrue(all(b.home() for b in page.world().bodies))
        text = frame.text()
        for word in ("New account", "Name", "Email", "Send me the newsletter", "Sign up", "Drop"):
            self.assertIn(word, text)
        page.drop(app)
        for _ in range(5):
            app.on_tick()
        self.assertEqual(_frame(app).ch, frame.ch)              # the clock stands still

    def test_enter_on_the_focus_of_entry_drops(self):
        app = self.arrive()
        page = self.page(app)
        self.wait(app, 1.5)
        self.assertIs(app.focused(), page.drop_button)
        app._dispatch("ENTER")
        world = page.world()
        self.assertTrue(world.awake)
        self.assertFalse(any(b.ledge for b in world.bodies))


# --------------------------------------------------------------------------- #
class InputTests(_Case):
    def test_typing_while_the_field_falls(self):
        app = self.build()
        page = self.page(app)
        name = page.fields["name"]
        page.drop(app)
        self.wait(app, 0.1)
        self.assertTrue(page.world().awake)
        app._dispatch("TAB")                  # Drop → Shake → ... the strip, then the form
        for _ in range(10):
            if app.focused() is name:
                break
            app._dispatch("TAB")
        self.assertIs(app.focused(), name)
        ys = []
        for ch in "Ada":
            app._dispatch(ch)
            self.wait(app, 0.1)
            _frame(app)
            ys.append(name.y)
        self.assertEqual(name.value, "Ada")
        self.assertEqual(len(set(ys)), 3)                       # it moved between the letters
        self.assertTrue(page.world().awake)

    def test_a_click_in_place_ticks_the_box_and_does_not_move_it(self):
        app = self.build()
        page = self.page(app)
        news = page.fields["news"]
        was, rect = news.checked, _rect(news)
        app._dispatch(("MOUSE_DOWN", news.x + 1, news.y, 0))
        self.assertEqual(news.checked, was)                     # not on the press
        self.assertIs(app.focused(), news)
        app._dispatch(("MOUSE_UP", news.x + 1, news.y, 0))
        self.assertEqual(news.checked, not was)
        _frame(app)
        self.assertEqual(_rect(news), rect)
        self.assertFalse(page.world().awake)

    def test_a_click_works_after_the_control_landed_somewhere_else(self):
        app = self.build()
        page = self.page(app)
        page.drop(app)
        self.wait(app, 10.0)
        _frame(app)
        for key in ("news", "signup", "volume"):
            w = page.fields[key]
            self.assertNotEqual((w.x, w.y), (page.yard.x + page.world().find(key).hx,
                                             page.yard.y + page.world().find(key).hy))
        news = page.fields["news"]
        was = news.checked
        app._dispatch(("MOUSE_DOWN", news.x, news.y, 0))
        app._dispatch(("MOUSE_UP", news.x, news.y, 0))
        self.assertEqual(news.checked, not was)
        page.fields["name"].value = "Ada"
        signup = page.fields["signup"]
        app._dispatch(("MOUSE_DOWN", signup.x + 2, signup.y, 0))
        app._dispatch(("MOUSE_UP", signup.x + 2, signup.y, 0))
        self.assertIn("Ada", "".join(_frame(app).ch))
        volume = page.fields["volume"]
        app._dispatch(("MOUSE_DOWN", volume.x, volume.y, 0))
        app._dispatch(("MOUSE_UP", volume.x, volume.y, 0))
        self.assertEqual(volume.value, 0)
        app._dispatch("RIGHT")
        self.assertEqual(volume.value, 1)
        _frame(app)
        self.assertEqual(page.fields["meter"].value, 1)         # the bar follows the slider

    def test_a_drag_moves_a_body_and_the_release_throws_it(self):
        app = self.build()
        page = self.page(app)
        world = page.world()
        b = world.find("signup")
        w = b.widget
        x, y = w.x + 2, w.y
        app._dispatch(("MOUSE_DOWN", x, y, 0))
        for k in range(1, 6):
            self.now[0] += 0.02
            app._dispatch(("MOUSE_DRAG", x + 2 * k, y - k, 0))
        self.assertTrue(b.held)
        _frame(app)
        self.assertEqual((w.x, w.y), (x - 2 + 10, y - 5))
        self.now[0] += 0.02
        app._dispatch(("MOUSE_UP", x + 12, y - 6, 0))
        self.assertFalse(b.held)
        self.assertGreater(b.vx, 50.0)                          # 2 cells in 0.02 s
        self.assertLess(b.vy, -25.0)
        self.assertTrue(world.awake)
        self.assertFalse(b.ledge)
        self.wait(app, 0.2)
        self.assertGreater(b.x, x - 2 + 12 - page.yard.x)
        self.wait(app, 10.0)
        self.assertSettled(app)
        self.assertEqual(page.state.get("said"), None)          # the drag pressed nothing

    def test_ctrl_arrows_kick_the_focused_control(self):
        app = self.build()
        page = self.page(app)
        world = page.world()
        app._dispatch("CTRL_RIGHT")                             # Drop has the focus: not a body
        self.assertFalse(world.awake)
        news = page.fields["news"]
        app._dispatch(("MOUSE_DOWN", news.x, news.y, 0))
        app._dispatch(("MOUSE_UP", news.x, news.y, 0))
        app._dispatch("CTRL_UP")
        b = world.find("news")
        self.assertTrue(world.awake)
        self.assertLess(b.vy, 0)
        self.assertFalse(b.ledge)
        self.assertTrue(all(o.ledge for o in world.bodies if o is not b))
        self.wait(app, 10.0)
        self.assertSettled(app)

    def test_sign_up_clear_and_bounce(self):
        app = self.build()
        page = self.page(app)
        page.sign_up(app)
        self.assertIn("Type a name first", "".join(_frame(app).ch))
        page.fields["name"].value = "Grace"
        page.fields["email"].value = "g@navy.mil"
        page.sign_up(app)
        text = "".join(_frame(app).ch)
        self.assertIn("Grace", text)
        self.assertIn("g@navy.mil", text)
        page.clear(app)
        self.assertEqual(page.fields["name"].value, "")
        page.bounce(app)
        b = page.world().find("bounce")
        self.assertLess(b.vy, 0)
        self.assertFalse(b.ledge)


class PageTests(_Case):
    def test_a_body_is_never_drawn_over_the_chrome(self):
        app = self.arrive((80, 24))
        page = self.page(app)
        page.shake(app)
        yard = _rect(page.yard)
        for _ in range(60):
            self.wait(app, 1.0 / 30.0)
            frame = _frame(app)
            for b in page.world().bodies:
                self.assertTrue(check.inside(_rect(b.widget), yard), b.key)
            self.assertEqual(frame.text().split("\n")[2].strip()[:4], "► Dr")   # the strip

    def test_a_resize_keeps_everything_inside(self):
        app = self.build((100, 30))
        page = self.page(app)
        page.drop(app)
        self.wait(app, 10.0)
        app._dispatch(("RESIZE", 70, 20))
        _frame(app)
        page = self.page(app)
        self.wait(app, 10.0)
        self.assertSettled(app)

    def test_what_was_typed_survives_a_remount(self):
        app = self.build()
        page = self.page(app)
        page.fields["name"].value = "Lin"
        page.fields["news"].checked = False
        page.drop(app)
        self.wait(app, 10.0)
        cells = page.world().cells()
        app.pm.refresh()
        _frame(app)
        page = self.page(app)
        self.assertEqual(page.fields["name"].value, "Lin")
        self.assertFalse(page.fields["news"].checked)
        self.assertEqual(page.world().cells(), cells)

    def test_leave_gives_back_what_the_page_took(self):
        app = demo.build(100, 30, static=True, page="home")
        app.static = False
        app.idle_seconds = None
        app.clock = lambda: self.now[0]
        _frame(app)
        before = _hooks(app)
        base = app.tick_interval
        app.open("gravity")
        self.assertEqual(app.tick_interval, gravity.STEP)
        self.assertNotEqual(_hooks(app), before)
        self.wait(app, 0.3)
        page = self.page(app)
        b = page.world().find("clear")
        app._dispatch(("MOUSE_DOWN", b.widget.x + 1, b.widget.y, 0))
        app._dispatch(("MOUSE_DRAG", b.widget.x + 4, b.widget.y - 2, 0))
        app.open("home")
        self.assertEqual(_hooks(app), before)
        self.assertEqual(app.tick_interval, base)
        self.assertFalse(any(o.held for o in page.world().bodies))

    def test_composes_at_small_sizes(self):
        for size in ((40, 12), (1, 1), (60, 18)):
            with self.subTest(size=size):
                app = demo.build(size[0], size[1], static=True, page="gravity")
                frame = _frame(app)
                self.assertEqual((frame.cols, frame.rows), size)
                for _ in range(5):
                    app.on_tick()
                self.assertEqual(check.bounds_problems(app), [])

    def test_still_means_silent(self):
        _app, nbytes, composed = idle_run("gravity")
        self.assertEqual(nbytes, 0)
        self.assertEqual(composed, 0)

    def test_the_module_names(self):
        self.assertEqual(gravity.PAGE.id, "gravity")
        self.assertEqual(gravity.PAGE.order, 120)
        reg = demo.registry.discover()
        self.assertEqual(reg.find("gravity").section, "lab")
        self.assertEqual((gravity.E, gravity.STEP, gravity.MAX_STEPS, gravity.PASSES),
                         (0.35, 1.0 / 30.0, 4, 3))
        self.assertIs(nav.of(demo.build(40, 12, static=True, page="gravity")).app
                      .current_page().guarded, True)


if __name__ == "__main__":
    unittest.main()
