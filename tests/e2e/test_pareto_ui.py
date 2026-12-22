"""Synthetic measured cohorts exercise ties without backfilling production evidence."""
import copy
import re

import pytest
from playwright.sync_api import expect
from historical_allocation import historical_catalog, materialize


def fixture_catalog(original):
    catalog = copy.deepcopy(original)
    runs = [r for r in catalog["comparison"]["runs"] if r["workload"]["harness"] == "aiperf"]
    assert len(runs) == 4
    for run, (output, latency) in zip(runs, [(100, 10), (90, 20), (120, 20), (100, 10)]):
        run["workload"].update(key="synthetic-approved")
        run["eligibility"] = {"eligible": True, "reasons": []}
        run["tested"]["gpu_allocation"] = {
            "total_gpus": 2, "scope": "deployment",
            "source": {"path": "allocation.json", "url": "https://example.test/allocation.json",
                       "pointer": "/deployment/total", "checksum": "sha256:" + "a" * 64},
            "record": {**run["sources"]["run"], "pointer": "/gpu_allocation"},
        }
        run["points"] = [
            {"id": f'{run["id"]}:concurrency:{load}', "load": {"kind": "concurrency", "concurrency": load},
             "metrics": {"output_tok_s": output * 2, "itl_ms_p95": latency,
                         "itl_ms_p50": latency / 2, "ttft_ms_p95": 50},
             "issues": [], "source": {"pointer": f"/sweep/{index}", "result_path": "result.json"}}
            for index, load in enumerate([4, 8])
        ]
    catalog["comparison"]["runs"] = runs
    return catalog, runs


def open_cohort(page, served, mutate=None):
    url, original = served
    catalog, runs = fixture_catalog(original)
    if mutate:
        mutate(runs)
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    for run in runs:
        page.get_by_label("Add by exact run ID").fill(run["id"])
        page.get_by_role("button", name="Add run", exact=True).click()
    return runs


def test_ties_exact_inspection_controls_and_focus(page, served):
    runs = open_cohort(page, served)
    panel = page.locator(".pareto-panel")
    expect(panel.locator('.pareto-graph [data-status="frontier"]')).to_have_count(6)
    expect(panel.locator('.pareto-graph [data-status="dominated"]')).to_have_count(2)
    expect(page.locator("table")).to_have_count(0)
    expect(page.get_by_label("Pareto ITL percentile")).to_have_value("p95")
    expect(page.get_by_label("Pareto ITL percentile").locator('option[value="p95"]')).to_have_text("p95 (8/8 recorded)")
    for run in (runs[0], runs[3]):
        marker = panel.locator(f'.pareto-graph [data-point-id="{run["id"]}:concurrency:4"]')
        marker.focus()
        marker.press("Enter")
        expect(marker).to_be_focused()
        expect(marker).to_have_attribute("aria-pressed", "true")
        expect(panel.locator(f'.pareto-point-controls [data-pareto-point-id="{run["id"]}:concurrency:4"]')).to_have_attribute("aria-pressed", "true")
        expect(panel.locator(".pareto-inspection")).to_contain_text(f'Pareto point: {run["id"]}:concurrency:4')
        expect(panel.locator(".pareto-inspection")).to_contain_text("Derived output throughput: 100 tokens/s/GPU")
        expect(panel.locator(".pareto-inspection")).to_contain_text("Declared deployment allocation: 2 GPUs")
        expect(panel.locator(".pareto-inspection")).to_contain_text("/sweep/0/output_tok_s")
        expect(panel.locator(".pareto-inspection")).to_contain_text("/deployment/total")
    expect(page.get_by_label("Pareto shared concurrency")).to_have_count(0)
    expect(panel.locator('.pareto-graph [data-point-id$=":concurrency:8"]')).to_have_count(4)
    page.get_by_label("Pareto ITL percentile").select_option("p99")
    expect(panel).to_contain_text("No eligible numeric pairs")
    expect(panel).to_contain_text("ITL p99: not-recorded")
    expect(page.locator(".comparison-graph")).to_have_count(3)


def test_mobile_readable_axes_and_coincident_identity(page, served):
    runs = open_cohort(page, served)
    badge = page.locator(".pareto-tie-count").first
    expect(badge).to_contain_text("×4")
    expect(badge).to_have_attribute("aria-label", f'4 coincident observations: Run 1: {runs[0]["id"]} · concurrency 4; Run 1: {runs[0]["id"]} · concurrency 8; Run 4: {runs[3]["id"]} · concurrency 4; Run 4: {runs[3]["id"]} · concurrency 8')
    expect(page.locator(".pareto-tie-identities")).to_contain_text(
        "Inspect run 1 · concurrency 8")
    page.set_viewport_size({"width": 390, "height": 844})
    graph = page.locator(".pareto-graph")
    expect(graph).to_have_attribute("data-layout", "narrow")
    font_pixels = graph.locator("text").first.evaluate(
        "el => parseFloat(getComputedStyle(el).fontSize) * el.getScreenCTM().a")
    assert font_pixels >= 12
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(graph.locator('[role="button"]')).to_have_count(8)


