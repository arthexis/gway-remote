"""Hosted synthetic module evidence for the exact main source; no physical credentials."""
import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from gway_remote.android_release_candidate import SHA, require

PREFIX = "com.arthexis.gwayremote."
# These tests exercise real Compose panels using synthetic sources or callbacks.
# Never equate a successful hosted workflow alone with the named tests running.
GROUPS = {
    "opportunity_refresh_and_stale": (
        "AndroidRcOpportunityContractTest.refreshRetainsStaleRecordsAndRecovers",
        "AndroidRcOpportunityContractTest.paginationAndConsentValidation",
        "AndroidRcOpportunityContractTest.missingCredentialsNeverCallOpportunityBackend",
    ),
    "opportunity_consent_and_copy_contract": (
        "AndroidRcOpportunityContractTest.paginationAndConsentValidation",
        "OdooOpportunityCopyTest.copiesExactlyOneValuePerButton",
        "OdooOpportunityCopyTest.missingFieldsCannotBeCopied",
    ),
    "liturgia_reader_search_comparison": (
        "AndroidRcLiturgiaContractTest.dayFormAndRightsBoundary",
        "AndroidRcLiturgiaContractTest.readerComparisonBookmarkAndHistory",
        "AndroidRcLiturgiaContractTest.searchPaginationAndSanitizedError",
    ),
    "liturgia_local_library_and_errors": (
        "AndroidRcLiturgiaContractTest.readerComparisonBookmarkAndHistory",
        "AndroidRcLiturgiaContractTest.searchPaginationAndSanitizedError",
    ),
    "quotation_pdf_and_refresh": (
        "OdooQuotationRefreshTest.refreshKeepsFilterAndLastGoodResults",
        "OdooQuotationRefreshTest.pagingAndRecentResetKeepCorrectQuery",
        "OdooQuotationRefreshTest.emptyAndInitialErrorAreRecoverable",
        "OdooQuotationRefreshTest.missingCredentialsNeverCallBackend",
        "OdooQuotationRefreshTest.actualSaveContractUsesSuggestedNameAndLegacyFallback",
    ),
    "feed_read_and_failure": (
        "ActivityFeedComposeTest.filtersOfflineReadAndNavigation",
        "ModuleNavigationComposeTest.feedRemovesWholeReadCardOnlyAfterSuccess",
    ),
    "navigation_and_scope": (
        "ModuleNavigationComposeTest.drawerSelectsAnEntireModuleWithoutOpeningASecondPanel",
        "ModuleNavigationComposeTest.homeHasOnlyAppInformationAndUpdateEntry",
        "ModuleNavigationComposeTest.updatesCheckOncePerEntryNotRecomposition",
        "ModulePageComposeTest.canaryUpdatePageCannotDownloadOrInstallStableRelease",
        "ModulePageComposeTest.deploymentIsDisabledWithoutTokenEvenAfterExplicitConfirmation",
    ),
    "deployment_confirmation": (
        "DeploymentConfirmationTest.confirmationStartsUncheckedAndLabelIsClickable",
        "ModulePageComposeTest.deploymentIsDisabledWithoutTokenEvenAfterExplicitConfirmation",
    ),
}
CASES = frozenset(PREFIX + case for group in GROUPS.values() for case in group)
WORKFLOW = "android-compose-ui.yml"


def validate_ids(source_sha, source_tree, run_id):
    require(all(isinstance(x, str) and SHA.fullmatch(x) for x in (source_sha, source_tree)),
            "invalid_contract_source")
    require(type(run_id) is int and run_id > 0, "invalid_contract_run")


def receipt(source_sha, source_tree, run_id):
    validate_ids(source_sha, source_tree, run_id)
    return {"schema":1, "scope":"hosted_synthetic_module_contracts_v1",
            "source_sha":source_sha, "source_tree":source_tree, "run_id":run_id,
            "profile":"phone", "cases":sorted(CASES), "groups":dict.fromkeys(GROUPS,"pass")}


