"""Client side of the extra features X7.2 to X7.6: the handlers (a mixin of
``client_app.ClientApp``) and the registry entries they come with.

    X7.2  layout presets, layout files (new window from a layout, save)
    X7.3  the command declared for a pane (restarted by ``conmux restore``)
    X7.6  synchronized input
    X7.4  prompt jumps and output selection
    X7.5  monitors and notify-when-finished

Every command is in the registry (``commands()``), so it is reachable by
key, menu and palette like the rest. Imports no console_ui at module level.
"""
import os
import shlex

from conmux import client_commands as _cc
from conmux import layouts as _layouts
from conmux import proto as P

__all__ = ["X7Client", "commands"]


def _can_sync(app):
    return _cc._writable_pane(app) and _cc._has_panes(app)


def commands():
    """The registry entries of these features (appended to the defaults)."""
    C = _cc.Command
    w = _cc._writable
    wp = _cc._writable_pane
    out = []
    for n, name in enumerate(_layouts.PRESETS, 1):
        out.append(C("layout-" + name, "Layout: %s" % name.replace("-", " "), "Window",
                     "ALT_%d" % n, (lambda a, _n=name: a.cmd_layout_preset(_n)), _cc._has_panes,
                     help="arrange the window's panes: " + name))
    out += [
        C("next-layout", "Next layout", "Window", " ", lambda a: a.cmd_layout_preset(None),
          _cc._has_panes, help="cycle through the layout presets"),
        C("new-window-layout", "New window from layout file...", "Window", "L",
          lambda a: a.cmd_new_window_layout(), w),
        C("save-layout", "Save layout as...", "Window", "S", lambda a: a.cmd_save_layout(), w),
        # X7.6
        C("sync-panes", "Synchronize input of the window", "Pane", "y",
          lambda a: a.cmd_sync_panes(), _can_sync,
          help="what is typed or pasted into one pane goes to every pane of the window"),
        C("sync-pane", "Synchronize input: this pane in or out", "Pane", "a",
          lambda a: a.cmd_sync_pane(), _can_sync,
          help="choose the panes of a synchronized group one by one"),
        # X7.5
        C("monitor-activity", "Monitor activity (this pane)", "View", "ALT_a",
          lambda a: a.cmd_monitor_activity(), _cc._writable_pane,
          help="flag the window when this pane prints while you look elsewhere"),
        C("monitor-silence", "Monitor silence (this pane)...", "View", "ALT_s",
          lambda a: a.cmd_monitor_silence(), _cc._writable_pane,
          help="toast and bell after N seconds without output"),
        C("notify-finish", "Notify when this command finishes", "View", "ALT_n",
          lambda a: a.cmd_notify_finish(), _cc._writable_pane),
        C("add-trigger", "Add an output trigger...", "View", "ALT_t",
          lambda a: a.cmd_add_trigger(), _cc._writable_pane,
          help="a regular expression on finished lines: toast, bell or bookmark"),
        # X7.4
        C("prompt-previous", "Previous prompt", "View", "ALT_UP", lambda a: a.cmd_prompt(-1),
          _cc._has_pane, help="copy mode at the previous prompt (needs conmux shell-init)"),
        C("prompt-next", "Next prompt", "View", "ALT_DOWN", lambda a: a.cmd_prompt(1),
          _cc._has_pane),
        C("select-output", "Select last command output", "View", "ALT_o",
          lambda a: a.cmd_select_output(), _cc._has_pane,
          help="copy mode with the output of the last command selected"),
        # X7.3
        C("set-pane-command", "Restart command of this pane...", "Pane", "C",
          lambda a: a.cmd_set_pane_command(), wp,
          help="the program conmux restore starts in this pane (empty: a shell)"),
    ]
    return out


