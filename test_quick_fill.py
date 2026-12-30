import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import auto_jd
import library_ui
from library import BRANDS


class FakeWidget:
    def __init__(self,value=""):
        self.value=value
        self.options={}
        self.packed=False

    def get(self):
        return self.value

    def config(self,**options):
        self.options.update(options)

    def pack(self,*args,**kwargs):
        self.packed=True

    def pack_forget(self):
        self.packed=False

    def winfo_manager(self):
        return "pack" if self.packed else ""


def make_page(visible, jobs, source="All sources", view="active", busy=False):
    page=object.__new__(library_ui.LibraryPage)
    page.busy=busy
    page.view=view
    page.jobs=jobs
    page._visible_ids=list(visible)
    page.source=FakeWidget(source)
    page.checked=set()
    page.quick_fill_button=FakeWidget()
    page.checked_label=FakeWidget()
    page.select_all_button=FakeWidget()
    page.clear_button=FakeWidget()
    page.optimize_button=FakeWidget()
    page.trash_button=FakeWidget()
    page.restore_button=FakeWidget()
    page.purge_button=FakeWidget()
    page.fit_button=FakeWidget()
    page.fill_button=FakeWidget()
    page.refresh_button=FakeWidget()
    return page


def job(jid,eligible=True):
    return {"job_id":jid,"_eligible":eligible}


