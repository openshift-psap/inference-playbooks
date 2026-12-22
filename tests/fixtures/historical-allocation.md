# Historical allocation regression inputs

`historical-allocation.json` preserves five reviewed Forge executions (two
harnesses each) and four maintainer-accepted manual runs from repository commit
`f5a3976600ea051bcb42646eee1312ae08a4666b`.

The `runs` index maps exact run IDs to paths; manual directory names differ
from their IDs. The `files` mapping preserves run and result bodies, Forge
configuration evidence, manual pinned manifests, and the owning recipes and
platform overrides for comparison entries at their original paths. It omits
raw KPIs and receipts: these tests cover allocation replay and comparison
projection, not benchmark normalization or import admission.

`tests/historical_allocation.py` materializes these inputs in a temporary root,
validates allocation checksums/arithmetic, and projects them with the current
comparison code. Browser tests inject the resulting historical cohort only into
their test page. Production evidence and the live catalog remain unchanged.

Do not update this fixture merely because a recipe gets new benchmark evidence.
Historical executions may be replaced in `models/` without removing regression
coverage for their allocation shapes, provenance links, and metric pointers.