def test_on_off_recompute_and_candidate_filter_isolation(page, served):
    runs = open_cohort(page, served)
    page.locator('details[data-section="inventory"] > summary').click()
    page.get_by_label("Workload / harness", exact=True).select_option("ineligible")
    expect(page.locator(".pareto-graph [role=button]")).to_have_count(8)
    for run in (runs[0], runs[2], runs[3]):
        page.get_by_role("switch", name=f'Include {run["id"]} in graphs', exact=True).uncheck()
    expect(page.locator(".selected-run-card")).to_have_count(4)
    expect(page.locator('.pareto-graph [data-status="frontier"]')).to_have_count(2)
    page.get_by_role("switch", name=f'Include {runs[0]["id"]} in graphs', exact=True).check()
    expect(page.locator('.pareto-graph [data-status="dominated"]')).to_have_count(2)
    page.get_by_role("button", name=f'Remove {runs[0]["id"]}', exact=True).click()
    expect(page.locator('.pareto-graph [data-status="dominated"]')).to_have_count(0)


def test_missing_allocation_excludes_each_point(page, served):
    def missing(runs):
        runs[0]["tested"].pop("gpu_allocation")
    open_cohort(page, served, missing)
    expect(page.locator(".pareto-panel")).to_contain_text("unknown-tested-gpu-allocation")
    expect(page.locator(".pareto-graph [role=button]")).to_have_count(6)
    expect(page.locator(".comparison-graph")).to_have_count(3)


def test_disjoint_sweeps_cross_concurrency_frontier(page, served):
    def disjoint(runs):
        runs[0]["points"] = [runs[0]["points"][0]]
        runs[1]["points"] = [runs[1]["points"][1]]
    open_cohort(page, served, disjoint)
    expect(page.locator(".pareto-panel")).to_contain_text("cross-concurrency")
    expect(page.locator(".pareto-graph [role=button]")).to_have_count(6)
    expect(page.locator('.pareto-graph [data-status="dominated"]')).to_have_count(1)
    expect(page.locator(".comparison-graph")).to_have_count(3)


def test_paths_follow_numeric_concurrency_and_break_at_missing_pairs(page, served):
    def progression(runs):
        run = runs[0]
        template = run["points"][0]
        run["points"] = []
        for concurrency, latency in [(16, 15), (2, 30), (8, None), (4, 10)]:
            point = copy.deepcopy(template)
            point["id"] = f'{run["id"]}:concurrency:{concurrency}'
            point["load"]["concurrency"] = concurrency
            point["metrics"]["itl_ms_p95"] = latency
            run["points"].append(point)
    runs = open_cohort(page, served, progression)
    path = page.locator(f'.pareto-run-path[data-run-id="{runs[0]["id"]}"]')
    d = path.get_attribute("d")
    assert re.findall("[ML]", d) == ["M", "L", "M"]
    coordinates = re.findall(r"[ML] ([\d.]+) ([\d.]+)", d)
    assert float(coordinates[0][0]) > float(coordinates[1][0])
    assert float(coordinates[2][0]) > float(coordinates[1][0])
    expect(page.locator(".pareto-exclusions")).to_contain_text("concurrency 8")
    button = page.locator(f'[data-focus-key="pareto-inspect:{runs[0]["id"]}:concurrency:16"]')
    button.focus()
    button.press("Space")
    expect(page.locator(".pareto-inspection")).to_contain_text("Concurrency: 16")


def test_run_styles_selected_annotation_and_inspection_order(page, served):
    runs = open_cohort(page, served)
    panel = page.locator(".pareto-panel")
    paths = panel.locator(".pareto-run-path")
    patterns = paths.evaluate_all("els => els.map(el => el.getAttribute('stroke-dasharray'))")
    assert len(set(patterns)) == len(runs)
    for run, pattern in zip(runs, patterns):
        expect(panel.locator(f'.comparison-legend [data-run-id="{run["id"]}"] line')).to_have_attribute(
            "stroke-dasharray", pattern)
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 844})
        control = panel.locator(".pareto-point-controls button").last
        control.focus()
        control.press("Enter")
        expect(control).to_be_focused()
        expect(panel.locator(".pareto-selected-annotation")).to_have_text("Run 4 · C8")
        assert panel.locator(".pareto-selected-annotation").evaluate("""el => {
          const box = el.getBoundingClientRect(), graph = el.ownerSVGElement.getBoundingClientRect();
          return box.left >= graph.left && box.right <= graph.right &&
                 box.top >= graph.top && box.bottom <= graph.bottom;
        }""")
        assert panel.locator(".pareto-inspection").evaluate(
            "el => !!(el.compareDocumentPosition(document.querySelector('.pareto-point-controls')) & Node.DOCUMENT_POSITION_FOLLOWING)")


