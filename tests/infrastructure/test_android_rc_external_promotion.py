"""Origin-aware publication tests: no real GitHub writes."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gway_remote.android_release_candidate import RepositoryCandidate
from gway_remote import android_rc_external_promotion as p


class ExternalPromotionTests(unittest.TestCase):
    def setUp(self):
        self.c = RepositoryCandidate("a"*40, "b"*40, 820, "0.2.820")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.apk = b"test signed apk"*1000
        (self.root/f"{self.c.candidate_id}.apk").write_bytes(self.apk)
        self.digest = hashlib.sha256(self.apk).hexdigest()
        self.plan = dict(scope=p.SCOPE, candidate_id=self.c.candidate_id,
            source_repository=p.EXTRACTED, source_repository_id=self.c.repository_id,
            source_sha=self.c.source_sha, source_tree=self.c.source_tree,
            version_code=820, destination=p.LEGACY, target_commit="f"*40,
            publication_revision="e"*40, build_run=31, signing_run=41,
            artifact_id=44, apk_sha256=self.digest, certificate_sha256="d"*64,
            lab_install_run=51, bridge_candidate_id=None)
        self.approved = {**self.plan, "approval_run":61}
        self.tag = p.tag_for(self.plan)
        self.state = {}
        self.rows = []
        self.ledger = Mock()
        self.ledger.read.side_effect = lambda _: dict(self.state)
        self.ledger.record.side_effect = lambda _,stage,ev: self.state.update({stage:ev})
        self.gate = Mock(OWNER="arthexis")
        self.writes = []

    def release(self, draft=True):
        return dict(id=71, tag_name=self.tag, target_commitish=self.plan["target_commit"],
            draft=draft, prerelease=False, body=p.release_notes(self.approved),
            assets=[dict(name="gway-remote.apk", state="uploaded", digest="sha256:"+self.digest,
                browser_download_url=f"https://github.com/{self.plan['destination']}/releases/download/{self.tag}/gway-remote.apk")])

    def publish(self, **kw):
        args = dict(destination=self.plan["destination"], revision="e"*40, artifact_dir=self.root,
                    gate=self.gate, approval_run=61, expected_digest=self.digest, confirm=p.PUBLISH)
        args.update(kw)
        return p.publish_exact(self.ledger,self.c,**args)

    def test_approval_requires_exact_run_and_jobs(self):
        origin = dict(id=1412159708)
        row = dict(display_title=p.approval_title(self.plan), repository=origin,
                   head_repository=origin, run_attempt=1, status="completed", conclusion="success",
                   actor={"login":"arthexis"}, triggering_actor={"login":"arthexis"})
        jobs = dict(total_count=2,jobs=[dict(name="approve-external",conclusion="success",run_attempt=1),
                                     dict(name="promote",conclusion="skipped",run_attempt=1)])
        self.gate.api.side_effect = lambda path: jobs if "/jobs?" in path else row
        p.verify_approval(self.plan,self.gate,61)
        for key,value in (("display_title","wrong"),("run_attempt",2),
                          ("triggering_actor",{"login":"other"}),("status","in_progress")):
            with self.subTest(key=key), patch.dict(row,{key:value}), self.assertRaises(ValueError):
                p.verify_approval(self.plan,self.gate,61)
        jobs["jobs"][1]["conclusion"]="success"
        with self.assertRaises(ValueError):
            p.verify_approval(self.plan,self.gate,61)
    def test_preview_and_wrong_digest_cannot_publish(self):
        with self.assertRaisesRegex(ValueError,"explicit_publication_authorization_required"):
            self.publish(confirm="PLAN_ONLY")
        with patch.object(p,"preflight",return_value=(dict(self.plan),None)):
            with self.assertRaisesRegex(ValueError,"approved_digest_mismatch"):
                self.publish(expected_digest="0"*64)
        self.ledger.record.assert_not_called()
        self.gate.gh.assert_not_called()

    def test_draft_then_publish_and_reconcile_exact_bytes(self):
        def gh(*args):
            repo=self.plan["destination"]
            if args[:2]==("release","create"):
                self.assertEqual(Path(args[3]).read_bytes(),self.apk)
                self.assertIn(repo,args)
                self.assertIn("--draft",args)
                self.assertEqual(self.state["approved"],self.approved)
                self.rows.append(self.release())
                self.writes.append("create")
            elif args[:2]==("release","download"):
                self.assertIn(repo,args)
                (Path(args[args.index("--dir")+1])/"gway-remote.apk").write_bytes(self.apk)
                self.writes.append("download")
            elif args[:2]==("release","edit"):
                self.assertEqual(self.writes[-1],"download")
                self.assertIn(repo,args)
                self.rows[0]["draft"]=False
                self.writes.append("publish")
            elif args[0]=="api":
                if "matching-refs" in args[1]:
                    return json.dumps([{"ref":"refs/tags/"+self.tag}] if self.rows and not self.rows[0]["draft"] else [])
                if "/commits/" in args[1]:
                    return json.dumps({"sha":self.plan["target_commit"]})
                if "/releases/" in args[1]:
                    return json.dumps(self.rows[0])
            else:
                raise AssertionError(args)
        self.gate.gh.side_effect=gh
        with patch.object(p,"preflight",side_effect=lambda *a:(dict(self.plan),self.rows[0] if self.rows else None)), \
             patch.object(p,"releases",side_effect=lambda *a:list(self.rows)), \
             patch.object(p,"verify_approval"):
            result=self.publish()
            self.assertEqual(result,{**self.approved,"release_id":71})
            self.assertEqual(self.publish(),result)
            self.assertEqual(self.writes.count("create"),1)
            self.assertEqual(self.writes.count("publish"),1)
            self.rows.clear()
            with self.assertRaisesRegex(ValueError,"publication_intent_uncertain"):
                self.publish()
            self.assertEqual(self.writes.count("create"),1)

    def test_release_metadata_and_digest_are_exact(self):
        row=self.release()
        p.verify_release(self.approved,row,draft=True)
        for bad in (dict(row, target_commitish="0"*40),
                    dict(row, body=row["body"]+"Extra: value\n"),
                    dict(row, assets=[dict(row["assets"][0],digest="sha256:"+"0"*64)])):
            with self.assertRaises(ValueError):
                p.verify_release(self.approved,bad,draft=True)
