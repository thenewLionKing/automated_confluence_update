"""
eol_checker.py
Checks support status of your current software versions and flags newer cycles.
Data sourced from https://endoflife.date

Usage:
    python3 eol_checker.py                                        # terminal output only
    python3 eol_checker.py --html                                 # terminal + HTML report
    python3 eol_checker.py --html --create-tickets                # terminal + HTML + create JIRA tickets
    python3 eol_checker.py --html --update-confluence             # terminal + HTML + update Confluence page
    python3 eol_checker.py --html --create-tickets --update-confluence  # all three
    python3 eol_checker.py --open-tickets                         # open pre-filled JIRA forms in browser
    python3 eol_checker.py --html out.html                        # custom HTML filename

Set your deployed versions in CURRENT_VERSIONS below.
Find all available slugs at: https://endoflife.date/api/all.json
"""

import argparse
import base64
import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime
from html.parser import HTMLParser

from config import (
    BASE_URL, SUPPORT_FIELDS,
    PRODUCTS, CURRENT_VERSIONS, MANUAL_PRODUCTS,
    JIRA_BASE_URL, JIRA_PROJECT_KEY, JIRA_PROJECT_ID,
    JIRA_ISSUE_TYPE, JIRA_ISSUE_TYPE_ID,
    JIRA_REPORTER, JIRA_LABELS, JIRA_SERVER_NAME, JIRA_SERVER_ID,
    CONFLUENCE_BASE_URL, CONFLUENCE_PAGE_ID,
    SSL_VERIFY, TICKETS_FILE,
    AURORA_MYSQL_URL, ELASTIC_EOL_URL,
    PRODUCT_NOTES,
)
from secrets import ATLASSIAN_USER, ATLASSIAN_PASSWORD


# ── Data fetching & parsing ───────────────────────────────────────────────────

def _ssl_ctx() -> ssl.SSLContext | None:
    if SSL_VERIFY:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_header() -> str:
    token = base64.b64encode(f"{ATLASSIAN_USER}:{ATLASSIAN_PASSWORD}".encode()).decode()
    return f"Basic {token}"


def fetch_json(url: str, headers: dict | None = None):
    try:
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "eol-checker/1.0",
                     **(headers or {})},
        )
        with urllib.request.urlopen(req, timeout=10, context=_ssl_ctx()) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        print(f"  [!] HTTP {e.code}: {url}", file=sys.stderr)
    except urllib.error.URLError as e:
        print(f"  [!] Network error: {e.reason}", file=sys.stderr)
    except Exception as e:
        print(f"  [!] Unexpected error: {e}", file=sys.stderr)
    return None


def resolve_support_end(cycle: dict) -> str:
    for field in SUPPORT_FIELDS:
        val = cycle.get(field)
        if val is None:
            continue
        if isinstance(val, str):
            return val
        if val is True:
            return "EOL"
    return "Ongoing"


def days_delta(support_end: str) -> int | None:
    try:
        return (date.fromisoformat(support_end) - date.today()).days
    except (ValueError, AttributeError):
        return None


def format_duration(days: int) -> str:
    n = abs(days)
    if n >= 30:
        months, remainder = divmod(n, 30)
        return f"{months}m {remainder}d" if remainder else f"{months}m"
    return f"{n}d"


def support_status_line(support_end: str) -> tuple[bool, str]:
    if support_end == "Ongoing":
        return True, "✓  IN SUPPORT  (no end date defined)"
    if support_end == "EOL":
        return False, "✗  EOL  (no specific date provided)"
    try:
        target = date.fromisoformat(support_end)
        delta = (target - date.today()).days
        duration = format_duration(delta)
        if delta < 0:
            return False, f"✗  EOL  — expired {duration} ago  (was {support_end})"
        if delta == 0:
            return False, f"✗  EOL  — expires TODAY  ({support_end})"
        return True, f"✓  IN SUPPORT  — {duration} remaining  (until {support_end})"
    except ValueError:
        return True, f"?  Status unknown  ({support_end})"


def find_current_cycle(cycles: list, current_version: str) -> tuple[dict | None, int]:
    for i, cycle in enumerate(cycles):
        label = str(cycle.get("cycle", ""))
        if (
            current_version == label
            or current_version.startswith(label + ".")
            or current_version.startswith(label + "-")
        ):
            return cycle, i
    return None, -1


def _cycle_dict(cyc: dict) -> dict:
    support_end = resolve_support_end(cyc)
    supported, status = support_status_line(support_end)
    return {
        "cycle":       cyc.get("cycle", "N/A"),
        "latest":      cyc.get("latest", "N/A"),
        "released":    cyc.get("latestReleaseDate") or cyc.get("releaseDate", "N/A"),
        "support_end": support_end,
        "supported":   supported,
        "status":      status,
    }


