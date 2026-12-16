#!/usr/bin/env python3
"""Merge a Google Scholar BibTeX export into _bibliography/papers.bib.

Google Scholar is the source of truth for *which* papers exist and how they are
described (title, authors, venue, year).  papers.bib additionally carries
site-only fields that Scholar never exports, most importantly the
``selected={true}`` flag that puts a paper on the home page.  This script takes
a fresh Scholar export and rewrites papers.bib so that:

* every paper in the export is present, in the export's order, with Scholar's
  fields;
* site-only fields (``selected``, ``pdf``, ``code``, ``abbr``, ...) are carried
  over from the existing papers.bib, matched by normalized title (so a change
  of BibTeX key or capitalization on Scholar does not lose them);
* BibTeX keys are unique: Scholar happily emits the same key for two papers
  (e.g. two "gao2020deep" papers), so colliding keys get the first word that
  tells their titles apart appended (gao2020deepconcrete, gao2020deepdomain).

Usage:
  python3 bin/sync_scholar.py                    # download from the export URL
  python3 bin/sync_scholar.py --file export.bib  # merge a file you exported
  python3 bin/sync_scholar.py --dry-run          # only report what would change

To export by hand: on your Scholar profile, tick the select-all box, then
Export > BibTeX, and save the page.

Exit codes: 0 = done (changed or not), 1 = error / refused, 2 = Google blocked
the download (nothing was changed).  Only the Python standard library is used.
"""

import argparse
import difflib
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.request

# "Export all" link from the Google Scholar profile (Export > BibTeX).
# Override with --url or the SCHOLAR_EXPORT_URL environment variable.
DEFAULT_EXPORT_URL = (
    "https://scholar.googleusercontent.com/citations?view_op=export_citations"
    "&user=F7PtrL8AAAAJ&citsig=ANhW0C4AAAAAayPNAqx95xqVjeCdpTQ8nfaOtp4&hl=en"
)

DEFAULT_BIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_bibliography", "papers.bib")

# Fields that only this website adds; Scholar exports never contain them.
SITE_FIELDS = {
    "abbr", "abstract", "additional_info", "altmetric", "annotation", "arxiv",
    "award", "award_name", "bibtex_show", "blog", "code", "dimensions", "doi",
    "eprint", "google_scholar_id", "hal", "html", "inspirehep_id", "pdf",
    "pmid", "poster", "preview", "selected", "slides", "supp", "video",
    "website",
}

# Words Scholar skips when it builds a key from the title ("A Unified ..." -> unified).
STOPWORDS = {"a", "an", "the", "on", "of", "for", "in", "and", "to", "with", "via", "by", "at", "from", "is", "are"}

EXIT_BLOCKED = 2


class Entry:
    def __init__(self, etype, key, fields):
        self.type = etype          # e.g. "inproceedings"
        self.key = key             # BibTeX key
        self.fields = fields       # list of [name, raw_value] in file order

    def get(self, name):
        for k, v in self.fields:
            if k == name:
                return v
        return None

    def names(self):
        return [k for k, _ in self.fields]

    def render(self):
        body = ",\n".join("  %s={%s}" % (k, v) for k, v in self.fields)
        return "@%s{%s,\n%s\n}" % (self.type, self.key, body)


# --------------------------------------------------------------------------- parsing

def _read_braced(text, i):
    """text[i] == '{'; return (inner_text, index_after_closing_brace)."""
    depth = 0
    start = i + 1
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    raise ValueError("unbalanced braces near: %r" % text[start:start + 80])


def _read_quoted(text, i):
    """text[i] == '"'; return (inner_text, index_after_closing_quote)."""
    depth = 0
    j = i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif c == '"' and depth == 0:
            return text[i + 1:j], j + 1
        j += 1
    raise ValueError("unterminated quoted value near: %r" % text[i:i + 80])