def test_allocation_inspection_links_and_labels_are_inert(page, served):
    def hostile(runs):
        runs[0]["recipe_id"] = '<img src=x onerror="window.injected=true">'
        allocation = runs[0]["tested"]["gpu_allocation"]
        allocation["source"]["url"] = "javascript:window.injected=true"
        allocation["record"]["url"] = "data:text/html,unsafe"
    open_cohort(page, served, hostile)
    page.locator(".pareto-point-controls button").first.click()
    inspection = page.locator(".pareto-inspection")
    expect(inspection).to_contain_text("not independently verified allocation")
    expect(inspection).to_contain_text('<img src=x onerror="window.injected=true">')
    expect(inspection.locator('a[href^="javascript:"], a[href^="data:"], img')).to_have_count(0)
    assert page.evaluate("window.injected === undefined")


@pytest.mark.parametrize("snapshot_mode", ["catalog", "published", "local-preview"])
def test_real_configuration_derived_inspection(page, served, snapshot_mode, tmp_path):
    url, original = served
    catalog = historical_catalog(original, materialize(tmp_path))
    run = next(r for r in catalog["comparison"]["runs"]
               if r["id"] == "forge-4537ff42bbeb4b0d986e3fc225f20fbf-guidellm")
    allocation = run["tested"]["gpu_allocation"]
    sources = [allocation["source"], *allocation["supporting_sources"]]
    if snapshot_mode != "catalog":
        # Exercise both link modes regardless of the checkout's dirty status.
        for index, source in enumerate(sources):
            if snapshot_mode == "published":
                source["url"] = f"https://example.test/snapshots/{index}"
            else:
                source.pop("url", None)
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    page.get_by_label("Add by exact run ID").fill(run["id"])
    page.get_by_role("button", name="Add run", exact=True).click()
    expect(page.locator(".pareto-panel")).to_contain_text("not runtime-observed")
    page.locator(".pareto-point-controls button").first.click()
    inspection = page.locator(".pareto-inspection")
    expect(inspection).to_contain_text("Configuration-derived deployment allocation: 16 GPUs")
    for source in sources:
        original_link = inspection.locator(f'a[href="{source["git_url"]}"]')
        expect(original_link).to_have_count(1)
        # Check actual adjacent DOM nodes, not text hidden in the metadata JSON.
        assert original_link.evaluate("el => el.previousElementSibling.textContent") == " · "
        snapshot = original_link.locator("xpath=preceding-sibling::*[2]")
        if source.get("url"):
            expect(snapshot).to_have_text("Preserved configuration snapshot")
            expect(snapshot).to_have_attribute("href", source["url"])
            assert snapshot.evaluate("el => el.tagName") == "A"
        else:
            expect(snapshot).to_have_text(
                f'Preserved configuration snapshot: {source["path"]} (local preview; no published link)')
            assert snapshot.evaluate("el => el.tagName") == "SPAN"
    expect(inspection).to_contain_text(allocation["derivation"]["formula"])
    expect(inspection).to_contain_text("/spec/leaderWorkerTemplate/size = 2")
    expect(inspection).to_contain_text("one GPU per unit is maintainer-reviewed")
    expect(inspection).to_contain_text("Supporting overlay")
    expect(inspection.locator(f'a[href="{allocation["source"]["git_url"]}"]')).to_have_count(1)
    expect(inspection).to_contain_text(allocation["source"]["checksum"])
    expect(inspection).to_contain_text("/sweep/0/output_tok_s")


def test_historical_recipe_mapping_visible_without_relaxing_workload_gate(page, served, tmp_path):
    url, original = served
    catalog = historical_catalog(original, materialize(tmp_path))
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    run = next(r for r in catalog["comparison"]["runs"]
               if r["id"] == "agentx-20261128-glm53-p2d1-pcp4-dcp4-dep8-mtp-aiperf")
    page.goto(url + "/compare.html")
    page.get_by_label("Add by exact run ID").fill(run["id"])
    page.get_by_role("button", name="Add run", exact=True).click()
    inspector = page.locator(".comparison-inspector").filter(
        has=page.locator("summary", has_text=f'Inspect {run["id"]}')).first
    inspector.locator("summary").first.click()
    expect(inspector).to_contain_text("24 GPUs")
    expect(inspector).to_contain_text("one-time historical recipe-to-run association")
    expect(inspector).to_contain_text(run["tested"]["gpu_allocation"]["source"]["checksum"])
    expect(inspector).to_contain_text("/documents/3/spec/replicas = 2")
    expect(page.locator(".pareto-panel")).to_contain_text("missing-approved-key")