def collect_product_data(name: str, slug: str, current_version: str | None = None) -> dict:
    base = {
        "name":               name,
        "slug":               slug,
        "current_version":    current_version,
        "source_url":         f"https://endoflife.date/{slug}",
        "note":               "",
        "support_overridden": False,
        "override_source":    "",
        "error":              None,
        "current":            None,
        "on_latest":          False,
        "newer_cycles":       [],
        "jira_key":           None,
        "jira_url":           None,
        "jira_error":         None,
    }

    cycles = fetch_json(f"{BASE_URL}/{slug}.json")
    if not cycles or not isinstance(cycles, list):
        base["error"] = "Could not retrieve data"
        return base

    if current_version:
        current_cycle, current_idx = find_current_cycle(cycles, current_version)
        if current_cycle is None:
            base["error"] = f"Could not match '{current_version}' to any known cycle — showing latest"
            base["current"] = _cycle_dict(cycles[0])
            base["on_latest"] = True
            return base

        base["current"] = _cycle_dict(current_cycle)
        if current_idx == 0:
            base["on_latest"] = True
        else:
            base["newer_cycles"] = [_cycle_dict(c) for c in cycles[:current_idx]]
    else:
        base["current"] = _cycle_dict(cycles[0])
        base["on_latest"] = True

    return base


# ── Aurora MySQL (custom HTML source) ────────────────────────────────────────

class _TableParser(HTMLParser):
    """Extract all tables from an HTML page as a list of rows (each row is a list of cell strings)."""
    def __init__(self):
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, _):
        if tag == "table":
            self.tables.append([])
        elif tag in ("th", "td"):
            self._cell = []
        elif tag == "tr":
            self._row = []

    def handle_endtag(self, tag):
        if tag in ("th", "td") and self._cell is not None:
            if self._row is not None:
                self._row.append(" ".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row) and self.tables:
                self.tables[-1].append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            stripped = data.strip()
            if stripped:
                self._cell.append(stripped)


