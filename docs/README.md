---
orphan: true
---

# Building the docs locally

This directory holds the Sphinx sources for the OpenOptics documentation
site. To build and browse it:

```bash
make html                   # writes _build/html/
python3 -m http.server -d _build/html
```

Then open <http://localhost:8000>.

Publishing the site is done with maintainer-only scripts that are not part
of the repository.
