"""Both comparison entry paths, load semantics and keyboard-only inspection."""
import copy
from urllib.parse import urlencode

from playwright.sync_api import expect
from browser_catalog import measured_run
from historical_allocation import historical_catalog, materialize


def eligible_group(catalog):
    group = [run for run in catalog["comparison"]["runs"]
             if run["eligibility"]["eligible"] and run["workload"]["key"] == "aiperf-agentx-128k"]
    assert len(group) >= 2
    return group

def open_inventory(page):
    page.locator('details[data-section="inventory"] > summary').click()

def test_run_id_draft_and_submit_focus(page, served):
    url, catalog = served
    page.goto(url + "/compare.html")
    field = page.get_by_label("Add by exact run ID")
    field.fill(eligible_group(catalog)[0]["id"])
    open_inventory(page)
    page.get_by_label("Workload / harness", exact=True).select_option("ineligible")
    expect(field).to_have_value(eligible_group(catalog)[0]["id"])
    submit = page.get_by_role("button", name="Add run", exact=True)
    submit.focus()
    submit.press("Enter")
    expect(submit).to_be_focused()
    expect(field).to_have_value("")
    expect(page.locator(".selected-run-card")).to_have_count(1)


def test_storage_read_failure_visible_on_both_pages(page, served):
    url, _ = served
    page.add_init_script("Storage.prototype.getItem = () => { throw Error('blocked'); };")
    for path in ["/index.html", "/compare.html"]:
        page.goto(url + path)
        expect(page.get_by_text("Saved comparison selections could not be read.", exact=False)).to_be_visible()


