# Inference Playbooks branding

Original supplied assets from [issue #190](https://github.com/openshift-psap/inference-playbooks/issues/190).
Reuse these files directly rather than maintaining copies elsewhere in the repository.

| File | Intended use |
| --- | --- |
| `inference-playbooks-logo.svg` | Scalable chip/book icon with dark outline for light backgrounds |
| `inference-playbooks-logo-dark.svg` | White-outline icon for dark backgrounds; used in site navigation |
| `inference-playbooks-logo-512.png` | 512px raster version for light backgrounds |
| `inference-playbooks-logo-dark-512.png` | 512px raster version for dark backgrounds |
| `inference-playbooks-avatar-500.png` | 500px square avatar with its supplied background |
| `inference-playbooks-favicon.svg` | Simplified scalable favicon |
| `favicon-32.png` | 32px PNG favicon fallback |
| `favicon.ico` | ICO favicon fallback |

Keep the square aspect ratio. When an icon accompanies visible project-name text,
use an empty image `alt` to avoid announcing that name twice.

The static-site build copies this directory to `assets/branding/` and includes
the files in `build-provenance.json` checksums. Page references are relative to
the HTML document, so they work under both the GitHub Pages project path and
nested preview/staging paths. Documentation can link to this source directory;
no host-local source path is needed to build or serve the site.
