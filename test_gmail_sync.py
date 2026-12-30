"""Only synthetic Gmail responses, temporary paths and dummy credentials."""
import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import gmail_sync as g
from test_mail_import import LINKEDIN_PLAIN, INDEED_PLAIN, make_email


class GmailTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"jobs.sqlite"
        self.cache=self.path.with_suffix(".dpapi")
        cache=patch.object(g,"CACHE",self.cache)
        cache.start()
        self.addCleanup(cache.stop)
        self.calls=[]
        self.items={
            k:dict(labelIds=["L"],raw=base64.urlsafe_b64encode(make_email(body)).decode().rstrip("="))
            for k,body in [("first",LINKEDIN_PLAIN),("second",INDEED_PLAIN)]
        }

    def fake(self,endpoint,params,token):
        self.calls.append((endpoint,params,token))
        if endpoint=="labels":
            return dict(labels=[dict(id="L",name=g.DEFAULT_LABEL,type="user")])
        if endpoint=="messages":
            if "pageToken" in params: return dict(messages=[dict(id="second")])
            return dict(messages=[dict(id="first")],nextPageToken="p")
        item=self.items[endpoint.split("/")[1]]
        if isinstance(item,Exception): raise item
        return item

    def sync(self,label=g.DEFAULT_LABEL):
        with patch.object(g,"access",return_value="dummy"),patch.object(g,"request",side_effect=self.fake):
            return g.synchronize(self.path,label,7,25)

    def test_incremental_pages(self):
        self.assertIn("Added 3",self.sync()[0])
        self.assertTrue(all(t=="dummy" for _,_,t in self.calls))
        self.assertEqual([e for e,_,_ in self.calls],["labels","messages","messages","messages/second","messages/first"])
        for _,params,_ in self.calls[1:3]:
            self.assertEqual(params["labelIds"],"L")
            self.assertEqual(params["q"],"newer_than:7d")
        self.assertEqual(self.calls[2][1]["pageToken"],"p")
        self.assertEqual(self.calls[3][1]["format"],"raw")
        self.calls.clear()
        self.assertIn("Skipped 2",self.sync()[0])
        self.assertEqual(len(self.calls),3)

    def test_missing_label(self):
        with self.assertRaises(g.SyncError): self.sync("other")
        self.assertEqual(len(self.calls),1)

    def test_changed_label_and_retry(self):
        self.items["second"]["labelIds"]=[]
        self.assertIn("Failed 1",self.sync()[0])
        self.items["second"]["labelIds"]=["L"]
        self.assertIn("Added 1",self.sync()[0])

    def test_missing_message(self):
        self.items["second"]=g.MessageUnavailable()
        self.assertIn("Added 2",self.sync()[0])

    def test_interruption(self):
        self.items["second"]=g.SyncError("Google HTTP 429")
        summary,notes=self.sync()
        self.assertIn("429",summary)
        self.assertIn("Failed 2",notes[1])
        self.assertEqual(len(self.calls),4)

    def test_bad_scope(self):
        with patch.object(g,"read_client"),patch.object(g,"authorization_code"),patch.object(g,"request",return_value=dict(scope="unexpected",access_token="test",refresh_token="dummy")):
            with self.assertRaises(g.SyncError): g.access("dummy")
        self.assertFalse(self.cache.exists())

    def test_invalid_input(self):
        with patch.object(g,"access") as access:
            for days,count in [(0,25),(7,1000)]:
                with self.assertRaises(g.SyncError): g.synchronize(self.path,g.DEFAULT_LABEL,days,count)
            access.assert_not_called()

    @unittest.skipUnless(os.name=="nt","Windows DPAPI")
    def test_local_cache(self):
        client=dict(client_id="example.apps.googleusercontent.com",client_secret="dummy")
        path=self.path.with_suffix(".json")
        path.write_text(json.dumps(dict(installed=client)))
        with patch.object(g,"authorization_code",return_value={}),patch.object(g,"request",return_value=dict(access_token="mock",refresh_token="fake-refresh",scope=g.SCOPE)) as req:
            self.assertEqual(g.access(path),"mock")
            self.assertNotIn(b"fake-refresh",self.cache.read_bytes())
            self.assertEqual(g.access(),"mock")
            self.assertEqual(req.call_args.args[1]["grant_type"],"refresh_token")

    def test_loopback_state_and_pkce(self):
        import hashlib
        import http.client
        import threading
        from urllib.parse import parse_qs, urlsplit, urlencode
        urls=[]
        threads=[]
        responses=[]
        def browser(url):
            params=parse_qs(urlsplit(url).query)
            urls.append(params)
            dest=urlsplit(params["redirect_uri"][0])
            def callback():
                for state in ("bad",params["state"][0]):
                    conn=http.client.HTTPConnection("127.0.0.1",dest.port,timeout=3)
                    conn.request("GET","/?"+urlencode(dict(state=state,code="dummy")))
                    response=conn.getresponse()
                    responses.append(response.status)
                    response.read()
                    conn.close()
            thread=threading.Thread(target=callback,daemon=True)
            thread.start()
            threads.append(thread)
            return True
        import time
        clock=time.monotonic
        start=clock()
        with patch.object(g.webbrowser,"open_new_tab",side_effect=browser),patch.object(g.time,"monotonic",side_effect=lambda:clock() if clock()-start<5 else start+200):
            params=g.authorization_code(dict(client_id="fake"))
        threads[0].join(3)
        self.assertEqual(responses,[404,200])
        digest=hashlib.sha256(params["code_verifier"].encode()).digest()
        self.assertEqual(urls[0]["code_challenge"],[base64.urlsafe_b64encode(digest).decode().rstrip("=")])
        self.assertEqual(urls[0]["scope"],[g.SCOPE])