def from_junit(root, source_sha, source_tree, run_id):
    """Emit only fixed case identities, never logs or fixture/real user text."""
    require(root.is_dir() and not root.is_symlink(), "contract_reports_missing")
    paths = sorted(root.rglob("TEST-*.xml"))
    require(0 < len(paths) <= 100, "contract_reports_missing_or_excessive")
    seen = set()
    for path in paths:
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 4*1024*1024,
                "invalid_contract_report")
        data = path.read_bytes()
        require(b"<!DOCTYPE" not in data.upper() and b"<!ENTITY" not in data.upper(),
                "invalid_contract_report")
        tree = ET.fromstring(data)
        require(tree.tag in ("testsuite", "testsuites"), "invalid_contract_report")
        for case in tree.iter("testcase"):
            name = case.get("classname","")+"."+case.get("name","")
            require(case.find("failure") is None and case.find("error") is None,
                    "hosted_test_failed")
            if name in CASES:
                require(name not in seen and case.find("skipped") is None, "contract_case_duplicate_or_skipped")
                seen.add(name)
    require(seen == CASES, "required_contract_cases_missing")
    return receipt(source_sha, source_tree, run_id)


def successful_run(gate, workflow, run_id, source_sha, job, *, run=None):
    require(type(run_id) is int and run_id > 0, "invalid_evidence_run_id")
    from gway_remote.android_rc_metrics import api_many
    if run is None:
        run, result = api_many(gate,f"actions/runs/{run_id}",f"actions/runs/{run_id}/attempts/1/jobs?per_page=100")
    else:
        result=gate.api(f"actions/runs/{run_id}/attempts/1/jobs?per_page=100")
    gate.verify_run_identity(run, workflow, run_id, "workflow_dispatch", source_sha)
    require(run.get("run_attempt") == 1 and run.get("status") == "completed"
            and run.get("conclusion") == "success"
            and (run.get("actor") or {}).get("login") == gate.OWNER
            and (run.get("triggering_actor") or {}).get("login") == gate.OWNER,
            "hosted_run_unverified")
    jobs = result["jobs"]
    require(result.get("total_count") == len(jobs)
            and len([j for j in jobs if j.get("name") == job and j.get("conclusion") == "success"]) == 1
            and all(j.get("run_attempt")==1 and j.get("conclusion") == "success" for j in jobs), "hosted_jobs_unverified")


def protected_review_main(gate, candidate, *, revision=None):
    from gway_remote.android_rc_metrics import api_many
    branch,rules=api_many(gate,"branches/main","rules/branches/main")
    require(branch.get("protected") is True and branch["commit"]["sha"] == (revision or candidate.source_sha),
            "fast_review_requires_protected_main")
    require(any(r.get("type") == "pull_request" for r in rules)
            and any(r.get("type") == "required_status_checks"
                    and r.get("parameters", {}).get("strict_required_status_checks_policy") is True
                    and {"context": "CI", "integration_id": 15368} in r["parameters"].get("required_status_checks", [])
                    for r in rules), "fast_review_requires_strict_ci")


def premerge_review(gate, candidate):
    from gway_remote.android_rc_metrics import PipelineGate
    if isinstance(gate, PipelineGate):
        return gate.premerge(candidate, _premerge_review)
    return _premerge_review(gate, candidate)


