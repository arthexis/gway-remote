"""Origin-aware publication tests: no real GitHub writes."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from gway_remote.android_release_candidate import CandidateLedger, RepositoryCandidate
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
        self.ledger.db.execute.return_value.fetchall.return_value = []
        self.ledger.encode.side_effect = CandidateLedger.encode
        self.gate = Mock(OWNER="arthexis")
        self.writes = []

    def release(self, draft=True):
        return dict(id=71, tag_name=self.tag, target_commitish=self.plan["target_commit"],
            draft=draft, prerelease=False, body=p.release_notes(self.approved),
            assets=[dict(id=72, name="gway-remote.apk", state="uploaded", digest="sha256:"+self.digest,
                url=f"https://api.github.com/repos/{self.plan['destination']}/releases/assets/72",
                browser_download_url=f"https://github.com/{self.plan['destination']}/releases/download/"
                + ("untagged-"+"a"*20 if draft else self.tag) + "/gway-remote.apk")])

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
            elif args[0]=="api" and "PATCH" in args:
                self.assertEqual(self.writes[-1],"download")
                self.assertEqual(args[1],f"repos/{repo}/releases/71")
                self.rows[0]=self.release(draft=False)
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
        def download(argv, **kw):
            self.assertEqual(argv, ["gh","api",f"repos/{self.plan['destination']}/releases/assets/72",
                                    "-H","Accept: application/octet-stream"])
            kw["stdout"].write(self.apk)
            self.writes.append("download")
        self.gate.gh.side_effect=gh
        with patch("subprocess.run",side_effect=download), patch.object(p,"preflight",side_effect=lambda *a:(dict(self.plan),self.rows[0] if self.rows else None)), \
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

    def test_resume_requires_exact_pre_send_checkpoint(self):
        store = CandidateLedger(self.root/"ledger.sqlite")
        self.addCleanup(store.close)
        store.allocate(self.c, published_version=819, installed_version=819)
        state = dict(approved=self.approved, accepted=self.approved)
        self.assertFalse(p.may_resume_before_draft(store,state,self.approved))
        p.record_draft_intent(store,self.approved,p.DRAFT_READY)
        self.assertTrue(p.may_resume_before_draft(store,state,self.approved))
        self.assertFalse(p.may_resume_before_draft(store,dict(state, published={}),self.approved))
        changed = dict(self.approved, approval_run=62)
        with self.assertRaisesRegex(ValueError,"external_draft_checkpoint_conflict"):
            p.may_resume_before_draft(store,dict(approved=changed,accepted=changed),changed)
        p.record_draft_intent(store,self.approved,p.DRAFT_SEND)
        self.assertFalse(p.may_resume_before_draft(store,state,self.approved))
        self.assertFalse(p.may_resume_before_draft(store,dict(state, accepted={}),self.approved))

    def test_audited_831_does_not_admit_different_evidence_or_a_replayed_send(self):
        plan = dict(p.OBSERVED_NO_SEND_831)
        state = dict(approved=plan, accepted=plan)
        self.assertTrue(p.may_resume_before_draft(self.ledger,state,plan))
        for key, value in (("apk_sha256","0"*64),("approval_run",1),("source_tree","0"*40),
                           ("destination",p.LEGACY),("publication_revision","0"*40)):
            changed = dict(plan, **{key:value})
            with self.subTest(key=key):
                self.assertFalse(p.may_resume_before_draft(
                    self.ledger,dict(approved=changed,accepted=changed),changed))
        self.ledger.db.execute.return_value.fetchall.return_value = [(CandidateLedger.encode(plan),None)]
        self.assertFalse(p.may_resume_before_draft(self.ledger,state,plan))

    def test_draft_send_stays_fenced_after_uncertain_create(self):
        store = CandidateLedger(self.root/"ledger.sqlite")
        self.addCleanup(store.close)
        store.allocate(self.c,published_version=819,installed_version=819)
        self.ledger.db = store.db
        def gh(*args):
            if "matching-refs" in args[1]:
                return "[]"
            if args[:2] == ("release","create"):
                self.writes.append("create")
                raise OSError("connection lost after send")
            raise AssertionError(args)
        self.gate.gh.side_effect = gh
        # Main can move after approval and before the first network mutation.
        with patch.object(p,"verify_approval"), patch.object(p,"preflight",side_effect=[
                (self.plan,None),ValueError("external_promotion_main_moved")]):
            with self.assertRaisesRegex(ValueError,"external_promotion_main_moved"):
                self.publish()
        self.assertEqual(self.writes,[])
        self.assertTrue(p.may_resume_before_draft(self.ledger,self.state,self.approved))
        with patch.object(p,"verify_approval"), patch.object(p,"preflight",side_effect=lambda *a:(dict(self.plan),None)):
            with self.assertRaisesRegex(OSError,"connection lost"):
                self.publish()
            with self.assertRaisesRegex(ValueError,"publication_intent_uncertain"):
                self.publish()
        self.assertEqual(self.writes,["create"])

    def test_existing_tag_in_either_repository_blocks_create(self):
        for collision in (p.LEGACY,p.EXTRACTED):
            with self.subTest(repository=collision):
                self.gate.gh.side_effect = lambda _, path: json.dumps(
                    [{"ref":"refs/tags/"+self.tag}] if path.startswith(f"repos/{collision}/") else [])
                with self.assertRaisesRegex(ValueError,"external_draft_tag_already_present"):
                    p.verify_no_draft_tag(self.gate,self.approved)

    def test_release_metadata_and_digest_are_exact(self):
        row=self.release()
        p.verify_release(self.approved,row,draft=True)
        for bad in (dict(row, target_commitish="0"*40),
                    dict(row, body=row["body"]+"Extra: value\n"),
                    dict(row, assets=[dict(row["assets"][0],digest="sha256:"+"0"*64)])):
            with self.assertRaises(ValueError):
                p.verify_release(self.approved,bad,draft=True)

    def test_temporary_url_is_draft_only_and_repository_bound(self):
        row = self.release()
        p.verify_release(self.approved, row, draft=True)
        asset = row["assets"][0]
        for url in ("https://evil.example/gway-remote.apk",
                    asset["browser_download_url"].replace("arthexis/gway-remote", "arthexis/gway-android"),
                    asset["browser_download_url"] + "?x=1"):
            with patch.dict(asset, {"browser_download_url":url}), self.assertRaises(ValueError):
                p.verify_release(self.approved, row, draft=True)
        with patch.dict(asset, {"url":asset["url"].replace("/72", "/73")}), self.assertRaises(ValueError):
            p.verify_release(self.approved, row, draft=True)
        with patch.dict(row, {"draft":False}), self.assertRaises(ValueError):
            p.verify_release(self.approved, row, draft=False)
        p.verify_release(self.approved, self.release(draft=False), draft=False)

    def test_repair_accepts_reviewed_descendant_independent_of_diff_size(self):
        old, new = "e"*40, "f"*40
        compare = dict(status="ahead", base_commit={"sha":old},
                       merge_base_commit={"sha":old}, ahead_by=1, behind_by=0)
        self.gate.api.return_value = compare
        for count, files in ((1, []), (37, [{"filename":"gway_remote/api.py"}]),
                             (5000, None)):
            with self.subTest(count=count), patch.dict(compare, ahead_by=count, files=files):
                p.validate_recovery_ancestry(self.gate, old, new)
        self.gate.api.assert_called_with(f"compare/{old}...{new}?per_page=1")

    def test_repair_rejects_unrelated_or_unverified_history(self):
        old, new = "e"*40, "f"*40
        compare = dict(status="ahead", base_commit={"sha":old},
                       merge_base_commit={"sha":old}, ahead_by=37, behind_by=0)
        self.gate.api.return_value = compare
        for change in ({"status":"diverged"}, {"status":"behind"},
                       {"base_commit":{"sha":"0"*40}}, {"merge_base_commit":{"sha":"0"*40}},
                       {"ahead_by":0}, {"ahead_by":None}, {"ahead_by":True},
                       {"behind_by":1}, {"behind_by":None}, {"behind_by":False}):
            with self.subTest(change=change), patch.dict(compare, change), \
                    self.assertRaisesRegex(ValueError,"publication_repair_not_admitted"):
                p.validate_recovery_ancestry(self.gate, old, new)
        with self.assertRaisesRegex(ValueError,"repair_revision_invalid"):
            p.validate_recovery_ancestry(self.gate, "main", new)

    def test_descendant_preflight_keeps_original_approval_and_requires_owned_release(self):
        revision = "c"*40
        self.state.update(accepted=self.approved, approved=self.approved,
                          signed={"workflow_sha":self.plan["target_commit"]})
        self.ledger.db.execute.return_value.fetchone.return_value = (820,)
        external = Mock()
        external.api.return_value = {"commit":{"sha":self.c.source_sha}}
        self.gate.gh.return_value = json.dumps(
            {"full_name":p.LEGACY,"id":p.SigningBackend.REPOSITORY_ID})

        def api(path):
            if path.startswith("compare/"):
                old = path.split("/")[1].split("...")[0]
                return dict(status="ahead", base_commit={"sha":old},
                            merge_base_commit={"sha":old}, ahead_by=37, behind_by=0)
            if path.startswith("git/commits/"):
                return {"tree":{"sha":"b"*40}}
            if path == "branches/main":
                return {"commit":{"sha":revision}}
            raise AssertionError(path)

        self.gate.api.side_effect = api
        with patch.object(p,"binding",side_effect=lambda *args: dict(self.plan)) as binding, \
                patch.object(p,"ExternalGate",return_value=external), \
                patch.object(p,"repository_matches",return_value=True), \
                patch("gway_remote.android_rc_contracts.protected_review_main") as protected, \
                patch("gway_remote.android_rc_contracts.premerge_review") as review, \
                patch.object(p,"reviewed_source"), \
                patch("gway_remote.android_rc_promotion.workflow_source",return_value="LEGACY_ANDROID_PUBLISHER_RETIRED"), \
                patch("gway_remote.android_rc_external._tree_path",return_value="b"*40), \
                patch("gway_remote.android_rc_contracts.successful_run"), \
                patch("gway_remote.android_rc_coordinator.local_artifact",return_value=Mock(apk_sha256=self.digest)), \
                patch.object(p,"verify_channel",return_value=self.release()) as channel:
            def preflight():
                return p.preflight(self.ledger,self.c,p.LEGACY,revision,self.root,self.gate)

            plan, match = preflight()
            self.assertEqual(plan,self.plan)
            self.assertEqual(match,self.release())
            for ancestor in (self.plan["publication_revision"], self.plan["target_commit"]):
                self.gate.api.assert_any_call(f"compare/{ancestor}...{revision}?per_page=1")
            binding.assert_called_with(self.ledger,self.c,p.LEGACY,self.plan["publication_revision"])
            protected.assert_called_with(self.gate,self.c,revision=revision)
            self.assertEqual(review.call_args.args[1].source_sha,revision)
            channel.return_value = None
            with self.assertRaisesRegex(ValueError,"publication_repair_requires_existing_release"):
                preflight()
            def draft_checkpoint(sql, args=()):
                if "MAX(version)" in sql:
                    return Mock(fetchone=Mock(return_value=(820,)))
                self.assertIn("dispatch_intent",sql)
                rows = [(CandidateLedger.encode(self.approved),None)] if args[1] == p.DRAFT_READY else []
                return Mock(fetchall=Mock(return_value=rows))
            def refs(*args):
                if "matching-refs" in args[1]:
                    return "[]"
                return json.dumps({"full_name":p.LEGACY,"id":p.SigningBackend.REPOSITORY_ID})
            with patch.object(self.ledger.db.execute,"side_effect",draft_checkpoint), \
                    patch.object(self.gate.gh,"side_effect",refs):
                approved_plan, missing_release = preflight()
                self.assertEqual(approved_plan,self.plan)
                self.assertIsNone(missing_release)
            channel.return_value = dict(self.release(),body="wrong approval")
            with self.assertRaisesRegex(ValueError,"external_release_notes_mismatch"):
                preflight()
            channel.return_value = self.release()
            self.state["accepted"] = {**self.approved,"approval_run":62}
            with self.assertRaisesRegex(ValueError,"publication_repair_requires_original_approval"):
                preflight()
            self.state["accepted"] = self.approved
            protected.side_effect = ValueError("fast_review_requires_protected_main")
            with self.assertRaisesRegex(ValueError,"fast_review_requires_protected_main"):
                preflight()
        self.ledger.record.assert_not_called()

    def test_descendant_publication_recovers_existing_draft(self):
        revision = "c"*40
        self.state.update(accepted=self.approved, approved=self.approved,
                          signed={"workflow_sha":self.plan["target_commit"]})
        self.ledger.db.execute.return_value.fetchone.return_value = (820,)
        version_cursor = self.ledger.db.execute.return_value
        self.ledger.db.execute.side_effect = lambda sql, *args: version_cursor if "MAX(version)" in sql else []
        self.rows.append(self.release())
        external = Mock()
        external.api.return_value = {"commit":{"sha":self.c.source_sha}}
        repo = self.plan["destination"]
        downloaded = self.apk
        public_download = self.apk

        def api(path):
            if path.startswith("compare/"):
                old = path.split("/")[1].split("...")[0]
                self.assertEqual(path, f"compare/{old}...{revision}?per_page=1")
                return dict(status="ahead", base_commit={"sha":old},
                            merge_base_commit={"sha":old}, ahead_by=37, behind_by=0)
            if path.startswith("git/commits/"):
                return {"tree":{"sha":"b"*40}}
            if path == "branches/main":
                return {"commit":{"sha":revision}}
            raise AssertionError(path)

        def gh(*args):
            if args == ("api", f"repos/{repo}"):
                return json.dumps({"full_name":repo,"id":p.SigningBackend.REPOSITORY_ID})
            if args == ("api", f"repos/{repo}/git/matching-refs/tags/{self.tag}"):
                return json.dumps([] if self.rows[0]["draft"] else [{"ref":"refs/tags/"+self.tag}])
            if args == ("api", f"repos/{repo}/commits/{self.tag}"):
                return json.dumps({"sha":self.plan["target_commit"]})
            if args == ("api", f"repos/{repo}/releases/71"):
                return json.dumps(self.rows[0])
            if args == ("api", f"repos/{repo}/releases/latest"):
                self.assertFalse(self.rows[0]["draft"])
                return json.dumps(self.rows[0])
            if args == ("api", f"repos/{repo}/releases/71", "-X", "PATCH",
                        "-F", "draft=false", "-f", "make_latest=true"):
                self.assertEqual(self.writes[-1], "draft-download")
                self.assertEqual(self.state["approved"], self.approved)
                self.rows[0] = self.release(draft=False)
                self.writes.append("publish")
                return json.dumps(self.rows[0])
            if args[:2] == ("release","download"):
                self.assertEqual(args[2], self.tag)
                self.assertIn(repo, args)
                (Path(args[args.index("--dir")+1])/"gway-remote.apk").write_bytes(public_download)
                self.writes.append("public-download")
                return ""
            raise AssertionError(args)  # Includes any attempt to create a release.

        def download(argv, **kw):
            self.assertEqual(argv, ["gh","api",f"repos/{repo}/releases/assets/72",
                                    "-H","Accept: application/octet-stream"])
            kw["stdout"].write(downloaded)
            self.writes.append("draft-download")

        self.gate.api.side_effect = api
        self.gate.gh.side_effect = gh
        with patch.object(p,"binding",side_effect=lambda *args: dict(self.plan)) as binding, \
                patch.object(p,"ExternalGate",return_value=external), \
                patch.object(p,"repository_matches",return_value=True), \
                patch("gway_remote.android_rc_contracts.protected_review_main"), \
                patch("gway_remote.android_rc_contracts.premerge_review"), \
                patch.object(p,"reviewed_source"), \
                patch("gway_remote.android_rc_promotion.workflow_source",return_value="LEGACY_ANDROID_PUBLISHER_RETIRED"), \
                patch("gway_remote.android_rc_external._tree_path",return_value="b"*40), \
                patch("gway_remote.android_rc_contracts.successful_run"), \
                patch("gway_remote.android_rc_coordinator.local_artifact",return_value=Mock(apk_sha256=self.digest)), \
                patch.object(p,"releases",side_effect=lambda gate, origin: list(self.rows) if origin == repo else []), \
                patch.object(p,"verify_approval") as approval, \
                patch("subprocess.run",side_effect=download):
            downloaded = b"corrupt draft bytes"
            with self.assertRaisesRegex(ValueError,"external_published_bytes_mismatch"):
                self.publish(revision=revision)
            self.assertTrue(self.rows[0]["draft"])
            self.assertNotIn("published", self.state)
            self.assertNotIn("publish", self.writes)
            downloaded = self.apk
            self.writes.clear()
            public_download = b"wrong public bytes"
            with self.assertRaisesRegex(ValueError, "external_published_bytes_mismatch"):
                self.publish(revision=revision)
            self.assertFalse(self.rows[0]["draft"])
            self.assertNotIn("published", self.state)
            self.assertEqual(self.writes, ["draft-download", "publish", "public-download"])

            # Recheck the existing public release rather than mutating it again.
            public_download = self.apk
            result = self.publish(revision=revision)
            self.assertEqual(result, {**self.approved, "release_id":71})
            self.assertEqual(self.state["published"], result)
            self.assertEqual(self.writes, ["draft-download", "publish", "public-download", "public-download"])
            binding.assert_called_with(self.ledger,self.c,repo,self.plan["publication_revision"])
            approval.assert_called_with(self.plan,self.gate,61)
            self.assertEqual(self.publish(revision=revision), result)
            self.assertEqual(self.writes.count("publish"), 1)
            self.rows.clear()
            with self.assertRaisesRegex(ValueError,"publication_repair_requires_existing_release"):
                self.publish(revision=revision)


class RetiredPublicationTests(unittest.TestCase):
    def test_exact_supersession_requires_absence_on_both_channels(self):
        ledger, gate = Mock(), Mock()
        state = {"approved": {"approval_run": 12}}
        ledger.read.return_value = state
        digest = hashlib.sha256(json.dumps(state, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        rows = {p.LEGACY: [], p.EXTRACTED: []}
        candidate = Mock(version_code=828)
        plan = {"destination": p.EXTRACTED}
        def verify(cid=p.RETIRED_827):
            p.require_retired_intent(ledger, cid, candidate, plan, rows, gate)
        gate.gh.return_value = "[]"
        with self.assertRaises(ValueError):
            verify()
        with patch.object(p, "RETIRED_EVIDENCE", digest):
            verify()
            self.assertEqual(gate.gh.call_count, 2)
            with self.assertRaises(ValueError):
                verify("a"*64)
            for repo in rows:
                rows[repo].append({"tag_name": "android-v0.2.827"})
                with self.assertRaises(ValueError):
                    verify()
                rows[repo].clear()
            for result in ("[{}]", "null", "{}"):
                gate.gh.return_value = result
                with self.assertRaises(ValueError):
                    verify()
            gate.gh.return_value = "[]"
            candidate.version_code = 827
            with self.assertRaises(ValueError):
                verify()
            candidate.version_code = 828
            plan["destination"] = p.LEGACY
            with self.assertRaises(ValueError):
                verify()
        with self.assertRaisesRegex(ValueError, "publication_intent_retired"):
            p.verify_channel(ledger, Mock(candidate_id=p.RETIRED_827), plan, gate)
        ledger.record.assert_not_called()