class X7Client(object):
    """Handlers of the commands above (see the module text)."""

    # ---- X7.2 layouts -----------------------------------------------------------------
    def cmd_layout_preset(self, name):
        """A preset by name, or the next one in the cycle (``name`` None)."""
        lay = self.layout
        if lay is None:
            return
        args = {"window": lay.window_id}
        if name is None:
            args["cycle"] = True
        else:
            args["name"] = name
        self.command("select-layout", args,
                     lambda res: self.flash("layout: %s" % res.get("name")))

    def cmd_new_window_layout(self):
        files = _layouts.list_files()
        if not files:
            self.toast("no layout files in %s" % _layouts.layouts_dir(), "warning", 4)
            return
        items = [n if err is None else "%s  (invalid)" % n for n, err in files]
        i = self.choose("New window from layout", items, sel=0)
        if i is None:
            return
        self.apply_layout_file(files[i][0])

    def apply_layout_file(self, name):
        """Create the windows of layout file ``name`` in this session; an
        invalid file is a toast with the reason and changes nothing."""
        try:
            data, _specs = _layouts.load_file(name)
        except _layouts.LayoutError as e:
            self.toast(str(e), "danger", 6)
            return
        self.command("apply-layout", P.spawn_args(layout=data),
                     lambda res: self.flash("layout %s: %d windows" % (
                         name, len(res.get("windows", ())))))

    def cmd_save_layout(self):
        lay = self.layout
        if lay is None:
            return
        wid = lay.window_id
        name = self.input_box("Save layout", "Layout name (letters, digits, _ . -):", "")
        if not name:
            return
        base = _layouts.layouts_dir()
        if (os.path.exists(os.path.join(base, name + ".json"))
                and not self.confirm("Save layout", "Replace layout %s?" % name)):
            return

        def got(res):
            try:
                path = _layouts.save_file(name, res.get("layout"))
            except _layouts.LayoutError as e:
                self.toast(str(e), "danger", 6)
                return
            notes = [n for n in res.get("notes", ()) if isinstance(n, str)]
            self.toast("layout saved: %s%s" % (path, "".join("\n" + n for n in notes)),
                       "success", 4 + 2 * len(notes))
        self.command("dump-layout", {"window": wid}, got)

    # ---- X7.3 resurrection -------------------------------------------------------------
    def cmd_set_pane_command(self):
        """Declare the program ``conmux restore`` starts in this pane (what
        runs there now is not touched; empty: a shell)."""
        pane = self.active_pane
        if not pane:
            return
        text = self.input_box("Restart command",
                              "Program to start in this pane when sessions are restored\n"
                              "(empty: your shell; words as a shell would split them,\n"
                              "no pipes or variables):", "")
        if text is None:
            return
        text = text.strip()
        if text:
            try:
                argv = shlex.split(text)
            except ValueError as e:
                self.toast("not a command: %s" % e, "danger", 4)
                return
        else:
            argv = None
        self.command("set-pane-command", {"pane": pane, "command": argv},
                     lambda res: self.flash("restart command: %s" % (
                         " ".join(res["command"]) if res.get("command") else "a shell")))

    # ---- X7.6 synchronized input ---------------------------------------------------------
    def cmd_sync_panes(self):
        """Toggle synchronized input for the whole window."""
        lay = self.layout
        if lay is None:
            return
        self.command("sync-panes", {"window": lay.window_id}, self._sync_flash)

    def cmd_sync_pane(self):
        """This pane joins or leaves the window's synchronized group."""
        if self.active_pane:
            self.command("sync-pane", {"pane": self.active_pane}, self._sync_flash)

    def _sync_flash(self, res):
        n = len(res.get("panes", ()))
        if n >= 2:
            self.flash("synchronized input ON for %d panes" % n)
        elif n == 1:
            self.flash("synchronized group: 1 pane (add another)")
        else:
            self.flash("synchronized input off")

    # ---- X7.4 shell integration ----------------------------------------------------------
    def _copy_view(self):
        """The active pane's view in copy mode (entered when it is not)."""
        v = self.active_view
        if v is None:
            return None
        if not v.copy_mode:
            v.enter_copy_mode()
        return v if v.copy_mode and v.copy_cursor is not None else None

    def cmd_prompt(self, step):
        v = self._copy_view()
        if v is not None:
            v.prompt_jump(step)

    def cmd_select_output(self):
        v = self._copy_view()
        if v is not None:
            v.select_output()

    # ---- X7.5 monitors and triggers ---------------------------------------------------------
    def cmd_monitor_activity(self):
        pane = self.active_pane
        self.command("set-monitor", {"pane": pane, "activity": "toggle"},
                     lambda res: self.flash("activity monitor %s for pane %d" % (
                         "on" if res.get("activity") else "off", pane)))

    def cmd_monitor_silence(self):
        pane = self.active_pane
        text = self.input_box("Silence monitor",
                              "Seconds without output before the alert (empty: off):", "")
        if text is None:
            return
        text = text.strip()
        secs = None
        if text:
            try:
                secs = float(text)
            except ValueError:
                secs = 0
            if not 0.5 <= secs <= 86400:
                self.toast("silence: a number of seconds from 0.5 to 86400", "danger", 4)
                return
        self.command("set-monitor", {"pane": pane, "silence": secs},
                     lambda res: self.flash("silence monitor %s for pane %d" % (
                         "%gs" % res["silence"] if res.get("silence") else "off", pane)))

    def cmd_notify_finish(self):
        pane = self.active_pane

        def done(res):
            f = res.get("finish")
            if f == "mark":
                self.flash("pane %d: you will be told when the command finishes" % pane)
            elif f == "quiet":
                self.flash("pane %d has no prompt marks: you will be told after 10 s of silence"
                           % pane)
            else:
                self.flash("notify when finished: off")
        self.command("set-monitor", {"pane": pane, "finish": "toggle"}, done)

    TRIGGER_ACTIONS = (("Toast", [{"toast": "trigger {line}"}]),
                       ("Toast and bell", [{"toast": "trigger {line}"}, {"bell": True}]),
                       ("Bell", [{"bell": True}]),
                       ("Bookmark in the recording", [{"bookmark": "{line}"}]))

    def cmd_add_trigger(self):
        text = self.input_box("Add a trigger", "Regular expression on finished lines:", "")
        if not text:
            return
        i = self.choose("When it matches", [n for n, _a in self.TRIGGER_ACTIONS], sel=0)
        if i is None:
            return
        self.command("trigger-add", {"match": text, "actions": self.TRIGGER_ACTIONS[i][1]},
                     lambda res: self.flash("trigger %s added (until the server stops)"
                                            % res.get("name")))