def _premerge_review(gate, candidate):
    """Read merged PR and successful pre-merge CI, without running tests."""
    from datetime import datetime
    source = candidate.source_sha
    rows = gate.api(f"commits/{source}/pulls?per_page=100")
    require(isinstance(rows, list) and len(rows) < 100, "merged_pr_listing_incomplete")
    matches = [r for r in rows if r.get("merge_commit_sha") == source
               and (r.get("base") or {}).get("ref") == "main" and r.get("merged_at")]
    require(len(matches) == 1, "exact_merged_pr_unverified")
    number = matches[0]["number"]
    pr = gate.api(f"pulls/{number}")
    require(pr.get("merged") is True and pr.get("merge_commit_sha") == source
            and (pr.get("base") or {}).get("ref") == "main"
            and (pr["base"].get("repo") or {}).get("full_name") == gate.REPO,
            "exact_merged_pr_unverified")
    head = pr["head"]["sha"]
    require(SHA.fullmatch(head) and (pr["head"].get("repo") or {}).get("full_name") == gate.REPO,"premerge_tree_mismatch")
    from gway_remote.android_rc_metrics import api_many
    path=f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=100"
    if head==source:
        obj,data=api_many(gate,f"git/commits/{head}",path)
        original=obj
    else:
        obj,original,data=api_many(gate,f"git/commits/{head}",f"git/commits/{source}",path)
    require(obj["tree"]["sha"]==original["tree"]["sha"]==candidate.source_tree,"premerge_tree_mismatch")
    runs = data["workflow_runs"]
    require(data.get("total_count") == len(runs) < 100, "premerge_ci_listing_incomplete")
    merged_at = datetime.fromisoformat(pr["merged_at"].replace("Z", "+00:00"))
    eligible = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") == "success"
                and r.get("run_attempt") == 1 and r.get("head_sha") == head
                and r.get("head_branch") == pr["head"]["ref"]
                and (r.get("head_repository") or {}).get("full_name") == gate.REPO
                and r.get("updated_at")
                and datetime.fromisoformat(r["updated_at"].replace("Z", "+00:00")) <= merged_at]
    require(bool(eligible), "premerge_ci_missing")
    run = max(eligible, key=lambda r: r["id"])
    run_id = run["id"]
    gate.verify_run_identity(run, "ci.yml", run_id, "pull_request", head)
    jobs = gate.api(f"actions/runs/{run_id}/attempts/1/jobs?per_page=100")
    require(jobs.get("total_count") == len(jobs["jobs"])
            and len([j for j in jobs["jobs"] if j.get("name") == "CI" and j.get("conclusion") == "success"]) == 1
            and all(j.get("run_attempt")==1 and j.get("conclusion") == "success" for j in jobs["jobs"]), "premerge_ci_jobs_unverified")
    return {"policy": "premerge_ci_v1", "pr": number, "pr_head": head,
            "ci_run": run_id, "source_sha": source, "source_tree": candidate.source_tree}


def reconcile_fast_review(gate, candidate, *, build_run, build_workflow_sha=None):
    evidence = premerge_review(gate, candidate)
    if build_workflow_sha is not None:
        from gway_remote.android_rc_compatibility import reviewed_delivery
        reviewed_delivery(gate, candidate, build_workflow_sha)
        evidence["build_workflow_sha"] = build_workflow_sha
    successful_run(gate, "android-release-candidate.yml", build_run,
                   build_workflow_sha or candidate.source_sha, "build")
    return {**evidence, "build_run": build_run, "emulator": "not_run",
            "physical": "not_run"}


def reconcile(gate, candidate, *, ci_run, compose_run, build_run):
    """Independently fetch exact source CI, build and named hosted fixture evidence."""
    import tempfile
    require(len({ci_run, compose_run, build_run}) == 3, "evidence_run_conflict")
    successful_run(gate, "ci.yml", ci_run, candidate.source_sha, "CI")
    successful_run(gate, "android-release-candidate.yml", build_run, candidate.source_sha, "build")
    successful_run(gate, WORKFLOW, compose_run, candidate.source_sha, "compose-ui")
    name = f"android-rc-contract-{compose_run}"
    listing = gate.api(f"actions/runs/{compose_run}/artifacts?per_page=100")
    rows = listing["artifacts"]
    require(listing.get("total_count") == len(rows), "contract_listing_incomplete")
    found = [x for x in rows if x.get("name") == name and x.get("expired") is False]
    require(len(found) == 1 and type(found[0].get("id")) is int and found[0]["id"] > 0,
            "contract_artifact_missing")
    artifact_id = found[0]["id"]
    meta = gate.api(f"actions/artifacts/{artifact_id}")
    require(meta.get("name") == name and meta.get("expired") is False
            and (meta.get("workflow_run") or {}).get("id") == compose_run
            and (meta.get("workflow_run") or {}).get("head_sha") == candidate.source_sha,
            "contract_artifact_identity_mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        gate.download(compose_run, name, tmp)
        path = Path(tmp)/"contracts.json"
        require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 16384,
                "contract_artifact_invalid")
        payload = json.loads(path.read_text())
    require(payload == receipt(candidate.source_sha, candidate.source_tree, compose_run),
            "contract_receipt_mismatch")
    return {"ci_run":ci_run, "compose_run":compose_run, "build_run":build_run,
            "contract_artifact_id":artifact_id, "hosted_groups":dict.fromkeys(GROUPS,"pass")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(from_junit(args.report_dir, args.sha, args.tree, args.run_id), sort_keys=True))


if __name__ == "__main__":
    main()
