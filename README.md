<a href="https://openshift-psap.github.io/inference-playbooks/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/assets/branding/inference-playbooks-logo-dark.svg">
    <img src="site/assets/branding/inference-playbooks-logo.svg" alt="Inference Playbooks logo" width="120" height="120">
  </picture>
</a>

# Inference Playbooks

### [Browse the catalog → https://openshift-psap.github.io/inference-playbooks/](https://openshift-psap.github.io/inference-playbooks/)

Reproducible deployment recipes and benchmark evidence for serving large
language models on OpenShift and Kubernetes with GPU accelerators.

Each playbook connects a model, serving stack, hardware profile, workload,
and deployment configuration with benchmark evidence when available. Use
them to find a configuration for your environment, understand how it was
tested, and reproduce or contribute results.

## Find and use a recipe

The catalog is the entry point for available models, accelerators, serving
platforms, and configurations.

1. **Find a configuration.** Search the catalog or select a model, then
   filter by platform/version, GPU, workload, and single- or multi-node scope.
2. **Review the deployment.** Inspect the configuration, hardware profile,
   image and engine metadata, and any recipe-specific quickstart notes.
   Copy or download the deployment manifests and check the documented
   prerequisites for your environment.
3. **Inspect the evidence.** Review recorded benchmark runs and their tested
   platform, workload, and provenance. Use comparison views and measured
   latency/throughput plots where results are available.

Catalog presence is not a blanket support or validation claim. Availability
and evidence belong to a specific recipe/platform combination. Declared
recipe maturity, benchmark completeness, and engine compatibility are
separate: a successful smoke run does not establish full workload validation.
See the [evidence and badge definitions](docs/catalog-contract.md#evidence-and-badges).

### How the catalog stays current

Model metadata, recipes, hardware profiles, and committed benchmark results
are the catalog inputs. [`tools/build-site.py`](tools/build-site.py) generates
the site and `catalog.json` together, with source-revision provenance.
The [Catalog site workflow](.github/workflows/pages.yml) runs on pushes to
`main` and publishes to GitHub Pages after its build, tests, and publication
gates pass. Pull requests produce preview artifacts.

Model and hardware inventories therefore live in the generated catalog
rather than a separately maintained README table. Planned coverage and
ownership are tracked through [GitHub Issues](https://github.com/openshift-psap/inference-playbooks/issues)
and the [model coverage tracker](docs/model-tracker.md).

## Run benchmarks and contribute evidence

Benchmark results retain their workload, tested configuration, runtime
attribution, and raw-output provenance so readers can assess comparisons.

- **Run a recipe on your infrastructure:** follow the
  [contributor benchmark guide](docs/contributor-benchmarks.md) to prepare a
  portable runner package and return evidence for review. Check its supported
  inputs and workloads before preparing a run.
- **Use shared workloads:** see the
  [workload reference](https://openshift-psap.github.io/inference-playbooks/workloads.html)
  and [benchmark manifests](benchmarks/manifests/) for GuideLLM and AIPerf
  workload definitions. Shared manifests and the portable runner have
  different supported workflows.
- **Import results:** use the [Forge evidence workflow](docs/forge-benchmark-ingestion.md)
  or [manual AIPerf intake](docs/local-aiperf-evidence.md), as appropriate.

See [recipe evidence](docs/recipe-evidence.md) for provenance requirements
and hardware-profile rules.

## Contribute a playbook

Start with [CONTRIBUTING.md](CONTRIBUTING.md) for raw-manifest submissions,
full recipe authoring, and review requirements.

Recipes use the v4 schema: a shared serving configuration with explicit
platform targets and per-platform overrides. Tooling validates recipe inputs,
renders deployment manifests, checks generated-file drift, and builds the
catalog. Declared pinned manifests and Kustomize overlays cover configurations
that need hand-authored inputs.

| Location | Purpose |
|----------|---------|
| [`models/`](models/) | Model metadata, recipes, deployment artifacts, guides, and results |
| [`hardware-profiles/`](hardware-profiles/) | Accelerator, host topology, and network facts |
| [`engine-versions/`](engine-versions/) | Default-runtime engine release mappings |
| [`benchmarks/`](benchmarks/) | Shared workloads and contributor runner |
| [`schema/`](schema/) and [`templates/`](templates/) | Data contracts and deployment templates |
| [`tools/`](tools/) | Validation, rendering, evidence import, and site generation |
| [`site/`](site/) | Catalog user interface |

For local checks, follow the
[validation instructions](AGENTS.md#validation-and-generated-files) and
[manifest drift guide](docs/manifest-drift.md). To build and inspect the
catalog locally, use the [local preview guide](docs/catalog-contract.md#local-preview).

Feature requests, bugs, and planned work belong in
[GitHub Issues](https://github.com/openshift-psap/inference-playbooks/issues).
The [contributor contract](AGENTS.md) documents source ownership and
repository-wide requirements.