class QuickFillTests(unittest.TestCase):
    def test_count_and_selection_use_visible_filtered_jobs_with_skipped(self):
        jobs={"a":job("a"),"b":job("b",False),"hidden":job("hidden")}
        page=make_page(["a","b","missing"],jobs)
        page.checked={"hidden"}
        seen=[]

        def fake_targets(visible,include_skipped=False):
            self.assertTrue(include_skipped)
            seen.extend(j["job_id"] for j in visible)
            return [(j["job_id"],"sid-"+j["job_id"]) for j in visible if j["_eligible"]]

        with patch.object(library_ui.jd_inbox,"targets",side_effect=fake_targets) as targets:
            self.assertEqual(page.quick_fill_ids(),["a"])
            page._update_quick_fill()
            self.assertEqual(targets.call_count,2)
        self.assertEqual(seen,["a","b","a","b"])
        self.assertEqual(page.quick_fill_button.options.get("text"),"Fill missing JDs (1)")
        self.assertEqual(page.quick_fill_button.options.get("state"),"normal")
        self.assertEqual(page.checked,{"hidden"})

    def test_click_passes_only_eligible_ids_without_changing_checks(self):
        jobs={"a":job("a"),"b":job("b",False),"hidden":job("hidden")}
        page=make_page(["a","b"],jobs)
        page.checked={"b","hidden"}
        before=set(page.checked)

        def fake_targets(visible,include_skipped=False):
            return [(j["job_id"],"sid-"+j["job_id"]) for j in visible if j["_eligible"]]

        with patch.object(library_ui.jd_inbox,"targets",side_effect=fake_targets), \
                patch("batch_ui.Batch") as batch_cls, patch("auto_jd.launch") as launch:
            page.quick_fill_missing()

        batch_cls.assert_called_once_with(page,selected_ids=["a"])
        launch.assert_called_once_with(batch_cls.return_value,None,True)
        self.assertEqual(page.checked,before)

    def test_quick_fill_missing_reaches_real_launch_bridge_boundary(self):
        page=make_page(["a"],{"a":{
            "job_id":"a",
            "stage":"Not applied",
            "jd_label":"Pending",
            "deleted":False,
        }})
        page.path=":memory:"
        class DB:
            _conn=sqlite3.connect(":memory:")
        page.db=DB()
        self.addCleanup(page.db._conn.close)
        class StopAtBridge(Exception):
            pass
        with patch.object(library_ui.jd_inbox,"targets",return_value=[("a","sid-a")]), \
                patch.object(auto_jd,"targets",return_value=[("a","sid-a")]) as targets, \
                patch.object(auto_jd,"Bridge",side_effect=StopAtBridge) as bridge:
            with self.assertRaises(StopAtBridge):
                page.quick_fill_missing()
        targets.assert_called_once()
        bridge.assert_called_once()
        self.assertEqual(bridge.call_args.args[0],":memory:")
        self.assertEqual(bridge.call_args.args[1],[("a","sid-a")])

    def test_guards_disable_and_do_not_launch(self):
        linkedin=BRANDS["linkedin"]
        other=next(v for k,v in BRANDS.items() if k!="linkedin")
        cases=[
            dict(visible=["a"],source=linkedin,view="active",busy=True),
            dict(visible=["a"],source=linkedin,view="deleted",busy=False),
            dict(visible=["a"],source=other,view="active",busy=False),
            dict(visible=["a"],source=linkedin,view="active",busy=False,eligible=False),
        ]
        for case in cases:
            with self.subTest(case=case):
                eligible=case.pop("eligible",True)
                page=make_page(case["visible"],{"a":job("a",eligible)},
                               source=case["source"],view=case["view"],busy=case["busy"])
                targets=MagicMock(return_value=[])
                with patch.object(library_ui.jd_inbox,"targets",targets), \
                        patch("batch_ui.Batch") as batch_cls, patch("auto_jd.launch") as launch:
                    page._update_quick_fill()
                    page.quick_fill_missing()
                    batch_cls.assert_not_called()
                    launch.assert_not_called()
                self.assertEqual(page.quick_fill_button.options.get("state"),"disabled")
                if case["source"]!=linkedin and case["view"]=="active":
                    targets.assert_not_called()
                if not eligible and case["source"]==linkedin and case["view"]=="active":
                    self.assertEqual(page.quick_fill_button.options.get("text"),"Fill missing JDs (0)")

    def test_busy_disables_but_keeps_count(self):
        page=make_page(["a"],{"a":job("a")})
        page.busy=True
        with patch.object(library_ui.jd_inbox,"targets",return_value=[("a","sid-a")]):
            page._update_quick_fill()
        self.assertEqual(page.quick_fill_button.options.get("text"),"Fill missing JDs (1)")
        self.assertEqual(page.quick_fill_button.options.get("state"),"disabled")

    def test_selection_toggles_only_write_affected_rows(self):
        page=make_page(["a","b"],{"a":job("a"),"b":job("b")})
        page.tree=MagicMock()
        targets=MagicMock(return_value=[("a","sid-a")])
        with patch.object(library_ui.jd_inbox,"targets",targets):
            page.toggle_check("a")
            page.tree.set.assert_called_once_with("a","Pick","☑")
            self.assertEqual(page.checked_label.options["text"],"Selected 1 / Shown 2")
            self.assertEqual(page.clear_button.options["state"],"normal")
            self.assertEqual(page.optimize_button.options["state"],"normal")
            page.tree.set.reset_mock()
            page.toggle_all_visible()
            self.assertEqual(page.checked,{"a","b"})
            page.tree.set.assert_called_once_with("b","Pick","☑")
            self.assertEqual(page.checked_label.options["text"],"Selected 2 / Shown 2")
            page.tree.set.reset_mock()
            page.toggle_all_visible()
            self.assertEqual(page.checked,set())
            self.assertEqual(page.tree.set.call_count,2)
            self.assertEqual(page.checked_label.options["text"],"Selected 0 / Shown 2")
            self.assertEqual(page.clear_button.options["state"],"disabled")
            self.assertEqual(page.optimize_button.options["state"],"normal")
            self.assertEqual(page.select_all_button.options["state"],"normal")
            targets.assert_not_called()