def _parse_aurora_date(text: str) -> str:
    """Parse various date formats → ISO date string. Returns raw text on failure."""
    text = text.strip()
    for fmt in ("%B %d, %Y", "%d %B %Y", "%d-%b-%Y", "%b %d, %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text


def _normalize_aurora_version(version: str) -> str:
    """'8.0.mysql_aurora.3.10.3' → '3.10.3'  |  '3.10' → '3.10'"""
    return version.split("aurora.")[-1] if "aurora." in version else version


def collect_aurora_mysql_data(current_version_raw: str | None) -> dict:
    base = {
        "name":               "Aurora MySQL",
        "slug":               "aurora-mysql",
        "current_version":    current_version_raw,
        "source_url":         AURORA_MYSQL_URL,
        "note":               "",
        "support_overridden": False,
        "override_source":    "",
        "error":              None,
        "current":         None,
        "on_latest":       False,
        "newer_cycles":    [],
        "jira_key":        None,
        "jira_url":        None,
        "jira_error":      None,
    }

    try:
        req = urllib.request.Request(AURORA_MYSQL_URL, headers={"User-Agent": "eol-checker/1.0"})
        with urllib.request.urlopen(req, timeout=15, context=_ssl_ctx()) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        base["error"] = f"Could not fetch Aurora MySQL page: {e}"
        return base

    parser = _TableParser()
    parser.feed(html)

    # Table index 1 = minor versions table (3 cols: version, release date, end of support)
    if len(parser.tables) < 2:
        base["error"] = "Could not locate minor versions table on AWS docs page"
        return base

    cycles = []
    for row in parser.tables[1][1:]:   # skip header row
        if len(row) < 3:
            continue
        cycle_label = row[0].split()[0]   # "3.10 (Compatible ...)" → "3.10"
        if not cycle_label or not cycle_label[0].isdigit():
            continue
        support_end  = _parse_aurora_date(row[2])
        supported, status = support_status_line(support_end)
        cycles.append({
            "cycle":       cycle_label,
            "latest":      cycle_label,
            "released":    _parse_aurora_date(row[1]),
            "support_end": support_end,
            "supported":   supported,
            "status":      status,
        })

    if not cycles:
        base["error"] = "No version data found in Aurora MySQL minor versions table"
        return base

    if current_version_raw:
        current_ver = _normalize_aurora_version(current_version_raw)
        current_cycle, current_idx = None, -1
        for i, cyc in enumerate(cycles):
            label = cyc["cycle"]
            if current_ver == label or current_ver.startswith(label + "."):
                current_cycle, current_idx = cyc, i
                break

        if current_cycle is None:
            base["error"] = f"Could not match '{current_ver}' to any Aurora cycle — showing latest"
            base["current"] = cycles[0]
            base["on_latest"] = True
            return base

        base["current"] = current_cycle
        base["on_latest"] = current_idx == 0
        if current_idx > 0:
            base["newer_cycles"] = cycles[:current_idx]
    else:
        base["current"] = cycles[0]
        base["on_latest"] = True

    return base


# ── Manually tracked products ────────────────────────────────────────────────

def collect_manual_product_data(name: str, info: dict) -> dict:
    """Build a data dict for a product not tracked on endoflife.date."""
    current_ver = info.get("current_version", "")
    latest_ver  = info.get("latest_version", "")
    support_end = info.get("support_end") or "Ongoing"
    supported, status = support_status_line(support_end)

    current = {
        "cycle":       current_ver,
        "latest":      current_ver,
        "released":    "N/A",
        "support_end": support_end,
        "supported":   supported,
        "status":      status,
    }

    on_latest    = not latest_ver or current_ver == latest_ver
    newer_cycles = []
    if not on_latest:
        l_supported, l_status = support_status_line("Ongoing")
        newer_cycles = [{
            "cycle":       latest_ver,
            "latest":      latest_ver,
            "released":    info.get("latest_released", "N/A"),
            "support_end": "Ongoing",
            "supported":   l_supported,
            "status":      l_status,
        }]

    return {
        "name":               name,
        "slug":               "manual",
        "current_version":    current_ver,
        "source_url":         info.get("source", ""),
        "note":               "",
        "support_overridden": False,
        "override_source":    "",
        "error":              None,
        "current":         current,
        "on_latest":       on_latest,
        "newer_cycles":    newer_cycles,
        "jira_key":        None,
        "jira_url":        None,
        "jira_error":      None,
    }


# ── JIRA ticket persistence ───────────────────────────────────────────────────

def _load_tickets() -> dict:
    """Load previously created JIRA ticket keys from TICKETS_FILE."""
    try:
        with open(TICKETS_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_tickets(all_data: list[dict]) -> None:
    """Persist any newly created JIRA ticket keys to TICKETS_FILE."""
    tickets = _load_tickets()
    for data in all_data:
        if data["jira_key"]:
            tickets[data["name"]] = {
                "key":     data["jira_key"],
                "url":     data["jira_url"],
                "created": date.today().isoformat(),
            }
    with open(TICKETS_FILE, "w") as f:
        json.dump(tickets, f, indent=2)


def apply_stored_tickets(all_data: list[dict]) -> None:
    """Pre-populate jira_key/jira_url from the tickets file so every run knows about past tickets."""
    tickets = _load_tickets()
    for data in all_data:
        stored = tickets.get(data["name"])
        if stored and not data["jira_key"]:
            data["jira_key"] = stored["key"]
            data["jira_url"] = stored["url"]


def _parse_tickets_from_html(html: str) -> dict:
    """
    Scan Confluence storage-format HTML for product names paired with JIRA ticket links.
    Returns {product_name: {"key": "OPS-123", "url": "https://..."}} for every row that
    contains both a <strong>name</strong> and an href pointing to /browse/TICKET-123.
    """
    result = {}
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', html, re.DOTALL | re.IGNORECASE):
        name_m   = re.search(r'<strong[^>]*>(.*?)</strong>', row, re.DOTALL | re.IGNORECASE)
        ticket_m = re.search(r'href=["\']([^"\']*?/browse/([A-Z]+-\d+))["\']', row, re.IGNORECASE)
        if name_m and ticket_m:
            name = re.sub(r'<[^>]+>', '', name_m.group(1)).strip()
            if name:
                result[name] = {"key": ticket_m.group(2), "url": ticket_m.group(1)}
    return result


def _fetch_elastic_eol(current_version: str) -> dict | None:
    """
    Scrape elastic.co/support/eol and return the End of Maintenance date for the
    major release series that matches current_version (e.g. "9.1.2" → row "9.x").
    Returns {"support_end": "YYYY-MM-DD", "source": url} or None on failure.
    Uses a plain SSL context — elastic.co has a valid public cert.
    """
    major = current_version.split(".")[0]
    try:
        req = urllib.request.Request(ELASTIC_EOL_URL, headers={"User-Agent": "eol-checker/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None

    parser = _TableParser()
    parser.feed(html)

    for table in parser.tables:
        for row in table:
            # Find a cell that looks like "9.x" for our major version
            version_idx = next(
                (i for i, cell in enumerate(row)
                 if re.search(rf'(?<!\d){re.escape(major)}[.\s]', cell)),
                None,
            )
            if version_idx is None:
                continue
            # Take the first parseable date in the cells that follow
            for cell in row[version_idx + 1:]:
                parsed = _parse_aurora_date(cell.strip())
                if parsed != cell.strip() and len(parsed) == 10:
                    return {"support_end": parsed, "source": ELASTIC_EOL_URL}
    return None


# ── JIRA integration ──────────────────────────────────────────────────────────

_jira_pid_cache: str | None = None
_jira_issuetype_cache: str | None = None


def _jira_pid() -> str:
    """Return the numeric JIRA project ID, auto-fetching from the API if JIRA_PROJECT_ID is blank."""
    global _jira_pid_cache
    if _jira_pid_cache is not None:
        return _jira_pid_cache
    if JIRA_PROJECT_ID:
        _jira_pid_cache = JIRA_PROJECT_ID
        return _jira_pid_cache
    url = f"{JIRA_BASE_URL.rstrip('/')}/rest/api/2/project/{JIRA_PROJECT_KEY}"
    result = fetch_json(url, headers={"Authorization": _auth_header()})
    if result and "id" in result:
        _jira_pid_cache = str(result["id"])
        print(f"  ↺  JIRA project '{JIRA_PROJECT_KEY}' → numeric ID {_jira_pid_cache}")
    else:
        _jira_pid_cache = JIRA_PROJECT_KEY  # fallback if API unavailable
    return _jira_pid_cache


def _jira_issuetype_id() -> str:
    """Return the numeric JIRA issue type ID for JIRA_ISSUE_TYPE, auto-fetching from the API."""
    global _jira_issuetype_cache
    if _jira_issuetype_cache is not None:
        return _jira_issuetype_cache
    if JIRA_ISSUE_TYPE_ID:
        _jira_issuetype_cache = JIRA_ISSUE_TYPE_ID
        return _jira_issuetype_cache
    url = f"{JIRA_BASE_URL.rstrip('/')}/rest/api/2/issuetype"
    result = fetch_json(url, headers={"Authorization": _auth_header()})
    if isinstance(result, list):
        for it in result:
            if it.get("name", "").lower() == JIRA_ISSUE_TYPE.lower():
                _jira_issuetype_cache = str(it["id"])
                print(f"  ↺  JIRA issue type '{JIRA_ISSUE_TYPE}' → numeric ID {_jira_issuetype_cache}")
                return _jira_issuetype_cache
    _jira_issuetype_cache = JIRA_ISSUE_TYPE  # fallback to name if API unavailable
    return _jira_issuetype_cache


def _jira_configured() -> bool:
    return bool(
        JIRA_BASE_URL
        and JIRA_BASE_URL != "https://your-company.atlassian.net"
        and ATLASSIAN_USER != "your.email@company.com"
    )


def _confluence_configured() -> bool:
    return bool(
        CONFLUENCE_BASE_URL
        and CONFLUENCE_BASE_URL != "https://your-confluence.company.com"
        and CONFLUENCE_PAGE_ID != "123456"
        and ATLASSIAN_USER != "your.email@company.com"
    )


def _needs_action(data: dict) -> bool:
    c = data["current"]
    return bool(c and not c["supported"])


def _jira_summary(data: dict) -> str:
    c = data["current"]
    latest = data["newer_cycles"][0] if data["newer_cycles"] else None
    target = latest["cycle"] if latest else c["cycle"]
    if not c["supported"]:
        return f"Upgrade {data['name']}: cycle {c['cycle']} is EOL — upgrade to cycle {target}"
    return f"Upgrade {data['name']}: newer cycle {target} available (current: {c['cycle']})"


def _jira_description(data: dict) -> str:
    c = data["current"]
    latest = data["newer_cycles"][0] if data["newer_cycles"] else None
    lines = [
        "h2. Current Deployment",
        "|| Field || Value ||",
        f"| Product | {data['name']} |",
        f"| Deployed Version | {data['current_version'] or c['cycle']} |",
        f"| Cycle | {c['cycle']} |",
        f"| Support Status | {'EOL' if not c['supported'] else 'In Support'} |",
        f"| Support End | {c['support_end']} |",
        "",
        "h2. Recommended Upgrade",
    ]
    if latest:
        lines += [
            "|| Field || Value ||",
            f"| Target Cycle | {latest['cycle']} |",
            f"| Latest Release | {latest['latest']} |",
            f"| Release Date | {latest['released']} |",
            f"| Support Until | {latest['support_end']} |",
        ]
    else:
        lines.append("No newer cycle available — check manually.")

    if len(data["newer_cycles"]) > 1:
        lines += [
            "",
            "h2. All Available Newer Cycles",
            "|| Cycle || Latest || Released || Support Until ||",
        ]
        for cyc in data["newer_cycles"]:
            lines.append(f"| {cyc['cycle']} | {cyc['latest']} | {cyc['released']} | {cyc['support_end']} |")

    lines += [
        "",
        "----",
        f"Source: https://endoflife.date/{data['slug']}",
        f"Generated by EOL Checker on {date.today()}",
    ]
    return "\n".join(lines)


def create_jira_ticket(data: dict) -> None:
    """
    POST a new JIRA issue for the given product and store the result back
    into data['jira_key'], data['jira_url'], or data['jira_error'].
    """
    if not _jira_configured() or not _needs_action(data):
        return
    if data["jira_key"]:
        print(f"  ↷  {data['name']}: existing ticket {data['jira_key']} — skipping")
        return

    labels = [JIRA_LABELS] if isinstance(JIRA_LABELS, str) else list(JIRA_LABELS)
    payload = json.dumps({
        "fields": {
            "project":     {"key": JIRA_PROJECT_KEY},
            "issuetype":   {"name": JIRA_ISSUE_TYPE},
            "summary":     _jira_summary(data),
            "description": _jira_description(data),
            "reporter":    {"name": JIRA_REPORTER},
            "labels":      labels,
        }
    }).encode()

    url = f"{JIRA_BASE_URL.rstrip('/')}/rest/api/2/issue"
    try:
        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Authorization":  _auth_header(),
                "Content-Type":   "application/json",
                "Accept":         "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15, context=_ssl_ctx()) as resp:
            result = json.loads(resp.read())
            key = result["key"]
            data["jira_key"] = key
            data["jira_url"] = f"{JIRA_BASE_URL.rstrip('/')}/browse/{key}"
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        data["jira_error"] = f"HTTP {e.code}: {body[:120]}"
    except Exception as e:
        data["jira_error"] = str(e)


def open_jira_tickets(all_data: list[dict]) -> None:
    """Open a pre-filled JIRA create-issue form in the browser for each product needing action."""
    if not _jira_configured():
        print("  [!] --open-tickets requires JIRA_BASE_URL, ATLASSIAN_USER, and ATLASSIAN_PASSWORD to be set.", file=sys.stderr)
        return

    opened = 0
    for data in all_data:
        if not _needs_action(data) or data["jira_key"]:
            continue
        params = urllib.parse.urlencode({
            "pid":         _jira_pid(),
            "issuetype":   _jira_issuetype_id(),
            "summary":     _jira_summary(data),
            "description": _jira_description(data),
            "reporter":    JIRA_REPORTER,
            "labels":      JIRA_LABELS,
        }, doseq=True)
        url = f"{JIRA_BASE_URL.rstrip('/')}/secure/CreateIssueDetails!init.jspa?{params}"
        print(f"  ↗  Opening JIRA form for {data['name']} ...")
        webbrowser.open(url)
        opened += 1

    if opened == 0:
        print("  ✓  No products need new JIRA tickets (all already have tickets or no action required).")
    else:
        print(f"  ↗  Opened {opened} browser tab(s) — submit each form to create the ticket.")


# ── Terminal output ───────────────────────────────────────────────────────────

def print_cycle_info(c: dict, label: str) -> None:
    print(f"  {label}  (cycle {c['cycle']})")
    print(f"  ├─ Latest release : {c['latest']}  (released {c['released']})")
    print(f"  └─ Support status : {c['status']}")


def print_product_terminal(data: dict) -> None:
    print(f"\n{'─' * 62}")
    header = f"  {data['name']}  (slug: {data['slug']})"
    if data["current_version"]:
        header += f"  |  your version: {data['current_version']}"
    print(header)
    print(f"{'─' * 62}")

    if data["error"]:
        print(f"  [!] {data['error']}")
        if not data["current"]:
            return

    print()
    print_cycle_info(data["current"], "YOUR VERSION")

    if data["on_latest"]:
        print()
        print("  ✓  Already on the latest available cycle.")
    else:
        print()
        print(f"  ⚠  {len(data['newer_cycles'])} newer cycle(s) available:")
        for cyc in data["newer_cycles"]:
            print(f"     • cycle {cyc['cycle']}  —  latest {cyc['latest']}  (released {cyc['released']})")
            print(f"                    support: {cyc['status']}")

    if data["jira_key"]:
        print(f"\n  ✓  JIRA ticket created: {data['jira_key']}  ({data['jira_url']})")
    elif data["jira_error"]:
        print(f"\n  ✗  JIRA ticket failed: {data['jira_error']}", file=sys.stderr)


# ── HTML report ───────────────────────────────────────────────────────────────

def _badge(support_end: str, supported: bool, text: str | None = None) -> str:
    delta = days_delta(support_end)
    if not supported:
        color, bg = "#7f1d1d", "#fee2e2"
    elif delta is None or delta > 90:
        color, bg = "#14532d", "#dcfce7"
    else:
        color, bg = "#78350f", "#fef3c7"
    label = text or ("IN SUPPORT" if supported else "EOL")
    return (
        f'<span style="background:{bg};color:{color};padding:2px 10px;'
        f'border-radius:12px;font-size:0.8rem;font-weight:600;white-space:nowrap">'
        f'{label}</span>'
    )


def _td(content: str, align: str = "left") -> str:
    return f'<td style="padding:10px 14px;text-align:{align};vertical-align:middle">{content}</td>'


def _newer_badge(data: dict) -> str:
    if data["on_latest"]:
        badge = _badge("Ongoing", True, "&#10003; On Latest")
    else:
        n = len(data["newer_cycles"])
        badge = (
            f'<span style="background:#fef3c7;color:#78350f;padding:2px 10px;'
            f'border-radius:12px;font-size:0.8rem;font-weight:600">'
            f'&#9650; {n} newer cycle{"s" if n > 1 else ""}</span>'
        )
    src = data.get("source_url", "")
    if src:
        return f'<a href="{src}" target="_blank" style="text-decoration:none">{badge}</a>'
    return badge


def _latest_info(data: dict) -> tuple[str, str, str]:
    if data["on_latest"] or not data["newer_cycles"]:
        c = data["current"]
        return c["cycle"], f"{c['latest']}<br /><small>{c['released']}</small>", "—"
    latest = data["newer_cycles"][0]
    support_html = _badge(latest["support_end"], latest["supported"])
    support_html += f'<br /><small style="color:#6b7280">{latest["support_end"]}</small>'
    return (
        latest["cycle"],
        f"{latest['latest']}<br /><small>{latest['released']}</small>",
        support_html,
    )


def _confluence_jira_macro(key: str) -> str:
    """Render a Confluence JIRA issue macro for the given ticket key."""
    parts = []
    if JIRA_SERVER_NAME:
        parts.append(f'<ac:parameter ac:name="server">{JIRA_SERVER_NAME}</ac:parameter>')
    if JIRA_SERVER_ID:
        parts.append(f'<ac:parameter ac:name="serverId">{JIRA_SERVER_ID}</ac:parameter>')
    parts.append(f'<ac:parameter ac:name="key">{key}</ac:parameter>')
    return f'<ac:structured-macro ac:name="jira" ac:schema-version="1">{"".join(parts)}</ac:structured-macro>'


def _action_cell(data: dict, confluence: bool = False) -> str:
    """Render the JIRA Action cell based on current ticket state."""
    if data["jira_key"]:
        if confluence:
            return _confluence_jira_macro(data["jira_key"])
        return (
            f'<a href="{data["jira_url"]}" target="_blank" style="'
            f'display:inline-flex;align-items:center;gap:6px;padding:5px 12px;'
            f'border-radius:6px;background:#e8f0fe;color:#0052cc;font-size:0.82rem;'
            f'font-weight:700;text-decoration:none;border:1px solid #c7d7f8;white-space:nowrap">'
            f'&#128196; {data["jira_key"]}</a>'
        )
    if data["jira_error"]:
        return (
            f'<span style="color:#b91c1c;font-size:0.78rem" title="{data["jira_error"]}">'
            f'&#9888; Ticket failed</span>'
        )
    if _needs_action(data) and _jira_configured():
        # JIRA configured but --create-tickets not used — show pre-filled link
        params = urllib.parse.urlencode({
            "pid":         _jira_pid(),
            "issuetype":   _jira_issuetype_id(),
            "summary":     _jira_summary(data),
            "description": _jira_description(data),
            "reporter":    JIRA_REPORTER,
            "labels":      JIRA_LABELS,
        }, doseq=True)
        url = f"{JIRA_BASE_URL.rstrip('/')}/secure/CreateIssueDetails!init.jspa?{params.replace('&', '&amp;')}"
        return (
            f'<a href="{url}" target="_blank" style="'
            f'display:inline-block;padding:5px 12px;border-radius:6px;'
            f'background:#0052cc;color:#fff;font-size:0.8rem;font-weight:600;'
            f'text-decoration:none;white-space:nowrap">&#43; Create JIRA Ticket</a>'
        )
    if _needs_action(data):
        return '<span style="color:#94a3b8;font-size:0.8rem">JIRA not configured</span>'
    return '<span style="color:#94a3b8;font-size:0.8rem">No action needed</span>'


def generate_html(all_data: list[dict]) -> str:
    show_jira  = _jira_configured()
    show_notes = any(d.get("note") for d in all_data)
    col_count  = 6 + show_jira + show_notes

    rows = []
    for i, data in enumerate(all_data):
        c = data["current"]
        if not c:
            rows.append(
                f'<tr><td colspan="{col_count}" style="padding:10px 14px;color:#ef4444">'
                f'{data["name"]} — {data["error"]}</td></tr>'
            )
            continue

        support_cell = _badge(c["support_end"], c["supported"])
        support_cell += f'<br /><small style="color:#6b7280;margin-top:3px;display:block">{c["status"].lstrip("✓✗? ")}</small>'
        if data.get("support_overridden"):
            support_cell += (
                f'<br /><small style="color:#6b7280">ⓘ Overridden — '
                f'<a href="{data["override_source"]}" target="_blank" style="color:#6b7280">'
                f'elastic.co/support/eol</a></small>'
            )

        _, latest_release, _ = _latest_info(data)

        row_bg = "" if i % 2 == 0 else 'style="background:#f9fafb"'
        row = (
            f"<tr {row_bg}>"
            + _td(f'<strong>{data["name"]}</strong>')
            + _td(data["current_version"] or "—")
            + _td(c["support_end"] if c["support_end"] not in ("EOL", "Ongoing") else c["support_end"])
            + _td(_newer_badge(data))
            + _td(latest_release)
            + _td(support_cell)
        )
        if show_notes:
            row += _td(data.get("note") or "—")
        if show_jira:
            row += _td(_action_cell(data), align="center")
        rows.append(row + "</tr>")

    th_style = (
        'style="padding:10px 14px;text-align:left;background:#1e293b;'
        'color:#f8fafc;font-weight:600;font-size:0.85rem;white-space:nowrap"'
    )
    headers = [
        "Product", "Your Version",
        "Your Support Until",
        "Upgrade", "Latest Release",
        "Status",
    ]
    if show_notes:
        headers.append("Notes")
    if show_jira:
        headers.append("JIRA Ticket")
    thead = "".join(f"<th {th_style}>{h}</th>" for h in headers)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Software EOL Report — {date.today()}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            background: #f1f5f9; color: #1e293b; padding: 32px; }}
    h1   {{ font-size: 1.5rem; font-weight: 700; margin-bottom: 4px; }}
    .meta {{ font-size: 0.85rem; color: #64748b; margin-bottom: 24px; }}
    .card {{ background: #fff; border-radius: 10px; box-shadow: 0 1px 4px rgba(0,0,0,.08);
             overflow: hidden; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
    tbody tr:hover {{ background: #f0f9ff !important; }}
    small {{ font-size: 0.78rem; color: #64748b; }}
    .legend {{ display: flex; gap: 16px; margin-top: 16px; font-size: 0.8rem; color: #64748b; }}
  </style>
</head>
<body>
  <h1>Software EOL Report</h1>
  <p class="meta">Generated: {date.today()} &nbsp;|&nbsp; Source: endoflife.date</p>
  <div class="card">
    <table>
      <thead><tr>{thead}</tr></thead>
      <tbody>{"".join(rows)}</tbody>
    </table>
  </div>
  <div class="legend">
    <span>&#9632; <span style="color:#14532d">Green</span> = In support (&gt;90 days)</span>
    <span>&#9632; <span style="color:#78350f">Amber</span> = Expiring within 90 days</span>
    <span>&#9632; <span style="color:#7f1d1d">Red</span> = EOL / expired</span>
  </div>
</body>
</html>"""


# ── Confluence integration ────────────────────────────────────────────────────

def generate_confluence_body(all_data: list[dict]) -> str:
    """
    Build Confluence storage-format HTML (no document wrapper, inline styles only).
    This is what gets PUT into the page body via the REST API.
    """
    show_jira  = _jira_configured()
    show_notes = any(d.get("note") for d in all_data)
    col_count  = 6 + show_jira + show_notes

    th = 'style="background:#e2e8f0;color:#1e293b;padding:8px 12px;font-size:0.82rem;font-weight:700;text-align:left;white-space:nowrap;border-bottom:2px solid #94a3b8"'
    headers = [
        "Product", "Your Version",
        "Your Support Until",
        "Upgrade", "Latest Release",
        "Status",
    ]
    if show_notes:
        headers.append("Notes")
    if show_jira:
        headers.append("JIRA Ticket")
    thead = "".join(f"<th {th}>{h}</th>" for h in headers)

    rows = []
    for i, data in enumerate(all_data):
        c = data["current"]
        if not c:
            rows.append(
                f'<tr><td colspan="{col_count}" style="padding:8px 12px;color:#ef4444">'
                f'{data["name"]} — {data["error"]}</td></tr>'
            )
            continue

        support_cell = _badge(c["support_end"], c["supported"])
        support_cell += f'<br /><span style="font-size:0.78rem;color:#6b7280">{c["status"].lstrip("✓✗? ")}</span>'
        if data.get("support_overridden"):
            support_cell += (
                f'<br /><span style="font-size:0.75rem;color:#6b7280">ⓘ Overridden — '
                f'<a href="{data["override_source"]}" style="color:#6b7280">'
                f'elastic.co/support/eol</a></span>'
            )

        _, latest_release, _ = _latest_info(data)

        td = 'style="padding:8px 12px;vertical-align:middle;border-top:1px solid #e2e8f0"'
        row_style = 'style="background:#f9fafb"' if i % 2 != 0 else ""
        row = (
            f"<tr {row_style}>"
            f"<td {td}><strong>{data['name']}</strong></td>"
            f"<td {td}>{data['current_version'] or '—'}</td>"
            f"<td {td}>{c['support_end'] if c['support_end'] not in ('EOL', 'Ongoing') else c['support_end']}</td>"
            f"<td {td}>{_newer_badge(data)}</td>"
            f"<td {td}>{latest_release}</td>"
            f"<td {td}>{support_cell}</td>"
        )
        if show_notes:
            row += f"<td {td}>{data.get('note') or '—'}</td>"
        if show_jira:
            row += f'<td style="padding:8px 12px;vertical-align:middle;border-top:1px solid #e2e8f0;text-align:center">{_action_cell(data, confluence=True)}</td>'
        rows.append(row + "</tr>")

    return (
        f'<p style="font-size:0.85rem;color:#64748b;margin-bottom:16px">'
        f'Last updated: {date.today()} &nbsp;|&nbsp; Source: endoflife.date</p>'
        f'<div style="overflow-x:auto">'
        f'<table style="width:100%;border-collapse:collapse;font-size:0.88rem;font-family:sans-serif">'
        f"<tr>{thead}</tr>"
        f"{''.join(rows)}"
        f"</table></div>"
        f'<p style="font-size:0.78rem;color:#94a3b8;margin-top:12px">'
        f'&#9632; <span style="color:#14532d">Green</span> = In support (&gt;90 days) &nbsp; '
        f'&#9632; <span style="color:#78350f">Amber</span> = Expiring &lt;90 days &nbsp; '
        f'&#9632; <span style="color:#7f1d1d">Red</span> = EOL</p>'
    )


def update_confluence_page(all_data: list[dict]) -> None:
    """GET the current page version, then PUT the updated EOL table as the page body."""
    if not _confluence_configured():
        print("  [!] --update-confluence requires CONFLUENCE_BASE_URL, CONFLUENCE_PAGE_ID,")
        print("      ATLASSIAN_USER, and ATLASSIAN_PASSWORD to be set in the script.", file=sys.stderr)
        return

    base = CONFLUENCE_BASE_URL.rstrip("/")
    auth = {"Authorization": _auth_header()}

    # Step 1 — fetch current page (including body so we can restore any JIRA ticket IDs)
    page = fetch_json(
        f"{base}/rest/api/content/{CONFLUENCE_PAGE_ID}?expand=version,title,body.storage",
        headers=auth,
    )
    if not page:
        print("  [!] Could not fetch Confluence page — check CONFLUENCE_PAGE_ID and credentials.", file=sys.stderr)
        return

    current_version = page["version"]["number"]
    title           = page["title"]

    # Restore any JIRA ticket IDs from the existing page for products not already covered
    # by eol_tickets.json (precedence: local file > Confluence page > nothing).
    body_html = page.get("body", {}).get("storage", {}).get("value", "")
    if body_html:
        page_tickets = _parse_tickets_from_html(body_html)
        restored = 0
        for data in all_data:
            if not data["jira_key"] and data["name"] in page_tickets:
                data["jira_key"] = page_tickets[data["name"]]["key"]
                data["jira_url"] = page_tickets[data["name"]]["url"]
                restored += 1
        if restored:
            print(f"  ↺  Restored {restored} JIRA ticket(s) from existing Confluence page")

    # Step 2 — PUT updated content
    payload = json.dumps({
        "version": {"number": current_version + 1},
        "title":   title,
        "type":    "page",
        "body": {
            "storage": {
                "value":          generate_confluence_body(all_data),
                "representation": "storage",
            }
        },
    }).encode()

    try:
        req = urllib.request.Request(
            f"{base}/rest/api/content/{CONFLUENCE_PAGE_ID}",
            data=payload,
            headers={**auth, "Content-Type": "application/json", "Accept": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=15, context=_ssl_ctx()) as resp:
            json.loads(resp.read())
        page_url = f"{base}/pages/viewpage.action?pageId={CONFLUENCE_PAGE_ID}"
        print(f"  ✓  Confluence page updated (v{current_version + 1}) → {page_url}")
    except urllib.error.HTTPError as e:
        err = e.read().decode(errors="replace")
        print(f"  [!] Confluence update failed: HTTP {e.code}: {err[:120]}", file=sys.stderr)
    except Exception as e:
        print(f"  [!] Confluence update failed: {e}", file=sys.stderr)


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Check software EOL status.")
    parser.add_argument(
        "--html", metavar="FILE", nargs="?", const="eol_report.html",
        help="Save an HTML report (default filename: eol_report.html)",
    )
    parser.add_argument(
        "--create-tickets", action="store_true",
        help="Create JIRA tickets via the API for products that need action",
    )
    parser.add_argument(
        "--update-confluence", action="store_true",
        help="Update the Confluence page with the current EOL table",
    )
    parser.add_argument(
        "--open-tickets", action="store_true",
        help="Open pre-filled JIRA create-issue forms in the browser for products needing action",
    )
    args = parser.parse_args()

    print("=" * 62)
    print("  EOL Checker  —  endoflife.date")
    print(f"  Run date: {date.today()}")
    print("=" * 62)

    all_data = []
    for friendly_name, slug in PRODUCTS.items():
        data = collect_product_data(friendly_name, slug, CURRENT_VERSIONS.get(friendly_name))
        all_data.append(data)
    all_data.append(collect_aurora_mysql_data(CURRENT_VERSIONS.get("Aurora MySQL")))
    for name, info in MANUAL_PRODUCTS.items():
        all_data.append(collect_manual_product_data(name, info))

    apply_stored_tickets(all_data)

    # Apply per-product notes from config
    for data in all_data:
        data["note"] = PRODUCT_NOTES.get(data["name"], "")

    # Elastic EOL override — elastic.co/support/eol takes precedence over endoflife.date
    elastic_data = next((d for d in all_data if d["slug"] == "elasticsearch"), None)
    if elastic_data and elastic_data.get("current") and elastic_data.get("current_version"):
        override = _fetch_elastic_eol(elastic_data["current_version"])
        if override:
            old_end = elastic_data["current"]["support_end"]
            new_end = override["support_end"]
            if old_end != new_end:
                supported, status = support_status_line(new_end)
                elastic_data["current"]["support_end"] = new_end
                elastic_data["current"]["supported"]   = supported
                elastic_data["current"]["status"]      = status
                elastic_data["support_overridden"]     = True
                elastic_data["override_source"]        = override["source"]
                print(f"  ↺  Elastic: support end overridden {old_end!r} → {new_end!r} (elastic.co/support/eol)")

    if args.create_tickets:
        if not _jira_configured():
            print("\n  [!] --create-tickets requires ATLASSIAN_USER, ATLASSIAN_PASSWORD,")
            print("      and JIRA_BASE_URL to be set in the script.", file=sys.stderr)
        else:
            print(f"\n  Creating JIRA tickets in project {JIRA_PROJECT_KEY} ...")
            for data in all_data:
                if _needs_action(data):
                    create_jira_ticket(data)
            _save_tickets(all_data)

    if args.open_tickets:
        print("\n  Opening JIRA create-issue forms in browser ...")
        open_jira_tickets(all_data)

    for data in all_data:
        print_product_terminal(data)

    print(f"\n{'─' * 62}")
    print("  Done.")
    print(f"{'─' * 62}\n")

    if args.update_confluence:
        print("\n  Updating Confluence page ...")
        update_confluence_page(all_data)

    if args.html is not None:
        html = generate_html(all_data)
        out_path = os.path.abspath(args.html)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"  HTML report saved → {out_path}")
        webbrowser.open(f"file://{out_path}")


if __name__ == "__main__":
    main()
