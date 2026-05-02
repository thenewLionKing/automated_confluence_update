# config.py — all non-sensitive configuration for eol_softwares.py

# ── endoflife.date API ────────────────────────────────────────────────────────
BASE_URL = "https://endoflife.date/api"

# Internal field names endoflife.date uses for the support-end date
# (checked in order; first non-null value wins).
SUPPORT_FIELDS = ("eoas", "support", "eol")

# ── Products tracked via endoflife.date ──────────────────────────────────────
# Map friendly display name → endoflife.date slug.
# Find all available slugs at: https://endoflife.date/api/all.json
PRODUCTS = {
    "RabbitMQ":        "rabbitmq",
    "Amazon EKS":      "amazon-eks",
    "Terraform":       "terraform",
    "HashiCorp Vault": "vault",
    "Istio":           "istio",
    "Jenkins":         "jenkins",
    "Elastic":         "elasticsearch",
    "Prometheus":      "prometheus",
    "SonarQube":       "sonar",
    "Gitlab Runner":   "gitlab",
}

# Your currently deployed versions (update when you deploy a new release).
CURRENT_VERSIONS = {
    "RabbitMQ":        "4.0.5",
    "Amazon EKS":      "1.33",
    "Terraform":       "1.13.3",
    "HashiCorp Vault": "1.20.0",
    "Istio":           "1.29.0",
    "Jenkins":         "2.538",
    "Elastic":         "9.1.2",
    "Prometheus":      "3.9.1",
    "SonarQube":       "2025.2.0",
    "Gitlab Runner":   "18.7.1",
    "Aurora MySQL":    "8.0.mysql_aurora.3.10.3",
}

# ── Manually tracked products (not on endoflife.date) ────────────────────────
# Update current_version when you deploy a new release.
# Update latest_version / latest_released periodically from the source URL.
MANUAL_PRODUCTS = {
    "Gateway API": {
        "current_version": "v1.2.1",        # UPDATE: your deployed version
        "latest_version":  "v1.5.1",
        "latest_released": "2026-03-14",
        "support_end":     "2026-10-01",    # ~6 months after v1.2 release (Oct 2024)
        "source":          "https://github.com/kubernetes-sigs/gateway-api/releases",
    },
    "Kiali": {
        "current_version": "2.3.0",         # UPDATE: your deployed version
        "latest_version":  "2.25.0",
        "latest_released": "2026-04-20",
        "support_end":     "2026-08-31",    # matches Istio 1.29 support end
        "source":          "https://kiali.io/news/release-notes/",
    },
}

# ── JIRA config ───────────────────────────────────────────────────────────────
JIRA_BASE_URL      = "https://your-jira.company.com"
JIRA_PROJECT_KEY   = "OPS"      # project key used in issue names e.g. OPS-42
JIRA_PROJECT_ID    = ""         # numeric project ID — leave blank to auto-fetch
JIRA_ISSUE_TYPE    = "Task"     # issue type name
JIRA_ISSUE_TYPE_ID = ""         # numeric issue type ID — leave blank to auto-fetch
JIRA_REPORTER      = "7930059"  # JIRA username to set as reporter
JIRA_LABELS        = ["DevOps-Core"]

# Confluence JIRA macro integration.
# Find server name and ID at: Confluence Admin → Application Links → your JIRA link.
# Or view storage format of an existing page that has a JIRA macro.
# Leave blank if you have only one JIRA linked — Confluence resolves it automatically.
JIRA_SERVER_NAME = ""           # e.g. "My JIRA"
JIRA_SERVER_ID   = ""           # UUID, e.g. "a1b2c3d4-0000-0000-0000-000000000000"

# ── Confluence config ─────────────────────────────────────────────────────────
CONFLUENCE_BASE_URL = "https://your-confluence.company.com"
CONFLUENCE_PAGE_ID  = "123456"  # digits from the page URL: ?pageId=123456

# ── SSL ───────────────────────────────────────────────────────────────────────
# Set False when Confluence/JIRA use an internal corporate CA cert that Python
# does not trust (common in government/enterprise environments).
SSL_VERIFY = False

# ── JIRA ticket persistence ───────────────────────────────────────────────────
# JSON file that stores created ticket keys so repeated runs don't lose them.
TICKETS_FILE = "eol_tickets.json"

# ── External data sources ─────────────────────────────────────────────────────
AURORA_MYSQL_URL = (
    "https://docs.aws.amazon.com/AmazonRDS/latest/AuroraMySQLReleaseNotes/"
    "AuroraMySQL.release-calendars.html"
)
# Elastic's own EOL page — overrides endoflife.date when support dates differ.
ELASTIC_EOL_URL = "https://www.elastic.co/support/eol"

# ── Per-product notes (shown in the Notes column) ────────────────────────────
# Add any free-text comment to appear next to a product in the HTML/Confluence report.
# The Notes column only appears when at least one product has a note.
PRODUCT_NOTES: dict[str, str] = {
    # "RabbitMQ": "Upgrade planned for Q3 2026 — see RFC-42",
}
