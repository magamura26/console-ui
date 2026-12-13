"""F7.3 in the client (runs on Windows too): the rename pattern and its
conflicts as a pure function, the preview of the form, and the flow from
the key to the ``rename`` job against a fake job host."""
import unittest
from unittest import mock

from tests.jobs_ui_support import FakeJobHost, ROOT, settle, toasts
from tests.test_client_jobs import ctl_of, jobs_client, pump
from tests.fake_server import compose, row_text

from conmux import client_forms as CF  # noqa: E402
from conmux import client_jobs as CJ  # noqa: E402
from conmux import client_rename as R  # noqa: E402
from conmux import proto as P  # noqa: E402


def new_names(rows):
    return [r[1] for r in rows]


class Plan(unittest.TestCase):
    def plan(self, names, **kw):
        existing = kw.pop("existing", set())
        parent = kw.pop("parent", "photos")
        rows, err = R.plan(names, parent, existing, **kw)
        self.assertIsNone(err)
        return rows

    def test_the_default_changes_nothing(self):
        rows = self.plan(["a.txt", "b.tar.gz", ".bashrc"])
        self.assertEqual([r[2] for r in rows], ["same"] * 3)
        self.assertEqual(new_names(rows), ["a.txt", "b.tar.gz", ".bashrc"])

    def test_counters_and_masks(self):
        rows = self.plan(["a.jpg", "b.jpg", "c.png"], mask="[P]-[C]", start=7, step=3, width=3)
        self.assertEqual(new_names(rows), ["photos-007.jpg", "photos-010.jpg", "photos-013.png"])
        rows = self.plan(["hello.txt"], mask="[N1-2]_[N3-]_[N-3]_[N2]", ext_mask="[E]x")
        self.assertEqual(new_names(rows), ["he_llo_hel_e.txtx"])

    def test_extension_handling(self):
        rows = self.plan(["a.TXT", "noext"], ext_mask="")
        self.assertEqual(new_names(rows), ["a", "noext"])
        rows = self.plan(["a.txt", "b"], ext_mask="bak")
        self.assertEqual(new_names(rows), ["a.bak", "b.bak"])
        self.assertEqual(R.split_name("a.b.c"), ("a.b", "c"))
        self.assertEqual(R.split_name(".hidden"), (".hidden", ""))

    def test_literal_brackets(self):
        rows = self.plan(["x.txt"], mask="[[]N[]]")
        self.assertEqual(new_names(rows), ["[N].txt"])

    def test_case(self):
        rows = self.plan(["My File.TXT", "other.Md"], case="upper", ext_case="lower")
        self.assertEqual(new_names(rows), ["MY FILE.txt", "OTHER.md"])
        rows = self.plan(["my file.txt"], case="title")
        self.assertEqual(new_names(rows), ["My File.txt"])
        rows = self.plan(["mY fILE.txt"], case="first")
        self.assertEqual(new_names(rows), ["My file.txt"])
        rows = self.plan(["ABC"], case="lower")
        self.assertEqual(new_names(rows), ["abc"])

    def test_search_and_replace_plain_and_regex(self):
        rows = self.plan(["a.b.txt", "x.b.txt"], search=".b", replace="_")
        self.assertEqual(new_names(rows), ["a_.txt", "x_.txt"])
        rows = self.plan(["IMG_001.jpg"], search="img", replace="pic", icase=True)
        self.assertEqual(new_names(rows), ["pic_001.jpg"])
        rows = self.plan(["IMG_001.jpg", "IMG_22.jpg"], search=r"IMG_(\d+)", replace=r"p\1",
                         regex=True)
        self.assertEqual(new_names(rows), ["p001.jpg", "p22.jpg"])
        rows = self.plan(["a-b.txt"], search=r"(?P<l>\w)-(?P<r>\w)", replace=r"\g<r>-\g<l>",
                         regex=True)
        self.assertEqual(new_names(rows), ["b-a.txt"])
        # a backslash in plain replacement text is just a backslash
        rows = self.plan(["a.txt"], search="a", replace="\\1")
        self.assertEqual(new_names(rows), ["\\1.txt"])

    def test_a_bad_regular_expression_or_replacement_is_one_error(self):
        rows, err = R.plan(["a"], "p", set(), search="(", regex=True)
        self.assertEqual(rows, [])
        self.assertIn("regular expression", err)
        rows, err = R.plan(["a"], "p", set(), search="a", replace=r"\9", regex=True)
        self.assertEqual(rows, [])
        self.assertIn("replacement", err)

    def test_conflicts(self):
        rows = self.plan(["a.txt", "b.txt", "c.txt"], mask="x", existing={"c.txt", "x.txt", "keep"})
        self.assertEqual([r[2] for r in rows], ["dup", "dup", "dup"])
        rows = self.plan(["a.txt", "b.txt"], mask="[N]2", existing={"a2.txt"})
        self.assertEqual([r[2] for r in rows], ["exists", "ok"])
        # a target that is itself being renamed away is free
        rows = self.plan(["a", "b"], mask="[C]", search="1", replace="b", start=1, existing={"a", "b"})
        self.assertEqual(new_names(rows), ["b", "2"])
        self.assertEqual([r[2] for r in rows], ["ok", "ok"])

    def test_invalid_names(self):
        rows = self.plan(["a.txt"], mask="x/y")
        self.assertEqual(rows[0][2], "invalid")
        rows = self.plan(["a.txt"], mask="", ext_mask="")
        self.assertEqual(rows[0][2], "invalid")
        rows = self.plan(["a.txt"], mask=".", ext_mask="")
        self.assertEqual(rows[0][2], "invalid")
        rows = self.plan(["a.txt"], mask="x" * 300)
        self.assertEqual(rows[0][2], "invalid")

    def test_names_that_are_not_text_are_data(self):
        rows = self.plan(["bad\udcffname.txt", "line\nbreak.txt"], mask="[N]!")
        self.assertEqual(new_names(rows), ["bad\udcffname!.txt", "line\nbreak!.txt"])
        text = "\n".join(t for t, _r in R.preview_lines(rows, None))
        self.assertNotIn("\n.txt", text)
        self.assertIn("\\x0a", text)
        self.assertNotIn("\udcff", text)

    def test_preview_lines_say_what_is_wrong(self):
        rows = self.plan(["a", "b"], mask="x", existing=set())
        lines = R.preview_lines(rows, None)
        self.assertTrue(all(role == "danger" for _t, role in lines))
        self.assertIn("same as another", lines[0][0])
        self.assertEqual(R.preview_lines([], "boom"), [("boom", "danger")])


