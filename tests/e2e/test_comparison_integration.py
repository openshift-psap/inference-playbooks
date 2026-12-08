"""Cross-lane proof: candidate facets cannot redefine the active Pareto cohort."""
import json

from playwright.sync_api import expect

from test_pareto_ui import open_cohort


def test_facets_preserve_pareto_points_off_state_and_hidden_selections(page, served):
    def distinct_candidates(runs):
        for index, run in enumerate(runs):
            run["model_id"] = f"model-{index}"
            run["recipe_id"] = f"recipe-{index}"
            run["tested"]["accelerator_key"] = f"gpu-{index}"
            run["tested"]["platform"] = {"stack": "tested", "version": str(index)}

    runs = open_cohort(page, served, distinct_candidates)
    disabled = page.get_by_role("switch", name=f'Include {runs[1]["id"]} in graphs', exact=True)
    disabled.uncheck()
    page.get_by_label("Pareto shared concurrency").select_option("8")
    page.get_by_label("Pareto ITL percentile").select_option("p50")
    markers = page.locator(".pareto-graph [data-point-id]")
    before = markers.evaluate_all("els => els.map(el => [el.dataset.pointId, el.dataset.status])")
    assert len(before) == 3
    page.locator('details[data-section="inventory"] > summary').click()
    for label, parts in [
        ("Model", ["model-0"]),
        ("Hardware", ["gpu-0"]),
        ("Tested platform / version", ["tested", "0"]),
        ("Recipe", ["model-0", "recipe-0"]),
    ]:
        page.get_by_label(label, exact=True).select_option(json.dumps(parts, separators=(",", ":")))
        expect(page.locator(".comparison-run")).to_have_count(1)
        expect(page.get_by_text("— hidden by run filters", exact=True)).to_have_count(3)
        expect(disabled).not_to_be_checked()
        assert markers.evaluate_all("els => els.map(el => [el.dataset.pointId, el.dataset.status])") == before
        expect(page.get_by_label("Pareto shared concurrency")).to_have_value("8")
        expect(page.get_by_label("Pareto ITL percentile")).to_have_value("p50")
    page.get_by_label("Model", exact=True).select_option('["model-1"]')
    expect(page.locator(".comparison-run")).to_have_count(0)
    expect(page.get_by_text("— hidden by run filters", exact=True)).to_have_count(4)
    assert markers.evaluate_all("els => els.map(el => [el.dataset.pointId, el.dataset.status])") == before
    page.get_by_role("button", name="Clear run filters", exact=True).click()
    expect(page.get_by_text("— hidden by run filters", exact=True)).to_have_count(0)
    expect(disabled).not_to_be_checked()
    expect(page.locator(".selected-run-card")).to_have_count(4)
    assert markers.evaluate_all("els => els.map(el => [el.dataset.pointId, el.dataset.status])") == before
    page.reload()
    expect(disabled).not_to_be_checked()
    expect(page.locator(".pareto-graph [role=button]")).to_have_count(3)
