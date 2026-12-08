"""Four candidate facets leave explicit selection and measured sweeps untouched."""
import copy
import json

from playwright.sync_api import expect


def value(*parts):
    return json.dumps(parts, separators=(",", ":"))


def test_facets_intersection_selection_and_recovery(page, served):
    url, original = served
    catalog = copy.deepcopy(original)
    source = next(r for r in catalog["comparison"]["runs"] if r["eligibility"]["eligible"])
    runs = []
    for i in range(12):
        run = copy.deepcopy(source)
        run.update(id=f"browse-{i}", model_id="model-a", recipe_id="shared-recipe")
        run["tested"].update(accelerator_key="gpu-x8", hardware_profile=f"profile-{i}", hardware_profile_revision=i + 1,
                             platform={"stack": "rhoai", "version": "3.6"})
        runs.append(run)
    runs[-1]["model_id"] = "model-b"
    runs[-2]["tested"]["platform"] = {"stack": "vllm", "version": "3.6"}
    runs[-3]["tested"]["accelerator_key"] = None
    runs[-3]["tested"]["platform"] = None
    catalog["comparison"]["runs"] = runs
    page.route("**/catalog.json", lambda route: route.fulfill(json=catalog))
    page.goto(url + "/compare.html")
    page.locator('details[data-section="inventory"] > summary').click()
    page.get_by_role("checkbox", name="Select browse-0", exact=True).check()
    page.get_by_role("checkbox", name="Select browse-1", exact=True).check()
    page.get_by_role("switch", name="Include browse-1 in graphs", exact=True).uncheck()
    graph_before = page.locator(".comparison-graph").count()
    page.get_by_role("button", name="Next page", exact=True).click()
    model = page.get_by_label("Model", exact=True)
    model.focus()
    model.select_option(value("model-a"))
    expect(model).to_be_focused()
    expect(page.get_by_text("Page 1 of 2", exact=False)).to_be_visible()
    page.get_by_label("Hardware", exact=True).select_option(value("gpu-x8"))
    page.get_by_label("Tested platform / version", exact=True).select_option(value("rhoai", "3.6"))
    page.get_by_label("Recipe", exact=True).select_option(value("model-a", "shared-recipe"))
    expect(page.locator(".comparison-run")).to_have_count(9)
    expect(page.locator(".comparison-run").first).to_contain_text("Profile: profile-0 · Revision: 1")
    page.get_by_label("Model", exact=True).select_option(value("model-b"))
    expect(page.locator(".comparison-run")).to_have_count(0)
    expect(page.get_by_text("No runs match these filters.", exact=False)).to_be_visible()
    expect(page.get_by_text("— hidden by run filters", exact=True)).to_have_count(2)
    expect(page.get_by_role("switch", name="Include browse-1 in graphs", exact=True)).not_to_be_checked()
    assert page.locator(".comparison-graph").count() == graph_before
    page.get_by_role("button", name="Clear run filters", exact=True).click()
    expect(page.locator(".comparison-run")).to_have_count(10)
    expect(page.get_by_role("heading", name="Selected runs (2)", exact=True)).to_be_visible()
    page.get_by_label("Hardware", exact=True).select_option(value(None))
    expect(page.locator(".comparison-run")).to_have_count(1)
    page.get_by_label("Tested platform / version", exact=True).select_option(value(None, None))
    expect(page.locator(".comparison-run")).to_have_count(1)
    page.reload()
    expect(page.get_by_role("switch", name="Include browse-1 in graphs", exact=True)).not_to_be_checked()
    expect(page.get_by_role("heading", name="Selected runs (2)", exact=True)).to_be_visible()


def test_browsing_responsive_and_visual_capture(page, served, tmp_path):
    url, _ = served
    page.goto(url + "/compare.html")
    page.locator('details[data-section="inventory"] > summary').click()
    destination = tmp_path / "browsing-visual"
    destination.mkdir()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 1000})
        page.locator(".comparison-browse-filters").scroll_into_view_if_needed()
        for label in ("Model", "Hardware", "Tested platform / version", "Recipe"):
            expect(page.get_by_label(label, exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.screenshot(path=str(destination / f"browsing-{width}.png"))
        assert (destination / f"browsing-{width}.png").is_file()