class LaunchParentTests(unittest.TestCase):
    class FakeBatch:
        def __init__(self,page):
            self.page=page
            self.visible=[{"job_id":"a"}]

    class FakePage:
        path=":memory:"
        jobs={"a":{"title":"Role"}}

        def __init__(self):
            self.notes=[]
            self.footer=FakeWidget()
            self.reloaded=[]

        def reload(self,jid=None):
            self.reloaded.append(jid)

        def winfo_toplevel(self):
            return self

    def test_messages_use_page_when_setup_is_none(self):
        page=self.FakePage()
        batch=self.FakeBatch(page)
        with patch.object(auto_jd,"targets",return_value=[]), \
                patch.object(auto_jd.messagebox,"showinfo") as info:
            auto_jd.launch(batch,None,True)
        self.assertIs(info.call_args.kwargs["parent"],page)

        with patch.object(auto_jd,"refresh_targets",return_value=[]), \
                patch.object(auto_jd.messagebox,"showinfo") as info:
            auto_jd.launch(batch,None,True,refresh=True)
        self.assertIs(info.call_args.kwargs["parent"],page)

        with patch.object(auto_jd,"targets",return_value=[("a","sid-a")]), \
                patch.object(auto_jd,"Bridge",side_effect=OSError), \
                patch.object(auto_jd.messagebox,"showerror") as error:
            auto_jd.launch(batch,None,True)
        self.assertIs(error.call_args.kwargs["parent"],page)

    def test_setup_is_destroyed_only_when_present(self):
        page=self.FakePage()
        batch=self.FakeBatch(page)
        class StopAtWindow(Exception):
            pass
        with patch.object(auto_jd,"targets",return_value=[("a","sid-a")]), \
                patch.object(auto_jd,"Bridge",return_value=MagicMock()), \
                patch.object(auto_jd.tk,"Toplevel",side_effect=StopAtWindow) as toplevel:
            with self.assertRaises(StopAtWindow):
                auto_jd.launch(batch,None,True)
            setup=MagicMock()
            with self.assertRaises(StopAtWindow):
                auto_jd.launch(batch,setup,True)
        setup.destroy.assert_called_once_with()
        self.assertEqual(toplevel.call_count,2)

    def test_stale_desktop_is_refused_before_bridge(self):
        page=self.FakePage()
        batch=self.FakeBatch(page)
        with TemporaryDirectory() as folder:
            manifest=Path(folder)/"manifest.json"
            manifest.write_text(json.dumps({"version":"9.9.9"}),encoding="utf8")
            with patch.object(auto_jd,"MANIFEST_PATH",manifest), \
                    patch.object(auto_jd,"targets",return_value=[("a","sid-a")]), \
                    patch.object(auto_jd,"Bridge") as bridge, \
                    patch.object(auto_jd.messagebox,"showerror") as error:
                auto_jd.launch(batch,None,True)
        bridge.assert_not_called()
        message=str(error.call_args)
        self.assertIn(auto_jd.EXTENSION_VERSION,message)
        self.assertIn("9.9.9",message)
        self.assertIn("Start.bat",message)
        self.assertIn("Close all desktop instances",message)

    def test_missing_or_bad_manifest_is_handled_gracefully(self):
        page=self.FakePage()
        batch=self.FakeBatch(page)
        for content in (None,"{bad",json.dumps({"version":"<bad>"})):
            with self.subTest(content=content), TemporaryDirectory() as folder:
                manifest=Path(folder)/"manifest.json"
                if content is not None:
                    manifest.write_text(content,encoding="utf8")
                with patch.object(auto_jd,"MANIFEST_PATH",manifest), \
                        patch.object(auto_jd,"targets",return_value=[("a","sid-a")]), \
                        patch.object(auto_jd,"Bridge") as bridge, \
                        patch.object(auto_jd.messagebox,"showerror") as error:
                    auto_jd.launch(batch,None,True)
                bridge.assert_not_called()
                self.assertIn("Start.bat",str(error.call_args))


if __name__=="__main__":
    unittest.main()
