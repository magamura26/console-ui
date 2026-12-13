"""
loading.py: ``LoadingOverlay`` through ``app.loading()``.

One button covers the list with a spinner and a progress bar that a timer
fills (a worker thread would call ``update`` the same way); the other
covers the whole page and ends on Esc.
"""
from console_ui import i18n
from console_ui.widgets import Button, ListBox
from console_ui.widgets_layout import Flex
from console_ui.widgets_overlay import LoadingOverlay  # noqa: F401  (the widget app.loading shows)

from demo.kit.widgets import Backdrop, Line
from demo.kit.page import DemoPage
from demo.registry import PageInfo

__all__ = ["LoadingPage", "PAGE"]


class LoadingPage(DemoPage):
    """The overlay; see the module text."""

    title = "@demo.loading.title"
    help = "@demo.loading.help"
    min_size = (40, 12)

    def content(self, app):
        t = i18n.t
        self.result = Line(t("demo.loading.idle"), role="textDim")
        lst = ListBox(0, 0, ["item %d" % i for i in range(30)])

        def cover_list(app):
            h = app.loading(lst, t("demo.loading.list"), progress=0.0)
            steps = [0]

            def step():
                steps[0] += 1
                h.update(progress=steps[0] / 20.0)
                if steps[0] >= 20:
                    timer.cancel()
                    h.close()
                    self.result.set_text(t("demo.loading.done"))
            timer = app.set_interval(0.1, step)

        def cover_page(app):
            def cancelled(app):
                h.close()
                self.result.set_text(t("demo.loading.cancelled"))
            h = app.loading(None, t("demo.loading.page"), on_cancel=cancelled)
            app.call_later(4.0, h.close)

        b1 = Button(0, 0, t("demo.loading.btn.list"), on_activate=cover_list)
        b2 = Button(0, 0, t("demo.loading.btn.page"), on_activate=cover_page)
        return [Backdrop(),
                Flex(orientation="v", fill=True, pad=(0, 1), gap=1,
                     children=[lst, b1, b2, self.result],
                     sizes=[None, 1, 1, 1])]


PAGE = PageInfo("loading", order=65, title="@demo.loading.title",
                blurb="@demo.loading.blurb", factory=LoadingPage,
                tags=("loading", "overlay", "spinner", "progress"))
