# Choosing test data

Use a controlled fixture when an assertion depends on a particular recipe,
platform, benchmark, maturity, missing field, or number of choices. A new
recipe or evidence import should not change the scenario being tested.

- **Recipe and catalog behavior:** `catalog_fixtures.make_catalog_repo(tmp_path)`
  creates one model and recipe, with a real rendered manifest. Use `RECIPE`
  for its path and `attach_synthetic_run` for a referenced measurement. Use
  the Forge intake fixtures for tests that need real Git and receipt replay.
- **Browser behavior:** `served` serves the authored site and a synthetic
  catalog from `e2e/browser_catalog.py`. Its model slugs are test inputs. To
  change a scenario, copy the payload and intercept `**/catalog.json`.
  `measured_run` associates a run with the entry it modifies; give repeated
  measurements distinct IDs.
- **Historical replay:** use `historical_allocation.materialize` and select
  by run ID. See [snapshot provenance](historical-allocation.md). Keep the
  actual historical inputs when an assertion depends on their identity.
- **Repository integration:** use the real catalog or `live_served` to check
  publication, source integrity, deep links and real content. Derive expected
  membership from current inputs. Avoid assuming a model will stay unvalidated,
  a particular run will remain published, or the inventory will fit on one page.

When a fixture should contain exactly one match, unpack it (`path, = ...`).
When several are expected, select by identity rather than filesystem order.