class Flow(unittest.TestCase):
    def setUp(self):
        self.app, self.fake = jobs_client(self)
        self.ctl = ctl_of(self.app)
        self.lst = self.ctl.panels.active

    def run_dialog(self, answers, select=("file0001.txt", "file0002.txt")):
        self.lst.mark_names(list(select), True, self.app)
        seen = []

        def run(app, title, fields, lines=(), validate=None, hint=None, preview=None):
            base = {f["id"]: f.get("value") for f in fields}
            vals = dict(base, **answers)
            seen.append({"title": title, "validate": validate(vals), "preview": preview(vals),
                         "lines": list(lines)})
            return None if validate(vals) else vals
        with mock.patch.object(CJ, "run_form", run), mock.patch.object(CF, "run_form", run):
            self.app._dispatch("CTRL_F8")
            pump(self.app, self.fake)
        return seen

    def test_the_job_gets_the_old_and_the_new_paths(self):
        seen = self.run_dialog({"mask": "new-[C]", "width": "2"})
        self.assertEqual(seen[0]["title"], "Multi-rename")
        self.assertIsNone(seen[0]["validate"])
        self.assertEqual([t for t, _r in seen[0]["preview"]][0],
                         "file0001.txt  ->  new-01.txt")
        body = self.fake.reqs(P.JR_START)[0]
        self.assertEqual(body["op"], "rename")
        self.assertEqual(body["sources"], ["/data/file0001.txt", "/data/file0002.txt"])
        self.assertEqual(body["options"]["names"], ["/data/new-01.txt", "/data/new-02.txt"])

    def test_a_conflict_with_an_existing_file_is_shown_and_blocks(self):
        seen = self.run_dialog({"mask": "file0003"}, select=("file0001.txt", "file0002.txt"))
        self.assertIn("conflict", seen[0]["validate"])
        self.assertEqual(self.fake.reqs(P.JR_START), [])
        seen = self.run_dialog({"mask": "[N]", "search": "0001", "replace": "0004"},
                               select=("file0001.txt",))
        self.assertIn("conflict", seen[0]["validate"])      # file0004.txt exists in the folder
        self.assertEqual(seen[0]["preview"][0][1], "danger")

    def test_nothing_to_rename_and_bad_numbers_are_refused(self):
        seen = self.run_dialog({}, select=("file0001.txt",))
        self.assertIn("nothing would be renamed", seen[0]["validate"])
        seen = self.run_dialog({"width": "x"}, select=("file0001.txt",))
        self.assertIn("counter", seen[0]["validate"])

    def test_the_cursor_file_when_nothing_is_selected(self):
        self.lst.set_cursor_name("file0010.txt")
        settle(self.app, self.fake)
        seen = []

        def run(app, title, fields, lines=(), validate=None, hint=None, preview=None):
            seen.append([t for t, _r in preview({f["id"]: f.get("value") for f in fields})])
            return None
        with mock.patch.object(CF, "run_form", run):
            self.app._dispatch("CTRL_F8")
            pump(self.app, self.fake)
        self.assertEqual(seen[0][0].split("  ->  ")[0], "file0010.txt")

    def test_read_only_and_the_registry(self):
        app, fake = jobs_client(self, readonly=True)
        app._dispatch("CTRL_F8")
        self.assertEqual(fake.job_reqs, [])
        self.assertEqual(self.app.fm.registry.global_table().get("CTRL_F8"), "fm-multi-rename")

    def test_the_real_form_shows_the_preview(self):
        names = ["a.txt", "b.txt"]
        fields = [{"id": "mask", "kind": "text", "label": "Name mask:", "value": "x-[C]"}]

        def preview(v):
            rows, err = R.plan(names, "p", set(), mask=v["mask"])
            return R.preview_lines(rows, err)
        form = CF.FormDialog(self.app, "Multi-rename", fields, ["lines"], preview=preview)
        scr = compose(self.app)
        form.draw(scr)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("a.txt  ->  x-1.txt", text)
        self.assertIn("b.txt  ->  x-2.txt", text)
        form.handle("y")
        form.draw(scr)
        text = "\n".join(row_text(scr, y) for y in range(scr.rows))
        self.assertIn("a.txt  ->  x-1y.txt", text)
        # a long preview scrolls
        many = ["f%03d" % i for i in range(300)]
        form2 = CF.FormDialog(self.app, "t", fields, [], preview=lambda v: [(n, "text")
                                                                           for n in many])
        form2.draw(scr)
        form2.handle("PGDN")
        form2.draw(scr)
        self.assertGreater(form2.preview_top, 0)


if __name__ == "__main__":
    unittest.main()