def test_inspector_unknown_platform(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    run = eligible_group(catalog)[0]
    run["tested"]["platform"] = None
    for entry in catalog["entries"]:
        for evidence in entry["evidence"]:
            if evidence["run"]["run_id"] == run["id"]:
                evidence["attribution"]["tested_platform"] = None
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    open_inventory(page)
    page.get_by_label("Runs per page").select_option("50")
    inspector = page.locator(".comparison-inspector").filter(
        has=page.get_by_text(f'Inspect {run["id"]}', exact=True))
    inspector.locator(":scope > summary").click()
    expect(inspector.get_by_text("Tested platform unknown or conflicting.", exact=True)).to_be_visible()
    expect(inspector.get_by_text("Measured on Not recorded.", exact=True)).to_have_count(0)


def test_inventory_keyboard_graphs_and_hidden_selection(page, served):
    url, catalog = served
    group = eligible_group(catalog)
    page.goto(url + "/compare.html")
    open_inventory(page)
    page.get_by_label("Runs per page").select_option("25")
    expect(page.locator(".comparison-run")).to_have_count(len(catalog["comparison"]["runs"]))
    first = page.get_by_role("checkbox", name=f'Select {group[0]["id"]}', exact=True)
    first.focus()
    first.press("Space")
    expect(first).to_be_checked()
    expect(first).to_be_focused()
    page.get_by_label("Add by exact run ID").fill(group[1]["id"])
    page.get_by_role("button", name="Add run", exact=True).click()
    expect(page.locator(".comparison-graph")).to_have_count(3)
    expect(page.locator("table")).to_have_count(0)
    expect(page.get_by_label("Common concurrency")).to_have_count(0)
    point = group[0]["points"][-1]
    marker = page.locator(f'circle[data-point-id="{point["id"]}"][data-metric-id="output_tok_s"]')
    expect(marker).to_have_attribute("data-value", str(point["metrics"]["output_tok_s"]))
    expect(marker).to_have_attribute("data-source-pointer", point["source"]["pointer"] + "/output_tok_s")
    page.get_by_label("Workload / harness", exact=True).select_option("ineligible")
    expect(page.get_by_text("— hidden by workload filter", exact=False)).to_have_count(2)
    expect(page.locator(".comparison-graph").first).to_be_visible()
    marker.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#active-point")).to_be_focused()
    page.reload()
    expect(page.locator(".comparison-graph")).to_have_count(3)


def test_compare_only_on_tested_platform_card(page, served):
    url, catalog = served
    pair = {entry["platform"]["stack"]: entry for entry in catalog["entries"]
            if entry["recipe_id"] == "glm-5.3-dep8-mtp3-hisparse"}
    tested, other = pair["rhoai"], pair["vllm"]
    assert tested["platform"]["version"] == "3.6"
    assert other["platform"]["version"] == "v0.31.0"
    assert all(item["attribution"]["tested_platform"] == tested["platform"] for item in tested["evidence"])
    page.goto(url + "/index.html?" + urlencode({"model": tested["model_id"], "entry": other["id"]}))
    cards = page.locator(".recipe-card")
    tested_card = cards.filter(has=page.locator(f"""input[value='{tested["id"]}']"""))
    other_card = cards.filter(has=page.locator(f"""input[value='{other["id"]}']"""))
    expect(other_card).to_be_visible()
    tested_card.get_by_role("button", name="Compare benchmarks:").click()
    expect(tested_card.get_by_role("checkbox")).to_have_count(len(tested["evidence"]))
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    for row in tested_card.locator(".compare-picker__run").all():
        checkbox = row.get_by_role("checkbox")
        run_id = checkbox.get_attribute("data-run-id")
        expect(row).not_to_contain_text(run_id)
        row.get_by_role("button", name=f"Copy runID: {run_id}", exact=True).click()
        expect(row.get_by_text("Copied", exact=True)).to_be_visible()
        assert page.evaluate("navigator.clipboard.readText()") == run_id
        expect(checkbox).not_to_be_checked()
    expect(other_card.get_by_role("radio")).to_be_checked()
    expect(other_card.locator(".recipe-compare")).to_have_count(0)


def test_card_picker_carries_selection_without_switching_recipe(page, served):
    url, catalog = served
    entry = next(entry for entry in catalog["entries"] if sum(
        item["attribution"]["tested_platform"] == entry["platform"] for item in entry["evidence"]
    ) > 1)
    page.goto(url + "/index.html?" + urlencode({"model": entry["model_id"], "entry": entry["id"]}))
    card = page.locator(".recipe-card").filter(has=page.locator('input[name="catalog-recipe"]:checked'))
    trigger = card.get_by_role("button", name="Compare benchmarks:", exact=False)
    trigger.scroll_into_view_if_needed()
    page.evaluate("document.fonts.ready")
    bounds = card.locator(".recipe-option").bounding_box()
    action = trigger.bounding_box()
    assert 0 <= bounds["x"] + bounds["width"] - action["x"] - action["width"] <= 12
    assert 0 <= bounds["y"] + bounds["height"] - action["y"] - action["height"] <= 8
    tabs = page.locator(".tabs")
    before = tabs.evaluate("el => el.offsetTop")
    trigger.click()
    picker = card.get_by_role("group", name="Choose benchmark runs")
    expect(picker).to_be_in_viewport()
    assert tabs.evaluate("el => el.offsetTop") == before
    picker.get_by_role("checkbox").first.check()
    page.keyboard.press("Escape")
    expect(picker).to_be_hidden()
    expect(trigger).to_be_focused()
    trigger.click()
    expect(picker.get_by_role("checkbox").first).to_be_checked()
    page.mouse.click(2, 2)
    expect(picker).to_be_hidden()
    expect(page.locator('input[name="catalog-recipe"]:checked')).to_have_value(entry["id"])
    page.get_by_role("navigation", name="Primary").get_by_role("link", name="Compare", exact=True).click()
    expect(page.get_by_role("heading", name="Selected runs (1)", exact=True)).to_be_visible()
    expect(page.locator(".comparison-graph").first).to_be_visible()


def test_incompatible_unknown_and_reset(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    a = eligible_group(catalog)[0]
    b = next(run for run in catalog["comparison"]["runs"] if run["eligibility"]["eligible"] and run["id"] != a["id"])
    b["workload"].update(key="different-key", harness=a["workload"]["harness"])
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    for run in (a, b):
        page.get_by_label("Add by exact run ID").fill(run["id"])
        page.get_by_role("button", name="Add run", exact=True).click()
    expect(page.get_by_text("Graphs unavailable:", exact=False)).to_contain_text("different-workload-keys")
    expect(page.locator(".comparison-graph")).to_have_count(0)
    page.get_by_label("Add by exact run ID").fill("not-a-run")
    page.get_by_role("button", name="Add run", exact=True).click()
    expect(page.locator("#comparison-status")).to_have_text("Unknown run ID: not-a-run")
    page.get_by_role("button", name="Reset comparison").click()
    expect(page.get_by_role("heading", name="Selected runs (0)", exact=True)).to_be_visible()


def test_single_run_card_and_private_qualification(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    run = eligible_group(catalog)[0]
    entry = next(entry for entry in catalog["entries"]
                 if entry["id"] in run["entry_ids"] and entry["platform"] == run["tested"]["platform"])
    run["evidence_ref"]["entry_id"] = entry["id"]
    entry["evidence"] = [item for item in entry["evidence"] if item["run"]["run_id"] == run["id"]]
    entry["evidence"][0]["run"]["environment"]["image_visibility"] = "private"
    run["tested"]["image_qualification"] = "private pre-release image"
    catalog["comparison"]["runs"] = [run]
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/index.html?" + urlencode({"model": entry["model_id"], "entry": entry["id"]}))
    card = page.locator(".recipe-card").filter(has=page.locator('input[name="catalog-recipe"]:checked'))
    toggle = card.get_by_role("button", name="Compare benchmarks:", exact=False)
    toggle.click()
    expect(toggle).to_have_attribute("aria-pressed", "true")
    page.get_by_role("navigation", name="Primary").get_by_role("link", name="Compare", exact=True).click()
    expect(page.get_by_text("Results collected using a private pre-release image.", exact=True).first).to_be_visible()
    page.locator(".comparison-inspector").first.locator("summary").first.click()
    expect(page.get_by_text("Current recipe configuration — not a tested snapshot", exact=True).first).to_be_visible()


def test_empty_and_load_failure_are_recoverable(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    catalog["comparison"]["runs"] = []
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    open_inventory(page)
    expect(page.get_by_text("No referenced benchmark evidence is available.")).to_be_visible()
    page.unroute("**/catalog.json")
    page.route("**/catalog.json", lambda route: route.fulfill(status=500, body="failed"))
    page.reload()
    expect(page.locator("#comparison-status")).to_contain_text("Unable to load comparisons")
    expect(page.get_by_role("button", name="Retry")).to_be_visible()


def test_disjoint_loads_plot_actual_points_without_reference_summary(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    a, b = eligible_group(catalog)[:2]
    a["points"] = [a["points"][0]]
    b["points"] = [b["points"][-1]]
    assert a["points"][0]["load"] != b["points"][0]["load"]
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    open_inventory(page)
    for run in (a, b):
        page.get_by_role("checkbox", name=f'Select {run["id"]}', exact=True).check()
    expect(page.get_by_role("heading", name="Selected runs (2)", exact=True)).to_be_visible()
    expect(page.get_by_text("Graphs unavailable:", exact=False)).to_have_count(0)
    markers = page.locator('.comparison-chart[data-metric-id="output_tok_s"] circle')
    expect(markers).to_have_count(2)
    assert markers.evaluate_all("els => els.map(el => Number(el.dataset.concurrency))") == [
        a["points"][0]["load"]["concurrency"], b["points"][0]["load"]["concurrency"]]
    assert markers.evaluate_all("els => els.map(el => Number(el.dataset.value))") == [
        a["points"][0]["metrics"]["output_tok_s"], b["points"][0]["metrics"]["output_tok_s"]]


def test_zero_missing_invalid_and_untrusted_text(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    run = eligible_group(catalog)[0]
    run["completeness"] = "smoke"
    point = run["points"][0]
    point["metrics"].update(output_tok_s=0, tpot_ms_p50=None, ttft_ms_p95=None)
    point["issues"] = [{"metric": "ttft_ms_p95", "reason": "invalid-metric"}]
    run["recipe_id"] = "<img src=x onerror=alert(1)>"
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    open_inventory(page)
    page.get_by_role("checkbox", name=f'Select {run["id"]}', exact=True).check()
    expect(page.locator(f'circle[data-point-id="{point["id"]}"][data-metric-id="output_tok_s"]')).to_have_attribute("data-value", "0")
    expect(page.locator(f'circle[data-point-id="{point["id"]}"][data-metric-id="ttft_ms_p95"]')).to_have_count(0)
    expect(page.locator('.comparison-chart[data-metric-id="ttft_ms_p95"]')).to_contain_text("invalid-metric")
    page.get_by_label("Graph 3 metric").select_option("tpot_ms_p50")
    expect(page.locator('.comparison-chart[data-metric-id="tpot_ms_p50"]')).to_contain_text("Not recorded")
    expect(page.locator(".comparison-legend").first).to_contain_text("smoke")
    expect(page.locator("img[src=x]")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), page.evaluate(
        """() => [...document.querySelectorAll('body *')]
        .filter(el => el.getBoundingClientRect().right > innerWidth)
        .map(el => [el.tagName, el.className, el.getBoundingClientRect().width])""")


def test_stale_session_ids_require_explicit_removal(page, served):
    page.goto(served[0] + "/compare.html")
    page.evaluate("""() => sessionStorage.setItem('inference-playbooks.comparison.v1',
      JSON.stringify({version: 1, run_ids: ['removed-run', 'removed-run']}))""")
    page.reload()
    expect(page.get_by_role("heading", name="Selected runs (1)", exact=True)).to_be_visible()
    expect(page.locator(".selected-run-card")).to_contain_text("removed-run")
    expect(page.locator(".selected-run-card")).to_contain_text("— no longer available")
    expect(page.get_by_text("Remove unavailable run IDs before comparing.")).to_be_visible()
    page.get_by_role("button", name="Remove removed-run", exact=True).click()
    expect(page.get_by_role("button", name="Reset comparison")).to_have_count(0)
    browse = page.get_by_role("button", name="Browse available runs")
    expect(browse).to_be_focused()
    browse.press("Enter")
    inventory = page.locator("details").filter(has=page.locator("summary", has_text="Available runs"))
    expect(inventory.locator("summary").first).to_be_focused()
    expect(page.get_by_text("Filter available runs", exact=True)).to_be_visible()


def test_reported_manual_runs_have_disjoint_qualified_graphs_without_cdn(page, served, tmp_path):
    url, original = served
    catalog = historical_catalog(original, materialize(tmp_path))
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    ids = [
        "agentx-20261128-glm53-p2d1-pcp4-dcp4-dep8-mtp-aiperf",
        "agentx-20261128-glm53-dp2-tp4-dcp4-mtp3-aiperf",
    ]
    page.route("https://**", lambda route: route.abort())
    page.goto(url + "/compare.html")
    for run_id in ids:
        page.get_by_label("Add by exact run ID").fill(run_id)
        page.get_by_role("button", name="Add run", exact=True).click()
    expect(page.locator(".comparison-graph")).to_have_count(3)
    expect(page.locator("table")).to_have_count(0)
    expect(page.get_by_text("Graphs unavailable:", exact=False)).to_have_count(0)
    expect(page.get_by_text("Recorded manual profiles are shown for exploration.", exact=False)).to_be_visible()
    for run_id, concurrencies in zip(ids, ([112, 128, 144, 160], [16, 24, 32])):
        markers = page.locator(f'.comparison-chart[data-metric-id="output_tok_s"] circle[data-run-id="{run_id}"]')
        assert markers.evaluate_all("els => els.map(el => Number(el.dataset.concurrency))") == concurrencies
    # Numeric x coordinates preserve the large gap rather than categorical alignment.
    high = page.locator(f'.comparison-chart[data-metric-id="output_tok_s"] circle[data-run-id="{ids[0]}"]').first
    low = page.locator(f'.comparison-chart[data-metric-id="output_tok_s"] circle[data-run-id="{ids[1]}"]').last
    assert float(high.get_attribute("cx")) > float(low.get_attribute("cx")) + 200
    high.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#active-point")).to_be_focused()
    expect(page.locator("#active-point")).to_contain_text("/sweep/0/output_tok_s")
    expect(page.get_by_text("Recorded workload / configuration", exact=True).first).not_to_be_visible()


def test_harness_sections_have_independent_graphs_metadata_and_collapse_state(page, served):
    url, catalog = served
    selected = [next(run for run in catalog["comparison"]["runs"]
                     if run["workload"]["harness"] == harness and run["eligibility"]["eligible"])
                for harness in ("guidellm", "aiperf")]
    page.goto(url + "/compare.html")
    for run in selected:
        page.get_by_label("Add by exact run ID").fill(run["id"])
        page.get_by_role("button", name="Add run", exact=True).click()
    guide = page.locator('details[data-harness="guidellm"]')
    aiperf = page.locator('details[data-harness="aiperf"]')
    for section, run in zip((guide, aiperf), selected):
        expect(section.locator(".comparison-graph")).to_have_count(3)
        assert set(section.locator(".comparison-graph circle").evaluate_all("els => els.map(el => el.dataset.runId)")) == {run["id"]}
        expect(section.locator(".comparison-inspector").first).to_contain_text(run["id"])
    expect(page.get_by_text("Graphs unavailable:", exact=False)).to_have_count(0)
    guide.get_by_label("Graph 1 metric").select_option("rps")
    expect(aiperf.get_by_label("Graph 1 metric")).to_have_value("output_tok_s")
    guide.locator(":scope > summary").click()
    expect(guide).not_to_have_attribute("open", "")
    aiperf.get_by_label("Graph 2 metric").select_option("ttft_ms_p50")
    expect(guide).not_to_have_attribute("open", "")
    guide.locator(":scope > summary").focus()
    page.keyboard.press("Enter")
    expect(guide.get_by_label("Graph 1 metric")).to_have_value("rps")


def test_inventory_pagination_retains_selection_and_collapse(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    entry, = [e for e in catalog["entries"] if e["recipe_id"] == "flash"]
    entry["evidence"] = []
    catalog["comparison"]["runs"] = [
        measured_run(entry, "aiperf", run_id=f"page-run-{index:02d}") for index in range(27)
    ]
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    inventory = page.locator('details[data-section="inventory"]')
    expect(inventory).not_to_have_attribute("open", "")
    open_inventory(page)
    expect(inventory.locator(".comparison-run")).to_have_count(10)
    expect(page.get_by_role("button", name="Previous page", exact=True)).to_be_disabled()
    page.get_by_role("checkbox", name="Select page-run-00", exact=True).check()
    page.get_by_role("button", name="Next page", exact=True).click()
    expect(inventory.get_by_role("status")).to_contain_text("Page 2 of 3")
    expect(inventory.locator(".comparison-run")).to_have_count(10)
    expect(page.get_by_role("button", name="Remove page-run-00", exact=True)).to_be_visible()
    page.get_by_role("button", name="Next page", exact=True).click()
    expect(inventory.locator(".comparison-run")).to_have_count(7)
    expect(page.get_by_role("button", name="Next page", exact=True)).to_be_disabled()
    inventory.locator(":scope > summary").click()
    page.get_by_label("Add by exact run ID").fill("page-run-26")
    page.get_by_role("button", name="Add run", exact=True).click()
    expect(inventory).not_to_have_attribute("open", "")
    inventory.locator(":scope > summary").click()
    expect(inventory.get_by_role("status")).to_contain_text("Page 3 of 3")
    page.get_by_role("button", name="Previous page", exact=True).click()
    page.get_by_role("button", name="Previous page", exact=True).click()
    expect(page.get_by_role("checkbox", name="Select page-run-00", exact=True)).to_be_checked()
    page.get_by_label("Runs per page").select_option("25")
    expect(inventory.locator(".comparison-run")).to_have_count(25)
    page.get_by_role("button", name="Next page", exact=True).click()
    expect(inventory.locator(".comparison-run")).to_have_count(2)
    expect(page.get_by_role("checkbox", name="Select page-run-26", exact=True)).to_be_checked()
    page.get_by_label("Workload / harness", exact=True).select_option("ineligible")
    expect(inventory.get_by_role("status")).to_contain_text("Page 1 of 1")
    expect(page.get_by_text("No runs match these filters.", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="Remove page-run-00", exact=True)).to_be_visible()


def test_selected_cards_toggle_without_removal_and_persist(page, served):
    url, catalog = served
    run = eligible_group(catalog)[0]
    page.goto(url + "/compare.html")
    expect(page.locator('details[data-section="inventory"]')).not_to_have_attribute("open", "")
    page.get_by_label("Add by exact run ID").fill(run["id"])
    page.get_by_role("button", name="Add run", exact=True).click()
    card = page.locator(".selected-run-card")
    expect(card).to_have_count(1)
    assert card.bounding_box()["y"] < page.locator("#comparison-output").bounding_box()["y"]
    toggle = card.get_by_role("switch", name=f'Include {run["id"]} in graphs', exact=True)
    toggle.focus()
    toggle.press("Space")
    expect(toggle).not_to_be_checked()
    expect(toggle).to_be_focused()
    expect(page.locator(".comparison-graph")).to_have_count(0)
    expect(card).to_have_count(1)
    page.reload()
    expect(toggle).not_to_be_checked()
    expect(page.locator(".comparison-graph")).to_have_count(0)
    toggle.check()
    expect(page.locator(".comparison-graph")).to_have_count(3)
    remove = card.get_by_role("button", name=f'Remove {run["id"]}', exact=True)
    expect(remove).to_have_text("×")
    assert remove.bounding_box()["x"] > card.bounding_box()["x"] + card.bounding_box()["width"] * 0.8
    remove.click()
    expect(card).to_have_count(0)
    expect(page.locator(".comparison-graph")).to_have_count(0)