def parse_bibtex(text):
    entries = []
    for m in re.finditer(r"@(\w+)\s*\{", text):
        etype = m.group(1).lower()
        if etype in ("comment", "string", "preamble"):
            continue
        i = m.end()
        km = re.compile(r"\s*([^,\s]+)\s*,").match(text, i)
        if not km:
            continue
        key = km.group(1)
        i = km.end()
        fields = []
        while True:
            fm = re.compile(r"\s*([A-Za-z][\w\-:]*)\s*=\s*").match(text, i)
            if not fm:
                break
            name = fm.group(1).lower()
            i = fm.end()
            if text[i] == "{":
                value, i = _read_braced(text, i)
            elif text[i] == '"':
                value, i = _read_quoted(text, i)
            else:
                vm = re.compile(r"[^,}\s]+").match(text, i)
                value, i = vm.group(0), vm.end()
            fields.append([name, value.strip()])
            sep = re.compile(r"\s*,").match(text, i)
            if not sep:
                break
            i = sep.end()
        entries.append(Entry(etype, key, fields))
    return entries


# --------------------------------------------------------------------------- matching

def norm_title(title):
    t = re.sub(r"\\[A-Za-z]+|\\.", "", title or "")   # drop LaTeX commands/accents
    t = unicodedata.normalize("NFKD", t)
    return re.sub(r"[^a-z0-9]", "", t.lower())


def title_words(title):
    t = re.sub(r"\\[A-Za-z]+|\\.", "", title or "")
    t = unicodedata.normalize("NFKD", t).lower()
    return [w for w in re.findall(r"[a-z0-9]+", t) if w not in STOPWORDS]


def find_match(entry, old_entries, used):
    """Return the existing entry describing the same paper, or None."""
    nt = norm_title(entry.get("title"))
    for o in old_entries:
        if id(o) not in used and norm_title(o.get("title")) == nt:
            return o
    # Tolerate small title edits on Scholar (typos, punctuation) for the same year.
    best, best_ratio = None, 0.0
    for o in old_entries:
        if id(o) in used or o.get("year") != entry.get("year"):
            continue
        r = difflib.SequenceMatcher(None, norm_title(o.get("title")), nt).ratio()
        if r > best_ratio:
            best, best_ratio = o, r
    return best if best_ratio >= 0.9 else None


# --------------------------------------------------------------------------- keys

def unique_keys(entries):
    """Make BibTeX keys unique. Every member of a colliding group gets the first
    title word that distinguishes it, so the result does not depend on order."""
    groups = {}
    for e in entries:
        groups.setdefault(e.key, []).append(e)
    for key, group in groups.items():
        if len(group) < 2:
            continue
        words = [title_words(e.get("title")) for e in group]
        for idx, e in enumerate(group):
            others = [w for j, w in enumerate(words) if j != idx]
            suffix = ""
            for pos, w in enumerate(words[idx]):
                if pos == 0:
                    continue  # Scholar already used the first word in the key
                if all(len(o) <= pos or o[pos] != w for o in others):
                    suffix = w
                    break
            e.key = key + suffix if suffix else key
    # Last resort (identical titles, or a suffix that hits another key): letters.
    seen = {}
    for e in entries:
        base = e.key
        n = seen.get(base, 0)
        seen[base] = n + 1
        if n:
            e.key = base + chr(ord("a") + n)


# --------------------------------------------------------------------------- merge

def merge(export, old):
    used = set()
    merged, report = [], {"added": [], "removed": [], "changed": [], "carried": 0}
    for e in export:
        o = find_match(e, old, used)
        fields = [list(f) for f in e.fields if f[0] not in SITE_FIELDS]
        if o is not None:
            used.add(id(o))
            site = [list(f) for f in o.fields if f[0] in SITE_FIELDS]
            fields += site
            report["carried"] += len(site)
        merged.append(Entry(e.type, e.key, fields))
        if o is None:
            report["added"].append(e)
        else:
            new_core = [f for f in fields if f[0] not in SITE_FIELDS]
            old_core = [f for f in o.fields if f[0] not in SITE_FIELDS]
            if new_core != old_core or e.type != o.type:
                report["changed"].append((o, merged[-1]))
    report["removed"] = [o for o in old if id(o) not in used]
    unique_keys(merged)
    return merged, report


