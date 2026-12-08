# Historical allocation regression inputs

`historical-allocation.json` preserves the five reviewed Forge executions used
by configuration-allocation and Pareto UI regressions, from repository commit
`f5a3976600ea051bcb42646eee1312ae08a4666b`.

Its `files` mapping contains byte-faithful `run.yaml`, `result.json`, and
`configuration-evidence/*` inputs at their original repository paths. It omits
raw KPIs and receipts: these tests cover allocation replay and comparison
projection, not benchmark normalization or import admission.

`tests/historical_allocation.py` materializes these inputs in a temporary root,
validates allocation checksums/arithmetic, and projects them with the current
comparison code. Browser tests inject the resulting historical cohort only into
their test page. Production evidence and the live catalog remain unchanged.

Do not update this fixture merely because a recipe gets new benchmark evidence.
Historical executions may be replaced in `models/` without removing regression
coverage for their allocation shapes, provenance links, and metric pointers.