def test_recipe_derived_inspection_label(page, served):
    def recipe_derived(runs):
        allocation = runs[0]["tested"]["gpu_allocation"]
        allocation.update(kind="recipe-derived",
                          derivation={"formula": "2 * 1", "operands": [
                              {"pointer": "/replicas", "value": 2}]},
                          supporting_sources=[],
                          qualification="Synthetic reviewed recipe mapping; not runtime observation.")
    open_cohort(page, served, recipe_derived)
    page.locator(".pareto-point-controls button").first.click()
    inspection = page.locator(".pareto-inspection")
    expect(inspection).to_contain_text("Recipe-derived deployment allocation: 2 GPUs")
    expect(inspection).to_contain_text("not runtime observation")


def test_historical_catalog_allocation_coverage_and_facet_isolation(page, served, tmp_path):
    url, catalog = served
    catalog = historical_catalog(catalog, materialize(tmp_path))
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    runs = catalog["comparison"]["runs"]
    expected_counts = {
        "gemma-4": 1, "glm-5.2": 8, "glm-5.3-flash": 8, "kimi-k3": 16,
    }
    manual_counts = {
        "agentx-20261125-glm53-tp8-mtp3-aiperf": 8,
        "agentx-20261127-glm53-p1d1-pcp4-dcp4-dep8-mtp-aiperf": 16,
        "agentx-20261128-glm53-dp2-tp4-dcp4-mtp3-aiperf": 8,
        "agentx-20261128-glm53-p2d1-pcp4-dcp4-dep8-mtp-aiperf": 24,
    }
    # Exercise the pinned cohort alongside unrelated synthetic runs.
    parents = {
        "ccd5da6688354217b516728a799cd12b", "dbd3e8a1b75a4af28bdc89cfec5e054f",
        "ec1618e0f96e4719a2af4e9b23341ebe", "abde9cfe45c04aa2a4509e1960cd1b84",
        "4537ff42bbeb4b0d986e3fc225f20fbf",
    }
    expected_ids = set(manual_counts) | {
        f"forge-{parent}-{harness}" for parent in parents for harness in ("aiperf", "guidellm")}
    runs = [run for run in runs if run["id"] in expected_ids]
    assert {run["id"] for run in runs} == expected_ids
    assert len(runs) == len(expected_ids)
    for run in runs:
        allocation = run["tested"]["gpu_allocation"]
        assert allocation["total_gpus"] == (
            manual_counts[run["id"]] if run["id"] in manual_counts
            else expected_counts.get(run["model_id"], 8))
        assert allocation["kind"] == (
            "recipe-derived" if run["id"] in manual_counts else "configuration-derived")
    excluded = {r["id"] for r in runs if not r["eligibility"]["eligible"]}
    assert excluded == set(manual_counts) | {
        "forge-dbd3e8a1b75a4af28bdc89cfec5e054f-aiperf"}
    active = [r for r in runs if r["id"] not in excluded]
    page.goto(url + "/compare.html")
    for run in active:
        page.get_by_label("Add by exact run ID").fill(run["id"])
        page.get_by_role("button", name="Add run", exact=True).click()
    expect(page.locator(".pareto-graph [data-point-id]")).to_have_count(sum(len(r["points"]) for r in active))
    expect(page.locator('[data-pareto-harness="guidellm"]')).to_contain_text(
        "measured observations plotted")
    expect(page.locator('[data-pareto-harness="aiperf"]')).to_contain_text(
        "measured observations plotted")
    disabled = active[0]["id"]
    page.get_by_role("switch", name=f"Include {disabled} in graphs", exact=True).uncheck()
    point_ids = page.locator(".pareto-graph [data-point-id]").evaluate_all(
        "els => els.map(el => el.dataset.pointId).sort()")
    assert len(point_ids) == sum(len(r["points"]) for r in active[1:])
    page.locator('details[data-section="inventory"] > summary').click()
    for dimension in ("model", "hardware", "platform", "recipe"):
        selector = page.locator(f"#run-facet-{dimension}")
        selector.select_option(index=1)
        assert page.locator(".pareto-graph [data-point-id]").evaluate_all(
            "els => els.map(el => el.dataset.pointId).sort()") == point_ids
        expect(page.locator(".selected-run-card")).to_have_count(9)
        expect(page.get_by_role("switch", name=f"Include {disabled} in graphs",
                                exact=True)).not_to_be_checked()
    page.get_by_role("button", name="Clear run filters", exact=True).click()
    expect(page.get_by_text("— hidden by run filters", exact=True)).to_have_count(0)