# --------------------------------------------------------------------------- I/O

def download(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        "Accept-Language": "en-GB,en;q=0.9",
    })
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        if err.code in (403, 429, 503):
            print("Google Scholar refused the download (HTTP %d): it blocks many servers and "
                  "cloud IPs. Export the BibTeX by hand and use --file instead." % err.code)
            sys.exit(EXIT_BLOCKED)
        raise


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--file", help="a BibTeX file exported from Google Scholar")
    src.add_argument("--url", help="Scholar export URL (default: SCHOLAR_EXPORT_URL or the built-in one)")
    ap.add_argument("--bib", default=DEFAULT_BIB, help="bibliography to update (default: _bibliography/papers.bib)")
    ap.add_argument("--dry-run", action="store_true", help="report changes without writing")
    ap.add_argument("--allow-drop", action="store_true",
                    help="allow removing papers that carry site fields such as selected={true}")
    ap.add_argument("--allow-shrink", action="store_true",
                    help="accept an export with far fewer papers than papers.bib")
    args = ap.parse_args()

    if args.file:
        with open(args.file, encoding="utf-8-sig") as fh:
            text = fh.read()
        source = args.file
    else:
        source = args.url or os.environ.get("SCHOLAR_EXPORT_URL") or DEFAULT_EXPORT_URL
        text = download(source)
        if re.search(r"<html|<!doctype", text[:2000], re.I):
            print("The export URL returned a web page instead of BibTeX (probably a CAPTCHA "
                  "or 'unusual traffic' page). Export by hand and use --file instead.")
            sys.exit(EXIT_BLOCKED)

    export = parse_bibtex(text)
    with open(args.bib, encoding="utf-8") as fh:
        old_text = fh.read()
    old = parse_bibtex(old_text)

    if not export:
        print("No BibTeX entries found in %s; refusing to continue." % source)
        sys.exit(1)
    if len(export) < 0.8 * len(old) and not args.allow_shrink:
        print("The export has %d papers but papers.bib has %d. That looks like a partial "
              "download; refusing (use --allow-shrink if it is intended)." % (len(export), len(old)))
        sys.exit(1)

    merged, report = merge(export, old)

    curated_drops = [o for o in report["removed"] if any(n in SITE_FIELDS for n in o.names())]
    if curated_drops and not args.allow_drop:
        print("These papers are in papers.bib with site fields (e.g. selected={true}) but are not "
              "in the Scholar export, so their curation would be lost:")
        for o in curated_drops:
            print("  - %s (%s): %s" % (o.key, o.get("year"), o.get("title")))
        print("If they were renamed on Scholar, apply the same title in papers.bib; if they were "
              "deleted on purpose, rerun with --allow-drop.")
        sys.exit(1)

    new_text = "\n\n".join(e.render() for e in merged) + "\n"
    print("Scholar export: %d papers; papers.bib before: %d papers." % (len(export), len(old)))
    for e in report["added"]:
        print("  + added   %s (%s): %s" % (e.key, e.get("year"), e.get("title")))
    for o in report["removed"]:
        print("  - removed %s (%s): %s" % (o.key, o.get("year"), o.get("title")))
    for o, n in report["changed"]:
        what = sorted({f[0] for f in o.fields if f[0] not in SITE_FIELDS} | set(n.names())
                      - SITE_FIELDS)
        diffs = [k for k in what if o.get(k) != n.get(k)] + (["type"] if o.type != n.type else [])
        print("  ~ updated %s: %s" % (n.key, ", ".join(diffs) or "field order"))
    print("  site fields carried over: %d" % report["carried"])

    if new_text == old_text:
        print("papers.bib is already up to date.")
        return
    if args.dry_run:
        print("(dry run: papers.bib not written)")
        return
    with open(args.bib, "w", encoding="utf-8") as fh:
        fh.write(new_text)
    print("Wrote %s" % os.path.normpath(args.bib))


if __name__ == "__main__":
    main()
