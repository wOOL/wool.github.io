# Yongxin Yang's academic personal page

Source of [yang.ac](https://yang.ac), built with [al-folio](https://github.com/alshedivat/al-folio) v1.2. Pushing to `master` builds the site and deploys it to the `gh-pages` branch (`.github/workflows/deploy.yml`).

## Publications

`_bibliography/papers.bib` mirrors Google Scholar. Add `selected={true}` to an entry to list it under "selected publications" on the home page (newest year first, from the year set by `selected_papers_since` in `_pages/about.md`).

To pull in changes from Google Scholar:

- **On github.com:** export BibTeX from the Scholar profile (select all, then Export > BibTeX), open `_bibliography/scholar_export.bib`, click the pencil to edit, replace its contents with the export and commit. The "Sync publications from Google Scholar" workflow merges it into `papers.bib` and redeploys.
- **Locally:** run `python3 bin/sync_scholar.py --file <export.bib>` (or with no arguments, to download the profile's export URL), then commit and push.

The merge keeps `selected={true}` and other site-only fields (`pdf`, `code`, ...) and makes duplicate Scholar keys unique. The workflow also tries the download itself every Monday, but Google Scholar usually blocks GitHub's servers, so the upload route is the reliable one.

## Local theme overrides

Two files override their al_folio_core versions:

- `_includes/selected_papers.liquid` lists selected papers newest year first, starting from `selected_papers_since`.
- `_includes/news.liquid` shows news dates as month and year.

Both are recorded in `.al-folio-overrides.yml`; after updating the gems, `bundle exec al-folio upgrade overrides audit` reports whether upstream changed the originals.
