"""
wizard.py: a three-step ``Wizard`` under a ``Stepper``, and a stand-alone
``Stepper`` that a ``Segmented`` drives.

The wizard collects a name and a plan, refuses Next while the name is
empty (the error shows above the buttons), keeps the values when you go
Back and prints the collected data when it finishes.
"""
from console_ui import i18n
from console_ui.widgets import Label, Panel, RadioGroup, TextInput
from console_ui.widgets_layout import Flex, Segmented
from console_ui.widgets_wizard import Stepper, Wizard

from demo.kit.page import DemoPage
from demo.kit.widgets import Backdrop, Line
from demo.registry import PageInfo

__all__ = ["WizardPage", "PAGE"]

STEPS = ("account", "plan", "done")


class WizardPage(DemoPage):
    """The wizard; see the module text."""

    title = "@demo.wizard.title"
    help = "@demo.wizard.help"
    min_size = (60, 18)

    def content(self, app):
        t = i18n.t
        name = TextInput(0, 0, w=24)
        name.name = "name"
        plan = RadioGroup(0, 0, [t("demo.wizard.plan.free"), t("demo.wizard.plan.pro")])
        plan.name = "plan"
        self.result = Line(t("demo.wizard.result.none"), role="textDim")

        def check(wiz):
            return None if wiz.data.get("name") else t("demo.wizard.error")

        def summary(wiz):
            return Label(0, 0, t("demo.wizard.summary", name=wiz.data.get("name", "")))

        def done(data, app):
            self.result.set_text(t("demo.wizard.result", name=data.get("name"),
                                   plan=data.get("plan")))

        wiz = Wizard(0, 0, 56, 14,
                     [(t("demo.wizard.step.account"), name, check),
                      (t("demo.wizard.step.plan"), plan),
                      (t("demo.wizard.step.done"), summary)],
                     title=t("demo.wizard.title"), on_finish=done)
        bar = Stepper(0, 0, 56, [t("demo.wizard.step." + s) for s in STEPS], 0)
        pick = Segmented(0, 0, ["1", "2", "3"],
                         on_change=lambda i, app: setattr(bar, "current", i))
        return [Backdrop(),
                Flex(orientation="v", fill=True, pad=(0, 1), gap=1,
                     children=[wiz, self.result, bar, pick],
                     sizes=[14, 1, 1, 1])]


PAGE = PageInfo("wizard", order=60, title="@demo.wizard.title",
                blurb="@demo.wizard.blurb", factory=WizardPage,
                tags=("wizard", "stepper", "steps"))
